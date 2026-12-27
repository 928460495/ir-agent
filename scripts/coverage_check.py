"""固定名单检查：一批差别很大的公司，能不能建模的结论和预期一致，取数口径没有悄悄变。

    python scripts/coverage_check.py                 # 整份名单，联网取报表（只取报表，不调用模型）
    python scripts/coverage_check.py 600519 600176         # 只查几家
    python scripts/coverage_check.py --cache DIR     # 报表存在 DIR，下次不再联网

改了取数、拒绝规则或报表口径之后跑一遍。名单与预期在 scripts/coverage.txt；结论和预期不同时退出码为 1，
是规则改好了就更新名单，不是就说明改坏了。报表数据不进仓库。
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from ir_agent import preflight                                 # noqa: E402

LIST = HERE / "coverage.txt"


def expected(path: Path = LIST) -> dict[str, bool]:
    rows = [x.split("#")[0].split() for x in path.read_text(encoding="utf-8").splitlines()]
    return {r[0]: r[1] == "能" for r in rows if r}


def look(code: str, as_of: date, cache: Path | None) -> dict:
    f = cache / f"{code}.pkl" if cache else None
    if f and f.exists():
        return preflight.check_cn(code, pd.read_pickle(f))
    D = preflight._engine()                                    # noqa: SLF001
    stmts = D.fetch_statements(D.validate_code(code))
    if f:
        pd.to_pickle(stmts, f)
    return preflight.check_cn(code, stmts)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("codes", nargs="*")
    ap.add_argument("--cache", type=Path)
    ap.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    a = ap.parse_args()
    if a.cache:
        a.cache.mkdir(parents=True, exist_ok=True)
    want, bad = expected(), []
    for code in a.codes or want:
        try:
            r = look(code, a.as_of, a.cache)
        except Exception as e:                                 # noqa: BLE001
            r = dict(ok=None, why=f"没查成：{type(e).__name__}: {e}", notes=[])
        wrong = code in want and r["ok"] is not want[code]
        bad += [code] if wrong else []
        said = {True: "能", False: "不能", None: "没查成"}[r["ok"]]
        print(f"{'✗' if wrong else '✓'} {code} {said} {(r['why'] or '；'.join(r['notes']))[:150]}", flush=True)
    print(f"和预期不同：{'、'.join(bad)}" if bad else "全部和预期一致")
    return int(bool(bad))


if __name__ == "__main__":
    raise SystemExit(main())
