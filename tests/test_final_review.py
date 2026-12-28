"""终审（spec 2026-12-22-model-roles-final-review）：最强模型只审一次；有致命才开一轮改稿，提醒搭车；失败不阻断产出。"""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace

import pytest

import test_assume_review as T
from ir_agent import assume_review as AR
from ir_agent import final_review as FR
from ir_agent.clients.claude_cli import ClaudeCliError
from judge_stub import Judge

IND, MARGIN = ("取值", "行业（行业需求增速）"), ("后果", "营收路径")
NEW5 = "假设: 行业 | 第2年 | 9% | 18% | 27% | 平衡点，略降 | 无数据（估计），参照行业"
NEW6 = "假设: 份额 | 第2年 | 0.1% | 0.5% | 1.1% | 扩张放缓 | 无数据（估计），参照份额"


class Fin(Judge):
    """假终审：致命、提醒都带句号与建议。"""

    def __call__(self, prompt):
        out = super().__call__(prompt).splitlines()
        for i, line in enumerate(out):
            for (k, s), sent in self.sentences.items():
                if line.startswith(f"[{k}] {s}：提醒"):
                    out[i] = line + "　句：" + ",".join(f"S{n}" for n in sent) + f"　建议：改{s}"
        return "\n".join(out)


def _go(filler, judge, final, model="opus", **kw):
    return T._run(filler, judge, final_judge=final, final_model=model, **kw)


def _base(rows):
    return {(r.driver, r.year): r.base for r in rows}


def test_没有致命_不改稿_提醒照列():
    fin = Fin({IND: "提醒", MARGIN: "提醒"}, sentences={IND: (5,), MARGIN: (1,)})
    w, j = T._Filler(T._draft()), Judge()
    a, res, rounds = _go(w, j, fin)
    assert (len(w.prompts), len(j.prompts), len(fin.prompts)) == (1, 1, 1) and len(rounds) == 1
    assert a.final.status == "done" and [v.level for v in a.final.verdicts] == ["提醒", "提醒"]
    md = FR.markdown(a.final)
    assert "行业（行业需求增速）" in md and "营收路径" in md and "没有致命项" in md
    assert FR.summary_line(a.final) == "终审（判断项，opus）：致命 0 条、提醒 2 条、待采集 0 条，详见 终审记录_判断项.md"


def test_终审提示词_带说明与前面留下的提醒_清单完整():
    fin = Fin()
    _go(T._Filler(T._draft()), Judge({IND: "提醒"}), fin)
    p = fin.prompts[0]
    assert FR.NOTE in p and "理由：取值行业（行业需求增速）" in p and "**必须逐条作答的条目**" in p


def test_有致命改一轮_提醒搭车_原审核者复查():
    fin = Fin({IND: "致命", MARGIN: "提醒"}, sentences={IND: (5,), MARGIN: (6,)})
    w, j = T._Filler(T._draft(), f"改 S5: {NEW5}\n改 S6: {NEW6}"), Judge()
    a, res, rounds = _go(w, j, fin)
    assert (len(w.prompts), len(j.prompts), len(fin.prompts)) == (2, 2, 1)
    assert "致命" in w.prompts[1] and "营收路径" in w.prompts[1]
    texts = {" | ".join(str(x) for x in r.raw) if r.raw else "" for r in a.rows}
    assert {r.base for r in a.rows if r.year == 2} >= {D("0.18"), D("0.005")}, texts
    assert res.fingerprint == AR.fingerprint(a) and [r.n for r in rounds] == [1, 2] and res.rounds == 2
    assert FR.markdown(a.final).count("（已改）") == 2


def test_提醒没落实不触发升级():
    fin = Fin({IND: "致命", MARGIN: "提醒"}, sentences={IND: (5,), MARGIN: (6,)})
    j = Judge()
    a, *_ = _go(T._Filler(T._draft(), f"改 S5: {NEW5}"), j, fin)
    md = FR.markdown(a.final)
    assert len(j.prompts) == 2 and md.count("（已改）") == 1 and md.count("（未改）") == 1


