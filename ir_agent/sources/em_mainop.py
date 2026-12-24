"""东方财富「主营构成」（F10 `RPT_F10_FN_MAINOP`）：A 股分部数据的第一来源（spec 2026-12-05 6.1）。

`MAINOP_TYPE` 实测（2026-12-05，600519 / 002920 / 600276 / 300750）只有 1 行业、2 产品、3 地区；
销售模式只从年报读。`ITEM_NAME` 含「补充」的是东财自己补的平衡行（如「其他(补充)」，恒瑞占营收 11%），
不是公司披露的分部，剔除并记说明。
"""
from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal, InvalidOperation

import requests

from ir_agent.sources.fetch_status import em_rows, guard
from ir_agent.sources.segments import SegRow

HOST = "datacenter-web.eastmoney.com"
API = f"https://{HOST}/api/data/v1/get"
TIMEOUT = 20
_HEADERS = {"User-Agent": "Mozilla/5.0"}
_TYPE = {"1": "industry", "2": "product", "3": "geo"}
# 东财自补的平衡行写作「其他(补充)」；只认结尾括号形式，「膳食营养补充剂」这类正常分部名不剔（终审 2026-12-05）
_SUPPLEMENT = re.compile(r"[（(]\s*补充\s*[）)]\s*$")


def _secucode(code: str) -> str:
    return f"{code}.SH" if code.startswith("6") else f"{code}.SZ"


def fetch(code: str, store) -> tuple[list[dict], str]:
    """取全部报告期的主营构成，整份响应存快照。返回 (rows, source_id)；取数出错抛 `SourceError`。"""
    params = {"reportName": "RPT_F10_FN_MAINOP", "columns": "ALL",
              "filter": f'(SECUCODE="{_secucode(code)}")', "pageNumber": 1, "pageSize": 500,
              "sortColumns": "REPORT_DATE", "sortTypes": "-1", "source": "HSF10", "client": "PC"}
    fetched_at = datetime.now()

    def _get():
        r = requests.get(API, params=params, headers=_HEADERS, timeout=TIMEOUT)
        r.raise_for_status()
        return r.json()

    payload = guard("东财主营构成", HOST, _get)
    rows = em_rows(payload, "东财主营构成")
    sid = store.save(source="em_mainop", payload=payload, url=API, fetched_at=fetched_at,
                     params=params)
    return rows, sid


def _dec(v) -> Decimal | None:
    if v is None or v == "":
        return None
    try:
        return Decimal(str(v))
    except InvalidOperation:
        return None


def parse(rows: list[dict], year: int) -> tuple[dict[str, list[SegRow]], list[str]]:
    """只取 `{year}-12-31` 年报期的行，按维度分组（保持接口给的顺序）。返回 (axis → 行, 说明)。"""
    by_axis: dict[str, list[SegRow]] = {}
    notes: list[str] = []
    dropped: list[str] = []
    unknown: set[str] = set()
    for r in rows:
        if not str(r.get("REPORT_DATE") or "").startswith(f"{year}-12-31"):
            continue
        name = str(r.get("ITEM_NAME") or "").strip()
        axis = _TYPE.get(str(r.get("MAINOP_TYPE")))
        if axis is None:
            unknown.add(str(r.get("MAINOP_TYPE")))
            continue
        if _SUPPLEMENT.search(name):
            dropped.append(name)
            continue
        rev = _dec(r.get("MAIN_BUSINESS_INCOME"))
        if not name or rev is None:
            continue
        by_axis.setdefault(axis, []).append(
            SegRow(name=name, rev=rev, cost=_dec(r.get("MAIN_BUSINESS_COST")),
                   gm=_dec(r.get("GROSS_RPOFIT_RATIO"))))
    if dropped:
        notes.append(f"东财主营构成剔除 {len(dropped)} 条东财自补的平衡行（{'、'.join(dict.fromkeys(dropped))}）")
    if unknown:
        notes.append(f"东财主营构成有未识别的分类类型 {sorted(unknown)}，未采用")
    return by_axis, notes


_NOT_PRODUCT = re.compile(r"补充|抵[销消]|^其[他它](?:业务|收入|产品|主营)*(?:[（(].*)?$|^其中|合计")
_CHUNK = 15                      # 一次请求的公司数：每家两种分类、十几行，单页 500 行够用


def products(codes: list[str], year: int, get=None) -> dict[str, str]:
    """多家公司 `{year}` 年报的主要产品与收入占比，一家一句（「覆铜板业务 66%、线路板业务 33%」）。

    给可比公司归类用：一次请求取十几家。没有分产品的用分行业；`{year}` 还没有的用上一年；都没有的不在结果里。"""
    def _get(params):
        r = requests.get(API, params=params, headers=_HEADERS, timeout=TIMEOUT)
        r.raise_for_status()
        return r.json()

    got: dict[tuple[str, str, str], list[tuple[Decimal, str]]] = {}
    for i in range(0, len(codes), _CHUNK):
        names = ",".join(f'"{_secucode(c)}"' for c in codes[i:i + _CHUNK])
        days = ",".join(f"'{y}-12-31'" for y in (year, year - 1))
        params = {"reportName": "RPT_F10_FN_MAINOP", "columns": "SECUCODE,REPORT_DATE,MAINOP_TYPE,ITEM_NAME,MBI_RATIO",
                  "filter": f'(SECUCODE in ({names}))(REPORT_DATE in ({days}))(MAINOP_TYPE in ("1","2"))',
                  "pageNumber": 1, "pageSize": 500, "sortColumns": "SECUCODE,REPORT_DATE", "sortTypes": "1,-1",
                  "source": "HSF10", "client": "PC"}
        for x in em_rows(guard("东财主营构成", HOST, lambda: (get or _get)(params)), "东财主营构成"):
            name, share = str(x.get("ITEM_NAME") or "").strip(), _dec(x.get("MBI_RATIO"))
            if name and share is not None and share >= Decimal("0.01") and not _NOT_PRODUCT.search(name):
                got.setdefault((str(x["SECUCODE"])[:6], str(x["REPORT_DATE"])[:4], str(x["MAINOP_TYPE"])), []).append((share, name))
    out = {}
    for c in codes:
        rows = next((got[k] for y in (year, year - 1) for m in ("2", "1") if (k := (c, str(y), m)) in got), None)
        if rows:
            out[c] = "、".join(f"{n} {v * 100:.0f}%" for v, n in sorted(rows, reverse=True)[:5])
    return out
