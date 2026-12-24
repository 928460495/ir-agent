"""方法论预研阶段（full._research_methodology）接统一审核循环（spec 5.6a）。不调模型。"""
from __future__ import annotations

import json

import pytest

from judge_stub import Judge

DSL = """模式: 水平
因子: 量 | 出货量 | 万吨 | 年报 | 出货量
因子: 价 | 单价 | 元 | 年报 | 单价
因子: 本 | 单位成本 | 元 | 年报 | 单位成本
公式: 营收 = 量 × 价
公式: 毛利率 = (价 − 本) ÷ 价
"""


class _Writer:
    def __init__(self, *outs):
        self.outs, self.prompts = list(outs), []

    def __call__(self, p):
        self.prompts.append(p)
        return self.outs[min(len(self.prompts), len(self.outs)) - 1]


class _R:
    code = "600584"


def _setup(monkeypatch):
    import ir_agent.sources.taxonomy as tax
    from ir_agent.sources.taxonomy import Entry
    monkeypatch.setattr(tax, "fetch_all", lambda: [
        Entry(code="600584", name="长电科技", path="电子-半导体-封测")])


def test_有争议时当场停下_消息带争议记录路径_落盘三份记录(tmp_path, monkeypatch):
    from ir_agent import full
    _setup(monkeypatch)
    w = _Writer(DSL, "改 S1: 模式: 水平", "改 S1: 模式: 水平")
    j = Judge({"模式": "致命"}, sentences={"模式": (1,)})
    with pytest.raises(full.MethodologyStop) as e:
        full._research_methodology("600584", _R(), tmp_path, w, judge=j)
    rec = tmp_path / "争议记录_驱动因子分解.md"
    assert str(rec) in str(e.value) and rec.exists()
    assert "[模式] 模式" in rec.read_text(encoding="utf-8")
    loop = json.loads((tmp_path / "drivers_loop.json").read_text(encoding="utf-8"))
    assert loop["escalated"] and [d["item"] for d in loop["disputes"]] == ["模式"]
    assert (tmp_path / full.DRIVERS_ROUNDS_MD).read_text(encoding="utf-8").count("## 第 ") == 3
    assert not (tmp_path / full.DRIVERS_MD).exists(), "有争议不写 drivers.md，免得重跑时被当成人已确认"
    assert (tmp_path / "drivers_disputed.md").exists(), "可读的最后一稿落盘，供人改"
    assert not (tmp_path / full.DRIVERS_FAILED_RAW).exists(), "failed_raw 只给读不出的稿子"


def test_无争议时照旧落盘_另写drivers_loop_json(tmp_path, monkeypatch):
    from ir_agent import full
    _setup(monkeypatch)
    m, note = full._research_methodology("600584", _R(), tmp_path, _Writer(DSL), judge=Judge())
    assert m is not None and (tmp_path / full.DRIVERS_MD).exists()
    assert (tmp_path / full.DRIVERS_REVIEW_JSON).exists()
    loop = json.loads((tmp_path / "drivers_loop.json").read_text(encoding="utf-8"))
    assert loop["escalated"] is False and len(loop["rounds"]) == 1
    assert not list(tmp_path.glob("争议记录_*.md"))


def test_审核者答不全_停下_各轮记录能渲染循环轮次(tmp_path, monkeypatch):
    from ir_agent import full
    _setup(monkeypatch)
    with pytest.raises(full.MethodologyStop, match="审核未完成"):
        full._research_methodology("600584", _R(), tmp_path, _Writer(DSL),
                                   judge=(lambda p: "乱写一通"))
    assert "审核者原文" in (tmp_path / full.DRIVERS_ROUNDS_MD).read_text(encoding="utf-8")
    assert (tmp_path / full.DRIVERS_FAILED_RAW).read_text(encoding="utf-8").startswith("模式")