def _stuck():
    """复查仍判致命，亲改与第二审核者也没解决。"""
    from ir_agent import review_prompts as RP

    class J(Judge):
        def __call__(self, prompt):
            if prompt.startswith(RP.SECOND_REVIEW[:10]):
                return f"[{IND[0]}] {IND[1]}：原判定 成立　修改稿 未解决　仍有问题"
            if prompt.startswith(RP.SELF_EDIT[:10]):
                return f"[{IND[0]}] {IND[1]}"
            return super().__call__(prompt)
    return J({}, {IND: "致命"}, sentences={IND: (5,)})


def test_致命改后仍在_升级仍未解决则停下_不再叫终审():
    fin = Fin({IND: "致命"}, sentences={IND: (5,)})
    with pytest.raises(AR.ReviewStop) as e:
        _go(T._Filler(T._draft(), f"改 S5: {NEW5}"), _stuck(), fin)
    assert e.value.disputed and len(fin.prompts) == 1 and "终审" in str(e.value) and "三轮" not in str(e.value)
    assert e.value.final.fatal and [r.n for r in e.value.rounds] == [1, 2]


def test_原循环有争议时不跑终审():
    fin = Fin()
    j = Judge({IND: "致命"}, sentences={IND: (5,)})
    with pytest.raises(AR.ReviewStop):
        _go(T._Filler(T._draft(), f"改 S5: {NEW5}"), j, fin)
    assert fin.prompts == []


@pytest.mark.parametrize("bad,calls", [("额度", 1), ("乱码", 2)])
def test_终审撞额度或读不出_照常产出(bad, calls):
    n = []

    def fin(p):
        n.append(1)
        if bad == "额度":
            raise ClaudeCliError("额度用尽")
        return "嗯，看起来不错。"
    a, res, _ = _go(T._Filler(T._draft()), Judge(), fin)
    assert a.rows and a.final.status == "skipped" and len(n) == calls
    assert FR.summary_line(a.final).startswith("⚠ 终审（判断项，opus）未完成：")


def test_查出致命但改稿撞额度_停下交人工_不冒充通过():
    fin = Fin({IND: "致命"}, sentences={IND: (5,)})
    w = T._Filler(T._draft())

    def filler(p):
        if w.prompts:
            raise ClaudeCliError("额度用尽")
        return w(p)
    with pytest.raises(AR.ReviewStop) as e:
        _go(filler, Judge(), fin)
    assert "致命" in str(e.value) and "额度用尽" in str(e.value) and e.value.last.rows and e.value.final.fatal


def test_关闭():
    a, *_ = T._run(T._Filler(T._draft()), Judge())
    assert a.final.status == "off" and FR.summary_line(a.final) == "终审（判断项）：已关闭"


@pytest.mark.parametrize("line", ["终审（判断项，opus）：致命 0 条", "终审（研报正文）：已关闭", "⚠ 终审（判断项，opus）未完成：额度"])
def test_终审说明不渲染成未生成(line):
    from ir_agent import research
    m = research._mark(line)
    assert "未生成" not in m and (m + line).count("⚠") <= 1


# ── 走 full：产物、门③ 清单、关掉后清旧文件 ──
def _full(monkeypatch, tmp_path, final=None, model="none", filler=None, judge=None, meta=None):
    from ir_agent import dcf, full
    cal = {"meta": meta or {}, "periods": {"annual": ["2025"], "proj": T.LABELS}, "rev": {"2025": 200.0},
           "judg": {**T.JUDG, "gm": [0.2647, 0.2647], "growth": [0.1, 0.1]}}
    monkeypatch.setattr(dcf, "calibrate_only", lambda *a, **k: cal)
    w, j = filler or T._Filler(T._draft()), judge or Judge()

    def client(p):
        return j(p) if "**必须逐条作答的条目**" in p or p.startswith(("你是第二审核者", "下列你判为致命")) else w(p)
    r = SimpleNamespace(ledger=T._ledger(), period="2025FY", as_of=T.AS_OF, corpus=None)
    arts, notes = {}, []
    err = full._propose_assumptions("600183", r, T.BODY, {}, T.AS_OF, tmp_path, client, arts, decomps=T.MODEL,
                                    final_judge=final, final_model=model, notes=notes)
    return arts, notes, err


