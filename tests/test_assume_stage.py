"""判断项环节（full._propose_assumptions / _stop_for_assume_review）接统一审核循环（spec 5.6a）。不调模型。"""
from __future__ import annotations

import json
from datetime import date

from judge_stub import Judge

LABELS = ["2026E"]
ROWS = ("假设: 营收增速 | 第1年 | -2% | 3% | 8% | 无数据（估计），参照行业\n"
        "假设: 毛利率 | 第1年 | -1% | 0% | 1% | 无数据（估计），参照同业")


class _R:
    from ir_agent.ledger import FactLedger
    ledger = FactLedger()
    period = "2025FY"


class _Client:
    """撰写者与审核者共用一个客户端（`_propose_assumptions` 就是这样传的）：按提示词分流。"""

    def __init__(self, judge, rows=ROWS):
        self.judge, self.rows, self.writer_prompts = judge, rows, []

    def __call__(self, prompt):
        if "必须逐条作答的条目" in prompt:
            return self.judge(prompt)
        if "SELF_EDIT" in prompt or "亲自修改" in prompt or "第二审核者" in prompt:
            return ""
        self.writer_prompts.append(prompt)
        if "当前稿（已编句号）" in prompt:
            return "改 S1: " + self.rows.splitlines()[0]
        return self.rows


def _overrule(out, reason="测试：审核意见不成立的理由"):
    """人在 审核裁决.json 里写明理由（第二批第 7 项：原样存回必须写理由）。"""
    from ir_agent import rulings
    p = out / rulings.FILE
    d = json.loads(p.read_text(encoding="utf-8"))
    for x in d["items"]:
        x.update(decision=rulings.OVERRULE, reason=reason)
    p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")


def _setup(monkeypatch):
    from ir_agent import dcf
    monkeypatch.setattr(
        dcf, "calibrate_only",
        lambda code, as_of, ledger: {"judg": {"g_stats": (), "gm_stats": ()},
                                     "periods": {"proj": LABELS}})


def _propose(tmp_path, client):
    from ir_agent import full
    arts: dict = {}
    msg = full._propose_assumptions("600584", _R(), "body", {}, date(2026, 9, 7),
                                    tmp_path, client, arts)
    return msg, arts


def test_争议当场停_消息带争议记录与可续跑的底稿_落盘记录与loop(tmp_path, monkeypatch):
    from ir_agent import full
    _setup(monkeypatch)
    judge = Judge({("后果", "营收路径"): "致命"}, sentences={("后果", "营收路径"): (1,)})
    msg, arts = _propose(tmp_path, _Client(judge))
    rec = tmp_path / "争议记录_DCF判断项.md"
    assert rec.exists() and "[后果] 营收路径" in rec.read_text(encoding="utf-8")
    assert str(rec) in msg and "争议" in msg
    assert str(tmp_path / full.ASSUMPTIONS_FAILED_JSON) in msg
    assert str(tmp_path / full.ASSUMPTIONS_JSON) in msg and "--value" in msg
    loop = json.loads((tmp_path / "assumptions_loop.json").read_text(encoding="utf-8"))
    assert loop["escalated"] and [d["item"] for d in loop["disputes"]] == ["营收路径"]
    assert (tmp_path / full.ASSUMPTIONS_ROUNDS_MD).read_text(encoding="utf-8").count("## 第 ") == 3
    assert (tmp_path / full.ASSUMPTIONS_FAILED_JSON).exists()
    # 没通过审核的稿子不能冒充门③ 批准的对象，也不留审核通过的指纹
    assert not (tmp_path / full.ASSUMPTIONS_JSON).exists()
    assert not (tmp_path / full.ASSUMPTIONS_REVIEW_JSON).exists()
    assert full.ASSUMPTIONS_ART not in arts


def test_争议后按消息操作可续跑_底稿存成assumptions_json读回得到判断项(tmp_path, monkeypatch):
    """人工续跑路径（`research.next_actions` 与停下消息同一套）：以 assumptions_failed.json 为底稿
    改好存为 assumptions.json，再跑 --value 签名即为确认。这里走到读回那一步。"""
    import shutil

    from ir_agent import assume, full
    _setup(monkeypatch)
    judge = Judge({("后果", "营收路径"): "致命"}, sentences={("后果", "营收路径"): (1,)})
    client = _Client(judge)
    msg, _ = _propose(tmp_path, client)
    n_calls = len(client.writer_prompts)
    shutil.copy(tmp_path / full.ASSUMPTIONS_FAILED_JSON, tmp_path / full.ASSUMPTIONS_JSON)
    _overrule(tmp_path)
    a, edits = assume.from_json(json.loads(
        (tmp_path / full.ASSUMPTIONS_JSON).read_text(encoding="utf-8")), code="600584")
    assert len(a.rows) == 2 and a.labels == LABELS and edits == []
    assert len(client.writer_prompts) == n_calls, "读回不调模型"


