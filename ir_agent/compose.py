"""分章写研报（2026-12-28）：定论点 → 分章写 → 深度检查与补写 → 统稿 → 首页 →（辩论、改稿、终审）→ 定稿检查。

原来一次调用写完九节：标题对谁都一样，没有哪一步先定观点，也没人检查写得够不够深。设计与取舍见
`docs/design/2026-12-28-分章写作.md`。产出的正文与 `analyst.write_body` 同一形状。辩论、改稿、终审在别的模块里，全部改完后由 `finish` 再从头到尾查一遍。

**占位符契约不放宽**：每一步的输出都过 `analyst._violations`，拼起来的全文再过一次。
**做完一步存一步**（`chapters.json`）：指纹是整段提示词加模型名，前一步变了，后面的自然重做。
"""
from __future__ import annotations

import importlib
import json
import os
import re
import sys
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import Any, Callable

from ir_agent import excerpts, parallel, plan_table, sentences as S
from ir_agent.analyst import (INDUSTRY_CYCLE_RULE, PLACEHOLDER_RULES, QUOTE_OUTLOOK_RULE, AnalystRefused,
                              FactCatalog, _violations, is_cosmetic, strip_preamble)
from ir_agent.citation import REF_RE, audit_bare_numbers
from ir_agent.stage4_ckpt import fingerprint

Client = Callable[[str], str]

ENV, SINGLE, CHAPTERS = "IR_REPORT_FLOW", "single", "chapters"
STORE, RECORD = "chapters.json", "写作记录.md"
FIRST_PAGE = "投资要点"
ATTEMPTS = 3
MAX_CUT = 0.15          # 统稿最多删掉全文这个比例的句子
KEEP_REFS = 0.8         # 补写后至少保留原稿这个比例的事实引用


def flow() -> str:
    """用哪种写法。写错了直接报错，不悄悄退回旧写法。"""
    v = os.environ.get(ENV, "").strip() or SINGLE
    if v not in (SINGLE, CHAPTERS):
        raise ValueError(f"{ENV}={v} 读不懂，只能是 {SINGLE} 或 {CHAPTERS}")
    return v


# ══ 每类章节：写什么、给哪些材料 ══

@dataclass(frozen=True)
class Kind:
    name: str
    brief: str
    files: tuple[str, ...]      # 材料包里的文件（按标题开头匹配）


KINDS: dict[str, Kind] = {
    "industry": Kind("行业与竞争", """\
- 这个行业在扩张还是收缩，由什么推动；公司在里面得份额还是失份额。
- 产业链要解释议价能力从哪里来：上下游谁更集中，谁说了算，最后怎样反映到毛利率。
- 竞争和护城河的判断要落到看得见的证据：集中度、价格、应收账款天数、客户集中度。哪些有数据、哪些只是定性判断，
  写清楚。
- 宏观只写和这家公司需求或成本直接相关的，不相关就不写。""",
                     ("macro_view", "strategy", "value_chain", "阶段①·宏观", "阶段①·商业周期", "阶段①·行业", "factors.json")),
    "business": Kind("业务", """\
- 钱从哪几块业务来，哪一块决定未来的增长和利润，为什么。
- 每条重要业务讲清量、价、结构中是哪一项在变，背后的原因是什么，能不能持续。""",
                     ("drivers", "strategy", "value_chain", "stance_a.md", "stance_b.md", "阶段①·分部", "阶段①·集中度",
                      "阶段①·公司公告", "factors.json")),
    "financials": Kind("财务", """\
- 利润率和净资产收益率（净利率、周转率、权益乘数）的变化由哪一项带动，对应业务里的什么事。
- 利润和现金是否匹配，差在哪里；资产负债表能不能支撑公司要做的事。
- 只写会改变判断的变化，不逐项念报表。""",
                       ("drivers", "阶段①·分部", "阶段①·可比", "阶段①·公司公告")),
    "forecast": Kind("盈利预测", """\
- 收入增速和毛利率的关键假设各是什么，每一条的理由是什么，和历史比是偏高还是偏低。
- 悲观、中性、乐观三种情形各自假设了什么，差别来自哪个判断。
- 和市场预期比，差在哪里、为什么。没有市场预期数据就直接写没有，不要用别的数字代替。市场预期只作对照，
  不能当作我们假设的依据。""",
                     ("drivers", "assumptions", "stance_", "阶段①·外部资料", "阶段①·公司公告", "factors.json")),
    "valuation": Kind("估值", """\
- 现金流折现、同行比较、公司自己的历史估值分别给出什么，彼此一致还是矛盾，矛盾来自哪里。三种方法回答的问题不同：
  和现金流比、和同行比、和自己的过去比，不能互相替代。同行都贵时，比同行便宜不等于便宜。
- 三种情形各自对应的收入增速、毛利率和每股价值；估值倍数只有估值结果里给了才写。
- 估值结果与前面对行业、业务、财务的判断是否一致。不一致就写出来，并说明取舍。
- 结果有多依赖终值，在什么情况下会失真。强周期公司不能拿周期某一点的利润率推到永远；经营杠杆高、收入弹性大，
  或 β 的解释力低，都要点明。
- 有蒙特卡洛结果时，说明分布的中位数、宽窄、高于现价的概率和影响最大的三个因素，并写明波动取自公司历史，
  不是人批准的三种情形；没有生成就如实说没有。悲观、乐观约为十次里最差、最好的一次，不是概率保证；「压力情形」用原名。
- 不能用的回归只说明为什么不能用，不能拿它的数字支持或否定别的方法。
- 历史市盈率分位要和市净率、市销率分位及同期利润变化一起看，不能单凭它说贵或便宜，也不能作综合区间的两端。
- 最后给出综合区间，说明更信哪种方法、为什么。区间两端必须是某个方法已有的端点，不写平均数，不自己加减。""",
                      ("assumptions", "stance_a.md", "stance_b.md", "阶段①·可比", "阶段①·外部资料", "阶段①·折现率输入")),
    "risks": Kind("风险", """\
- 每条风险写清：发生什么事会推翻前面的哪个判断，先看哪个指标，大致什么时候能看到，影响收入、毛利率还是估值。
- 覆盖材料里已经识别的关键不确定性。不写「市场波动」这类对谁都成立的话。
- 最后用一小段集中交代数据的局限：缺什么、哪些还没有核实、对结论有什么影响。别的章不再重复。""",
                  ("strategy", "stance_", "assumptions", "争议记录_", "factors.json", "review.md")),
}
ALWAYS = ("brief.md", "sources.md")         # 每章都给；人工裁决另按标题里的字样给
REQUIRED = ("financials", "forecast", "valuation", "risks")
TAIL = ("forecast", "valuation", "risks")   # 顺序由代码保证：先预测、再估值、风险放最后
MIN_CH, MAX_CH = 5, 8

STYLE = f"""**写法**
- 中文，券商研究报告的语体，不用第一人称。先说结论，再给证据，再讲原因，最后说对收入、利润或估值意味着什么。
- 判断要明确。有依据就直接下结论，不要两边都说。依据不够时写清还缺什么。
- 每段至少说明一个「为什么」。不要只复述数字，也不要用别的说法重复已经说过的话。篇幅由内容决定，不为写长而写。
- 数字之间的比较要同一口径、同一期间。
- 引号只用于逐字引述，并在紧邻处写明出处；强调时直接写，不加引号。
{QUOTE_OUTLOOK_RULE}
{INDUSTRY_CYCLE_RULE}
- 可用事实里标明「外部引用」「预测」或写有出处的数字，可以用来说明市场规模、出货量、价格和公司指引。写清是谁统计的、
  什么口径、哪一期；不同口径的数不放在一起算。注明是转述的只作旁证，不能单独支撑假设；预测写明是谁的预测。
- 不做投资评级，不给目标价。
- 读者是投资人，看不到我们的工作过程。正文不要出现账本、占位符、材料包、判断项、门①、门②、门③、前序阶段这类内部说法，
  也不要写我们怎么审稿、改稿、采集资料，例如「终审指出」「本版未调整」「辩论平衡点」「采集阶段没有拿到」。直接写事实、判断和还缺什么数据。
- 同一个指标既有同业中位数、又有行业中位数时，全文比较用同一种；两种都要用时，写明各自是哪些公司，不能只写「中位数」。
"""
_DIRECT = "直接输出正文，不要写入文件，不要前言，不要说明你的写作过程。"
_INTERNAL = re.compile(r"(?<!分布式)账本|占位符|材料包|判断项|门[①②③④]|前序阶段")
# 说漏了工作过程。写各章时提醒改掉，最后一次还有也先收下，定稿时（`finish`）再改
_PROCESS = re.compile(r"终审(?!判|法院|裁|程序)|本版(?:没有|未|暂|不(?!同))|(?:多空)?辩论(?:得出的)?(?:的)?(?:平衡|取值|认定|认为|指出|裁|环节|记录|阶段|中)"
                       r"|多空辩论|因子采集|采集阶段|(?:没有|未|没)采集?到|质疑者|裁决者")

