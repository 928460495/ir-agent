"""近五年自身历史估值分位（spec 2026-12-22-batch3 §5）：回答「比自己过去贵不贵」，同业倍数回答「比同行贵不贵」。

**只作参考，不进定价、不作综合区间的端点。** PE 分位单独看会误导：利润大增会把 PE 压到历史低位而 PB 仍在中位，所以三个倍数
与同期净利润变化并列给出。PB = 当日市值 ÷ 当日**已披露**的最近一期归母净资产；净资产是现在取到的版本，日后重述过会有偏差。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from statistics import median

from ir_agent.comps import percentile_of
from ir_agent.ledger import Fact, Method
from ir_agent.periods import period_end_date, sort_key
from ir_agent.sources.valuation_history import Day, window_start

NAMES = {"pe_ttm": "PE(TTM)", "pb": "PB", "ps_ttm": "PS(TTM)"}
MIN_SPAN = timedelta(days=3 * 365 - 10)
MIN_OBS = 600                               # 三年约 725 个交易日；长期停牌的不够
MAX_NEG = Decimal("0.2")
TOL = Decimal("0.02")
STALE_EQUITY = timedelta(days=300)          # 正常最长约 7 个月（三季末到次年年报）
STALE_QUOTE = timedelta(days=15)            # 长假最多约 10 天


@dataclass(frozen=True)
class Stat:
    now: Decimal
    median: Decimal
    pctl: Decimal
    n: int


@dataclass
class Hist:
    as_of: date
    day: date | None = None                                 # 最近一个交易日，账本期间
    obs_days: int = 0
    neg_days: int = 0
    stats: dict[str, Stat] = field(default_factory=dict)
    np_change: Decimal | None = None
    notes: list[str] = field(default_factory=list)          # 说明，不含阿拉伯数字，进提示词
    alerts: list[str] = field(default_factory=list)         # 进清单
    why: str = ""                                           # 一个分位都没有的原因

    def facts(self, source_id: str) -> list[Fact]:
        def f(key, v, unit):
            return Fact(key=f"hist.{key}", value=Decimal(v), unit=unit, period=self.day.isoformat(), as_of=self.as_of,
                        source_id=source_id, method=Method.COMPUTED)
        out = [f("obs_days", self.obs_days, "天")]
        for k, s in self.stats.items():
            out += [f(f"{k}.now", s.now, "x"), f(f"{k}.median_5y", s.median, "x"), f(f"{k}.pctl_5y", s.pctl, "分位")]
        if self.neg_days:
            out.append(f("pe_ttm.neg_days", self.neg_days, "天"))
        if self.np_change is not None:
            out.append(f("np_ttm.change_5y", self.np_change, "ratio"))
        return out

    def prompt(self) -> str:
        at = f"@{self.day.isoformat()}"
        lines = ["近五年自身历史分位（和公司自己的过去比，**不是同业分位**，两者不得互换；只作参考，不进定价，不作综合区间的端点）："]
        lines += [f"  {NAMES[k]}：当前 [[hist.{k}.now{at}]]，中位数 [[hist.{k}.median_5y{at}]]，在公司自己近五年里处于 "
                  f"[[hist.{k}.pctl_5y{at}]]" for k in self.stats]
        lines.append(f"  窗口内交易日 [[hist.obs_days{at}]]"
                     + (f"，其中亏损、已从 PE 剔除 [[hist.pe_ttm.neg_days{at}]]" if self.neg_days else ""))
        if self.np_change is not None:
            lines.append(f"  同一窗口首尾，滚动十二个月归母净利润变化 [[hist.np_ttm.change_5y{at}]]")
        lines += [f"  {n}" for n in self.notes]
        if "pb" in self.stats:
            lines.append("  这里的 PB 用最近一期已披露的归母净资产，前文同业表的 PB 用报告期净资产，两者不等是正常的；"
                         "引用自身历史分位时只能配这里的当前值，不能配前文的 PB")
        if self.alerts:
            lines.append("  ⚠ 这组数据有对不上或不新鲜之处（见产物清单），引用时要说明")
        lines.append("  不得仅凭 PE 的历史分位下「便宜」或「贵」的结论：利润大增会压低 PE，要与 PB、PS 和净利润变化一起看")
        return "\n".join(lines)


def pb_series(days: list[Day], equity: list[Fact]) -> list[tuple[date, Decimal]]:
    """逐日 PB。当天还没披露、最近一期已过期、净资产不为正的日子不给。"""
    todo, best, out = sorted(equity, key=lambda f: f.as_of), None, []
    for d in sorted(days, key=lambda d: d.day):
        while todo and todo[0].as_of <= d.day:
            f = todo.pop(0)
            if best is None or sort_key(f.period) >= sort_key(best.period):
                best = f
        if best is not None and best.value > 0 and d.cap and d.day - period_end_date(best.period) <= STALE_EQUITY:
            out.append((d.day, d.cap / best.value))
    return out


def _profit(d: Day) -> Decimal | None:
    return d.cap / d.pe if d.cap and d.pe else None


def compute(days: list[Day], equity: list[Fact], as_of: date, ledger_pe: Fact | None = None,
            ledger_np: Fact | None = None) -> Hist:
    start = window_start(as_of)
    days = sorted((d for d in days if start <= d.day <= as_of), key=lambda d: d.day)
    h = Hist(as_of=as_of)
    if not days:
        h.why = "没有逐日估值数据"
        return h
    last = days[-1]
    h.day, h.obs_days = last.day, len(days)
    pe = [(d.day, d.pe) for d in days if d.pe is not None and d.pe > 0]
    h.neg_days = sum(1 for d in days if d.pe is not None and d.pe <= 0)
    series = {"pe_ttm": pe, "pb": pb_series(days, equity),
              "ps_ttm": [(d.day, d.ps) for d in days if d.ps is not None and d.ps > 0]}
    told: list[str] = []                        # 已写明原因的倍数
    if h.neg_days and Decimal(h.neg_days) / (h.neg_days + len(pe)) > MAX_NEG:
        series["pe_ttm"] = []
        h.notes.append("PE 分位不给：亏损的日子超过两成，看 PB、PS")
        told.append("pe_ttm")
    elif last.pe is not None and last.pe <= 0:
        h.notes.append("PE 分位不给：最近十二个月亏损，看 PB、PS")
        told.append("pe_ttm")
    for k, s in series.items():
        if not s or s[-1][0] != last.day or s[-1][0] - s[0][0] < MIN_SPAN or len(s) < MIN_OBS:
            continue
        vals = [v for _, v in s]
        h.stats[k] = Stat(vals[-1], median(vals), percentile_of(vals[-1], vals), len(vals))
    if not h.stats:
        h.why = "可用的逐日估值不足三年，不给分位"
        return h
    known = max((f for f in equity if f.as_of <= last.day), key=lambda f: (sort_key(f.period), f.as_of), default=None)
    if "pb" not in h.stats and known is not None and known.value <= 0:
        h.notes.append("PB 分位不给：最近一期归母净资产为负")
        told.append("pb")
    if missing := [NAMES[k] for k in NAMES if k not in h.stats and k not in told]:
        h.notes.append(f"{'、'.join(missing)} 分位不给：可用数据不足三年，或最近一天没有可用的数")
    if days[0].day - start > STALE_QUOTE:
        h.notes.append("逐日数据不足五年（上市较晚或曾长期停牌），分位按现有的全部交易日算")
    ends = [p for d in days if (p := _profit(d)) is not None]
    if ends and ends[0] > 0 and ends[-1] > 0:
        h.np_change = ends[-1] / ends[0] - 1
    elif ends:
        h.notes.append("同期净利润变化不给比率：窗口" + ("起点亏损" if ends[0] <= 0 else "终点亏损"))
    if as_of - last.day > STALE_QUOTE:
        h.alerts.append(f"最近一个有估值的交易日是 {last.day.isoformat()}，离分析时点较远（可能停牌）")
    _cross_check(h, last, ledger_pe, ledger_np)
    return h


def _cross_check(h: Hist, last: Day, ledger_pe: Fact | None, ledger_np: Fact | None) -> None:
    """东财的 PE 与账本核对。报价日不同时股价本来就不一样，改比分母（滚动十二个月归母净利润）。"""
    if last.pe is None:
        return
    if ledger_pe is not None and ledger_pe.period == last.day.isoformat():
        what, ours, theirs, show = "PE(TTM)", ledger_pe.value, last.pe, lambda x: f"{x:.2f}"
    elif ledger_np is not None:
        what, ours, theirs, show = "滚动十二个月归母净利润", ledger_np.value, _profit(last), lambda x: f"{x / 100_000_000:.2f} 亿元"
    else:
        return
    if ours and theirs is not None and abs(theirs / ours - 1) > TOL:
        h.alerts.append(f"{what}与账本相差超过 2%：东财 {show(theirs)}，账本 {show(ours)}，历史分位的口径可能与正文不一致")