def test_停下消息由本次的disputed标记决定_不看磁盘上有没有旧争议记录(tmp_path):
    from ir_agent import assume_review as AR
    from ir_agent import full
    (tmp_path / "争议记录_DCF判断项.md").write_text("旧的", encoding="utf-8")
    e = AR.ReviewStop("判断项审核未完成：审核者补答 2 次仍不全（x）",
                      [AR.Round(1, "原文")], last=None)
    msg = full._stop_for_assume_review(tmp_path, {}, e, code="600584")
    assert "争议记录" not in msg and "审核未完成" in msg
    assert (tmp_path / full.FAILED_RAW).read_text(encoding="utf-8") == "原文"


def test_审核者答不全_停下_LoopRound的各轮记录与最后一稿能落盘(tmp_path, monkeypatch):
    from ir_agent import full
    _setup(monkeypatch)
    judge = lambda p: "乱写一通"  # 一条都认不出才停（2026-12-13 D4）
    msg, _ = _propose(tmp_path, _Client(judge))
    assert "审核未完成" in msg and "争议记录" not in msg
    assert "审核者原文" in (tmp_path / full.ASSUMPTIONS_ROUNDS_MD).read_text(encoding="utf-8")
    assert (tmp_path / full.FAILED_RAW).read_text(encoding="utf-8").startswith("假设: 营收增速")
    assert (tmp_path / full.ASSUMPTIONS_FAILED_JSON).exists()
    assert not list(tmp_path.glob("争议记录_*.md"))


def test_通过时照旧落盘_另写assumptions_loop_json(tmp_path, monkeypatch):
    from ir_agent import full
    _setup(monkeypatch)
    _propose(tmp_path, _Client(Judge()))
    assert (tmp_path / full.ASSUMPTIONS_JSON).exists()
    assert (tmp_path / full.ASSUMPTIONS_REVIEW_JSON).exists()
    loop = json.loads((tmp_path / "assumptions_loop.json").read_text(encoding="utf-8"))
    assert loop["escalated"] is False and len(loop["rounds"]) == 1
    assert not list(tmp_path.glob("争议记录_*.md"))


# ── 复审：升级解决后的披露；争议稿续跑到第二阶段 ─────────────────────────────

YEARS5 = [f"{y}E" for y in range(2026, 2031)]


def _full_rows() -> str:
    """因子分解之外，A 股第④步还要费用率三项 × 5 年 + 稳态五项（`_require_opex`）。"""
    rows = []
    for y in range(1, 6):
        rows += [f"假设: 营收增速 | 第{y}年 | -2% | 3% | 8% | 无数据（估计），参照行业",
                 f"假设: 毛利率 | 第{y}年 | 14% | 15% | 16% | 无数据（估计），参照同业"]
        rows += [f"假设: {it} | 第{y}年 | 9% | 8% | 7% | 无数据（估计），参照同业"
                 for it in ("销售费用率", "管理费用率", "研发费用率")]
    rows += ["假设: 稳态毛利率 | 稳态 | 14% | 15% | 16% | 无数据（估计），参照同业"]
    rows += [f"假设: 稳态{it} | 稳态 | 9% | 8% | 7% | 无数据（估计），参照同业"
             for it in ("销售费用率", "管理费用率", "研发费用率")]
    rows += ["假设: 终值ROIC溢价 | 稳态 | 1% | 3% | 5% | 无数据（估计），参照同业"]
    return "\n".join(rows)


class _EscClient:
    """撰写者 + 审核者共用一个客户端；升级时审核者亲改、第二审核者都真的解决。"""

    def __init__(self, rows: str, judge):
        self.rows, self.judge, self.writer_prompts = rows, judge, []

    def __call__(self, prompt):
        if prompt.startswith("你是第二审核者"):
            return "[后果] 营收路径：原判定 成立　修改稿 已解决　亲改后补足了依据"
        if prompt.startswith("下列你判为致命的条目"):
            return "[后果] 营收路径\n改 S1: " + self.rows.splitlines()[0].replace("参照行业", "参照行业（审核者亲改）")
        if "必须逐条作答的条目" in prompt:
            return self.judge(prompt)
        self.writer_prompts.append(prompt)
        if "当前稿（已编句号）" in prompt:
            return "改 S1: " + self.rows.splitlines()[0]
        return self.rows