def test_门三清单与产物(monkeypatch, tmp_path):
    fin = Fin({IND: "提醒"}, sentences={IND: (5,)})
    arts, notes, err = _full(monkeypatch, tmp_path, fin, "opus")
    line = "终审（判断项，opus）：致命 0 条、提醒 1 条、待采集 0 条，详见 终审记录_判断项.md"
    md = (tmp_path / "assumptions.md").read_text(encoding="utf-8")
    assert line in md and "理由：取值行业（行业需求增速）" in md and line in notes
    rec = tmp_path / "终审记录_判断项.md"
    assert rec.exists() and str(rec) in arts.values()
    d = json.loads((tmp_path / "assumptions_loop.json").read_text(encoding="utf-8"))
    assert d["final"]["model"] == "opus" and len(d["final"]["verdicts"]) == 1 and d["rounds"]
    _, notes, _ = _full(monkeypatch, tmp_path)
    assert not rec.exists() and "终审（判断项）：已关闭" in notes


def test_停下时也写终审记录与争议记录(monkeypatch, tmp_path):
    fin = Fin({IND: "致命"}, sentences={IND: (5,)})
    arts, notes, err = _full(monkeypatch, tmp_path, fin, "opus", T._Filler(T._draft(), f"改 S5: {NEW5}"), _stuck())
    assert "争议记录" in err and (tmp_path / "终审记录_判断项.md").exists()
    assert not (tmp_path / "assumptions.json").exists()
    assert "三轮" not in (tmp_path / "争议记录_DCF判断项.md").read_text(encoding="utf-8")


@pytest.mark.real_finals
@pytest.mark.parametrize("choice,want", [(None, "opus"), ("final_judgment=none", None), ("final_judgment=sonnet", "sonnet")])
def test_阶段三按角色建终审客户端_花费计入(monkeypatch, tmp_path, choice, want):
    from ir_agent import full, models
    made = []
    monkeypatch.setattr(full, "make_client", lambda **kw: made.append((kw["stage"], kw["model"])) or SimpleNamespace(total_cost_usd=1.0))
    c, m = full._final_client(tmp_path, "assume-final", "final_judgment", models.parse(None, [choice] if choice else []))
    assert (made == [("assume-final", want)] and m == want) if want else (c is None and made == [] and m == "none")


# ══ 研报终审 ══
import test_revision as TR  # noqa: E402

REAL = """[问题 1] 提醒　句：S104
原文：这也意味着它对利润率回落极为敏感，没有杠杆缓冲之外的缓冲。
依据：正文 S180「本司经营杠杆 [[company.dol@2026FY]] 低于行业中位，放大效应较弱」。
理由与建议：这句的因果说反了。按杜邦拆解，权益乘数低时，ROE 随净利率同比例变动。

[问题 5] 提醒　句：S213（关联 S132）
原文：- 不取 DCF 乐观档与蒙特卡洛高端，因其依赖需求路径的单边假设。
依据：
- 正文 S189「这里的波动取自公司历史波动，不是门③ 批准的悲观／乐观三档」。
- S211「蒙特卡洛取自公司历史波动，不含对周期高位利润率收敛的判断」。
理由与建议：有两处问题。
- 蒙特卡洛高端来自历史波动和右偏分布，不来自「需求路径的单边假设」，与 S189、S211 自相矛盾。
建议把高端的排除理由改为「分布右偏，高分位受右尾驱动，不代表典型结果」。
"""


def _long():
    s = [f"第 {i} 句。" for i in range(1, 220)]
    s[103] = "这也意味着它对利润率回落极为敏感，没有杠杆缓冲之外的缓冲。"
    s[212] = "- 不取 DCF 乐观档与蒙特卡洛高端，因其依赖需求路径的单边假设。"
    return "\n".join(s)


def test_解析真实回答():
    a, b = FR.parse_report(REAL, _long())
    assert (a.level, a.sentences, b.level, b.sentences) == ("提醒", (104,), "提醒", (213,))
    assert a.passage.startswith("这也意味着") and "S180" in a.why and "因果说反了" in a.why
    assert "右尾驱动" in b.why and "S211" in b.why and "[问题" not in a.why


