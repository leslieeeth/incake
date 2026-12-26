"""建账登记与准则确认的引擎（Slice 4）。

三件事今天全是手工的：
  · **科目登记** —— accounts.bean 的 open 指令（含 cn_l1/cn_l2 中文层级）
  · **期初余额** —— opening.bean 的 pad + balance 机械部分
  · **准则确认** —— 冻结 genesis 基线；至今**没有任何代码写过它**，
    全靠手改 yaml，而冻结闸（坑 21）整套防线都以它为基准

两条边界，都不是实现细节：

1. **既有账本里 accounts.bean / opening.bean 是手工维护的非空文件**，
   `write_marked_block` 会 ManualFileError 拒绝写入（与坑 14 的手工月文件
   同一套语义）。故每个写入函数都配一个 `render_*`：拒绝时把片段交给人
   自己粘贴，而不是猜着往手工文件里插内容。

2. **期初只生成机械部分**：pad + balance 对。带成本基础的建仓分录
   （IFRS 1 认定成本、证券成本价）、期初应付、轧差补平，全是会计判断题，
   留在块外手工写。自动生成它们等于替人做判断，而这套系统的立身之本
   恰恰是「可解释、可审计」。
"""

import hashlib
import json
import re
from datetime import date as calendar_date
from pathlib import Path

import yaml

from core.domain import policy_rules as policy
from core.domain.policy_rules import equity_account
from core.contracts.errors import ManualFileError
from core.contracts.account_declaration_rows import MEASUREMENT_FIELDS, USER_ACCOUNT_FIELDS
from core import account_dates
from core.domain.account_vocabulary import (
    CARD_AUTHORIZATIONS, CN_L1_ORDER, CN_L1_USER_CREATABLE, CN_L1_VOCAB, CREDIT_CARD, PAYABLE_CN_L1, RECEIVABLE_CN_L1, SIDE_ROOT,
    counter_note, counterparty_identities, credit_card, is_fvadj, legal_tender, ordinary_counter_group,
)
from core.application.account_availability import retired_accounts as deleted_accounts
from core.domain.account_retirement import require_not_deleted
from core.account_declarations import (
    MARK_ACCOUNTS_IN, MARK_ACCOUNTS_OUT, _block_text, block_accounts, block_closes, list_accounts,
)

from core.contracts.booking_markers import MARK_OPENING_IN, MARK_OPENING_OUT

# beancount 科目：五个根 + 每段以大写字母或数字开头
ACCOUNT_RE = re.compile(
    r"^(Assets|Liabilities|Equity|Income|Expenses)(:[A-Z0-9][A-Za-z0-9-]*)+$")
CCY_RE = re.compile(r"^[A-Z][A-Z0-9._-]{0,23}$")



DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
MONTH_RE = re.compile(r"^[0-9]{4}-[0-9]{2}$")
AMOUNT_RE = re.compile(r"^-?[0-9]+(\.[0-9]+)?$")
class BookingError(Exception):
    """登记请求本身不合法。field 供前端定位控件。"""

    def __init__(self, msg, field=None, *, matches=()):
        super().__init__(msg)
        self.field = field
        self.matches = list(matches)


def creatable_vocabulary():
    """Account labels accepted when creating accounts through the public form."""
    return {side: list(labels) for side, labels in CN_L1_USER_CREATABLE.items()}


def _settlement_units(currencies):
    tender = legal_tender(calendar_date.today())
    return list(dict.fromkeys(c for c in currencies if isinstance(c, str) and c in tender))


def account_products(currencies):
    """Additional manual products and settlement currencies offered by this ledger."""
    units = _settlement_units(currencies)
    return [dict(id=CREDIT_CARD, root='Liabilities', cn_l1=PAYABLE_CN_L1, currencies=units)] if units else []


def _card_request(root, declaration, previous, policy_files):
    """Explicit new card declarations cannot convert an existing loan or payable."""
    from core.application.account_source_selection import owning_assets

    account = declaration['account']
    if (not account.startswith('Liabilities:') or is_fvadj(account)
            or declaration.get('cn_l1') != PAYABLE_CN_L1 or declaration.get('closed_date')
            or any(declaration.get(k) for k in (*USER_ACCOUNT_FIELDS, *MEASUREMENT_FIELDS, 'technical')
                   if k != 'account_product')
            or owning_assets(root, account)):
        raise BookingError('信用卡须使用独立的手工负债科目。', 'account')
    if previous and (not credit_card(previous) or previous.get('closed')):
        raise BookingError('不能把已有科目改为信用卡。请新建独立科目。', 'account')
    allowed = _settlement_units(policy_files.currencies(root))
    units = declaration.get('currencies')
    if (not isinstance(units, list) or not units or any(c not in allowed for c in units)
            or len(set(units)) != len(units)):
        raise BookingError('请选择账本支持的信用卡结算币种。', 'currencies')
    if previous and set(units) != set(previous['currencies']):
        raise BookingError('已有信用卡的结算币种不同，请核对原账户。', 'currencies')
    try:
        calendar_date.fromisoformat(declaration.get('date'))
    except (TypeError, ValueError):
        raise BookingError('请填写有效的开户日期。', 'date') from None


COUNTER_SIDES = {
    "counter": ("Assets", RECEIVABLE_CN_L1),
    "asset": ("Assets", RECEIVABLE_CN_L1),
    "liability": ("Liabilities", PAYABLE_CN_L1),
}


def creatable_counter_vocabulary(side="asset"):
    return [COUNTER_SIDES[side][1]]


def _pol_path(root):
    return Path(root) / "config" / "policy.yaml"


def _changes_path(root):
    return Path(root) / "config" / "policy-changes.yaml"


# ── 科目登记 ────────────────────────────────────────────────────

def ensure_statement_currencies(root, transactions, *, policy_files, writer=None):
    """Add observed currencies supported by a selected channel's template.

    This is an additive declaration repair, not an amount conversion. Only the
    raw funding leg of an imported transaction is evidence; decisions, manual
    entries, fee/category legs and closed accounts cannot expand declarations.
    The caller owns the workspace lock and includes accounts.bean in rollback.
    Preserve declaration dates, booking methods, metadata and hand-written text.
    """
    from core.application import account_setup as setup
    from core.journal.core.data import Transaction

    root = Path(root)
    path = root / "accounts.bean"
    if not path.exists():
        return []
    currencies = set(policy_files.currencies(root))
    permitted = {d["account"]: set(d["currencies"]) & currencies
                 for d in setup.account_decls(root, "2000-01-01")
                 if d["account"].startswith("Assets:")}
    observed = {}
    for txn in transactions:
        if not isinstance(txn, Transaction) or not (txn.meta or {}).get("filename"):
            continue
        if not txn.postings:
            continue
        leg = txn.postings[0]
        if leg.units is not None and leg.cost is None and leg.account in permitted:
            if leg.units.currency in permitted[leg.account]:
                observed.setdefault(leg.account, set()).add(leg.units.currency)
    def expanded(entry):
        added = sorted(observed.get(entry.account, set()) - set(entry.currencies))
        return [*entry.currencies, *added] if added else None

    return _update_open_currencies(path, expanded, writer)


def normalize_counter_accounts(root, targets, *, writer):
    ""
    if targets:
        def unrestricted(entry):
            if entry.account in targets and ordinary_counter_group(entry.account, entry.meta.get("cn_l1")):
                return []
            return None
        _update_open_currencies(Path(root) / "accounts.bean", unrestricted, writer)


def ensure_prepaid_account(root, transactions, *, writer, legacy_writer=None):
    """Declare the designated service account once, within the posting transaction."""
    planned = prepaid_account_bytes(root, transactions)
    if planned is None:
        return
    if writer is None:
        if legacy_writer is None:
            raise BookingError("当前运行方式无法安全写入预付账款科目。")
        # The legacy apply journal still snapshots and restores the chart.
        writer = legacy_writer(root)
    path, _, content = planned
    writer.replace(path, content)


