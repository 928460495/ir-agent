# -*- coding: utf-8 -*-
"""假设页的版式（设计 2026-12-26 第四节）：判断项右侧三列、折叠次要小节、三档相同时的显示。

us-dcf 与 ashare-dcf 各放一份，内容相同。只写说明与格式，不碰任何数值和公式。
G、H 两列归「1c_悲观乐观合成」用，所以说明从 I 列起。
"""
from __future__ import annotations

import re

from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.styles.differential import DifferentialStyle
from openpyxl.styles.numbers import NumberFormat

COLS = (("外部对照", "ext", 56), ("理由", "why", 70), ("来源与日期", "src", 46))
FIRST = 9                                               # I 列
_HD, _BLU = Font(bold=True, size=10), PatternFill("solid", fgColor="D9E1F2")
_TXT = Font(size=9, color="404040")
MISSING = "没有填理由"


def annotate(ws, heads: list[int], rows: dict, notes: dict):
    """`rows`：判断项名 → [第 1 年的行号, …]；稳态项只有一个行号。`notes`：判断项名 → {第几年（稳态 0）: {ext, why, src}}。"""
    if not notes:
        return
    for i, (t, _, w) in enumerate(COLS):
        ws.column_dimensions[chr(ord("I") + i)].width = w
        for q in heads:
            c = ws.cell(q, FIRST + i, t); c.font = _HD; c.fill = _BLU; c.alignment = Alignment(horizontal="center")
    for name, at in rows.items():
        for k, q in enumerate(at):
            n = (notes.get(name) or {}).get(0 if name.startswith(("稳态", "终值")) else k + 1) or {}
            for i, (_, key, _) in enumerate(COLS):
                v = n.get(key) or (MISSING if key == "why" and n.get("judged") else "")
                if v:
                    # 以等号开头的文字会被当成公式
                    c = ws.cell(q, FIRST + i, v.lstrip("=")); c.font = _TXT
                    c.alignment = Alignment(vertical="top", wrap_text=False)


_HEAD = re.compile(r"^([一二三四五六七八](（补）)?、|稳态与终值（|结果$|检查区|参考：不进估值$)")
_CLOSED = re.compile(r"^(四、自动|五、|五（补）|七、股本|八、)")
_DETAIL = re.compile(r"^(季度估算：(季度$|去年|本年)|去年第|本年第)")


def fold_default(ws):
    """收起自动校准、期初余额、融资、诊断四节与季度明细。节里有 ⚠ 或 ❌ 的不收，免得把警告藏起来。"""
    text = {q: str(ws.cell(q, 1).value or "") for q in range(1, ws.max_row + 1)}
    heads = [q for q in text if _HEAD.match(text[q])] + [ws.max_row + 2]
    blocks = []
    for h, nxt in zip(heads, heads[1:]):
        end = nxt - 2
        if _CLOSED.match(text[h]):
            bad = any(m in str(ws.cell(q, c).value or "") for q in range(h + 1, end + 1) for c in (1, 2) for m in "⚠❌")
            if not bad:
                blocks.append((h, h + 1, end))
        elif text[h].startswith("三"):
            run = [q for q in range(h + 1, end + 1) if _DETAIL.match(text[q])]
            while run:                                    # 每一段连续的季度明细各收一次
                b = next((q for q in run if q + 1 not in run), run[-1])
                blocks.append((h, run[0], b)); run = [q for q in run if q > b]
    fold(ws, blocks)


def fold(ws, blocks: list[tuple[int, int, int]]):
    """`blocks`：[(标题行, 首行, 末行)]，收起首行到末行；标题行写明怎么展开。"""
    ws.sheet_properties.outlinePr.summaryBelow = False
    for head, a, b in blocks:
        if b < a:
            continue
        ws.row_dimensions.group(a, b, outline_level=1, hidden=True)
        c = ws.cell(head, 6); c.value = "有收起的行，点左侧的 + 展开"; c.font = Font(color="FFFFFF", size=9, italic=True)


def same_tiers(ws, blocks: list[tuple[int, int]]):
    """悲观、乐观与中性相同的格显示「同中性」，免得以为给了三个情景。值不变。"""
    grey = DifferentialStyle(font=Font(color="A6A6A6"), numFmt=NumberFormat(numFmtId=190, formatCode='"同中性"'))
    for a, b in blocks:
        for col in "BD":
            rule = FormulaRule(formula=[f"ABS({col}{a}-$C{a})<0.0000001"])
            rule.dxf = grey
            ws.conditional_formatting.add(f"{col}{a}:{col}{b}", rule)
