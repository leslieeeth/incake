"""Month-aware matching and atomic edits to a ledger’s local keyword rules."""
import hashlib
import json
import os
import re
from pathlib import Path

import yaml

from core.domain.merchant_rules import (
    transaction_direction, decode_rows, active_rules,
    GENERIC_REFUND_DETAIL, RuleError, cash_direction, direction_allows,
    directional_uncategorized, generic_refund_keyword, guard_learning, rule_direction, safe_rule,
)
from core.domain.merchant_rules import match_detail as _match_detail

# 与 policy.py 同一约定：子进程带 LEDGER_ROOT 时读该工作区的规则
_PATH = (Path(os.environ["LEDGER_ROOT"]) / "config" / "rules.yaml"
         if os.environ.get("LEDGER_ROOT")
         else Path(__file__).with_name("rules.yaml"))
_cache: dict = {}


class Conflict(Exception):
    """`rev` 对不上（409）：规则文件在本次编辑期间被改过。"""

    def __init__(self, rev):
        self.rev = rev
        super().__init__("规则库在你查看之后被改过了，请重看最新规则再决定")


def rules_path(root):
    """该工作区的规则文件路径。**唯一实现**——三处 `Path(root)/"config"/
    "rules.yaml"` 的手写拼接（rule_preview / close_month / 本模块）
    从此指着同一个函数。"""
    return Path(root) / "config" / "rules.yaml"


def rev_of(path):
    """规则文件的版本号：`sha256(文件字节)[:16]`，不存在为空串。

    与 `core/queue_api.rev_of` 同一套理由（不用 mtime）：Windows 的文件
    时间戳粒度可达 ~15ms，同一节拍内的两次写会拿到相同 mtime，乐观锁
    静默失效。
    """
    p = Path(path)
    if not p.exists():
        return ""
    return hashlib.sha256(p.read_bytes()).hexdigest()[:16]


def load_rules(path=None, month=None, *, include_generic=False, fresh=False, include_disabled=False):
    p = Path(path) if path else _PATH
    key = str(p.absolute())
    try:
        raw = p.read_bytes()
    except FileNotFoundError:
        _cache.pop(key, None)
        return []
    # Equal-length edits can share a timestamp. Hash and parse one snapshot
    # so a concurrent save cannot attach one revision to a different payload.
    revision = hashlib.sha256(raw).digest()
    hit = _cache.get(key)
    if not fresh and hit is not None and hit[0] == revision:
        rules = hit[1]
    else:
        rules = decode_rows(yaml.safe_load(raw.decode("utf-8")) or {})
        _cache[key] = (revision, rules)
    rules = active_rules(rules, month, include_disabled=include_disabled)
    if include_generic:
        return rules
    return [clean for r in rules if (clean := safe_rule(r))["keywords"]]


def learning_conflict(rules, keywords, account, month):
    """Check the whole book. Matching itself still uses ordered, active rows."""
    direction = rule_direction({"account": account})
    key = frozenset(keywords or ())
    if not key or direction not in ("in", "out"):
        return None
    for index, row in enumerate(rules):
        if rule_direction(row) != direction or frozenset(map(str, row["keywords"])) != key:
            continue
        start = row.get("effective_from")
        if row.get("enabled") is False:
            kind = "disabled"
        elif start and month and str(start) > month:
            kind = "future"
        else:
            kind = "active" if row["account"] == account else "other"
        return dict(index=index, kind=kind, account=row["account"], effective_from=start)
    return None


def guard_review_learning(root, keywords, *, account, direction, month, pending=()):
    guard_learning(keywords, account=account, direction=direction)
    if not keywords:
        return
    rows = load_rules(rules_path(root), include_disabled=True, include_generic=True)
    hit = learning_conflict([*rows, *pending], keywords, account, month)
    if hit:
        reason = {"disabled": "相同规则已停用", "active": "已有相同规则",
                  "other": "这些关键词已用于其他分类",
                  "future": f"该规则从 {hit['effective_from']} 起生效"}[hit["kind"]]
        raise RuleError(reason + "。请移除关键词，仅分类本笔。", "keywords")


class DuplicateRule(RuleError):
    def __init__(self, index):
        self.index = index
        super().__init__("相同收支方向已有这组关键词。", "keywords")


