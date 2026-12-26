""
import hashlib
import re


REASONS = ("uncategorized", "durable-confirm", "confirm")


BLANK_DECISION = {
    "account": "",
    "durable": None,
    "durable_name": "",
    "add_rule": [],
    # confirm 类填 true 即「确认无误、维持原分类」，无需重打科目
    "confirmed": None,
    "note": "",
    # 自己账户间划转的对方资金账户（科目名）；空 = 这不是划转
    "transfer_account": "",
    "repayment": None,
    "external_purpose": None,
    "refund": None,
    "borrowing": None,
}


OVERRIDE_FIELDS = ("account", "transfer_account", "note", "add_rule",
                   "prev_account", "decided_on")


_EMPTY = ("", None, [], {})


RECONCILE_REASONS = ("removed", "replaced", "changed")


_DURABLE_COST = "Assets:FixedAssets:Cost"


_DURABLE_FALLBACK = "Expenses:Shopping"


def blank_decision():
    """一份全新的空白决定（可变对象，调用方随意改）。"""
    return {k: (list(v) if isinstance(v, list) else v)
            for k, v in BLANK_DECISION.items()}


def overrides(data):
    """队列文件里的改判决定 `{条目 id: {...}}`；没有则空字典。"""
    ov = data.get("overrides") if isinstance(data, dict) else None
    return ov if isinstance(ov, dict) else {}


def learning_consumed(document, source_id, account, keywords):
    """A prior Apply already resolved this request, even if its rule was later edited."""
    return any(record.get("source_id") == source_id and record.get("account") == account
               and set(record["keywords"]) == set(keywords)
               for field in ("learned_rules", "skipped_rules")
               for record in document.get(field) or ())


def pending_balances(data):
    """尚未抄录的月末余额科目名。

    注意：留空是**允许**的（跳过该科目的对账），故此项为提示而非阻断
    条件——不要拿它去挡流程。银行结单类已由解析器自动生成，列在只读的
    auto_balances 节，不在此列。
    """
    out = []
    for acct, v in (data.get("balances") or {}).items():
        if v in ("", None, []):
            out.append(acct)
    return sorted(out)


def _clean(d):
    """决定里的空值一律视为没填（与 `close_month.generate_queue` 搬运既有
    决定的口径同一条：`v not in ("", None, [])`）。"""
    return {k: v for k, v in (d or {}).items() if v not in _EMPTY}


def has_decision(d):
    """这份决定有没有任何一项是用户填过的。"""
    return bool(_clean(d))


def has_purpose(decision):
    """Whether a decision contains an accounting choice, even if now invalid."""
    decision = decision or {}
    return (decision.get("durable") is not None or
            any(decision.get(key) for key in ("account", "transfer_account", "confirmed", "repayment",
                                             "external_purpose", "refund", "borrowing", "prepaid")))


def acquisition_intent(decision):
    decision = decision or {}
    return "prepaid" if decision.get("prepaid") else "durable" if decision.get("durable") is True else None


def _digest(obj):
    import json

    blob = json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def decisions_digest(data):
    """队列文件里**确认**那部分（条目决定 + 抄录余额）的内容摘要
    （stale 判据，F-78 ③）。

    并账（`close_month.stage_apply`）把它盖在月文件自动块的开标记上，
    月度状态机拿当前队列现算一遍比对——不等 = 「确认在上次入账之后有改动」。
    **为什么不用 mtime**：重提取会整文件重写队列（哪怕决定一个字也没变，
    `reconcile` 节也会刷新），纯 mtime 判会让「回到第 1 步看一眼再原样
    重跑」把入账标成过期——违背「只有改动才让下游过期」。

    口径：条目的 id/日期/商户/摘要/金额/科目/对方科目/reason/决定（空值
    剔除，键序无关）+ 抄录余额。改判另算（`overrides_digest`，归因文案
    不同）。**不含** `reconcile`（报告）、`auto_balances`（只读展示，内容
    取自提取产物，已由提取摘要覆盖）、`month`/`source`。
    """
    data = data if isinstance(data, dict) else {}
    items = []
    for it in data.get("items") or []:
        items.append({
            **{k: it.get(k) for k in ("id", "date", "payee", "narration",
                                      "amount", "account", "counter_account",
                                      "reason")},
            "decision": _clean(it.get("decision")),
            **({"description_group_basis": it["description_group_basis"]}
               if it.get("description_group_basis") else {}),
        })
    bal = {k: v for k, v in (data.get("balances") or {}).items()
           if v not in _EMPTY}
    payload={"items": items, "balances": bal}
    if data.get('balance_confirmations'):payload['balance_confirmations']=data['balance_confirmations']
    return _digest(payload)


