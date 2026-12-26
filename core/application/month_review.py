"""Build and publish review evidence for a named ledger and period."""
import json
from pathlib import Path

import yaml

from core import matching_rules as matching
from core.source_input_changes import input_changes
from core.contracts import operation_paths
from core.application import saved_review
from core.contracts import queue_identity
from core.contracts.month_files import enrich_report_path, matching_report_path
from core.domain.source_diagnostics import alipayhk_summary, enrichment_summary, window_notice
from core.domain import queue_business, review_decisions
from core.accounting_audit import BALANCE_EXCLUDE, LEGACY_LIABILITIES, covered, snapshot_targets
from core.contracts.period import month_last_day
from core.application.month_inputs import is_api_snapshot, parse_extracted
from core.contracts.errors import CloseError

BALANCE_EXTRA_PREFIXES = LEGACY_LIABILITIES


def scan_items(txns):
    """Shared source scanner; projection and normal extraction use one model."""
    return queue_business.scan_items(txns)


def balance_placeholders(root, month=None, *, policy_files):
    ""
    from core.application import account_booking as booking
    accounts = booking.list_accounts(root)
    cash = matching.cash_of(root)
    snapshots = snapshot_targets(policy_files.optional_projection(root))
    cutoff = month_last_day(month).isoformat() if month else None
    out = {}
    for e in accounts:
        account, currencies = e["account"], e["currencies"]
        if cutoff and e["date"] > cutoff:
            continue
        if e.get("closed") and (not cutoff or e["closed_date"] <= cutoff):
            continue
        if not covered(account, cash, BALANCE_EXCLUDE, level=e.get("cn_l1"), snapshots=snapshots):
            continue
        out[account] = "" if len(currencies) == 1 else []
    return out


def queue_path(root, month):
    return operation_paths.queue_path(root, month)


def generate_queue(root, month, txns, auto_bals=None, sections=(), prior=None, *, lock, review_files,
                   identity_review=None, observed_on=None):
    with lock(root):
        return _generate_queue_locked(root, month, txns, auto_bals, sections, prior,
                                      identity_review=identity_review, observed_on=observed_on, review_files=review_files)


