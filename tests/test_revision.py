"""辩论结论回写 —— 按句补丁、裁决者兼审核者（spec 5.6、5.6a）。

回写要防两个失败模式（旧版靠整稿重写 + 机械检查，现在改为补丁 + 删句守卫）：

  · **改了等于没改** —— 模型口头接受却原样保留被质疑的句子。现在由裁决者逐条判
    「已落实 / 致命」，致命退回，三轮仍不行则带标记继续并写争议记录。
  · **过度删除** —— 把被质疑处连同可支撑的分析一起铲平。现在补丁只能动被点名的句子
    （其余句子代码保证一字不变），且「删句数不得超过被点名的句数」是代码致命项。

旧测试的对应关系见 task-14-report.md。
"""
import json
from datetime import date
from decimal import Decimal

import pytest

from ir_agent import escalation
from ir_agent import review_loop as RL
from ir_agent import sentences as S
from ir_agent.debate import Challenge, ChallengeKind
from ir_agent.revision import (
    RevisionFailed,
    revise_in_loop,
    unaddressed,
)
from tests.judge_stub import Judge

D = Decimal


def ch(passage, kind=ChallengeKind.LOGIC, verdict="成立", idx=1, sentences=()):
    return Challenge(index=idx, kind=kind, passage=passage,
                     objection="某质疑", verdict=verdict, rationale="净利润降幅其实更大",
                     sentences=tuple(sentences))


def catalog():
    from ir_agent.analyst import FactCatalog
    from ir_agent.ledger import Fact, FactLedger, Method
    l = FactLedger()
    for k, v in [("revenue.yoy", "-0.0121"), ("net_profit.yoy", "-0.045")]:
        l.put(Fact(key=k, value=D(v), unit="ratio", currency=None,
                   period="2025FY", as_of=date(2026, 4, 20),
                   source_id="calc_x", method=Method.COMPUTED))
    return FactCatalog.from_ledger(l, "2025FY", as_of=date(2026, 6, 1))


DRAFT = ("## 公司经营\n营收同比 [[revenue.yoy@2025FY]]。\n"
         "净利润降幅小于营收降幅，净利润同比 [[net_profit.yoy@2025FY]]。\n风险可控。\n")
FIXED_S3 = "净利润降幅大于营收降幅，净利润同比 [[net_profit.yoy@2025FY]]。"
PASSAGE = "净利润降幅小于营收降幅"


class Script:
    """按调用顺序依次返回；用完沿用最后一份。"""

    def __init__(self, *outs):
        self.outs = list(outs)
        self.prompts = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        return self.outs[min(len(self.prompts), len(self.outs)) - 1]


class TestUnaddressed:
    """`unaddressed` 仍在模块里（调用方不用了，但它的契约不变）。"""

    def test_passage_still_present_verbatim_is_unaddressed(self):
        cs = [Challenge(1, ChallengeKind.LOGIC, "净利润降幅小于营收降幅", "x", verdict="成立")]
        assert unaddressed(cs, "结论：净利润降幅小于营收降幅，故…") == cs

    def test_rewritten_passage_counts_as_addressed(self):
        cs = [Challenge(1, ChallengeKind.LOGIC, "净利润降幅小于营收降幅", "x", verdict="成立")]
        assert unaddressed(cs, "结论：净利润降幅大于营收降幅。") == []

    def test_only_upheld_challenges_are_checked(self):
        cs = [Challenge(1, ChallengeKind.LOGIC, "某原句", "x", verdict="不成立")]
        assert unaddressed(cs, "某原句仍在。") == []

    def test_whitespace_differences_do_not_count_as_a_rewrite(self):
        cs = [Challenge(1, ChallengeKind.LOGIC, "净利润 降幅 小于 营收降幅", "x", verdict="成立")]
        assert unaddressed(cs, "净利润降幅小于营收降幅") == cs

    def test_quotes_around_the_passage_are_ignored(self):
        cs = [Challenge(1, ChallengeKind.LOGIC, '"净利润降幅小于营收降幅"', "x", verdict="成立")]
        assert unaddressed(cs, "净利润降幅小于营收降幅，故…") == cs


