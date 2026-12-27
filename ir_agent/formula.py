"""分解式公式化 —— 模型写公式，代码求值。

**为什么从「乘/加」两种形状改成公式**（2026-10-14，spec
`docs/design/2026-10-14-formula-decomposition-design.md`）。旧的分解式
只有两种形状：营收 = Π(1+变化率) − 1、毛利率 = 基期 + Σpp/100。形状之外的一切
（单位、分母在哪、是不是营收量级）都靠 `drivers` 里的字面闸门去近似，生益科技
第二次调用被「本司市占率（占全行业规模，非公司内部占比）同比增速」里一个带「非」
的「占比」挡了三次。公式化把「怎么合成」交给提出分解式的模型、由裁决者审，代码
只管**能不能算**。

**本模块只做两件事，都不是内容判断**：
1. 静态校验：公式能否解析、只用了白名单写法、引用的名字都已声明
   （`FormulaInvalid`）；
2. 逐年推演：把取值代进去算出营收水平/增速与毛利率（`FormulaError`：除以零、
   缺取值）。

**模式二选一**（用户决定 8）：同一家公司只能「变化」或「水平」。变化模式下
因子填每年的变化，第 0 年的营收、毛利率取账本；水平模式下因子填每年的水平，
第 0 年的营收、毛利率用基期因子值代入公式算出 —— 出货量×单价未必等于报表营收，
分子分母必须同口径。

**`上期(x)` 与 `基期(x)`**：前者取上一年，后者取第 0 年。旧毛利率加法链的 pp 是
**相对基期的累计值**（`assume._factor_head` 提示词明文），翻译成
`基期(毛利率) + (…)/100`，不是 `上期`。

**分业务线**（2026-12-27）。上面的写法只有公司一层的营收与毛利率，汽车与储能、覆铜板与
PCB 只能揉成一条式子。`FormulaModel.lines` 让每条业务线有自己的营收公式和毛利率公式，写成
`营收_汽车`、`毛利率_汽车`；公司合计由代码相加、按收入加权，模型不写。某条线用「变化」还是
「水平」写法由它自己的公式决定：读了 上期(…)/基期(…) 的，第 0 年取申报的基期数；没读的，
第 0 年由基期因子值代入算出，再与申报数对账。申报的基期可以是 0（还没有收入的业务）。

**`min(a, b)`**：取较小的一个，用来写「销量不能超过产能」。没有 max 和条件判断。
"""

from __future__ import annotations

import ast
import keyword
import re
import unicodedata
from dataclasses import dataclass, field, replace
from decimal import Decimal, DivisionByZero, InvalidOperation

TARGETS = {"营收": "revenue", "毛利率": "gross_margin"}
TARGET_CN = {v: k for k, v in TARGETS.items()}
BY_LINE = "分业务线"
MODES = ("变化", "水平", BY_LINE)
PREV, BASE, MIN = "上期", "基期", "min"
RESERVED = frozenset(TARGETS) | {PREV, BASE, MIN}
LINE_REV, LINE_GM = "营收_", "毛利率_"          # 业务线的营收、毛利率在公式里的名字：前缀 + 业务线名


class FormulaInvalid(Exception):
    """公式写法本身算不了 —— 解析不了、用了白名单外的写法、名字未声明。"""


class FormulaError(Exception):
    """公式写法没问题，但代入取值后算不下去 —— 除以零、缺某年取值。"""


# 模型常写的全角/数学符号。只换写法，不改含义。
_SYMBOLS = str.maketrans({"×": "*", "÷": "/", "（": "(", "）": ")",
                          "−": "-", "＋": "+", "－": "-", "＊": "*", "／": "/", "，": ","})


def _normalize(src: str) -> str:
    return src.translate(_SYMBOLS).strip()


def valid_name(name: str) -> bool:
    """短名、常量名的合法性：能当标识符、不撞保留字。

    「不得含运算符、括号、空格」（spec 一）由 `isidentifier` 一并保证。`营收_…`、`毛利率_…`
    留给业务线。"""
    return (bool(name) and name.isidentifier() and name not in RESERVED
            and not name.startswith((LINE_REV, LINE_GM)) and not keyword.iskeyword(name))


