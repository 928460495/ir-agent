"""旧工作簿（没有「算法版本」一行）的估值日滚动：净负债从年末推算到评估日，只减期间实际分红（2026-12-24）。

2026-12-26 起新工作簿直接取最近一期季报（见 test_v2_rules）；磁盘上的旧工作簿仍按它自己的规则复算。不联网。"""
import copy
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ashare_mc as MC
import ashare_verify as V
from test_horizon_cn import OPEX, STEADY, _build, cal10


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    cal = copy.deepcopy(cal10(opex_scen=OPEX, steady=STEADY)); cal["dcf"]["roll"] = 0.8
    return V.read_inputs(_build(tmp_path_factory.mktemp("r"), cal))


def _old(base, paid, **dcf):
    inp = copy.deepcopy(base); inp["ver"] = 1; inp["dcf"].update({"期间已付分红与回购": paid, **dcf})
    return inp


def _mc(inp):
    P = {k: (0.0 if str(k).startswith("sd_") else v) for k, v in MC.defaults({}).items()} | {"n_paths": 1}
    return float(MC.simulate(inp, P)["ps"][0])


def test_分红为零且没有利息时_权益按折现率整体滚动(base):
    inp = _old(base, 0.0, **{"非经营资产（加回）": 0.0})
    inp["gen"]["有息负债利率"] = inp["gen"]["现金收益率"] = 0.0
    dv = V.recompute(inp)[1]
    zero = copy.deepcopy(inp); zero["dcf"]["估值基准日滚动年数"] = 0.0
    d0 = V.recompute(zero)[1]
    assert dv["ev"] - dv["nd"] == pytest.approx(d0["ev"] * (1 + dv["wacc"]) ** 0.8 - d0["nd"])


def test_分红一分不多一分不少(base):
    a, b = (V.recompute(_old(base, x))[1] for x in (0.0, 9.0))
    assert a["gx"] - b["gx"] == pytest.approx(9.0) and b["ev"] == pytest.approx(a["ev"])


def test_更早的工作簿没有分红一行_用年末净负债(base):
    dv = V.recompute(_old(base, None))[1]
    assert dv["nd"] == dv["nd0"]


@pytest.mark.parametrize("paid", [9.0, None])
def test_旧规则下模拟与复算一致(base, paid):
    inp = _old(base, paid)
    assert _mc(inp) == pytest.approx(V.recompute(inp)[1]["ps"], abs=1e-6)


def test_旧规则没有过渡_整段一个折现率与税率(base):
    inp = _old(base, 9.0); rows, dv = V.recompute(inp); t = inp["gen"]["实际所得税率"]
    assert dv["pv"] == pytest.approx(sum(r["fcff"] / (1 + dv["wacc"]) ** (i + .5) for i, r in enumerate(rows)))
    assert rows[-1]["ni"] == pytest.approx(rows[-1]["op"] * (1 - t))


def test_核对用的理论倍数用终值折现率(tmp_path):
    from openpyxl import load_workbook
    w = load_workbook(_build(tmp_path, cal10(opex_scen=OPEX, steady=STEADY), "m.xlsx"))["5_DCF"]
    at = {str(w.cell(r, 1).value): r for r in range(1, w.max_row + 1) if w.cell(r, 1).value}
    r = next(v for k, v in at.items() if k.startswith("模型理论倍数"))
    wt = next(v for k, v in at.items() if k.startswith("终值 WACC"))
    assert f"B{wt}-" in w.cell(r, 2).value


def test_手改终值税率低于法定时提示(base):
    f = lambda t: V.assumption_warnings(_old(base, 0.0, **{"终值所得税率 t_term": t}))
    assert any("终值所得税率" in x for x in f(.15)) and not any("终值所得税率" in x for x in f(.25))
