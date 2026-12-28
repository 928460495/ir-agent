"""研报正文的图表（`ir_agent/charts.py`）：编号都查得到、缺的不补、标记核对、旧页面看不到大括号。"""
from __future__ import annotations

import json
import re
from datetime import date
from decimal import Decimal as D

import pytest
from test_history import AS_OF, _led, _put

from ir_agent import charts as C
from ir_agent import citable, mdview
from ir_agent.ledger import Fact, Method

PER = "2025FY"
VAL = {"wacc": (".08", "ratio"), "price": ("56", "元"), "dcf_bear": ("30", "元"), "dcf_base": ("43", "元"), "dcf_bull": ("58", "元"),
       "rel_pe_lo": ("35", "元"), "rel_pe_mid": ("48", "元"), "rel_pe_hi": ("66", "元")}


def _full(**kw):
    led = _led(**kw)
    for k, (v, u) in VAL.items():
        led.put(Fact("valuation." + k, D(v), u, "2026-12-24", AS_OF, "dcf", Method.COMPUTED))
    return led


def _by(led):
    return {c.id: c for c in C.menu(led, PER, AS_OF)}


def test_七张图齐全_每个数都查得到():
    led = _full()
    got = _by(led)
    assert set(got) == set(C.IDS) and C.missing(led, PER, AS_OF) == {}
    for c in got.values():
        assert c.title and c.question and c.refs
        for r in c.refs:
            citable.lookup(led, *r.split("@"), AS_OF)


def test_图上的数就是编号对应的数():
    led = _full()
    for c in _by(led).values():
        for p in c.panels:
            for s in p.series:
                for y, v in zip(c.years, s.values):
                    if v is not None:
                        assert v == float(citable.lookup(led, s.key, y, AS_OF).value)


def test_没有建模时不给要估值的两张图_写明原因():
    led = _led()
    assert {"roic_wacc", "valuation_range"}.isdisjoint(_by(led))
    assert set(C.missing(led, PER, AS_OF)) == {"roic_wacc", "valuation_range"}


def test_上市太短的公司不画趋势图():
    led = _full(years=range(2024, 2026))
    assert set(_by(led)) == {"valuation_range"} and "不足 3 年" in C.missing(led, PER, AS_OF)["margins"]


def test_缺的年份留空_不连线_写原因():
    led = _full(skip={("cost_of_revenue", 2020)})
    c = _by(led)["margins"]
    assert c.panels[0].series[0].values[4] is None and any("毛利率 2020 年没有数：缺营业成本" in n for n in c.notes)
    html = C.figure(c)
    assert html.count("<polyline") == 4                                 # 毛利率断成两段，另两条各一段


def test_不混用单位_不同单位分格():
    c = _by(_full())["revenue_growth"]
    assert [p.unit for p in c.panels] == ["元", "ratio"] and c.unit_note == "单位：亿元、%"


@pytest.mark.parametrize("text,want", [
    ("上文\n\n{{图:margins}}\n\n下文", None),
    ("{{图:margins|毛利率靠产品结构回升}}", None),
    ("{{图:nope}}", "没有编号为 nope"),
    ("{{图:margins}}\n\n{{图:margins|再来一次}}", "不止一次"),
    ("见 {{图:margins}} 所示", "独占一行"),
    ("{{图:margins", "独占一行"),
    ("{{图:margins|毛利率升到 30%}}", "不要写数字"),
    ("{{图:margins|毛利率 [[cite.hist.gross_margin@2020FY]]}}", "不要写数字"),
])
def test_标记核对(text, want):
    got = C.check(text, C.menu(_full(), PER, AS_OF))
    assert got == [] if want is None else len(got) == 1 and want in got[0]


def test_成稿时存下数据_正文只剩一行文字(tmp_path):
    led = _full()
    body = "第一段\n\n{{图:margins|毛利率靠产品结构回升}}\n\n见 {{图:cash}} 所示\n\n{{图:nope}}\n\n{{图:roic_wacc|回报 9% 以上}}\n\n末段"
    text, notes = C.place(tmp_path, body, led, PER, AS_OF)
    assert "{{" not in text and "图表：毛利率靠产品结构回升（见图表数据）" in text and "图表：投入资本回报率与资本成本（见图表数据）" in text
    assert len(notes) == 3
    d = json.loads((tmp_path / C.FILE).read_text(encoding="utf-8"))
    assert [c["id"] for c in d["charts"]] == ["margins", "roic_wacc"]
    assert all(c["line_text"] in text.split("\n") for c in d["charts"]) and d["charts"][0]["refs"]


def test_没用图时删掉旧数据_正文逐字不变(tmp_path):
    (tmp_path / C.FILE).write_text("{}", encoding="utf-8")
    body = "只有文字\n\n\n第二段"
    assert C.place(tmp_path, body, _full(), PER, AS_OF) == (body, []) and not (tmp_path / C.FILE).exists()


def test_画图出错不影响研报(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "menu", lambda *a: 1 / 0)
    text, notes = C.place(tmp_path, "甲\n\n{{图:margins|利润率回升}}\n\n乙", _full(), PER, AS_OF)
    assert "{{" not in text and "没有做出来" in notes[0] and not (tmp_path / C.FILE).exists()


