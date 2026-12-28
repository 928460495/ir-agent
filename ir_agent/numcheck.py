"""数字核对器：模型写的文字里每个数字，都要能在它所引的出处里找到；写出的算式要能重算。

约定（spec 5.1，U1–U4）：
- 数字一律写阿拉伯数字；核对时保留中文数字与阿拉伯数字的互认（两千=2000、十二万亿=12）。
- 不核单位，数值照抄原文。
- **数字声明制**（spec 2026-12-07-declared-numbers）：只核**已声明**的数字 —— `⟨数值⟩` 标签里的
  （形近 `〈〉<>＜＞` 仅当括号内是「数值 + 可选单位」时算标签，圆括号永远不算）、引号「…」里的、
  算式。其余数字为**未声明**，不报问题，由 `unverified_fact` 列成「未核数字」交审核者。
  标签写坏（`⟨` 没闭合、标签里没有阿拉伯数字）报「数字标签」。`numbers()` 仍返回全部数字。
- 算式写成「（算式：<表达式>）」：每个操作数要在出处里找得到（1 与 100 豁免），
  重算后与紧挨在前的结果 x 比对，容差 |x − v| ≤ 0.5 × 10^(−d)，d 为 x 的小数位数；
  x 后紧跟 %、个百分点、pp 时，v 或 100v 任一满足即通过。
- 算式里可以写账本占位符 `[[key@期间]]`（spec 2026-12-09 ②）：重算前换成 `refs` 给的账本值，
  占位符不算「操作数找不到」；取不到值的报「算式占位符取不到值」。
- 标签体与正文用同一套豁免（占位符、资料编号、年份 / 期间等）：`⟨2025 年营收 38.2 亿⟩` 只声明 38.2。
"""

from __future__ import annotations

import ast
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction

from ir_agent import citable
from ir_agent.citation import REF_RE, _LABELS

# 增长率、百分比换算里的常数，原文不会写；计划层面的决定
FORMULA_OPERAND_EXEMPT = {"1", "100"}
# 单位换算常数（审查 2026-12-14 3.7）：10 的整数次幂（10…10¹²）不要求出处，`10^n` 整段同理；
# 末尾 `× 100%` 表示结果按百分数写。放宽的只是操作数出处，算式结果照旧要重算吻合。
_POW10_OPERAND = re.compile(r"10{1,12}")
_POW10_SPAN = re.compile(r"10\s*(?:\^|\*\*)\s*\d+")
_PCT_TAIL = re.compile(r"\s*[×*]\s*100\s*[%％]\s*$")
_MAX_POW10 = 12

_NUM = re.compile(r"\d+(?:\.\d+)?")
_SENT_ID = re.compile(r"\[S\d+\]")
_FORMULA_HEAD = re.compile(r"算式\s*[:：]")
_PRE_X = re.compile(r"(\d+(?:\.\d+)?)\s*(%|个百分点|pp)?\s*$")
# 数字标签：⟨…⟩ 任意内容；形近括号只认「数值 + 可选单位（≤4 字）」
# 形近标签只认「数值（可带千分位、小数、%‰）[– 数值] [一个空格] [≤4 字单位]」，不跨行、不含逗号顿号；
# 闭括号后紧跟数字或正负号、小数点的是比较式（`1<2>3`、`增速<5%或>10%`），`〈2024年度报告〉` 是篇名 —— 都不认（终审 I2）。
_LOOK_NUM = r"[+\-−]?\d+(?:,\d{3})*(?:\.\d+)?[%‰]?"
_LOOK_BODY = (r"(?!(?:19|20)\d{2}年)" + _LOOK_NUM + r"(?: ?[–—\-~～] ?" + _LOOK_NUM + r")?"
              r"(?: ?[\u4e00-\u9fffA-Za-z]{1,4})?")
# ⟨⟩ 只认含阿拉伯数字的：代码自己写的说明（「没加 ⟨⟩」「加 `⟨⟩` 标签」）去标签时不被吃掉（终审 M1）；
# 撰写者写的 `⟨百分之十⟩` 在 `_split` 里照样判「数字标签」。
TAG_RE = re.compile(r"⟨([^⟨⟩\n]*\d[^⟨⟩\n]*)⟩|[〈<＜] ?(" + _LOOK_BODY + r") ?[〉>＞](?![\d+\-−.])")
_QUOTE_RE = re.compile(r"「([^「」]*)」")
_BEFORE_FORMULA = re.compile(r"(?:" + TAG_RE.pattern + r")(?=\s*[（(]?\s*算式)")
_FORMULA_SPAN = re.compile(r"算式\s*[:：][^）)。；;\n]*")
_CN_RUN = re.compile(r"[零一二三四五六七八九十百千两]+")
# 标签体只豁免**期间标签**（ISO 日期、年-月、年份 + FY/H/Q/年/财年…）。不用正文 `_LABELS` 的裸年份、
# 六位证券代码、序号规则 —— 标签是撰写者主动声明的数据，`⟨2,050 人⟩`、`⟨150,000 吨⟩` 必须照核（终审 C1）。
_TAG_PERIOD = re.compile(
    r"(?:19|20)\d{2}-\d{2}-\d{2}|(?:19|20)\d{2}[-/]\d{1,2}\b"
    r"|(?:19|20)\d{2}\s*(?:FY|H[12]|Q[1-4]S?(?:-Q[1-4])?|财年度|财年|年度|年报|上半年|下半年|全年|年)")
