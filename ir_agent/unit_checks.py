"""单位与重复检查（第二批第 4 项）。

硬规则（退回）：公式里百分点忘除以 100 / 比率又除以 100、单位名称说不清、理由与取值恰好差 100 倍、
同一因子同一年填了两次。提示（不拦）：动一格影响异常或不起作用、两个因子引同一出处。

公式不靠找「/ 100」这几个字，而是推算**百分数次数**：百分点（5.47）记 1 次，比率（0.0547）记 0 次，
除以 100 减 1 次，相除相减、相乘相加；加减两边次数要一致，算到营收、毛利率时要回到 0。分不清的
（金额、实物量、大于 1.5 的常量）记未知，未知参与的运算不下结论 —— 宁可漏，不误拦。数字和没写 % 的常量可能是
比率、也可能是百分点（或 0.01 这种换算），逐种读法都推一遍，只要有一种对得上就不报。
"""
from __future__ import annotations

import ast
import itertools
import re
from dataclasses import dataclass
from decimal import Decimal

from ir_agent import sentences as S
from ir_agent.formula import BASE, MIN, PREV, TARGET_CN, FormulaError, one_year, year0

_PP = {"pp", "百分点", "个百分点"}
_RATIO = {"变化率", "比率", "比例", "小数", "占比", "增速"}
_BP = {"bp", "bps", "基点", "万分点"}
_VAGUE = re.compile(r"[%％]|百分|percent|pct", re.I)       # 像百分数，却说不清填 5 还是 0.05
UNIT_HELP = "百分点（填 5.47）、变化率 / 比率 / 小数（填 5.47% 或 0.0547）、金额（如 百万美元）、实物量（如 万吨）"
CONFIRM = "单位确认"


def base_unit(unit: str) -> str:
    """去掉括号里的说明：「小数（0.01=1pp）」→「小数」。"""
    return re.sub(r"[（(].*?[）)]", "", unit or "").strip()


def family(unit: str) -> str | None:
    """pp / ratio / bp / money / quantity；像百分数却说不清填法、或没写单位 → None。"""
    from ir_agent import assume

    u = base_unit(unit)
    low = u.lower()
    if low in _PP:
        return "pp"
    if low in _BP:
        return "bp"
    if u in _RATIO:
        return "ratio"
    if not u or _VAGUE.search(u):
        return None
    return "money" if assume._money_of(assume._split_unit(u)[1]) else "quantity"


# ── 公式：百分数次数 ──────────────────────────────────────────────

@dataclass(frozen=True)
class Issue:
    target: str              # revenue / gross_margin
    why: str


TARGET_KEY = {cn: t for t, cn in TARGET_CN.items()}
_DEG = {"pp": 1, "ratio": 0, "bp": 2}
_HUNDREDS = {Decimal(100): 1, Decimal(10000): 2, Decimal("0.01"): -1, Decimal("0.0001"): -2}


