"""A 股分部收入多取几年（第二批第 1 项）：东财同一次响应里就有往年，不多联网。"""
from __future__ import annotations

from datetime import date
from decimal import Decimal as D

from ir_agent import seg_facts
from ir_agent.sources.segments import SegRow, VolRow


def _build(older, **kw):
    now = {"product": [SegRow("甲", D(60), D(30)), SegRow("乙", D(40), D(30))]}
    return seg_facts.build(now, {}, kw.get("vols", []), revenue=D(100), year=2025, as_of=date(2026, 4, 1),
                           as_of_prev=date(2025, 4, 1), em_sid="em", pdf_sid="pdf", older=older)


def _get(facts, key, per):
    return next((f for f in facts if f.key == key and f.period == per), None)


OLD = {2024: ({"product": [SegRow("甲", D(50), D(20)), SegRow("丙", D(40))]}, D(90), date(2025, 4, 1)),
       2023: ({"product": [SegRow("甲", D(45)), SegRow("乙", D(35))]}, D(80), date(2024, 4, 1))}


def test_往年同名分部写进账本_披露日按当年():
    facts, _ = _build(OLD)
    f = _get(facts, "seg_rev.product.甲", "2024FY")
    assert (f.value, f.as_of) == (D(50), date(2025, 4, 1))
    assert _get(facts, "seg_gm.product.甲", "2024FY").value == D("0.6")
    assert _get(facts, "seg_rev.product.甲", "2023FY").value == D(45)


def test_本年没有的分部名不写_说明口径变了():
    facts, notes = _build(OLD)
    assert _get(facts, "seg_rev.product.丙", "2024FY") is None
    assert any("2024" in n and "乙" in n for n in notes)


def test_往年合计超出营收_该年该维度不写():
    bad = {2024: ({"product": [SegRow("甲", D(500))]}, D(90), date(2025, 4, 1))}
    facts, notes = _build(bad)
    assert _get(facts, "seg_rev.product.甲", "2024FY") is None and any("2024" in n for n in notes)


def test_年报已给上年数的_不被往年覆盖():
    now = {"product": [SegRow("甲", D(60), rev_prev=D(55))]}
    facts, _ = seg_facts.build(now, {}, [], revenue=D(60), year=2025, as_of=date(2026, 4, 1),
                               as_of_prev=date(2025, 4, 1), em_sid="em", pdf_sid="pdf", older=OLD)
    assert [f.value for f in facts if f.key == "seg_rev.product.甲" and f.period == "2024FY"] == [D(55)]


def test_上年产销量由本年数与同比倒推():
    facts, _ = _build({}, vols=[VolRow("酒", "吨", sales=D(110), sales_yoy=D("0.1"))])
    f = _get(facts, "vol_sales.酒", "2024FY")
    assert f.value == D(100) and f.method.value != "reported" and f.unit == "吨"


def test_同比为负一或缺_不倒推():
    facts, _ = _build({}, vols=[VolRow("酒", "吨", sales=D(0), sales_yoy=D(-1)), VolRow("油", "吨", sales=D(3))])
    assert _get(facts, "vol_sales.酒", "2024FY") is None and _get(facts, "vol_sales.油", "2024FY") is None


def test_不给往年_与改动前一致():
    facts, _ = _build({})
    assert {f.period for f in facts} == {"2025FY"}


def test_年报已给上年数的分部_不说历史接不上():
    now = {"product": [SegRow("甲", D(60), rev_prev=D(55)), SegRow("乙", D(40))]}
    _, notes = seg_facts.build(now, {}, [], revenue=D(100), year=2025, as_of=date(2026, 4, 1),
                               as_of_prev=date(2025, 4, 1), em_sid="em", pdf_sid="pdf",
                               older={2024: ({"product": [SegRow("丙", D(50))]}, D(90), date(2025, 4, 1))})
    gone = [n for n in notes if "2024 年" in n and "历史接不上" in n]
    assert len(gone) == 1 and "乙" in gone[0] and "甲" not in gone[0]


# ── 十年分业务：只供引用，放进引用区 ────────────────────────────

def _long(rows_by_year, now):
    """rows_by_year：{年: {axis: 行}}；now：本年的 axis → 行。"""
    facts, _ = seg_facts.build(now, {}, [], revenue=D(100), year=2025, as_of=date(2026, 4, 1), as_of_prev=None,
                               em_sid="em", pdf_sid=None)
    older = {y: (axes, D(100), date(y + 1, 4, 1)) for y, axes in rows_by_year.items()}
    older[2025] = (now, D(100), date(2026, 4, 1))
    return facts, {(c.key, c.period): c for c in seg_facts.history(facts, older, revenue=D(100), year=2025, em_sid="em")}


NOW = {"product": [SegRow("屠宰、肉食", D(70), D(35)), SegRow("乙", D(40), D(30)), SegRow("分部间抵销", D(-10))],
       "geo": [SegRow("国内", D(100))]}


def test_十年分业务_同名才接_抵销和唯一一项不列():
    old = {y: {"product": [SegRow("屠宰、肉食", D(60), D(36)), SegRow("乙旧名", D(30))]} for y in range(2016, 2025)}
    facts, got = _long(old, NOW)
    c = got["cite.seg_rev.product.屠宰_肉食", "2016FY"]
    assert (c.value, c.disclosed, c.label) == (D(60), date(2017, 4, 1), "屠宰、肉食收入")
    assert got["cite.seg_gm.product.屠宰_肉食", "2016FY"].value == D("0.4")
    assert ("cite.seg_rev.product.乙", "2025FY") in got and ("cite.seg_rev.product.乙", "2024FY") not in got
    assert not any("抵销" in k or ".geo." in k for k, _ in got)
    assert all(f.period in ("2025FY",) for f in facts)                     # 账本里没有多出年份


def test_十年分业务_行业和产品只留年数更长的一种():
    old = {y: {"industry": [SegRow("甲业", D(90))], **({"product": [SegRow("甲", D(60))]} if y >= 2021 else {})}
           for y in range(2016, 2025)}
    _, got = _long(old, {"product": [SegRow("甲", D(60))], "industry": [SegRow("甲业", D(90))]})
    assert {k.split(".")[2] for k, _ in got} == {"industry"}


def test_十年分业务_合计超过营收的年份不要():
    old = {y: {"product": [SegRow("甲", D(60))]} for y in range(2016, 2025)}
    old[2020] = {"product": [SegRow("甲", D(60)), SegRow("乙", D(60))]}
    _, got = _long(old, {"product": [SegRow("甲", D(60))]})
    assert ("cite.seg_rev.product.甲", "2019FY") in got and ("cite.seg_rev.product.甲", "2020FY") not in got


def test_十年分业务_接不上几年的不列():
    assert _long({2024: {"product": [SegRow("甲", D(60))]}}, {"product": [SegRow("甲", D(60))]})[1] == {}


def test_名称本身带收入两字不重复():
    _, got = _long({y: {"product": [SegRow("煤炭收入", D(60))]} for y in range(2016, 2025)}, {"product": [SegRow("煤炭收入", D(60))]})
    assert got["cite.seg_rev.product.煤炭收入", "2020FY"].label == "煤炭收入"
