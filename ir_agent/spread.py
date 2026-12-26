"""悲观、乐观按「约十次里最差、最好的一次」合成（第二批第 3 项）。

判断项里每一项的悲观、乐观各自约是十次里的一次。十几项**同时**走到最差的机会远小于十分之一，所以全部同向
相加会把区间拉得过宽。这里先算每一项单独走到极端时每股价值变多少（s），再按相关系数表（R）合成：

    收窄比例 k = √(sᵀ R s) ÷ Σs        （悲观、乐观两侧分别算，封顶 1）

然后所有项都只从中性走 k 这么远。工作簿里 k 是活公式；s 在生成工作簿时算好写入，`spread_sheet` 从工作簿
另走一条路重算核对。原来的「全部同时最差或最好」保留，叫「压力情形」。

依据与检验见 `source_text()`；重新计算相关系数：`scripts/estimate_scenario_corr.py`。
"""
from __future__ import annotations

import copy
import math
from dataclasses import dataclass, replace
from decimal import Decimal

SHEET = "1c_悲观乐观合成"
# 判断项里悲观、乐观的定义：填写者、审核者、辩论裁决者读同一句。
CASE_DEF = ("悲观、乐观的含义：这一项**单独看**、把第 1–5 年**五年合起来**看，约十次里最差、最好的一次；"
            "不是每一年都最差或最好（单年的极端值不会连续出现五年），也不是最坏的想象。"
            "各项同时最差的情形由代码另算，叫「压力情形」，不要为了留余地把单项放宽。")


@dataclass(frozen=True)
class Corr:
    id: str
    label: str
    value: float
    source: str
    measured: tuple[float, ...] = ()      # 1、3、5 年变化的秩相关（有利方向）；空 = 没有数据


SAMPLE = {"years": "2015–2025", "companies": 5128, "company_years": 52489, "pairs": (42776, 24772, 14637),
          "scope": "沪深非金融公司、营收 1 亿元以上，东财利润表汇总（公开接口）"}

# 相关系数一律按「有利方向」：增速高、毛利率升、费用率降为正。取值 = 1、3、5 年三个口径的中间水平，取整到 0.05。
TABLE = (
    Corr("rev_gm", "营收增速 × 毛利率上升", 0.05, "A 股实测", (0.08, 0.06, 0.02)),
    Corr("rev_sell", "营收增速 × 销售费用率下降", 0.35, "A 股实测", (0.35, 0.36, 0.25)),
    Corr("rev_admin", "营收增速 × 管理费用率下降", 0.55, "A 股实测", (0.56, 0.58, 0.52)),
    Corr("rev_sga", "营收增速 × 销售及管理费用率下降", 0.50, "A 股实测", (0.52, 0.54, 0.45)),
    Corr("rev_rd", "营收增速 × 研发费用率下降", 0.50, "没有研发费用数据，借用销售及管理费用率的结果"),
    Corr("opex_opex", "两项费用率同时下降", 0.35, "A 股实测（销售 × 管理）；与研发的借用", (0.33, 0.37, 0.31)),
    Corr("gm_opex", "毛利率上升 × 费用率下降", 0.0, "A 股实测接近 0，取 0", (-0.05, -0.04, -0.09)),
    Corr("early_steady", "同一科目：前五年 × 稳态", 0.55, "A 股实测，前一段与更长期变化（毛利率、费用率）",
         (0.51, 0.60, 0.57)),
    Corr("same_factor", "同一组因子之间（如销量 × 价格）", 0.30, "假设：公开数据拆不出单个因子"),
)
SAME = ("终值所得税率", "永续增长率")          # 选填，三档必须同值：没有好坏之分，不进合成
ALT_SAME = (0.0, 0.6)                    # 同组相关系数是假设，另列改成这两个值时的悲观、乐观
_ID = {c.id: c for c in TABLE}
_OPEX = ("sell", "admin", "sga", "rd")
_ITEM_GROUP = {"研发费用率": "rd", "销售及管理费用率": "sga", "销售费用率": "sell", "管理费用率": "admin",
               "其他经营费用率": "oth", "毛利率": "gm", "资本开支率": "capex", "有效税率": "tax"}


def by_id() -> dict[str, Corr]:
    return dict(_ID)