def test_争议后按消息操作可续跑_读回不退回两标量_不调模型_视为人工确认(tmp_path, monkeypatch):
    """复核发现：消息让人以 drivers_failed_raw.md（原始提出者文本）为底稿存成 drivers.md，
    读回时找不到「分解式原始定义」标记 → 退回两标量。争议时落盘的文件必须是 to_markdown 格式，
    且不写 drivers_review.json（否则未改动的稿子指纹对得上，致命项在门② 消失）。"""
    from ir_agent import full
    _setup(monkeypatch)
    w = _Writer(DSL, "改 S1: 模式: 水平", "改 S1: 模式: 水平")
    j = Judge({"模式": "致命"}, sentences={"模式": (1,)})
    with pytest.raises(full.MethodologyStop) as e:
        full._research_methodology("600584", _R(), tmp_path, w, judge=j)
    msg = str(e.value)
    disputed = tmp_path / "drivers_disputed.md"
    assert str(disputed) in msg and disputed.exists()
    assert "争议记录_驱动因子分解.md" in msg and "drivers.md" in msg
    assert not (tmp_path / full.DRIVERS_REVIEW_JSON).exists()
    assert "drivers_failed_raw" not in msg, "可读的争议稿不再指向 raw 文件"
    # 人照做：另存为 drivers.md，重跑
    (tmp_path / full.DRIVERS_MD).write_text(disputed.read_text(encoding="utf-8"), encoding="utf-8")

    def boom(prompt):
        raise AssertionError("读回路径不得调用模型")
    with pytest.raises(full.MethodologyStop, match="没有写明理由"):      # 原样存回、没写理由：停下
        full._research_methodology("600584", _R(), tmp_path, boom, judge=boom)
    from ir_agent import rulings
    f = tmp_path / rulings.FILE
    d = json.loads(f.read_text(encoding="utf-8"))
    d["items"][0].update(decision=rulings.OVERRULE, reason="该公司按水平值分解更合适")
    f.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    m, note = full._research_methodology("600584", _R(), tmp_path, boom, judge=boom)
    assert m is not None and m.model.mode == "水平"
    assert "经人工修改" in note


class _Client:
    total_cost_usd = 0


class _RP:
    code = "600584"
    period = "2025FY"


def _stop(tmp_path, capsys, **kw):
    from datetime import date
    from ir_agent import full
    full._stop_for_methodology("600584", _RP(), date(2026, 12, 6), tmp_path, {}, [],
                               _Client(), "why-text", **kw)
    return capsys.readouterr().err


def test_停下提示_争议停下指向争议稿与争议记录(tmp_path, capsys):
    (tmp_path / "drivers_disputed.md").write_text("x", encoding="utf-8")
    err = _stop(tmp_path, capsys, disputed=True)
    assert "drivers_disputed.md" in err and "争议记录_驱动因子分解.md" in err
    assert "drivers.md" in err and "未能解析" not in err


def test_停下提示_非争议停下不受旧的争议稿影响(tmp_path, capsys):
    (tmp_path / "drivers_disputed.md").write_text("stale", encoding="utf-8")
    err = _stop(tmp_path, capsys)
    assert "why-text" in err and "drivers_failed_raw.md" in err
    assert "drivers_disputed.md" not in err and "未能解析" in err


def test_争议停下带disputed标记_审核者答不全不带(tmp_path, monkeypatch):
    from ir_agent import full
    _setup(monkeypatch)
    j = Judge({"模式": "致命"}, sentences={"模式": (1,)})
    with pytest.raises(full.MethodologyStop) as e:
        full._research_methodology("600584", _R(), tmp_path,
                                   _Writer(DSL, "改 S1: 模式: 水平", "改 S1: 模式: 水平"), judge=j)
    assert e.value.disputed is True
    (tmp_path / "b").mkdir()
    with pytest.raises(full.MethodologyStop) as e2:
        full._research_methodology("600584", _R(), tmp_path / "b", _Writer(DSL),
                                   judge=(lambda p: "乱写一通"))
    assert e2.value.disputed is False


