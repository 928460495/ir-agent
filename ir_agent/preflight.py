"""开工前的检查：这家公司能不能建估值模型。只取报表、不调用模型，不花额度。

此前「不能建模」要到第三步校准时才发现，前两步的额度已经花掉了。这里用的是估值引擎自己的取数和拒绝规则，
不另写一套 —— 两处规则不同，就会出现「开工前说行、第三步又说不行」。

结论分三种：能（ok=True）、不能（ok=False，why 是给人看的一句话）、没查成（ok=None，网络等原因，不拦人）。
行情、利率在第三步才取，它们出问题不在这里报。
"""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path

from ir_agent import dcf


def _said(e: Exception) -> str:
    """引擎的拒绝理由里给人看的部分；「排查：python3 …」那段是写给改代码的人的，去掉。"""
    lines = [x.strip().lstrip("· ") for x in str(e).split("\n\n多半是")[0].splitlines()]
    return " ".join(x for x in lines if x)


def _engine():
    return dcf._load(Path(os.environ.get(dcf.ENV_DIR) or dcf.DEFAULT_DIR))[0]          # noqa: SLF001


def _verdict(ok, why="", notes=()):
    return dict(ok=ok, why=why, notes=list(notes))


def check_cn(code: str, stmts: dict) -> dict:
    """A 股：给定三张报表，用估值引擎的规则判断。"""
    D = _engine()
    try:
        ann = D.annual_periods(stmts["income"], 5)
        D.assert_non_financial(stmts["balance"], ann[-1], stmts["income"])
        D.assert_modelable(stmts["income"], ann)
    except D.DataError as e:
        return _verdict(False, _said(e))
    notes = [f"上市不久，只有 {len(ann)} 年年报，历史平均值参考意义有限"] if len(ann) < 5 else []
    return _verdict(True, notes=notes)


def check(code: str, as_of: date, store=None) -> dict:
    """联网取报表再判断。取不到就说没查成，不当作不能。`as_of` 与美股版对齐；这里只看最近的年报。"""
    try:
        D = _engine()
        return check_cn(code, D.fetch_statements(D.validate_code(code)))
    except Exception as e:                                        # noqa: BLE001
        return _verdict(None, f"{type(e).__name__}: {e}"[:300])
