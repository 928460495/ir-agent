"""近五年自身历史估值分位：只作参考，不进定价（spec 2026-12-22-batch3 §5）。不联网。"""
from __future__ import annotations

import inspect
from datetime import date, timedelta
from decimal import Decimal as D
from types import SimpleNamespace

import pytest

from ir_agent import full, research
from ir_agent.ledger import Fact, FactLedger, Method
from ir_agent.operators import hist_pctl as H
from ir_agent.sources import fetch_status
from ir_agent.sources import valuation_history as V
from ir_agent.sources.snapshot import SnapshotStore
from tests.test_prompt_contract import assert_prompt_safe

AS_OF = date(2026, 12, 22)
START = date(2021, 12, 22)


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    fetch_status.reset()
    monkeypatch.setattr("tests.test_prompt_contract.AS_OF", AS_OF)
    monkeypatch.setattr("ir_agent.sources.retry.time.sleep", lambda s: None)
    yield
    fetch_status.reset()


def _workdays(start=START, end=AS_OF):
    return [d for i in range((end - start).days + 1) if (d := start + timedelta(i)).weekday() < 5]


def _days(start=START, pe=lambda i, n: D(10) + D(i) / 100, cap=lambda i, n: D(1000), ps=lambda i, n: D(2)):
    ds = _workdays(start)
    return [V.Day(d, cap(i, len(ds)), pe(i, len(ds)), ps(i, len(ds))) for i, d in enumerate(ds)]


def _eq(per, day, v):
    return Fact("equity_attr_parent", D(v), "元", per, day, "em", Method.REPORTED)


def _equity():
    out = []
    for y in range(2020, 2026):
        out += [_eq(f"{y}FY", date(y + 1, 4, 20), 500), _eq(f"{y + 1}H1", date(y + 1, 8, 20), 500)]
    return out + [_eq("2026Q1-Q3", date(2026, 10, 31), 1000)]


def _pe_fact(v, day=AS_OF):
    return Fact("pe_ttm", D(v), "x", day.isoformat(), day, "calc", Method.COMPUTED)


# ── 计算 ─────────────────────────────────────────────────

def test_没披露的净资产不进市净率的分母():
    pb = dict(H.pb_series(_days(), _equity()))
    assert pb[date(2026, 10, 30)] == D(2) and pb[date(2026, 11, 2)] == D(1)
    assert H.pb_series(_days(), [_eq("2026Q1-Q3", date(2026, 10, 31), 1000)])[0][0] == date(2026, 11, 2)
    # 太久没有新财报、或净资产为负：那天没有市净率，不拿旧数顶
    late = dict(H.pb_series(_days(), [_eq("2024FY", date(2025, 4, 20), 500)]))
    assert date(2025, 6, 2) in late and date(2026, 6, 1) not in late
    neg = dict(H.pb_series(_days(), _equity() + [_eq("2026Q1-Q3", date(2026, 11, 20), -5)]))
    assert date(2026, 11, 19) in neg and AS_OF not in neg


