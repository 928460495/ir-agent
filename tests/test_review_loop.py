"""统一审核循环（spec 5.3、5.6a）。"""
import json

import pytest

from ir_agent import assume_review as AR
from ir_agent import numcheck, review_loop as RL
from ir_agent import sentences as S
from ir_agent.methodology_review import Verdict
from tests.judge_stub import Judge

SOURCE = "出货 77 万台"


@pytest.fixture(autouse=True)
def _no_escalation(monkeypatch):
    """escalation.py 属 Task 7；未升级的测试不应走到这里。"""
    monkeypatch.setattr(RL, "_escalate",
                        lambda judge, judge2, st, rounds, draft, fatal: (draft, []))


class Writer:
    def __init__(self, outs):
        self.outs = list(outs)
        self.prompts = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        return self.outs[min(len(self.prompts), len(self.outs)) - 1]


def _read(raw):
    if "坏" in raw:
        raise RL.Unreadable("稿子里有「坏」字")
    return raw


def _code(draft, view):
    out = []
    for k, s in enumerate(S.split(draft), 1):
        for i in numcheck.check(s.text, [SOURCE], sentence_id=k):
            out.append(Verdict("代码", "数字核对", "致命", i.detail + "。",
                               sentences=(k,), origin="code"))
    return out


def stage():
    return RL.Stage(name="测试", prompt="请写稿。", read=_read, facts=lambda v: [],
                    checklist=lambda v: [("论点", "甲")], code_issues=_code,
                    rules="审核规则。", kinds=("论点",), materials="资料：出货 77 万台")


def run_stage(w, j, rounds=3, **kw):
    return RL.run(w, j, stage(), max_rounds=rounds, **kw)


def test_第一轮无致命即通过():
    res = run_stage(Writer(["甲。出货 ⟨77 万台⟩。"]), Judge({}))
    assert len(res.rounds) == 1
    assert res.disputes == [] and res.escalated is False
    assert res.draft == "甲。出货 ⟨77 万台⟩。"
    assert res.review.fatal() == []


def test_数字找不到成为代码致命_带句号():
    res = run_stage(Writer(["出货 ⟨78 万台⟩。", "改 S1: 出货 ⟨77 万台⟩。"]), Judge({}))
    r1 = res.rounds[0]
    assert r1.code[0].sentences == (1,)
    assert r1.code[0].origin == "code" and r1.code[0].level == "致命"
    assert len(res.rounds) == 2 and res.draft == "出货 ⟨77 万台⟩。"


def test_第二轮只应用补丁_未点名句不变():
    res = run_stage(Writer(["甲。出货 ⟨78 万台⟩。", "改 S2: 出货 ⟨77 万台⟩。"]), Judge({}))
    assert res.draft == "甲。出货 ⟨77 万台⟩。"
    assert res.rounds[1].patches[0].op == "改"
    assert res.rounds[1].rejected == []


def test_改未点名句子_补丁不生效_只记越界提醒():
    w = Writer(["甲。出货 ⟨78 万台⟩。", "改 S1: 乙。\n改 S2: 出货 ⟨77 万台⟩。"])
    res = run_stage(w, Judge({}), rounds=2)
    r2 = res.rounds[1]
    assert r2.draft == "甲。出货 ⟨77 万台⟩。"
    assert any("S1 未被点名" in x for x in r2.rejected)
    oos = [v for v in r2.code if v.subject == "补丁未生效"]       # 2026-12-13 D3：被拒补丁一律记提醒
    assert len(oos) == 1 and oos[0].level == "提醒" and oos[0].origin == "code"
    assert list(oos[0].sentences) == [] and not oos[0].new
    assert "S1 未被点名" in oos[0].why and "原句保留" in oos[0].why
    assert not any(v.subject == "补丁格式" for v in r2.code)
    assert not res.review.fatal()


def test_第二轮输出全稿而非补丁_不应用_记补丁未生效提醒():
    w = Writer(["甲。出货 ⟨78 万台⟩。", "甲。出货 ⟨77 万台⟩。"])
    res = run_stage(w, Judge({}), rounds=2)
    r2 = res.rounds[1]
    assert r2.draft == "甲。出货 ⟨78 万台⟩。"
    assert any(v.subject == "补丁未生效" and v.level == "提醒" and v.origin == "code" for v in r2.code)
    assert not any(v.level == "致命" and v.origin == "code" and v.subject == RL.FORMAT for v in r2.code)