@dataclass(frozen=True)
class Formula:
    """一条已校验的公式。`target` 为 revenue / gross_margin，业务线的为 `营收_汽车` 这样的名字。"""

    target: str
    text: str                 # 右边原文（给人看）
    tree: ast.expr = field(compare=False, repr=False)
    src: str = field(compare=False, repr=False, default="")   # 规范化后的右边

    def names(self) -> set[str]:
        """引用到的全部名字（含 上期/基期 的参数）。"""
        out: set[str] = set()
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Name) and node.id not in (PREV, BASE, MIN):
                out.add(node.id)
        return out

    def lagged(self) -> set[tuple[str, str]]:
        """`(上期|基期, 名字)` 的全部出现。"""
        out: set[tuple[str, str]] = set()
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Call) and node.func.id != MIN:
                out.add((node.func.id, node.args[0].id))
        return out

    def tokens(self) -> list[tuple[str, str]]:
        """给工作簿的记号序列，**全括号**以免依赖 Excel 的运算优先级。

        记号：("num", "100") / ("name", 短名或常量名) / ("prev", 名字) /
        ("base", 名字) / ("op", "+-*/") / ("lp", "(") / ("rp", ")") / ("fn", "MIN") / ("sep", ",")。
        `ashare-dcf` 只把记号换成单元格引用，**不做解析** —— 解析只在这里一处。
        """
        out: list[tuple[str, str]] = []
        _emit(self.tree, self.src, out)
        return out


def _emit(node, src: str, out: list) -> None:
    if isinstance(node, ast.BinOp):
        out.append(("lp", "("))
        _emit(node.left, src, out)
        out.append(("op", _OPS[type(node.op)]))
        _emit(node.right, src, out)
        out.append(("rp", ")"))
    elif isinstance(node, ast.UnaryOp):
        out += [("lp", "("), ("op", "-")]
        _emit(node.operand, src, out)
        out.append(("rp", ")"))
    elif isinstance(node, ast.Constant):
        out.append(("num", str(_num(node, src))))
    elif isinstance(node, ast.Name):
        out.append(("name", node.id))
    elif node.func.id == MIN:
        out += [("fn", "MIN"), ("lp", "(")]
        for i, a in enumerate(node.args):
            if i:
                out.append(("sep", ","))
            _emit(a, src, out)
        out.append(("rp", ")"))
    else:                                                    # ast.Call
        kind = "prev" if node.func.id == PREV else "base"
        out.append((kind, node.args[0].id))


_OPS = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*", ast.Div: "/"}


def _num(node: ast.Constant, src: str) -> Decimal:
    """数字按**源码原文**转 Decimal —— 经 float 会把 0.035 变成 0.0350000000…01。"""
    seg = ast.get_source_segment(src, node)
    return Decimal(seg if seg is not None else str(node.value))


def parse_formula(rhs: str, target: str, declared: set[str],
                  lines: "tuple[str, ...] | list[str]" = (), done: "set[str] | frozenset[str]" = frozenset()) -> Formula:
    """把公式右边解析成 `Formula`。`declared` 是已声明的因子短名与常量名。

    白名单：加减乘除、负号、括号、数字、已声明的名字、只带一个名字参数的
    `上期(…)` / `基期(…)`、`min(…)`。目标名（营收、毛利率）只能出现在 上期/基期 里 ——
    裸写本年的目标是循环定义。

    `lines`：全部业务线的营收、毛利率名字，都可以写在 上期/基期 里；`done` 是其中本年已经先算
    出来的，只有它们可以裸写（按声明顺序算，写了还没算的就是循环）。
    """
    src = _normalize(rhs)
    if not src:
        raise FormulaInvalid(f"{TARGET_CN.get(target, target)}的公式右边是空的")
    try:
        tree = ast.parse(src, mode="eval").body
    except SyntaxError as e:
        raise FormulaInvalid(
            f"{TARGET_CN.get(target, target)}的公式解析不了：{rhs!r}"
            f"（{e.msg}）") from e
    lagged = {id(n.args[0]) for n in ast.walk(tree)
              if isinstance(n, ast.Call) and n.args and _fn(n) in (PREV, BASE)}
    for node in ast.walk(tree):
        _check_node(node, src, target, declared, rhs, lagged, frozenset(lines), done)
    return Formula(target=target, text=rhs.strip(), tree=tree, src=src)


