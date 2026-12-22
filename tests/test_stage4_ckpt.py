"""阶段④ 检查点与续跑（2026-12-18 NVDA 实跑 A，乙方案）：研报初稿、成稿辩论、回写三步各存检查点，
指纹（判断项、简报、估值摘要、材料包、模型名）不变时原命令再跑一次就从第一个没完成的步骤接着跑。
NVDA-1216：回写撞 5 小时额度，只能整个 --value 重跑，多花 $5.79。"""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from ir_agent import analyst, full, materials, research, stage4_ckpt as CK
from ir_agent.debate import Challenge, ChallengeKind, DebateRefused, DebateResult
from ir_agent.ledger import FactLedger
from ir_agent.revision import RevisionFailed

AS_OF = date(2026, 12, 16)


# ── 模块本身 ──
def test_存取往返与指纹状态(tmp_path):
    fp = CK.fingerprint("a", "b")
    assert CK.load(tmp_path, fp) == ({}, "none")
    CK.save(tmp_path, fp, {"draft": "初稿"})
    assert CK.load(tmp_path, fp) == ({"draft": "初稿"}, "match")
    assert CK.load(tmp_path, CK.fingerprint("a", "c")) == ({}, "mismatch")
    (tmp_path / CK.CKPT).write_text("{坏的", encoding="utf-8")
    assert CK.load(tmp_path, fp) == ({}, "corrupt")


def test_指纹各部分有分隔():
    assert CK.fingerprint("ab", "c") != CK.fingerprint("a", "bc")


def test_挑战往返后相等():
    c = Challenge(index=1, kind=ChallengeKind.LOGIC, passage="甲", objection="乙", response="丙",
                  verdict="成立", rationale="丁", sentences=(1, 3))
    assert Challenge.from_json(c.to_json()) == c


# ── _write_full_report 续跑 ──
class _Calls:
    def __init__(self):
        self.write = self.debate = self.revise = 0
        self.debate_fail = self.revise_fail = 0      # 前几次调用失败
        self.upheld = True


def _wire(monkeypatch, calls: _Calls):
    def write_body(cat, client, **kw):
        calls.write += 1
        return "初稿。", None

    def run_debate(cat, draft, client, period, materials=""):
        calls.debate += 1
        if calls.debate_fail:
            calls.debate_fail -= 1
            raise DebateRefused("拒绝")
        c = Challenge(index=1, kind=ChallengeKind.LOGIC, passage="初稿", objection="不对",
                      verdict="成立" if calls.upheld else "不成立", sentences=(1,))
        return DebateResult(challenges=[c], rounds=1)

    def revise_in_loop(cat, body, challenges, client, materials="", out=None):
        calls.revise += 1
        if calls.revise_fail:
            calls.revise_fail -= 1
            raise RevisionFailed("额度用完")
        (out / "争议记录_研报正文.md").write_text("争议", encoding="utf-8")
        (out / "report_loop.json").write_text('{"rounds": []}', encoding="utf-8")
        return "修订稿。", [], [], ["辩论回写：已落实"]

    monkeypatch.setattr(analyst, "write_body", write_body)
    monkeypatch.setattr(analyst.FactCatalog, "from_ledger", lambda *a, **k: SimpleNamespace(evidence=None))
    monkeypatch.setattr(full, "_catalog_periods", lambda r: ())
    monkeypatch.setattr(full, "_build_evidence", lambda r, code: None)
    monkeypatch.setattr(full, "make_client", lambda model=None, **_: SimpleNamespace(total_cost_usd=0.0))
    monkeypatch.setattr(materials, "build_pack", lambda *a, **k: ("PACK", []))
    monkeypatch.setattr(full, "run_debate", run_debate)
    monkeypatch.setattr(full, "revise_in_loop", revise_in_loop)


def _run(tmp_path):
    r = SimpleNamespace(ledger=FactLedger(), period="2026FY", as_of=AS_OF)
    notes: list[str] = []
    res = full._write_full_report("NVDA", r, "简报", None, SimpleNamespace(summary=lambda: "DCF"),
                                  out=tmp_path, ck_notes=notes)
    return res, notes