def source_text() -> str:
    s = SAMPLE
    return (f"相关系数用 {s['years']} 年 {s['companies']:,} 家 A 股公司的 {s['company_years']:,} 个公司年度估计"
            f"（{s['scope']}）。检验的是经营利润（营收 ×（毛利率 − 销售管理费用率）），不是每股价值："
            "按这套相关系数合成，实际结果落在区间外的约 18%–19%（目标 20%）；全部同向相加时只有约 9%–10%。"
            "这组数假定每个单项的区间都估得准。单项区间改用以前年份的分布时，低于悲观的有 14%（1 年）到 20%（3 年），"
            "目标是 10%，两侧合计 21%–23%：悲观一侧偏窄。检验不含亏损（毛利率低于费用率）的公司")


def relabel(path) -> None:
    """没有收窄的工作簿，三档是全部同向：表头和选择情景改叫压力情形，免得打开的人当成悲观、乐观。"""
    from openpyxl import load_workbook
    wb = load_workbook(path)
    best, worst = "压力情形：全部最好", "压力情形：全部最差"
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for c in row:
                v = c.value
                if not isinstance(v, str):
                    continue
                if v in ("Bull", "Bear"):
                    c.value = best if v == "Bull" else worst
                elif v.startswith("选择情景"):
                    c.value = f"选择情景  1={best} / 2=中性 / 3={worst}"
                    ws.cell(c.row + 1, 6, "本次没有算出悲观、乐观：1、3 是所有判断项同时最好或最差，比十次里一次罕见得多")
                elif v.startswith("=CHOOSE(") and '"Bull' in v:
                    c.value = v[:v.index('"')] + f'"{best}","中性","{worst}")'
    wb.save(path)


@dataclass(frozen=True)
class Item:
    key: str
    label: str
    group: str          # rev | gm | sell | admin | sga | rd | oth | capex | tax | roic
    kind: str           # factor | opex | steady


def pair_ids(a: Item, b: Item) -> tuple[str, ...]:
    """两项的相关系数由表里哪几个数相乘；空 = 按不相关处理（其他经营费用率、资本开支率、有效税率、终值 ROIC 溢价没有数据）。"""
    if a.group == b.group:
        return ("same_factor",) if a.kind == b.kind else ("early_steady",)
    g = {a.group, b.group}
    if g == {"rev", "gm"}:
        one = "rev_gm"
    elif "rev" in g and (o := (g - {"rev"}).pop()) in _OPEX:
        one = f"rev_{o}"
    elif g <= set(_OPEX):
        one = "opex_opex"
    elif "gm" in g and (g - {"gm"}).pop() in _OPEX:
        one = "gm_opex"
    else:
        return ()
    return (one,) if (a.kind == "steady") == (b.kind == "steady") else (one, "early_steady")


def rho(a: Item, b: Item, same: float | None = None) -> float:
    if a.key == b.key:
        return 1.0
    ids = pair_ids(a, b)
    out = 1.0 if ids else 0.0
    for i in ids:
        out *= same if (i == "same_factor" and same is not None) else _ID[i].value
    return out


def shrink(s, R) -> float | None:
    """√(sᵀRs) ÷ Σs。各项方向相反、互相抵消时（Σs ≤ 0，或比值超过 1）「一起往一个方向走」代表不了十次里最差的
    一次，返回 None —— 不能按 1 处理：那等于把全部同向的旧结果当成悲观、乐观。"""
    if not any(s):
        return 1.0
    tot = sum(s)
    q = sum(x * y * R[i][j] for i, x in enumerate(s) for j, y in enumerate(s))
    if tot <= 0 or (k := math.sqrt(max(0.0, q)) / tot) > 1 + 1e-9:
        return None
    return min(1.0, k)


def items_of(a) -> list[Item]:
    out: list[Item] = []
    m = a._m()
    if m is not None:
        rev = {f.short for f in m.factors_of("revenue")}
        fs = [Item(f"f:{f.short}", f.label, "rev" if f.short in rev else "gm", "factor") for f in m.factors]
        out += [x for x in fs if x.group == "rev"] + [x for x in fs if x.group == "gm"]
    else:
        out += [Item("f:growth", "营收增速", "rev", "factor"), Item("f:gm", "毛利率", "gm", "factor")]
    for r in a.opex_rows:
        n = r.driver.split(":", 1)[1]
        if not any(x.key == f"o:{n}" for x in out):
            out.append(Item(f"o:{n}", n, _ITEM_GROUP[n], "opex"))
    for r in a.steady_rows:
        n = r.driver.split(":", 1)[1]
        if n in SAME:
            continue
        out.append(Item(f"s:{n}", n, "roic" if n == "终值ROIC溢价" else _ITEM_GROUP[n.replace("稳态", "", 1)], "steady"))
    return out


