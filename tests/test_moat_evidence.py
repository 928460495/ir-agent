"""护城河的多年证据与对照提示（第三批第 6 项）：只提示，不改数，不停。"""
from __future__ import annotations

from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace as NS

import pytest

from ir_agent import moat_evidence as ME
from ir_agent import opex_judg as OJ
from ir_agent import strategy
from ir_agent.assume import Row
from ir_agent.ledger import Fact, FactLedger, Method

AS_OF = date(2026, 12, 20)


def _led(years: dict, cur="USD") -> FactLedger:
    """years: {年: (营收, 毛利率, 营业利润, 权益, 债, 现金)}；税率一律 20%。"""
    led = FactLedger()
    for y, (rev, gm, op, eq, debt, cash) in years.items():
        for k, v in (("revenue", rev), ("revenue_total", rev), ("cost_of_revenue", rev * (1 - gm)), ("operating_profit", op),
                     ("total_equity", eq), ("long_loan", debt), ("cash_and_equivalents", cash), ("income_tax", op * .2),
                     ("total_profit", op), ("net_profit_attr_parent", op * .8), ("total_assets", eq + (debt or 0)),
                     ("interest_expense_fe", 0 if cur == "USD" else None)):
            if v is not None:
                led.put(Fact(key=k, value=D(str(v)), unit=cur, period=f"{y}FY", as_of=date(y + 1, 2, 1), source_id="t",
                             method=Method.REPORTED, currency=cur))
    return led


def _flat(n=10, **over):
    ys = {2026 - n + i: (100, .5, 20, 80, 40, 20) for i in range(n)}
    ys.update(over.get("years", {}))
    return _led(ys)


# ── 证据表 ─────────────────────────────────────────────────────

def test_逐年回报率与账本里的公式一致_且不往账本写():
    from ir_agent.operators import ratios
    led = _flat()
    n = sum(len(v) for v in led._facts.values())
    ev = ME.build(led, AS_OF, wacc=.08)
    assert sum(len(v) for v in led._facts.values()) == n
    assert len(ev["rows"]) == 10 and ev["rows"][-1]["period"] == "2025FY"
    ratios.compute(led, "2025FY", AS_OF)
    assert ev["rows"][-1]["roic"] == pytest.approx(float(led.get("roic", "2025FY", as_of=AS_OF).value)) == pytest.approx(.16)
    assert ev["rows"][-1]["gm"] == pytest.approx(.5) and ev["rows"][-1]["om"] == pytest.approx(.2)
    assert ME.usable(ev) == 10 and ME.below(ev) == 0


def test_投入资本突变而营收没变_那一年不作依据():
    # KO 旧存档缺了长期债务：回报率 16% 变成 44%
    ev = ME.build(_flat(years={2025: (100, .5, 20, 57, 0, 20)}), AS_OF, wacc=.08)
    r = ev["rows"][-1]
    assert r["roic"] > .4 and "投入资本" in r["why"] and ME.usable(ev) == 9


def test_投入资本和营收一起翻倍_照常使用():
    # 英伟达这样真扩张的公司，不能因为投入资本变动大就全部标掉
    ys = {2020 + i: (100 * 2 ** i, .5, 20 * 2 ** i, 80 * 2 ** i, 40 * 2 ** i, 20 * 2 ** i) for i in range(6)}
    assert ME.usable(ME.build(_led(ys), AS_OF, wacc=.08)) == 6


def test_投入资本为负或接近零_不作依据():
    ev = ME.build(_flat(years={2016: (100, .5, 20, 10, 0, 30), 2017: (100, .5, 20, 25, 0, 20)}), AS_OF, wacc=.08)
    assert "负" in ev["rows"][0]["why"] and "太小" in ev["rows"][1]["why"]


def test_A股没有有息负债又没列利息费用_利息按零算():
    # 茅台 2018–2020：接口不列利息费用，原来的回报率算不出来
    ev = ME.build(_led({y: (100, .9, 60, 150, None, 20) for y in range(2018, 2026)}, cur="CNY"), AS_OF, wacc=.08)
    assert ME.usable(ev) == 8 and "利息" in " ".join(ME.table(ev))
    ev = ME.build(_led({y: (100, .9, 60, 150, 30, 20) for y in range(2018, 2026)}, cur="CNY"), AS_OF, wacc=.08)
    assert ME.usable(ev) == 0 and "利息" in ev["rows"][0]["why"]


def test_表里写明用现在的资本成本去比是近似():
    ev = ME.build(_flat(), AS_OF, wacc=.08)
    text = "\n".join(ME.table(ev))
    assert "近似" in text and "8.0%" in text and "2025FY" in text and "+8.0" in text
    assert "资本成本这次没有取到" in "\n".join(ME.table(ME.build(_flat(), AS_OF)))


def test_同业中位数取账本里有的():
    led = _flat()
    led.put(Fact(key="roic.peer_median", value=D("0.11"), unit="ratio", period="2025FY", as_of=date(2026, 2, 1), source_id="t",
                 method=Method.COMPUTED))
    assert "11.0%" in "\n".join(ME.table(ME.build(led, AS_OF, wacc=.08)))


