"""用过去几年回算因子公式（第二批第 1 项）。

分解式里每个因子、常量可以带历史声明，代码照写明的取法换算，不按单位猜：
- `历史: 名字 | 取法 | 账本序列 | 说明`，取法：同比、占比变动、占比、上年占比、原值、无历史；
  序列可写两个以上账本键相加减（`revenue - seg_rev.product.甲`，「其余业务」用）；
- `历史: 名字 | 年份 | 数值 | 原文`：账本没有、公司逐年公布的数，原文找得到才用。

每年按**单步预测**核对：上期、基期都取上一年实际值，常量也取上一年的值（预测时只知道那一年）。
残差只是事实，不判对错；缺历史的年份跳过，不用零补。两三年的回算只能查出公式或口径写错，证明不了预测能力。"""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from ir_agent.formula import BY_LINE, TARGET_CN, FormulaError, FormulaModel, evaluate, one_year

METHODS = ("同比", "占比变动", "占比", "上年占比", "原值", "无历史")
CONST_TOL = Decimal("0.01")          # 常量与取法算出的最新值，相对差在 1% 内算同一个数
BASELINE = {"revenue": "增速等于上年", "gross_margin": "毛利率等于上年"}
_YEAR = re.compile(r"^(\d{4})\s*(?:FY|年|财年)?$", re.IGNORECASE)
_KEY = re.compile(r"\[\[([^\]@]+)(?:@[^\]]*)?\]\]")
_GROWTH_KEY = re.compile(r"yoy|growth|同比|增速", re.IGNORECASE)
_OPS = re.compile(r"\s+([+\-−])\s+")
_NUM = re.compile(r"-?\d+(?:\.\d+)?")


@dataclass(frozen=True)
class Decl:
    method: str
    key: str = ""


def parse_lines(model: FormulaModel, hay: str) -> tuple[dict, dict, list[str]]:
    """历史行 → ({名字: Decl}, {名字: {年份: 数值}}, 说明)。读不懂的行只记说明，不报错。"""
    from ir_agent import numcheck, unit_checks
    from ir_agent.sources.external import norm

    units = {f.short: f.unit for f in model.factors} | {c.name: "" for c in model.constants}
    for ln in model.lines:                     # 业务线自己的营收、毛利率：各年的实际数，变化写法的线要用它起算
        units |= {ln.rev: "", ln.gm: "变化率"}
    decls: dict = {}
    seen: dict = {}
    notes: list[str] = []
    text = None                      # 全文很长，真有逐年数值行才整理
    for line in model.history:
        p = [x.strip() for x in numcheck.strip_number_tags(line).split("|")]
        name = p[0]
        if name not in units or len(p) < 2:
            notes.append(f"历史行「{line}」没读进来：名字要与因子短名或常量名一致，并写明取法")
            continue
        if (y := _YEAR.match(p[1])):
            text = norm(hay or "") if text is None else text
            quote = "|".join(p[3:]).strip().strip("「」\"“”")
            nums = {Decimal(x) for x in _NUM.findall(quote.replace(",", ""))}
            raw = _NUM.search(p[2].replace(",", "")) if len(p) > 2 else None
            if raw is None or not quote:
                notes.append(f"「{name}」{p[1]} 的历史值没读进来：要写数值和原文")
            elif norm(quote) not in text:
                notes.append(f"「{name}」{p[1]} 的历史值不用：原文在资料里找不到")
            elif abs(Decimal(raw.group(0))) not in {abs(n) for n in nums}:
                notes.append(f"「{name}」{p[1]} 的历史值不用：{raw.group(0)} 不在所引原文里")
            else:
                fam = unit_checks.family(units[name])
                value = Decimal(raw.group(0))
                years = {int(x) for x in re.findall(r"(?<!\d)(20\d\d)(?!\d)", quote)}
                if years and int(y.group(1)) not in years:
                    notes.append(f"「{name}」{p[1]} 的历史值不用：所引原文说的是 {'、'.join(map(str, sorted(years)))} 年")
                    continue
                if fam in ("ratio", "pp") and value > 0:
                    from ir_agent.disclosed import _direction
                    way, minus = _direction(raw.group(0), quote.replace(",", ""))
                    if way < 0 or minus:
                        notes.append(f"「{name}」{p[1]} 的历史值不用：原文是减少，填的是 {p[2]}")
                        continue
                if fam == "ratio" and not re.search(r"[%％]", p[2]):
                    notes.append(f"「{name}」{p[1]} 的历史值不用：变化率、比率要带 %")
                    continue
                seen.setdefault(name, {})[int(y.group(1))] = value / 100 if fam == "ratio" else value
            continue
        if p[1] not in METHODS:
            notes.append(f"「{name}」的取法「{p[1]}」不认识，只能是 {'、'.join(METHODS)}")
            continue
        key = _KEY.sub(r"\1", p[2]).split("@")[0].strip() if len(p) > 2 else ""
        if p[1] != "无历史" and not key:
            notes.append(f"「{name}」没写账本序列")
            continue
        if name in decls:
            notes.append(f"「{name}」写了不止一条取法，按第一条")
            continue
        decls[name] = Decl(p[1], key)
    return decls, seen, notes


