"""材料包接进第二阶段研报：撰写拿撰写版、辩论与回写拿辩论版（spec 2026-12-03-debate-materials）。"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

from ir_agent import analyst, debate, full, materials, review_prompts
from ir_agent.debate import Challenge, ChallengeKind, DebateResult
from ir_agent.ledger import FactLedger

AS_OF = date(2026, 12, 3)


def _wire(monkeypatch, pack=("W-PACK", "D-PACK"), notes=("超长说明",)):
    seen = {}

    def fake_write_body(cat, client, **kw):
        seen["context"] = kw.get("context")
        return "正文", None

    def fake_debate(cat, body, client, period, materials="", material_notes=None):
        seen["materials"], seen["notes"] = materials, material_notes
        return body, 0, "", ""

    def fake_pack(out, ledger, as_of, *, for_writer, budget=None):
        return (pack[0], []) if for_writer else (pack[1], list(notes))

    monkeypatch.setattr(analyst, "write_body", fake_write_body)
    monkeypatch.setattr(analyst.FactCatalog, "from_ledger",
                        classmethod(lambda cls, *a, **k: SimpleNamespace(evidence=None)))
    monkeypatch.setattr(full, "_catalog_periods", lambda r: ())
    monkeypatch.setattr(full, "_build_evidence", lambda r, code: None)
    monkeypatch.setattr(full, "make_client", lambda model=None: SimpleNamespace(total_cost_usd=0.0))
    monkeypatch.setattr(full, "_debate_and_revise", fake_debate)
    monkeypatch.setattr(materials, "build_pack", fake_pack)
    return seen


def _call(tmp_path):
    r = SimpleNamespace(ledger=FactLedger(), period="2026FY", as_of=AS_OF)
    full._write_full_report("NVDA", r, "简报原文", None, SimpleNamespace(summary=lambda: "DCF"), {},
                            out=tmp_path)


def test_writer_context_is_writer_pack(monkeypatch, tmp_path):
    seen = _wire(monkeypatch)
    _call(tmp_path)
    assert seen["context"].startswith("W-PACK")
    assert review_prompts.DISPUTE_NOTE.strip() in seen["context"]
    assert seen["materials"] == "D-PACK" and seen["notes"] == ["超长说明"]


def test_writer_pack_empty_falls_back_to_brief(monkeypatch, tmp_path):
    seen = _wire(monkeypatch, pack=("", ""), notes=())
    _call(tmp_path)
    assert seen["context"].startswith("**已完成的分析简报**\n\n简报原文")
    assert review_prompts.DISPUTE_NOTE.strip() in seen["context"]


def test_pack_failure_does_not_kill_report(monkeypatch, tmp_path):
    seen = _wire(monkeypatch)

    def boom(*a, **k):
        raise OSError("读不到")
    monkeypatch.setattr(materials, "build_pack", boom)
    _call(tmp_path)
    assert seen["context"].startswith("**已完成的分析简报**\n\n简报原文")
    assert review_prompts.DISPUTE_NOTE.strip() in seen["context"]
    assert seen["materials"] == ""
    assert any("前序材料包未生成（OSError）" in n for n in seen["notes"])


def _cat():
    return SimpleNamespace()


def test_debate_receives_material_notes(monkeypatch):
    got = {}

    def fake_run(cat, draft, client, period="", materials=""):
        got["materials"] = materials
        return DebateResult()
    monkeypatch.setattr(full, "run_debate", fake_run)
    body, n, md, note = full._debate_and_revise(_cat(), "正文", None, "2026FY", materials="D-PACK",
                                               material_notes=["材料包超长，assumptions.md 只保留…"])
    assert got["materials"] == "D-PACK" and "材料包超长" in md


def test_revise_gets_materials(monkeypatch):
    got = {}
    c = Challenge(index=1, kind=ChallengeKind.UNSOURCED, passage="某句", objection="无据",
                  verdict="成立")

    def fake_run(cat, draft, client, period="", materials=""):
        return DebateResult(challenges=[c])

    def fake_revise(cat, body, challenges, client, materials=""):
        got["materials"] = materials
        return body, True
    monkeypatch.setattr(full, "run_debate", fake_run)
    monkeypatch.setattr(full, "revise_from_verdicts", fake_revise)
    full._debate_and_revise(_cat(), "正文", None, "2026FY", materials="D-PACK")
    assert got["materials"] == "D-PACK"


def test_debate_module_untouched_by_default():
    """不传材料时 _debate_and_revise 照旧可用（旧调用点 / 测试替身）。"""
    import inspect
    sig = inspect.signature(full._debate_and_revise)
    assert sig.parameters["materials"].default == "" and sig.parameters["material_notes"].default is None
    assert debate.run_debate.__defaults__ is not None
