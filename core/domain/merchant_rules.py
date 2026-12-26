"""Merchant matching over explicit rules; original priority/order semantics."""
import re


# Product defaults only. One removable rule per merchant or unambiguous service.
# Do not infer a category from banks, marketplaces or payment intermediaries.
_STARTERS = (
    ("Expenses:Food", "餐饮", (
        ("麦当劳", "麥當勞", "McDonald's", "MCDONALD'S", "MCDONALDS"),
        ("肯德基", "KFC"), ("必胜客", "必勝客", "Pizza Hut", "PIZZA HUT"),
        ("汉堡王", "漢堡王", "Burger King", "BURGER KING"),
        ("星巴克", "Starbucks", "STARBUCKS"), ("瑞幸咖啡", "Luckin Coffee", "LUCKIN COFFEE"),
    )),
    ("Expenses:Groceries", "商超便利", (
        ("永辉超市",), ("沃尔玛", "Walmart", "WALMART"), ("盒马鲜生",),
        ("7-Eleven", "7-ELEVEN", "7-11便利店"),
    )),
    ("Expenses:Transport", "交通出行", (
        ("滴滴出行", "滴滴快车"), ("哈啰单车",), ("美团单车",), ("铁路12306", "中国铁路12306"),
    )),
    ("Expenses:Utilities", "通讯缴费", (
        ("话费充值", "手机话费缴费"), ("电费缴纳", "电费缴费"), ("燃气缴费", "燃气费缴纳"),
    )),
    ("Expenses:Subscriptions", "订阅与数字服务", (
        ("腾讯视频会员",), ("爱奇艺会员",), ("Netflix", "NETFLIX"),
    )),
)


def starter_rules():
    return [dict(keywords=list(keywords), account=account, direction="out", priority=-1, starter=True)
            for account, _, groups in _STARTERS for keywords in groups]


def starter_overview(rules):
    """Describe only intact product defaults present in this book."""
    present = {(r["account"], tuple(r["keywords"])) for r in rules if r.get("starter")}
    output = []
    for account, category, groups in _STARTERS:
        names = [keywords[0] for keywords in groups if (account, keywords) in present]
        if names:
            output.append(dict(category=category, names=names))
    return output


def cash_direction(value):
    """Direction comes only from the signed funding amount, never a category."""
    from decimal import Decimal, InvalidOperation
    try:
        number = Decimal(str(getattr(value, "number", value)))
        if number.is_finite():
            return "out" if number < 0 else "in" if number > 0 else "zero"
    except (InvalidOperation, ValueError, TypeError):
        pass
    return "unknown"


def rule_direction(rule):
    derived = ("out" if str(rule.get("account") or "").startswith("Expenses:") else
               "in" if str(rule.get("account") or "").startswith("Income:") else None)
    declared = rule.get("direction")
    if declared is not None and (declared not in ("in", "out") or derived and declared != derived):
        return "unknown"
    return declared or derived


def direction_allows(rule, direction):
    return direction in ("in", "out") and rule_direction(rule) == direction


def directional_uncategorized(account, direction):
    """Only unresolved placeholders follow cash; concrete categories survive."""
    if account in ("Expenses:Uncategorized", "Income:Uncategorized"):
        if direction == "in":
            return "Income:Uncategorized"
        if direction == "out":
            return "Expenses:Uncategorized"
    return account


GENERIC_REFUND_DETAIL = "通用平台／退款摘要不能证明原费用类别；请逐笔确认或关联原支出，不可学习为通用分类规则。"


