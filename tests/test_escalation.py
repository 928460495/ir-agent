"""升级流程与争议记录（spec 5.4、5.5）。"""
from pathlib import Path

import pytest

from ir_agent import escalation as E
from ir_agent import numcheck, review_loop as RL
from ir_agent import review_prompts as RP
from ir_agent import sentences as S
from ir_agent.methodology_review import JUDGE_TRIES, ReviewResult, Verdict

SOURCE = "出货 77 万台"


def _read(raw):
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
                    checklist=lambda v: [], code_issues=_code, rules="审核规则。",
                    kinds=("五力", "论点"), materials="资料：出货 77 万台")


class Script:
    """按调用顺序依次返回；用完沿用最后一份。"""
    def __init__(self, *outs):
        self.outs = list(outs)
        self.prompts = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        return self.outs[min(len(self.prompts), len(self.outs)) - 1]


def fv(subject, sents, kind="五力", suggest="按建议改", origin="judge", why="理由"):
    return Verdict(kind, subject, "致命", why, suggest=suggest, sentences=tuple(sents),
                   origin=origin)


def rounds_for(draft, fatal):
    out = []
    for n in (1, 2, 3):
        out.append(RL.LoopRound(n, "改 S2: x" if n > 1 else draft, draft,
                                review=ReviewResult(verdicts=list(fatal), rounds=n)))
    return out


def second(subject, first, now, kind="五力", why="理由"):
    return f"[{kind}] {subject}：原判定 {first}　修改稿 {now}　{why}"


DRAFT = "甲。乙。丙。"


def run_escalate(judge, judge2, fatal, draft=DRAFT, st=None):
    return E.escalate(judge, judge2, st or stage(), rounds_for(draft, fatal), draft, fatal)


# ---- 判定表 ----

def test_不成立_撤销致命_保留撰写者版本():
    f = [fv("买方议价", [2])]
    final, disputes = run_escalate(Script("[五力] 买方议价\n改 S2: 乙改。"),
                                   Script(second("买方议价", "不成立", "—")), f)
    assert final == DRAFT
    assert list(disputes) == []
    assert disputes.record["[五力] 买方议价"]["final"] == E.FINAL_DISMISSED


def test_成立且已解决_采用亲改稿():
    f = [fv("买方议价", [2])]
    final, disputes = run_escalate(Script("[五力] 买方议价\n改 S2: 乙改。"),
                                   Script(second("买方议价", "成立", "已解决")), f)
    assert final == "甲。乙改。丙。"
    assert list(disputes) == []
    rec = disputes.record["[五力] 买方议价"]
    assert rec["final"] == E.FINAL_RESOLVED and rec["self_edit"] == "改 S2: 乙改。"
    assert "原判定 成立" in rec["second"]


def test_成立且仍致命_交人工_不删句():
    f = [fv("买方议价", [2])]
    line = second("买方议价", "成立", "仍致命", why="改了也不对")
    final, disputes = run_escalate(Script("[五力] 买方议价\n改 S2: 乙改。"), Script(line), f)
    assert final == DRAFT                       # 原句仍在
    assert len(disputes) == 1
    d = disputes[0]
    assert (d.kind, d.item, d.sentences, d.anchor) == ("五力", "买方议价", (2,), "买方议价")
    assert d.second == line and d.self_edit == "改 S2: 乙改。"
    assert len(d.history) == 3 and "乙。" in d.history[0] and "按建议改" in d.history[0]
    assert disputes.record["[五力] 买方议价"]["final"] == E.FINAL_FATAL


def test_第二审核者漏答_视为仍致命():
    f = [fv("买方议价", [2])]
    j2 = Script("")
    final, disputes = run_escalate(Script("[五力] 买方议价\n改 S2: 乙改。"), j2, f)
    assert len(j2.prompts) == JUDGE_TRIES
    assert "上一次回答不完整" in j2.prompts[1]
    assert final == DRAFT and len(disputes) == 1
    assert disputes[0].second == E.UNANSWERED


def test_第二审核者补答后接受():
    f = [fv("买方议价", [2])]
    j2 = Script("", second("买方议价", "成立", "已解决"))
    final, disputes = run_escalate(Script("[五力] 买方议价\n改 S2: 乙改。"), j2, f)
    assert len(j2.prompts) == 2 and final == "甲。乙改。丙。" and not disputes