def overrides_digest(data):
    """队列文件 `overrides` 节（改判）的内容摘要；口径同 `decisions_digest`。"""
    return _digest({k: _clean(v) for k, v in overrides(data).items()})


def prev_summary(kind, rec):
    ""









    rec = rec or {}
    d = (rec.get("decision") or {}) if kind == "decision" else rec
    if d.get("repayment"):
        value = d["repayment"]
        return {"repayment": {k: value[k] for k in ("mode", "liability_account", "interest_account") if value.get(k)}}
    if d.get("external_purpose"):
        return {"external_purpose": {k: d["external_purpose"][k] for k in ("account", "note") if d["external_purpose"].get(k)}}
    if d.get("prepaid"):
        return {"prepaid": {k: d["prepaid"][k] for k in ("expense_account", "start_month", "months")
                            if d["prepaid"].get(k)}}
    for key,target in (("refund","account"),("borrowing","liability_account")):
        if d.get(key):
            return {key:{k:d[key][k] for k in (target,"note") if d[key].get(k)}}
    t = str(d.get("transfer_account") or "").strip()
    if t:
        return {"transfer_account": t}
    a = str(d.get("account") or "").strip()
    if kind == "decision":
        if not a and d.get("durable") is True:
            a = _DURABLE_COST
        elif not a and d.get("durable") is False:
            a = _DURABLE_FALLBACK
        elif not a and d.get("confirmed") is True:
            # 「确认无误、维持原分类」：原来记的就是对方科目本身
            a = str(rec.get("counter_account") or "").strip()
    return {"account": a} if a else None


def moved_ids(prior, new_sources):
    """id 还在、却**换了一份账单**的那些（`{id}`）。

    只在跨文件同指纹的边缘出现：前一份账单被删掉，后一份里四要素全同的
    那笔让位成裸指纹，于是**同一个 id 指向了另一份账单上的另一笔交易**。
    决定不许跟着 id 跳到别的账单上去——那份决定是人对**那一笔**作出的。
    两边任一侧不知道来源（纪元前的队列、直接调用的测试）时不判。
    """
    old_src = (prior or {}).get("sources") or {}
    new_sources = new_sources or {}
    return {i for i, s in old_src.items()
            if s and new_sources.get(i) and new_sources[i] != s}


