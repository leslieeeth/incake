"""审核队列的读写逻辑（路由只做薄转发）。

读写的是**同一个** `review/<月>.yaml`——CLI 与页面共用，结账时归档进
reports/<月>/ 作审计痕迹。
所以这里有三条不可让步的纪律：

1. **富化字段一律旁路派生，绝不写回 YAML**（中文科目名、金额数值、商户
   元数据…）。写回去会污染审计文件，而且 `generate_queue` 下次重跑就丢。
2. **只覆盖 `items[].decision` 的六个字段**。前端有 bug 也不能改坏 id /
   date / payee / counter_account / auto_balances。
3. **落盘必须与 `close_month.generate_queue` 逐字节同构**：它用的是
   `Path.write_text(..., encoding="utf-8")`（默认换行转换，Windows 上产出
   CRLF）。这里若改用 `newline="\\n"`，CLI 与页面每交替一次就是整文件 diff。

乐观锁用 `sha256(文件字节)[:16]` 而不是 mtime：Windows/NTFS 的文件时间戳
更新粒度受系统时钟节拍限制（可达 ~15ms），两次写在同一节拍内会拿到相同
mtime，锁就静默失效了。内容哈希无粒度问题，且对「内容没变」天然幂等。
"""

import re
from functools import wraps
from pathlib import Path

from core.application import saved_review
from core.contracts import queue_identity
from core.contracts.operation_paths import queue_path
from core.domain import queue_business, review_decisions
from core.application.extracted_transactions import raw_transactions
from core.review_catalog import decision_catalog
from core.domain.review_decisions import BAL_RE, Invalid, check_decision as _check_decision, merge_business_decision
from core.review_query import (
    _read_scoped, account_names, allowed_accounts, allowed_transfer_accounts, extracted_txns, read_queue,
)



class Conflict(Exception):
    """rev 不匹配——文件在本次编辑期间被改过（CLI 重跑或另一个标签页）。"""


class RefundConflict(Exception):
    """A source/capacity conflict is distinct from the queue revision lock."""

    def __init__(self, detail, field, code):
        super().__init__(detail)
        self.field, self.code = field, code


def _serialized_write(fn):
    @wraps(fn)
    def locked(root, *args, **kwargs):
        queries = kwargs['queries']
        from core.application.corrections import guard_closed
        with kwargs["files"].write_scope(root):
            month=args[0] if args else kwargs.get('month')
            if isinstance(month,str):
                operation=None
                if fn.__name__=='patch_decisions':
                    operation=dict(type='queue_decisions',month=month,queue_revision=args[1] if len(args)>1 else kwargs.get('rev'),
                                   decisions=args[2] if len(args)>2 else kwargs.get('decisions'))
                elif fn.__name__=='put_balances':
                    operation=dict(type='queue_balances',month=month,queue_revision=args[1] if len(args)>1 else kwargs.get('rev'),
                                   balances=args[2] if len(args)>2 else kwargs.get('balances'))
                elif fn.__name__ in ('set_override','clear_override'):
                    from core.application.corrections import bill_suggestion
                    operation=lambda:bill_suggestion(root,month,args[1] if len(args)>1 else kwargs.get('tid'),
                            args[2] if len(args)>2 else kwargs.get('values'),undo=fn.__name__=='clear_override', queries=queries)
                if isinstance(operation,dict) and operation.get('queue_revision') is None:
                    operation['queue_revision']=saved_review.revision_for(root,month)
                guard_closed(root,[month],operation,queries=queries)
            return fn(root, *args, **kwargs)
    return locked



def write_document(path, doc, *, writer=None, files):
    files.write(path, doc, writer=writer)
    from core.refund_scope import invalidate_read_scope
    invalidate_read_scope()


def _load_doc_checked(root, month, rev, *, files):
    qp = queue_path(Path(root), month)
    if not files.exists(qp):
        raise Invalid(f"{month} 的审核队列还不存在，请先运行提取")
    cur = saved_review.revision_for(root, month)
    if rev is not None and rev != cur:
        raise Conflict(cur)
    return qp, files.read_fresh(qp)



def _review_keywords(values, field):
    from config import rules as R

    if values is None:
        return []
    if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
        raise Invalid("请填写关键词列表", field=field)
    # A cleared input means "this payment only". Empty slots between
    # keywords do not change the group submitted by the correction editor.
    filled = [value for value in values if value.strip()]
    try:
        return R.clean_keywords(filled) if filled else []
    except R.RuleError as exc:
        raise Invalid(str(exc), field=field) from None


