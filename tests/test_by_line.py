"""分业务线：判断项存取、清单、对账、工作簿与引擎一致。"""
from __future__ import annotations

import sys
from decimal import Decimal as D

import pytest

from ir_agent import assume as A, dcf, value_checks as VC
from ir_agent.assume import Case
from ir_agent.formula import BY_LINE, simulate

CODE, US, UNIT = "600176", False, D(10) ** 8
FACTORS = [("price", "车价增速", "变化率"), ("cap", "有效产能", "万辆"), ("util", "利用率上限", "%"), ("demand", "需求", "万辆"),
           ("unit", "单车收入", "万美元"), ("cost", "单车成本变化", "pp"), ("svc", "服务增速", "变化率"),
           ("svcgm", "服务毛利率", "%"), ("new", "租赁收入", "百万美元")]
MODEL = {
    "mode": BY_LINE,
    "factors": [{"key": k, "label": lab, "unit": u, "short": lab} for k, lab, u in FACTORS],
    "constants": [{"name": "天数系数", "value": "1", "source": "[[x@2025]]"}],
    "formulas": {},
    "lines": [
        {"name": "汽车", "base_revenue": "800", "base_margin": "0.20", "source": "年报分部",
         "revenue": "min(需求, 有效产能 * 利用率上限) * 单车收入 * 天数系数", "gross_margin": "基期(毛利率_汽车) + 单车成本变化 / 100"},
        {"name": "服务", "base_revenue": "200", "base_margin": "0.50", "source": "年报分部",
         "revenue": "上期(营收_服务) * (1 + 服务增速 + 0.1 * (营收_汽车 / 上期(营收_汽车) - 1))", "gross_margin": "服务毛利率"},
        {"name": "租赁", "base_revenue": "0", "base_margin": "0", "source": "年报分部",
         "revenue": "租赁收入", "gross_margin": "基期(毛利率_租赁) + 0.3"}],
    "ventures": [{"name": "机器人", "spend": "研发费用", "why": "未量产", "source": "年报"}]}
BASE = {"有效产能": "110", "利用率上限": "0.9", "需求": "80", "单车收入": "10", "服务毛利率": "0.5", "租赁收入": "0"}


def filled(years=5):
    a = A.AssumptionSet(code="T", labels=[f"{2026 + i}E" for i in range(years)], model=A._model_from_dict(MODEL))
    a.base_values = {k: A.BaseValue(value=D(v), bases=[], source="AI") for k, v in BASE.items()}
    a.base_revenue, a.base_margin = D(1000), D("0.26")
    step = {"车价增速": (0, 0, 0), "有效产能": (110, 120, 130), "利用率上限": ("0.85", "0.9", "0.95"), "需求": (85, 100, 140),
            "单车收入": ("9.5", 10, "10.5"), "单车成本变化": (-2, -1, 1), "服务增速": ("0.05", "0.1", "0.2"),
            "服务毛利率": ("0.45", "0.5", "0.55"), "租赁收入": (0, 20, 60)}
    for f in a.model.factors:
        for y in range(1, years + 1):
            lo, mid, hi = (D(str(x)) for x in step[f.short])
            grow = D(y) if f.short in ("租赁收入", "单车成本变化") else D(1) + D(y) / 50 if f.short == "需求" else D(1)
            a.rows.append(A.Row(driver="factor", year=y, bear=lo * grow, base=mid * grow, bull=hi * grow, note="理由", factor_key=f.key))
    return a


def test_存取往返():
    m = A._model_from_dict(MODEL)
    again = A._model_from_dict(A._model_to_dict(m))
    assert again.explain() == m.explain() and again.ventures == m.ventures and again.lines[2].base_revenue == 0


def test_清单写出每条线的营收与占比和新业务():
    a = filled()
    text = "\n".join(a._describe_formula())
    assert "营收_汽车 = min(" in text and "| 租赁 | 0" in text and "占 " in text and "机器人：研发费用" in text


def test_第0年按线对账并查新业务有没有写参考项():
    a = filled()
    facts = A.Facts()
    A._check_factors(a, 5, a.model, D("0.26"), None, facts)
    assert not facts.blocking and any("机器人" in x for x in facts.problems)
    assert not any("业务线「" in x for x in facts.problems)
    a.base_values["需求"] = A.BaseValue(value=D(60), bases=[], source="AI")
    a.ideas = [dict(name="机器人", revenue=1, margin=.1, prob=.1, note="")]
    facts = A.Facts()
    A._check_factors(a, 5, a.model, D("0.26"), None, facts)
    assert any("业务线「汽车」" in x for x in facts.problems) and not any("参考项" in x for x in facts.problems)
    assert any("分业务线第 0 年合成营收" in x for x in facts.problems)


