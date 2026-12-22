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
def _full(monkeypatch, tmp_path, final=None, model="none", filler=None, judge=None):
    from ir_agent import dcf, full
    cal = {"periods": {"annual": ["2025"], "proj": T.LABELS}, "rev": {"2025": 200.0},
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
