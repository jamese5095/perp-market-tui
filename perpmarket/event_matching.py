"""Conservative headline matching for independent news reports."""

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal
from difflib import SequenceMatcher

NUMBER = re.compile(
    r"(?P<approx>约合|折合约|约为|约|大约|近)?\s*"
    r"(?P<prefix>us\$|\$|¥|€)?(?P<n>[+−-]?\d+(?:\.\d+)?)\s*"
    r"(?P<scale>万亿|亿|万|千|billion\b|million\b|thousand\b)?\s*"
    r"(?P<unit>美元|美金|usd\b|日元|jpy\b|人民币|cny\b|港元|欧元|eur\b|"
    r"比特币|btc\b|个基点|基点|bps?\b|%|枚|桶|股|年|月|日|时|分|倍)?"
)
ETF_FLOW = re.compile(r"(比特币|btc|以太坊|eth)\s*现货\s*etf[^，,；;。]{0,15}?(净流入|净流出)\s*(?:达|为)?\s*")
RELATIVE_DAY = re.compile(r"昨日|昨天|今日|今天")
SCALES = {"万亿": 10**12, "亿": 10**8, "万": 10**4, "千": 10**3,
          "billion": 10**9, "million": 10**6, "thousand": 10**3}
UNITS = {
    "$": "usd", "us$": "usd", "美元": "usd", "美金": "usd",
    "日元": "jpy", "人民币": "cny", "欧元": "eur", "€": "eur",
    "比特币": "btc", "个基点": "bp", "基点": "bp", "bps": "bp",
}
CURRENCIES = {"usd", "jpy", "cny", "港元", "eur"}
PHASES = {
    "forecast": r"预计|预估|预测|或将",
    "planned": r"拟|计划|将(?:于|追加|买入|购买|出售|上线|启动|推出)|决议追加|考虑|提议",
    "done": r"已完成|宣布完成|正式生效|已经生效|已(?:买入|购入|购得|售出|卖出|上线|落地)|成功(?:买入|购入|上线)|正式上线",
    "approved": r"获批|批准|投票通过|获准",
    "delayed": r"推迟|延期|延迟上线",
    "canceled": r"取消|撤回|叫停|终止|暂停",
    "denied": r"否认|辟谣|不属实|驳回|拒绝|未获批",
    "corrected": r"澄清|修正|更正|下修|上修",
}
DIRECTIONS = r"净流入|净流出|流入|流出|上调|下调|增持|减持|买入|卖出|上涨|下跌|上架|下架"
EVENTS = {
    "purchase": r"买入|购入|购得",
    "sale": r"卖出|售出",
    "etf_flow": r"etf.*(?:流入|流出)|(?:流入|流出).*etf",
    "liquidation": r"清算|爆仓|强平",
    "listing": r"上线|上市|上架|下架|下市",
    "vote": r"投票|提案|获批|批准",
    "rates": r"降息|加息|利率",
}
GENERIC = {"btc", "bitcoin", "etf", "crypto", "usdt", "usd", "jpy", "nvidia", "market"}


@dataclass(frozen=True)
class Quantity:
    value: Decimal
    unit: str
    tolerance: Decimal
    conversion: bool
    precision: Decimal


@dataclass(frozen=True)
class Signature:
    text: str
    skeleton: str
    phases: frozenset
    directions: frozenset
    events: frozenset
    names: frozenset
    quantities: tuple
    etf_flow: tuple | None