def test_工作簿的合成行与引擎一致():
    from openpyxl import Workbook
    a = filled()
    dcf._load(dcf.DEFAULT_DIR)
    B, V = sys.modules["ashare_build"], sys.modules["ashare_verify"]
    block = _block(a)
    wb = Workbook(); ws = wb.active; ws.title = "1_假设"
    B._build_driver_sheet(wb, block, a.labels, ws, 10, 20)
    ds = wb["1b_驱动分解"]
    at = {ds.cell(r, 1).value: r for r in range(1, ds.max_row + 1) if ds.cell(r, 1).value}
    for col, case in (("B", Case.BULL), ("C", Case.BASE), ("D", Case.BEAR)):
        p = simulate(a.model, A._values_for(a, case), base_factors={k: v.value for k, v in a.base_values.items()},
                     base_revenue=a.base_revenue, base_margin=a.base_margin)
        for y, lab in enumerate(a.labels):
            read = lambda name: float(V._cell_value(wb, ds, f"{col}{at[f'{lab} {name}（合成）']}"))
            assert read("营收") == pytest.approx(float(p.revenue[y]))
            assert read("毛利率") == pytest.approx(float(p.margin[y]))
            assert read("营收增速") == pytest.approx(float(p.growth[y]))
            for n, x in p.lines.items():
                assert read(f"营收_{n}") == pytest.approx(float(x["revenue"][y + 1]))
                assert read(f"毛利率_{n}") == pytest.approx(float(x["margin"][y + 1]))
    assert float(V._cell_value(wb, ds, f"B{at['基期 营收（亿元）']}")) == pytest.approx(1000)


def _block(a):
    return A.to_driver_block(a, {"periods": {"annual": ["2025"]}, "rev": {"2025": 1000}, "cogs": {"2025": 740},
                                 "judg": {"gm": [0.26] * 5, "gm_hist": [0.26]}})


def test_参考项减去再投入_旧写法照读():
    unit = "百万美元"
    _, new, bad = VC.split_ideas("参考项: 机器人 | 300 亿美元 | 20% | 10% | 50 亿美元 | 未量产", unit)
    assert not bad and new[0]["spend"] == 5000 and new[0]["note"] == "未量产"
    _, old, bad = VC.split_ideas("参考项: 机器人 | 300 亿美元 | 20% | 10% | 未量产", unit)
    assert not bad and "spend" not in old[0] and old[0]["note"] == "未量产"
    inp = {"dcf": {"终值所得税率 t_term": .25, "永续增长率 g": .03}, "o": {"摊薄股数（百万股）": 1000}}
    dv = {"wacc": .1, "roic": .15}
    a, b = VC._ideas(new, inp, dv, unit, "美元")[0], VC._ideas(old, inp, dv, unit, "美元")[0]
    assert b["ps"] - a["ps"] == pytest.approx(5000 / 1.1 ** 5 / 1000) and "没有扣" in b["text"] and "减去" in a["text"]


def test_提示词的四个示例都能读出且写明新写法():
    from ir_agent import methodology as M
    ex = M.examples_for(CODE)
    assert len(ex) == 4
    m = M.parse(ex[3]).model
    assert [x.name for x in m.lines] == ["设备", "服务", "新材料"] and m.lines[2].base_margin is None and m.ventures
    text = M.build_prompt("设备", CODE)
    assert all(x in text for x in ("模式: <变化|水平|分业务线>", "业务线: <线名>", "新业务: <名字>", "min(", "周期公司", "一次性收入"))
    assert "最多两三" not in text and "净息差" not in text


def test_年份口径写明推算的毛利率与同规模增速():
    cal = {"periods": {"annual": ["2025"], "labels": ["FY2025"], "proj": ["FY2026E"]}, "rev": {"2025": 60000}, "cogs": {"2025": 20000},
           "meta": {"diag": {"取数口径": ["公司不单列营业成本"]}}}
    text = A.year_frame_note(cal, us=US)
    assert "公司不单列营业成本" in text and "只有一成" in text and ("12.7%" if US else "18.7%") in text
    cal["meta"] = {}
    assert "取数口径" not in A.year_frame_note(cal, us=US)


def test_业务线加总要等于报表():
    from ir_agent import methodology_review as MR
    m = A._model_from_dict(MODEL)

    class Ledger:
        pass
    vals = {"revenue": D(1000) * UNIT, "gross_margin": D("0.26")}
    MR_latest, MR._latest_annual = MR._latest_annual, lambda led, k, d: vals[k]
    try:
        if US:
            scale, MR.revenue_scale = MR.revenue_scale, lambda led: (UNIT, "百万美元")
        assert MR.line_issues(m, Ledger(), None) == []
        vals.update(revenue=D(1100) * UNIT, gross_margin=D("0.35"))
        assert [(v.subject, v.level) for v in MR.line_issues(m, Ledger(), None)] == [("业务线加总 营收", "致命"), ("业务线加总 毛利率", "致命")]
        vals.update(gross_margin=D("0.29"))
        assert MR.line_issues(m, Ledger(), None)[1].level == MR.FACT_LEVEL
    finally:
        MR._latest_annual = MR_latest
        if US:
            MR.revenue_scale = scale


def test_审核清单每家公司都要答四项业务线检查():
    from ir_agent import methodology_review as MR
    items = MR.checklist(A._model_from_dict(MODEL), [], None) if MR.checklist.__code__.co_argcount == 3 else MR.checklist(A._model_from_dict(MODEL), [])
    assert [b for k, b in items if k == "业务线"] == list(MR.LINE_ITEMS)
    assert ("公式", "营收_汽车") in items and ("公式", "营收") not in items