def test_读不出来_不调审核者_下一轮允许全稿():
    w = Writer(["坏稿", "好稿。"])
    j = Judge({})
    res = run_stage(w, j)
    r1 = res.rounds[0]
    assert r1.review is None and r1.code[0].why.startswith("无法读数：")
    assert r1.code[0].level == "致命"
    assert len(j.prompts) == 1          # 只有第 2 轮调了审核者
    assert "本轮请输出**全稿**" in w.prompts[1]
    assert res.draft == "好稿。" and len(res.rounds) == 2


def test_审核者第二轮看到改前改后与上一轮结论():
    j = Judge({"论点": "致命"}, {}, sentences={"论点": (2,)})
    w = Writer(["甲。出货 ⟨78 万台⟩。", "改 S2: 出货 ⟨77 万台⟩。"])
    res = run_stage(w, j)
    assert len(res.rounds) == 2
    assert "这是第 2 轮" not in j.prompts[0]
    p2 = j.prompts[1]
    assert "这是第 2 轮" in p2
    assert "[论点] 甲：致命" in p2
    assert "改前：出货 ⟨78 万台⟩。" in p2 and "改后：出货 ⟨77 万台⟩。" in p2
    assert "[S2] 出货 ⟨77 万台⟩。" in p2
    assert "[S1] 甲。" in w.prompts[1]          # 撰写者看到编号稿
    assert "建议：改论点甲" in w.prompts[1]      # 反馈带审核者建议


def test_审核者答不全_抛ReviewStop():
    j = Judge({}, skip={("论点", "甲")})
    with pytest.raises(AR.ReviewStop) as ei:
        run_stage(Writer(["甲。"]), j)
    assert len(j.prompts) == RL.JUDGE_TRIES
    assert ei.value.last == "甲。"
    assert ei.value.rounds[0].incomplete


def test_三轮仍致命_进入升级(monkeypatch):
    calls = []

    def fake(judge, judge2, st, rounds, draft, fatal):
        calls.append((judge, judge2, st, rounds, draft, fatal))
        return "最终稿。", ["争议"]

    monkeypatch.setattr(RL, "_escalate", fake)
    j = Judge({"论点": "致命"}, sentences={"论点": (1,)})
    w = Writer(["甲。", "改 S1: 乙。", "改 S1: 丙。"])
    res = run_stage(w, j)
    assert len(calls) == 1
    assert calls[0][4] == "丙。"
    assert len(calls[0][3]) == 3 and calls[0][5]
    assert res.escalated is True and res.draft == "最终稿。" and res.disputes == ["争议"]
    assert res.escalation == {}


def test_dump_不含建议_含句号与轮末剩余():
    j = Judge({"论点": "致命"}, {}, sentences={"论点": (2,)})
    w = Writer(["甲。出货 ⟨78 万台⟩。", "改 S2: 出货 ⟨77 万台⟩。"])
    res = run_stage(w, j)
    out = RL.dump(res)
    assert "改论点甲" not in out and "建议" not in out
    d = json.loads(out)
    r1, r2 = d["rounds"]
    assert r1["fatal"] and 2 in r1["fatal"][0]["sentences"]
    assert r1["remaining_fatal"] and r2["remaining_fatal"] == []
    assert r2["patches"] == [{"op": "改", "target": 2}]
    assert "出货 ⟨77 万台⟩" not in json.dumps(r2["patches"], ensure_ascii=False)
    assert d["escalated"] is False and d["escalation"] == {}


# ---- fix round 1 ----
from ir_agent import review_prompts as RP  # noqa: E402


def test_补充致命被计入_点名第三句():
    j = Judge({}, extra=["补充：致命　S3 数字编造　句：S3　建议：删掉"])
    w = Writer(["甲。乙。丙。", "删 S3"])
    res = run_stage(w, j, rounds=2)
    r1 = res.rounds[0]
    sup = [v for v in r1.review.verdicts if v.kind == "补充"]
    assert sup and sup[0].level == "致命" and sup[0].sentences == (3,)
    assert "补充" in w.prompts[1] and "S3" in w.prompts[1]
    assert res.draft == "甲。乙。"       # S3 被点名，删除得以应用


def _view_stage(read):
    st = stage()
    st.read = read
    return st


def test_升级后view与最终稿一致(monkeypatch):
    monkeypatch.setattr(RL, "_escalate",
                        lambda j, j2, st, rounds, draft, fatal: ("终稿。", []))
    st = _view_stage(lambda raw: ("V", raw))
    j = Judge({"论点": "致命"}, sentences={"论点": (1,)})
    res = RL.run(Writer(["甲。", "改 S1: 乙。"]), j, st, max_rounds=2)
    assert res.draft == "终稿。" and res.view == ("V", "终稿。")


