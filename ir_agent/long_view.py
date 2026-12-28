"""战略、产业链、因子分析怎么用长期数据（2026-12-28，和分主题收集同一个开关 `topics.flow`）。

以前这三步只看得到报告期前后一两年的数，写出来的「趋势」多半是一两年的变化。打开开关后：

- 公司：账本事实目录多一张十年年份表（`history`）；
- 行业：「行业多年数据」主题找到的资料单独点名，并写明正文里出现过哪些年份；
- 说明：几年的数能说到什么程度，写进撰写者与审核者都看得到的资料里。

只影响提示词，不往账本里写数。开关关着时 `note` 返回空串、`catalog` 原样返回，提示词逐字不变。
"""
from __future__ import annotations

import re
from datetime import date

from ir_agent import history as HI
from ir_agent.sources import topics

TREND, FEW = 5, 3                    # 至少几年才谈趋势；不到几年只能说当年的水平与同比
STRATEGY, CHAIN, FACTORS = "战略", "产业链", "因子分析"
JUDGE = ("（只供引用和画图；", "（")     # 年份表的表头是给写研报那一步的；这三步还要拿它下判断
_YEAR = re.compile(r"(?<!\d)(?:19[89]|20[0-4])\d(?!\d)")

_COMMON = f"""- **先看全部年份，再看最近一年**：说出这些年的高点、低点和现在处在哪一段，再谈今年的变化。
- **至少连续 {TREND} 年的数才能写「趋势」「长期」「结构性」**，并写出起止年份和中间转向的年份。一两年的升降只写成「当年的变化」，不能当趋势，
  也不能拿它往后推几年。中间某一年大起大落的，先看「读数时注意」里有没有重述、并购，再写原因。
- 空着的年份不补、不估、不用前后两年去推；引用往年数照抄年份表的占位符，只改年份，「—」的年份不能引。
- **行业的数只用资料原文写出的**，写清年份与统计口径；口径不同的两份资料不要接成一条，口径变过的年份前后不直接比。
  用公司的增速对照行业的增速，才能说公司是跟着行业走，还是份额在变。"""

_STEP = {
    STRATEGY: """- 护城河：宽窄与趋势要对照全部年份的投入资本回报率、毛利率，尤其是行业最差的那几年有没有守住。
- 五力：同业竞争、替代品的强弱，用多年的价格、产能、集中度说明是一直如此，还是最近才变。
- 不确定性：写明这个变量过去这些年最差到过什么程度，「不利时如何变化」与它对照；历史里没有出现过的情形要明说。""",
    CHAIN: """- 环节：写清供需与价格是处在上行、下行还是平稳阶段，依据是哪几年的数。
- 议价：对照原料或售价大涨、大跌的年份里本公司毛利率怎么走，说明成本能不能传导出去；只有一年的周转天数不够下结论。
- 行业规模：那一行仍只填最近一期；多年的变化写在环节说明里。""",
    FACTORS: f"""- 选因子：优先选多年里真正带动营收、毛利率变化的量；某个量多年几乎不动的，不必单列。
- 周期公司：中段取一个完整周期的平均，写明用了哪几年；数据不够一个周期时明说，不要拿最近两三年的平均当中段。
- 因子取值的幅度：在数据线索里写明过去这些年的最高、最低与所在年份，供下一步定三档取值时对照。
- 写法：`历史:` 的取法与数据线索里的 `[[key]]` 只能用【账本里已有的 key】里的，`cite.` 开头的代码不会取来计算；
  常量要用多年平均时，出处栏写算式，如（算式：([[cite.hist.gross_margin@2023FY]] + [[cite.hist.gross_margin@2024FY]]) ÷ 2），年份按实际用到的写。""",
}


def on() -> bool:
    return topics.flow() == topics.TOPICS


def _span(ys) -> str:
    return HI._years([f"{y}FY" for y in ys])                                                  # noqa: SLF001


def _company(led, period: str, as_of: date) -> str:
    pers = HI.periods(period)
    ys = [int(p[:4]) for p in pers if HI._get(led, "revenue", p, as_of) is not None]          # noqa: SLF001
    if not ys:
        return "- 公司：账本里没有取到年度数据，不能写公司的长期变化，直说没有取到。"
    head = f"- 公司：账本里有 {_span(ys)} 共 {len(ys)} 年的年度数据"
    if len(ys) < FEW:
        return head + "。**只有这几年，看不出趋势**：只写当年的水平与同比，并说明历史数据不足。"
    head += "，见账本事实目录末尾的年份表"
    return head + ("。" if len(ys) >= TREND else f"。不足 {TREND} 年，只写这几年的变化，不写长期趋势，并说明年数不够。")


def history_docs(corpus) -> list:
    return [d for d in getattr(corpus, "docs", None) or [] if d.slot == topics.HISTORY]


def _industry(corpus, as_of: date, *, full: bool) -> str:
    docs = history_docs(corpus)
    if not docs:
        return "- 行业：这次没有找到多年数据。行业的长期变化直说没有取到，不能用公司的数代替，也不能凭印象写。"
    out, seen = ["- 行业：「行业多年数据」这一主题的资料（年份是代码在给你的正文里数到的，不代表每年都有数）："], set()
    for d in docs:
        ys = sorted({y for y in map(int, _YEAR.findall(d.for_prompt())) if y <= as_of.year})
        seen |= set(ys)
        out.append(f"  · 〔{corpus.ref_of(d)}〕 {d.cite()}　出现的年份：{_span(ys) or '没有'}")
        if full:
            out.append("  " + d.for_prompt().replace("\n", "\n  "))
    if len(seen) < TREND:
        out.append(f"  这些资料合起来只看到 {len(seen)} 个年份，**看不出行业的长期趋势**：只写这几年的情况，并说明没有更长的数据。")
    return "\n".join(out)


def note(step: str, *, ledger, period: str, as_of: date, corpus) -> str:
    """给撰写者与审核者的「长期数据怎么用」。因子分析看不到资料正文，所以连行业多年资料的正文一起给。"""
    if not on():
        return ""
    return "\n".join([f"【长期数据】（{step}必须用到；审核时也按这几条查）", _company(ledger, period, as_of),
                      _industry(corpus, as_of, full=step == FACTORS), _COMMON, _STEP[step]])


def catalog(cat, text: str, *, period: str):
    """后面几步的可引用清单：战略、产业链的结论（`text`）引用了哪几个往年数，就补上哪几个。
    不补的话，简报的裁判会以为这些占位符是编的，把句子删掉。"""
    if not on():
        return cat
    try:
        whole = type(cat).from_ledger(cat.ledger, period=period, as_of=cat.as_of, history=True)
    except Exception:                                       # noqa: BLE001 —— 年份表排不出来时照旧用原清单
        return cat
    have = set(cat.tokens)
    more = [e for e in whole.entries if e.in_table and e.token not in have and e.token in text]
    if more:
        cat.entries, cat.years = [*cat.entries, *more], whole.years
    return cat
