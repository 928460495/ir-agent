"""第一次调用里三个定性模块的落盘、停下、沿用与人工接手（spec 2026-10-17 五）。不调模型。"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

import pytest

from ir_agent import full
from ir_agent import qual_review as Q
from ir_agent.methodology_review import ReviewResult, Verdict


@dataclass
class _View:
    raw: str = ""
    read_notes: list = field(default_factory=list)
    review: object = None
    rounds: list = field(default_factory=list)


def _passed(raw="项: a"):
    v = _View(raw)
    v.review = ReviewResult(verdicts=[Verdict("五力", "现有竞争强度", "提醒", "牵强")],
                            rounds=2, fingerprint=Q.fingerprint(raw))
    v.rounds = [Q.Round(1, "第一稿"), Q.Round(2, raw)]
    return v


class _Doc:
    def __init__(self, doc_id):
        self.doc_id, self.title = doc_id, doc_id


class _Corpus:
    def __init__(self, *ids):
        self.docs = [_Doc(i) for i in ids]


def _call(tmp_path, run, *, corpus=None, facts=lambda v: []):
    calls = []

    def _run():
        calls.append(1)
        return run()
    view, status = full._qual_module(
        tmp_path, prefix="strategy", label="战略分析", corpus=corpus or _Corpus("a"),
        parse=lambda raw: _View(raw), facts=facts, run=_run)
    return view, status, calls


class TestPass:
    def test_通过_落结果_审核结论_各轮记录(self, tmp_path):
        view, st, calls = _call(tmp_path, _passed)
        assert calls == [1] and st["state"] == "审核通过" and st["rounds"] == 2
        assert (tmp_path / "strategy.md").read_text(encoding="utf-8") == "项: a"
        rev = json.loads((tmp_path / "strategy_review.json").read_text(encoding="utf-8"))
        assert rev["passed"] is True and rev["fingerprint"] == Q.fingerprint("项: a")
        assert rev["corpus"] == Q.corpus_fingerprint(_Corpus("a"))
        assert "第一稿" in (tmp_path / "strategy_rounds.md").read_text(encoding="utf-8")
        assert any("牵强" in x for x in st["flagged"])


class TestReuse:
    """用户决定 11、12：通过的沿用不调模型；人改过的标「人工修改后未经审核」。"""

    def test_指纹一致_沿用审核结论_不调模型(self, tmp_path):
        _call(tmp_path, _passed)
        view, st, calls = _call(tmp_path, _passed)
        assert calls == [] and st["state"] == "沿用审核结论"
        assert view.review is not None and view.review.flagged()

    def test_人改过_不送审_标注(self, tmp_path):
        _call(tmp_path, _passed)
        (tmp_path / "strategy.md").write_text("项: 人改过", encoding="utf-8")
        view, st, calls = _call(tmp_path, _passed)
        assert calls == [] and st["state"] == full.HUMAN_SIGNED and view.raw == "项: 人改过"

    def test_没有审核记录_也标注(self, tmp_path):
        (tmp_path / "strategy.md").write_text("项: 人写的", encoding="utf-8")
        _, st, calls = _call(tmp_path, _passed)
        assert calls == [] and st["state"] == full.HUMAN_SIGNED

    def test_语料库变了_重核依据并标出(self, tmp_path):
        _call(tmp_path, _passed, corpus=_Corpus("a"))
        _, st, _ = _call(tmp_path, _passed, corpus=_Corpus("b"),
                         facts=lambda v: ["依据核验不过：x", "依据核验不过：y", "别的事实"])
        assert "本轮语料库与审核时不同" in st["note"] and "2 处" in st["note"]


class TestStop:
    def test_三轮不过_写各轮记录与最后一稿_不写结果(self, tmp_path):
        def run():
            raise Q.ReviewStop("战略分析审核 3 轮未通过（最后一轮致命 1 条）",
                               [Q.Round(1, "稿一"), Q.Round(2, "稿二")], last="稿二")
        with pytest.raises(full.QualStop, match="战略分析审核 3 轮未通过") as e:
            _call(tmp_path, run)
        assert "strategy_rounds.md" in str(e.value) and "strategy_failed_raw.md" in str(e.value)
        assert (tmp_path / "strategy_failed_raw.md").read_text(encoding="utf-8") == "稿二"
        assert not (tmp_path / "strategy.md").exists()

    def test_模型接口失败_也停下_写明重跑即可(self, tmp_path):
        from ir_agent.clients.claude_cli import ClaudeCliError

        def run():
            raise ClaudeCliError("You've hit your session limit")
        with pytest.raises(full.QualStop, match="战略分析审核停下：模型接口问题.*重跑"):
            _call(tmp_path, run)


def test_一个模块停下_其余照常跑完(tmp_path, monkeypatch):
    """用户决定 9：三个模块照常都跑完再停。"""
    def stop(*a, **k):
        raise full.QualStop("战略分析审核 3 轮未通过（最后一轮致命 1 条）")
    monkeypatch.setattr(full, "_load_strategy", stop)
    monkeypatch.setattr(full, "_load_macro_view", lambda *a, **k: ("宏观", "宏观", ""))
    monkeypatch.setattr(full, "_load_value_chain", lambda *a, **k: ("产业链", "产业链", ""))
    monkeypatch.setattr(full, "make_client", lambda **k: object())

    class _R:
        quotes = None
    md, pr, skipped, stops = {}, {"宏观": ""}, [], []
    full._analyse_qualitative("600176", _R(), None, None, md, pr, skipped,
                              out=tmp_path, stops=stops, statuses=[])
    assert stops == ["战略分析审核 3 轮未通过（最后一轮致命 1 条）"]
    assert md["宏观定性"] == "宏观" and md["产业链"] == "产业链" and md["战略"] == ""


def test_门一清单的定性分析审核一节():
    txt = full._qual_section([
        {"label": "宏观定性", "state": "审核通过", "rounds": 1, "flagged": [], "note": ""},
        {"label": "战略分析", "state": full.HUMAN_SIGNED, "rounds": 0, "flagged": [], "note": ""},
        {"label": "产业链", "state": "沿用审核结论", "rounds": 2,
         "flagged": ["[议价] 对上游：提醒　x"], "note": "本轮语料库与审核时不同，1 处依据本轮核对不过"}])
    assert txt.startswith("\n## 定性分析审核")
    assert "宏观定性：第 1 轮审核通过" in txt and "战略分析：✎ 经人工修改，以签名确认的版本为准" in txt
    assert "**[议价] 对上游**：提醒" in txt and "    - 理由：x" in txt and "1 处依据本轮核对不过" in txt
    assert full._qual_section([]) == ""


def test_重跑通过后删掉上一轮停下留的最后一稿(tmp_path):
    (tmp_path / "strategy_failed_raw.md").write_text("上一轮的最后一稿", encoding="utf-8")
    _call(tmp_path, _passed)
    assert not (tmp_path / "strategy_failed_raw.md").exists()


def test_人工修改的定性模块签名即确认_研报不再标注():
    """用户 2026-11-20：人改过的定性模块签名即确认 —— 第二阶段不读 qual_unreviewed，研报不写未经审核。"""
    import inspect
    src = inspect.getsource(full.run_valuation)
    assert "qual_unreviewed" not in src
    from ir_agent import assume
    line, md = full._assumption_caveats(assume.AssumptionSet(code="600176", labels=["2026E"]))
    assert "未经" not in line + md



def test_沿用时语料库变了_转述文章不在也计入_不计假事实(tmp_path):
    """最终审查 Important 2：用真实的战略读数与核对。转述文章不在语料库记在读数事实里，
    也要计入；文章仍在时不能凭空报出「核对不过」。"""
    from datetime import date

    from ir_agent import strategy
    from ir_agent.ledger import FactLedger
    P = "转述：综合 东莞证券《玻纤行业深度报告》"
    raw = (f"五力: 现有竞争强度 | 高 | 对本司不利 | {P}\n"
           f"五力: 供应商议价能力 | 中 | 中性 | {P}")
    had = _Corpus("东莞证券：玻纤行业深度报告")
    (tmp_path / "strategy.md").write_text(raw, encoding="utf-8")
    (tmp_path / "strategy_review.json").write_text(Q.dump(
        ReviewResult(verdicts=[], rounds=1, fingerprint=Q.fingerprint(raw)),
        passed=True, corpus_fp=Q.corpus_fingerprint(had)), encoding="utf-8")

    def call(corpus):
        return full._qual_module(
            tmp_path, prefix="strategy", label="战略分析", corpus=corpus,
            parse=lambda r: strategy.parse(r, corpus),
            facts=lambda v: strategy.facts(v, FactLedger(), "", date(2026, 10, 17), corpus),
            run=lambda: pytest.fail("沿用不应调模型"))
    _, st = call(_Corpus("别的文章"))
    assert st["state"] == "沿用审核结论" and "2 处" in st["note"], st
    _, st = call(_Corpus("东莞证券：玻纤行业深度报告", "新增文章"))
    assert st["note"] == "", st


def test_来源清单的审核意见分条():
    """一条几百字的意见拆成理由 / 引文核对 / 建议（spec 2026-11-25-readable-layout Task 6）。"""
    line = "[五力] 供应商议价能力：提醒　" + "证据不足。" * 40 + "（⚠ 引文「x」在语料里找不到）　建议：" + "补证据。" * 20
    s = full._qual_section([
        {"label": "战略分析", "state": "审核通过", "rounds": 2, "flagged": [line], "note": "语料库变了"},
        {"label": "宏观定性", "state": full.HUMAN_SIGNED, "rounds": 0, "flagged": [], "note": ""},
        {"label": "产业链", "state": "沿用审核结论", "rounds": 1, "flagged": [], "note": ""}])
    rows = s.split("\n")
    assert "- 战略分析：第 2 轮审核通过" in rows and any(r.startswith("- 宏观定性：✎ 经人工修改") for r in rows)
    assert "- 产业链：沿用上轮审核结论（第 1 轮审核通过）" in rows and "  - ⚠ 语料库变了" in rows
    assert "  - **[五力] 供应商议价能力**：提醒" in rows
    for lab in ("理由", "引文核对", "建议"):
        assert any(r.startswith(f"    - {lab}：") for r in rows)


# ══ 子项目 A Task 9：交人工的争议带标记继续落盘（spec 5.5、U9） ════════════════

FINAL = "甲结论成立。乙结论存疑。丙结论成立。"           # 升级后的定稿（S2 是争议句）


def _disputed_view():
    """审核者亲改过：最后一轮的 `raw` 已被换成定稿；`loop.rounds` 里是撰写者每轮的真原文。"""
    from ir_agent import escalation as E
    from ir_agent import review_loop as RL
    d = E.Dispute("五力", "买方议价", (2,), history=["第1轮…"], self_edit="亲改稿", second="仍致命",
                  anchor="买方议价")
    res = ReviewResult(verdicts=[Verdict("五力", "买方议价", "致命", "论据不足", sentences=(2,))],
                       rounds=3, fingerprint=Q.fingerprint(FINAL))
    rounds = [RL.LoopRound(1, "撰写者第一稿原文。", "撰写者第一稿原文。"),
              RL.LoopRound(3, "撰写者第三轮补丁原文", FINAL)]
    loop = RL.LoopResult(view=None, draft=FINAL, review=res, rounds=list(rounds),
                         disputes=[d], escalated=True, escalation={"买方议价": "仍致命"})
    v = _View(FINAL)
    v.review, v.disputes, v.loop = res, [d], loop
    v.rounds = [rounds[0], RL.LoopRound(3, FINAL, FINAL)]        # 最后一轮 raw = 定稿
    return v


def test_定性模块交人工_继续落盘带标记_写争议记录与loop_json(tmp_path):
    view, st, calls = _call(tmp_path, _disputed_view)
    raw = (tmp_path / "strategy.md").read_text(encoding="utf-8")
    assert "【待人工裁决：争议记录_战略分析.md#买方议价】" in raw
    assert raw.count("【待人工裁决") == 1 and raw.startswith("甲结论成立。乙结论存疑。【待人工裁决")
    assert raw.endswith("丙结论成立。")
    rec = (tmp_path / "争议记录_战略分析.md").read_text(encoding="utf-8")
    assert "买方议价" in rec and "采用审核者亲改稿" in rec
    loop = json.loads((tmp_path / "strategy_loop.json").read_text(encoding="utf-8"))
    assert loop["escalated"] is True and loop["disputes"][0]["anchor"] == "买方议价"
    assert st["state"] == "待人工裁决" and st["state"] != "审核通过"
    assert st["disputes"] == ["买方议价"] and st["rounds"] == 3
    # 各轮记录按撰写者每轮的真原文渲染，不把亲改后的定稿标成「撰写者原文」
    md = (tmp_path / "strategy_rounds.md").read_text(encoding="utf-8")
    assert "撰写者第三轮补丁原文" in md and "撰写者第一稿原文" in md
    assert "### 撰写者原文\n\n```\n" + FINAL not in md
    rv = json.loads((tmp_path / "strategy_review.json").read_text(encoding="utf-8"))
    assert rv["passed"] is False


def test_有标记的稿子重跑_不调模型_仍列争议_不读作审核通过(tmp_path):
    _call(tmp_path, _disputed_view)
    view, st, calls = _call(tmp_path, _disputed_view)
    assert calls == [] and st["state"] == "待人工裁决" and st["disputes"] == ["买方议价"]


def test_门一清单列出争议条目():
    s = full._qual_section([
        {"label": "战略分析", "state": "待人工裁决", "rounds": 3, "flagged": [], "note": "",
         "disputes": ["买方议价"],
         "dispute_lines": ["[五力] 买方议价　→ 争议记录_战略分析.md#买方议价"]},
        {"label": "产业链", "state": "审核通过", "rounds": 1, "flagged": [], "note": ""}])
    rows = s.split("\n")
    assert any(r.startswith("- 战略分析：⚠ 待人工裁决 1 条") for r in rows), rows
    assert "  - [五力] 买方议价　→ 争议记录_战略分析.md#买方议价" in rows
    assert "- 战略分析：第 3 轮审核通过" not in rows and "- 产业链：第 1 轮审核通过" in rows


MARK = "【待人工裁决：争议记录_战略分析.md#买方议价】"


class _Reached(Exception):
    pass


def test_有未处理标记时_brief拒绝签名_并列出标记(tmp_path, monkeypatch):
    (tmp_path / "strategy.md").write_text(f"甲。乙。{MARK}", encoding="utf-8")
    (tmp_path / "macro_view.md").write_text("无标记", encoding="utf-8")
    monkeypatch.setattr(full, "_sign_sources",
                        lambda *a, **k: pytest.fail("有标记时不得签名"))
    with pytest.raises(SystemExit) as e:
        full.run_brief("600176", None, __import__("datetime").date(2026, 10, 17), tmp_path, "xhl")
    msg = str(e.value)
    assert "仍有待人工裁决的条目，处理后再签名：" in msg and MARK in msg


def test_人删掉全部标记后签名_放行(tmp_path, monkeypatch):
    (tmp_path / "strategy.md").write_text("甲。乙。", encoding="utf-8")
    (tmp_path / "value_chain.md").write_text("丙。", encoding="utf-8")
    assert full.GATE1_FILES == ("macro_view.md", "strategy.md", "value_chain.md")

    def reached(*a, **k):
        raise _Reached
    monkeypatch.setattr(full, "_sign_sources", reached)
    with pytest.raises(_Reached):
        full.run_brief("600176", None, __import__("datetime").date(2026, 10, 17), tmp_path, "xhl")


# ══ Task 9 修复轮 1 ══════════════════════════════════════════════════════════

def test_门一阅读版_争议稿不标经人工修改_仍列致命项_人删标记后才标(tmp_path):
    from ir_agent import readable
    _call(tmp_path, _disputed_view)
    build = readable._field_doc("strategy")
    doc = build(tmp_path / "strategy.md", tmp_path, "战略分析")
    assert "经人工修改" not in doc, doc
    assert "买方议价" in doc and "论据不足" in doc
    raw = (tmp_path / "strategy.md").read_text(encoding="utf-8")
    import re
    (tmp_path / "strategy.md").write_text(re.sub(r"【待人工裁决：[^】]*】", "", raw), encoding="utf-8")
    assert "经人工修改" in build(tmp_path / "strategy.md", tmp_path, "战略分析")


def _stale_setup(tmp_path):
    from ir_agent import escalation
    _call(tmp_path, _disputed_view)
    raw = (tmp_path / "strategy.md").read_text(encoding="utf-8")
    import re
    (tmp_path / "strategy.md").write_text(re.sub(r"【待人工裁决：[^】]*】", "", raw).replace("乙结论存疑", "乙结论已改"), encoding="utf-8")
    (tmp_path / "state.json").write_text(json.dumps(
        {"md": {"战略": "摘要\n- [五力] 买方议价　" + MARK}, "pr": {}}, ensure_ascii=False),
        encoding="utf-8")


def test_文件标记已删但state里还有_brief拒绝并提示重跑analyse(tmp_path, monkeypatch):
    import datetime
    _stale_setup(tmp_path)
    monkeypatch.setattr(full, "_sign_sources", lambda *a, **k: pytest.fail("不得签名"))
    monkeypatch.setattr(full, "make_client", lambda **k: pytest.fail("不得建 client"))
    with pytest.raises(SystemExit) as e:
        full.run_brief("600176", None, datetime.date(2026, 10, 17), tmp_path, "xhl")
    assert "已处理标记，请先重跑 --analyse（不调模型）刷新门①清单" in str(e.value)


def test_仍有标记的拒绝信息与争议记录页脚都提示重跑analyse(tmp_path, monkeypatch):
    import datetime
    _call(tmp_path, _disputed_view)
    assert "重跑 --analyse" in (tmp_path / "争议记录_战略分析.md").read_text(encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        full.run_brief("600176", None, datetime.date(2026, 10, 17), tmp_path, "xhl")
    assert "重跑 --analyse" in str(e.value)


@pytest.mark.parametrize("name,text", [
    ("strategy", "护城河: 无明显护城河"),
    ("macro_view", "政策取向：收紧"),
    ("strategy", "1. 护城河：无形资产 | 窄 | 甲\n- **五力**: 替代品威胁 | 中 | 中性 | 乙"),
])
def test_标记不破坏解析_按去标记副本读(tmp_path, name, text):
    from ir_agent import escalation as E
    mod = {"strategy": "strategy", "macro_view": "macro_view"}[name]
    M = __import__(f"ir_agent.{mod}", fromlist=["parse"])
    corpus = None
    plain = M.parse(text, corpus).summary()
    d = E.Dispute("五力", "x", (1,), anchor="x")

    def run():
        v = M.parse(text, corpus)
        v.review = ReviewResult(verdicts=[], rounds=3, fingerprint="")
        from ir_agent import review_loop as RL
        v.disputes = [d]
        v.loop = RL.LoopResult(view=None, draft=text, review=v.review, rounds=[RL.LoopRound(1, text, text)],
                               disputes=[d], escalated=True)
        v.rounds = [RL.LoopRound(1, text, text)]
        return v
    view, st = full._qual_module(tmp_path, prefix=name, label="战略分析", corpus=_Corpus("a"),
                                 parse=lambda raw: M.parse(raw, corpus), facts=lambda v: [], run=run)
    assert "【待人工裁决" in (tmp_path / f"{name}.md").read_text(encoding="utf-8")
    assert view.summary() == plain
    assert "尚未定论" in full._marked_summary(view)
    # 重跑读回路径：标记写在行尾，按去标记副本解析
    first, _, rest = text.partition("\n")
    (tmp_path / f"{name}.md").write_text(first + MARK + ("\n" + rest if rest else ""), encoding="utf-8")
    view2, st2 = full._qual_module(tmp_path, prefix=name, label="战略分析", corpus=_Corpus("a"),
                                   parse=lambda raw: M.parse(raw, corpus), facts=lambda v: [],
                                   run=lambda: pytest.fail("不调模型"))
    assert st2["state"] == "待人工裁决"
    assert view2.summary() == plain


# ══ 子项目 A Task 13：门① 定性模块升级披露（spec 5.4）════════════════════════════

_RESOLVED = {"[五力] 买方议价": {"self_edit": "改 S2: 乙结论成立。", "final": "已解决（采用亲改稿）",
                                "second": "[五力] 买方议价：原判定成立　修改稿已解决　改对了"}}


def _resolved_view():
    """升级把致命项解决了、无争议：`loop.review` 里还是第 3 轮的原始致命判定。"""
    from ir_agent import review_loop as RL
    res = ReviewResult(verdicts=[Verdict("五力", "买方议价", "致命", "论据不足", sentences=(2,))],
                       rounds=3, fingerprint=Q.fingerprint(FINAL))
    rounds = [RL.LoopRound(1, "撰写者第一稿原文。", "撰写者第一稿原文。"),
              RL.LoopRound(3, "撰写者第三轮补丁原文", FINAL)]
    loop = RL.LoopResult(view=None, draft=FINAL, review=res, rounds=list(rounds),
                         disputes=[], escalated=True, escalation=dict(_RESOLVED))
    v = _View(FINAL)
    v.review, v.disputes, v.loop = res, [], loop
    v.rounds = [rounds[0], RL.LoopRound(3, FINAL, FINAL)]
    return v


def test_定性升级解决_结算_披露进各产物(tmp_path):
    view, st, _ = _call(tmp_path, _resolved_view)
    assert st["state"] == "审核通过"
    assert view.review.fatal() == [], "不再带着第 3 轮的致命项冒充通过"
    assert any("升级后已解决" in x for x in st["flagged"])
    rev = json.loads((tmp_path / "strategy_review.json").read_text(encoding="utf-8"))
    assert rev["escalated"] is True and rev["passed"] is True
    assert all(v["level"] != "致命" for v in rev["verdicts"])
    md = (tmp_path / "strategy_rounds.md").read_text(encoding="utf-8")
    assert "审核者亲改" in md and "已解决（采用亲改稿）" in md
    sec = full._qual_section([st])
    assert "审核者亲改" in sec and "第二审核者" in sec and "[五力] 买方议价：已解决（采用亲改稿）" in sec


def test_定性升级披露_沿用与阅读版也带(tmp_path):
    from ir_agent import readable
    _call(tmp_path, _resolved_view)
    _, st2, calls = _call(tmp_path, _resolved_view)
    assert calls == [] and st2["state"] == "沿用审核结论"
    assert "审核者亲改" in full._qual_section([st2])
    doc = readable._field_doc("strategy")(tmp_path / "strategy.md", tmp_path, "战略分析")
    assert "审核者亲改" in doc and "已解决（采用亲改稿）" in doc


def test_定性老目录审核json没有escalation_不崩(tmp_path):
    _call(tmp_path, _passed)
    _, st, _c = _call(tmp_path, _passed)
    assert "审核者亲改" not in full._qual_section([st])


def test_定性模块争议记录页脚_重跑analyse刷新门一(tmp_path):
    from ir_agent import escalation
    _call(tmp_path, _disputed_view)
    rec = (tmp_path / "争议记录_战略分析.md").read_text(encoding="utf-8")
    assert rec.rstrip().endswith(escalation.HOWTO_QUAL)
    assert "重跑 --analyse（不调模型）刷新门①清单" in escalation.HOWTO_QUAL


def test_定性模块有争议后重新生成且干净通过_不留旧争议记录与loop_json(tmp_path):
    """终审 I1(a)：重新生成前清掉同名旧产物；读回路径（稿子还在）不动人裁决过的记录。"""
    _call(tmp_path, _disputed_view)
    rec, loop = tmp_path / "争议记录_战略分析.md", tmp_path / "strategy_loop.json"
    assert rec.exists() and loop.exists()
    _call(tmp_path, _disputed_view)                # 稿子还在：读回，不碰记录
    assert rec.exists() and loop.exists()
    (tmp_path / "strategy.md").unlink()           # 人删稿要求重写
    view, st, calls = _call(tmp_path, _passed)
    assert calls == [1] and st["state"] == "审核通过"
    assert not rec.exists(), "干净通过后不得留旧争议记录"
    assert not loop.exists(), "本轮没有循环记录，旧的 strategy_loop.json 不得留下"


# ── 出处编号（spec 2026-12-06 Task 4）：定性稿按编号核对出处，sections / annual_tag 接到 code_issues ──

from datetime import date as _date  # noqa: E402

from ir_agent.sources.external import Corpus as _Corpus2, Document as _Document, Tier as _Tier  # noqa: E402

_AS_OF = _date(2026, 6, 30)
_GREE_SECS = {"核心竞争力分析": "公司拥有精准高效的产能布局与领先的智能制造水平，持续巩固公司制造和成本优势。",
              "所处行业情况（管理层自述）": "家电行业进入存量竞争阶段"}
_GREE_S3 = ("护城河: 成本优势 | 窄 | 「精准高效的产能布局与领先的智能制造水平，"
            "持续巩固公司制造和成本优势」〔年报·核心竞争力分析〕")


def _gdoc(doc_id, title, text, publisher="电器杂志"):
    return _Document(doc_id=doc_id, url=f"https://x.com/{doc_id}", title=title, publisher=publisher,
                     tier=_Tier.MEDIA, published=_date(2026, 5, 4), retrieved=_AS_OF, text=text)


_GD = _gdoc("ow_0e344a608a8b", "空调行业竞争格局", "格力空调市占率保持行业第一，空调销量同比下降8.4%")
_GK = _gdoc("ow_7c55aa000000", "家电月报", "行业库存同比增长12.5%")


def _gcorpus(*docs):
    c = _Corpus2(as_of=_AS_OF)
    c.docs.extend(docs)
    return c


def _draft(*lines):
    return "\n".join(lines)


def _k(draft, needle):
    from ir_agent import sentences as S
    return next(k for k, s in enumerate(S.split(draft), 1) if needle in s.text)


def test_定性稿用年报章节编号_无出处致命():
    draft = _draft("护城河: 品牌 | 宽 | [[roe@2025FY]]", "五力: 供应商议价 | 中 | 中性 | [[roe@2025FY]]", _GREE_S3)
    kw = dict(corpus=_gcorpus(_GD), annual="\n".join(_GREE_SECS.values()), as_of=_AS_OF,
              sections=_GREE_SECS)
    issues = Q.code_issues_for(draft, ledger=None, **kw)
    assert not any("出处不存在" in v.why for v in issues), [v.why for v in issues]
    k = _k(draft, "精准高效")
    facts = Q.provenance_facts(draft, **kw)
    assert any(f.startswith(f"S{k} 引文逐字可核") for f in facts), facts


def test_定性稿用10K章节编号_美股():
    draft = _GREE_S3.replace("〔年报·", "〔10-K·")
    issues = Q.code_issues_for(draft, corpus=_gcorpus(_GD), annual="", ledger=None, as_of=_AS_OF,
                               sections=_GREE_SECS, annual_tag="10-K")
    assert not any("出处不存在" in v.why for v in issues), [v.why for v in issues]


def test_定性稿编号不存在_判致命并给最接近():
    draft = _draft("份额: 第一 | 「格力空调市占率保持行业第一」〔D:ffffff〕",
                   "成本: 优势 | 「精准高效的产能布局与领先的智能制造水平」〔年报·竞争优势〕")
    issues = Q.code_issues_for(draft, corpus=_gcorpus(_GD), annual="", ledger=None, as_of=_AS_OF,
                               sections=_GREE_SECS)
    fatal = [v for v in issues if v.subject.endswith("出处")]
    assert [v.level for v in fatal] == ["致命", "致命"]
    assert "出处不存在：〔D:ffffff〕（最接近：〔D:0e344a〕）" in fatal[0].why
    assert "出处不存在：〔年报·竞争优势〕（最接近：〔年报·核心竞争力分析〕）" in fatal[1].why


def test_数字在所引编号文档里找到():
    ok = "销量: 下滑 | 空调销量同比下降8.4% | 「空调销量同比下降8.4%」〔D:0e344a〕"
    issues = Q.code_issues_for(ok, corpus=_gcorpus(_GD, _GK), annual="", ledger=None, as_of=_AS_OF)
    assert not any("数字找不到" in v.why for v in issues), [v.why for v in issues]
    # 声明的数字只在另一篇未被引用的文档里：只对所引出处核，仍报找不到（行为不变）
    bad = "库存: 上升 | 库存同比增长⟨12.5%⟩ | 「空调销量同比下降8.4%」〔D:0e344a〕"
    issues = Q.code_issues_for(bad, corpus=_gcorpus(_GD, _GK), annual="", ledger=None, as_of=_AS_OF)
    assert any("数字找不到" in v.why and "12.5" in v.why for v in issues)


def test_转述编号的依据_读数不报没写标题():
    bases, prob, cites = Q.basis("转述〔D:0e344a〕〔D:7c55aa〕", _gcorpus(_GD, _GK))
    assert prob == "" and bases == []
    bases, prob, _ = Q.basis("「格力空调市占率保持行业第一」〔D:0e344a〕", _gcorpus(_GD))
    assert prob == "" and bases and bases[0].quote == "格力空调市占率保持行业第一"


def test_战略分析把章节与年报标签传进审核循环(monkeypatch):
    """full._load_strategy → strategy.assess → Q.run(sections=, annual_tag=) → code_issues 闭包。"""
    from types import SimpleNamespace

    from ir_agent import strategy
    from ir_agent.ledger import FactLedger
    from ir_agent.sources.annual_sections import Section, SectionSet

    seen = {}

    def fake_run(writer, judge, **kw):
        seen.update(kw)
        return strategy.StrategyView(), None, [], []
    monkeypatch.setattr(Q, "run", fake_run)
    secs = SectionSet(code="000651", pages=200, sections={"core_competency": Section(
        key="core_competency", label="核心竞争力分析", heading="h", page=11,
        text=_GREE_SECS["核心竞争力分析"])})
    strategy.assess(lambda p: "", FactLedger(), "2025FY", _AS_OF, secs, judge=None,
                    corpus=_gcorpus(_GD), annual_tag="10-K")
    assert seen["sections"] == {"核心竞争力分析": _GREE_SECS["核心竞争力分析"]}
    assert seen["annual_tag"] == "10-K"


def test_产业链与宏观把章节与年报标签传进审核循环(monkeypatch):
    from ir_agent import macro_view as MV
    from ir_agent import value_chain as VC
    from ir_agent.ledger import FactLedger
    from ir_agent.sources.annual_sections import Section, SectionSet

    seen = []

    def fake_vc(writer, judge, **kw):
        seen.append(kw)
        return VC.ChainView(), None, [], []
    monkeypatch.setattr(Q, "run", fake_vc)
    secs = SectionSet(code="000651", pages=200, sections={"core_competency": Section(
        key="core_competency", label="核心竞争力分析", heading="h", page=11, text="甲")})
    VC.analyse(lambda p: "", _gcorpus(_GD), FactLedger(), "2025FY", _AS_OF, secs, judge=None,
               annual_tag="10-K")
    assert seen[-1]["sections"] == {"核心竞争力分析": "甲"} and seen[-1]["annual_tag"] == "10-K"

    def fake_mv(writer, judge, **kw):
        seen.append(kw)
        return MV.MacroView(), None, [], []
    monkeypatch.setattr(Q, "run", fake_mv)
    MV.assess(lambda p: "", _gcorpus(_GD), FactLedger(), _AS_OF, judge=None, annual_tag="10-K")
    assert seen[-1]["annual_tag"] == "10-K"


def test_annual_tag_本仓恒为年报():
    from types import SimpleNamespace
    assert full._annual_tag(SimpleNamespace(code="000651")) == "年报"
    assert full._annual_tag(SimpleNamespace()) == "年报"


def test_门一清单定性审核一节不出现裸编号():
    from types import SimpleNamespace
    r = SimpleNamespace(code="000651", corpus=_gcorpus(_GD), sections=None)
    st = {"label": "战略分析", "state": "审核通过", "rounds": 1, "note": "", "escalation": {},
          "flagged": ["[护城河] 第1条 成本优势：提醒 —— 「格力空调市占率保持行业第一」〔D:0e344a〕"
                      "只说份额；〔年报·核心竞争力分析〕是自述"]}
    t = full._qual_section([st], r=r)
    assert "〔D:" not in t and "〔年报·" not in t
    assert "电器杂志《空调行业竞争格局》（2026-05-04）" in t and "年报·核心竞争力分析" in t


def test_旧目录旧写法_code_issues_传章节不新增致命():
    """Review Focus 4：旧写法稿（「…」——标题 / ——年报）读回再核，传了章节也不多出致命项。"""
    draft = _draft("份额: 第一 | 「格力空调市占率保持行业第一」——电器杂志《空调行业竞争格局》",
                   "成本: 优势 | 「精准高效的产能布局与领先的智能制造水平」——年报",
                   "库存: 「凭空捏造的一句话」——《不存在的刊》")
    kw = dict(corpus=_gcorpus(_GD, _GK), annual=_GREE_SECS["核心竞争力分析"], ledger=None, as_of=_AS_OF)
    old = Q.code_issues_for(draft, **kw)
    new = Q.code_issues_for(draft, sections=_GREE_SECS, **kw)
    assert [(v.subject, v.level) for v in new] == [(v.subject, v.level) for v in old]
    assert [v.subject for v in new] == ["S3 出处"]


# ── Task 4 fix round 1：争议记录渲染编号（Finding A）、后续阶段章节页码（Finding B）──

_ID_ITEM = "第1条 成本优势〔D:0e344a〕"


def _id_disputed_view():
    """争议条目、各轮记录、亲改稿都带资料编号的交人工稿。"""
    from ir_agent import escalation as E
    from ir_agent import review_loop as RL
    d = E.Dispute("护城河", _ID_ITEM, (2,),
                  history=["第1轮：S2 「精准高效」〔年报·核心竞争力分析〕 致命：出处不存在：《不存在的刊》"
                           "（最接近：〔D:0e344a〕）"],
                  self_edit="护城河: 成本优势 | 窄 | 「格力空调市占率保持行业第一」〔D:0e344a〕",
                  second="仍致命", anchor=E.anchor_of(_ID_ITEM))
    res = ReviewResult(verdicts=[Verdict("护城河", _ID_ITEM, "致命", "论据不足", sentences=(2,))],
                       rounds=3, fingerprint=Q.fingerprint(FINAL))
    rounds = [RL.LoopRound(1, "撰写者第一稿原文。", "撰写者第一稿原文。"),
              RL.LoopRound(3, "撰写者第三轮补丁原文", FINAL)]
    loop = RL.LoopResult(view=None, draft=FINAL, review=res, rounds=list(rounds),
                         disputes=[d], escalated=True, escalation={_ID_ITEM: "仍致命"})
    v = _View(FINAL)
    v.review, v.disputes, v.loop = res, [d], loop
    v.rounds = [rounds[0], RL.LoopRound(3, FINAL, FINAL)]
    return v


def test_争议记录渲染编号_读回不受影响(tmp_path):
    from types import SimpleNamespace

    from ir_agent import escalation as E
    from ir_agent import round_digest

    r = SimpleNamespace(code="000651", corpus=_gcorpus(_GD), section_pages={"核心竞争力分析": 11})
    full._qual_module(tmp_path, prefix="strategy", label="战略分析", corpus=_gcorpus(_GD),
                      parse=lambda raw: _View(raw), facts=lambda v: [], run=_id_disputed_view,
                      render=lambda t: full._render_ids(r, t))
    rec = (tmp_path / "争议记录_战略分析.md").read_text(encoding="utf-8")
    assert "〔D:" not in rec and "〔年报·" not in rec
    assert "电器杂志《空调行业竞争格局》（2026-05-04）" in rec
    assert "年报·核心竞争力分析（原文第 11 页）" in rec
    # 读回一：门② 的 _RECORD_HEAD —— 锚点与稿子里标记的锚点一致
    heads = full._RECORD_HEAD.findall(rec)
    anchor = E.anchor_of(_ID_ITEM)
    assert [(k, a) for k, _it, a in heads] == [("护城河", anchor)]
    # 读回二：稿子里的 MARKER_RE（稿子本身保留编号写法，不渲染）
    marks = E.unresolved([tmp_path / "strategy.md"])
    assert marks and full._marker_anchor(marks[0]) == anchor
    # 读回三：「请选择」勾选（材料包与 round_digest）
    (tmp_path / "争议记录_战略分析.md").write_text(rec.replace("- [ ] 采用撰写者稿", "- [x] 采用撰写者稿"),
                                                 encoding="utf-8")
    dig = round_digest.dispute_digest((tmp_path / "争议记录_战略分析.md").read_text(encoding="utf-8"))
    assert dig.rstrip().endswith("人工裁决（整份记录）：采用撰写者稿")
    # 结构化记录（程序读回的 json）保留编号原样
    loop = json.loads((tmp_path / "strategy_loop.json").read_text(encoding="utf-8"))
    assert loop["disputes"][0]["item"] == _ID_ITEM


def test_定性与分解式的争议记录都接上渲染():
    import inspect
    for f in (full._load_macro_view, full._load_strategy, full._load_value_chain):
        assert "render=" in inspect.getsource(f), f.__name__
    assert "render=" in inspect.getsource(full._research_methodology)


def _secs11():
    from ir_agent.sources.annual_sections import Section, SectionSet
    return SectionSet(code="000651", pages=200, sections={"core_competency": Section(
        key="core_competency", label="核心竞争力分析", heading="h", page=11, text="精准")})


def test_章节页码存进state_后续阶段读回(tmp_path):
    from types import SimpleNamespace

    r1 = SimpleNamespace(code="000651", period="2025FY", sections=_secs11())
    full._save_state(tmp_path, "000651", r1, _AS_OF, {}, {})
    st = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert st["section_pages"] == {"核心竞争力分析": 11}
    r2 = SimpleNamespace(code="000651", sections=None, corpus=None)       # 后续阶段：不重读年报
    full._restore_section_pages(r2, tmp_path)
    assert full._id_kw(r2)["sections_pages"] == {"核心竞争力分析": 11}
    assert full._render_ids(r2, "〔年报·核心竞争力分析〕") == "年报·核心竞争力分析（原文第 11 页）"


def test_旧目录没有页码表_照常渲染不带页码(tmp_path):
    from types import SimpleNamespace

    r = SimpleNamespace(code="000651", sections=None, corpus=None)
    full._restore_section_pages(r, tmp_path)                              # 没有 state.json
    assert full._render_ids(r, "〔年报·核心竞争力分析〕") == "年报·核心竞争力分析"
    (tmp_path / "state.json").write_text(json.dumps({"md": {}, "section_pages": "坏"}), encoding="utf-8")
    full._restore_section_pages(r, tmp_path)
    assert full._render_ids(r, "〔年报·核心竞争力分析〕") == "年报·核心竞争力分析"
    (tmp_path / "state.json").write_text("{坏", encoding="utf-8")
    full._restore_section_pages(r, tmp_path)
    assert full._render_ids(r, "〔年报·核心竞争力分析〕") == "年报·核心竞争力分析"


def test_后续阶段重出阅读版与研报材料包带页码(tmp_path):
    """run_views / run_assume（_restore_corpus sections=False）与 run_valuation 不重读年报：读回页码表。"""
    import inspect
    from types import SimpleNamespace

    from ir_agent import materials
    from ir_agent.ledger import FactLedger

    full._save_state(tmp_path, "000651", SimpleNamespace(code="000651", period="2025FY", sections=_secs11()),
                     _AS_OF, {}, {})
    (tmp_path / "strategy.md").write_text("护城河: 成本优势 | 窄 | 「精准」〔年报·核心竞争力分析〕", encoding="utf-8")
    r = SimpleNamespace(code="000651", ledger=FactLedger(), as_of=_AS_OF, corpus=None, sections=None)
    full._restore_section_pages(r, tmp_path)
    full._readable_views(r, tmp_path, {}, {}, [])
    t = (tmp_path / "strategy_阅读版.md").read_text(encoding="utf-8")
    assert "年报·核心竞争力分析（原文第 11 页）" in t
    pack, _ = materials.build_pack(tmp_path, r.ledger, _AS_OF, stage="report", **full._id_kw(r))
    assert "年报·核心竞争力分析（原文第 11 页）" in pack
    assert "_restore_section_pages(" in inspect.getsource(full._restore_corpus)
    assert "_restore_section_pages(" in inspect.getsource(full.run_valuation)
