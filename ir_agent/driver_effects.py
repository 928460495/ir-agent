"""判断项里哪些因子真正影响毛利率、营收：逐个试算，不靠读公式。

为什么要算：可口可乐的毛利率公式里写着「浓缩液占比变动 × 浓缩液毛利率差」，但毛利率差没有取到、按 0 占位，
占比怎么变毛利率都不动。写研报的人只看到因子表，拿「浓缩液占比抬升」解释预测的毛利率（2026-12-28 对比试跑）。"""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

from ir_agent import assume
from ir_agent.assume import Case

CASES = (Case.BEAR, Case.BASE, Case.BULL)
_ZERO = Decimal("1e-9")
NAMES = {"revenue": "营收增速", "gross_margin": "毛利率"}


def _step(f) -> tuple[Decimal | None, str]:
    """试算时把取值抬高多少。带绝对单位的（万台、元）按自身的 1% 抬。"""
    if f.unit == "pp":
        return Decimal(1), "升 1 个百分点"
    if f.unit in assume._PCT_UNITS or f.unit == "比例":        # noqa: SLF001
        return Decimal("0.01"), "升 1 个百分点"
    return None, "升 1%"


def _bump(a: assume.AssumptionSet, f) -> assume.AssumptionSet:
    d, _ = _step(f)

    def up(v: Decimal) -> Decimal:
        return v + d if d is not None else (v * Decimal("1.01") if v else Decimal(1))
    return replace(a, rows=[replace(r, bear=up(r.bear), base=up(r.base), bull=up(r.bull)) if r.factor_key == f.key else r
                            for r in a.rows])


def _diff(a, b, base_margin, case) -> dict[str, list[Decimal]]:
    x, y = (assume._simulate(s, case, base_margin) for s in (a, b))      # noqa: SLF001
    return {"revenue": [q - p for p, q in zip(x.growth, y.growth)], "gross_margin": [q - p for p, q in zip(x.margin, y.margin)]}


def effects(a: assume.AssumptionSet, base_margin: Decimal | None) -> list[tuple[object, dict[str, Decimal | None]]]:
    """[(因子, {目标: 第 1 年的变动；None = 三种情形各年都不动})]。因子每年都抬高同样的幅度。"""
    out = []
    for f in a._m().factors:                                              # noqa: SLF001
        b, got = _bump(a, f), {}
        runs = {c: _diff(a, b, base_margin, c) for c in CASES}
        for t in NAMES:
            moved = any(abs(x) > _ZERO for r in runs.values() for x in r[t])
            got[t] = (runs[Case.BASE][t] or [Decimal(0)])[0] if moved else None
        out.append((f, got))
    return out


def text(a: assume.AssumptionSet, base_margin: Decimal | None) -> str:
    m = a._m()                                                            # noqa: SLF001
    got = effects(a, base_margin)
    out = ["**模型里什么在影响毛利率和营收**（代码逐个试算的结果，幅度只供你判断，不要写进正文）"]
    for t in ("gross_margin", "revenue"):
        name = NAMES[t]
        on = [(f, e[t]) for f, e in got if e[t] is not None]
        out.append(f"影响{name}的：" + ("" if on else "没有"))
        for f, d in on:
            size = f"约{'升' if d > 0 else '降'} {abs(d) * 100:.2f} 个百分点" if abs(d) >= Decimal("0.00005") else "几乎不动"
            out.append(f"- {f.label}：{_step(f)[1]}，当年{name}{size}")
        used = m.reach(NAMES[t].removesuffix("增速"))
        zero = [c.name for c in m.constants if c.name in used and c.value == 0]
        for f, e in got:
            if e[t] is None:
                why = f"（公式里有它，但相乘的「{'、'.join(zero)}」取 0，没有数据）" if f.short in used and zero else ""
                out.append(f"- **不影响{name}**：{f.label}{why}")
    out.append("解释模型预测的毛利率或营收时，只能用影响它的因素做理由。不影响它的因素可以讲历史、行业或风险，"
               "但要写明预测没有把它算进去，不能说成假设的依据、支撑或情形之间的差别。首年已有季报的，首年数字按已公布季度推算。")
    return "\n".join(out)


def load(out: Path | str | None, ledger, as_of: date) -> tuple[str, str]:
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
        return text(a, gm), ""
    except Exception as e:                                                # noqa: BLE001
        return "", f"分章写作：没有算出哪些因子影响毛利率（{e.__class__.__name__}: {str(e)[:120]}），写预测时没有这份清单"