def test_升级稿读不出_退回最后可读稿并记录(monkeypatch):
    monkeypatch.setattr(RL, "_escalate",
                        lambda j, j2, st, rounds, draft, fatal: ("坏稿", ["争"]))
    st = _view_stage(lambda raw: ("V", _read(raw)))
    j = Judge({"论点": "致命"}, sentences={"论点": (1,)})
    res = RL.run(Writer(["甲。", "改 S1: 乙。"]), j, st, max_rounds=2)
    assert res.draft == "乙。" and res.view == ("V", "乙。")
    assert "稿子里有「坏」字" in res.escalation["合成稿读不出"]


def test_三轮均读不出_抛ReviewStop():
    with pytest.raises(AR.ReviewStop) as ei:
        run_stage(Writer(["坏1", "坏2", "坏3"]), Judge({}))
    assert str(ei.value).startswith("三轮均读不出：")
    assert ei.value.last == "坏3"
    assert len(ei.value.rounds) == 3


def test_审核者提示词由循环附上作答格式_不重复():
    j = Judge({})
    run_stage(Writer(["甲。"]), j)
    assert "句：S3,S7" in j.prompts[0]
    st = stage()
    st.rules = "规则。\n" + RP.REVIEW_FORMAT
    j2 = Judge({})
    RL.run(Writer(["甲。"]), j2, st)
    assert j2.prompts[0].count(RP.REVIEW_FORMAT) == 1


def test_start_draft_第一轮不调撰写者_第二轮打补丁():
    w = Writer(["改 S2: 出货 ⟨77 万台⟩。"])
    j = Judge({})
    res = run_stage(w, j, start_draft="甲。出货 ⟨78 万台⟩。")
    assert res.rounds[0].raw == ""
    assert "[S2] 出货 ⟨78 万台⟩。" in j.prompts[0]
    assert len(w.prompts) == 1 and "[S1] 甲。" in w.prompts[0]   # 唯一一次是第 2 轮
    assert res.draft == "甲。出货 ⟨77 万台⟩。" and len(res.rounds) == 2


def test_新增句致命才允许末尾追加():
    j = Judge({}, extra=["补充：致命　缺一句　句：新增　建议：补上"])
    res = run_stage(Writer(["甲。", "增 末尾: 乙。"]), j, rounds=2)
    assert res.rounds[1].draft == "甲。乙。" and not res.rounds[1].rejected
    res2 = run_stage(Writer(["甲。出货 ⟨78 万台⟩。", "增 末尾: 乙。\n改 S2: 出货 ⟨77 万台⟩。"]),
                     Judge({}), rounds=2)
    assert res2.rounds[1].draft == "甲。出货 ⟨77 万台⟩。"
    assert any(v.subject == "补丁未生效" and v.level == "提醒" for v in res2.rounds[1].code)


# ---- Task 7：真实升级 ----
def test_三轮仍致命_真实升级_争议与标记与dump(monkeypatch):
    from ir_agent import escalation as E
    monkeypatch.setattr(RL, "_escalate", E.escalate)
    review = Judge({"论点": "致命"}, sentences={"论点": (1,)})

    def judge(prompt):
        if "撰写者三轮未能解决" in prompt:
            return "[论点] 甲\n改 S1: 亲改。"
        return review(prompt)

    j2 = lambda p: "[论点] 甲：原判定 成立　修改稿 仍致命　亲改也不够"   # noqa: E731
    w = Writer(["甲。", "改 S1: 乙。", "改 S1: 丙。"])
    res = RL.run(w, judge, stage(), judge2=j2)
    assert res.escalated and len(res.rounds) == 3
    assert res.draft == "丙。"                      # 不删句、保留撰写者第 3 轮
    assert [(d.kind, d.item, d.sentences, d.anchor) for d in res.disputes] == [("论点", "甲", (1,), "甲")]
    assert E.mark(res.draft, res.disputes, "测试") == "丙。【待人工裁决：争议记录_测试.md#甲】"
    rec = res.escalation["[论点] 甲"]
    assert rec["self_edit"] == "改 S1: 亲改。" and "仍致命" in rec["second"]
    assert rec["final"] == E.FINAL_FATAL
    d = json.loads(RL.dump(res))
    assert d["disputes"] == [{"kind": "论点", "item": "甲", "sentences": [1], "anchor": "甲",
                              "second": "[论点] 甲：原判定 成立　修改稿 仍致命　亲改也不够",
                              "finding": "理由：论点甲", "nature": "", "unread": False}]
    assert d["escalation"]["[论点] 甲"]["final"] == E.FINAL_FATAL
    assert "改论点甲" not in RL.dump(res)           # 审核者的建议不进 json