# ══ 材料：按章挑文件 ══

_ROW = re.compile(r"^\| [^|]+ \| ([^|]+) \| [^|]* \| [^|]* \| [^|]* \|$", re.M)
_FRESH = "（本阶段产物，尚未经人审）"


def split_pack(pack: str) -> list[tuple[str, str]]:
    """材料包 → [(文件名, 这一段原文)]；不属于任何文件的（说明、规则、层标题）文件名为空串。
    拼回去与原文逐字相同。只认说明表里列过的文件名，文件自己的小标题不会被当成分界。"""
    names = {m.group(1).strip() for m in _ROW.finditer(pack)}
    out: list[tuple[str, list[str]]] = [("", [])]
    for line in pack.splitlines(keepends=True):
        title = line[4:].strip() if line.startswith("### ") else ""
        if title in names:
            out.append((title.removesuffix(_FRESH), []))
        elif line.startswith(("## 第一层：", "## 第二层：", "## 第三层：")):
            out.append(("", []))
        out[-1][1].append(line)
    return [(n, "".join(ls)) for n, ls in out if ls]


def pick(pack: str, kind: str) -> str:
    """这一章用得到的材料。拆不开（没有材料包，只有简报）就原样全给。"""
    parts = split_pack(pack)
    if not any(n for n, _ in parts):
        return pack
    want = ALWAYS + KINDS[kind].files
    left = [n for n, _ in parts if n and not (n.startswith(want) or "人工裁决" in n)]
    text = "".join(t for n, t in parts if n not in left)
    if left:
        text += "\n\n**本章没有附上的材料**（内容在别的章处理；不要据此说资料缺失）：" + "、".join(left) + "\n"
    return text


# ══ 事实：每章只看用得到的 ══

# 报表里每章都可能用到的几个数；其余报表科目只给财务、预测、估值三章看数值
_CORE = {"revenue", "revenue_total", "revenue_ttm", "cost_of_revenue", "gross_margin", "net_margin", "roe", "net_profit",
         "net_profit_attr_parent", "net_profit_ttm", "net_profit_attr_parent_ttm", "operating_profit", "rd_expense", "capex",
         "cf_operating", "asset_turnover", "equity_multiplier", "market_cap", "last_price", "pe_ttm", "pb", "ps_ttm"}
_GROUPS = (("segment", ("seg_", "vol_")), ("macro", ("macro.", "rate.")), ("price", ("valuation.", "hist.", "beta")),
           ("external", ("cite.ext.",)), ("history", ("cite.",)))
_USES = {"industry": {"macro", "external"}, "business": {"segment", "external", "history"},
         "financials": {"segment", "line", "history"}, "forecast": {"segment", "line", "external", "history", "macro"},
         "valuation": {"line", "price"}, "risks": {"external", "price", "segment"}}


def _group(e) -> str:
    """这条事实属于哪一类；空串 = 每章都给（核心指标、行业、同行，以及认不出的）。"""
    if getattr(e, "in_table", False):       # 十年数据的年份表（`history`）整张归一类，营收这种核心指标的往年数也在内
        return "history"
    for name, heads in _GROUPS:
        if e.key.startswith(heads):
            return name
    return "line" if "." not in e.key and e.key not in _CORE else ""


def facts_for(cat: FactCatalog, kind: str, need: tuple[str, ...] = ()) -> str:
    """本章的事实清单：用得到的给数值，其余只列名称和占位符。少给的是数值，不是引用的权利。
    `need`：本章的图用到的数字（key@period），一定给数值。"""
    use, rest, years = [], {}, {}
    for e in cat.entries:
        if (g := _group(e)) and g not in _USES[kind] and f"{e.key}@{e.period}" not in need:
            if e.in_table:                                 # 一项几个年份，只写一个占位符，不逐年列
                years.setdefault((e.key, e.label), e.token)
                continue
            rest.setdefault((e.key, e.label), []).append(e.token)
        else:
            use.append(e)
    text = _facts(replace(cat, entries=use, assumed=cat.assumed if kind in TAIL else ""))
    if rest:
        text += ("\n**其余事实**（这一章多半用不到，只列名称；要用照样写占位符，但看不到数值就不要对大小下判断）\n"
                 + "\n".join(f"  {label}：{'、'.join(ts)}" for (_, label), ts in rest.items()) + "\n")
    if years:
        text += ("\n**往年数据**（多数有近十年；这一章多半用不到，只列一个年份的写法，引别的年份只改年份）\n  "
                 + "；".join(f"{label} {t}" for (_, label), t in years.items()) + "\n")
    return text


def facts_in(cat: FactCatalog, text: str) -> str:
    """只列 `text` 里引用过的事实：统稿和首页不许加新数字，不必看整份清单。"""
    have = {(m.group(2), m.group(3)) for m in REF_RE.finditer(text)}
    return _facts(replace(cat, entries=[e for e in cat.entries
                                        if {(e.key, e.period), tuple(e.token[2:-2].split("@"))} & have],
                          assumed=cat.assumed if plan_table.PREFIX in text else ""))


# ══ 调用与核对 ══

def _ask(client: Client, prompt: str, check: Callable[[str], tuple[Any, list[str]]], what: str) -> Any:
    """调用、核对，不合格就把上一稿和问题一起退回去改；用尽抛 `AnalystRefused`。
    最后一次只剩排版问题、或说漏了工作过程（定稿时会改）时照收。"""
    p, raw, bad = prompt, "", []
    for i in range(1, ATTEMPTS + 1):
        raw = client(p)
        value, bad = check(raw)
        if not bad or (i == ATTEMPTS and value is not None and all(is_cosmetic(b) or b.startswith(_PROCESS_MSG) for b in bad)):
            return value
        print(f"{what}被退回（第 {i}/{ATTEMPTS} 次）：" + "；".join(b[:160] for b in bad[:3]), file=sys.stderr)
        p = (f"{prompt}\n\n---\n**你的上一稿：**\n{raw}\n\n**上一稿有这些问题，必须改掉：**\n"
             + "\n".join(f"- {b}" for b in bad) + "\n\n其余内容保留，按原来的格式重新完整输出。\n")
    raise AnalystRefused(f"{what}连续 {ATTEMPTS} 次不合格：{'；'.join(bad)}", raw=raw)


def _json(raw: str) -> dict | None:
    lo, hi = raw.find("{"), raw.rfind("}")
    try:
        d = json.loads(raw[lo:hi + 1]) if lo >= 0 else None
    except ValueError:
        return None
    return d if isinstance(d, dict) else None


_PROCESS_MSG = "写了我们自己的工作过程"


def _internal(text: str) -> list[str]:
    out = []
    if got := sorted(set(_INTERNAL.findall(text))):
        out.append(f"出现了读者看不懂的内部说法：{'、'.join(got)}。换成平常的说法")
    if got := sorted(set(_PROCESS.findall(text))):
        out.append(f"{_PROCESS_MSG}：{'、'.join(got)}。读者不知道这些步骤，直接写事实、判断和还缺什么数据")
    return out


def _text(x) -> str:
    return x.strip() if isinstance(x, str) else ""


def _facts(cat: FactCatalog) -> str:
    return ("\n**可用事实**（左为含义，中为数值仅供你判断，右为必须写入的占位符）\n" + cat.render_for_prompt() + "\n")


def _sources(cat: FactCatalog) -> str:
    ev = getattr(cat, "evidence", None)
    return "" if ev is None else (
        f"\n**出处规则**\n写成「据年报披露，……」这类归属给外部来源的引述，引文必须逐字出自本次取回的资料，点名的机构也必须在其中。"
        f"可引述的来源：{ev.catalogue()}。\n")


# ══ 图表（`charts`，数据和图表组维护）：AI 只选图、写标题，图由代码画 ══