def test_代码致命_亲改后仍核不过_复核者说已解决也交人工():
    d = "甲。出货 ⟨78 万台⟩。丙。"
    f = [fv("数字核对", [2], kind="代码", origin="code", why="78 在资料里找不到。")]
    final, disputes = run_escalate(Script("[代码] 数字核对\n改 S2: 出货 ⟨79 万台⟩。"),
                                   Script(second("数字核对", "成立", "已解决", kind="代码")), f, draft=d)
    assert final == d
    assert [(x.kind, x.item) for x in disputes] == [("代码", "数字核对")]


def test_代码致命_亲改后核过_复核者撤销无效但已解决则采用():
    d = "甲。出货 ⟨78 万台⟩。丙。"
    f = [fv("数字核对", [2], kind="代码", origin="code", why="78 在资料里找不到。")]
    final, disputes = run_escalate(Script("[代码] 数字核对\n改 S2: 出货 ⟨77 万台⟩。"),
                                   Script(second("数字核对", "成立", "已解决", kind="代码")), f, draft=d)
    assert final == "甲。出货 ⟨77 万台⟩。丙。" and not disputes


def test_两组已解决改同一句_取最后一组_记录注明():
    f = [fv("买方议价", [2]), fv("供应商议价", [2])]
    j = Script("[五力] 买方议价\n改 S2: 乙一。\n[五力] 供应商议价\n改 S2: 乙二。")
    j2 = Script(second("买方议价", "成立", "已解决") + "\n" + second("供应商议价", "成立", "已解决"))
    final, disputes = run_escalate(j, j2, f)
    assert final == "甲。乙二。丙。" and not disputes
    for key in ("[五力] 买方议价", "[五力] 供应商议价"):
        note = disputes.record[key]["note"]
        assert "S2" in note and "供应商议价" in note


def test_已解决与不成立改同一句_只应用已解决():
    f = [fv("买方议价", [2]), fv("供应商议价", [2])]
    j = Script("[五力] 买方议价\n改 S2: 乙一。\n[五力] 供应商议价\n改 S2: 乙二。")
    j2 = Script(second("买方议价", "成立", "已解决") + "\n" + second("供应商议价", "不成立", "—"))
    final, _ = run_escalate(j, j2, f)
    assert final == "甲。乙一。丙。"


def test_合成后新出现代码致命_直接交人工():
    f = [fv("买方议价", [1])]
    j = Script("[五力] 买方议价\n改 S1: 出货 ⟨99 万台⟩。")
    j2 = Script(second("买方议价", "成立", "已解决"))
    final, disputes = run_escalate(j, j2, f)
    assert final == "出货 ⟨99 万台⟩。乙。丙。"
    assert [(d.kind, d.item, d.sentences) for d in disputes] == [("代码", "数字核对", (1,))]
    assert len(j2.prompts) == 1                      # 不再循环


def test_回到撰写者版本后仍有代码致命_交人工():
    d = "甲。出货 ⟨78 万台⟩。丙。"
    f = [fv("数字核对", [2], kind="代码", origin="code")]
    final, disputes = run_escalate(Script("[代码] 数字核对\n改 S2: 出货 ⟨77 万台⟩。"),
                                   Script(second("数字核对", "不成立", "—", kind="代码")), f, draft=d)
    assert final == d and [x.item for x in disputes] == ["数字核对"]


def test_争议句号按终稿重映射():
    f = [fv("买方议价", [3]), fv("供应商议价", [1])]
    j = Script("[五力] 买方议价\n改 S3: 丙改。\n[五力] 供应商议价\n增 S1后: 新句。")
    j2 = Script(second("买方议价", "成立", "仍致命") + "\n" + second("供应商议价", "成立", "已解决"))
    final, disputes = run_escalate(j, j2, f)
    assert final == "甲。新句。乙。丙。"
    assert disputes[0].sentences == (4,)


# ---- 亲改 ----