def prepaid_account_bytes(root, transactions):
    """Plan one chart update for the caller's bound publication transaction."""
    from core.domain import prepayments
    from core.domain.account_vocabulary import PREPAYMENT_CN_L1
    from core.journal.core.data import Close
    from core.journal.parser import parser

    registrations = [(txn, record) for txn in transactions if (record := prepayments.registration(txn))]
    if not registrations or any(row["account"] == prepayments.ACCOUNT for row in list_accounts(root)):
        return
    require_not_deleted(prepayments.ACCOUNT, deleted_accounts(root))
    path = Path(root) / "accounts.bean"
    original = path.read_bytes()
    rows, errors, _ = parser.parse_string(original.decode('utf-8'))
    if errors or any(isinstance(entry, Close) and entry.account == prepayments.ACCOUNT for entry in rows):
        raise BookingError("账户登记无法安全更新，或预付账款科目已经停用。")
    declaration = validate_account({
        "account": prepayments.ACCOUNT,
        "date": min([opening_date(root), *(str(txn.date) for txn, _ in registrations)]),
        "currencies": sorted({record["currency"] for _, record in registrations}),
        "cn_l1": PREPAYMENT_CN_L1, "cn_l2": "服务预付款",
    })
    newline = "\r\n" if b"\r\n" in original else "\n"
    body = newline.join(render_open(declaration)) + newline
    content = original + (newline * 2).encode("utf-8") + body.encode("utf-8")
    return path, original, content


def ensure_card_authorizations(root, transactions, *, writer, legacy_writer=None):
    """Open the clearing asset only for a proven compensating card pair."""
    from core.journal.core.data import Close, Open
    from core.journal.parser import parser

    candidates = {}
    for txn in transactions:
        postings = [p for p in txn.postings if p.account == CARD_AUTHORIZATIONS]
        if not postings:
            continue
        meta = txn.meta or {}
        pair = meta.get("wise_authorization_pair")
        event = meta.get("wise_statement_event")
        if not pair or event not in ("authorization_hold", "authorization_release"):
            raise BookingError("银行卡暂扣清算需要可核实的同源撤回记录。")
        candidates.setdefault(pair, []).append((event, txn.date, {p.units.currency: p.units.number for p in postings}))
    if not candidates:
        return
    for pair in candidates.values():
        if len(pair) != 2:
            raise BookingError("银行卡暂扣清算缺少配对的过账记录。")
        (hold, first, paid), (release, last, returned) = sorted(pair)
        if (hold != "authorization_hold" or release != "authorization_release" or first > last
                or paid != {currency: -value for currency, value in returned.items()}):
            raise BookingError("银行卡暂扣与撤回的清算金额不一致。")

    require_not_deleted(CARD_AUTHORIZATIONS, deleted_accounts(root))
    path = Path(root) / "accounts.bean"
    original = path.read_bytes()
    entries, errors, _ = parser.parse_string(original.decode("utf-8"))
    if errors or any(isinstance(e, Close) and e.account == CARD_AUTHORIZATIONS for e in entries):
        raise BookingError("账户登记无法安全更新，或银行卡暂扣清算已经停用。")
    first = min(using[1] for pair in candidates.values() for using in pair)
    openings = [entry for entry in entries if isinstance(entry, Open) and entry.account == CARD_AUTHORIZATIONS]
    if openings:
        if len(openings) != 1 or openings[0].date > first:
            raise BookingError("银行卡暂扣清算的开户日期晚于过账日期，请核对科目。")
        return
    if writer is None:
        if legacy_writer is None:
            raise BookingError("当前运行方式无法安全登记银行卡暂扣清算科目。")
        writer = legacy_writer(root)
    declaration = {"account": CARD_AUTHORIZATIONS, "date": str(first), "currencies": [],
                   "cn_l1": RECEIVABLE_CN_L1, "cn_l2": "银行卡暂扣清算"}
    newline = "\r\n" if b"\r\n" in original else "\n"
    body = newline.join(render_open(declaration)) + newline
    writer.replace(path, original + (newline * 2 + body).encode("utf-8"))


def _update_open_currencies(path, choose, writer):
    from core.journal.core.data import Open, Close
    from core.journal.parser import parser

    contents = path.read_bytes()
    entries, errors, _ = parser.parse_file(str(path))
    if errors:
        raise BookingError("账户登记文件无法读取，请先核对账户登记。")
    closed = {e.account for e in entries if isinstance(e, Close)}
    lines = contents.decode("utf-8").splitlines(keepends=True)
    changes = []
    for entry in entries:
        if not isinstance(entry, Open) or not entry.currencies or entry.account in closed:
            continue
        updated = choose(entry)
        if updated is None:
            continue
        index = entry.meta["lineno"] - 1
        line = lines[index]
        pattern = (r"^(\s*\d{4}-\d{2}-\d{2}\s+open\s+" + re.escape(entry.account)
                   + r")([ \t]+)([A-Z0-9._-]+(?:[ \t]*,[ \t]*[A-Z0-9._-]+)*)")
        match = re.match(pattern, line)
        if not match or [s.strip() for s in match[3].split(",")] != list(entry.currencies):
            raise BookingError("账户币种声明格式无法安全更新，请核对账户登记。")
        replacement = match[2] + ",".join(updated) if updated else ""
        lines[index] = match[1] + replacement + line[match.end():]
        changes.append({"account": entry.account, "name": entry.meta.get("cn_l2") or entry.account,
                        "added": [ccy for ccy in updated if ccy not in entry.currencies]})
    if changes:
        content = "".join(lines).encode("utf-8")
        if writer is None:
            path.write_bytes(content)
        else:
            writer.replace(path, content)
    return changes


def validate_account(decl, existing=()):
    """校验一条科目登记。existing 为已有科目名集合。"""
    acc = (decl.get("account") or "").strip()
    if not ACCOUNT_RE.fullmatch(acc):
        raise BookingError(
            f"科目名不合法：{acc or '（空）'}。"
            "须以 Assets/Liabilities/Equity/Income/Expenses 开头，"
            "各段以大写字母或数字起头，例如 Assets:EU:N26", "account")
    if acc in set(existing):
        raise BookingError(f"科目已存在：{acc}", "account")

    ccys = [str(c).strip() for c in (decl.get("currencies") or []) if str(c).strip()]
    ordinary_counter = ordinary_counter_group(acc, decl.get("cn_l1")) and bool(decl.get("cn_l2"))
    if not ccys and not ordinary_counter:
        raise BookingError("至少要有一个币种", "currencies")
    for c in ccys:
        if not CCY_RE.fullmatch(c):
            raise BookingError(f"币种代码不合法：{c}", "currencies")

    # cn_l1 是硬要求：序时账与三大报表按它取数分组，
    # tests/test_report_meta.py::test_cn_l1_coverage 强制全覆盖
    cn_l1 = (decl.get("cn_l1") or "").strip()
    if not cn_l1:
        raise BookingError(
            "必须填中文一级科目（cn_l1）——序时账与三大报表按它分组，"
            "缺了会让该科目在报表里无处归属", "cn_l1")
    # 枚举闸：一级科目是**固定词表**（`docs/chart-of-accounts.md` 第二节，
    # 机器可读正本在 `core.report_model.CN_L1_VOCAB`）。词表外的值不会让
    # 任何东西报错——报表照出，那个科目安静地落进「其他资产 / 其他负债」
    # 兜底桶或利润表末尾的追加组，检验行照样归零。所以拦在写入这一刻，
    # 而不是等报表看起来不对了再回头找。
    if cn_l1 not in CN_L1_VOCAB:
        raise BookingError(
            f"中文一级科目不在词表内：{cn_l1}。"
            "一级科目一一对应报表行次，只能取这 "
            f"{len(CN_L1_ORDER)} 个之一——{'、'.join(CN_L1_ORDER)}。"
            "（要表达更细的归属请写二级科目 cn_l2）", "cn_l1")

    d = (decl.get("date") or "").strip()
    if not DATE_RE.fullmatch(d):
        raise BookingError(f"开户日应为 YYYY-MM-DD：{d or '（空）'}", "date")
    out = {"account": acc, "currencies": ccys,
           "cn_l1": cn_l1,
           "cn_l2": (decl.get("cn_l2") or "").strip(),
           "date": d, "note": (decl.get("note") or "").strip(),
           **{key: decl[key] for key in (*USER_ACCOUNT_FIELDS, *MEASUREMENT_FIELDS) if key in decl}}
    from core import account_dates
    if account_dates.is_technical(d,decl):out['technical_open']=True
    # 停用日随科目一起过校验：它是块内 close 指令的来源，
    # 走 merge → 整块重写这条路时必须原样保留（否则科目会复活）
    cd = (decl.get("closed_date") or "").strip()
    if cd:
        if not DATE_RE.fullmatch(cd):
            raise BookingError(f"停用日应为 YYYY-MM-DD：{cd}", "closed_date")
        if cd < d:
            raise BookingError(
                f"停用日（{cd}）不能早于开户日（{d}）", "closed_date")
        out["closed_date"] = cd
    return out