_CN_DIGIT = {c: i for i, c in enumerate("零一二三四五六七八九")} | {"两": 2}
_CN_UNIT = {"十": 10, "百": 100, "千": 1000}


@dataclass(frozen=True)
class NumIssue:
    sentence_id: int | None
    text: str
    kind: str      # 数字找不到 / 算式操作数找不到 / 算式不等 / 算式无法解析 / 算式占位符取不到值
    detail: str


@dataclass(frozen=True)
class _Formula:
    x: str | None
    unit: str
    expr: str


def page_form(text: str) -> str:
    """只在数字比对这一步做的归一：全角→半角、去千分位逗号。
    **不改共用的 `external.norm`**（spec ②「不做」）。"""
    t = unicodedata.normalize("NFKC", text or "")
    return re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", t)


def _extract_formulas(t: str) -> tuple[str, list[_Formula]]:
    """把「x（算式：…）」整段挖掉，返回余下文字与算式列表。t 已 page_form。"""
    out: list[str] = []
    forms: list[_Formula] = []
    pos = 0
    while True:
        m = _FORMULA_HEAD.search(t, pos)
        if not m:
            out.append(t[pos:])
            break
        head = t[pos:m.start()]
        k = len(head.rstrip())
        enclosed = k > 0 and head[k - 1] == "("
        start = pos + (k - 1 if enclosed else len(head))
        depth = 1 if enclosed else 0
        i = m.end()
        while i < len(t):
            c = t[i]
            if c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
                if depth < 0 or (enclosed and depth == 0):   # 非包裹式里成对的括号是算式本身（审查 3.9）
                    break
            elif not enclosed and c in "。；;\n":
                break
            i += 1
        expr = t[m.end():i]
        end = i + 1 if (enclosed and i < len(t)) else i
        before = t[pos:start]
        px = _PRE_X.search(before)
        if px:
            before = before[:px.start()]
        out.append(before + " ")
        forms.append(_Formula(px.group(1) if px else None,
                              (px.group(2) or "") if px else "", expr.strip()))
        pos = end
    return "".join(out), forms


def _bare(text: str) -> str:
    """去掉算式、占位符、资料编号与各类豁免（年份、期间、章节、序号、证券代码等）。"""
    from ir_agent.provenance import ID_RE        # 惰性：provenance → qual_review 链不在导入期成环

    # 〔D:0e344a〕〔10-K·…〕里的 0、344、10 不是正文数字（spec 2026-12-06 出处编号）
    t, _ = _extract_formulas(page_form(ID_RE.sub(" ", text or "")))
    t = REF_RE.sub(" ", t)
    t = _SENT_ID.sub(" ", t)
    return _LABELS.sub(" ", t)


def numbers(text: str) -> list[str]:
    """正文里的全部数字（不分是否声明）：去重、保持出现顺序、已去千分位。"""
    return list(dict.fromkeys(_NUM.findall(_bare(text))))


def _tag_text(m: re.Match) -> str:
    return m.group(1) if m.group(1) is not None else m.group(2)


def strip_number_tags(text: str) -> str:
    """人读产物用：`⟨8.4%⟩` → `8.4%`（形近标签同理），其余原样。"""
    return TAG_RE.sub(_tag_text, text or "")


