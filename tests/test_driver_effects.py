"""模型里哪些因子影响毛利率（`driver_effects`）、假设取值表（`plan_table`）。公式取自可口可乐那次试跑，因子名缩短。"""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal as D

import pytest

from ir_agent import assume, citable, driver_effects as E, full, plan_table as P, spread
from ir_agent.ledger import Fact, FactLedger, Method

AS_OF = date(2026, 12, 23)
FACTORS = [("单位箱量增速", "变化率"), ("价格组合", "变化率"), ("投入涨幅", "变化率"), ("传导率", "比例"), ("浓缩液占比变动", "pp")]
VALUES = {"单位箱量增速": [(".048",) * 3, (".005", ".02", ".03")], "价格组合": [(".015",) * 3, ("0", ".01", ".02")],
          "投入涨幅": [(".005",) * 3, (".06", ".03", ".01")], "传导率": [(".4",) * 3, (".2", ".4", ".6")],
          "浓缩液占比变动": [("1.1",) * 3, ("0", ".3", ".6")]}


def _json(gap="0", same_first=True):
    rows = []
    for name, _ in FACTORS:
        for y, (lo, mid, hi) in enumerate(VALUES[name], 1):
            if y == 1 and not same_first:
                lo = str(D(lo) / 2)
            rows.append({"driver": "gross_margin" if name == "浓缩液占比变动" else "revenue", "year": y, "bear": lo, "base": mid, "bull": hi,
                         "note": "", "factor_key": "f_" + name, "bases": []})
    pct = lambda driver, y, *v: {"driver": driver, "year": y, "bear": v[0], "base": v[1], "bull": v[2], "note": "", "bases": []}
    return {"code": "KO", "labels": ["FY2026E", "FY2027E"], "rows": rows, "market": "us",
            "model": {"mode": "变化", "factors": [{"key": "f_" + n, "label": n + "（口径说明）", "unit": u, "short": n} for n, u in FACTORS],
                      "constants": [{"name": "营业成本率", "value": "0.3837", "source": "s"}, {"name": "固定成本率", "value": "0.0219", "source": "s"},
                                    {"name": "浓缩液毛利率差", "value": gap, "source": "没有取到，占位"}],
                      "formulas": {"revenue": "上期(营收) × (1 + 单位箱量增速 + 价格组合 + 营业成本率 × 投入涨幅 × 传导率)",
                                   "gross_margin": "1 - (1 - 上期(毛利率) + 营业成本率 × 投入涨幅) / (1 + 价格组合 + 营业成本率 × 投入涨幅 × 传导率)"
                                                   " + 固定成本率 × 单位箱量增速 / (1 + 单位箱量增速) + 浓缩液占比变动 / 100 × 浓缩液毛利率差"}},
            "opex_rows": [pct("opex:销售及管理费用率", y, ".312", ".304", ".298") for y in (1, 2)] + [pct("opex:研发费用率", y, "0", "0", "0") for y in (1, 2)],
            "steady_rows": [pct("steady:稳态毛利率", 0, ".575", ".6", ".625")]}


def _led():
    led = FactLedger()
    for k, v, u in (("revenue", "47941000000", "美元"), ("gross_margin", ".6163", "ratio")):
        led.put(Fact(key=k, value=D(v), unit=u, period="2025FY", as_of=date(2026, 2, 20), source_id="s", method=Method.REPORTED))
    return led


def _out(tmp_path, **kw):
    (tmp_path / full.ASSUMPTIONS_JSON).write_text(json.dumps(_json(**kw), ensure_ascii=False), encoding="utf-8")
    return tmp_path


def _spread(tmp_path, bear="0.5", bull="0.5", **over):
    """估值那一步存下的收窄比例。"""
    a, _ = assume.from_json(json.loads((tmp_path / full.ASSUMPTIONS_JSON).read_text(encoding="utf-8")))
    (tmp_path / P.SPREAD_JSON).write_text(json.dumps({
        "status": "ok", "error": "", "shrink": {"bear": float(bear), "bull": float(bull)},
        "items": [{"key": x.key} for x in spread.items_of(a)], **over}, ensure_ascii=False), encoding="utf-8")
    return tmp_path


def test_公式里写了但乘以零的因子_说明不影响毛利率(tmp_path):
    text, why = E.load(_out(tmp_path), _led(), AS_OF)
    assert not why
    margin, rev = text.split("影响营收增速的（")
    assert "**不影响毛利率**：浓缩液占比变动" in margin and "「浓缩液毛利率差」取 0" in margin
    for name in ("价格组合", "投入涨幅"):
        assert f"- {name}（口径说明）：换成" in margin
    assert "**不影响营收增速**：浓缩液占比变动" in rev