def test_升级稿读不出_退回第3稿时仍在稿里的致命项成为争议_不是干净通过(monkeypatch):
    """复审二：亲改稿读不出 → 退回第 3 稿，第 3 稿的致命项都还在；即便审核者说「已解决」，
    也必须交人工（质量闸门不能被读不出的稿绕过）。"""
    from ir_agent import escalation as E
    monkeypatch.setattr(RL, "_escalate", E.escalate)
    review = Judge({"论点": "致命"}, sentences={"论点": (1,)})

    def judge(prompt):
        if "撰写者三轮未能解决" in prompt:
            return "[论点] 甲\n改 S1: 坏稿。"
        return review(prompt)

    j2 = lambda p: "[论点] 甲：原判定 成立　修改稿 已解决　亲改后没问题"   # noqa: E731
    res = RL.run(Writer(["甲。", "改 S1: 乙。", "改 S1: 丙。"]), judge, stage(), judge2=j2)
    assert res.escalated and res.draft == "丙。"
    assert "合成稿读不出" in res.escalation
    assert [(d.kind, d.item, d.sentences) for d in res.disputes] == [("论点", "甲", (1,))]
    assert "读不出" in res.disputes[0].second and "原致命仍在" in res.disputes[0].second
    assert res.escalation["[论点] 甲"]["final"] == E.FINAL_FATAL
    assert E.mark(res.draft, res.disputes, "测试").endswith("#甲】")
    assert len({d.anchor for d in res.disputes}) == len(res.disputes)


# ── Task 14：start_fatal（辩论回写的第 1 轮钩子）──────────────────────

def test_start_fatal_第一轮撰写者直接出补丁_不先出全稿():
    seed = [Verdict("挑战", "第 1 项", "致命", "此句有误", suggest="改成乙", sentences=(2,))]
    w = Writer(["改 S2: 乙。"])
    res = RL.run(w, Judge({}), stage(), start_draft="甲。丙。", start_fatal=seed)
    assert res.draft == "甲。乙。" and len(res.rounds) == 1
    assert "[S2] 丙。" in w.prompts[0] and "此句有误" in w.prompts[0] and "改 S12" in w.prompts[0]
    assert res.rounds[0].patches and res.rounds[0].review is not None


def test_start_fatal_被拒补丁只记提醒_原句保留():      # 2026-12-13 D3
    seed = [Verdict("挑战", "第 1 项", "致命", "此句有误", suggest="改成乙", sentences=(2,))]
    w = Writer(["改 S1: 戊。\n改 S9: 己。", "改 S2: 乙。"])
    res = RL.run(w, Judge({}), stage(), start_draft="甲。丙。", start_fatal=seed)
    assert res.draft == "甲。丙。" and len(res.rounds) == 1 and res.rounds[0].rejected
    void = [v for v in res.rounds[0].code if v.subject == "补丁未生效"]
    assert len(void) == 2 and all(v.level == "提醒" for v in void)
    assert any("S9 不存在" in v.why for v in void)


def test_start_fatal_越界补丁_只提醒():
    seed = [Verdict("挑战", "第 1 项", "致命", "此句有误", suggest="改成乙", sentences=(2,))]
    w = Writer(["改 S1: 戊。\n改 S2: 乙。"])
    res = RL.run(w, Judge({}), stage(), start_draft="甲。丙。", start_fatal=seed)
    r1 = res.rounds[0]
    assert res.draft == "甲。乙。" and len(res.rounds) == 1
    assert not any(v.subject == "补丁格式" for v in r1.code)
    assert any(v.subject == "补丁未生效" and v.level == "提醒" for v in r1.code)


def test_start_fatal_逐轮检查拿到改前稿_改后稿_点名句号():
    got = []
    seed = [Verdict("挑战", "第 1 项", "致命", "x", sentences=(2,))]
    st = stage()
    st.round_check = lambda old, new, named: got.append((old, new, set(named))) or []
    RL.run(Writer(["改 S2: 乙。"]), Judge({}), st, start_draft="甲。丙。", start_fatal=seed)
    assert got == [("甲。丙。", "甲。乙。", {2})]


