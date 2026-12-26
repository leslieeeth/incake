"""Current confirmation projection: genuine folds and saved keyword rules.

The audit queue and human decisions are never rewritten by this read model.
Counts, API and apply consume the same projected facts.
"""
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path

from core.application import saved_review
from core.contracts import queue_identity
from core.contracts.errors import CorrectionError
from core.domain import queue_business, review_decisions
from core.review_inputs import account_catalog
from core.source_effective import effective
from core.approved_financial_facts import records_for
from core.source_link_projection import mark_imported

from core.journal.core import data
from core.journal.parser import parser


def pending_learning(month, doc, transactions, rows, *, exclude_id=None, include_overrides=True):
    """Valid, unconsumed requests. Exclude the editor's own draft when checking duplicates."""
    from config import rules as R
    from core.domain import decision_rules as decision_model

    overrides = review_decisions.overrides(doc)
    approved = getattr(rows, "approved_records", {})

    def candidate(tid, target, keywords, txn):
        words = [str(k).strip() for k in keywords if str(k).strip()]
        words = R.safe_rule({"keywords": words})["keywords"]
        direction = R.transaction_direction(txn)
        if (words and R.direction_allows({"account": target}, direction)
                and not review_decisions.learning_consumed(doc, tid, target, words)):
            return dict(keywords=words, account=target, priority=0, direction=direction,
                        effective_from=month, _origin="saved_decision", _source_id=tid)

    items = {}
    for item in doc.get("items") or ():
        tid = item.get("id")
        items[tid] = item
        d = item.get("decision") or {}
        txn = transactions.get(tid)
        if (tid == exclude_id or tid in approved or not d.get("add_rule") or txn is None
                or not (d.get("account") or d.get("confirmed") is True or d.get("durable") is False)):
            continue
        # Fixed assets, transfers, refunds and other special decisions have
        # no merchant learning target. They cannot reserve a keyword.
        target = decision_model.rule_learning_target(item)
        if not target or decision_model.issue(item, rows, txn, overrides.get(tid)):
            continue
        if rule := candidate(tid, target, d["add_rule"], txn):
            yield rule
    if include_overrides:
        for tid, ov in overrides.items():
            txn = transactions.get(tid)
            if (tid == exclude_id or tid in approved or not ov.get("add_rule")
                    or ov.get("transfer_account") or txn is None):
                continue
            target = (ov.get("account") or decision_model.rule_learning_target(items.get(tid, {}))
                      or decision_model.item_of(txn).get("counter_account"))
            if target and (rule := candidate(tid, target, ov["add_rule"], txn)):
                yield rule


def _rules(root, month, doc, transactions, rows, *, exclude_id=None):
    from config import rules as R
    path = R.rules_path(root)
    rules = [dict(r, _origin="persisted_rule", _source_id=r.get("learned_from"))
             for r in R.load_rules(path=path, month=month)]
    # A saved decision can classify other rows before posting only if Apply
    # could append that exact rule. An override still takes effect at Apply.
    all_rules = None
    for rule in pending_learning(month, doc, transactions, rows, exclude_id=exclude_id, include_overrides=False):
        if all_rules is None:
            all_rules = list(R.load_rules(path=path, include_disabled=True, include_generic=True))
        if not R.learning_conflict(all_rules, rule["keywords"], rule["account"], month):
            all_rules.append(rule)
            rules.append(rule)
    return rules


def _recorded_rule_source(item, hit):
    ""
    evidence = (item or {}).get("rule_classification") or {}
    return bool(isinstance(evidence, dict) and hit.get("keyword")
                and evidence.get("origin") in ("persisted_rule", "saved_decision")
                and evidence.get("account") == hit.get("account")
                and evidence.get("keyword") == hit.get("keyword"))


@dataclass
class ProjectionInputs:
    document: dict
    transactions: list
    covered_by: dict
    parse_error: bool = False
    bridge_reserved: set = field(default_factory=set)
    bridge_receipts: list = field(default_factory=list)