def match(narration, payee, rules=None, month=None, *, direction=None):
    """返回命中的科目，无命中返回 None。

    `month` 仅在 `rules=None` 时生效——转给 `load_rules(month=...)` 按
    生效期过滤；显式传了 `rules` 说明调用方已经过滤好，此处不再二次过滤。
    """
    return match_detail(narration, payee, rules, month, direction=direction)["account"]


def match_detail(narration, payee, rules=None, month=None, *, include_generic=False, direction=None):
    """匹配详情：{account, keyword, priority, rule_index}。

    比 match() 多给出「是谁挡住了」——规则预览要向用户解释为什么新规则
    对某笔不生效。`month` 语义同 `match()`。
    """
    rules = load_rules(month=month) if rules is None else rules
    return _match_detail(narration, payee, rules, include_generic=include_generic, direction=direction)


# 自动追加时写下的那行注释。删规则时**只有它**会被一并摘掉：它是本模块
# 自己写的、明确属于紧随其后那条规则；手写注释一律留在原地不动
# （宁可留下一行孤儿注释，也不猜人写的那句话在说哪几条）。
_AUTO_COMMENT_PREFIX = "# 审核队列追加"


def _item_lines(text):
    """`rules:` 序列里每一项的**起始行号**（0 基），按文件顺序。

    只认「缩进后紧跟 `- `」的行，且必须出现在顶层 `rules:` 之后——
    条目内部的续行（`account:` / 关键词换行）不会误判，因为它们不以
    `- ` 开头；关键词列表里若有以 `- ` 起头的多行 flow 写法，缩进会比
    条目本身更深，故一并按「最浅的那一档缩进」筛掉。
    """
    lines = text.splitlines()
    start = None
    for i, ln in enumerate(lines):
        if ln.strip().startswith("rules:") and not ln.startswith((" ", "\t")):
            start = i + 1
            break
    if start is None:
        return lines, []
    marks = []
    indent = None
    for i in range(start, len(lines)):
        ln = lines[i]
        s = ln.lstrip()
        if not s.startswith("- "):
            continue
        ind = len(ln) - len(s)
        if indent is None:
            indent = ind
        if ind == indent:
            marks.append(i)
    return lines, marks


def list_rules(root, path=None):
    p = Path(path) if path else rules_path(root)
    try:
        raw = p.read_bytes()
    except FileNotFoundError:
        raw = None
    rules = decode_rows(yaml.safe_load(raw) or {}) if raw is not None else []
    return {
        "rev": hashlib.sha256(raw).hexdigest()[:16] if raw is not None else "",
        "path": "config/rules.yaml",
        "count": len(rules),
        "rules": [{"index": i, **r} for i, r in enumerate(rules)],
    }


def _write_text(path, text, writer):
    if writer is None:
        from core.adapters.json_files import atomic_bytes
        atomic_bytes(path, text.encode("utf-8"))
    else:
        writer.replace(path, text.encode("utf-8"))


_LAYOUT = "无法安全修改这份规则文件，请检查 config/rules.yaml。"


def _read_document(path):
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    parsed = yaml.safe_load(text)
    if parsed is None or parsed == []:
        text = "".join(line + "\n" for line in text.splitlines() if line.startswith("#")) + "rules:\n"
        parsed = {"rules": None}
    if (not isinstance(parsed, dict) or "rules" not in parsed
            or not isinstance(parsed["rules"], (list, type(None)))
            or not isinstance(parsed.get("rule_history", []), list)):
        raise RuleError(_LAYOUT, "index")
    return text, parsed


def _node(text, key):
    root = yaml.compose(text)
    entries = [(k, v) for k, v in root.value if k.value == key]
    if len(entries) != 1 or root.flow_style:
        raise RuleError(_LAYOUT, "index")
    return entries[0]


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, default=str)


