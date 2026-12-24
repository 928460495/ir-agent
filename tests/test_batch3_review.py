"""第三批独立检查（2026-12-24）查实的问题，一条一测。"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from ir_agent import fieldview, full, handoff as H, moat_evidence as ME, opex_judg as OJ, peer_match as PM, qual_review as Q, strategy
from test_moat_evidence import AS_OF, NEW, _flat, _led
from test_peer_match import ME as TARGET, PEERS, RAW


def _match(tmp_path, own, ask=None, year="年报1"):
    r = NS(store=NS(root=tmp_path / "snap"), annual_url=year, period="2025FY", peer_file=tmp_path / own / PM.FILE)
    if ask:
        r.ask_peers = ask
    return full._match_peers("600183", r, lambda: (TARGET, PEERS))


# 1
def test_别的研报归过类_没归过类的旧存档不变(tmp_path):
    assert _match(tmp_path, "新", lambda p: RAW).ok
    assert _match(tmp_path, "新").ok                       # 后面各步读自己目录里的
    assert _match(tmp_path, "旧") is None
    assert _match(tmp_path, "又一份", lambda p: 1 / 0).ok      # 同一年报：用共享的结果，不再问


# 2
def test_一次答坏_下次重跑第一步再问(tmp_path):
    assert not _match(tmp_path, "甲", lambda p: "抱歉，我先看一下资料。").ok
    assert not _match(tmp_path, "甲").ok                    # 后面各步与第一步说法一致
    assert _match(tmp_path, "甲", lambda p: RAW).ok and _match(tmp_path, "甲").ok


# 4
@pytest.mark.parametrize("d", [{"handoff_replies": {"M1a2b": "采用"}}, {"handoff": {"items": [{"id": "M1"}]}}])
def test_交接表写坏了_关口与pending说法一致(tmp_path, d):
    from ir_agent import rulings
    (tmp_path / full.ASSUMPTIONS_JSON).write_text(json.dumps(d), encoding="utf-8")
    got = rulings.pending(tmp_path)
    assert len(got) == 1 and got[0]["why"]


# 5
def test_显示名换回内部名():
    new = OJ.SHOWN[OJ.ROIC_PREMIUM]
    assert OJ.internal(f"**{new}") .startswith(OJ.ROIC_PREMIUM) and OJ.internal("稳态毛利率") == "稳态毛利率"
    from ir_agent import unit_checks as U
    assert U._row_key(new, None) == OJ.ROIC_PREMIUM


# 6、7
def _why(years, **kw):
    return {r["period"][:4]: r["why"] for r in ME.build(_led(years, **kw), AS_OF, wacc=.08)["rows"]}


def test_实际税率不正常的年份不作依据_亏损年份不剔除():
    led = _flat(5)
    from ir_agent.ledger import Fact, Method
    from datetime import date
    from decimal import Decimal as D
    for y, tax in ((2023, "16"), (2024, "-8")):
        led._facts.pop(("income_tax", f"{y}FY"), None)
        led.put(Fact(key="income_tax", value=D(tax), unit="USD", period=f"{y}FY", as_of=date(y + 1, 2, 1), source_id="t2",
                     method=Method.REPORTED, currency="USD"))
    got = {r["period"][:4]: r["why"] for r in ME.build(led, AS_OF, wacc=.08)["rows"]}
    assert "80%" in got["2023"] and "-40%" in got["2024"] and not got["2022"] and not got["2025"]
    loss = {y: (100, .5, -5, 80, 40, 20) for y in range(2020, 2026)}
    assert not any(_why(loss).values())


def test_债务连缺几年_都不作依据_恢复那年照用():
    ok, bad = (100, .5, 20, 57, 60, 20), (100, .5, 20, 57, 0, 20)
    got = _why({**{y: ok for y in range(2016, 2019)}, **{y: bad for y in range(2019, 2024)}, 2024: ok, 2025: ok})
    assert all(got[str(y)] for y in range(2019, 2024)) and not got["2024"] and not got["2025"] and not got["2018"]


def test_资本真的上了一个台阶_只标当年():
    a, b = (100, .5, 20, 80, 0, 20), (100, .5, 20, 180, 0, 20)
    got = _why({**{y: a for y in range(2018, 2021)}, **{y: b for y in range(2021, 2026)}})
    assert got["2021"] and not any(got[str(y)] for y in (2020, 2022, 2025))


def test_融资时顺便还清负债_不算负债消失():
    a, b = (100, .5, 20, 40, 20, 10), (100, .5, 20, 130, 0, 10)
    got = _why({**{y: a for y in range(2018, 2021)}, **{y: b for y in range(2021, 2026)}})
    assert got["2021"] and not got["2022"] and not got["2025"]


# 8
@pytest.mark.parametrize("text, want", [("第2-3年各+1个百分点", 1), ("约 1-2 个百分点", 0), ("由55%-56%升到57%", 0), ("-1 个百分点", -1),
                                        ("第2年 −0.5 个百分点", -1), ("降低 1 个百分点", -1), ("提高了约 2 个百分点", 1), ("", 0)])
def test_回应的方向(text, want):
    assert H._sign(text) == want


# 9
def test_标的没有市值_先送市值大的():
    from decimal import Decimal as D
    from ir_agent.comparables import Sized
    ps = [Sized(f"P{i:02d}", f"P{i:02d}", D(i)) for i in range(1, 41)]
    me = Sized("ME", "me", D(0))
    assert [s.code for s in PM.by_distance(me, [me, *ps])][:3] == ["P40", "P39", "P38"]


# 10
@pytest.mark.parametrize("cell, want", [("略减弱", "减弱"), ("不变（近年稳定）", "不变"), ("**加强**", "加强"), ("—", "")])
def test_趋势带修饰也认(cell, want):
    line = NEW.replace("| 减弱 |", f"| {cell} |")
    m = strategy.parse(line).moats[0]
    assert m.trend == want and m.years == "约十年" and "**能维持多少年**：约十年" in fieldview.layout("strategy", line, None)


def test_旧依据里有空格子_仍按旧写法读():
    line = "护城河: 无形资产 | 宽 | 毛利率 | | 91% | 90% | 89%"
    assert strategy.parse(line).moats[0].years == ""


# 11、12、13
def test_只写交接无_仍退回一次():
    from ir_agent import macro_view as MV
    assert Q.ask_handoff()("交接：无", MV.parse("交接：无"))


def test_理由只写横线_不算写了():
    r = H.clean_replies({"M1": {"decision": "采用", "reason": "—"}})
    assert H._lack(r["M1"]) == "没写理由"


def test_写了回应以后对照表跟着更新(tmp_path):
    p = tmp_path / "assumptions.json"
    it = {"id": "M1a2b", "module": "宏观", "title": "甲", "target": "销量", "years": "第2年", "way": "降低", "size": "无法量化：x", "basis": "",
          "need_reply": True}
    d = {"handoff": {**H.block([it]), "rows": H.rows(H.block([it]), {})}, H.KEY: {}}
    p.write_text(json.dumps(d), encoding="utf-8")
    before = p.read_bytes()
    assert H.save_synced(p, [it])[0] and p.read_bytes() == before        # 没变不写
    d[H.KEY] = {"M1a2b": {"decision": "不采用", "reason": "已在基数里"}}
    p.write_text(json.dumps(d), encoding="utf-8")
    assert H.save_synced(p, [it])[0] == []
    assert json.loads(p.read_text(encoding="utf-8"))["handoff"]["rows"][0]["lack"] == ""


# 15
def test_毛利率历史缺一年_按年份对齐():
    h = {"years": ["2020A", "2021A", "2022A"], "销售费用率": [.1, .2, .3], "管理费用率": [0, 0, 0], "研发费用率": [0, 0, 0]}
    got = ME._om_hist({"opex_hist": h, "gm_hist": [.5, .6, .9], "gm_years": ["2020A", "2022A", "2026中报"]}, "cn")
    assert [(round(v, 4), y) for v, y in got] == [(.4, "2020A"), (.3, "2022A")]


# 3、14（只有美股有 10-K 正文）
_US = (Path(__file__).resolve().parent.parent / "us-dcf").is_dir()


@pytest.mark.skipif(not _US, reason="A 股没有 10-K 正文")
@pytest.mark.parametrize("s, none", [
    ("No customer other than Walmart accounted for more than 10% of our net sales in 2025.", False),
    ("In fiscal 2025, no single customer, except McKesson, accounted for 10% or more of total revenue.", False),
    ("No customer accounted for more than 10% of accounts receivable, while Walmart represented 25% of net sales in 2025.", False),
    ("Other than Walmart, no customer represented more than 10% of sales.", False),
    ("No customer in our Bottling segment accounted for more than 10% of its revenues.", False),
    ("No customer accounted for more than 10% of net revenue in fiscal 2025.", True),
    ("No single customer accounted for 10% or more of revenue or accounts receivable in 2025.", True)])
def test_没有大客户_只认说整家公司的(s, none):
    from ir_agent.sources import concentration as C
    c = C.add_passages(C.Concentration(), s, 2025)
    assert ("客户" in c.none) is none and c.passages == [s]


@pytest.mark.skipif(not _US, reason="A 股没有 10-K 正文")
def test_一月结束的财年_公司叫作上一年_句子留下():
    from ir_agent.sources import concentration as C
    s = "One customer accounted for 14% of net revenue in fiscal 2025 and more than 10% in fiscal 2024."
    assert C.add_passages(C.Concentration(), s, 2026, early=True).passages == [s]
    assert C.add_passages(C.Concentration(), s, 2026).passages == []
    assert C.add_passages(C.Concentration(), "No customer accounted for 10% of revenue in 2025.", 2026, early=True).none == []


# ── 副本试跑（2026-12-24）后改的四处 ─────────────────────────────

def _gap(metric="毛利率", then=(.40, .40), now=(.40, .40), years=(2026, 2027), year=2027, key=None):
    from ir_agent import disclosed as DI
    key = key or ("gm" if metric == "毛利率" else "growth")
    path = lambda v: {"years": list(years), "gm": [.4, .4], "growth": [.05, .05], key: list(v)}
    d = {"items": [{"id": "D1", "metric": metric, "year": year}]}
    return DI.touched({"id": "D1", "metric": "毛利率" if metric == "毛利率" else "营收增速", "period": f"{year}全年"}, d, path(then), path(now))


def test_差距理由_连带的极小变化不算改到():
    assert not _gap(now=(.40, .400004)) and not _gap(now=(.40, .4004))
    assert _gap(now=(.40, .4005)) and _gap(now=(.40, .3995)) and _gap(now=(.40, .42))      # 正好 0.05 个百分点就算
    assert not _gap(now=(.45, .40))                                                        # 别的年份
    assert not _gap("营收增速", (.05, .05), (.05, .0504)) and _gap("营收增速", (.05, .05), (.05, .0506))
    assert _gap("营收", (.05, .05), (.06, .05)) and not _gap("营收", (.05, .05), (.0501, .05))   # 金额由前面几年累乘


def _row(years, reply_years, target="销量", decision="采用"):
    it = {"id": "M1a2b", "module": "宏观", "title": "甲", "target": target, "years": years, "way": "降低", "size": "无法量化：x", "basis": "",
          "need_reply": True}
    return H.rows(H.block([it]), {"M1a2b": {"decision": decision, "reason": "已下调", "factor": "销量", "years": reply_years, "effect": ""}}, ["销量"])[0]


def test_回应没写年份_就用结论自己的年份():
    r = _row("第2-3年", "")
    assert r["hints"] == [] and r["reply_years"] == "第2-3年"
    assert _row("第2-3年", "第4年")["reply_years"] == "第4年"
    assert _row("", "")["hints"] == ["没写清哪几年"] and _row("第2年", "以后")["hints"] == ["没写清哪几年"]
    assert _row("第2年", "", decision="不采用")["reply_years"] == ""


def test_默认的年份也用来查同一处算了两遍():
    its = [{"id": i, "module": "宏观", "title": i, "target": "销量", "years": "第2年", "way": "降低", "size": "无法量化：x", "basis": "",
            "need_reply": True} for i in ("M1a2b", "M3c4d")]
    say = {"decision": "采用", "reason": "已下调", "factor": "销量", "years": "", "effect": ""}
    got = H.rows(H.block(its), {i["id"]: say for i in its}, ["销量"])
    assert any("算了两遍" in h for h in got[1]["hints"])


def test_结论改了又改回去_作废的旧回应有标题(tmp_path):
    a = {"id": "M1a2b", "module": "宏观", "title": "甲", "target": "销量", "years": "第2年", "way": "降低", "size": "无法量化：x", "basis": "",
         "need_reply": True}
    said = {"decision": "不采用", "reason": "已在基数里"}
    now = lambda replies: H.sync(H.block([a]), H.clean_replies(replies), [a])[0]["stale"]
    old = now({"S9f8e": said})[0]                                       # 改过的结论只在网页上回应过，表里没存下
    assert old["title"] and old["module"] == "战略"
    kept = now({"S9f8e": {**said, "title": "乙", "module": "战略"}})[0]    # 回应里带着标题的，用它
    assert (kept["title"], kept["module"]) == ("乙", "战略")
    again = H.sync({**H.block([a]), "stale": [{"id": "C1234", "title": "", "module": "", **said}]}, {}, [a])[0]["stale"][0]
    assert again["title"] and again["module"] == "产业链"                 # 以前存下的空标题也补上


def test_投入资本太小或为负_不给回报率只留原因():
    ok, tiny, neg = (100, .5, 20, 80, 40, 20), (100, .5, 20, 10, 0, 9), (100, .5, 20, 10, 0, 30)
    rows = {r["period"][:4]: r for r in ME.build(_led({2022: ok, 2023: tiny, 2024: neg, 2025: ok}), AS_OF, wacc=.08)["rows"]}
    assert rows["2023"]["roic"] is None and "太小" in rows["2023"]["why"] and rows["2023"]["gm"] is not None
    assert rows["2024"]["roic"] is None and "为负" in rows["2024"]["why"]
    assert rows["2025"]["roic"] is not None and not rows["2025"]["why"]