def _setup5(monkeypatch):
    from ir_agent import dcf
    monkeypatch.setattr(
        dcf, "calibrate_only",
        lambda code, as_of, ledger: {"judg": {"g_stats": (), "gm_stats": ()},
                                     "periods": {"proj": YEARS5}})


def test_升级解决后门三清单与审核记录披露审核者改过什么(tmp_path, monkeypatch):
    from ir_agent import full
    _setup5(monkeypatch)
    judge = Judge({("后果", "营收路径"): "致命"}, sentences={("后果", "营收路径"): (1,)})
    msg, arts = _propose(tmp_path, _EscClient(_full_rows(), judge))
    assert full.ASSUMPTIONS_ART in arts, msg
    md = (tmp_path / full.ASSUMPTIONS_MD).read_text(encoding="utf-8")
    assert "审核者亲改" in md and "[后果] 营收路径" in md and "已解决" in md
    rounds = (tmp_path / full.ASSUMPTIONS_ROUNDS_MD).read_text(encoding="utf-8")
    assert "## 升级" in rounds and "[后果] 营收路径" in rounds
    rev = json.loads((tmp_path / full.ASSUMPTIONS_REVIEW_JSON).read_text(encoding="utf-8"))
    assert rev["escalated"] is True and "[后果] 营收路径" in rev["escalation"]
    assert all(v["level"] != "致命" for v in rev["verdicts"])
    assert (tmp_path / full.ASSUMPTIONS_JSON).exists()


def test_争议稿按消息存成assumptions_json_走第二阶段_不送审不调模型(tmp_path, monkeypatch):
    """复审：续跑路径真的跑到 `run_valuation`——人存的 assumptions.json 没有审核记录，
    第二阶段读回、只查算不算得下去，签名即确认：不再送审、不调模型。"""
    import shutil

    from ir_agent import assume_review, dcf, full
    _setup5(monkeypatch)
    judge = Judge({("后果", "营收路径"): "致命"}, sentences={("后果", "营收路径"): (1,)})
    msg, _ = _propose(tmp_path, _Client(judge, _full_rows()))
    assert (tmp_path / "争议记录_DCF判断项.md").exists(), msg
    shutil.copy(tmp_path / full.ASSUMPTIONS_FAILED_JSON, tmp_path / full.ASSUMPTIONS_JSON)
    _overrule(tmp_path)
    assert not (tmp_path / full.ASSUMPTIONS_REVIEW_JSON).exists()
    (tmp_path / full.BRIEF).write_text("## 一、结论\n正文。", encoding="utf-8")

    def boom(*a, **k):
        raise AssertionError("第二阶段不该调模型 / 送审")
    monkeypatch.setattr(full, "make_client", boom)
    monkeypatch.setattr(assume_review, "fill_and_review", boom)
    monkeypatch.setattr(assume_review, "review", boom)
    monkeypatch.setattr(full, "_analyse_facts", lambda *a, **k: ({}, {}, []))
    monkeypatch.setattr(full, "_restore_openweb", lambda *a, **k: [])
    monkeypatch.setattr(full, "_restore_announce", lambda *a, **k: [])
    monkeypatch.setattr(full, "_refresh_external_md", lambda *a, **k: None)
    monkeypatch.setattr(full, "_safe_dashboard", lambda *a, **k: None)
    monkeypatch.setattr(full, "_readable_views", lambda *a, **k: {})
    monkeypatch.setattr(full, "_media_tier_note", lambda *a, **k: [])

    def no_dcf(*a, **k):
        raise dcf.DcfUnavailable("测试里不建模")
    monkeypatch.setattr(dcf, "run", no_dcf)

    class R(_R):
        corpus = None
        store = None
        as_of = date(2026, 9, 7)
    o = full.run_valuation("600584", R(), date(2026, 9, 7), tmp_path, "甲")
    assert o.phase == "value"
    assert any("估值（测试里不建模）" in x for x in o.skipped), o.skipped
    assert not any("未经审核" in x or "送审" in x for x in o.skipped)