class _Walk:
    """一条公式的推算。`None` = 未知。加减两边次数不一致时记下出错的一边，按 `keep` 那一边继续：
    「lo」= 高的那边忘了除以 100，「hi」= 低的那边多除了（整组后面还会再除）。"""

    def __init__(self, fm, model, keep: str = "lo", read: dict | None = None):
        self.fm, self.keep = fm, keep
        self.read = read or {}           # 常量名或数字节点 → 按哪种次数读
        self.unit = {f.short: f.unit for f in model.factors}
        self.const = {c.name: c.value for c in model.constants}
        self.bad: list[tuple[ast.AST, int]] = []

    def number(self, node):
        """节点是数字、数字的相反数或数字常量时返回它的值。"""
        if isinstance(node, ast.Constant):
            return Decimal(str(node.value))
        if isinstance(node, ast.UnaryOp):
            v = self.number(node.operand)
            return None if v is None else -v
        if isinstance(node, ast.Name) and self.const.get(node.id) == 100:
            return Decimal(100)
        return None

    def name(self, n: str):
        if n in self.read:
            return self.read[n]
        if n in self.unit:
            return _DEG.get(family(self.unit[n]))
        if n in self.const:
            return 0 if abs(self.const[n]) <= Decimal("1.5") else None     # 大的常量可能按百分数写
        return 0                                                          # 上期/基期的营收、毛利率

    def deg(self, node):
        if isinstance(node, ast.UnaryOp):
            return self.deg(node.operand)
        if isinstance(node, ast.Call) and node.func.id == MIN:      # 两项要能比大小：次数不同就是单位不同
            got = [(a, self.deg(a)) for a in node.args]
            if any(d is None for _, d in got):
                return None
            lo = min(d for _, d in got)
            self.bad += [(a, d - lo) for a, d in got if d > lo]
            return lo
        if isinstance(node, ast.Call):
            return self.name(node.args[0].id)
        if node in self.read:
            return self.read[node]
        if (v := self.number(node)) is not None:
            return _HUNDREDS.get(abs(v), 0)
        if isinstance(node, ast.Name):
            return self.name(node.id)
        a, b = self.deg(node.left), self.deg(node.right)
        if isinstance(node.op, (ast.Mult, ast.Div)):
            if a is None or b is None:
                return None
            return a + b if isinstance(node.op, ast.Mult) else a - b
        # 加减：单独的数字 0 与任何一边都合得来；100 可以是「100%」也可以是数
        for x, other in ((node.left, b), (node.right, a)):
            v = self.number(x)
            if v is not None and (v == 0 or (abs(v) == 100 and other in (0, 1))):
                return other
        if a is None or b is None:
            return None
        if a != b:
            hi, lo = ((node.left, a), (node.right, b)) if a > b else ((node.right, b), (node.left, a))
            good, wrong = (lo, hi) if self.keep == "lo" else (hi, lo)
            self.bad.append((wrong[0], wrong[1] - good[1]))
            return good[1]
        return a


def _names_in(node) -> list[str]:
    return list(dict.fromkeys(n.id for n in ast.walk(node)
                              if isinstance(n, ast.Name) and n.id not in (PREV, BASE, MIN)))


def _readable(fm, model) -> bool:
    """数字与没写 % 的常量换一种读法，公式能不能对得上。"""
    pct = {c.name for c in model.constants if re.search(r"[%％]", c.raw)}
    small = {c.name: c.value for c in model.constants if abs(c.value) <= Decimal("1.5") and c.name not in pct}
    used = [n for n in _names_in(fm.tree) if n in small]
    nums = [n for n in ast.walk(fm.tree) if isinstance(n, ast.Constant) and n.value and abs(Decimal(str(n.value))) not in _HUNDREDS]
    ways = [(x, (0, 1, _HUNDREDS[abs(small[x])]) if abs(small[x]) in _HUNDREDS else (0, 1)) for x in used] + [(n, (0, 1)) for n in nums]
    for pick in itertools.islice(itertools.product(*(w for _, w in ways)), 4096):
        w = _Walk(fm, model, read=dict(zip((x for x, _ in ways), pick)))
        if not w.deg(fm.tree) and not w.bad:
            return True
    return False


def formula_issues(model) -> list[Issue]:
    """公式里百分点没除以 100、比率又除以 100。旧的乘/加分解式由代码翻译，不查。"""
    if model is None or getattr(model, "legacy", False):
        return []
    out = []
    for target, fm in ((TARGET_KEY.get(n, n), f) for n, f in model.named().items()):
        w = _Walk(fm, model)
        top = w.deg(fm.tree)
        if (w.bad or top) and _readable(fm, model):
            continue
        if w.bad and top:                    # 按「忘了除」推不回 0：换成「多除了」再推一次，推得回就按它说
            other = _Walk(fm, model, keep="hi")
            if other.deg(fm.tree) == 0:
                w, top = other, 0
        for node, d in _dedupe(w.bad + ([(fm.tree, top)] if top else [])):
            fam = "pp" if d > 0 else "ratio"
            names = _names_in(node)
            who = ([n for n in names if n in w.unit and family(w.unit[n]) in (("pp", "bp") if d > 0 else ("ratio",))]
                   or [n for n in names if n in w.unit] or names)
            piece = ast.get_source_segment(fm.src, node) or fm.text
            q = "、".join(f"「{n}」" for n in who)
            unit = w.unit.get(who[0], "") if who else ""
            is_ = f"{q}的单位是{unit}" if unit else f"{q or '这一处'}按{'百分点' if fam == 'pp' else '比率'}算"
            why = (f"{is_}（1 个百分点写 1），公式里「{piece}」没有除以 100，结果会放大 100 倍"
                   if fam == "pp" else
                   f"{is_}（1% 写 0.01），公式里「{piece}」又除以 100，结果会缩小 100 倍")
            out.append(Issue(target, why))
    return out