# ── Task 14 的七条 ───────────────────────────────────────────────

def test_挑战映射到句号():
    """成立挑战的原文片段 → 句号（`sentences.locate`），回写时作为初始致命项。"""
    c = ch(PASSAGE)
    w, j = Script("改 S3: " + FIXED_S3), Judge()
    revise_in_loop(catalog(), DRAFT, [c], w, judge=j)
    assert S.locate(DRAFT, PASSAGE) == [3]
    assert "[S3]" in w.prompts[0]
    assert "挑战" in w.prompts[0] and "S3" in w.prompts[0] and "第 1 项" in w.prompts[0]


def test_裁决者补写句号():
    """辩论阶段 locate 映射不上、由裁决者补写了句号（`Challenge.sentences`）→ 照样回写。"""
    c = ch("完全对不上任何句子的片段", sentences=(3,))
    out, disputes, rounds, notes = revise_in_loop(
        catalog(), DRAFT, [c], Script("改 S3: " + FIXED_S3), judge=Judge())
    assert "大于营收降幅" in out and not any("无法定位" in n for n in notes)
    assert disputes == []


def test_回写只改点名句_其余不变():
    out, disputes, rounds, notes = revise_in_loop(
        catalog(), DRAFT, [ch(PASSAGE)], Script("改 S3: " + FIXED_S3), judge=Judge())
    assert out == DRAFT.replace("净利润降幅小于营收降幅", "净利润降幅大于营收降幅")
    for k in (1, 2, 4):
        assert S.split(out)[k - 1].text == S.split(DRAFT)[k - 1].text
    assert disputes == [] and notes == [] and len(rounds) == 1
    assert rounds[0].patches[0].op == "改" and rounds[0].rejected == []


def test_删句数超过点名句数_代码致命():
    """旧「丢章节、缩水 40%」守卫的替身：本轮删句数 > 本轮点名句数 → 代码致命「删除过多」。"""
    from ir_agent import revision

    shrunk = "## 公司经营\n风险可控。\n"          # 4 句 → 2 句，只点名了 1 句
    vs = revision.delete_guard(DRAFT, shrunk, named=1)
    assert [(v.kind, v.level, v.origin, v.subject) for v in vs] == [
        ("代码", "致命", "code", "删除过多")]
    assert "2" in vs[0].why and "1" in vs[0].why
    assert revision.delete_guard(DRAFT, DRAFT.replace("风险可控。\n", ""), named=1) == []
    # 新增句不算删除；增删相抵只看净减少
    assert revision.delete_guard(DRAFT, DRAFT + "补充一句。\n", named=0) == []


def test_删除守卫接在循环里_按本轮点名句数():
    """守卫不是摆设：stage 的逐轮检查（`round_check`）把本轮点名句数交给 `delete_guard`。"""
    from ir_agent import revision

    seen = {}
    real = RL.run

    def spy(writer, judge, stage, **kw):      # 只取 stage（额度状态保持全新），不跑循环
        seen["stage"] = stage
        raise revision.MR.ReviewStop("停", [])

    import unittest.mock as mock
    with mock.patch.object(revision.RL, "run", spy), pytest.raises(RevisionFailed):
        revise_in_loop(catalog(), DRAFT, [ch(PASSAGE)], Script("改 S3: " + FIXED_S3), judge=Judge())
    check = seen["stage"].round_check
    gone = "## 公司经营\n风险可控。\n"
    vs = check(DRAFT, gone, {3})
    assert vs and vs[0].subject == "删除过多" and vs[0].origin == "code" and vs[0].level == "致命"
    assert check(DRAFT, DRAFT.replace("风险可控。\n", ""), {3}) == []


