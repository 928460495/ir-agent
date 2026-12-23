"""估值日滚动：净负债推算到评估日，只减期间实际分红（2026-12-24）。

此前 EV 扣掉首年自由现金流 × 已过年数，净负债却停在年末 —— 这笔现金两头都不在。不联网。"""
import copy
import os
import sys

import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ashare_calibrate as C
import ashare_mc as MC
import ashare_verify as V
from test_horizon_cn import OPEX, STEADY, _build, cal10


def _cal(**dcf):
    cal = copy.deepcopy(cal10(opex_scen=OPEX, steady=STEADY))
    cal["dcf"].update(dcf)
    return cal


def _dv(tmp, name, **dcf):
    p = _build(tmp, _cal(**dcf), name)
    return p, V.read_inputs(p)


def test_分红为零且没有利息时_权益按折现率整体滚动(tmp_path):
    _, inp = _dv(tmp_path, "a.xlsx", roll=0.8, paid=0.0, nonop=0.0)
    inp["gen"]["有息负债利率"] = inp["gen"]["现金收益率"] = 0.0
    dv = V.recompute(inp)[1]
    zero = copy.deepcopy(inp); zero["dcf"]["估值基准日滚动年数"] = 0.0
    d0 = V.recompute(zero)[1]
    assert dv["ev"] - dv["nd"] == pytest.approx(d0["ev"] * (1 + dv["wacc"]) ** 0.8 - d0["nd"])


def test_分红一分不多一分不少(tmp_path):
    a = V.recompute(_dv(tmp_path, "a.xlsx", roll=0.8, paid=0.0)[1])[1]
    b = V.recompute(_dv(tmp_path, "b.xlsx", roll=0.8, paid=9.0)[1])[1]
    assert a["gx"] - b["gx"] == pytest.approx(9.0) and b["ev"] == pytest.approx(a["ev"])


@pytest.mark.slow
def test_工作簿与独立复算_模拟一致(tmp_path):
    p, inp = _dv(tmp_path, "a.xlsx", roll=0.8, paid=9.0)
    fails, dv = V.verify(p, quiet=True)
    assert fails == []
    P = {k: (0.0 if str(k).startswith("sd_") else v) for k, v in MC.defaults({}).items()} | {"n_paths": 1}
    assert float(MC.simulate(inp, P)["ps"][0]) == pytest.approx(dv["ps"], abs=1e-6)


def test_旧工作簿没有这一行_按旧口径用年末净负债(tmp_path):
    from openpyxl import load_workbook
    p, _ = _dv(tmp_path, "a.xlsx", roll=0.8, paid=9.0)
    wb = load_workbook(p); a = wb["1_假设"]
    r = next(r for r in range(1, a.max_row + 1) if str(a.cell(r, 1).value).startswith("期间已付分红"))
    a.cell(r, 1).value = None; wb.save(p)
    inp = V.read_inputs(p)
    dv = V.recompute(inp)[1]
    assert dv["nd"] == dv["nd0"]
    P = {k: (0.0 if str(k).startswith("sd_") else v) for k, v in MC.defaults({}).items()} | {"n_paths": 1}
    assert float(MC.simulate(inp, P)["ps"][0]) == pytest.approx(dv["ps"], abs=1e-6)


def _cf(**kw):
    return pd.DataFrame({k: [v * 1e8] for k, v in kw.items()}, index=["20250930"])


def test_期间分红_从筹资活动那行减去利息():
    got, note = C.paid_since(_cf(**{C.DIV_INT: 31.0}), _cf(利息费用=10.0), "20250930")
    assert got == pytest.approx(21.0) and "2025-09-30" in note and "回购" in note


def test_期间分红_利息大于该行时为零_没有季报时写明():
    assert C.paid_since(_cf(**{C.DIV_INT: 8.0}), _cf(利息费用=10.0), "20250930")[0] == 0
    got, note = C.paid_since(_cf(**{C.DIV_INT: 8.0}), _cf(利息费用=1.0), None)
    assert got == 0 and "没有" in note


def test_期间分红_利息费用取不到时不猜():
    got, note = C.paid_since(_cf(**{C.DIV_INT: 31.0}), _cf(营业收入=1.0), "20250930")
    assert got == pytest.approx(31.0) and "偏高" in note


def test_核对用的理论倍数用终值折现率(tmp_path):
    from openpyxl import load_workbook
    p, _ = _dv(tmp_path, "m.xlsx", roll=0.8, paid=0.0)
    w = load_workbook(p)["5_DCF"]
    at = {str(w.cell(r, 1).value): r for r in range(1, w.max_row + 1) if w.cell(r, 1).value}
    r = next(v for k, v in at.items() if k.startswith("模型理论倍数"))
    wt = next(v for k, v in at.items() if k.startswith("终值 WACC"))
    assert f"B{wt}-" in w.cell(r, 2).value


def test_期间增发收款从流出里减去_少数股东投入子公司的不算():
    """股数取最新，已含新股；收到的钱也要进净负债。"""
    cf = _cf(**{C.DIV_INT: 31.0, C.INVEST_IN: 50.0, C.INVEST_IN_MI: 8.0})
    got, note = C.paid_since(cf, _cf(利息费用=10.0), "20250930")
    assert got == pytest.approx(21.0 - 42.0) and "增发" in note


def test_手改终值税率低于法定时提示(tmp_path):
    _, inp = _dv(tmp_path, "w.xlsx", t_term=0.15)
    assert any("终值所得税率" in x for x in V.assumption_warnings(inp))
    _, inp = _dv(tmp_path, "w2.xlsx", t_term=0.25)
    assert not any("终值所得税率" in x for x in V.assumption_warnings(inp))
