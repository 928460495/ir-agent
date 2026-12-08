# -*- coding: utf-8 -*-
"""新浪日线不可用时取价退到腾讯（2026-12-08，格力 000651 阶段三崩溃）。不联网。

新浪 stock.finance.sina.com.cn 间歇性 SSLEOF / 读超时，而 close_asof / fetch_prices / fetch_index
只走新浪 —— 一个源抖动就让整个阶段三崩溃。β 回归要前复权；腾讯前复权也拿不到时退回不复权并标注
（用户 2026-12-08 定）。
"""
import datetime as dt
import os
import sys

import pandas as pd
import pytest
import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ashare_data as D

DAYS = [d.date().isoformat() for d in pd.bdate_range("2020-11-02", "2026-12-04")]
AS_OF = dt.date(2026, 12, 6)
# fetch_prices / fetch_index 取今天往回 6 年（366×6 天）
IN_WINDOW = sum(d >= (dt.date.today() - dt.timedelta(days=366 * 6)).isoformat() for d in DAYS)


class _Resp:
    def __init__(self, js):
        self._js = js

    def raise_for_status(self):
        pass

    def json(self):
        return self._js


def _sina_down(monkeypatch):
    import akshare as ak

    def boom(*a, **k):
        raise requests.exceptions.SSLError("EOF occurred in violation of protocol")
    monkeypatch.setattr(ak, "stock_zh_a_daily", boom)
    monkeypatch.setattr(ak, "stock_zh_index_daily", boom)


def _raw(i: int) -> float:
    return 40.0 + i * 0.01


def _tencent(monkeypatch, *, fq_key="qfqday", calls=None, ignore_end=False, qfq=None):
    """腾讯日 K 桩：param = 代码,day,起,止,根数,复权；回区间内最后 n 根（与真接口一样每页 ≤640）。
    fq_key：复权接口回哪个键（真接口前复权回 qfqday；只回 day 的就是不复权数据）。
    qfq(i, 日期) -> 前复权价；不给就与不复权相同（区间里没有分红）。"""
    def get(url, params=None, timeout=None, **k):
        sym, _, beg, end, n, *rest = params["param"].split(",")
        fq = rest[0] if rest else ""
        if calls is not None:
            calls.append((url.rsplit("/", 2)[-2], beg, end, fq))
        hi = DAYS[-1] if ignore_end else end
        px = (lambda i, d: qfq(i, d)) if (fq and qfq) else (lambda i, d: _raw(i))
        sel = [(d, px(i, d)) for i, d in enumerate(DAYS) if beg <= d <= hi][-int(n):]
        rows = [[d, "0", f"{c:.3f}", "0", "0", "0"] for d, c in sel]
        key = fq_key if fq else "day"
        return _Resp({"code": 0, "data": {sym: {key: rows}}})
    monkeypatch.setattr(requests, "get", get)


# 两次除息（真实腾讯：前复权 = 不复权 − 之后才派的累计分红，即等差复权）
EX = {DAYS[-400]: 2.0, DAYS[-150]: 1.0}


def _subtractive(i, d):
    return _raw(i) - sum(v for x, v in EX.items() if x > d)


def test_收盘_新浪失败退到腾讯并写明来源(monkeypatch):
    _sina_down(monkeypatch)
    _tencent(monkeypatch)
    day, px, src = D.close_asof("000651", AS_OF)
    assert day == dt.date(2026, 12, 4) and abs(px - (40.0 + (len(DAYS) - 1) * 0.01)) < 1e-6
    assert "腾讯" in src and "新浪" in src


def test_收盘_新浪正常时来源是新浪(monkeypatch):
    import akshare as ak
    monkeypatch.setattr(ak, "stock_zh_a_daily", lambda **k: pd.DataFrame(
        {"date": ["2026-12-03", "2026-12-04"], "close": [40.09, 40.6]}))
    day, px, src = D.close_asof("000651", AS_OF)
    assert (day, px) == (dt.date(2026, 12, 4), 40.6) and src == "新浪日线"