def test_裸数字_代码事实_审核者判致命退回():
    """回写路径保留裸数字审计（`analyst._violations`）：补丁里写出字面数字 → 带句号的代码事实
    （2026-12-13 C 类），审核者对 `[数字] S3` 判致命，退回重写。"""
    bad = "改 S3: 净利润降幅大于营收降幅，净利润同比 -4.50%。"
    w = Script(bad, "改 S3: " + FIXED_S3)
    out, disputes, rounds, notes = revise_in_loop(
        catalog(), DRAFT, [ch(PASSAGE)], w, judge=Judge({"数字": "致命"}, sentences={"数字": (3,)}))
    first = rounds[0].code
    assert first and first[0].origin == "code" and first[0].level == "事实"
    assert first[0].sentences == (3,) and "4.50%" not in out
    assert len(rounds) == 2 and out.count("净利润降幅大于营收降幅") == 1 and disputes == []
    assert "S3" in w.prompts[1]


def test_无法定位的挑战_写入说明不静默丢弃():
    w, j = Script("不该被调用"), Judge()
    out, disputes, rounds, notes = revise_in_loop(
        catalog(), DRAFT, [ch("正文里根本没有这句话")], w, judge=j)
    assert out == DRAFT and disputes == [] and rounds == []
    assert notes == ["挑战第 1 项无法定位原句，未回写"]
    assert w.prompts == [] and j.prompts == []


class Dispatch:
    """审核者三种提示词（审核 / 亲改 / 第二审核）各给一份答案。"""

    def __init__(self):
        self.prompts = []
        self.review = Judge({("挑战", "第 1 项"): "致命"}, sentences={"挑战": (3,)})

    def __call__(self, prompt):
        self.prompts.append(prompt)
        if "亲自修改涉及的句子" in prompt:
            return "[挑战] 第 1 项\n改 S3: " + FIXED_S3
        if "**最终稿（含亲改，已编句号）**" in prompt:
            return "[挑战] 第 1 项：原判定 成立　修改稿 仍致命　亲改仍没落实"
        return self.review(prompt)


def test_三轮仍致命_正文带标记继续_写争议记录(tmp_path):
    w = Script("改 S3: 净利润降幅与营收降幅相当，净利润同比 [[net_profit.yoy@2025FY]]。",
               "改 S3: 净利润降幅略有不同，净利润同比 [[net_profit.yoy@2025FY]]。",
               "改 S3: 净利润降幅仍有分歧，净利润同比 [[net_profit.yoy@2025FY]]。")
    j = Dispatch()
    out, disputes, rounds, notes = revise_in_loop(
        catalog(), DRAFT, [ch(PASSAGE)], w, judge=j, out=tmp_path)
    assert len(rounds) == 3 and len(disputes) == 1
    marker = escalation.MARKER.format(module="研报正文", anchor=disputes[0].anchor)
    assert marker in out, "争议句要在正文里带标记"
    assert out.replace(marker, "").count("净利润降幅仍有分歧") == 1, "保留撰写者第 3 轮的版本"
    rec = tmp_path / "争议记录_研报正文.md"
    assert rec.exists() and "第 1 项" in rec.read_text(encoding="utf-8")
    loop = json.loads((tmp_path / "report_loop.json").read_text(encoding="utf-8"))
    assert loop["escalated"] is True and len(loop["rounds"]) == 3
    assert any("争议记录_研报正文.md" in n for n in notes)
    assert any("升级处理" in n for n in notes), "升级披露要进说明（--value 之后没有门）"


# ── 补充：旧测试的新路径替身 ─────────────────────────────────────

def test_没有成立的挑战_原样返回_不调用模型():
    w, j = Script("不该被调用"), Judge()
    out, disputes, rounds, notes = revise_in_loop(
        catalog(), "原正文。", [ch("某句", verdict="不成立")], w, judge=j)
    assert (out, disputes, rounds, notes) == ("原正文。", [], [], [])
    assert w.prompts == [] and j.prompts == []