def test_亲改补丁不合法_重答一次():
    f = [fv("买方议价", [2])]
    j = Script("[五力] 买方议价\n改 S3: 越界。", "[五力] 买方议价\n改 S2: 乙改。")
    final, disputes = run_escalate(j, Script(second("买方议价", "成立", "已解决")), f)
    assert len(j.prompts) == 2 and "上一次的补丁不合法" in j.prompts[1]
    assert final == "甲。乙改。丙。"


def test_亲改两次都不合法_视为未亲改_交人工():
    f = [fv("买方议价", [2])]
    j = Script("[五力] 买方议价\n改 S3: 越界。")
    final, disputes = run_escalate(j, Script(second("买方议价", "成立", "已解决")), f)
    assert len(j.prompts) == 2 and final == DRAFT and len(disputes) == 1


def test_没有对应组_视为未亲改():
    f = [fv("买方议价", [2]), fv("供应商议价", [3])]
    j = Script("[五力] 买方议价\n改 S2: 乙改。")
    j2 = Script(second("买方议价", "成立", "已解决") + "\n" + second("供应商议价", "成立", "已解决"))
    final, disputes = run_escalate(j, j2, f)
    assert final == "甲。乙改。丙。"
    assert [d.item for d in disputes] == ["供应商议价"] and disputes[0].self_edit == ""


def test_亲改提示词内容():
    f = [fv("买方议价", [2], suggest="把乙改成更稳妥的说法")]
    j = Script("[五力] 买方议价\n改 S2: 乙改。")
    run_escalate(j, Script(second("买方议价", "成立", "已解决")), f)
    p = j.prompts[0]
    assert RP.SELF_EDIT in p and RP.REVIEW_NOTE in p
    assert "[S2] 乙。" in p and "把乙改成更稳妥的说法" in p and "S2" in p
    assert "增 末尾" in p


def test_亲改只能改本条目的句子():
    f = [fv("买方议价", [2])]
    j = Script("[五力] 买方议价\n改 S1: 偷改。")
    final, _ = run_escalate(j, Script(second("买方议价", "成立", "已解决")), f)
    assert final == DRAFT


def test_新增类条目亲改用增末尾():
    v = Verdict("五力", "新进入者", "致命", "缺", suggest="补一句", new=True)
    j = Script("[五力] 新进入者\n增 末尾: 补充句。")
    final, disputes = run_escalate(j, Script(second("新进入者", "成立", "已解决")), [v])
    assert final == "甲。乙。丙。补充句。" and not disputes


# ---- 第二审核者 ----

def test_第二审核者提示词独立_带资料_含亲改稿与记录():
    f = [fv("买方议价", [2])]
    j = Script("[五力] 买方议价\n改 S2: 乙改。")
    j2 = Script(second("买方议价", "成立", "已解决"))
    run_escalate(j, j2, f)
    p = j2.prompts[0]
    assert RP.SECOND_REVIEW in p and "资料：出货 77 万台" in p
    assert "[S2] 乙改。" in p                        # 含亲改
    assert "第1轮" in p and "第3轮" in p and "按建议改" in p
    assert RP.SELF_EDIT not in p                     # 不带前序对话


def test_第二审核者看到仍存在的代码问题():
    d = "甲。出货 ⟨78 万台⟩。丙。"
    f = [fv("数字核对", [2], kind="代码", origin="code")]
    j2 = Script(second("数字核对", "成立", "已解决", kind="代码"))
    run_escalate(Script("[代码] 数字核对\n改 S2: 出货 ⟨79 万台⟩。"), j2, f, draft=d)
    assert "仍存在的代码核出问题" in j2.prompts[0] and "79" in j2.prompts[0]


def test_parse_second():
    items = [("五力", "买方议价"), ("五力", "供应商议价（美国）"), ("论点", "甲")]
    raw = (second("买方议价", "成立", "仍致命", why="理由甲") + "\n"
           "- [五力] 供应商议价（美国）：原判定 不成立　修改稿 —　理由乙\n"
           "[论点] 乙：原判定 成立　修改稿 已解决　不在清单\n乱写一行")
    got = E.parse_second(raw, items)
    assert got == {("五力", "买方议价"): ("成立", "仍致命", "理由甲"),
                   ("五力", "供应商议价（美国）"): ("不成立", "—", "理由乙")}


# ---- 规则 2：无句号条目 ----

