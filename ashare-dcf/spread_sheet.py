# -*- coding: utf-8 -*-
"""「1c_悲观乐观合成」：把悲观、乐观从「全部同向」收窄到约十次里一次（ir-agent 第二批第 3 项）。

us-dcf 与 ashare-dcf 各放一份，内容相同。两部分：
  attach()  建表时写入。单项极端值移到 G（乐观）、H（悲观）列，B、D 列改成
            「中性 + 收窄比例 ×（单项极端 − 中性）」，下游公式不动；中性列（C）不碰。
  resolve() / check()  验算时用。相关系数的归类规则在这里**另写一遍**，收窄比例与单项影响都从工作簿重算，
            不采信表里现成的数。
没有这张表的工作簿（旧文件、直接用命令行生成的）一切照旧。
"""
from __future__ import annotations

import math

from openpyxl.styles import Alignment, Font, PatternFill

SHEET = "1c_悲观乐观合成"
SW = "口径开关（1=按相关系数合成 0=压力情形：全部同时最差或最好）"
K_EFF, K_CALC, K_SUM, K_ROOT = "收窄比例（生效）", "收窄比例（计算）", "单项影响合计", "合成后的影响"
TURN, MAINT = "目标固定资产周转率（资本开支反推用）", "维持性投资 / 营收（资本开支反推用）"
IT_HDR, ALT_HDR, P_HDR = "判断项", "同组相关系数", "相关系数"
_IN, _FX, _HD = Font(color="0000FF", size=10), Font(color="000000", size=10), Font(bold=True, size=10)
_GREY, _YEL, _BLU = Font(size=9, color="808080"), PatternFill("solid", fgColor="FFF2CC"), PatternFill("solid", fgColor="D9E1F2")
_KCELL = {"1b_驱动分解": ("$G$2", "$H$2")}          # 各表放收窄比例的格；假设页在第 4 行
_KDFLT = ("$G$4", "$H$4")


def _kc(sheet):
    return _KCELL.get(sheet, _KDFLT)