def test_撰写者提示词带成立的挑战与裁决理由_且禁止整段删光():
    w = Script("改 S3: " + FIXED_S3)
    revise_in_loop(catalog(), DRAFT, [ch(PASSAGE)], w, judge=Judge())
    p = w.prompts[0]
    assert "净利润降幅其实更大" in p, "裁决理由要交给撰写者"
    assert "不要整段删光" in p and "保留" in p
    assert "改 S12" in p and "删 S12" in p and "增 S12后" in p, "补丁格式说明（12.6）"
    assert "只输出修订后的完整正文" not in p, "旧的整稿输出要求已删除"


def test_材料包放在提示词最前():
    w = Script("改 S3: " + FIXED_S3)
    revise_in_loop(catalog(), DRAFT, [ch(PASSAGE)], w, judge=Judge(), materials="MAT-Y")
    assert w.prompts[0].startswith("MAT-Y")
    w2 = Script("改 S3: " + FIXED_S3)
    from ir_agent import revision
    revise_in_loop(catalog(), DRAFT, [ch(PASSAGE)], w2, judge=Judge())
    assert w2.prompts[0].startswith(revision._RULES)


def test_审核者提示词_材料_句号稿_已成立的挑战():
    j = Judge()
    revise_in_loop(catalog(), DRAFT, [ch(PASSAGE)], Script("改 S3: " + FIXED_S3), judge=j,
                   materials="MAT-Y")
    p = j.prompts[0]
    assert "MAT-Y" in p and "[S3]" in p and "- [挑战] 第 1 项" in p
    assert "句：S3,S7" in p, "REVIEW_FORMAT"
    assert "已落实" in p, "「通过」表示已落实"


def test_裁决者口头接受却原样保留_被判致命退回():
    """旧「改了等于没改」检查的替身：审核者判致命 → 第 2 轮带建议退回，改对后通过。"""
    j = Judge({("挑战", "第 1 项"): "致命"}, {}, sentences={"挑战": (3,)})
    w = Script("改 S3: 净利润降幅小于营收降幅，净利润同比 [[net_profit.yoy@2025FY]]。",
               "改 S3: " + FIXED_S3)
    out, disputes, rounds, _ = revise_in_loop(catalog(), DRAFT, [ch(PASSAGE)], w, judge=j)
    assert len(rounds) == 2 and "小于" not in out and disputes == []
    assert "建议：改挑战第 1 项" in w.prompts[1]


def test_改未点名的句子_被拒_正文不变_驳回信息点名():
    """旧「丢章节被驳回并重写」的替身：只许动被点名的句子，其余由代码保证一字不动。"""
    gut = "删 S1\n删 S2\n删 S4\n改 S3: " + FIXED_S3
    w = Script(gut, "改 S3: " + FIXED_S3)
    out, disputes, rounds, _ = revise_in_loop(catalog(), DRAFT, [ch(PASSAGE)], w, judge=Judge())
    assert rounds[0].rejected and len(rounds[0].rejected) == 3
    assert [s.text for s in S.split(out)] == [
        "## 公司经营", "营收同比 [[revenue.yoy@2025FY]]。", FIXED_S3, "风险可控。"]
    oos = [v for v in rounds[0].code if v.subject == "补丁未生效"]
    assert len(oos) == 3 and all(v.level == "提醒" for v in oos), "被拒补丁只提醒（2026-12-13 D3）"
    assert any("S1 未被点名" in v.why for v in oos)
    assert len(rounds) == 1 and disputes == []


def test_一直想删别的句子_正文不会被掏空():
    w = Script("删 S1\n删 S2\n删 S4")
    out, disputes, rounds, _ = revise_in_loop(catalog(), DRAFT, [ch(PASSAGE)], w, judge=Judge())
    for t in ("## 公司经营", "营收同比 [[revenue.yoy@2025FY]]。", "风险可控。"):
        assert t in out


