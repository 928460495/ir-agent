"""重新估计 `ir_agent/spread.py` 里的相关系数（第二批第 3 项）。

用法：python scripts/estimate_scenario_corr.py <缓存目录> [起始年 结束年]
    缓存目录放取来的原始数据（东财利润表汇总，公开接口），请放在仓库外面，不要提交。

口径：沪深非金融公司、营收 1 亿元以上；费用率 = 销售 + 管理费用率（该接口没有研发费用）；2018 年起研发单列，
跨 2018 年的变化不用。输出 1、3、5 年变化的秩相关，一律按有利方向（增速高、毛利率升、费用率降为正）。
只打印结果，不改代码：表里的取值由人看过再改。
"""
from __future__ import annotations

import json
import re
import sys
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

URL = "https://datacenter-web.eastmoney.com/api/data/v1/get?"
COLS = ("SECURITY_CODE,INDUSTRY_NAME,TOTAL_OPERATE_INCOME,OPERATE_COST,SALE_EXPENSE,MANAGE_EXPENSE")


def page(cache: Path, year: int, p: int) -> dict:
    f = cache / f"{year}_{p}.json"
    if not f.exists():
        q = urllib.parse.urlencode(dict(reportName="RPT_DMSK_FN_INCOME", columns=COLS, pageSize=500, pageNumber=p,
                                        filter=f"(REPORT_DATE='{year}-12-31')", sortColumns="SECURITY_CODE", sortTypes=1))
        with urllib.request.urlopen(URL + q, timeout=30) as r:
            body = r.read()
        if not (json.loads(body).get("result") or {}).get("data"):
            raise SystemExit(f"{year} 年第 {p} 页没有数据，请稍后重试")
        f.write_bytes(body)
    return json.loads(f.read_text(encoding="utf-8"))["result"]


def load(cache: Path, years) -> pd.DataFrame:
    with ThreadPoolExecutor(4) as ex:
        first = dict(zip(years, ex.map(lambda y: page(cache, y, 1), years)))
        jobs = [(y, p) for y in years for p in range(2, first[y]["pages"] + 1)]
        rest = list(ex.map(lambda a: (a[0], page(cache, *a)), jobs))
    rows = [(x["SECURITY_CODE"], y, x["INDUSTRY_NAME"], x["TOTAL_OPERATE_INCOME"], x["OPERATE_COST"], x["SALE_EXPENSE"],
             x["MANAGE_EXPENSE"]) for y, res in [*first.items(), *rest] for x in res["data"]]
    d = pd.DataFrame(rows, columns="c y ind rev cogs sell adm".split()).drop_duplicates(["c", "y"])
    d = d[d.c.str.match(r"^(00|30|60|68)") & ~d.ind.fillna("").str.contains("银行|证券|保险|多元金融")]
    d = d[(d.rev >= 1e8) & d.cogs.notna() & d.adm.notna() & (d.cogs > 0)].copy()
    d["gm"], d["s"], d["a"] = 1 - d.cogs / d.rev, d.sell.fillna(0) / d.rev, d.adm / d.rev
    d["e"] = d.s + d.a
    return d[(d.gm > -1) & (d.e < 2)]


def change(d: pd.DataFrame, h: int) -> pd.DataFrame:
    b = d[["c", "y", "rev", "gm", "s", "a", "e"]].copy()
    b["y"] += h
    m = d.merge(b, on=["c", "y"], suffixes=("", "0"))
    m = m[~((m.y >= 2018) & (m.y - h < 2018))]
    return pd.DataFrame({"增速": np.log(m.rev / m.rev0) / h, "毛利率升": m.gm - m.gm0, "销售费率降": m.s0 - m.s,
                         "管理费率降": m.a0 - m.a, "两项合计降": m.e0 - m.e, "行业": m.ind})


def main() -> None:
    if len(sys.argv) not in (2, 4) or re.match(r"-", sys.argv[1]):
        raise SystemExit(__doc__)
    cache = Path(sys.argv[1])
    cache.mkdir(parents=True, exist_ok=True)
    y0, y1 = (int(x) for x in sys.argv[2:4]) if len(sys.argv) == 4 else (2015, 2025)
    d = load(cache, range(y0, y1 + 1))
    print(f"{y0}–{y1}：{d.c.nunique():,} 家，{len(d):,} 个公司年度，{d.ind.nunique()} 个行业")
    pairs = [("增速", "毛利率升"), ("增速", "销售费率降"), ("增速", "管理费率降"), ("增速", "两项合计降"),
             ("销售费率降", "管理费率降"), ("毛利率升", "两项合计降")]
    for h in (1, 3, 5):
        m = change(d, h)
        s = m.drop(columns="行业").corr("spearman")
        print(f"{h} 年变化（{len(m):,} 对）：" + "，".join(f"{a}×{b} {s.loc[a, b]:.2f}" for a, b in pairs))
    m = change(d, 1)
    big = [g.drop(columns="行业").corr("spearman") for _, g in m.groupby("行业") if len(g) >= 150]
    for a, b in pairs:
        q = np.percentile([x.loc[a, b] for x in big], [10, 50, 90])
        print(f"分行业（{len(big)} 个）{a}×{b}：10%/50%/90% 分位 {q[0]:.2f} / {q[1]:.2f} / {q[2]:.2f}")


if __name__ == "__main__":
    main()
