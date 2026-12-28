"""逐份阅读留下的原句，接进写作（2026-12-28）。

`reading` 让每份长资料由一个 agent 读完全文、挑出原句。这里把本公司年报、电话会议、公司公告、同行年报的原句
挑成一份不超过 `POOL` 字的摘录：定论点、深度检查、辩论、改稿、终审、定稿检查都看整份；每章只看自己用得到的几类，
补写时再按缺口多给一些。写作时看得到的，后面审稿时也看得到，否则有依据的话会被当成编的。

网页的原句不放进来：前面各步的结论已经用过，里面的数字由 `outside` 挑。没有读过资料时什么都不给，提示词与原来逐字相同。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path

from ir_agent import reading
from ir_agent.sources.external import Tier, norm

POOL, CHAPTER, MORE = 40_000, 12_000, 6_000      # 整份、每章、补写时另给的字数
_WEIGHT = {"annual": 3, "transcript": 3, "company": 2, "peer_filing": 1}      # 装不下时各类资料每份分到的比例
# 每类章节用哪几类资料，数字是分到的比例；年报按章节分
_USES: dict[str, dict[str, int]] = {
    "industry": {"peer_filing": 2, "annual:industry_view": 3, "annual:core_competency": 2, "annual:business": 2, "annual:mda": 1, "transcript": 1},
    "business": {"annual:business": 3, "annual:core_competency": 2, "annual:mda": 3, "annual:outlook": 2, "transcript": 3, "company": 2},
    "financials": {"annual:outlook": 3, "annual:mda": 3, "annual:market_risk": 1, "transcript": 2, "company": 2},
    "forecast": {"transcript": 3, "company": 3, "annual:outlook": 2, "annual:mda": 3, "annual:business": 1, "annual:market_risk": 1},
    "valuation": {"transcript": 2, "annual:outlook": 1, "annual:mda": 1, "peer_filing": 1},
    "risks": {"annual:risks": 3, "annual:market_risk": 2, "annual:governance": 1, "transcript": 1, "company": 1, "peer_filing": 1},
}
_HEAD = """
**从长资料里摘出的原句**（公司年报、电话会议、公告、同行年报；每句都在原文里核对过，只是摘录，这里没有不等于原文没有）
- 用来讲清事实和原因。前面的材料与原句不一致时，以原句为准，并看清说的是哪一年、谁说的。
- 句子里的数字不能照写进正文，要用数字仍然只能写「可用事实」里的占位符；没有占位符的，只用文字说方向和原因。
- 外文的句子译成中文转述，不加引号。同行年报是对手自己的说法，转存的纪要是二手资料。
"""


@dataclass(frozen=True)
class Source:
    group: str                  # annual:<章节> / transcript / company / peer_filing
    title: str
    quotes: tuple[str, ...]     # 按原文先后

    @property
    def size(self) -> int:
        return sum(map(len, self.quotes))


# ══ 取哪些 ══

def _split(text: str) -> list[str]:
    """整篇给的资料切成句子，跨行的句子接回来；没有标点的长表格按 `QUOTE_MAX` 字切开。"""
    flat = re.sub(r"(?<=[\u4e00-\u9fff，、])\s*\n\s*(?=[\u4e00-\u9fff])", "", text)
    flat = re.sub(r"\s*\n\s*", " ", flat)
    out = []
    for s in re.split(r"(?<=[。；！？])|(?<=[.;!?])\s+", flat):
        s = (s or "").strip()
        out += [s[i:i + reading.QUOTE_MAX] for i in range(0, len(s), reading.QUOTE_MAX)]
    return out


def sources(corpus, out: Path | None, as_of: date) -> list[Source]:
    """读过的本公司年报各节，和资料库里读过的电话会议、公告、同行年报。没有读过就是空的。"""
    got, known, seen = [], "", set()
    for k, label, qs in sorted(reading.annual(out), key=lambda x: x[0] == "mda"):      # 整章里和各节重复的句子只留一次
        qs = [x for q in qs for x in (_split(q) if len(q) > reading.QUOTE_MAX else [q])]
        if kept := tuple(q for q in qs if not (k == "mda" and norm(q) in known)):
            got.append(Source(f"annual:{k}", f"公司年报「{label}」", kept))
        known += "\n" + "\n".join(map(norm, qs))
    for d in (corpus.docs if corpus is not None else ()):
        digest = getattr(d, "digest", "")
        qs = tuple(_split(digest) if digest == d.text else (q for q in digest.split("\n") if q.strip()))
        group = ch if (ch := getattr(d, "channel", "")) in ("transcript", "peer_filing") else "company" if d.tier is Tier.COMPANY and not d.module else ""
        if qs and group and d.published <= as_of and d.doc_id not in seen:
            seen.add(d.doc_id)
            got.append(Source(group, f"{d.publisher}《{d.title}》（{d.published}）", qs))
    return got


# ══ 装进字数 ══

def _words(text: str) -> set[str]:
    han = "".join(c if "\u4e00" <= c <= "\u9fff" else " " for c in text)
    return ({w[i:i + 2] for w in han.split() for i in range(len(w) - 1)}
            | {w.lower() for w in re.findall(r"[A-Za-z][A-Za-z&.-]{2,}", text)})


def _spread(n: int) -> list[int]:
    """0 到 n-1 的一种取法：取前几个时大致均匀分布在全文，而不是都挤在开头。"""
    width = max(1, (n - 1).bit_length())
    return [k for i in range(2 ** width) if (k := int(f"{i:0{width}b}"[::-1], 2)) < n]


def _trim(s: Source, limit: int, want: set[str]) -> Source:
    """装不下时先留和这一章有关的，再留带数字的，其余在全文里均匀地取。"""
    if s.size <= limit:
        return s
    at = {k: i for i, k in enumerate(_spread(len(s.quotes)))}
    order = sorted(range(len(s.quotes)), key=lambda k: (-min(3, len(want & _words(s.quotes[k]))),
                                                        not re.search(r"\d", s.quotes[k]), at[k]))
    keep, size = set(), 0
    for k in order:
        if size + len(s.quotes[k]) <= limit:
            keep.add(k)
            size += len(s.quotes[k])
    return replace(s, quotes=tuple(q for k, q in enumerate(s.quotes) if k in keep))


def fit(got: list[Source], limit: int, weights: dict[str, int] | None = None, about: str = "") -> list[Source]:
    """合计不超过 `limit` 字。每份按比例分，用不完的让给别的。`weights` 里没有的那类不要。"""
    def weight(s: Source) -> int:
        return _WEIGHT[s.group.split(":")[0]] if weights is None else weights.get(s.group, 0)
    left, room, want, share = [s for s in got if weight(s)], limit, _words(about), {}
    while left:
        unit = room / sum(map(weight, left))
        small = [s for s in left if s.size <= unit * weight(s)]
        for s in small or left:
            share[s] = s.size if small else int(unit * weight(s))
        if not small:
            break
        room -= sum(s.size for s in small)
        left = [s for s in left if s not in small]
    cut = [_trim(s, share[s], want) for s in got if s in share]
    return [s for s in cut if s.quotes]


def md(got: list[Source]) -> str:
    return "" if not got else _HEAD + "".join(f"\n【{s.title}】\n" + "".join(f"- {q}\n" for q in s.quotes) for s in got)


# ══ 写作时用 ══

def pool(corpus, out: Path | None, as_of: date) -> list[Source]:
    return fit(sources(corpus, out, as_of), POOL)


def for_chapter(got: list[Source], kind: str, about: str) -> list[Source]:
    """这一章用得到的几类。`about`：这一章的标题、问题和要点。"""
    return fit(got, CHAPTER, _USES[kind], about)


def more(got: list[Source], shown: list[Source], about: str) -> list[Source]:
    """补写时另给的：整份摘录里这一章还没看过、又和缺口有关的句子。"""
    have, want = {q for s in shown for q in s.quotes}, _words(about)
    rest = [replace(s, quotes=qs) for s in got
            if (qs := tuple(q for q in s.quotes if q not in have and want & _words(f"{s.title} {q}")))]
    return fit(rest, MORE, about=about)
