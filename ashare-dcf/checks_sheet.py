# -*- coding: utf-8 -*-
"""假设页最上面的「结果」与「检查区」（设计：docs/design/2026-12-26-dcf-assumptions-v2.md 第三、四节）。

us-dcf 与 ashare-dcf 各放一份，内容相同。分三步：
  height()  建假设页时留出行数；
  fill()    5_DCF 建好、行号定了之后填公式；
  verify()  验算时按 `recompute` 的结果把每一项**另算一遍**，与工作簿比对，并交出「请核对」的清单。
检查只提醒，不改任何估值数字。标签都以「结果：」「检查：」「参考：」开头，免得与下方判断项撞名。
"""
from __future__ import annotations

import math

from openpyxl.styles import Alignment, Font, PatternFill

OK, BAD, NA = "✓", "请核对", "不适用"
TOTAL = "检查：需要核对的项数"
_HD, _FX, _GREY = Font(bold=True, size=10), Font(size=10), Font(size=9, color="808080")
_TTL, _NAVY = Font(bold=True, color="FFFFFF", size=11), PatternFill("solid", fgColor="1F3864")
_BLU = PatternFill("solid", fgColor="D9E1F2")

# 五年营收年复合增速的历史分布：(基期营收下限, 90% 分位, 95% 分位)，按营收从小到大。
# 美股：SEC 各公司年报（XBRL frames），基期 2010–2020 年，约 2 万个五年区间，单位百万美元。
# A 股：东方财富业绩报表，基期 2007–2020 年，约 3.7 万个五年区间，单位亿元。
# 两边都只含五年后仍在公布年报的公司，因此略偏高；名义增速，含并购。整理于 2026-12-27。
GROWTH = {
    "us": ((0, .234, .310), (1e3, .165, .222), (5e3, .135, .190), (2e4, .115, .154), (5e4, .127, .155)),
    "cn": ((0, .299, .395), (20, .252, .323), (100, .223, .272), (500, .187, .228)),
}
LIMIT = {"tv_mult": 25.0, "rr_gap": 0.20, "rr_low": -0.35, "tw": 0.75, "turn": 2.0}

_CHECKS = (
    ("cagr", "前五年营收年复合增速", "0.0%", "上限 = 历史上同规模公司的 95% 分位（基期营收越大越低）。超过它的公司二十家里不到一家"),
    ("turn", "新增 1 元投入带来的营收 ÷ 公司现在的水平", "0.00",
     "投入 = 固定资产。远高于 1，说明增长几乎不用花钱，资本开支可能填低了；显示 99 表示五年里固定资产没有增加"),
    ("invest", "预测期资本开支 ÷ 折旧摊销", "0.00", "营收在增长时应大于 1，否则固定资产越用越少"),
    ("rr_gap", "末年净投入占利润的比例 − 终值的再投资率", "0.0%", "正得多：永续期突然少投入，价值可能偏高；负得多：预测期投入太少，或永续期算得太保守"),
    ("g_rf", "永续增长率 − 无风险利率", "0.00%", "长期增长不应快于无风险利率"),
    ("tv_mult", "终值 ÷ 下一年税后经营利润", "0.0", "相当于十几年后把公司按多少倍利润卖掉"),
    ("tw", "终值占企业价值的比重", "0.0%", "越高，估值越依赖最远期的假设"),
    ("pub", "首年营收里已公布的占比", "0.0%", "达到或超过 100% 说明季度数与全年数口径不一致"),
    ("clamp", "被上下限截断的自动参数（个）", "0", "清单见下方「数据来源」或运行说明"),
    ("const", "用了写死的备用数的折现率参数（个）", "0", "没取到市场数据时才会用；不为 0 时不能签核"),
)


def extras(cal: dict) -> dict:
    """上游（ir_agent/value_checks.py）算好的只展示项；直接用命令行生成时没有。"""
    return (cal.get("judg") or {}).get("checks") or {}


def _results(cal):
    x, sp = extras(cal), ((cal.get("judg") or {}).get("spread") or {}).get("values")
    out = ["每股价值（当前情景）", "现价", "上行 / 下行空间", "折现率上下各 1 个百分点"]
    if sp:
        out.append("悲观 / 乐观（约十次里一次）")
    out += [lbl for key, lbl in (("need_g", "现价要求：营收每年再快多少"), ("need_m", "现价要求：毛利率每年再高多少")) if key in x]
    return out


def _refs_only(cal):
    x = extras(cal)
    out = [("decline", "营收从第二年起每年下降 5%，每股价值")] if "decline" in x else []
    if x.get("commit"):
        out.append(("commit", "已签的采购承诺，每股"))
    return out + [(i, f"未成形业务「{it['name']}」，每股") for i, it in enumerate(x.get("ideas") or [])]