def _generate_queue_locked(root, month, txns, auto_bals=None, sections=(), prior=None, *, review_files, identity_review=None, observed_on=None):
    ""


















    qp = queue_path(root, month)
    old = {}
    old_bal = {}
    old_ov = {}
    data = {}
    if review_files.exists(qp):
        data = review_files.read_fresh(qp)
        if identity_review is not None:
            from core.source_identity_publish import remap_review
            data = remap_review(data, identity_review)
        old = {it["id"]: it.get("decision", {}) for it in data.get("items", [])}
        old_bal = data.get("balances", {}) or {}
        # 改判决定必须像 balances 一样跨重跑保留：items 是每次重新扫出来的
        # （scan_items 只挑待决项），改判却常常落在**没进队列**的那些笔上，
        # 重新生成时若不搬过来，用户改过的类别会随下一次提取静默复原。
        old_ov = review_decisions.overrides(data)
    review_txns = txns
    if identity_review is not None and identity_review.recheck:
        review_txns = [txn._replace(tags=frozenset(set(txn.tags or ()) | {"confirmation-needed"}))
                       if tid in identity_review.recheck else txn
                       for tid, txn in zip(queue_identity.txn_ids(txns), txns)]
    items = scan_items(review_txns)
    all_ids = queue_identity.txn_ids(txns)
    if not sections and data.get('transfer_bridges'):
        # Compatibility callers may pass only the parsed month transactions.
        sections = matching.extracted_sources(root / 'ledger' / f'extracted-{month}.bean')
    # 本次每个 id 出自哪份账单（`sections` 是提取产物的分节头）——与 prior
    # 里的旧来源一比，就知道哪些 id「换了账单」（`queue.moved_ids`）
    new_sources = {tid: s or None for tid, (s, _e) in zip(
        all_ids, matching.with_sources(txns, sections or ()))}
    if identity_review is not None and prior:
        # Exact v2 membership proved this carry independently of the file name.
        prior = {**prior, "sources": {**prior.get("sources", {}),
                 **{identifier: new_sources[identifier]
                    for identifier in identity_review.aliases.values() if identifier in new_sources}}}
    from core.domain import transfer_bridges
    bridges = data.get('transfer_bridges') or []
    invalid_locators, managed = set(), set()
    if bridges:
        by_id = dict(zip(all_ids, txns, strict=True))
        for intent in bridges:
            if intent.get('superseded'):
                continue
            for leg in intent['legs']:
                tid = leg.get('locator')
                if tid is None:
                    continue
                managed.add(tid)
                current = by_id.get(tid)
                captured = leg['basis']
                replaced = not captured['members'] and captured['source'] in ((prior or {}).get('replaced') or ())
                if replaced or not transfer_bridges.matches(leg, current, new_sources.get(tid)):
                    basis = transfer_bridges.basis(current, new_sources.get(tid)) if current is not None else None
                    if (identity_review is not None and tid in identity_review.aliases.values() and basis
                            and basis['members'] and basis['version'] == captured['version']
                            and (basis['members'] == captured['members'] or
                                 not captured['members'] and basis['source'] == captured['source'])):
                        # Proven native identity, or a legacy occurrence promoted
                        # by the existing source reconciliation. Keep its prior basis.
                        leg.setdefault('original_basis', captured)
                        leg['basis'] = basis
                    else:
                        leg['locator'] = None
                        if transfer_bridges.same_decision(old.get(tid) or {}, intent['bridge']['account']):
                            invalid_locators.add(tid)
                            leg['invalidated_decision'] = old[tid]
                            if tid in old_ov:
                                leg['invalidated_override'] = old_ov[tid]
        if invalid_locators:
            prior = {**(prior or {}), 'invalid_locators': sorted(invalid_locators)}
    moved = review_decisions.moved_ids(prior, new_sources) | invalid_locators
    # New descriptions or learned rules can make a transaction cease to need a
    # new confirmation. They cannot retire a human decision about the same
    # transaction and source: that decision is also the provenance of a saved
    # same-month refund reference. Keep the original item for every channel.
    present = {it["id"] for it in items}
    old_items = {it["id"]: it for it in data.get("items") or []}
    for tid, txn in zip(all_ids, txns):
        if tid in present or tid in moved or not review_decisions.has_decision(old.get(tid)):
            continue
        previous = old_items[tid]
        from core import decision_model
        retained = {**previous, **decision_model.item_of(txn), "payee":txn.payee or "", "narration":txn.narration or "",
                    "decision":review_decisions.blank_decision()}
        if identity_review is not None:
            retained.pop("identity_recheck", None)
        # Keep the pre-decision counter only for refund provenance. The live
        # counter_account must describe the freshly extracted transaction;
        # apply_decisions uses it to identify the leg to replace.
        audit_counter = (previous.get("refund_basis_counter_account")
                         or previous.get("counter_account"))
        if audit_counter and audit_counter != retained.get("counter_account"):
            retained["refund_basis_counter_account"] = audit_counter
        items.append(retained)
    for it in items:
        if identity_review is not None and it["id"] in identity_review.recheck:
            it["identity_recheck"] = True
        if it["id"] in moved:
            # 跨文件同指纹的边缘：这个 id 现在指的是**另一份账单上的另一笔**，
            # 旧决定是人对原来那一笔作出的，不跟着 id 跳过去（报告里记作废）
            continue
        # 精确 id 优先；带 #n 的条目在纪元前的队列里找不到时回落到裸指纹
        # （那时塌陷组共用一条），与 apply_decisions 的回落同一口径。
        # 回落只认**纪元前**的队列：旧队列里这个指纹已经有过 `#k` 条目，就
        # 说明它是去塌陷之后生成的，新冒出来的 `#n` 是新的一笔（例如又来了
        # 一份含同指纹交易的账单），不许借走裸指纹那一笔的决定
        prev = old.get(it["id"])
        base = queue_identity.base_id(it["id"])
        if (identity_review is None and prev is None and it["id"] != base and base not in managed
                and not any(k.startswith(base + "#") for k in old)):
            prev = old.get(base)
        if prev:
            it["decision"] = dict(prev)
            audit = old_items.get(it["id"]) or old_items.get(base) or {}
            if audit.get("source_classified"):
                it["source_classified"] = True
            if it["id"] in old_items and audit.get("business_edit") and review_decisions.has_decision(prev):
                it["business_edit"] = True
            audit_counter = (audit.get("refund_basis_counter_account")
                             or audit.get("counter_account"))
            if (review_decisions.has_decision(prev) and audit_counter
                    and audit_counter != it.get("counter_account")):
                it["refund_basis_counter_account"] = audit_counter
            if audit.get("description_group_basis"):
                it["description_group_basis"] = dict(audit["description_group_basis"])
    if observed_on is None:
        from core.periods import calendar_period
        observed_on = calendar_period(month)["today"]
    from core.n26_reconciliation import statement_balance
    n26_accounts = {b.account for b in auto_bals or [] if statement_balance(b)}
    auto_view = {}
    for b in auto_bals or []:
        if statement_balance(b):
            continue
        note = ("（调用时刻读数，不入账；期末按流水推导）"
                if is_api_snapshot(b, sections) else "")
        observed_day = observed_on if is_api_snapshot(b, sections) else str(b.date)
        auto_view.setdefault(b.account, []).append(f"{b.amount.number} {b.amount.currency} @ {observed_day}{note}")
    balances = balance_placeholders(root, month, policy_files=review_files.policy_files)
    for acct in set(auto_view) | n26_accounts:
        balances.pop(acct, None)
    for k, v in old_bal.items():
        if v not in ("", None, []) and k in balances:
            balances[k] = v
    rec, live_ov = review_decisions.reconcile(data, items, all_ids, prior, new_sources)
    doc = {
        "month": month,
        "source": f"ledger/extracted-{month}.bean",
        "items": items,
        "balances": balances,
        "auto_balances": auto_view,
    }
    if n26_accounts:
        from core.n26_link_records import document
        from core.contracts.source_evidence import digest
        doc["n26_statement_present"] = True
        if choices := document(root, month)["choices"]:
            doc["n26_transfer_links_revision"] = digest(choices)
    # 没有改判就**不写这个键**——既有队列文件因此逐字节不变。失效的改判
    # （id 已不在任何一笔交易上）不搬：它们只剩报告里的一行
    for field in ('balance_confirmations','balance_withdrawals','balance_changes','decision_changes','transfer_bridges'):
        if field in data:doc[field]=data[field]
    if live_ov:
        doc["overrides"] = live_ov
    if data.get("retired_durables"):
        doc["retired_durables"] = data["retired_durables"]
    for field in ("learned_rules", "skipped_rules"):
        if data.get(field):
            doc[field] = data[field]
    if identity_review is not None and identity_review.held:
        doc["identity_holds"] = list(identity_review.held)
    doc["reconcile"] = rec
    review_files.stage_queue(root, month, doc)
    return items