def _row_key(a, r, short_of) -> str:
    if r.driver.startswith("opex:"):
        return "o:" + r.driver.split(":", 1)[1]
    if r.driver.startswith("steady:"):
        return "s:" + r.driver.split(":", 1)[1]
    return "f:" + (short_of[r.factor_key] if short_of else r.driver)


def _moved(a, t: dict[str, float], side: str):
    """每一项从中性向 `side` 走 t[项] 这么远，写进中性档；其余不动。"""
    m = a._m()
    short_of = {f.key: f.short for f in m.factors} if m is not None else {}

    def mv(r):
        if short_of and r.factor_key not in short_of and ":" not in r.driver:
            return r
        w = Decimal(repr(float(t.get(_row_key(a, r, short_of), 0.0))))
        return replace(r, base=r.base + w * (getattr(r, side) - r.base)) if w else r
    b = copy.copy(a)
    b.rows, b.opex_rows, b.steady_rows = ([mv(r) for r in rows] for rows in (a.rows, a.opex_rows, a.steady_rows))
    return b


def _priced(a, cal, inp, V, C, moved: bool) -> float:
    from ir_agent import assume
    ju = assume.apply_to(cal, a)["judg"]
    nj = int(inp["nj"])
    i = copy.deepcopy(inp)
    J, st = i["judged"], i.get("steady") or {}
    J["growth"], J["gm"] = [float(x) for x in ju["growth"]][:nj], [float(x) for x in ju["gm"]][:nj]
    for n, sc in (ju.get("opex_scen") or {}).items():
        J[_ITEM_GROUP[n]] = [float(x) for x in sc["base"]][:nj]
    for n, sc in (ju.get("steady") or {}).items():
        if n in SAME:
            continue
        if n == "终值ROIC溢价":
            i["dcf"][next(k for k in i["dcf"] if k.startswith("终值 ROIC 收敛溢价"))] = float(sc["base"])
        elif _ITEM_GROUP[n.replace("稳态", "", 1)] in st:
            st[_ITEM_GROUP[n.replace("稳态", "", 1)]] = float(sc["base"])
    cp = capex_params(cal, C)
    if moved and cp:                                  # A 股：资本开支由当年增速反推，增速变了它跟着变
        g, ny, tail = J["growth"], int(i["ny"]), i["dcf"]["永续增长率 g"]
        gs = g + [g[-1] + (tail - g[-1]) * (t - nj) / (ny - nj) for t in range(nj + 1, ny + 1)]
        cx = C._capex_from_growth({"x": gs}, cp["turn"], cp["maint"])["x"]
        J["capex"] = ([J["capex"][0]] if (cal.get("interim") or {}).get("fy_rev") else cx[:1]) + cx[1:]
    return float(V.recompute(i)[1]["ps"])


def capex_params(cal, C) -> dict | None:
    if not hasattr(C, "_capex_from_growth"):
        return None
    return {"turn": float(cal["judg"].get("fa_turn", 2.0)), "maint": float(cal["judg"].get("maint_rate", 0.05))}