def render_open(decl):
    """一条 open 指令的文本行；带 closed_date 时紧跟一条 close 指令。

    close 与 open 同住自动块：块是**整体替换**写入的，停用信息若只存在于
    块外，下一次「往已建成的账里补科目」（merge_account_decls → 整块重写）
    就会把它连同科目一起重写掉——科目复活，报表口径静默回滚。
    """
    d = decl
    note = f"     ; {d['note']}" if d.get("note") else ""
    head = f"{d['date']} open {d['account']:<40} {','.join(d['currencies'])}".rstrip()
    lines = [head + note,
             f'  cn_l1: "{d["cn_l1"]}"']
    if d.get("cn_l2"):
        lines.append(f'  cn_l2: "{d["cn_l2"]}"')
    for key in USER_ACCOUNT_FIELDS:
        if d.get(key):
            value = "TRUE" if d[key] is True else json.dumps(d[key], ensure_ascii=False)
            lines.append(f"  {key}: {value}")
    lines.extend(f"  {key}: " + (str(d[key]) if key == "measurement_from" else json.dumps(d[key]))
                 for key in MEASUREMENT_FIELDS if key in d)
    if d.get('technical_open'):lines.append('  technical_open: TRUE')
    if d.get("closed_date"):
        lines.append(f"{d['closed_date']} close {d['account']}")
    return lines


def render_accounts_block(decls, closes=()):
    """自动块正文。closes 是**块外登记科目**的独立停用指令（无 open 相伴）。"""
    body = []
    for d in decls:
        body.extend(render_open(d))
        body.append("")
    for c in closes:
        body.append(f"{c['date']} close {c['account']}")
        body.append("")
    return body


def _validated_accounts(root, decls):
    """校验一批科目登记。查重只跟块**外**的手工科目比。"""
    root = Path(root)
    existing = {r["account"] for r in list_accounts(root)} - block_accounts(root)
    clean = []
    for d in decls:
        v = validate_account(d, existing)
        existing.add(v["account"])          # 同一批里也不许重名
        clean.append(v)
    if not clean:
        raise BookingError("没有要登记的科目", "accounts")
    return clean


def _validated_opening(root, rows):
    root = Path(root)
    known = {r["account"] for r in list_accounts(root)}
    if not isinstance(rows, list):
        raise BookingError("请逐行填写期初余额。", "rows")
    clean, seen = [], set()
    for i, row in enumerate(rows):
        try:
            item = validate_opening(row, known)
            key = _opening_key(item)
            if key in seen:
                raise BookingError("同一科目、币种和核对日期只能填写一次。", "balance_date")
            seen.add(key)
            clean.append(item)
        except BookingError as exc:
            exc.row = i
            raise
    if not clean:
        raise BookingError("没有要写的期初余额", "rows")
    return clean


def _write_accounts_block(root, clean, closes=(), *, write_block):
    return write_block(
        Path(root) / "accounts.bean", MARK_ACCOUNTS_IN, MARK_ACCOUNTS_OUT,
        render_accounts_block(clean, closes),
        header="; 科目表（cn_l1 / cn_l2 = 中文一级/二级科目）",
        what="生成科目表")


def write_accounts(root, decls, *, write_block):
    """把科目写进 accounts.bean 的自动块。

    既有账本里该文件是手工维护的，会抛 ManualFileError——由调用方转成
    「这是片段，请自己粘贴」，不猜着往手工文件里插内容。
    """
    root = Path(root)
    clean = _validated_accounts(root, decls)
    return _write_accounts_block(root, clean, write_block=write_block)


# ── 期初余额（机械部分）──────────────────────────────────────────

def validate_opening(row, known=None):
    ""




    if not isinstance(row, dict):
        raise BookingError("请填写期初余额。", "rows")
    for field in ("account", "pad_date", "balance_date", "currency", "note"):
        if not isinstance(row.get(field, ""), str):
            raise BookingError("请核对期初余额。", field)
    note = row.get("note", "").strip()
    if (not note.isprintable() or MARK_OPENING_IN.split("（")[0] in note
            or MARK_OPENING_OUT in note):
        raise BookingError("备注须为单行文字，不能包含自动块标记。", "note")
    acc = (row.get("account") or "").strip()
    if not ACCOUNT_RE.fullmatch(acc):
        raise BookingError(f"科目名不合法：{acc or '（空）'}", "account")
    if known is not None and acc not in set(known):
        raise BookingError(
            f"科目未登记，先在科目表里 open：{acc}"
            + ("（本工作区还没有任何科目）" if not known else ""), "account")
    pad = (row.get("pad_date") or "").strip()
    bal = (row.get("balance_date") or "").strip()
    for name, d, field in (("补差日期", pad, "pad_date"), ("核对日期", bal, "balance_date")):
        if not DATE_RE.fullmatch(d):
            raise BookingError(f"{name}应为 YYYY-MM-DD：{d or '（空）'}", field)
        try:
            calendar_date.fromisoformat(d)
        except ValueError:
            raise BookingError(f"{name}无效。", field) from None
    if bal <= pad:
        raise BookingError("核对日期必须晚于补差日期。", "balance_date")
    amt = str(row.get("amount") or "").strip()
    if not AMOUNT_RE.fullmatch(amt):
        raise BookingError(f"金额不合法：{amt or '（空）'}", "amount")
    ccy = (row.get("currency") or "").strip()
    if not CCY_RE.fullmatch(ccy):
        raise BookingError(f"币种代码不合法：{ccy or '（空）'}", "currency")
    return {"account": acc, "pad_date": pad, "balance_date": bal,
            "amount": amt, "currency": ccy,
            "note": note}


def render_opening_block(rows, *, pol):
    """pad + balance 对。

    同一科目多币种时 pad 只写一次——pad 是按科目配平的，
    每个币种各写一条会生成重复的 pad 指令。
    """
    eq = equity_account(pol)
    body, padded = [], set()
    for r in rows:
        if r["note"]:
            body.append(f"; {r['note']}")
        key = (r["account"], r["pad_date"])
        if r["pad_date"] and key not in padded:
            body.append(f"{r['pad_date']} pad {r['account']:<36} {eq}")
            padded.add(key)
        body.append(
            f"{r['balance_date']} balance {r['account']:<32} "
            f"{r['amount']} {r['currency']}")
        body.append("")
    return body


class OpeningConflict(BookingError):
    """The submitted revision no longer describes this book."""


def _opening_key(row):
    return row["account"], row["currency"], row["balance_date"]


