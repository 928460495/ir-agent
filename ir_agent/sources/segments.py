"""A 股分部与产销量：账本键的名称规范化、中文标签与三处共用的行结构（spec 2026-12-05 6.1）。

键直接用中文分部名（十.1 裁定）：`seg_rev.industry.酒类`、`vol_sales.酒类`。名称里的 `.`、括号、`@` 等
会打断占位符 `[[key@period]]` 的解析，一律换成 `_`。标签由键文本生成（与美股 `xbrl_instance.label` 同法）。
美股的 `seg_rev.segment.*` / `seg_op.*` 不归这里管。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

AXES = ("industry", "product", "geo", "channel")
AXIS_CN = {"industry": "行业", "product": "产品", "geo": "地区", "channel": "销售模式"}
_SEG_KIND = {"seg_rev": "分部营收", "seg_cost": "分部营业成本", "seg_gm": "分部毛利率",
             "seg_rev_yoy": "分部营收同比"}
_VOL_KIND = {"vol_sales": "销售量", "vol_prod": "生产量", "vol_inv": "库存量",
             "vol_sales_yoy": "销售量同比", "vol_prod_yoy": "生产量同比", "vol_inv_yoy": "库存量同比"}
KIND_CN = {**_SEG_KIND, **_VOL_KIND}

_NON_WORD = re.compile(r"[^\w]+")


def norm_name(s: str) -> str:
    """去空白；非 `\\w` 字符（`.`、全半角括号、`@ # : | ［ ］` 等）→ `_`；连续 `_` 合并，首尾去掉。"""
    s = re.sub(r"\s+", "", s or "")
    return re.sub(r"_+", "_", _NON_WORD.sub("_", s)).strip("_")


def label(key: str) -> str | None:
    """`seg_gm.industry.酒类` → 分部毛利率（行业：酒类）；`vol_sales.酒类` → 销售量（酒类）；其余 None。"""
    parts = key.split(".")
    if len(parts) == 3 and parts[0] in _SEG_KIND and parts[1] in AXIS_CN and parts[2]:
        return f"{_SEG_KIND[parts[0]]}（{AXIS_CN[parts[1]]}：{parts[2]}）"
    if len(parts) == 2 and parts[0] in _VOL_KIND and parts[1]:
        return f"{_VOL_KIND[parts[0]]}（{parts[1]}）"
    return None


@dataclass
class SegRow:
    """一个分部一行。成本只有营收时为 None（深交所 <10% 的分部）；gm、同比是小数。"""
    name: str
    rev: Decimal
    cost: Decimal | None = None
    gm: Decimal | None = None
    rev_yoy: Decimal | None = None
    rev_prev: Decimal | None = None


@dataclass
class VolRow:
    """产销量表一行（单位照表）；同比是小数。"""
    name: str
    unit: str
    sales: Decimal | None = None
    prod: Decimal | None = None
    inv: Decimal | None = None
    sales_yoy: Decimal | None = None
    prod_yoy: Decimal | None = None
    inv_yoy: Decimal | None = None