def compute(a, cal, inp, V, C) -> dict:
    """`inp`：同一套判断项、中性档的工作簿输入。返回写进工作簿的一块（`judg["spread"]`）。"""
    it = items_of(a)
    base = float(V.recompute(inp)[1]["ps"])

    def at(t, side):
        return _priced(_moved(a, t, side), cal, inp, V, C, any(t.values()))
    mid = at({}, "bear")
    if abs(mid - base) > 1e-6 * max(1.0, abs(base)):
        raise ValueError(f"中性档复算 {mid:.6f} 与工作簿 {base:.6f} 对不上")
    s = {"bear": [mid - at({x.key: 1.0}, "bear") for x in it], "bull": [at({x.key: 1.0}, "bull") - mid for x in it]}

    against = [x.label for i, x in enumerate(it) if s["bear"][i] < -1e-6 * abs(mid) or s["bull"][i] < -1e-6 * abs(mid)]

    def pack(same=None):
        R = [[rho(x, y, same) for y in it] for x in it]
        k = {c: shrink(s[c], R) for c in ("bear", "bull")}
        if None in k.values():
            if same is None:
                raise ValueError(f"{'、'.join(against) or '有的判断项'}往乐观走时每股价值反而下降，各项互相抵消，合成没有意义；"
                                 "公司亏损或回报低于资本成本时会这样，否则请核对填写方向")
            k = {c: 1.0 if v is None else v for c, v in k.items()}        # 只是对照行，与工作簿公式同样封顶
        return {**{c: at({x.key: k[c] for x in it}, c) for c in k}, "k_bear": k["bear"], "k_bull": k["bull"]}
    now = pack()
    full = {x.key: 1.0 for x in it}
    return {"items": [{"key": x.key, "label": x.label, "group": x.group, "kind": x.kind,
                       "bear": s["bear"][i], "bull": s["bull"][i]} for i, x in enumerate(it)],
            "params": [{"id": c.id, "label": c.label, "value": c.value,
                        "source": c.source + ("（1、3、5 年：" + "、".join(f"{v:.2f}" for v in c.measured) + "）"
                                              if c.measured and c.id != "early_steady" else "")} for c in TABLE],
            "pairs": [[list(pair_ids(x, y)) for y in it] for x in it],
            "shrink": {"bear": now["k_bear"], "bull": now["k_bull"]},
            "values": {"base": mid, "bear": now["bear"], "bull": now["bull"],
                       "stress_bear": at(full, "bear"), "stress_bull": at(full, "bull")},
            "alt": {f"{w:g}": pack(w) for w in ALT_SAME},
            "reversed": against,
            "capex": capex_params(cal, C), "borrowed": a.market == "us", "source": source_text()}


def summary_lines(at: str, borrowed: bool) -> list[str]:
    """进研报提示词的三行：除占位符外不写阿拉伯数字（裸数字审计）。"""
    return [
        f"  DCF 三档：悲观 [[valuation.dcf_bear{at}]]　中性 [[valuation.dcf_base{at}]]　乐观 [[valuation.dcf_bull{at}]]"
        "（悲观、乐观约为十次里最差、最好的一次：各判断项的单项影响按相关系数合成，不是概率保证；相关系数的检验看的是 "
        "A 股公司的经营利润，不是每股价值" + ("；美股没有同类数据，相关系数借用 A 股" if borrowed else "") + "）",
        f"  压力情形（所有判断项同时最差或最好，比十次里一次罕见得多，不要写成悲观、乐观）："
        f"[[valuation.dcf_stress_bear{at}]] 至 [[valuation.dcf_stress_bull{at}]]",
        f"  同一组因子（如销量与价格）之间的相关系数是假设（零点三）。改成零：悲观 [[valuation.dcf_bear_corr0{at}]]、"
        f"乐观 [[valuation.dcf_bull_corr0{at}]]；改成零点六：悲观 [[valuation.dcf_bear_corr6{at}]]、"
        f"乐观 [[valuation.dcf_bull_corr6{at}]]",
    ]


def to_json(sp: dict | None, scenario_ps: dict, stress_ps: dict, unit: str, error: str = "") -> dict:
    """`scenario_spread.json`：给网站与阅读版。每股数取工作簿验算后的值。"""
    ps = {k: round(float(v), 4) for k, v in scenario_ps.items()}
    ps.update({f"stress_{k}": round(float(v), 4) for k, v in stress_ps.items()})
    out = {"schema": 1, "status": "failed" if error else "ok", "error": error, "unit": unit, "per_share": ps}
    if not sp:
        return out
    return {**out,
            "shrink": {k: round(v, 4) for k, v in sp["shrink"].items()},
            "same_group": {"value": _ID["same_factor"].value, "assumed": True},
            "sensitivity": [{"same_group": float(w), "bear": round(v["bear"], 4), "bull": round(v["bull"], 4)}
                            for w, v in sp["alt"].items()],
            "items": [{**x, "bear": round(x["bear"], 4), "bull": round(x["bull"], 4)} for x in sp["items"]],
            "reversed": sp["reversed"], "borrowed_from_cn": sp["borrowed"],
            "correlations": [{"id": c.id, "label": c.label, "value": c.value, "assumed": not c.measured,
                              "source": c.source} for c in TABLE],
            "source": sp["source"],
            "note": "悲观、乐观约为十次里最差、最好的一次，不是概率保证；检验看的是 A 股经营利润，不是每股价值"}