def read_inputs(root, month, doc=None, fallback_txns=None, *, policy_files, source_reads):
    """Select one batch of transactions before preparing a draft source overlay."""
    from core import matching_rules as matching

    root = Path(root)
    doc = deepcopy(saved_review.saved_queue(root, month) if doc is None else doc)
    path = root / 'ledger' / f'extracted-{month}.bean'
    if not path.is_file():
        return ProjectionInputs(doc, list(fallback_txns or ()), {})
    parsed, errors, _ = parser.parse_file(str(path))
    if errors:
        return ProjectionInputs(doc, list(fallback_txns or ()), {}, parse_error=True)
    raw = [entry for entry in parsed if isinstance(entry, data.Transaction)]
    merged = matching.merge_extracted(root,month,path,raw,mode=policy_files.matching_mode(root), source_reads=source_reads)
    return ProjectionInputs(doc, merged['txns'], merged.get('covered_by', {}),
                            bridge_reserved=merged['bridge_reserved'], bridge_receipts=merged['deferred_bridge_receipts'])


def project(root, month, doc=None, fallback_txns=None, *, business_ids=(), include_classified=False,
            source_records=None, source_error=None, inputs=None, policy_files, source_files):
    """Project facts and saved decisions without calling correction validation or writers."""
    from config import rules as R
    from core import matching_rules as matching
    from core.domain import decision_rules as decision_model, transfer_bridges
    from core.source_membership import members
    from core.wise_topup_transfers import funding_row, receipt_plan

    root = Path(root)
    inputs = inputs if inputs is not None else read_inputs(root,month,doc,fallback_txns,policy_files=policy_files, source_reads=source_files.source_reads)
    doc, txns, covered = inputs.document, inputs.transactions, inputs.covered_by
    # Only a fresh match can cover a secondary item. In particular the
    # secondary is absent from txns, so a stored display flag cannot be
    # discarded by the transaction loop below.
    for item in doc.get("items") or ():
        item.pop("covered_by", None)
        item.pop("_transfer_conflict", None)
        item.pop("_reciprocal_transfer", None)
        item.pop("_card_payment_issue", None)
        item.pop("_card_payment_candidates", None)
    if inputs.parse_error:
        return dict(doc=doc, txns=txns, rule_effects=[], covered_by={})

    bound_hops = transfer_bridges.live_legs(doc)
    if bound_hops:
        path = root / 'ledger' / f'extracted-{month}.bean'
        raw_pairs = matching.with_sources(txns, matching.extracted_sources(path) if path.is_file() else ())
        captured = transfer_bridges.captured_pairs(doc, raw_pairs, queue_identity.txn_ids(txns))
        for item in doc.get('items', ()):
            tid = item['id']
            if tid in bound_hops and tid not in captured and transfer_bridges.same_decision(
                    item.get('decision') or {}, bound_hops[tid][0]['bridge']['account']):
                # Out-of-band legacy replacement before queue regeneration.
                # Do not replay the bridge onto the row that inherited its ID.
                item['decision'] = review_decisions.blank_decision()
                item['identity_recheck'] = True
                override = review_decisions.overrides(doc).get(tid)
                if not transfer_bridges.independent_override(override):
                    review_decisions.overrides(doc).pop(tid, None)

    try:
        if source_error is not None:
            raise source_error
        txns = effective(root, month, txns, records=source_records, source_files=source_files)
        txns = mark_imported(root,month,txns,mode_of=policy_files.matching_mode, source_files=source_files)
    except CorrectionError as exc:
        if exc.code not in ('source_correction_stale', 'source_link_stale'):
            raise
        doc['_source_issues'] = [dict(code=exc.code, detail=exc.detail, href='/app/book-corrections')]
    linked_ids={tid for tid,txn in zip(queue_identity.txn_ids(txns),txns) if (txn.meta or {}).get('manual_source_link')}
    source_decision_ids={tid for tid,txn in zip(queue_identity.txn_ids(txns),txns) if (txn.meta or {}).get('manual_source_use_decision')}
    doc['items']=[item for item in doc.get('items',[]) if item.get('id') not in linked_ids or item.get('business_edit') or item.get('id') in source_decision_ids]
    if source_records is not None or source_error is not None:
        queue_business.refresh_item_facts(doc,txns)
    ids=queue_identity.txn_ids(txns);by_id=dict(zip(ids,txns));rows=account_catalog(root,month=month,policy_files=policy_files,approved_records=records_for(root,month,read_approved=source_files.approved_document))
    raw_rules = R.load_rules(path=root/"config/rules.yaml", month=month, include_generic=True)
    stored_items={i.get("id"):deepcopy(i) for i in doc.get("items") or []}
    known=set(stored_items)
    scan_txns = []
    corrected = set()
    unverified = set()
    for tid, txn in zip(ids, txns):
        if tid in linked_ids or matching.statement_card_credit(txn):
            scan_txns.append(txn)
            continue
        hit = R.match_detail((txn.meta or {}).get("display_narration") or txn.narration or "",
                             txn.payee or "", raw_rules, include_generic=True)
        facts = decision_model.item_of(txn)
        protected = (review_decisions.has_decision((stored_items.get(tid) or {}).get("decision"))
                     or review_decisions.has_decision(review_decisions.overrides(doc).get(tid)))
        context = decision_model.context(facts, txn)
        counter = R.directional_uncategorized(facts["counter_account"], context["direction"])
        if counter != facts["counter_account"]:
            txn = txn._replace(postings=[p._replace(account=counter)
                if p.account == facts["counter_account"] else p for p in txn.postings])
            facts = decision_model.item_of(txn)
            corrected.add(tid)
        try:
            decision_model._category_source(context, "rules", rows, allow_separate_fee=True)
            safe = not {"transfer", "reversal", "durable"}.intersection(txn.tags or ())
        except decision_model.DecisionError:
            safe = False
        cross_direction = (not protected and safe and hit.get("account") == facts["counter_account"]
                and hit.get("account") and not R.direction_allows(
                    raw_rules[hit["rule_index"]], context["direction"]))
        if cross_direction and _recorded_rule_source(stored_items.get(tid), hit):
            counter = "Income:Uncategorized" if context["direction"] == "in" else "Expenses:Uncategorized"
            txn = txn._replace(postings=[p._replace(account=counter) if p.account == facts["counter_account"] else p
                                        for p in txn.postings],
                               tags=frozenset(set(txn.tags or ()) | {"confirmation-needed"}))
            corrected.add(tid)
        elif cross_direction:
            unverified.add(tid)
            if not queue_business.is_classified_refund(txn):
                txn = txn._replace(tags=frozenset(set(txn.tags or ()) | {"confirmation-needed"}))
        if (R.generic_refund_keyword(hit.get("keyword"))
                and decision_model.item_of(txn)["counter_account"] == hit.get("account")):
            txn = txn._replace(tags=frozenset(set(txn.tags or ()) | {"confirmation-needed"}))
        scan_txns.append(txn)
    txns = scan_txns
    by_id = dict(zip(ids, txns))
    source_items={i["id"]:i for i in queue_business.scan_items(scan_txns)}
    for original in source_items.values():
        if original["id"] not in known:
            tid=original["id"];base=queue_identity.base_id(tid)
            legacy=(stored_items.get(base) if tid!=base
                    and not any(str(k or "").startswith(base+"#") for k in stored_items) else None)
            if legacy is not None and base not in bound_hops and not legacy.get("identity_recheck") and not members(by_id[tid]):
                # A family with any stored suffix (even cleared) is modern:
                # newly scanned occurrences must start undecided. Only old
                # bare-ID-only families without source identities inherit it.
                inherited = legacy.get("decision") or {}
                if not any(decision_model.counter_alias_targets(inherited, rows)):
                    original["decision"] = deepcopy(inherited)
            # Keep the normalized source snapshot for PATCH separate from
            # rule/merge annotations derived below. The audit doc stays on disk.
            doc.setdefault("items",[]).append(deepcopy(original))
            known.add(original["id"])
    # A previously rule-classified payment may never have had a confirm card.
    # The approved purpose must still be visible, without manufacturing a past
    # human decision or writing one into the audit queue. Missing raw sources
    # remain visible too, so the common validator can block stale approvals.
    for tid, record in rows.approved_records.items():
        if tid in known:
            continue
        txn=by_id.get(tid)
        original=decision_model.item_of(txn) if txn is not None else {
            'account':record['funding_account'],
            'amount':f"{record['source_amount']} {record['source_currency']}",
            'counter_account':record['receivable_account']}
        original.update(id=tid,reason='confirm',date=record['source_date'],
                        payee=(txn.payee or '') if txn is not None else '',
                        narration=(txn.narration or '') if txn is not None else '',
                        decision=review_decisions.blank_decision())
        doc.setdefault('items',[]).append(original)
        known.add(tid)
    rules=_rules(root,month,doc,by_id,rows);items={i.get("id"):i for i in doc.get("items") or []}
    effects=[];out=[]
    for tid,txn in zip(ids,txns):
        item=items.get(tid)
        if item is None:
            out.append(txn);continue
        item.pop("rule_classification",None)
        item.pop("generic_refund_rule", None)
        item.pop("unverified_rule_direction", None)
        if tid in rows.approved_records:
            out.append(txn)
            continue
        from core.domain.wise_funding_facts import projection as funding_projection
        if funding_projection(txn):
            # A verified fee split changes the representation, not the saved
            # category choice. Point replay at the purchase legs only.
            item['counter_account'] = decision_model.item_of(txn)['counter_account']
        else:
            fee_components = decision_model.bank_fee_components(txn)
            if fee_components and item.get("counter_account") in (None, "", fee_components[2].account):
                # Older confirmation-needed cards could point to the last
                # expense leg, which for this proved shape is the fee.
                item["counter_account"] = fee_components[1].account
        if tid in unverified:
            item["unverified_rule_direction"] = True
        narration=(txn.meta or {}).get("display_narration") or txn.narration or ""
        raw_hit = R.match_detail(narration, txn.payee or "", raw_rules, include_generic=True)
        if R.generic_refund_keyword(raw_hit.get("keyword")):
            item["generic_refund_rule"] = True
        sources=str((txn.meta or {}).get(matching.MERGE_SOURCES_KEY) or "")
        if sources:
            item["merge"]={"sources":[s.strip() for s in sources.split("+") if s.strip()],
                           "round":str((txn.meta or {}).get(matching.MERGE_ROUND_KEY) or "")}
        if tid in corrected:
            item["counter_account"] = decision_model.item_of(txn)["counter_account"]
            item["reason"] = "uncategorized"
        if review_decisions.has_decision(item.get("decision")) or review_decisions.has_decision(review_decisions.overrides(doc).get(tid)):
            out.append(txn);continue
        facts=decision_model.item_of(txn)
        facts.update(id=tid,reason=item.get("reason"),decision={})
        counter=facts.get("counter_account") or ""
        durable_review = item.get("reason") == "durable-confirm"
        if not durable_review and not counter.startswith(("Expenses:","Income:")):
            out.append(txn);continue
        # Merchant keywords cannot settle a still-unproved bank destination.
        if counter in matching.UNCATEGORIZED and (funding_row(txn) or matching.statement_card_credit(txn)
                                                  or (txn.meta or {}).get('own_transfer_target')):
            out.append(txn);continue
        narration=(txn.meta or {}).get("display_narration") or txn.narration or ""
        hit=R.match_detail(narration,txn.payee or "",rules,
                           direction=R.transaction_direction(txn))
        target=hit.get("account")
        if not durable_review and (txn.meta or {}).get("wallet_match") == "group_equivalent":
            # Set equivalence supplies a merchant display, never individual
            # acceptance. Each categorized member still has a real confirm card.
            item["reason"] = ("uncategorized" if counter in ("Income:Uncategorized", "Expenses:Uncategorized") else "confirm")
            out.append(txn)
            continue
        if (queue_business.is_classified_refund(txn)
                and not (item.get("generic_refund_rule") and not target
                         and counter == raw_hit.get("account")
                         and _recorded_rule_source(stored_items.get(tid), raw_hit))):
            # A safe merchant rule retains this refund's original category;
            # keeping it or linking an original remains a per-item decision.
            out.append(txn);continue
        if (item.get("generic_refund_rule") and not target
                and counter == raw_hit.get("account")
                and _recorded_rule_source(stored_items.get(tid), raw_hit)):
            counter_new = ("Income:Uncategorized" if decision_model.context(facts, txn)["direction"] == "in"
                           else "Expenses:Uncategorized")
            txn = txn._replace(postings=[p._replace(account=counter_new) if p.account == counter else p for p in txn.postings],
                               tags=frozenset(set(txn.tags or ()) | {"confirmation-needed"}))
            item["counter_account"] = counter_new
            item["reason"] = "uncategorized"
        if not target or target in ("Income:Uncategorized","Expenses:Uncategorized"):
            out.append(txn);continue
        try:
            decision_model.validate({**facts,"decision":{"account":target}},rows,txn=txn)
        except decision_model.DecisionError:
            out.append(txn);continue
        rule=rules[hit["rule_index"]]
        evidence={"origin":rule["_origin"],"source_id":rule.get("_source_id"),
                  "account":target,"keyword":hit["keyword"],"priority":hit["priority"]}
        item["rule_classification"] = evidence
        if durable_review:
            # Suggest an expense only. Keep the original cost leg for either decision.
            out.append(txn)
            continue
        item["counter_account"]=target
        item["reason"]="confirm"
        updated=txn._replace(postings=[p._replace(account=target) if p.account==counter else p for p in txn.postings])
        if funding_projection(txn):
            updated=updated._replace(meta={**updated.meta,'wise_funding_purchase_account':target})
        out.append(updated)
        if not item.get("identity_recheck"):
            effects.append({"id":tid,**evidence,"status":"rule_classified"})
    for tid,proof in covered.items():
        if tid in items and proof["group_id"] in by_id:
            # matching protects any independent decision before making this proof.
            items[tid]["covered_by"]=dict(proof)


    chosen = {item["id"]: item.get("decision") or {} for item in doc.get("items", ())}
    overrides = review_decisions.overrides(doc)
    for tid, override in overrides.items():
        chosen[tid] = {**chosen.get(tid, {}), **override}
    for tid in rows.approved_records:
        chosen.pop(tid, None)
    extracted = root / "ledger" / f"extracted-{month}.bean"
    sections = matching.extracted_sources(extracted) if extracted.is_file() else ()
    pairs = matching.with_sources(out, sections)
    unreserved = [(pair, tid) for pair, tid in zip(pairs, ids, strict=True) if tid not in inputs.bridge_reserved]
    reciprocal, conflicts = matching.reciprocal_transfer_plan(
        [pair for pair, _ in unreserved], chosen, [tid for _, tid in unreserved])
    protected = set(rows.approved_records) | reciprocal.keys() | conflicts.keys() | linked_ids | inputs.bridge_reserved
    protected.update(tid for tid,item in items.items() if item.get("identity_recheck"))
    topups, ambiguous = receipt_plan(pairs, ids, chosen, protected, root=root, month=month, catalog=rows)
    reciprocal.update(topups)
    conflicts.update(ambiguous)
    from core.community_reconciliation import card_repayments
    card_pairs, card_pending = card_repayments(
        root, month, pairs, ids, chosen, protected | topups.keys() | ambiguous.keys(), rows)
    reciprocal.update(card_pairs)
    active_bridges = {}
    if doc.get('transfer_bridges'):
        from core import accounts_registry
        from core.adapters.account_deletion_journal import load_journal
        journal = load_journal(root)
        persisted = {record['id'] for record in accounts_registry.load(root)}
        registry = [record for record in accounts_registry.ensure(root, write=False)
                    if record['id'] in persisted and not accounts_registry._deleting_now(journal, record['beancount_accounts'])]
        active_bridges = transfer_bridges.active(doc, pairs, ids, registry, rows,
                                                 approved=rows.approved_records, linked=linked_ids | source_decision_ids)
    if inputs.bridge_receipts:
        from core.n26_link_records import conflict
        original_ids = dict(zip(map(id, inputs.transactions), queue_identity.txn_ids(inputs.transactions), strict=True))
        for proof in inputs.bridge_receipts:
            primary = original_ids[id(proof['primary'])]
            receipt = original_ids[id(proof['duplicate'])]
            intent = active_bridges.get(primary) or {}
            bank_item = items.get(receipt) or {}
            if (intent.get('token') != proof['intent'] or receipt in linked_ids or receipt in rows.approved_records
                    or bank_item.get('identity_recheck') or chosen.get(receipt) and review_decisions.has_decision(chosen[receipt])
                    or receipt not in by_id or by_id[receipt].postings != proof['duplicate'].postings):
                raise conflict()
            for tid, other in ((primary, receipt), (receipt, primary)):
                reciprocal[tid] = dict(primary=primary, other=other, sources=proof['sources'], bridge_receipt=True)
    pending_bridge_receipts = set()
    if inputs.bridge_reserved:
        from core import n26_reconciliation
        from core.n26_link_records import _bridge_row

        for tid, (_, row) in zip(ids, pairs, strict=True):
            if (tid not in inputs.bridge_reserved or tid in reciprocal or tid in rows.approved_records
                    or tid in linked_ids or not n26_reconciliation.bank_row(row)):
                continue
            choice = (chosen.get(tid) or {}).get('transfer_account')
            same_movement = choice and any(
                matching.cash_leg(by_id[primary]).account == choice
                and _bridge_row((intent, None, by_id[primary]), row, matching.TRANSFER_WINDOW_DAYS)
                for primary, intent in active_bridges.items()
            )
            if same_movement or not review_decisions.has_purpose(chosen.get(tid)):
                pending_bridge_receipts.add(tid)
    related = reciprocal.keys() | conflicts.keys()
    # Materialize ordinary classified sources only on request. Real saved
    # decisions and rule effects above keep their usual priority.
    existing={it.get('id') for it in doc.get('items',[])}
    for tid,txn in zip(ids,out):
        explicit = tid in business_ids or tid in related
        if tid in existing or (not explicit and (not include_classified or tid in linked_ids)):
            continue
        facts=decision_model.item_of(txn)
        context = decision_model.context(facts, txn)
        if not decision_model.category_sides(facts, txn, rows):
            continue
        if tid not in related and {'reversal','durable','transfer'}.intersection(txn.tags or ()):
            continue
        if (txn.meta or {}).get('wise_funding_purchase_account') and not context.get('_funded'):
            continue
        item={**facts,'id':tid,'date':str(txn.date),'payee':txn.payee or '',
              'narration':txn.narration or '', 'reason':'confirm','decision':review_decisions.blank_decision()}
        current=facts['counter_account']
        classified = False
        if current.startswith(('Income:','Expenses:')) and not current.endswith(':Uncategorized'):
            try:
                decision_model._validate_category(current, item, rows, txn)
            except decision_model.DecisionError:
                pass
            else:
                classified = True
        if not explicit and not classified:
            continue
        if classified:
            item["source_classified"] = True
        source_items[tid] = deepcopy(item)
        if classified:
            item["_projected_classification"] = True
        if tid in related:
            item.pop("_projected_classification", None)
        if classified:
            item["decision"]["account"] = current
        override=overrides.get(tid) or {}
        if override.get('transfer_account'):
            item['decision'].pop('account',None)
            item['decision']['transfer_account']=override['transfer_account']
        elif override.get('account'):item['decision']['account']=override['account']
        doc.setdefault('items',[]).append(item)
    for item in doc["items"]:
        tid = item["id"]
        if tid in card_pending:
            issue, candidates = card_pending[tid]
            item["_card_payment_issue"] = issue
            item["_card_payment_candidates"] = candidates
        if tid in conflicts:
            item["_transfer_conflict"] = conflicts[tid]
            if tid in ambiguous:
                # A category rule cannot resolve a payment identity conflict.
                item.pop('rule_classification', None)
                if conflicts[tid].get('competing_declarations'):
                    # Keep the saved choices in the source document but don't
                    # post competing claims as separate transfers.
                    item['decision'] = {**review_decisions.blank_decision(), 'note': (item.get('decision') or {}).get('note', '')}
        if tid in reciprocal:
            item["_reciprocal_transfer"] = reciprocal[tid]
            pair = reciprocal[tid]
            if pair.get("card_payment"):
                item["merge"] = {"round": "transfer", "sources": pair["sources"]}
            if pair.get('statement_target') or pair.get('bridge_receipt'):
                round_name = 'n26_bridge_receipt' if pair.get('bridge_receipt') else 'transfer'
                item['merge'] = {'round': round_name, 'sources': pair['sources']}
                if pair['primary'] != tid and (tid not in topups or not review_decisions.has_decision(chosen.get(tid))):
                    item['covered_by'] = {**item['merge'], 'group_id': pair['primary']}
    return {"doc":doc,"txns":out,"covered_by":covered,"rule_effects":effects,
            "source_items":source_items,"reciprocal_transfers":reciprocal,"active_bridges":active_bridges,
            "pending_bridge_receipts":pending_bridge_receipts}
