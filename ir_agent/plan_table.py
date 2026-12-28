"""研报里的「各项假设的取值」表：每个因子、费用率、稳态值在悲观、中性、乐观三种情形下的数。

数字由代码从判断项取，模型不写。悲观、乐观按估值工作簿的收窄比例（`spread`，存在 `scenario_spread.json`）往中性收，
就是合成每股价值时真正用的数；判断项里原来填的是单项极端值，和每股价值对不上，不列。放进引用区（`cite.asm.`），正文别处也能照样引用；估值代码看不见它们。
2026-12-28 可口可乐对比试跑：预测一章只写方向，还写「具体取值不在这里复述」，两次打分都为此扣分。"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from pathlib import Path

from ir_agent import assume, citable, spread
from ir_agent.assume import Case
from ir_agent.citation import audit_bare_numbers, format_value

PREFIX = "cite.asm."
MARK = "{{表:取值}}"
TITLE = "**各项假设的取值**"
CASES = {Case.BEAR: ("bear", "悲观"), Case.BASE: ("base", "中性"), Case.BULL: ("bull", "乐观")}
STEADY = "steady"
SPREAD_JSON = "scenario_spread.json"
# 放在前序材料最前面：材料里的悲观、乐观是收窄前的，写作、辩论、终审都会读到
RAW_NOTE = ("**材料里悲观、乐观取值的口径**：判断项清单、立场和审核记录里的悲观、乐观取值，以及由它们合成的营收增速、毛利率，都是单项极端值"
            "（一项单独看约十次里最差、最好的一次）。悲观、乐观的每股价值没有用这些数，用的是往中性收窄之后的数，见「估值假设的取值」。"
            "说某种情形取多少、是否低于历史最低，只能用「估值假设的取值」里的数；那里没有悲观、乐观时，就不写这两种情形的具体取值。\n\n")
_RESULT = {"g": "营收增速", "m": "毛利率"}
_ANCHOR = re.compile(r"锚定值[^。；\n]{0,60}?营收增速 (-?[\d.]+)%、毛利率 (-?[\d.]+)%")


@dataclass
class Row:
    name: str                                   # 键里的名字
    label: str                                  # 表里的名字
    cells: dict[str, dict[str, citable.Cite]]   # {期间: {bear/base/bull: 数}}
    result: bool = False                        # 由因子合成的，不是判断


@dataclass
class Plan:
    rows: list[Row] = field(default_factory=list)
    periods: list[str] = field(default_factory=list)
    legend: list[str] = field(default_factory=list)      # 表里用短名的，全称写在表下
    anchored: bool = False                               # 首年按已公布季度推算
    narrowed: bool = False                               # 有收窄后的悲观、乐观；没有时只列中性

    @property
    def cites(self) -> list[citable.Cite]:
        return [c for r in self.rows for x in r.cells.values() for c in x.values()]


def anchor_of(text: str) -> tuple[Decimal, Decimal] | None:
    """首年的锚定值（营收增速，毛利率）。只存在研报附录那句话里，由代码写成固定格式。"""
    m = _ANCHOR.search(text)
    return (Decimal(m[1]) / 100, Decimal(m[2]) / 100) if m else None


def _name(s: str) -> str:
    return re.sub(r"\W", "", s)


def shrink_of(out: Path, a: assume.AssumptionSet) -> tuple[dict[str, Decimal] | None, str]:
    """估值时算好的收窄比例 {bear, bull} → (比例, 没有的原因)。判断项和算比例时不是同一套，也当没有。"""
    if not (p := out / SPREAD_JSON).exists():
        return None, f"没有 {SPREAD_JSON}"
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        if d["status"] != "ok":
            return None, str(d.get("error") or "估值时没有算出")
        if {x["key"] for x in d["items"]} != {x.key for x in spread.items_of(a)}:
            return None, f"{SPREAD_JSON} 里的判断项和现在的不一样"
        k = {c: Decimal(str(d["shrink"][c])) for c in ("bear", "bull")}
    except (OSError, ValueError, ArithmeticError, KeyError, TypeError, AttributeError) as e:
        return None, f"{SPREAD_JSON} 读不出（{e.__class__.__name__}）"
    return (k, "") if all(0 <= v <= 1 for v in k.values()) else (None, f"{SPREAD_JSON} 里的收窄比例不在零到一之间")


def narrow(a: assume.AssumptionSet, k: dict[str, Decimal]) -> assume.AssumptionSet:
    """悲观、乐观都只从中性走 k 这么远，与工作簿的算法相同（`spread_sheet.attach`）。"""
    def one(r):
        return replace(r, bear=r.base + k["bear"] * (r.bear - r.base), bull=r.base + k["bull"] * (r.bull - r.base))
    return replace(a, rows=[one(r) for r in a.rows], opex_rows=[one(r) for r in a.opex_rows], steady_rows=[one(r) for r in a.steady_rows])


def build(a: assume.AssumptionSet, *, as_of: date, base_margin: Decimal | None = None,
          at: tuple[Decimal, Decimal] | None = None, shrink: dict[str, Decimal] | None = None) -> Plan:
    """`shrink`：悲观、乐观的收窄比例；没有就只列中性。"""
    if shrink is not None:
        a = narrow(a, shrink)
    cases = {case: x for case, x in CASES.items() if shrink is not None or case is Case.BASE}
    m = a._m()                                                                        # noqa: SLF001
    years = sorted({r.year for r in a.rows})
    per = {y: f"{re.search(r'[0-9]{4}', a.labels[y - 1])[0]}FY" for y in years}
    plan, rows = Plan(periods=[per[y] for y in years], narrowed=shrink is not None), []

    def cites(name: str, label: str, period: str, vals: dict[str, Decimal], unit: str, basis: str) -> dict[str, citable.Cite]:
        return {c: citable.Cite(key=f"{PREFIX}{c}.{name}", period=period, value=vals[c], unit=unit, label=f"{label}（{cn}）",
                                kind=citable.Kind.FORECAST, entity="本公司", basis=basis, source="估值模型的假设", source_id="assumptions",
                                disclosed=as_of) for c, cn in cases.values()}

    def three(r) -> dict[str, Decimal]:
        return {"bear": r.bear, "base": r.base, "bull": r.bull}

    for f in m.factors if m is not None else []:
        got = {r.year: r for r in a.rows if r.factor_key == f.key}
        full = re.sub(r"[（(].*?[）)]", "", f.label).strip()
        label = f.label if len(f.label) <= 16 and not audit_bare_numbers(f.label) else f.short or full
        if label != f.label and not audit_bare_numbers(f.label):
            plan.legend.append(f"{label}：{f.label}")
        unit = "ratio" if f.unit in assume._PCT_UNITS or f.unit == "比例" else "个百分点" if f.unit == "pp" else f.unit      # noqa: SLF001
        rows.append(Row(_name(f.short or full), label, {per[y]: cites(_name(f.short or full), label, per[y], three(r), unit, "假设")
                                                        for y, r in sorted(got.items())}))
    first = [r for r in a.rows if r.year == 1]
    plan.anchored = at is not None or bool(first) and all(r.bear == r.base == r.bull for r in first)
    if plan.anchored:                                      # 因子的首年取值只是拆解，不进模型
        for r in rows:
            r.cells.pop(per[1], None)
    if m is not None and (at is not None or not plan.anchored):          # 首年锚定了却找不到锚定值时，合成结果算不准，不列
        out = {}
        a.anchor_y1 = at
        for case, (c, _) in cases.items():
            p = assume._simulate(a, case, base_margin, anchor_y1=at[1] if at else None)                          # noqa: SLF001
            out[c] = {"g": list(p.growth), "m": list(p.margin)}
            if at:
                out[c]["g"][:1], out[c]["m"][:1] = [at[0]], [at[1]]
        for k, label in _RESULT.items():
            if all(len(out[c][k]) == len(years) for c in out):
                rows.insert(list(_RESULT).index(k), Row(_name(label), label, {
                    per[y]: cites(_name(label), label, per[y], {c: out[c][k][i] for c in out}, "ratio", "由各项假设合成")
                    for i, y in enumerate(years)}, result=True))
    if m is None:                                          # 没有因子分解：判断项直接就是营收增速和毛利率
        for i, (driver, label) in enumerate((("growth", _RESULT["g"]), ("gm", _RESULT["m"]))):
            got = {r.year: three(r) for r in a.rows if r.driver == driver}
            if plan.anchored and 1 in got:                 # 填写的首年值不进模型
                got[1] = {c: at[i] for c in got[1]} if at else {}
            rows.append(Row(_name(label), label, {per[y]: cites(_name(label), label, per[y], v, "ratio", "假设")
                                                  for y, v in sorted(got.items()) if v}))
    for kind, got in (("opex", a.opex_rows), ("steady", a.steady_rows)):
        for item in dict.fromkeys(r.driver.split(":", 1)[1] for r in got):
            mine = [r for r in got if r.driver.split(":", 1)[1] == item]
            if any(v for r in mine for v in three(r).values()):          # 全是零的不列（没有这一项）
                rows.append(Row(_name(item), item, {(STEADY if kind == "steady" else per[r.year]): cites(
                    _name(item), item, STEADY if kind == "steady" else per[r.year], three(r), "ratio", "假设")
                    for r in mine if kind == "steady" or r.year in per}))
    plan.rows = [r for r in rows if r.cells]
    return plan


def _table(head: list[str], body: list[list[str]]) -> str:
    return "\n".join(["| " + " | ".join(x) + " |" for x in (head, ["---"] * len(head), *body)])


def _same(r: Row) -> bool:
    return all(len({c.value for c in x.values()}) == 1 for x in r.cells.values())


def markdown(plan: Plan, show=lambda c: c.token) -> str:
    """正文里的几张表：合成结果、各项假设、三种情形相同的项目、长期水平。一格只放一个数，情形各占一行。
    `show` 默认写占位符，渲染时才成数字。"""
    cases = [x for x in CASES.values() if plan.narrowed or x[0] == "base"]
    head = [f"{p[:4]} 年" for p in plan.periods]

    def cell(x: dict[str, citable.Cite] | None, c: str) -> str:
        return show(x[c]) if x else "—"

    def by_case(rows: list[Row]) -> str:
        if not plan.narrowed:
            return _table(["项目", *head], [[r.label, *(cell(r.cells.get(p), "base") for p in plan.periods)] for r in rows])
        return _table(["项目", "情形", *head], [[r.label if i == 0 else "", cn, *(cell(r.cells.get(p), c) for p in plan.periods)]
                                             for r in rows for i, (c, cn) in enumerate(cases)])
    year, steady = ([r for r in plan.rows if (STEADY in r.cells) is x] for x in (False, True))
    result, asked = [r for r in year if r.result], [r for r in year if not r.result]
    same = [r for r in asked if _same(r)] if plan.narrowed else []
    vary = [r for r in asked if r not in same]
    flat = [r for r in steady if _same(r)] if plan.narrowed else []
    steady = [r for r in steady if r not in flat]
    out = [TITLE + ("" if plan.narrowed else "（中性情形）")]
    for title, rows in (("由各项假设合成的营收增速和毛利率：", result), ("各项假设：", vary)):
        if rows:
            out += [title, by_case(rows)]
    if same or flat:
        long = [STEADY] if flat else []
        out += ["三种情形取值相同的项目：", _table(["项目", *(head if same else []), *("长期" for _ in long)], [
            [r.label, *(cell(r.cells.get(p), "base") for p in [*(plan.periods if same else []), *long])] for r in [*same, *flat]])]
    if steady:
        out += ["长期稳定后的水平：", _table(["项目", *(cn for _, cn in cases)], [[r.label, *(show(r.cells[STEADY][c]) for c, _ in cases)] for r in steady])]
    tell = ["悲观、乐观是合成每股价值时实际用的数，比单看一项时的极端情形窄。" if plan.narrowed else
            "这次没有算出悲观、乐观情形实际用的取值，所以只列中性。"]
    if plan.anchored:
        tell.append("首年的营收增速和毛利率按已公布季度推算，三种情形相同，所以各项因素的首年不列。首年的费用率只用在还没公布的季度。")
    if plan.legend:
        tell.append("；".join(plan.legend) + "。")
    return "\n\n".join([*out, *tell])


def prompt(plan: Plan) -> str:
    """给写作和审稿看的同一张表，数字已写出。"""
    r = next((r for r in plan.rows if not r.result and STEADY not in r.cells), plan.rows[0])
    eg = next(iter(r.cells.values()))["base"]
    names = "、".join(f"{r.label} = {r.name}" for r in plan.rows if r.label != r.name)
    return (f"**估值假设的取值**（引用写法：{eg.token}。情形写 {'bear、base、bull' if plan.narrowed else 'base'}，年份写 {plan.periods[0]} 这样，稳定水平的期间写 {STEADY}；"
            f"表里是「—」的不能引用）\n{markdown(plan, lambda c: format_value(c.fact))}\n"
            + (f"编号里的名字和表里不同的：{names}\n" if names else ""))


def attach(out: Path | str | None, ledger, as_of: date, *, anchor: tuple[Decimal, Decimal] | None = None, appendix: str = "") -> tuple[Plan | None, str]:
    """从产物目录里的判断项排出取值表，数字放进引用区 → (表, 没排成或缺悲观、乐观的原因)。每次整批换掉，不留旧数。
    `anchor`：首年锚定的（营收增速，毛利率）；早先冻结的写作输入没存，从 `appendix` 那句话里取。"""
    from ir_agent import full
    store = citable.cites(ledger)
    store.rebuild(PREFIX, [])
    if out is None or not (p := Path(out) / full.ASSUMPTIONS_JSON).exists():
        return None, ""
    try:
        a, _ = assume.from_json(json.loads(p.read_text(encoding="utf-8")))
        fy = full._latest_annual_period(ledger, as_of)                                 # noqa: SLF001
        rev, gm = (full._fact_value(ledger, k, fy, as_of) if fy else None for k in ("revenue", "gross_margin"))       # noqa: SLF001
        if a.base_revenue is None and not (a._m() and a._m().legacy):                  # noqa: SLF001
            a.base_revenue = rev
        k, why = shrink_of(Path(out), a)
        plan = build(a, as_of=as_of, base_margin=gm, at=anchor or anchor_of(appendix), shrink=k)
        if not plan.rows:
            return None, ""
        store.rebuild(PREFIX, plan.cites)
        return plan, "" if k else f"分章写作：假设取值表只列了中性，没有悲观、乐观（{why[:160]}）"
    except Exception as e:                                                             # noqa: BLE001
        store.rebuild(PREFIX, [])
        return None, f"分章写作：假设取值表没有排出来（{e.__class__.__name__}: {str(e)[:120]}），预测一章没有这张表"