def _learning_changed(previous, current):
    return (set(previous.get("add_rule") or ()) != set(current.get("add_rule") or ())
            or previous.get("account") != current.get("account"))


def _guard_learning(root, month, doc, transactions, rows, tid, keywords, target, field):
    from config import rules as R
    from core.queue_projection import pending_learning

    pending = pending_learning(month, doc, transactions, rows, exclude_id=tid)
    try:
        R.guard_review_learning(root, keywords, account=target, month=month, pending=pending,
                                direction=R.transaction_direction(transactions.get(tid)))
    except R.RuleError as exc:
        raise Invalid(str(exc), field=field) from None
    # Only a fresh instruction can retry a previously consumed request.
    # An unrelated note or override must not re-arm an edited/deleted rule.
    for kind in ("learned_rules", "skipped_rules"):
        if doc.get(kind):
            doc[kind] = [row for row in doc[kind] if not (
                row.get("source_id") == tid and row.get("account") == target
                and set(row["keywords"]) == set(keywords))]


@_serialized_write
def patch_decisions(root, month, rev, decisions, *, files, queries, include_classified=False):
    return _patch_decisions_locked(root, month, rev, decisions, files=files, queries=queries,
                                   include_classified=include_classified)


@_read_scoped
def _patch_decisions_locked(root, month, rev, decisions, *, files, queries, include_classified=False,
                            transfer_bridge=None):
    ""















    root = Path(root)
    qp, doc = _load_doc_checked(root, month, rev, files=files)
    from core import approved_financial_facts
    try:approved_financial_facts.guard_write(root,month,decisions or {}, read_approved=queries.correction_facts.approved_document)
    except ValueError as exc:raise Invalid(str(exc),field='approved_purpose') from None
    ok = allowed_accounts(root)
    from core.domain import decision_rules as decision_model
    from core.queue_projection import project
    before_projection = project(root, month, doc, business_ids=tuple(decisions or {}),
                                policy_files=queries.report_files.policy_files,source_files=queries.correction_facts)
    txn_map = dict(zip(queue_identity.txn_ids(before_projection["txns"]),before_projection["txns"]))
    validation_items = {it.get("id"):it for it in before_projection["doc"].get("items") or []}
    stored_ids={it.get("id") for it in doc.get("items") or []}
    for gid in decisions or {}:
        if gid not in stored_ids and gid in validation_items:
            original=dict(validation_items[gid])
            original.pop("covered_by",None);original.pop("rule_classification",None)
            # Original source scan is authoritative; a derived rule result is
            # materialized only if the user explicitly accepts or changes it.
            source_item=before_projection.get("source_items",{}).get(gid,original)
            doc.setdefault("items",[]).append(source_item)
    previous_by_id = {it.get("id"):it for it in doc.get("items") or []}

    clean, cleared = {}, set()
    for gid, d in (decisions or {}).items():
        if (validation_items.get(gid) or {}).get("covered_by"):
            raise Invalid("这张凭证已与主笔关联，请到主笔修改或撤销关联",field=f"{gid}.covered_by")
        if d is None:
            clean[gid] = review_decisions.blank_decision()
            cleared.add(gid)
            continue
        if not isinstance(d, dict):
            raise Invalid("decision 必须是对象，或 null（撤销这一笔的决定）",
                          field=gid)
        c = {}
        if "transfer_account" in d:
            t = (d["transfer_account"] or "").strip()
            unchanged_legacy = t and t == ((previous_by_id.get(gid) or {}).get("decision") or {}).get("transfer_account") and t.startswith("Liabilities:")
            if t and t not in allowed_transfer_accounts(root,policy_files=queries.report_files.policy_files) and not unchanged_legacy:
                raise Invalid(
                    f"划转目标不在可选的资金账户范围（可能已停用、已删除或"
                    f"不存在）：{t}", field=f"{gid}.transfer_account")
            c["transfer_account"] = t
        for key in ("repayment", "external_purpose", "refund", "borrowing", "prepaid"):
            if key in d:
                if d[key] is not None and not isinstance(d[key], dict):
                    raise Invalid("请选择完整的记账性质", field=f"{gid}.{key}")
                c[key] = d[key]
        if "account" in d:
            a = d["account"] or ""
            if not isinstance(a, str):
                raise Invalid("请选择有效科目", field=f"{gid}.account")
            a = a.strip()
            if a and a not in ok and not a.startswith(("Assets:", "Liabilities:")):
                raise Invalid(f"科目不在可选范围（可能已销户或不存在）：{a}",
                              field=f"{gid}.account")
            c["account"] = a
        if "durable" in d:
            if d["durable"] not in (True, False, None):
                raise Invalid("durable 只能是 true/false/null",
                              field=f"{gid}.durable")
            c["durable"] = d["durable"]
        if "confirmed" in d:
            # false 无意义：未确认就是 null。写 false 会让 is_resolved 判定歧义
            if d["confirmed"] not in (True, None):
                raise Invalid("confirmed 只能是 true 或 null",
                              field=f"{gid}.confirmed")
            c["confirmed"] = d["confirmed"]
        if "durable_name" in d:
            c["durable_name"] = str(d["durable_name"] or "")[:60]
        c.update(review_decisions.clean_durable_terms(d, entry_id=gid))
        if "note" in d:
            c["note"] = str(d["note"] or "")
        if "add_rule" in d:
            c["add_rule"] = _review_keywords(d["add_rule"], f"{gid}.add_rule")
        clean[gid] = c

    # Every link sees the complete proposed batch, including withdrawals and
    # same-month original category changes, independent of request order.
    from copy import deepcopy
    old_decisions = {it.get("id"): deepcopy(it.get("decision") or {}) for it in doc.get("items") or []}
    old_overrides=deepcopy(review_decisions.overrides(doc))
    for it in doc.get("items") or []:
        gid = it.get("id")
        if gid in clean:
            c = clean[gid]
            facts = validation_items.get(gid) or it
            clean[gid] = review_decisions.with_accepted_rule(facts, c)
            it["decision"] = (review_decisions.blank_decision() if gid in cleared else
                              merge_business_decision(gid,it.get('decision'),clean[gid]))
            if any(clean[gid].get(k) for k in ('account','transfer_account','repayment','external_purpose','refund','borrowing','prepaid','confirmed','durable')):
                it['business_edit']=True
                if facts.get("rule_classification") or facts.get("source_classified"):
                    it["source_classified"] = True
                # An explicit business decision replaces prior category/transfer
                # overrides. Notes survive; original events remain in audit.
                old_override=(doc.get('overrides') or {}).get(gid)
                if old_override is not None and transfer_bridge is None:
                    kept={k:v for k,v in old_override.items() if k=='note'}
                    if kept:doc['overrides'][gid]=kept
                    else:doc['overrides'].pop(gid,None)
    # Normalizing refund objects and adding audit snapshots below must not
    # mutate the immutable batch used by the request's shared source cache.
    model_rows = decision_catalog(root, month=month, doc=deepcopy(doc), memoize_refunds=True, refund_files=queries.refund_files)
    touched = set()
    for it in doc.get("items") or []:
        gid = it.get("id")
        c = clean.get(gid)
        if c is None:
            continue
        # 老版本登记没有来源 id。覆盖决定前保留旧台账行作为冲突证据；
        # 下次 apply 必须明确拒绝猜测删除，不保留/复活旧决定或在 PATCH 改账。
        previous = old_decisions[gid]
        facts = validation_items.get(gid) or it
        if gid in cleared:
            # 撤销：整份换成空白模板，**不 update**——留着上一份决定里那些
            # 不在模板里的键（逐件折旧口径）等于撤了一半
            it["decision"] = review_decisions.blank_decision()
            it.pop("refund_original_snapshot", None)
            it.pop("description_group_basis", None)
        else:
            dec = dict(it.get("decision") or {})
            _check_decision(gid, dec)
            if dec.get("add_rule") and _learning_changed(previous, dec):
                target = decision_model.rule_learning_target({**facts, "decision": dec})
                _guard_learning(root, month, doc, txn_map, model_rows, gid, dec["add_rule"],
                                target, f"{gid}.add_rule")
            try:
                decision_model.guard_override({**it,"decision":dec}, review_decisions.overrides(doc).get(gid))
                decision_model.guard_description_group(it, txn_map.get(gid), review_decisions.overrides(doc).get(gid))
                kind, normalized = decision_model.validate({**facts,"decision":dec}, model_rows,
                    allow_legacy=not ("transfer_account" in c and c["transfer_account"] != previous.get("transfer_account")),
                    allow_unpriced_durable=True,
                    txn=txn_map.get(gid))
            except decision_model.DecisionError as e:
                if e.code in ("stale", "refund_source_stale", "refund_exceeds_original", "refund_capacity_conflict"):
                    code = ("refund_capacity_conflict" if e.code in ("refund_exceeds_original", "refund_capacity_conflict")
                            else "refund_source_stale")
                    raise RefundConflict(str(e), f"decisions.{gid}.refund.original", code) from None
                raise Invalid(str(e), field=f"{gid}.{e.field}") from None
            if kind in ("repayment", "external_purpose", "refund", "borrowing", "prepaid"):
                dec[kind] = normalized
            it["decision"] = dec
            basis = decision_model.description_group_basis(txn_map.get(gid))
            if basis is not None:
                it["description_group_basis"] = basis
            if kind == "refund" and normalized.get("original"):
                result = decision_model.resolve_refund({**facts,"decision":dec}, normalized["original"], model_rows, txn_map.get(gid))
                it["refund_original_snapshot"] = {"original": result["original"], "summary": result["summary"]}
            else:
                it.pop("refund_original_snapshot", None)
        prior_override=old_overrides.get(gid)
        current_override=review_decisions.overrides(doc).get(gid)
        if ((review_decisions.has_decision(previous) and previous!=it['decision']) or prior_override!=current_override):
            from core.periods import calendar_period
            doc.setdefault('decision_changes',[]).append(dict(entry_id=gid,before=deepcopy(previous),
                after=deepcopy(it['decision']),previous_override=deepcopy(prior_override),
                current_override=deepcopy(current_override),recorded_on=calendar_period(month)['today']))
        if (it.get("reason") == "durable-confirm"
                and previous.get("durable") is True):
            from core.domain.accounting_policy import make_id

            old_item = {**it, "decision": previous}
            identity = queue_business.durable_registration(old_item)
            old_id = make_id(identity["name"], identity["date"],
                                      identity["cost"])
            for row in queries.report_files.ledger_assets(root):
                if (not row.get("source_item") and row.get("id") == old_id
                        and all(str(row.get(k)) == str(v)
                                for k, v in identity.items())):
                    pending = doc.setdefault("retired_durables", [])
                    if row not in pending:
                        pending.append(row)
        touched.add(gid)

    missing = set(clean) - touched
    if missing:
        raise Invalid(f"队列里没有这些条目：{sorted(missing)[:3]}")

    # A selection refers to a physical card row in this month's current
    # evidence. Check the complete proposed batch before writing any decision.
    selected = {gid for gid, choice in clean.items() if (choice.get("repayment") or {}).get("card_entry_id")}
    if selected:
        proposed = project(root, month, doc, policy_files=queries.report_files.policy_files,
                           source_files=queries.correction_facts)
        matched = proposed.get("reciprocal_transfers", {})
        for gid in selected:
            if not matched.get(gid, {}).get("card_payment"):
                raise Invalid("该到账流水已变化、尚未确认还款来源或有重复选择，请重新核对。",
                              field=f"{gid}.repayment.card_entry_id")

    if transfer_bridge is not None:
        intents = doc.setdefault('transfer_bridges', [])
        for intent in intents:
            if any(leg.get('locator') in touched for leg in intent['legs']):
                intent['superseded'] = True
        intents.append(transfer_bridge)
    write_document(qp, doc, files=files)
    # The write scope still owns the ledger; start a fresh read epoch from
    # committed bytes for the client, independent of all pre-write projections.
    from core.contracts import request_memo
    with request_memo.fresh(), request_memo.scope():
        view = read_queue(root, month, queries=queries, include_classified=include_classified)
    incomplete = any(row.get("code") == "n26_transfer_link_conflict" for row in view.get("correction_notices", ()))
    return {
        "rev": view["rev"],
        **({} if incomplete else {"queue_view": "classified" if include_classified else "review"}),
        "resolved": {g["id"]:g["resolved"] for g in view["groups"] if g["id"] in touched},
        "queue": view,
        "rule_effects": view["rule_effects"],
        "cleared": sorted(cleared),
        # 该月已并过账时，改队列（含撤销）要重跑 apply 才落到账本上——
        # 界面据此给「要重新并账」的提示，而不是让用户以为已经改完了
        "needs_reapply": queries.month_reads.block_filled(root, month),
        "counts": {
            "unresolved": view["counts"]["unresolved"],
            "pending_valuation": view["counts"]["pending_valuation"],
            "pending_balances": len(review_decisions.pending_balances(doc)),
        },
    }