def test_未见实质问题是空列表_乱码与缺级别是None():
    assert FR.parse_report("未见实质问题。", "甲。") == []
    assert FR.parse_report("看起来不错", "甲。") is None and FR.parse_report("", "甲。") is None
    assert FR.parse_report("[问题 1] 句：S1\n原文：甲。", "甲。") is None


@pytest.mark.parametrize("head,passage,want", [
    ("句：S9999", "丙很好", (3,)),          # 越界 → 按原文
    ("", "丙很好", (3,)),                   # 没给 → 按原文
    ("句：S1", "丙很好", (3,)),             # 句号与原文对不上 → 信原文，不改错句子
    ("句：S2", "乙……后略", (2,)),           # 原文带省略对不上 → 信句号
    ("句：S9999", "稿里没有这句", ()),
])
def test_句号越界或对不上按原文定位(head, passage, want):
    v, = FR.parse_report(f"**[问题 1]** 致命　{head}\n原文：{passage}\n依据：略\n理由与建议：略", "甲很好。乙很好。丙很好。")
    assert v.sentences == want


def _finding(n, level, sent, passage, why="理由甲"):
    return f"[问题 {n}] {level}　句：S{sent}\n原文：{passage}\n依据：某材料\n理由与建议：{why}\n"


FATAL = _finding(1, "致命", 3, TR.PASSAGE, "方向反了")
REMIND = _finding(2, "提醒", 4, "风险可控。", "说轻了")


def _step(tmp_path, final, *, judge=None, patch=None, body=TR.DRAFT, resume=None, save=None, model="opus"):
    return FR.report_step(TR.catalog(), body, final=final, model=model, judge=(j := judge or Judge()), writer=patch or j,
                          materials="M-PACK", facts="F-CAT", handled=["旧挑战原句"], out=tmp_path,
                          resume=resume if resume is not None else {}, save_step=save)


def test_研报_提示词结构():
    fin = TR.Script("未见实质问题。")
    _step(None, fin)
    p = fin.prompts[0]
    order = [p.index(x) for x in ("M-PACK", "本轮为内部研究评审", "你的角色是**终审**", "F-CAT", "旧挑战原句", "[S1]")]
    assert order == sorted(order) and len(fin.prompts) == 1


def test_研报_只有提醒_不改稿不复查(tmp_path):
    j, w = Judge(), TR.Script("不该调用")
    body, rec = _step(tmp_path, TR.Script(REMIND), judge=j, patch=w)
    assert body == TR.DRAFT and j.prompts == [] and w.prompts == []
    md = FR.markdown(rec)
    assert "说轻了" in md and "风险可控。" in md and "没有致命项" in md
    assert FR.summary_line(rec) == "终审（研报正文，opus）：致命 0 条、提醒 1 条、待采集 0 条，详见 终审记录_研报正文.md"


def test_研报_有致命时提醒搭同一轮改(tmp_path):
    fin, j = TR.Script(FATAL + "\n" + REMIND), Judge()
    w = TR.Script(f"改 S3: {TR.FIXED_S3}\n改 S4: 风险总体可控，但需跟踪。")
    body, rec = _step(tmp_path, fin, judge=j, patch=w)
    assert (len(fin.prompts), len(w.prompts), len(j.prompts)) == (1, 1, 1)
    assert "方向反了" in w.prompts[0] and "说轻了" in w.prompts[0]
    assert TR.FIXED_S3 in body and "风险总体可控" in body and rec.fixed == [True, True]
    assert not (tmp_path / "争议记录_研报终审.md").exists()


def test_研报_提醒没落实不算争议(tmp_path):
    body, rec = _step(tmp_path, TR.Script(FATAL + "\n" + REMIND), patch=TR.Script("改 S3: " + TR.FIXED_S3))
    assert rec.fixed == [True, False] and rec.disputes == 0 and "待人工裁决" not in body


class _Stuck(TR.Dispatch):
    pass