def test_升级解决后drivers_md与各轮记录与审核json披露审核者改过什么(tmp_path, monkeypatch):
    """复审 3：升级把稿子判过了，签字人也要看到审核者亲改了什么（与判断项同一套披露）。"""
    import json

    from ir_agent import full
    from ir_agent import review_prompts as RP
    _setup(monkeypatch)

    class J(Judge):
        def __call__(self, prompt):
            if prompt.startswith(RP.SECOND_REVIEW[:10]):
                self.prompts.append(prompt)
                return "[模式] 模式：原判定 成立　修改稿 已解决　亲改后与公式一致"
            if prompt.startswith(RP.SELF_EDIT[:10]):
                self.prompts.append(prompt)
                return "[模式] 模式\n改 S1: 模式: 水平"
            return super().__call__(prompt)
    w = _Writer(DSL, "改 S1: 模式: 水平", "改 S1: 模式: 水平")
    j = J({"模式": "致命"}, sentences={"模式": (1,)})
    m, note = full._research_methodology("600584", _R(), tmp_path, w, judge=j)
    assert m is not None
    md = (tmp_path / full.DRIVERS_MD).read_text(encoding="utf-8")
    assert "审核者亲改" in md and "[模式] 模式" in md and "已解决" in md
    rounds = (tmp_path / full.DRIVERS_ROUNDS_MD).read_text(encoding="utf-8")
    assert "## 升级" in rounds and "[模式] 模式" in rounds
    rev = json.loads((tmp_path / full.DRIVERS_REVIEW_JSON).read_text(encoding="utf-8"))
    assert rev["escalated"] is True and "[模式] 模式" in rev["escalation"]
    assert all(v["level"] != "致命" for v in rev["verdicts"])


def test_升级稿读不出_退回第3稿_争议停下_不写审核通过的指纹(tmp_path, monkeypatch):
    from ir_agent import full
    from ir_agent import review_prompts as RP
    _setup(monkeypatch)

    class J(Judge):
        def __call__(self, prompt):
            if prompt.startswith(RP.SECOND_REVIEW[:10]):
                self.prompts.append(prompt)
                return "[模式] 模式：原判定 成立　修改稿 已解决　亲改后没问题"
            if prompt.startswith(RP.SELF_EDIT[:10]):
                self.prompts.append(prompt)
                return "[模式] 模式\n改 S1: 模式: 乱写"
            return super().__call__(prompt)
    w = _Writer(DSL, "改 S1: 模式: 水平", "改 S1: 模式: 水平")
    j = J({"模式": "致命"}, sentences={"模式": (1,)})
    with pytest.raises(full.MethodologyStop) as e:
        full._research_methodology("600584", _R(), tmp_path, w, judge=j)
    assert e.value.disputed
    assert (tmp_path / "争议记录_驱动因子分解.md").exists()
    assert not (tmp_path / full.DRIVERS_REVIEW_JSON).exists()
    assert not (tmp_path / full.DRIVERS_MD).exists()


def test_驱动因子分解争议记录页脚_与停下消息同一做法(tmp_path, monkeypatch):
    from ir_agent import full
    _setup(monkeypatch)
    w = _Writer(DSL, "改 S1: 模式: 水平", "改 S1: 模式: 水平")
    j = Judge({"模式": "致命"}, sentences={"模式": (1,)})
    with pytest.raises(full.MethodologyStop) as e:
        full._research_methodology("600584", _R(), tmp_path, w, judge=j)
    rec = (tmp_path / "争议记录_驱动因子分解.md").read_text(encoding="utf-8")
    howto = "（撰写者第 3 轮稿），存为 {} 后重跑 --brief（签名即为确认）"
    assert "改 drivers_disputed.md" + howto.format("drivers.md") in rec
    assert f"改 {tmp_path / 'drivers_disputed.md'}" + howto.format(tmp_path / "drivers.md") in str(e.value)
    assert "--analyse" not in rec