def test_逐轮检查的致命项并入代码致命_整稿重写轮点名句号为空():
    """读不出 → 下一轮整稿重写；整稿重写轮点名句号是空集，检查可据此判「删了不该删的」。"""
    seen = []

    def check(old, new, named):
        seen.append((old, new, set(named)))
        return [Verdict("代码", "删除过多", "致命", "删多了", origin="code")] if len(S.split(new)) < len(S.split(old)) else []

    st = stage()
    st.round_check = check
    w = Writer(["甲。乙。丙。坏", "甲。"])
    res = RL.run(w, Judge({}), st, max_rounds=2)
    assert seen and seen[0][2] == set(), "整稿重写轮点名句号为空"
    assert any(v.subject == "删除过多" for v in res.rounds[1].code)


def test_start_draft不带start_fatal_行为不变_仍跳过撰写者():
    w = Writer(["不该被调用"])
    res = RL.run(w, Judge({}), stage(), start_draft="甲。出货 ⟨77 万台⟩。")
    assert w.prompts == [] and res.draft == "甲。出货 ⟨77 万台⟩。"


# ---- 点名范围：任一级别条目点名的句子都可改 ----
def run_two_rounds(fatal_sents, reminder_sents, patches, draft="第一句。第二句。第三句。第四句。"):
    def line(level, sents, tag):
        return (f"补充：{level}　{tag}　句：" + ",".join(f"S{n}" for n in sents)
                + "　建议：改一下")
    extra = [line("致命", fatal_sents, "数字编造")]
    if reminder_sents:
        extra.append(line("提醒", reminder_sents, "表述含糊"))
    w = Writer([draft, "\n".join(patches)])
    return run_stage(w, Judge({}, extra=extra), rounds=2)


def test_提醒级点名的句子可以改_不判补丁格式():
    res = run_two_rounds([1], [3], ["改 S1：改后的第一句。", "改 S3：改后的第三句。"])
    assert res.rounds[1].rejected == []
    assert not any(v.subject == "补丁格式" for v in res.rounds[1].code)
    assert "改后的第三句" in res.draft


def test_未点名的句子仍拒绝():
    res = run_two_rounds([1], [3], ["改 S2：改后的第二句。"])
    assert any("S2 未被点名" in x for x in res.rounds[1].rejected)
    assert "改后的第二句" not in res.draft


def test_只有提醒没有致命_不进入第二轮():
    j = Judge({}, extra=["补充：提醒　表述含糊　句：S3　建议：改一下"])
    w = Writer(["第一句。第二句。第三句。"])
    res = run_stage(w, j, rounds=3)
    assert len(res.rounds) == 1 and len(w.prompts) == 1


# ---- 终审 I1：格式重试保留本轮提醒级点名 ----
class _JudgeByCall(Judge):
    """每次调用附不同的「补充」行：`extras[n-1]` 给第 n 次调用（用完沿用最后一份）。"""

    def __init__(self, extras):
        super().__init__({})
        self.extras = list(extras)

    def __call__(self, prompt):
        self.extra = self.extras[min(len(self.prompts), len(self.extras) - 1)]
        return super().__call__(prompt)


def test_被拒补丁不再触发格式重试_审核通过即结束():
    """2026-12-13 D3：第 2 轮撰写者的 S9 补丁被拒只记提醒；审核者只给提醒 → 第 2 轮即通过，不再为
    格式问题多耗一轮（原「格式重试保留提醒点名」路径不再触发）。"""
    j = _JudgeByCall([["补充：致命　数字编造　句：S1　建议：改一下"],
                      ["补充：提醒　表述含糊　句：S3　建议：改一下"],
                      []])
    w = Writer(["第一句。第二句。第三句。",
                "改 S1：新第一句。\n改 S9：不存在的句。",
                "改 S3：新第三句。"])
    res = run_stage(w, j, rounds=3)
    assert len(res.rounds) == 2 and res.escalated is False
    assert any("S9 不存在" in x for x in res.rounds[1].rejected)
    assert any(v.subject == "补丁未生效" and v.level == "提醒" for v in res.rounds[1].code)
    assert "新第一句" in res.draft

def test_致命无句号_提醒有句号_仍整稿重写():
    """整稿重写只看致命项：致命项都没有句号时，即便提醒点了句号也整稿重写。"""
    st = stage()
    st.code_issues = lambda draft, view: ([Verdict("代码", "结构", "致命", "缺段落。", origin="code")]
                                          if "旧" in draft else [])
    j = Judge({}, extra=["补充：提醒　表述含糊　句：S2　建议：改一下"])
    w = Writer(["旧第一句。旧第二句。", "全新第一句。全新第二句。"])
    res = RL.run(w, j, st, max_rounds=2)
    assert RP.FULL_REDRAFT.split("{")[0][:12] in w.prompts[1]
    assert res.rounds[1].patches == [] and res.rounds[1].rejected == []
    assert res.draft == "全新第一句。全新第二句。"