class _Series:
    """账本里各年的取值，按取法换成因子或常量的口径。取不到返回 None。"""

    def __init__(self, ledger, periods: list[str], as_of, level: bool):
        self.ledger, self.periods, self.as_of, self.level = ledger, periods, as_of, level
        self.cache: dict = {}
        self.notes: list[str] = []

    def note(self, s: str) -> None:
        if s not in self.notes:
            self.notes.append(s)

    def fact(self, key: str, i: int):
        """一个键，或用「 + 」「 - 」（两边有空格）连起来的几个键；单位不同的不合。"""
        from dataclasses import replace

        parts = _OPS.split(key)
        if len(parts) == 1:
            return self._one(key, i)
        got = [self._one(k.strip(), i) for k in parts[::2]]
        if any(f is None for f in got):
            return None
        if len({(f.unit, f.currency) for f in got}) > 1:
            self.note(f"序列「{key}」里各项的单位不同，不能相加减")
            return None
        total = got[0].value
        for op, f in zip(parts[1::2], got[1:]):
            total += f.value if op == "+" else -f.value
        return replace(got[0], key="derived", value=total)

    def _one(self, key: str, i: int):
        from ir_agent.ledger import LookAheadError

        if i < 0:
            return None
        if (key, i) not in self.cache:
            try:
                self.cache[key, i] = self.ledger.get(key, self.periods[i], as_of=self.as_of)
            except (KeyError, LookAheadError):
                self.cache[key, i] = None
        return self.cache[key, i]

    def share(self, key: str, i: int) -> Decimal | None:
        f, rev = self.fact(key, i), self.fact("revenue", i)
        if f is None:
            return None
        if f.unit == "ratio":
            return f.value
        return f.value / rev.value if rev is not None and rev.value and f.unit == rev.unit else None

    def value(self, name: str, d: Decl, unit: str, i: int) -> Decimal | None:
        """第 i 年、按取法 `d` 的值，已换成 `unit` 的填法（pp 填百分点数，变化率填小数）。"""
        from ir_agent import assume, unit_checks

        if d.method == "无历史":
            return None
        if d.method == "上年占比":
            return self.value(name, Decl("占比", d.key), unit, i - 1)
        cur = self.fact(d.key, i)
        if cur is None:
            return None
        fam = unit_checks.family(unit)
        scale = {"pp": 100, "bp": 10000}.get(fam, 1)
        method = d.method
        if method == "同比" and cur.unit == "ratio" and _GROWTH_KEY.search(d.key):
            self.note(f"「{name}」的序列 {d.key} 已是增速，按原值读，不再除一次")
            method = "原值"
        if method == "原值":
            if self.level or cur.unit != "ratio":
                got = assume._as_unit(cur, unit) if unit else cur.value
                if got is None or (not self.level and unit and fam != "money" and cur.unit not in ("ratio", unit)):
                    self.note(f"「{name}」的单位（{unit}）与序列 {d.key} 的单位（{cur.unit}）对不上，不用这条历史")
                    return None
                return got
            if fam in ("money", "quantity"):
                self.note(f"「{name}」的单位（{unit}）与序列 {d.key}（比率）对不上，不用这条历史")
                return None
            return cur.value * scale
        if fam in ("money", "quantity"):
            self.note(f"「{name}」的单位是「{unit}」，不能用「{method}」换算")
            return None
        if method == "占比":
            s = self.share(d.key, i)
            return None if s is None else s * scale
        prev = self.fact(d.key, i - 1)
        if prev is None:
            return None
        if method == "占比变动":
            a, b = self.share(d.key, i), self.share(d.key, i - 1)
            return None if a is None or b is None else (a - b) * scale
        return (cur.value / prev.value - 1) * scale if prev.value > 0 else None