def test_补丁格式致命_不升级_不调模型():
    f = [fv("补丁格式", [], kind="代码", origin="code")]
    j, j2 = Script("x"), Script("x")
    final, disputes = run_escalate(j, j2, f)
    assert final == DRAFT and list(disputes) == []
    assert j.prompts == [] and j2.prompts == []


def test_无法读数_直接成为争议_标记在全稿末尾():
    f = [fv("读数", [], kind="代码", origin="code", why="无法读数：坏")]
    j, j2 = Script("x"), Script("x")
    final, disputes = run_escalate(j, j2, f)
    assert j.prompts == [] and j2.prompts == []
    assert len(disputes) == 1 and disputes[0].sentences == () and disputes[0].anchor == "读数"
    assert E.mark(final, disputes, "战略分析") == DRAFT + "【待人工裁决：争议记录_战略分析.md#读数】"


def test_格式致命与普通致命并存_只升级普通():
    f = [fv("补丁格式", [], kind="代码", origin="code"), fv("买方议价", [2])]
    final, disputes = run_escalate(Script("[五力] 买方议价\n改 S2: 乙改。"),
                                   Script(second("买方议价", "成立", "已解决")), f)
    assert final == "甲。乙改。丙。" and not disputes


# ---- 规则 5：锚点 ----

def test_锚点去空白标点_重名加后缀():
    f = [fv("买方 议价", [1]), fv("买方议价", [2]), fv("买方议价！", [3]), fv("供应商（美国）：A", [3])]
    j2 = Script("\n".join(second(s, "成立", "仍致命") for s in
                          ("买方 议价", "买方议价", "买方议价！", "供应商（美国）：A")))
    _, disputes = run_escalate(Script(""), j2, f)
    assert [d.anchor for d in disputes] == ["买方议价", "买方议价-2", "买方议价-3", "供应商美国A"]


# ---- 标记与记录 ----

def test_标记与争议记录(tmp_path):
    d = E.Dispute(kind="五力", item="买方议价", sentences=(2,), history=["第1轮…"],
                  self_edit="改 S2: …",
                  second="[五力] 买方议价：原判定 成立　修改稿 仍致命　理由", anchor="买方议价")
    out = E.mark("甲。乙。", [d], "战略分析")
    assert out == "甲。乙。【待人工裁决：争议记录_战略分析.md#买方议价】"
    mid = E.mark("甲。乙。丙。", [d], "战略分析")
    assert mid == "甲。乙。【待人工裁决：争议记录_战略分析.md#买方议价】丙。"
    p = E.write_record(tmp_path, "战略分析", [d], howto=E.HOWTO_QUAL)
    text = p.read_text(encoding="utf-8")
    assert p.name == "争议记录_战略分析.md" and "采用撰写者稿" in text
    assert "采用审核者亲改稿" in text and "自行修改" in text
    assert "#买方议价" in text and "第1轮…" in text and "改 S2: …" in text and "仍致命" in text


def test_同句多个争议_标记依次追加():
    a = E.Dispute("五力", "甲项", (1,), anchor="甲项")
    b = E.Dispute("五力", "乙项", (1,), anchor="乙项")
    out = E.mark("甲。乙。", [a, b], "m")
    assert out == "甲。【待人工裁决：争议记录_m.md#甲项】【待人工裁决：争议记录_m.md#乙项】乙。"


def test_unresolved_只列剩余标记(tmp_path):
    m1 = E.MARKER.format(module="战略分析", anchor="买方议价")
    m2 = E.MARKER.format(module="战略分析", anchor="供应商议价")
    f = tmp_path / "战略分析.md"
    f.write_text(f"甲。{m1}乙。{m2}", encoding="utf-8")
    assert E.unresolved([f]) == [m1, m2]
    f.write_text(f"甲。乙。{m2}", encoding="utf-8")
    assert E.unresolved([f, tmp_path / "不存在.md"]) == [m2]


