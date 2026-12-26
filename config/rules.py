""






















import hashlib
import json
import re
from pathlib import Path

import yaml

from core.domain.merchant_rules import (
    transaction_direction, decode_rows, active_rules,
    GENERIC_REFUND_DETAIL, RuleError, cash_direction, direction_allows,
    directional_uncategorized, generic_refund_keyword, guard_learning, rule_direction, safe_rule,
)
from core.domain.merchant_rules import match_detail as _match_detail

import os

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
    ""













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


def disabled_rule_keys(root):
    # Append checks the entire file, including rules effective in a later month.
    return {(tuple(r["keywords"]), r["account"])
            for r in load_rules(rules_path(root), include_disabled=True, include_generic=True)
            if r.get("enabled") is False and r["direction"] in ("in", "out")}


def guard_review_learning(root, keywords, *, account, direction):
    guard_learning(keywords, account=account, direction=direction)
    if keywords and (tuple(keywords), account) in disabled_rule_keys(root):
        raise RuleError("相同规则已停用。请移除关键词，仅分类本笔，或在分类规则中重新启用。", "keywords")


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
    ""







    p = Path(path) if path else rules_path(root)
    rules = load_rules(path=p, include_generic=True, include_disabled=True)
    return {
        "rev": rev_of(p),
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


def _mapping_form(text):
    """把 `[]` / 空文档形态的 rules.yaml 升级成 `rules:` 映射形。

    从 `scripts/close_month.py` 原样搬来（演示脚手架曾写 `rules: []`，
    flow 形式的空清单接不住后面追加的块状映射条目，YAML 直接解析失败）。
    主账本的 rules.yaml 是带满注释的映射形，走不到这里——**文本追加而
    不是整文件重写，正是为了保住那些手写注释**。
    """
    existing = yaml.safe_load(text)      # 不写 `or {}`：会把 [] 吞成 {}
    if isinstance(existing, dict):
        if not existing.get("rules"):
            # `rules: []`（**flow** 形式的空清单）同样接不住块状条目：
            # 追加下去 YAML 当场解析失败，整条提取链启动即败。搬进来时
            # 顺手补上——原实现只认「整份文档是 []」那一种形态
            fixed = re.sub(r"(?m)^(rules:)[ \t]*\[[ \t]*\][ \t]*$", r"\1", text)
            return fixed, existing
        return text, existing
    header = "".join(l + "\n" for l in text.splitlines() if l.startswith("#"))
    return header + "rules:\n", {"rules": []}


def _quote(s):
    return json.dumps(str(s), ensure_ascii=False)


def append_rule(root, rule, path=None, *, writer=None):
    ""












    p = Path(path) if path else rules_path(root)
    text = p.read_text(encoding="utf-8") if p.exists() else ""
    updated = _append_text(text, rule)
    if updated is None:
        return False
    _write_text(p, updated, writer)
    return True


def _append_text(text, rule):
    kws = [str(k) for k in (rule.get("keywords") or []) if str(k).strip()]
    account = str(rule.get("account") or "").strip()
    if not kws:
        raise RuleError("规则至少要有一个关键词", "keywords")
    if not account:
        raise RuleError("规则必须指向一个科目", "account")

    direction = rule_direction(rule)
    if direction not in ("in", "out"):
        raise RuleError("规则必须有与目标类别一致的资金方向", "direction")
    guard_learning(kws, account=account, direction=direction)

    text, existing = _mapping_form(text)
    have = {(tuple(str(k) for k in (r.get("keywords") or [])), r.get("account"), rule_direction(r))
            for r in (existing.get("rules") or [])}
    if (tuple(kws), account, direction) in have:
        return None

    lines = []
    comment = str(rule.get("comment") or "").strip()
    if comment:
        lines.append(f"  {_AUTO_COMMENT_PREFIX}（{comment}）")
    lines.append("  - keywords: [" + ", ".join(_quote(k) for k in kws) + "]")
    lines.append(f"    account: {account}")
    lines.append(f"    direction: {direction}")
    if rule.get("priority"):
        lines.append(f"    priority: {int(rule['priority'])}")
    for key in ("effective_from", "recorded_on", "learned_from"):
        v = rule.get(key)
        if v:
            lines.append(f"    {key}: {_quote(v)}")
    if not text.endswith("\n"):
        text += "\n"
    return text + "".join(l + "\n" for l in lines)


def edit_rule(root, index, body):
    """Stage a keyword rule or change one flag without rewriting unrelated YAML."""
    from core.contracts.period import MONTH

    path = rules_path(root)
    rev = rev_of(path)
    if body.get("rev") != rev:
        raise Conflict(rev)
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    document = yaml.safe_load(text) or {}
    original = document.get("rules") or []
    expected = list(original)
    if index is None:
        keyword = body.get("keyword")
        month = body.get("effective_from")
        if not isinstance(keyword, str) or not keyword.strip() or not keyword.isprintable():
            raise RuleError("请填写单行关键词", "keyword")
        if not isinstance(month, str) or not MONTH.fullmatch(month):
            raise RuleError("请选择有效的生效月份", "effective_from")
        rule = dict(keywords=[keyword.strip()], account=body["account"], effective_from=month)
        rule["direction"] = rule_direction(rule)
        updated = _append_text(text, rule)
        if updated is None:
            raise RuleError("该关键词与分类已有规则，请检查现有规则", "keyword")
        expected.append(rule)
    else:
        enabled = body.get("enabled")
        if not isinstance(enabled, bool) or not 0 <= index < len(original):
            raise RuleError("请选择有效的分类规则", "index")
        # Use YAML offsets so comments, keyword lists and provenance remain intact.
        sequence = next((v for k, v in yaml.compose(text).value if k.value == "rules"), None)
        if not isinstance(sequence, yaml.SequenceNode) or len(sequence.value) != len(original):
            raise RuleError("无法安全修改该规则文件", "index")
        row = sequence.value[index]
        flag = next((v for k, v in row.value if k.value == "enabled"), None)
        value = str(enabled).lower()
        if flag is not None:
            updated = text[:flag.start_mark.index] + value + text[flag.end_mark.index:]
        else:
            start = row.start_mark
            if row.flow_style:
                updated = text[:start.index + 1] + f"enabled: {value}, " + text[start.index + 1:]
            else:
                updated = text[:start.index] + f"enabled: {value}\n" + " " * start.column + text[start.index:]
        expected[index] = dict(original[index], enabled=enabled)
    try:
        if yaml.safe_load(updated) != {**document, "rules": expected}:
            raise RuleError("无法安全修改该规则文件", "index")
    except yaml.YAMLError as exc:
        raise RuleError("无法安全修改该规则文件", "index") from exc
    current = rev_of(path)
    if current != rev:
        raise Conflict(current)
    _write_text(path, updated, None)
    return list_rules(root)


def delete_rule(root, index, rev=None, path=None, *, writer=None):
    """删掉第 `index` 条规则（**按行定位，不重排全文件**）。

    `rev` 给定且与当前文件不符时抛 `Conflict`——规则的**顺序**是语义的
    一部分（同级先命中者胜），拿一份过期的清单去点「删第 3 条」，删掉的
    完全可能是另一条。

    返回 `{deleted: {...}, rev: 新版本号, count: 剩余条数}`。
    """
    p = Path(path) if path else rules_path(root)
    cur = rev_of(p)
    if rev is not None and str(rev) != cur:
        raise Conflict(cur)
    if not p.exists():
        raise RuleError("这个账本还没有规则文件", "index")
    try:
        idx = int(index)
    except (TypeError, ValueError):
        raise RuleError(f"规则序号应为整数：{index}", "index")

    rules = load_rules(path=p, include_generic=True, include_disabled=True)
    if not 0 <= idx < len(rules):
        raise RuleError(
            f"没有第 {idx} 条规则（当前共 {len(rules)} 条）", "index")

    text = p.read_text(encoding="utf-8")
    lines, marks = _item_lines(text)
    if len(marks) != len(rules):
        # 文本定位与 YAML 解析对不上（多文档、锚点、极特殊排布）——
        # **宁可不删**：按错误的行号删下去会把别的规则截掉半条，
        # 而那种坏法要到下一次提取才炸，且指不到根因
        raise RuleError(
            f"规则文件的排布本模块认不出来（解析到 {len(rules)} 条、"
            f"文本里找到 {len(marks)} 条），为免删错请手动编辑 "
            "config/rules.yaml", "index")
    start = marks[idx]
    end = marks[idx + 1] if idx + 1 < len(marks) else len(lines)



    while end > start and (not lines[end - 1].strip()
                           or lines[end - 1].lstrip().startswith("#")):
        end -= 1
    # 本模块自己写的那行注释跟着走；手写注释留在原地
    if start > 0 and lines[start - 1].strip().startswith(_AUTO_COMMENT_PREFIX):
        start -= 1
    keep = lines[:start] + lines[end:]
    text = "".join(l + "\n" for l in keep)
    _write_text(p, text, writer)
    return {"deleted": {"index": idx, **rules[idx]},
            "rev": rev_of(p), "count": len(rules) - 1}