def _const_scale(now: Decimal, value: Decimal, fact) -> Decimal | None:
    """账本值 ÷ 声明值的单位倍数：1，或金额、数量写成万、百万、亿时的整倍数；都对不上返回 None。"""
    units = (1,) if fact is None or fact.unit == "ratio" or abs(now) < 10**4 else (1, 10**4, 10**6, 10**8, 10**9)
    for k in units:
        if abs(now / k - value) <= CONST_TOL * max(abs(value), Decimal("1e-9")):
            return Decimal(k)
    return None


def run(model: FormulaModel, ledger, as_of, years: int = 5, hay: str = "") -> dict:
    """→ {target: {residuals, no_history, baseline, tested, latest_consts, notes}}。

    回算只提供事实：它自己出错不能中断一次付费的研究，记成说明，因子按未经检验算。"""
    try:
        return _run(model, ledger, as_of, years, hay)
    except Exception as e:                                  # noqa: BLE001
        why = f"历史回算没算出来（{e.__class__.__name__}: {str(e)[:120]}）"
        return {t: {"residuals": [], "baseline": {}, "latest_consts": [], "notes": [why],
                    "no_history": [f.label for f in model.factors_of(t)],
                    "tested": {f.label: 0 for f in model.factors_of(t)}} for t in model.formulas}