def test_没有数据时没有表():
    ev = ME.build(FactLedger(), AS_OF)
    assert ev["rows"] == [] and ME.table(ev) == []


def test_资本成本由校准结果算():
    cal = {"dcf": {"rf": .05, "erp": .05, "beta": 1.2, "kd": .06, "wd": .2}, "gen": {"tax": .25}}
    assert ME.wacc_of(cal) == pytest.approx(.8 * .11 + .2 * .06 * .75)
    assert ME.wacc_of(None) is None and ME.wacc_of({"dcf": {}}) is None


# ── 护城河新的四格 ──────────────────────────────────────────────

NEW = "护城河: 无形资产 | 窄 | 约十年 | 减弱 | 自有品牌份额下滑 | 连续两年提价后销量下降 | 「x」"


def test_新格式读出四项_旧格式照旧():
    m = strategy.parse(NEW).moats[0]
    assert (m.strength, m.years, m.trend, m.counter, m.wrong) == ("窄", "约十年", "减弱", "自有品牌份额下滑", "连续两年提价后销量下降")
    old = strategy.parse("护城河: 无形资产 | 宽 | 「x」 | 又一段 | 再一段 | 四 | 五").moats[0]
    assert old.strength == "宽" and not (old.years or old.trend or old.counter or old.wrong)
    assert strategy.parse("护城河: 无形资产 | 宽 | 「x」").summary() == strategy.StrategyView(moats=[
        strategy.MoatView(strategy.MoatKind.INTANGIBLE, "宽")]).summary()


def test_摘要写出四项():
    s = strategy.parse(NEW).summary()
    assert "约十年" in s and "减弱" in s and "自有品牌份额下滑" in s and "连续两年提价后销量下降" in s


def _facts(text, moat):
    return "\n".join(strategy.facts(strategy.parse(text), FactLedger(), "", AS_OF, moat=moat))


def test_撰写时漏写四项告诉审核者_读回旧稿不提():
    old = "护城河: 无形资产 | 宽 | 「x」"
    ev = ME.build(_flat(), AS_OF, wacc=.08)
    assert "能维持多少年" in _facts(old, ev)
    assert "能维持多少年" not in "\n".join(strategy.facts(strategy.parse(old), FactLedger(), "", AS_OF))
    assert "能维持多少年" not in _facts(NEW, ev)


def test_判宽但可用年份不足或多年低于资本成本_提示():
    wide = NEW.replace("窄", "宽")
    assert "可用的只有 5 年" in _facts(wide, ME.build(_flat(5), AS_OF, wacc=.08))
    assert "低于资本成本" in _facts(wide, ME.build(_flat(), AS_OF, wacc=.17))
    ok = _facts(wide, ME.build(_flat(), AS_OF, wacc=.08))
    assert "可用的只有" not in ok and "低于资本成本" not in ok
    assert "可用的只有" not in _facts(NEW, ME.build(_flat(5), AS_OF, wacc=.08))


def test_战略稿提示词_有证据表和宽窄定义():
    text = strategy.PROMPT
    assert "能维持多少年" in text and "二十年" in text and "加强|不变|减弱" in text


def test_人读版_新格式分开排_旧格式不变():
    from ir_agent import fieldview
    out = fieldview.layout("strategy", NEW, None)
    assert "**能维持多少年**：约十年" in out and "**趋势**：减弱" in out and "**最强的反面证据**：自有品牌份额下滑" in out
    assert fieldview.lost(NEW, out) == []
    assert "**依据**：甲" in fieldview.layout("strategy", "护城河: 无形资产 | 宽 | 甲", None)


# ── 与判断项的对照 ──────────────────────────────────────────────

def _row(item, base, bull=None, bear=None, note=""):
    b = D(str(base))
    return Row(driver="steady:" + item, year=0, bear=D(str(bear)) if bear is not None else b, base=b,
               bull=D(str(bull)) if bull is not None else b, bases=[], note=note)


def _a(prem=.0, gm=.5, sga=.3, bull_gm=None, note="", market="us"):
    a = NS(market=market, steady_rows=[_row("稳态毛利率", gm, bull=bull_gm), _row("稳态研发费用率", 0),
                                       _row("稳态销售及管理费用率", sga, note=note), _row("稳态其他经营费用率", 0),
                                       _row(OJ.ROIC_PREMIUM, prem)], opex_rows=[], moat={}, labels=[], anchor_y1=None)
    return a


def _block(width="窄", trend="", om=.25, sga=.28, ind=None):
    return {"schema": 1, "moats": [{"kind": "无形资产", "strength": width, "years": "", "trend": trend, "counter": "", "wrong": ""}],
            "evidence": {"rows": [], "wacc": .08}, "om_max": [om, "2021"], "cost_min": {"销售及管理费用率": [sga, "2022A"]},
            "industry_growth": ind}


def _hints(a, block, growth=None):
    return [h["text"] for h in ME.hints(a, block, growth)]