def test_提醒级句新增_允许增末尾():
    j = _JudgeByCall([["补充：致命　数字编造　句：S1　建议：改一下",
                       "补充：提醒　缺一句　句：新增　建议：补上"], []])
    w = Writer(["甲。乙。", "改 S1：新甲。\n增 末尾：丙。"])
    res = run_stage(w, j, rounds=2)
    assert res.rounds[1].rejected == [], res.rounds[1].rejected
    assert res.draft == "新甲。乙。丙。"


def test_只有越界补丁且审核通过_本轮通过不升级():
    j = _JudgeByCall([["补充：致命　数字编造　句：S1　建议：改一下"], []])
    w = Writer(["第一句。第二句。", "改 S1：新第一句。\n改 S2：越界。"])
    res = run_stage(w, j, rounds=3)
    assert len(res.rounds) == 2 and res.escalated is False
    assert "越界" not in res.draft and "新第一句" in res.draft


def test_越界与真格式错误同轮_都只记提醒():
    j = _JudgeByCall([["补充：致命　数字编造　句：S1　建议：改一下"]])
    w = Writer(["第一句。第二句。",
                "改 S1：新第一句。\n改 S2：越界。\n改 S9：x。",
                "改 S2：再越界。"])
    res = run_stage(w, j, rounds=3)
    r2 = res.rounds[1]
    void = [v for v in r2.code if v.subject == "补丁未生效"]
    assert len(void) == 2 and all(v.level == "提醒" for v in void)
    assert any("S9 不存在" in v.why for v in void) and any("S2 未被点名" in v.why for v in void)
    assert any("S2 未被点名" in x for x in res.rounds[2].rejected)
    assert "越界" not in res.draft


def test_无许可增末尾_只记越界提醒():
    j = _JudgeByCall([["补充：致命　数字编造　句：S1　建议：改一下"], []])
    w = Writer(["甲。乙。", "改 S1：新甲。\n增 末尾：丙。"])
    res = run_stage(w, j, rounds=2)
    r2 = res.rounds[1]
    assert "丙" not in res.draft
    assert any(v.subject == "补丁未生效" and v.level == "提醒" for v in r2.code)
    assert not any(v.subject == "补丁格式" for v in r2.code)


def test_越界提醒进下一轮撰写者反馈的提醒段():
    j = _JudgeByCall([["补充：致命　数字编造　句：S1　建议：改一下"]])
    w = Writer(["第一句。第二句。", "改 S1：新第一句。\n改 S2：越界。", "改 S1：再改。"])
    run_stage(w, j, rounds=3)
    p3 = w.prompts[2]
    assert "[代码] 补丁未生效：提醒" in p3
    assert p3.index("以下为提醒") < p3.index("[代码] 补丁未生效：提醒")


def test_最后一轮读不出_越界提醒不进升级的致命项(monkeypatch):
    seen = []

    def fake(judge, judge2, st, rounds, draft, fatal):
        seen.append(list(fatal))
        return draft, []

    monkeypatch.setattr(RL, "_escalate", fake)
    j = _JudgeByCall([["补充：致命　数字编造　句：S1　建议：改一下"]])
    w = Writer(["第一句。第二句。", "改 S1：新第一句。", "改 S1：坏。\n改 S2：越界。"])
    run_stage(w, j, rounds=3)
    assert seen, "应进入升级"
    assert not any(v.subject == "越界补丁" for v in seen[0]), seen[0]
    assert all(v.level == "致命" for v in seen[0])


def test_通过轮的补丁未生效_进最终审核结论与门清单():     # 2026-12-13 D3：签名的人要看到
    j = _JudgeByCall([["补充：致命　数字编造　句：S1　建议：改一下"], []])
    w = Writer(["第一句。第二句。", "改 S1：新第一句。\n改 S2：越界。"])
    res = run_stage(w, j, rounds=3)
    assert any(v.subject == "补丁未生效" for v in res.review.verdicts)
    assert any(v.subject == "补丁未生效" for v in res.review.flagged())


def test_解析失败的行_记补丁未生效提醒():
    j = _JudgeByCall([["补充：致命　数字编造　句：S1　建议：改一下"], []])
    w = Writer(["第一句。第二句。", "改 S1：新第一句。\n说明：S2 未被点名"])
    res = run_stage(w, j, rounds=2)
    r2 = res.rounds[1]
    assert any(v.subject == "补丁未生效" and v.level == "提醒" and "无法识别" in v.why for v in r2.code), r2.code
    assert not any(v.level == "致命" and v.origin == "code" for v in r2.code)