def height(cal: dict) -> int:
    ref = _refs_only(cal)
    return 2 + len(_results(cal)) + 1 + 2 + len(_CHECKS) + 1 + 1 + ((2 + len(ref) + 1) if ref else 0)


def _growth_limit(cell: str, us: bool, col: int) -> str:
    """基期营收 → 分位数的嵌套 IF（营收改了跟着变）。"""
    t = GROWTH["us" if us else "cn"]
    f = str(t[0][col])
    for row in t[1:]:
        f = f"IF({cell}>={row[0]:g},{row[col]},{f})"
    return f


def fill(ws, r: int, cal: dict, x: dict, us: bool, money: str):
    """`x`：各数在工作簿里的引用（不带等号）。键见两份 *_build 的调用处。"""
    ex = extras(cal)

    def title(t):
        nonlocal r
        for c in range(1, 7):
            ws.cell(r, c).fill = _NAVY
        ws.cell(r, 1, t).font = _TTL; r += 1

    def head(*ts):
        nonlocal r
        for i, t in enumerate(ts):
            if t:
                c = ws.cell(r, 1 + i, t); c.font = _HD; c.fill = _BLU; c.alignment = Alignment(horizontal="center")
        r += 1

    def line(lbl, vals, fmt, note="", bold=False):
        nonlocal r
        ws.cell(r, 1, lbl).font = _HD if bold else _FX
        for i, v in enumerate(vals):
            if v is not None:
                c = ws.cell(r, 2 + i, v); c.font = _HD if bold else _FX
                c.number_format = fmt[i] if isinstance(fmt, tuple) else fmt
        ws.cell(r, 6, note).font = _GREY; r += 1

    title("结果")
    head("项目", "当前情景", "低", "高")
    line("结果：每股价值（当前情景）", [f"={x['ps']}"], money, "取自 5_DCF", True)
    line("结果：现价", [f"={x['price']}"], money)
    line("结果：上行 / 下行空间", [f"={x['up']}"], "0.0%")
    line("结果：折现率上下各 1 个百分点", [f"={x['ps']}", f"={x['lo']}", f"={x['hi']}"], money, "低 = 折现率高 1 个百分点")
    sp = ((cal.get("judg") or {}).get("spread") or {}).get("values")
    if sp:
        line("结果：悲观 / 乐观（约十次里一次）", [sp["base"], sp["bear"], sp["bull"]], money,
             "生成时算好的数，改了假设不会跟着变；要看实时值请切换上方情景")
    for key, lbl in (("need_g", "营收每年再快多少"), ("need_m", "毛利率每年再高多少")):
        if key in ex:
            v = ex[key]
            line(f"结果：现价要求：{lbl}", [v if v is not None else "找不到"], "+0.0%;-0.0%",
                 ("中性档其他假设不变，只动这一项、每年加同样多，每股价值正好等于现价。生成时算好的数" if v is not None
                  else "在合理范围内怎么调这一项，都得不到现价"))
    r += 1

    title("检查区：有「请核对」的先核对，再用估值")
    head("检查", "数值", "状态", "界线")
    rev0, first = x["rev0"], r
    cap0, d_cap, d_rev = x["cap0"], f"({x['cap_n']}-{x['cap0']})", f"({x['rev_n']}-{x['rev0']})"
    val = {
        "cagr": f"=IF({rev0}>0,({x['rev5']}/{rev0})^(1/5)-1,\"{NA}\")",
        "turn": f"=IF(OR({cap0}<=0,{d_rev}<=0),\"{NA}\",IF({d_cap}<=0,99,{d_rev}/{d_cap}/({rev0}/{cap0})))",
        "invest": f"=IF(OR({d_rev}<=0,{x['da_sum']}<=0),\"{NA}\",{x['cx_sum']}/{x['da_sum']})",
        "rr_gap": f"=IF({x['nopat_n']}<=0,\"{NA}\",{x['netinv_n']}/{x['nopat_n']}-{x['rr']})",
        "g_rf": f"={x['g']}-{x['rf']}",
        "tv_mult": f"=IF({x['nopat_t']}<=0,\"{NA}\",{x['tv']}/({x['nopat_t']}*(1+{x['g']})))",
        "tw": f"={x['tw']}",
        "pub": f"={x['pub']}" if x.get("pub") else NA,
        "clamp": len(cal.get("clamps") or []),
        "const": sum(1 for i in (cal.get("meta") or {}).get("rate_inputs") or [] if i.get("status") == "constant"),
    }
    lim = {"cagr": "=" + _growth_limit(rev0, us, 2), "turn": LIMIT["turn"], "invest": 1, "rr_gap": f"=IF(N({{b}})<0,{LIMIT['rr_low']},{LIMIT['rr_gap']})", "g_rf": 0,
           "tv_mult": LIMIT["tv_mult"], "tw": LIMIT["tw"], "pub": 1, "clamp": 0, "const": 0}
    # 状态公式：{b} 数值格、{d} 界线格。金额相除会留下 1e-17 量级的尾差，界线处留一点余量
    bad = {"invest": "{b}<{d}-0.000001", "rr_gap": "IF({b}<0,{b}<{d}-0.000001,{b}>{d}+0.000001)", "pub": "{b}>={d}-0.000001"}
    for key, lbl, fmt, note in _CHECKS:
        b, d = f"B{r}", f"D{r}"
        cond = bad.get(key, "{b}>{d}+0.000001").format(b=b, d=d)
        if key == "cagr":
            note += f"；90% 分位是 {_pct_text(cal, us)}"
        line(f"检查：{lbl}", [val[key], f'=IF(ISNUMBER({b}),IF({cond},"{BAD}","{OK}"),"{NA}")', lim[key].replace("{b}", b) if isinstance(lim[key], str) else lim[key]], (fmt, "@", fmt), note)
        ws.cell(r - 1, 3).alignment = ws.cell(r - 1, 2).alignment = Alignment(horizontal="right")
    line(TOTAL, [f'=COUNTIF(C{first}:C{r - 1},"{BAD}")'], "0", "提醒不改变估值数字", True)
    _paint(ws, first, r - 2)
    r += 1

    ref = _refs_only(cal)
    if ref:
        title("参考：不进估值")
        head("项目", "每股")
        for key, lbl in ref:
            if key == "decline":
                line(f"参考：{lbl}", [ex["decline"]], money, "中性档其他假设不变，过渡期再走回永续增长率。生成时算好的数")
            elif key == "commit":
                c = ex["commit"]
                line(f"参考：{lbl}", [-c["ps"]], money, f"{c['note']}。这类承诺不在资产负债表上；没有折现、没有扣税，只看量级")
            else:
                it = ex["ideas"][key]
                line(f"参考：{lbl}", [it["ps"]], money, it["text"])
        r += 1


