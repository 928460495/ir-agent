"""公司已公布事项接进判断项：提示词、审核事实、缺理由退回、清单、存档；美股天数由人选（第二批第 2 项）。"""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from ir_agent import assume, assume_review as AR, disclosed as DI, full, models
from ir_agent.ledger import FactLedger

US = (Path(__file__).resolve().parent.parent / "us-dcf").is_dir()
AS_OF = date(2026, 12, 1)
QUOTE = "We expect full year 2026 revenue growth of 12% to 14%."
FACT = "We completed the sale of the bottling business, a 3% headwind to 2027 revenue growth."
LABELS = ["FY2026E", "FY2027E"]


def _item(i, kind=DI.GUIDE, year=2026, low=0.12, high=0.14, quote=QUOTE):
    return dict(id=i, kind=kind, year=year, span="全年", period=f"{year}全年", metric="营收增速", low=low, high=high,
                basis=DI.REPORTED, quote=quote, doc_id="d", title="8-K", date="2026-10-27", period_checked=True, as_basis=kind != DI.GUIDE)


def _d(**kw):
    return {"schema": 1, "status": "ok", "note": "", "rejected": [], "sources": [], "unit": "百万美元", "base_revenue": 1000.0,
            "items": [_item("D1"), _item("D2", "剥离或并购", 2027, -0.03, -0.03, FACT)], **kw}


TEXT = "\n".join(f"假设: {k} | 第{y}年 | {a} | {b} | {c} | 理由" for y in (1, 2)
                 for k, a, b, c in (("营收增速", "1%", "5%", "9%"), ("毛利率", "40%", "45%", "50%")))


def _a(extra="", d=None):
    a = assume.parse(TEXT + "\n" + extra, 2, us=US)
    a.labels = list(LABELS)
    a.disclosed = d if d is not None else _d()
    assume.check(a, 2, ledger=FactLedger(), body="", as_of=AS_OF)
    return a


def test_差距大没写理由_退回_写了就过():
    a = _a()
    got = [v for v in AR.code_issues(TEXT, hay="", facts=a.facts, view=a) if "已公布事项" in v.subject]
    assert len(got) == 1 and got[0].level == "致命" and "D1" in got[0].why
    b = _a("差异: D1 | 四季度有基数影响")
    assert b.gap_reasons == {"D1": "四季度有基数影响"}
    assert not [v for v in AR.code_issues(TEXT, hay="", facts=b.facts, view=b) if "已公布事项" in v.subject]


def test_别处缺一行时仍照常对照_真算不出才写没有算出():
    a = assume.parse(TEXT, 2, us=US); a.labels = list(LABELS); a.disclosed = _d()
    a.opex_rows = [assume.Row(driver="opex:研发费用率", year=1, bear=D("0.1"), base=D("0.1"), bull=D("0.1"))]
    assert assume.check(a, 2, ledger=FactLedger(), body="", as_of=AS_OF).blocking        # 费用率缺第 2 年
    assert a.disclosed_rows[0]["status"] == DI.GAP                # 首轮就点名，不必等别的问题修完再多退一轮
    b = assume.parse(TEXT.split("\n")[0], 2, us=US); b.labels = list(LABELS); b.disclosed = _d()
    assume.check(b, 2, ledger=FactLedger(), body="", as_of=AS_OF)
    assert b.disclosed_rows[0]["status"] == "中性值没有算出" and not b.disclosed_rows[0]["need_reason"]


def test_对照用锚定后的首年():
    a = assume.parse(TEXT, 2, us=US); a.labels = list(LABELS); a.disclosed = _d()
    anchor = {"fy_rev": 1130.0, "fy_cogs": 600.0, "base_rev": 1000.0, "k": 3}
    assume.check(a, 2, ledger=FactLedger(), body="", as_of=AS_OF, anchor=anchor)
    r = next(x for x in a.disclosed_rows if x["id"] == "D1")
    assert r["assumed"] == pytest.approx(0.13) and r["need_reason"] is False


def test_审核事实_清单_提示词都有对照表():
    a = _a("差异: D1 | 基数影响")
    assert "| D1 | 指引 |" in AR.facts_for_judge(a) and "基数影响" in a.describe()
    p = assume.build_prompt({"disclosed": _d()}, LABELS, "", us=US)
    assert "不能单独当依据" in p and "差异: 编号 | 理由" in p and QUOTE in p
    assert "指引只作对照" in AR.RULES


def test_没有取到时写明_不拦():
    d = _d(status="failed", note="超时", items=[])
    a = _a(d=d)
    assert "没有取到" in a.describe() and "没有取到" in AR.facts_for_judge(a)
    assert not [v for v in AR.code_issues(TEXT, hay="", facts=a.facts, view=a) if v.subject.startswith("与公司")]
    assert "没有取到" in assume.build_prompt({"disclosed": d}, LABELS, "", us=US)


def test_只抄指引原文的那一行被点名():
    t = TEXT.replace("| 第2年 | 1% | 5% | 9% | 理由", f"| 第2年 | 1% | 5% | 9% | 理由：剥离影响 「{FACT}」")
    t = t.replace("| 第1年 | 1% | 5% | 9% | 理由", f"| 第1年 | 1% | 5% | 9% | 理由：看指引 「{QUOTE}」")
    a = assume.parse(t, 2, us=US); a.labels = list(LABELS); a.disclosed = _d()
    assume.check(a, 2, ledger=FactLedger(), body="", as_of=AS_OF)
    got = [v for v in AR.code_issues(t, hay="", facts=a.facts, view=a) if "只拿指引" in v.subject]
    assert [v.sentences for v in got] == [(1,)]