def test_看板按那一行换成图_旧研报没有数据文件照常显示(tmp_path):
    led = _full()
    text, _ = C.place(tmp_path, "甲\n\n{{图:cash}}\n\n{{图:valuation_range}}\n\n{{图:summary_table}}", led, PER, AS_OF)
    html = mdview.to_html(text, figures=C.figures(tmp_path))
    assert html.count("<figure") == 3 and html.count("<svg") == 2 and "见图表数据" not in html
    (tmp_path / C.FILE).unlink()
    assert "见图表数据" in mdview.to_html(text, figures=C.figures(tmp_path)) and C.load(tmp_path) is None


def test_标题里的特殊字符要转义():
    c = _by(_full())["margins"]
    assert "<script>" not in C.figure(c, "<script>alert(1)</script>")


@pytest.mark.parametrize("lo,hi", [(0, 1441e8), (-.03, .61), (.05, .06), (0, 0), (-5e8, -1e8), (3, 3)])
def test_刻度盖住数据且不多(lo, hi):
    t = C._ticks(lo, hi)
    assert t[0] <= lo + 1e-9 and t[-1] >= hi - 1e-9 and 2 <= len(t) <= 7


def test_全是负数或全相同也画得出():
    led = _full()
    for y in range(2016, 2026):
        _put(led, "cf_operating", y, -3 * 10 ** 8, date(y + 1, 4, 2))
        _put(led, "net_profit_attr_parent", y, -3 * 10 ** 8, date(y + 1, 4, 2))
        _put(led, "capex", y, 0, date(y + 1, 4, 2))
    for c in C.menu(led, PER, AS_OF):
        assert not re.search(r"nan|inf", C.figure(c))


def test_图上的数都在写研报的清单里_分到的章看得到数值():
    from ir_agent import compose
    from ir_agent.analyst import FactCatalog
    led = _full()
    cat = FactCatalog.from_ledger(led, PER, AS_OF, extra_periods=("2026-12-24",), history=True)
    ids = {f"{e.key}@{e.period}" for e in cat.entries}
    for c in C.menu(led, PER, AS_OF):
        assert set(c.refs) <= ids and not re.search(r"\d", c.title)
    pic = _by(led)["roic_wacc"]
    text = compose.facts_for(cat, "risks", tuple(pic.refs))
    row = next(x for x in text.splitlines() if x.startswith("投入资本回报率｜"))
    assert row.count("%") == 10
    assert C.check("{{图:margins}}", []) != []


def test_提醒只写在有关的图上():
    led = _full()
    _put(led, "revenue", 2017, 130 * 10 ** 8, date(2019, 4, 1))
    got = _by(led)
    text = {k: "；".join(c.notes) for k, c in got.items()}
    assert "营业收入后来重述" in text["revenue_growth"] and "按重述前" in text["revenue_growth"]
    assert "营业收入后来重述" in text["margins"] and "按重述前" not in text["margins"]
    assert "重述" not in text["cash"] + text["roic_wacc"]


def test_每张图都写明资料来源():
    got = _by(_full())
    for c in got.values():
        assert c.source.startswith("资料来源：") and c.source in C.figure(c)
    assert "本报告计算" in got["margins"].source                            # 毛利率是算的
    assert "本报告计算" in got["valuation_range"].source
    old = C.to_json([(c, c.title) for c in got.values()])
    for c in old["charts"]:
        del c["source"]
    assert all(c.source == "" and 'class="src"' not in C.figure(c) for c in C.from_json(old))    # 没有这个字段的旧文件照常画


def test_鼠标移上去能看到每一年的数值():
    c = _by(_full())["margins"]
    html = C.figure(c, no=2)
    assert '<span class="no">图 2</span>' in html
    assert html.count('class="pt"') == len(c.years)
    for i, y in enumerate(c.years):
        tip = re.findall(r'aria-label="' + y[:4] + r' 年，([^"]*)"', html)
        assert tip == ["，".join(f"{s.name} {C.show(s.values[i], 'ratio')}" for s in c.panels[0].series)]
    assert html.rindex("<polyline") < html.index('class="pt"')              # 数值框在最上面，不被线盖住


def test_几条线末端的名称不叠在一起():
    c = _by(_full())["margins"]
    for s in c.panels[0].series:
        s.values[-1] = .5
    ys = [float(m) for m in re.findall(r'<text class="v" x="[\d.]+" y="([\d.]+)" text-anchor="start">', C.figure(c))]
    assert len(ys) == 3 and min(b - a for a, b in zip(ys, ys[1:])) >= 15


def test_估值区间两端的数不被现价线穿过():
    c = _by(_full())["valuation_range"]
    c.line["value"] = c.spans[0].high * 1.01
    html = C.figure(c)
    at = float(re.search(r'class="ref" x1="([\d.]+)"', html)[1])
    x = float(re.search(r'x="([\d.]+)" y="[\d.]+">' + re.escape(C.show(c.spans[0].high, "")) + "</text>", html)[1])
    assert x > at