# ---- fix round 1 ----
def test_前缀相同的条目_各自分组各自作答():
    f = [fv("买方议价", [1]), fv("买方议价（美国）", [2])]
    j = Script("[五力] 买方议价\n改 S1: 甲改。\n[五力] 买方议价（美国）\n改 S2: 乙改。")
    l1 = second("买方议价", "成立", "已解决", why="理由一")
    l2 = second("买方议价（美国）", "成立", "已解决", why="理由二")
    final, disputes = run_escalate(j, Script(l2 + "\n" + l1), f)
    assert final == "甲改。乙改。丙。" and list(disputes) == []
    assert disputes.record["[五力] 买方议价"]["second"] == l1
    assert disputes.record["[五力] 买方议价（美国）"]["second"] == l2


def test_前缀相同_仍致命时各记各的第二审核者行():
    f = [fv("买方议价", [1]), fv("买方议价（美国）", [2])]
    l1 = second("买方议价", "成立", "仍致命", why="理由一")
    l2 = second("买方议价（美国）", "成立", "仍致命", why="理由二")
    _, disputes = run_escalate(Script(""), Script(l1 + "\n" + l2), f)
    assert {d.item: d.second for d in disputes} == {"买方议价": l1, "买方议价（美国）": l2}


def test_代码致命被判不成立_合成后仍不过_保留完整记录():
    d = "甲。出货 ⟨78 万台⟩。丙。"
    f = [fv("数字核对", [2], kind="代码", origin="code")]
    line = second("数字核对", "不成立", "—", kind="代码", why="复核者认为不要紧")
    final, disputes = run_escalate(Script("[代码] 数字核对\n改 S2: 出货 ⟨77 万台⟩。"),
                                   Script(line), f, draft=d)
    assert final == d and len(disputes) == 1
    dp = disputes[0]
    assert len(dp.history) == 4 and "合成后代码核对" in dp.history[-1]
    assert dp.self_edit == "改 S2: 出货 ⟨77 万台⟩。" and dp.second == line
    rec = disputes.record["[代码] 数字核对"]
    assert rec["self_edit"] == "改 S2: 出货 ⟨77 万台⟩。" and rec["second"] == line
    assert rec["final"] == E.FINAL_FATAL
    assert rec["note"] == "复核判不成立，但合成后代码核对仍不过"


# ---- 复审二：升级稿读不出时，不能把仍在稿里的致命项判成已解决 ----

def test_settle_没有记录条目的致命项不改判():
    res = ReviewResult(verdicts=[
        Verdict("论点", "甲", "致命", "原话", sentences=(1,)),
        Verdict("代码", "S2 数字核对", "致命", "数字找不到", sentences=(2,), origin="code")])
    out = E.settle(res, {})
    assert [v.level for v in out.verdicts] == ["致命", "致命"]
    assert len(out.fatal()) == 2


def test_settle_只改判有解决记录的条目():
    res = ReviewResult(verdicts=[Verdict("论点", "甲", "致命", "a", sentences=(1,)),
                                 Verdict("论点", "乙", "致命", "b", sentences=(2,))])
    rec = {"[论点] 甲": {"final": E.FINAL_RESOLVED}, "[论点] 乙": {"final": E.FINAL_FATAL}}
    out = E.settle(res, rec)
    assert [(v.subject, v.level) for v in out.verdicts] == [("甲", "提醒"), ("乙", "致命")]


def test_settle_合成稿读不出时记录里的已解决不算数():
    res = ReviewResult(verdicts=[Verdict("论点", "甲", "致命", "a", sentences=(1,))])
    rec = {"[论点] 甲": {"final": E.FINAL_RESOLVED}, "合成稿读不出": "x"}
    assert E.settle(res, rec).fatal()


def test_settle_补丁格式的历史致命项_终稿读得出时按事实改判_且不撒谎():
    res = ReviewResult(verdicts=[Verdict("代码", RL.FORMAT, "致命", "补丁被拒", origin="code")])
    out = E.settle(res, {})
    assert out.verdicts[0].level == "提醒"
    assert "终稿已重新核对" not in out.verdicts[0].why and "补丁" in out.verdicts[0].why


# ---- 2026-12-13 编号与统一匹配（审核分工重整 D1、D4）----

def test_parse_second_短名唯一时认():             # ADBE-1210 第二审核者原话
    full = "AI成本率变动（AI 推理与云算力成本占营收比例的逐年变动）"
    got = E.parse_second("[取值] AI成本率变动：原判定 成立　修改稿 已解决　S57 已删去", [("取值", full)])
    assert got[("取值", full)][:2] == ("成立", "已解决")