def test_补上毛利率差以后就有影响(tmp_path):
    text, _ = E.load(_out(tmp_path, gap="0.3"), _led(), AS_OF)
    assert "**不影响毛利率**" not in text and "- 浓缩液占比变动（口径说明）：换成" in text


@pytest.mark.parametrize("mod", [lambda p: E.load(p, _led(), AS_OF), lambda p: P.attach(p, _led(), AS_OF)])
def test_没有判断项就没有_坏了说明原因(tmp_path, mod):
    assert mod(tmp_path)[1] == "" and not mod(tmp_path)[0]
    (tmp_path / full.ASSUMPTIONS_JSON).write_text("{坏的", encoding="utf-8")
    got, why = mod(tmp_path)
    assert not got and why.startswith("分章写作：")


def test_取值表_悲观乐观用收窄后的数(tmp_path):
    led = _led()
    plan, why = P.attach(_spread(_out(tmp_path), bear=".4"), led, AS_OF, anchor=(D("0.0814"), D("0.6267")))
    assert not why and plan.anchored
    look = lambda k, p="2027FY": citable.lookup(led, "cite.asm." + k, p, AS_OF).value
    assert (look("bear.单位箱量增速"), look("base.单位箱量增速"), look("bull.单位箱量增速")) == (D(".014"), D(".02"), D(".025"))
    assert look("base.稳态毛利率", "steady") == D(".6") and look("bear.销售及管理费用率", "2026FY") == D(".3072")
    assert (look("bear.稳态毛利率", "steady"), look("bull.稳态毛利率", "steady")) == (D(".59"), D(".6125"))
    assert look("base.营收增速", "2026FY") == D("0.0814") and look("bull.毛利率", "2026FY") == D("0.6267")
    # 第二年由公式接着锚定值往下算
    x, p, t = D("0.3837"), D(".01"), D(".4")
    want = 1 - (1 - D("0.6267") + x * D(".03")) / (1 + p + x * D(".03") * t) + D("0.0219") * D(".02") / D("1.02")
    assert abs(look("base.毛利率") - want) < D("1e-9")
    md = P.markdown(plan)
    assert "研发费用率" not in md and "| 单位箱量增速（口径说明） | 悲观 | — |" in md and "首年" in md
    assert "比单看一项时的极端情形窄" in md and "bear、base、bull" in P.prompt(plan)
    assert "cite.asm.base.单位箱量增速" not in [k for k, _ in led._facts]          # 不进账本，估值看不见


def test_首年锚定了但不知道锚定值_不列合成结果(tmp_path):
    plan, _ = P.attach(_out(tmp_path), _led(), AS_OF)
    assert plan.anchored and not [r for r in plan.rows if r.result]
    plan, _ = P.attach(_out(tmp_path, same_first=False), _led(), AS_OF)
    assert not plan.anchored and [r.label for r in plan.rows if r.result] == ["营收增速", "毛利率"] and "2026FY" in plan.rows[2].cells


def test_锚定值从附录那句话里取():
    said = "首年已有季报，取锚定值（营收增速 8.14%、毛利率 62.67%）；读回的首年填写值（营收增速 8.38%、毛利率 62.13%）未进模型"
    assert P.anchor_of(said) == (D("0.0814"), D("0.6267")) and P.anchor_of("没有季报") is None


def test_重跑整批换掉_不留旧数(tmp_path):
    led = _led()
    P.attach(_out(tmp_path), led, AS_OF)
    assert citable.find(led, "cite.asm.base.价格组合", "2027FY")
    P.attach(None, led, AS_OF)
    assert citable.find(led, "cite.asm.base.价格组合", "2027FY") is None


# ── 与估值工作簿对照 ──
# 可口可乐 2026-12-28 对比试跑的判断项（第 2–5 年，悲观、中性、乐观；第 1 年锚定，三档相同）
KO = {
    "单位箱量增速": [(".048",) * 3, (".005", ".02", ".03"), ("0", ".015", ".025"), (".005", ".015", ".025"), (".005", ".015", ".025")],
    "价格组合": [(".015",) * 3, ("0", ".01", ".02"), ("0", ".01", ".015"), (".005", ".01", ".015"), (".005", ".01", ".015")],
    "投入涨幅": [(".005",) * 3, (".06", ".03", ".01"), (".05", ".03", ".015"), (".04", ".03", ".02"), (".04", ".03", ".02")],
    "传导率": [(".4",) * 3, (".2", ".4", ".6"), (".25", ".4", ".55"), (".3", ".4", ".55"), (".3", ".4", ".55")],
    "浓缩液占比变动": [("1.1",) * 3, ("0", ".3", ".6"), ("-.3", "0", ".3"), ("-.3", "0", ".3"), ("-.3", "0", ".3")],
}
# 同一份工作簿（1_Assumptions）里三档实际用的毛利率，2027 到 2030 年，%
KO_MARGIN = {"bear": ("61.29", "60.12", "59.27", "58.42"), "base": ("62.11", "61.55", "61.01", "60.46"),
             "bull": ("62.70", "62.53", "62.29", "62.04")}


