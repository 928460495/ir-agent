"""A 股逐日估值历史（东财 `RPT_VALUEANALYSIS_DET`，2018 年起），供算「近五年自身历史分位」（spec 2026-12-22-batch3 §5）。

只取市值、PE_TTM、PS_TTM。**不取它的 PB**：那一列从报告期截止日起就用当期净资产，而那时财报还没披露 —— 实测四家
里约四成到近六成的天数用了未来数据。PB 由 `operators.hist_pctl` 用这里的市值除以当时已披露的净资产自己算。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import requests

from ir_agent.sources.fetch_status import SourceError, em_rows, guard

HOST = "datacenter-web.eastmoney.com"
API = f"https://{HOST}/api/data/v1/get"
YEARS = 5
_NAME, _SRC = "东财历史估值", "em_valuation_hist"


@dataclass(frozen=True)
class Day:
    day: date
    cap: Decimal | None         # 总市值，元
    pe: Decimal | None          # PE_TTM，亏损为负
    ps: Decimal | None


def window_start(as_of: date) -> date:
    try:
        return as_of.replace(year=as_of.year - YEARS)
    except ValueError:                                     # 2 月 29 日
        return as_of.replace(year=as_of.year - YEARS, day=28)


def _payload(code: str, start: date, end: date):
    r = requests.get(API, params={
        "reportName": "RPT_VALUEANALYSIS_DET", "columns": "TRADE_DATE,TOTAL_MARKET_CAP,PE_TTM,PS_TTM",
        "pageSize": 5000, "pageNumber": 1, "sortColumns": "TRADE_DATE", "sortTypes": "-1",
        "filter": f"(SECURITY_CODE=\"{code}\")(TRADE_DATE>='{start.isoformat()}')(TRADE_DATE<='{end.isoformat()}')",
        "source": "WEB", "client": "WEB"}, headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
    r.raise_for_status()
    return r.json()


def _day(row: dict) -> Day:
    def v(k):
        return None if row.get(k) is None else Decimal(str(row[k]))
    return Day(date.fromisoformat(str(row["TRADE_DATE"])[:10]), v("TOTAL_MARKET_CAP"), v("PE_TTM"), v("PS_TTM"))


def _archived(store, code: str, as_of: date) -> tuple[list[dict], str] | None:
    for p in sorted(Path(store.root).glob(f"{_SRC}_*.json"), reverse=True):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue
        if d.get("params") == {"symbol": code, "as_of": as_of.isoformat()} and isinstance(d.get("payload"), list):
            return d["payload"], d["source_id"]
    return None


def fetch(code: str, as_of: date, store) -> tuple[list[Day], str]:
    """(分析时点前五年的逐日估值，旧到新；快照编号)。确实没有给空列表；出错或条数不全抛 `SourceError`，不存档。"""
    hit = _archived(store, code, as_of)
    if hit is None:
        start = window_start(as_of)
        payload = guard(_NAME, HOST, lambda: _payload(code, start, as_of))
        rows = em_rows(payload, _NAME)
        if rows and payload["result"].get("count") != len(rows):
            raise SourceError(_NAME, "error", "返回条数不全")
        if not rows:
            return [], ""
        try:
            [_day(r) for r in rows]
        except (KeyError, ValueError, ArithmeticError):
            raise SourceError(_NAME, "error", "字段格式变了，解析不了") from None
        hit = rows, store.save(_SRC, rows, API, datetime.now(), {"symbol": code, "as_of": as_of.isoformat()})
    rows, sid = hit
    return sorted((d for d in map(_day, rows) if d.day <= as_of), key=lambda d: d.day), sid
