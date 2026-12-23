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