def test_首跑存三步_续跑全部复用并写回附带文件(monkeypatch, tmp_path):
    calls = _Calls(); _wire(monkeypatch, calls)
    (tmp_path / "assumptions.json").write_text("{}", encoding="utf-8")
    res, notes = _run(tmp_path)
    assert res[0] == "修订稿。" and (calls.write, calls.debate, calls.revise) == (1, 1, 1)
    assert not notes
    res, notes = _run(tmp_path)
    assert (calls.write, calls.debate, calls.revise) == (1, 1, 1)
    assert res[0] == "修订稿。" and res[3] and "辩论回写：已落实" in res[4]
    assert (tmp_path / "争议记录_研报正文.md").read_text(encoding="utf-8") == "争议"
    assert (tmp_path / "report_loop.json").exists()
    assert any(n.startswith("阶段④ 检查点：") and "沿用" in n for n in notes)


def test_回写失败不存revised_续跑只做回写(monkeypatch, tmp_path):
    calls = _Calls(); calls.revise_fail = 1; _wire(monkeypatch, calls)
    res, _ = _run(tmp_path)
    assert res[0] == "初稿。" and "辩论回写未完成" in res[4]
    res, notes = _run(tmp_path)
    assert (calls.write, calls.debate, calls.revise) == (1, 1, 2)
    assert res[0] == "修订稿。"


def test_辩论失败只存初稿_续跑从辩论开始(monkeypatch, tmp_path):
    calls = _Calls(); calls.debate_fail = 1; _wire(monkeypatch, calls)
    _run(tmp_path)
    res, _ = _run(tmp_path)
    assert (calls.write, calls.debate, calls.revise) == (1, 2, 1)
    assert res[0] == "修订稿。"


def test_改了判断项不复用(monkeypatch, tmp_path):
    calls = _Calls(); _wire(monkeypatch, calls)
    (tmp_path / "assumptions.json").write_text('{"v": 1}', encoding="utf-8")
    _run(tmp_path)
    (tmp_path / "assumptions.json").write_text('{"v": 2}', encoding="utf-8")
    res, notes = _run(tmp_path)
    assert (calls.write, calls.debate, calls.revise) == (2, 2, 2)
    assert any("与本次输入不一致" in n for n in notes)


def test_检查点损坏从头跑(monkeypatch, tmp_path):
    calls = _Calls(); _wire(monkeypatch, calls)
    (tmp_path / CK.CKPT).write_text("{坏的", encoding="utf-8")
    res, notes = _run(tmp_path)
    assert calls.write == 1 and res[0] == "修订稿。"
    assert any("读不出" in n for n in notes)


def test_无成立挑战时revised等于初稿_续跑不再调用(monkeypatch, tmp_path):
    calls = _Calls(); calls.upheld = False; _wire(monkeypatch, calls)
    res, _ = _run(tmp_path)
    assert res[0] == "初稿。" and calls.revise == 0
    res, _ = _run(tmp_path)
    assert (calls.write, calls.debate, calls.revise) == (1, 1, 0) and res[0] == "初稿。"


@pytest.mark.parametrize("note", ["阶段④ 检查点：沿用上次运行的研报初稿", "阶段④ 检查点：与本次输入不一致，已从头撰写"])
def test_检查点说明渲染成警示不是未生成(note):
    line = f"  {research._mark(note)}{note}"
    assert "未生成" not in line and "⚠" in line


# ── 终审 I1：检查点字段缺失或类型不对 → 从坏的那一步起重做，不崩 ──
def _corrupt(tmp_path, mutate):
    import json
    p = tmp_path / CK.CKPT
    d = json.loads(p.read_text(encoding="utf-8"))
    mutate(d["steps"])
    p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")