def _charts():
    """图表模块；还没合入时没有图，照常写文字。"""
    try:
        return importlib.import_module("ir_agent.charts")
    except ModuleNotFoundError as e:
        if e.name != "ir_agent.charts":
            raise
        return None


def _chart_bad(text: str, charts: list, must: bool = False) -> list[str]:
    """图表标记的问题。`charts` 是这段文字可以用的图；`must` 时每张都要用上。"""
    mod = _charts()
    if mod is None:
        return ["这次没有图表可用，去掉图表标记"] if "{{图" in text else []
    bad = list(mod.check(text, charts))
    if must and (miss := [c.id for c in charts if c.id not in {m.group(1) for m in mod.MARK.finditer(text)}]):
        bad.append(f"漏了安排给这一章的图：{'、'.join(miss)}")
    return bad


def _refs(refs: list[str]) -> str:
    """图里的数字按指标归拢：每个指标写最近一期的占位符，几期就注明几期。"""
    by: dict[str, list[str]] = {}
    for r in refs:
        key, period = r.split("@")
        by.setdefault(key, []).append(period)
    return "、".join(f"[[{k}@{max(ps)}]]" + (f"（{min(ps)} 起 {len(ps)} 期）" if len(ps) > 1 else "") for k, ps in by.items())


def _chart_menu(charts: list) -> str:
    return "" if not charts else (
        "\n**可以用的图表**（由代码画好，你只决定放在哪一章）\n"
        + "\n".join(f"- {c.id}：{c.title}。能回答：{c.question}" for c in charts)
        + "\n每章的 charts 写要用的编号；一张图只给一章，要能支持那一章的判断，用不上的不选。\n")


# ══ 一、定论点 ══

_THESIS = f"""你是首席分析师。研报动笔之前，由你先定下这份研报要说什么。各章会由不同的人按你的安排同时写。

{PLACEHOLDER_RULES}
**要定的事**
1. **观点**：一句话，说清这家公司现在处在什么位置、市场定价是否合理，关键在哪一个变量。
2. **三条理由**：每条有结论，也有支撑它的证据。
3. **三到五个关键争论**：投资人真正会吵的问题。写清乐观一方和谨慎一方各自最强的理由、我们站哪边、什么事实会证明
   我们错了。
4. **和市场预期的差**：材料里有市场预期才写差在哪里和为什么；没有就把 available 写成 false，并在 text 里说明没有数据。
5. **有日期的事件**：接下来哪些事会推动股价。日期必须在材料里找得到，晚于分析时点。没有就给空列表，不要猜日期。
6. **章节安排**：{MIN_CH} 到 {MAX_CH} 章，按这家公司的关键争论来分，不套固定模板。
   - kind 只能是：{"、".join(f"{k}（{v.name}）" for k, v in KINDS.items())}。
   - {"、".join(REQUIRED)} 各一章；industry 和 business 合起来至少一章，重要的业务可以单独成章。
   - title 直接写这一章的结论，读者只看标题也能知道你的判断。标题里不写数字，也不写「行业分析」「财务分析」这种栏目名。
   - question 写这一章要回答的问题；points 写两到五个必须讲清的要点。同一个要点只安排给一章。

**规则**
- 观点必须有材料支持。材料之间有矛盾时说明取舍，不能挑对自己有利的说。
- 不做评级，不给目标价。不要出现账本、占位符、材料包、判断项、门③这类内部说法。
- 有出处的外部数字可以作证据，优先用统计机构和公司自己公布的；注明是转述的只作旁证。
- 日期写成 2026-10-28、2026-10 或 2026年第三季度的形式。

只输出一个 JSON：
{{"view": "…",
 "reasons": [{{"claim": "…", "evidence": "…"}}],
 "debates": [{{"question": "…", "bull": "…", "bear": "…", "our_view": "…", "wrong_if": "…"}}],
 "versus_market": {{"available": true, "text": "…"}},
 "catalysts": [{{"date": "…", "event": "…", "effect": "…"}}],
 "chapters": [{{"kind": "…", "title": "…", "question": "…", "points": ["…"], "charts": []}}]}}
"""

_DATE = re.compile(r"(20\d{2})(?:-(\d{2})(?:-(\d{2}))?|年(第[一二三四]季度|上半年|下半年))")
_GENERIC = re.compile(r"(行业|公司|财务|业务|竞争|宏观|盈利|估值|风险|经营|投资)?(与|和)?"
                      r"(行业|公司|财务|业务|竞争|宏观|盈利|估值|风险|经营)?(格局|分析|概况|概览|情况|结构|预测|提示|环境|讨论|方法)?")


def _date_ok(text: str, as_of: date, sources: str) -> str:
    """日期的问题；没有问题为空串。日期要在材料里出现过，并且还没过去。"""
    m = _DATE.fullmatch(text)
    if not m:
        return f"日期「{text}」格式不对，写成 2026-10-28、2026-10 或 2026年第三季度"
    y, mo, d, span = m.groups()
    flat = re.sub(r"\s+", "", sources)
    if span:
        end = {"第一季度": 3, "第二季度": 6, "上半年": 6, "第三季度": 9}.get(span, 12)
        q = {"第一季度": "Q1", "第二季度": "Q2", "第三季度": "Q3", "第四季度": "Q4", "上半年": "H1", "下半年": "H2"}[span]
        forms = [f"{y}年{span}", f"{y}年{span.removeprefix('第')}", f"{y}{q}", f"{q}{y}"]
        past = (int(y), end) < (as_of.year, as_of.month)
    else:
        if not 1 <= int(mo) <= 12:
            return f"日期「{text}」不存在"
        forms = [f"{y}-{mo}", f"{y}/{mo}", f"{y}年{int(mo)}月", f"{y}年{mo}月"]
        past = (int(y), int(mo)) < (as_of.year, as_of.month)
        if d:
            try:
                past = date(int(y), int(mo), int(d)) < as_of
            except ValueError:
                return f"日期「{text}」不存在"
            forms = [f"{y}-{mo}-{d}", f"{y}/{mo}/{d}", f"{y}年{int(mo)}月{int(d)}日", f"{y}年{mo}月{d}日"]
    if past:
        return f"日期「{text}」早于分析时点 {as_of}"
    if not any(f in flat for f in forms):
        return f"日期「{text}」在材料里找不到，删掉这条或换成材料里有的日期"
    return ""


def check_thesis(raw: str, cat: FactCatalog, as_of: date, sources: str, charts: tuple[str, ...] = ()) -> tuple[dict | None, list[str]]:
    d = _json(raw)
    if d is None:
        return None, ["读不出 JSON，只输出一个完整的 JSON"]
    bad: list[str] = []

    def rows(key: str, fields: tuple[str, ...], lo: int, hi: int) -> list[dict]:
        got = d.get(key)
        got = [x for x in got if isinstance(x, dict)] if isinstance(got, list) else []
        if not lo <= len(got) <= hi:
            bad.append(f"{key} 要 {lo} 到 {hi} 条，现在 {len(got)} 条" if lo != hi else f"{key} 要 {lo} 条，现在 {len(got)} 条")
        for i, x in enumerate(got, 1):
            if miss := [f for f in fields if not _text(x.get(f))]:
                bad.append(f"{key} 第 {i} 条缺 {'、'.join(miss)}")
        return [{f: _text(x.get(f)) for f in fields} for x in got]

    vm = d.get("versus_market")
    vm = vm if isinstance(vm, dict) else {}
    t = {"view": _text(d.get("view")), "reasons": rows("reasons", ("claim", "evidence"), 3, 3),
         "debates": rows("debates", ("question", "bull", "bear", "our_view", "wrong_if"), 3, 5),
         "versus_market": {"available": vm.get("available") is True, "text": _text(vm.get("text"))},
         "catalysts": rows("catalysts", ("date", "event", "effect"), 0, 8)}
    if not t["view"]:
        bad.append("缺 view")
    if not t["versus_market"]["text"]:
        bad.append("versus_market 缺 text；没有市场预期数据就写明没有")
    bad += [e for c in t["catalysts"] if c["date"] and (e := _date_ok(c["date"], as_of, sources))]
    prose = "\n".join([t["view"], t["versus_market"]["text"],
                       *(v for k in ("reasons", "debates", "catalysts") for x in t[k] for v in x.values())])
    t["chapters"], ch_bad = _check_chapters(d.get("chapters"), charts)
    prose += "\n" + "\n".join("\n".join([c["question"], *c["points"]]) for c in t["chapters"])
    return t, bad + ch_bad + _violations(prose, cat) + _internal(prose)