def _fn(node: ast.Call) -> str:
    return node.func.id if isinstance(node.func, ast.Name) else ""


def _check_node(node, src, target, declared, rhs, lagged, lines, done) -> None:
    where = ast.get_source_segment(src, node) or ""
    cn = TARGET_CN.get(target, target)
    if isinstance(node, (ast.BinOp, ast.UnaryOp)):
        if isinstance(node, ast.BinOp) and type(node.op) not in _OPS:
            raise FormulaInvalid(f"{cn}的公式里「{where}」用了加减乘除以外的运算")
        if isinstance(node, ast.UnaryOp) and not isinstance(node.op, ast.USub):
            raise FormulaInvalid(f"{cn}的公式里「{where}」用了负号以外的一元运算")
    elif isinstance(node, (ast.operator, ast.unaryop, ast.Load)):
        pass
    elif isinstance(node, ast.Constant):
        if not isinstance(node.value, (int, float)) or isinstance(node.value, bool):
            raise FormulaInvalid(f"{cn}的公式里「{where}」不是数字")
    elif isinstance(node, ast.Call):
        fn = _fn(node)
        if fn == MIN:
            if len(node.args) < 2 or node.keywords:
                raise FormulaInvalid(f"{cn}的公式里「{where}」：min(…) 至少要有两项，用逗号隔开")
            return
        if fn not in (PREV, BASE):
            raise FormulaInvalid(
                f"{cn}的公式里「{where}」调用了函数 —— 只允许 上期(…)、基期(…) 与 min(…, …)，"
                "不提供 max 和条件")
        if (len(node.args) != 1 or node.keywords
                or not isinstance(node.args[0], ast.Name)):
            raise FormulaInvalid(f"{cn}的公式里「{where}」：{fn}(…) 只能带一个名字")
        arg = node.args[0].id
        if arg not in declared and arg not in TARGETS and arg not in lines:
            raise FormulaInvalid(f"{cn}的公式里「{where}」引用了未声明的名字「{arg}」")
    elif isinstance(node, ast.Name):
        if node.id in (PREV, BASE, MIN) or id(node) in lagged:
            return                                   # 作为 Call.func 出现，或已在上面查过
        if node.id in TARGETS:
            raise FormulaInvalid(
                f"{cn}的公式里裸写了「{node.id}」—— 目标只能出现在 上期(…)/"
                "基期(…) 里，裸写本年的目标是循环定义")
        if node.id in lines and node.id not in done:
            raise FormulaInvalid(
                f"{cn}的公式里裸写了「{node.id}」，但它这时还没算出来 —— 业务线按声明顺序逐条算，"
                "先营收后毛利率；要用后面的，写 上期(…)")
        if node.id not in declared and node.id not in lines:
            raise FormulaInvalid(f"{cn}的公式里引用了未声明的名字「{node.id}」"
                                 f"（公式：{rhs.strip()}）")
    else:
        raise FormulaInvalid(f"{cn}的公式里「{where}」是白名单之外的写法")


def parse_constant(raw: str) -> Decimal:
    """常量取值：「78%」→ 0.78，「0.78」「58.2」原样。"""
    t = unicodedata.normalize("NFKC", raw).strip().replace(",", "")
    try:
        if t.endswith("%"):
            return Decimal(t[:-1]) / 100
        return Decimal(t)
    except InvalidOperation as e:
        raise FormulaInvalid(f"常量取值不是数字：{raw!r}") from e


# 出处里带这些词的常量算「未核实」（用户 2026-11-23 选折中方案：不阻断，门② 单列、门③ 附敏感度）。
# 不判致命：年报分产品表不在资料里时，逼模型给实数只会换来编造的出处 —— 比老实写「估计值」更糟。
UNVERIFIED_RE = re.compile(r"估计|估算|待重算|未核实|未经核实")
# 门③ 敏感度：常量上下浮动的幅度
SENS_PCT = Decimal("0.2")


