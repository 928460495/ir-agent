"""判断项里哪些因子真正影响毛利率、营收：逐个试算，不靠读公式。

为什么要算：可口可乐的毛利率公式里写着「浓缩液占比变动 × 浓缩液毛利率差」，但毛利率差没有取到、按 0 占位，
占比怎么变毛利率都不动。写研报的人只看到因子表，拿「浓缩液占比抬升」解释预测的毛利率（2026-12-28 对比试跑）。
为什么按实际幅度算：只试变动 1 个百分点，成本转嫁几乎不动，正文就写成「几乎不起作用」；其实完全没有转嫁时，
2030 年毛利率要低 0.7 个百分点（第二次试跑）。"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from pathlib import Path

from ir_agent import assume, plan_table
from ir_agent.assume import Case

_ZERO = Decimal("1e-9")
SMALL = Decimal("0.0005")            # 换到悲观、乐观，再改成零，都不到 0.05 个百分点，才算影响小
NAMES = {"revenue": "营收增速", "gross_margin": "毛利率"}


@dataclass
class Effect:
    factor: object
    swing: dict[str, tuple[Decimal, Decimal]]          # {目标: (取悲观时最后一年的变动, 取乐观时)}，其余因素都取中性
    zero: dict[str, list[Decimal]] | None              # {目标: 各预测年改成零后的变动}；带绝对单位的因素没有意义，为 None

    def moves(self, t: str) -> bool:
        return max(self.sizes(t)) > _ZERO

    def sizes(self, t: str) -> list[Decimal]:
        return [abs(x) for x in (*self.swing[t], *(self.zero or {t: []})[t])]


def _with(a: assume.AssumptionSet, f, pick) -> assume.AssumptionSet:
    return replace(a, rows=[replace(r, base=pick(r)) if r.factor_key == f.key else r for r in a.rows])


def _neutral(a: assume.AssumptionSet, base_margin, at) -> dict[str, list[Decimal]]:
    p = assume._simulate(a, Case.BASE, base_margin, anchor_y1=at[1] if at else None)           # noqa: SLF001
    out = {"revenue": list(p.growth), "gross_margin": list(p.margin)}
    if at:                                                                                    # 首年按已公布季度推算，因素不起作用
        out["revenue"][:1], out["gross_margin"][:1] = [at[0]], [at[1]]
    return out


def effects(a: assume.AssumptionSet, base_margin: Decimal | None, at: tuple[Decimal, Decimal] | None = None) -> list[Effect]:
    """每次只动一个因素，其余取中性。`a` 的悲观、乐观应当已经收窄（`plan_table.narrow`）。"""
    a.anchor_y1 = at
    mid = _neutral(a, base_margin, at)

    def diff(b) -> dict[str, list[Decimal]]:
        got = _neutral(b, base_margin, at)
        return {t: [y - x for x, y in zip(mid[t], got[t])] for t in NAMES}
    out = []
    for f in a._m().factors:                                              # noqa: SLF001
        lo, hi = diff(_with(a, f, lambda r: r.bear)), diff(_with(a, f, lambda r: r.bull))
        rate = f.unit == "pp" or f.unit == "比例" or f.unit in assume._PCT_UNITS                # noqa: SLF001
        out.append(Effect(f, {t: (lo[t][-1], hi[t][-1]) for t in NAMES}, diff(_with(a, f, lambda r: Decimal(0))) if rate else None))
    return out


def _pp(x: Decimal) -> str:
    return "不变" if abs(x) < Decimal("0.00005") else f"{'升' if x > 0 else '降'} {abs(x) * 100:.2f} 个百分点"


def text(a: assume.AssumptionSet, base_margin: Decimal | None, at: tuple[Decimal, Decimal] | None = None, narrowed: bool = True) -> str:
    m = a._m()                                                            # noqa: SLF001
    got, mid = effects(a, base_margin, at), _neutral(a, base_margin, at)
    years = [re.search(r"[0-9]{4}", x)[0] for x in a.labels[:len(mid["revenue"])]]
    first = 1 if at and len(years) > 1 else 0                             # 因素从哪一年起作用
    kind = "取值表里的悲观、乐观" if narrowed else "单项极端的悲观、乐观（这次没有收窄后的数）"
    out = ["**模型里什么在影响毛利率和营收**（代码逐个试算，每次只动一个因素，其余取中性；数字只供你判断轻重，不要写进正文）"]
    for t in ("gross_margin", "revenue"):
        name = NAMES[t]
        out.append(f"影响{name}的（中性：" + "、".join(f"{years[i]} 年 {mid[t][i] * 100:.2f}%" for i in dict.fromkeys((first, len(years) - 1))) + "）："
                   + ("" if any(e.moves(t) for e in got) else "没有"))
        for e in sorted((e for e in got if e.moves(t)), key=lambda e: -max(e.sizes(t))):
            lo, hi = e.swing[t]
            line = f"- {e.factor.label}：换成{kind}，{years[-1]} 年{name}分别{_pp(lo)}、{_pp(hi)}"
            if e.zero:
                z = e.zero[t]
                line += "；完全去掉这个因素（各年取零），" + "，".join(
                    f"{years[i]} 年{_pp(z[i])}" for i in dict.fromkeys((first, len(z) - 1)))
            out.append(line + ("。影响小" if max(e.sizes(t)) < SMALL else ""))
        used = m.reach(name.removesuffix("增速"))
        zero = [c.name for c in m.constants if c.name in used and c.value == 0]
        for e in (e for e in got if not e.moves(t)):
            why = f"（公式里有它，但相乘的「{'、'.join(zero)}」取 0，没有数据）" if e.factor.short in used and zero else ""
            out.append(f"- **不影响{name}**：{e.factor.label}{why}")
    out.append("解释模型预测的毛利率或营收时，只能用影响它的因素做理由。不影响它的因素可以讲历史、行业或风险，"
               "但要写明预测没有把它算进去，不能说成假设的依据、支撑或情形之间的差别。"
               "只有上面写明「影响小」或「不影响」的，才能说几乎不起作用；情形之间差别小、去掉后变动大的，说明它是预测的一部分，不能说不重要。"
               "首年已有季报的，首年数字按已公布季度推算。")
    return "\n".join(out)


def load(out: Path | str | None, ledger, as_of: date, *, anchor: tuple[Decimal, Decimal] | None = None, appendix: str = "") -> tuple[str, str]:
    """从产物目录里的判断项算出上面那段文字 → (文字, 没算成的原因)。算不出不影响写研报。"""
    from ir_agent import full
    if out is None or not (p := Path(out) / full.ASSUMPTIONS_JSON).exists():
        return "", ""
    try:
        a, _ = assume.from_json(json.loads(p.read_text(encoding="utf-8")))
        if (m := a._m()) is None or not m.factors:                        # noqa: SLF001
            return "", ""
        fy = full._latest_annual_period(ledger, as_of)                    # noqa: SLF001
        rev, gm = (full._fact_value(ledger, k, fy, as_of) if fy else None for k in ("revenue", "gross_margin"))      # noqa: SLF001
        a.base_revenue = a.base_revenue if a.base_revenue is not None or m.legacy else rev
        k, _ = plan_table.shrink_of(Path(out), a)
        return text(plan_table.narrow(a, k) if k else a, gm, anchor or plan_table.anchor_of(appendix), narrowed=bool(k)), ""
    except Exception as e:                                                # noqa: BLE001
        return "", f"分章写作：没有算出哪些因子影响毛利率（{e.__class__.__name__}: {str(e)[:120]}），写预测时没有这份清单"
