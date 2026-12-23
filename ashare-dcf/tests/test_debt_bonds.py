"""应付债券计入有息负债（2026-12-24）：此前落进倒挤的「其他非流动负债」，权重、利率、净负债都少算。不联网。"""
import copy
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ashare_calibrate as C
from test_fin_bridge import _bal, P
from test_horizon_cn import _build, cal10
from openpyxl import load_workbook


def test_期初长期债务含应付债券_恒等不变():
    a = C.opening_balances(_bal(长期借款=3.0, 负债合计=700.0), P)
    b = C.opening_balances(_bal(长期借款=3.0, 应付债券=20.0, 负债合计=700.0), P)
    assert b["lt"] == pytest.approx(23.0)
    assert b["oncl"] == pytest.approx(a["oncl"] - 20.0)
    assert b["_check"] == pytest.approx(0, abs=1e-6)


def test_一个合计函数():
    assert C.debt_total(_bal(短期借款=1.0, 长期借款=3.0, 应付债券=20.0), P) == pytest.approx(1 + 0.4 + 3 + 20)


def test_工作簿历史列也含应付债券(tmp_path):
    cal = copy.deepcopy(cal10())
    bs = cal["stmts"]["balance"]; last = cal["periods"]["annual"][-2]     # 最近一年那列是公式，查前一年
    ref = _build(tmp_path, copy.deepcopy(cal), "a.xlsx")
    bs["应付债券"] = 0.0
    bs.loc[last, "应付债券"] = 7e8
    got = _build(tmp_path, cal, "b.xlsx")
    x, y = (load_workbook(p)["3_资产负债表"] for p in (ref, got))
    c = next(c for c in range(2, 12) if str(x.cell(5, c).value) == f"{last[:4]}A")
    assert str(y.cell(22, 1).value).startswith("长期借款") and "应付债券" in y.cell(22, 1).value
    assert y.cell(22, c).value - (x.cell(22, c).value or 0) == pytest.approx(7)
    assert x.cell(23, c).value - y.cell(23, c).value == pytest.approx(7)