def test_清单带编号_审核者只写编号也认():          # 2026-12-13 编号作答
    j = Judge({}, ids=True)
    res = run_stage(Writer(["甲。"]), j)
    assert "- [R1] [论点] 甲" in j.prompts[0]
    assert len(res.rounds) == 1 and res.review.verdicts[0].level == "通过"


# ---- 2026-12-13 被拒补丁记提醒、部分漏答记未作答（审核分工重整 D3、D4）----

def test_补丁无法识别_只记提醒_不单独多耗一轮():
    j = _JudgeByCall([["补充：致命　数字编造　句：S1　建议：改一下"], []])
    w = Writer(["第一句。第二句。", "乱写一通，没有补丁"])
    res = run_stage(w, j, rounds=3)
    assert len(res.rounds) == 2 and res.escalated is False
    assert any(v.subject == "补丁未生效" and v.level == "提醒" for v in res.review.verdicts)
    assert any(v.subject == "补丁未生效" for v in res.review.flagged())


def test_部分漏答_环节继续_记未作答并列入门清单():
    st = stage()
    st.checklist = lambda v: [("论点", "甲"), ("论点", "乙")]
    j = Judge({}, skip={("论点", "乙")})
    res = RL.run(Writer(["甲。"]), j, st)
    assert len(j.prompts) == RL.JUDGE_TRIES and len(res.rounds) == 1
    v = next(v for v in res.review.verdicts if v.subject == "乙")
    assert v.level == "未作答" and res.review.flagged()[0] is v
    assert res.review.counts()["未作答"] == 1 and not res.review.fatal()


def test_只答了补充_清单一条没认出_仍停下():
    j = Judge({}, skip={("论点", "甲")}, extra=["补充：提醒　表述含糊　句：S1　建议：改一下"])
    with pytest.raises(AR.ReviewStop):
        run_stage(Writer(["甲。"]), j)


def test_最后一次致命缺句号_照收_走整稿重写():
    j = Judge({"论点": "致命"})
    w = Writer(["甲。", "全新的甲。"])
    res = run_stage(w, j, rounds=2)
    assert res.rounds[0].review.fatal() and not res.rounds[0].review.fatal()[0].sentences
    assert RP.FULL_REDRAFT.split("{")[0][:12] in w.prompts[1]


# ---- 2026-12-13 代码事实转审核条目（审核分工重整 C 类框架）----

def _fact_code(draft, view):
    return [Verdict("代码", f"S{k} 数字核对", "事实", "算式操作数找不到：操作数 87.0 在所引出处里找不到",
                    sentences=(k,), origin="code")
            for k, s in enumerate(S.split(draft), 1) if "87.0" in s.text]


def _fact_stage():
    st = stage()
    st.code_issues = _fact_code
    return st


FACT_DRAFT = "甲。稳态利润率 36（算式：87.0 - 18.0 - 33.0）。"


def test_代码事实成为数字条目_审核者判通过即通过():
    from tests.judge_stub import items
    j = Judge({})
    res = RL.run(Writer([FACT_DRAFT]), j, _fact_stage())
    assert ("数字", "S2") in items(j.prompts[0]) and "[R2] [数字] S2" in j.prompts[0]
    v = next(v for v in res.review.verdicts if v.kind == "数字")
    assert v.subject == "S2" and v.level == "通过" and "87.0" in v.fact
    assert len(res.rounds) == 1 and v in res.review.flagged()
    assert not any(v.level == "事实" for v in res.review.verdicts)


def test_代码事实被判致命_照常计轮并点名该句():
    j = Judge({("数字", "S2"): "致命"}, {}, sentences={("数字", "S2"): (2,)})
    w = Writer([FACT_DRAFT, "改 S2: 稳态利润率约三成。"])
    res = RL.run(w, j, _fact_stage())
    assert len(res.rounds) == 2 and "[数字] S2：致命" in w.prompts[1]
    assert res.draft == "甲。稳态利润率约三成。"


def test_代码事实每轮按当前稿重新生成():
    from tests.judge_stub import items
    j = Judge({("数字", "S2"): "致命"}, {}, sentences={("数字", "S2"): (2,)})
    RL.run(Writer([FACT_DRAFT, "改 S2: 稳态利润率约三成。"]), j, _fact_stage())
    assert ("数字", "S2") in items(j.prompts[0]) and ("数字", "S2") not in items(j.prompts[-1])