def _check_chapters(got, charts: tuple[str, ...] = ()) -> tuple[list[dict], list[str]]:
    got = [x for x in got if isinstance(x, dict)] if isinstance(got, list) else []
    bad, chs = [], []
    if not MIN_CH <= len(got) <= MAX_CH:
        bad.append(f"章节要 {MIN_CH} 到 {MAX_CH} 章，现在 {len(got)} 章")
    for i, x in enumerate(got, 1):
        kind, title, points = _text(x.get("kind")), _text(x.get("title")).lstrip("# "), x.get("points")
        points = [_text(p) for p in points if _text(p)] if isinstance(points, list) else []
        if kind not in KINDS:
            bad.append(f"第 {i} 章的 kind「{kind}」不认识")
            continue
        if not title or "\n" in title or _GENERIC.fullmatch(title):
            bad.append(f"第 {i} 章的标题「{title}」没有结论，改成一句判断")
        if REF_RE.search(title) or audit_bare_numbers(title):
            bad.append(f"第 {i} 章的标题里不要写数字")
        if not _text(x.get("question")) or not 2 <= len(points) <= 5:
            bad.append(f"第 {i} 章要有 question 和两到五个 points")
        chs.append({"kind": kind, "title": title, "question": _text(x.get("question")), "points": points,
                    "charts": [_text(c) for c in x["charts"]] if isinstance(x.get("charts"), list) else []})
    used = [c for ch in chs for c in ch["charts"]]
    if no := sorted(set(used) - set(charts)):
        bad.append(f"没有这些图：{'、'.join(no)}")
    if len(set(used)) != len(used):
        bad.append("同一张图安排给了两章，只留最合适的一章")
    kinds = [c["kind"] for c in chs]
    bad += [f"{k}（{KINDS[k].name}）要正好一章，现在 {kinds.count(k)} 章" for k in REQUIRED if kinds.count(k) != 1]
    if not {"industry", "business"} & set(kinds):
        bad.append("industry 和 business 至少要有一章")
    titles = [c["title"] for c in chs]
    if len(set(titles)) != len(titles) or FIRST_PAGE in titles:
        bad.append("章节标题有重复，或用了首页的标题")
    order = {k: i for i, k in enumerate(TAIL, 1)}
    return sorted(chs, key=lambda c: order.get(c["kind"], 0)), bad      # 稳定排序：其余章节保持给入的顺序


def thesis_md(t: dict) -> str:
    """论点写成文字：给各章、总编、首页看，也写进 `写作记录.md`。"""
    out = [f"**观点**：{t['view']}", "", "**三条理由**"]
    out += [f"{i}. {r['claim']} 依据：{r['evidence']}" for i, r in enumerate(t["reasons"], 1)]
    out += ["", "**关键争论**"]
    for i, x in enumerate(t["debates"], 1):
        out += [f"{i}. {x['question']}", f"   - 乐观一方：{x['bull']}", f"   - 谨慎一方：{x['bear']}",
                f"   - 我们的看法：{x['our_view']}", f"   - 什么会证明我们错了：{x['wrong_if']}"]
    out += ["", f"**和市场预期比**：{t['versus_market']['text']}", "", "**有日期的事件**"]
    out += [f"- {c['date']}：{c['event']} 影响：{c['effect']}" for c in t["catalysts"]] or ["- 材料里没有写明日期的事件"]
    out += ["", "**章节安排**"]
    out += [f"{i}. {c['title']}（{KINDS[c['kind']].name}）：{c['question']} 要点：{'；'.join(c['points'])}"
            for i, c in enumerate(t["chapters"], 1)]
    return "\n".join(out)


# ══ 二、分章写 ══

def _chapter_prompt(t: dict, i: int, base: str, material: str, valuation: str, charts: list = (), table: bool = False) -> str:
    c = t["chapters"][i]
    k = KINDS[c["kind"]]
    val = f"\n**估值结果**（已由模型算出，只能解释，不能改）\n{valuation}\n" if c["kind"] in TAIL else ""
    pics = "" if not charts else (
        "- 这一章要放下面的图。在讲到它的那一段之后单独写一行 `{{图:编号|标题}}`，标题写这张图说明了什么，不写数字；"
        "前后的文字要解释图里的变化，不逐点复述。\n"
        + "\n".join(f"  - {c.id}：{c.title}，用到 {_refs(c.refs)}" for c in charts)
        + "\n")
    if table:
        pics += (f"- 单独写一行 `{plan_table.MARK}`，放在开始讲各项假设的地方，只写一次。代码会在那里放上表，列出每个因素、费用率和长期水平在"
                 "各情形下的数值（就是「估值假设的取值」那张）。不要自己再列一张同样的表，也不要写「取值不在这里列出」。"
                 "正文讲每一项为什么取这个水平、各情形差在哪里，讲到时直接引用它的数值。\n")
    return (f"你是分析师，负责研报中的一章。其他章节由别人同时写，你只写自己这一章。\n\n{PLACEHOLDER_RULES}\n{STYLE}\n"
            f"**整份研报的论点和分工**\n{thesis_md(t)}\n\n"
            f"**你写的这一章**：第 {i + 1} 章「{c['title']}」\n要回答的问题：{c['question']}\n"
            "必须讲清的要点：\n" + "\n".join(f"- {p}" for p in c["points"])
            + f"\n\n**{k.name}这类章节的要求**\n{k.brief}\n\n"
            "**格式**\n"
            f"- 第一行写 `## {c['title']}`，一字不改。需要分段时用 ### 小标题，小标题也写结论。不要再写别的 ## 标题。\n"
            "- 要点相同的比较（各业务、各情形、各同行）用一张表，表后说明它意味着什么。\n"
            "- 安排给别的章的要点，用到时一句带过，不展开。材料和论点有冲突时照材料写，并指出冲突。\n"
            f"{pics}- {_DIRECT}\n{base}{val}\n{material}\n")


def _h2(text: str) -> list[str]:
    return [ln[3:].strip() for ln in text.splitlines() if ln.startswith("## ")]


def check_section(raw: str, title: str, cat: FactCatalog, old: str = "", charts: list = (), table: bool = False) -> tuple[str | None, list[str]]:
    """一章（或首页）：只有自己的标题、占位符与出处都过、没有内部说法。给了 `old` 时还要求不丢原稿的内容。"""
    body = strip_preamble(raw).strip()
    bad = _violations(body, cat)
    if _h2(body) != [title] or not body.startswith(f"## {title}"):
        bad.append(f"第一行必须是「## {title}」，并且全章只有这一个 ## 标题")
    bad += _internal(body) + _chart_bad(body, list(charts), must=True)
    if (n := body.splitlines().count(plan_table.MARK)) != int(table) or body.count("{{表") != n:
        bad.append(f"要有单独一行 {plan_table.MARK}，只写一次" if table else "这里不放取值表，去掉 {{表…}} 标记")
    if old:
        a, b = ({m.group(0) for m in REF_RE.finditer(x)} for x in (old, body))
        if a and len(a & b) < KEEP_REFS * len(a):
            bad.append("补写时丢掉了原稿的事实：" + "、".join(sorted(a - b)[:12]) + "。保留原有内容，只补缺的部分")
    return body or None, bad


# ══ 三、统稿 ══

SAME = 0.55                   # 两句的相邻两字有这么多相同，就当成可能在重复
PHRASE = 6                    # 连着这么多字在三章以上出现，也提出来
MAX_REPEATS = 20
MAX_SAME = 3                  # 同一个判断在正文里最多几句提到


def _plain(s: str) -> str:
    return "".join(re.findall(r"[\u4e00-\u9fffA-Za-z]", REF_RE.sub("", s)))