def test_可口可乐_合成毛利率与估值工作簿一致(tmp_path, monkeypatch):
    monkeypatch.setitem(globals(), "VALUES", KO)
    d = {**_json(), "labels": [f"FY{y}E" for y in range(2026, 2031)]}
    (tmp_path / full.ASSUMPTIONS_JSON).write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    led = _led()
    plan, why = P.attach(_spread(tmp_path, bear="0.5446", bull="0.5427"), led, AS_OF, anchor=(D("0.0814"), D("0.6267")))
    assert plan and not why
    text, _ = E.load(tmp_path, led, AS_OF, anchor=(D("0.0814"), D("0.6267")))
    # 成本转嫁：情形之间差得少，但完全没有转嫁时，2027 年营收增速少 0.46 个百分点，2030 年毛利率 60.47% 降到 59.77%
    margin, rev = text.split("影响营收增速的")
    line = lambda t: next(x for x in t.splitlines() if x.startswith("- 传导率"))
    assert "2030 年 60.47%" in margin and "2030 年降 0.70 个百分点" in line(margin) and "2027 年降 0.46 个百分点" in line(rev)
    assert "影响小" not in line(margin) + line(rev)
    for case, want in KO_MARGIN.items():
        got = [citable.lookup(led, f"cite.asm.{case}.毛利率", f"{y}FY", AS_OF).value * 100 for y in range(2027, 2031)]
        assert all(abs(g - D(w)) <= D("0.011") for g, w in zip(got, want)), (case, got)      # 锚定值和比例都是四舍五入后的


def test_没有收窄比例_只列中性并说明(tmp_path):
    led = _led()
    plan, why = P.attach(_out(tmp_path), led, AS_OF, anchor=(D("0.0814"), D("0.6267")))
    assert plan and "没有悲观、乐观" in why and P.SPREAD_JSON in why
    assert {k.split(".")[2] for k in (c.key for c in plan.cites)} == {"base"}
    md, ask = P.markdown(plan), P.prompt(plan)
    assert "只列中性" in md and "情形 |" not in md and "| 项目 | 中性 |" in md and "bear" not in ask


@pytest.mark.parametrize("over,said", [
    ({"status": "failed", "error": "公式引擎验算未通过"}, "公式引擎验算未通过"),
    ({"items": [{"key": "f:别的因子"}]}, "判断项和现在的不一样"),
    ({"shrink": {"bear": 1.4, "bull": 0.5}}, "零到一"),
    ({"shrink": {}}, "读不出"),
])
def test_收窄比例不能用_当没有(tmp_path, over, said):
    plan, why = P.attach(_spread(_out(tmp_path), **over), _led(), AS_OF)
    assert not plan.narrowed and said in why


def test_取值表_一格一个数_三种情形相同的另列(tmp_path):
    d = _json()
    d["opex_rows"] += [{"driver": "opex:有效税率", "year": y, "bear": ".2", "base": ".2", "bull": ".2", "note": "", "bases": []} for y in (1, 2)]
    d["steady_rows"] += [{"driver": "steady:终值ROIC溢价", "year": 0, "bear": ".03", "base": ".03", "bull": ".03", "note": "", "bases": []}]
    (tmp_path / full.ASSUMPTIONS_JSON).write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    plan, _ = P.attach(_spread(tmp_path), _led(), AS_OF, anchor=(D("0.0814"), D("0.6267")))
    md = P.markdown(plan, lambda c: str(c.value))
    result, vary, same, steady = (md.split(x)[1] for x in ("合成的营收增速和毛利率：", "各项假设：", "取值相同的项目：", "长期稳定后的水平："))
    assert "| 毛利率 | 悲观 |" in result.split("各项假设：")[0] and "有效税率" not in vary.split("取值相同")[0]
    assert "| 有效税率 | 0.2 | 0.2 | — |" in same and "| 终值ROIC溢价 | — | — | 0.03 |" in same and "终值ROIC溢价" not in steady
    assert " / " not in md