def _opening_rows(text, pol):
    """Read the two generated layouts (initialization and advanced booking).

    Reject any block we cannot reproduce, including extra directives, orphan
    pads, changed equity accounts and duplicate keys. A zero assertion from
    initialization may legitimately have no pad.
    """
    start = MARK_OPENING_IN.split("（")[0]
    if start not in text and MARK_OPENING_OUT not in text:
        return None if text.strip() else []
    if text.count(start) != 1 or text.count(MARK_OPENING_OUT) != 1:
        raise ValueError
    block = re.search(r"^" + re.escape(start) + r"(?:（[^\n]*）)?\n(.*?)^" +
                      re.escape(MARK_OPENING_OUT) + r"$", text, re.M | re.S)
    if not block:
        raise ValueError
    rows, pads, note = {}, {}, ""
    lines = [line for line in block[1].splitlines() if line.strip()]
    for line in lines:
        parts = line.split()
        if line.startswith("; "):
            note = line[2:]
        elif len(parts) == 4 and parts[1] == "pad":
            pads[parts[2]] = parts[0]
        elif len(parts) == 5 and parts[1] == "balance":
            day, _, account, amount, unit = parts
            pad = pads.get(account, "")
            if (not ACCOUNT_RE.fullmatch(account) or not CCY_RE.fullmatch(unit)
                    or not AMOUNT_RE.fullmatch(amount) or not DATE_RE.fullmatch(day)
                    or pad and (not DATE_RE.fullmatch(pad) or pad >= day)
                    or not pad and amount.strip("-0.")):
                raise ValueError
            calendar_date.fromisoformat(day)
            if pad:
                calendar_date.fromisoformat(pad)
            if (account, unit, day) in rows:
                raise ValueError
            row = dict(account=account, currency=unit, balance_date=day,
                       pad_date=pad, amount=amount, note=note)
            rows[_opening_key(row)] = row
            note = ""
        else:
            raise ValueError
    rendered = render_opening_block(rows.values(), pol=pol)
    def tokens(items):
        return [s if s.startswith(";") else s.split() for s in items if s.strip()]
    if tokens(rendered) != tokens(lines):
        raise ValueError
    return list(rows.values())


def opening_state(root, pol):
    root = Path(root).resolve()
    path = root / "opening.bean"
    raw = path.read_bytes() if path.exists() else b""
    accounts = root / "accounts.bean"
    book = root.stat()
    identity = [str(root), book.st_dev, book.st_ino, equity_account(pol),
                hashlib.sha256(accounts.read_bytes()).hexdigest() if accounts.exists() else None,
                hashlib.sha256(raw).hexdigest()]
    revision = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    try:
        rows = _opening_rows(raw.decode("utf-8").replace("\r\n", "\n"), pol)
    except ValueError:
        return dict(opening_revision=revision, opening_rows=[], opening_blocked=True)
    return dict(opening_revision=revision, opening_rows=rows)


def _write_opening(root, body, *, write_block):
    return write_block(
        root / "opening.bean", MARK_OPENING_IN, MARK_OPENING_OUT,
        body,
        header="; 期初余额与已知余额断言\n"
               "; pad 把断言差额自动配平到期初权益",
        what="生成期初余额")


# ── 准则确认：冻结 genesis ───────────────────────────────────────

# ── 双模式：能写就写，写不了就产片段 ─────────────────────────────
#
# 既有账本的 accounts.bean / opening.bean 是手工维护的非空文件，自动块
# 写不进去（坑 14 同语义）。但「写不进去」不该等于「这页对你没用」——
# 校验、渲染、查重都照做，只是最后交付形态从「已写入」变成「可粘贴的片段」。
# 片段里**带上标记行**：贴一次之后，以后就走自动写入了。

TARGETS = {
    "accounts": ("accounts.bean", MARK_ACCOUNTS_IN, MARK_ACCOUNTS_OUT),
    "opening": ("opening.bean", MARK_OPENING_IN, MARK_OPENING_OUT),
}


def can_write(root, which):
    """该文件现在能否自动写入（不存在 / 空 / 已有标记块 → 能）。"""
    name, mark_in, _ = TARGETS[which]
    p = Path(root) / name
    if not p.exists():
        return True
    text = p.read_text(encoding="utf-8")
    return (not text.strip()) or (mark_in.split("（")[0] in text)


def _snippet(which, body):
    _, mark_in, mark_out = TARGETS[which]
    return "\n".join([mark_in, ""] + list(body) + [mark_out]) + "\n"


def _save(root, which, clean, body, writer):
    try:
        return {"mode": "written", "status": writer(), "count": len(clean),
                "path": TARGETS[which][0]}
    except ManualFileError as e:
        return {"mode": "snippet", "count": len(clean),
                "path": TARGETS[which][0], "snippet": _snippet(which, body),
                "reason": str(e)}


def save_accounts(root, decls, *, from_client=False, queries, write_block):
    ""













    root = Path(root)
    from core import account_dates
    known={row['account']:row for row in list_accounts(root)}
    incoming=[]
    for value in decls:
        d=dict(value)
        if not isinstance(d.get('account'), str):
            raise BookingError('请填写科目。', 'account')
        d['account'] = d['account'].strip()
        previous=known.get(d['account'])
        if from_client:
            if d['account'].startswith(('Assets:Managed:', 'Liabilities:Managed:')) or any(
                    key.startswith('managed_') for key in d):
                raise BookingError('请从账户管理入口登记或查看此账户。', 'account')
            for field in ('cn_l2', 'note'):
                value = d.get(field) or ''
                if not isinstance(value, str) or any(c in value for c in '\r\n'):
                    raise BookingError('请填写单行文字。', field)
            product = d.get('account_product')
            if product is not None:
                if product != CREDIT_CARD:
                    raise BookingError('请选择支持的账户用途。', 'account_product')
                _card_request(root, d, previous, queries.report_files.policy_files)
            for key in (*USER_ACCOUNT_FIELDS, *MEASUREMENT_FIELDS):
                d.pop(key, None)
            if product == CREDIT_CARD:
                d['account_product'] = CREDIT_CARD
        if from_client and d.get('technical_open'):
            if not previous or not previous.get('technical_open'):
                raise BookingError('不能把真实账户的启用日期改成技术声明。','technical_open')
        if previous and previous.get('technical_open') and d.get('date') in (None,''):
            d['date']=previous['date'];d['technical_open']=True
        if from_client and previous and not previous.get('technical_open') and d.get('date')==account_dates.TECHNICAL_OPEN:
            raise BookingError('这个账户已有真实启用日期，不能改成无下界的技术声明。','date')
        incoming.append(d)
    decls=incoming
    merged = merge_account_decls(root, decls)
    for d in decls:
        previous=known.get(d.get('account'))
        if previous and previous.get('technical_open') and d.get('date') not in (None,'',account_dates.TECHNICAL_OPEN):
            try:when=calendar_date.fromisoformat(d['date'])
            except (TypeError,ValueError):raise BookingError('请填写有效的实际启用日期。','date') from None
            from core.journal.core import data
            referenced=[e.date for e in queries.load(root).entries
                        if (isinstance(e,data.Transaction) and any(p.account==d['account'] for p in e.postings))
                        or (not isinstance(e,data.Open) and getattr(e,'account',None)==d['account'])]
            if referenced and min(referenced)<when:
                raise BookingError('已有早于这个日期的记录，请先核对实际启用日与历史资料。','date')
            for row in merged:
                if row['account']==d['account']:row['date']=d['date'];row.pop('technical_open',None)
    closes_all = dict(block_closes(root))
    kept = {d["account"] for d in merged}
    closes = [{"account": a, "date": d}
              for a, d in sorted(closes_all.items()) if a not in kept]
    clean = _validated_accounts(root, merged)
    body = render_accounts_block(clean, closes)
    return _save(root, "accounts", clean, body,
                 lambda: _write_accounts_block(root, clean, closes, write_block=write_block))


def plan_template_accounts(root, decls):
    ""












    root = Path(root)
    have = {r["account"] for r in list_accounts(root)}
    create, skipped, seen = [], [], set()
    for d in decls:
        acc = (d.get("account") or "").strip()
        if acc in seen:
            continue
        seen.add(acc)
        if acc in have:
            skipped.append(acc)
            continue
        try:
            create.append(validate_account(
                d, have | {c["account"] for c in create}))
        except BookingError as e:


            e.account = acc
            raise
    return {"create": create, "skipped": skipped}


