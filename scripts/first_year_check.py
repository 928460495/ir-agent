"""首年外推规则的历史检验：假装只公布了前 1～3 季，用规则估全年，和后来的实际比。

    python scripts/coverage_check.py --cache DIR     # 先把报表存到 DIR
    python scripts/first_year_check.py DIR

比较现行规则（最近一季同比，逐季打折）与 2026-12-27 之前的规则（年初至今同比）。改 FADE 或外推方式之前先跑这个：平均误差没有变小就不要改。
"""

from __future__ import annotations

import statistics as st
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "ashare-dcf")]

import ashare_calibrate as C                                       # noqa: E402


def years(cache: Path) -> list[tuple]:
    """[(公司, 去年四季营收, 去年四季成本, 本年四季营收, 本年四季成本)]，单季都为正才用。"""
    import pandas as pd

    out = []
    for f in sorted(cache.glob("*.pkl")):
        inc = pd.read_pickle(f)["income"]
        if "营业成本" not in inc:
            continue

        def quarters(y):
            q = [C.single_quarters([C._v(inc, item, f"{y}{e}") for e in C.QUARTER_ENDS])          # noqa: SLF001
                 for item in ("营业总收入", "营业成本")]
            return None if any(x is None or x <= 0 for s in q for x in s) else q
        ys = sorted({int(p[:4]) for p in inc.index})
        for y in ys[1:]:
            A, B = quarters(y - 1), quarters(y)
            if A and B:
                out.append((f.stem, *A, *B))
    return out


def main(argv: list[str]) -> int:
    rows = years(Path(argv[0]))
    print(f"{len({r[0] for r in rows})} 家公司、{len(rows)} 个年度")
    for k in (1, 2, 3):
        for name, kw in (("现行", {}), ("旧规则", {"ytd": True})):
            err = []
            for _, pr, pc, cr, cc in rows:
                q, _why = C.quarterly_estimate(pr, pc, cr[:k], cc[:k], **kw)
                o, _why = C.quarterly_estimate(pr, pc, cr[:k], cc[:k], **({} if kw else {"ytd": True}))
                if q and o:                                    # 两种规则都肯锚定的年度才比
                    err.append((abs(q["fy_rev"] / sum(cr) - 1),
                                abs(q["fy_cogs"] / q["fy_rev"] - sum(cc) / sum(cr)) * 100))
            rv, gm = zip(*err)
            print(f"已公布 {k} 季 {name}（{len(err)} 个年度） 营收误差 平均 {st.mean(rv):.2%} 中位 {st.median(rv):.2%}"
                  f"｜毛利率误差 平均 {st.mean(gm):.2f} 点 中位 {st.median(gm):.2f} 点")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