def test_研报_改后仍有争议_写自己的记录_不动回写的(tmp_path):
    for n in ("争议记录_研报正文.md", "report_loop.json"):
        (tmp_path / n).write_text("回写的", encoding="utf-8")
    w = TR.Script("改 S3: 净利润降幅略有不同，净利润同比 [[net_profit.yoy@2025FY]]。")
    fin = TR.Script(FATAL)
    body, rec = _step(tmp_path, fin, judge=_Stuck(), patch=w)
    assert (tmp_path / "争议记录_研报终审.md").exists() and "争议记录_研报终审.md" in body and rec.disputes == 1
    assert {(tmp_path / n).read_text(encoding="utf-8") for n in ("争议记录_研报正文.md", "report_loop.json")} == {"回写的"}
    assert "1 项改后仍有争议" in FR.summary_line(rec) and len(fin.prompts) == 1


def test_研报_致命定位不到_不改稿_写明(tmp_path):
    w = TR.Script("不该调用")
    body, rec = _step(tmp_path, TR.Script(_finding(1, "致命", 999, "稿里没有这句")), patch=w)
    assert w.prompts == [] and "无法定位原句" in rec.note and "无法定位原句" in FR.markdown(rec)
    assert body.startswith(TR.DRAFT.rstrip()) and "争议记录_研报终审.md" in body      # 标记在全稿末尾，一句没改
    assert (tmp_path / "争议记录_研报终审.md").exists() and FR.summary_line(rec).startswith("⚠ 终审")


def test_研报_读不出补答一次_仍读不出跳过(tmp_path):
    fin = TR.Script("嗯", "还是嗯")
    body, rec = _step(tmp_path, fin)
    assert body == TR.DRAFT and rec.status == "skipped" and len(fin.prompts) == 2 and "格式" in fin.prompts[1][-200:]


def test_研报_改稿与复查可以是同一个客户端():
    j = Judge()
    seen = []

    def both(p):
        seen.append(p)
        return j(p) if "**必须逐条作答的条目**" in p else "改 S3: " + TR.FIXED_S3
    body, _ = FR.report_step(TR.catalog(), TR.DRAFT, final=TR.Script(FATAL), model="opus", judge=both, writer=both,
                             materials="", facts="", handled=[], out=None, resume={}, save_step=None)
    assert TR.FIXED_S3 in body and len(seen) == 2


# ══ 代码终审 2026-12-22 的修复 ══
@pytest.mark.parametrize("reply", ["已修改。", "改 S6: " + NEW6])
def test_I1_判断项_致命句没动_复查放行也停下(reply):
    """复查者正是先前放过它的那个模型：句子一字未动，它判「通过」不算数。"""
    fin = Fin({IND: "致命", MARGIN: "提醒"}, sentences={IND: (5,), MARGIN: (6,)})
    with pytest.raises(AR.ReviewStop) as e:
        _go(T._Filler(T._draft(), reply), Judge(), fin)
    assert not e.value.disputed and "没有落实" in str(e.value) and e.value.last.rows
    assert FR.summary_line(e.value.final).startswith("⚠ 终审") and "1 条致命没有改" in FR.summary_line(e.value.final)


def test_I1_第二审核者撤销的致命不算没改():
    from ir_agent import review_prompts as RP

    class J(Judge):
        def __call__(self, prompt):
            if prompt.startswith(RP.SECOND_REVIEW[:10]):
                return f"[{IND[0]}] {IND[1]}：原判定 不成立　修改稿 —　原稿有据"
            if prompt.startswith(RP.SELF_EDIT[:10]):
                return f"[{IND[0]}] {IND[1]}"
            return super().__call__(prompt)
    fin = Fin({IND: "致命"}, sentences={IND: (5,)})
    a, *_ = _go(T._Filler(T._draft(), "没有要改的"), J({}, {IND: "致命"}, sentences={IND: (5,)}), fin)
    assert a.final.unresolved == [] and "⚠" not in FR.summary_line(a.final)


