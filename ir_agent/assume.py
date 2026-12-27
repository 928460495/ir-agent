"""AI 填写 DCF 的判断项 —— 分析结论落到估值参数上。

**只填判断项，不碰校准项。** ashare-dcf 的假设分两类:

  · **校准项**（周转天数、折旧率、税率、β、Kd……）由 calibrate
    从历史财务数据算出。那些不是判断，是对历史的度量 —— AI 去动它们
    只会把已经算对的东西改坏。**费用率例外**（2026-11-16 起是判断项，见
    `opex_judg`）：近 3 年均值会抹掉经营杠杆，PLTR 营业利润率因此从 31.6% 退回 19%。
  · **判断项**（逐年营收增速、逐年毛利率）是 ashare-dcf 自己标成黄底、
    并写明「三档初始同值，必须自行复核并拉开」的两项。它们**只能靠判断**，
    而判断正是前面那一整套分析的产出。

这个边界是这个模块存在的全部理由: 把宏观、行业、战略、可比的结论，
落到这两项上，并留下可核验的依据。

**三档必须拉开。** 模板默认 Bull=Base=Bear，那等于没有情景。拉不开的
情景分析只是把同一个数抄三遍。

**依据要指向分析结论，不是指向历史。** 「取近三年 CAGR」不是理由 ——
calibrate 已经这么算过了，AI 若只是复述它，这一步就没有发生。有价值的
是「行业增速 X 而本司份额在丢，因此基准取低于行业」这类能追溯到第 3、
第 4 节的链条。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from enum import Enum

from ir_agent import formula as _formula, gaps
from ir_agent.basis import Basis, BasisKind, InvalidBasis, validate
from ir_agent.formula import (chains_revenue, FormulaError, FormulaInvalid, FormulaModel,
                              as_model, evaluate, flat_factors, from_decomps,
                              parse_formula, simulate, Constant as _Constant,
                              parse_constant)
from ir_agent.drivers import (Decomposition, DecompositionInvalid, Factor, Op,
                              check_search_term,
                              TARGET_LABEL, Residual, check_dimensions, compose,
                              reconcile)
from ir_agent.gaps import FactorData
from ir_agent.ledger import FactLedger, LookAheadError
from ir_agent.lineparse import keyed, pick
from ir_agent.operators.ratios import annual_periods
from ir_agent.sources.external import norm


class AssumeFailed(Exception):
    """假设不可核验或自相矛盾 —— 拒绝交给建模。

    `raw` 带着最后一次的**完整**模型输出（没有的话是空串）。消息里只放
    得下末 400 字，而因子模式一次要输出几十行，故障往往在中段——只看
    尾巴等于让每一次排查都变成靠数字形状猜。调用方拿到它应落盘。
    """

    def __init__(self, *args, raw: str = ""):
        super().__init__(*args)
        self.raw = raw


class Case(str, Enum):
    BULL = "乐观"
    BASE = "中性"
    BEAR = "悲观"


# 可填的判断项。**与 ashare-dcf 标为黄底的两项一一对应** ——
# 多填一项就是在动它已经算对的校准值。
DRIVERS = {"营收增速": "growth", "毛利率": "gm"}

_LINE = keyed("假设")
_QUOTE = re.compile(r"[「\"'“](.+?)[」”\"']", re.DOTALL)
_REF = re.compile(r"\[\[[^\]]+\]\]")
_NUM = re.compile(r"-?\d+(?:\.\d+)?%?")
# 水平模式（或公式用到 上期/基期(因子) 时）因子第 0 年的取值，AI 在门③ 补填。
_BASE_LINE = keyed("基期")
# 按百分比填的单位：必须带 %。pp 不带 %；其他单位（万吨、元…）按原数、不带 %。
_PCT_UNITS = frozenset({"变化率", "%", "百分比"})


def _normalize_num(raw: str) -> str:
    """`_pct` 与它的单位守卫必须共用同一套规范化，见 `_pct_token`。

    M1：全角/数学减号 U+2212（−）不是 ASCII 连字符，_NUM 认不出来，
    会把整个负号丢掉再匹配出一个正数——设计文档全文用的就是这个字符，
    模型很可能照抄，符号被悄悄翻转。规范化之后再匹配。
    I1：全角百分号（％）同理不是 ASCII %，_NUM 认不出来，会把 % 整个
    丢掉、按裸数处理——裸数对变化率因子是灾难性的（0.5% 写成 "0.5％"
    会被当成 0.5 = 50%）。全角百分号信息无损，直接规范化成 ASCII。
    I-a（final-fix-D）：数字与 % 之间若有空白（"0.5 %"），_NUM 要求
    % 紧贴数字，空白会让匹配止步于数字本身、% 被整段丢弃——"0.5 %"
    因此被当成裸数 0.5（=50%）吞下，是 I1 单位守卫本该挡住却没挡住
    的同一类致命错误，只是多了一个空格。收紧数字与 % 之间的空白后
    再匹配。
    """
    t = raw.replace(",", "").replace("−", "-").replace("％", "%")
    return re.sub(r"(\d)\s+%", r"\1%", t)


def _pct_token(raw: str) -> str | None:
    """规范化后，`_pct` 实际会解析出的那个数字 token（含它自己的 %，
    若有）。单位守卫必须复用这个 token 来判断"这个字面量到底有没有
    带 %"，不能自己去查整段字符串里有没有 % 字符。

    I-a 实测复现：字面量 "2026年+5%" 整段确实含有 %，但 `_NUM.search`
    实际抓到的第一个数字是它前面的 "2026"（后面跟着"年"，不是紧贴
    %），`_pct` 用的就是这个不带 % 的 token，取到的值是 2026 而不是
    0.05。若守卫只查"字符串里有没有 %"，会因为字符串末尾那个不相干
    的 "%" 而放行，两处判据不一致，等于形同虚设。
    """
    m = _NUM.search(_normalize_num(raw))
    return m.group(0) if m else None


def _pct(raw: str) -> Decimal:
    t = _pct_token(raw)
    if t is None:
        raise AssumeFailed(f"取值不可解析：{raw!r}")
    try:
        v = Decimal(t.rstrip("%"))
    except InvalidOperation as e:
        raise AssumeFailed(f"取值不可解析：{raw!r}") from e
    return v / 100 if t.endswith("%") else v


@dataclass
class Row:
    """一个判断项在某一年、三档下的取值。"""

    driver: str                 # growth | gm
    year: int                   # 1 起
    bull: Decimal
    base: Decimal
    bear: Decimal
    bases: list[Basis] = field(default_factory=list)
    # 第 6 字段里除引文/占位符之外的那段话 —— **这才是理由本身**。
    # 此前只抽占位符、把散文丢掉，于是待核实清单上只剩一串数字和一串
    # key，人要判断「这个增速为什么是 3%」却无从判起。
    note: str = ""
    # 分解模式下这一行对应哪个因子。空串表示旧的两标量模式 ——
    # 预研失败时的降级路径，必须保留。
    factor_key: str = ""
    # 偏离多空平衡点时的说明。**代码不判定**（子项目三）—— 偏离是否成立由
    # 判断项审核者 [平衡点] 条目判断。它的作用是让「无视辩论」和「有理由地
    # 偏离」在产物上长得不一样：没有它的话，判断项中性档 18%（平衡点 12%）
    # 这件事，无论是模型看到了因子细节而上调、还是模型压根没读辩论，产物上
    # 完全一样。同构的实测案例：判断项被锚定覆盖（批准 19.12% → 实际用
    # −1.58%）之所以能被人看见，唯一原因是代码专门为它生成了一行说明。
    deviation: str = ""
    # 因子模式的取舍（放宽因子依据审核）：真实实跑（600584，9 因子×5 年×3 档=45
    # 行）显示逐字闸门约拦下一半产出，卡点几乎都是模型对正文的**概括**而非**捏造**。
    # spec 5.7（2026-12）起引文不要求逐字：逐字找不到不算问题，`basis.validate` 只在
    # **出处不存在**时返回问题。非空时记下具体原因，`describe()` 用它显著标注
    # （标签文字仍是历史写法「依据未能逐字核验」，实际含义已是出处不存在），
    # `check()` 不因此 raise，由审核者判断。
    # **不进 to_json/from_json**——它是 check() 每次重新核验时的派生
    # 结果，不是模型输出或人的决定，跨阶段没有持久化的必要，第二阶段
    # `run_valuation` 重跑 check() 会重新算出同样的标记。
    basis_unverified: str = ""
    # 门③ 标记（用户决定 A，2026-10-13）：依据引的是因子联网结论、而那条结论
    # 有数字在引用文章里找不到出处 / 引用的文章代码打不开。**可以作依据，但
    # 这一行必须带着标记** —— 与 `basis_unverified` 同一处理：派生结果，不进
    # to_json；第二阶段没有 factor_data，算出来恒为空，行为不变。
    basis_flag: str = ""
    # 三档的原文（悲观、中性、乐观）。给审核者「原文 → 读作」并排看（子项目三：
    # 0.0547 与「5.47 个百分点」就是这样对出来的）。派生量，不进 JSON。
    raw: tuple = ()


# 比率（账本存小数）填进下列单位的因子时的倍数（推迟次要 #6：千分比 / 基点此前按原值填）
# 键一律小写，查表前把单位转小写（2026-12-18 H：BP / PP 此前按原值填）
_RATIO_SCALE = {"pp": 100, "%": 100, "％": 100, "百分比": 100, "百分点": 100, "个百分点": 100,
                "‰": 1000, "千分比": 1000, "千分点": 1000, "基点": 10000, "bp": 10000, "bps": 10000,
                "万分比": 10000, "万分点": 10000, "‱": 10000}
_PP_UNITS = frozenset(k for k, v in _RATIO_SCALE.items() if v == 100)


# 单位 = 数量词前缀 + 余下部分（审查 2026-12-14 3.1）。ADBE-1213：账本美元原值 5,864,000,000 填进
# 「百万美元」因子没换算，基期营收放大百万倍，首年合成营收增速 −100%；行业规模（单位「元」、币种为空）
# 挂到「亿元」因子上同样会放大 1 亿倍。换算看单位本身，不看币种字段有没有填。
_PREFIX = (("十亿", 10 ** 9), ("千万", 10 ** 7), ("百万", 10 ** 6), ("十万", 10 ** 5),
           ("亿", 10 ** 8), ("万", 10 ** 4), ("千", 10 ** 3), ("百", 100), ("十", 10))
_UNIT_ALIAS = {"CNY": "元", "USD": "美元", "人民币": "元", "RMB": "元", "HKD": "港元"}
_MONEY_BASE = {"元": "CNY", "美元": "USD", "港元": "HKD"}


def _money_of(base: str) -> str | None:
    """余下部分是金额（含单价「元/吨」的分子）时返回币种，否则 None（终审 2026-12-15 I1）。"""
    head = base.split("/", 1)[0]
    return _MONEY_BASE.get(_UNIT_ALIAS.get(head, head))


def _split_unit(unit: str) -> tuple[Decimal, str]:
    """单位 → (数量词倍数, 余下部分)：「十亿美元」→ (10⁹, 美元)，「万元/吨」→ (10⁴, 元/吨)。
    百分比、百分点、千分比之类整词不拆（「百分比」不是「百 + 分比」）。"""
    u = _UNIT_ALIAS.get((unit or "").strip(), (unit or "").strip())
    if u.lower() in _RATIO_SCALE or u[:2] in ("百分", "千分", "万分"):
        return Decimal(1), u
    for word, scale in _PREFIX:
        if u == word:                            # 单写数量词（「万」「亿」）：余下部分为空（终审 I2）
            return Decimal(scale), ""
        if u.startswith(word):
            rest = _UNIT_ALIAS.get(u[len(word):], u[len(word):])
            return Decimal(scale), rest
    return Decimal(1), u


def _as_unit(fact, unit: str) -> Decimal | None:
    """账本原值换算成因子声明的单位；换不了返回 None，交 AI 补填并给依据。**唯一的换算处**
    （阶段② 试算、账本声明展示、阶段③④ 基期填充都经 `ledger_base` 调它）。

    - 比率：账本存小数（稼动率 0.85），因子声明 % / pp 时填百分数 85（中国巨石 2026-10-18：
      不换算，第 0 年到第 1 年凭空跳 100 倍）；声明「变化率」等小数口径的原样取；填金额或带数量词的
      因子（亿元、万吨）返回 None。
    - 其余拆成「数量词前缀 + 余下部分」：余下部分相同 → 按前缀倍数换算（美元→百万美元、
      吨→万吨、元/吨→万元/吨）；金额还要核币种。
    - 余下部分不同：任一边是金额或带数量词 → None（不猜量级）；两边都是不带数量词的非金额
      单位（x 与 倍）→ 原值。
    """
    if fact.unit == "ratio":
        if (u := (unit or "").strip().lower()) in _RATIO_SCALE:
            return fact.value * _RATIO_SCALE[u]
        u_scale, u_base = _split_unit(unit)
        if u_scale != 1 or _money_of(u_base):
            return None                  # 比率填金额 / 带数量词的因子：量级无从谈起，交 AI（2026-12-15 M3）
        return fact.value
    f_scale, f_base = _split_unit(fact.unit)
    u_scale, u_base = _split_unit(unit)
    if f_base == u_base:
        cur = _money_of(f_base)
        if cur and getattr(fact, "currency", None) and fact.currency != cur:
            return None
        return fact.value * f_scale / u_scale
    if f_base in _MONEY_BASE or u_base in _MONEY_BASE or f_scale != 1 or u_scale != 1:
        return None
    return fact.value


@dataclass
class BaseValue:
    """一个因子第 0 年的取值。`source`：「账本」（数据线索里 `[[key]]` 声明且
    账本有上年值，代码取）或「AI」（门③ 由 AI 补填并给依据）。"""

    value: Decimal
    bases: list = field(default_factory=list)
    note: str = ""
    source: str = "AI"
    basis_unverified: str = ""


def _decomp_to_dict(d: Decomposition) -> dict:
    return {"target": d.target, "op": d.op.value,
            "factors": [{"key": f.key, "label": f.label, "unit": f.unit,
                        "source_hint": f.source_hint,
                        "search_term": f.search_term} for f in d.factors]}


def _decomp_from_dict(d: dict) -> Decomposition:
    op = next(o for o in Op if o.value == d["op"])
    factors = [Factor(key=f["key"], label=f["label"], unit=f["unit"],
                      source_hint=f.get("source_hint", ""),
                      search_term=f.get("search_term", ""))
               for f in d["factors"]]
    for f in factors:                  # 旧格式读回：检索词长度仍由代码查
        check_search_term(f)
    return Decomposition(target=d["target"], op=op, factors=factors)


def to_json(a: "AssumptionSet", **extra) -> dict:
    """待核实清单落盘。**连依据一起存** —— 只存数值的话，第二阶段读回来
    的假设一律「未提供任何依据」，会被自己的门挡住。

    同时记下 AI 的原始取值: 人改过之后，原来的依据未必还支撑新数字，
    那件事必须被看见而不是悄悄放行。

    **分解模式下分解式与每行的 `factor_key` 必须一起存下来。** 漏掉它们
    不会立刻报错 —— 第二阶段照样能读出一个 AssumptionSet，只是因子分解
    悄悄消失，这正是本模块要防的「静默出错」。

    **schema 2（2026-10-14 公式化）**：公式化的分解式存进 `model`（模式、因子、
    常量、两条公式），因子第 0 年取值存进 `base_values`。旧的乘/加分解式仍存
    `decomps`，读回时翻译成公式（`formula.from_decomps`）。
    """
    m = a.model
    out = {"schema": 2, "labels": a.labels,
           "decomps": [_decomp_to_dict(d) for d in a.decomps],
           "rows": [{"driver": r.driver, "year": r.year,
                     "bear": str(r.bear), "base": str(r.base),
                     "bull": str(r.bull), "note": r.note,
                     "factor_key": r.factor_key,
                     "bases": [b.to_dict() for b in r.bases],
                     "proposed": {"bear": str(r.bear), "base": str(r.base),
                                  "bull": str(r.bull)}}
                    for r in a.rows],
           **extra}
    if m is not None and not m.legacy:
        out["model"] = _model_to_dict(m)
    if a.market:
        from ir_agent import opex_judg as OJ
        out["market"] = a.market
        out["opex_rows"] = [OJ.row_to_dict(r) for r in a.opex_rows]
        out["steady_rows"] = [OJ.row_to_dict(r) for r in a.steady_rows]
    if a.ideas:                                        # 只展示的未成形业务（value_checks）
        out["ideas"] = a.ideas
    if a.rates:                                        # 折现率各数（只读）与人给股权成本的加减（rate_card）
        from ir_agent import rate_card as RC
        out[RC.KEY] = a.rates
        out[RC.ADJ] = RC.dump(a.ke_adj, a.ke_why)
    if a.base_values:
        out["base_values"] = {
            k: {"value": str(v.value), "bases": [b.to_dict() for b in v.bases],
                "note": v.note, "source": v.source}
            for k, v in a.base_values.items()}
    if a.anchor_explain:
        out["anchor_explain"] = a.anchor_explain       # 可选键，schema 版本不变
    if a.disclosed:                                    # 公司已公布事项与逐条对照（网站的对照表用）
        out["disclosed"] = {**a.disclosed, "rows": a.disclosed_rows}
        out["gap_reasons"] = a.gap_reasons
    if a.handoff:                                      # 前面分析交接过来的结论与逐条回应（人可改 handoff_replies）
        out["handoff"] = {**a.handoff, "rows": a.handoff_rows}
        out["handoff_replies"] = a.handoff_replies
    if a.moat:                                         # 护城河判断、多年证据与对照提示（只提示，人不用改）
        out["moat"] = {**a.moat, "hints": a.moat_hints}
    return out


def _model_to_dict(m: FormulaModel) -> dict:
    return {"mode": m.mode,
            "factors": [{"key": f.key, "label": f.label, "unit": f.unit,
                         "source_hint": f.source_hint,
                         "search_term": f.search_term, "short": f.short}
                        for f in m.factors],
            "constants": [{"name": c.name, "value": str(c.value),
                           "source": c.source} for c in m.constants],
            "formulas": {t: fm.text for t, fm in m.formulas.items()},
            "history": list(m.history),
            **({"lines": [{"name": x.name, "base_revenue": str(x.base_revenue),
                           "base_margin": None if x.base_margin is None else str(x.base_margin), "source": x.source,
                           "revenue": x.revenue.text, "gross_margin": x.margin.text if x.margin else ""}
                          for x in m.lines]} if m.lines else {}),
            **({"ventures": [{"name": v.name, "spend": v.spend, "why": v.why, "source": v.source}
                             for v in m.ventures]} if m.ventures else {})}


def _model_from_dict(d: dict) -> FormulaModel:
    """读回公式化分解式。**构造即校验**：人手改坏的公式在这里给一句看得懂的
    话（「请重跑第一阶段」），不让第二阶段崩成 traceback。"""
    factors = [Factor(key=f["key"], label=f["label"], unit=f["unit"],
                      source_hint=f.get("source_hint", ""),
                      search_term=f.get("search_term", ""), short=f["short"])
               for f in d.get("factors") or []]
    consts = [_Constant(c["name"], Decimal(c["value"]), c.get("source", ""))
              for c in d.get("constants") or []]
    declared = {f.short for f in factors} | {c.name for c in consts}
    try:
        saved, texts = d.get("lines") or [], d.get("formulas") or {}
        lines = _formula.build_lines(
            [(x["name"], Decimal(x["base_revenue"]), None if x.get("base_margin") is None else Decimal(x["base_margin"]),
              x.get("source", "")) for x in saved],
            {pre + x["name"]: x[key] for x in saved
             for pre, key in ((_formula.LINE_REV, "revenue"), (_formula.LINE_GM, "gross_margin")) if x.get(key)}, declared)
        # 分业务线时公司合计由代码写，不读存下来的那两条；各线没有毛利率时，公司毛利率那条是人写的
        formulas = (_formula.total_formulas(lines, "" if lines[0].margin else texts.get("gross_margin", ""), declared) if lines
                    else {t: parse_formula(txt, t, declared) for t, txt in texts.items()})
        m = FormulaModel(
            mode=d.get("mode", ""), factors=factors, constants=consts, formulas=formulas,
            history=tuple(str(x) for x in d.get("history") or ()), lines=lines,
            ventures=[_formula.Venture(v["name"], v.get("spend", ""), v.get("why", ""), v.get("source", ""))
                      for v in d.get("ventures") or []])
        m.validate()
    except FormulaInvalid as e:
        raise AssumeFailed(f"判断项里的分解式已不合法：{e}　——请重跑第一阶段，"
                           "重新预研分解式后再填判断项。") from e
    return m


def from_json(d: dict, code: str = "") -> tuple["AssumptionSet", list[str]]:
    """读回，并报出人改过哪些值。旧格式（没有 `model`）的乘/加分解式照旧读回。"""
    decomps = [_decomp_from_dict(x) for x in (d.get("decomps") or [])]
    model = _model_from_dict(d["model"]) if d.get("model") else None
    a = AssumptionSet(code=code or d.get("code", ""),
                      labels=d.get("labels") or [], decomps=decomps,
                      model=model)
    for k, v in (d.get("base_values") or {}).items():
        a.base_values[k] = BaseValue(
            value=Decimal(v["value"]),
            bases=[Basis.from_dict(b) for b in (v.get("bases") or [])],
            note=v.get("note", ""), source=v.get("source", "AI"))
    edits: list[str] = []
    for x in d.get("rows") or []:
        r = Row(driver=x["driver"], year=int(x["year"]),
                bear=Decimal(x["bear"]), base=Decimal(x["base"]),
                bull=Decimal(x["bull"]), note=x.get("note", ""),
                factor_key=x.get("factor_key", ""),
                bases=[Basis.from_dict(b) for b in (x.get("bases") or [])])
        a.rows.append(r)
        p = x.get("proposed") or {}
        for case in ("bear", "base", "bull"):
            if case in p and Decimal(p[case]) != getattr(r, case):
                cn = _row_label(r, a._m() or decomps)
                edits.append(
                    f"{cn} 第{r.year}年 {case}：模型给 {p[case]}，"
                    f"核实后改为 {getattr(r, case)}")
    if d.get("market"):
        from ir_agent import opex_judg as OJ
        a.market = d["market"]
        a.opex_rows = [OJ.row_from_dict(x, edits) for x in d.get("opex_rows") or []]
        a.steady_rows = [OJ.row_from_dict(x, edits) for x in d.get("steady_rows") or []]
    a.anchor_explain = str(d.get("anchor_explain") or "")
    from ir_agent import disclosed as DI
    if d.get("disclosed") and (bad := DI.wrong(d["disclosed"])):
        raise AssumeFailed(f"disclosed 这一块读不回：{bad}")
    if d.get("gap_reasons") and not isinstance(d["gap_reasons"], dict):
        raise AssumeFailed('gap_reasons 应写成 {"D1": "理由"}')
    a.disclosed = {k: v for k, v in (d.get("disclosed") or {}).items() if k != "rows"}
    a.disclosed_rows = list((d.get("disclosed") or {}).get("rows") or [])
    a.gap_reasons = {k: str(v).strip() for k, v in (d.get("gap_reasons") or {}).items() if str(v or "").strip()}
    from ir_agent import handoff as H
    if d.get("handoff") and (bad := H.wrong(d["handoff"])):
        raise AssumeFailed(f"handoff 这一块读不回：{bad}")
    if d.get(H.KEY) and (bad := H.wrong_replies(d[H.KEY])):
        raise AssumeFailed(bad)
    a.handoff = {k: v for k, v in (d.get("handoff") or {}).items() if k != "rows"}
    a.handoff_rows = list((d.get("handoff") or {}).get("rows") or [])
    a.handoff_replies = H.clean_replies(d.get(H.KEY))
    from ir_agent import moat_evidence as ME
    if d.get("moat") and (bad := ME.wrong(d["moat"])):
        raise AssumeFailed(f"moat 这一块读不回：{bad}")
    a.moat = {k: v for k, v in (d.get("moat") or {}).items() if k != "hints"}
    a.moat_hints = list((d.get("moat") or {}).get("hints") or [])
    from ir_agent import value_checks as VC
    a.ideas = VC.clean(d.get(VC.KEY))
    from ir_agent import rate_card as RC
    a.rates = d.get(RC.KEY) if isinstance(d.get(RC.KEY), dict) else {}
    a.ke_adj, a.ke_why, bad = RC.clean(d.get(RC.ADJ))
    if bad:
        raise AssumeFailed(bad)
    if a.ke_adj:
        edits.append(f"股权成本加减 {a.ke_adj:+.2%}：{a.ke_why}")
    return a, edits


def _row_label(r: "Row", decomps) -> str:
    """人改过的值要报得出名字。分解模式下 `r.driver` 是 revenue/
    gross_margin，不是因子本身 —— 要报的是具体改了哪个因子（否则改了
    「产能」和改了「单价」在提示里会长得一模一样，都写成同一个笼统的
    目标名）。`decomps` 可以是旧分解式列表，也可以是 `FormulaModel`。"""
    if r.factor_key:
        for f in flat_factors(decomps):
            if f.key == r.factor_key:
                return f.label
        return r.factor_key
    return "营收增速" if r.driver == "growth" else "毛利率"


@dataclass
class AssumptionSet:
    code: str
    labels: list[str]                       # 预测期年标签
    rows: list[Row] = field(default_factory=list)
    rationale: str = ""
    # 以下三项只在按因子分解模式下有内容 —— 两标量降级模式留空即可。
    decomps: list = field(default_factory=list)          # 本轮用的分解式
    factor_data: dict = field(default_factory=dict)      # 因子采集结果（Task 6）
    # 历史回算残差，报告用，**不是通过/不通过的判据** ——
    # Π(1+r) 永远不会正好等于实际增速，拿它做硬校验只会逼出假精度。
    # {target: {"residuals": [Residual], "no_history": [因子标签,...]}}
    residuals: dict = field(default_factory=dict)
    # 因子模式下合成毛利率要用的基期水平（决速于 decide() 传入的
    # base_margin）——describe() 展示「合成结果」要用同一个数，
    # 不能自己另算一个，否则清单上显示的数和实际建模用的数就会分叉。
    base_margin: Decimal | None = None
    # 锚定开启时毛利率的按档、按年基期（`margin_bases`）。派生量，不进 JSON：
    # 第一阶段由 check() 按锚定输入算出，给清单展示用；第二阶段由 apply_to
    # 按当时的 calibrate 结果重算，给工作簿用——两处用的是同一个函数。
    margin_bases: dict | None = None
    # 增速路径的算术后果（`implied_scale`）。派生量，不进 JSON —— 由 check()
    # 算出并挂在这里，`describe()` 原样印在清单顶部。**算的人和显示的人用
    # 同一个对象**，否则清单上的数和校验用的数会分叉。
    implied: object = None
    # 代码读数、计算、核对的事实（`Facts`），由 check() 挂上。派生量，不进 JSON。
    facts: object = None
    unit_hints: list = field(default_factory=list)      # 单位与重复的提示（unit_checks，不进 JSON）
    # 公式化后的分解式（`formula.FormulaModel`）。新写法直接给；旧的 `decomps`
    # 由 `_m()` 惰性翻译。**合成、清单、落盘一律经它。**
    model: object = None
    # 因子第 0 年的取值 {短名: BaseValue}（水平模式，或公式用到 上期/基期(因子)）。
    base_values: dict = field(default_factory=dict)
    # 第 0 年营收（亿元，与工作簿同口径）。旧的乘法链与尺度无关，缺省按 1。
    base_revenue: Decimal | None = None
    # 方法论审核遗留（子项目二）：预研阶段审核者判为提醒/待采集的条目，或
    # 「人工修改后未经审核」。派生量，不进 JSON —— 第三次调用从 drivers_review.json 读。
    method_review: list = field(default_factory=list)
    # 代码读数时发现的问题（读不出、单位写法、依据写法、重复行……）。**只是事实，
    # 不驳回**，交给判断项审核者（子项目三）。派生量，不进 JSON。
    read_notes: list = field(default_factory=list)
    # 判断项审核结论（`methodology_review.ReviewResult`，子项目三）。派生量，不进
    # JSON —— 落盘在 assumptions_review.json。
    judge_review: object = None
    # 终审记录（`final_review.Record`，2026-12-22）。派生量，不进 JSON —— 落盘在 终审记录_判断项.md。
    final: object = None
    # 判断项审核的各轮记录（`assume_review.Round`），写 assumptions_rounds.md 用。
    judge_rounds: list = field(default_factory=list)
    # 费用率分项与稳态值（`opex_judg`，2026-11-16）。market 为 "us"/"cn"；空表示旧文件、没有这两块。
    market: str = ""
    opex_rows: list = field(default_factory=list)
    steady_rows: list = field(default_factory=list)
    # 首年锚定值 (营收增速, 毛利率)（spec 2026-11-17-year1-anchor）。首年已有季报、算得出锚定时
    # 非空：三档首年一律取它，清单、审核事实、judg 与模型同一个数。派生量，不进 JSON ——
    # 第③步由 check() 按 anchor 算，第④步由 apply_to 按当时的 cal 再算（同源 anchored_year1）。
    anchor_y1: tuple | None = None
    # 公司近三年实际税率（A 股，终值税率的检查用）。派生量，不进 JSON。
    normal_tax: float | None = None
    # 分解模式：首年因子按真实判断填，合成与锚定值对不上时填写者写的「锚定说明」（#3，2026-12-02）。
    # 代码把偏差连同这句交审核者，不要求因子凑出锚定值。
    anchor_explain: str = ""
    # 公司已公布事项（`disclosed`，第二批第 2 项）、「差异: 编号 | 理由」、逐条对照（派生量，check() 重算）
    disclosed: dict = field(default_factory=dict)
    gap_reasons: dict = field(default_factory=dict)
    disclosed_rows: list = field(default_factory=list)
    # 三份定性稿交接过来的结论（`handoff`，第三批第 2 项）、「回应:」行、逐条对照（派生量，check() 重算）
    handoff: dict = field(default_factory=dict)
    handoff_replies: dict = field(default_factory=dict)
    handoff_rows: list = field(default_factory=list)
    # 护城河判断、多年证据与历史极值（`moat_evidence`，第三批第 6 项）、对照提示（派生量，check() 重算）
    moat: dict = field(default_factory=dict)
    moat_hints: list = field(default_factory=list)
    ideas: list = field(default_factory=list)           # 未成形业务，只展示不进估值（`value_checks`，进 JSON）
    rates: dict = field(default_factory=dict)           # 折现率各数，签字时要确认（`rate_card`，进 JSON，只读）
    ke_adj: float = 0.0                                 # 人给股权成本的加减与理由（进 JSON，可改）
    ke_why: str = ""

    def _m(self) -> FormulaModel | None:
        if self.model is None and self.decomps:
            self.model = from_decomps(list(self.decomps))
        return self.model

    def constant_sensitivity(self) -> list[tuple]:
        """未核实常量的 ±`SENS_PCT` 敏感度：[(常量, 营收增速最大变动, 毛利率最大变动)]，按中性档
        逐年合成结果比（小数；算不出为 None）。常量经公式进入第 2 年起的判断项，裸数字审计抓不到
        它 —— 批准人要知道哪几个没核实、各自影响多大，影响大的先查（茅台实跑 2026-11-22）。"""
        from dataclasses import replace

        from ir_agent.formula import SENS_PCT, unverified_constants

        m = self._m()
        if m is None or m.legacy:
            return []
        targets = unverified_constants(m)
        if not targets:
            return []
        try:
            base = _simulate(self, Case.BASE, self.base_margin)
        except AssumeFailed:
            return [(c, None, None) for c in targets]
        out = []
        for c in targets:
            dg = dm = Decimal(0)
            try:
                for k in (1 + SENS_PCT, 1 - SENS_PCT):
                    consts = [replace(x, value=x.value * k) if x.name == c.name else x
                              for x in m.constants]
                    p = _simulate(self, Case.BASE, self.base_margin, model=replace(m, constants=consts))
                    dg = max([dg, *(abs(x - y) for x, y in zip(p.growth, base.growth))])
                    dm = max([dm, *(abs(x - y) for x, y in zip(p.margin, base.margin))])
            except AssumeFailed:
                out.append((c, None, None))
                continue
            out.append((c, dg, dm))
        return out

    def margin_rebased(self) -> bool:
        """第 2 年起毛利率的基期是否**真的**被锚定平移：`margin_bases` 非空，且毛利率
        公式读 上期/基期(毛利率)。水平模式的毛利率公式不读它，平移不起作用——此时
        不能对人说「第 2 年起基期已换成锚定后的首年水平」（牧原股份 2026-10-18）。"""
        if not self.margin_bases:
            return False
        m = self._m()
        if m is None or "gross_margin" not in m.formulas:
            return False
        return "毛利率" in {n for _, n in m.formulas["gross_margin"].lagged()}

    def path(self, driver: str, case: Case) -> list[Decimal]:
        got = sorted((r for r in self.rows if r.driver == driver),
                     key=lambda r: r.year)
        return [getattr(r, {Case.BULL: "bull", Case.BASE: "base",
                            Case.BEAR: "bear"}[case]) for r in got]

    def describe(self) -> str:
        """给人看的核实清单。**这是人工批准的对象，必须一眼看全。**

        分解模式（`self.decomps` 非空）与两标量模式的渲染完全不同——
        分解模式下 `Row.driver` 记的是分解目标（revenue/gross_margin），
        永远匹配不上 `DRIVERS` 里的 growth/gm 两个旧键，按旧逻辑渲染会
        让清单整页空白（C1：人工批准的核心关卡变成一张只有标题的空页）。
        """
        lines = [f"DCF 判断项（{self.code}）—— 需人工核实后方可建模", ""]
        if self.implied is not None:
            # **增速路径的算术后果，印在最前面。** 批准人看到的是三档数值
            # 和理由，而「中性档 71.75%」这种数看不出荒谬 —— 换算成「隐含
            # 市占率 39.2%，而当前前五名合计 47.13%」就看得出。生益科技
            # 实测: 那条路径过了单位检查、三表勾稽、140 格复算、每股价值
            # 量级对账与人工门，没有一道闸门把假设换算成它的后果。
            lines += [f"📐 **算术后果**：{self.implied.describe()}", ""]
        if (sens := self.constant_sensitivity()):
            def _pp(x):
                return "算不出" if x is None else f"±{x * 100:.2f}pp"
            lines += ["🔎 **未核实常量**（出处写的是估计值，未按年报核实。表中是该常量上下浮动 20% 时，"
                      "中性档逐年合成结果的最大变动 —— 变动大的先核实，改值请改 drivers.md 后重跑 --brief）：", "",
                      "| 常量 | 取值 | 出处 | 营收增速 | 毛利率 |", "| --- | --- | --- | --- | --- |"]
            lines += [f"| {c.name} | {c.value} | {c.source} | {_pp(dg)} | {_pp(dm)} |" for c, dg, dm in sens]
            lines.append("")
        if self.method_review:
            lines += ["🧭 **方法论审核遗留**（预研阶段审核者判为提醒/待采集的条目）：", ""]
            lines += list(self.method_review) + [""]
        if self.judge_review is not None:
            # 判断项审核（子项目三）：提醒与待采集印在三档数值之前 —— 批准人要
            # 先知道「哪几条已经被审核者质疑过」。
            from ir_agent.assume_review import review_markdown
            lines += review_markdown(self.judge_review, self.final)
        if self.final is not None:
            from ir_agent import final_review as FR
            lines += [f"🔎 **{FR.summary_line(self.final)}**", ""]
            if items := FR.item_lines(self.final):
                lines += items + [""]
        if self.disclosed:
            from ir_agent import disclosed as DI
            lines += ["📣 " + x if i == 0 else x for i, x in enumerate(DI.lines(self.disclosed, self.disclosed_rows))] + [""]
        if self.handoff:
            from ir_agent import handoff as H
            lines += H.lines(self.handoff, self.handoff_rows) + [""]
        if self.moat:
            from ir_agent import moat_evidence as ME
            lines += ME.lines(self.moat, self.moat_hints) + [""]
        if self.rates:
            from ir_agent import rate_card as RC
            lines += RC.lines(self.rates, self.ke_adj, self.ke_why) + [""]
        m = self._m()
        if m is not None and not m.legacy:
            lines += self._describe_formula()
        elif m is not None:
            lines += self._describe_factors()
        else:
            lines += self._describe_scalar()
        from ir_agent import opex_judg as OJ
        lines += [""] + OJ.describe_lines(self)
        return "\n".join(lines)

    def _describe_scalar(self) -> list[str]:
        lines: list[str] = []
        for cn, key in DRIVERS.items():
            got = sorted((r for r in self.rows if r.driver == key),
                         key=lambda r: r.year)
            if not got:
                continue
            lines.append(f"## {cn}")
            lines.append("")
            lines.append("| 年 | 悲观 | 中性 | 乐观 | 理由 | 依据 |")
            lines.append("| --- | --- | --- | --- | --- | --- |")
            for r in got:
                lab = self.labels[r.year - 1] if r.year <= len(self.labels) \
                    else f"第{r.year}年"
                ref = "；".join(b.describe() for b in r.bases)
                if r.basis_unverified:
                    ref = "⚠ 依据未能逐字核验：" + ref
                elif not r.bases and r.note.startswith("锚定："):
                    ref = "已公布季度实际（工作簿第三小节）"
                elif not r.bases:
                    ref = "⚠ 没有可核验的依据"
                lines.append(f"| {lab} | {r.bear:.2%} | {r.base:.2%} "
                             f"| {r.bull:.2%} | {r.note or '—'} | {ref} |")
            lines.append("")
        return lines

    def _describe_factors(self) -> list[str]:
        """因子模式下的清单：按目标分组，每个因子一张表 + 该目标的
        **合成结果**（代码算出来的，不是模型自己填的那个数）。"""
        lines: list[str] = []
        for d in self.decomps:
            lines.append(f"## {TARGET_LABEL.get(d.target, d.target)}"
                        f" —— {d.describe()}")
            lines.append("")
            for f in d.factors:
                lines += self._factor_table(f)
            lines += self._describe_composed(d)
            lines += self._describe_residuals(d)
        lines += self._describe_estimated()
        lines += self._describe_unverified()
        return lines

    def _factor_table(self, f) -> list[str]:
        """一个因子的逐年表。新旧两种清单共用。"""
        lines: list[str] = []
        got = sorted((r for r in self.rows if r.factor_key == f.key),
                     key=lambda r: r.year)
        lines.append(f"### {f.label}（{f.unit}）")
        lines.append("")
        lines.append("| 年 | 悲观 | 中性 | 乐观 | 理由 | 依据 |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        if not got:
            # **遗漏必须可见。** 因子在分解式里，却一行取值都
            # 没有——不能悄悄不显示，得让人一眼看出这里空着。
            lines.append("| — | — | — | — | **未填写** | — |")
        for r in got:
            lab = self.labels[r.year - 1] \
                if r.year <= len(self.labels) else f"第{r.year}年"
            # 出口二落地为空 `bases`——不能让这一格跟"有依据"的
            # 行看起来一样（一样都是拿 join 拼一遍，空列表拼出的
            # 是空字符串，读者会当成"依据列忘了填"而不是"这本来
            # 就是没有依据的估计"）。必须显式标出来，一眼分得清。
            #
            # `basis_unverified` 非空——引文逐字核验不过、但因子
            # 模式下已放宽为标注而非驳回：这一格同样不能跟"核验
            # 通过"的行长得一样，否则放宽换来的就是"审核形同虚
            # 设却连标注都看不见"。引文本身（quote）仍然原样显示
            # ——它不是编造，只是没能逐字对应，人要看到具体写的
            # 是什么才能判断这段转述靠不靠谱。
            #
            # **理由自称「无数据（估计）」的行，挂了占位符也还是
            # 估计。** 600584 实跑当场抓到：4 个因子的理由白纸黑字
            # 写着无数据、取值为估计，依据列却挂着一个真实存在、
            # 方向上沾边的账本占位符（折旧摊销之于固定成本分摊、
            # 营收增速之于扩产节奏），于是判据 `not r.bases` 认为
            # 它们"有依据"，底部那份「没有证据支撑」的名单里五个
            # 该在的因子只剩一个。等于用一个合法但不直接支撑取值的
            # 占位符，把"这个数是拍的"从清单上抹掉——而清单是人工
            # 批准唯一能看的东西。占位符本身照常显示（它是真的、
            # 有参考价值），只是改称「方向性参照」，不再冒充
            # 「这个取值的证据」。
            est = _looks_like_estimate(r.note)
            parts: list[str] = []
            if est or not r.bases:
                parts.append("⚠ 估计（无数据支撑）")
            if r.basis_flag:
                parts.append("⚠ " + r.basis_flag)
            if r.bases:
                body = "；".join(b.describe() for b in r.bases)
                if r.basis_unverified:
                    parts.append("⚠ 依据未能逐字核验：" + body)
                elif est:
                    parts.append("方向性参照：" + body)
                else:
                    parts.append(body)
            ref = "；".join(parts)
            lines.append(
                f"| {lab} | {_fmt_factor(r.bear, f.unit)} "
                f"| {_fmt_factor(r.base, f.unit)} "
                f"| {_fmt_factor(r.bull, f.unit)} "
                f"| {r.note or '—'} | {ref} |")
        lines.append("")
        return lines

    def _describe_formula(self) -> list[str]:
        """公式化分解式的清单（spec 2026-10-14 三）：公式、常量、基期值、每个
        因子一张逐年表、三档逐年的合成结果、历史对账。"""
        m = self.model
        lines = [f"## 分解式（{m.mode}模式）", ""]
        lines += [f"- {x}" for x in m.explain()]
        lines.append("")
        if m.lines:
            lines += ["**业务线（上年实际）**", "", "| 业务线 | 上年营收 | 上年毛利率 | 出处 |", "| --- | --- | --- | --- |"]
            lines += [f"| {x.name} | {_fmt_amt(x.base_revenue)} | "
                      f"{'未披露' if x.base_margin is None else f'{x.base_margin:.1%}'} | {_esc_pipe(x.source)} |" for x in m.lines]
            lines.append("")
        if m.ventures:
            lines += ["**单独列示的新业务（不在上面的公式里，也不计入主估值）**", ""]
            lines += [f"- {v.name}：{v.spend}；{v.why}（{v.source}）" for v in m.ventures]
            lines.append("")
        if m.constants:
            lines += ["**常量**", ""]
            lines += [f"- {c.name} = {c.value}（{c.source}）" for c in m.constants]
            lines.append("")
        need = m.needs_base()
        if need:
            lines += ["**基期值（第 0 年）**", "",
                      "| 因子 | 取值 | 来源 | 依据 |", "| --- | --- | --- | --- |"]
            for f in need:
                bv = self.base_values.get(f.short)
                if bv is None:
                    lines.append(f"| {f.label} | **未填写** | — | — |")
                    continue
                ref = "；".join(b.describe() for b in bv.bases)
                if not bv.bases or _looks_like_estimate(bv.note):
                    ref = "⚠ 估计（无数据支撑）" + (f"；{ref}" if ref else "")
                if bv.basis_unverified:
                    ref = "⚠ 依据未能逐字核验：" + ref
                lines.append(f"| {f.label} | {_fmt_factor(bv.value, f.unit)} "
                             f"| {bv.source} | {ref}{('（' + bv.note + '）') if bv.note else ''} |")
            lines.append("")
        for f in m.factors:
            lines += self._factor_table(f)
        lines += self._describe_synthesis()
        for t in ("revenue", "gross_margin"):
            lines += self._residual_lines(t)
        lines += self._describe_estimated()
        lines += self._describe_unverified()
        return lines

    def _year_label(self, y: int) -> str:
        lab = self.labels[y] if y < len(self.labels) else f"第{y+1}年"
        return lab + ("（锚定）" if y == 0 and self.anchor_y1 is not None else "")

    def _describe_synthesis(self) -> list[str]:
        lines = ["## 合成结果（代码按公式算出，不是模型直接填的数）", ""]
        m = self.model
        if self.base_margin is None and (m.mode == "变化" or ("base", "毛利率") in m.formulas["gross_margin"].lagged()
                                         or ("prev", "毛利率") in m.formulas["gross_margin"].lagged()):
            return lines + ["基期毛利率未知，暂无法显示合成结果——因子取值仍已"
                            "生效，只是这里算不出用于展示的数。", ""]
        try:
            got = {c: synthesize(self, c, self.base_margin, self.margin_bases)
                   for c in (Case.BEAR, Case.BASE, Case.BULL)}
        except AssumeFailed as e:
            return lines + [f"算不出来：{e}", ""]
        lines += ["| 年 | 营收增速 悲观 | 中性 | 乐观 | 毛利率 悲观 | 中性 | 乐观 |",
                  "| --- | --- | --- | --- | --- | --- | --- |"]
        for y in range(len(got[Case.BASE][0])):
            lab = self._year_label(y)
            g = [got[c][0][y] for c in (Case.BEAR, Case.BASE, Case.BULL)]
            mg = [got[c][1][y] for c in (Case.BEAR, Case.BASE, Case.BULL)]
            lines.append(f"| {lab} | " + " | ".join(f"{x:.2%}" for x in g)
                         + " | " + " | ".join(f"{x:.2%}" for x in mg) + " |")
        lines.append("")
        lines += self._describe_lines()
        lagged = {n for _, n in m.formulas["gross_margin"].lagged()}
        if self.margin_bases and "毛利率" not in lagged:
            lines += ["⚠ 首年锚定只影响第 1 年：毛利率公式不读 上期/基期(毛利率)，"
                      "第 2 年起承接不上锚定值。", ""]
        return lines

    def _describe_lines(self) -> list[str]:
        """分业务线时：中性档下每条线逐年的营收、增速、占比、毛利率 —— 看得出增长是哪条线带来的。"""
        if not self.model.lines:
            return []
        p = _simulate(self, Case.BASE, self.base_margin)
        n = len(p.revenue)
        head = ["上年"] + [self._year_label(y) for y in range(n)]
        out = ["**各业务线（中性档，锚定前）**", "", "| 业务线 | " + " | ".join(head) + " |", "| --- |" + " --- |" * (n + 1)]
        total = [p.revenue0, *p.revenue]
        for name, x in p.lines.items():
            cells = []
            for y, v in enumerate(x["revenue"]):
                grow = f"，{v / x['revenue'][y - 1] - 1:+.1%}" if y and x["revenue"][y - 1] > 0 else ""
                share = f"，占 {v / total[y]:.0%}" if total[y] else ""
                gm = f"，毛利率 {x['margin'][y]:.1%}" if x["margin"][y] is not None else ""
                cells.append(f"{_fmt_amt(v)}{grow}{share}{gm}")
            out.append(f"| {name} | " + " | ".join(cells) + " |")
        return out + ["每条线的增长都要与它自己所在行业的增速和份额对照：长得比行业快多少，份额就要涨多少。", ""]

    def _residual_lines(self, target: str) -> list[str]:
        info = self.residuals.get(target)
        if not info:
            return []
        cn = TARGET_LABEL.get(target, target)
        lines = [f"**{cn}历史回算残差**（仅供核对分解式抓没抓住主要矛盾，"
                 "不作为通过/不通过的判据）", ""]
        res = info.get("residuals") or []
        if res:
            from ir_agent import backtest
            base = info.get("baseline") or {}
            lines.append(f"| 期间 | 合成 | 实际 | 残差 | 简单基准（{backtest.BASELINE.get(target, '—')}） |")
            lines.append("| --- | --- | --- | --- | --- |")
            for r in res:
                b = base.get(r.period)
                lines.append(f"| {r.period} | {r.composed:.2%} "
                             f"| {r.actual:.2%} | {r.gap:+.2%} | {'—' if b is None else f'{b:.2%}'} |")
            lines.append("")
            if info.get("latest_consts"):
                lines += [f"常量 {'、'.join(info['latest_consts'])} 用的是最新值，以上残差仅供参考。", ""]
        if info.get("tested"):
            from ir_agent import backtest
            lines += ["；".join(f"{k}：{backtest.status(n)}" for k, n in info["tested"].items()), ""]
        no_hist = info.get("no_history") or []
        if no_hist:
            lines.append(f"无历史校验：{'、'.join(no_hist)}"
                         "（账本里取不到足够的历史序列，不是没有偏差，"
                         "是这里没法核验）")
            lines.append("")
        return lines

    def _describe_unverified(self) -> list[str]:
        """**遗漏必须可见**——这条约束不能因为放宽引文审核而丢。

        引文核验不过在因子模式下不再致命（见 `check()` 的取舍说明），
        但"哪些依据是软的"不能因此悄悄消失在各自因子的表格里：单独
        汇总一段，按因子、按年份列出，让人一眼看出哪些判断项的依据
        没有通过逐字核验、需要多担一分心去复核，而不是与核验通过的
        行混在一起被当成同等可信。"""
        labels = unverified_labels(self)
        if not labels:
            return []
        return ["⚠ **以下因子的依据未能逐字核验**"
                "（已如实标注，不阻断，需人工复核是否可信）："
                + "、".join(labels), ""]

    def _describe_estimated(self) -> list[str]:
        """**遗漏必须可见。** 因子取值若完全靠估计（出口二：无数据、
        没有证据支撑），不能只淹没在各自因子的表格里等人逐行去发现——
        单独汇总一段，让人一眼看出「这几个数是估的，没有证据支撑」，
        这正是当初做因子分解要保留的东西：与其在两标量模式下笼统地填
        一个营收增速，不如把"到底哪些因子有据、哪些是拍脑袋"摊开来看。
        """
        labels = estimated_labels(self)
        if not labels:
            return []
        return ["⚠ **以下因子的取值没有证据支撑，是估计**"
                "（已如实标注，理由见各自表格的「理由」列，不是遗漏）："
                + "、".join(labels), ""]

    def _synthesized_for(self, d: Decomposition, case: Case
                         ) -> list[Decimal] | None:
        """展示用的合成结果，**按目标单独判断能不能算**，不是「任一
        分解式缺基期就全部显示不出来」（I7）。

        营收增速永远算得出来，不需要基期毛利率；毛利率缺基期却硬要合成，会
        显示一个用假基期算出来、看起来正常的错数——比不显示更糟，所以只有
        这一条线才返回 None 让调用方改显示说明文字。
        """
        if d.target != "revenue" and self.base_margin is None:
            return None
        bm = self.base_margin if self.base_margin is not None else Decimal(0)
        g, m = synthesize(self, case, bm, self.margin_bases)
        return g if d.target == "revenue" else m

    def _describe_composed(self, d: Decomposition) -> list[str]:
        lines = ["**合成结果**（代码按分解式算出，不是模型直接填的数）", ""]
        lo_s = self._synthesized_for(d, Case.BEAR)
        mid_s = self._synthesized_for(d, Case.BASE)
        hi_s = self._synthesized_for(d, Case.BULL)
        if lo_s is None or mid_s is None or hi_s is None:
            tgt = TARGET_LABEL.get(d.target, d.target)
            lines.append(f"基期{tgt}未知，暂无法显示合成后的{tgt}——"
                        "因子取值仍已生效，只是这里算不出用于展示的数。")
            lines.append("")
            return lines
        lines.append("| 年 | 悲观 | 中性 | 乐观 |")
        lines.append("| --- | --- | --- | --- |")
        for y in range(len(mid_s)):
            lab = self._year_label(y)
            lines.append(f"| {lab} | {lo_s[y]:.2%} | {mid_s[y]:.2%} "
                        f"| {hi_s[y]:.2%} |")
        lines.append("")
        return lines

    def _describe_residuals(self, d: Decomposition) -> list[str]:
        """历史回算残差（C2）。**只报告，不是通过/不通过的判据**——
        Π(1+r) 永远不会正好等于实际增速。历史值取不到的因子要显式标
        「无历史校验」，不能因为算不出残差就整段不提。"""
        info = self.residuals.get(d.target)
        if not info:
            return []
        lines = ["**历史回算残差**（仅供核对分解式抓没抓住主要矛盾，"
                "不作为通过/不通过的判据）", ""]
        res = info.get("residuals") or []
        if res:
            lines.append("| 期间 | 合成 | 实际 | 残差 |")
            lines.append("| --- | --- | --- | --- |")
            for r in res:
                lines.append(f"| {r.period} | {r.composed:.2%} "
                            f"| {r.actual:.2%} | {r.gap:+.2%} |")
            lines.append("")
        no_hist = info.get("no_history") or []
        if no_hist:
            lines.append(f"无历史校验：{'、'.join(no_hist)}"
                        "（账本里取不到足够的历史序列，不是没有偏差，"
                        "是这里没法核验）")
            lines.append("")
        return lines


def _esc_pipe(s: str) -> str:
    """Minor-3（final-fix-D）：markdown 表格单元格里的 "|" 必须转义，
    否则年报/研报原文片段里常见的表格竖线会被当成列分隔符，把这一行
    提示词表格撑成错位的更多列。"""
    return s.replace("|", "\\|")


def _fmt_factor(v: Decimal, unit: str) -> str:
    """因子取值按单位格式化。**pp 不能用 :.2% 显示**——C4 的字面量
    百分号 bug 一旦漏网，`-0.03` 用 :.2% 会显示成 "-3.00%"，和正确的
    `-3`（应显示 "-3.00pp"）看起来一模一样，人从清单上根本发现不了。
    pp 按原始数字显示，才能让写错单位的字面量露出马脚。
    其他单位（万吨、元…，公式化后允许）按「数值 + 单位」显示。"""
    if unit == "pp":
        return f"{v:+.2f}pp"
    if unit in _PCT_UNITS:
        return f"{v:.2%}"
    return f"{v:,} {unit}"


def parse(text: str, years: int,
          decomps: list[Decomposition] | None = None,
          factor_data: dict | None = None,
          as_of: date | None = None, us: bool = False) -> AssumptionSet:
    """decomps 给定时按因子解析；否则沿用两标量模式（降级路径）。

    降级路径不删 —— 预研（拆分解式、采数据）失败不该让整轮研究停摆。

    `factor_data`/`as_of` 只在因子模式下用得到——`_parse_factors` 要
    靠它们判断模型引用的一段话是不是这个因子自己采集到的证据（见
    `_factor_basis`）。两标量模式不需要，两者都留空即可；不传时因子
    模式退回旧行为（只认账本占位符与正文引用），不影响既有调用方。
    """
    from ir_agent import opex_judg as OJ

    from ir_agent import disclosed as DI
    text, reasons = DI.split_reasons(text)
    from ir_agent import handoff as H
    text, replies, bad_replies = H.split_replies(text)
    from ir_agent import value_checks as VC
    text, ideas, bad_ideas = VC.split_ideas(text, "百万美元" if us else "亿元")
    explain = anchor_explain_of(text)
    text = "\n".join(x for x in text.splitlines() if not _ANCHOR_EXPLAIN_RE.match(x))
    market = "us" if us else "cn"
    rest, mine = OJ.split_lines(text, market)
    a = (_parse_scalar(rest, years) if not decomps
         else _parse_factors(rest, years, decomps, factor_data, as_of))
    a.market = market
    a.opex_rows, a.steady_rows, notes = OJ.parse(mine, market, min(years, OJ.JUDGED_YEARS))
    a.read_notes += notes + bad_replies + bad_ideas
    a.ideas = ideas
    a.anchor_explain, a.gap_reasons, a.handoff_replies = explain, reasons, replies
    return a


_ANCHOR_EXPLAIN_RE = re.compile(r"^\s*锚定说明\s*[:：]\s*(.*?)\s*$")


def anchor_explain_of(text: str) -> str:
    """模型输出里「锚定说明: …」那一行（半角、全角冒号都认）；没有就空串。"""
    for line in (text or "").splitlines():
        m = _ANCHOR_EXPLAIN_RE.match(line)
        if m and m.group(1):
            return m.group(1)
    return ""


def _shown(raw: str) -> str:
    try:
        return f"{_pct(raw)}"
    except AssumeFailed:
        return "读不出"


def _unit_notes(unit: str, where: str, cells: list[str]) -> list[str]:
    """代码按什么读法读了这几格。**只报事实，不驳回**（子项目三，2026-10-15）。

    读法固定：带 % 的除以 100，裸数按原数，bp 不换算。单位与写法对不上时，把
    「原文 → 读作」摆给审核者，由它判断是不是填写者的本意 —— 生益科技
    2026-10-15：理由栏写「5.47 个百分点」，表里填 0.0547，代码照读、合成照算，
    只有对着理由栏才看得出缩小了 100 倍。此前这里是三道字面闸门（C4 pp 带 %、
    I1 变化率裸数、bp），它们拦得住字面写法，拦不住 0.0547 这种合法的数，反倒
    让模型连挂三次后整个分解式被丢掉。
    """
    norm = [c.replace("％", "%") for c in cells]
    shown = " / ".join(_shown(c) for c in cells)
    raw = " / ".join(cells)
    if any("bp" in n.lower() for n in norm):
        return [f"{where}写了 bp（{raw}），代码不换算 bp，按原数读作 {shown}"]
    if unit == "pp":
        if any("%" in n for n in norm):
            return [f"{where}单位是 pp，却写了 %（{raw}），按 ÷100 读作 {shown}pp"
                    " —— 百分点应直接写数字"]
        return []
    if unit in _PCT_UNITS:
        bare = [c for c in cells if not (_pct_token(c) or "").endswith("%")]
        if bare:
            return [f"{where}单位是{unit}，却写了裸数（{' / '.join(bare)}），"
                    "按小数读（0.2 读作 20%）"]
        return []
    if unit and any("%" in n for n in norm):
        return [f"{where}单位是「{unit}」，却写了 %（{raw}），按 ÷100 读作 {shown}"]
    return []


def _cells(raw: str) -> list[str]:
    """一行按 `|` 切段。**第 6 段起全部算依据栏**（理由 + 依据）：生益科技
    2026-10-15 第 3 次被拒，模型写了 7 段（理由一段、`[[key]]` 一段）——因为
    第 1 次驳回信息让它「在第 7 字段填偏离说明」，而解析器只读第 6 段，真正的
    依据被丢掉、判为「缺少可核验的依据」。"""
    parts = [p.strip() for p in raw.split("|")]
    if len(parts) > 6:
        parts = parts[:5] + [" | ".join(parts[5:])]
    return parts


def _value_cells(raw: str, values: slice) -> list[str]:
    """`_cells`，且 `values` 那几段（本行自己的取值：`假设:` 的三档、`基期:` 的取值）去掉数字标签 ——
    模型多写了 ⟨⟩ 也照读。依据、理由栏的标签留给数字核对（终审 I1：基期行的依据就在第 3 段）。"""
    from ir_agent.numcheck import strip_number_tags

    parts = _cells(raw)
    return [strip_number_tags(p) if i in range(len(parts))[values] else p
            for i, p in enumerate(parts)]


def _year(raw: str, years: int, what: str, notes: list[str]) -> int | None:
    try:
        y = int(re.search(r"\d+", raw).group(0))
    except (AttributeError, ValueError):
        notes.append(f"{what}的年份「{raw}」读不出，这一行没读进来")
        return None
    if not 1 <= y <= years:
        notes.append(f"{what}第 {y} 年超出预测期 1..{years}，这一行没读进来")
        return None
    return y


def _three(cells: list[str], where: str, notes: list[str]) -> list[Decimal] | None:
    try:
        return [_pct(c) for c in cells]
    except AssumeFailed:
        notes.append(f"{where}的三档「{' / '.join(cells)}」有读不出数的，这一行没读进来")
        return None


def _put(out: "AssumptionSet", row: "Row", key: tuple, what: str) -> None:
    """同一项同一年出现多行时**按最后一行读**，并记下这件事。重复行不能留在
    `rows` 里：`path()` 按年份排序后整体错位一格（C-a），清单显示的值也会与参与
    合成的值不是同一行。"""
    for i, r in enumerate(out.rows):
        if (r.factor_key or r.driver, r.year) == key:
            out.read_notes.append(f"{what}第 {row.year} 年出现了不止一行，按最后一行读")
            del out.rows[i]
            break
    out.rows.append(row)


def _parse_scalar(text: str, years: int) -> AssumptionSet:
    """两标量模式（取不到申万行业分类时）的读数。**只读，不驳回**：读不出的
    行跳过并记进 `read_notes`，由审核者判断（子项目三）。"""
    out = AssumptionSet(code="", labels=[])
    for m in _LINE.finditer(text):
        parts = _value_cells(m.group(1), slice(2, 5))
        if len(parts) < 6:
            out.read_notes.append(
                f"一行字段不足 6 段（项目|年|悲观|中性|乐观|依据），没读进来：{m.group(1)}")
            continue
        cn = pick(parts[0], list(DRIVERS))
        if cn is None:
            out.read_notes.append(
                f"未知的判断项 {parts[0]!r}（只能填：{'、'.join(DRIVERS)}、费用率分项与稳态值；"
                "周转天数、折旧率等由历史数据校准，不在此处填写），这一行没读进来")
            continue
        year = _year(parts[1], years, f"{cn} ", out.read_notes)
        if year is None:
            continue
        where = f"{cn} 第 {year} 年"
        vals = _three(parts[2:5], where, out.read_notes)
        if vals is None:
            continue
        # 营收增速/毛利率本身没有 pp/% 双单位歧义，小数与百分比都认；只报 bp。
        out.read_notes += _unit_notes("", where, parts[2:5])
        bases, prob = _basis(parts[5])
        if prob:
            out.read_notes.append(f"{where}：{prob}")
        _put(out, Row(driver=DRIVERS[cn], year=year, bear=vals[0], base=vals[1],
                      bull=vals[2], bases=bases, note=_note(parts[5], bases),
                      raw=tuple(parts[2:5])),
             (DRIVERS[cn], year), f"{cn} ")
    return out


def _parse_factors(text: str, years: int,
                   decomps,
                   factor_data: dict | None = None,
                   as_of: date | None = None) -> AssumptionSet:
    """按因子读数。每一行对应分解式里的一个因子，而不是营收增速/毛利率
    本身 —— 合成交给 `synthesize`，模型只负责填因子。

    `decomps` 是旧分解式列表或 `FormulaModel`。因子按**短名或完整名**认（公式化
    后提示词让模型写短名）。另认 `基期: <短名> | <值> | <依据>` 行：需要第 0 年
    取值、而账本里没有的因子由 AI 补填（spec 2026-10-14 三）。

    **只读，不驳回**（子项目三，2026-10-15）：字段不足、因子名认不出、年份越界、
    数读不出的行跳过；重复行按最后一行；单位写法、依据写法的问题照读。全部记进
    `read_notes`，作为事实交给审核者。生益科技第三次调用就是被这里的闸门连挂
    三次、整个因子分解退回两标量的。
    """
    factor_data = factor_data or {}
    model = as_model(decomps)
    names: dict = {}
    for f in model.factors:
        names[f.label] = f
        if f.short:
            names.setdefault(f.short, f)
    target_of: dict[str, str] = {}
    for t in ("revenue", "gross_margin"):
        for f in model.factors_of(t):
            target_of.setdefault(f.key, t)
    out = AssumptionSet(code="", labels=[],
                        decomps=list(decomps) if isinstance(decomps, list) else [],
                        model=model)
    # 「同上」按因子回指同一个 `factor_key` 之前读进来的那一行。
    last_basis: dict[str, list[Basis]] = {}
    for m in _LINE.finditer(text):
        parts = _value_cells(m.group(1), slice(2, 5))
        if len(parts) < 6:
            out.read_notes.append(
                f"一行字段不足 6 段（因子|年|悲观|中性|乐观|依据），没读进来：{m.group(1)}")
            continue
        hit = pick(parts[0], list(names))
        if hit is None:
            out.read_notes.append(
                f"未知的因子 {parts[0]!r}（本次分解式里只有："
                + "、".join(f.short or f.label for f in model.factors) + "），这一行没读进来")
            continue
        f = names[hit]
        year = _year(parts[1], years, f"因子「{f.label}」", out.read_notes)
        if year is None:
            continue
        where = f"因子「{f.label}」第 {year} 年"
        vals = _three(parts[2:5], where, out.read_notes)
        if vals is None:
            continue
        out.read_notes += _unit_notes(f.unit, where, parts[2:5])
        bases, prob = _factor_basis(parts[5], factor_data.get(f.key), as_of,
                                    prior=last_basis.get(f.key))
        if prob:
            out.read_notes.append(f"{where}：{prob}")
        last_basis[f.key] = bases
        _put(out, Row(
            driver=target_of.get(f.key, "factor"), year=year,
            bear=vals[0], base=vals[1], bull=vals[2],
            bases=bases, note=_note(parts[5], bases), factor_key=f.key,
            basis_flag=_conclusion_flags(bases, factor_data.get(f.key)),
            raw=tuple(parts[2:5])), (f.key, year), f"因子「{f.label}」")
    for m in _BASE_LINE.finditer(text):
        parts = _value_cells(m.group(1), slice(1, 2))
        if len(parts) < 3:
            out.read_notes.append(
                f"基期一行字段不足 3 段（因子|取值|依据），没读进来：{m.group(1)}")
            continue
        hit = pick(parts[0], list(names))
        if hit is None:
            out.read_notes.append(f"基期行里未知的因子 {parts[0]!r}，没读进来")
            continue
        f = names[hit]
        where = f"因子「{f.label}」基期"
        try:
            value = _pct(parts[1])
        except AssumeFailed:
            out.read_notes.append(f"{where}「{parts[1]}」读不出数，没读进来")
            continue
        if f.short in out.base_values:
            out.read_notes.append(f"{where}出现了不止一行，按最后一行读")
        out.read_notes += _unit_notes(f.unit, where, [parts[1]])
        bases, prob = _factor_basis(" | ".join(parts[2:]), factor_data.get(f.key), as_of)
        if prob:
            out.read_notes.append(f"{where}：{prob}")
        out.base_values[f.short] = BaseValue(
            value=value, bases=bases, note=_note(" | ".join(parts[2:]), bases), source="AI")
    return out


def anchor_from_cal(cal: dict) -> dict | None:
    """首年锚定的输入：calibrate 中期块里的季度估算（`ashare_calibrate.interim_block`）。
    没有已披露中期、或中期块没有季度估算（缺去年同季数据）时返回 None —— 首年回到
    判断项，不拿别的规则凑一个数。

    估算规则只在 `ashare_calibrate.anchor_quarterly` 定义一份（已公布季度用实际，其余
    季度按最近一季同比外推，三档相同）；工作簿第三小节与这里读的是同一份结果。
    """
    it = cal.get("interim") or {}
    annual = (cal.get("periods") or {}).get("annual") or []
    base_rev = (cal.get("rev") or {}).get(annual[-1]) if annual else None
    if not (it.get("fy_rev") and it.get("fy_cogs") is not None and base_rev):
        return None
    out = {"label": it.get("label") or "已披露中期", "k": int(it.get("k") or 0),
           "fy_rev": float(it["fy_rev"]), "fy_cogs": float(it["fy_cogs"]),
           "base_rev": float(base_rev),
           "g_rev": float(it.get("g_rev") or 0), "g_cogs": float(it.get("g_cogs") or 0),
           # #2（2026-12-02）：外推方式、一次性项目与季度数 —— 规则说明与越界疑点都要用
           "cogs_mode": it.get("cogs_mode") or "yoy", "one_off": list(it.get("one_off") or []),
           "gm_ytd": it.get("gm_ytd"), "fade": it.get("fade"), "cur_src": list(it.get("cur_src") or [])}
    for key in ("q_prev_rev", "q_prev_cogs", "q_cur_rev", "q_cur_cogs"):
        out[key] = list(it.get(key) or [])
    return out


def anchor_rule_text(anchor: dict) -> str:
    """本次首年锚定用的外推规则，一句话（横幅、提示词、审核者事实、研报都用它，不各写一份）。

    默认：已公布季度用实际，其余季度按去年同季 ×（1 + 最近一季同比，逐季打折）外推，营收与营业成本各用
    各的同比。去年参与比较的季度有一次性项目时，营业成本改按本年已公布季度毛利率外推。"""
    k = int(anchor.get("k") or 0)
    qs = "Q1" + (f"–Q{k}" if k > 1 else "")
    src = anchor.get("cur_src") or []
    pr = [f"Q{i + 1}" for i, s in enumerate(src) if s == "8-K"]
    head = f"{qs} 已公布、用实际" + (f"（{'、'.join(pr)} 取自 8-K 业绩新闻稿，10-Q 尚未申报）" if pr else "")
    cut = f"每往后一季打 {float(anchor['fade']) * 10:g} 折" if anchor.get("fade") else "逐季打折"
    how = f"去年同季 ×（1 + 最近一季同比，{cut}）"
    if anchor.get("cogs_mode") == "ytd_gm" and anchor.get("one_off"):
        why = "；".join(f"去年 Q{o['q']} 毛利率 {o['gm']:.2%}，其余三季 {o['rest_gm']:.2%}、本年同季 "
                       f"{o['cur_gm']:.2%}" for o in anchor["one_off"])
        return (f"{head}；营收其余季度按{how}外推；去年同季有一次性项目（{why}），"
                f"营业成本不用同比，按本年已公布季度毛利率 {float(anchor.get('gm_ytd') or 0):.2%} 外推")
    return f"{head}，其余季度按{how}外推，营收与营业成本各用各的同比"


YEAR_FRAME_TAIL = ("因子描述的是**全年相对上一全年**的变化。单季、环比、年初至今的数，要先换算成全年口径；"
                   "最新季度的水平不是第 1 年的起点。")


def _plain_label(lbl: str) -> str:
    """「FY2026A」「2026E」→「FY2026」「2026」（实际 / 预测后缀不进说明）。"""
    return re.sub(r"[AE]$", "", str(lbl or ""))


def balance_year(anchored: bool) -> int:
    """辩论② 平衡点对应的年份：第 1 年由代码锚定时是第 2 年，否则第 1 年。

    NVDA-1203：此前代码没规定，裁决者自己选了第 2 年，而偏离检查拿它逐年比第 1–5 年，
    30 行提示几乎全是噪声。辩论② 的提示与 `check_deviation` 都按这一条。"""
    return 2 if anchored else 1


def balance_year_note(cal: dict | None, *, role: str = "judge") -> str:
    """平衡点对应哪一年，与 `year_frame_note` 同一份 `cal`。

    `role="judge"`：辩论② 三方（裁决者据此填平衡值）；`role="fill"`：阶段③ 填写者与审核者
    （据此知道中性档只在这一年与平衡点对照 —— 终审 I1）。"""
    anchored = bool(cal) and anchor_from_cal(cal) is not None
    n = balance_year(anchored)
    proj = ((cal or {}).get("periods") or {}).get("proj") or []
    label = f"（{_plain_label(proj[n - 1])}）" if len(proj) >= n else ""
    if role == "fill":
        return (f"**平衡点年份**：辩论② 的平衡点是第 {n} 年{label}的全年值 —— 只与该年的中性档对照，"
                "其余年份按各自的判断填写，不要把平衡点抄到每一年。")
    tail = " —— 第 1 年由代码按季度锚定，不由辩论决定。" if anchored else "。"
    return f"**平衡点年份**：平衡值一律填第 {n} 年{label}的全年值{tail}"


def year_frame_note(cal: dict | None, *, us: bool) -> str:
    """第 0 年、第 1 年是什么（#4，2026-12-02）：方法论撰写与审核、辩论②、阶段③ 共用一段。

    NVDA-1127：方法论审核者建议「首年起点取最新季度 74.8%」，把季度水平当成了第 1 年的起点。
    cal 缺失（阶段② 校准失败）时只给定义句，不带数值。锚定数值经 `anchor_from_cal` 与
    `dcf.anchored_year1` 取得，不另算。"""
    if not cal:
        return ("第 0 年 = 基期全年（最近一份年报的全年）；第 1 年 = 基期之后的下一个全年，以此类推，"
                "每年都是完整财年。\n" + YEAR_FRAME_TAIL)
    per = cal.get("periods") or {}
    annual, labels, proj = per.get("annual") or [], per.get("labels") or [], per.get("proj") or []
    base = _plain_label(labels[len(annual) - 1]) if annual and len(labels) >= len(annual) else "基期"
    y1 = _plain_label(proj[0]) if proj else "下一个财年"
    rev = (cal.get("rev") or {}).get(annual[-1]) if annual else None
    cogs = (cal.get("cogs") or {}).get(annual[-1]) if annual else None
    vals = []
    if rev:
        vals.append(f"营收 {rev:,.0f} 百万美元" if us else f"营收 {rev:,.2f} 亿元")
        if cogs is not None:
            vals.append(f"毛利率 {1 - cogs / rev:.2%}")
    line0 = (f"第 0 年 = 基期全年 {base}" + (f"（{'，'.join(vals)}）" if vals else "")
             + f"；第 1 年 = {y1} 全年，以此类推，每年都是完整财年。")
    anchor = anchor_from_cal(cal)
    if anchor is not None:
        g1, m1 = anchor_year1(anchor)["base"]
        k = int(anchor.get("k") or 0)
        qs = "Q1" + (f"–Q{k}" if k > 1 else "")
        line1 = (f"{y1} 已公布 {qs}，第 1 年由代码按季度锚定（营收增速 {g1:.2%}、毛利率 {m1:.2%}，"
                 "三档相同，你改不了）。")
    elif cal.get("interim_skip"):
        line1 = f"{y1} 已有季报，但本次不锚定（{cal['interim_skip']}），第 1 年按判断填写。"
    else:
        line1 = f"{y1} 还没有已公布的季度，第 1 年按判断填写。"
    return "\n".join([line0, line1, YEAR_FRAME_TAIL, *_size_rate_note(rev, us), *_basis_notes(cal)])


def _size_rate_note(rev, us: bool) -> list[str]:
    """同等规模公司的历史增速（checks_sheet.GROWTH 那张表的 90% 分位）：判断五年增速是不是少见地快。"""
    from ir_agent import dcf
    if not rev or rev <= 0:
        return []
    try:
        dcf._load(dcf.DEFAULT_DIR)          # 让估值引擎的目录可以导入
    except dcf.DcfUnavailable:
        return []
    import checks_sheet as K
    hit = [t for t in K.GROWTH["us" if us else "cn"] if rev >= t[0]][-1]
    return [f"参照：历史上，起点营收与它相近的公司里，只有一成的五年营收复合增速超过 {hit[1]:.1%}。"]


def _basis_notes(cal: dict) -> list[str]:
    """财报取数时推算过、或口径与常见写法不同的项目：不说明，写分解式的人会按通常的含义理解「毛利率」。"""
    got = ((cal.get("meta") or {}).get("diag") or {}).get("取数口径") or []
    head = "这家公司的取数口径（下面说的「毛利率」按这里的含义理解，公式与同业比较都要一致）："
    return [head, *(f"- {x}" for x in got)] if got else []


def anchor_row_note(anchor: dict | None) -> str:
    """两标量模式首年锚定行的说明。"""
    if not anchor:
        return ANCHOR_NOTE
    return f"锚定：首年已有季报，{anchor_rule_text(anchor)}，取全年值，三档相同（代码写入，不是判断）"


_CASES3 = ("bull", "base", "bear")


def _anchor_values(anchor: dict) -> dict[str, Decimal]:
    """锚定后三档各自的第 1 年毛利率 —— 季度估算下三档相同。四舍五入到 6 位，与
    `margin_bases` 及工作簿同口径。"""
    from ir_agent.dcf import anchored_year1

    _, gm1 = anchored_year1(fy_rev=anchor["fy_rev"], fy_cogs=anchor["fy_cogs"],
                            base_rev=anchor["base_rev"])
    v = Decimal(str(round(gm1, 6)))
    return {name: v for name in _CASES3}


def anchor_year1(anchor: dict) -> dict[str, tuple[float, float]]:
    """锚定后三档各自首年的 (营收增速, 毛利率)，季度估算下三档相同。给判断项审核者
    看的事实（子项目三：审核者不知道锚定，把第 2 年起的基期平移当成了引擎错误）。"""
    from ir_agent.dcf import anchored_year1

    y1 = anchored_year1(fy_rev=anchor["fy_rev"], fy_cogs=anchor["fy_cogs"],
                        base_rev=anchor["base_rev"])
    return {name: y1 for name in _CASES3}


# 分解模式：首年因子拆解合成后与锚定值相差超过这么多（营收增速或毛利率），记一条问题交审核者
ANCHOR_TOL = Decimal("0.005")
ANCHOR_NOTE = ("锚定：首年已有季报，取已公布季度实际 + 其余季度按去年同季 ×（1 + 最近一季同比，逐季打折）"
               "外推的全年值，三档相同（代码写入，不是判断）")


def anchor_y1_of(anchor: dict | None) -> tuple[Decimal, Decimal] | None:
    """首年锚定值 (营收增速, 毛利率)，四舍五入到 6 位（与 `_anchor_values` / 工作簿同口径）。
    没有锚定返回 None —— 首年回到判断项。"""
    if not anchor:
        return None
    from ir_agent.dcf import anchored_year1

    g, m = anchored_year1(fy_rev=anchor["fy_rev"], fy_cogs=anchor["fy_cogs"], base_rev=anchor["base_rev"])
    return Decimal(str(round(g, 6))), Decimal(str(round(m, 6)))


def margin_bases(a: AssumptionSet, base_margin: Decimal,
                 anchor: dict | None) -> dict[str, list[Decimal]] | None:
    """锚定开启时 `基期(毛利率)` 的按档、按年取值；没有锚定返回 None。

    **生益科技实跑**：Base 档 2026 被半年报锚定在 30.69%，2027 却回到「年报
    基期 26.47% + 累计 pp」= 25.87%，一年凭空掉 4.8pp。加法链对全部年份用同
    一个年报基期，而首年已被实际数覆盖——两个起点混用了。

    第 1 年仍用基期（该年由工作簿锚定覆盖）；第 2 年起把基期平移为
    `基期 + (锚定值 − 第 1 年公式值)`，即「让第 1 年公式结果正好等于锚定值」的
    基期（spec 2026-10-14「写计划时的补充」2）。旧加法链下就是「锚定值 − 第 1 年
    累计 pp/100」，与改动前逐位一致。
    """
    if anchor is None or a._m() is None:
        return None
    anchors = _anchor_values(anchor)
    out: dict[str, list[Decimal]] = {}
    for c in (Case.BULL, Case.BASE, Case.BEAR):
        p = _simulate(a, c, base_margin)
        if not p.margin:
            return None
        name = c.name.lower()
        shifted = p.margin0 + (anchors[name] - p.margin[0])
        out[name] = [p.margin0] + [shifted] * (len(p.margin) - 1)
    return out


def _values_for(a: AssumptionSet, case: Case) -> dict[str, list[Decimal]]:
    """某一档每个因子第 1..N 年的取值 {短名: [...]}。同一因子同一年若有重复行，
    后写入覆盖先写入（与改动前的字典推导式同一规则）。"""
    attr = {Case.BULL: "bull", Case.BASE: "base", Case.BEAR: "bear"}[case]
    m = a._m()
    short_of = {f.key: f.short for f in m.factors}
    by: dict[tuple[str, int], Decimal] = {}
    for r in a.rows:
        if r.factor_key in short_of:
            by[(short_of[r.factor_key], r.year)] = getattr(r, attr)
    years = max((y for _, y in by), default=0)
    out: dict[str, list[Decimal]] = {}
    for f in m.factors:
        seq: list[Decimal] = []
        for y in range(1, years + 1):
            if (f.short, y) not in by:
                break
            seq.append(by[(f.short, y)])
        out[f.short] = seq
    return out


def _simulate(a: AssumptionSet, case: Case, base_margin: Decimal | None,
              anchor_y1: Decimal | None = None, model: FormulaModel | None = None):
    m = model or a._m()
    base_rev = a.base_revenue
    if base_rev is None and m.legacy:
        base_rev = Decimal(1)          # 旧乘法链与尺度无关
    try:
        return simulate(m, _values_for(a, case),
                        base_factors={k: v.value for k, v in a.base_values.items()},
                        base_revenue=base_rev, base_margin=base_margin,
                        anchor_y1=anchor_y1,
                        anchor_g1=a.anchor_y1[0] if a.anchor_y1 is not None else None)
    except FormulaError as e:
        raise AssumeFailed(f"合成算不下去：{e}") from e


def synthesize(a: AssumptionSet, case: Case, base_margin: Decimal,
               bases: dict | None = None) -> tuple[list[Decimal], list[Decimal]]:
    """把因子合成回逐年营收增速与毛利率。**代码算，不是模型填。**

    若让模型自己算出结果再填进去，分解就退化成一层装饰 —— 它可以先想好
    结果，再倒推几个因子凑出来。所以这里真的从因子值算，模型只填因子。

    `bases`（`margin_bases` 的结果，锚定开启时给）第 2 年起的值是平移后的
    `基期(毛利率)`；这里把它换回该档的锚定值再推演，两者是同一件事的两种写法。

    注意: 本函数本身**不做单调性校验** —— 校验属于 `check`。
    """
    g, m = synthesize_raw(a, case, base_margin, bases)
    if a.anchor_y1 is not None and g and m:
        # 首年已有季报：首年取锚定值，三档相同（spec 2026-11-17）。因子的首年取值只是
        # 对锚定值的拆解（量 / 价 / 成本各贡献多少），不再决定首年的数。
        g, m = list(g), list(m)
        g[0], m[0] = a.anchor_y1
    return g, m


def synthesize_raw(a: AssumptionSet, case: Case, base_margin: Decimal,
                   bases: dict | None = None) -> tuple[list[Decimal], list[Decimal]]:
    """因子原样合成，首年不换成锚定值 —— 核对「首年拆解解释不解释得了锚定值」用。"""
    p = _simulate(a, case, base_margin)
    if bases:
        seq = bases[case.name.lower()]
        if len(seq) > 1 and p.margin:
            p = _simulate(a, case, base_margin,
                          anchor_y1=seq[1] - p.margin0 + p.margin[0])
    return p.growth, p.margin


_NOTE_PART = re.compile(r"((?:理由|依据)\s*[:：])")


def _basis_part(raw: str) -> str:
    """「依据：」之后的部分（遇到下一个「理由：」为止）；没写「依据」给空串。"""
    out, on = [], False
    for x in _NOTE_PART.split(raw):
        if _NOTE_PART.fullmatch(x):
            on = x.startswith("依据")
        elif on:
            out.append(x)
    return "；".join(s for s in out if s.strip())


def _note(raw: str, bases: list[Basis]) -> str:
    """第 6 字段里的散文部分：**只取走真正读进 `bases` 的那几个占位符与引文，其余一律留着**。

    写了「依据：」时只从依据部分取，理由正文一字不动 —— 此前占位符与引文不分青红皂白全删，读者看到
    「份额变化为 、营收增速高于行业」，没被采用的依据也从清单里整个消失（NVDA-1221 14 行里 13 行；
    人工批准只看这份清单）。没写「依据」的旧格式从全栏取。"""
    used = {b.ref for b in bases if b.kind is BasisKind.FACT} | {b.quote.strip() for b in bases if b.quote}

    def drop(s: str) -> str:
        s = _REF.sub(lambda m: "" if m.group(0) in used else m.group(0), s)
        return _QUOTE.sub(lambda m: "" if m.group(1).strip() in used else m.group(0), s)
    if _basis_part(raw):
        parts, on = [], False
        for x in _NOTE_PART.split(raw):
            if _NOTE_PART.fullmatch(x):
                on = x.startswith("依据")
            parts.append(drop(x) if on else x)
        t = "".join(parts)
    else:
        t = drop(raw)
    # 清单是 Markdown 表格：留下来的引文里可能有竖线，换成全角斜线免得拆坏列
    return re.sub(r"\s+", " ", t).strip(" ，,。;；|").replace("|", "／")


def _basis(raw: str) -> tuple[list[Basis], str]:
    """两标量模式的依据：账本占位符或正文原话。返回 (依据, 问题)；问题非空时
    依据为空 —— 只报事实，由审核者判断（子项目三）。

    写了「依据：」就先在那一段里找，找不到才看全栏 —— 理由里顺带提到的账本数不是依据（终审 2026-12-21 I1）。"""
    raw = raw.strip()
    seg = _basis_part(raw)
    if _REF.search(seg) or _QUOTE.search(seg):
        raw = seg
    ref = _REF.search(raw)
    if ref:
        try:
            return [Basis.fact(ref.group(0))], ""
        except InvalidBasis as e:
            return [], f"占位符不合法：{e}"
    q = _QUOTE.search(raw)
    if not q:
        return [], "缺少可核验的依据（没有正文原话或占位符）"
    try:
        return [Basis.report(q.group(1))], ""
    except InvalidBasis as e:
        return [], f"依据不合法：{e}"


# 引文核验的规范化从 sources/external.py 导入——「同一套规范化」此前
# 是三份各自为政的实现靠 docstring 互相声称，见那边的注释。
_norm = norm


# 「无数据（估计）」的识别不做成一个固定短语的死匹配——模型措辞会有
# 「无数据，取值为估计」「暂无数据，只能估计」这类变体，本文件与
# gaps.py 自己的提示词/note 里就已经这么写。只要求"无数据"与"估计"
# 两个词同时出现，不要求相邻或顺序，比死匹配一个固定句式更贴近模型
# 真实产出，同时仍然远比"随便一句散文"苛刻——两个词都不沾边的普通
# 理由句不会被误判成这条出口。
def _looks_like_estimate(raw: str) -> bool:
    return "无数据" in raw and "估计" in raw


# 「同上」类回指的识别同样不做固定短语的死匹配——模型措辞会有
# 「同上」「同上引文」「同前」「见上」「同该因子上一年」这类变体。
# 这里没有沿用 `_looks_like_estimate` 那种"两个关键词任意共现"的
# 写法：「同」「上」两个单字太容易在正常理由散文里意外同时出现
# （例如"预计营收同比上升"），共现会把一句正常理由错判成回指。
# 因此改成有限几种具体写法的并列，每一种都是模型实际会写、且不会
# 被普通散文意外命中的短语；"同…上一年/上一行/上一档"允许因子名
# 之类的短语插在中间。
_DITTO = re.compile(r"同上|同前|见上|同.{0,8}上一(?:年|行|档)")


def _looks_like_ditto(raw: str) -> bool:
    return bool(_DITTO.search(raw))


def _match_finding(fd: FactorData | None, quote: str):
    """在该因子④外部网络采集到的 Finding 里找逐字引用这段话的那一条。

    找不到返回 None——调用方据此判断这条引文到底是不是这个因子自己
    采集到的证据，而不是模型编出来、恰好看着像的一句话。"""
    if fd is None:
        return None
    qn = _norm(quote)
    if not qn:
        return None
    for finding in fd.findings:
        if qn in _norm(finding.claim):
            return finding
    return None


def _conclusion_flags(bases: list[Basis], fd: FactorData | None) -> str:
    """依据若引的是因子联网结论，带出那条结论的 ⚠（`Conclusion.flags()`）。

    按 Basis 反查而不是在 `_factor_basis` 里顺手记：「同上」的行复用上一行的
    Basis 列表，按 Basis 查自然得到同一份标记。"""
    if fd is None:
        return ""
    out: list[str] = []
    for b in bases:
        if b.kind is not BasisKind.EXTERNAL:
            continue
        hit = _match_finding(fd, b.quote)
        flags = getattr(hit, "flags", None)
        if flags is not None and (s := flags()) and s not in out:
            out.append(s)
        # #8：引的是「待采集 + 只靠检索词命中」的原文线索 —— 可能是巧合命中（NVDA「存储涨幅」
        # 命中的是采购承诺那句），门③ 那一行带 ⚠ 交人判断
        if (hit is None and getattr(fd, "clue_doubt", False) and _match_excerpt(fd, b.quote)
                and _CLUE_FLAG not in out):
            out.append(_CLUE_FLAG)
    return "；".join(out)


_CLUE_FLAG = "引的是审核判『待采集』、只靠检索词命中的原文线索，可能是巧合命中"


def _match_excerpt(fd: FactorData | None, quote: str) -> bool:
    """在②年报/③研报命中时摘出的原文片段里找这段引文。

    **只认 `fd.source_excerpt`，绝不从 `fd.note` 正则反解。**
    此前这里用非贪婪正则 `_QUOTE` 从 `fd.note`（拼给人看的展示文本，
    格式是「「摘录」——出处（说明）」）里把摘录抠出来——600584 实测
    直接击穿了这个做法：年报原文恰好嵌着一对中文弯引号（"…“创新提效、
    行深致远”…"），非贪婪匹配一遇到年报原文内部的收尾引号就把摘录
    腰斩，模型逐字引用「高端先进制造产能规模化创收」（我们自己采集
    给它的证据）因此判定"匹配不到"，连续 3 次驳回后拖累整轮降级成
    两标量模式。年报正文里出现引号是常态，不是需要额外兼容的边缘
    情况——真正的问题是把机器要精确取回的数据，塞进了一段专门为
    "给人读着顺眼"设计的格式化字符串里，再指望正则把它原样抠回来。
    `note` 的格式以后可以随便改（换措辞、调整出处写法），只要没人
    想起这里还在拿正则啃它，匹配就会静默失效。所以 `gaps.collect`
    命中②③时把摘出的原文片段额外存成独立字段 `source_excerpt`，
    这里直接用它，不再看 `note` 一眼——展示文本与机器取值的数据源
    彻底分开，才不会再被 note 格式的任何改动连累。

    对 ANNUAL/ANNOUNCE/REPORT 生效；EXTERNAL 只在「待采集」因子联网后留有线索原文时
    才有这个字段（2026-11-26）。DISCLOSED/MISSING 没有（默认空串），走别的出口。
    """
    if fd is None or fd.status not in (gaps.ANNUAL, gaps.ANNOUNCE, gaps.REPORT, gaps.EXTERNAL):
        return False
    qn = _norm(quote)
    return bool(qn) and bool(fd.source_excerpt) and qn in _norm(fd.source_excerpt)


def _factor_basis(raw: str, fd: FactorData | None,
                  as_of: date | None,
                  prior: list[Basis] | None = None) -> tuple[list[Basis], str]:
    """因子模式下依据的写法——比两标量模式（`_basis`）多三条出口。

    **返回 (依据, 问题)，不驳回**（子项目三，2026-10-15）：下面三条出口的边界
    原样保留，越界不再抛错，而是把问题作为事实交给审核者 [依据] 条目判断。

    **这两条出口要修的契约缺口**：真实联网跑出的分解式常有一多半因子
    正文一次都没提过（600584 实测：9 因子 7 个正文零命中），此前只认
    账本占位符（`[[key@period]]`）与正文逐字引用两种写法——对这类因子
    根本不存在合法的依据写法，模型连续 3 次被拒后只能把整个分解丢掉、
    退回两标量模式。

    新增的两条出口都遵循本仓库一贯的契约——**模型写引用，代码填
    事实**，与占位符本身、`_basis` 的正文引用是同一个思路，绝不让
    模型自己声明 URL/日期/来源，那等于给捏造开一扇门：

      ① 引用该因子自己采集到的证据——命中 `fd.findings` 里某条
         `Finding.claim` 就用 `Basis.external`，出处（url、抓取日期）
         直接用那条 Finding 自带的；命中②③摘出的原文片段（`fd.
         source_excerpt`——独立字段，**不是**从 `fd.note` 里正则反解，
         见 `_match_excerpt` 文档字符串）同样用 `Basis.external`，
         出处是 `gaps.collect` 早已经代码之手记下的 `fd.source_url`/
         `source_retrieved`（②是年报公告本身的下载地址，③是研报文档
         的真实 URL——都是货真价实的网络地址，不是编出来的）。

         年报片段没有直接被归到 `Basis.report`：`Basis.report` 的核验
         (`basis.validate`) 拿的是 `check()` 当时传入的 `body`——本模块
         语境下 `body` 就是研究简报正文本身，而年报原文并不在这段正文
         里，把它标成 REPORT 会在**紧接着的这次 `check()`** 就被判定
         "在正文中找不到"而驳回，反而比不给出口更糟。EXTERNAL 的核验
         在 `corpus=None` 时只查格式不查内容（`check()`/`validate()`
         从未给这里传 corpus，与 WACC 的无风险利率是同一处先例）——
         这恰恰是这里需要的性质：年报原文只在预研当轮、`sections`
         对象还在内存里时能核验一次，两阶段之间人工批准、`assumptions.
         json` 被重新读回时未必还有 `sections`（第二阶段不会重新下载
         解析年报 PDF），若沿用 REPORT 的"每次 check() 都重新核验"，
         人工批准过的年报引用会在第二阶段因为"年报没重新加载"这个纯
         环境原因被错误打回，而不是因为引文本身有问题。EXTERNAL 的
         "验一次、代码盖章后终身信任"正好避开了这个陷阱，这也是它比
         REPORT 更诚实的地方：它如实反映了"这条依据的核验窗口只有
         一次"这个事实，而不是假装每次都还能重新核验。

      ② 「无数据（估计）」——但只对这个因子**确实**是 `MISSING`（或
         干脆没被采集到，`factor_data` 里都没有它这一项）时才开放，
         返回空的依据列表，不构造任何 Basis：没有证据就是没有证据，
         硬凑一个看似合规的 Basis 反而是在掩盖"这里其实没有依据"这
         件事。是否合法在这里（模型刚生成、`fd` 还是这一轮真实采集
         结果时）判一次，之后不再回头复查——跟出口①的"验一次、之后
         信任"是同一个道理，且第二阶段本来就没有 `factor_data` 可查。

      ③ 「同上」——**这是本次要修的失败场景本身**：真实联网跑出的
         分解式常有 9 个因子、预测期 5 年，要填 45 行。依据在语义上
         是"每个因子一份"（证明这个因子的数据来源），逐年不同的只是
         理由（判断）；要求同一段年报引文原样抄 5 遍、9 个因子就是
         45 遍，本身就是冗余。600584 实测：模型第 2 年起试图用「依据：
         同上引文」缩写，被本函数判"缺少可核验的依据"直接驳回（既
         无占位符也无「…」引号引文，也不是「无数据…估计」）。

         含义精确定为：**与该因子（同一 `factor_key`）上一行的依据
         相同**——不是"文本里紧邻的上一行"，那可能是别的因子，会有
         歧义，而歧义出现在一个负责"可核验"的机制里不能接受。由
         `_parse_factors` 按因子分别记录上一行，把那条**已经核验
         过**的 `Basis` 列表原样传进来（`prior` 参数），这里直接复用
         同一批 `Basis` 对象，审计链条不受损——与占位符、出口①的
         "模型写引用，代码填事实"是同一个契约：模型只负责说"跟哪一行
         一样"，取值仍然是代码从已核验过的数据里复制出来的，不是模型
         自己声明的。

         该因子**没有上一行**时（`prior is None`，比如第 1 年就写
         「同上」）必须驳回——第一次出现该因子必须给出完整依据，不能
         凭空回指一个不存在的"上一行"。

         **注意不要误伤**：这条出口排在 ref/quote 两条出口**之后**
         判断——一行里如果同时给了真实引文（`[[...]]` 或「…」）和
         "同上"字样，前两条出口会先命中并 return，不会走到这里，
         因此以真实引文为准。

    写了「依据：」就先在那一段里找这几条出口，一条都没有才看全栏（终审 2026-12-21 I1）：此前取全栏第一个
    占位符，常取到理由里顺带提到的账本数，真正写的引文、「无数据（估计）」「同上」反而被盖掉。
    """
    raw = raw.strip()
    seg = _basis_part(raw)
    if _REF.search(seg) or _QUOTE.search(seg) or _looks_like_estimate(seg) or _looks_like_ditto(seg):
        raw = seg
    ref = _REF.search(raw)
    if ref:
        try:
            return [Basis.fact(ref.group(0))], ""
        except InvalidBasis as e:
            return [], f"占位符不合法：{e}"

    q = _QUOTE.search(raw)
    if q:
        quote = q.group(1)
        finding = _match_finding(fd, quote)
        if finding is not None:
            url_for = getattr(finding, "url_for", None)      # 一条结论引多篇文章时，挂引文真正出自的那篇
            return [Basis.external(url=url_for(quote) if url_for else finding.url, quote=quote.strip(),
                                   retrieved=as_of)], ""
        if _match_excerpt(fd, quote):
            if not fd.source_url:
                # 内部一致性错误，不是模型的问题——gaps.collect 命中②③时理应
                # 同时记下 source_url。如实报告，按正文引用处理。
                return [], ("引用的年报/研报片段缺失真实出处（factor_data 内部"
                            "不一致：source_url 为空，代码问题）")
            return [Basis.external(url=fd.source_url, quote=quote.strip(),
                                   retrieved=fd.source_retrieved or as_of)], ""
        try:
            return [Basis.report(quote)], ""
        except InvalidBasis as e:
            return [], f"依据不合法：{e}"

    if _looks_like_estimate(raw):
        if fd is None or fd.status == gaps.MISSING:
            return [], ""
        return [], (f"写了「无数据（估计）」，但该因子的采集状态是「{fd.status}」，"
                    f"不是「{gaps.MISSING}」")

    if _looks_like_ditto(raw):
        if prior is None:
            return [], "写了「同上」，但这是该因子读进来的第一行，没有上一行可回指"
        return list(prior), ""

    return [], ("缺少可核验的依据（没有正文原话、账本占位符、该因子采集到的证据"
                "引文、「无数据（估计）」或「同上」）")


# 隐含份额的阻断阈值。
#
# **生益科技 600183 实测。** 分解式「营收 = 销量增速 × 售价增速 × 高频高速
# 收入增速」重复计算（销量×售价已是收入），三个约 20% 的因子相乘得到中性档
# 71.75%，五年累计 8.05 倍 —— 而它过了全部闸门: 单位检查、三表勾稽、140 格
# 复算、每股价值量级对账（183/130 = 1.4 倍，在容差内）、人工门。
#
# **71.75% 看不出荒谬，「隐含市占率 39.2%」看得出。** 这道检查的全部作用是
# 把见解之争换成算术之争: 不问「这个增速高不高」，问「这个份额可能吗」。
# 份额相对倍数的上限：隐含份额 ÷ 当前份额。
#
# **判据从「份额的绝对水平」改成「份额的相对倍数」。** 离线消融（10 份历史
# 判断项）证明旧判据是惰性的: 按「隐含份额 > 2×当前份额 或 > CR5」，10 份
# **一次都不触发** —— 因为阈值随份额水平走:
#
#     生益科技 份额 8.9%  → 阈值 17.8%，实测最高隐含 14.8%  永不触发
#     贵州茅台 份额 47.1% → 阈值 94.2%/CR5 81.7%，实测 46%  永不触发
#     牧原股份 份额 45.1% → 阈值 90.3%，实测 35%            永不触发
#
# 同一条规则对龙头极宽松、对小公司极严苛，而这完全是「2 倍当前份额」这个
# 形式造成的，不是想要的语义。改用相对倍数后与份额水平无关:
#
#     10 份存活样本的相对倍数 0.78 ~ 1.66   全部通过
#     那个五年 8.05 倍营收的灾难案例  4.4   触发
#
# 阈值 2.0 = 「五年里份额相对行业翻一倍」。再高的增速不是不可能，但它需要
# 人看一眼，而不是默默进模型。
SHARE_RATIO_MAX = Decimal(2)


@dataclass(frozen=True)
class ImpliedScale:
    """增速路径的算术后果。`None` 表示账本缺份额事实，算不出来就不算。"""

    rates: tuple
    multiple: Decimal               # 预测期营收累计倍数 Π(1+r)
    share_now: Decimal
    implied_share: Decimal
    industry_multiple: Decimal
    industry_growth: Decimal        # 实际用于外推的行业增速（已取下限 0）
    clamped: bool                   # 行业增速是否被下限截断
    cr5: Decimal | None

    @property
    def years(self) -> int:
        return len(self.rates)

    @property
    def blocking(self) -> bool:
        return bool(self.reason)

    @property
    def share_ratio(self) -> Decimal:
        """份额相对倍数 = 隐含份额 ÷ 当前份额。**与份额水平无关的判据。**"""
        return self.implied_share / self.share_now

    @property
    def reason(self) -> str:
        """空串 = 通过。非空 = 阻断理由，会原样进驳回信息。"""
        if self.implied_share > 1:
            return (f"隐含份额 {self.implied_share:.0%} 超过 100% —— "
                    "数学上不可能，这条增速路径自相矛盾")
        if self.cr5 is not None and self.implied_share > self.cr5:
            return (f"隐含份额 {self.implied_share:.1%} 超过当前前五名合计 "
                    f"CR5 {self.cr5:.1%} —— 等于一家吃掉接近整个头部")
        if self.share_ratio > SHARE_RATIO_MAX:
            return (f"份额相对倍数 {self.share_ratio:.2f}（隐含份额 "
                    f"{self.implied_share:.1%} ÷ 当前份额 {self.share_now:.1%}）"
                    f"超过 {SHARE_RATIO_MAX:.0f} —— 这条增速路径要求公司在"
                    f"五年内把相对行业的份额翻一倍以上")
        return ""

    def describe(self) -> str:
        """给人核对的中间量。**只给结论无从复核。**"""
        ind = (f"行业增速按 {self.industry_growth:.1%} 外推"
               if not self.clamped else
               "行业增速按 0 外推（账本里最近一期为负，照它外推五年会让行业"
               "凭空缩水、隐含份额虚高，那是外推假设的误报）")
        cr5 = (f"CR5 {self.cr5:.1%}" if self.cr5 is not None else "CR5 未取到")
        return (f"预测期营收累计 {self.multiple:.2f} 倍（{self.years} 年），"
                f"{ind}，隐含份额 {self.implied_share:.1%}"
                f"（当前份额 {self.share_now:.1%}，相对倍数 "
                f"{self.share_ratio:.2f}，{cr5}）")


def implied_scale(rates: list[Decimal], *, share_now: Decimal | None,
                  cr5: Decimal | None,
                  industry_growth: Decimal | None) -> ImpliedScale | None:
    """把增速路径换算成隐含市占率。缺份额事实则返回 None。

    行业增速取下限 0: 账本里最近一期为负时照它外推五年，行业会缩掉一半、
    隐含份额凭空翻倍 —— 那是外推假设造成的误报，不是公司的问题。取 0 的
    方向是**让隐含份额更小**，也就是更不容易阻断，与「宁可漏报不可误报」
    一致（一个常响的阻断会被学会绕过）。
    """
    if share_now is None or share_now <= 0 or not rates:
        return None
    mult = Decimal(1)
    for r in rates:
        mult *= (Decimal(1) + Decimal(r))
    g = Decimal(industry_growth or 0)
    clamped = g < 0
    if clamped:
        g = Decimal(0)
    ind = (Decimal(1) + g) ** len(rates)
    return ImpliedScale(rates=tuple(rates), multiple=mult, share_now=share_now,
                        implied_share=share_now * mult / ind,
                        industry_multiple=ind, industry_growth=g,
                        clamped=clamped, cr5=cr5)


def _latest(ledger: FactLedger, key: str, as_of: date) -> Decimal | None:
    """账本里某个 key 最新一期的值；取不到返回 None（不猜）。"""
    pers = sorted({p for k, p in ledger._facts if k == key})   # noqa: SLF001
    for per in reversed(pers):
        try:
            return ledger.get(key, per, as_of=as_of).value
        except Exception:                                      # noqa: BLE001
            continue
    return None


def _implied_for(a: AssumptionSet, ledger: FactLedger, as_of: date,
                 decomps=None):
    """中性档营收路径的隐含份额。算不出来就返回 None。"""
    if as_model(decomps) is None:
        rates = [r.base for r in sorted(a.rows, key=lambda x: x.year)
                 if r.driver == "growth"]
    else:
        bm = a.base_margin if a.base_margin is not None else Decimal(0)
        rates, _ = synthesize(a, Case.BASE, bm)
    if not rates:
        return None
    return implied_scale(
        list(rates),
        share_now=_latest(ledger, "company.market_share", as_of),
        cr5=_latest(ledger, "industry.cr5", as_of),
        # **优先用多年 CAGR，而不是最近单年。** 实测（生益科技
        # 2026-10-06）: `industry.revenue_yoy` 取到的是 AI 爆发那一年的
        # 25.8%，把一个景气年外推五年会让行业涨 3.15 倍，分母被撑大，
        # 隐含份额算出来反而低于当前份额 —— 这道检查在景气行业里接近失效。
        industry_growth=(_latest(ledger, "industry.revenue_cagr", as_of)
                         or _latest(ledger, "industry.revenue_yoy", as_of)))


# 判断项与平衡点的容差。小于它视为「采纳了平衡点」，不要求说明 ——
# 模型为了对齐小数位微调一两个基点，不该被当成偏离。
DEVIATION_TOL = Decimal("0.01")


def check_deviation(a: AssumptionSet, balances: list,
                    tol: Decimal = DEVIATION_TOL) -> list[str]:
    """判断项偏离平衡点的行。返回事实列表，**不驳回**（子项目三）：此前这里
    要求「第 7 字段」写偏离说明，而解析器从不读第 7 段 —— 规则实际变成「中性档
    必须等于平衡点」，生益科技 2026-10-15 的中性档被钉在一个单位写错的平衡点
    （pp 因子写成小数 0.035）上。现在偏离只是交给审核者 [平衡点] 条目的事实。

    **只查存在性。** 填得对不对由结构审查对账 —— 代码能确定判断的是「有没有
    填」，不是「这个理由站不站得住」。实测教训: 隐含份额检查想用算术判断一件
    该由语义判断的事，10 份存档上 10/10 惰性。

    没有平衡点（辩论失败后人工补写为空）或平衡点是纯文字（辩论①）时，这条
    检查不生效 —— 不能凭空要求说明。

    **按 `_row_label` 取名字，不要直接读 `r.factor_key`。** 两标量降级模式下
    `factor_key` 是空串，而那时辩论② 的 subjects 用的是 `DRIVERS` 的键
    （「营收增速」/「毛利率」）—— 直接比 `factor_key` 会让这条检查在降级
    路径上恒不生效，而 Global Constraints 要求它一律生效。`_row_label`
    已经做了这件事：分解模式下把 factor_key 解析成因子标签，两标量模式下
    返回中文驱动名。
    """
    from ir_agent.stance import _unit_for

    nums = [b for b in balances if getattr(b, "mid", None) is not None]
    if not nums:
        return []
    # 候选取分解式里的**全部**因子（再加各行自己的名字），不能只取有行的：某因子的行缺了时，
    # 它的平衡点会被前缀配到相近的另一行（「GPU出货量增速」→「GPU出货量」），报出不存在的偏离
    names = ({f.label for f in flat_factors(a._m() or a.decomps or [])}
             | {_row_label(r, a._m() or a.decomps or []) for r in a.rows})
    # #9：平衡点名 → 行名按缩写容错（与平衡点单位核对同一套 `_unit_for`）；对不上的丢弃；
    # 两个平衡点落到同一行就不比 —— 不猜哪个才是
    mids: dict[str, Decimal] = {}
    clash: set[str] = set()
    for b in nums:
        name = _unit_for(b.subject, {n: n for n in names})
        if name is None:
            continue
        if name in mids:
            clash.add(name)
        mids[name] = b.mid
    for name in clash:
        mids.pop(name)
    out: list[str] = []
    # 平衡点只对应一年（锚定 → 第 2 年）；其余年份的自然变化不是偏离（NVDA-1203）
    by = balance_year(a.anchor_y1 is not None)
    for r in sorted(a.rows, key=lambda x: (x.factor_key, x.year)):
        if r.year != by:
            continue
        if a.anchor_y1 is not None and not r.factor_key and r.year == 1:
            continue                     # 代码写入的锚定行：是数据，填写者改不了（终审 M1）
        name = _row_label(r, a._m() or a.decomps or [])
        mid = mids.get(name)
        if mid is None:
            continue
        if abs(r.base - mid) <= tol or r.deviation.strip():
            continue
        out.append(
            f"第 {r.year} 年「{name}」的中性档 {r.base} 偏离多空平衡点 "
            f"{mid}（容差 {tol}）（平衡点对应第 {by} 年）—— 理由栏是否说明了为什么偏离、平衡点本身的"
            "单位是否可信，由审核者判断")
    return out


@dataclass
class Facts:
    """代码对一份判断项读数、计算、核对的结果。**只是事实，不驳回**（子项目三，
    2026-10-15）：此前这里是 49 处 `AssumeFailed`，合格与否全由代码定；生益科技
    第三次调用被其中三条连挂三次、整个因子分解退回两标量。现在合格与否全部由
    判断项审核者定，代码只说它读到了什么、算出了什么、核对出了什么。

    - `problems`：交给审核者的问题（单位写法、依据核验、三档、平衡点、隐含份额……）；
    - `blocking`：真的算不下去的地方（缺年份、缺基期、重复行、公式算不动）。
      审核者判通过、这里却非空 → 停下交人工，写明算不下去在哪（spec 一）。
    """

    problems: list[str] = field(default_factory=list)
    blocking: list[str] = field(default_factory=list)

    def text(self) -> str:
        out = []
        if self.blocking:
            out += ["**算不下去的地方**："] + [f"- {x}" for x in self.blocking] + [""]
        if self.problems:
            out += ["**代码读数与核对发现的问题**（只是事实，是否要紧由你判断）："]
            out += [f"- {x}" for x in self.problems]
        return "\n".join(out) or "（代码读数与核对没有发现问题）"


def check(a: AssumptionSet, years: int, *, ledger: FactLedger, body: str,
          as_of: date, decomps: list[Decomposition] | None = None,
          base_margin: Decimal | None = None, anchor: dict | None = None,
          balances: list | None = None) -> Facts:
    """读数之后的计算与核对。**不驳回**，返回 `Facts`（并挂在 `a.facts` 上）。

    做的事与此前相同 —— 取账本基期、算锚定平移、合成三档、算隐含份额、核验
    依据、比对平衡点 —— 只是结论从「抛错退回」变成「记成事实」。第二阶段
    `run_valuation` 也调它：那里只看 `blocking`（算不下去才停），不看 `problems`。
    """
    from ir_agent import disclosed as DI
    facts = Facts(problems=list(a.read_notes))
    a.anchor_y1 = anchor_y1_of(anchor)
    model = as_model(decomps)
    if model is not None:
        a.model = model
        if a.base_margin is None:
            a.base_margin = base_margin
        _fill_from_ledger(a, ledger, as_of)
        _check_factors(a, years, decomps, base_margin, anchor, facts)
    else:
        _check_scalar(a, years, facts, anchor)
    if balances:
        facts.problems += check_deviation(a, balances)
    a.implied = None
    if not facts.blocking:
        try:
            a.implied = _implied_for(a, ledger, as_of, decomps)
        except AssumeFailed as e:
            facts.blocking.append(str(e))
    if a.implied is not None and a.implied.reason:
        facts.problems.append(f"增速路径的算术后果：{a.implied.reason}"
                              f"（{a.implied.describe()}）")
    facts.problems += _basis_problems(a, ledger=ledger, body=body, as_of=as_of,
                                      decomps=decomps)
    a.disclosed_rows = DI.compare(a.disclosed, _base_path(a), a.gap_reasons)
    from ir_agent import handoff as H
    a.handoff_rows = H.rows(a.handoff, a.handoff_replies, _judged_names(a))
    from ir_agent import moat_evidence as ME
    a.moat_hints = ME.hints(a, a.moat, (_base_path(a) or {}).get("growth")) if a.moat else []
    from ir_agent import opex_judg as OJ
    ob, op = OJ.check(a)
    facts.blocking += ob
    facts.problems += op
    from ir_agent import unit_checks                 # 单位与重复：只提示，第④步读回旧档案也不拦
    a.unit_hints = [] if facts.blocking else unit_checks.assumption_hints(a)
    facts.problems += [f"单位提示：{x}" for x in a.unit_hints]
    a.facts = facts
    return facts


def _judged_names(a: AssumptionSet) -> list[str]:
    """判断项里真能填的因子与科目名（核对「回应:」落在哪里用）。"""
    m = a._m()
    names = [x for f in m.factors for x in (f.label, f.short) if x] if m is not None else list(DRIVERS)
    return list(dict.fromkeys(names + [r.driver.split(":")[-1] for r in a.opex_rows + a.steady_rows]))


def _base_path(a: AssumptionSet) -> dict | None:
    """中性档逐年的营收增速、毛利率与费用率等（首年有锚定时已是锚定值），给已公布事项对照用。算不出返回 None。"""
    from ir_agent import opex_judg as OJ
    years = [int(m.group(0)) for x in a.labels if (m := re.search(r"20\d\d", str(x)))]
    try:
        g, m = (synthesize(a, Case.BASE, a.base_margin if a.base_margin is not None else Decimal(0), a.margin_bases)
                if a._m() is not None else (a.path("growth", Case.BASE), a.path("gm", Case.BASE)))
    except Exception:                                       # noqa: BLE001 —— 缺行、缺基期：另有「合成算不下去」在报
        return None
    if not g or len(g) != len(a.labels) or len(m) != len(g):       # 缺年份时位置对不上，不能拿来比
        return None
    g, m = [float(x) for x in g], [float(x) for x in m]
    if a.anchor_y1 is not None and g and m:
        g[0], m[0] = float(a.anchor_y1[0]), float(a.anchor_y1[1])
    n = min(len(years), len(g), len(m))
    return {"years": years[:n], "growth": g[:n], "gm": m[:n], "revenue": a.disclosed.get("base_revenue"), **OJ.base_paths(a, n)}


def path_for_diff(a: AssumptionSet) -> dict | None:
    """存盘的判断项的中性路径，**只用来比较两份稿子改没改，不能当数值用**。

    第 0 年的营收、毛利率在账本里，没存进 assumptions.json；分解式要从「上期」推时就算不出。这里补上固定的起点，两份稿子补的一样。"""
    import copy

    b = copy.copy(a)
    if b.base_revenue is None:
        b.base_revenue = Decimal(str(a.disclosed.get("base_revenue") or 1000))
    if b.base_margin is None:
        b.base_margin = Decimal("0.4")
    return _base_path(b)


def _basis_problems(a: AssumptionSet, *, ledger: FactLedger, body: str,
                    as_of: date, decomps) -> list[str]:
    """逐条核验依据。核验不过的行打上 `basis_unverified`（清单上显著标 ⚠），
    问题作为事实返回。**不分 BasisKind 一律不驳回**：此前 REPORT 已放宽为标注
    （600584：逐字引文约拦下一半产出，卡点几乎都是概括而非捏造），FACT 与
    EXTERNAL 仍致命 —— 现在三类都交审核者 [依据] 条目判断。"""
    out: list[str] = []
    if a.rows and not any(r.bases for r in a.rows) and not decomps:
        out.append("依据：未提供任何依据（两标量模式一行可核验的依据都没有）")
    for short, bv in a.base_values.items():
        if bv.source != "AI" or not bv.bases:
            continue
        probs = [p for b in bv.bases
                 for p in validate([b], ledger=ledger, body=body, as_of=as_of)]
        if probs:
            bv.basis_unverified = "；".join(probs)
            out.append(f"基期 {short} 的依据核验不过：{bv.basis_unverified}")
    for r in a.rows:
        if not r.bases:
            continue
        probs = [p for b in r.bases
                 for p in validate([b], ledger=ledger, body=body, as_of=as_of)]
        if probs:
            r.basis_unverified = "；".join(probs)
            out.append(f"{_row_label(r, a._m() or a.decomps)} 第{r.year}年的依据核验"
                       f"不过：{r.basis_unverified}")
    from ir_agent.opex_judg import TERM_TAX, row_label
    for r in getattr(a, "steady_rows", ()):              # 税率行把「有依据」当放行条件，出处必须存在
        if row_label(r) == TERM_TAX and r.bases:
            r.basis_unverified = "；".join(p for b in r.bases
                                           for p in validate([b], ledger=ledger, body=body, as_of=as_of))
            if r.basis_unverified:
                out.append(f"{TERM_TAX}的依据核验不过：{r.basis_unverified}")
    return out


def _check_scalar(a: AssumptionSet, years: int, facts: "Facts", anchor: dict | None = None) -> None:
    """两标量模式的计算前提与事实。重复行、缺年份 → 算不下去（`path()` 按年份
    排序后按下标取值，错位一格就是错数）；三档没拉开 → 事实，交审核者 [合成]。"""
    inv = {v: k for k, v in DRIVERS.items()}
    if a.anchor_y1 is not None:
        n0 = len(a.read_notes)
        _write_anchor_rows(a, inv, anchor)
        # read_notes 在 check() 开头已抄进 facts.problems；这里新增的要另外送到审核者（终审 I2）
        facts.problems += a.read_notes[n0:]
    seen: set[tuple[str, int]] = set()
    for r in a.rows:
        key = (r.driver, r.year)
        if key in seen:
            # `_parse_scalar` 已按最后一行去重；走到这里是人手改 JSON 引入的。
            facts.blocking.append(
                f"{inv.get(r.driver, r.driver)} 第 {r.year} 年出现了不止一行"
                "（path() 会整体错位一格）")
        seen.add(key)
    for cn, key in DRIVERS.items():
        got = {r.year for r in a.rows if r.driver == key}
        missing = sorted(set(range(1, years + 1)) - got)
        if missing:
            facts.blocking.append(f"{cn} 缺第 {missing} 年")
    for r in a.rows:
        if a.anchor_y1 is not None and r.year == 1:
            continue                                     # 锚定首年三档相同，是数据不是情景
        if not (r.bear < r.base < r.bull):
            facts.problems.append(
                f"第 {r.year} 年的{'营收增速' if r.driver == 'growth' else '毛利率'}"
                f"三档未拉开（悲观 {r.bear} / 中性 {r.base} / 乐观 {r.bull}，未严格递增）")


def year1_override_note(a: AssumptionSet, anchor: dict | None) -> str:
    """读回的首年值（人改过的、或旧文件里 AI 判断的）与锚定值不一致时的说明 —— **必须在 check() 之前调**，
    check() 会把两标量首年行改写成锚定值（终审 I1：人改了首年，第④步被锚定静默替换，一字不提）。

    两标量：任一档与锚定值差 > 5e-5；分解：首年拆解原样合成与锚定值差 > ANCHOR_TOL（拆解本就允许小偏差）。
    没有锚定、或一致时返回空串。"""
    y1 = anchor_y1_of(anchor)
    if y1 is None:
        return ""
    g1, m1 = y1
    if a._m() is None:
        tol = Decimal("0.00005")
        got = {drv: [r for r in a.rows if r.driver == drv and r.year == 1] for drv in ("growth", "gm")}
        vals = {drv: rs[-1] for drv, rs in got.items() if rs}
        if not vals:
            return ""
        g = vals.get("growth"); m = vals.get("gm")
        off = [(cn, r, v) for cn, r, v in (("营收增速", g, g1), ("毛利率", m, m1))
               if r is not None and any(abs(x - v) > tol for x in (r.bear, r.base, r.bull))]
        if not off:
            return ""
        parts = [f"{cn} {r.base:.2%}" for cn, r, _ in off]
    else:
        if a.base_margin is None:
            return ""
        try:
            g, m = synthesize_raw(a, Case.BASE, a.base_margin)
        except AssumeFailed:
            return ""
        if not g or not m or (abs(g[0] - g1) <= ANCHOR_TOL and abs(m[0] - m1) <= ANCHOR_TOL):
            return ""
        parts = [f"营收增速 {g[0]:.2%}", f"毛利率 {m[0]:.2%}"]
    return ("首年已有季报，取锚定值（营收增速 " f"{g1:.2%}、毛利率 {m1:.2%}）；读回的首年填写值（"
            + "、".join(parts) + "）未进模型")


def _write_anchor_rows(a: AssumptionSet, inv: dict, anchor: dict | None = None) -> None:
    """两标量模式：首年营收增速、毛利率由代码写入锚定值（三档相同）。AI 填了不同的值就覆盖，
    并在 read_notes 记一句（spec 2026-11-17：首年已有季报就用锚定值）。"""
    for drv, v in (("growth", a.anchor_y1[0]), ("gm", a.anchor_y1[1])):
        got = [r for r in a.rows if r.driver == drv and r.year == 1]
        for r in got:
            if (r.bear, r.base, r.bull) != (v, v, v):
                a.read_notes.append(f"{inv.get(drv, drv)} 第 1 年填写值 {r.bear}/{r.base}/{r.bull}，"
                                    f"已由锚定值 {v} 替换（三档相同）")
        a.rows = [r for r in a.rows if not (r.driver == drv and r.year == 1)]
        a.rows.append(Row(driver=drv, year=1, bear=v, base=v, bull=v, note=anchor_row_note(anchor)))
    a.rows.sort(key=lambda r: (r.driver, r.year))


_RATIO_HINT = re.compile(r"除以|÷|/|占比|比重")

LB_MISSING = "账本里没有（或晚于研究时点才披露）"
LB_RATIO = "线索是两个 key 相除，基期由 AI 补"


@dataclass(frozen=True)
class LedgerBase:
    """一个因子的数据线索在账本里能取到的基期（`ledger_base` 的结果）。"""

    ref: str | None                 # 「key@期间」；账本没有时为 None
    raw: Decimal | None             # 账本原值
    raw_unit: str
    value: Decimal | None           # 换算成因子单位后的值；代码不填时为 None
    reason: str                     # value 为 None 时的理由，否则为 ""


def ledger_base(f, ledger, as_of) -> LedgerBase:
    """「代码填不填这个因子的基期、填多少、为什么不填」**只在这里判断**（审查 2026-12-14 3.2）。
    阶段③④ 的 `_fill_from_ledger`、阶段② 的第 0 年试算与账本声明展示都调它 —— 此前试算用账本
    原值、填充用换算值，同一个基期两个阶段口径相反（审核者让公式里再除 10⁶，阶段③ 就除了两次）。"""
    from ir_agent import gaps

    have, _ = gaps.ledger_refs(f.source_hint, ledger, as_of) if ledger is not None else ([], [])
    if not have:
        return LedgerBase(None, None, "", None, LB_MISSING)
    key, per = have[0].rsplit("@", 1)
    fact = ledger.get(key, per, as_of=as_of)
    ref = f"{key}@{per}"
    # 线索是两个键相除（「A 除以 B」）时，第一个键不是基期值，交 AI 补填并给依据。
    # PLTR 2026-11-16：商业占比被取成商业分部收入 28.87 亿美元，第 1 年营收增速爆成千亿 %
    if len({h.rsplit("@", 1)[0] for h in have}) > 1 and _RATIO_HINT.search(f.source_hint or ""):
        return LedgerBase(ref, fact.value, fact.unit, None, LB_RATIO)
    value = _as_unit(fact, f.unit)
    if value is None:                # 单位换不了（金额填比例、币种不同、量级不明）：交 AI 补填
        return LedgerBase(ref, fact.value, fact.unit, None,
                          f"账本单位 {fact.unit} 换不成因子单位 {f.unit}，基期由 AI 补")
    return LedgerBase(ref, fact.value, fact.unit, value, "")


def _fill_from_ledger(a: AssumptionSet, ledger: FactLedger, as_of: date) -> None:
    """第 0 年取值里账本拿得到的部分（spec 2026-10-14 决定 9：账本有就用账本）。

    - 需要基期值的因子：`ledger_base` 说代码填的，按换算后的值填；
    - 营收₀：账本最近一个完整年度的营收，换算成亿元（与工作簿同口径）。
    """
    m = a._m()
    for f in m.needs_base():
        lb = ledger_base(f, ledger, as_of)
        if lb.value is None:
            continue
        a.base_values[f.short] = BaseValue(
            value=lb.value, bases=[Basis.fact(f"[[{lb.ref}]]")], source="账本")
    if a.base_revenue is None:
        pers = annual_periods(ledger, as_of, years=1)
        if pers:
            try:
                a.base_revenue = (ledger.get("revenue", pers[-1], as_of=as_of).value
                                  / Decimal(10 ** 8))
            except (KeyError, LookAheadError):
                pass


def _check_factors(a: AssumptionSet, years: int, decomps,
                   base_margin: Decimal | None, anchor: dict | None,
                   facts: "Facts") -> None:
    """分解模式下的计算前提与事实。

    重复行、缺年份、缺基期 → 算不下去；合成后三档不单调、「无数据（估计）」
    没给理由 → 事实，交审核者。**不在这里逐因子比较 bear<base<bull**：单个
    因子档位的方向因因子而异（侵蚀类因子悲观更负），由审核者 [取值] 判断。
    """
    # 读回的旧分解式：预研时的字面闸门在读回路径上一次都没跑。只对旧的乘/加
    # 分解式，结论交审核者（公式化写法本就不跑这些字面闸门）。
    if isinstance(decomps, list):
        for d in decomps:
            try:
                check_dimensions(d)
            except DecompositionInvalid as e:
                facts.problems.append(f"旧分解式的量纲检查不过：{e}")
    m = a._m()
    label_of = {f.key: f.label for f in m.factors}
    seen: set[tuple[str, int]] = set()
    for r in a.rows:
        if not r.factor_key:
            continue
        key = (r.factor_key, r.year)
        if key in seen:
            facts.blocking.append(
                f"因子「{label_of.get(r.factor_key, r.factor_key)}」第 {r.year} 年"
                "出现了不止一行（清单显示的值与参与合成的值不是同一行）")
        seen.add(key)
        if not r.bases and not r.note.strip():
            facts.problems.append(
                f"因子「{label_of.get(r.factor_key, r.factor_key)}」第 {r.year} 年"
                "没有依据也没有给理由（一个数字凭空出现在清单上）")
    for f in m.factors:
        got = {r.year for r in a.rows if r.factor_key == f.key}
        missing = sorted(set(range(1, years + 1)) - got)
        if missing:
            facts.blocking.append(f"因子「{f.label}」缺第 {missing} 年")
    lacking = [f for f in m.needs_base() if f.short not in a.base_values]
    if lacking:
        facts.blocking.append(
            "以下因子需要第 0 年（基期）的取值，账本里没有、AI 也没补："
            + "、".join(f"{f.short}（{f.label}）" for f in lacking))
    if isinstance(decomps, list):
        a.decomps = list(decomps)
    if facts.blocking:
        return
    given_margin = base_margin           # 调用方给的账本毛利率；没给时下面回落 0.10，不能拿它对账
    if base_margin is None:
        base_margin = Decimal("0.10")
    try:
        # 锚定开启时看的必须是平移后的路径——那才是建模用的。
        a.margin_bases = margin_bases(a, base_margin, anchor)
        facts.problems += _monotonic_problems(a, base_margin, a.margin_bases)
        facts.problems += _anchor_split_problems(a, base_margin)
        if m.base_computed:
            _year0_reconcile(a, base_margin, given_margin, facts)
        _venture_gaps(a, m, facts)
    except AssumeFailed as e:
        facts.blocking.append(str(e))


# 水平模式第 0 年对账（审查 2026-12-14 3.3，用户定甲方案）：第 0 年是历史，合成值必须等于报表。
# 差出数量级 = 计算错误 → 算不下去（阶段③ 退回补丁，阶段④ 签了名也停）；合理近似（分部
# 加总缺「其他」、量×价用行业均价）落在中档 → 事实交审核者。
Y0_REV_FACT, Y0_REV_BLOCK = Decimal("0.02"), Decimal("0.50")
Y0_GM_FACT, Y0_GM_BLOCK = Decimal("0.02"), Decimal("0.10")
_Y0_HINT = "多半是某个基期值或常量的单位、数量级错了（来源为账本的基期值也要查）"


def _fmt_amt(v: Decimal) -> str:
    s = f"{v:,.2f}"
    return s.rstrip("0").rstrip(".")


def _venture_gaps(a: AssumptionSet, m: FormulaModel, facts: "Facts") -> None:
    """分解式里列出的新业务，每个都要有一行「参考项」（概率、规模）；没有就告诉审核者。"""
    have = {x["name"] for x in a.ideas}
    lack = [v.name for v in m.ventures if not any(v.name in n or n in v.name for n in have)]
    if lack:
        facts.problems.append(f"分解式列出的新业务没有写「参考项」（第10年营收、利润率、概率）：{'、'.join(lack)}")


def _year0_reconcile(a: AssumptionSet, base_margin: Decimal, given_margin: Decimal | None,
                     facts: "Facts") -> None:
    p = _simulate(a, Case.BASE, base_margin)        # 第 0 年由基期因子算出，与档位无关
    unit = "亿元"                                    # ir 只做 A 股：基期营收与工作簿都按亿元计
    m = a._m()
    how = m.mode if m.mode.endswith("线") else f"{m.mode}模式"
    for ln in m.lines:                              # 业务线：由因子算出的上年营收，要等于声明的上年营收
        got = p.lines[ln.name]["revenue"][0]
        if abs(got - ln.base_revenue) > Y0_REV_FACT * max(abs(ln.base_revenue), abs(p.revenue0) / 10):
            facts.problems.append(f"业务线「{ln.name}」按基期因子算出的上年营收是 {_fmt_amt(got)} {unit}，"
                                  f"声明的上年营收是 {_fmt_amt(ln.base_revenue)} {unit}（请说明差在哪）")
    if p.revenue0 is not None:
        if a.base_revenue is None:
            facts.problems.append(f"{how}第 0 年合成营收：报表没有第 0 年营收，无法对账")
        elif a.base_revenue != 0:
            dev = p.revenue0 / a.base_revenue - 1
            if abs(dev) > Y0_REV_FACT:
                msg = (f"{how}第 0 年合成营收 {_fmt_amt(p.revenue0)} {unit}，报表 "
                       f"{_fmt_amt(a.base_revenue)} {unit}，相差 {dev:+.1%}")
                if abs(dev) > Y0_REV_BLOCK:
                    facts.blocking.append(f"{msg}：{_Y0_HINT}")
                else:
                    facts.problems.append(f"{msg}（第 0 年是历史，合成应与报表吻合；请说明差在哪）")
    if p.margin0 is not None and given_margin is not None:
        diff = p.margin0 - Decimal(given_margin)
        if abs(diff) > Y0_GM_FACT:
            msg = (f"{how}第 0 年合成毛利率 {p.margin0:.2%}，报表 {Decimal(given_margin):.2%}，"
                   f"相差 {diff * 100:+.1f} 个百分点")
            if abs(diff) > Y0_GM_BLOCK:
                facts.blocking.append(f"{msg}：{_Y0_HINT}")
            else:
                facts.problems.append(f"{msg}（第 0 年是历史，合成应与报表吻合；请说明差在哪）")


def _anchor_split_problems(a: AssumptionSet, base_margin: Decimal) -> list[str]:
    """分解模式 + 锚定：首年各因子是对锚定值的拆解。原样合成后与锚定值差超过 `ANCHOR_TOL`
    → 事实交审核者（不阻断；模型照用锚定值）。"""
    if a.anchor_y1 is None:
        return []
    g1, m1 = a.anchor_y1
    out = []
    for c in Case:
        g, m = synthesize_raw(a, c, base_margin)
        if not g or not m:
            continue
        if abs(g[0] - g1) > ANCHOR_TOL or abs(m[0] - m1) > ANCHOR_TOL:
            why = (f"填写者说明：{a.anchor_explain}" if a.anchor_explain
                   else "填写者没有说明差在哪（首年因子应按真实判断填，对不上时另起一行写锚定说明）")
            out.append(f"首年拆解（{c.value}）合成营收增速 {g[0]:.2%}、毛利率 {m[0]:.2%}，与锚定值 "
                       f"{g1:.2%}、{m1:.2%} 相差超过 {ANCHOR_TOL:.1%} —— 拆解解释不了锚定值；{why}")
    return out


def _monotonic_problems(a: AssumptionSet, base_margin: Decimal,
                        bases: dict | None) -> list[str]:
    """合成后三档是否严格拉开。**事实，不驳回** —— 交审核者 [合成] 条目（生益
    科技 2026-10-15：两个 pp 因子各自拉开，加总后第 4 年毛利率倒序；代码只会说
    「不单调」，审核者能给出「怎么拉开」）。"""
    lo, lom = synthesize(a, Case.BEAR, base_margin, bases)
    mid, midm = synthesize(a, Case.BASE, base_margin, bases)
    hi, him = synthesize(a, Case.BULL, base_margin, bases)
    out: list[str] = []
    first = 1 if a.anchor_y1 is not None else 0        # 锚定首年三档相同，是数据不是情景
    for i in range(first, len(mid)):
        if not (lo[i] < mid[i] < hi[i]):
            out.append(f"第 {i + 1} 年的营收增速合成后不单调"
                       f"（悲观 {lo[i]:.2%} / 中性 {mid[i]:.2%} / 乐观 {hi[i]:.2%}）")
    for i in range(first, len(midm)):
        if not (lom[i] < midm[i] < him[i]):
            out.append(f"第 {i + 1} 年的毛利率合成后不单调"
                       f"（悲观 {lom[i]:.2%} / 中性 {midm[i]:.2%} / 乐观 {him[i]:.2%}）")
    return out


PROMPT = """把前面的分析结论，落到 DCF 模型的判断项上。

