"""十年数据：最近十个年度的核心指标，排成一张年份表给研报的写作方和裁判引用、画图。

- 原始数（营收、利润、现金流）就用账本里那几年的数，占位符照旧 `[[revenue@2019FY]]`。
- 算出来的比率放进引用区（`cite.hist.*`），**不写回账本**：写回去会改变历史分位，也会被估值代码读到。
- 公式与报告期那一年用的相同（`operators/ratios`、`operators/dupont`），投入资本回报率沿用
  `moat_evidence` 的剔除规则。算不出的年份留空并写明原因，不补、不估。
- 只有写研报那一步的清单带这张表（`FactCatalog.from_ledger(history=True)`）。简报、预研、辩论立场会影响估值假设，看不到它。

A 股多年分业务的数由 `seg_facts.history` 放进引用区（`cite.seg_*`），在这里一起排进表。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from ir_agent import citable
from ir_agent.citable import Cite, Kind
from ir_agent.ledger import Fact, FactLedger, LookAheadError

YEARS = 10
MIN_YEARS = 3                      # 不足三年的指标不成趋势，不进表
PREFIX = "cite.hist."
SEG_REV, SEG_GM = "cite.seg_rev.", "cite.seg_gm."
IN_TABLE = (PREFIX, SEG_REV, SEG_GM)
RESTATED = Decimal("0.005")        # 同一年先后披露的数差过千分之五，算重述
GOODWILL = Decimal("0.05")         # 商誉一年增加超过上年总资产的 5%，多半有较大并购
SWING = (Decimal("-0.3"), Decimal("0.5"))
_YI = Decimal(10) ** 8

# (键, 中文名, 算式)；键不带 cite. 的是账本原始数
METRICS = (
    ("revenue", "营业收入", ""),
    (PREFIX + "revenue_yoy", "营业收入同比", "本年营业收入 ÷ 上年 − 1"),
    (PREFIX + "gross_margin", "毛利率", "（营业收入 − 营业成本）÷ 营业收入"),
    (PREFIX + "operating_margin", "营业利润率", "营业利润 ÷ 营业总收入"),
    ("net_profit_attr_parent", "归母净利润", ""),
    (PREFIX + "net_margin", "归母净利率", "归母净利润 ÷ 营业收入"),
    (PREFIX + "asset_turnover", "总资产周转率", "营业收入 ÷ 年末总资产"),
    (PREFIX + "equity_multiplier", "权益乘数", "年末总资产 ÷ 年末归母权益"),
    (PREFIX + "roe", "净资产收益率", "归母净利润 ÷ 年末归母权益"),
    (PREFIX + "roic", "投入资本回报率", "税后息前利润 ÷（权益 + 有息负债 − 现金）"),
    (PREFIX + "debt_to_assets", "资产负债率", "（总资产 − 所有者权益合计）÷ 总资产"),
    ("cf_operating", "经营现金流净额", ""),
    ("capex", "资本开支", ""),
    (PREFIX + "fcf", "自由现金流", "经营现金流净额 − 资本开支"),
    (PREFIX + "cfo_to_np", "经营现金流 ÷ 净利润", "经营现金流净额 ÷ 净利润"),
)
_YEAR_END = ("asset_turnover", "equity_multiplier", "roe", "roic", "debt_to_assets")
_TELL = {PREFIX + k for k in (*_YEAR_END, "operating_margin", "fcf")}
_LABEL = {k: n for k, n, _ in METRICS}
_FORMULA = {k: f for k, _, f in METRICS}


@dataclass
class Row:
    key: str
    label: str
    cells: dict[str, Fact]                                       # 期间 → 事实；没有的年份不在里面
    gaps: dict[str, str] = field(default_factory=dict)           # 期间 → 为什么空着


@dataclass
class Table:
    periods: list[str]
    rows: list[Row]
    marks: dict[str, list[str]]                                  # 期间 → 读数前要知道的：重述、并购等


def periods(period: str, n: int = YEARS) -> list[str]:
    """报告期所在年度往前数 n 个完整年度，早到晚。中报、季报从上一个年度数起。"""
    last = int(period[:4]) - (0 if period.endswith("FY") else 1)
    return [f"{y}FY" for y in range(last - n + 1, last + 1)]


def _get(led, key: str, per: str, as_of: date) -> Fact | None:
    try:
        return led.get(key, per, as_of=as_of)
    except (KeyError, LookAheadError):
        return None


_CN = {"cost_of_revenue": "营业成本", "operating_profit": "营业利润", "total_assets": "总资产", "equity_attr_parent": "归母权益",
       "total_equity": "所有者权益合计", "revenue": "营业收入", "revenue_total": "营业总收入", "net_profit": "净利润",
       "net_profit_attr_parent": "归母净利润", "cf_operating": "经营现金流净额", "capex": "资本开支"}


def _ratio(f, num, den, *, positive: bool = False):
    """(值, 输入) 或 (None, 原因)。num 是 (键, …) 与算法，den 是键。"""
    keys, fn = num
    got = [f(k) for k in (*keys, den)]
    if lack := [k for k, x in zip((*keys, den), got) if x is None]:
        return None, "缺" + "、".join(dict.fromkeys(_CN[k] for k in lack))
    d = got[-1].value
    if d == 0 or (positive and d < 0):
        return None, f"{_CN[den]}为{'零' if d == 0 else '负'}"
    return fn(*(x.value for x in got[:-1]), d), list({(x.key, x.period): x for x in got}.values())


def _restated(led, key: str, per: str, as_of: date) -> list[Fact]:
    """先后披露的数不一样时返回 [最早的, 最新的]，否则空。"""
    fs = [f for f in led._facts.get((key, per)) or [] if f.as_of <= as_of]                  # noqa: SLF001
    return [fs[0], fs[-1]] if len(fs) > 1 and fs[0].value and abs(fs[-1].value / fs[0].value - 1) > RESTATED else []


def _same_basis(led, per: str, prev: str, as_of: date) -> Fact:
    """算同比用的本年营收。本年重述过、上年没有重述时用重述前的数，否则两年口径不同（可口可乐 2017 年）。"""
    both = _restated(led, "revenue", per, as_of)
    return both[0] if both and not _restated(led, "revenue", prev, as_of) else led.get("revenue", per, as_of=as_of)


def _year(led, per: str, as_of: date) -> dict:
    """一年里算得出的比率：{键: (值, 输入) 或 (None, 原因)}。投入资本回报率另算。"""
    f = lambda k: _get(led, k, per, as_of)
    first = lambda n, d: n / d
    prev = f"{int(per[:4]) - 1}FY"
    rev, old = f("revenue"), _get(led, "revenue", prev, as_of)
    if rev is None or old is None:
        yoy = (None, "缺上年营业收入" if rev else "缺营业收入")
    elif old.value <= 0:
        yoy = (None, "上年营业收入不为正")
    else:
        yoy = (_same_basis(led, per, prev, as_of).value / old.value - 1, [rev, old])
    cfo, capex = f("cf_operating"), f("capex")
    fcf = ((cfo.value - abs(capex.value), [cfo, capex]) if cfo and capex else
           (None, "缺" + "、".join(n for x, n in ((cfo, "经营现金流净额"), (capex, "资本开支")) if x is None)))
    total = "revenue_total" if f("revenue_total") else "revenue"
    eq = "equity_attr_parent" if f("equity_attr_parent") else "total_equity"
    return {
        "revenue_yoy": yoy,
        "gross_margin": _ratio(f, (("cost_of_revenue",), lambda c, r: (r - c) / r), "revenue"),
        "operating_margin": _ratio(f, (("operating_profit",), first), total),
        "net_margin": _ratio(f, (("net_profit_attr_parent",), first), "revenue"),
        "asset_turnover": _ratio(f, (("revenue",), first), "total_assets"),
        "equity_multiplier": _ratio(f, (("total_assets",), first), eq, positive=True),
        "roe": _ratio(f, (("net_profit_attr_parent",), first), eq, positive=True),
        "debt_to_assets": _ratio(f, (("total_equity",), lambda e, a: (a - e) / a), "total_assets"),
        "fcf": fcf,
        "cfo_to_np": _ratio(f, (("cf_operating",), first), "net_profit", positive=True),
    }


def _roic(led, as_of: date) -> dict:
    from ir_agent import moat_evidence as ME
    from ir_agent.operators import ratios as R

    out = {}
    for r in ME.build(led, as_of, years=YEARS + 5)["rows"]:
        per = r["period"]
        if r["why"] or r["roic"] is None:
            out[per] = (None, r["why"] or "算不出")
            continue
        used = [x for k in (*ME._KEYS, "interest_expense_fe", *R._DEBT_PARTS) if (x := _get(led, k, per, as_of)) is not None]
        out[per] = (Decimal(str(round(r["roic"], 10))), used)
    return out


def _marks(led, pers: list[str], as_of: date) -> dict[str, list[str]]:
    """每年要提醒的事：先后披露的数不一样、商誉大增、营收大起大落。只提醒，不改数。"""
    out: dict[str, list[str]] = {}
    for per in pers:
        got = []
        for key in ("revenue", "net_profit_attr_parent"):
            if (fs := _restated(led, key, per, as_of)):
                got.append(f"{_LABEL[key]}后来重述过（{_amount(fs[0])}改为{_amount(fs[-1])}），用的是重述后的数")
        prev = f"{int(per[:4]) - 1}FY"
        if got and _get(led, "revenue", prev, as_of) and _same_basis(led, per, prev, as_of) != _get(led, "revenue", per, as_of):
            got.append("上一年没有重述，营业收入同比按重述前的数算")
        g0, g1, a0 = (_get(led, k, p, as_of) for k, p in (("goodwill", prev), ("goodwill", per), ("total_assets", prev)))
        if g0 and g1 and a0 and a0.value > 0 and (g1.value - g0.value) / a0.value > GOODWILL:
            got.append(f"商誉一年增加 {_amount(g1, g1.value - g0.value)}，多半有较大并购")
        r0, r1 = _get(led, "revenue", prev, as_of), _get(led, "revenue", per, as_of)
        if r0 and r1 and r0.value > 0 and not SWING[0] <= r1.value / r0.value - 1 <= SWING[1]:
            got.append("营业收入变动很大，写原因前先核对是不是并购、剥离或换了口径")
        if got:
            out[per] = got
    return out


def _amount(f: Fact, v: Decimal | None = None) -> str:
    return f"{(f.value if v is None else v) / _YI:.2f} 亿{f.unit}"


def _own(led, period: str, as_of: date) -> tuple[list[Row], dict[str, list[str]]]:
    pers = periods(period)
    marks, years, roic = _marks(led, pers, as_of), {p: _year(led, p, as_of) for p in pers}, _roic(led, as_of)
    rows = []
    for key, label, formula in METRICS:
        row = Row(key, label, {})
        for per in pers:
            if not key.startswith(PREFIX):
                if (f := _get(led, key, per, as_of)) is not None:
                    row.cells[per] = f
                else:
                    row.gaps[per] = "没有取到"
                continue
            name = key[len(PREFIX):]
            v, used = roic.get(per, (None, "科目不全")) if name == "roic" else years[per][name]
            if v is None:
                row.gaps[per] = used
                continue
            money = name == "fcf"
            row.cells[per] = Cite(
                key=key, period=per, value=v, unit=used[0].unit if money else "x" if name in ("asset_turnover", "equity_multiplier", "cfo_to_np") else "ratio",
                label=label, kind=Kind.COMPUTED, entity="本公司", basis="按年末数计算" if name in _YEAR_END else "年度",
                source="代码按账本计算", source_id=f"calc_hist_{name}_{per}", disclosed=max(x.as_of for x in used),
                currency=used[0].currency if money else None, formula=formula,
                derived_from=tuple(f"{x.key}@{x.period}" for x in used), changes=tuple(marks.get(per, ())))
        rows.append(row)
    return rows, marks


def attach(led: FactLedger, period: str, as_of: date) -> None:
    """把十年比率放进引用区。账本变了就整批重算，不留旧数。"""
    rows, _ = _own(led, period, as_of)
    citable.cites(led).rebuild(PREFIX, [c for r in rows if len(r.cells) >= MIN_YEARS for c in r.cells.values() if isinstance(c, Cite)])


def table(led: FactLedger, period: str, as_of: date) -> Table:
    """排好的年份表。整年都没有数的开头几年不列。"""
    attach(led, period, as_of)
    rows, marks = _own(led, period, as_of)
    for r in rows:
        r.cells = {p: x.fact if isinstance(x, Cite) else x for p, x in r.cells.items()}
    rows = [r for r in rows if len(r.cells) >= MIN_YEARS]
    rows += _segments(led, period, as_of)
    pers = periods(period)
    while pers and not any(pers[0] in r.cells for r in rows):
        pers.pop(0)
    return Table(pers, rows, {p: marks[p] for p in pers if p in marks})


def _segments(led, period: str, as_of: date) -> list[Row]:
    pers, got = periods(period), {}
    for c in citable.cites(led).visible(as_of):
        if c.key.startswith((SEG_REV, SEG_GM)) and c.period in pers:
            got.setdefault(c.key, Row(c.key, c.label, {})).cells[c.period] = c.fact
    for r in got.values():
        r.gaps = {p: "当年年报没有同名业务或没有这一项" for p in pers if p not in r.cells}
    last = lambda name: max((f.value for r in got.values() if r.key == SEG_REV + name for p, f in r.cells.items() if p == pers[-1]), default=Decimal(0))
    name = lambda r: r.key.split(".", 2)[2]
    return sorted(got.values(), key=lambda r: (name(r).split(".")[0] == "geo", -last(name(r)), name(r), r.key.startswith(SEG_GM)))


def only(t: Table, entries) -> Table:
    """只留这些清单条目用得到的行和年份：按章挑事实、只给引用过的事实时，表跟着变小。"""
    have, rows = {(e.key, e.period) for e in entries}, []
    keys = {e.key for e in entries if e.in_table}
    for r in t.rows:
        if r.key in keys:
            rows.append(Row(r.key, r.label, {p: f for p, f in r.cells.items() if (r.key, p) in have}, r.gaps))
    pers = [p for p in t.periods if any(p in r.cells for r in rows)]
    return Table(pers, rows, {p: m for p, m in t.marks.items() if p in pers})


def _cell(f: Fact | None) -> str:
    if f is None:
        return "—"
    if f.unit == "ratio":
        return f"{f.value * 100:.2f}%"
    return f"{f.value / _YI:.2f}" if f.unit in ("元", "美元") else f"{f.value:.2f}"


def _years(ps: list[str]) -> str:
    """连着的年份并成一段：2016–2018、2021。"""
    out: list[list[int]] = []
    for y in sorted(int(p[:4]) for p in ps):
        if out and y == out[-1][1] + 1:
            out[-1][1] = y
        else:
            out.append([y, y])
    return "、".join(str(a) if a == b else f"{a}–{b}" for a, b in out)


def render(t: Table) -> str:
    """提示词里的年份表：一项一行，只在行末给一个占位符，不逐年重复。"""
    if not t.rows:
        return ""
    unit = next((f.unit for r in t.rows for f in r.cells.values() if f.unit in ("元", "美元")), "元")
    out = [f"**{t.periods[0][:4]}–{t.periods[-1][:4]} 年数据**（只供引用和画图；金额单位亿{unit}。行末是引用写法的例子，引别的年份只改年份，"
           "例如把 2019FY 改成 2020FY；「—」的年份没有数，不能引用）",
           "｜".join(["指标", *(p[:4] for p in t.periods), "写作"])]
    for r in t.rows:
        out.append("｜".join([r.label, *(_cell(r.cells.get(p)) for p in t.periods), f"[[{r.key}@{min(r.cells)}]]"]))
    if (tell := [r for r in t.rows if r.key in _TELL]):              # 只写会有歧义的，同比、毛利率不用解释
        out.append("算式：" + "；".join(f"{r.label} = {_FORMULA[r.key]}" for r in tell))
    why: dict[tuple[str, str], list[str]] = {}
    for r in t.rows:
        by: dict[str, list[str]] = {}
        for p in t.periods:
            if p in r.gaps:
                by.setdefault(r.gaps[p], []).append(p)
        for reason, ps in by.items():
            why.setdefault((reason, _years(ps)), []).append(r.label)
    if why:
        out.append("空着的原因：" + "；".join(f"{'、'.join(ls)} {ys}：{reason}" for (reason, ys), ls in why.items()))
    if t.marks:
        same: dict[str, list[str]] = {}
        for p, texts in t.marks.items():
            for x in texts:
                same.setdefault(x, []).append(p)
        out.append("读数时注意：" + "。".join(f"{_years(ps)} 年{x}" for x, ps in same.items()) + "。")
    return "\n".join(out)