def attach(wb, sp: dict, cells: dict, a_sheet: str, capex=None):
    """`cells`：判断项键 → (表名, [行号])。`capex`：[(行, 增速行)]，随增速反推的资本开支行（A 股）。"""
    ws = wb.create_sheet(SHEET, wb.sheetnames.index("1b_驱动分解") + 1 if "1b_驱动分解" in wb.sheetnames else 1)
    ws.column_dimensions["A"].width = 46
    for c in "BCDEF":
        ws.column_dimensions[c].width = 14
    ws.column_dimensions["G"].width = 30
    r = 1

    def text(t, font=_GREY):
        nonlocal r
        ws.cell(r, 1, t).font = font; r += 1

    def head(*ts):
        nonlocal r
        for i, t in enumerate(ts):
            c = ws.cell(r, 1 + i, t); c.font = _HD; c.fill = _BLU; c.alignment = Alignment(horizontal="center")
        r += 1

    def put(row, col, v, fmt="0.0000", inp=False):
        c = ws.cell(row, col, v); c.number_format = fmt; c.font = _IN if inp else _FX
        if inp:
            c.fill = _YEL
        return c
    text("悲观、乐观的合成：约十次里最差、最好的一次", Font(bold=True, size=12))
    text("收窄比例 = √(单项影响 × 相关系数 × 单项影响) ÷ 单项影响合计；悲观、乐观分别算。各判断项只从中性走这么远。不是概率保证。")
    text(sp["source"] + "。")
    if sp.get("borrowed"):
        text("本公司是美股：没有同类数据，相关系数借用 A 股。")
    text("单项影响、下方每股价值是生成时算好的数。改了判断项之后，收窄比例要重新生成工作簿才准；改相关系数会立即生效。")
    r += 1
    ws.cell(r, 1, SW).font = _HD; put(r, 2, 1, "0", True); sw = f"$B${r}"; r += 2
    head(P_HDR, "取值", "编号", "来源")
    prow = {}
    for p in sp["params"]:
        ws.cell(r, 1, p["label"]).font = _FX; put(r, 2, p["value"], "0.00", True)
        ws.cell(r, 3, p["id"]).font = _GREY; ws.cell(r, 4, p["source"]).font = _GREY
        prow[p["id"]] = f"$B${r}"; r += 1
    if sp.get("capex"):
        ws.cell(r, 1, TURN).font = _FX; put(r, 2, sp["capex"]["turn"], "0.0000", True); turn = f"'{SHEET}'!$B${r}"; r += 1
        ws.cell(r, 1, MAINT).font = _FX; put(r, 2, sp["capex"]["maint"], "0.00000", True); mnt = f"'{SHEET}'!$B${r}"; r += 1
    r += 1
    items, n = sp["items"], len(sp["items"])
    ks = r; r += 5 + 1                                     # 收窄比例一块，等单项影响的行号定了再写
    al = r; r += 5 + 1
    head(IT_HDR, "类别", "单项影响：乐观", "单项影响：悲观", "乐观（× 相关系数）", "悲观（× 相关系数）", "所在行",
         *[x["label"] for x in items])
    i0 = r
    for i, x in enumerate(items):
        ws.cell(r, 1, x["label"]).font = _FX; ws.cell(r, 2, f"{x['group']}/{x['kind']}").font = _GREY
        put(r, 3, x["bull"], "0.0000"); put(r, 4, x["bear"], "0.0000")
        for col, src in ((5, "C"), (6, "D")):
            put(r, col, "=" + "+".join(f"{_col(8 + j)}{r}*{src}{i0 + j}" for j in range(n)))
        sh, rows = cells[x["key"]]
        ws.cell(r, 7, f"{sh}!{','.join(map(str, rows))}").font = _GREY
        for j in range(n):
            ids = sp["pairs"][i][j]
            put(r, 8 + j, 1 if i == j else ("=" + "*".join(prow[k] for k in ids) if ids else 0), "0.00")
        r += 1
    i1 = r - 1

    def block(col, a, b):
        return f"{col}{a}:{col}{b}"
    r = ks
    head("收窄比例", "乐观", "悲观")
    sum_r, root_r, calc_r, eff_r = r, r + 1, r + 2, r + 3
    for c, s, q in (("B", "C", "E"), ("C", "D", "F")):
        ci = "ABC".index(c) + 1
        put(sum_r, ci, f"=SUM({block(s, i0, i1)})")
        put(root_r, ci, f"=SQRT(MAX(0,SUMPRODUCT({block(s, i0, i1)},{block(q, i0, i1)})))")
        put(calc_r, ci, f"=IF({c}{sum_r}>0,MIN(1,{c}{root_r}/{c}{sum_r}),1)", "0.0%")
        put(eff_r, ci, f"=IF({sw}=1,{c}{calc_r},1)", "0.0%")
    for row, t in ((sum_r, K_SUM), (root_r, K_ROOT), (calc_r, K_CALC), (eff_r, K_EFF)):
        ws.cell(row, 1, t).font = _HD if row == eff_r else _FX
    r = al
    head(ALT_HDR, "收窄：乐观", "收窄：悲观", "每股：乐观", "每股：悲观", "说明")
    grp = [[i0 + i for i, x in enumerate(items) if x["group"] == g and x["kind"] == "factor"] for g in ("rev", "gm")]

    def cross(col):          # 同组因子两两相乘之和 ×2 = (Σs)² − Σs²；同组相关系数每变 1，合成影响的平方变这么多
        ps = [f"SUM({block(col, g[0], g[-1])})^2-SUMPRODUCT({block(col, g[0], g[-1])},{block(col, g[0], g[-1])})"
              for g in grp if len(g) > 1]
        return "+".join(ps) if ps else "0"
    v = sp["values"]
    rows = [(float(w), a, "同组相关系数是假设，改成这个值时（只作对照" + ("" if float(w) else "；0 与表里其他系数不完全相容") + "）") for w, a in sp["alt"].items()]
    rows.insert(1, (None, v, "生成时采用的取值"))
    for w, a, note in rows:
        c = put(r, 1, w if w is not None else next(p["value"] for p in sp["params"] if p["id"] == "same_factor"), "0.0")
        c.alignment = Alignment(horizontal="left")
        for ci, k, s in ((2, "B", "C"), (3, "C", "D")):
            put(r, ci, f"=IF({k}{sum_r}>0,MIN(1,SQRT(MAX(0,{k}{root_r}^2+($A{r}-{prow['same_factor']})*({cross(s)})))/{k}{sum_r}),1)",
                "0.0%")
        put(r, 4, a["bull"], "0.00"); put(r, 5, a["bear"], "0.00"); ws.cell(r, 6, note).font = _GREY; r += 1
    ws.cell(r, 1, "压力情形").font = _FX; put(r, 2, 1, "0.0%"); put(r, 3, 1, "0.0%")
    put(r, 4, v["stress_bull"], "0.00"); put(r, 5, v["stress_bear"], "0.00")
    ws.cell(r, 6, "所有判断项同时最好或最差，比十次里一次罕见得多").font = _GREY

    # ---- 单项极端值移到 G、H，B、D 改成公式 ----
    for sh in dict.fromkeys(s for s, _ in cells.values()):
        w = wb[sh]; gk, hk = (x.replace("$", "") for x in _kc(sh))
        for cell, lab, c in ((gk, "乐观收窄比例", "B"), (hk, "悲观收窄比例", "C")):
            k = w[cell]; k.value = f"='{SHEET}'!${c}${eff_r}"; k.number_format = "0.0%"; k.font = Font(color="008000", size=10)
            up = w.cell(k.row - 1, k.column, lab); up.font = _GREY
        for c in "GH":
            w.column_dimensions[c].width = 16
        for q in range(1, w.max_row + 1):
            if w.cell(q, 1).value in ("稳态项", "假设项", "项目 / 年"):
                for c, t in ((7, "乐观（单项极端）"), (8, "悲观（单项极端）")):
                    h = w.cell(q, c, t); h.font = _HD; h.fill = _BLU
    for sh, rows_ in cells.values():
        w = wb[sh]; gk, hk = _kc(sh)
        for q in rows_:
            for src, dst, k in ((2, 7, gk), (4, 8, hk)):
                a, b = w.cell(q, src), w.cell(q, dst)
                b.value, b.number_format, b.font, b.fill = a.value, a.number_format, _IN, _YEL
                a.value = f"=C{q}+{k}*({'G' if dst == 7 else 'H'}{q}-C{q})"; a.font = _FX; a.fill = PatternFill()
    if sp.get("capex"):
        w = wb[a_sheet]
        for q, g in capex or []:
            for c in "BD":
                w[f"{c}{q}"].value = f"=ROUND((MAX({c}{g},0)/{turn}+{mnt})/(1+{c}{g}),4)"; w[f"{c}{q}"].font = _FX


