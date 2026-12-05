"""分部与产销量：两源合并、勾稽、写成账本事实（spec 2026-12-05 6.1）。"""
from datetime import date
from decimal import Decimal as D

from ir_agent.ledger import Method
from ir_agent.seg_facts import build
from ir_agent.sources.segments import SegRow, VolRow

AS_OF, PREV = date(2026, 4, 17), date(2025, 4, 3)
REV = D("1000")


def _run(em=None, pdf=None, vols=(), revenue=REV, as_of_prev=PREV):
    return build(em or {}, pdf or {}, list(vols), revenue=revenue, year=2025, as_of=AS_OF,
                 as_of_prev=as_of_prev, em_sid="em_mainop_x", pdf_sid="annual_segments_y")


def _f(facts, key, period="2025FY"):
    hit = [f for f in facts if f.key == key and f.period == period]
    assert len(hit) <= 1
    return hit[0] if hit else None


def test_两源差异小_用东财():
    facts, notes = _run(em={"industry": [SegRow("酒类", D("990"), D("90"))]},
                        pdf={"industry": [SegRow("酒类", D("993"), D("90"), rev_yoy=D("-0.01"))]})
    f = _f(facts, "seg_rev.industry.酒类")
    assert (f.value, f.source_id, f.method) == (D("990"), "em_mainop_x", Method.REPORTED)
    assert f.as_of == AS_OF and f.unit == "元"
    assert _f(facts, "seg_rev_yoy.industry.酒类").source_id == "annual_segments_y"   # 东财没有同比，取年报
    assert not any("以年报为准" in n for n in notes)


def test_两源差异大_以年报为准():
    facts, notes = _run(em={"industry": [SegRow("酒类", D("900"), D("90"))]},
                        pdf={"industry": [SegRow("酒类", D("990"), D("95"))]})
    f = _f(facts, "seg_rev.industry.酒类")
    assert (f.value, f.source_id) == (D("990"), "annual_segments_y")
    assert _f(facts, "seg_cost.industry.酒类").value == D("95")
    assert any("酒类" in n and "以年报为准" in n for n in notes)


def test_名称对不上不比对():
    facts, notes = _run(em={"product": [SegRow("茅台酒", D("880"), D("60")), SegRow("其他系列酒", D("110"), D("50"))]},
                        pdf={"product": [SegRow("系列酒", D("500"), D("50"))]})
    assert _f(facts, "seg_rev.product.其他系列酒").value == D("110")
    assert _f(facts, "seg_rev.product.系列酒") is None
    assert not any("以年报为准" in n for n in notes)


def test_东财缺的维度用年报():
    facts, notes = _run(em={"industry": [SegRow("酒类", D("990"), D("90"))]},
                        pdf={"channel": [SegRow("直销", D("500"), D("20")), SegRow("批发代理", D("490"), D("70"))]})
    assert _f(facts, "seg_rev.channel.直销").source_id == "annual_segments_y"


def test_合计超出营业收入_该维度不写():
    facts, notes = _run(em={"geo": [SegRow("国内", D("900"), D("1")), SegRow("国外", D("200"), D("1"))]})
    assert not any(f.key.startswith("seg_") and ".geo." in f.key for f in facts)
    assert any("地区" in n and "不写入" in n for n in notes)


def test_覆盖不足_照写并说明():
    facts, notes = _run(em={"product": [SegRow("A", D("700"), D("300"))]})
    assert _f(facts, "seg_rev.product.A").value == D("700")
    assert any("覆盖不足：合计占营业收入 70.0%" in n for n in notes)


def test_毛利率为计算值_带来源():
    facts, notes = _run(em={"industry": [SegRow("酒类", D("990"), D("90"), gm=D("0.9091"))]})
    rev, cost, gm = (_f(facts, f"{k}.industry.酒类") for k in ("seg_rev", "seg_cost", "seg_gm"))
    assert gm.method == Method.COMPUTED
    assert abs(gm.value - (1 - D("90") / D("990"))) < D("1e-9")
    assert set(gm.derived_from) == {rev.ref, cost.ref}
    assert gm.unit == "ratio"
    assert not any("毛利率" in n for n in notes)


def test_报告毛利率与计算值差超过万分之一_记说明():
    _, notes = _run(em={"industry": [SegRow("酒类", D("990"), D("90"), gm=D("0.9050"))]})
    assert any("酒类" in n and "毛利率" in n for n in notes)


def test_只有营收的分部只写营收():
    facts, _ = _run(pdf={"product": [SegRow("网联服务及其他", D("900"), rev_yoy=D("0.0952"))]})
    assert _f(facts, "seg_rev.product.网联服务及其他") is not None
    assert _f(facts, "seg_cost.product.网联服务及其他") is None
    assert _f(facts, "seg_gm.product.网联服务及其他") is None


def test_上年金额写上一期():
    facts, _ = _run(pdf={"product": [SegRow("智能座舱", D("900"), rev_prev=D("800"))]})
    f = _f(facts, "seg_rev.product.智能座舱", "2024FY")
    assert (f.value, f.as_of) == (D("800"), PREV)


def test_上年披露日取不到_用本期并说明():
    facts, notes = _run(pdf={"product": [SegRow("智能座舱", D("900"), rev_prev=D("800"))]}, as_of_prev=None)
    assert _f(facts, "seg_rev.product.智能座舱", "2024FY").as_of == AS_OF
    assert any("上年" in n and "披露日" in n for n in notes)


def test_名称规范化进键():
    facts, _ = _run(pdf={"product": [SegRow("屠宰、肉食 产品(含加工)", D("900"))]})
    assert _f(facts, "seg_rev.product.屠宰_肉食产品_含加工") is not None


def test_产销量七类键():
    v = VolRow("酒类", "吨", sales=D("85104.14"), prod=D("116123.73"), inv=D("339977.86"),
               sales_yoy=D("0.0213"), prod_yoy=D("0.1125"), inv_yoy=None)
    facts, _ = _run(vols=[v])
    s = _f(facts, "vol_sales.酒类")
    assert (s.value, s.unit, s.source_id) == (D("85104.14"), "吨", "annual_segments_y")
    assert _f(facts, "vol_prod_yoy.酒类").unit == "ratio"
    assert _f(facts, "vol_inv_yoy.酒类") is None
    assert _f(facts, "vol_inv.酒类").value == D("339977.86")