def test_有争议后重跑干净通过_不留旧争议记录与争议稿(tmp_path, monkeypatch):
    """终审 I1(b)：重新预研前清掉 争议记录_驱动因子分解.md、drivers_loop.json、drivers_disputed.md。"""
    from ir_agent import full
    _setup(monkeypatch)
    w = _Writer(DSL, "改 S1: 模式: 水平", "改 S1: 模式: 水平")
    with pytest.raises(full.MethodologyStop):
        full._research_methodology("600584", _R(), tmp_path, w,
                                   judge=Judge({"模式": "致命"}, sentences={"模式": (1,)}))
    rec, disputed = tmp_path / "争议记录_驱动因子分解.md", tmp_path / "drivers_disputed.md"
    assert rec.exists() and disputed.exists()
    m, _ = full._research_methodology("600584", _R(), tmp_path, _Writer(DSL), judge=Judge())
    assert m is not None and (tmp_path / full.DRIVERS_MD).exists()
    prev = tmp_path / "drivers_disputed.prev.md"
    assert not rec.exists() and not disputed.exists()
    assert prev.exists(), "争议稿改为备份而非删除（残留 M6）"


def test_重跑预研_人改过的争议稿备份为prev_再重跑覆盖prev(tmp_path, monkeypatch, capsys):
    """残留 M6：drivers_disputed.md 是让人原地编辑的文件，重跑不得删，改名为 .prev.md。"""
    from ir_agent import full
    _setup(monkeypatch)
    disputed, prev = tmp_path / "drivers_disputed.md", tmp_path / "drivers_disputed.prev.md"

    def dispute_run():
        w = _Writer(DSL, "改 S1: 模式: 水平", "改 S1: 模式: 水平")
        with pytest.raises(full.MethodologyStop):
            full._research_methodology("600584", _R(), tmp_path, w,
                                       judge=Judge({"模式": "致命"}, sentences={"模式": (1,)}))

    dispute_run()
    assert disputed.exists() and not prev.exists()
    disputed.write_text("人工改过的第一稿", encoding="utf-8")
    capsys.readouterr()
    dispute_run()  # 重跑且再次有争议
    assert prev.read_text(encoding="utf-8") == "人工改过的第一稿"
    assert disputed.exists() and disputed.read_text(encoding="utf-8") != "人工改过的第一稿"
    assert "drivers_disputed.prev.md" in capsys.readouterr().err
    disputed.write_text("人工改过的第二稿", encoding="utf-8")
    full._research_methodology("600584", _R(), tmp_path, _Writer(DSL), judge=Judge())  # 干净通过
    assert prev.read_text(encoding="utf-8") == "人工改过的第二稿"
    assert not disputed.exists()


def test_有争议后重跑审核未完成_不留旧loop_json(tmp_path, monkeypatch):
    from ir_agent import full
    _setup(monkeypatch)
    w = _Writer(DSL, "改 S1: 模式: 水平", "改 S1: 模式: 水平")
    with pytest.raises(full.MethodologyStop):
        full._research_methodology("600584", _R(), tmp_path, w,
                                   judge=Judge({"模式": "致命"}, sentences={"模式": (1,)}))
    assert (tmp_path / "drivers_loop.json").exists()
    with pytest.raises(full.MethodologyStop, match="审核未完成"):
        full._research_methodology("600584", _R(), tmp_path, _Writer(DSL),
                                   judge=(lambda p: "乱写一通"))
    assert not (tmp_path / "drivers_loop.json").exists()
    assert not (tmp_path / "争议记录_驱动因子分解.md").exists()


def test_drivers_md还没有时重跑_旧裁决作废_从头重做不停(tmp_path, monkeypatch):
    """网站按「会从头重做、不停」显示：停下后人没存 drivers.md 就再跑 --brief，旧裁决条目不能拦住。"""
    from ir_agent import full, rulings
    _setup(monkeypatch)
    with pytest.raises(full.MethodologyStop):
        full._research_methodology("600584", _R(), tmp_path, _Writer(DSL, "改 S1: 模式: 水平", "改 S1: 模式: 水平"),
                                   judge=Judge({"模式": "致命"}, sentences={"模式": (1,)}))
    assert rulings._load(tmp_path) and not (tmp_path / full.DRIVERS_MD).exists()
    w = _Writer(DSL)
    m, _ = full._research_methodology("600584", _R(), tmp_path, w, judge=Judge())
    assert m is not None and w.prompts and rulings._load(tmp_path) == [] and (tmp_path / full.DRIVERS_MD).exists()
