"""分析时点当时的总股本（A 股）。回看历史时点的市值 = 当时收盘 × **当时**股本；此前乘的是今天的股本，
之后送转过就会错（spec 2026-12-22-batch2 §4.3）。

三个来源各有短板：账本股本准，但报告期之后的送转要到下一期才更新，且是金额（紫金矿业面值 0.1 元）；东财当日股本
逐日更新，个别 A+H 公司除权日前后混算（比亚迪 2025-06-30）；今天的股本只在之后没变过时才对。两两核对着用。
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import requests

from ir_agent.sources.fetch_status import em_rows, guard

HOST = "datacenter-web.eastmoney.com"
API = f"https://{HOST}/api/data/v1/get"
_BATCH = 100
_TOL = Decimal("0.01")
_PAR = (Decimal(1), Decimal(5), Decimal(10))        # 面值 1 元、0.2 元、0.1 元：股本金额 → 股数的倍数


def capital_at(facts, as_of: date) -> Decimal | None:
    """`facts` 里分析时点前已披露的最近一期股本（元）。"""
    from ir_agent.periods import sort_key

    seen = [f for f in facts if f.key == "share_capital" and f.as_of <= as_of and f.value > 0]
    return max(seen, key=lambda f: sort_key(f.period)).value if seen else None


def em_shares(codes: list[str], day: date) -> dict[str, Decimal]:
    """东财某个交易日的总股本（股）。没有该日数据的不在返回里；出错抛 `SourceError`。"""
    out: dict[str, Decimal] = {}
    for i in range(0, len(codes), _BATCH):
        inside = ",".join(f'"{c}"' for c in codes[i:i + _BATCH])

        def call():
            r = requests.get(API, params={
                "reportName": "RPT_VALUEANALYSIS_DET", "columns": "SECURITY_CODE,TOTAL_SHARES", "pageSize": _BATCH * 2,
                "pageNumber": 1, "filter": f"(SECURITY_CODE in ({inside}))(TRADE_DATE='{day.isoformat()}')",
                "source": "WEB", "client": "WEB"}, headers={"User-Agent": "Mozilla/5.0"}, timeout=20)
            r.raise_for_status()
            return r.json()
        for row in em_rows(guard("东财股本", HOST, call), "东财股本"):
            if row.get("TOTAL_SHARES"):
                out[str(row.get("SECURITY_CODE"))] = Decimal(str(row["TOTAL_SHARES"]))
    return out


def _near(a: Decimal | None, b: Decimal | None) -> bool:
    return bool(a and b) and abs(a / b - 1) <= _TOL


def settle(capital: Decimal | None, em: Decimal | None, live: Decimal | None) -> tuple[Decimal | None, str]:
    """(当时的总股本, 需要提醒的话)。东财与账本或与今天的一致就用东财；都对不上用账本并提醒。"""
    def yi(x: Decimal) -> str:
        return f"{x / 100_000_000:.2f} 亿股"
    k = next((k for k in _PAR if _near(em, capital * k)), None) if capital else None
    guess = k is None and capital is not None
    if guess:                                   # 东财对不上：面值只能靠今天的股本推断，之后恰好送转成这个倍数就会错
        k = next((k for k in _PAR if _near(live, capital * k)), Decimal(1))
    own = capital * k if capital else None
    if em and (_near(em, own) or _near(em, live)):
        return em, ""
    if own and guess and k != 1:
        return own, (f"账本股本 {capital / 100_000_000:.2f} 亿元，按今天的股本推断每股面值 {1 / k:.1f} 元，折合 {yi(own)}；"
                     f"{f'东财当日股本（{yi(em)}）对不上' if em else '没能与东财核对'}。若之后送转过 {k} 倍，这里就高估了 {k} 倍，请核对")
    if own and em:
        return own, f"账本最近一期股本（{yi(own)}）与东财当日（{yi(em)}）对不上，按账本取"
    if own:
        return own, "没能与东财核对，按账本最近一期股本取"
    if em:
        return em, "账本没有股本，按东财当日股本取"
    return live, "账本与东财都没有，用今天的股本 —— 之后有过送转或增发就不准"