def _col(i):
    from openpyxl.utils import get_column_letter
    return get_column_letter(i)


# ------------------------------------------------------------
# 验算：另写一遍规则，从工作簿重算
# ------------------------------------------------------------
_COST = {"sell", "admin", "sga", "rd"}


def _corr(a, b, P):
    """归类规则的第二份实现（与 ir_agent.spread.pair_ids 独立，写错一边会对不上）。"""
    (ga, ka), (gb, kb) = a, b
    cross = P["early_steady"] if (ka == "steady") != (kb == "steady") else 1.0
    if ga == gb:
        return P["early_steady"] if ka != kb else P["same_factor"]
    if "rev" in (ga, gb):
        o = gb if ga == "rev" else ga
        return P["rev_" + o] * cross if "rev_" + o in P else 0.0
    if ga in _COST and gb in _COST:
        return P["opex_opex"] * cross
    if "gm" in (ga, gb) and (ga in _COST or gb in _COST):
        return P["gm_opex"] * cross
    return 0.0


def read(wb):
    if SHEET not in wb.sheetnames:
        return None
    ws = wb[SHEET]
    A = {ws.cell(r, 1).value: r for r in range(ws.max_row, 0, -1)}
    out = {"sw": float(ws.cell(A[SW], 2).value), "sw_cell": (A[SW], 2), "eff": A[K_EFF], "P": {}, "items": [], "alt": []}
    r = A[P_HDR] + 1
    while ws.cell(r, 3).value:
        out["P"][ws.cell(r, 3).value] = float(ws.cell(r, 2).value); r += 1
    if TURN in A:
        out["capex"] = (float(ws.cell(A[TURN], 2).value), float(ws.cell(A[MAINT], 2).value))
    r = A[IT_HDR] + 1
    while ws.cell(r, 7).value:
        sh, rows = ws.cell(r, 7).value.rsplit("!", 1)
        g, k = ws.cell(r, 2).value.split("/")
        out["items"].append({"label": ws.cell(r, 1).value, "row": r, "type": (g, k), "bull": float(ws.cell(r, 3).value),
                             "bear": float(ws.cell(r, 4).value), "cells": [(sh, int(x)) for x in rows.split(",")]})
        r += 1
    for r in range(A[ALT_HDR] + 1, A[ALT_HDR] + 4):
        out["alt"].append({"row": r, "w": float(ws.cell(r, 1).value), "bull": float(ws.cell(r, 4).value),
                           "bear": float(ws.cell(r, 5).value)})
    return out


