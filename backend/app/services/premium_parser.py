"""混填保费金额解析：元 / 万元 / 中文数字 / 外币，兼容原保单的数值格式。

解析规则保守：格式不足以确定币种或金额时返回「待人工确认」，留给人员核对，
绝不猜测。返回 {"status", "currency", "amount", "note"}：
- status: 已解析 / 待人工确认
- currency: CNY / USD / None
- amount: 主币单位数值(万元已折算为元)，待核时为 None
"""
from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

PARSED = "已解析"
NEEDS_REVIEW = "待人工确认"

# 约数、区间等不确定表述
_AMBIGUOUS = re.compile(r"(大约|约|左右|上下|或|大概|差不多|余|？|\?)")

_CN_DIGIT = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
             "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
             "壹": 1, "贰": 2, "叁": 3, "肆": 4, "伍": 5,
             "陆": 6, "柒": 7, "捌": 8, "玖": 9}
_CN_UNIT = {"十": 10, "拾": 10, "百": 100, "佰": 100, "千": 1000, "仟": 1000}
_CN_SECTION = {"万": 10_000, "萬": 10_000, "亿": 100_000_000, "億": 100_000_000}

_CNY_RE = re.compile(r"(人民币|RMB|CNY|¥|￥)?(\d+(?:\.\d+)?)(万|萬)?(元|圆|块钱|块)?", re.IGNORECASE)
_USD_RE = re.compile(r"(USD|US\$|美元|美金)?(\d+(?:\.\d+)?)(万|萬)?(美元|刀)?", re.IGNORECASE)
_CN_NUM_RE = re.compile(r"([零〇一二三四五六七八九两十拾百佰千仟万萬亿億壹贰叁肆伍陆柒捌玖]+)(元|圆|块)?(整|正)?")


def _review(note: str, currency: str | None = None) -> dict[str, Any]:
    return {"status": NEEDS_REVIEW, "currency": currency, "amount": None, "note": note}


def _currency_hint(text: str) -> str | None:
    """不确定表述里仍可确定的币种线索(如「约1.8万元」币种可定、金额待核)。"""
    if re.search(r"(USD|US\$|美元|美金|刀)", text, re.IGNORECASE):
        return "USD"
    if re.search(r"(人民币|RMB|CNY|¥|￥|元|圆|块)", text, re.IGNORECASE):
        return "CNY"
    return None


def _num(value: Decimal) -> int | float:
    if value == value.to_integral_value():
        return int(value)
    return float(value)


def chinese_to_int(text: str) -> int | None:
    """中文数字(含大写拾佰仟萬億)转整数，无法解析返回 None。"""
    section = 0
    number = 0
    total = 0
    for ch in text:
        if ch in _CN_DIGIT:
            number = _CN_DIGIT[ch]
        elif ch in _CN_UNIT:
            if number == 0:
                number = 1
            section += number * _CN_UNIT[ch]
            number = 0
        elif ch in _CN_SECTION:
            section = (section + number) * _CN_SECTION[ch]
            total += section
            section = 0
            number = 0
        else:
            return None
    return total + section + number


def parse_amount(raw: Any) -> dict[str, Any]:
    if raw is None:
        return _review("内容为空")
    if isinstance(raw, bool):
        return _review("无法识别的格式")
    if isinstance(raw, (int, float)):
        # 原保单遗留的数值格式：按人民币元兼容
        return {"status": PARSED, "currency": "CNY",
                "amount": _num(Decimal(str(raw))), "note": "数值格式，按人民币元兼容"}

    text = str(raw).strip()
    if not text:
        return _review("内容为空")
    if _AMBIGUOUS.search(text):
        return _review("含约数/区间等不确定表述", _currency_hint(text))

    compact = re.sub(r"[\s,，]", "", text)

    match = _USD_RE.fullmatch(compact)
    if match and (match.group(1) or match.group(4)):
        amount = Decimal(match.group(2)) * (10_000 if match.group(3) else 1)
        return {"status": PARSED, "currency": "USD", "amount": _num(amount), "note": ""}

    match = _CNY_RE.fullmatch(compact)
    if match:
        prefix, number, wan, unit = match.groups()
        if prefix or unit:
            amount = Decimal(number) * (10_000 if wan else 1)
            return {"status": PARSED, "currency": "CNY", "amount": _num(amount), "note": ""}
        if wan:
            return _review("仅有“万”无法确定币种")
        return _review("缺少币种标识")

    match = _CN_NUM_RE.fullmatch(compact)
    if match:
        if not (match.group(2) or match.group(3)):
            return _review("中文数字缺少币种单位")
        value = chinese_to_int(match.group(1))
        if value is None:
            return _review("中文数字无法解析")
        return {"status": PARSED, "currency": "CNY", "amount": value, "note": "中文数字"}

    if "$" in compact:
        return _review("符号$无法确定币种(美元/港币等)")
    return _review("无法识别的格式")