def _run(model: FormulaModel, ledger, as_of, years: int, hay: str) -> dict:
    from ir_agent import assume
    from ir_agent.drivers import Residual
    from ir_agent.operators.ratios import annual_periods

    periods = annual_periods(ledger, as_of, years=years + 1)
    decls, seen, notes = parse_lines(model, hay or model.hay)
    level = model.base_computed
    src = _Series(ledger, periods, as_of, level)
    declared = {c.name: c.value for c in model.constants}
    last = len(periods) - 1

    def factor(f, i: int) -> Decimal | None:
        if i < 0:
            return None
        if (v := seen.get(f.short, {}).get(int(periods[i][:4]))) is not None:
            return v
        if (d := decls.get(f.short)) is not None:
            return src.value(f.short, d, f.unit, i)
        if f.short in seen or model.mode == BY_LINE:
            return None
        # 没有声明（旧分解式）：按数据线索里的账本键、因子单位换算，与改动前相同；
        # 只改一处：序列本身已是增速的，不再除一次
        key = assume._history_key(f)
        cur = src.fact(key, i)
        if cur is None:
            return None
        if level:
            return cur.value
        if cur.unit == "ratio" and _GROWTH_KEY.search(key):
            return src.value(f.short, Decl("原值", key), f.unit, i)
        prev = src.fact(key, i - 1)
        return None if prev is None or prev.value == 0 else assume._change(cur.value, prev.value, f.unit)

    # 常量：取法算得出最新值、且与声明的数对得上，回算才用当时（上一年）的值；否则一律用声明的数并标明
    moving: dict = {}
    for name, value in declared.items():
        if (d := decls.get(name)) is None or d.method == "无历史" or last < 0:
            continue
        now = src.value(name, d, "", last)
        if now is None:
            notes.append(f"常量「{name}」按取法在账本里取不到最新值（{d.key}），回算仍用声明的数")
        elif (k := _const_scale(now, value, src.fact(d.key, last))) is None:
            notes.append(f"常量「{name}」按取法算出的最新值是 {now:.4f}，与声明的 {value} 对不上，回算仍用声明的数")
        else:
            moving[name] = (d, k)

    def actual(key: str, i: int) -> Decimal | None:
        f = src.fact(key, i)
        return None if f is None else f.value

    def line_actual(ln, i: int, margin: bool = False) -> Decimal | None:
        """业务线第 i 年的实际营收（换成模型的营收单位）或毛利率；没有历史行、口径对不上为 None。"""
        name = ln.gm if margin else ln.rev
        got = seen.get(name, {}).get(int(periods[i][:4])) if i >= 0 else None
        if got is not None or (d := decls.get(name)) is None:
            return got
        if margin:
            return src.value(name, d, "变化率", i)
        now = src.fact(d.key, last)
        k = None if now is None or not ln.base_revenue else _const_scale(now.value, ln.base_revenue, now)
        if k is None:
            src.note(f"「{name}」的历史序列 {d.key} 与声明的基期营收 {ln.base_revenue} 对不上，不用这条历史")
            return None
        f = src.fact(d.key, i)
        return None if f is None else f.value / k

    def by_line(i: int, cur: dict, prev: dict, consts: dict) -> tuple[dict, dict]:
        """分业务线：第 i-1 年各线的起点（有实际数用实际数，水平写法的由因子算）→ 第 i 年各项。"""
        start = dict(prev)
        for ln in model.lines:
            for name, fm, margin in ((ln.rev, ln.revenue, False), (ln.gm, ln.margin, True)):
                if fm is None:
                    continue
                v = line_actual(ln, i - 1, margin)
                if v is None or not fm.lagged():
                    v = None if fm.lagged() else evaluate(fm, start, None, start, consts)
                if v is None:
                    raise FormulaError(f"没有「{name}」{periods[i - 1]} 的实际数")
                start[name] = v
        start["营收"] = sum(start[ln.rev] for ln in model.lines)
        return start, one_year(model, cur, start, start, consts)

    def growth(i: int) -> Decimal | None:
        a, b = actual("revenue", i), actual("revenue", i - 1)
        return None if a is None or not b else a / b - 1

    out: dict = {}
    for target, fm in model.formulas.items():
        used = model.factors_of(target)
        names = model.reach(TARGET_CN[target])
        res, baseline = [], {}
        have = {f.short: 0 for f in used}
        by = {f.short: f for f in used}
        for i in range(1, len(periods)):
            cur = {f.short: factor(f, i) for f in used}
            for k, v in cur.items():
                have[k] += v is not None and (not level or factor(by[k], i - 1) is not None)
            if any(v is None for v in cur.values()):
                continue
            consts = dict(declared)
            for n in names & set(moving):
                got = src.value(n, moving[n][0], "", i - 1)
                consts[n] = None if got is None else got / moving[n][1]
            if any(consts.get(n) is None for n in names & set(declared)):
                continue
            prev = {f.short: factor(f, i - 1) for f in used} if (level or fm.lagged()) else {}
            prev = {k: v for k, v in prev.items() if v is not None}
            prev |= {"营收": actual("revenue", i - 1), "毛利率": actual("gross_margin", i - 1)}
            try:
                if model.lines:
                    if target == "gross_margin" and prev["毛利率"] is None:
                        continue
                    start, got = by_line(i, cur, prev, consts)
                    if target == "revenue":
                        for ln in model.lines:
                            real, was = line_actual(ln, i), start[ln.rev]
                            if real is not None and was:
                                src.note(f"业务线「{ln.name}」{periods[i]} 营收增速：公式回算 {got[ln.rev] / was - 1:.1%}，实际 {real / was - 1:.1%}")
                if target == "revenue":
                    if (real := growth(i)) is None:
                        continue
                    if model.lines:
                        composed = got["营收"] / start["营收"] - 1
                    elif level:
                        composed = (evaluate(fm, cur, prev, prev, consts)
                                    / evaluate(fm, prev, None, prev, consts) - 1)
                    else:
                        # 旧乘法链与尺度无关：上期营收按 1 代入，与旧 compose 逐位一致
                        scale = Decimal(1) if model.legacy else prev["营收"]
                        pv = dict(prev, 营收=scale)
                        composed = evaluate(fm, cur, pv, pv, consts) / scale - 1
                    base = growth(i - 1)
                else:
                    real, base = actual("gross_margin", i), prev["毛利率"]
                    if real is None or (not level and base is None):
                        continue
                    composed = got["毛利率"] if model.lines else evaluate(fm, cur, prev, prev, consts)
            except (FormulaError, ZeroDivisionError, ArithmeticError):
                continue
            res.append(Residual(period=periods[i], composed=composed, actual=real, gap=real - composed))
            baseline[periods[i]] = base
        out[target] = {"residuals": res, "baseline": baseline,
                       "no_history": [f.label for f in used if not have[f.short]],
                       "tested": {f.label: len(res) for f in used},
                       "latest_consts": sorted(n for n in names & set(declared) if n not in moving),
                       "notes": []}
    for info in out.values():
        info["notes"] = notes + src.notes
    return out