def test_新增句不算删除_增补丁照常应用():
    w = Script("改 S3: " + FIXED_S3 + "\n增 S3后: 另需补充反面证据。")
    out, disputes, rounds, _ = revise_in_loop(catalog(), DRAFT, [ch(PASSAGE)], w, judge=Judge())
    assert "另需补充反面证据。" in out and rounds[0].rejected == [] and disputes == []


def test_撰写者的开场白不影响补丁():
    w = Script("好的，以下是修改：\n改 S3: " + FIXED_S3)
    out, _, rounds, _ = revise_in_loop(catalog(), DRAFT, [ch(PASSAGE)], w, judge=Judge())
    assert "大于营收降幅" in out and rounds[0].rejected == [] and len(rounds) == 1


def test_审核者答不全_抛RevisionFailed_调用方保留未修订稿():
    j = Judge(skip={("挑战", "第 1 项")})
    with pytest.raises(RevisionFailed, match="审核未完成"):
        revise_in_loop(catalog(), DRAFT, [ch(PASSAGE)], Script("改 S3: " + FIXED_S3), judge=j)


def test_默认审核者就是撰写用的客户端():
    """judge 缺省 = client（同一个客户端、无历史），第二审核者也是它。"""
    w = Script("改 S3: " + FIXED_S3, "[挑战] 第 1 项：通过")
    out, *_ = revise_in_loop(catalog(), DRAFT, [ch(PASSAGE)], w)
    assert "大于营收降幅" in out


def test_争议标记里的锚点序号不算正文裸数字():
    """report.md 带「待人工裁决：…#第1项」标记后仍要过 `audit`：标记是代码加的，序号不是正文数字。"""
    from ir_agent.citation import audit_bare_numbers
    m = escalation.MARKER.format(module="研报正文", anchor="第1项")
    assert audit_bare_numbers("净利润同比 [[net_profit.yoy@2025FY]]。" + m) == []
    assert audit_bare_numbers("净利润同比 4.5%。" + m) == ["4.5%"]


# ── 修复轮 1：不得对整篇正文盲重写 ───────────────────────────────

def _ev():
    from tests.test_attribution import _ev as ev
    return ev()


def test_无占位符句子的出处违规_带句号定位_不整稿重写():
    """复现：补丁把 S3 改成「据西南证券研报指出，「…」」（无占位符、出处查不到）。
    旧实现的「全文校验」没有句号 → 循环整稿重写，撰写者手里没有原文，正文被换成别的东西。"""
    cat = catalog()
    cat.evidence = _ev()
    bad = "改 S3: 净利润降幅大于营收降幅，据西南证券研报指出，「行业景气度已全面回升」。"
    w = Script(bad, "改 S3: " + FIXED_S3)
    out, disputes, rounds, notes = revise_in_loop(cat, DRAFT, [ch(PASSAGE)], w, judge=Judge())
    r1 = rounds[0].code
    assert r1 and all(v.sentences for v in r1), "本阶段不得产出无句号的代码致命项"
    assert any(v.sentences == (3,) for v in r1)
    assert len(rounds) == 2 and "全稿" not in w.prompts[1], "第 2 轮必须是补丁轮"
    assert [s.text for s in S.split(out)] == [
        "## 公司经营", "营收同比 [[revenue.yoy@2025FY]]。", FIXED_S3, "风险可控。"]


def test_原稿里就有的整稿问题不算撰写者的(): 
    """原稿本来就有的整稿级问题（这里：出处查不到的转述）不是本轮补丁引入的，不得因此致命。"""
    from ir_agent import revision
    cat = catalog()
    cat.evidence = _ev()
    orig = "据西南证券研报指出，「行业景气度已全面回升」。\n营收同比 [[revenue.yoy@2025FY]]。\n"
    assert revision._issues(orig, cat) != []
    assert revision._issues(orig, cat, original=orig) == []


