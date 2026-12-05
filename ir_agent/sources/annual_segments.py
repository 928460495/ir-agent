"""年报里的分部表与产销量表（spec 2026-12-05 6.1 来源二）：东财主营构成缺维度时兜底，也用来比对。

pymupdf 的 `page.get_text()` 把表格一格输出成一行，表头与「减少0.78 个百\\n分点」会折行。做法：先去掉
每页开头的页眉页码、把各页接成一段（表格跨页时行就接上了），再按标题截出表，把表体各行用空格接起来、
用「名称 + 固定个数的数值」正则逐行读。

| | 上交所 | 深交所 |
|---|---|---|
| 分部 | 主营业务分行业 / 产品 / 地区 / 销售模式情况：收入、成本、毛利率(%)、三项同比(%) | (1) 营业收入构成：本期、占比、上期、占比、同比；(2) 占 10% 以上的：收入、成本、毛利率、三项同比 |
| 产销量 | 产销量情况分析表：产品、单位、生产量、销售量、库存量、三项同比(%) | 实物销售收入是否大于劳务收入：行业、项目（销售量/生产量/库存量）、单位、本年、上年、同比 |
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from ir_agent.sources.annual_notes import _unit
from ir_agent.sources.segments import SegRow, VolRow, norm_name

_V = r"(?:-?[\d,]+(?:\.\d+)?\s*%?|[-—－]|不适用)"
_DELTA = rf"(?:(?:增加|减少)\s*-?[\d.]+\s*个\s*百\s*分\s*点|{_V})"
_NAME = r"(?<!\S)(?P<name>\S(?:.*?\S)?)"
_AXIS = {"行业": "industry", "产品": "product", "地区": "geo", "销售模式": "channel"}
_MARK = re.compile(r"(?:(?<=\s)|^)分(行业|产品|地区|销售模式)(?=\s)")

# 上交所
_SSE_HEAD = re.compile(r"主营业务分行业、分产品")
_SSE_END = re.compile(r"\(2\)\s*\.|（2）|产销量情况分析表|成本分析表")
_SSE_SUB = re.compile(r"主营业务分(行业|产品|地区|销售模式)情况")
_SSE_ROW = re.compile(rf"{_NAME}\s+(?P<rev>{_V})\s+(?P<cost>{_V})\s+(?P<gm>{_V})\s+(?P<ry>{_V})\s+{_V}\s+{_DELTA}")
_SSE_VOL_HEAD = re.compile(r"产销量情况分析表")
_SSE_VOL_END = re.compile(r"\(3\)\s*\.|（3）|产销量情况说明|重大采购合同|成本分析表")
_SSE_VOL_ROW = re.compile(rf"{_NAME}\s+(?P<unit>[^\s\d\-—－][^\s]*)\s+(?P<a>{_V})\s+(?P<b>{_V})\s+(?P<c>{_V})"
                          rf"\s+(?P<ay>{_V})\s+(?P<by>{_V})\s+(?P<cy>{_V})")

# 深交所
_SZ1_HEAD = re.compile(r"营业收入构成")
_SZ1_END = re.compile(r"（2）|\(2\)|占公司营业收入或营业利润")
_SZ1_ROW = re.compile(rf"{_NAME}\s+(?P<rev>{_V})\s+{_V}\s+(?P<prev>{_V})\s+{_V}\s+(?P<ry>{_V})")
_SZ2_HEAD = re.compile(r"占公司营业收入或营业利润\s*10\s*%\s*以上")
_SZ2_END = re.compile(r"公司主营业务数据统计口径|（3）|\(3\)|实物销售收入")
_SZ2_ROW = re.compile(rf"{_NAME}\s+(?P<rev>{_V})\s+(?P<cost>{_V})\s+(?P<gm>{_V})\s+(?P<ry>{_V})\s+{_V}\s+{_DELTA}")
_SZ_VOL_HEAD = re.compile(r"实物销售收入是否大于劳务收入")
_SZ_VOL_END = re.compile(r"相关数据同比发生变动|（4）|\(4\)|营业成本构成|重大销售合同")
_ITEM = r"(?:销售量|生产量|库存量)"
_SZ_VOL_ROW = re.compile(rf"(?:(?<!\S)(?P<name>(?:(?!{_ITEM})\S)(?:(?:(?!{_ITEM}).)*?\S)?)\s+)?(?<!\S)(?P<item>{_ITEM})\s+(?P<unit>[^\s\d\-—－][^\s]*)"
                         rf"\s+(?P<cur>{_V})\s+{_V}\s+(?P<yoy>{_V})")

_TOTAL = re.compile(r"^(?:合计|总计|小计)")
_PAGE_HDR = re.compile(r"年度报告|^\s*\d+\s*(?:/\s*\d+)?\s*$")


def pages_of(pdf: bytes) -> list[str]:
    import pymupdf

    doc = pymupdf.open(stream=pdf, filetype="pdf")
    return [p.get_text() for p in doc]


def _join(pages: list[str]) -> str:
    """去掉每页前三行里的页眉与页码，各页接成一段 —— 跨页的表格行就接上了。"""
    out = []
    for p in pages:
        lines = p.split("\n")
        head = [ln for ln in lines[:3] if not _PAGE_HDR.search(ln)]
        out.extend(head + lines[3:])
    return "\n".join(out)


def _block(doc: str, head: re.Pattern, end: re.Pattern) -> str:
    m = head.search(doc)
    if not m:
        return ""
    e = end.search(doc, m.end())
    return doc[m.start(): e.start() if e else len(doc)]


def _flat(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def _num(tok: str) -> Decimal | None:
    t = tok.replace(",", "").replace("%", "").strip()
    if t in ("", "-", "—", "－", "不适用"):
        return None
    try:
        return Decimal(t)
    except InvalidOperation:
        return None


def _pct(tok: str) -> Decimal | None:
    v = _num(tok)
    return None if v is None else v / 100


def _amt(tok: str, unit: Decimal) -> Decimal | None:
    v = _num(tok)
    return None if v is None else v * unit


_FIRST_AMT = re.compile(r"^\s*-?[\d,]+\.\d+\s*$", re.M)


def _after_header(s: str) -> str:
    """表体：表头最后一个「增减」所在行之后（表头里可能还跟着单独一行「（%）」）。

    只在第一条金额行之前找 —— 子表切片一直延伸到表后说明，说明里写「同比增减」很常见，
    在整段里找最后一个会把表体当成表头整段跳过（终审 2026-12-05）。"""
    m = _FIRST_AMT.search(s)
    i = s.rfind("增减", 0, m.start() if m else len(s))
    if i < 0:
        return s
    j = s.find("\n", i)
    rest = s[j + 1:] if j >= 0 else ""
    return re.sub(r"^\s*[（(]%[）)]\s*\n", "", rest)


def _by_marker(body: str) -> dict[str, str]:
    """深交所表格按「分行业 / 分产品 / 分地区 / 分销售模式」切段；第一个标记之前（表头、合计行）丢掉。"""
    flat = _flat(body)
    parts = _MARK.split(flat)
    return {_AXIS[parts[i]]: parts[i + 1] for i in range(1, len(parts) - 1, 2)}


def _sse(doc: str) -> tuple[dict[str, list[SegRow]], str]:
    blk = _block(doc, _SSE_HEAD, _SSE_END)
    if not blk:
        return {}, ""
    unit = _unit(blk)
    subs = list(_SSE_SUB.finditer(blk))
    out: dict[str, list[SegRow]] = {}
    for i, m in enumerate(subs):
        part = blk[m.end(): subs[i + 1].start() if i + 1 < len(subs) else len(blk)]
        rows = []
        for r in _SSE_ROW.finditer(_flat(_after_header(part))):
            rev = _amt(r["rev"], unit)
            if rev is None or _TOTAL.match(r["name"]):
                continue
            rows.append(SegRow(name=r["name"], rev=rev, cost=_amt(r["cost"], unit),
                               gm=_pct(r["gm"]), rev_yoy=_pct(r["ry"])))
        if rows:
            out[_AXIS[m.group(1)]] = rows
    return out, blk


def _szse(doc: str) -> tuple[dict[str, list[SegRow]], str]:
    b1 = _block(doc, _SZ1_HEAD, _SZ1_END)
    if not b1:
        return {}, ""
    b2 = _block(doc, _SZ2_HEAD, _SZ2_END)
    u1, u2 = _unit(b1), _unit(b2) if b2 else Decimal(1)
    detail: dict[str, dict[str, re.Match]] = {}
    for axis, seg in _by_marker(b2).items():
        detail[axis] = {norm_name(r["name"]): r for r in _SZ2_ROW.finditer(seg)}
    out: dict[str, list[SegRow]] = {}
    for axis, seg in _by_marker(b1).items():
        rows = []
        for r in _SZ1_ROW.finditer(seg):
            rev = _amt(r["rev"], u1)
            if rev is None or _TOTAL.match(r["name"]):
                continue
            row = SegRow(name=r["name"], rev=rev, rev_prev=_amt(r["prev"], u1), rev_yoy=_pct(r["ry"]))
            if (d := detail.get(axis, {}).get(norm_name(r["name"]))) is not None:
                row.cost, row.gm = _amt(d["cost"], u2), _pct(d["gm"])
            rows.append(row)
        if rows:
            out[axis] = rows
    return out, b1 + ("\n" + b2 if b2 else "")


def parse_segments(pages: list[str]) -> tuple[dict[str, list[SegRow]], str]:
    """axis → 分部行（金额已换算成元，比率为小数）；第二项是抽到的表格原文（存快照用）。读不到返回 ({}, "")。"""
    doc = _join(pages)
    segs, blk = _sse(doc)
    if segs:
        return segs, blk
    return _szse(doc)


def _sse_volumes(doc: str) -> tuple[list[VolRow], str]:
    blk = _block(doc, _SSE_VOL_HEAD, _SSE_VOL_END)
    if not blk:
        return [], ""
    i = blk.rfind("增减")
    header = blk[:i] if i >= 0 else blk
    pos = {k: header.find(w) for k, w in (("prod", "生产量"), ("sales", "销售量"), ("inv", "库存量"))}
    if any(v < 0 for v in pos.values()):
        return [], ""
    order = sorted(pos, key=pos.get)
    out = []
    for r in _SSE_VOL_ROW.finditer(_flat(_after_header(blk))):
        vals = dict(zip(order, (_num(r["a"]), _num(r["b"]), _num(r["c"]))))
        yoys = dict(zip(order, (_pct(r["ay"]), _pct(r["by"]), _pct(r["cy"]))))
        out.append(VolRow(name=r["name"], unit=r["unit"], **vals,
                          **{f"{k}_yoy": v for k, v in yoys.items()}))
    return out, blk


def _szse_volumes(doc: str) -> tuple[list[VolRow], str]:
    blk = _block(doc, _SZ_VOL_HEAD, _SZ_VOL_END)
    if not blk:
        return [], ""
    field = {"销售量": "sales", "生产量": "prod", "库存量": "inv"}
    rows: dict[str, VolRow] = {}
    cur = ""
    for r in _SZ_VOL_ROW.finditer(_flat(_after_header(blk))):
        if r["name"]:
            cur = r["name"]
        if not cur:
            continue
        row = rows.setdefault(cur, VolRow(name=cur, unit=r["unit"]))
        k = field[r["item"]]
        setattr(row, k, _num(r["cur"]))
        setattr(row, f"{k}_yoy", _pct(r["yoy"]))
    return list(rows.values()), blk


def parse_volumes(pages: list[str]) -> tuple[list[VolRow], str]:
    """产销量（数量照表、单位照表，同比为小数）；第二项是表格原文。读不到返回 ([], "")。"""
    doc = _join(pages)
    vols, blk = _sse_volumes(doc)
    if vols:
        return vols, blk
    return _szse_volumes(doc)
