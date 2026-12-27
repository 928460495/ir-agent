"""判断项的审核者（子项目三，spec `2026-10-15-assume-judge-design.md`）。

**为什么要有审核者。** 生益科技第三次调用（2026-10-15）：第二次调用已经给出
完整的公式化分解式，第三次调用却被代码闸门连挂三次、整个因子分解退回两标量。
三次的判定者全部是代码（`assume.check` 的 49 处 `AssumeFailed`），且三次都与
分解式内容无关：平衡点单位错被偏离闸门放大、两个 pp 因子加总后倒序、代码自己
的「第 7 字段」前后矛盾。用户决定：**判断项合格与否全部由 AI 判定，代码不做
任何驳回** —— 代码只读数、计算、核对引文，把结果作为事实交给审核者。

**流程照搬子项目二**（`methodology_review`）：填写者交稿 → 代码读数与计算（不驳回）
→ 审核者按清单逐条作答（四级结论，致命必附建议，可附「补充」）→ 有致命即带着建议
退回重填，最多 3 轮 → 仍不通过停下交人工，**不再退回两标量模式**。

**原先门③ 的两道 AI 审核并进来**：`factor_review` [对账] 由 [合成] 承接；判断项
假设辩论由 [后果]、[依据] 与「补充」承接，审核者因此拿到完整账本事实目录。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from decimal import Decimal

from ir_agent import final_review as FR
from ir_agent import methodology_review as MR
from ir_agent import review_prompts as RP
from ir_agent import sentences as S
from ir_agent.spread import CASE_DEF
from ir_agent.methodology_review import (LEVELS, ReviewIncomplete, ReviewResult,
                                         Verdict)

KINDS = ("取值", "平衡点", "依据", "合成", "后果")
MAX_ROUNDS = 3              # 填写者最多写 3 轮（审核驳回才算一轮）
JUDGE_TRIES = MR.JUDGE_TRIES  # 审核者作答 1 次 + 漏答补答 2 次，不消耗填写者轮数

# 「补充：<结论>　<问题>　建议：…」—— 清单之外发现的问题（并掉假设辩论后的出口）。
_SUPP = re.compile(r"^[ \t]*[-*•·]*[ \t]*\**补充\**[ \t]*[:：]\s*(.+)$")
_SUGGEST = re.compile(r"\s*建议\s*[:：]\s*")


# 停下时底稿是哪一稿（2026-12-13 审核分工重整）：JSON 与原文出自同一稿，提示语如实写明
DRAFT_MERGED = "第 3 轮稿，已并入审核者改好的句子"
DRAFT_WRITER = "撰写者第 3 轮稿"
DRAFT_FINAL = "终审后改过一轮的稿"


class ReviewStop(MR.ReviewStop):
    """停下交人工。`last` 是最后一稿（读得出来的话），供人以它为底稿改。

    `disputed=True`：三轮审核与升级后仍有争议（spec 5.5），`disputes` 是争议条目，`loop` 是完整
    `LoopResult`（写 `*_loop.json`）。停下提示据这个标记写争议记录，不看磁盘上有没有旧文件。"""

    def __init__(self, msg: str, rounds: list, last=None, *, disputes=(), disputed: bool = False,
                 loop=None, last_draft: str = "", draft_kind: str = "", final=None):
        super().__init__(msg, rounds, last_draft=last_draft, draft_kind=draft_kind)
        self.last = last
        self.disputes = list(disputes)
        self.disputed = disputed
        self.loop = loop
        self.final = final               # `final_review.Record`：终审之后才停下的，记录要一起落盘


@dataclass
class Round:
    """一轮的完整记录：填写者原文、代码事实、审核者每次作答与逐条结论。"""

    n: int
    raw: str
    facts: str = ""
    review: ReviewResult | None = None
    incomplete: str = ""
    attempts: list = field(default_factory=list)   # [(审核者原文, 不完整原因)]


def _subject(f) -> str:
    short = getattr(f, "short", "") or ""
    return f"{short}（{f.label}）" if short and short != f.label else f.label


def checklist(a, balances=()) -> list[tuple[str, str]]:
    """代码生成「必须作答的条目」（spec 二）。两标量模式只有 [依据]、[合成]、[后果]。"""
    m = a._m()
    if m is None:
        items = [("依据", "营收增速"), ("依据", "毛利率")]
    else:
        mids = {b.subject for b in balances or ()
                if getattr(b, "mid", None) is not None}
        items = [("取值", _subject(f)) for f in m.factors]
        items += [("平衡点", _subject(f)) for f in m.factors if f.label in mids]
        items += [("依据", _subject(f)) for f in m.factors]
    items += [("合成", "营收"), ("合成", "毛利率"), ("后果", "营收路径")]
    if getattr(a, "opex_rows", None) or getattr(a, "steady_rows", None):
        # 费用率与稳态值（2026-11-16）。只在填了才扩充 —— 实跑回放与旧文件没有这两块
        from ir_agent import opex_judg as OJ
        for it in OJ.OPEX_ITEMS[a.market]:
            items += [("取值", it), ("依据", it)]
        have = {OJ.row_label(r) for r in a.steady_rows}
        for it in OJ.steady_items(a.market) + tuple(x for x in OJ.optional_items(a.market) if x in have):
            items += [("取值", it), ("依据", it)]
        items += [("合成", "营业利润率"), ("后果", "稳态营业利润率")]
    return items


def parse(raw: str, expected: list[tuple[str, str]],
          kinds: tuple = KINDS, *, require_sentences: bool = False,
          ids: bool = False, allow_missing: bool = False) -> list[Verdict]:
    """解析审核者的回答：清单条目（复用 `methodology_review.parse`）+ 选填的「补充」。

    补充行先从原文里摘掉再解析清单 —— 否则它会被并进上一条条目的理由里。补充判
    致命同样要附建议，没写算漏答。"""
    lines = raw.splitlines()
    supp = [_SUPP.match(x) for x in lines]
    body = "\n".join(x for x, m in zip(lines, supp) if not m)
    verdicts = MR.parse(body, expected, kinds=kinds,
                       require_sentences=require_sentences, ids=ids, allow_missing=allow_missing)
    extras: list[Verdict] = []
    for i, m in enumerate((m for m in supp if m), 1):
        tail = m.group(1).strip().lstrip("*")
        level = next((lv for lv in sorted(LEVELS, key=len, reverse=True)
                      if tail.startswith(lv)), None)
        if level is None:
            continue
        nature, rest_ = MR.split_nature(tail[len(level):])
        why, sug = (_SUGGEST.split(rest_, 1) + [""])[:2]
        why, sents, new = MR.split_sentences(why)
        why, sug = (" ".join(x.strip(" 　\t*：:").split()) for x in (why, sug))
        extras.append(Verdict("补充", f"第 {i} 条", level, why, suggest=sug,
                              sentences=sents, new=new, nature=nature))
    if allow_missing:                    # 最后一次补问：补充缺建议、缺句号照收
        return verdicts + extras
    bad = [v for v in extras if v.level == "致命" and not v.suggest]
    if bad:
        raise ReviewIncomplete("以下补充判为致命却没给修改建议（理由之后写「建议：…」）："
                               + "、".join(v.subject for v in bad))
    no_sent = [v for v in extras if require_sentences and v.level == "致命"
               and not v.sentences and not v.new]
    if no_sent:
        raise ReviewIncomplete("以下补充判为致命却没写句号（理由之后写「句：S3」）："
                               + "、".join(v.subject for v in no_sent))
    return verdicts + extras


RULES = """你是研究总监，正在审核一份 **DCF 判断项**（营收与毛利率驱动因子的逐年三档
取值）能不能交给建模。你不直接改数，而是逐项给结论、理由与修改建议 —— 有一项
「致命」，填写者就要按你的建议重填。代码不做任何判定：它只把读到的值、算出的
路径、引文核验的结果作为事实交给你，要不要紧由你判断。