def _pct_text(cal, us):
    end = cal["periods"]["annual"][-1]
    return f"{_limit(float(cal['rev'][end]), us, 1):.1%}"


def _limit(rev0: float, us: bool, col: int) -> float:
    return [t for t in GROWTH["us" if us else "cn"] if rev0 >= t[0]][-1][col] if rev0 >= 0 else GROWTH["us" if us else "cn"][0][col]


def _paint(ws, a, b):
    from openpyxl.formatting.rule import CellIsRule
    ws.conditional_formatting.add(f"C{a}:C{b}", CellIsRule(operator="equal", formula=[f'"{BAD}"'],
                                  font=Font(bold=True, color="C00000"), fill=PatternFill("solid", bgColor="FCE4D6")))


def expected(rows: list, dv: dict, inp: dict, us: bool) -> dict:
    """各项按独立复算另算一遍。`None` = 不适用。"""
    o, D = inp["o"], inp["dcf"]
    if us:
        rev0 = o["基期营业收入"]
        nwc0 = o["应收账款"] + o["存货"] + o["其他流动资产"] - o["应付账款"] - o["其他流动负债"]
    else:
        rev0 = o["基期营业总收入"]
        nwc0 = o["应收票据及应收账款"] + o["存货"] + o["其他流动资产"] - o["应付票据及应付账款"] - o["其他流动负债"]
    cap0, z = o["固定资产净额"], rows[-1]
    cap_n, g, tt = z["ppe"], D["永续增长率 g"], D["终值所得税率 t_term"]
    capex, da = [abs(q["capex"]) for q in rows], [q["dep"] + q["amt"] for q in rows]
    ebit_t = z["ebit"] + (0.0 if us else z["ncx"])
    prev = rows[-2]["nwc"] if len(rows) > 1 else nwc0
    d_rev, d_cap, nopat_t = z["rev"] - rev0, cap_n - cap0, ebit_t * (1 - tt)
    # 自由现金流 = 当年税后经营利润 − 净投入（A 股另加回非现金损益）
    netinv = capex[-1] - da[-1] + z["nwc"] - prev
    nopat_n = z["fcff"] + netinv - (0.0 if us else z["ncx"])
    it = inp.get("it") or {}
    pub = it.get("rev") if it.get("sw") == 1 and it.get("fy_rev") else None
    # 美股终值降级时不含增长，再投资率按 0 计
    rr = 0.0 if dv.get("degrade") == 1 else dv["rr"]
    out = {
        "cagr": (rows[4]["rev"] / rev0) ** .2 - 1 if rev0 > 0 and len(rows) > 4 else None,
        "turn": None if cap0 <= 0 or d_rev <= 0 else 99.0 if d_cap <= 0 else d_rev / d_cap / (rev0 / cap0),
        "invest": sum(capex) / sum(da) if d_rev > 0 and sum(da) > 0 else None,
        "rr_gap": netinv / nopat_n - rr if nopat_n > 0 else None,
        "g_rf": g - next(v for k, v in D.items() if k.startswith("无风险利率")),
        "tv_mult": dv["tv"] / (nopat_t * (1 + g)) if nopat_t > 0 else None,
        "tw": dv["pvtv"] / (dv["pv"] + dv["pvtv"]),
        "pub": pub / it["fy_rev"] if pub else None,
    }
    lim = {**LIMIT, "cagr": _limit(rev0, us, 2)}
    tol = 1e-6
    bad = {"cagr": lambda v: v > lim["cagr"] + tol, "turn": lambda v: v > lim["turn"] + tol, "invest": lambda v: v < 1 - tol,
           "rr_gap": lambda v: not LIMIT["rr_low"] - tol <= v <= LIMIT["rr_gap"] + tol, "g_rf": lambda v: v > tol, "tv_mult": lambda v: v > lim["tv_mult"] + tol,
           "tw": lambda v: v > lim["tw"] + tol, "pub": lambda v: v >= 1 - tol}
    if (out["rr_gap"] or 0) < 0:
        lim["rr_gap"] = LIMIT["rr_low"]
    lim.update(invest=1.0, g_rf=0.0, pub=1.0)
    return {k: dict(value=v, limit=lim[k], bad=v is not None and bad[k](v)) for k, v in out.items()}