def test_存档读写_旧存档没有这块不报错():
    a = _a("差异: D1 | 基数影响")
    j = json.loads(json.dumps(assume.to_json(a, code="X")))
    assert j["gap_reasons"] == {"D1": "基数影响"} and j["disclosed"]["items"][0]["id"] == "D1"
    assert j["disclosed"]["rows"][0]["status"] == DI.GAP
    b, _ = assume.from_json(j)
    assert b.gap_reasons == a.gap_reasons and b.disclosed["items"] == a.disclosed["items"]
    for k in ("gap_reasons", "disclosed", "days_adjust"):
        j.pop(k, None)
    c, _ = assume.from_json(j)
    assert c.gap_reasons == {} and c.disclosed == {} and "已公布事项" not in c.describe()


def test_采集一步_失败也返回_用小模型(tmp_path, monkeypatch):
    seen = {}

    def client(out, stage, *, role="default", model=None, **kw):
        seen.update(role=role, stage=stage)

        def ask(p):
            raise RuntimeError("额度用尽")
        return ask
    monkeypatch.setattr(full, "_client_for", client)
    r = NS(corpus=NS(docs=[NS(doc_id="d", title="8-K 业绩发布" if US else "2026年度业绩预告", published=date(2026, 10, 27),
                              text=QUOTE + " 预计2026年增长12%", channel="", tier=NS(value="company"))]), code="KO" if US else "600183")
    cal = {"rev": {"2025": 1000.0}, "periods": {"annual": ["2025"]}}
    d = full._disclosed("KO" if US else "600183", r, tmp_path, AS_OF, cal, None)
    assert d["status"] == "failed" and "额度用尽" in d["note"] and d["base_revenue"] == 1000.0
    assert seen["role"] == "disclosed" and "haiku" in models.DEFAULTS["disclosed"]


def test_研报附录带上对照_没有这块时不加():
    a = _a("差异: D1 | 基数影响")
    line, md = full._assumption_caveats(a)
    assert "基数影响" in md and "已公布事项" in line
    assert "已公布事项" not in "".join(full._assumption_caveats(_a(d={})))


@pytest.mark.parametrize("key,bad", [("gap_reasons", "基数影响"), ("gap_reasons", ["x"]), ("disclosed", "x"), ("days_adjust", "也许"),
                                     ("disclosed", {"items": [{**_item("D1"), "low": "0.12"}]}), ("disclosed", {"items": [], "rows": "x"})])
def test_手改坏了_说清是哪一项_不报程序错误(key, bad):
    if key == "days_adjust" and not US:
        pytest.skip("天数只做美股")
    j = json.loads(json.dumps(assume.to_json(_a(), code="X")))
    with pytest.raises(assume.AssumeFailed, match=key):
        assume.from_json({**j, key: bad})


@pytest.mark.skipif(not US, reason="天数只做美股")
@pytest.mark.parametrize("v,on", [(True, True), ("True", True), ("是", True), ("采用", True), (False, False), ("false", False), ("否", False), (None, False), ("", False)])
def test_天数开关的几种写法(v, on):
    j = json.loads(json.dumps(assume.to_json(_a(), code="X")))
    assert assume.from_json({**j, "days_adjust": v})[0].days_adjust is on


@pytest.mark.skipif(not US, reason="天数只做美股")
def test_天数_人选采用后首年与存档一起变():
    days = dict(prev=[87, 91, 91], cur=[93, 91, 91], prev_rem=96, cur_rem=90, show=True, diff=6, diff_rem=-6, fy_end="2026-12-31",
                growth=0.064, growth_now=0.0862, gm=0.6253, gm_now=0.625, fy_rev=1064.0, fy_cogs=398.7, est_rev=[1], est_cogs=[1], used=False)
    cal = {"interim": {"fy_rev": 1086.2, "fy_cogs": 407.3, "k": 3, "days": days, "latest_quarter": {"yoy": 0.07, "growth": 0.08}},
           "periods": {"annual": ["2025"]}, "rev": {"2025": 1000.0}, "judg": {"growth": [], "gm": []}}
    a = assume.parse(TEXT, 2, us=True); a.labels = list(LABELS)
    assume.check(a, 2, ledger=FactLedger(), body="", as_of=AS_OF, anchor=assume.anchor_from_cal(cal))
    j = json.loads(json.dumps(assume.to_json(a, code="KO")))
    assert j["days_adjust"] is False and j["year1_views"]["days"]["growth"] == 0.064
    assert "少 6 天" in a.describe() and "没有采用" in a.describe() and "少 6 天" in AR.facts_for_judge(a)
    assert assume.apply_to(cal, a)["judg"]["growth"][0] == pytest.approx(0.0862)
    j["days_adjust"] = True
    b, edits = assume.from_json(j)
    got = assume.apply_to(cal, b)
    assert got["judg"]["growth"][0] == pytest.approx(0.064) and got["interim"]["days"]["used"] is True
    assert got["judg"]["gm"][0] == pytest.approx(1 - 398.7 / 1064.0, abs=1e-6)
    assert any("天数" in x for x in edits)
    from ir_agent import dcf                        # 与引擎自己的规则是同一结果
    eng = dcf._load_for("KO")[1].adopt_days(cal["interim"])
    assert all(got["interim"][k] == eng[k] for k in ("fy_rev", "fy_cogs", "est_rev", "est_cogs"))
    assert "按天数调整" in assume.anchor_rule_text(assume.anchor_from_cal(got))
    assert cal["interim"]["fy_rev"] == 1086.2                   # 不改调用方的数据
