"""full._load_segments：A 股分部与产销量进账本、落盘、各阶段读回（spec 2026-12-05 6.1 接入位置）。"""
import json
from datetime import date
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace

import pytest

from ir_agent import full
from ir_agent.ledger import Fact, FactLedger, Method
from ir_agent.sources import annual_pdf, annual_segments, em_mainop
from ir_agent.sources.snapshot import SnapshotStore

FIX = Path(__file__).parent / "fixtures"
AS_OF = date(2026, 5, 1)


def _run(tmp_path, code="600519", period="2025FY"):
    led = FactLedger()
    store = SnapshotStore(tmp_path / "snap")
    for per, when in (("2025FY", date(2026, 4, 17)), ("2024FY", date(2025, 4, 3))):
        led.put(Fact("revenue", D("172000000000"), "元", per, when, "em_g_income_x", Method.REPORTED))
    return SimpleNamespace(code=code, period=period, ledger=led, store=store, warnings=[],
                           annual_url="http://static.cninfo.com.cn/finalpage/2026-04-17/1225114741.PDF")


@pytest.fixture
def calls(monkeypatch):
    n = {"fetch": 0, "download": 0}
    payload = json.loads((FIX / "em_mainop_600519.json").read_text(encoding="utf-8"))

    def fetch(code, store):
        n["fetch"] += 1
        from datetime import datetime
        sid = store.save("em_mainop", payload, em_mainop.API, datetime(2026, 5, 1, 9))
        return payload["result"]["data"], sid

    def download(url, cache_dir=None):
        n["download"] += 1
        return b"%PDF"

    monkeypatch.setattr(em_mainop, "fetch", fetch)
    monkeypatch.setattr(annual_pdf, "_download", download)
    monkeypatch.setattr(annual_segments, "pages_of",
                        lambda data: (FIX / "annual_seg_600519.txt").read_text(encoding="utf-8").split("\f"))
    return n


def _seg(r):
    return [f for b in r.ledger._facts.values() for f in b               # noqa: SLF001
            if f.key.startswith(("seg_", "vol_"))]


def test_写进账本且都可溯源(tmp_path, calls):
    r = _run(tmp_path)
    md, pr, err = full._load_segments("600519", r, AS_OF)
    assert err == ""
    f = r.ledger.get("seg_rev.industry.酒类", "2025FY", AS_OF)
    assert f.value == D("168774585187.65") and f.source_id.startswith("em_mainop")
    assert f.as_of == date(2026, 4, 17)
    assert r.ledger.get("seg_rev.channel.直销", "2025FY", AS_OF).source_id.startswith("annual_segments")
    assert r.ledger.get("vol_sales.酒类", "2025FY", AS_OF).value == D("85104.14")
    for g in _seg(r):
        r.store.load(g.source_id)                      # 每个数都能反查到快照
    assert any(w.startswith("分部收入：") for w in r.warnings)
    assert "分部" in md


def test_第二次调用读回_不再联网(tmp_path, calls):
    r1 = _run(tmp_path)
    full._load_segments("600519", r1, AS_OF)
    r2 = _run(tmp_path)
    full._load_segments("600519", r2, AS_OF)
    assert calls == {"fetch": 1, "download": 1}
    key = lambda f: (f.key, f.period, f.value, f.source_id, f.as_of, f.method, f.derived_from)
    assert sorted(map(key, _seg(r1))) == sorted(map(key, _seg(r2)))
    assert [w for w in r2.warnings if w.startswith("分部收入：")] == \
           [w for w in r1.warnings if w.startswith("分部收入：")]


def test_十年分业务随缓存读回_只在引用区(tmp_path, calls, monkeypatch):
    from ir_agent import citable

    one = em_mainop.fetch

    def ten(code, store):                             # 存档只有一年，照着补出往年
        rows, sid = one(code, store)
        now = [x for x in rows if str(x["REPORT_DATE"]).startswith("2025-12-31")]
        return [{**x, "REPORT_DATE": f"{y}-12-31 00:00:00"} for y in range(2016, 2026) for x in now], sid

    monkeypatch.setattr(em_mainop, "fetch", ten)

    def run():
        r = _run(tmp_path)
        for y in range(2016, 2024):
            r.ledger.put(Fact("revenue", D("172000000000"), "元", f"{y}FY", date(y + 1, 4, 1), "em_g_income_x", Method.REPORTED))
        full._load_segments("600519", r, AS_OF)
        return r

    r1, r2 = run(), run()
    long = [c for c in citable.cites(r1.ledger) if c.key.startswith("cite.seg_")]
    assert calls["fetch"] == 1 and long and long == list(citable.cites(r2.ledger))
    old = {f.period for f in _seg(r1)}
    assert {"2024FY", "2025FY"} <= old and min(old) >= "2023FY"            # 账本里仍只有近三年
    assert min(c.period for c in long) < "2023FY"


def test_东财失败全走年报(tmp_path, calls, monkeypatch):
    def boom(code, store):
        raise ConnectionError("eastmoney down")
    monkeypatch.setattr(em_mainop, "fetch", boom)
    r = _run(tmp_path)
    _, _, err = full._load_segments("600519", r, AS_OF)
    assert err == ""
    assert r.ledger.get("seg_rev.industry.酒类", "2025FY", AS_OF).source_id.startswith("annual_segments")
    assert any("东财" in w for w in r.warnings)


def test_两源都取不到_不抛不写_不落缓存(tmp_path, calls, monkeypatch):
    monkeypatch.setattr(em_mainop, "fetch", lambda c, s: (_ for _ in ()).throw(ConnectionError("x")))
    monkeypatch.setattr(annual_pdf, "_download", lambda u, d=None: (_ for _ in ()).throw(OSError("y")))
    r = _run(tmp_path)
    _, _, err = full._load_segments("600519", r, AS_OF)
    assert err and _seg(r) == []
    assert not list((tmp_path / "snap" / "_cache").glob("segments_*")) if (tmp_path / "snap" / "_cache").exists() else True


@pytest.mark.parametrize("code,period", [("600519", "2025Q3")])
def test_非年度不取(tmp_path, calls, code, period):
    r = _run(tmp_path, code=code, period=period)
    assert full._load_segments(code, r, AS_OF) == ("", "", "")
    assert calls == {"fetch": 0, "download": 0}


def test_分析事实层带上分部(tmp_path, calls, monkeypatch):
    for name in ("_load_macro", "_load_capm", "_load_cycle", "_load_industry", "_load_comps", "_load_external"):
        monkeypatch.setattr(full, name, lambda *a, **k: ("", "", ""))
    r = _run(tmp_path)
    md, _, _ = full._analyse_facts("600519", r, AS_OF, tmp_path)
    assert "分部" in md
    assert r.ledger.get("seg_rev.industry.酒类", "2025FY", AS_OF)