def test_分位_中位数与天数():
    h = H.compute(_days(), _equity(), AS_OF)
    s = h.stats["pe_ttm"]
    assert s.pctl == 100 and s.now == _days()[-1].pe and s.n == len(_workdays()) == h.obs_days
    assert s.median == sorted(d.pe for d in _days())[s.n // 2]
    assert set(h.stats) == {"pe_ttm", "pb", "ps_ttm"} and h.alerts == [] and h.neg_days == 0
    assert h.stats["pb"].now == 1 and h.stats["pb"].pctl < 5


def test_时点之后与窗口之前的都不算():
    after = V.Day(AS_OF + timedelta(1), D(1), D(999), D(999))
    before = V.Day(START - timedelta(400), D(1), D(999), D(999))
    assert H.compute([before, *_days(), after], _equity(), AS_OF).stats == H.compute(_days(), _equity(), AS_OF).stats


@pytest.mark.parametrize("pe,has,neg", [
    (lambda i, n: D(-5) if i < n * 0.15 else D(20), True, True),
    (lambda i, n: D(-5) if i < n * 0.25 else D(20), False, True),              # 亏损日超过两成
    (lambda i, n: D(-5) if i == n - 1 else D(20), False, True),                # 最近一天亏损
    (lambda i, n: None if i < 5 else D(20), True, False)])                     # 缺数不是亏损
def test_亏损的日子剔除并计数(pe, has, neg):
    h = H.compute(_days(pe=pe), _equity(), AS_OF)
    assert ("pe_ttm" in h.stats) is has and (h.neg_days > 0) is neg and {"pb", "ps_ttm"} <= set(h.stats)
    if neg:
        assert "亏损" in h.prompt()
    if has:
        assert h.stats["pe_ttm"].pctl == 50 and h.stats["pe_ttm"].n + h.neg_days <= h.obs_days


def test_不足三年不给_三到五年给并说明():
    h = H.compute(_days(date(2024, 6, 3)), _equity(), AS_OF)
    assert h.stats == {} and "不足三年" in h.why
    h = H.compute(_days(date(2023, 6, 1)), _equity(), AS_OF)
    assert h.stats and "不足五年" in h.prompt()
    assert "不足五年" not in H.compute(_days(), _equity(), AS_OF).prompt()
    assert H.compute([], _equity(), AS_OF).stats == {}


def test_与账本市盈率对不上要提醒():
    now = _days()[-1].pe
    assert "2%" in H.compute(_days(), _equity(), AS_OF, _pe_fact(now * D("1.021"))).alerts[0]
    assert H.compute(_days(), _equity(), AS_OF, _pe_fact(now * D("1.019"))).alerts == []
    # 报价日不同，股价本来就不一样：改比净利润
    other, np = _pe_fact(now * 2, AS_OF - timedelta(1)), D(1000) / now
    prof = lambda v: Fact("net_profit_ttm", v, "元", "2026Q1-Q3", date(2026, 10, 31), "em", Method.REPORTED)
    assert H.compute(_days(), _equity(), AS_OF, other, prof(np)).alerts == []
    assert "净利润" in H.compute(_days(), _equity(), AS_OF, other, prof(np * D("1.03"))).alerts[0]


def test_少给一个倍数都要说原因():
    cut = date(2024, 11, 1)                                                    # 前面缺市盈率，盈利日跨度不足三年
    ds = [V.Day(d.day, d.cap, d.pe if d.day > cut else None, d.ps) for d in _days()]
    h = H.compute(ds, _equity(), AS_OF)
    assert "pe_ttm" not in h.stats and any("PE(TTM)" in n and "不足三年" in n for n in h.notes)
    h = H.compute(_days(), _equity() + [_eq("2026Q1-Q3", date(2026, 11, 20), -5)], AS_OF)
    assert "pb" not in h.stats and any("净资产为负" in n for n in h.notes)
    h = H.compute(_days(pe=lambda i, n: D(-5) if i == n - 1 else D(20)), _equity(), AS_OF)
    assert sum("PE" in n for n in h.notes) == 1                                # 已有专门说明的不重复


def test_写明市净率分母与前文不同():
    h = H.compute(_days(), _equity(), AS_OF)
    assert "最近一期已披露的归母净资产" in h.prompt() and "前文" in h.prompt() and "只能配这里的当前值" in h.prompt()


def test_五年净利润变化由市值与市盈率反推():
    h = H.compute(_days(pe=lambda i, n: D(20) if i < n / 2 else D(5)), _equity(), AS_OF)
    assert h.np_change == 3                                                    # 50 → 200
    h = H.compute(_days(pe=lambda i, n: D(-20) if i < 10 else D(5)), _equity(), AS_OF)
    assert h.np_change is None and "起点亏损" in h.prompt()


def test_停牌多日要提醒():
    ds = [d for d in _days() if d.day <= date(2026, 11, 20)]
    assert any("2026-11-20" in a for a in H.compute(ds, _equity(), AS_OF).alerts)


def test_入账与提示词():
    h = H.compute(_days(pe=lambda i, n: D(-5) if i < 20 else D(20)), _equity(), AS_OF, _pe_fact("30"))
    led = FactLedger()
    for f in h.facts("em_valuation_hist_1"):
        led.put(f)
    keys = {k for k, _ in led._facts}
    assert {f"hist.{m}.{s}" for m in ("pe_ttm", "pb", "ps_ttm") for s in ("now", "median_5y", "pctl_5y")} <= keys
    assert "hist.obs_days" in keys and not any(k.endswith(".percentile") for k in keys)
    p = h.prompt()
    assert_prompt_safe(p, led)
    assert "近五年自身历史分位" in p and "不是同业分位" in p and "不进定价" in p and "不得仅凭" in p
    from ir_agent.labels import fact_label, source_label
    for k in keys:
        assert fact_label(k) and "同业" not in fact_label(k)
    assert "近五年自身历史分位" in fact_label("hist.pb.pctl_5y") and "历史估值" in source_label("em_valuation_hist_1")
    r = SimpleNamespace(ledger=led, quotes=None, period="2025FY", as_of=AS_OF)
    assert AS_OF.isoformat() in full._catalog_periods(r)


# ── 取数 ─────────────────────────────────────────────────

def _payload(n=2, count=None):
    rows = [{"TRADE_DATE": f"2026-12-{22 - i} 00:00:00", "TOTAL_MARKET_CAP": 100.5, "PE_TTM": None if i else 20.1, "PS_TTM": 3} for i in range(n)]
    return {"code": 0, "result": {"data": rows, "count": count or n, "pages": 1}}


def test_取数_存档_残缺与出错不存(monkeypatch, tmp_path):
    st, box = SnapshotStore(tmp_path), [_payload(count=9)]
    calls = []
    monkeypatch.setattr(V, "_payload", lambda code, start, end: calls.append((code, start, end)) or box[0])
    for bad in (_payload(count=9), {"code": 9501}):
        box[0] = bad
        with pytest.raises(fetch_status.SourceError):
            V.fetch("600183", AS_OF, st)
    assert not list(tmp_path.iterdir())
    box[0] = _payload()
    days, sid = V.fetch("600183", AS_OF, st)
    assert [d.day.day for d in days] == [21, 22] and days[-1].pe == D("20.1") and days[0].pe is None
    assert calls[-1] == ("600183", START, AS_OF) and sid.startswith("em_valuation_hist")
    n = len(calls)
    assert V.fetch("600183", AS_OF, st) == (days, sid) and len(calls) == n     # 读回
    V.fetch("600183", AS_OF - timedelta(1), st)
    assert len(calls) == n + 1                                                 # 别的时点不共用
    box[0] = {"code": 9201}
    assert V.fetch("600000", AS_OF, st)[0] == []


def test_接口多给了时点之后的行也截掉(monkeypatch, tmp_path):
    monkeypatch.setattr(V, "_payload", lambda *a: _payload(3))
    assert V.fetch("600183", date(2026, 12, 21), SnapshotStore(tmp_path))[0][-1].day == date(2026, 12, 21)


# ── 接线与呈现 ───────────────────────────────────────────

def _r(tmp_path):
    led = FactLedger()
    for f in _equity():
        led.put(f)
    return SimpleNamespace(ledger=led, store=SnapshotStore(tmp_path), period="2025FY")


def test_接线_失败只进清单(monkeypatch, tmp_path):
    monkeypatch.setattr(V, "fetch", lambda *a: (_days(), "em_valuation_hist_1"))
    r = _r(tmp_path)
    h, skipped = full._history_valuation("600183", r, AS_OF)
    assert h.stats and skipped == [] and r.ledger.get("hist.pb.now", AS_OF.isoformat(), as_of=AS_OF).value == 1
    monkeypatch.setattr(V, "fetch", lambda *a: (_days(date(2025, 1, 2)), "s"))
    h, skipped = full._history_valuation("600183", _r(tmp_path), AS_OF)
    assert h is None and "不足三年" in skipped[0]

    def boom(*a):
        raise fetch_status.SourceError("东财历史估值", "error", "HTTP 500")
    monkeypatch.setattr(V, "fetch", boom)
    h, skipped = full._history_valuation("600183", _r(tmp_path), AS_OF)
    assert h is None and "HTTP 500" in skipped[0]
    r = _r(tmp_path)
    r.ledger.put(_pe_fact("30"))
    monkeypatch.setattr(V, "fetch", lambda *a: (_days(), "s"))
    line = full._history_valuation("600183", r, AS_OF)[1][0]
    assert "⚠" in research._format_skipped(line) and "未生成" not in research._format_skipped(line)


def test_只在估值阶段接入_判断项看不到():
    src = inspect.getsource(full.run_valuation)
    assert src.index("_relative_valuation(") < src.index("_history_valuation(") < src.index("_write_full_report(")
    assert "_history_valuation" not in inspect.getsource(full._analyse_facts)


def test_第八节写明怎么用():
    from ir_agent.analyst import _BRIEF_RULES, _RULES
    sec = _RULES[_RULES.index("8. **估值"):]
    assert "近五年自身历史分位" in sec and "不得与同业分位互换" in sec and "不作综合区间的端点" in sec
    assert "近五年自身历史分位" not in _BRIEF_RULES


def test_工作簿小表在可比法之后回归之前(tmp_path):
    from openpyxl import Workbook, load_workbook
    from ir_agent.relval_sheet import SHEET, write_sheet
    from tests.test_relval_sheet import DCF_BARE, _res

    def col_a(hist):
        p = tmp_path / "w.xlsx"
        Workbook().save(p)
        write_sheet(str(p), _res(), DCF_BARE, **({"hist": hist} if hist else {}))
        ws = load_workbook(p)[SHEET]
        return [str(c.value or "") for c in ws["A"]], ws
    a, ws = col_a(H.compute(_days(), _equity(), AS_OF))
    i = next(k for k, x in enumerate(a) if "自身历史分位" in x)
    assert next(k for k, x in enumerate(a) if x.startswith("一、")) < i < next(k for k, x in enumerate(a) if x.startswith("二、"))
    row = next(r for r in ws.iter_rows(min_row=i + 1, values_only=True) if r[0] == "PE(TTM)")
    assert row[3] == 100 and row[4] == len(_workdays())
    assert not any("自身历史分位" in x for x in col_a(None)[0])
