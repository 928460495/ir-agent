"""研报里的「各项假设的取值」表：每个因子、费用率、稳态值在悲观、中性、乐观三种情形下的数。

数字由代码从判断项取，模型不写。放进引用区（`cite.asm.`），正文别处也能照样引用；估值代码看不见它们。
2026-12-28 可口可乐对比试跑：预测一章只写方向，还写「具体取值不在这里复述」，两次打分都为此扣分。"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

from ir_agent import assume, citable
from ir_agent.assume import Case
from ir_agent.citation import audit_bare_numbers, format_value

PREFIX = "cite.asm."
MARK = "{{表:取值}}"
TITLE = "**各项假设的取值**"
CASES = {Case.BEAR: ("bear", "悲观"), Case.BASE: ("base", "中性"), Case.BULL: ("bull", "乐观")}
STEADY = "steady"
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

    @property
    def cites(self) -> list[citable.Cite]:
        return [c for r in self.rows for x in r.cells.values() for c in x.values()]


def anchor_of(text: str) -> tuple[Decimal, Decimal] | None:
    """首年的锚定值（营收增速，毛利率）。只存在研报附录那句话里，由代码写成固定格式。"""
    m = _ANCHOR.search(text)
    return (Decimal(m[1]) / 100, Decimal(m[2]) / 100) if m else None


def _name(s: str) -> str:
    return re.sub(r"\W", "", s)


def build(a: assume.AssumptionSet, *, as_of: date, base_margin: Decimal | None = None,
          at: tuple[Decimal, Decimal] | None = None) -> Plan:
    m = a._m()                                                                        # noqa: SLF001
    years = sorted({r.year for r in a.rows})
    per = {y: f"{re.search(r'[0-9]{4}', a.labels[y - 1])[0]}FY" for y in years}
    plan, rows = Plan(periods=[per[y] for y in years]), []

    def cites(name: str, label: str, period: str, vals: dict[str, Decimal], unit: str, basis: str) -> dict[str, citable.Cite]:
        return {c: citable.Cite(key=f"{PREFIX}{c}.{name}", period=period, value=vals[c], unit=unit, label=f"{label}（{cn}）",
                                kind=citable.Kind.FORECAST, entity="本公司", basis=basis, source="估值模型的假设", source_id="assumptions",
                                disclosed=as_of) for c, cn in CASES.values() if c in vals}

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
    plan.anchored = bool(first) and all(r.bear == r.base == r.bull for r in first)
    if plan.anchored:                                      # 因子的首年取值只是拆解，不进模型
        for r in rows:
            r.cells.pop(per[1], None)
    if m is not None and (at is not None or not plan.anchored):          # 首年锚定了却找不到锚定值时，合成结果算不准，不列
        out = {}
        a.anchor_y1 = at
        for case, (c, _) in CASES.items():
            p = assume._simulate(a, case, base_margin, anchor_y1=at[1] if at else None)                          # noqa: SLF001
            out[c] = {"g": list(p.growth), "m": list(p.margin)}
            if at:
                out[c]["g"][:1], out[c]["m"][:1] = [at[0]], [at[1]]
        for k, label in _RESULT.items():
            if all(len(out[c][k]) == len(years) for c in out):
                rows.insert(list(_RESULT).index(k), Row(_name(label), label, {
                    per[y]: cites(_name(label), label, per[y], {c: out[c][k][i] for c in out}, "ratio", "由各项假设合成")
                    for i, y in enumerate(years)}, result=True))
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


def _cell(x: dict[str, citable.Cite] | None, show) -> str:
    if not x:
        return "—"
    vals = [x[c] for c, _ in CASES.values() if c in x]
    return show(vals[0]) if len({c.value for c in vals}) == 1 else " / ".join(map(show, vals))


def markdown(plan: Plan, show=lambda c: c.token) -> str:
    """正文里的两张表。`show` 默认写占位符，渲染时才成数字。"""
    out = [TITLE + "（每格依次为悲观、中性、乐观；三种情形相同的只写一个）"]
    year = [r for r in plan.rows if STEADY not in r.cells]
    out.append(_table(["项目", *(f"{p[:4]} 年" for p in plan.periods)],
                      [[r.label + ("（合成结果）" if r.result else ""), *(_cell(r.cells.get(p), show) for p in plan.periods)] for r in year]))
    steady = [r for r in plan.rows if STEADY in r.cells]
    if steady:
        out.append("长期稳定后的水平：")
        out.append(_table(["项目", *(cn for _, cn in CASES.values())],
                          [[r.label, *(show(r.cells[STEADY][c]) for c, _ in CASES.values())] for r in steady]))
    tell = []
    if plan.anchored:
        tell.append("首年的营收增速和毛利率按已公布季度推算，三种情形相同，所以各项因素的首年不列。")
    if plan.legend:
        tell.append("；".join(plan.legend) + "。")
    return "\n\n".join([*out, *tell])


def prompt(plan: Plan) -> str:
    """给写作和审稿看的同一张表，数字已写出。"""
    r = next((r for r in plan.rows if not r.result and STEADY not in r.cells), plan.rows[0])
    eg = next(iter(next(iter(r.cells.values())).values()))
    names = "、".join(f"{r.label} = {r.name}" for r in plan.rows if r.label != r.name)
    return (f"**估值假设的取值**（引用写法：{eg.token}。情形写 bear、base、bull，年份写 {plan.periods[0]} 这样，稳定水平的期间写 {STEADY}；"
            f"表里是「—」的不能引用）\n{markdown(plan, lambda c: format_value(c.fact))}\n"
            + (f"编号里的名字和表里不同的：{names}\n" if names else ""))


def attach(out: Path | str | None, ledger, as_of: date, *, anchor: tuple[Decimal, Decimal] | None = None, appendix: str = "") -> tuple[Plan | None, str]:
    """从产物目录里的判断项排出取值表，数字放进引用区 → (表, 没排成的原因)。每次整批换掉，不留旧数。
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
        plan = build(a, as_of=as_of, base_margin=gm, at=anchor or anchor_of(appendix))
        if not plan.rows:
            return None, ""
        store.rebuild(PREFIX, plan.cites)
        return plan, ""
    except Exception as e:                                                             # noqa: BLE001
        store.rebuild(PREFIX, [])
        return None, f"分章写作：假设取值表没有排出来（{e.__class__.__name__}: {str(e)[:120]}），预测一章没有这张表"
