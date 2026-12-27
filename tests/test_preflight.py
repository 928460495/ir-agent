"""开工前的检查：能不能建模。不联网，不调用模型。"""

from datetime import date

import pandas as pd

from ir_agent import preflight as P

AS_OF = date(2026, 6, 30)


def _cn(total, sales, years=(2023, 2024, 2025), cost=60.0):
    idx = [f"{y}1231" for y in years]
    return dict(income=pd.DataFrame({"营业总收入": total * 1e8, "营业收入": sales * 1e8, "营业成本": cost * 1e8}, index=idx),
                balance=pd.DataFrame({"资产总计": 200e8}, index=idx), cashflow=pd.DataFrame(index=idx))


def test_A股_普通公司可以_年报不足五年要说明():
    r = P.check_cn("688795", _cn(100.0, 98.0))
    assert r["ok"] is True and "3 年年报" in r["notes"][0]


def test_A股_东方财富这类以利息和手续费收入为主的拒绝():
    r = P.check_cn("300059", _cn(160.0, 35.0))
    assert r["ok"] is False and "手续费" in r["why"]


def test_A股_只有两年年报拒绝():
    assert P.check_cn("688795", _cn(100.0, 98.0, (2024, 2025)))["ok"] is False


def test_取不到数据时说没查成_不当作不能(monkeypatch):
    def down(*a, **k):
        raise ConnectionError("断网")

    monkeypatch.setattr(P.dcf, "_load", down)
    assert P.check("600519", AS_OF)["ok"] is None
