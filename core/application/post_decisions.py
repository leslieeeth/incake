"""Apply reviewed decisions to posted transactions and their owned rule/register effects."""
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
from core.journal.core.amount import Amount
from core import matching_rules as matching
from core.application.ports.apply_writer import PostingDecisionFiles
from core.contracts import queue_identity
from core.domain import merchant_rules as R, queue_business, review_decisions
from core.domain.accounting_policy import make_id
from core.contracts.errors import CloseError
from core.review_catalog import decision_catalog

NOTE_META = "note"
DURABLE_COST = "Assets:FixedAssets:Cost"


@dataclass
class DecisionEffects:
    new_rules: list = field(default_factory=list)
    durable_postings: dict = field(default_factory=dict)
    transfer_ids: set = field(default_factory=set)
    legacy_durable_ids: set = field(default_factory=set)


def apply_override(e, ov, *, say):
    ""
















    acct = ((ov.get("transfer_account") or "").strip()
            or (ov.get("account") or "").strip())
    if acct:
        legs = [p for p in e.postings
                if p.account.startswith(("Expenses:", "Income:"))]
        if len(legs) == 1:
            e = e._replace(postings=[
                p._replace(account=acct) if p is legs[0] else p
                for p in e.postings])
            if (ov.get("transfer_account") or "").strip():
                e = e._replace(tags=frozenset(
                    set(e.tags or ()) | {matching.TRANSFER_TAG}))
        else:
            say(f"！改判跳过（收支腿不唯一，共 {len(legs)} 条）："
                f"{e.date} {e.payee or ''} {e.narration or ''}")
    note = (ov.get("note") or "").strip()
    if "note" in ov:
        e = e._replace(meta={**(e.meta or {}), NOTE_META: note})
    return e


def apply_decisions(root, month, txns, *, files: PostingDecisionFiles, writer, say, debug, now=datetime.now, refund_files):
    from core.contracts import request_memo
    from core import approved_financial_facts

    # One locked read phase validates the whole proposed posting. Its reads
    # cannot be reused after durable cards, rules or the journal are written.
    with request_memo.fresh(), request_memo.scope():
        out, unresolved, data, effects = _prepare_decisions(root, month, txns, files=files, say=say,
                                                           refund_files=refund_files)
    if unresolved:
        # Projection callers may inspect the proposed legs. No rules or cards
        # belong to an incomplete proposal, and the month writer must refuse it.
        return out, unresolved
    _store_effects(files, month, data, effects, writer=writer, say=say, debug=debug, now=now)
    for offset, asset in effects.durable_postings.items():
        txn = out[offset]
        out[offset] = txn._replace(meta={**(txn.meta or {}), "durable_id": asset["id"]})
    return approved_financial_facts.reconcile(root,month,out, read_approved=refund_files.approved_document), unresolved