def test_前复权序列_新浪失败_腾讯按分红等比重建_分页拼全(monkeypatch):
    _sina_down(monkeypatch)
    calls = []
    _tencent(monkeypatch, calls=calls)
    df = D.fetch_prices("000651")
    assert len(df) == IN_WINDOW and df.index.is_monotonic_increasing and not df.index.duplicated().any()
    assert sum(c[3] == "qfq" for c in calls) >= 3 and sum(c[3] == "" for c in calls) >= 3
    assert "腾讯" in df.attrs["src"] and "等比" in df.attrs["src"] and "⚠" not in df.attrs["src"]


def test_腾讯前复权是等差复权_按分红等比重建_日收益与等比口径一致(monkeypatch):
    """2026-12-09 格力：腾讯前复权减去累计分红，直接拿来回归 β 0.74→0.88。"""
    import numpy as np
    _sina_down(monkeypatch)
    _tencent(monkeypatch, qfq=_subtractive)
    df = D.fetch_prices("000651")
    raw = pd.Series({pd.Timestamp(d): _raw(i) for i, d in enumerate(DAYS)}).reindex(df.index)
    div = pd.Series({pd.Timestamp(d): v for d, v in EX.items()}).reindex(df.index).fillna(0.0)
    want = np.log((raw + div) / raw.shift(1)).dropna()
    got = np.log(df["close"]).diff().dropna()
    assert (got - want).abs().max() < 1e-6
    assert abs(df["close"].iloc[-1] - raw.iloc[-1]) < 1e-9                    # 锚在最新价（前复权）
    assert "等比" in df.attrs["src"] and "⚠" not in df.attrs["src"]


@pytest.mark.parametrize("bad", [
    lambda i, d: _raw(i) * 0.9,                                    # 累计分红不呈阶梯（每天都变）
    lambda i, d: _raw(i) + (1.0 if d > DAYS[-300] else 0.0),       # 负的「分红」
    lambda i, d: _raw(i) - (30.0 if d < DAYS[-300] else 0.0),      # 一步分红超过前收的三成
])
def test_腾讯前复权口径不像等差复权_不重建_退不复权并标注(monkeypatch, bad):
    _sina_down(monkeypatch)
    _tencent(monkeypatch, qfq=bad)
    df = D.fetch_prices("000651")
    assert "⚠" in df.attrs["src"] and "不复权" in df.attrs["src"]


def test_腾讯复权接口只回不复权数据_不当前复权用_退不复权并标注(monkeypatch):
    _sina_down(monkeypatch)
    _tencent(monkeypatch, fq_key="day")
    df = D.fetch_prices("000651")
    assert len(df) == IN_WINDOW
    assert "⚠" in df.attrs["src"] and "不复权" in df.attrs["src"]


def test_分页接口不理会截止日也不死循环(monkeypatch):
    _sina_down(monkeypatch)
    calls = []
    _tencent(monkeypatch, calls=calls, ignore_end=True)
    df = D.fetch_prices("000651")
    # 等比重建要取不复权与前复权两条序列：每条都翻页止住（≤3 页）
    assert all(sum(c[3] == fq for c in calls) <= 3 for fq in ("qfq", ""))
    assert len(df) > 0 and not df.index.duplicated().any()


def test_各源都失败_DataError列出每个源的原因(monkeypatch):
    _sina_down(monkeypatch)

    def down(*a, **k):
        raise requests.exceptions.ConnectionError("refused")
    monkeypatch.setattr(requests, "get", down)
    with pytest.raises(D.DataError, match="新浪.*腾讯"):
        D.fetch_prices("000651")
    with pytest.raises(D.DataError, match="新浪.*腾讯"):
        D.close_asof("000651", AS_OF)


def test_指数_新浪失败退到腾讯(monkeypatch):
    _sina_down(monkeypatch)
    _tencent(monkeypatch)
    ix = D.fetch_index()
    assert len(ix) == IN_WINDOW and "腾讯" in ix.attrs["src"]