@_serialized_write
def put_balances(root, month, rev, balances, *, files, queries, balance_view=False, snapshot_currencies=None):
    """只覆写 balances 节；items 与 auto_balances 绝不触碰。"""
    root = Path(root)
    qp, doc = _load_doc_checked(root, month, rev, files=files)
    cur = doc.get("balances") or {}
    previous=dict(cur)
    from core import balance_verification

    parsed_amounts = {}
    for acct, v in (balances or {}).items():
        if acct not in cur:
            raise Invalid(f"不在抄录清单里的科目：{acct}", field=acct)
        if v is not None and not isinstance(v,(str,list)):
            raise Invalid('请使用带币种的文字余额，未提供时留空。',field=acct)
        if isinstance(v,list) and any(not isinstance(one,str) for one in v):
            raise Invalid('多币种余额请逐项填写带币种的文字。',field=acct)
        vals = v if isinstance(v, list) else [v]
        try:parsed_amounts[acct] = balance_verification.amounts(v)
        except ValueError as exc:raise Invalid(str(exc),field=acct) from exc
        for one in vals:
            s = (one or "").strip()
            if s and not BAL_RE.match(s):
                raise Invalid(f"余额格式应为「金额 币种」，如 1234.56 CNY：{one}",
                              field=acct)
        # 留空是允许的——跳过该科目对账，不是错误
        cur[acct] = ([s.strip() for s in vals if (s or "").strip()]
                     if isinstance(v, list) else (v or "").strip())
    doc["balances"] = cur
    phase = queries.month_reads.calendar_period(month)
    balance_verification.confirm(month, doc, parsed_amounts, previous, phase=phase,
                                 snapshot_currencies=snapshot_currencies)
    write_document(qp, doc, files=files)
    extra = {}
    if balance_view and rev:
        doc, committed_rev = files.read_fresh(qp, with_revision=True)
        rows = [dict(account=account, value=doc["balances"][account],
                     verification=balance_verification.verification(root, month, doc, account,
                         find_archive=queries.month_reads.formal_archive, phase=phase))
                for account in parsed_amounts]
        extra["balance_view"] = dict(month=month, base_rev=rev, rev=committed_rev, rows=rows)
    else:
        committed_rev = saved_review.revision_for(root, month)
    pending = review_decisions.pending_balances(doc)
    return {"rev": committed_rev, "pending_balances": pending, "counts": {"pending_balances": len(pending)}, **extra}