def unverified_constants(model) -> list:
    """分解式里出处写「估计值」一类的常量。`model` 可以是 `FormulaModel` 或带 `.model` 的预研结果。"""
    if model is None:
        return []
    m = getattr(model, "model", model)
    return [c for c in (getattr(m, "constants", None) or []) if UNVERIFIED_RE.search(c.source or "")]


def unverified_lines(model) -> list[str]:
    """门② 待核清单的「未核实常量」行（门③ 判断项清单另有带敏感度的表）。"""
    return [f"- ⚠ 未核实常量：{c.name} = {c.value}（{c.source}）—— 门③ 判断项清单附 ±20% 敏感度"
            for c in unverified_constants(model)]


@dataclass(frozen=True)
class Constant:
    name: str
    value: Decimal
    source: str
    raw: str = field(default="", compare=False, repr=False)     # 原来的写法：带 % 的一定是比率（单位检查用）


@dataclass(frozen=True)
class Line:
    """一条业务线。金额与公司营收同一单位；`base_margin` 为 None 表示公司没披露这条线的毛利率。"""

    name: str
    base_revenue: Decimal
    base_margin: Decimal | None
    source: str
    revenue: Formula
    margin: Formula | None = None

    @property
    def rev(self) -> str:
        return LINE_REV + self.name

    @property
    def gm(self) -> str:
        return LINE_GM + self.name


@dataclass(frozen=True)
class Venture:
    """已经在花钱、还没有像样收入的业务。不进公式、不进主估值，单独估（见 `ventures`）。"""

    name: str
    spend: str                # 钱花在哪
    why: str                  # 为什么现在没有收入，或收入太小
    source: str


def build_lines(decls: list, formulas: dict[str, str], declared: set[str]) -> list[Line]:
    """`decls`：[(名字, 基期营收, 基期毛利率或 None, 出处)]；`formulas`：{`营收_汽车`: 公式右边}。

    按声明顺序校验：一条线可以引用前面已经算完的线，也可以在毛利率公式里引用自己的营收。"""
    names = [x for n, *_ in decls for x in (LINE_REV + n, LINE_GM + n)]
    for n, *_ in decls:
        if not n.isidentifier() and not (LINE_REV + n).isidentifier():
            raise FormulaInvalid(f"业务线名「{n}」不合法 —— 不能含运算符、括号、空格")
    if len(set(names)) != len(names):
        raise FormulaInvalid("业务线重名")
    if stray := [k for k in formulas if k not in names]:
        raise FormulaInvalid(f"「{'」「'.join(stray)}」的公式没有对应的「业务线:」声明")
    out, done = [], set()
    for n, rev0, gm0, source in decls:
        if LINE_REV + n not in formulas:
            raise FormulaInvalid(f"业务线「{n}」缺营收公式（公式: {LINE_REV}{n} = …）")
        rf = parse_formula(formulas[LINE_REV + n], LINE_REV + n, declared, names, frozenset(done))
        done.add(LINE_REV + n)
        gf = None
        if LINE_GM + n in formulas:
            gf = parse_formula(formulas[LINE_GM + n], LINE_GM + n, declared, names, frozenset(done))
            done.add(LINE_GM + n)
        out.append(Line(n, rev0, gm0, source, rf, gf))
    have = [x.margin is not None for x in out]
    if any(have) and not all(have):
        lack = "、".join(x.name for x in out if x.margin is None)
        raise FormulaInvalid(f"有的业务线写了毛利率公式，{lack} 没写 —— 要么每条线都写，要么都不写、只写公司合计的毛利率公式")
    return out


def total_formulas(lines: list[Line], margin: str = "", declared: "set[str] | frozenset[str]" = frozenset()) -> dict[str, Formula]:
    """公司合计：营收各线相加；毛利率按收入加权，各线没有毛利率时用 `margin`（公司一层的公式）。"""
    names = [x for ln in lines for x in ((ln.rev, ln.gm) if ln.margin else (ln.rev,))]
    total = " + ".join(ln.rev for ln in lines)
    if all(ln.margin for ln in lines):
        if margin:
            raise FormulaInvalid("各业务线已有毛利率公式，公司毛利率由代码按收入加权，不要再写「毛利率 = …」")
        margin = "(" + " + ".join(f"{ln.rev} * {ln.gm}" for ln in lines) + f") / ({total})"
    if not margin:
        raise FormulaInvalid("缺少毛利率公式 —— 每条业务线各写一条，或只写公司合计的一条")
    return {t: parse_formula(rhs, t, set(declared), names, frozenset(names))
            for t, rhs in (("revenue", total), ("gross_margin", margin))}