**四级结论**（只能用这四个词）：
- **通过**：逻辑完全正确，资料能够对得上；
- **提醒**：逻辑部分正确，资料对得上，但结论较为牵强；
- **致命**：逻辑完全无法支撑结论；
- **待采集**：逻辑正确，资料尚未采集到。

提醒、致命、待采集**必须写理由**。凡涉及资料的判断，引原文「…」或账本占位符
[[key@期间]] —— 代码会核对你的引文能否在资料、账本里找到。

**每类要判什么**（下面用「类别名：」说明，作答时才写成 [类别]）：
- 取值：代码读到的值是不是填写者的本意、单位是否与因子声明一致 —— pp 是百分点
  数字本身（5.47 个百分点写 5.47），变化率是百分比；对照理由栏看（理由写
  「5.47 个百分点」、表里却是 0.0547，就是缩小了 100 倍）。三档方向与间距（侵蚀类
  因子悲观应更负）；间距是否与下面的定义一致（""" + CASE_DEF + """）；逐年路径是否讲得通；公式用 `基期(·)` 时填的应是相对基期的
  累计值，用 `上期(·)` 时是逐年变化。
- 平衡点：辩论② 的平衡点是**固定输入**（已在门② 给人审过），填写者改不了。判的
  是填写者的中性档与平衡点的关系、偏离的理由是否成立。平衡点本身的单位可疑时
  （pp 因子写成小数是常见错误），在理由里写出换算后的值，并按换算后的值判断填写者
  是否对齐 —— 不要因为平衡点自身的错误判致命，也不要建议填写者重写平衡点。
- 依据：依据能否支撑取值（引文不要求逐字，转述是否走样由你判断；代码只拦出处不存在与
  出处晚于研究时点）；「无数据（估计）」是否属实、「同上」是否合理；理由与取值是否自洽；是否
  回应了方法论审核遗留的提醒与待采集。
- 合成：代码按公式合成的三档营收增速与毛利率是否拉开、是否单调；合成路径与理由
  栏引用的参照（行业增速、历史 CAGR、同业水平）是否自洽；与首年锚定是否衔接。
  有首年锚定时（见代码事实【首年锚定】：已公布季度用实际，其余季度按最近一季同比
  外推，三档相同），第 1 年取锚定值（数据，不是情景：三档相同不算没拉开）；审核第 1 年各
  因子是否是解释得了锚定值的合理拆解（代码给出拆解合成与锚定值的偏差）。第 2 年起的毛利率
  若含基期平移，手算时要加上平移量 —— 那是代码的处理，不要当成引擎错误。
  代码的合成按稿子里的取值与基期值原样计算，不会读错：与你手算对不上（例如首年合成营收增速
  −100%），说明某个取值或基期值的数量级、单位错了（来源为「账本」的基期值也要查），判致命并
  指出是哪一项，不要归为引擎问题放过。
- 后果：5 年累计倍数、隐含市占率，放到行业格局、产能、CR5、周转与杠杆（账本事实
  目录里有）下看是否可能。分业务线时逐条线看：每条线的增长要与它自己所在行业的增速、份额对得上，
  不能拿公司整体的份额代替；销量不能超过有效产能。周期公司看最后两年有没有回到周期中段。五年增速
  超过同等规模公司 90% 分位的，看理由有没有说清为什么例外。
- 费用率（取值、依据两类下的各费用率科目）：成本项悲观 ≥ 中性 ≥ 乐观；对照代码给的逐年历史看**趋势**
  —— 处在经营杠杆释放期的公司（费用率逐年单向下降），取历史均值等于让营业利润率倒退回几年前；
  成熟公司费用率平稳，平线是合理的。
- 稳态值（取值、依据两类下的各稳态项）：公司成熟后的长期水平，第 5 年之后的过渡期按线性收敛过去。
  稳态毛利率与费用率应参照同业成熟公司；终值ROIC溢价（长期新增投资的超额回报）要与护城河
  的宽窄、能维持的年数对得上：没有护城河接近 0，窄只对应约十年，宽才支持长期为正；中性值超过 3 个百分点只有宽护城河且写明多年证据才可以，最高 6 个；过高等于把超额回报永续化。
  代码事实里的「护城河判断与多年证据」列出了对不上的地方，逐条看理由有没有回答。