def test_删除过多带句号_且对照原稿而非上一轮():
    from ir_agent import revision
    seen = {}
    real = RL.run

    def spy(writer, judge, stage, **kw):      # 只取 stage（额度状态保持全新），不跑循环
        seen["stage"] = stage
        raise revision.MR.ReviewStop("停", [])

    import unittest.mock as mock
    with mock.patch.object(revision.RL, "run", spy), pytest.raises(RevisionFailed):
        revise_in_loop(catalog(), DRAFT, [ch(PASSAGE)], Script("改 S3: " + FIXED_S3), judge=Judge())
    check = seen["stage"].round_check
    half = "## 公司经营\n风险可控。\n"
    v = check(half, half, {3})        # 与上一轮相同，但比原稿少 2 句，点名只有 1
    assert v and v[0].subject == "删除过多" and v[0].sentences, "删除过多必须带句号"


def test_整稿重写提示词带当前编号稿():
    """所有环节：整稿重写轮的提示词必须带当前（或最后一份可读的）编了句号的稿子。"""
    from tests.test_review_loop import Writer, stage as mk
    w = Writer(["甲。坏", "甲。乙。"])
    RL.run(w, Judge({}), mk(), max_rounds=2)
    p = w.prompts[1]
    assert "输出**全稿**" in p and "[S2] 坏" in p and "[S1] 甲。" in p

    w2 = Writer(["甲。乙。", "改 S1: 坏。", "甲。乙。"])
    j = Judge({"论点": "致命"}, {}, sentences={"论点": (1,)})
    RL.run(w2, j, mk(), max_rounds=3)
    # 第 3 轮的提示词（若是整稿轮）不适用；这里只钉：读不出的稿子之后，提示词里有最后一份可读稿
    assert any("[S1] 甲。" in q for q in w2.prompts[1:])


def test_争议标记只豁免真实形状():
    from ir_agent.citation import audit_bare_numbers
    real = escalation.MARKER.format(module="研报正文", anchor="第1项")
    assert audit_bare_numbers("甲 [[a@b]]。" + real) == []
    assert audit_bare_numbers("甲 [[a@b]]。【待人工裁决：增长25%】") == ["25%"]


def test_研报正文争议记录页脚_直接改report不需重跑(tmp_path):
    w = Script("改 S3: 净利润降幅与营收降幅相当，净利润同比 [[net_profit.yoy@2025FY]]。",
               "改 S3: 净利润降幅略有不同，净利润同比 [[net_profit.yoy@2025FY]]。",
               "改 S3: 净利润降幅仍有分歧，净利润同比 [[net_profit.yoy@2025FY]]。")
    revise_in_loop(catalog(), DRAFT, [ch(PASSAGE)], w, judge=Dispatch(), out=tmp_path)
    rec = (tmp_path / "争议记录_研报正文.md").read_text(encoding="utf-8")
    assert "report.md" in rec and "无需重跑" in rec
    assert "--analyse" not in rec


# ── 2026-12-13 审核分工重整 C 类：裸数字、重复单位改为事实；伪造占位符、出处仍致命 ──

def test_裸数字改为事实_1213():
    from ir_agent import revision
    # 稿里留一个占位符：通篇没有占位符是另一回事（整稿级致命，终审推迟项 M3 起照报）
    out = revision._issues("营收 [[revenue.yoy@2025FY]]，同比增长 15%。\n", catalog())
    assert [(v.subject, v.level, v.sentences) for v in out] == [("S1 数字核对", "事实", (1,))]
    assert "15" in out[0].why


def test_伪造占位符仍致命_1213():
    from ir_agent import revision
    out = revision._issues("营收同比 [[nosuch.key@2025FY]]。\n", catalog())
    assert [(v.subject, v.level) for v in out] == [("S1 校验", "致命")]
    assert "伪造" in out[0].why


def test_同句既有伪造又有裸数字_各出一条_1213():
    from ir_agent import revision
    out = revision._issues("营收同比 [[nosuch.key@2025FY]]，增长 15%。\n", catalog())
    assert sorted((v.subject, v.level) for v in out) == [("S1 数字核对", "事实"), ("S1 校验", "致命")]