{head}

**预测期**：{years} 年（{labels}）

**模型给出的历史参考**（仅供你判断，不要照抄）
{history}

**你的分析简报**（引文依据只能出自这里）
{brief}

**各层分析口径摘要**（供你判断，**不是可引用的正文**）
{context}

{review_note}

**平衡点由辩论② 给出，你改不了**（它已在门② 给人审过）。审核者指出平衡点单位
有误时（pp 因子写成了小数），按换算后的值对齐你的中性档、在理由里写明，换算写成
`（算式：…）`，操作数用给出的平衡点原值（如 `3.5（算式：0.035 × 100）`）——
不要另写平衡点行，代码不会读它。

**硬性要求**
- 三档必须**严格拉开**（悲观 < 中性 < 乐观）。模板默认三档同值，
  那等于没有情景 —— 拉不开的情景分析只是把同一个数抄三遍。
- {case_def}
- 每一行的第 6 段要写两样东西: **理由**（为什么是这个数）+ **依据**
  （`[[账本占位符]]` 或「简报原文」，能逐字就逐字）。理由会原样出现在待核实
  清单上，是人判断这个数合不合理的唯一线索 —— 只给依据不给理由，
  清单上就只剩一串数字和一串 key。
- 依据要**指向你的分析结论**。「取近三年 CAGR」不是理由 —— 模型已经
  这么算过了，你若只是复述它，这一步就没有发生。有价值的是「行业增速 X
  而本司份额在丢，因此基准取低于行业」这类能追溯到具体某一节的链条。