# ── 改判决定（overrides）────────────────────────────────────────
#
# schema 与语义见 `core/queue.py` 的 OVERRIDE_FIELDS 一节。这里只管落盘：
# 与 items/balances 共用同一个文件、同一套原子写法，**绝不触碰**
# items / balances / auto_balances 三节。


@_serialized_write
def set_override(root, month, tid, values, allowed=None, *, files, queries):
    ""





    root = Path(root)
    from core import approved_financial_facts
    protected=tid in approved_financial_facts.records_for(root,month, read_approved=queries.correction_facts.approved_document)
    try:approved_financial_facts.guard_write(root,month,[tid],note_values=values, read_approved=queries.correction_facts.approved_document)
    except ValueError as exc:raise Invalid(str(exc),field='approved_purpose') from None
    qp = queue_path(root, month)
    if not files.exists(qp):
        raise Invalid(f"{month} 还没有审核队列文件，改判决定无处落盘："
                      "这一笔不是账单提取进来的，改不了", field="id")
    doc = files.read_fresh(qp)

    clean = {}
    if "account" in values:
        a = (values["account"] or "").strip()
        ok = allowed_accounts(root) if allowed is None else allowed
        if a and a not in ok:
            raise Invalid(f"类别不在可选范围（可能已销户或不存在）：{a}",
                          field="category")
        clean["account"] = a
    if "transfer_account" in values:


        t = (values["transfer_account"] or "").strip()
        if t and t not in allowed_transfer_accounts(root,policy_files=queries.report_files.policy_files):
            raise Invalid(
                f"划转目标不在可选的资金账户范围（可能已停用、已删除或"
                f"不存在）：{t}", field="transfer_account")
        clean["transfer_account"] = t
    if "note" in values:
        clean["note"] = str(values["note"] or "")
    if "add_rule" in values:
        clean["add_rule"] = _review_keywords(values["add_rule"], "add_rule")
    if "prev_account" in values:



        clean["prev_account"] = str(values["prev_account"] or "")
    if "decided_on" in values:
        clean["decided_on"] = str(values["decided_on"] or "")

    ov = dict(review_decisions.overrides(doc))
    rec = {**(ov.get(tid) or {}), **clean}
    from core.domain import decision_rules as decision_model
    qitem = next((it for it in doc.get("items") or [] if it.get("id") == tid), {})
    transactions = raw_transactions(root, month, mode_of=queries.report_files.policy_files.matching_mode,
                                    source_reads=queries.source_reads)
    transaction = transactions.get(tid)
    if rec.get("add_rule") and _learning_changed(ov.get(tid) or {}, rec):
        facts = decision_model.item_of(transaction) if transaction is not None else {}
        target = rec.get("account") or decision_model.rule_learning_target(qitem) or facts.get("counter_account")
        rows = decision_catalog(root, month=month, doc=doc, refund_files=queries.refund_files)
        _guard_learning(root, month, doc, transactions, rows, tid, rec["add_rule"], target, "add_rule")
    try:
        decision_model.guard_override(qitem, rec)
        decision_model.guard_description_group(qitem, transaction, rec)
        if rec.get("transfer_account"):
            item = decision_model.item_of(transaction) if transaction is not None else {}
            item["decision"] = {"transfer_account":rec["transfer_account"],"add_rule":rec.get("add_rule")}
            decision_model.validate(item, decision_catalog(root, refund_files=queries.refund_files), allow_legacy=False, txn=transaction)
    except decision_model.DecisionError as exc:
        raise Invalid(str(exc), field=exc.field) from None
    # 改判的互斥闸与确认卡那半边同一条（`_check_decision`）：一笔钱要么是
    # 收支要么是划转，划转学不了规则。判的是**合并后**的记录——改判也是
    # 增量覆盖，只看本次载荷永远看不出冲突
    _check_decision(None, {"account": rec.get("account"),
                           "transfer_account": rec.get("transfer_account"),
                           "add_rule": rec.get("add_rule")})
    # 空改判（改回原样）不留空壳：整条摘掉，文件回到没有 overrides 节的样子。
    # `decided_on` 与 `prev_account` 都是**留痕**不是决定——只剩它们俩的
    # 记录等于「什么也没改」，留着会让 overrides_pending 报一条假的待生效
    from core.matching_rules import cash_of
    cash=cash_of(root) if 'note' in rec else frozenset()
    noncash_note=('note' in rec and transaction is not None and not any(
        p.account in cash and p.units and getattr(p.units,'number',0) for p in transaction.postings))
    if not ((protected or noncash_note) and 'note' in rec) and not any(v for k, v in rec.items()
               if k not in ("decided_on", "prev_account", "description_group_basis")):
        ov.pop(tid, None)
    else:
        basis = decision_model.description_group_basis(transaction)
        if basis is not None:
            rec["description_group_basis"] = basis
        ov[tid] = rec
    if ov:
        doc["overrides"] = ov
    else:
        doc.pop("overrides", None)
    write_document(qp, doc, files=files)
    return ov.get(tid, {})