def test_升级稿读不出_门三停下写争议记录_不写审核通过(tmp_path, monkeypatch):
    from ir_agent import assume, full
    _setup5(monkeypatch)
    real = assume.parse

    def parse(text, *a, **k):
        if "不可读" in text:
            raise assume.AssumeFailed("稿子读不出")
        return real(text, *a, **k)
    monkeypatch.setattr(assume, "parse", parse)

    class C(_EscClient):
        def __call__(self, prompt):
            if prompt.startswith("下列你判为致命的条目"):
                return "[后果] 营收路径\n改 S1: " + self.rows.splitlines()[0] + " 不可读"
            return super().__call__(prompt)
    judge = Judge({("后果", "营收路径"): "致命"}, sentences={("后果", "营收路径"): (1,)})
    msg, arts = _propose(tmp_path, C(_full_rows(), judge))
    assert (tmp_path / "争议记录_DCF判断项.md").exists() and "争议记录_DCF判断项.md" in msg
    assert not (tmp_path / full.ASSUMPTIONS_REVIEW_JSON).exists()
    assert not (tmp_path / full.ASSUMPTIONS_JSON).exists()
    assert full.ASSUMPTIONS_ART not in arts


def test_DCF判断项争议记录页脚_与停下消息同一做法(tmp_path, monkeypatch):
    from ir_agent import full
    _setup(monkeypatch)
    judge = Judge({("后果", "营收路径"): "致命"}, sentences={("后果", "营收路径"): (1,)})
    msg, _ = _propose(tmp_path, _Client(judge))
    rec = (tmp_path / "争议记录_DCF判断项.md").read_text(encoding="utf-8")
    howto = "（撰写者第 3 轮稿）为底稿改好，存为 {} 后跑 --value --approved-by（签名即为确认，不再送审）"
    assert "以 assumptions_failed.json" + howto.format("assumptions.json") in rec
    assert (f"以 {tmp_path / full.ASSUMPTIONS_FAILED_JSON}"
            + howto.format(tmp_path / full.ASSUMPTIONS_JSON)) in msg
    assert "--analyse" not in rec


def test_研报撰写失败_旧的研报正文争议记录不进产物清单(tmp_path, monkeypatch):
    """终审 I1(e)：run_valuation 只在研报成稿（`full` 非空）时列「争议记录（研报正文）」。"""
    import shutil
    from types import SimpleNamespace

    from ir_agent import assume_review, dcf, full
    _setup5(monkeypatch)
    judge = Judge({("后果", "营收路径"): "致命"}, sentences={("后果", "营收路径"): (1,)})
    _propose(tmp_path, _Client(judge, _full_rows()))
    shutil.copy(tmp_path / full.ASSUMPTIONS_FAILED_JSON, tmp_path / full.ASSUMPTIONS_JSON)
    _overrule(tmp_path)
    (tmp_path / full.BRIEF).write_text("## 一、结论\n正文。", encoding="utf-8")
    (tmp_path / "争议记录_研报正文.md").write_text("旧的", encoding="utf-8")

    def boom(*a, **k):
        raise AssertionError("不该调模型 / 送审")
    monkeypatch.setattr(full, "make_client", boom)
    monkeypatch.setattr(assume_review, "fill_and_review", boom)
    monkeypatch.setattr(assume_review, "review", boom)
    monkeypatch.setattr(full, "_analyse_facts", lambda *a, **k: ({}, {}, []))
    monkeypatch.setattr(full, "_restore_openweb", lambda *a, **k: [])
    monkeypatch.setattr(full, "_restore_announce", lambda *a, **k: [])
    monkeypatch.setattr(full, "_refresh_external_md", lambda *a, **k: None)
    monkeypatch.setattr(full, "_safe_dashboard", lambda *a, **k: None)
    monkeypatch.setattr(full, "_readable_views", lambda *a, **k: {})
    monkeypatch.setattr(full, "_media_tier_note", lambda *a, **k: [])
    res = SimpleNamespace(workbook=str(tmp_path / "model.xlsx"), summary=lambda: "DCF",
                          verified=True, crosscheck=[], warnings=[], anchor_note="",
                          anchor_doubt="", anchor_rule="", upside=None, value_per_share=1.0,
                          price=1.0, wacc=0.08, terminal_share=0.5)
    monkeypatch.setattr(dcf, "run", lambda *a, **k: res)
    monkeypatch.setattr(dcf, "to_facts", lambda *a, **k: [])
    monkeypatch.setattr(full, "_relative_valuation", lambda *a, **k: (None, []))
    monkeypatch.setattr(full, "_history_valuation", lambda *a, **k: (None, []))
    # 撰写失败：返回 full=None（真实的 _write_full_report 会先清掉旧记录，这里钉住清单本身的守卫）
    monkeypatch.setattr(full, "_write_full_report",
                        lambda *a, **k: (None, 0.0, "完整研报（撰写失败）", "", ""))

    class R(_R):
        corpus = None
        store = None
        as_of = date(2026, 9, 7)
    o = full.run_valuation("600584", R(), date(2026, 9, 7), tmp_path, "甲")
    assert "争议记录（研报正文）" not in o.artifacts
    assert any("撰写失败" in x for x in o.skipped)


