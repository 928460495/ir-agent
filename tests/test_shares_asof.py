"""回看历史时点的市值用当时的股本（spec 2026-12-22-batch2 §4.3）：此前用今天的股本，之后送转过就会错。不联网。"""
from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal as D

import pytest

from ir_agent import pipeline, relval_data
from ir_agent.ledger import Fact, Method
from ir_agent.sources import fetch_status, quotes
from ir_agent.sources import shares_cn as SH
from ir_agent.sources.snapshot import SnapshotStore
from tests.test_relval_data import AS_OF, facts_years, fake_r

DAY = date(2026, 10, 21)
YI = D(100_000_000)


@pytest.mark.parametrize("sc,em,live,want,warn", [
    # 之后 10 送 10：账本与东财一致，用当时的
    ("12", "12.01", "24", "12.01", ""),
    # 报告期后、时点前送转：东财与今天的一致，账本还没更新 —— 用东财
    ("12", "24", "24", "24", ""),
    # 面值 0.1 元（紫金矿业）：账本股本是金额，换成股数
    ("26.58", "265.8", "265.8", "265.8", ""),
    # 比亚迪 2025-06-30 实测：东财的数与两边都对不上 —— 用账本并提醒
    ("30.39", "54.95", "91.17", "30.39", "对不上"),
    ("12", None, "24", "12", "没能与东财核对"),
    ("2.658", None, "26.58", "26.58", "没能与东财核对"),
    (None, "12", "24", "12", "账本没有"),
    (None, None, "24", "24", "用今天的股本"),
])
def test_三个来源怎么定(sc, em, live, want, warn):
    v = lambda x: None if x is None else D(x) * YI
    got, why = SH.settle(v(sc), v(em), v(live))
    assert got == D(want) * YI and (warn in why if warn else why == "")


def _cap(per, day, v):
    return Fact("share_capital", D(v), "元", per, day, "em", Method.REPORTED)


def test_账本股本取时点前已披露的最近一期():
    fs = [_cap("2025FY", date(2026, 3, 30), 10), _cap("2026H1", date(2026, 8, 28), 12), _cap("2026Q1-Q3", date(2026, 10, 30), 24)]
    assert SH.capital_at(fs, DAY) == D(12) and SH.capital_at([], DAY) is None


def test_东财股本按批取_出错抛出(monkeypatch):
    seen = []

    class R:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"code": 0, "result": {"data": [{"SECURITY_CODE": "600183", "TOTAL_SHARES": 2429003670}]}}
    monkeypatch.setattr(SH.requests, "get", lambda url, params=None, **k: seen.append(params["filter"]) or R())
    codes = [f"{600000 + i}" for i in range(150)]
    assert SH.em_shares(codes, DAY) == {"600183": D(2429003670)} and len(seen) == 2
    assert "TRADE_DATE='2026-10-21'" in seen[0] and '"600000"' in seen[0]
    monkeypatch.setattr(R, "json", lambda self: {"code": 9501})
    with pytest.raises(fetch_status.SourceError):
        SH.em_shares(["600183"], DAY)


def _live():
    return {"code": "600183", "as_of": datetime(2026, 11, 17, 15, 0), "last": D("60"), "market_cap": D("60") * 24 * YI}


def _quote(monkeypatch, tmp_path, em, capital):
    monkeypatch.setattr(quotes, "fetch_quote", lambda sym: _live())
    monkeypatch.setattr(quotes, "close_asof", lambda sym, d: (DAY, D("100")))
    monkeypatch.setattr(SH, "em_shares", em)
    warns = []
    res = pipeline._quote_facts("600183", SnapshotStore(tmp_path), cross_check=False, as_of=DAY, capital=capital, warnings=warns)
    return {x.key: x for x in res.facts}["market_cap"], warns


def test_本公司历史市值用当时的股本(monkeypatch, tmp_path):
    f, warns = _quote(monkeypatch, tmp_path, lambda codes, day: {"600183": 12 * YI}, 12 * YI)
    assert f.value == D(100) * 12 * YI and warns == []


def test_本公司股本没核对上时提醒(monkeypatch, tmp_path):
    def boom(codes, day):
        raise fetch_status.SourceError("东财股本", "error", "超时")
    f, warns = _quote(monkeypatch, tmp_path, boom, 12 * YI)
    assert f.value == D(100) * 12 * YI and len(warns) == 1 and "2026-10-21" in warns[0] and "没能与东财核对" in warns[0]


def _peers(monkeypatch, em):
    live = {"market_cap": D(50) * 24, "last": D(50), "code": "", "name": "", "as_of": datetime(2026, 11, 17, 15)}
    monkeypatch.setattr(relval_data, "fetch_quotes", lambda s, **k: ({"002384": live, "002463": dict(live)}, [("U", "R")]))
    monkeypatch.setattr(relval_data, "close_asof", lambda s, d: (AS_OF, D(100)))
    monkeypatch.setattr(SH, "em_shares", em)


def _facts(cap):
    f = facts_years()
    f[("share_capital", "2026H1")] = _cap("2026H1", date(2026, 8, 28), cap)
    return f


def test_同业历史市值用当时的股本_对不上的汇成一条(monkeypatch, tmp_path):
    asked = []

    def em(codes, day):
        asked.append(day)
        return {"002384": D(12), "002463": D(17)}
    _peers(monkeypatch, em)
    r = lambda: fake_r({"002384": _facts(12), "002463": _facts(12)})
    _, sample, _, _, _, notes = relval_data.gather(r(), AS_OF, tmp_path)
    assert {o.code: o.market_cap for o in sample} == {"002384": D(1200), "002463": D(1200)}
    hit = [n for n in notes if "股本" in n]
    assert len(hit) == 1 and "1 家" in hit[0] and "002463" in hit[0] and "002384" not in hit[0]
    relval_data.gather(r(), AS_OF, tmp_path)
    assert len(asked) == 1                                            # 落盘，重跑不再问


def test_同业股本接口出错不落盘_恢复后重取(monkeypatch, tmp_path):
    def boom(codes, day):
        raise fetch_status.SourceError("东财股本", "error", "超时")
    _peers(monkeypatch, boom)
    r = lambda: fake_r({"002384": _facts(12), "002463": _facts(12)})
    notes = relval_data.gather(r(), AS_OF, tmp_path)[-1]
    assert any("2 家" in n and "没能与东财核对" in n for n in notes)
    _peers(monkeypatch, lambda codes, day: {"002384": D(12), "002463": D(12)})
    assert not any("股本" in n for n in relval_data.gather(r(), AS_OF, tmp_path)[-1])


def test_估值引擎用账本推出的当时股本():
    from ir_agent import dcf
    from ir_agent.ledger import FactLedger
    led = FactLedger()
    p = DAY.isoformat()
    led.put(Fact("market_cap", D(1200) * YI, "元", p, DAY, "t", Method.REPORTED))
    led.put(Fact("last_price", D(100), "元", p, DAY, "t", Method.REPORTED))
    assert dcf.ledger_shares(led, DAY) == pytest.approx(12.0)
    assert dcf.ledger_shares(led, date(2026, 10, 1)) is None and dcf.ledger_shares(None, DAY) is None
