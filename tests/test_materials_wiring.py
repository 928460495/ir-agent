"""材料包是唯一出口（spec 5.8、R21）：简报撰写、研报撰写、辩论三方、回写看同一份材料。"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

from ir_agent import analyst, debate, full, materials, review_prompts
from ir_agent.debate import Challenge, ChallengeKind, DebateResult
from ir_agent.ledger import FactLedger

AS_OF = date(2026, 12, 3)


def _wire(monkeypatch, pack="PACK", notes=("超长说明",)):
    """`pack=None` 时不打 build_pack 的桩，走真的材料包。"""
    seen = {}

    def fake_write_body(cat, client, **kw):
        seen["context"] = kw.get("context")
        return "正文", None

    def fake_debate(cat, body, client, period, materials="", material_notes=None, out=None, **_ck):
        seen["materials"], seen["notes"] = materials, material_notes
        return body, 0, "", ""

    def fake_pack(out, ledger, as_of, *, stage, budget=None, **ids):
        seen.setdefault("stages", []).append(stage)
        seen["ids"] = ids                 # 编号渲染参数（spec 2026-12-06）：语料库、章节页码、年报标签
        return pack, list(notes)

    monkeypatch.setattr(analyst, "write_body", fake_write_body)
    monkeypatch.setattr(analyst.FactCatalog, "from_ledger",
                        classmethod(lambda cls, *a, **k: SimpleNamespace(evidence=None)))
    monkeypatch.setattr(full, "_catalog_periods", lambda r: ())
    monkeypatch.setattr(full, "_build_evidence", lambda r, code: None)
    monkeypatch.setattr(full, "make_client", lambda model=None, **_: SimpleNamespace(total_cost_usd=0.0))
    monkeypatch.setattr(full, "_debate_and_revise", fake_debate)
    if pack is not None:
        monkeypatch.setattr(materials, "build_pack", fake_pack)
    return seen


def _call(tmp_path):
    r = SimpleNamespace(ledger=FactLedger(), period="2026FY", as_of=AS_OF)
    full._write_full_report("NVDA", r, "简报原文", None, SimpleNamespace(summary=lambda: "DCF"),
                            out=tmp_path)


def test_撰写者与辩论三方拿同一份材料(monkeypatch, tmp_path):
    seen = _wire(monkeypatch)
    _call(tmp_path)
    assert seen["context"] == "PACK" == seen["materials"]
    assert seen["notes"] == ["超长说明"] and set(seen["stages"]) == {"report"}
    assert len(seen["stages"]) == 1, "只建一次，两处逐字相同"
    assert set(seen["ids"]) == {"corpus", "sections_pages", "annual_tag"} and seen["ids"]["annual_tag"] == "年报"  # 桩 r 没有 code，按 A 股


def test_真材料包_撰写与辩论一致_争议说明只出现一次(monkeypatch, tmp_path):
    """T9 的断言（context 以原 context 开头并含 DISPUTE_NOTE）随统一出口改为：说明随规则放在材料包里，
    撰写者与辩论三方各拿到一次，write_body 不再另拼。"""
    seen = _wire(monkeypatch, pack=None)
    (tmp_path / "strategy.md").write_text("战略定稿", encoding="utf-8")
    _call(tmp_path)
    assert seen["context"] == seen["materials"] and "战略定稿" in seen["context"]
    assert seen["context"].count(review_prompts.DISPUTE_NOTE.strip()) == 1
    assert seen["context"].startswith(materials.HEAD)


def test_writer_pack_empty_falls_back_to_brief(monkeypatch, tmp_path):
    seen = _wire(monkeypatch, pack="", notes=())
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
    assert review_prompts.DISPUTE_NOTE.strip() in seen["materials"], "退路上辩论三方同样拿到争议说明"
    assert any("前序材料包未生成（OSError: 读不到）" in n for n in seen["notes"])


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

    def fake_revise(cat, body, challenges, client, *, materials="", judge=None, out=None):
        got["materials"] = materials
        return body, [], [], []
    monkeypatch.setattr(full, "run_debate", fake_run)
    monkeypatch.setattr(full, "revise_in_loop", fake_revise)
    full._debate_and_revise(_cat(), "正文", None, "2026FY", materials="D-PACK")
    assert got["materials"] == "D-PACK"


def test_debate_module_untouched_by_default():
    """不传材料时 _debate_and_revise 照旧可用（旧调用点 / 测试替身）。"""
    import inspect
    sig = inspect.signature(full._debate_and_revise)
    assert sig.parameters["materials"].default == "" and sig.parameters["material_notes"].default is None
    assert debate.run_debate.__defaults__ is not None


def test_回写说明进清单_带辩论回写前缀_登记了标记(monkeypatch, tmp_path):
    """回写的说明（无法定位未回写、争议标记、升级披露）是清单条目：前缀要登记在 `research._PREFIX`，
    否则会被渲染成「未生成」（清单生产者的既有纪律）。"""
    from ir_agent import research
    c = Challenge(index=2, kind=ChallengeKind.UNSOURCED, passage="某句", objection="无据", verdict="成立")
    monkeypatch.setattr(full, "run_debate", lambda *a, **k: DebateResult(challenges=[c]))
    monkeypatch.setattr(full, "revise_in_loop", lambda *a, **k: (
        "正文", [], [], ["挑战第 2 项无法定位原句，未回写"]))
    body, n, md, note = full._debate_and_revise(_cat(), "正文", None, "2026FY", out=tmp_path)
    assert note.startswith("辩论回写：") and "挑战第 2 项无法定位原句，未回写" in note
    assert research._mark(note) == "  ⚠ "


def test_回写把out交给回写(monkeypatch, tmp_path):
    # 清掉上次的争议记录与 report_loop.json 已挪到 _write_full_report 开头（终审 I1(e)），
    # 见 test_研报撰写失败时_旧的研报正文争议记录与loop_json已清掉
    got = {}
    c = Challenge(index=1, kind=ChallengeKind.LOGIC, passage="某句", objection="x", verdict="成立")
    monkeypatch.setattr(full, "run_debate", lambda *a, **k: DebateResult(challenges=[c]))

    def fake(cat, body, challenges, client, *, materials="", judge=None, out=None):
        got["out"] = out
        return body, [], [], []
    monkeypatch.setattr(full, "revise_in_loop", fake)
    full._debate_and_revise(_cat(), "正文", None, "2026FY", out=tmp_path)
    assert got["out"] == tmp_path


def test_研报成稿时_旧的研报正文争议记录同样清掉(monkeypatch, tmp_path):
    _wire(monkeypatch)
    (tmp_path / "争议记录_研报正文.md").write_text("旧", encoding="utf-8")
    (tmp_path / "report_loop.json").write_text("{}", encoding="utf-8")
    _call(tmp_path)
    assert not (tmp_path / "争议记录_研报正文.md").exists(), "过期的争议记录不能留给这次的产物清单"
    assert not (tmp_path / "report_loop.json").exists()


# ── run_brief：提示词截获（spec 5.8 第 7 条；本仓只做 A 股，美股一遍不移植）──────────

def _brief_run(monkeypatch, tmp_path, code):
    import json

    from tests.test_full_context import _offline, _PhaseR, _stub_brief
    seq = _offline(monkeypatch, full)
    _stub_brief(monkeypatch, full, seq)
    seen = {}

    def fake_write(cat, client, **kw):
        seen.update(kw)
        return "", None
    monkeypatch.setattr(full, "write_body", fake_write)
    for f in ("macro_view.md", "strategy.md", "value_chain.md", "drivers.md", "stance_a.md", "stance_b.md"):
        (tmp_path / f).write_text(f"{f}-BODY", encoding="utf-8")
    (tmp_path / "state.json").write_text(json.dumps(
        {"pr": {"商业周期": "周期 CYCLE-TEXT", "分部": "分部 SEG-TEXT"}}, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "争议记录_战略.md").write_text(
        "# 争议记录：战略\n\n## 请选择\n\n- [x] 采用撰写者稿\n", encoding="utf-8")
    seen["outcome"] = full.run_brief(code, _PhaseR(), date(2026, 10, 12), tmp_path, "xhl")
    return seen


def _check_brief_prompt(seen):
    ctx = seen["context"]
    assert ctx.startswith(materials.HEAD) and "## 文件说明" in ctx
    assert "CYCLE-TEXT" in ctx and "SEG-TEXT" in ctx, "简报要看到商业周期与分部"
    assert "drivers.md-BODY" in ctx and "本阶段产物，尚未经人审" in ctx
    assert "人工裁决：采用撰写者稿" in ctx
    assert ctx.count(review_prompts.DISPUTE_NOTE.strip()) == 1
    for k in ("comps_summary", "macro_summary", "industry_summary", "strategy_summary",
              "chain_summary", "consensus_summary"):
        assert not seen.get(k), f"{k} 不再单独传，材料全在 context 里"


def test_run_brief_A股_提示词里是分层材料包(monkeypatch, tmp_path):
    _check_brief_prompt(_brief_run(monkeypatch, tmp_path, "600183"))


def test_简报的降级说明与退路说明进skipped(monkeypatch, tmp_path):
    monkeypatch.setattr(materials, "build_pack", lambda *a, **k: ("PACK", ["降级-X"]))
    seen = _brief_run(monkeypatch, tmp_path, "600183")
    assert seen["context"] == "PACK" and "降级-X" in "\n".join(seen["outcome"].skipped)


def test_简报材料包失败_说明带异常原文且进skipped(monkeypatch, tmp_path):
    def boom(*a, **k):
        raise OSError("读不到")
    monkeypatch.setattr(materials, "build_pack", boom)
    seen = _brief_run(monkeypatch, tmp_path, "600183")
    assert review_prompts.DISPUTE_NOTE.strip() in seen["context"]
    assert any("前序材料包未生成（OSError: 读不到）" in x for x in seen["outcome"].skipped)


def test_研报撰写失败时材料包说明仍被返回(monkeypatch, tmp_path):
    from ir_agent.analyst import AnalystRefused
    _wire(monkeypatch)

    def boom_pack(*a, **k):
        raise OSError("读不到")

    def refuse(cat, client, **kw):
        raise AnalystRefused("拒绝", raw="")
    monkeypatch.setattr(materials, "build_pack", boom_pack)
    monkeypatch.setattr(analyst, "write_body", refuse)
    r = SimpleNamespace(ledger=FactLedger(), period="2026FY", as_of=AS_OF)
    res = full._write_full_report("NVDA", r, "简报", None, SimpleNamespace(summary=lambda: "DCF"), out=tmp_path)
    assert "前序材料包未生成（OSError: 读不到）" in res[4]


def test_辩论失败时材料包说明仍在返回的说明里(monkeypatch):
    for exc in (debate.DebateRefused("拒绝"), full.ClaudeCliError("断流")):
        def boom(*a, **k):
            raise exc
        monkeypatch.setattr(full, "run_debate", boom)
        body, n, md, note = full._debate_and_revise(
            _cat(), "正文", None, "2026FY", materials="X",
            material_notes=["前序材料包未生成（OSError: 读不到）", "材料包超长：降级-X"])
        assert body == "正文" and "多空辩论未完成" in note
        assert "前序材料包未生成（OSError: 读不到）" in note and "降级-X" in note


def test_研报撰写失败时_旧的研报正文争议记录与loop_json已清掉(monkeypatch, tmp_path):
    """终审 I1(e)：清旧产物放在 _write_full_report 开头 —— 撰写者本身失败（辩论回写根本没跑）
    也不能把上一轮的 争议记录_研报正文.md 留给这次的产物清单。"""
    from ir_agent.analyst import AnalystRefused
    _wire(monkeypatch)
    (tmp_path / "争议记录_研报正文.md").write_text("旧", encoding="utf-8")
    (tmp_path / "report_loop.json").write_text("{}", encoding="utf-8")

    def refuse(cat, client, **kw):
        raise AnalystRefused("拒绝", raw="")
    monkeypatch.setattr(analyst, "write_body", refuse)
    r = SimpleNamespace(ledger=FactLedger(), period="2026FY", as_of=AS_OF)
    res = full._write_full_report("NVDA", r, "简报", None, SimpleNamespace(summary=lambda: "DCF"),
                                  out=tmp_path)
    assert res[0] is None
    assert not (tmp_path / "争议记录_研报正文.md").exists()
    assert not (tmp_path / "report_loop.json").exists()