def _dedupe(bad: list) -> list:
    seen, out = set(), []
    for node, d in bad:
        key = tuple(_names_in(node))
        if key not in seen:
            seen.add(key)
            out.append((node, d))
    return out


# ── 方法论阶段：退回的条目 ─────────────────────────────────────────

def _code(subject: str, why: str, suggest: str, sents: tuple):
    from ir_agent.methodology_review import Verdict

    return Verdict("代码", subject, "致命", why, suggest=suggest, sentences=sents, new=not sents, origin="code")


def verdicts(model, draft: str) -> list:
    """分解式的单位问题 → 代码致命，带句号（对得上原文时）。"""
    from ir_agent import methodology as M

    if model is None or getattr(model, "legacy", False):
        return []
    at_factor: dict = {}
    at_formula: dict = {}
    for k, sent in enumerate(S.split(draft), 1):
        if (h := M._FACTOR.search(sent.text)):
            at_factor.setdefault(M._fields(h.group(1))[0], k)
        elif (h := M._FORMULA.search(sent.text)):
            lhs = h.group(1).replace("＝", "=").partition("=")[0].strip()
            at_formula.setdefault(M._FORMULA_TARGETS.get(lhs, lhs), k)
    out = []
    for f in model.factors:
        if family(f.unit) is None:
            sents = (at_factor[f.short],) if f.short in at_factor else ()
            out.append(_code(f"{f.short} 单位名称", f"因子「{f.short}」的单位写成「{f.unit}」，看不出该填 5 还是 0.05",
                             f"单位改成下列之一：{UNIT_HELP}；公式里百分点要除以 100，比率不要", sents))
    by: dict = {}
    for i in formula_issues(model):
        by.setdefault(i.target, []).append(i.why)
    for target, whys in by.items():
        sents = (at_formula[target],) if target in at_formula else ()
        out.append(_code(f"{TARGET_CN.get(target, target)}公式 单位", "；".join(whys),
                         "百分点进公式要除以 100（如「提价 / 100」），比率直接用；或改因子的单位", sents))
    return out


# ── 判断项阶段：取值与理由、重复行 ───────────────────────────────

_PCT_NUM = re.compile(r"(-?\d+(?:\.\d+)?)\s*(?:%|个?百分点|pp)", re.I)


def _row_key(name: str, model) -> str:
    """短名、完整名算同一个因子；费用率、稳态值按原名。"""
    from ir_agent import assume, opex_judg

    name = opex_judg.internal(name)
    names = {x: f.key for f in (model.factors if model is not None else []) for x in (f.short, f.label) if x}
    hit = assume.pick(name, list(names)) if names else None
    return names[hit] if hit else name.strip()


def _hundred_apart(cells: list[str], fam: str, text: str) -> tuple[str, str] | None:
    """(理由里的数, 表里的数)：恰好差 100 倍，且理由里没有另一个数与表里对得上。"""
    from ir_agent import assume

    said = [(m.group(0), abs(Decimal(m.group(1)))) for m in _PCT_NUM.finditer(assume._normalize_num(text))]
    for cell in cells:
        try:
            v = abs(assume._pct(cell))
        except assume.AssumeFailed:
            continue
        if fam == "ratio":
            v *= 100                                         # 都换成百分数再比
        if not v or any(n == v for _, n in said):
            continue
        for raw, n in said:
            if n and (n == v * 100 or v == n * 100):
                return raw, cell
    return None