@_serialized_write
def clear_override(root, month, tid, *, files, queries):
    ""










    root = Path(root)
    from core import approved_financial_facts
    try:approved_financial_facts.guard_write(root,month,[tid], read_approved=queries.correction_facts.approved_document)
    except ValueError as exc:raise Invalid(str(exc),field='approved_purpose') from None
    qp = queue_path(root, month)
    if not files.exists(qp):
        raise Invalid(f"{month} 还没有审核队列文件，没有改判可撤销", field="id")
    doc = files.read_fresh(qp)
    ov = dict(review_decisions.overrides(doc))
    existed = tid in ov
    ov.pop(tid, None)
    if ov:
        doc["overrides"] = ov
    else:
        doc.pop("overrides", None)
    write_document(qp, doc, files=files)
    return {"cleared": existed}


# ── 账面余额对照 ────────────────────────────────────────────────

def book_balances(root, month, *, load_ledger, month_reads, policy_files, source_reads, read_queue_document=saved_review.saved_queue):
    ""


















    import datetime
    from collections import defaultdict
    from decimal import Decimal

    root = Path(root)
    from core.journal.core.data import Transaction

    # 月份原语与**按根现读的**币种表走 core/engines（此前
    # `from report_common import ...` 是 core→scripts 倒挂：core 反过来依赖
    # 外壳的 sys.path 拼装才能 import）。
    from core.contracts.period import month_last_day
    # 报表原语走 core（此前从 scripts/export_reports 反向引入，是 core→scripts
    # 倒挂）；实现只有一份，口径不会与三大表分叉。
    from core.report_model import account_balances

    ccys = set(policy_files.currencies(root))
    me = month_last_day(month)
    first = me.replace(day=1)

    entries = load_ledger(root).entries




    opening = account_balances(entries, me + datetime.timedelta(days=1), ccys)




    applied = month_reads.month_in_main(root, month)

    # 当月已提取但尚未并账的流水（已并账时为空，避免双计）
    flow = defaultdict(lambda: defaultdict(Decimal))
    dropped = defaultdict(set)
    for e in ([] if applied else extracted_txns(root,month,mode_of=policy_files.matching_mode, source_reads=source_reads)):
        if not isinstance(e, Transaction):
            continue
        for p in e.postings:
            # extracted 是 parse 未 book 的：两腿式分录的第二腿金额是 MISSING
            # 哨兵（不是 None）。跳过它是对的——待抄余额的都是钱包/银行类科目，
            # 恒为带显式金额的那一腿。
            if p.units is None or not hasattr(p.units, "currency"):
                continue
            c = p.units.currency
            if c in ccys:
                flow[p.account][c] += p.units.number
            else:
                # 坑 18：非法币头寸会被报表静默丢弃，这里显式告知
                dropped[p.account].add(c)

    # 月文件自动块之外的手工分录——账面与结单对不上时的常见成因
    manual_outside = month_reads.manual_accounts(root, month)

    doc = read_queue_document(root, month)
    out = {}
    for acct in (doc.get("balances") or {}):
        book = {}
        for c in ccys:
            v = Decimal(opening.get(acct, {}).get(c, 0)) + flow[acct][c]
            if v:
                book[c] = float(v)
        out[acct] = {
            "book": book,
            "dropped_ccys": sorted(dropped.get(acct, ())),
            "manual_outside_block": acct in manual_outside,
        }
    return out