def _prepare_decisions(root, month, txns, *, files, say, refund_files):
    """按队列改写分录；追加 rules.yaml / durables.yaml；返回 (改写后条目, 未决数)

    id 走 `queue_identity.txn_ids(txns)`（去塌陷 v2），与 `scan_items` 同一份编号：
    同指纹的两笔各自对应队列里各自的条目，各自的决定各自生效。此前两边都用
    裸指纹，`decisions` 这个 dict 会把同 id 的条目塌陷成最后一条，而循环里
    每一笔又都读到那同一条——两笔交易共用一份决定，另一份人工决定静默作废。
    """
    data = files.read_queue(required=True)
    from core.queue_projection import project
    projected = project(root, month, data, fallback_txns=txns,policy_files=refund_files.policy_files, source_files=refund_files)
    data = projected["doc"]
    txns = projected["txns"]
    if projected.get("pending_bridge_receipts"):
        raise CloseError("N26 账单里还有可能重复的中转收付。请在余额核对中关联已有凭证，或确认其他用途。")
    reciprocal = projected.get("reciprocal_transfers", {})
    decisions = {it["id"]: it for it in data.get("items", [])}
    overrides = review_decisions.overrides(data)
    from core.domain import decision_rules as decision_model
    txns = list(txns)
    model_rows = decision_catalog(root, month=month, doc=data, memoize_refunds=True, refund_files=refund_files)
    model_txns = dict(zip(queue_identity.txn_ids(txns), txns))
    from core import approved_financial_facts
    from core.domain import durable_fx, prepayments, transfer_bridges
    from core.source_membership import members
    approved=model_rows.approved_records
    bridge_locators = transfer_bridges.live_legs(data)
    source_path = root / "ledger" / f"extracted-{month}.bean"
    original_sources = {id(t):s for s,t in matching.with_sources(txns,
        matching.extracted_sources(source_path) if source_path.is_file() else [])}
    # Preflight the whole batch before registering durables, learning rules or
    # writing any ledger output. A stored bad decision stays visible to fix.
    from core.application.month_qualification import check_review
    review = check_review(data, rows=model_rows, txns=model_txns)
    kinds = review.decision_kinds
    if review.rechecks:
        review.require_confirmed()
    for tid, item in decisions.items():
        if kinds[tid] is not None:
            continue
        problem = decision_model.issue(item, model_rows, model_txns.get(tid), overrides.get(tid))
        if problem:
            raise CloseError(problem["detail"], debug=f"{tid}.{problem['field']}")
    for tid, override in overrides.items():
        if tid in approved:continue
        try:
            decision_model.guard_description_group({}, model_txns.get(tid), override)
        except decision_model.DecisionError as exc:
            raise CloseError(str(exc), debug=f"{tid}.{exc.field}") from None
        if not override.get("transfer_account"):
            continue
        original = model_txns.get(tid)
        if original is None:
            raise CloseError("改判缺少原始资金事实，请回确认卡重新核对")
        original_item = decision_model.item_of(original)
        original_item["decision"] = {"transfer_account":override["transfer_account"],"add_rule":override.get("add_rule")}
        problem = decision_model.issue(original_item, model_rows, original)
        if problem:
            raise CloseError(problem["detail"], debug=f"{tid}.{problem['field']}")
    effects = DecisionEffects()
    out = []

    def learn_from_override(final_e, tid, ov):
        """改判也学规则（B2③）：与确认卡的 `decision.add_rule` 并列的一半。

        学的科目取**这一笔最终的收支腿**——不是 `ov["account"]`：改判可能
        只填了关键词而没改科目（「就这么记，以后都这样」），那时最终科目
        是队列决定或规则原本给的那个。收支腿不唯一（组合分录）时不学，
        与 `apply_override` 的同一条取舍：宁可不学也不猜哪条腿。
        """
        if not (ov and ov.get("add_rule")):
            return
        keywords = R.safe_rule({"keywords": ov["add_rule"]})["keywords"]
        if not keywords:
            return
        if (ov.get("transfer_account") or "").strip():
            # 划转学不了规则（与队列决定那半边同一条，见下方 rule_target）
            return
        legs = [p for p in final_e.postings
                if p.account.startswith(("Expenses:", "Income:"))]
        if len(legs) != 1:
            say(f"！改判学规则跳过（收支腿不唯一，共 {len(legs)} 条）：{tid}")
            return
        direction = R.transaction_direction(final_e)
        if not R.direction_allows({"account": legs[0].account}, direction):
            return
        if review_decisions.learning_consumed(data, tid, legs[0].account, keywords):
            return
        effects.new_rules.append({
            "keywords": [str(k) for k in keywords],
            "account": legs[0].account,
            "direction": direction,
            "effective_from": month,
            "learned_from": tid,
        })

    for tid, e in zip(queue_identity.txn_ids(txns), txns):
        pair = reciprocal.get(tid)
        if pair and pair["primary"] != tid:
            continue
        if original_sources.get(id(e)):
            e = e._replace(meta={**(e.meta or {}), "source_file":original_sources[id(e)]})
        if pair:
            other = model_txns[pair["other"]]
            bridge_receipt = pair.get('bridge_receipt')
            round_name = 'n26_bridge_receipt' if bridge_receipt else 'transfer'
            merged, = matching.apply_plan(
                [(None, e), (None, other)], [{**pair, "primary": e, "duplicates": [other]}],
                queue_flag=False, round_name=round_name)
            if bridge_receipt:
                # Also retain the posted voucher's original source membership.
                # The second source is an explicit receipt, not a queue alias.
                from core.source_membership import attach, without_members
                e = attach(merged[1], members(e)) if members(e) else without_members(merged[1])
            else:
                e = merged[1]
            if pair.get("statement_target"):
                e = e._replace(meta={**e.meta, "wise_topup_pair": True})
        owned_metadata = {"user_counter_account", "wise_funding_asset_currency", prepayments.META,
                          "durable_id", "fa_id"}
        if owned_metadata.intersection(e.meta or {}):
            e = e._replace(meta={key: value for key, value in e.meta.items() if key not in owned_metadata})
        legacy = not members(e)
        ov = overrides.get(tid)
        base = queue_identity.base_id(tid)
        if ov is None and legacy and base not in bridge_locators:
            ov = overrides.get(base)
        if tid in approved:
            final=approved_financial_facts.apply_source_record(e,approved[tid])
            if ov and 'note' in ov:final=final._replace(meta={**final.meta,NOTE_META:str(ov['note'] or '')})
            out.append(final)
            continue
        it = decisions.get(tid)
        if it is None and legacy and tid != base and base not in bridge_locators:
            # 纪元前生成的队列里塌陷组只有裸指纹条目（且 dict 只留最后一条）。
            # 带 #n 的交易回落到裸指纹条目 = 逐字节复现旧的塌陷行为，比
            # 「找不到就当没决定」强：后者会让已经做过的人工决定静默失效，
            # 且连未决计数都不涨（book 闸放行）。重跑一次 extract 之后队列
            # 就带 #n 了，这条回落自然不再触发。
            base_item = decisions.get(queue_identity.base_id(tid))


            if base_item and not any(decision_model.counter_alias_targets(base_item.get("decision"), model_rows)):
                it = base_item
        if it is None:
            # 没有队列条目（规则已经分好类的那些）——改判仍然要落
            final = apply_override(e, ov, say=say) if ov else e
            learn_from_override(final, tid, ov)
            out.append(final)
            continue
        d = it.get("decision", {}) or {}
        reason = it.get("reason")
        target = None
        transfer = str(d.get(matching.TRANSFER_FIELD) or "").strip()
        if ov and str(ov.get(matching.TRANSFER_FIELD) or "").strip():
            transfer = str(ov[matching.TRANSFER_FIELD]).strip()
        if pair and pair.get("statement_target"):
            transfer = pair["statement_target"]
        tags = set(e.tags or ())



        kind = kinds[tid] if tid in kinds else queue_business.decision_kind(it, model_rows, e, ov)
        if kind in ("repayment", "external_purpose", "refund", "borrowing"):
            e = decision_model.apply_special(e, it, model_rows)
            effects.transfer_ids.add(tid)  # all explicitly non-capital decisions retire auto registration
            tags = set(e.tags or ())
        elif transfer:
            effects.transfer_ids.add(tid)
            if reason == "durable-confirm" and d.get("durable") is True:
                prior = queue_business.durable_registration(it)
                effects.legacy_durable_ids.add(make_id(
                    prior["name"], prior["date"], prior["cost"]))
            target = transfer
            tags.discard("confirmation-needed")
            tags.discard("durable")
            tags.add(matching.TRANSFER_TAG)
            if transfer.startswith("Liabilities:"):
                e = e._replace(meta={**(e.meta or {}), "legacy_liability_transfer":True})
        elif kind == "account":
            target = d["account"].strip()
            tags.discard("confirmation-needed")
            tags.discard("durable")
        elif kind in ("durable", "prepaid"):
            if kind == "durable":
                basis = decision_model.durable_purchase(it, model_rows, e)
                effects.durable_postings[len(out)] = _registered_purchase(it, basis, month, tid, members(e))
                tags.add("durable")
            else:
                basis, terms = decision_model.prepaid_purchase(it, model_rows, e)
                receipt = prepayments.encode(terms, basis, month, tid, durable_fx.recorded_quotes(d))
                e = e._replace(meta={**e.meta, prepayments.META: receipt})
                tags.discard("durable")
                tags.add(prepayments.PURCHASE_TAG)
            if kind == "prepaid" or reason != "durable-confirm":
                effects.transfer_ids.add(tid)  # Retire only this transaction's prior learned rule.
            target = basis["account"]
            if basis.get("fx_components"):
                e = _capitalize_funded_purchase(e, it["counter_account"], basis)
            elif kind == "prepaid" or basis.get("fx_rate") is not None:
                counter = it["counter_account"]
                rate = basis.get("fx_rate")
                e = e._replace(postings=[
                    p._replace(units=Amount(basis["cost"], basis["currency"])) if p.account == counter else
                    p._replace(price=Amount(rate, basis["currency"])) if rate is not None else p
                    for p in e.postings
                ])
            tags.discard("confirmation-needed")
        elif kind == "expense":
            target = decision_model.rule_learning_target(it)
            tags.discard("confirmation-needed")
            tags.discard("durable")
        elif kind == "confirmed":
            tags.discard("confirmation-needed")
        elif kind == "rule":
            target = it["rule_classification"]["account"]
            tags.discard("confirmation-needed")
        elif kind is None and tid not in kinds:
            raise CloseError("同一来源的重复交易尚未确认，请重新核对。")

        if target:
            counter = it["counter_account"]
            e = e._replace(postings=[
                p._replace(account=target) if p.account == counter else p
                for p in e.postings
            ])
            if kind == "account" and target.startswith(("Assets:", "Liabilities:")):
                e = e._replace(meta={**(e.meta or {}), "user_counter_account": target})
            from core.wise_funding import META
            if META in (e.meta or {}):
                e = e._replace(meta={**e.meta,'wise_funding_purchase_account':target})
        # 学规则与「改没改科目」解耦（B1 断点①）。从前这一段包在
        # `if target:` 里，于是**「确认无误 + 以后都这么记」静默失效**：
        # 用户在确认卡上勾了「维持原分类」并填了关键词，`target` 是 None
        # （不需要改科目），整段被跳过，规则一条也没学到，而界面显示
        # 这一笔已处理完毕——下个月同一家商户照样进待确认队列。
        # `confirmed:true` 时学的是**这笔现有的对手科目**，即
        # 「以后碰到这些关键词，就照它现在这样记」。
        rule_target = (decision_model.rule_learning_target(it)
                       if kind in ("account", "expense", "confirmed") else None)
        if transfer or kind in ("durable", "repayment", "external_purpose", "refund", "borrowing", "prepaid"):
            # 划转学不了规则——学到的会是一个资金账户，而规则库是
            # 「商户关键词 → 收支科目」的表。写入端已经拒了这个组合
            # （`queue_api._check_decision`），这里是第二道闸：存量队列文件
            # 里可能躺着加闸之前写下的 `transfer_account + add_rule`
            rule_target = None
        rule_keywords = R.safe_rule({"keywords": d.get("add_rule") or []})["keywords"]
        direction = R.transaction_direction(e)
        if rule_target and rule_keywords and R.direction_allows({"account":rule_target}, direction):
            if not review_decisions.learning_consumed(data, tid, rule_target, rule_keywords):
                effects.new_rules.append({
                "keywords": [str(k) for k in rule_keywords],
                "account": rule_target,
                "direction": direction,


                "effective_from": month,
                "learned_from": tid,
                })
        if tags != set(e.tags or ()):
            e = e._replace(tags=frozenset(tags))
        # 改判**后作用**：队列决定先落（那是入账前的判断），改判再覆盖
        # （那是入账后的判断）。反过来的话，重跑并账会用旧决定盖掉改判
        # ——正是「旧值复活」那个雷。
        # 划转改判已在耐用品/规则副作用之前执行，余下只消费批注。
        final_ov = ({**ov, "transfer_account": "", "account": ""}
                    if ov and ov.get("transfer_account") else ov)
        final = apply_override(e, final_ov, say=say) if final_ov else e
        learn_from_override(final, tid, ov)
        out.append(final)

    return out, review.unresolved, data, effects