def _split(text: str):
    """→ (已声明数字, 未声明数字, 算式列表, 坏标签说明列表)。

    紧挨算式之前的标签与算式里的标签先去掉（算式按既有规则核，不重复核）。"""
    t = _BEFORE_FORMULA.sub(_tag_text, page_form(text or ""))
    t = _FORMULA_SPAN.sub(lambda m: strip_number_tags(m.group(0)), t)
    rest, forms = _extract_formulas(t)
    decl: list[str] = []
    bad: list[str] = []

    def take_tag(m: re.Match) -> str:
        body = _tag_text(m)
        if not _NUM.findall(page_form(body)):
            bad.append(f"标签 {m.group(0)} 里没有阿拉伯数字")
        # 标签体里的占位符、资料编号与期间标签不是声明的数据（M5，spec 2026-12-09 ②）：
        # `⟨([[a@2025FY]] - …)⟩` 里的期间、`⟨2025 年营收 38.2 亿⟩` 里的年份。数字全被豁免的标签不报「数字标签」。
        decl.extend(_tag_numbers(body))
        return " "

    rest = TAG_RE.sub(take_tag, rest)
    for m in re.finditer(r"⟨[^⟨⟩\n]*⟩", rest):
        bad.append(f"标签 {m.group(0)} 里没有阿拉伯数字")
    rest = re.sub(r"⟨[^⟨⟩\n]*⟩", " ", rest)
    if "⟨" in rest or "⟩" in rest:
        bad.append("「⟨」「⟩」没有成对出现")
        rest = rest.replace("⟨", " ").replace("⟩", " ")

    def take_quote(m: re.Match) -> str:
        decl.extend(numbers(m.group(1)))
        return " "

    rest = _QUOTE_RE.sub(take_quote, rest)
    return list(dict.fromkeys(decl)), numbers(rest), forms, bad


def _tag_numbers(body: str) -> list[str]:
    """标签体里声明的数字：去掉占位符、资料编号、句号标签与期间标签之后的全部数字（终审 C1）。"""
    from ir_agent.provenance import ID_RE        # 惰性：同 `_bare`

    t = page_form(ID_RE.sub(" ", body))
    t = _TAG_PERIOD.sub(" ", _SENT_ID.sub(" ", REF_RE.sub(" ", t)))
    return list(dict.fromkeys(_NUM.findall(t)))


def declared(text: str) -> list[str]:
    """已声明的数字（标签里、引号里），去重、按序；算式里的不在此列。"""
    return _split(text)[0]


def undeclared(text: str) -> list[str]:
    """未声明的数字（豁免之外、不在标签/引号/算式里）。"""
    return _split(text)[1]


def unverified_fact(text: str, sentence_id: int | None = None) -> str | None:
    """`S23 未核数字：1、10`；没有未声明数字时 None。"""
    nums = undeclared(text)
    if not nums:
        return None
    head = f"S{sentence_id} " if sentence_id is not None else ""
    return f"{head}未核数字：{'、'.join(nums)}"


def _cn_values(page: str) -> set[Decimal]:
    vals: set[Decimal] = set()
    for m in _CN_RUN.finditer(page):
        total = cur = 0
        for ch in m.group(0):
            if ch in _CN_DIGIT:
                cur = _CN_DIGIT[ch]
            else:
                total += (cur or 1) * _CN_UNIT[ch]
                cur = 0
        vals.add(Decimal(total + cur))     # 其后的「万」「亿」不参与计算，只比系数（U3）
    return vals


def has_number(page: str, n: str) -> bool:
    if re.search(rf"(?<![\d.]){re.escape(n)}(?!\d|\.\d)", page):
        return True
    if "." not in n and n.isdigit():
        return Decimal(n) in _cn_values(page)
    return False


# ── 算式 ──────────────────────────────────────────────

def _eval(node: ast.AST, names: Mapping[str, Fraction] | None = None) -> Fraction:
    if isinstance(node, ast.Expression):
        return _eval(node.body, names)
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return Fraction(repr(node.value))
    if isinstance(node, ast.Name) and names is not None and node.id in names:
        return names[node.id]
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        v = _eval(node.operand, names)
        return -v if isinstance(node.op, ast.USub) else v
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Pow):
        # 只认 10 的 0–12 次整数幂（单位换算）；先看结构再求值，`9^9^9` 这类不会真算
        b, e = node.left, node.right
        if (isinstance(b, ast.Constant) and type(b.value) is int and b.value == 10
                and isinstance(e, ast.Constant) and type(e.value) is int and 0 <= e.value <= _MAX_POW10):
            return Fraction(10) ** e.value
        raise ValueError("不支持的写法")
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
        a, b = _eval(node.left, names), _eval(node.right, names)
        if isinstance(node.op, ast.Add):
            return a + b
        if isinstance(node.op, ast.Sub):
            return a - b
        if isinstance(node.op, ast.Mult):
            return a * b
        return a / b
    raise ValueError("不支持的写法")


def _recompute(expr: str, names: Mapping[str, Fraction] | None = None) -> Fraction:
    s = (expr.replace("×", "*").replace("÷", "/").replace("−", "-").replace("–", "-").replace("—", "-")
         .replace("^", "**").strip())
    return _eval(ast.parse(s, mode="eval"), names)