def _change(text, document, index, after):
    """Edit just the live row. Keep unrelated YAML and verify the entire result."""
    rows = document["rules"] or []
    key, sequence = _node(text, "rules")
    if index == len(rows):
        if not rows:
            # An empty list, including the original rules: [] scaffold.
            rest = text[sequence.end_mark.index:]
            comment, _, tail = rest.partition("\n")
            return text[:key.end_mark.index] + ":" + comment + "\n  - " + _encoded(after) + "\n" + tail
        if sequence.flow_style:
            pos = sequence.end_mark.index - 1
            return text[:pos] + ", " + _encoded(after) + text[pos:]
        pos = sequence.value[-1].end_mark.index
        # Block mappings can end at the next top-level key, flow mappings at '}'.
        if not sequence.value[-1].flow_style:
            pos = text.rfind("\n", 0, pos) + 1 if pos < len(text) else pos
        else:
            end = text.find("\n", pos)
            pos = end + 1 if end != -1 else len(text)
        prefix = "" if text[:pos].endswith("\n") else "\n"
        return text[:pos] + prefix + " " * sequence.start_mark.column + "- " + _encoded(after) + "\n" + text[pos:]

    if not isinstance(sequence, yaml.SequenceNode) or len(sequence.value) != len(rows):
        raise RuleError(_LAYOUT, "index")
    row = sequence.value[index]
    if after is None:
        if sequence.flow_style:
            start = sequence.value[index-1].end_mark.index if index else row.start_mark.index
            end = sequence.value[1].start_mark.index if index == 0 and len(rows) > 1 else row.end_mark.index
            return text[:start] + text[end:]
        lines, marks = _item_lines(text)
        if len(marks) != len(rows):
            raise RuleError(_LAYOUT, "index")
        start = marks[index]
        end = marks[index + 1] if index + 1 < len(marks) else min(
            len(lines), row.end_mark.line + int(row.end_mark.column > 0))
        while end > start and (not lines[end-1].strip() or lines[end-1].lstrip().startswith("#")):
            end -= 1
        if start > 0 and lines[start-1].strip().startswith(_AUTO_COMMENT_PREFIX):
            start -= 1
        keep = lines[:start] + lines[end:]
        return "".join(line + "\n" for line in keep)

    if not isinstance(row, yaml.MappingNode):
        raise RuleError(_LAYOUT, "index")
    fields = {k.value: v for k, v in row.value}
    edits, added = [], []
    for name, value in after.items():
        if name in rows[index] and value == rows[index][name]:
            continue
        node = fields.get(name)
        if node is None:
            added.append(name + ": " + _encoded(value))
        elif isinstance(node, yaml.SequenceNode) and node.value and not node.flow_style:
            # PyYAML writes starter keywords as indentless block sequences.
            # Preserve the dashes, line comments, and the next field's indent.
            for i, scalar in enumerate(node.value):
                start, end = scalar.start_mark.index, scalar.end_mark.index
                if i < len(value):
                    new = _encoded(value[i])
                    if i == len(node.value) - 1:
                        new += "".join("\n" + " " * node.start_mark.column + "- " + _encoded(word)
                                       for word in value[i+1:])
                    edits.append((start, end, new))
                else:
                    dash = text.rfind("-", text.rfind("\n", 0, start) + 1, start)
                    if dash < 0:
                        raise RuleError(_LAYOUT, "index")
                    edits.append((dash, end, ""))
        else:
            edits.append((node.start_mark.index, node.end_mark.index, _encoded(value)))
    if added:
        pos = row.start_mark.index + int(bool(row.flow_style))
        separator = ", " if row.flow_style else "\n" + " " * row.start_mark.column
        edits.append((pos, pos, separator.join(added) + separator))
    for start, end, value in sorted(edits, reverse=True):
        text = text[:start] + value + text[end:]
    return text


def _save(path, text, document, index, after, action, rev, writer=None):
    """Save the audit entry and live rule atomically, including during posting."""
    from core.adapters.json_files import stamp

    rows = list(document["rules"] or [])
    before = rows[index] if index < len(rows) else None
    event = dict(at=stamp(), action=action, index=index, before=before, after=after)
    # YAML dates and other legacy scalar types are retained as text in history.
    record = _encoded(event)
    try:
        updated = _change(text, document, index, after)
        if after is None:
            rows.pop(index)
        elif before is None:
            rows.append(after)
        else:
            rows[index] = after
        # Keep the journal outside the matching sequence, never in a second file
        # that could diverge if a write fails or a monthly transaction rolls back.
        if "rule_history" in document:
            _, history = _node(updated, "rule_history")
            if not isinstance(history, yaml.SequenceNode) or history.flow_style or not history.value:
                raise RuleError(_LAYOUT, "index")
            pos = history.value[0].start_mark.index
            updated = updated[:pos] + record + "\n  - " + updated[pos:]
        else:
            key, _ = _node(updated, "rules")
            pos = key.start_mark.index
            updated = updated[:pos] + "rule_history:\n  - " + record + "\n" + updated[pos:]
        expected = dict(document, rules=rows, rule_history=[json.loads(record), *document.get("rule_history", [])])
        result = yaml.safe_load(updated)
        if result.get("rules") is None:
            result["rules"] = []
        if result != expected:
            raise RuleError(_LAYOUT, "index")
        decode_rows(result)
    except yaml.YAMLError as exc:
        raise RuleError(_LAYOUT, "index") from exc
    current = rev_of(path)
    if current != rev:
        raise Conflict(current)
    _write_text(path, updated, writer)