- 营业利润率（合成类）：代码给的三档路径（毛利率 − 各费用率）是否与历史趋势衔接、是否单调拉开；
  稳态营业利润率（后果类）：放到同业成熟水平下看是否可能。
- 公司已公布事项（代码事实里有对照表时；写进对应因子的「取值」或「补充」）：**指引只作对照**，不能单独当依据，也不要求改数去
  凑；看差距的理由是否成立。剥离或并购、天数、已公布实际数是事实：对哪一年有影响、那一年的取值与理由有没有交代。表里写
  「没有取到」时，不能推断公司没有公布。
- 交接过来的结论（代码事实里有对照表时；写进对应因子的「取值」或「补充」）：采用的，取值里是不是真的反映了，方向与
  幅度说不说得通；不采用的，理由成不成立；代码点出的「算了两遍」「方向相反」「不会起作用」是否属实。**不采用本身不是错**，
  幅度也不必照抄。

"""
RULES += "\n" + RP.REVIEW_NUMBERS + "\n" + RP.REVIEW_BASIS + "\n" + RP.REVIEW_FORMAT


def facts_for_judge(a, *, balances=(), ledger=None, as_of=None, anchor=None,
                    judg: dict | None = None) -> str:
    """只给审核者看的、代码现算的事实（spec 二）。"""
    from ir_agent import assume

    lines = ["【每格原文与代码读数】"]
    m = a._m()
    label = ({f.key: (f.label, f.unit) for f in m.factors} if m is not None else {})
    for r in sorted(a.rows, key=lambda x: (x.factor_key or x.driver, x.year)):
        name, unit = label.get(r.factor_key, ({"growth": "营收增速", "gm": "毛利率"}
                                              .get(r.driver, r.driver), ""))
        read = " / ".join(assume._fmt_factor(v, unit) if unit else f"{v:.2%}"
                          for v in (r.bear, r.base, r.bull))
        raw = " / ".join(r.raw) if r.raw else "（无原文）"
        lines.append(f"- {name} 第{r.year}年：原文 {raw} → 读作 {read}"
                     + (f"（单位 {unit}）" if unit else ""))
    facts = getattr(a, "facts", None)
    if m is not None and facts is not None and not facts.blocking:
        lines += ["", "【代码按公式合成的三档】"]
        try:
            got = {c: assume.synthesize(a, c, a.base_margin
                                        if a.base_margin is not None else Decimal(0),
                                        a.margin_bases)
                   for c in (assume.Case.BEAR, assume.Case.BASE, assume.Case.BULL)}
            for i, cn in ((0, "营收增速"), (1, "毛利率")):
                for y in range(len(got[assume.Case.BASE][i])):
                    v = " / ".join(f"{got[c][i][y]:.2%}" for c in got)
                    lines.append(f"- 第{y + 1}年 {cn} {v}（悲观 / 中性 / 乐观）")
        except assume.AssumeFailed as e:
            lines.append(f"- 算不出来：{e}")
    if getattr(a, "opex_rows", None):
        from ir_agent import opex_judg as OJ
        gm_case: dict = {}
        try:
            if m is not None and facts is not None and not facts.blocking:
                for c, k in ((assume.Case.BEAR, "bear"), (assume.Case.BASE, "base"), (assume.Case.BULL, "bull")):
                    gm_case[k] = assume.synthesize(a, c, a.base_margin if a.base_margin is not None
                                                   else Decimal(0), a.margin_bases)[1]
            elif m is None:
                gm_case = {k: a.path("gm", c) for c, k in ((assume.Case.BEAR, "bear"),
                                                            (assume.Case.BASE, "base"),
                                                            (assume.Case.BULL, "bull"))}
        except assume.AssumeFailed:
            gm_case = {}
        for r in sorted(a.opex_rows + a.steady_rows, key=lambda x: (x.driver, x.year)):
            when = "稳态" if r.year == 0 else f"第{r.year}年"
            lines.append(f"- {OJ.row_label(r)} {when}：原文 {' / '.join(r.raw) if r.raw else '（无原文）'}"
                         f" → 读作 " + " / ".join(f"{v:.2%}" for v in (r.bear, r.base, r.bull)))
        lines += OJ.margin_lines(a, gm_case, judg)
    if anchor:
        lines += _anchor_lines(a, anchor)
    if a.implied is not None:
        lines += ["", f"【算术后果】{a.implied.describe()}"]
    bal = [b for b in balances or () if getattr(b, "mid", None) is not None]
    if bal:
        by = assume.balance_year(a.anchor_y1 is not None)     # 与 check_deviation 同一条规则
        lines += ["", f"【辩论② 多空平衡点】（对应第 {by} 年；中性档只在这一年与平衡点对照）"]
        lines += [f"- {b.subject}：悲观 {b.bear} / 平衡 {b.mid} / 乐观 {b.bull}"
                  f"（{b.note}）" for b in bal]
        if m is not None:
            from ir_agent.stance import unit_doubts
            lines += [f"- ⚠ {x}" for x in unit_doubts(bal, {**{f.short: f.unit for f in m.factors if f.short},
                                                              **{f.label: f.unit for f in m.factors}})]
    if a.method_review:
        lines += ["", "【方法论审核遗留】"] + list(a.method_review)
    if a.disclosed:
        from ir_agent import disclosed as DI
        lines += ["", "【公司已公布事项】", *DI.lines(a.disclosed, a.disclosed_rows)]
    if a.handoff:
        from ir_agent import handoff as H
        lines += ["", "【前面分析交接过来的结论与回应】", *H.lines(a.handoff, a.handoff_rows)]
    if a.moat:
        from ir_agent import moat_evidence as ME
        lines += ["", "【护城河判断与多年证据】", *ME.lines(a.moat, a.moat_hints)]
    if m is not None and ledger is not None:
        decl = MR.ledger_decl_lines(m, ledger=ledger, as_of=as_of)
        if decl:
            lines += [""] + decl
    lines += ["", "【代码读数与核对】", facts.text() if facts else "（未核对）"]
    return "\n".join(lines)


def _anchor_lines(a, anchor: dict) -> list[str]:
    """首年锚定是代码的处理，填写者改不了 —— 不告诉审核者，它用「年报基期 + 累计
    pp」手算第 2 年起的毛利率，怎么都对不上（生益科技 2026-10-17 第 1–3 轮）。

    2026-10-18 起首年按季度估算（牧原股份：旧的「已披露 ÷ 历史同期占比」把首年营收
    高估 13.6%，审核者看出来了却只能写进补充）。规则与两个同比都写给审核者。"""
    from ir_agent import assume

    order = (("bear", "悲观"), ("base", "中性"), ("bull", "乐观"))
    g1, m1 = assume.anchor_year1(anchor)["base"]
    from ir_agent import dcf
    lines = ["", "【首年锚定】（代码的处理，填写者改不了）",
             f"- 首个预测年按季度估算：{assume.anchor_rule_text(anchor)}"
             f"（最近一季同比：营收 {anchor['g_rev']:+.2%}、营业成本 {anchor['g_cogs']:+.2%}）。三档相同，"
             f"建模时第 1 年用这组值替换合成表的第 1 年：营收增速 {g1:.2%}；毛利率 {m1:.2%}"]
    doubt = dcf.anchor_range_doubt(anchor)
    if doubt:
        lines.append(f"- ⚠ 锚定疑点（代码核对，只标注不改数）：{doubt}")
    mb = a.margin_bases or {}
    if all(len(mb.get(k) or []) > 1 for k, _ in order):
        sh = "、".join(f"{cn} {(mb[k][1] - mb[k][0]) * 100:+.2f}pp" for k, cn in order)
        lines.append("- 毛利率公式用 基期(毛利率)，第 2 年起各档的基期平移为「年报基期 + "
                     f"(锚定值 − 第 1 年公式值)」：{sh} —— 合成表第 2 年起已含这个平移，"
                     "用「年报基期 + 累计 pp」手算时要加上它。")
    return lines


def review(judge, *, draft: str, materials: str, facts: str, catalog: str,
           expected: list, hay: str = "", ledger=None, as_of=None) -> ReviewResult:
    """审核者作答一次（漏答补答最多 2 次，不消耗填写者轮数）。"""
    items = "\n".join(f"- [{k}] {s}" for k, s in expected)
    base = (f"{RULES}\n**必须逐条作答的条目**\n{items}\n\n"
            f"**填写者交的判断项（原文）**\n{draft}\n\n"
            f"**只给你的、代码算出的事实**\n{facts}\n\n"
            f"**账本事实目录**（可引用的占位符）\n{catalog or '（无）'}\n\n"
            f"**填写者看到的资料**\n{materials}\n")
    prompt, last, attempts = base, "", []
    for _ in range(JUDGE_TRIES):
        raw = judge(prompt)
        try:
            verdicts = parse(raw, expected)
        except ReviewIncomplete as e:
            last = str(e)
            attempts.append((raw, last))
            prompt = f"{base}\n---\n**上一次回答不完整**：{last}\n请补全后重新输出全部条目。\n"
            continue
        attempts.append((raw, ""))
        return ReviewResult(verdicts=MR.annotate_quotes(verdicts, hay=hay, ledger=ledger,
                                                        as_of=as_of, draft=draft),
                            attempts=attempts)
    err = ReviewIncomplete(last)
    err.attempts = attempts
    raise err


def fingerprint(a) -> str:
    """判断项取值的指纹：只算因子、年、三档与基期值，不算理由与依据文字 —— 人在
    门③ 改一个错别字不该让审核失效，改一个数必须看得出来（spec 三）。"""
    rows = sorted((r.factor_key or r.driver, r.year, str(r.bear), str(r.base),
                   str(r.bull)) for r in a.rows)
    bases = sorted((k, str(v.value)) for k, v in a.base_values.items())
    blob = json.dumps([rows, bases], ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def dump_review(res: ReviewResult, *, passed: bool) -> str:
    return json.dumps({**res.to_json(), "passed": passed}, ensure_ascii=False, indent=2)


def review_markdown(res: ReviewResult, final=None) -> list[str]:
    """assumptions.md「判断项审核」一节：第几轮通过；提醒、待采集逐条列（带建议）；
    通过只给条数。"""
    c = res.counts()
    lines = ["⚖️ **判断项审核**（AI 审核者，代码未做任何判定）：", "",
             f"第 {res.rounds} 轮通过：通过 {c['通过']} 条、提醒 {c['提醒']} 条、"
             f"待采集 {c['待采集']} 条。", ""]
    lines += [f"- {v.line()}" for v in res.flagged()]
    if res.flagged():
        lines.append("")
    return lines + escalation_lines(res.escalation, final)


def escalation_lines(record, final=None) -> list[str]:
    """升级披露。终审开过改稿轮时有两段：之前那次循环的（三轮）与终审改稿的（一轮）—— 签名人要知道哪些数是
    审核者改的，不能因为后来又改了一轮就看不到前面的（代码终审 I4）。`final` 是 `final_review.Record`。"""
    from ir_agent import escalation as E
    fl = getattr(final, "loop", None)
    if fl is None:
        return E.disclosure_lines(record) if record else []
    return E.disclosure_lines(final.prior) + E.disclosure_lines(fl.escalation, rounds=1)


def rounds_markdown(rounds: list, *, title: str = "判断项审核",
                    author: str = "填写者", escalation: dict | None = None, final=None) -> str:
    """`assumptions_rounds.md` 等：每一轮的完整记录。既渲染本模块的 `Round`，也渲染统一
    审核循环的 `LoopRound`（有补丁、代码致命项、套补丁后的稿；没有 `facts` 字段）。"""
    lines = [f"# {title}：各轮记录", ""]
    for r in rounds:
        lines += [f"## 第 {r.n} 轮", "", f"### {author}原文", "", *MR._fenced(r.raw), ""]
        draft = getattr(r, "draft", None)
        if draft is not None and draft != r.raw:
            lines += ["### 本轮稿（套用补丁后）", "", *MR._fenced(draft), ""]
        patches = getattr(r, "patches", None)
        if patches:
            lines += ["### 补丁", ""] + [f"- {p.op} {p.target}" for p in patches] + [""]
        rejected = getattr(r, "rejected", None)
        if rejected:
            lines += ["### 被拒的补丁", ""] + [f"- {x}" for x in rejected] + [""]
        facts = getattr(r, "facts", "")
        if facts:
            lines += ["### 代码事实（只是事实，不驳回）", "", facts, ""]
        code = getattr(r, "code", None)
        if code:
            lines += ["### 代码核对出的致命项", ""] + [f"- {v.line()}" for v in code] + [""]
        if r.incomplete:
            lines += ["### 审核：未完成", "", r.incomplete, ""]
        if r.review:
            c = r.review.counts()
            lines += [f"### 审核：{'驳回' if r.review.fatal() else '通过'}"
                      f"（致命 {c['致命']}、提醒 {c['提醒']}、待采集 {c['待采集']}、"
                      f"通过 {c['通过']}）", ""]
            lines += [f"- {v.line()}" for v in r.review.verdicts]
            lines.append("")
        for i, att in enumerate(r.attempts, 1):
            raw, problem = att if isinstance(att, tuple) else (att, "")
            lines += [f"### 审核者原文（第 {i} 次作答）", "", *MR._fenced(raw), ""]
            if problem:
                lines += [f"→ 不完整：{problem}", ""]
    return "\n".join(lines + escalation_lines(escalation, final))


def _checked_text(text: str) -> tuple[str, str] | None:
    """一句里要核数字的部分与「本行自己的取值」（spec 5.6：理由与依据栏；本行三档取值与年份
    标签不核 —— 理由里复述本行的取值（「中性取 20%」）也不算找不到）。

    - `假设:` 行：第 6 段起（理由 + 依据）；前五段是因子、年份、三档，不核；
    - `基期:` 行：第 3 段起（依据）；取值不核；
    - `锚定说明:` 行：全句（是对偏差的说明）。
    不是这三类行返回 None，由调用方决定（同一行里句号之后的续句是理由，整句核）。"""
    from ir_agent import assume

    if (m := assume._LINE.search(text)):
        parts = assume._cells(m.group(1))
        return (parts[5] if len(parts) > 5 else ""), " ".join(parts[2:5])
    if (m := assume._BASE_LINE.search(text)):
        # 不足两栏（只写因子名、说明行、第一栏后的句号把竖线切到下一句）：没有取值可核，不崩 ——
        # 解析器记「基期一行字段不足 3 段，没读进来」交审核者（2026-12-14 ADBE-1213 阶段③ IndexError）
        parts = assume._cells(m.group(1))
        return " | ".join(parts[2:]), (parts[1] if len(parts) > 1 else "")
    if (m := assume._ANCHOR_EXPLAIN_RE.match(text)):
        return m.group(1), ""
    return None


def _row_names(a, r) -> list[str]:
    m = a._m()
    if r.factor_key and m is not None:
        f = next((f for f in m.factors if f.key == r.factor_key), None)
        if f is not None:
            return [x for x in (f.short, f.label) if x]
    return [{"growth": "营收增速", "gm": "毛利率"}.get(r.driver, r.driver)]


def _provenance_issues(k: int, text: str, a) -> list[Verdict]:
    """出处不存在 / 出处晚于研究时点是代码致命（spec 5.3、5.7）。`check()` 已逐行核验，
    结果在 `Row.basis_unverified` / `BaseValue.basis_unverified`（现在只有这两种问题）；这里
    把它映射回句子。行与句子的对应：因子名 + 年份 + 本行三档原文。"""
    from ir_agent import assume

    probs: list[str] = []
    if (m := assume._LINE.search(text)):
        parts = assume._value_cells(m.group(1), slice(2, 5))     # 与读数同口径，才能和 r.raw 比
        ym = re.search(r"\d+", parts[1]) if len(parts) > 1 else None
        if len(parts) > 5 and ym:
            for r in a.rows:
                if (r.basis_unverified and r.year == int(ym.group(0))
                        and tuple(parts[2:5]) == tuple(r.raw)
                        and assume.pick(parts[0], _row_names(a, r)) is not None):
                    probs.append(r.basis_unverified)
    elif (m := assume._BASE_LINE.search(text)):
        parts = assume._cells(m.group(1))
        for short, bv in a.base_values.items():
            if bv.basis_unverified and parts and assume.pick(parts[0], [short]) is not None:
                probs.append(bv.basis_unverified)
    if not probs:
        return []
    return [Verdict("代码", f"S{k} 出处", "致命", "；".join(dict.fromkeys(probs)),
                    suggest="改引资料里确实存在、且不晚于研究时点的出处（账本占位符要写账本里有的 "
                            "key 与期间），或删去该引用",
                    sentences=(k,), origin="code")]


def _checked_sentences(draft: str):
    """逐句给出 `(句号, 句子, 要核数字的文本, 本行取值, 是否格式行)`。

    同一行里「句号之后」的续句也是理由，整句核；写坏的占位符剥掉，合法占位符保留（numcheck 豁免
    其中的期间，算式里的按账本值重算，2026-12-13 C 类）。`code_issues` 与 `number_facts` 共用，
    保证两边句号、范围一致。"""
    in_row = False
    own = ""
    for k, sent in enumerate(S.split(draft), 1):
        got = _checked_text(sent.text)
        is_row = got is not None
        if got is not None:
            text, own = got
        else:
            text = sent.text if in_row else ""
        in_row = "\n" not in sent.sep and (in_row or is_row)
        yield k, sent, MR.strip_bad_refs(text), own, is_row


def number_facts(draft: str) -> list[str]:
    """理由、依据栏里的「未核数字」（spec 2026-12-07 数字声明制）：没加 ⟨⟩ 标签、不在引号与
    算式里的数字不核，列给审核者判断是不是数据。复述本行三档取值的数字不列。"""
    from ir_agent import numcheck

    out = []
    for k, _sent, text, own, _row in _checked_sentences(draft):
        nums = [n for n in numcheck.undeclared(text) if not (own and numcheck.has_number(
            numcheck.page_form(own), n))]
        if nums:
            out.append(f"S{k} 未核数字：{'、'.join(nums)}")
    return out


_TIERS = ("悲观", "中性", "乐观")
_OPERAND = re.compile(r"操作数 (\S+) 在")


def _own_values(draft: str) -> list[tuple[str, str, str]]:
    """本稿各 `假设:` 行的三档取值 →（取值原文，因子名，档位），按行序。"""
    from ir_agent import assume

    out = []
    for line in draft.splitlines():
        if (m := assume._LINE.search(line)):
            parts = assume._cells(m.group(1))
            out += [(cell, parts[0], tier) for tier, cell in zip(_TIERS, parts[2:5])]
    return out


def _own_note(issue, owns) -> str:
    """找不到的数等于本稿某行取值时，事实末尾注明（spec 2026-12-13「本稿自己的数」）。"""
    from ir_agent import numcheck

    n = issue.text if issue.kind == "数字找不到" else (
        (m.group(1) if (m := _OPERAND.search(issue.detail)) else "")
        if issue.kind == "算式操作数找不到" else "")
    hit = next(((f, t) for cell, f, t in owns
                if n and numcheck.has_number(numcheck.page_form(cell), n)), None)
    return f"；{n} 等于本稿 {hit[0]} {hit[1]}档" if hit else ""


def code_issues(draft: str, *, hay: str, catalog: str = "", history: str = "",
                facts=None, view=None, extra: tuple = (), ledger=None,
                as_of=None) -> list[Verdict]:
    """代码核对（统一循环，spec 5.6、5.6a）。

    1. 理由栏、依据栏里的数字与算式，对照 `hay`（简报全文 + 因子采集到的原文片段与结论）、
       `catalog`（事实目录渲染）、`history`（「历史参考」段）、`extra`（代码自己给填写者的
       数字：首年锚定提示、年份口径、账本基期值、辩论② 平衡点）与本行自己的三档取值核对；
       每句最多一条，标题带句号，同轮唯一。合法占位符保留，算式里的按 `ledger`、`as_of` 的
       账本值重算；期间标签不当数字。找不到的数是**事实**（2026-12-13 C 类），交审核者表态；
       等于本稿某行取值的，事实末尾写「；87.0 等于本稿 稳态毛利率 中性档」。
    2. 出处不存在、出处晚于研究时点（`view` 上的 `basis_unverified`）：`S{k} 出处`。
    3. `facts.blocking` 非空：合成失败（算不下去）。**不再是审核通过之后的停止出口**，
       而是和别的致命项一样计一轮、退回补丁、三轮后升级。允许补丁新增行（缺年份、缺基期）。"""
    from ir_agent import numcheck, unit_checks

    # 4. 理由与取值差 100 倍、同一项同一年填了两次（第二批第 4 项）
    out: list[Verdict] = unit_checks.row_verdicts(draft, view._m() if view is not None else None)
    if view is not None and view.disclosed:            # 5. 与公司已公布事项的对照（第二批第 2 项）
        from ir_agent import disclosed as DI
        out += DI.issues(draft, view.disclosed, view.disclosed_rows)
    if view is not None and view.handoff:              # 6. 交接过来的结论逐条回应了没有（第三批第 2 项）
        from ir_agent import handoff as H
        out += H.issues(view.handoff_rows)
    sources = [x for x in (hay, catalog, history, *extra) if x]
    owns = _own_values(draft)
    for k, sent, text, own, is_row in _checked_sentences(draft):
        if view is not None and is_row:
            out += _provenance_issues(k, sent.text, view)
        if not text.strip():
            continue
        issues = numcheck.check(text, sources + ([own] if own else []), sentence_id=k,
                                refs=numcheck.ref_values(text, ledger, as_of))
        if issues:
            out.append(Verdict(
                "代码", f"S{k} 数字核对", MR.FACT_LEVEL,
                "；".join(f"{i.kind}：{i.detail}{_own_note(i, owns)}" for i in issues)
                + "（对照简报全文、因子原文、事实目录与历史参考）",
                suggest="数字照抄简报、因子原文或事实目录里的原数，或换成账本占位符 [[key@期间]]，"
                        "或删去这个数字",
                sentences=(k,), origin="code"))
    blocking = list(getattr(facts, "blocking", None) or [])
    if blocking:
        out.append(Verdict(
            "代码", "合成失败", "致命", "；".join(blocking),
            suggest="按提示补齐缺的行（缺哪一年、哪个因子、哪个基期值），再输出",
            new=True, origin="code"))
    return out


def _blocking(a) -> list:
    return list(getattr(getattr(a, "facts", None), "blocking", None) or [])


def _stop_draft(merged, merged_text: str, rounds: list, read):
    """争议停下时存哪一稿 →（读数，原文，是哪一稿）。合成稿（升级亲改后的稿）算得下去就存它；
    否则撰写者第 3 轮稿算得下去就存那一稿；都不行存合成稿并写明缺什么（spec 2026-12-13）。
    合成稿与第 3 轮稿逐字相同（没有亲改）时叫「撰写者第 3 轮稿」。"""
    from ir_agent import review_loop as RL

    writer_text = getattr(rounds[-1], "draft", "") if rounds else ""
    same = not writer_text or writer_text == merged_text
    base = DRAFT_WRITER if same else DRAFT_MERGED
    if not _blocking(merged):
        return merged, merged_text, base
    if not same:
        try:
            w = read(writer_text)
        except RL.Unreadable:
            w = None
        if w is not None and not _blocking(w):
            return w, writer_text, DRAFT_WRITER
    return merged, merged_text, f"{base}（仍缺：{'；'.join(_blocking(merged))}，补齐后才能签）"


def _hay(body: str, factor_data: dict | None) -> str:
    """简报全文 + 各因子采集到的原文片段与结论（spec 5.6 numcheck 出处）。"""
    parts = [body]
    for fd in (factor_data or {}).values():
        parts.append(getattr(fd, "source_excerpt", "") or "")
        parts += [getattr(c, "claim", "") or "" for c in (getattr(fd, "findings", None) or [])]
    return "\n".join(x for x in parts if x)


def fill_and_review(filler, judge, *, judg: dict, labels: list[str], context: str,
                    ledger, body: str, as_of, code: str = "", decomps=None,
                    factor_data: dict | None = None, base_margin=None,
                    anchor: dict | None = None, balances=None, catalog: str = "",
                    method_review=(), max_rounds: int = MAX_ROUNDS, year_frame: str = "",
                    judge2=None, balance_doubts=(), final_judge=None, final_model: str = "none"):
    """填写 → 代码读数与计算（不驳回）→ 审核 → 汇总。返回 (AssumptionSet, ReviewResult,
    rounds)；`a.loop` 是完整 `LoopResult`。

    走统一审核循环（`review_loop.run`，spec 5.3、5.6a）：第 2、3 轮填写者只按点名的句号出
    补丁；代码核出的数字问题与「合成失败」（算不下去）并入致命项一起计轮；3 轮后仍致命 →
    升级（审核者亲改 → 第二审核者），仍未解决 → `ReviewStop(disputed=True)`，`.disputes`
    带争议列表，调用方当场停下。审核者答不全 → `ReviewStop`。模型接口错误原样抛出。
    **不退回两标量模式**：两标量只在取不到行业分类（`decomps` 为空）时出现，审核照跑。

    `final_judge`（终审，2026-12-22）：上面全部通过后再审一次，见 `_final_pass`；结果挂在 `a.final`。
    """
    from ir_agent import assume
    from ir_agent import review_loop as RL
    from ir_agent.formula import as_model

    model = as_model(decomps)
    ledger_bases = {}
    if model is not None and not model.legacy:
        probe = assume.AssumptionSet(code="", labels=[], model=model)
        assume._fill_from_ledger(probe, ledger, as_of)
        ledger_bases = probe.base_values

    def _prompt(notes: bool) -> str:
        return assume.build_prompt(judg, labels, context, brief=body, decomps=decomps,
                                   factor_data=factor_data, ledger_bases=ledger_bases,
                                   anchor=anchor, year_frame=year_frame, notes=notes)
    prompt = _prompt(True)
    materials = f"**填写者看到的资料**\n{_prompt(False)}"
    hay = _hay(body, factor_data)
    history = assume.history_text(judg)
    from ir_agent import opex_judg as OJ
    history = "\n".join([history, OJ.prompt_section("cn", judg)])
    # 代码自己给填写者看的数字：首年锚定提示、年份口径、账本基期值、辩论② 平衡点（理由里可以引用）
    extra = []
    if assume.anchor_y1_of(anchor) is not None:
        extra.append(assume._anchor_prompt(anchor, decomposed=model is not None))
    extra.append(year_frame)
    extra += [f"{k} = {bv.value}" for k, bv in (ledger_bases or {}).items()]
    extra += [f"{b.subject} {b.bear} {b.mid} {b.bull} {b.note}" for b in balances or ()]
    if judg.get("disclosed"):
        from ir_agent import disclosed as DI
        extra.append(DI.prompt(judg["disclosed"]))
    if judg.get("handoff"):                      # 理由里可以引用交接表里的幅度
        from ir_agent import handoff as H
        extra.append(H.prompt(judg["handoff"]))
    if judg.get("moat"):                         # 理由里可以引用多年证据表里的数
        from ir_agent import moat_evidence as ME
        extra.append(ME.prompt(judg["moat"]))
    last: list = [None]                      # 最后一次读得出的稿（停下时当底稿）
    seen = {"draft": ""}                     # 当前稿原文：未核数字事实按它编句号

    def _read(raw: str):
        seen["draft"] = raw
        # 补丁套用会给没有句末标点的行补「。」；读数前去掉行尾的「。」。
        text = re.sub(r"。+[ \t]*$", "", raw, flags=re.M)
        try:
            a = assume.parse(text, len(labels), decomps=decomps, factor_data=factor_data,
                             as_of=as_of)
        except assume.AssumeFailed as e:
            raise RL.Unreadable(str(e)) from e
        a.code, a.labels = code, labels
        a.factor_data = dict(factor_data or {})
        a.base_margin = base_margin
        a.method_review = list(method_review or [])
        a.disclosed = judg.get("disclosed") or {}
        a.handoff = judg.get("handoff") or {}
        a.moat = judg.get("moat") or {}
        a.rates = judg.get("rates") or {}
        a.normal_tax = (judg or {}).get("tax")
        facts = assume.check(a, len(labels), ledger=ledger, body=body, as_of=as_of,
                             decomps=decomps, base_margin=base_margin, anchor=anchor,
                             balances=balances)
        a.decomps = list(decomps) if isinstance(decomps, list) else []
        a.model = model
        if model is not None and not facts.blocking:
            a.residuals = assume._reconcile_model(model, ledger, as_of)
        last[0] = a
        return a

    stage = RL.Stage(
        name="判断项", prompt=prompt, read=_read,
        facts=lambda a: [facts_for_judge(a, balances=balances, ledger=ledger, as_of=as_of,
                                         anchor=anchor, judg=judg)] + number_facts(seen["draft"])
        # 辩论② 平衡点理由里核不上的数字（2026-12-13：记疑点交审核者，不再作废辩论）
        + [f"辩论② 平衡点理由的疑点：{x}" for x in balance_doubts],
        checklist=lambda a: checklist(a, balances),
        code_issues=lambda draft, a: code_issues(draft, hay=hay, catalog=catalog,
                                                 history=history, facts=a.facts, view=a,
                                                 extra=tuple(extra), ledger=ledger, as_of=as_of),
        rules=RULES, kinds=KINDS, materials=materials, catalog=catalog, hay=hay,
        unread=lambda line: assume.parse(line, len(labels), decomps=decomps, as_of=as_of).read_notes,
        shared=(body, context))             # 简报与各层口径；任务、格式、硬性要求留在提示词里
    try:
        loop = RL.run(filler, judge, stage, max_rounds=max_rounds, judge2=judge2,
                      ledger=ledger, as_of=as_of)
    except ReviewStop as e:
        if not isinstance(e.last, assume.AssumptionSet):
            e.last = last[0]                 # 循环给的是稿子原文；这里换成读得出的最后一稿
        raise
    if loop.disputes:
        view, text, kind = _stop_draft(loop.view, loop.draft, loop.rounds, _read)
        raise ReviewStop(
            f"判断项经三轮审核与升级仍有 {len(loop.disputes)} 项争议未解决，交人工裁决",
            list(loop.rounds), last=view, disputes=loop.disputes, disputed=True, loop=loop,
            last_draft=text, draft_kind=kind)
    rounds = list(loop.rounds)
    a, res = loop.view, _settled(loop, len(rounds))
    rec = FR.Record(FR.ASSUME, final_model, "off")
    if final_judge is not None:
        rec = _final_pass(final_judge, final_model, filler, judge, judge2, stage, loop, res, rounds, _read,
                          ledger=ledger, as_of=as_of)
        if rec.loop is not None:
            a, res = rec.loop.view, _settled(rec.loop, len(rounds))
    a.loop, a.final, a.judge_review = loop, rec, res
    return a, res, rounds


def _settled(loop, n_rounds: int) -> ReviewResult:
    res = loop.review
    res.rounds = n_rounds
    res.fingerprint = fingerprint(loop.view)
    if loop.escalated:
        from ir_agent import escalation as E
        res = E.settle(res, loop.escalation)       # 升级解决了：不带着最后一轮的致命项冒充通过
    return res


def _final_pass(final_judge, model: str, filler, judge, judge2, stage, loop, res, rounds: list, read, *,
                ledger, as_of):
    """终审（spec 2026-12-22 §5）→ `final_review.Record`。只审一次；有致命才开一轮改稿（就地接在 `rounds` 后面）。

    终审本身失败：记说明、跳过。**查出致命却没能改掉**（改稿时接口出错、改完仍有争议）：停下交人工 —— 已知有
    致命问题的稿子不能冒充通过。"""
    from dataclasses import replace

    from ir_agent import review_loop as RL
    from ir_agent.clients.claude_cli import ClaudeCliError

    rec = FR.Record(FR.ASSUME, model, draft=loop.draft)
    try:
        got = RL.audit(final_judge, stage, loop.draft, extra=FR.assume_note(res.flagged()), tries=FR.TRIES,
                       ledger=ledger, as_of=as_of)
    except (ClaudeCliError, ReviewIncomplete) as e:
        rec.status, rec.note = "skipped", f"{e.__class__.__name__}: {str(e)[:120]}"
        return rec
    if got.verdicts and all(v.level == MR.UNANSWERED_LEVEL for v in got.verdicts):
        rec.status, rec.note = "skipped", f"回答 {FR.TRIES} 次都读不出格式"
        return rec
    rec.raw = got.attempts[-1][0] if got.attempts else ""
    rec.verdicts = [v for v in got.verdicts if v.level != "通过"]
    if not rec.fatal:
        return rec
    rec.prior = dict(loop.escalation or {})
    todo = [v for v in rec.fatal if v.sentences or v.new]
    n0 = len(rounds)

    def stop(why: str, draft: str, kind: str):
        return ReviewStop(f"判断项终审查出 {len(rec.fatal)} 项致命，{why}，交人工处理：见 {FR.file_name(rec.stage)}",
                          rounds, last=read(draft), loop=rec.loop or loop, last_draft=draft, draft_kind=kind, final=rec)
    if not todo:         # 指不出句子就没法只改那几句；整稿重写会动到已审过的取值（代码终审 I2）
        rec.note = "没有指出是哪一句，未改"
        rec.unresolved = [i for i, v in enumerate(rec.verdicts) if v.level == "致命"]
        raise stop(rec.note, loop.draft, "终审时的稿（致命项未改）")
    try:
        fl = RL.run(filler, judge, stage, max_rounds=1, judge2=judge2, ledger=ledger, as_of=as_of,
                    start_draft=loop.draft, start_fatal=todo + rec.reminders)
    except (ClaudeCliError, MR.ReviewStop) as e:
        rec.note = f"改稿没完成（{e.__class__.__name__}: {str(e)[:120]}）"
        rec.unresolved = [i for i, v in enumerate(rec.verdicts) if v.level == "致命"]
        rounds += [replace(r, n=n0 + r.n) for r in getattr(e, "rounds", None) or []]
        raise stop(rec.note, loop.draft, "终审时的稿（致命项未改）") from e
    rounds += [replace(r, n=n0 + r.n) for r in fl.rounds]
    rec.loop = fl
    last = fl.rounds[-1].review.verdicts if fl.rounds and fl.rounds[-1].review else []
    rec.close_round(loop.draft, fl.draft, {(v.kind, v.subject): v.level for v in last},
                    {(d.kind, d.item) for d in fl.disputes})
    rec.disputes = len(fl.disputes)
    if fl.disputes:
        view, text, kind = _stop_draft(fl.view, fl.draft, fl.rounds, read)
        raise ReviewStop(f"判断项终审查出的致命经改稿与升级仍有 {len(fl.disputes)} 项争议未解决，交人工裁决",
                         rounds, last=view, disputes=fl.disputes, disputed=True, loop=fl, last_draft=text,
                         draft_kind=kind.replace(DRAFT_WRITER, DRAFT_FINAL).replace(DRAFT_MERGED, DRAFT_FINAL),
                         final=rec)
    if rec.unresolved:
        names = "、".join(rec.verdicts[i].subject for i in rec.unresolved)
        rec.note = f"改稿后仍没有落实：{names}"
        raise stop(rec.note, fl.draft, DRAFT_FINAL)
    return rec
