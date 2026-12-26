"""期初口径（设计 2026-12-26）：税率、营运资金目标、可摊销资产、最近一期季报的权益桥。不联网。"""
import os
import sys

import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ashare_calibrate as C
import opening as OP

Y, Q = "20251231", "20260930"


def _t(**kw):
    """{科目: (年报, 三季报)} 亿元 → 报表（元）。"""
    return pd.DataFrame({k: [None if x is None else x * 1e8 for x in v] for k, v in kw.items()}, index=[Y, Q])


def test_税率的分母不含联营合营收益():
    inc = _t(利润总额=(100.0, 80.0), 所得税费用=(15.0, 12.0), 对联营企业和合营企业的投资收益=(40.0, None))
    assert OP.tax_at(inc, Y) == pytest.approx(15 / 60) and OP.tax_at(inc, Q) == pytest.approx(.15)
    assert OP.tax_at(_t(利润总额=(-5.0, 1.0), 所得税费用=(1.0, 1.0)), Y) is None


def test_税率取中位数_今年相差不大用今年_相差大写明():
    assert OP.tax_rate([.15, .40, .16])[0] == pytest.approx(.16)
    assert OP.tax_rate([.15, .15, .16], .17)[0] == pytest.approx(.17)
    v, note = OP.tax_rate([.15, .15, .16], .30)
    assert v == pytest.approx(.15) and "未采用" in note
    v, note = OP.tax_rate([None, None])
    assert v == .25 and "请核对" in note


def test_营运资金目标():
    assert OP.wc_target([50, 52, 51, 53]) == pytest.approx(52)
    assert OP.wc_target([40, 50, 60, 75]) == 75                   # 四年同向且明显偏离
    assert OP.wc_target([None]) == 0


def test_附注里的金融资产比例用到其他年份():
    bal = _t(一年内到期的非流动资产=(10.0, 20.0))
    got = OP.notes_at(bal, Q, Y, {"nca1y_fin": 4e8, "encumbered": {"冻结": 1e8}})
    assert got == {"nca1y_fin": pytest.approx(8e8)}
    assert OP.notes_at(bal, Q, Y, None) is None and OP.notes_at(bal, Q, Y, {"encumbered": {}}) is None


def _bal(**kw):
    base = dict(流动资产合计=(200.0, 220.0), 非流动资产合计=(100.0, 100.0), 货币资金=(50.0, 70.0), 交易性金融资产=(5.0, 6.0),
                负债合计=(120.0, 130.0), 流动负债合计=(80.0, 90.0), 短期借款=(20.0, 25.0), 长期借款=(30.0, 31.0),
                应付债券=(None, 4.0), 少数股东权益=(8.0, 9.0), 长期股权投资=(3.0, 3.5), 其他权益工具投资=(2.0, 2.5),
                资产总计=(300.0, 320.0))
    return _t(**{**base, **kw})


def test_桥取最近一期季报():
    b = OP.bridge(_bal(), Y, Q, C.opening_balances)
    assert (b["cash"], b["debt"], b["mi"], b["nonop"]) == pytest.approx((76, 60, 9, 6))
    assert b["end"] == Q and b["years"] == pytest.approx(273 / 365, abs=1e-4)


def test_没有季报或季报缺数时整段用年报():
    a = OP.bridge(_bal(), Y, None, C.opening_balances)
    b = OP.bridge(_bal(货币资金=(50.0, None)), Y, Q, C.opening_balances)
    for x in (a, b):
        assert (x["cash"], x["debt"], x["mi"], x["nonop"], x["years"]) == pytest.approx((55, 50, 8, 5, 0))
    assert "没有取到" in b["note"]


def test_受限资金沿用年报_负债骤减时提示():
    b = OP.bridge(_bal(短期借款=(20.0, 1.0), 长期借款=(30.0, 1.0), 应付债券=(None, None)), Y, Q, C.opening_balances,
                  {"encumbered": {"冻结": 6e8}})
    assert b["cash"] == pytest.approx(70) and "沿用年报" in b["note"] and "请核对" in b["note"]


def test_可摊销资产():
    bal = _bal(无形资产=(6.0, None), 长期待摊费用=(1.0, None))
    assert OP.amortizable(bal, Y, 40.0)[0] == pytest.approx(7)
    assert OP.amortizable(_bal(), Y, 40.0)[0] == 40.0             # 没有明细：不设上限


def test_首年实际只给取到的():
    inc = _t(销售费用=(9.0, 5.0), 管理费用=(9.0, None)); cf = _t(**{OP.CAPEX: (9.0, 4.0)})
    assert OP.first_year(inc, cf, Q) == {"sell": 5.0, "capex": 4.0} and OP.first_year(inc, cf, None) == {}