def test_I1_研报_致命句没动_加标记写争议记录(tmp_path):
    body, rec = _step(tmp_path, TR.Script(FATAL), patch=TR.Script("已按意见修改。"))
    assert rec.unresolved and "争议记录_研报终审.md" in body.split("风险可控")[0]       # 标记挂在那一句上
    text = (tmp_path / "争议记录_研报终审.md").read_text(encoding="utf-8")
    assert "方向反了" in text and "问题 1" in text
    assert FR.summary_line(rec).startswith("⚠ 终审") and "1 条致命没有改" in FR.summary_line(rec)


def test_改没改按出现次数算_短句在别处重复不误判():
    from ir_agent.methodology_review import Verdict
    rec = FR.Record(FR.REPORT, "opus", verdicts=[Verdict("终审", "问题 1", "致命", "x", sentences=(1,))])
    rec.mark_fixed("依据同上。甲。依据同上。", "依据改了。甲。依据同上。")
    assert rec.fixed == [True]


def test_I2_致命没指出句子_不整稿重写_停下交人工():
    fin = Judge({IND: "致命"})                                   # 两次都漏写「句：」
    w = T._Filler(T._draft(), "不该调用")
    with pytest.raises(AR.ReviewStop) as e:
        _go(w, Judge(), fin)
    assert len(w.prompts) == 1 and "没有指出" in e.value.final.note and e.value.final.fatal


@pytest.mark.parametrize("raw,want", [
    ("【问题 1】致命　句：S2\n原文：乙。\n依据：略\n理由与建议：错\n\n其余部分未见实质问题。", [("致命", (2,))]),
    ("**问题 1** 致命　句：S2\n原文：乙。\n依据：略\n理由与建议：错。其余未见实质问题。", [("致命", (2,))]),
    ("有一处致命：乙说反了。其余未见实质问题。", None),
    ("**未见实质问题。**", []),
    ("[问题 1] 提醒（未到致命）　句：S1\n原文：甲。\n依据：略\n理由与建议：略", [("提醒", (1,))]),
])
def test_I3_M4_格式稍偏不能当成没有问题(raw, want):
    got = FR.parse_report(raw, "甲。乙。")
    assert (got if got is None else [(v.level, v.sentences) for v in got]) == want


def test_I4_终审改稿后_前面循环的升级披露还在_轮数写对(monkeypatch, tmp_path):
    from ir_agent import review_prompts as RP

    class J(Judge):
        def __call__(self, p):
            if p.startswith(RP.SECOND_REVIEW[:10]):
                k = MARGIN if f"[{MARGIN[0]}] {MARGIN[1]}" in p.split("**")[-1] or "营收路径" in p and self.late else IND
                return f"[{k[0]}] {k[1]}：原判定 成立　修改稿 已解决　好了"
            if p.startswith(RP.SELF_EDIT[:10]):
                return (f"[{MARGIN[0]}] {MARGIN[1]}\n改 S6: {NEW6}" if self.late else f"[{IND[0]}] {IND[1]}\n改 S5: {NEW5}")
            return super().__call__(p)

        @property
        def late(self):
            return len(self.prompts) >= 4
    j = J({IND: "致命"}, {IND: "致命"}, {IND: "致命"}, {MARGIN: "致命"}, sentences={IND: (5,), MARGIN: (6,)})
    w = T._Filler(T._draft(), "改 S5: " + NEW5.replace("9%", "8%"), "改 S5: " + NEW5.replace("9%", "7%"),
                  "改 S6: " + NEW6.replace("0.1%", "0.15%"))
    fin = Fin({MARGIN: "致命"}, sentences={MARGIN: (6,)})
    _full(monkeypatch, tmp_path, fin, "opus", w, j)
    for f in ("assumptions.md", "assumptions_rounds.md"):
        md = (tmp_path / f).read_text(encoding="utf-8")
        assert "升级处理（三轮后仍致命" in md and "升级处理（一轮后仍致命" in md, f


def test_M1_提醒不列在致命标题下():
    fin = Fin({IND: "致命", MARGIN: "提醒"}, sentences={IND: (5,), MARGIN: (6,)})
    j = Judge()
    _go(T._Filler(T._draft(), f"改 S5: {NEW5}"), j, fin)
    p = j.prompts[1]
    a, b = p.index("**调用方交给撰写者的致命项"), p.index("**搭这一轮一起改的提醒")
    assert a < b and "营收路径" not in p[a:b] and "没落实不判致命" in p[b:b + 80]