def ensure_template_accounts(root, decls, plan=None, *, queries, write_block):
    """按 `plan_template_accounts` 的结论落盘：只建真正新的，其余跳过。

    响应在 `save_accounts` 的形状上加两组名单：`created`（本次新建）与
    `skipped`（已存在、未动）。一个都不用建时**不写文件**，`mode` 为
    `unchanged`、`count` 为 0。
    """
    plan = plan if plan is not None else plan_template_accounts(root, decls)
    created = [d["account"] for d in plan["create"]]
    if not plan["create"]:
        return {"mode": "unchanged", "count": 0, "path": TARGETS["accounts"][0],
                "created": [], "skipped": list(plan["skipped"])}
    out = save_accounts(root, plan["create"], queries=queries, write_block=write_block)
    return {**out, "created": created, "skipped": list(plan["skipped"])}


def merge_account_decls(root, new_decls):
    ""






    root = Path(root)
    existing = block_accounts(root)
    if not existing:
        return list(new_decls)
    known = {r["account"]: r for r in list_accounts(root)}
    closed = block_closes(root)
    merged = []
    for name in sorted(existing):
        r = known.get(name)
        if not r:
            continue
        d = {"account": r["account"],
             "currencies": list(r["currencies"]),
             "cn_l1": r["cn_l1"], "cn_l2": r["cn_l2"],
             "date": r["date"], "note": "",
             **{key: r[key] for key in (*USER_ACCOUNT_FIELDS, *MEASUREMENT_FIELDS) if key in r}}
        # 停用是块内的一等事实，与 open 同进同出。只认**块内**那份 close：
        # 块外的手工 close 搬进来就成了第二条，账本当场加载失败。
        if name in closed:
            d["closed_date"] = closed[name]
        merged.append(d)
    have = {d["account"] for d in merged}
    merged += [d for d in new_decls if d["account"] not in have]
    return merged



















U_ACCOUNT_RE = re.compile(r"^(?:Expenses|Income|Assets|Liabilities):User:U([0-9]{4,})$")
U_SEGMENT = "User"
# 类别名长度上限：与 `queue_api` 富化展示、序时账 l2 列的取值域同量级。
NAME_MAX = 30


def _user_serial_taken(root):
    ""






    names = {r["account"] for r in list_accounts(root)}
    names |= set(deleted_accounts(root))
    out = set()
    for n in names:
        m = U_ACCOUNT_RE.fullmatch(n)
        if m:
            out.add(int(m.group(1)))
    return out


def mint_user_account(root, side):
    ""




    r = SIDE_ROOT.get(side)
    if r is None:
        raise BookingError(f"side 只能是 exp（支出）或 inc（收入）：{side or '（空）'}",
                           "side")
    n = max(_user_serial_taken(root), default=0) + 1
    return f"{r}:{U_SEGMENT}:U{n:04d}"


def opening_date(root):
    ""






    ds = [r["date"] for r in list_accounts(root) if r.get("date")]
    if ds:
        return min(ds)
    from datetime import date as _date
    return _date.today().isoformat()


def _taken_names(root, side):
    ""








    gone = deleted_accounts(root)
    r = SIDE_ROOT[side]
    cats, accts = set(), set()
    for row in list_accounts(root):
        if row["closed"] or row["account"] in gone:
            continue
        name = (row["cn_l2"] or "").strip()
        if not name:
            continue
        if row["root"] == r:
            cats.add(name)
        elif row["root"] in ("Assets", "Liabilities"):
            accts.add(name)
    try:
        from core import account_identity
        # `write=False`：查重是只读的问句，不该顺手把注册表写一遍。
        # 只取**资金账户**那些条目——注册表给账本里每个科目都发身份
        # （收支科目也在册，type='other'），把它们算成「账户名」的话，
        # 支出「餐饮」会挡住收入侧建一个也叫「餐饮」的类别，而那两个
        # 根本不会出现在同一个下拉里
        for row in account_identity.generate(root):
            if not any(a.startswith(("Assets:", "Liabilities:"))
                       for a in (row.get("beancount_accounts") or [])):
                continue
            nm = (row.get("name") or "").strip()
            if nm:
                accts.add(nm)
    except Exception:
        # 注册表算不出来（半搭好的工作区）不该挡住建类别——
        # 科目侧的查重已经覆盖了绝大多数撞名
        pass
    return cats, accts


def validate_user_category(root, payload, *, policy_files):
    """校验 `{side, cn_l1, name, note?}`，返回可交给 `save_accounts` 的声明。

    词表外的 cn_l1 在这里就拒（并由路由回显 `vocab`），不等到
    `validate_account` 的全量枚举闸——那条闸的报错会把 24 个一级科目
    全印出来，其中 17 个是用户根本不该看见的。
    """
    p = payload or {}
    side = str(p.get("side") or "").strip()
    if side not in SIDE_ROOT:
        raise BookingError(
            f"side 只能是 exp（支出）或 inc（收入）：{side or '（空）'}", "side")
    cn_l1 = str(p.get("cn_l1") or "").strip()
    allowed = CN_L1_USER_CREATABLE[side]
    if cn_l1 not in allowed:
        raise BookingError(
            f"「{cn_l1 or '（空）'}」不是可新建的一级分类。"
            f"{'支出' if side == 'exp' else '收入'}只能选："
            f"{'、'.join(allowed)}", "cn_l1")
    name = str(p.get("name") or "").strip()
    if not name:
        raise BookingError("请给这个类别起个名字", "name")
    if len(name) > NAME_MAX:
        raise BookingError(f"类别名最多 {NAME_MAX} 个字：{name}", "name")
    if ":" in name or '"' in name:
        raise BookingError("类别名不能含冒号或引号", "name")
    cats, accts = _taken_names(root, side)
    if name in cats:
        raise BookingError(f"已经有一个叫「{name}」的类别了", "name")
    if name in accts:
        raise BookingError(f"「{name}」已经被一个账户占用，换个名字", "name")


    account = mint_user_account(root, side)
    require_not_deleted(account, deleted_accounts(root))
    return {
        "account": account,
        # 币种给全表：类别不是资金账户，不该因为「当初建它时只有 CNY」
        # 而在记一笔 HKD 支出时被 beancount 拒掉
        "currencies": policy_files.currencies(root),
        "cn_l1": cn_l1,
        "cn_l2": name,
        "date": opening_date(root),
        "note": str(p.get("note") or "").strip(),
    }


def create_user_category(root, payload, *, queries, write_block):
    ""





    root = Path(root)
    if isinstance(payload, dict) and payload.get("side") in tuple(COUNTER_SIDES):
        # The HTTP publication boundary holds the workspace lock across both
        # the catalog read/ID allocation and the non-locking block writer.
        return create_counter_leaf(root, payload, queries=queries, write_block=write_block)
    if isinstance(payload, dict) and "intent" in payload:
        raise BookingError("此处不支持新建往来对象。", "intent")
    decl = validate_user_category(root,payload,policy_files=queries.report_files.policy_files)
    res = save_accounts(root, [decl], queries=queries, write_block=write_block)
    return {
        "account": decl["account"],
        "cn_l1": decl["cn_l1"],
        "cn_l2": decl["cn_l2"],
        "side": "exp" if decl["account"].startswith("Expenses:") else "inc",
        "mode": res.get("mode"),
        "created": res.get("mode") == "written",
        **({"snippet": res["snippet"], "reason": res.get("reason", "")}
           if res.get("mode") == "snippet" else {}),
    }