def row_verdicts(draft: str, model) -> list:
    """判断项草稿：理由与取值恰好差 100 倍（写明「单位确认：…」即放行）、同一项同一年填了两次。"""
    from ir_agent import assume

    unit = {f.key: f.unit for f in (model.factors if model is not None else [])}
    label = {f.key: f.short or f.label for f in (model.factors if model is not None else [])}
    out, seen = [], {}
    cur = None                                               # 续句归上一行：理由里可能有句号
    rows: list[dict] = []
    for k, sent in enumerate(S.split(draft), 1):
        if (h := assume._LINE.search(sent.text)):
            p = assume._value_cells(h.group(1), slice(2, 5))
            ym = re.search(r"\d+", p[1]) if len(p) > 1 else None
            cur = {"k": k, "key": _row_key(p[0], model), "year": ym.group(0) if ym else "",
                   "cells": p[2:5], "text": " ".join(p[5:])} if len(p) > 5 else None
            if cur:
                rows.append(cur)
        elif (h := assume._BASE_LINE.search(sent.text)):
            p = assume._value_cells(h.group(1), slice(1, 2))
            cur = {"k": k, "key": _row_key(p[0], model), "year": "基期", "cells": p[1:2],
                   "text": " ".join(p[2:])} if len(p) > 2 else None
            if cur:
                rows.append(cur)
        elif cur is not None:
            cur["text"] += " " + sent.text
        if "\n" in sent.sep:
            cur = None
    for r in rows:
        seen.setdefault((r["key"], r["year"]), []).append(r["k"])
        fam = family(unit.get(r["key"], "")) if r["key"] in unit else None
        if fam not in ("pp", "ratio") or CONFIRM in r["text"]:
            continue
        if (hit := _hundred_apart(r["cells"], fam, r["text"])):
            name = label[r["key"]]
            out.append(_code(f"S{r['k']} 差 100 倍", f"「{name}」理由写的是「{hit[0]}」，表里填的是「{hit[1]}」，正好差 100 倍"
                             f"（单位：{unit[r['key']]}）",
                             "填错了就改取值；确实是两个不同的数，就在理由里写「单位确认：为什么两个数不同」", (r["k"],)))
    for (key, year), ks in seen.items():
        if len(ks) > 1:
            when = "基期" if year == "基期" else f"第 {year} 年" if year else "稳态"
            out.append(_code(f"{label.get(key, key)} {when} 重复", f"「{label.get(key, key)}」{when}填了 {len(ks)} 次，"
                             "代码只会用最后一行", "只留一行，其余删掉", tuple(ks)))
    return out


# ── 提示（不拦）──────────────────────────────────────────────────

BIG = Decimal("0.3")          # 忘除以 100 时动一格是 100% 上下；份额很小的因子正常也有一两成，不能算


def _last_year(model, prev: dict, revenue, margin) -> dict | None:
    """第 0 年的数：因子基期值、各业务线的起点、报表的营收与毛利率。业务线的起点算不出来时为 None。"""
    try:
        lines = year0(model, prev, base_margin=Decimal(margin)) if model.lines else prev
    except (FormulaError, KeyError, ArithmeticError):
        return None
    return {**lines, "营收": Decimal(revenue), "毛利率": Decimal(margin)}


