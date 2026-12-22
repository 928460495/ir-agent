"""A 股股权风险溢价 = 1 ÷ 上证综指滚动市盈率 − 十年期国债利率，限 4%–7%；永续增长率不超过国债利率
（spec 2026-12-22-batch1 §4）。"""
import datetime as dt
import sys
from types import SimpleNamespace

import pandas as pd
import pytest

import ashare_calibrate as C
import ashare_data as D
from test_asof_quote import _offline, cal_dict  # noqa: F401 —— 同一份离线夹具

AS = dt.date(2026, 12, 21)
RF = 0.015


def _pe(monkeypatch, *rows, seen=None):
    def f(symbol, start_date, end_date):
        if seen is not None:
            seen.update(symbol=symbol, end=end_date)
        if not rows:
            raise RuntimeError("连不上")
        return pd.DataFrame([{"日期": dt.date.fromisoformat(d), "滚动市盈率": v} for d, v in rows])
    monkeypatch.setitem(sys.modules, "akshare", SimpleNamespace(stock_zh_index_hist_csindex=f))


def test_正常取数_用早于时点的最近一条(monkeypatch):
    seen = {}
    _pe(monkeypatch, ("2026-12-17", 15.0), ("2026-12-18", 14.55), ("2026-12-21", 10.0), seen=seen)
    x = D.erp_input(RF, AS)
    assert seen["symbol"] == "000001"
    assert (x["name"], x["value"], x["date"], x["status"], x["why"]) == ("股权风险溢价", 0.0537, "2026-12-18", "live", "")
    assert "14.55" in x["source"] and "上证综指" in x["source"]


@pytest.mark.parametrize("pe,value,raw,side", [(25.0, 0.04, "2.50%", "下限"), (9.0, 0.07, "9.61%", "上限")])
def test_碰到上下限_写明限制前的值(monkeypatch, pe, value, raw, side):
    _pe(monkeypatch, ("2026-12-18", pe))
    x = D.erp_input(RF, AS)
    assert (x["value"], x["status"]) == (value, "clamped") and raw in x["why"] and side in x["why"]


@pytest.mark.parametrize("rows", [(), (("2026-12-01", 14.5),), (("2026-12-21", 14.5),), (("2026-12-18", -3.0),),
                                  (("2026-12-18", 0.0),), (("2026-12-18", 0.1455),), (("2026-12-18", 1455.0),), (("2026-12-18", float("inf")),), (("2026-12-18", None),)])
def test_取不到_过旧_只有时点当日_无效值_都退回固定值并告警(monkeypatch, rows):
    _pe(monkeypatch, *rows)
    x = D.erp_input(RF, AS)
    assert (x["value"], x["status"], x["date"]) == (0.06, "constant", "") and "上证综指" in x["why"]
    assert D.rate_label(x).startswith("⚠ 用了常量")


@pytest.mark.parametrize("rf,g", [(0.0175, 0.0175), (0.035, 0.03)])
def test_校准_永续增长率不超过国债利率_ERP用同一个利率(monkeypatch, cal_dict, rf, g):
    _offline(monkeypatch, cal_dict, {})
    got = {}
    real = D.erp_input
    monkeypatch.setattr(D, "erp_input", lambda r, a=None: got.update(rf=r, as_of=a) or real(r, a))
    cal = C.calibrate("600183", 10, stmts=cal_dict["stmts"], as_of=dt.date(2026, 10, 21),
                      rf=dict(value=rf, date="2026-10-20", source="账本"))
    assert cal["dcf"]["g"] == g and cal["judg"]["growth"][-1] == pytest.approx(g, abs=1e-4)
    assert got == dict(rf=rf, as_of=dt.date(2026, 10, 21))
    item = cal["meta"]["rate_inputs"][1]
    assert cal["dcf"]["erp"] == item["value"] == pytest.approx(min(0.07, max(0.04, 1 / 14.55 - rf)), abs=1e-4)


@pytest.mark.live
def test_真实接口_上证滚动市盈率():
    x = D.erp_input(RF)
    assert x["status"] in ("live", "clamped"), x["why"]