def repeats(body: str) -> tuple[list[tuple[int, int]], list[tuple[str, list[int]]]]:
    """不同章里可能重复的话 → ([(句号, 句号)] 像的排前面, [(同一串字, 句号们)] 三章以上都有的)。只是线索，由总编判断。"""
    rows, k = [], 0
    for c, part in enumerate(split_chapters(body)):
        for s in S.split(part):
            k += 1
            t = _plain(s.text)
            if len(t) >= 10 and not s.text.lstrip().startswith(("#", "|", "{{")):
                rows.append((k, c, t, {t[i:i + 2] for i in range(len(t) - 1)}))
    pairs = []
    for i, a in enumerate(rows):
        for b in rows[i + 1:]:
            if a[1] != b[1] and (r := len(a[3] & b[3]) / min(len(a[3]), len(b[3]))) >= SAME:
                pairs.append((-r, a[0], b[0]))
    at: dict[str, list[tuple[int, int]]] = {}
    for k, c, t, _ in rows:
        for x in dict.fromkeys(t[i:i + PHRASE] for i in range(len(t) - PHRASE + 1)):
            at.setdefault(x, []).append((k, c))
    phrases: list[tuple[str, list[int]]] = []
    for x, ks in at.items():
        if len({c for _, c in ks}) < 3:
            continue
        sents = [k for k, _ in ks]
        if phrases and phrases[-1][1] == sents and phrases[-1][0].endswith(x[:-1]):      # 同一串话的下一个窗口
            phrases[-1] = (phrases[-1][0] + x[-1], sents)
        else:
            phrases.append((x, sents))
    return [(a, b) for _, a, b in sorted(pairs)[:MAX_REPEATS]], phrases[:MAX_REPEATS]


def _repeats_md(body: str) -> str:
    pairs, phrases = repeats(body)
    if not pairs and not phrases:
        return ""
    return ("\n**可能重复的地方**（代码按字面找的，换了说法的找不全；逐条看，意思确实相同的只留一处，意思不同的不用动）\n"
            + "".join(f"- S{a} 和 S{b} 说法很像\n" for a, b in pairs)
            + "".join(f"- 「{x}」出现在 {'、'.join(f'S{k}' for k in ks)}\n" for x, ks in phrases))


_EDITOR = f"""你是研报总编。各章由不同的人同时写成，现在由你统稿。你只改衔接和重复，不重写观点。

{PLACEHOLDER_RULES}
**要做的事**
- 同一个事实、同一段道理在几章里重复讲的，留在最该讲的那一章，别处删掉或改成一句话带过。
- 同一个判断（例如某项一次性收益下个季度会回吐）全文只完整讲一次，换了说法也算重复。别的章要用到时，直接说它对本章意味着什么，不再解释一遍。
- 同一件事在各章说法不一致、称呼不统一的，改成一致，以材料依据更充分的为准。
- 章与章接不上的，改开头或结尾的一句，说明它承接前面的哪个判断。
- 读起来拗口、绕弯、说了等于没说的句子，改得直接一些。

**不要做的事**
- 不改数字引用的含义，不加新的事实，不把明确的判断改成两边都说。
- 不删标题，不改动 {{{{图:…}}}} 这样的图表行。删掉的句子不能超过全文的百分之十五。

正文每句前有句号 [S1]、[S2]…。
**先列重复，再写改动。** 把全文讲了三次以上的同一个判断找出来（多数会换说法，要按意思找），每个一行：
  重复「回吐」：留 S12；改 S40、S88、S120；另有所指 S95
- 「」里写这个判断一定会用到的一个词，要短，二到六个字，换了说法也还在。代码会查这个词出现在哪些句子，没有列到的会退回。
- 「改」里的每一句都要在下面真的改掉或删掉。改完后这个词在正文里最多留 {MAX_SAME} 句（另有所指的不算）。没有就写「重复：无」。
然后只输出改动，每条一行，不要输出全文：
  改 S12: <改好的整句>
  删 S12
  增 S12后: <新增的整句>
没有重复也没有要改的，就只回复「无需改动」。
"""


_SAME = re.compile(r"^[ \t>*-]*重复[ \t]*(?:「([^」]+)」)?[ \t*]*[:：](.*)$", re.M)


def _same_bad(groups: list[tuple[str, str]], draft: str, new: str, touched: set[int]) -> list[str]:
    """总编列的重复判断有没有改到底：同一个词出现的句子都列到了，说要改的都改了，改完剩下不超过上限。"""
    sents, bad = S.split(draft), []
    for word, rest in groups:
        at = {n: x.text for n, x in enumerate(sents, 1) if word in x.text}
        if len(word) < 2 or not at:
            bad.append(f"重复「{word}」：这个词在正文里找不到，换一个正文里真有的词")
            continue
        part = {k: {int(n) for n in re.findall(r"S(\d+)", v)} for k, v in re.findall(r"(留|改|另有所指)([^留改另；;]*)", rest)}
        part = {k: part.get(k, set()) for k in ("留", "改", "另有所指")}
        if miss := sorted(set(at) - set().union(*part.values())):
            bad.append(f"重复「{word}」：{'、'.join(f'S{n}' for n in miss)} 也有这个词，要列进留、改或另有所指")
        if idle := sorted(part["改"] - touched):
            bad.append(f"重复「{word}」：说要改 {'、'.join(f'S{n}' for n in idle)}，下面却没有改动")
        left = sum(word in x.text for x in S.split(new)) - len(part["另有所指"] & set(at))
        if left > MAX_SAME:
            bad.append(f"重复「{word}」：改完后还有 {left} 句，最多留 {MAX_SAME} 句")
    return bad


def check_edits(raw: str, draft: str, titles: list[str], cat: FactCatalog, charts: list = (),
                lenient: bool = False) -> tuple[str | None, list[str]]:
    """`lenient`（最后一次）：重复没有改到底也收下已改的，不因此丢掉整次统稿。"""
    said = _SAME.findall(S.strip_labels(raw))
    raw = _SAME.sub("", S.strip_labels(raw)).strip()
    groups = [(w.strip(), rest) for w, rest in said if w.strip()]
    if not raw and said and not groups:                       # 只写了「重复：无」
        return draft, []
    if re.sub(r"[\s*。.]", "", raw) == "无需改动":
        return draft, []
    patches, bad = S.parse_patches(S.strip_labels(raw))
    if not patches:
        return None, ["没有读到改动。按「改 S12: …」「删 S12」「增 S12后: …」逐行写，或只回复「无需改动」"]
    sents = S.split(draft)
    cut = {p.target for p in patches if p.op == "删"}
    if len(cut) > MAX_CUT * len(sents):
        bad.append(f"删了 {len(cut)} 句，超过上限 {int(MAX_CUT * len(sents))} 句")
    got = S.apply(draft, patches, named=set(range(1, len(sents) + 1)), allow_append=False)
    bad += got.rejected
    if _h2(got.text) != titles:
        bad.append("章节标题不能改、不能删")
    if not lenient:
        bad += _same_bad(groups, draft, got.text, {p.target for p in patches if p.op in ("改", "删")})
    return got.text, bad + _violations(got.text, cat) + _internal(got.text) + _chart_bad(got.text, list(charts), must=True)


# ══ 四、深度检查 ══

DIMS = {"complete": "内容完整：论点里的理由、争论和要点都讲到了，没有只提一句就过去的",
        "logic": "逻辑连贯：前面的判断支撑后面的预测和估值，各章之间没有矛盾",
        "assumption": "假设有理由：每个关键假设都说明了为什么取这个水平，三种情形差在哪里",
        "cause": "讲清原因：说明了为什么会这样、能不能持续、对收入利润估值意味着什么，不是复述数字"}

_DEPTH = f"""你是研究总监，检查这份研报写得够不够深。数字和出处由别的环节核对，这里不查。

**四项各打 1 到 5 分**（3 分是合格，5 分是可以直接交给专业投资人）
{chr(10).join(f"- {k}：{v}" for k, v in DIMS.items())}

**打分的规矩**
- 篇幅长短不计分。短而讲透的给高分，长而重复的要扣分。
- 有依据的明确判断是优点，不要因为没有写另一面就扣分。
- 只指出用现有材料能补上的缺口。材料里确实没有的，不算缺口。
- 每条缺口写清哪一章、缺什么、该用哪份材料或哪个事实来补。不提措辞和排版。最多 8 条，没有就给空列表。

只输出一个 JSON：
{{"scores": {{"complete": 3, "logic": 3, "assumption": 3, "cause": 3}},
 "reasons": {{"complete": "…", "logic": "…", "assumption": "…", "cause": "…"}},
 "gaps": [{{"chapter": 2, "missing": "…", "use": "…"}}]}}
"""