def generic_refund_keyword(keyword):
    """Only platform/refund boilerplate; merchant-bearing keywords stay usable."""
    text = str(keyword or "").casefold().strip()
    if not re.search(r"refund(?:ed)?|reversal|reversed|退款|冲正|消费退回|消費退回|"
                     r"wechat\s*pay|alipay|za\s*card|微信支付|支付宝|支付寶", text):
        return False
    text = re.sub(r"wechat\s*pay\s*(?:hong\s*kong)?|weixin|alipay\s*(?:hk)?|"
                  r"hong\s*kong|za\s*(?:bank)?|card|payment|pay|bank|"
                  r"refund(?:ed)?|reversal|reversed|credit|transaction|"
                  r"微信支付|微信|支付宝|支付寶|众安|眾安|退款|冲正|消费退回|消費退回|银行卡|銀行卡", "", text)
    return not re.sub(r"[\W\d_]+|\b[l]\b", "", text).strip()


def safe_rule(rule):
    return {**rule, "keywords": [k for k in rule.get("keywords") or []
                                 if not generic_refund_keyword(k)]}


def guard_learning(keywords, *, account=None, direction=None):
    if any(generic_refund_keyword(k) for k in keywords or []):
        raise RuleError(GENERIC_REFUND_DETAIL, "keywords")
    if keywords and account is not None and direction is not None and not direction_allows({"account": account}, direction):
        raise RuleError("商户规则只能用于相同资金方向；退款费用请逐笔确认或关联原支出", "direction")


class RuleError(Exception):
    """规则请求本身不合法（400）。`field` 指出是哪一项。"""

    def __init__(self, msg, field=None):
        self.field = field
        super().__init__(msg)


def _hits(rule, narration, payee):
    """OR 匹配：narration 或 payee 命中任一关键词。"""
    for kw in rule["keywords"]:
        if narration and kw in narration:
            return kw
        if payee and kw in payee:
            return kw
    return None


def match_detail(narration, payee, rules, *, include_generic=False, direction=None):
    """Find the highest-priority explicit merchant match in source order."""
    account = None
    priority = 0
    keyword = None
    idx = None
    for i, r in enumerate(rules):
        if direction is not None and not direction_allows(r, direction):
            continue
        if not include_generic:
            r = safe_rule(r)
        kw = _hits(r, narration, payee)
        if not kw:
            continue  # A miss must never displace a negative-priority default.
        new_account, new_priority = r["account"], r["priority"]
        if account is None or new_priority > priority:
            account, priority, keyword, idx = new_account, new_priority, kw, i
        elif new_priority == priority:
            if new_account.startswith(account):
                # 新科目更深（是旧科目的前缀延伸）→ 换成更深的
                account, keyword, idx = new_account, kw, i
            # 否则保留先命中者；互不为前缀即 vendor 会告警的冲突
    return {"account": account, "keyword": keyword,
            "priority": priority if account else 0, "rule_index": idx}


def active_rules(rows, month, *, include_disabled=False):
    return [row for row in rows if (include_disabled or row.get("enabled", True))
            and (month is None or not row["effective_from"] or row["effective_from"] <= month)]


def transaction_direction(txn):
    from core.matching_facts import cash_leg
    leg = cash_leg(txn) if txn is not None else None
    if leg is None or not leg.account.startswith(("Assets:", "Liabilities:")):
        return "unknown"
    return cash_direction(leg.units)


def decode_rows(document):
    """Decode the established fields in persisted rule order."""
    return [
        {
            "keywords": [str(k) for k in r["keywords"]],
            "account": r["account"],
            "direction": rule_direction(r),
            "priority": int(r.get("priority", 0)),
            **({"enabled": False} if r.get("enabled") is False else {}),
            **({"starter": True} if r.get("starter") is True else {}),
            "effective_from": (str(r["effective_from"])
                                if r.get("effective_from") else None),
            # 学规则留痕（schema v3，两键皆可选）：既有规则不迁移，
            # 缺失即 None——「这条是谁什么时候学来的」答不上来，
            # 而不是编一个
            "recorded_on": (str(r["recorded_on"])
                            if r.get("recorded_on") else None),
            "learned_from": (str(r["learned_from"])
                             if r.get("learned_from") else None),
        }
        for r in (document.get("rules") or [])
    ]