def _store_effects(files, month, data, effects, *, writer, say, debug, now):
    registered = files.read_durables()
    purchases = list(effects.durable_postings.values())
    by_item = {row["source_item"]: row for row in purchases}
    by_members = {tuple(row["source_members"]): row for row in purchases if "source_members" in row}
    if len(by_item) != len(purchases) or len(by_members) != sum("source_members" in row for row in purchases):
        raise CloseError("固定资产购置来源重复，无法安全登记。")

    retired = data.get("retired_durables") or []
    unowned_conflicts = (effects.legacy_durable_ids | {row.get("id") for row in retired}
                         | {make_id(r["name"], r["date"], r["cost"]) for r in purchases})
    matched = set()
    retained = set()
    kept = []
    for row in registered:
        owned = row.get("source_month") == month and row.get("source_item")
        if not owned:
            if not row.get("source_item") and row["id"] in unowned_conflicts:
                raise CloseError("旧耐用品登记缺少可证明的来源身份，请先核对台账。")
            kept.append(row)
            continue

        recorded_members = row.get("source_members")
        if recorded_members is not None and (not isinstance(recorded_members, list) or not recorded_members
                                             or any(not isinstance(member, str) or not member for member in recorded_members)
                                             or recorded_members != sorted(set(recorded_members))):
            raise CloseError("已有固定资产的来源身份无法核实，请先核对台账。")
        desired = (by_members.get(tuple(recorded_members)) if recorded_members
                   else by_item.get(row["source_item"]))
        original = row.get("source_registration")
        if desired is not None:
            owner = desired["source_item"]
            if owner in matched:
                raise CloseError("同一购置对应多条固定资产登记，请先核对台账。")
            matched.add(owner)
            desired["id"] = desired["source_registration"]["id"] = row["id"]
            linked_row = {**row, "source_item": owner} if row["source_item"] != owner else row
            if original == desired["source_registration"]:
                kept.append(linked_row)
                retained.add(owner)
                continue
            if original is None and (str(row.get("date")), Decimal(str(row["cost"])), row.get("currency")) == (
                    desired["date"], Decimal(str(desired["cost"])), desired["currency"]):
                kept.append(linked_row)
                retained.add(owner)
                continue

        # A changed or removed decision cannot silently discard manual estimates.
        current = {key: value for key, value in row.items()
                   if key not in ("source_month", "source_item", "source_members", "source_registration")}
        if current != original:
            raise CloseError("耐用品自动登记已被修改或缺少登记快照，无法安全撤回；请先核对台账")

    new_durables = [row for row in purchases if row["source_item"] not in retained]
    final_ids = Counter(row["id"] for row in [*kept, *new_durables])
    if any(final_ids[row["id"]] != 1 for row in purchases):
        raise CloseError("固定资产编号与已有登记冲突，请先核对台账。")

    files.publish(retained_durables=kept, replace_durables=kept != registered,
                  retired_durables=retired, new_durables=new_durables,
                  new_rules=effects.new_rules, transfer_ids=effects.transfer_ids,
                  writer=writer, say=say, debug=debug, now=now)