def check_depth(raw: str, n: int) -> tuple[dict | None, list[str]]:
    d = _json(raw)
    if d is None:
        return None, ["读不出 JSON，只输出一个完整的 JSON"]
    bad = []
    sc, why, gaps = d.get("scores"), d.get("reasons"), d.get("gaps")
    sc, why = sc if isinstance(sc, dict) else {}, why if isinstance(why, dict) else {}
    for k in DIMS:
        if type(sc.get(k)) is not int or not 1 <= sc[k] <= 5:
            bad.append(f"scores.{k} 要写 1 到 5 的整数")
    if not isinstance(gaps, list):
        return None, bad + ["缺 gaps，没有缺口就写空列表"]
    out = []
    for i, g in enumerate(gaps, 1):
        ok = isinstance(g, dict) and type(g.get("chapter")) is int and 1 <= g["chapter"] <= n and _text(g.get("missing"))
        if not ok:
            bad.append(f"第 {i} 条缺口要写 chapter（1 到 {n}）和 missing")
            continue
        out.append({"chapter": g["chapter"], "missing": _text(g["missing"]), "use": _text(g.get("use"))})
    return {"scores": {k: sc.get(k) for k in DIMS}, "reasons": {k: _text(why.get(k)) for k in DIMS}, "gaps": out[:8]}, bad


def _fill_prompt(chapter_prompt: str, old: str, gaps: list[dict], extra: str = "") -> str:
    return (f"{chapter_prompt}\n\n---\n**这一章已经写好一稿，研究总监认为还不够深。请补上缺的内容。**\n\n**原稿**\n{old}\n\n"
            "**要补的**\n" + "\n".join(f"- {g['missing']}" + (f"（可以用：{g['use']}）" if g["use"] else "") for g in gaps)
            + (f"\n{extra}" if extra else "")
            + "\n\n原稿里成立的内容和数字引用都保留，只补缺的，不重复已经说过的话。"
            "材料不足以补上的，写清楚缺什么，不要编。输出补好的完整一章。\n")


def split_chapters(text: str) -> list[str]:
    """正文按 ## 标题切开，拼回去逐字相同。"""
    return [p for p in re.split(r"(?m)^(?=## )", text) if p.strip()]


# ══ 六、定稿检查：辩论、终审都改完之后 ══

CLASH, OFF_MODEL, INNER = "前后矛盾", "与模型不符", "工作过程"
MIN_TOPICS = 6                # 长稿至少把这么多个反复讲到的对象逐个对过
MAX_CLASH = 12

_CLASH = f"""你是研报的最后一位校对。各章由不同的人同时写成，后来又有人只改了其中几句。你把全文从头读到尾，只找下面三类问题。
你改完就交给读者，后面没有别人再看。

{PLACEHOLDER_RULES}
**1. {CLASH}**：两处对同一件事的说法不能同时成立。
- 判断相反：前面说甲地区利润率更高，后面说甲地区利润率不如乙地区；一处说增长靠提价，另一处说靠销量。
- 同一个事实写法不一：同一组数的起点或年份，两处说得不同（看占位符 @ 后面的期间：一处从 2026FY 说起，另一处把 2027FY 说成「下一年」）；一处说没有计入，另一处说已经计入；一处说没有取得，另一处却写出来了。
- 原因不一：同一项假设或变动，一处说主要因为并购剥离，另一处说因为汇率持平。
- 标题和下文不一：标题说区间上沿取自某种方法，下文写的却是另一种方法的端点。
- 比较的参照不一：同一个指标，一处和同业中位数比，另一处和行业中位数比，没有写明是两组不同的公司。写明各是哪一组即可，不必改成同一个。
- 结论的把握不一：正文写明只是有条件的推断，小结或首页写成确定的事。
- 首页和正文、同一章的开头和结尾、正文和表格、标题和正文之间都要对。
- 口径、期间、对象不同的两句话不算矛盾。乐观和谨慎两种情形的不同说法、并列写出的正反理由也不算。
**2. {OFF_MODEL}**：把模型里不起作用的因素说成预测或估值假设的理由。只在下面给出了「模型里什么在影响毛利率和营收」时才查。
- 讲历史、行业或风险时提到这个因素不算问题，已经写明预测没有把它算进去的也不算。
- 反过来，去掉后预测变动不小的因素，被说成「几乎不起作用」「量级很小」，也算。
**3. {INNER}**：写了我们怎么审稿、改稿、采集资料，读者看不懂。代码找到的句子列在下面，每一句都要改：去掉过程，留下事实、判断和还缺什么数据。没有列出就不用找。

**先逐个对象对一遍**：找出全文在两处以上讲到的产品、地区、业务、假设和估值结论（例如某个产品的增速和性质、某项假设的成因、综合区间的取法），把讲它的句子都放在一起读，再写问题。topics 里列出你对过的对象和句号，至少 {MIN_TOPICS} 个。

**怎么改**
- 按材料和估值结果判断哪一处错了，只改错的，写成改好的整句。同一个错在几处出现，每一处都引出来、都改。拿不准哪一处错时，改结论下得更重的那一处，写清适用的口径或期间。
- 不删句子，不加新的事实和数字。表格行要整行重写，分栏不变。标题保持原来的 # 级别，不改 ## 章节标题。图表行和假设取值表的数字行不能改。
- 不提重复、措辞、排版，不提数字对不对。没有问题就给空列表，不要凑数。{CLASH}和{OFF_MODEL}合计最多 {MAX_CLASH} 条，重要的在前；{INNER}每句一条，同一句已经在前面改了的不用再列。

正文每句前有句号 [S1]、[S2]…。quote 逐字抄原句里的一段，要抄到能看出它在说什么；{CLASH}至少引两处，{OFF_MODEL}和{INNER}引那一处。
只输出一个 JSON：
{{"topics": [{{"name": "…", "s": [12, 80, 233]}}],
 "issues": [{{"type": "{CLASH}", "quotes": [{{"s": 12, "quote": "…"}}, {{"s": 80, "quote": "…"}}], "why": "为什么不能同时成立，以哪一处为准，依据是什么", "fix": [{{"s": 80, "new": "改好的整句"}}]}}]}}
"""


def _process_at(body: str) -> list[int]:
    return [k for k, s in enumerate(S.split(body), 1) if _PROCESS.search(s.text)]


def _clash_hints(body: str, draft: str = "", topics: tuple = ()) -> str:
    """代码能找到的线索：改稿时动过的句子、说漏的工作过程、讲同一个对象的句子、混用的中位数、同一组数的两个起点。"""
    sents, out = S.split(body), []

    def at(ks) -> str:
        return "、".join(f"S{k}" for k in ks)
    if draft:
        old = {s.text for s in S.split(draft)}
        if ks := [k for k, s in enumerate(sents, 1) if s.text not in old and s.text.strip()]:
            out.append(f"- 全文写完之后又单独改过的句子，和别处最容易对不上，逐句和全文对：{at(ks)}\n")
    if ks := _process_at(body):
        out.append(f"- 写了工作过程的句子（{INNER}，每句都要改）：{at(ks)}\n")
    for t in topics:
        if len(ks := [k for k, s in enumerate(sents, 1) if t in s.text and not s.text.lstrip().startswith("|")]) > 1:
            out.append(f"- 都讲到「{t}」：{at(ks)}\n")
    peer: dict[str, dict[str, list[int]]] = {}
    for k, s in enumerate(sents, 1):
        for m in REF_RE.finditer(s.text):
            if x := re.fullmatch(r"industry\.(\w+)_median|(\w+)\.peer_median", m.group(2)):
                ks = peer.setdefault(x[1] or x[2], {}).setdefault("行业中位数" if x[1] else "同业中位数", [])
                ks += [k] if k not in ks else []
    for key, by in peer.items():
        if len(by) == 2:
            out.append(f"- {key} 和两组不同的公司比：" + "；".join(f"{n} {at(ks)}" for n, ks in by.items()) + "\n")
    for a, b in repeats(body)[0]:
        x, y = ({(m.group(2), m.group(3)) for m in REF_RE.finditer(sents[k - 1].text)} for k in (a, b))
        if x != y and (same := sorted({k for k, _ in x ^ y} & {k for k, _ in x} & {k for k, _ in y})):
            out.append(f"- S{a} 和 S{b} 说法很像，但 {'、'.join(same)} 引用的期间不同\n")
    return "\n**代码找到的线索**（逐条看，确实是同一件事写法不一才提）\n" + "".join(out) if out else ""


def _flat(s: str) -> str:
    return re.sub(r"[\s*]", "", s)