@pytest.mark.parametrize("mutate, want", [
    (lambda s: s["revised"].pop("body"), (1, 1, 2)),
    (lambda s: s.__setitem__("revised", []), (1, 1, 2)),
    (lambda s: s["debate"].pop("challenges"), (1, 2, 2)),
    (lambda s: s["debate"]["challenges"][0].__setitem__("kind", "XX"), (1, 2, 2)),
    (lambda s: s.__setitem__("draft", None), (2, 2, 2)),
])
def test_检查点字段坏了从坏的那步起重做(monkeypatch, tmp_path, mutate, want):
    calls = _Calls(); _wire(monkeypatch, calls)
    _run(tmp_path)
    _corrupt(tmp_path, mutate)
    res, notes = _run(tmp_path)
    assert (calls.write, calls.debate, calls.revise) == want and res[0] == "修订稿。"
    assert any(n.startswith("阶段④ 检查点：") and "不完整" in n for n in notes)


# ── 终审 I2：撰写者看到的账本数值变了，指纹要变 ──
def test_账本数值变了不复用(monkeypatch, tmp_path):
    calls = _Calls(); _wire(monkeypatch, calls)
    cat_text = {"v": "营收 100"}
    monkeypatch.setattr(analyst.FactCatalog, "from_ledger",
                        lambda *a, **k: SimpleNamespace(evidence=None, render_for_prompt=lambda: cat_text["v"]))
    _run(tmp_path)
    cat_text["v"] = "营收 120"
    _run(tmp_path)
    assert calls.write == 2


# ── 写盘失败不能在付过钱的调用之后崩 ──
def test_检查点写盘失败不崩(monkeypatch, tmp_path):
    calls = _Calls(); _wire(monkeypatch, calls)

    def boom(*a, **k):
        raise OSError("磁盘满")
    monkeypatch.setattr(CK, "save", boom)
    res, notes = _run(tmp_path)
    assert res[0] == "修订稿。" and any("写盘失败" in n for n in notes)


def test_断句版本变了不复用(monkeypatch, tmp_path):
    """辩论检查点里存着句号；断句规则一变，旧句号会指到别的句子上。"""
    from ir_agent import sentences
    calls = _Calls(); _wire(monkeypatch, calls)
    _run(tmp_path)
    monkeypatch.setattr(sentences, "SPLIT_VERSION", sentences.SPLIT_VERSION + 1)
    _run(tmp_path)
    assert calls.write == 2


# ── 2026-12-22：研报改稿单独一个角色 ──
def test_改稿用patch客户端_其余仍用默认客户端_花费都计入(monkeypatch, tmp_path):
    from ir_agent import models
    calls = _Calls(); _wire(monkeypatch, calls)
    got = {}
    monkeypatch.setattr(full, "make_client", lambda model=None, stage="", **_: SimpleNamespace(total_cost_usd=1.0, m=model, stage=stage))
    monkeypatch.setattr(full, "revise_in_loop", lambda cat, body, ch, client, judge=None, **k: (
        got.update(w=client, j=judge) or ("修订稿。", [], [], [])))
    r = SimpleNamespace(ledger=FactLedger(), period="2026FY", as_of=AS_OF)
    res = full._write_full_report("NVDA", r, "简报", models.parse(None, ["patch=haiku"]),
                                  SimpleNamespace(summary=lambda: "DCF"), out=tmp_path)
    assert (got["w"].m, got["w"].stage, got["j"].m) == ("haiku", "value-patch", "sonnet") and res[1] == 2.0


def test_patch模型不进检查点指纹(monkeypatch, tmp_path):
    from ir_agent import models
    calls = _Calls(); _wire(monkeypatch, calls)
    _run(tmp_path)
    r = SimpleNamespace(ledger=FactLedger(), period="2026FY", as_of=AS_OF)
    full._write_full_report("NVDA", r, "简报", models.parse(None, ["patch=haiku"]),
                            SimpleNamespace(summary=lambda: "DCF"), out=tmp_path)
    assert (calls.write, calls.debate, calls.revise) == (1, 1, 1)