def tested_years(result: dict) -> dict:
    """{因子完整名: 已检验年数}：两条公式都用到的取多的那个。"""
    got: dict = {}
    for info in result.values():
        for k, n in (info.get("tested") or {}).items():
            got[k] = max(n, got.get(k, 0))
    return got


def status(n: int) -> str:
    return f"已检验 {n} 年" if n else "未经检验"


def summary(result: dict, model: FormulaModel) -> str:
    """研报与待核清单里的一句话；全部检验过时返回空串。"""
    got = tested_years(result)
    miss = [f.short for f in model.factors if not got.get(f.label)]
    return (f"{len(model.factors)} 个因子里 {len(miss)} 个未经历史检验：{'、'.join(miss)}" if miss else "")


def lines(result: dict, model: FormulaModel) -> list[str]:
    """给审核者与 drivers.md 的回算结果。"""
    out = ["残差只是事实，不单独作为退稿理由；能对上只说明公式与口径没写错，不说明预测得准。", ""]
    got = tested_years(result)
    out += [f"- {f.short}：{status(got.get(f.label, 0))}" for f in model.factors] + [""]
    for t, cn in (("revenue", "营收增速"), ("gross_margin", "毛利率")):
        info = result.get(t)
        if not info or not info["residuals"]:
            continue
        out += [f"| {cn} | 公式回算 | 实际 | 残差 | 简单基准（{BASELINE[t]}） |", "| --- | --- | --- | --- | --- |"]
        for r in info["residuals"]:
            b = info["baseline"].get(r.period)
            out.append(f"| {r.period} | {r.composed:.2%} | {r.actual:.2%} | {r.gap:+.2%} | "
                       f"{'—' if b is None else f'{b:.2%}'} |")
        if info["latest_consts"]:
            out.append(f"（常量 {'、'.join(info['latest_consts'])} 用的是最新值，以上残差仅供参考）")
        out.append("")
    notes = list(dict.fromkeys(n for info in result.values() for n in info["notes"]))
    return out + [f"- ⚠ {n}" for n in notes]


def to_json(result: dict, model: FormulaModel) -> dict:
    """`drivers_backtest.json`：网站因子页用。"""
    got = tested_years(result)
    return {"version": 1,
            "factors": [{"short": f.short, "label": f.label, "tested_years": got.get(f.label, 0),
                         "status": status(got.get(f.label, 0))} for f in model.factors],
            "targets": {t: {"baseline_name": BASELINE[t], "latest_consts": info["latest_consts"],
                            "no_history": info["no_history"],
                            "rows": [{"period": r.period, "composed": str(r.composed), "actual": str(r.actual),
                                      "gap": str(r.gap),
                                      "baseline": None if (b := info["baseline"].get(r.period)) is None else str(b)}
                                     for r in info["residuals"]]}
                        for t, info in result.items()},
            "notes": list(dict.fromkeys(n for info in result.values() for n in info["notes"]))}
