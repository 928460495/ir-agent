"""A 股一致预期的第二来源：核对研报中位数，研报缺位时顶上（spec 2026-12-22-batch3 §4）。

主口径是「近 180 天研报、每家券商取最新一篇的中位数」（`reports.consensus`）。它覆盖的券商少且偏旧：生益科技 2026 年
2.97 元（6 家），东财的盈利预测汇总是 3.44 元（18 家）。两者统计口径不同，**只并列，不混算，家数不相加**（多半是同一批券商）。

东财汇总为主，取数出错才改问同花顺；东财明说没有就是没有。两家都只有当前值、没有历史版本，所以分析时点距今超过三天
不取 —— 那是后来才形成的预期。取到即存档，之后的阶段按抓取日读回；出错不存。
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import requests

from ir_agent.sources import fetch_status
from ir_agent.sources.reports import Consensus, Estimate

MAX_LAG_DAYS = 3
GAP = Decimal("0.10")                   # 两个来源相差超过这么多就提醒
MIN_ORGS = 2                            # 一家不构成「一致」预期

_EM_HOST, _THS_HOST = "datacenter-web.eastmoney.com", "basic.10jqka.com.cn"
_EM_URL = f"https://{_EM_HOST}/api/data/v1/get"
_UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
                     "Chrome/120.0.0.0 Safari/537.36"}
_EM, _THS = "cn_consensus_em", "cn_consensus_ths"
_NAME = {_EM: "东方财富盈利预测汇总", _THS: "同花顺业绩预测汇总"}
_TABLE = re.compile(r"预测年报每股收益(.*?)</table>", re.S)
_ROW = re.compile(r"<tr[^>]*>\s*<th[^>]*>\s*(20\d\d)\s*</th>(.*?)</tr>", re.S)
_CELL = re.compile(r"<td[^>]*>\s*([^<]*?)\s*</td>", re.S)
_THS_NONE = "暂无机构做出业绩预测"


def _em_payload(code: str):
    r = requests.get(_EM_URL, params={
        "reportName": "RPT_WEB_RESPREDICT", "columns": "ALL", "pageSize": 5, "pageNumber": 1,
        "filter": f'(SECURITY_CODE="{code}")', "source": "WEB", "client": "WEB"}, headers=_UA, timeout=20)
    r.raise_for_status()
    return r.json()


def _ths_page(code: str) -> str:
    r = requests.get(f"https://{_THS_HOST}/new/{code}/worth.html", headers=_UA, timeout=20)
    r.raise_for_status()
    return r.content.decode("gbk", "replace")


def _em_rows(code: str) -> list[dict]:
    src = _NAME[_EM]
    return fetch_status.em_rows(fetch_status.guard(src, _EM_HOST, lambda: _em_payload(code)), src)


def _ths_rows(code: str) -> list[dict]:
    """网页表格 → [{year, n, low, mean, high}]。只有页面明说「暂无」才算没有；表格找不到是改版或拦截，算出错。"""
    src = _NAME[_THS]
    page = fetch_status.guard(src, _THS_HOST, lambda: _ths_page(code))
    m = _TABLE.search(page)
    rows = []
    for y, cells in _ROW.findall(m.group(1)) if m else []:
        c = _CELL.findall(cells)
        if len(c) >= 4 and all(_dec(x) is not None for x in c[:4]):
            rows.append({"year": int(y), "n": int(c[0]), "low": c[1], "mean": c[2], "high": c[3]})
    if rows:
        return rows
    if m is None and _THS_NONE in page:
        return []
    raise fetch_status.SourceError(src, "error", "网页里找不到预测表格，可能已改版")


def _dec(x) -> Decimal | None:
    try:
        v = Decimal(str(x))
    except ArithmeticError:
        return None
    return v if v.is_finite() else None


def _estimates(source: str, rows: list[dict]) -> dict[int, Estimate]:
    """东财按 `YEARn` 配 `YEAR_MARKn`（A 实际、E 预测），不按位置。它只给评级机构总数，个别年度实际给出预测的会略少。"""
    out: dict[int, Estimate] = {}
    if source == _EM:
        row = rows[0] if rows else {}
        n = int(row.get("RATING_ORG_NUM") or 0)
        for i in range(1, 9):
            y, eps = row.get(f"YEAR{i}"), _dec(row.get(f"EPS{i}"))
            if y and eps is not None and str(row.get(f"YEAR_MARK{i}")) == "E" and n >= MIN_ORGS:
                out[int(y)] = Estimate(int(y), n, eps, None, None)
        return out
    for r in rows:
        if r["n"] >= MIN_ORGS:
            out[r["year"]] = Estimate(r["year"], r["n"], Decimal(r["mean"]), Decimal(r["low"]), Decimal(r["high"]))
    return out


def _archived(store, code: str, as_of: date) -> tuple[str, list[dict], str] | None:
    """抓取日距分析时点三天内的存档，取最近一份。看抓取日而不是今天：签名后隔几天再跑，占位符仍要能解析。"""
    best = None
    for src in (_EM, _THS):
        for p in Path(store.root).glob(f"{src}_*.json"):
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
                got = datetime.fromisoformat(d["fetched_at"])
            except (ValueError, KeyError, OSError):
                continue
            if (d.get("params") or {}).get("symbol") != code or not isinstance(d.get("payload"), list) \
                    or abs((got.date() - as_of).days) > MAX_LAG_DAYS:
                continue
            if best is None or got > best[0]:
                best = (got, src, d["payload"], d.get("source_id", ""))
    return best[1:] if best else None


def fetch(code: str, as_of: date, store, today: date | None = None) -> Consensus | None:
    """第二来源的一致预期。None = 分析时点太旧、又没有当时的存档；否则看 `status`：ok / none（确实没有）/ error。"""
    hit = _archived(store, code, as_of)
    if hit is None:
        if as_of < (today or date.today()) - timedelta(days=MAX_LAG_DAYS):
            return None
        whys = []
        for src, get in ((_EM, _em_rows), (_THS, _ths_rows)):
            try:
                rows = get(code)
                _estimates(src, rows)                    # 先解析一遍：解析不了的不存档
            except fetch_status.SourceError as e:
                whys.append(str(e))
                continue
            except (ValueError, TypeError, ArithmeticError, KeyError):
                whys.append(f"{_NAME[src]}字段格式变了，解析不了")
                continue
            url = _EM_URL if src == _EM else f"https://{_THS_HOST}/new/{code}/worth.html"
            hit = src, rows, store.save(src, rows, url, datetime.now(), {"symbol": code})
            break
        else:
            return Consensus(as_of=as_of, window_days=0, stat="均值", status="error", why="；".join(whys))
    src, rows, sid = hit
    return Consensus(as_of=as_of, window_days=0, eps=_estimates(src, rows), stat="均值", provider=_NAME[src],
                     source_id=sid, status="ok" if rows else "none")


def gap(a: Estimate, b: Estimate) -> Decimal | None:
    return (b.median - a.median) / abs(a.median) if a.median else None


def far(c: Consensus) -> list[int]:
    """主口径与第二来源相差超过一成的年度。"""
    if c.check is None or not c.check.eps:
        return []
    return [y for y in sorted(c.eps) if y in c.check.eps and (g := gap(c.eps[y], c.check.eps[y])) is not None and abs(g) > GAP]


def settle(main: Consensus | None, other: Consensus | None) -> tuple[Consensus | None, list[str]]:
    """(用哪一份, 写进清单的提醒)。研报有数就用研报，第二来源挂在 `check` 上；研报没数而它有，才顶上并标明。"""
    if main is None:
        return None, []
    if main.has_data():
        main.check = other or Consensus(as_of=main.as_of, window_days=0, status="stale")
        if main.check.status == "error":
            return main, [f"一致预期的第二来源没取到（{main.check.why}），研报中位数未经核对"]
        if not (wide := far(main)):
            return main, []
        each = "，".join(f"{y} 年 {(a := main.eps[y]).median:.2f} 元（{a.n} 家）对 {(b := main.check.eps[y]).median:.2f} 元"
                        f"（{b.n} 家），差 {gap(a, b):+.0%}" for y in wide)
        return main, [f"⚠ EPS 一致预期两个来源相差超过 10%（研报中位数对{main.check.provider}均值）：{each}；本报告用前者。"
                      "可能是覆盖的券商不同，也可能是送转前后口径不同"]
    if other is None or not other.has_data():
        return main, []
    other.backup = True
    n = max(e.n for e in other.eps.values())
    why = {"error": f"东财个股研报取数失败（{main.why}）",
           "none": f"东财研报接口返回 0 条，但另一来源有 {n} 家机构的预测，0 条这个结果可疑"}.get(
               main.status, "近 180 天给出盈利预测的券商不足两家")
    return other, [f"⚠ {why}；一致预期改用备用来源：{other.provider}（均值，{n} 家），不是研报中位数"]


def check_facts(other: Consensus) -> list:
    """核对值入账，正文才能用占位符引用。键与主口径分开，免得被当成同一个数。"""
    from ir_agent.ledger import Fact, Method

    return [Fact(key=f"consensus_check.{k}", value=Decimal(v), unit=u, period=f"{y}FY", as_of=other.as_of,
                 source_id=other.source_id, method=Method.REPORTED)
            for y, e in sorted(other.eps.items()) for k, v, u in (("eps", e.median, "元"), ("brokers", e.n, "家"))]