def reconcile(old, items, all_ids, prior=None, new_sources=None):
    """重提取的对账报告（**纯函数**；`close_month.generate_queue` 落盘）。

    参数：
      old      上一份队列文件（dict；首次提取为 {}）
      items    本次新生成、已搬运过既有决定的条目
      all_ids  本次**全部**交易的 id（`txn_ids` 整批发号的结果）——判
               「这一笔还在不在账单里」看它，不看 items（规则分好类的笔
               不进队列，但它还在）
      prior    `{"sources": {旧 id: 来源账单文件名}, "removed": [文件名],
               "replaced": [文件名]}`——由 `stage_extract` 在覆盖旧提取
               产物**之前**读出来。缺省（直接调用的测试）时原因一律 `changed`
      new_sources  `{本次 id: 来源账单文件名}`；与 prior 一起判「id 换了
               账单」（`moved_ids`），这种 id 上的旧决定/改判按作废报

    返回 `(报告, 存活的改判)`。报告形状见契约；存活的改判 = 旧 `overrides`
    里 id 仍在 `all_ids`（且没换账单）的那些——**失效的改判从队列文件里
    删掉**（F-79：结账前覆盖重算，失效决定不留副本，报告里只剩 id + 原因
    + 最小摘要）。

    四个桶：
      kept         上次有决定、这次 id 仍在队列里（决定已搬过来）
      invalidated  上次有决定、这次 id 不在任何一笔交易上了 → 决定作废，
                   带原因：removed（来源账单被删除）/ replaced（来源账单被
                   替换）/ changed（来源账单没动，但识别结果里这笔变了样，
                   例如解析器升级、跨文件同指纹让位）
      retired      上次有决定、这次 id 还在账单里但不进队列了（例如上次
                   学到的规则已经把它自动分好类）——无需重新确认
      new          这次队列里新出现的 id（上次的队列里没有），无决定
    改判（`overrides`）一并算：存活的计入 kept，失效的计入 invalidated。
    """
    prior = prior or {}
    sources = prior.get("sources") or {}
    removed = set(prior.get("removed") or ())
    replaced = set(prior.get("replaced") or ())
    new_sources = new_sources or {}
    moved = moved_ids(prior, new_sources) | set(prior.get('invalid_locators') or ())
    # 换了账单的 id 当作「旧的那笔已经不在」：它上面的决定作废、新卡算新增
    alive = set(all_ids) - moved
    old_items = [it for it in (old.get("items") or []) if it.get("id")]
    old_ids = {it["id"] for it in old_items} - moved
    new_ids = {it["id"] for it in items} - moved

    def reason_of(oid):
        src = sources.get(oid)
        if src and src in removed:
            return "removed", src
        if src and src in replaced:
            return "replaced", src
        return "changed", src or None

    kept = retired = 0
    invalid = []
    for it in old_items:
        if not has_decision(it.get("decision")):
            continue
        oid = it["id"]
        if oid in new_ids:
            kept += 1
        elif oid in alive:
            retired += 1
        else:
            why, src = reason_of(oid)
            invalid.append({"id": oid, "kind": "decision", "reason": why,
                            "source": src,
                            "prev": prev_summary("decision", it),
                            "successor": None,
                            "_date": it.get("date"),
                            "_amount": it.get("amount")})
    live_ov = {}
    for oid, rec in overrides(old).items():
        if oid in alive:
            live_ov[oid] = rec
            kept += 1
            continue
        why, src = reason_of(oid)
        invalid.append({"id": oid, "kind": "override", "reason": why,
                        "source": src, "prev": prev_summary("override", rec),
                        "successor": None, "_date": None, "_amount": None})

    fresh = [it for it in items if it["id"] not in old_ids
             and not has_decision(it.get("decision"))]
    # 「原来记为 X」挂到哪张新卡上（F-79 精修）：失效条目与新卡**同日同额
    # 且双向唯一**才认——宁可不挂也不挂错。只是提示，决定不搬
    by_key = {}
    for it in fresh:
        by_key.setdefault((it.get("date"), it.get("amount")), []).append(it["id"])
    claims = {}
    for r in invalid:
        if r["kind"] != "decision":
            continue
        cands = by_key.get((r["_date"], r["_amount"])) or []
        if len(cands) > 1 and r["source"]:
            # 同日同额不止一张新卡：同一份账单上的那张优先
            cands = [c for c in cands if new_sources.get(c) == r["source"]]
        if len(cands) == 1:
            claims.setdefault(cands[0], []).append(r)
    if new_sources:
        # 一张新卡被多条作废决定认领时，同账单的那条优先（跨文件同指纹的
        # 边缘：前一份删掉、后一份让位，两条旧决定都同日同额）
        for sid, rs in list(claims.items()):
            if len(rs) > 1:
                same = [r for r in rs if r["source"]
                        and r["source"] == new_sources.get(sid)]
                claims[sid] = same if len(same) == 1 else rs
    for sid, rs in claims.items():
        if len(rs) == 1:
            rs[0]["successor"] = sid
    for r in invalid:
        r.pop("_date", None)
        r.pop("_amount", None)

    by_reason = {k: 0 for k in RECONCILE_REASONS}
    for r in invalid:
        by_reason[r["reason"]] += 1
    report = {
        # 首次提取（之前没有队列）时为 false：没有可对的账，计数仅供参考
        "prior_queue": bool(old),
        "summary": {"kept": kept, "invalidated": len(invalid),
                    "new": len(fresh), "retired": retired},
        "by_reason": by_reason,
        "invalidated": invalid,
    }
    return report, live_ov


def reconcile_of(data):
    """队列文件里的对账节；没有（纪元前的队列、从未重提取）返回 None。"""
    rec = data.get("reconcile") if isinstance(data, dict) else None
    return rec if isinstance(rec, dict) else None


class Invalid(Exception):
    """请求内容不合法。field 指出是哪一项。"""

    def __init__(self, msg, field=None):
        self.field = field
        super().__init__(msg)


DURABLE_TERMS_FIELDS = ("durable_life_months", "durable_residual_rate", "durable_method")


def clean_durable_terms(decision, *, entry_id=None):
    """Validate request fields shared by an acquisition preview and a saved decision."""
    from core.domain.policy_rules import IMPLEMENTED

    def invalid(key, detail):
        return Invalid(detail, field=f"{entry_id}.{key}" if entry_id else key)

    terms = {key: decision[key] for key in DURABLE_TERMS_FIELDS if key in decision}
    life = terms.get("durable_life_months")
    if life is not None and (type(life) is not int or not 1 <= life <= 1200):
        raise invalid("durable_life_months", "折旧年限应为 1–1200 个月的整数")
    rate = terms.get("durable_residual_rate")
    if rate is not None:
        try:
            value = float(rate) if not isinstance(rate, bool) else -1
        except (TypeError, ValueError, OverflowError):
            value = -1
        if not 0 <= value <= 0.9:
            raise invalid("durable_residual_rate", "残值率应为 0–90%")
        terms["durable_residual_rate"] = value
    method = terms.get("durable_method")
    allowed = IMPLEMENTED["fixed_assets.method"]
    if method is not None and (not isinstance(method, str) or method not in allowed):
        raise invalid("durable_method", "请选择直线法或双倍余额递减法")
    return terms