def check_clash(raw: str, body: str, titles: list[str], cat: FactCatalog, charts: list = (),
                lenient: bool = False) -> tuple[tuple[str, list[dict]] | None, list[str]]:
    """核对每一处问题：引的原句确实在稿子里，改的是引到的句子，改完全文仍合格 → ((改好的正文, 收下的问题), 问题)。
    `lenient`（最后一次）：核对不过的那几处不要，其余照收。"""
    d = _json(raw)
    if d is None or not isinstance(d.get("issues"), list):
        return None, ["读不出 JSON，只输出一个有 issues 的 JSON；没有问题就写空列表"]
    from ir_agent import revision
    from ir_agent.escalation import MARKER_RE
    sents, inner = S.split(body), _process_at(body)
    patches: list[S.Patch] = []
    kept, bad, used = [], [], set()
    if len(sents) >= 60:
        ok = [t for t in d.get("topics") or [] if isinstance(t, dict) and isinstance(t.get("s"), list)
              and len({k for k in t["s"] if type(k) is int and 1 <= k <= len(sents)}) > 1]
        if len(ok) < MIN_TOPICS:
            bad.append(f"topics 至少列 {MIN_TOPICS} 个在两处以上讲到的对象，每个写出全部句号")

    def rows(x: dict, key: str, field: str) -> list[tuple[int, str]]:
        got = x.get(key)
        return [(q["s"], _text(q[field])) for q in got if isinstance(q, dict) and type(q.get("s")) is int
                and 1 <= q["s"] <= len(sents) and _text(q.get(field))] if isinstance(got, list) else []

    for i, x in enumerate(d["issues"][:MAX_CLASH + len(inner)], 1):
        x = x if isinstance(x, dict) else {}
        kind, quotes, fix, why = x.get("type"), rows(x, "quotes", "quote"), rows(x, "fix", "new"), []
        wrong = [f"S{s}" for s, q in quotes if len(_flat(q)) < 6 or _flat(q) not in _flat(sents[s - 1].text)]
        at = {s for s, _ in quotes}
        if kind not in (CLASH, OFF_MODEL, INNER):
            why.append(f"type 只能写「{CLASH}」「{OFF_MODEL}」或「{INNER}」")
        if kind == INNER and not at <= set(inner):
            why.append(f"{INNER}只改列出来的句子")
        if wrong:
            why.append(f"{'、'.join(wrong)} 里没有所引的原话，要逐字抄原句，至少六个字")
        if len(at) < (2 if kind == CLASH else 1):
            why.append("要引出互相矛盾的两句" if kind == CLASH else "要引出原句")
        if not _text(x.get("why")):
            why.append("缺 why")
        if not fix or not {s for s, _ in fix} <= at:
            why.append("fix 要给出改好的整句，并且只能改引到的句子")
        elif used & {s for s, _ in fix}:
            why.append("和前面一条改了同一句，合并成一条")
        elif any(MARKER_RE.search(sents[n - 1].text) for n, _ in fix):
            why.append("带「待人工裁决」标记的句子不能改")
        if not why:
            mine = [S.Patch("改", s, " ".join(new.split())) for s, new in fix]
            got = S.apply(body, mine, named=at, allow_append=False)
            why += got.rejected
            if len(S.split(got.text)) < len(sents) or _h2(got.text) != titles:
                why.append("改完少了句子或动了章节标题")
            why += [v.why for v in revision._issues(got.text, cat, original=body)]                 # noqa: SLF001 —— 原来就有的问题不算
            why += _internal(" ".join(new for _, new in fix)) + _chart_bad(got.text, list(charts), must=True)
        if why:
            bad.append(f"第 {i} 条：" + "；".join(why))
            continue
        used |= {s for s, _ in fix}
        patches += mine
        kept.append({"type": kind, "why": _text(x["why"]), "quotes": [{"s": s, "quote": q} for s, q in quotes],
                     "fix": [{"s": s, "old": sents[s - 1].text, "new": new} for s, new in fix]})
    text = S.apply(body, patches, named=used, allow_append=False).text if patches else body
    if left := [n for n in inner if n not in used]:
        bad.append(f"{'、'.join(f'S{n}' for n in left)} 写了工作过程，没有改")
    return (text, kept), [] if lenient else bad


# ══ 五、首页 ══

_FIRST = f"""你是首席分析师。研报正文已经定稿，现在写首页。很多读者只看这一页。

{PLACEHOLDER_RULES}
{STYLE}
**首页写这几件事，按这个顺序**
1. 观点：一两句话，直接说判断和最关键的变量。
2. 三条理由：每条先写结论，再写最有力的一个证据。
3. 三种情形的每股价值和现价的比较：一张小表，写明每种情形的收入增速、毛利率；估值倍数只有估值结果里有才写。
4. 和市场预期差在哪里。没有市场预期数据就用一句话写明没有。
5. 接下来有日期的事件。没有就不写这一项。
6. 什么情况会证明我们错了：一两条。

- 首页不放图表标记。
- 首页是正文的提炼：每个判断和数字都要在正文或估值结果里找得到，不写新东西。
- 第一行写 `## {FIRST_PAGE}`，不要再写别的 ## 标题。控制在一页以内。
- {_DIRECT}
"""


def check_first(raw: str, cat: FactCatalog, known: str) -> tuple[str | None, list[str]]:
    body, bad = check_section(raw, FIRST_PAGE, cat)
    have = {(m.group(2), m.group(3)) for m in REF_RE.finditer(known)}
    new = [m.group(0) for m in REF_RE.finditer(body or "") if (m.group(2), m.group(3)) not in have]
    if new:
        bad.append("首页引用了正文和估值结果里没有的数字：" + "、".join(dict.fromkeys(new)))
    return body, bad


# ══ 整个流程 ══

def after_notes(valuation: str, drivers: str, appendix: str, read: str = "") -> str:
    """正文写好之后，辩论、改稿、终审、定稿检查另外要看的：估值说明、因素试算、长资料的原句、随正文给读者的附录。"""
    return ("\n\n---\n**估值说明**（写正文时用的，里面的说法都算有依据）\n" + valuation + (f"\n\n{drivers}" if drivers else "") + (f"\n\n---{read}" if read else "")
            + ("\n\n---\n**随正文一起给读者的附录**（由代码附在正文后面，正文可以说「见附录」）\n" + appendix.strip() if appendix.strip() else "")
            + "\n\n---\n**改正文时**：读者看不到我们怎么审稿和采集资料，不要写「终审指出」「本版未调整」「辩论平衡点」这类话，"
              "直接写事实、判断和还缺什么数据。\n")