- **引文只能出自上面的「分析简报」**，摘要那几段不能引（它们不是正文）。
  拿不准就用账本占位符，那个一定核验得过。
- 预测期每一年都要给，漏掉的年份会沿用模板默认值，而那不是你的判断。
- 增速路径要讲得通：前段贴近当前现实，不要直接外推行业中枢。
- **周期行业**的最后两年要回到周期中段的价格和毛利率（中段 = 至少一个完整周期的平均），理由里写出
  你取的是哪几年的平均；不要把上年的高点或低点延续五年。
- **成长公司**的五年营收复合增速要与同等规模公司的历史对照（年份口径那一段给了 90% 分位）；
  超过它时，写明为什么这家公司是例外。
{number_rules}
"""


_SCALAR_HEAD = """**营收与毛利率**：逐年营收增速、逐年毛利率（费用率与稳态值见下一节）。
周转天数、折旧率、税率、β、债务成本等由历史财务数据校准而来，
已经算好，不需要也不应该由你改动。

对每一项、每一年给出一行：
`假设: <营收增速|毛利率> | 第N年 | <悲观> | <中性> | <乐观> | 「正文原话」或 [[占位符]]`"""


# 依据的写法规则。旧的乘/加清单与公式化清单共用这一段，不各写一份。
_BASIS_RULES = (
              "**引文只能出自三处**（「公司已公布事项」里的事实另按那一节的写法）：你的分析简报正文、账本占位符 "
              "[[key@period]]、或下表「数据」列里这个因子自己采集到的"
              "原文片段/发现。下面各节（宏观、行业、可比公司、外部资料、"
              "产业链……）、本表的因子名和单位这些表头，都只是给你判断"
              "用的上下文，**不是**可引用的正文——从里面摘一句当引文"
              "（哪怕摘的是某节小标题），审核者会看到它不是可引用的出处。",
              "**优先给出代码能直接反查的依据**：账本占位符 [[key@period]]、"
              "正文原话、下表这个因子自己采集到的证据原文、「公司已公布事项」里的事实（写成 `D4「原文」`；指引不行），或"
              "「无数据（估计）」「同上」回指——这几类代码都能反查出处。"
              "不要用省略号（…/...）缩写引文。",
              "**引文不要求逐字**：能逐字就逐字；概括也可以，但意思不能走样，"
              "数字必须照抄。代码只核对出处是否存在、数字能否找到；转述是否"
              "走样由审核者判断。不要把原文里不相邻的句子拼成一句当引文。",
              "**账本占位符要格外小心**："
              "`[[key@period]]` 必须真实指向账本里存在的事实——写错的"
              "占位符（账本里根本没有这个 key/period）是对账本的假陈述，"
              "代码会直接拦下，跟转述是否走样不是一类问题。",
              "",
              "**依据除了「正文原话」「[[占位符]]」，还有三条路——"
              "很多因子正文根本没提过，也不在账本里，这些路才是它们"
              "能拿到确凿出处的依据写法**：",
              "① 上表「数据」列若给出了具体的原文片段或「发现」，你可以"
              "可以引用那一段（能逐字就逐字），仍然写成「引文」的样子，出处（网址/"
              "抓取日期）由代码自动核对并填上——不要自己写网址或日期，"
              "写了也不会被采信。",
              "② 上表「数据」列若是「无数据」（或整行都没有），可以直接"
              "写「无数据（估计）」，但理由里**必须**说明这个估计是怎么"
              "来的（参照哪个可比公司、哪个行业惯例、哪条常识……）——"
              "「无数据」只对确实没有数据支撑的因子开放，对「已披露」"
              "「年报披露」「公告披露」「研报测算」「外部来源」的因子这么写，"
              "审核者会看到它其实有数据——不能图省事整表都写「无数据」。",
              "③ **同一个因子在不同年份的依据经常是同一段引文**"
              "（同一份年报表述往往能支撑好几个年份的判断）——从第 2 次"
              "出现该因子起，依据可以直接写「同上」「同上引文」等"
              "（措辞不拘一格，只要能看出是回指），代码会原样复用**同一"
              "个因子**上一年已经核验过的依据，不需要把引文抄一遍。"
              "**「同上」指的是同一因子上一年的依据，不是这一行上面紧邻"
              "的那一行**——那有可能是别的因子。**第一次出现该因子时"
              "必须给出完整依据**（①②或「正文原话」「[[占位符]]」"
              "之一），没有上一行可回指的「同上」，审核者会看到它没有依据。理由"
              "（为什么这一年这么判断）不受影响，仍然要每年单独写"
              "清楚——「同上」只省依据，不省理由。",
)


def _factor_head(decomps: list[Decomposition], factor_data: dict) -> str:
    """分解模式下替换 `_SCALAR_HEAD` 的提示词头部。

    **逐因子填、代码合成**——不是把「你只填这两项」换成「你只填一堆
    因子」这么简单，还要把单位规则钉死在提示词里，否则模型很容易把 pp
    填进乘法链（稼动率 85%→82% 写成 −3pp 混进变化率链）。
    """
    lines = ["**本次按驱动因子分解填写。** 分解式："]
    for d in decomps:
        lines.append(f"  {d.describe()}")
    lines += ["", "逐个因子填，代码会把它们合成回营收增速与毛利率——",
              "**不要自己算出增速或毛利率再倒推因子**，那样分解就没有意义。",
              "", "| 因子 | 单位 | 数据 |", "| --- | --- | --- |"]
    for d in decomps:
        for f in d.factors:
            fd = factor_data.get(f.key)
            if fd is None:
                st = "未采集"
            elif fd.note:
                # I2：这里此前只印状态词、不印原文片段——模型看到「年报
                # 披露」会直接当成有数据可用去填数字。「年报披露/研报
                # 测算」只是文字命中，未必真给出了数值（甚至可能命中的
                # 是一句「未披露 XX」），必须把 gaps.collect 摘出来的
                # 原文片段一起摆出来，让模型自己判断这到底是不是能当
                # 数值依据用的原文，而不是被一个状态词代为下结论。
                st = f"{fd.status}（{fd.note}）"
            else:
                st = fd.status
            # Minor-3（final-fix-D）：`fd.note` 抄的是 gaps.collect 摘出
            # 来的年报/研报原文片段——PDF 抽出的章节带表格竖线很常见，
            # 未转义的 "|" 会被当成这一行提示词表格自己的列分隔符，把
            # 单位这一列错位到别处去。转义成 markdown 认得的 "\|"。
            lines.append(f"| {_esc_pipe(f.label)} | {_esc_pipe(f.unit)} "
                        f"| {_esc_pipe(st)} |")
    lines += ["",
              "**pp 不能进乘法链**：营收链的因子一律填变化率（含稼动率）——"
              "稼动率 85%→82% 是 −3pp，但变化率是 −3.5%。",
              "毛利率链的因子一律填 pp，且**pp 一律不带 %**——"
              "写 −3，不要写 −3%（−3% 会被当成 −0.03pp，缩小 100 倍）。",
              "**pp 的参照点是基期，且是累计值，不是逐年再变一次**："
              "毛利率 = 基期 + Σpp，基期对预测期每一年都是同一个数，"
              "所以第 N 年的 pp 要填「相对基期」累计的变动，不是「相对"
              "第 N−1 年」又变了多少。例如基期 14.15%，你判断毛利率会"
              "逐年走低到 13.15%/12.15%/11.15%，三年应分别填 "
              "−1、−2、−3（相对基期累计），而不是 −1、−1、−1"
              "（那样合成出来三年会是同一个数 13.15%，不会继续下滑）。",
              "",
              *_BASIS_RULES,
              "",
              "对每一个因子、每一年给出一行：",
              "`假设: <因子名> | 第N年 | <悲观> | <中性> | <乐观> | "
              "「正文原话/证据原文」或 [[占位符]] 或 无数据（估计）"
              "或 同上`"]
    return "\n".join(lines)


def _formula_head(m: FormulaModel, factor_data: dict,
                  ledger_bases: dict | None = None) -> str:
    """公式化分解式的提示词头部（spec 2026-10-14 三）。旧的乘/加分解式仍用
    `_factor_head`，提示词与改动前一字不差。"""
    ledger_bases = ledger_bases or {}
    lines = [f"**本次按公式化分解填写（{m.mode}模式）。**",
             ("每个因子逐年填**变化**（增速、pp 变动…），营收与毛利率的第 0 年取账本。"
              if m.mode == "变化" else
              "公式里读 上期(…) 的业务线，因子逐年填**变化**（增速）；其余的线，因子逐年填**水平**（量、价、产能…），"
              "第 0 年由基期因子值代入公式算出。公司营收与毛利率由代码把各线相加、按收入加权。"
              if m.lines else
              "每个因子逐年填**水平**（量、价、成本…），第 0 年的营收与毛利率由基期"
              "因子值代入公式算出。"),
             "", "公式："]
    lines += [f"  {x}" for x in m.explain()]
    if m.lines:
        lines += ["", "业务线上年实际（营收、毛利率）：各线的增速要与它自己所在行业的增速、份额对得上，不要拿公司整体去比。"
                  "也不要把某条线上年的增速直接往后推：只按上年增速推，分线并不比公司整体推得准，上年增速越高、推得越远，错得越多。"]
        lines += [f"  {x.name}：{_fmt_amt(x.base_revenue)}，{'毛利率未披露' if x.base_margin is None else f'{x.base_margin:.1%}'}"
                  f"（{x.source}）" for x in m.lines]
    if m.ventures:
        lines += ["", "单独列示的新业务（不在公式里）：" + "、".join(v.name for v in m.ventures)
                  + "。**每个都要写一行「参考项」**，不要把它的收入放进上面任何一个因子。"]
    if m.constants:
        lines += ["", "常量："]
        lines += [f"  {c.name} = {c.value}（{c.source}）" for c in m.constants]
    lines += ["", "逐个因子填，代码会按公式把它们合成回营收增速与毛利率——",
              "**不要自己算出增速或毛利率再倒推因子**，那样分解就没有意义。",
              "", "| 短名 | 因子 | 单位 | 数据 |", "| --- | --- | --- | --- |"]
    for f in m.factors:
        fd = factor_data.get(f.key)
        st = "未采集" if fd is None else (f"{fd.status}（{fd.note}）"
                                         if fd.note else fd.status)
        lines.append(f"| {_esc_pipe(f.short)} | {_esc_pipe(f.label)} "
                     f"| {_esc_pipe(f.unit)} | {_esc_pipe(st)} |")
    need = m.needs_base()
    if need:
        have = [f for f in need if f.short in ledger_bases]
        todo = [f for f in need if f.short not in ledger_bases]
        lines += ["", "**基期值（第 0 年）**："]
        lines += [f"  - {f.short} = {ledger_bases[f.short].value}（账本，已取到）"
                  for f in have]
        if todo:
            lines.append("  - 需要你补：" + "、".join(f.short for f in todo)
                         + " —— 各补一行 `基期: <短名> | <值> | <依据>`。基期是"
                         "已经发生的实际值，单值，不分三档；依据规则与下面相同。")
    lines += ["",
              "**单位规则**：单位是变化率或 % 的，取值带 %（如 −3.5%）；单位是 pp "
              "的，填数字不带 %（如 −3）；其他单位（万吨、元/平方米…）按原数填，"
              "不带 %。",
              # 生益科技 2026-10-14：理由栏写「毛利率提升 5.47 个百分点」，表里
              # 填 0.0547 —— 公式里的 /100 再除一次，影响缩小 100 倍。
              "**pp 填的是百分点数字本身，不是小数**：毛利率提升 5.47 个百分点"
              "写 5.47，不写 0.0547（0.0547 会被当成 0.0547 个百分点，缩小 100 "
              "倍）。换成小数是公式里 /100 的事，你不用自己换。",
              "",
              *_BASIS_RULES,
              "",
              "对每一个因子、每一年给出一行（因子写短名）：",
              "`假设: <短名> | 第N年 | <悲观> | <中性> | <乐观> | "
              "「正文原话/证据原文」或 [[占位符]] 或 无数据（估计）或 同上`"]
    return "\n".join(lines)


def _anchor_prompt(anchor: dict, *, decomposed: bool) -> str:
    """首年锚定的规则、方法与本公司结果（spec 2026-11-17：告诉 AI 建模时首年怎么定）。"""
    g1, m1 = anchor_y1_of(anchor)
    k = int(anchor.get("k") or 0)
    qs = "Q1" + (f"–Q{k}" if k > 1 else "")
    lines = ["**首年锚定（代码规则，你改不了）**：首年已公布 "
             f"{qs}（{anchor.get('label') or '已披露季度'}）。建模时首年：{anchor_rule_text(anchor)}，三档相同。",
             f"本公司首年锚定结果：营收增速 {g1:.2%}、毛利率 {m1:.2%}（最近一季同比：营收 "
             f"{float(anchor.get('g_rev') or 0):+.2%}、营业成本 {float(anchor.get('g_cogs') or 0):+.2%}）。"]
    if decomposed:
        lines.append("第 1 年各因子按你对这一年的真实判断填，三档相同。代码按公式合成后与锚定值相差超过 "
                     f"{ANCHOR_TOL:.1%} 时，**不要扭曲因子去凑**：另起一行写 `锚定说明: <差在哪、为什么>`，"
                     "代码会把偏差连同你的说明交审核者。")
    else:
        lines.append("第 1 年的营收增速、毛利率不用填，代码写入锚定值。")
    lines.append("第 2 年起照常判断（三档严格拉开）；「三档严格拉开」的要求不适用于第 1 年。")
    return "\n".join(lines)


def history_text(judg: dict) -> str:
    """提示词里的「模型给出的历史参考」段（也是理由里的数字可以对照的出处之一）。"""
    g, gm = judg.get("g_stats") or (), judg.get("gm_stats") or ()
    hist = []
    if g:
        hist.append(f"  营收增速：近3年CAGR {judg.get('cagr3', 0) * 100:.1f}%、"
                    f"历史均值 {g[0] * 100:.1f}%、标准差 {g[1] * 100:.1f}pp、"
                    f"区间 {g[2] * 100:.1f}%~{g[3] * 100:.1f}%")
    if gm:
        hist.append(f"  毛利率：最近一期 "
                    f"{(judg.get('gm_hist') or [0])[-1] * 100:.1f}%、"
                    f"历史均值 {gm[0] * 100:.1f}%、标准差 {gm[1] * 100:.1f}pp、"
                    f"区间 {gm[2] * 100:.1f}%~{gm[3] * 100:.1f}%")
    return "\n".join(hist)


def build_prompt(judg: dict, labels: list[str], context: str,
                 brief: str = "", decomps=None,
                 factor_data: dict | None = None,
                 ledger_bases: dict | None = None, us: bool = False,
                 anchor: dict | None = None, year_frame: str = "",
                 notes: bool = True) -> str:
    """`notes=False` 去掉只给填写者的写作说明（审核循环说明、数字写法、待裁决说明），
    剩下的就是审核者要看的「填写者看到的资料」。"""
    m = as_model(decomps)
    if m is None:
        head = _SCALAR_HEAD
    elif m.legacy and isinstance(decomps, list):
        # 旧的乘/加分解式列表：提示词与改动前一字不差。第三次调用从 drivers.md
        # 读回的是 `FormulaModel`（旧写法翻译过来、legacy=True）—— 它没有 `.factors`
        # 列表可迭代，走公式化的头部（子项目三端到端测试抓到）。
        head = _factor_head(decomps, factor_data or {})
    else:
        head = _formula_head(m, factor_data or {}, ledger_bases)
    from ir_agent import opex_judg as OJ
    from ir_agent import value_checks as VC
    head = head + "\n\n" + OJ.prompt_section("us" if us else "cn", judg) + "\n\n" + VC.prompt(us)
    if judg.get("disclosed"):
        from ir_agent import disclosed as DI
        head = head + "\n\n" + DI.prompt(judg["disclosed"])
    if judg.get("handoff"):
        from ir_agent import handoff as H
        head = head + "\n\n" + H.prompt(judg["handoff"])
    if judg.get("moat"):
        from ir_agent import moat_evidence as ME
        head = head + "\n\n" + ME.prompt(judg["moat"])
    if anchor_y1_of(anchor) is not None:
        head = _anchor_prompt(anchor, decomposed=m is not None) + "\n\n" + head
    if year_frame:
        head = f"**年份口径**\n{year_frame}\n\n" + head
    from ir_agent import review_prompts as RP
    # 第 1 轮只需要前半段（输出全部行）；第 2、3 轮的补丁说明由审核循环自己附上。
    review_note = RP.REVIEW_NOTE.split("**只改被点名的句子**")[0].rstrip()
    from ir_agent.spread import CASE_DEF
    return PROMPT.format(head=head, case_def=CASE_DEF, years=len(labels), labels="、".join(labels),
                         history=history_text(judg) or "  （无）",
                         context=context, brief=brief or "（无）",
                         review_note=(review_note + "\n" + RP.DISPUTE_NOTE.rstrip()) if notes else "",
                         number_rules=("\n**数字的写法**（理由里引用的原文数字照此写）\n"
                                       + RP.NUMBER_RULES.split("\n", 1)[1]
                                       + "- 三档取值栏只写数值，不加 `⟨⟩`（那是你的判断，不是引用）；"
                                         "`⟨⟩` 只用在理由、依据栏里引用的原文数据上。\n")
                                      if notes else "")




def decide(client, judg: dict, labels: list[str], context: str, *,
           judge, ledger: FactLedger, body: str, as_of: date, code: str = "",
           decomps=None, factor_data: dict | None = None,
           base_margin: Decimal | None = None, anchor: dict | None = None,
           balances: list | None = None, catalog: str = "",
           method_review=(), year_frame: str = "", balance_doubts=(),
           final_judge=None, final_model: str = "none") -> AssumptionSet:
    """AI 填判断项，AI 审核（子项目三，spec 2026-10-15）。

    `client` 是填写者，`judge` 是审核者（必须显式给 —— 两个角色）。流程见
    `assume_review.fill_and_review`：代码只读数、计算、核对，把结果作为事实交给
    审核者；有致命即带着建议退回，第 2、3 轮只出补丁；算不下去是代码致命「合成失败」，
    并入循环计轮；三轮与升级后仍有争议 → `assume_review.ReviewStop(disputed=True)`，
    审核者答不全 → `ReviewStop`，都停下交人工。

    **不再退回两标量模式。** 此前因子模式连续 3 次被代码闸门拒绝就退回两标量
    （I4）—— 生益科技 2026-10-15 的因子分解就是这样丢的，而三次被拒都与分解式
    内容无关。两标量只在取不到行业分类（`decomps` 为空）时出现。
    """
    from ir_agent import assume_review

    a, res, rounds = assume_review.fill_and_review(
        client, judge, judg=judg, labels=labels, context=context, ledger=ledger,
        body=body, as_of=as_of, code=code, decomps=decomps,
        factor_data=factor_data, base_margin=base_margin, anchor=anchor,
        balances=balances, catalog=catalog, method_review=method_review, year_frame=year_frame,
        balance_doubts=balance_doubts, final_judge=final_judge, final_model=final_model)
    a.judge_rounds = rounds
    return a


def _historical_series(ledger: FactLedger, key: str, periods: list[str],
                       as_of: date) -> dict[str, Decimal]:
    """账本里某个 key 在给定期间序列上的取值。取不到就跳过——
    不用零补齐，补出来的残差是假的。"""
    out: dict[str, Decimal] = {}
    for p in periods:
        try:
            out[p] = ledger.get(key, p, as_of=as_of).value
        except (KeyError, LookAheadError):
            continue
    return out


def _change(cur: Decimal, prev: Decimal, unit: str) -> Decimal | None:
    """相邻两期水平值 → 变化（变化模式历史对账用）。换算规则与提示词里的单位
    规则同一套；其他单位换算不出来，返回 None（列入「无历史」）。"""
    if unit == "pp":
        return (cur - prev) * 100
    if unit in _PCT_UNITS:
        return cur / prev - 1 if prev != 0 else None
    return None


def _history_key(f) -> str:
    """因子在账本里的历史序列用哪个 key：数据线索里 `[[key]]` 声明的优先，
    否则按因子 key（旧分解式的口径）。"""
    from ir_agent.gaps import _KEY_DECL

    have = _KEY_DECL.findall(f.source_hint or "")
    return have[0] if have else f.key


def _reconcile_model(model: FormulaModel, ledger: FactLedger, as_of: date,
                     years: int = 5, hay: str = "") -> dict:
    """公式套回过去几年，报残差与取不到历史的因子（实现在 `backtest`）。

    某个因子在账本里完全找不到历史序列，**不能因此把它从残差报告里静默拿掉**——
    要在 `no_history` 里明说。`hay`：核对 `历史:` 行原文用的资料。
    """
    from ir_agent import backtest

    return backtest.run(model, ledger, as_of, years, hay)


def _reconcile_decomp(d: Decomposition, ledger: FactLedger,
                      as_of: date, years: int = 5) -> dict:
    """单条旧分解式的历史回算（保留给旧调用方）。翻译成公式后走同一个实现。"""
    return _reconcile_model(from_decomps([d]), ledger, as_of, years)[d.target]


def _annual_gm_hist(cal: dict) -> list:
    """`cal["judg"]["gm_hist"]` 里去掉末尾中报、只留完整年度的那一段。

    ashare_calibrate 的 `hp = ann + ([interim] if interim else [])`，
    `gm_hist` 按 `hp` 的顺序算出来，中报（如果有）只可能出现在**最后
    一项**。

    **C1：此前靠 `len(g_hist) + 1` 反推年度期数，前提是 `gm_hist` 与
    `g_hist` 各自的过滤结果长度差恰好为 1。** 但两者是各自独立过滤的
    （`gm_hist` 按「营收 *和* 营业成本」过滤，`g_hist` 只按「营收」
    过滤），而 `ashare_data.assert_modelable` 明文容忍近 5 年缺 1 年
    营业成本（`have < len(annuals) - 1` 才拒绝）——这恰好把「差 1」这
    个前提打破: 缺 1 年营业成本时 `gm_hist` 少一项、`g_hist` 不受影响，
    反推出的期数会把中报也算进「年度」里，取到中报当基期（实测 600584
    上约 32% 估值误差）；营收缺失导致 `g_hist` 少一项时，反推期数又会
    偏小，取到比最近年度更早的一年，口径同样错，且两种情形都不报错。

    **改为直接用 `cal["periods"]["annual"]` 数一遍**，并按与 `gm_hist`
    完全一致的过滤条件（`rev.get(p) and cogs.get(p)` 同时成立才计入）
    筛选，不需要也不应该从别的序列反推。

    Minor-2（final-fix-D）：这里不引用 `ashare_calibrate.py` 里
    `gm_mean = np.mean(gm_hist[:len(ann)])`（约第 254 行）当作"这么
    数是对的"的依据——查过那一行才发现它自己用的是**未经 rev/cogs
    过滤的裸 `len(ann)`**，在缺 1 年营业成本的场景下，它自己也会把
    中报算进年度均值，这正是本函数要修的那类偏差，不是可以援引的
    正确参照。这里比那处更严格（过滤条件与 `gm_hist` 完全对齐），
    但那处偏差属于 ashare-dcf 自己的问题，不在本仓库改动范围内，
    只作只读参考记在这里，不要去改 ashare-dcf。
    """
    judg = cal.get("judg") or {}
    gm_hist = judg.get("gm_hist") or []
    if not gm_hist:
        return []
    annual = (cal.get("periods") or {}).get("annual") or []
    rev = cal.get("rev") or {}
    cogs = cal.get("cogs") or {}
    n_annual = sum(1 for p in annual if rev.get(p) and cogs.get(p))
    n_annual = min(n_annual, len(gm_hist))
    return gm_hist[:n_annual]


def _base_margin_of(cal: dict) -> Decimal:
    """基期毛利率 —— 加法链的起点，**对全部预测年、全部三档都是同一个数**
    （见 drivers.compose 的文档: 「基期」是账本口径的最近一期实绩，不随
    年份滚动）。取**最近一个完整年度**的实际毛利率（`gm_hist` 掐掉末尾
    可能有的中报之后的最后一项），不由 AI 给、也不能直接拿 `gm_hist[-1]`
    ——那一项在中报期可能是中报数字，不是完整年度。

    参数是完整的 calibrate 输出 `cal`（不是 `cal["judg"]`）——C1 修复
    后年度期数要从 `cal["periods"]["annual"]` 直接数，不再从 `judg`
    内部的 `g_hist` 反推，因此需要 `cal` 顶层的 `periods`/`rev`/`cogs`。

    **没有 fallback。** 此前取不到 `gm_hist` 时会退回 `judg["gm"][0]`，
    但 `apply_to` 先跑、`to_driver_block` 后跑时，`gm[0]` 早已经是
    「基期 + 第一年 pp 增量」的合成结果——拿它当基期，会把第一年的
    增量在 1b_驱动分解 的工作表公式里再加一遍（I6）。calibrate 正常
    产出时 `gm_hist` 不会为空，为空说明上游已经出了问题，静默凑一个
    近似值只会把错误往下游藏得更深，不如直接拒绝。
    """
    annual = _annual_gm_hist(cal)
    if not annual:
        # Minor-1（final-fix-D）：`_annual_gm_hist` 在两种截然不同的
        # 原因下都会返回空列表——`gm_hist` 本身是空的，或者 `gm_hist`
        # 有值但 `cal["periods"]["annual"]`/`rev`/`cogs` 缺失、按同一
        # 过滤条件数出来的年度期数恰好是 0。此前不管哪种原因都报同一
        # 句「judg 里没有 gm_hist」——后一种情形下 `gm_hist` 明明在，
        # 排障会被指向错误的地方。按实际原因分别给话。
        gm_hist = (cal.get("judg") or {}).get("gm_hist") or []
        if not gm_hist:
            raise AssumeFailed(
                "基期毛利率取不到（judg 里没有 gm_hist）—— 不能退回 "
                "calibrate 模板给的默认预测值当基期，那本身是需要因子分解"
                "合成出来的结果，拿它当基期会把第一年的增量重复计入一次。")
        raise AssumeFailed(
            "基期毛利率取不到——judg 里的 gm_hist 有值，不是空的；是 "
            "cal 缺 periods['annual']，或其 rev/cogs 对不上（数年度期数"
            "用的是 cal 顶层的 periods/rev/cogs，按与 gm_hist 相同的过滤"
            "条件筛出来是 0 项）。请检查 calibrate 输出里这几项是否完整，"
            "同样不能退回默认预测值当基期。")
    return Decimal(str(annual[-1]))


def estimated_labels(a: AssumptionSet) -> list[str]:
    """哪些因子的取值没有证据支撑、是估计。空列表 = 都有依据。

    判据是**按理由自述归类**，不是"有没有挂依据"：理由自己写了无数据、
    取值为估计，那它就是估计，挂不挂账本占位符都一样。

    原判据 `not r.bases` 被 600584 实跑当场绕过——4 个因子的理由白纸
    黑字写着「无数据（估计）」，依据列却挂着一个真实存在、方向上沾边的
    占位符，于是它们从「没有证据支撑」的名单里消失了，五个只剩一个。
    占位符指向的事实是真的、四道闸门也都该放行，但它不支撑这个取值，
    不能拿它把"这个数是拍的"从清单上抹掉——清单是人工批准唯一能看的
    东西，**遗漏必须可见**这条约束正是在这里被绕过的。
    """
    return sorted({_row_label(r, a._m() or a.decomps) for r in a.rows
                   if r.factor_key and (not r.bases
                                        or _looks_like_estimate(r.note))})


def unverified_labels(a: AssumptionSet) -> list[str]:
    """哪些因子的哪些年份，依据没能逐字核验。空列表 = 全部核验通过。

    **单一定义。** 待核实清单（`describe()`）与最终研报的声明
    （`full._unverified_disclosure`）都用它——两处各写一遍"怎么给这些行
    起名"，早晚会分叉成人在清单上看到的和研报里写的对不上号。
    """
    return sorted({f"{_row_label(r, a._m() or a.decomps)}第{r.year}年"
                   for r in a.rows if r.factor_key and r.basis_unverified})


def apply_to(cal: dict, a: AssumptionSet, case: Case = Case.BASE) -> dict:
    """把判断项写回 calibrate 的输出，供 ashare_build 建表。

    三档分别写进 judg 的 *_scen，由 build 分列填入 Bull/Base/Bear；
    单列的 growth/gm 保留为选定档，兼容未改造的旧路径。

    **分解模式下不能再按 growth/gm 两个旧键用 `path()` 过滤。**
    `_parse_factors` 给每行 `Row.driver` 记的是分解目标本身
    （revenue/gross_margin），不是 growth/gm —— 按旧键过滤会让
    `a.path("growth", case)` 一行都匹配不上，把 calibrate 算好的模板
    悄悄覆盖成空列表（下游 ashare_build 逐年取值会直接 IndexError）。
    这里改为对每一档跑一遍 `synthesize()`，从因子合成回营收增速与
    毛利率——语义上与 to_driver_block 的 base_level 必须用同一个基期，
    否则两处各算各的，会在第一年的毛利率上重复计入一次 pp 增量。
    """
    ju = dict(cal["judg"])
    a.anchor_y1 = anchor_y1_of(anchor_from_cal(cal))
    if a._m() is not None:
        base_margin = _base_margin_of(cal)
        # 第 0 年营收按工作簿口径（亿元）——公式用到绝对金额时，ir-agent 与
        # 工作簿必须代入同一个数。
        a.base_revenue = _base_revenue_of(cal)
        # 锚定开启时毛利率第 2 年起从各档锚定水平接着走（见 margin_bases）。
        # 这里只计算：合成后单调与否是审核者在第一阶段判过的事实（子项目三）。
        bases = margin_bases(a, base_margin, anchor_from_cal(cal))
        growth_scen, gm_scen = {}, {}
        for c in Case:
            g, m = synthesize(a, c, base_margin, bases)
            growth_scen[c.name.lower()] = [float(x) for x in g]
            gm_scen[c.name.lower()] = [float(x) for x in m]
        ju["growth"] = growth_scen[case.name.lower()]
        ju["gm"] = gm_scen[case.name.lower()]
        ju["growth_scen"] = growth_scen
        ju["gm_scen"] = gm_scen
    else:
        def _p(drv, c):
            seq = [float(x) for x in a.path(drv, c)]
            if a.anchor_y1 is not None and seq:
                seq[0] = float(a.anchor_y1[0 if drv == "growth" else 1])
            return seq
        ju["growth"] = _p("growth", case)
        ju["gm"] = _p("gm", case)
        ju["growth_scen"] = {c.name.lower(): _p("growth", c) for c in Case}
        ju["gm_scen"] = {c.name.lower(): _p("gm", c) for c in Case}
    from ir_agent import opex_judg as OJ
    ju.update(OJ.judg_block(a))         # 费用率逐年三档与稳态值（没有时不写，建表按校准值）
    out = dict(cal)
    out["judg"] = ju
    if a.market == "cn" and cal.get("dcf"):
        t, why = OJ.terminal_tax(a, (cal.get("gen") or {}).get("tax"))
        if why:
            raise AssumeFailed(why)
        out["dcf"] = dict(cal["dcf"], t_term=t)
    if a.ke_adj:
        out["dcf"] = {**(out.get("dcf") or {}), "ke_adj": a.ke_adj, "ke_adj_note": f"签字时人工调整：{a.ke_why}"}
    return out


def has_model(a) -> bool:
    """这份判断项是不是按分解式填的（新写法或旧的乘/加）。"""
    m = getattr(a, "_m", None)
    return bool(m and m() is not None)


def _base_revenue_of(cal: dict) -> Decimal | None:
    """第 0 年营收（亿元）：calibrate 的最近完整年度营收。取不到返回 None。"""
    annual = (cal.get("periods") or {}).get("annual") or []
    v = (cal.get("rev") or {}).get(annual[-1]) if annual else None
    return Decimal(str(v)) if v is not None else None


def _line_block(x) -> dict:
    """一条业务线 → 工作簿要的数。`given`：第 0 年直接取声明的数（公式读 上期/基期）；None = 由基期因子代入公式。"""
    def part(fm, given):
        return fm and {"tokens": [list(t) for t in fm.tokens()], "given": float(given) if fm.lagged() else None}
    return {"name": x.name, "rev": x.rev, "gm": x.gm, "source": x.source,
            "revenue": part(x.revenue, x.base_revenue), "margin": part(x.margin, x.base_margin)}


def to_driver_block(a: AssumptionSet, cal: dict) -> dict:
    """AssumptionSet → ashare_build 要的 `drivers` 结构（schema 2，公式化）。

    公式以**已校验的记号序列**交付（`Formula.tokens()`）：`ashare-dcf` 只把记号
    换成单元格引用，**不做解析** —— 解析只在 ir-agent 一处（spec 2026-10-14 四）。

    三档顺序固定为 bull/base/bear，与工作簿 B/C/D 列绑定 ——
    顺序写反不会让验算失败，只是「选悲观」会选出乐观值。

    **基期毛利率取 `_base_margin_of`，不是 `cal["judg"]["gm"][0]`。** `apply_to`
    若已跑过，`gm[0]` 是合成之后的年度水平，拿它当基期会把第一年的增量算两遍。

    **取值规则与 synthesize 保持一致（C2 纵深防御）**：同一因子同一年若有重复行，
    后写入覆盖先写入。
    """
    m = a._m()
    base_margin = _base_margin_of(cal)
    base_rev = _base_revenue_of(cal)
    years = max((r.year for r in a.rows if r.factor_key), default=0)
    by_year_key: dict[tuple[int, str], Row] = {}
    for r in a.rows:
        if r.factor_key:
            by_year_key[(r.year, r.factor_key)] = r
    vals: dict[str, list] = {}
    for case in ("bull", "base", "bear"):
        rows_by_year = []
        for y in range(1, years + 1):
            vals_for_year = []
            for f in m.factors:
                try:
                    row = by_year_key[(y, f.key)]
                except KeyError as e:
                    # Minor-4（final-fix-D）：排障要看得出是哪个因子哪一年缺了取值。
                    raise AssumeFailed(
                        f"因子「{f.label}」第 {y} 年缺取值，无法写入 1b_驱动分解 "
                        "工作表——多半是人手改 JSON 把某个因子的年份改到了超出"
                        "预测期范围，让不同因子的年份对不上。") from e
                vals_for_year.append(float(getattr(row, case)))
            rows_by_year.append(vals_for_year)
        vals[case] = rows_by_year
    block = {
        "schema": 2, "mode": m.mode,
        "factors": [{"key": f.key, "short": f.short, "label": f.label,
                     "unit": f.unit} for f in m.factors],
        "constants": [{"name": c.name, "value": float(c.value),
                       "source": c.source} for c in m.constants],
        "formulas": {t: [list(tok) for tok in fm.tokens()]
                     for t, fm in m.formulas.items()},
        "formula_text": {t: m.describe(t) for t in m.formulas},
        **({"explain": m.explain(), "lines": [_line_block(x) for x in m.lines]} if m.lines else {}),
        "base": {"revenue": float(base_rev) if base_rev is not None else None,
                 "margin": float(base_margin),
                 "factors": {k: float(v.value) for k, v in a.base_values.items()}},
        "values": vals,
    }
    anchor = anchor_from_cal(cal)
    bases = margin_bases(a, base_margin, anchor)
    if bases:
        # 锚定开启时 `基期(毛利率)` 的按档按年取值、各档锚定后的第 1 年毛利率
        # （`上期(毛利率)` 在第 2 年取它）—— 与 apply_to 同一个函数算出，否则
        # 工作簿三档列与 apply_to 写进 judg 的数就对不上。
        block["base_levels"] = {k: [float(x) for x in v] for k, v in bases.items()}
        block["anchor_y1"] = {k: float(v) for k, v in _anchor_values(anchor).items()}
    # 首年锚定后的营收水平（三档相同）：第 2 年的 `上期(营收)` 与增速分母取它，与 `formula.simulate` 的
    # `anchor_g1` 同一条规则
    y1 = anchor_y1_of(anchor)
    block["anchor_rev_y1"] = (float(base_rev * (1 + y1[0]))
                              if y1 is not None and base_rev is not None and chains_revenue(m) else None)
    return block