def hints(model, cur: dict, *, prev: dict, revenue, margin) -> list[str]:
    """每个因子动一格（百分点 1、比率 0.01、其他 1%），看营收与毛利率动多少。算不动就不提示。"""
    if model is None or getattr(model, "legacy", False) or len(model.formulas) < 2:
        return []
    last = _last_year(model, prev, revenue, margin)
    if last is None:
        return []

    def run(c, before=last):
        got = one_year(model, c, before, before)
        return got["营收"], got["毛利率"]

    out = []
    try:
        r0, g0 = run(cur)
        if not r0:
            return []
        for f in model.factors:
            fam = family(f.unit)
            step = {"pp": Decimal(1), "ratio": Decimal("0.01"), "bp": Decimal(100)}.get(fam, abs(cur[f.short]) / 100)
            if not step:
                continue
            r, g = run({**cur, f.short: cur[f.short] + step})
            dr, dg = r / r0 - 1, g - g0
            if last.get(f.short) is not None and not dr and not dg:      # 只以 上期(·)/基期(·) 出现：动上一年的值
                r, g = run(cur, {**last, f.short: last[f.short] + step})
                dr, dg = r / r0 - 1, g - g0
            said = f"「{f.short}」动一格（{step.normalize():f}，{f.unit}），营收变 {dr:+.2%}、毛利率变 {dg * 100:+.2f} 个百分点"
            if max(abs(dr), abs(dg)) > BIG:
                out.append(f"{said} —— 影响过大，疑似单位写错，请核对")
            elif max(abs(dr), abs(dg)) < Decimal("1e-9"):
                out.append(f"{said} —— 这个因子不起作用")
    except (FormulaError, KeyError, ArithmeticError):
        return []
    return out


_KEY = re.compile(r"\[\[([^\]@]+)(?:@[^\]]*)?\]\]")
_CITED = re.compile(r"「([^」]{8,})」")


def shared_source_hints(model) -> list[str]:
    """两个因子的数据线索引了同一账本项或同一句原文：可能是同一件事算了两遍。"""
    by: dict = {}
    for f in (model.factors if model is not None else []):
        hint = f.source_hint or ""
        for x in dict.fromkeys(_KEY.findall(hint) + _CITED.findall(hint)):
            if x == "revenue":                    # 总营收是公共分母，引它不说明重复
                continue
            by.setdefault(x, []).append(f.short or f.label)
    return [f"「{'」「'.join(names)}」引的是同一出处（{x[:40]}），请核对是不是同一件事算了两遍"
            for x, names in by.items() if len(names) > 1]


def _same_rows(a, model, cur: dict, *, prev: dict, revenue, margin) -> list[str]:
    """两个因子每年三档取值都相同、换着动一格影响也相同 → 多半是同一件事填了两遍。"""
    vals: dict = {}
    for r in a.rows:
        if r.factor_key:
            vals.setdefault(r.factor_key, {})[r.year] = (r.bear, r.base, r.bull)
    last = _last_year(model, prev, revenue, margin)
    if last is None:
        return []

    def run(f, step):
        got = one_year(model, {**cur, f.short: cur[f.short] + step}, last, last)
        return got["营收"], got["毛利率"]

    out = []
    fs = [f for f in model.factors if any(any(v) for v in vals.get(f.key, {}).values())]
    for i, x in enumerate(fs):
        for y in fs[i + 1:]:
            if vals[x.key] != vals[y.key] or base_unit(x.unit) != base_unit(y.unit):
                continue
            step = abs(cur[x.short]) / 10 or Decimal("0.01")
            try:
                same = all(abs(p - q) <= abs(p) * Decimal("1e-9") for p, q in zip(run(x, step), run(y, step)))
            except (FormulaError, KeyError, ArithmeticError):
                continue
            if same:
                out.append(f"「{x.short}」「{y.short}」各年三档取值和影响都相同，请核对是不是同一件事填了两遍")
    return out


def assumption_hints(a) -> list[str]:
    """判断项的单位与重复提示（第③步给审核者和人看，第④步读回旧档案时也只提示，不拦）。"""
    from ir_agent import assume

    model = a._m()
    if model is None or getattr(model, "legacy", False):
        return []
    out = [i.why for i in formula_issues(model)] + shared_source_hints(model)
    try:
        vals = assume._values_for(a, assume.Case.BASE)
    except (KeyError, AttributeError):
        return out
    base = {k: v.value for k, v in a.base_values.items()}
    if not vals or any(not seq for seq in vals.values()):
        return out
    cur = {k: seq[0] for k, seq in vals.items()}
    env = dict(prev=base, revenue=a.base_revenue or 1, margin=a.base_margin if a.base_margin is not None else Decimal("0.4"))
    return out + hints(model, cur, **env) + _same_rows(a, model, cur, **env)