def headline_signature(text):
    title = unicodedata.normalize("NFKC", text).strip().casefold()
    title = re.sub(r"^(?:数据|分析师|快讯|消息)\s*[:：]\s*", "", title)
    title = re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", title)
    title = re.sub(r"\bq([1-4])\b", lambda match: "第" + "一二三四"[int(match[1]) - 1] + "季度", title)
    for before, after in (
        ("交易平台", "交易所"), ("购入", "买入"), ("购买", "买入"),
        ("购得", "买入"), ("收购", "买入"), ("出售", "卖出"), ("美金", "美元"),
        ("爆仓", "清算"), ("强平", "清算"), ("清算金额", "清算额"),
        ("昨天", "昨日"), ("今天", "今日"),
    ):
        title = title.replace(before, after)
    title = re.sub(r"(?<![a-z])bitcoin(?![a-z])", "比特币", title)

    def quantity(match):
        number = match["n"].replace("−", "-")
        scale = Decimal(SCALES.get(match["scale"], 1))
        decimals = len(number.partition(".")[2])
        unit = match["unit"] or match["prefix"] or ""
        mode = match["approx"]
        precision = scale.scaleb(-decimals)
        return Quantity(Decimal(number) * scale, UNITS.get(unit, unit),
                        precision / 2 if mode else Decimal(0),
                        mode in ("约合", "折合约"), precision)

    flow = ETF_FLOW.search(title)
    day = RELATIVE_DAY.search(title)
    amount = NUMBER.match(title, flow.end()) if flow else None
    etf_flow = None
    foreign_market = re.search(r"加拿大|香港|欧洲|澳洲|澳大利亚|巴西|英国", title)
    if day and flow and amount and not foreign_market and quantity(amount).unit == "usd":
        asset = "BTC" if flow[1] in ("比特币", "btc") else "ETH"
        etf_flow = (asset, day[0], flow[2], quantity(amount))

    return Signature(
        re.sub(r"[^\w]+", "", title),
        re.sub(r"[^\w]+", "", NUMBER.sub(" 数值 ", title)),
        frozenset(name for name, pattern in PHASES.items() if re.search(pattern, title)),
        frozenset(re.findall(DIRECTIONS, title)),
        frozenset(name for name, pattern in EVENTS.items() if re.search(pattern, title)),
        frozenset(re.findall(r"(?<![a-z])[a-z][a-z0-9]{3,}(?![a-z])", title)) - GENERIC,
        tuple(quantity(match) for match in NUMBER.finditer(title)),
        etf_flow,
    )


def same_quantities(a, b):
    def compatible(left, right):
        return (left.unit == right.unit
                and abs(left.value - right.value) <= max(left.tolerance, right.tolerance))

    if len(a) == len(b):
        return all(compatible(left, right) for left, right in zip(a, b))
    remaining = list(b)
    matched = []
    extras = []
    for left in sorted(a, key=lambda n: bool(n.tolerance)):
        index = next((i for i, right in enumerate(remaining) if compatible(left, right)), None)
        if index is None:
            extras.append(left)
        else:
            matched.append((left, remaining.pop(index)))
    extras += remaining
    # A headline may give a local currency amount plus its explicit conversion.
    # A second number in the same currency is treated as a possible update.
    currencies = {left.unit for left, right in matched if left.unit in CURRENCIES
                  and (left.conversion or right.conversion)}
    return (len(extras) == 1 and extras[0].unit in CURRENCIES
            and bool(currencies - {extras[0].unit}))


def same_event(a, b, *, different_source, elapsed, same_day=True):
    if a.phases != b.phases or a.directions != b.directions:
        return False
    if not same_day and (RELATIVE_DAY.search(a.text) or RELATIVE_DAY.search(b.text)):
        return False
    if different_source and not a.phases and elapsed <= 6 * 3600 and a.etf_flow and b.etf_flow:
        key_a, key_b = a.etf_flow[:3], b.etf_flow[:3]
        left, right = a.etf_flow[3], b.etf_flow[3]
        if key_a == key_b and (left.value == right.value or abs(left.value - right.value) < max(left.precision, right.precision) / 2):
            return True
    if not same_quantities(a.quantities, b.quantities):
        return False
    if a.text == b.text:
        return elapsed <= 24 * 3600
    if not different_source or elapsed > 6 * 3600 or min(len(a.text), len(b.text)) < 16:
        return False
    if a.names and b.names and not (a.names & b.names):
        return False
    # With a distinctive shared name and action, a currency conversion or
    # publisher-specific wording can account for a bigger text difference.
    strong = a.names & b.names and a.events & b.events and a.quantities and b.quantities
    threshold = .66 if strong else .86
    return max(
        SequenceMatcher(None, a.text, b.text, autojunk=False).ratio(),
        SequenceMatcher(None, a.skeleton, b.skeleton, autojunk=False).ratio(),
    ) >= threshold


def is_progress(new, old):
    if not (new.events & old.events) and not (new.names & old.names):
        return False
    if new.names and old.names and not (new.names & old.names):
        return False
    changed_phase = bool(new.phases - old.phases)
    changed_facts = (
        bool(new.quantities)
        and tuple(q.unit for q in new.quantities) == tuple(q.unit for q in old.quantities)
        and not same_quantities(new.quantities, old.quantities)
    )
    if not (changed_phase or changed_facts or new.directions != old.directions):
        return False
    return SequenceMatcher(None, new.skeleton, old.skeleton, autojunk=False).ratio() >= .72