def plain(v):
    """公式引擎的单格结果 → Python 的数或文字；空格与报错给 None。"""
    try:
        f = float(v)
        return None if math.isnan(f) else f
    except (TypeError, ValueError):
        return str(v) if isinstance(v, str) else None


def find(ws) -> dict:
    """检查项键 → 行号。旧工作簿没有检查区，返回空。"""
    at = {ws.cell(q, 1).value: q for q in range(1, min(ws.max_row, 60) + 1)}
    out = {k: at[f"检查：{lbl}"] for k, lbl, _, _ in _CHECKS if f"检查：{lbl}" in at}
    for key, lbl in (("ps", "结果：每股价值（当前情景）"), ("total", TOTAL)):
        if lbl in at:
            out[key] = at[lbl]
    return out


def verify(ws, get, rows, dv, inp, us: bool) -> tuple[list, list[dict]]:
    """`get(格)` 返回引擎算出的原值。返回 (不一致的项, 检查结果清单)。"""
    at = find(ws)
    if not at:
        return [], []
    fails, items, n_bad = [], [], 0
    exp = expected(rows, dv, inp, us)
    x = get(f"B{at['ps']}")
    if not isinstance(x, (int, float)) or abs(x - dv["ps"]) > 1e-6 * max(1.0, abs(dv["ps"])):
        fails.append(("结果：每股价值", f"B{at['ps']}", x, dv["ps"]))
    for key, lbl, fmt, note in _CHECKS:
        q = at[key]
        got, state = get(f"B{q}"), get(f"C{q}")
        if key in exp:
            e = exp[key]
        else:                                   # 个数由建表写死，只核对状态
            e = dict(value=float(got), limit=0.0, bad=float(got) > 0)
        want = NA if e["value"] is None else BAD if e["bad"] else OK
        n_bad += want == BAD
        num = isinstance(got, (int, float)) and not isinstance(got, bool) and not math.isnan(got)
        if e["value"] is None:
            same = not num
        else:
            same = num and abs(got - e["value"]) <= 1e-6 * max(1.0, abs(e["value"]))
        if not same:
            fails.append((f"检查：{lbl}", f"B{q}", got, e["value"]))
        if state != want:
            fails.append((f"检查：{lbl}（状态）", f"C{q}", state, want))
        items.append(dict(key=key, label=lbl, value=e["value"], limit=e["limit"], state=want, fmt=fmt, note=note))
    total = get(f"B{at['total']}")
    if total != n_bad:
        fails.append((TOTAL, f"B{at['total']}", total, n_bad))
    return fails, items


def show(v, fmt: str) -> str:
    """数值按工作表的格式写成文字。"""
    if v is None:
        return NA
    d = len(fmt.rstrip("%").partition(".")[2])
    return f"{v:.{d}%}" if fmt.endswith("%") else f"{v:.{d}f}"
