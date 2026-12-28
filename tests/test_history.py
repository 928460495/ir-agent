"""十年数据的年份表（`ir_agent/history.py`）：只供引用，不改账本，不影响估值看到的数。"""
from __future__ import annotations

from datetime import date
from decimal import Decimal as D

import pytest

from ir_agent import citable, history
from ir_agent.analyst import FactCatalog
from ir_agent.citation import render
from ir_agent.ledger import Fact, FactLedger, LookAheadError, Method
from ir_agent.operators import dupont, ratios

AS_OF = date(2026, 12, 24)


def _put(led, key, y, v, as_of=None, unit="元", cur="CNY"):
    led.put(Fact(key=key, value=D(str(v)), unit=unit, period=f"{y}FY", as_of=as_of or date(y + 1, 4, 1), source_id="em_g_x",
                 method=Method.REPORTED, currency=cur))


def _led(years=range(2016, 2026), skip=()) -> FactLedger:
    led = FactLedger()
    for i, y in enumerate(years):
        k = 1 + D(i) / 10
        for key, v in (("revenue", 100), ("revenue_total", 100), ("cost_of_revenue", 60), ("operating_profit", 20),
                       ("total_profit", 20), ("income_tax", 4), ("net_profit", 16), ("net_profit_attr_parent", 15),
                       ("total_assets", 200), ("total_equity", 110), ("equity_attr_parent", 100), ("long_loan", 40),
                       ("cash_and_equivalents", 30), ("interest_expense_fe", 2), ("cf_operating", 18), ("capex", 8)):
            if (key, y) not in skip:
                _put(led, key, y, v * k * 10 ** 8)
    return led


def _row(t, key):
    return next(r for r in t.rows if r.key.endswith(key))


def test_与报告期那一年的公式一致_且不往账本写():
    led = _led()
    n = len(led)
    t = history.table(led, "2025FY", AS_OF)
    assert len(led) == n and t.periods == [f"{y}FY" for y in range(2016, 2026)]
    ratios.compute(led, "2025FY", AS_OF)
    dupont.compute(led, "2025FY", AS_OF)
    for k in ("gross_margin", "operating_margin", "net_margin", "asset_turnover", "equity_multiplier", "roe", "roic"):
        assert float(_row(t, "hist." + k).cells["2025FY"].value) == pytest.approx(float(led.get(k, "2025FY", AS_OF).value)), k
    assert _row(t, "fcf").cells["2016FY"].value == 10 * 10 ** 8
    assert _row(t, "debt_to_assets").cells["2016FY"].value == D("0.45")


def test_默认的清单不带十年数据_写研报才带():
    led = _led()
    before = FactCatalog.from_ledger(led, "2025FY", AS_OF).render_for_prompt()
    history.attach(led, "2025FY", AS_OF)
    assert FactCatalog.from_ledger(led, "2025FY", AS_OF).render_for_prompt() == before
    cat = FactCatalog.from_ledger(led, "2025FY", AS_OF, history=True)
    text = cat.render_for_prompt()
    assert text.startswith(before) and text.count("cite.hist.roe@") == 1
    assert "[[cite.hist.roe@2019FY]]" in cat.tokens and "[[revenue@2019FY]]" in cat.tokens
    assert len(cat.tokens) == len(set(cat.tokens))


def test_表里每个例子和每个有数的年份都引用得到():
    led = _led()
    cat = FactCatalog.from_ledger(led, "2025FY", AS_OF, history=True)
    render("".join(cat.tokens), led, AS_OF)
    out, notes = render("[[cite.hist.gross_margin@2017FY]]", led, AS_OF)
    assert out == "40.00%" and "代码按账本计算" in notes[0].origin


def test_缺数的年份留空并写原因():
    t = history.table(_led(skip={("cost_of_revenue", 2018)}), "2025FY", AS_OF)
    r = _row(t, "gross_margin")
    assert "2018FY" not in r.cells and r.gaps["2018FY"] == "缺营业成本"
    line = next(x for x in history.render(t).splitlines() if x.startswith("毛利率"))
    assert line.split("｜")[3] == "—" and "毛利率 2018：缺营业成本" in history.render(t)


def test_亏损年份和负权益不算没有意义的比率():
    led = _led()
    _put(led, "net_profit", 2020, -5 * 10 ** 8, date(2021, 4, 2))
    _put(led, "equity_attr_parent", 2021, -5 * 10 ** 8, date(2022, 4, 2))
    t = history.table(led, "2025FY", AS_OF)
    assert _row(t, "cfo_to_np").gaps["2020FY"] == "净利润为负"
    assert _row(t, "hist.roe").gaps["2021FY"] == "归母权益为负"


def test_投入资本回报率沿用护城河的剔除规则():
    led = _led()
    _put(led, "income_tax", 2019, 18 * 10 ** 8, date(2020, 4, 2))
    assert "税率" in _row(history.table(led, "2025FY", AS_OF), "roic").gaps["2019FY"]