def test_有争议后重跑_干净通过或接口出错_不留旧争议记录与loop_json(tmp_path, monkeypatch):
    """终审 I1(d)：判断项重新生成前清掉 争议记录_DCF判断项.md 与 assumptions_loop.json。"""
    from ir_agent import full
    from ir_agent.clients.claude_cli import ClaudeCliTimeout
    _setup(monkeypatch)
    judge = Judge({("后果", "营收路径"): "致命"}, sentences={("后果", "营收路径"): (1,)})
    _propose(tmp_path, _Client(judge))
    rec, loop = tmp_path / "争议记录_DCF判断项.md", tmp_path / "assumptions_loop.json"
    assert rec.exists() and loop.exists()

    def down(prompt):
        raise ClaudeCliTimeout("超时")
    msg, _ = _propose(tmp_path, down)
    assert "ClaudeCliTimeout" in msg
    assert not rec.exists() and not loop.exists()
    _propose(tmp_path, _Client(judge))
    assert rec.exists()
    msg, arts = _propose(tmp_path, _Client(Judge()))
    assert full.ASSUMPTIONS_ART in arts, msg
    assert not rec.exists(), "干净通过后不得留旧争议记录"


def _value_with_debate(tmp_path, monkeypatch, *, debate_md: str, dnote: str, extra=None, seen=None, hist=None) -> str:
    """跑 run_valuation 到写 report.md 为止：撰写与辩论由 `_write_full_report` 桩给出。返回 report.md。"""
    import shutil
    from types import SimpleNamespace

    from ir_agent import assume_review, dcf, full
    _setup5(monkeypatch)
    judge = Judge({("后果", "营收路径"): "致命"}, sentences={("后果", "营收路径"): (1,)})
    _propose(tmp_path, _Client(judge, _full_rows()))
    shutil.copy(tmp_path / full.ASSUMPTIONS_FAILED_JSON, tmp_path / full.ASSUMPTIONS_JSON)
    _overrule(tmp_path)
    (tmp_path / full.BRIEF).write_text("## 一、结论\n正文。", encoding="utf-8")

    def boom(*a, **k):
        raise AssertionError("不该调模型 / 送审")
    for mod, name in ((full, "make_client"), (assume_review, "fill_and_review"), (assume_review, "review")):
        monkeypatch.setattr(mod, name, boom)
    for name, val in (("_analyse_facts", ({}, {}, [])), ("_restore_openweb", []), ("_restore_announce", []),
                      ("_refresh_external_md", None), ("_safe_dashboard", None), ("_readable_views", {}),
                      ("_media_tier_note", []), ("_audit_note", "")):
        monkeypatch.setattr(full, name, lambda *a, _v=val, **k: _v)
    res = SimpleNamespace(workbook=str(tmp_path / "model.xlsx"), summary=lambda: "DCF",
                          verified=True, crosscheck=[], warnings=[], anchor_note="",
                          anchor_doubt="", anchor_rule="", upside=None, value_per_share=1.0,
                          price=1.0, wacc=0.08, terminal_share=0.5)
    monkeypatch.setattr(dcf, "run", lambda *a, **k: res)
    monkeypatch.setattr(dcf, "to_facts", lambda *a, **k: [])
    monkeypatch.setattr(full, "_relative_valuation", lambda *a, **k: (None, []))
    monkeypatch.setattr(full, "_history_valuation", lambda *a, **k: (hist, ["自身历史估值提醒：x"] if hist else []))
    monkeypatch.setattr(full, "audit", lambda body, *a, **k: SimpleNamespace(with_sources=lambda: body))
    monkeypatch.setattr(full, "_write_full_report",
                        lambda *a, **k: (seen.update(k) if seen is not None else None) or (
                            "## 投资要点\n撰写好的正文。\n", 0.0, "", debate_md, dnote))
    for k, v in (extra or {}).items():
        setattr(res, k, v)

    class R(_R):
        corpus = None
        store = None
        as_of = date(2026, 9, 7)
    o = full.run_valuation("600584", R(), date(2026, 9, 7), tmp_path, "甲")
    if seen is not None:
        seen["skipped"] = o.skipped
    return (tmp_path / full.REPORT).read_text(encoding="utf-8")