@dataclass
class FormulaModel:
    """一家公司的分解式：模式、因子、常量、两条公式；分业务线时另有 `lines`，两条公式是代码写的合计。

    `factors` 的元素是 `drivers.Factor`（带 `short`）。`legacy=True` 表示由旧的
    乘/加分解式翻译而来（`from_decomps`）——读回旧文件时用，行为与旧引擎逐位相同。
    """

    mode: str
    factors: list
    constants: list[Constant] = field(default_factory=list)
    formulas: dict[str, Formula] = field(default_factory=dict)
    legacy: bool = False
    history: tuple = ()          # `历史:` 行原文（第二批第 1 项）；怎么读见 `backtest`
    hay: str = field(default="", repr=False, compare=False)    # 核对历史行原文用的资料；不落盘
    lines: list[Line] = field(default_factory=list)            # 业务线，按计算顺序
    ventures: list[Venture] = field(default_factory=list)      # 单独估值的新业务

    def factor(self, short: str):
        return next((f for f in self.factors if f.short == short), None)

    def const(self, name: str) -> Constant | None:
        return next((c for c in self.constants if c.name == name), None)

    @property
    def base_computed(self) -> bool:
        """第 0 年的营收由公式算出（水平、分业务线），不是直接取报表 —— 要与报表对账。"""
        return self.mode != "变化"

    def named(self) -> dict[str, Formula]:
        """{公式的名字: 公式}，按计算顺序：各业务线的营收、毛利率，最后是公司合计。"""
        out = {}
        for ln in self.lines:
            out[ln.rev] = ln.revenue
            if ln.margin:
                out[ln.gm] = ln.margin
        return out | {TARGET_CN[t]: self.formulas[t] for t in ("revenue", "gross_margin") if t in self.formulas}

    def reach(self, name: str) -> set[str]:
        """算出 `name`（营收、毛利率或某条业务线）要用到的全部因子与常量名，含经由业务线引用的。"""
        got, todo, forms = set(), [name], self.named()
        seen: set[str] = set()
        while todo:
            fm = forms.get(todo.pop())
            if fm is None or fm.target in seen:
                continue
            seen.add(fm.target)
            used = fm.names() | {n for _, n in fm.lagged()}
            got |= {n for n in used if n not in forms}
            todo += [n for n in used if n in forms and n not in TARGETS]
        return got

    def factors_of(self, target: str) -> list:
        """某条公式引用到的因子，按声明顺序。"""
        used = self.reach(TARGET_CN.get(target, target))
        return [f for f in self.factors if f.short in used]

    def needs_base(self) -> list:
        """需要第 0 年取值的因子：水平模式下公式引用到的全部因子；变化模式下
        公式里出现 上期(因子)/基期(因子) 的。分业务线时逐条公式看：没读 上期/基期 的按水平，读了的按变化。"""
        need: set[str] = set()
        for fm in self.named().values():
            if self.mode == "水平" or (self.mode == BY_LINE and not fm.lagged()):
                need |= {n for n in fm.names() if self.factor(n) is not None}
            need |= {n for _, n in fm.lagged() if self.factor(n) is not None}
        return [f for f in self.factors if f.short in need]

    def explain(self) -> list[str]:
        """给人看的全部公式，一条一行。"""
        out = [f"{n} = {fm.text}" for ln in self.lines for n, fm in ((ln.rev, ln.revenue), (ln.gm, ln.margin)) if fm]
        return out + [self.describe(t) for t in ("revenue", "gross_margin") if t in self.formulas]

    def describe(self, target: str) -> str:
        fm = self.formulas.get(target)
        return f"{TARGET_CN[target]} = {fm.text}" if fm else ""

    def written(self) -> list[str]:
        """由提出者写的公式。分业务线时公司合计是代码写的，不在里面（各线没有毛利率时，公司毛利率那条仍是）。"""
        if not self.lines:
            return [self.describe(t) for t in ("revenue", "gross_margin") if t in self.formulas]
        return self.explain()[:-2] + ([] if self.lines[0].margin else [self.describe("gross_margin")])

    def validate(self) -> None:
        """能不能算：模式合法、两条公式都有、名字合法且不重复。"""
        if self.mode not in MODES:
            raise FormulaInvalid(f"模式只能是「变化」「水平」或「{BY_LINE}」，得到 {self.mode!r}")
        if (self.mode == BY_LINE) != bool(self.lines):
            raise FormulaInvalid(f"「模式: {BY_LINE}」与「业务线:」要一起写" if self.lines else
                                 f"模式写了「{BY_LINE}」，但没有一条「业务线:」")
        missing = [cn for cn, t in TARGETS.items() if t not in self.formulas]
        if missing:
            raise FormulaInvalid(f"缺少 {'、'.join(missing)} 的公式 —— 两条都要给")
        seen: set[str] = set()
        for n in [f.short for f in self.factors] + [c.name for c in self.constants]:
            if not valid_name(n):
                raise FormulaInvalid(
                    f"名字「{n}」不合法 —— 短名与常量名不能含运算符、括号、空格，"
                    f"不能以数字开头，不能是 {'、'.join(sorted(RESERVED))}")
            if n in seen:
                raise FormulaInvalid(f"名字「{n}」重复声明")
            seen.add(n)