def create_counter_leaf(root, payload, *, queries, write_block, reuse=True):
    ""
    from core.domain.decision_rules import counter_account_leaf
    from core.review_inputs import account_catalog

    side = payload["side"]
    distinct = "intent" in payload
    if distinct and (side != "counter" or not reuse or payload["intent"] != "create_distinct"):
        raise BookingError("请选择新建往来对象。", "intent")
    main_root, group = COUNTER_SIDES[side]
    if payload.get("cn_l1") != group and not (side == "counter" and payload.get("cn_l1") is None):
        raise BookingError(f"请选择{group}作为一级科目", "cn_l1")
    name = payload.get("name")
    name = name.strip() if isinstance(name, str) else ""
    if not name or len(name) > NAME_MAX or any(c in name for c in (':', '"', '\n', '\r', '\\')):
        raise BookingError(f"科目名称须为1至{NAME_MAX}个字，不能包含冒号、引号或换行", "name")
    note = payload.get("note", "")
    if not isinstance(note, str) or any(c in note for c in ("\n", "\r")):
        raise BookingError("说明请写在一行内", "note")
    note = note.strip()
    if distinct:
        markers = (MARK_ACCOUNTS_IN.split("（")[0], MARK_ACCOUNTS_OUT)
        if any(marker in name for marker in markers) or not name.isprintable():
            raise BookingError("请输入有效的往来对象名称。", "name")
        if note and (len(note) > 80 or not note.isprintable() or any(marker in note for marker in markers)):
            raise BookingError("区分信息须为一行，最多 80 个字。", "note")

    policy_files = queries.report_files.policy_files
    rows = account_catalog(root, policy_files=policy_files)
    if distinct:
        homonyms = [row for row in rows.values() if counter_account_leaf(row) and counter_note(row["name"]) == name]
        matches = [row["counter_label"] for row in homonyms]
        if homonyms and not note:
            raise BookingError("请输入区分信息，或返回选择已有对象。", "note", matches=matches)
        if any(counter_note(row.get("counterparty_detail")) == note for row in homonyms):
            raise BookingError("这个区分信息已用过。请改填或返回选择。", "note", matches=matches)
    else:
        scoped = {row["account"]: row for row in rows.values() if row["root"] == main_root
                  and row["cn_l2"] == name and (side == "liability" or row["cn_l1"] == group)}
        if reuse:
            for row in rows.values():
                if row.get("counter_origin") and name in (row.get("name"), row["cn_l2"]):
                    primary = row.get("counter_primary", row["account"])
                    scoped[primary] = rows[primary]
                    if primary != row["account"]:
                        scoped.pop(row["account"], None)
        if scoped:
            row = next(iter(scoped.values()))
            if reuse and len(scoped) == 1 and counter_account_leaf(row):
                return {"account": row["account"], "cn_l1": row["cn_l1"], "cn_l2": row["name"],
                        "currencies": row["currencies"], "side": side, "mode": "existing", "created": False,
                        "counter_origin": row["counter_origin"], "counter_label": row["counter_label"]}
            raise BookingError("已有同名科目，请选择可用的科目或换一个名称", "name")

    number = max(_user_serial_taken(root), default=0) + 1
    account = f"{main_root}:{U_SEGMENT}:U{number:04d}"
    require_not_deleted(account, deleted_accounts(root))
    declaration = {"account": account, "date": opening_date(root), "currencies": [],
                   "cn_l1": group, "cn_l2": name}
    if note:
        declaration["counterparty_detail" if distinct else "note"] = note
    if reuse:
        declaration["counterparty_unified"] = True
    presentation = {}
    if reuse:
        proposed = {**rows, account: declaration}
        identity = counterparty_identities(proposed)[account]
        presentation = {key: identity[key] for key in ("counter_origin", "counter_label")}
    result = save_accounts(root, [declaration], queries=queries, write_block=write_block)
    return {"account": account, "cn_l1": group, "cn_l2": name,
            "currencies": declaration["currencies"], "side": side,
            "mode": result["mode"], "created": result["mode"] == "written",
            **presentation,
            **({"snippet": result["snippet"], "reason": result.get("reason", "")}
               if result["mode"] == "snippet" else {})}


def create_party_liability(root,payload, *, queries, write_block):
    """User-language entry to the existing account registration writer."""
    p=payload or {}
    if not isinstance(p,dict) or set(p)-{"name","note"}:
        raise BookingError("请填写往来账户名称和说明","name")
    result = create_counter_leaf(root, {
        "side": "liability", "cn_l1": PAYABLE_CN_L1,
        "name": str(p.get("name") or ""), "note": str(p.get("note") or ""),
    }, queries=queries, write_block=write_block, reuse=False)
    return {**{key: result[key] for key in ("account", "cn_l1", "currencies", "mode", "created")},
            "name": result["cn_l2"], **({"snippet": result["snippet"]} if "snippet" in result else {})}


def link_counterparty(root, payload, *, policy_files, writer, apply=False):
    ""
    from io import BytesIO
    from core.journal.core.data import Open
    from core.journal.parser import parser
    from core.domain.account_vocabulary import historical_counterparty_leaf
    from core.review_inputs import account_catalog

    if not isinstance(payload, dict) or set(payload) - {"primary_account", "legacy_account", "name"}:
        raise BookingError("请按科目编号明确指定主科目和历史科目", "primary_account")
    primary, legacy = (payload.get(key) for key in ("primary_account", "legacy_account"))
    name = payload.get("name", "")
    if not isinstance(name, str) or len(name.strip()) > NAME_MAX or any(c in name for c in (":", '"', "\r", "\n", "\\")):
        raise BookingError(f"显示名称不得超过 {NAME_MAX} 字，不能含冒号、引号或换行", "name")
    name = name.strip()
    rows = account_catalog(root, policy_files=policy_files)
    first = rows.get(primary) if isinstance(primary, str) else None
    second = rows.get(legacy) if isinstance(legacy, str) else None
    if (not first or first["root"] != "Assets" or not first["available"]
            or not first.get("counter_origin") or first.get("counterparty_primary")):
        raise BookingError("请选择可用的往来主明细。", "primary_account")
    if not second or primary == legacy or not historical_counterparty_leaf(second):
        raise BookingError("历史科目应为普通个人往来负债明细或旧往来应收，不能使用独立主明细。", "legacy_account")
    previous_owner = second.get("counterparty_primary")
    if previous_owner not in (None, primary):
        raise BookingError("这条历史往来已归到其他对象。", "legacy_account")
    if previous_owner and second.get("counter_primary") != primary:
        raise BookingError("这条历史往来的既有关联无法核实。请检查科目登记。", "legacy_account")
    members = [row for row in rows.values() if row.get("counterparty_primary") == primary]
    if any(row.get("counter_primary") != primary for row in members):
        raise BookingError("此对象已有无法核实的历史关联。请检查科目登记。", "primary_account")
    marker = first.get("counterparty_unified")
    if marker is not None and marker is not True:
        raise BookingError("主科目的历史往来标记无效，请核查登记文件", "primary_account")
    if name and first.get("counterparty_name") not in (None, name):
        raise BookingError("主科目已有不同的显示名称，请核查已登记的关系", "name")
    additions = {primary: {}, legacy: {}}
    if marker is not True:
        additions[primary]["counterparty_unified"] = "TRUE"
    if name and not first.get("counterparty_name"):
        additions[primary]["counterparty_name"] = json.dumps(name, ensure_ascii=False)
    if not previous_owner:
        additions[legacy]["counterparty_primary"] = json.dumps(primary)
        additions[legacy]["counterparty_link_explicit"] = "TRUE"

    result = {"account": primary, "linked_account": legacy,
              "name": name or first.get("counterparty_name") or first["cn_l2"],
              "existing_members": len(members), "mode": "existing"}
    previous = writer.previous
    entries, errors, _ = parser.parse_file(BytesIO(previous), report_filename=str(writer.path))
    directives = [entry for entry in entries if isinstance(entry, Open) and entry.account in additions]
    if errors or sorted(entry.account for entry in directives) != sorted(additions):
        raise BookingError("科目登记无法读出唯一的原始声明，请保留文件核查", "primary_account")
    if not any(additions.values()):
        return result
    if not apply:
        return {**result, "mode": "planned"}

    newline = "\r\n" if b"\r\n" in previous else "\n"
    lines = previous.decode("utf-8").splitlines(keepends=True)
    for entry in sorted(directives, key=lambda entry: entry.meta["lineno"], reverse=True):
        row = entry.meta["lineno"]
        new = [f"  {key}: {value}{newline}" for key, value in additions[entry.account].items()]
        if new and not lines[row - 1].endswith(("\n", "\r")):
            lines[row - 1] += newline
        lines[row:row] = new
    updated = "".join(lines).encode("utf-8")
    _, errors, _ = parser.parse_file(BytesIO(updated), report_filename=str(writer.path))
    if errors:
        raise BookingError("关联后的科目文件无法安全读取，已保留原文件", "primary_account")
    writer.replace(writer.path, updated)
    return {**result, "mode": "written"}