def test_窄却长期超额回报三个点以上_提示原话():
    got = _hints(_a(prem=.03), _block("窄"))
    assert got == ["护城河判为窄，长期新增投资的超额回报取 3.0%。窄只对应约 10 年，请说明 10 年后为什么还有超额回报。"]
    assert _hints(_a(prem=.02), _block("窄")) == [] and _hints(_a(prem=.04), _block("宽")) == []


def test_无护城河却有超额回报_提示():
    assert "没有护城河" in _hints(_a(prem=.01), _block("无"))[0]
    assert _hints(_a(prem=0), _block("无")) == []


def test_稳态营业利润率高过历史最高_提示中性与乐观():
    got = _hints(_a(gm=.6, sga=.3), _block(om=.25))
    assert len(got) == 1 and "中性" in got[0] and "30.0%" in got[0] and "25.0%" in got[0]
    got = _hints(_a(gm=.5, bull_gm=.6, sga=.3), _block(om=.25))
    assert len(got) == 1 and "乐观" in got[0]
    assert _hints(_a(gm=.5, sga=.3), _block(om=.25)) == []


def test_稳态费用率低于历史最低且理由没提规模或护城河():
    assert "销售及管理费用率" in _hints(_a(gm=.45, sga=.25), _block())[0]
    assert _hints(_a(gm=.45, sga=.25, note="规模扩大后摊薄"), _block()) == []


def test_判断减弱但第五年仍快于行业():
    assert "减弱" in _hints(_a(), _block(trend="减弱", ind=.05), growth=[.2, .15, .12, .1, .09])[0]
    assert _hints(_a(), _block(trend="不变", ind=.05), growth=[.2, .15, .12, .1, .09]) == []
    assert _hints(_a(), _block(trend="减弱", ind=.05), growth=[.2, .15, .12, .1, .04]) == []


def test_第十年回报低于资本成本却假设以后有超额():
    assert "9.6%" in ME.terminal_hint(dict(roic_calc=.096, wacc_term=.1036, wacc=.11, roic=.1336))
    assert ME.terminal_hint(dict(roic_calc=.12, wacc_term=.1, roic=.13)) == ""
    assert ME.terminal_hint(dict(roic_calc=.09, wacc_term=.1, roic=.1)) == ""
    assert ME.terminal_hint({}) == ""


def test_多条护城河按最宽的算():
    b = _block("窄")
    b["moats"].append({**b["moats"][0], "strength": "宽"})
    assert _hints(_a(prem=.05), b) == []


def test_没有护城河稿子或旧存档_什么都不提示():
    assert ME.hints(_a(prem=.05), {}, None) == []


# ── 名称 ───────────────────────────────────────────────────────

def test_显示名改了_内部名与旧文件照读_两种写法都认():
    assert OJ.show(OJ.ROIC_PREMIUM) == "长期新增投资的超额回报"
    for name in ("终值ROIC溢价", "长期新增投资的超额回报"):
        _, steady, _ = OJ.parse(f"假设: {name} | 稳态 | 0% | 1% | 2% | 理由：x", "us")
        assert steady[0].driver == "steady:终值ROIC溢价"
    text = OJ.prompt_section("us", {})
    assert "参照 3%" not in text and "长期新增投资的超额回报" in text
    from ir_agent import assume_review
    assert "参照 3%" not in assume_review.RULES


def test_落盘与读回_旧文件没有这一块(tmp_path):
    from ir_agent import assume
    a = assume.AssumptionSet(code="KO", rows=[], labels=["2026E"])
    assert "moat" not in assume.to_json(a)
    a.moat = _block("窄")
    a.moat_hints = [{"item": OJ.ROIC_PREMIUM, "text": "提示"}]
    d = assume.to_json(a)
    assert d["moat"]["hints"] == a.moat_hints and d["moat"]["moats"][0]["strength"] == "窄"


def test_从战略稿读护城河_没有稿子给空(tmp_path):
    assert ME.block(tmp_path, ME.build(_flat(), AS_OF, wacc=.08), {}) == {}
    (tmp_path / "strategy.md").write_text(NEW, encoding="utf-8")
    judg = {"gm_hist": [.5, .6, .55], "opex_hist": {"years": ["2023A", "2024A"], "研发费用率": [0, 0], "销售费用率": [.3, .29],
                                                   "管理费用率": [.01, .02]}}
    b = ME.block(tmp_path, ME.build(_flat(), AS_OF, wacc=.08), judg, market="cn", industry_growth=.03)
    assert b["moats"][0]["trend"] == "减弱" and b["cost_min"]["销售费用率"] == [.29, "2024A"]
    assert b["om_max"][0] == pytest.approx(.29) and b["om_max"][1] == "2024A" and b["industry_growth"] == .03


def test_审核者或交接回应写新名字也对得上():
    from ir_agent import handoff as H, methodology_review as MR
    new = "长期新增投资的超额回报"
    hit = MR.match_item(f"{new}：通过", ["终值ROIC溢价", "稳态毛利率"], "取值")
    assert hit == ("终值ROIC溢价", len(new))
    assert MR.match_item(f"{new}：通过", ["稳态毛利率"], "取值") is None
    assert H._match(new, ["终值ROIC溢价", "稳态毛利率"]) == ["终值ROIC溢价"]