@dataclass(frozen=True)
class Path:
    """一档的推演结果。`revenue` 是营收水平（第 1..N 年），`growth` 是营收增速，
    `margin` 是毛利率水平。`revenue0`/`margin0` 是第 0 年。"""

    revenue0: Decimal
    margin0: Decimal
    revenue: list
    growth: list
    margin: list
    lines: dict = field(default_factory=dict)     # {业务线名: {"revenue": [第 0..N 年], "margin": [第 0..N 年，没有公式为 None]}}


def _eval(node, src, cur, prev, base, consts, where) -> Decimal:
    if isinstance(node, ast.BinOp):
        a = _eval(node.left, src, cur, prev, base, consts, where)
        b = _eval(node.right, src, cur, prev, base, consts, where)
        try:
            if isinstance(node.op, ast.Add):
                return a + b
            if isinstance(node.op, ast.Sub):
                return a - b
            if isinstance(node.op, ast.Mult):
                return a * b
            return a / b
        except (DivisionByZero, InvalidOperation, ZeroDivisionError) as e:
            raise FormulaError(f"{where}：「{ast.get_source_segment(src, node)}」"
                               "除以零") from e
    if isinstance(node, ast.UnaryOp):
        return -_eval(node.operand, src, cur, prev, base, consts, where)
    if isinstance(node, ast.Constant):
        return _num(node, src)
    if isinstance(node, ast.Call) and node.func.id == MIN:
        return min(_eval(a, src, cur, prev, base, consts, where) for a in node.args)
    if isinstance(node, ast.Call):
        name = node.args[0].id
        table, what = (prev, "上期") if node.func.id == PREV else (base, "基期")
        if table is None or name not in table or table[name] is None:
            raise FormulaError(f"{where}：取不到 {what}({name})")
        return table[name]
    name = node.id
    if name in consts:
        return consts[name]
    if name not in cur or cur[name] is None:
        raise FormulaError(f"{where}：缺「{name}」的取值")
    return cur[name]


def evaluate(fm: Formula, cur: dict, prev: dict | None, base: dict | None,
             consts: dict, where: str = "") -> Decimal:
    return _eval(fm.tree, fm.src, cur, prev, base, consts,
                 where or TARGET_CN.get(fm.target, fm.target))