# ── 规则预览 ────────────────────────────────────────────────────

def rule_preview(root, month, keywords, account, exclude_id=None, *, queries):
    ""




    from config import rules as R
    from core import matching_rules as matching
    from core.domain import decision_rules as decision_model
    from core.queue_projection import _rules, pending_learning

    kws = _review_keywords(keywords, "keywords")

    def no_match(conflict=None, *, pending=False):
        result = dict(total=0, taken_by_higher=0, taken_by_same_earlier=0, effective=0,
                      duplicate_rule=bool(conflict), disabled_duplicate=False, samples=[])
        if conflict:
            result["disabled_duplicate"] = conflict["kind"] == "disabled"
            if conflict["kind"] == "future":
                result["future_duplicate"] = conflict["effective_from"]
            if conflict["account"] != account:
                result["conflicting_account"] = conflict["account"]
            if pending:
                result["pending_duplicate"] = True
        return result

    if not kws or not isinstance(account, str) or not account:
        return no_match()
    try:
        R.guard_learning(kws)
    except R.RuleError as exc:
        raise Invalid(str(exc), field="keywords") from None
    persisted = R.load_rules(R.rules_path(root), include_disabled=True, include_generic=True)
    if conflict := R.learning_conflict(persisted, kws, account, month):
        return no_match(conflict)

    txns = extracted_txns(root, month,mode_of=queries.report_files.policy_files.matching_mode, source_reads=queries.source_reads)
    txn_map = dict(zip(queue_identity.txn_ids(txns),txns))
    doc = saved_review.saved_queue(root,month)
    items = {i.get("id"):i for i in doc.get("items") or []}
    model_rows = decision_catalog(root, month=month, doc=doc, refund_files=queries.refund_files)
    pending = pending_learning(month, doc, txn_map, model_rows, exclude_id=exclude_id)
    if conflict := R.learning_conflict(pending, kws, account, month):
        return no_match(conflict, pending=True)
    existing = _rules(root, month, doc, txn_map, model_rows, exclude_id=exclude_id)
    proposed = {"keywords":kws,"account":account,"priority":0}
    names = account_names(Path(root))

    total = taken_high = taken_same = effective = 0
    samples = []
    # id 与队列同一份编号（去塌陷 v2）：exclude_id 是队列条目的 id，可能带
    # `#n` 后缀——按裸指纹比会把同指纹的另一笔一起排除掉，预览数字偏小
    for tid, e in zip(queue_identity.txn_ids(txns), txns):
        if exclude_id and tid == exclude_id:
            continue
        narration, payee = (e.meta or {}).get("display_narration") or e.narration or "", e.payee or ""
        if not any(k in narration or k in payee for k in kws):
            continue
        total += 1
        # 新规则 priority 默认 0 且追加在文件末尾 → 同级既有命中者先胜
        direction = R.transaction_direction(e)
        cur = R.match_detail(narration, payee, existing, direction=direction)
        facts = decision_model.item_of(e)
        facts.update(id=tid,reason=(items.get(tid) or {}).get("reason"),decision={})
        context = decision_model.context(facts,e)
        chosen = R.match_detail(narration,payee,[*existing,proposed],direction=direction)
        protected = review_decisions.has_decision((items.get(tid) or {}).get("decision")) or review_decisions.has_decision(review_decisions.overrides(doc).get(tid))
        saved=(items.get(tid) or {}).get("decision") or {}
        override=review_decisions.overrides(doc).get(tid) or {}
        retained=(override.get("account") or override.get("transfer_account")
                  or saved.get("account") or saved.get("transfer_account")
                  or (saved.get("external_purpose") or {}).get("account")
                  or (saved.get("refund") or {}).get("account")
                  or (saved.get("borrowing") or {}).get("liability_account")
                  or (saved.get("repayment") or {}).get("liability_account"))
        current_account=retained if protected and retained else cur["account"] or facts["counter_account"]
        status = "would_change"
        blocked = None
        if protected:
            status = "protected_decision"
        else:
            try:
                R.guard_learning(kws, account=account, direction=direction)
                if (e.meta or {}).get("wallet_match") == "group_equivalent":
                    status = "unsupported_source"
                decision_model.validate({**facts,"decision":{"account":account}},model_rows,txn=e)
            except R.RuleError as exc:
                status = "invalid_direction" if exc.field == "direction" else "unsupported_source"
            except decision_model.DecisionError as exc:
                status = "invalid_direction" if exc.code in ("wrong_direction","wrong_category_direction") else "unsupported_source"
            if status == "would_change":
                if chosen["rule_index"] != len(existing):
                    status = "blocked_higher" if cur["priority"] > 0 else "blocked_earlier"
                    blocked = cur
                elif account == (cur["account"] or facts["counter_account"]):
                    status = "unchanged"
        would = status == "would_change"
        effective += int(would)
        taken_high += int(status == "blocked_higher")
        taken_same += int(status == "blocked_earlier")
        if len(samples) < 8:
            samples.append({
                "id": tid, "date": e.date.isoformat(),
                "payee": payee, "narration": e.narration or "",
                "display_narration": narration,
                "account": context["source_account"],
                "account_cn": names.get(context["source_account"],"—"),
                "amount": str(matching.cash_leg(e).units.number) if matching.cash_leg(e) is not None else None,
                "currency": context["currency"], "direction": context["direction"],
                "status": status,
                "would_change": would,
                "current_account": current_account,
                "current_cn": names.get(current_account, "—"),
                "target_account": account,"target_cn":names.get(account,"—"),
                "blocked_by": None if blocked is None else {
                    "account": blocked["account"],
                    "account_cn": names.get(blocked["account"], "—"),
                    "priority": blocked["priority"],
                    "keyword": blocked["keyword"],
                },
            })
    return {"total": total, "taken_by_higher": taken_high,
            "taken_by_same_earlier": taken_same, "effective": effective,
            "duplicate_rule": False, "disabled_duplicate": False, "samples": samples}