def write_report(cat: FactCatalog, client: Client, *, code: str, period: str, as_of: date, context: str,
                 valuation: str, out: Path | None, model: str = "", notes: list[str] | None = None, drivers: str = "",
                 plan: plan_table.Plan | None = None, read: list[excerpts.Source] = ()) -> str:
    """写出整份正文（首页在最前）。论点、分章、首页写不成抛 `AnalystRefused`；登录、额度问题原样抛出，
    已做完的都已存下。`notes` 收说明：哪一步没做成、沿用了上次的哪几步。
    `drivers`：模型里哪些因子影响毛利率（`driver_effects`），跟着估值结果一起给要用到估值的各步。
    `plan`：各项假设的取值表，由代码放进预测一章。
    `read`：从长资料里摘出的原句（`excerpts.pool`）。定论点和深度检查看整份，各章看用得到的，补写时按缺口多给一些。"""
    whole = context + excerpts.md(read)
    if drivers:
        valuation = f"{valuation}\n\n{drivers}"
    from ir_agent import shared
    notes = notes if notes is not None else []
    # 材料会话只对「整份材料」有用；各章只带一部分，直接用原客户端
    plain = client.inner if shared.is_shared(client) else client
    store = parallel.Store(Path(out) / STORE) if out is not None else None
    reused: list[str] = []

    def job(name: str, prompt: str, check, talk: Client = plain) -> parallel.Job:
        return parallel.Job(name, fingerprint(model, prompt), lambda: _ask(talk, prompt, check, name))

    def run(jobs: list[parallel.Job], *, need: bool = True) -> dict:
        got = parallel.run(jobs, store=store, label="研报·")
        reused.extend(got.reused)
        for e in got.failed.values():
            if need or not isinstance(e, AnalystRefused):
                raise e
        for n, e in got.failed.items():
            notes.append(f"分章写作：{n}没有做成，保留上一稿（{str(e)[:160]}）")
        return got.results

    about, rules = f"\n**标的**：{code}　**报告期**：{period}　**分析时点**：{as_of}\n", _sources(cat)

    print("定论点…", file=sys.stderr)
    mod = _charts()
    menu = list(mod.menu(cat.ledger, period, as_of)) if mod is not None else []
    ids = tuple(c.id for c in menu)
    prompt = f"{_THESIS}{_chart_menu(menu)}{about}{_facts(cat)}{rules}\n**估值结果**\n{valuation}\n\n{whole}\n"
    given = f"{whole}\n{valuation}"
    t = run([job("定论点", prompt, lambda raw: check_thesis(raw, cat, as_of, given, ids), client)])["定论点"]
    chs = t["chapters"]
    titles = [c["title"] for c in chs]
    pics = [[m for m in menu if m.id in c["charts"]] for c in chs]
    used = [m for p in pics for m in p]

    def tabled(c: dict) -> bool:
        return plan is not None and c["kind"] == "forecast"

    print(f"分 {len(chs)} 章写…", file=sys.stderr)
    shown = [excerpts.for_chapter(read, c["kind"], " ".join((c["title"], c["question"], *c["points"]))) for c in chs]
    prompts = [_chapter_prompt(t, i, f"{about}{facts_for(cat, c['kind'], tuple(r for m in pics[i] for r in m.refs))}{rules}",
                               pick(context, c["kind"]) + excerpts.md(shown[i]), valuation, pics[i], tabled(c)) for i, c in enumerate(chs)]
    rows = plan_table.markdown(plan) if plan is not None else ""
    names = [f"第 {i} 章 {x}" for i, x in enumerate(titles, 1)]
    got = run([job(n, p, lambda raw, x=x, c=c, tb=tb: check_section(raw, x, cat, charts=c, table=tb))
               for n, p, x, c, tb in zip(names, prompts, titles, pics, map(tabled, chs))])
    body = "\n\n".join(got[n] for n in names).replace(plan_table.MARK, rows) + "\n"

    print("深度检查…", file=sys.stderr)
    prompt = (f"{_DEPTH}\n**这份研报要讲清的论点和各章要点**\n{thesis_md(t)}\n\n**估值结果**\n{valuation}\n\n{whole}\n"
              f"\n**待检查的正文**\n{body}\n")
    depth = run([job("深度检查", prompt, lambda raw: check_depth(raw, len(chs)), client)], need=False).get("深度检查")
    gaps = depth["gaps"] if depth else []
    if gaps:
        parts, jobs = split_chapters(body), []
        for i in sorted({g["chapter"] - 1 for g in gaps}):
            if rows:
                parts[i] = parts[i].replace(rows, plan_table.MARK)
            miss = [g for g in gaps if g["chapter"] == i + 1]
            extra = excerpts.more(read, shown[i], " ".join(f"{g['missing']} {g['use']}" for g in miss))
            p = _fill_prompt(prompts[i], parts[i], miss, excerpts.md(extra))
            jobs.append((i, job(f"补写第 {i + 1} 章", p,
                                lambda raw, i=i: check_section(raw, titles[i], cat, old=parts[i], charts=pics[i], table=tabled(chs[i])))))
        print(f"补写 {len(jobs)} 章…", file=sys.stderr)
        done = run([j for _, j in jobs], need=False)
        body = "\n\n".join(done.get(f"补写第 {i + 1} 章", p).strip() for i, p in enumerate(parts)).replace(plan_table.MARK, rows) + "\n"

    print("统稿…", file=sys.stderr)
    prompt = f"{_EDITOR}\n**论点和分工**\n{thesis_md(t)}\n{facts_in(cat, body)}{_repeats_md(body)}\n**正文（已编句号）**\n{S.numbered(body)}\n"
    tries: list[str] = []

    def edited(raw: str):
        tries.append(raw)
        return check_edits(raw, body, titles, cat, used, lenient=len(tries) >= ATTEMPTS)
    body = run([job("统稿", prompt, edited)], need=False).get("统稿", body)

    print("写首页…", file=sys.stderr)
    prompt = f"{_FIRST}{about}{facts_in(cat, body + valuation)}{rules}\n**论点**\n{thesis_md(t)}\n\n**估值结果**\n{valuation}\n\n**定稿的正文**\n{body}\n"
    known = f"{body}\n{valuation}"
    first = run([job("首页", prompt, lambda raw: check_first(raw, cat, known))])["首页"]
    full = f"{first}\n\n{body}"

    if hard := [v for v in _violations(full, cat) if not is_cosmetic(v)]:      # 各段都过了，合起来也要过
        raise AnalystRefused(f"合成全文后核对没过：{'；'.join(hard)}", raw=full)
    if reused:
        notes.append(f"分章写作：沿用上次已完成的{'、'.join(reused)}（不再调用模型）")
    if out is not None:
        (Path(out) / RECORD).write_text(record_md(t, depth, notes), encoding="utf-8")
    return full


def finish(cat: FactCatalog, client: Client, body: str, *, draft: str, context: str, period: str, as_of: date, out: Path | None,
           plan: plan_table.Plan | None = None, model: str = "", notes: list[str] | None = None) -> str:
    """定稿检查：辩论、终审都改完之后，连首页一起查前后矛盾、与模型不符和说漏的工作过程，只改引到的句子。
    `draft`：改稿之前的全文，用来找出后来动过哪些句子。没做成就保留原文并说明，不影响已写好的研报。"""
    notes = notes if notes is not None else []
    print("定稿检查…", file=sys.stderr)
    mod = _charts()
    ids = {m.group(1) for m in mod.MARK.finditer(body)} if mod is not None else set()
    charts = [c for c in mod.menu(cat.ledger, period, as_of) if c.id in ids] if ids else []
    names = ("综合区间", *dict.fromkeys(x for r in (plan.rows if plan is not None else []) if not r.result for x in (r.label, r.name)))
    prompt = (f"{_CLASH}\n{context}\n{facts_in(cat, body)}{_clash_hints(body, draft, names)}\n"
              f"**待检查的正文（已编句号）**\n{S.numbered(body)}\n")
    tries: list[str] = []

    def check(raw: str):
        tries.append(raw)
        return check_clash(raw, body, _h2(body), cat, charts, lenient=len(tries) >= ATTEMPTS)
    name = "定稿检查"
    got = parallel.run([parallel.Job(name, fingerprint(model, prompt), lambda: _ask(client, prompt, check, name))],
                       store=parallel.Store(Path(out) / STORE) if out is not None else None, label="研报·")
    text, found = got.results.get(name) or (body, None)
    if found is None:
        e = got.failed.get(name)
        notes.append(f"分章写作：{name}没有做成，改稿之后的前后矛盾没有查（{e.__class__.__name__}: {str(e)[:120]}）")
    if left := sorted({m.group(0) for m in _PROCESS.finditer(text)}):
        notes.append(f"分章写作：正文里还有我们自己的工作过程，请看一眼：{'、'.join(left)}")
    if out is not None:
        p = Path(out) / RECORD
        old = p.read_text(encoding="utf-8").split(_FINISH_HEAD)[0].rstrip() if p.exists() else "# 写作记录"
        p.write_text(f"{old}\n\n{_FINISH_HEAD}\n\n{_found_md(found)}\n", encoding="utf-8")
    return text


_FINISH_HEAD = "## 定稿检查（辩论、终审改完之后）"


def _found_md(found: list[dict] | None) -> str:
    if not found:
        return "没有做成。" if found is None else "没有发现问题。"
    out = []
    for i, c in enumerate(found, 1):
        out += [f"{i}. **{c['type']}**：{c['why']}"] + [f"   - 原句：{q['quote']}" for q in c["quotes"]]
        out += [f"   - 改前：{f['old']}\n   - 改后：{f['new']}" for f in c["fix"]]
    return "\n".join(out)


def record_md(t: dict, depth: dict | None, notes: list[str]) -> str:
    out = ["# 写作记录", "", "## 论点和分工", "", thesis_md(t), "", "## 深度检查", ""]
    if depth is None:
        out.append("没有做成。")
    else:
        out.append("打分针对补写之前的稿子，满分 5 分，篇幅不计分。")
        out += [""] + [f"- {DIMS[k].split('：')[0]}：{depth['scores'][k]} 分。{depth['reasons'][k]}" for k in DIMS]
        out += ["", "**补写要求**"] + ([f"- 第 {g['chapter']} 章：{g['missing']}" for g in depth["gaps"]] or ["- 无"])
    if notes:
        out += ["", "## 说明", ""] + [f"- {n}" for n in notes]
    return "\n".join(out) + "\n"