def test_成稿辩论未完成_研报开头带警示(tmp_path, monkeypatch):
    """2026-12-09 格力阶段四：辩论因额度用完没跑，「未经证伪」只进终端清单，研报 / 阅读版 / 看板都看不到。"""
    note = ("多空辩论未完成（claude 返回错误：You've hit your 5-hour limit）—— "
            "正文**未经证伪环节**，其结论未被交叉质疑过，阅读时请留意")
    md = _value_with_debate(tmp_path, monkeypatch, debate_md="", dnote=note)
    head = md.split("## 投资要点")[0]
    assert head.lstrip().startswith("> ⚠") and "未经证伪环节" in head and "5-hour limit" in head
    assert "撰写好的正文" in md


def test_成稿辩论完成_研报开头不加警示(tmp_path, monkeypatch):
    md = _value_with_debate(tmp_path, monkeypatch, debate_md="# 成稿辩论\n8 项挑战", dnote="辩论回写：…")
    assert md.lstrip().startswith("## 投资要点")


def test_停下时底稿原文与提示语写明是哪一稿_1213(tmp_path):
    from ir_agent import assume_review as AR
    from ir_agent import full
    e = AR.ReviewStop("判断项经三轮审核与升级仍有 1 项争议未解决，交人工裁决",
                      [AR.Round(1, "第 3 轮原文")], last=None, disputed=True,
                      last_draft="合成稿原文", draft_kind=AR.DRAFT_MERGED)
    msg = full._stop_for_assume_review(tmp_path, {}, e, code="600584")
    assert (tmp_path / full.FAILED_RAW).read_text(encoding="utf-8") == "合成稿原文"
    assert f"（{AR.DRAFT_MERGED}）为底稿改好" in msg


def test_自身历史分位进了撰写材料与清单(tmp_path, monkeypatch):
    from types import SimpleNamespace
    seen = {}
    _value_with_debate(tmp_path, monkeypatch, debate_md="", dnote="", seen=seen,
                       hist=SimpleNamespace(prompt=lambda: "SENTINEL_HIST"))
    assert "SENTINEL_HIST" in seen["relval_summary"] and "自身历史估值提醒：x" in seen["skipped"]


def test_判断项停下后重跑_旧裁决作废_从头重做不停(tmp_path, monkeypatch):
    from ir_agent import full, rulings
    _setup5(monkeypatch)
    _propose(tmp_path, _Client(Judge({("后果", "营收路径"): "致命"}, sentences={("后果", "营收路径"): (1,)}), _full_rows()))
    assert rulings._load(tmp_path)
    msg, arts = _propose(tmp_path, _Client(Judge(), _full_rows()))
    assert full.ASSUMPTIONS_ART in arts, msg
    assert rulings._load(tmp_path) == [] and full._assume_gate(tmp_path) == ""


def test_第四步读得回网站用普通JSON写的两处改动(tmp_path, monkeypatch):
    """网站只改 gap_reasons、days_adjust 两个键：第四步交给建模的就是改后的。"""
    import json

    from ir_agent import compare, full
    got = {}
    real = full._assume_gate

    def edit(out):                                             # 签字前那一刻，按网站的写法改文件
        f = out / full.ASSUMPTIONS_JSON
        d = json.loads(f.read_text(encoding="utf-8"))
        d["gap_reasons"], d["days_adjust"] = {"D1": "基数影响"}, True
        f.write_text(json.dumps(d), encoding="utf-8")
        return real(out)
    monkeypatch.setattr(full, "_assume_gate", edit)
    monkeypatch.setattr(compare, "auto", lambda *a: {"a": "上一版", "b": "本版", "verdict": "v"})
    monkeypatch.setattr(compare, "for_report", lambda r: ("上一版结论不同这句", "\n\n## 与上一版比较\n表"))
    seen: dict = {}
    keep = full._assumption_caveats
    monkeypatch.setattr(full, "_assumption_caveats", lambda a, *x, **k: got.update(a=a) or keep(a, *x, **k))
    md = _value_with_debate(tmp_path, monkeypatch, debate_md="", dnote="", seen=seen)
    assert got["a"].gap_reasons == {"D1": "基数影响"}
    assert getattr(got["a"], "days_adjust", True) is True      # A 股没有这个开关
    assert "上一版结论不同这句" in seen["caveat"] and "## 与上一版比较" in md
