"""A 股折现率输入（spec 2026-12-22-discount-rate-inputs）：东财 → 中债曲线 → 常量；用了常量必须说得出来。"""
import datetime as dt
import sys
from types import SimpleNamespace

import pandas as pd
import pytest

import ashare_calibrate as C
import ashare_data as D

AS = dt.date(2026, 12, 21)


from test_asof_quote import cal_dict  # noqa: E402,F401 —— 同一份离线夹具


def _ak(monkeypatch, em=None, cb=None):
    def f(x):
        def g(**k):
            if x is None:
                raise RuntimeError("连不上")
            return x
        return g
    monkeypatch.setitem(sys.modules, "akshare", SimpleNamespace(bond_zh_us_rate=f(em), bond_china_yield=f(cb)))


def _em(*rows):
    return pd.DataFrame([dict(日期=dt.date.fromisoformat(d), 中国国债收益率10年=v) for d, v in rows])


def _cb(*rows):
    return pd.DataFrame([{"曲线名称": n, "日期": dt.date.fromisoformat(d), "10年": v} for n, d, v in rows])


def test_上游给了就用上游的(monkeypatch):
    _ak(monkeypatch)
    x = D.riskfree_input(AS, dict(value=0.01515, date="2026-12-21", source="账本 东财"))
    assert (x["value"], x["status"], x["name"]) == (0.01515, "live", "无风险利率")


def test_东财按时点取(monkeypatch):
    _ak(monkeypatch, _em(("2026-12-18", 1.5054), ("2026-12-22", 1.6)))
    x = D.riskfree_input(AS)
    assert (x["value"], x["date"], x["status"]) == (0.015054, "2026-12-18", "live")


def test_东财不行退到中债_只认国债曲线_早于时点(monkeypatch):
    _ak(monkeypatch, None, _cb(("中债国债收益率曲线", "2026-12-18", 1.5054), ("中债中短期票据收益率曲线(AAA)", "2026-12-18", 1.9),
                               ("中债国债收益率曲线", "2026-12-21", 1.515)))
    x = D.riskfree_input(AS)
    assert (x["value"], x["date"], x["status"]) == (0.015054, "2026-12-18", "backup") and "中债" in x["source"]


@pytest.mark.parametrize("em", [None, _em(("2026-11-20", 1.58))])
def test_都不行才用常量(monkeypatch, em):
    _ak(monkeypatch, em)
    x = D.riskfree_input(AS)
    assert (x["value"], x["status"], x["date"]) == (0.01681, "constant", "") and "东财" in x["why"] and "中债" in x["why"]


def test_校准结果带来源记录_ERP标为固定假设(monkeypatch, cal_dict):
    from test_asof_quote import _offline
    _offline(monkeypatch, cal_dict, {})
    kw = dict(stmts=cal_dict["stmts"], as_of=dt.date(2026, 10, 21))
    rf, erp = C.calibrate("600183", 10, **kw)["meta"]["rate_inputs"]
    assert (rf["value"], rf["status"]) == (0.0181, "live")
    assert (erp["name"], erp["value"], erp["status"]) == ("股权风险溢价", 0.06, "assumption")
    cal = C.calibrate("600183", 10, rf=dict(value=0.0175, date="2026-10-20", source="账本"), **kw)
    assert cal["dcf"]["rf"] == 0.0175 and cal["meta"]["rf_date"] == "2026-10-20"
