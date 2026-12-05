"""账本键里直接用中文分部名（spec 2026-12-05 十.1）：每个占位符消费处都要认得它。"""
from datetime import date, datetime
from decimal import Decimal

from ir_agent import audit, basis, citation, materials
from ir_agent.ledger import Fact, FactLedger, Method
from ir_agent.sources.snapshot import SnapshotStore

AS_OF = date(2026, 5, 1)
REF = "[[seg_rev.product.茅台酒@2025FY]]"


def _ledger(tmp_path):
    store = SnapshotStore(tmp_path)
    sid = store.save("em_mainop", {"x": 1}, "https://example.test", datetime(2026, 4, 30))
    led = FactLedger()
    led.put(Fact("seg_rev.product.茅台酒", Decimal("150000000000"), "元", "2025FY",
                 date(2026, 4, 17), sid, Method.REPORTED, currency="CNY"))
    return led, store


def test_render_认中文键(tmp_path):
    led, _ = _ledger(tmp_path)
    out, notes = citation.render(f"茅台酒营收 {REF}", led, AS_OF)
    assert "[[" not in out
    assert len(notes) == 1


def test_basis_fact_认中文键(tmp_path):
    led, _ = _ledger(tmp_path)
    b = basis.Basis.fact(REF)
    assert basis.validate([b], led, f"正文 {REF}", AS_OF) == []


def test_materials_取得到就原样保留(tmp_path):
    led, _ = _ledger(tmp_path)
    assert materials.neutralize_refs(f"见 {REF}", led, AS_OF) == f"见 {REF}"
    gone = materials.neutralize_refs("见 [[seg_rev.product.不存在@2025FY]]", led, AS_OF)
    assert "[[" not in gone


def test_audit_中文键可溯源(tmp_path):
    led, store = _ledger(tmp_path)
    res = audit.audit(f"茅台酒营收 {REF}。", led, store, AS_OF)
    assert res.unrendered == []
    assert res.traceability == 1.0