def ref_values(text: str, ledger, as_of) -> dict[str, Decimal]:
    """本句占位符（原文）→ 账本里研究时点可见的值；账本里没有、晚于时点的跳过（spec 2026-12-09 ②）。"""
    out: dict[str, Decimal] = {}
    if ledger is None or as_of is None:
        return out
    for m in REF_RE.finditer(text or ""):
        try:
            v = Decimal(citable.lookup(ledger, m.group(2), m.group(3), as_of).value)
        except Exception:      # 账本里没有 / 未来函数：占位符本身的合法性不归这里管
            continue
        if v.is_finite():      # NaN / 无穷不能参与重算，当取不到（终审 M2）
            out[m.group(0)] = v
    return out


def _close(x: str, v: Fraction) -> bool:
    d = len(x.split(".")[1]) if "." in x else 0
    return abs(abs(Fraction(x)) - abs(v)) <= Fraction(1, 2 * 10 ** d)


def _check_formula(f: _Formula, pages: list[str], sid: int | None,
                   refs: Mapping[str, Decimal] | None = None) -> list[NumIssue]:
    raw = f"算式：{f.expr}"
    # 账本占位符换成名字 _r0、_r1…，按 refs 的值重算；占位符里的期间不当操作数（spec 2026-12-09 ②）
    names: dict[str, Fraction] = {}
    missing: list[str] = []
    slots: dict[str, str] = {}

    def slot(m: re.Match) -> str:
        ref = m.group(0)
        if ref not in slots:
            slots[ref] = f"_r{len(slots)}"
            if refs is not None and ref in refs and Decimal(refs[ref]).is_finite():
                names[slots[ref]] = Fraction(str(refs[ref]))
            else:
                missing.append(ref)
        return f" {slots[ref]} "

    src = f.expr
    pct = bool(m_pct := _PCT_TAIL.search(src))
    if pct:
        src = src[:m_pct.start()]                # 末尾 × 100%：结果按百分数写，比对时乘 100
    expr = REF_RE.sub(slot, src)
    if missing:
        return [NumIssue(sid, raw, "算式占位符取不到值",
                         f"占位符 {r} 在账本里取不到研究时点可见的值") for r in missing]
    try:
        v = _recompute(expr, names)
    except (SyntaxError, ValueError, ZeroDivisionError, RecursionError) as e:
        return [NumIssue(sid, raw, "算式无法解析", f"解析不了：{e.__class__.__name__}")]
    ops = list(dict.fromkeys(_NUM.findall(_POW10_SPAN.sub(" ", REF_RE.sub(" ", src)))))
    miss = [o for o in ops if o not in FORMULA_OPERAND_EXEMPT and not _POW10_OPERAND.fullmatch(o)
            and not any(has_number(p, o) for p in pages)]
    if miss:
        return [NumIssue(sid, raw, "算式操作数找不到",
                         f"操作数 {o} 在所引出处里找不到") for o in miss]
    if not slots and not [o for o in ops if o not in FORMULA_OPERAND_EXEMPT
                          and not _POW10_OPERAND.fullmatch(o)]:
        # 只有 1、100、10 的整数次幂：结果等于凭空写（终审 I1）
        return [NumIssue(sid, raw, "算式操作数找不到",
                         "算式里没有一个有出处的操作数（只有 1、100、10 的整数次幂），"
                         "要挂占位符或写出原文里的数")]
    if f.x is None:
        return []
    ok = (_close(f.x, v * 100) if pct
          else _close(f.x, v) or (f.unit != "" and _close(f.x, v * 100)))
    if ok:
        return []
    return [NumIssue(sid, raw, "算式不等",
                     f"写的结果 {f.x}{f.unit}，重算得 {float(v):.6g}")]


def check(text: str, sources: list[str], *, sentence_id: int | None = None,
          strict: bool = False, refs: Mapping[str, Decimal] | None = None) -> list[NumIssue]:
    """只核已声明的数字与算式；未声明的数字不在这里报（见 `unverified_fact`）。

    `refs`：本句占位符 → 账本值（`ref_values`），给算式里的占位符重算用。

    `strict=True`：未声明的数字也照核 —— 给格式本身就是数据位的字段用（方法论 `常量:` 的数值
    与出处、`因子:` 的数据线索），那里没有「序号、等级」之类的非数据数字要放过。"""
    pages = [page_form(s) for s in sources]
    decl, undecl, forms, bad = _split(text)
    if strict:
        decl = list(dict.fromkeys(decl + undecl))
    issues = [NumIssue(sentence_id, b, "数字标签", f"数字标签写坏：{b}") for b in bad]
    issues += [NumIssue(sentence_id, n, "数字找不到", f"数字 {n} 在所引出处里找不到")
               for n in decl
               if not any(has_number(p, n) for p in pages)]
    for f in forms:
        issues += _check_formula(f, pages, sentence_id, refs)
    return issues