def reconcile_line(root, month, *, say):
    """「保留 N 条确认，M 条因账单变动需重新确认，新增 K 条」（阶段行）。

    首次提取（之前没有队列）不打——没有可对的账。M>0 时另起一行细节，
    按原因分列。读的是刚落盘的 `reconcile` 节，不另算一遍。
    """
    rec = review_decisions.reconcile_of(saved_review.saved_queue(root, month))
    if not rec or not rec.get("prior_queue"):
        return
    s = rec.get("summary") or {}
    say(f"保留 {s.get('kept', 0)} 条确认，{s.get('invalidated', 0)} 条因账单"
        f"变动需重新确认，新增 {s.get('new', 0)} 条"
        + (f"，{s['retired']} 条已无需确认" if s.get("retired") else ""))
    br = rec.get("by_reason") or {}
    parts = [f"{label} {br[k]} 条" for k, label in
             (("removed", "账单被删除"), ("replaced", "账单被替换"),
              ("changed", "识别结果变动")) if br.get(k)]
    if parts:
        say("·· 需重新确认的来由：" + "、".join(parts))


def prior_extract_state(root, month, extracted, *, debug, month_reads, policy_files, source_reads):
    """**覆盖之前**的旧提取产物里读出对账要用的「上一次」：
    `{sources: {条目 id: 来源账单文件名}, removed: [...], replaced: [...]}`。

    必须在 `import.py extract` 覆盖产物之前调——之后旧的那份就没了（F-79：
    结账前不留版本）。来源归属与入队用的是同一条链（`merge_extracted` →
    `txn_ids`），账单增删替换的判据是 `core.month_state.input_changes`
    （输入快照的内容比对；纪元前的产物退回事实序号时钟）。读不了就返回
    空表——对账照做，原因一律按 `changed` 报，不阻断提取。
    """
    out = {"sources": {}, "removed": [], "replaced": []}
    p = Path(extracted)
    if not p.exists():
        return out
    try:
        chg = input_changes(root, month, p, is_closed=month_reads.is_closed, source_reads=source_reads)
        out["removed"], out["replaced"] = chg["removed"], chg["replaced"]
        res = matching.merge_extracted(root,month,p,parse_extracted(p),mode=policy_files.matching_mode(root), source_reads=source_reads)
        src_of = {id(e): s for s, e in matching.with_sources(
            res["txns"], matching.extracted_sources(p))}
        out["sources"] = {tid: src_of.get(id(e)) or None for tid, e in
                          zip(queue_identity.txn_ids(res["txns"]), res["txns"])}
    except Exception as exc:                      # noqa: BLE001 见文档串
        debug(f"上一次提取产物读取失败（对账原因按 changed 报）：{exc}")
    return out


def unresolved_count(root, month, *, refund_files):
    """未决项数。判定在 core/queue.py——与前端审核队列页同一份实现。"""
    from core.review_query import unresolved_count as count_unresolved
    return count_unresolved(saved_review.saved_queue(root,month),root=root,refund_files=refund_files)