_YEAR_RE = re.compile(r"^[0-9]{4}$")
_MM_RE = re.compile(r"^[0-9]{2}$")


def mentions(text, account):
    """科目名在文本里出现过（**整名匹配**）。

    不能裸 `in`：`Assets:CN:Alipay` 会命中 `Assets:CN:Alipay:Yuebao` 的每一行，
    于是「停用支付宝余额」会把余额宝的流水一起算成受影响——毁史向导里
    这条误差直接变成多删几个月的原始件。
    """
    return re.search(r"(?<![A-Za-z0-9:-])" + re.escape(account)
                     + r"(?![A-Za-z0-9:-])", text) is not None


def month_files(root):
    """`[(月份, 月账本文件)]`，升序。"""
    ld = Path(root) / "ledger"
    out = []
    if not ld.is_dir():
        return out
    for ydir in sorted(ld.iterdir()):
        if not (ydir.is_dir() and _YEAR_RE.fullmatch(ydir.name)):
            continue
        for f in sorted(ydir.glob("*.bean")):
            if _MM_RE.fullmatch(f.stem):
                out.append((f"{ydir.name}-{f.stem}", f))
    return out


def account_months(root, account):
    """该科目在哪些月的账里出现过（扫月账本文本，升序）。"""
    return [m for m, f in month_files(root)
            if mentions(f.read_text(encoding="utf-8"), account)]


# 引用扫描跳过的目录：已出具的口径与回收站。摘除一条科目声明碰不到它们
# （结账归档自带 `inputs/accounts.bean` 快照，重放照旧成立）。
_REF_SKIP_DIRS = frozenset({"reports", "archives", "trash", "runs", ".git"})
# 这四类文件里但凡还挂着这个科目，下一次 apply/close 就会**重新生成**引用
# 它的分录——此刻摘掉声明等于给未来埋一颗加载失败。
_REF_SCAN_CONFIG = ("config/rules.yaml", "config/durables.yaml",
                    "config/policy.yaml")


def _mentions_file(p, account):
    try:
        return mentions(p.read_text(encoding="utf-8"), account)
    except (OSError, UnicodeDecodeError):
        return False


def references(root, account):
    """账本里还有哪些文件提到这个科目（`accounts.bean` 的声明本身不算）。

    返回相对路径列表（升序）。**空列表 = 零引用 = 声明可以摘掉。**

    这是「科目还能不能被摘除」的**唯一判据**，也是零交易科目可以当场直删的
    唯一理由——`drop_account()` 的每个调用方都问这一份，绝不各扫各的。

    扫的是**输入**不是产出：`ledger/**.bean`（含 `extracted-<月>.bean` 这种
    提取中间件）、根下各 bean 文件、`config/` 里三份会生成分录的配置、
    以及 `review/<月>.yaml` 里还没应用的队列决定。
    """
    root = Path(root)
    out = []
    for p in sorted(root.rglob("*.bean")):
        rel = p.relative_to(root).as_posix()
        if rel == "accounts.bean" or rel.split("/")[0] in _REF_SKIP_DIRS:
            continue
        if _mentions_file(p, account):
            out.append(rel)
    for rel in _REF_SCAN_CONFIG:
        p = root / rel
        if rel == "config/rules.yaml" and p.is_file():
            # Historical targets cannot create new postings. Only the live rows
            # (including paused rows) still depend on an account declaration.
            try:
                doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
                if isinstance(doc, dict):
                    if any(row["account"] == account for row in doc.get("rules") or []):
                        out.append(rel)
                    continue
            except (OSError, UnicodeError, KeyError, TypeError, yaml.YAMLError):
                pass  # Fall back to the conservative original text scan.
        if p.is_file() and _mentions_file(p, account):
            out.append(rel)
    rv = root / "review"
    if rv.is_dir():
        for p in sorted(rv.glob("*.yaml")):
            if _mentions_file(p, account):
                out.append(f"review/{p.name}")
    return sorted(set(out))


def open_month_activity(root, account, *, is_closed):
    ""




    return [m for m in account_months(root, account) if not is_closed(root, m)]


def close_account(root, account, date, *, write_block, is_closed):
    ""












    root = Path(root)
    acc = (account or "").strip()
    if not ACCOUNT_RE.fullmatch(acc):
        raise BookingError(f"科目名不合法：{acc or '（空）'}", "account")
    d = (date or "").strip()
    if not DATE_RE.fullmatch(d):
        raise BookingError(f"停用日应为 YYYY-MM-DD：{d or '（空）'}", "date")

    row = next((r for r in list_accounts(root) if r["account"] == acc), None)
    if row is None:
        raise BookingError(f"科目未登记，无从停用：{acc}", "account")
    warnings = open_month_activity(root, acc, is_closed=is_closed)

    if row["closed"]:
        return {"mode": "unchanged", "account": acc, "count": 0,
                "path": "accounts.bean", "closed_date": row["closed_date"],
                "warnings": warnings}
    if d < row["date"]:
        raise BookingError(
            f"停用日（{d}）不能早于开户日（{row['date']}）", "date")

    from core.application import managed_accounts
    if managed_accounts.change_status(root, acc, stop=d):
        return {"mode": "written", "status": "appended", "account": acc,
                "count": 1, "path": "accounts.bean", "closed_date": d, "warnings": warnings}

    merged = merge_account_decls(root, [])
    hit = next((x for x in merged if x["account"] == acc), None)
    closes_all = dict(block_closes(root))
    if hit is not None:
        hit["closed_date"] = d
    else:
        closes_all[acc] = d
    kept = {x["account"] for x in merged}
    closes = [{"account": a, "date": dd}
              for a, dd in sorted(closes_all.items()) if a not in kept]
    clean = _validated_accounts(root, merged) if merged else []
    try:
        status = _write_accounts_block(root, clean, closes, write_block=write_block)
        return {"mode": "written", "status": status, "account": acc,
                "count": 1, "path": "accounts.bean", "closed_date": d,
                "warnings": warnings}
    except ManualFileError as e:
        return {"mode": "snippet", "account": acc, "count": 1,
                "path": "accounts.bean", "closed_date": d,
                "snippet": _snippet("accounts",
                                    render_accounts_block(clean, closes)),
                "reason": str(e), "warnings": warnings}


def reopen_account(root, account, *, write_block):
    ""



















    root = Path(root)
    acc = (account or "").strip()
    if not ACCOUNT_RE.fullmatch(acc):
        raise BookingError(f"科目名不合法：{acc or '（空）'}", "account")

    row = next((r for r in list_accounts(root) if r["account"] == acc), None)
    if row is None:
        raise BookingError(f"科目未登记，无从启用：{acc}", "account")
    if not row["closed"]:
        return {"mode": "unchanged", "account": acc, "count": 0,
                "path": "accounts.bean", "closed_date": None}

    from core.application import managed_accounts
    if managed_accounts.change_status(root, acc):
        return {"mode": "written", "status": "replaced", "account": acc,
                "count": 1, "path": "accounts.bean", "closed_date": None}

    closes_all = dict(block_closes(root))
    if acc not in closes_all:
        raise BookingError(
            f"科目 {acc} 的停用指令写在自动块之外（accounts.bean 手工维护的"
            f"那部分，停用日 {row['closed_date']}），程序不代删——请自行删掉"
            "那一行。块内的内容保持不变。", "account")

    merged = merge_account_decls(root, [])
    hit = next((x for x in merged if x["account"] == acc), None)
    if hit is not None:
        hit.pop("closed_date", None)
    closes_all.pop(acc, None)
    kept = {x["account"] for x in merged}
    closes = [{"account": a, "date": dd}
              for a, dd in sorted(closes_all.items()) if a not in kept]
    clean = _validated_accounts(root, merged) if merged else []
    try:
        status = _write_accounts_block(root, clean, closes, write_block=write_block)
        return {"mode": "written", "status": status, "account": acc,
                "count": 1, "path": "accounts.bean", "closed_date": None}
    except ManualFileError as e:
        return {"mode": "snippet", "account": acc, "count": 1,
                "path": "accounts.bean", "closed_date": None,
                "snippet": _snippet("accounts",
                                    render_accounts_block(clean, closes)),
                "reason": str(e)}