BAL_RE = re.compile(r"^-?\d+(\.\d+)?\s+[A-Z][A-Z0-9]{1,}$")


DECISION_FIELDS = ("account", "durable", "durable_name", "add_rule",
                   "confirmed", "note",
                   # 逐件折旧口径（durable=true 时可选；缺省取政策默认）。
                   # 确认时定的口径随台账登记落 durables.yaml，属该件自始估计
                   *DURABLE_TERMS_FIELDS,

                   "transfer_account", "repayment", "external_purpose", "refund", "borrowing", "prepaid")


def check_decision(gid, dec):
    ""






    def field(name):
        # 队列那半边按 `<条目 id>.<字段>` 定位控件；改判那半边一笔一请求，
        # 没有 id 前缀（`gid=None`），前端拿裸字段名就够
        return f"{gid}.{name}" if gid else name

    transfer = str(dec.get("transfer_account") or "").strip()
    if not transfer:
        return
    if str(dec.get("account") or "").strip():
        raise Invalid(
            "同一笔不能既是收支又是划转：要记成自己账户间的划转，请先清掉"
            "类别；要记成收支，请清掉划转目标",
            field=field("transfer_account"))
    if dec.get("add_rule"):
        raise Invalid(
            "划转学不了规则——「以后碰到这些词都记成划转」学到的是一个资金"
            "账户，那不是分类判断。请去掉关键词，或改用收支类别",
            field=field("add_rule"))
    if dec.get("durable") is True:
        raise Invalid(
            "划转不是购入耐用品：钱只是从一个账户挪到另一个账户，没有取得"
            "任何资产。要登记耐用品请清掉划转目标",
            field=field("transfer_account"))


def with_accepted_rule(item, incoming):
    """Freeze the month-specific expense only after the user declines the asset."""
    rule = item.get("rule_classification")
    if not rule or incoming.get("account"):
        return incoming
    if item.get("reason") == "durable-confirm":
        if (incoming.get("durable") is not False or item.get("identity_recheck")
                or any(incoming.get(k) for k in ("transfer_account", "repayment", "external_purpose",
                                                 "refund", "borrowing", "prepaid"))):
            return incoming
    elif incoming.get("confirmed") is not True:
        return incoming
    return {**incoming, "account": rule["account"]}


def merge_business_decision(gid,previous,incoming):
    """One explicit new intent supersedes old incompatible intent, never two."""
    from core.domain import durable_fx

    incoming = {key: value for key, value in incoming.items() if key != durable_fx.FIELD}
    intents=('account','transfer_account','repayment','external_purpose','refund','borrowing','prepaid')
    selected=[key for key in intents if incoming.get(key)]
    if incoming.get('durable') is True:selected.append('durable')
    if len(selected)>1:
        raise Invalid('同一笔请只选择一种业务处理方式',field=f'{gid}.{selected[-1]}')
    result=dict(previous or {})
    if selected:
        chosen=selected[0]
        for key in intents:
            if key!=chosen:
                if key in BLANK_DECISION:
                    result[key]=blank_decision()[key]
                else:
                    result.pop(key, None)
        if chosen!='durable':
            for key in list(result):
                if key == 'durable' or (key.startswith('durable_')
                                       and not (key == durable_fx.FIELD and chosen == 'prepaid')):
                    result.pop(key,None)
            result['durable_name']=''
            if chosen == 'prepaid' and not (previous or {}).get('prepaid'):
                result[durable_fx.FIELD] = {"basis": durable_fx.TRANSACTION_DATE}
        elif result.get('durable') is not True:
            result[durable_fx.FIELD] = {"basis": durable_fx.TRANSACTION_DATE}
        result['confirmed']=None
        if chosen != 'account' or str(incoming.get("account") or "").startswith(("Assets:", "Liabilities:")):
            result['add_rule']=[]
    result.update(incoming)
    if result.get('durable') is not True and not result.get('prepaid'):
        result.pop(durable_fx.FIELD, None)
    return {**blank_decision(),**result}


def format_block_stamp(extract_digest, decisions_digest, overrides_digest, *, investment=None):
    """并账戳（盖在自动块开标记行尾）。识别结果摘要取不到时写 `-`。"""
    funding = f" investment:{investment}" if investment else ""
    return (f" [extract:{extract_digest or '-'} decisions:{decisions_digest}"
            f" overrides:{overrides_digest}{funding}]")