def write_matching_report(root, month, folds=None, window=None, preserved_summary=None, *, diagnose, review_files, say, debug):
    """跨源体检（P3）：`core.matching.findings()` 落盘
    `review/<月>-matching.yaml`（原子写：`.part` → `os.replace`）。

    `summary.clean` 为真时也写——"检查过且干净"本身是证据，不是留白。
    **失配不阻断流程**：提取阶段账本往往还没并账，`bill_only` 大量存在是
    常态（`findings()` 的 `summary.attention` 口径已经把这点算了进去：
    未并账时不计入），这里只打一行摘要，供人工在并账前先扫一眼。

    `folds`：本次提取的折叠结果（`matching.merge_extracted()` 的返回值）。
    给了就把三道折叠的计数与**没折成的那些**写进 `summary.folds`——对账面
    要能回答「划转的对面账单进来了没有」「哪一对冲正没认出来」，光靠提取
    时打的那几行 stdout 是留不住的（跑完就没了，而这份报告随结账归档）。
    不给（既有调用方/测试）时整节不出现，文件逐字节与从前相同。
    """
    report = diagnose(root, month)
    for key in ("folds", "window"):
        if key in (preserved_summary or {}):
            report["summary"][key] = preserved_summary[key]
    if folds is not None:
        report["summary"]["folds"] = {
            "serial_merged": len(folds.get("merges") or []),
            "serial_skipped": list(folds.get("skipped") or []),
            "reversal_pairs": [
                {"account": p["account"], "amount": p["amount"],
                 "date": p["marked"].date.isoformat(),
                 "narration": p["marked"].narration or p["marked"].payee or ""}
                for p in (folds.get("reversals") or [])],
            "reversal_skipped": list(folds.get("reversal_skipped") or []),
            "transfer_merged": [
                {"account": m["account"], "target": m["target"],
                 "sources": list(m["sources"]),
                 "date": m["primary"].date.isoformat()}
                for m in (folds.get("transfer_merges") or [])],
            "transfer_skipped": list(folds.get("transfer_skipped") or []),
        }
    if window:


        report["summary"]["window"] = [
            {k: w[k] for k in ("name", "kept_txns", "other_month_txns",
                               "other_month_by_month", "other_month_records",
                               "notice")}
            for w in window]
    path = review_files.write_matching(root, month, report)
    if report["summary"]["clean"]:
        say("跨源体检 ✓ 全部对上")
    else:
        n = report["summary"]["attention"]
        say(f"跨源体检 ✗ {n} 处待核对")
        debug(f"跨源体检报告 → {path.relative_to(root).as_posix()}")
    return path


def read_alipayhk_report(path):
    text = Path(path).read_text(encoding="utf-8") if Path(path).is_file() else ""
    report = json.loads(text) if text.strip() else None
    if report is not None and not isinstance(report, dict):
        raise CloseError("AlipayHK 核对报告无效，请重新识别")
    return report


def write_alipayhk_report(root, month, report, *, review_files, say):
    if report is not None and report.get("month") != month:
        raise CloseError("AlipayHK 核对报告月份不符，请重新识别")
    path = review_files.write_alipayhk(root, month, report)
    if report is not None:
        say(alipayhk_summary(report))
    return path


def read_enrich_report(path):
    ""
    try:
        text = Path(path).read_text(encoding="utf-8")
        doc = json.loads(text) if text.strip() else None
    except (OSError, ValueError):
        return None
    return meaningful_enrichment(doc)


def meaningful_enrichment(report):
    return report if isinstance(report, dict) and (
        report.get("sources") or report.get("issues") or report.get("groups") or report.get("blocking")) else None


def write_enrich_report(root, month, rep, *, review_files, say, debug):
    ""






    if rep is None:
        return review_files.write_enrichment(root, month, None)
    doc = {"month": month, "version": rep.get("version"),
           "note": ("辅助单据只补商户名、不生分录；未配对条目只列报，不入账"
                    "（钱包无余额，钱记在出资卡的结单行上）"),
           "sources": rep.get("sources") or {},
           "issues": rep.get("issues") or [],
           "groups": rep.get("groups") or [],
           "blocking": bool(rep.get("blocking"))}
    path = review_files.write_enrichment(root, month, doc)
    say(enrichment_summary(rep))
    debug(f"辅助单据贴合报告 → {path.relative_to(root).as_posix()}")
    return path


def read_window_report(path):
    """提取子进程写的月窗口筛选报告 → 只留**真筛掉了东西**的那几份文件。

    每条 `{name, kept_txns, other_month_txns, other_month_by_month,
    other_month_records, notice}`。文件不存在/空/坏 = 什么都没筛（单月账单
    的常态：子进程只在真筛掉东西时才写这个文件）。
    """
    try:
        text = Path(path).read_text(encoding="utf-8")
        doc = json.loads(text) if text.strip() else {}
    except (OSError, ValueError):
        return []
    return window_notices(doc.get("files") or [])


def window_notices(rows):
    return [{**row, "notice": window_notice(row)} for row in rows
            if row.get("other_month_txns") or row.get("other_month_records")]