# ── 2026-12-15 终审推迟项 M3：只有事实时整稿兜底被跳过 ──
def test_只有事实时整稿问题仍挂改动句_M3():
    from ir_agent import revision
    orig = "营收同比 [[revenue.yoy@2025FY]]。\n风险可控。\n"
    out = revision._issues("营收同比增长 15%。\n风险可控。\n", catalog(), original=orig)
    assert ("S1 数字核对", "事实") in [(v.subject, v.level) for v in out]
    whole = [v for v in out if v.subject == "改动句校验"]
    assert whole and whole[0].level == "致命" and whole[0].sentences == (1,)


def test_只有事实无整稿问题_不多出致命_M3():
    from ir_agent import revision
    orig = "营收同比 [[revenue.yoy@2025FY]]。\n风险可控。\n"
    out = revision._issues("营收同比 [[revenue.yoy@2025FY]]，增长 15%。\n风险可控。\n", catalog(), original=orig)
    assert [(v.subject, v.level) for v in out] == [("S1 数字核对", "事实")]


# ── 2026-12-22：终审复用回写（一轮、自己的记录文件、提醒搭车） ──
def _remind(n, why="措辞偏强"):
    from ir_agent.review_loop import Verdict
    return Verdict("终审", "问题 2", "提醒", why, suggest="改弱", sentences=(n,))


def test_另一module用自己的文件_不清掉前一份(tmp_path):
    (tmp_path / "争议记录_研报正文.md").write_text("前一份", encoding="utf-8")
    (tmp_path / "report_loop.json").write_text("前一份", encoding="utf-8")
    w = Script("改 S3: 净利润降幅与营收降幅相当，净利润同比 [[net_profit.yoy@2025FY]]。")
    out, disputes, rounds, notes = revise_in_loop(
        catalog(), DRAFT, [ch(PASSAGE)], w, judge=Dispatch(), out=tmp_path, max_rounds=1,
        module="研报终审", loop_json="report_final_loop.json")
    assert len(rounds) == 1 and len(disputes) == 1 and len(w.prompts) == 1
    assert (tmp_path / "争议记录_研报正文.md").read_text(encoding="utf-8") == "前一份"
    assert (tmp_path / "report_loop.json").read_text(encoding="utf-8") == "前一份"
    assert (tmp_path / "争议记录_研报终审.md").exists() and (tmp_path / "report_final_loop.json").exists()
    assert "争议记录_研报终审.md" in out and any("争议记录_研报终审.md" in n for n in notes)
    assert not any("三轮" in n for n in notes) and "三轮" not in (tmp_path / "争议记录_研报终审.md").read_text(encoding="utf-8")


def test_reminders放开句子_搭同一轮改():
    w = Script(f"改 S3: {FIXED_S3}\n改 S4: 风险总体可控，但仍需跟踪。")
    out, disputes, rounds, _ = revise_in_loop(catalog(), DRAFT, [ch(PASSAGE)], w, judge=Judge(), max_rounds=1,
                                              reminders=[_remind(4)])
    assert FIXED_S3 in out and "风险总体可控，但仍需跟踪。" in out and not rounds[0].rejected
    assert "措辞偏强" in w.prompts[0]


def test_reminders没落实不成争议_也不进必答条目():
    j = Judge()
    out, disputes, rounds, _ = revise_in_loop(catalog(), DRAFT, [ch(PASSAGE)], Script("改 S3: " + FIXED_S3),
                                              judge=j, max_rounds=1, reminders=[_remind(4)])
    assert disputes == [] and "风险可控。" in out and len(rounds) == 1
    assert "[终审] 问题 2\n" not in j.prompts[0].split("**撰写者交的稿子")[0]


def test_只有reminders_不调用模型():
    w = Script("不该调用")
    assert revise_in_loop(catalog(), DRAFT, [], w, reminders=[_remind(4)])[0] == DRAFT and w.prompts == []