# ---- 终审 I1：补问时前几次已认出的结论要保留，不能在最后一次被记成「未作答」----

def test_补问只答漏的条目_前一次的致命保留_终审I1():
    st = stage()
    st.checklist = lambda v: [("论点", "甲"), ("论点", "乙")]
    answers = iter(["R1：致命　甲站不住　句：S1　建议：改掉", "R2：通过", "R2：通过"])
    seen = []

    def judge(p):
        seen.append(p)
        return next(answers) if len(seen) <= 3 else "R1：通过\nR2：通过"
    res = RL.run(Writer(["甲。", "改 S1: 新甲。"]), judge, st)
    first = res.rounds[0].review
    assert [(v.subject, v.level) for v in first.verdicts] == [("甲", "致命"), ("乙", "通过")]
    assert len(res.rounds) == 2, "第 1 次判的致命要照常退回撰写者"



# ---- 终审 I3：亲改稿上的代码事实要给第二审核者看；亲改新引入、无人表态的事实交人工 ----

def test_亲改引入的代码事实_第二审核者看得到_并交人工_终审I3(monkeypatch):
    from ir_agent import escalation as E
    monkeypatch.setattr(RL, "_escalate", E.escalate)
    st = stage()
    st.code_issues = lambda d, v: [
        Verdict("代码", f"S{k} 数字核对", RL.FACT, "数字找不到：数字 9999 在所引出处里找不到",
                sentences=(k,), origin="code")
        for k, s in enumerate(S.split(d), 1) if "9999" in s.text]
    seen2 = []

    class J(Judge):
        def __call__(self, prompt):
            if prompt.startswith(RP.SECOND_REVIEW[:10]):
                seen2.append(prompt)
                return "[论点] 甲：原判定 成立　修改稿 已解决　改好了"
            if prompt.startswith(RP.SELF_EDIT[:10]):
                return "[论点] 甲\n改 S1: 甲，出货 9999 台。"
            return super().__call__(prompt)
    j = J({("论点", "甲"): "致命"}, sentences={("论点", "甲"): (1,)})
    res = RL.run(Writer(["甲。", "改 S1: 甲。"]), j, st)
    assert res.escalated and "9999" in res.draft
    assert seen2 and "9999" in seen2[0].split("**仍存在的代码核出问题**")[1]
    d = next(d for d in res.disputes if d.item == "S1 数字核对")
    assert any("9999" in h for h in d.history)
    assert "亲改" in res.escalation["[代码] S1 数字核对"]["note"]


# ── 2026-12-15 终审推迟项 M5：循环记录带事实与未作答 ──
def test_dump记录事实与未作答_M5():
    from ir_agent.methodology_review import FACT_LEVEL, UNANSWERED_LEVEL, Verdict
    res = run_stage(Writer(["甲。乙。"]), Judge({}, {}))
    r = res.rounds[0]
    r.code.append(Verdict("代码", "S1 数字核对", FACT_LEVEL, "15 找不到", sentences=(1,)))
    r.code.append(Verdict("论点", "乙", UNANSWERED_LEVEL, "审核者补问两次仍未作答"))
    d = json.loads(RL.dump(res))["rounds"][0]
    assert [x["subject"] for x in d["facts"]] == ["S1 数字核对"]
    assert [x["subject"] for x in d["unanswered"]] == ["乙"]


# ── 2026-12-18 NVDA 实跑 B：退回撰写者时列出本轮能改的句号（四个环节 6 次改了未点名句）──
def test_反馈列出本轮可改句号():
    j = Judge({"论点": "致命"}, {}, sentences={"论点": (2,)})
    w = Writer(["甲。乙。丙。", "改 S2: 乙改。"])
    run_stage(w, j)
    assert "本轮只能改、删或在其后新增的句子：S2" in w.prompts[1]


def test_整稿重写轮不列可改句号():
    st = stage()                                        # 代码致命项没有句号 → 整稿重写（写法同上面的整稿重写测试）
    st.code_issues = lambda draft, view: ([Verdict("代码", "结构", "致命", "缺段落。", origin="code")]
                                          if "旧" in draft else [])
    j = Judge({}, extra=["补充：提醒　表述含糊　句：S2　建议：改一下"])
    w = Writer(["旧第一句。旧第二句。", "全新第一句。全新第二句。"])
    RL.run(w, j, st, max_rounds=2)
    assert RP.FULL_REDRAFT.split("{")[0][:12] in w.prompts[1]
    assert "本轮只能改" not in w.prompts[1]