def test_M3_没答全的条数写进摘要():
    fin = Judge(skip=[IND])
    a, *_ = _go(T._Filler(T._draft()), Judge(), fin)
    s = FR.summary_line(a.final)
    assert a.final.status == "done" and "未作答 1 条" in s and s.startswith("⚠ 终审")


# ══ 分章写作：没有致命时，指得出句子的提醒也改一轮（2026-12-28 可口可乐对比试跑：十六条提醒一条没改）══
MILD = "风险总体可控，但投入成本要跟踪。"


def _mild(tmp_path, *, reply=f"改 S4: {MILD}", check="S4: 保留", final=REMIND, **kw):
    w, j = TR.Script(reply), TR.Script(check)
    body, rec = FR.report_step(TR.catalog(), TR.DRAFT, final=TR.Script(final), model="opus", judge=j, writer=w, materials="M-PACK", facts="F-CAT",
                               handled=[], out=tmp_path, resume=kw.pop("resume", {}), save_step=kw.pop("save", None), fix_reminders=True)
    return body, rec, w, j


def test_提醒改稿_改一次核对一次(tmp_path):
    body, rec, w, j = _mild(tmp_path)
    assert MILD in body and body.replace(MILD, "风险可控。") == TR.DRAFT and (len(w.prompts), len(j.prompts)) == (1, 1)
    assert "说轻了" in w.prompts[0] and "可以改的句子**：S4" in w.prompts[0] and "改后：" + MILD in j.prompts[0]
    assert rec.fixed == [True] and rec.disputes == 0 and rec.unresolved == [] and "待人工裁决" not in body
    md = FR.markdown(rec)
    assert "（已改）" in md and "没有致命项" in md and "没有另开" not in md


@pytest.mark.parametrize("reply, check", [
    (f"改 S4: {MILD}", "S4: 退回 加了没有依据的内容"), (f"改 S4: {MILD}", "看不懂的回答"), ("改 S4: 风险可控，概率为 35%。", "S4: 保留"),
    ("改 S2: 改了没被点名的句子。", "S2: 保留"), ("无需改动", "")])
def test_提醒改稿_退回或不合格的恢复原句(tmp_path, reply, check):
    body, rec, _, _ = _mild(tmp_path, reply=reply, check=check)
    assert body == TR.DRAFT and rec.fixed == [False] and rec.note and "（未改）" in FR.markdown(rec)


def test_提醒改稿_额度用完保留正文_续跑再改(tmp_path):
    saved = {}

    def boom(p):
        raise ClaudeCliError("额度用完")
    kw = dict(final=TR.Script(REMIND), model="opus", judge=boom, writer=boom, materials="", facts="", handled=[], out=tmp_path,
              resume={"revised": {}}, save_step=lambda k, v: saved.update({k: v}), fix_reminders=True)
    body, rec = FR.report_step(TR.catalog(), TR.DRAFT, **kw)
    assert body == TR.DRAFT and "没完成" in rec.note and list(saved) == ["final"]


def test_提醒改稿_做完存档_续跑不再调用(tmp_path):
    saved = {}
    a, *_ = _mild(tmp_path, resume={"revised": {}}, save=lambda k, v: saved.update({k: v}))
    assert FR.valid_ck("final_revised", saved["final_revised"])
    b, rec, w, j = _mild(tmp_path, resume={"revised": {}, **saved})
    assert a == b and rec.fixed == [True] and not w.prompts and not j.prompts


def test_有致命时照旧走审核循环_提醒搭车(tmp_path):
    fin, j = TR.Script(FATAL + "\n" + REMIND), Judge()
    w = TR.Script(f"改 S3: {TR.FIXED_S3}\n改 S4: {MILD}")
    body, rec = FR.report_step(TR.catalog(), TR.DRAFT, final=fin, model="opus", judge=j, writer=w, materials="M", facts="F", handled=[],
                               out=tmp_path, resume={}, save_step=None, fix_reminders=True)
    assert TR.FIXED_S3 in body and MILD in body and rec.fixed == [True, True] and len(w.prompts) == 1