def year0(model: FormulaModel, base_factors: dict, base_revenue: Decimal | None = None,
          base_margin: Decimal | None = None) -> dict:
    """第 0 年全部的数：{因子短名…, 营收_X…, 毛利率_X…, "营收", "毛利率"}。没有哪条公式，那一项就是 None。"""
    consts = {c.name: c.value for c in model.constants}
    got = dict(base_factors)

    def start(fm: Formula, name: str, given):
        if model.mode == "变化" or (model.mode == BY_LINE and fm.lagged()):
            if given is None:
                raise FormulaError(f"第 0 年{name}：公式读了 上期/基期，需要一个基期数，没有给")
            return Decimal(given)
        return evaluate(fm, got, None, got, consts, f"第 0 年{name}")

    for ln in model.lines:
        got[ln.rev] = start(ln.revenue, ln.rev, ln.base_revenue)
        if ln.margin:
            got[ln.gm] = start(ln.margin, ln.gm, ln.base_margin)
    rev_f, gm_f = model.formulas.get("revenue"), model.formulas.get("gross_margin")
    if model.mode == "变化" and ((rev_f and base_revenue is None) or (gm_f and base_margin is None)):
        raise FormulaError("变化模式需要第 0 年的营收与毛利率（账本），没有给")
    if model.mode == "变化":
        got["营收"] = Decimal(base_revenue) if base_revenue is not None else None
        got["毛利率"] = Decimal(base_margin) if base_margin is not None else None
    else:
        got["营收"] = start(rev_f, "营收", None) if rev_f else None
        got["毛利率"] = start(gm_f, "毛利率", base_margin) if gm_f else None
    return got


def one_year(model: FormulaModel, cur: dict, prev: dict, base: dict, consts: dict | None = None, label: str = "") -> dict:
    """算一年：先各业务线，再公司合计。返回 `cur` 加上算出来的各项。"""
    consts = {c.name: c.value for c in model.constants} if consts is None else consts
    got = dict(cur)
    for name, fm in model.named().items():
        got[name] = evaluate(fm, got, prev, base, consts, f"{label}{name}")
    return got


def chains_revenue(model: FormulaModel) -> bool:
    """营收公式读不读 `上期(营收)`（读，才有「首年锚定后从哪个水平接着走」的问题）。"""
    f = model.formulas.get("revenue")
    return f is not None and ("prev", "营收") in [tuple(t) for t in f.tokens()]


def simulate(model: FormulaModel, values: dict[str, list], *,
             base_factors: dict | None = None,
             base_revenue: Decimal | None = None,
             base_margin: Decimal | None = None,
             anchor_y1: Decimal | None = None,
             anchor_g1: Decimal | None = None) -> Path:
    """一档的逐年推演。`values[短名]` 是第 1..N 年的取值（已按单位换算）。

    第 0 年：变化模式取 `base_revenue`/`base_margin`（账本）；水平模式用
    `base_factors` 代入公式算出（口径不混用）。

    `anchor_y1`（首年锚定后的第 1 年毛利率，三档相同）给定时，第 2 年起：`上期(毛利率)`
    取锚定值；`基期(毛利率)` 平移为 `基期 + (锚定值 − 第 1 年公式值)` —— 与旧
    `assume.margin_bases` 的平移逐位一致（spec「写计划时的补充」2）。第 1 年的
    合成值本身不被锚定替换（工作簿另行锚定覆盖）。

    `anchor_g1`（首年锚定后的营收增速）给定且营收公式读 `上期(营收)` 时，第 2 年的 `上期(营收)` 与增速
    分母取 `基期营收 × (1 + 锚定增速)`：公式里有绝对金额因子（如「中国增量」）时，除以锚定前的合成营收
    会算错它的贡献（NVDA-1221）。纯乘法链不受影响；水平模式各年水平独立算出，不换。

    **有哪条公式就算哪条。** 新写法两条都必须给（`FormulaModel.validate`），但由
    旧文件翻译来的分解式可能只分解了一项 —— 与改动前的 `synthesize` 一致，缺的
    那项返回空列表。
    """
    consts = {c.name: c.value for c in model.constants}
    years = max((len(v) for v in values.values()), default=0)
    rev_f, gm_f = model.formulas.get("revenue"), model.formulas.get("gross_margin")
    base = year0(model, dict(base_factors or {}), base_revenue, base_margin)
    r0, m0 = base["营收"], base["毛利率"]
    prev = dict(base)
    revenue, growth, margin = [], [], []
    lines = {ln.name: {"revenue": [base[ln.rev]], "margin": [base.get(ln.gm)]} for ln in model.lines}
    for t in range(1, years + 1):
        cur = {}
        for short, seq in values.items():
            if len(seq) < t:
                raise FormulaError(f"缺「{short}」第 {t} 年的取值")
            cur[short] = seq[t - 1]
        got = one_year(model, cur, prev, base, consts, f"第 {t} 年")
        r, m = got.get("营收"), got.get("毛利率")
        if rev_f:
            if prev["营收"] == 0:
                raise FormulaError(f"第 {t} 年：上一年营收为零，增速算不出来")
            growth.append(r / prev["营收"] - 1)
            revenue.append(r)
        if gm_f:
            margin.append(m)
        for ln in model.lines:
            lines[ln.name]["revenue"].append(got[ln.rev])
            lines[ln.name]["margin"].append(got.get(ln.gm))
        prev = {**got, "营收": r, "毛利率": m}
        if t == 1 and anchor_y1 is not None and gm_f:
            prev["毛利率"] = Decimal(anchor_y1)
            base = dict(base)
            base["毛利率"] = m0 + (Decimal(anchor_y1) - m)
        if t == 1 and anchor_g1 is not None and chains_revenue(model):
            prev["营收"] = r0 * (1 + Decimal(anchor_g1))
    return Path(revenue0=r0, margin0=m0, revenue=revenue, growth=growth,
                margin=margin, lines=lines)