def _registered_purchase(item, basis, month, tid, members):
    registered = queue_business.durable_registration(item, basis)
    owner = sha256("|".join((month, *(members or (tid,)))).encode()).hexdigest()[:16]
    registered["id"] = f"fa-{registered['date']}-{owner}"
    return {**registered, "source_month": month, "source_item": tid,
            **({"source_members": list(members)} if members else {}),
            "source_registration": dict(registered)}


def _capitalize_funded_purchase(txn, counter, basis):
    """Keep each real debit and fee in its native currency and replace principal only."""
    base = basis["currency"]
    cost = basis["cost"]
    # Write the full cost without rounding. The normal minor-unit precision
    # on whole prices also lets Beancount load repeating source-rate ratios.
    if cost.as_tuple().exponent > -2:
        cost = cost.quantize(Decimal("0.01"))
    rates = {item["currency"]: item["rate"] for item in basis["fx_components"] if item["currency"] != base}
    postings = []
    capitalized = False
    for posting in txn.postings:
        if posting.account == counter:
            if not capitalized:
                postings.append(posting._replace(units=Amount(cost, base)))
                capitalized = True
            continue
        rate = rates.get(posting.units.currency)
        postings.append(posting._replace(price=Amount(rate, base)) if rate is not None else posting)
    return txn._replace(postings=postings, meta={**txn.meta, 'wise_funding_asset_currency': base})