def test_晚于分析时点的不进表():
    led = _led()
    t = history.table(led, "2025FY", date(2026, 3, 1))                 # 2025 年报还没披露
    assert "2025FY" not in _row(t, "revenue").cells and "2025FY" not in _row(t, "gross_margin").cells
    history.attach(led, "2025FY", AS_OF)
    with pytest.raises(LookAheadError):
        citable.lookup(led, "cite.hist.roe", "2025FY", date(2026, 3, 1))


def test_重述过的年份写明_同比不混用两种口径():
    led = _led()
    _put(led, "revenue", 2017, 130 * 10 ** 8, date(2019, 4, 1))         # 原来 110，后来按新准则改成 130；2016 年没有重述
    t = history.table(led, "2025FY", AS_OF)
    assert _row(t, "revenue").cells["2017FY"].value == 130 * 10 ** 8
    assert _row(t, "revenue_yoy").cells["2017FY"].value == D("0.1")
    text = history.render(t)
    assert "110.00 亿元改为130.00 亿元" in text and "同比按重述前的数算" in text


def test_商誉大增和营收大变要提醒():
    led = _led()
    _put(led, "goodwill", 2019, 1 * 10 ** 8)
    _put(led, "goodwill", 2020, 40 * 10 ** 8)
    _put(led, "revenue", 2024, 400 * 10 ** 8, date(2025, 4, 2))
    m = history.table(led, "2025FY", AS_OF).marks
    assert any("商誉" in x for x in m["2020FY"]) and any("变动很大" in x for x in m["2024FY"]) and "2018FY" not in m


def test_账本变了整批重算_不留旧数():
    led = _led()
    history.attach(led, "2025FY", AS_OF)
    _put(led, "cost_of_revenue", 2020, 70 * 10 ** 8, date(2021, 5, 1))
    history.attach(led, "2025FY", AS_OF)
    assert citable.find(led, "cite.hist.gross_margin", "2020FY").value == D("0.5")


def test_上市不久的公司只列有的年份_不足三年不列():
    t = history.table(_led(range(2022, 2026)), "2025FY", AS_OF)
    assert t.periods[0] == "2022FY" and len(t.periods) == 4
    assert history.render(history.table(_led(range(2024, 2026)), "2025FY", AS_OF)) == ""


def test_中报报告期从上一个年度数起():
    assert history.periods("2026H1")[-1] == "2025FY" and history.periods("2025FY")[0] == "2016FY"


def test_重算得出的不存进_citable_json(tmp_path):
    led = _led()
    history.attach(led, "2025FY", AS_OF)
    assert citable.save(led, tmp_path).read_text(encoding="utf-8") == "[]"


def test_引用区换一批不能带别的前缀():
    led = _led()
    history.attach(led, "2025FY", AS_OF)
    with pytest.raises(ValueError):
        citable.cites(led).rebuild("cite.seg_", [citable.find(led, "cite.hist.roe", "2020FY")])


# ── 分章写作按章挑事实时 ────────────────────────────────────────

def test_用得到的章给整张表_用不到的章每项只列一个写法():
    from ir_agent import compose
    cat = FactCatalog.from_ledger(_led(), "2025FY", AS_OF, history=True)
    full, short = compose.facts_for(cat, "financials"), compose.facts_for(cat, "risks")
    assert "2016–2025 年数据" in full and "往年数据" not in full
    assert "2016–2025 年数据" not in short and short.count("[[cite.hist.roe@") == 1
    line = next(x for x in full.splitlines() if x.startswith("营业收入｜"))
    assert line.count("｜") == 11 and "—" not in line                       # 报告期那一年也在表里


def test_只列引用过的事实时表也只剩引用过的():
    from ir_agent import compose
    cat = FactCatalog.from_ledger(_led(), "2025FY", AS_OF, history=True)
    text = compose.facts_in(cat, "净资产收益率 [[cite.hist.roe@2018FY]]，营收 [[revenue@2025FY]]")
    assert "指标｜2018｜写作" in text and "净资产收益率｜" in text and "毛利率｜" not in text
    assert "年数据" not in compose.facts_in(cat, "营收 [[revenue@2025FY]]")


def test_写作输入存下再读回_年份表不变(tmp_path):
    from ir_agent import write_inputs as W
    led = _led()
    cat = FactCatalog.from_ledger(led, "2025FY", AS_OF, history=True)
    back = FactLedger()
    for f in W._all_facts(led):
        back.put(W._fact_in(W._fact_out(f)))
    for c in citable.cites(led):
        citable.cites(back).add(citable.Cite.from_json(c.to_json()))
    again = FactCatalog.from_ledger(back, "2025FY", AS_OF, history=True)
    assert again.render_for_prompt() == cat.render_for_prompt()