def ratio(sp, side, same=None) -> float:
    P = dict(sp["P"]) if same is None else {**sp["P"], "same_factor": same}
    s = [x[side] for x in sp["items"]]
    if sum(s) <= 0:
        return 1.0
    q = 0.0
    for i, a in enumerate(sp["items"]):
        q += s[i] ** 2 + 2 * sum(s[i] * s[j] * _corr(a["type"], b["type"], P)
                                 for j, b in enumerate(sp["items"]) if j < i)
    return min(1.0, math.sqrt(max(q, 0.0)) / sum(s))


def resolve(wb, k=None):
    """把各表的收窄比例格换成独立算出的数（只改内存里的副本），后面读 B、D 列就不依赖表里的公式。"""
    sp = read(wb)
    if sp is None:
        return None
    if k is None:
        k = (ratio(sp, "bull"), ratio(sp, "bear")) if sp["sw"] == 1 else (1.0, 1.0)
    for sh in {s for x in sp["items"] for s, _ in x["cells"]}:
        for cell, v in zip(_kc(sh), k):
            wb[sh][cell.replace("$", "")].value = float(v)
    return sp


def capex_path(sp, growth, cells):
    """资本开支 / 营收：由收窄后的当年增速反推（`cells` 里已是数字的格照用：首年锚定）。"""
    t, m = sp["capex"]
    return [float(c) if isinstance(c, (int, float)) else round((max(g, 0.0) / t + m) / (1 + g), 4)
            for c, g in zip(cells, growth)]


def check(path, load, read_inputs, recompute, value_of, scen_cell, deep: bool) -> list:
    """`value_of(列行)`：公式引擎算出的本表单元格值。`deep`：再把每一项单独拨到极端重算一遍（只在中性档做一次）。"""
    wb = load(path); sp = read(wb)
    if sp is None:
        return []
    fails = []
    want = (ratio(sp, "bull"), ratio(sp, "bear")) if sp["sw"] == 1 else (1.0, 1.0)

    def cmp(name, cell, got, ref, tol):
        if got is None or got != got or abs(got - ref) > tol:
            fails.append((name, cell, got, round(ref, 6)))
    for c, w, n in (("B", want[0], "乐观"), ("C", want[1], "悲观")):
        cmp(f"{K_EFF}{n}", f"{c}{sp['eff']}", value_of(f"{c}{sp['eff']}"), w, 1e-6)
    for a in sp["alt"]:
        for c, side in (("B", "bull"), ("C", "bear")):
            cmp(f"收窄比例（同组 {a['w']:g}）", f"{c}{a['row']}", value_of(f"{c}{a['row']}"), ratio(sp, side, a["w"]), 1e-6)
    if not deep:
        return fails
    owned = [c for x in sp["items"] for c in x["cells"]]
    has = [(sh, q) for sh in {s for s, _ in owned} for q in range(1, wb[sh].max_row + 1)
           if isinstance(wb[sh].cell(q, 7).value, (int, float)) and wb[sh].cell(q, 1).value]
    if sorted(owned) != sorted(has):
        fails.append(("单项极端值的行与判断项对不上", SHEET, len(has), len(owned)))
    keep = {c: (wb[c[0]].cell(c[1], 7).value, wb[c[0]].cell(c[1], 8).value) for c in owned}
    sc_sheet, sc_row = scen_cell

    def price(side, k, only=None):
        """`only`：只让这一项走，其余留在中性；None = 全部一起走 k。"""
        for c, (g, h) in keep.items():
            w = wb[c[0]]; mid = w.cell(c[1], 3).value
            on = only is None or c in only["cells"]
            w.cell(c[1], 7).value, w.cell(c[1], 8).value = (g, h) if on else (mid, mid)
        wb[sc_sheet].cell(sc_row, 2).value = {"bull": 1, "base": 2, "bear": 3}[side]
        return float(recompute(read_inputs(path, wb=wb, k=(k, k)))[1]["ps"])
    base = price("base", 1.0); tol = 1e-4 * max(1.0, abs(base))
    for x in sp["items"]:
        cmp(f"单项影响 {x['label']}（乐观）", f"C{x['row']}", x["bull"], price("bull", 1.0, x) - base, tol)
        cmp(f"单项影响 {x['label']}（悲观）", f"D{x['row']}", x["bear"], base - price("bear", 1.0, x), tol)
    for a in sp["alt"]:
        for c, side in (("D", "bull"), ("E", "bear")):
            cmp(f"每股价值（同组 {a['w']:g}）", f"{c}{a['row']}", a[side], price(side, ratio(sp, side, a["w"])), tol)
    return fails