def drop_account(root, account, *, write_block):
    """把一个科目的 open（及块内 close）声明从 accounts.bean 自动块摘掉。

    · **只动自动块**：声明写在块外的是用户手写的，程序不代删——报错说清
      在哪一行，由人自己处理（与建账页「不猜着往手工文件里插内容」同源）。
    · **幂等**：科目已经不在了返回 `mode="absent"`，不写盘。
    · **合并语义**（坑 37）：整块按 `merge_account_decls` 重生成，块里其余
      科目连同它们的停用日原样保留。
    · 块内那些「无 open 相伴的独立 close」（科目登记在块外时 `close_account`
      会写这种）照样搬回去——整块是覆盖写的，不搬就等于把别人的停用抹了。
    · **调用前必须确认零引用**。本函数不校验这一点：它没有账本全局视野，
      硬要在这儿扫一遍就是第二份「哪些地方引用了科目」的实现。
    """
    root = Path(root)
    acc = (account or "").strip()
    if not ACCOUNT_RE.fullmatch(acc):
        raise BookingError(f"科目名不合法：{acc or '（空）'}", "account")

    known = {r["account"] for r in list_accounts(root)}
    in_block = block_accounts(root)
    closes_all = block_closes(root)
    if acc not in known and acc not in closes_all:
        return {"mode": "absent", "account": acc, "count": 0,
                "path": "accounts.bean"}
    if acc not in in_block and acc not in closes_all:
        raise BookingError(
            f"科目 {acc} 的声明写在自动块之外（accounts.bean 手工维护的部分），"
            "程序不代删——请自行删掉那几行。块内的内容保持不变。",
            "account")

    merged = [d for d in merge_account_decls(root, [])
              if d["account"] != acc]
    kept = {d["account"] for d in merged}
    closes = [{"account": a, "date": d}
              for a, d in sorted(closes_all.items())
              if a != acc and a not in kept]
    clean = _validated_accounts(root, merged) if merged else []
    try:
        status = _write_accounts_block(root, clean, closes, write_block=write_block)
        return {"mode": "written", "status": status, "account": acc,
                "count": 1, "path": "accounts.bean"}
    except ManualFileError as e:
        return {"mode": "snippet", "account": acc, "count": 1,
                "path": "accounts.bean",
                "snippet": _snippet("accounts",
                                    render_accounts_block(clean, closes)),
                "reason": str(e)}


def write_opening(root, rows, *, write_block, policy_files):
    result = save_opening(root, rows, write_block=write_block, policy_files=policy_files)
    if result["mode"] == "snippet":
        raise ManualFileError(Path(root) / "opening.bean", MARK_OPENING_IN, MARK_OPENING_OUT, "生成期初余额")
    return result["status"]


def save_opening(root, rows, *, write_block, policy_files, expected_revision=None):
    root = Path(root)
    clean = _validated_opening(root, rows)
    pol = policy_files.optional_projection(root)
    state = opening_state(root, pol)
    if expected_revision is not None and expected_revision != state["opening_revision"]:
        raise OpeningConflict("期初余额或科目已变化，请刷新后核对。", "opening_revision")
    if state.get("opening_blocked"):
        raise BookingError("无法完整识别期初余额自动区块，请检查 opening.bean。", "rows")
    existing = state["opening_rows"]
    if existing is None:
        return dict(mode="snippet", count=len(clean), path="opening.bean",
                    snippet=_snippet("opening", render_opening_block(clean, pol=pol)))
    merged = {_opening_key(r): r for r in existing}
    merged.update((_opening_key(r), r) for r in clean)
    body = render_opening_block(merged.values(), pol=pol)
    try:
        roundtrip = _opening_rows(_snippet("opening", body), pol)
    except ValueError:
        roundtrip = None
    if roundtrip != list(merged.values()):
        raise BookingError("同一科目的补差日期有歧义，请分开核对。", "pad_date")
    status = _write_opening(root, body, write_block=write_block)
    return dict(mode="written", status=status, path="opening.bean", count=len(clean))


def _body_of(pol):
    """genesis.body 的形状：policy.yaml 去掉 locked/profile/version。"""
    return {k: v for k, v in pol.items()
            if k not in ("locked", "profile", "version")}


def body_sha(body):
    """与既有 genesis.sha256 同一约定（已对现有基线反推验证）。"""
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, ensure_ascii=False,
                   default=str).encode("utf-8")).hexdigest()


def genesis_state(root, *, policy_files):
    """基线冻结与否，以及当前政策是否已偏离它。**读该工作区自己的 config**。"""
    if policy_files.optional_projection(root) is None:
        return _genesis_state(None,{})
    pol, changes = policy_files.pair(root)
    return _genesis_state(pol,changes)


def _genesis_state(pol,ch):
    if pol is None:
        return {"frozen": False, "policy_missing": True, "month": None,
                "sha256": None, "current_sha256": None, "drifted": None,
                "locked": [], "drift_locked": []}
    g = ch["genesis"]
    cur = _body_of(pol)
    base = {"policy_missing": False, "current_sha256": body_sha(cur),
            "locked": list(pol.get("locked") or [])}
    if not g:
        return {**base, "frozen": False, "month": None, "sha256": None,
                "drifted": None, "drift_locked": []}
    return {
        **base,
        "frozen": True,
        "month": g.get("month"),
        "sha256": g.get("sha256"),
        # 非 locked 键漂移是允许的（政策变更页走 amendments），这里只做提示
        "drifted": body_sha(cur) != g.get("sha256"),
        "drift_locked": policy.verify_frozen(pol,ch),
    }


def freeze_genesis(root, month, *, pol=None, publication, require_write):
    """把当前 policy.yaml 冻结成首次结账基线。**只允许做一次**。

    已有基线时拒绝重冻：genesis 是冻结闸的比对基准（坑 21），重冻等于把
    已经漂掉的值追认成基线，整道闸门就白设了。真要改口径走政策变更页
    （amendments，留生效月与理由）。
    """
    if not MONTH_RE.fullmatch(str(month or "")):
        raise BookingError(f"月份格式应为 YYYY-MM：{month}", "month")
    with publication.locked(root) as physical:
        require_write(physical)
        return _freeze_genesis(physical,month,pol,publication=publication)


def _freeze_genesis(root, month, pol, *, publication):
    before = publication.documents(root)
    raw = before["config/policy-changes.yaml"]
    doc = (yaml.safe_load(raw) or {}) if raw is not None else {}
    if doc.get("genesis"):
        raise BookingError(
            f"基线已于 {doc['genesis'].get('month')} 冻结，不能重冻。"
            "冻结闸以它为比对基准，重冻等于把已漂移的值追认成基线。"
            "要改口径请走会计政策变更页（留生效月与变更理由）。", "genesis")

    projection = before["config/policy.yaml"]
    current = (yaml.safe_load(projection) or {}) if projection is not None else None
    if pol is None:
        pol = current
    if pol is None:
        raise BookingError(
            "本工作区没有 config/policy.yaml，没有可冻结的会计政策", "policy")
    # 冻结前先过一遍「写了但没实现」的校验——把一个假旋钮冻进基线，
    # 之后每次结账都会拿它比对，错得更久
    policy.validate(pol)

    body = _body_of(pol)
    doc.setdefault("version", 1)
    doc["genesis"] = {"month": str(month), "sha256": body_sha(body), "body": body}
    doc.setdefault("amendments", [])
    timeline = yaml.safe_dump(doc,allow_unicode=True,sort_keys=False,width=100).encode("utf-8")
    publication.freeze_genesis_timeline(root,before=before,timeline=timeline)
    return _genesis_state(current,doc)