def clean_keywords(values):
    if (not isinstance(values, list) or not values
            or any(not isinstance(k, str) or not k.isprintable() or not k.strip() for k in values)):
        raise RuleError("请填写单行关键词", "keywords")
    return list(dict.fromkeys(k.strip() for k in values))


def append_rule(root, rule, path=None, *, writer=None):
    """Persist a learned rule within the posting transaction."""
    p = Path(path) if path else rules_path(root)
    rev = rev_of(p)
    text, document = _read_document(p)
    rows = document["rules"] or []
    keywords = clean_keywords(rule.get("keywords"))
    account = str(rule.get("account") or "").strip()
    direction = rule_direction(rule)
    if direction not in ("in", "out"):
        raise RuleError("规则必须指向收支类别", "direction")
    guard_learning(keywords, account=account, direction=direction)
    if learning_conflict(rows, keywords, account, rule.get("effective_from")):
        return False
    added = dict(keywords=keywords, account=account, direction=direction)
    for key in ("priority", "effective_from", "recorded_on", "learned_from"):
        if rule.get(key):
            added[key] = rule[key]
    _save(p, text, document, len(rows), added, "learn", rev, writer)
    return True


def edit_rule(root, index, body, *, allowed):
    """The rules page never sets a month. Preserve legacy eligibility on edits."""
    from core.adapters.json_files import stamp

    path = rules_path(root)
    rev = rev_of(path)
    if body.get("rev") != rev:
        raise Conflict(rev)
    text, document = _read_document(path)
    rows = document["rules"] or []
    adding = index is None
    if not adding and not 0 <= index < len(rows):
        raise RuleError("请选择有效的分类规则", "index")
    old = {} if adding else rows[index]
    if not adding and set(body) == {"rev", "enabled"}:
        enabled = body["enabled"]
        if not isinstance(enabled, bool):
            raise RuleError("请选择启用或停用", "enabled")
        if enabled == old.get("enabled", True):
            return list_rules(root)
        after = dict(old, enabled=enabled)
        action = "enable" if enabled else "disable"
    else:
        if set(body) not in ({"rev", "keyword", "account"}, {"rev", "keywords", "account"}):
            raise RuleError("请填写关键词和收支类别", "keywords")
        keywords = clean_keywords(body["keywords"] if "keywords" in body else [body["keyword"]])
        after = dict(old, keywords=keywords, account=body["account"])
        after["direction"] = rule_direction({"account": after["account"]})
        action = "create" if adding else "edit"
        if not adding and keywords == old["keywords"] and after["account"] == old["account"]:
            return list_rules(root)
        if old.get("starter"):
            after["starter"] = False
        if old.get("learned_from"):
            # A subsequent correction to the source must not withdraw the user's edit.
            after["learned_from"] = None
        after["recorded_on"] = stamp()
    if action != "disable":
        account = after["account"]
        if not isinstance(account, str) or account not in allowed:
            raise RuleError("请选择当前账本可用的收支类别", "account")
        direction = rule_direction(after)
        if direction not in ("in", "out"):
            raise RuleError("规则必须指向收支类别", "direction")
        keywords = clean_keywords(after["keywords"])
        guard_learning(keywords, account=account, direction=direction)
        for pos, other in enumerate(rows):
            if pos != index and learning_conflict([other], keywords, account, None):
                raise DuplicateRule(pos)
    _save(path, text, document, len(rows) if adding else index, after, action, rev)
    return list_rules(root)


def delete_rule(root, index, rev=None, path=None, *, writer=None):
    p = Path(path) if path else rules_path(root)
    cur = rev_of(p)
    if rev is not None and str(rev) != cur:
        raise Conflict(cur)
    text, document = _read_document(p)
    rows = document["rules"] or []
    if type(index) is not int or not 0 <= index < len(rows):
        raise RuleError("请选择有效的分类规则", "index")
    deleted = decode_rows(document)[index]
    _save(p, text, document, index, None, "withdraw" if writer else "delete", cur, writer)
    return {"deleted": {"index": index, **deleted}, "rev": rev_of(p), "count": len(rows) - 1}
