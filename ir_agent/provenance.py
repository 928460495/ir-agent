"""出处解析（spec 5.7, U12）。

代码只管两件事：出处存不存在、出处是否晚于研究时点；引文转述得忠不忠实交给模型审核者。
规范写法 `「原文」——<出处>`；解析顺序：URL → 《标题》 → 「年报」/「10-K」→ 逐字反查 → 出处不存在。
`problems` 只会出现 `出处不存在：`、`出处晚于研究时点：` 两种前缀，二者都是代码致命项。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from types import SimpleNamespace

from ir_agent import qual_review as _qr
from ir_agent.sources.external import norm

_CITE = re.compile(r"「([^「」]+)」\s*(?:——|—|--)\s*([^「」\n。；;]*)")
_URL = re.compile(r"https?://[^\s，。；、）)」》\"'<>]+")
_TITLE = re.compile(r"《([^《》]+)》")
_BARE = re.compile(r"「([^「」]+)」(?!\s*(?:——|—|--))")
# 只认明确的转述声明：「综合毛利率」「综合实力」等常见词里的「综合」不算；
# 「综合」后至多隔 12 个非标点字符就必须是《，「综合：…，《X》」不算（只用于 search，《 不被消耗，标题仍由 _TITLE 另取）
_PARAPHRASE = re.compile(r"转述|综合自|综合(?:以下|上述)?(?:资料|报道|文章)|综合[\s　：:]*[^\s，。；、]{0,12}《")
_ANNUAL = re.compile(r"(?:本期|公司)?(?:年报|10-?K)", re.I)


@dataclass
class Resolved:
    docs: list = field(default_factory=list)
    verbatim: bool = False
    problems: list[str] = field(default_factory=list)


def _by_url(url: str, corpus):
    u = norm(url).rstrip("/")
    for d in getattr(corpus, "docs", None) or []:
        if getattr(d, "url", "") and norm(d.url).rstrip("/") == u:
            return d
    return None


def _by_title(title: str, corpus):
    """`_in_corpus` 判有没有，这里取出是哪一篇（薄适配：qual_review 只返回布尔）。"""
    if not _qr._in_corpus(title, corpus):
        return None
    t = _qr._norm(title)
    for d in getattr(corpus, "docs", None) or []:
        if t in _qr._norm(d.title or ""):
            return d
    return None


def _resolve_one(quote: str, source: str, corpus, annual: str, as_of: date):
    doc = None
    url = _URL.search(source)
    if url:
        # 写了 URL 就只认 URL：对不上已取回的文档即「出处不存在」，不退回逐字反查
        doc = _by_url(url.group(0), corpus)
        if doc is None:
            return None, False, [f"出处不存在：{url.group(0)}"]
    if doc is None:
        for t in _TITLE.findall(source):
            doc = _by_title(t, corpus)
            if doc is not None:
                break
    if (doc is None and not _TITLE.search(source)
            and _ANNUAL.fullmatch(source.strip())):
        doc = SimpleNamespace(text=annual or "", title="年报", published=None,
                              url="", doc_id="年报")
    if doc is None:
        find = getattr(corpus, "find", None)
        doc = find(quote) if find else None
    if doc is None:
        written = source.strip() or quote
        msg = f"出处不存在：{written}"
        titles = _TITLE.findall(source)
        if titles:
            near = _qr._nearest(source.strip(), corpus) or _qr._nearest(titles[0], corpus)
            if near:
                msg += f"（最接近：{near}）"
        return None, False, [msg]
    pub = getattr(doc, "published", None)
    if pub is not None and pub > as_of:
        return doc, False, [f"出处晚于研究时点：{getattr(doc, 'title', '')}"
                            f"（{pub}，研究时点 {as_of}）"]
    q = norm(quote)
    verbatim = bool(q) and (q in norm(getattr(doc, "text", "") or ""))
    return doc, verbatim, []


def _no_cite(sentence: str, corpus, as_of: date, out: Resolved) -> None:
    """没有「…」——出处 时：转述行按《标题》解析（不算逐字）；裸引文走逐字反查
    （spec 5.7 第 4 步），找不到不报问题 —— 没有声称过出处。"""
    outside = _BARE.sub("", sentence)
    if _PARAPHRASE.search(outside):
        for t in _TITLE.findall(outside):
            doc = _by_title(t, corpus)
            if doc is None:
                msg = f"出处不存在：《{t}》"
                written = re.search(rf"([^\s、，,；;]*)《{re.escape(t)}》", outside)
                near = ((_qr._nearest(written.group(0), corpus) if written else "")
                        or _qr._nearest(t, corpus))
                out.problems.append(msg + (f"（最接近：{near}）" if near else ""))
                continue
            out.docs.append(doc)
            pub = getattr(doc, "published", None)
            if pub is not None and pub > as_of:
                out.problems.append(f"出处晚于研究时点：{doc.title}（{pub}，研究时点 {as_of}）")
        return
    find = getattr(corpus, "find", None)
    flags = []
    for quote in _BARE.findall(sentence):
        doc = find(quote) if find else None
        if doc is None:
            flags.append(False)
            continue
        out.docs.append(doc)
        pub = getattr(doc, "published", None)
        if pub is not None and pub > as_of:
            out.problems.append(f"出处晚于研究时点：{doc.title}（{pub}，研究时点 {as_of}）")
            flags.append(False)
        else:
            flags.append(True)
    out.verbatim = bool(flags) and all(flags)


def resolve(sentence: str, corpus, *, annual: str = "", as_of: date) -> Resolved:
    out = Resolved()
    cites = _CITE.findall(sentence or "")
    if not cites:
        _no_cite(sentence or "", corpus, as_of, out)
        for u in _URL.findall(sentence or ""):
            doc = _by_url(u, corpus)
            if doc is None:
                out.problems.append(f"出处不存在：{u}")
                continue
            out.docs.append(doc)
            pub = getattr(doc, "published", None)
            if pub is not None and pub > as_of:
                out.problems.append(f"出处晚于研究时点：{doc.title}（{pub}，研究时点 {as_of}）")
        return out
    flags = []
    for quote, source in cites:
        doc, ok, probs = _resolve_one(quote, source, corpus, annual, as_of)
        if doc is not None:
            out.docs.append(doc)
        flags.append(ok)
        out.problems.extend(probs)
    out.verbatim = bool(flags) and all(flags)
    return out