def test_parse_second_按编号():
    got = E.parse_second("R2：原判定 不成立　修改稿 —　理由乙\n[R1] [五力] 甲：原判定 成立　修改稿 仍致命　理由甲",
                         [("五力", "甲"), ("论点", "乙")])
    assert got == {("论点", "乙"): ("不成立", "—", "理由乙"), ("五力", "甲"): ("成立", "仍致命", "理由甲")}


def test_parse_second_编号与名字不符_不认():
    assert E.parse_second("R1：[论点] 乙：原判定 成立　修改稿 已解决　x", [("五力", "甲"), ("论点", "乙")]) == {}


def test_亲改与第二审核者清单带编号_亲改分组头写编号也归组():
    f = [fv("买方议价", [2])]
    j1, j2 = Script("R1\n改 S2: 乙改。"), Script("R1：原判定 成立　修改稿 已解决　理由")
    final, disputes = run_escalate(j1, j2, f)
    assert "- [R1] [五力] 买方议价" in j1.prompts[0] and "- [R1] [五力] 买方议价" in j2.prompts[0]
    assert final == "甲。乙改。丙。" and not disputes


def test_第二审核者认不出_记未定论交人工():
    f = [fv("买方议价", [2])]
    final, disputes = run_escalate(Script("[五力] 买方议价\n改 S2: 乙改。"), Script("看不懂的回答"), f)
    assert len(disputes) == 1 and final == DRAFT
    assert disputes.record["[五力] 买方议价"]["final"] == E.FINAL_UNDECIDED


# ---- 终审 I2：亲改分组头写短名时只在同类条目里认，不能把 [依据] 的补丁归到 [取值] ----

def test_亲改分组头短名_按类别认_终审I2():
    full = "AI成本率变动（AI 推理成本）"
    items = [E._Item("取值", full, (5,), False, [], False), E._Item("依据", full, (5,), False, [], False)]
    assert E._match_header("[依据] AI成本率变动", items) is items[1]
    assert E._match_header("[取值] AI成本率变动", items) is items[0]
    groups, problems = E._split_groups("[依据] AI成本率变动\n改 S5: 甲。\n[取值] AI成本率变动\n改 S5: 乙。",
                                       items)
    assert groups[("依据", full)] == ["改 S5: 甲。"] and groups[("取值", full)] == ["改 S5: 乙。"]


def test_亲改分组头短名_同类重名不认_终审I2():
    items = [E._Item("取值", "甲（一）", (1,), False, [], False),
             E._Item("取值", "甲（二）", (2,), False, [], False)]
    assert E._match_header("[取值] 甲", items) is None


# ── 2026-12-14 审查 3.4（终审 M1）：编号加粗也能认 ──

@pytest.mark.parametrize("head, verdict", [
    ("**R1**", "**R1**：原判定 成立　修改稿 已解决　理由"),
    ("**R1：**", "**R1：** 原判定 成立　修改稿 已解决　理由"),
    ("- **[R1]**", "- **[R1]** 原判定 成立　修改稿 已解决　理由"),
])
def test_亲改分组与第二审核者认加粗编号(head, verdict):
    f = [fv("买方议价", [2])]
    final, disputes = run_escalate(Script(f"{head}\n改 S2: 乙改。"), Script(verdict), f)
    assert final == "甲。乙改。丙。" and not disputes


def test_亲改分组与第二审核者认全角星号_M4():
    f = [fv("买方议价", [2])]
    final, disputes = run_escalate(Script("＊＊R1＊＊\n改 S2: 乙改。"),
                                   Script("＊＊R1＊＊：原判定 成立　修改稿 已解决　理由"), f)
    assert final == "甲。乙改。丙。" and not disputes


def test_分组头只写条目名_同名跨类别不归组_3_10():
    full = "AI成本率变动（AI 推理成本）"
    items = [E._Item("取值", full, (5,), False, [], False), E._Item("依据", full, (5,), False, [], False)]
    assert E._match_header(f"[{full}]", items) is None
    groups, problems = E._split_groups(f"[{full}]\n改 S5: 甲。", items)
    assert not groups and problems and "无法对应条目的分组" in problems[0]
