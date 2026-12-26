"""算法第二版（设计 2026-12-26）：工作簿公式、独立复算、蒙特卡洛三条路径一致，关键规则逐条手算。不联网。"""
import copy
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ashare_build as B
import ashare_mc as MC
import ashare_verify as V
from test_horizon_cn import OPEX, STEADY, load_cal


def _cal(ny=10, **dcf):
    cal = copy.deepcopy(load_cal()); y0 = int(cal["periods"]["proj"][0][:4])
    cal["periods"]["proj"] = [f"{y0 + i}E" for i in range(ny)]
    cal["judg"].update(opex_scen=OPEX, steady=STEADY)
    cal["gen"].update(amortizable=2.0, amortrate=.004, dso=110.0, dio=120.0, dpo=110.0, ocap=.07, oclp=.06, tax=.12)
    cal["interim"]["act"] = dict(sell=3.0, admin=6.5, rd=9.0, capex=18.0)
    cal["dcf"].update(dict(roll=.8, t_term=.25, beta_term=1.2, ke_adj=.003, nonop=9.8, bridge=dict(
        end="20260630", years=.4959, cash=46.0, debt=63.0, mi=25.0, note="测试")), **dcf)
    return cal


@pytest.fixture(scope="module", params=[10, 15])
def book(request, tmp_path_factory):
    p = str(tmp_path_factory.mktemp("v2") / f"n{request.param}.xlsx")
    B.build(_cal(request.param), p)
    return p


ZERO = {k: (0.0 if str(k).startswith("sd_") else v) for k, v in MC.defaults({}).items()} | {"n_paths": 2}


@pytest.mark.slow
def test_工作簿与独立复算一致(book):
    assert V.verify(book, quiet=True)[0] == []


@pytest.mark.slow
def test_三档都一致(tmp_path):
    p = str(tmp_path / "s.xlsx"); B.build(_cal(mi_mode=1), p); vals = {}
    assert V.verify_all_scenarios(p, quiet=True, values=vals) == []
    assert vals["Bull"] > vals["Base"] > vals["Bear"]


def test_模拟关掉随机就是模型(book):
    inp = V.read_inputs(book)
    assert MC.simulate(inp, ZERO)["ps"][0] == pytest.approx(V.recompute(inp)[1]["ps"], rel=1e-10)


def test_首年费用率与资本开支含已公布实际(book):
    inp = V.read_inputs(book); it = inp["it"]; full = V.live_paths(inp)
    rest = it["fy_rev"] - it["rev"]
    assert full["sell"][0] == pytest.approx((3.0 + .02 * rest) / it["fy_rev"])
    assert full["capex"][0] == pytest.approx((18.0 + inp["judged"]["capex"][0] * rest) / it["fy_rev"])
    assert full["sell"][1] == .02


def test_摊销到可摊销资产摊完为止(book):
    inp = V.read_inputs(book); rows, _ = V.recompute(inp)
    floor = inp["o"]["其他非流动资产"] - 2.0
    assert rows[0]["amt"] == pytest.approx(rows[0]["rev"] * .004)
    assert all(r["onca"] - (r["capex"] * inp["gen"]["资本开支投向无形/长期待摊的比重"] - r["ncx"] * (
        1 - inp["gen"]["非现金减值减记中固定资产占比"])) >= floor - 1e-9 or r["amt"] == 0 for r in rows)


def test_营运资金五年从实际走到目标(book):
    inp = V.read_inputs(book); o = inp["o"]
    now = o["应收票据及应收账款"] / o["基期营业总收入"] * 365
    assert V.wc_ratio(inp, "应收周转天数 DSO", 1) == pytest.approx(now + (110 - now) / 5)
    assert V.wc_ratio(inp, "应收周转天数 DSO", 5) == V.wc_ratio(inp, "应收周转天数 DSO", 9) == 110


def test_税率与折现率过渡_终值WACC用终值税率(book):
    inp = V.read_inputs(book); rows, dv = V.recompute(inp); D, G = inp["dcf"], inp["gen"]
    x = V.weights(inp)
    assert x[:5] == [0] * 5 and x[-1] == 1 and x[5] == pytest.approx(1 / (inp["ny"] - 5))
    wd = D["债务权重 D/(D+E)"]; ke = D["无风险利率 Rf"] + 1.2 * D["股权风险溢价 ERP"] + .003
    assert dv["wacc_term"] == pytest.approx((1 - wd) * ke + wd * D["债务成本 Kd"] * .75)
    last = rows[-1]; wc = rows[-2]["nwc"] - last["nwc"]
    assert last["fcff"] == pytest.approx(last["ebit"] * .75 + last["da"] - last["capex"] + wc + last["ncx"])
    cum, pv = 1.0, 0.0
    for r, w in zip(rows, x):
        k = 1 + dv["wacc"] + (dv["wacc_term"] - dv["wacc"]) * w
        cum *= k; pv += r["fcff"] / cum * k ** .5
    assert dv["pv"] == pytest.approx(pv) and dv["pvtv"] == pytest.approx(dv["tv"] / cum * k ** .5)


def test_净负债取季报_企业价值只扣到季报日(book):
    inp = V.read_inputs(book); rows, dv = V.recompute(inp); q = .4959
    assert dv["nd"] == pytest.approx(17.0)
    assert dv["ev"] == pytest.approx(dv["ev0"] * (1 + dv["wacc"]) ** .8 - rows[0]["fcff"] * q * (1 + dv["wacc"]) ** (.8 - q / 2))


def test_溢价为零时降级与正常公式同值(tmp_path):
    cal = _cal(); cal["judg"]["steady"] = {**STEADY, "终值ROIC溢价": {"bull": 0.0, "base": 0.0, "bear": 0.0}}
    p = str(tmp_path / "z.xlsx"); B.build(cal, p); inp = V.read_inputs(p); r = MC.simulate(inp, ZERO)
    assert r["degraded"] == 1 and r["ps"][0] == pytest.approx(V.recompute(inp)[1]["ps"], rel=1e-9)


def test_第二版缺行时报错_不悄悄用默认(tmp_path):
    from openpyxl import load_workbook
    p = str(tmp_path / "m.xlsx"); B.build(_cal(), p); wb = load_workbook(p); a = wb["1_假设"]
    r = next(r for r in range(1, a.max_row + 1) if a.cell(r, 1).value == "桥：有息负债")
    a.cell(r, 1).value = None; wb.save(p)
    with pytest.raises(KeyError):
        V.read_inputs(p)