def flat_factors(xs) -> list:
    """分解式列表 / `FormulaModel` / 因子列表 → 因子列表（按 key 去重、保序）。

    旧调用方传 `decompositions`（每条带 `.factors`），新调用方传 `FormulaModel`；
    水平模式下同一个因子被两条公式共用，迭代时要去重。assume、gaps、
    methodology 共用这一份，不各写一套。"""
    if xs is None:
        return []
    if isinstance(xs, FormulaModel):
        xs = xs.factors
    out: list = []
    seen: set[str] = set()
    for x in xs:
        for f in (getattr(x, "factors", None) or [x]):
            if f.key not in seen:
                seen.add(f.key)
                out.append(f)
    return out


def as_model(decomps) -> "FormulaModel | None":
    """`decomps` 参数的三种形态归一：None/[]（两标量）、旧分解式列表、FormulaModel。"""
    if isinstance(decomps, FormulaModel):
        return decomps
    return from_decomps(list(decomps)) if decomps else None


# ── 旧格式翻译 ────────────────────────────────────────────────────

_STRIP = re.compile(r"[^\w]")


def short_from_label(label: str, taken: set[str]) -> str:
    """由完整名生成短名：去括号、标点、空格；以数字开头加「f」；撞了加序号。"""
    s = _STRIP.sub("", unicodedata.normalize("NFKC", label)) or "因子"
    if s[0].isdigit():
        s = "f" + s
    if not valid_name(s):
        s = "因子" + s
    out, i = s, 2
    while out in taken or not valid_name(out):
        out, i = f"{s}{i}", i + 1
    taken.add(out)
    return out


def from_decomps(decomps: list) -> FormulaModel:
    """旧的乘/加分解式 → 变化模式公式。**结果与旧 `drivers.compose` 逐位相同。**

    乘 → `营收 = 上期(营收) × (1+A) × (1+B)…`（增速 = Π(1+r) − 1）；
    加 → `毛利率 = 基期(毛利率) + (A + B…)/100`（旧加法链 pp 是相对基期累计值）。
    """
    from ir_agent.drivers import Op

    taken: set[str] = set()
    factors, formulas = [], {}
    for d in decomps:
        shorts = []
        for f in d.factors:
            s = f.short if getattr(f, "short", "") else short_from_label(f.label, taken)
            taken.add(s)
            factors.append(replace(f, short=s))
            shorts.append(s)
        if d.op is Op.MULTIPLY:
            rhs = "上期(营收)" + "".join(f"*(1+{s})" for s in shorts)
        else:
            rhs = "基期(毛利率)+(" + "+".join(shorts) + ")/100"
        declared = set(shorts)
        formulas[d.target] = parse_formula(rhs, d.target, declared)
    return FormulaModel(mode="变化", factors=factors, formulas=formulas,
                        legacy=True)
