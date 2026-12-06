"""出处解析（spec 5.7, U12）。

代码只管两件事：出处存不存在、出处是否晚于研究时点；引文转述得忠不忠实交给模型审核者。
规范写法 `「原文」〔D:0e344a〕` / `「原文」〔年报·章节〕` / `转述〔D:…〕〔D:…〕`（spec 2026-12-06 出处编号）：
编号先解析、按编号表精确查（括号与冒号宽松，编号本体精确；多抄少抄一位时唯一前缀可认）。
句中没被编号覆盖的部分走旧写法 `「原文」——<出处>`；解析顺序：URL → 《标题》 → 「年报」/「10-K」→
逐字反查 → 出处不存在。旧写法解析不出、而本库有编号表时，致命文字附「出处须写资料编号」与最接近的编号。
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

# 资料编号。括号 〔〕【】[]()（） 与冒号 :： 宽松（Review Focus 1），编号本体精确；
# 年报/10-K 章节只认 〔〕【】（章节名本身可带全角括号，如「所处行业情况（管理层自述）」）。
# D 编号：D 必须大写、本体只认 ASCII（不要求十六进制：美股 doc_id 有 TSLA_2025Q1、
# 0001318605-25-000012 这类）—— 否则「（D：同比口径）」「（d:不含汇兑影响）」都成了不存在的编号、
# 判代码致命。[] () 两种写法前面不能紧挨 ASCII 字母数字或 /，免得把 URL 里的 (D:x) 当编号。
_SEP = r"\s*[·・•‧]\s*"
_ANN_TAG = r"年报|10-?[Kk]"
_DID = r"D\s*[:：]\s*([0-9A-Za-z][0-9A-Za-z_.\-/+=]*)"
_NOT_IN_WORD = r"(?<![0-9A-Za-z_/])"
ID_RE = re.compile(
    rf"〔\s*(?:{_DID}|({_ANN_TAG})(?:{_SEP}([^〔〕\n]+?))?)\s*〕"
    rf"|【\s*(?:{_DID}|({_ANN_TAG})(?:{_SEP}([^【】\n]+?))?)\s*】"
    rf"|{_NOT_IN_WORD}\[\s*{_DID}\s*\]"
    rf"|{_NOT_IN_WORD}[(（]\s*{_DID}\s*[)）]")
_RUN_GAP = re.compile(r"[\s、，,]*")                       # 一串编号之间允许的间隔
# 编号紧跟的引文：引文与编号之间只许空白，或「——一个出处短语」（旧写法后补了编号，如
# 「…」——电器杂志《…》〔D:…〕：编号认领该引文，旧写法不再重复解析该标题）。
# 出处短语里不许有 ，,、：「…」——《不存在的刊》，营收增长〔D:…〕 的编号属于后一分句，
# 认领了引文就会把旧写法出处剪掉、编造的标题/URL 不再被核（fix round 2）。
_QUOTE_TAIL = re.compile(r"「([^「」]+)」\s*(?:(?:——|—|--)[^「」。；;\n〔〕【】，,、]*)?$")
# 编号在引文之前（据〔D:…〕，「…」）：中间只许 据/见/，/：/空白
_QUOTE_HEAD = re.compile(r"[\s据见，,：:]*「([^「」]+)」")
_QUOTE_OWNED = re.compile(r"\s*(?:——|—|--|〔|【|\[|\(|（)")   # 引文后自带出处：前置编号不抢
_PARA_TAIL = re.compile(r"转述[\s：:]*$")                   # 编号紧跟的「转述」
_PREFIX_MIN = 5          # D: 编号少于 5 位不做前缀匹配（Review Focus 2）
_SEC_PREFIX_MIN = 4      # 章节名少于 4 字不做前缀匹配
_NEAR_LCP = 3            # 无引文可依时，与输入公共前缀不足 3 位的编号不作「最接近」


def _id_parts(m: re.Match) -> tuple[str, str, str]:
    """(种类 "D"/"A", 编号本体或章节名, 年报标签)。`〔年报〕` 的章节名为空串。"""
    g = m.groups()
    d = g[0] or g[3] or g[6] or g[7]
    if d:
        return "D", d, ""
    return "A", (g[2] or g[5] or "").strip(), g[1] or g[4]


def _sec_norm(name: str) -> str:
    return re.sub(r"\s", "", name or "").replace("(", "（").replace(")", "）")


def _annual_doc(name: str, text: str, tag: str):
    title = f"{tag}·{name}" if name else tag
    return SimpleNamespace(text=text or "", title=title, published=None, url="", doc_id=title)


class _Ids:
    """本次解析可见的编号：Corpus 的编号表（惰性取）+ 年报章节表。"""

    def __init__(self, corpus, annual: str, sections, tag: str):
        self.corpus, self.annual, self.tag = corpus, annual or "", tag
        self.sections = dict(sections or {})
        self._table = None

    @property
    def table(self) -> dict:
        if self._table is None:
            f = getattr(self.corpus, "ref_ids", None)
            self._table = dict(f()) if callable(f) else {}
        return self._table

    @property
    def active(self) -> bool:
        return bool(self.sections) or bool(self.table)

    def ref_of(self, doc) -> str:
        return next((k for k, d in self.table.items() if d is doc), "")

    def doc(self, body: str):
        t = self.table
        if "D:" + body in t:
            return t["D:" + body]
        if len(body) < _PREFIX_MIN:
            return None
        hits = [k for k in t if k[2:].startswith(body) or body.startswith(k[2:])]
        return t[hits[0]] if len(hits) == 1 else None

    def near_doc(self, body: str, quote: str = "") -> str:
        """编号查不到时的最接近：先给逐字含该引文的文档；否则只在与某编号公共前缀 ≥3 时按相似给
        （照抄一个不相干的真实编号会通过代码核对、悄悄错引，不如不给）。"""
        from difflib import SequenceMatcher
        find = getattr(self.corpus, "find", None)
        doc = find(quote) if (quote and find) else None
        if doc is not None:
            k = self.ref_of(doc)
            if k:
                return f"〔{k}〕"
        best = max(((_lcp(body, k[2:]), SequenceMatcher(None, body, k[2:]).ratio(), k)
                    for k in self.table), default=None)
        return f"〔{best[2]}〕" if best and best[0] >= _NEAR_LCP else ""

    def example(self, near: str = "") -> str:
        """「出处须写资料编号（如…）」的示例：最接近 → 本库任一编号 → 任一章节编号 → 无。"""
        if near:
            return near
        if self.table:
            return f"〔{next(iter(self.table))}〕"
        if self.sections:
            return f"〔{self.tag}·{next(iter(self.sections))}〕"
        return ""

    def section(self, name: str):
        """(章节表里的名称, 正文)；精确命中优先，否则唯一前缀（双向）。"""
        n = _sec_norm(name)
        keys = {_sec_norm(k): k for k in self.sections}
        if n in keys:
            k = keys[n]
            return k, self.sections[k]
        if len(n) < _SEC_PREFIX_MIN:
            return None
        hits = [k for nk, k in keys.items() if nk.startswith(n) or n.startswith(nk)]
        return (hits[0], self.sections[hits[0]]) if len(hits) == 1 else None

    def near_section(self, name: str, floor: float = 0.0, quote: str = "") -> str:
        from difflib import SequenceMatcher
        q = norm(quote)
        if q:
            k = next((k for k, v in self.sections.items() if q in norm(v or "")), "")
            if k:
                return f"〔{self.tag}·{k}〕"
        n = _sec_norm(name)
        best = max(((SequenceMatcher(None, n, _sec_norm(k)).ratio(), k) for k in self.sections),
                   default=(0.0, ""))
        return f"〔{self.tag}·{best[1]}〕" if best[1] and best[0] > floor else ""

    def near_for_legacy(self, written: str, near_title: str) -> str:
        """旧写法解析失败时最接近的编号：先按撰写者写的年报章节，再按最接近的标题。"""
        if self.sections and _ANNUAL.search(written):
            name = re.sub(r"^.*?(?:年报|10-?K)[\s·・•‧：:—-]*", "", written, count=1, flags=re.I)
            if name:
                hit = self.section(name)
                if hit is not None:
                    return f"〔{self.tag}·{hit[0]}〕"
                near = self.near_section(name, floor=_qr._NEAR - 1e-9)
                if near:
                    return near
        title = near_title or _qr._nearest(written, self.corpus)
        if title:
            k = next((k for k, d in self.table.items() if (getattr(d, "title", "") or "") == title), "")
            if k:
                return f"〔{k}〕"
        return ""


def _lcp(a: str, b: str) -> int:
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


def _missing(written: str, ids, near: str = "") -> str:
    """旧写法的「出处不存在」。本库有编号表时提示改写编号（Global Constraints 格式）。"""
    if ids is None:
        return f"出处不存在：{written}" + (f"（最接近：{near}）" if near else "")
    nid = ids.near_for_legacy(written, near)
    ex = ids.example(nid)
    return (f"出处不存在：{written}——出处须写资料编号" + (f"（如{ex}）" if ex else "")
            + (f"，最接近：{nid}" if nid else ""))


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


def _resolve_one(quote: str, source: str, corpus, annual: str, as_of: date, ids=None):
    doc = None
    url = _URL.search(source)
    if url:
        # 写了 URL 就只认 URL：对不上已取回的文档即「出处不存在」，不退回逐字反查
        doc = _by_url(url.group(0), corpus)
        if doc is None:
            return None, False, [_missing(url.group(0), ids)]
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
        near = ""
        titles = _TITLE.findall(source)
        if titles:
            near = _qr._nearest(source.strip(), corpus) or _qr._nearest(titles[0], corpus)
        return None, False, [_missing(written, ids, near)]
    pub = getattr(doc, "published", None)
    if pub is not None and pub > as_of:
        return doc, False, [f"出处晚于研究时点：{getattr(doc, 'title', '')}"
                            f"（{pub}，研究时点 {as_of}）"]
    q = norm(quote)
    verbatim = bool(q) and (q in norm(getattr(doc, "text", "") or ""))
    return doc, verbatim, []


def _no_cite(sentence: str, corpus, as_of: date, out: Resolved, ids=None) -> list[bool]:
    """没有「…」——出处 时：转述行按《标题》解析（不算逐字）；裸引文走逐字反查
    （spec 5.7 第 4 步），找不到不报问题 —— 没有声称过出处。返回逐字标记（转述记一个 False）。"""
    outside = _BARE.sub("", sentence)
    if _PARAPHRASE.search(outside):
        for t in _TITLE.findall(outside):
            doc = _by_title(t, corpus)
            if doc is None:
                written = re.search(rf"([^\s、，,；;]*)《{re.escape(t)}》", outside)
                near = ((_qr._nearest(written.group(0), corpus) if written else "")
                        or _qr._nearest(t, corpus))
                out.problems.append(_missing(f"《{t}》", ids, near))
                continue
            out.docs.append(doc)
            pub = getattr(doc, "published", None)
            if pub is not None and pub > as_of:
                out.problems.append(f"出处晚于研究时点：{doc.title}（{pub}，研究时点 {as_of}）")
        return [False]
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
    return flags


def _legacy(sentence: str, corpus, annual: str, as_of: date, out: Resolved, ids) -> list[bool]:
    """旧写法（`「原文」——出处`、转述《标题》、裸引文、URL）。返回逐字标记，问题与文档记入 out。"""
    cites = _CITE.findall(sentence)
    if not cites:
        flags = _no_cite(sentence, corpus, as_of, out, ids)
        for u in _URL.findall(sentence):
            doc = _by_url(u, corpus)
            if doc is None:
                out.problems.append(_missing(u, ids))
                continue
            out.docs.append(doc)
            pub = getattr(doc, "published", None)
            if pub is not None and pub > as_of:
                out.problems.append(f"出处晚于研究时点：{doc.title}（{pub}，研究时点 {as_of}）")
        return flags
    flags = []
    for quote, source in cites:
        doc, ok, probs = _resolve_one(quote, source, corpus, annual, as_of, ids)
        if doc is not None:
            out.docs.append(doc)
        flags.append(ok)
        out.problems.extend(probs)
    return flags


def _resolve_id(m: re.Match, ids: _Ids, as_of: date, quote: str = ""):
    """一个编号 → (文档或 None, 问题或 None)。`quote` 是该编号认领的引文（找最接近用）。"""
    kind, key, _tag = _id_parts(m)
    raw = m.group(0).strip()
    if kind == "D":
        doc = ids.doc(key)
        if doc is None:
            near = ids.near_doc(key, quote)
            return None, f"出处不存在：{raw}" + (f"（最接近：{near}）" if near else "")
        pub = getattr(doc, "published", None)
        if pub is not None and pub > as_of:
            return doc, (f"出处晚于研究时点：〔{ids.ref_of(doc) or 'D:' + key}〕"
                         f"{getattr(doc, 'title', '')}（{pub}，研究时点 {as_of}）")
        return doc, None
    if not key:
        return _annual_doc("", ids.annual, ids.tag), None
    hit = ids.section(key)
    if hit is None:
        near = ids.near_section(key, floor=_qr._NEAR - 1e-9, quote=quote)
        return None, f"出处不存在：{raw}" + (f"（最接近：{near}）" if near else "")
    return _annual_doc(hit[0], hit[1], ids.tag), None


def _by_ids(s: str, ids: _Ids, as_of: date, out: Resolved, flags: list[bool]) -> str:
    """编号路径：引文后紧跟的一串编号归该引文，「转述」后的一串编号归该转述，其余编号单独核存在。
    返回去掉已解析部分的句子，交旧写法处理剩下的引文。"""
    runs: list[list[re.Match]] = []
    for m in ID_RE.finditer(s):
        if runs and _RUN_GAP.fullmatch(s[runs[-1][-1].end():m.start()]):
            runs[-1].append(m)
        else:
            runs.append([m])
    cuts = []
    for run in runs:
        start, end = run[0].start(), run[-1].end()
        q, span = _QUOTE_TAIL.search(s, 0, start), None
        if q:
            span = (q.start(), end)
        else:
            q = _QUOTE_HEAD.match(s, end)
            if q and not _QUOTE_OWNED.match(s, q.end()):
                span = (start, q.end())
            else:
                q = None
        got = [_resolve_id(m, ids, as_of, q.group(1) if q else "") for m in run]
        for doc, prob in got:
            if doc is not None:
                out.docs.append(doc)
            if prob:
                out.problems.append(prob)
        if q:
            quote = norm(q.group(1))
            flags.append(bool(quote) and any(
                doc is not None and prob is None and quote in norm(getattr(doc, "text", "") or "")
                for doc, prob in got))
            cuts.append(span)
        else:
            p = _PARA_TAIL.search(s, 0, start)
            cuts.append((p.start() if p else start, end))
            flags.append(False)        # 转述或单独的编号：没有可逐字核的引文
    rest, pos = [], 0
    for a, b in sorted(cuts):
        if a >= pos:
            rest.append(s[pos:a])
            rest.append("；")
        pos = max(pos, b)
    rest.append(s[pos:])
    return "".join(rest)


def resolve(sentence: str, corpus, *, annual: str = "", as_of: date,
            sections: dict[str, str] | None = None, annual_tag: str = "年报") -> Resolved:
    """`sections`：年报章节名 → 章节正文（`〔年报·章节〕` 查它）；`annual_tag`：us 传 "10-K"。"""
    s = sentence or ""
    ids = _Ids(corpus, annual, sections, annual_tag)
    out = Resolved()
    flags: list[bool] = []
    if ID_RE.search(s):
        s = _by_ids(s, ids, as_of, out, flags)
    flags += _legacy(s, corpus, annual, as_of, out, ids if ids.active else None)
    out.verbatim = bool(flags) and all(flags)
    return out


def section_texts(secs) -> dict[str, str]:
    """年报 / 10-K 叙述章节（`SectionSet`）→ `resolve(sections=…)` 用的 {章节名: 正文}；没有 → {}。
    键与提示词里标的 `〔年报·<s.label>〕` 同一个名字，正文是撰写者看到的那段摘录。"""
    return {s.label: s.text or "" for s in (secs.sections.values() if secs is not None else ())}


def section_pages(secs) -> dict[str, int] | None:
    """`render_ids(sections_pages=…)` 用的 {章节名: 原文页码}；没有章节对象 → None（按写的名称渲染）。
    10-K 是 HTML、页码为 0，渲染时不写页码。"""
    return None if secs is None else {s.label: s.page for s in secs.sections.values()}


def render_ids(text: str, corpus, sections_pages: dict[str, int] | None = None,
               annual_tag: str = "年报") -> str:
    """编号 → 人读的出处：`出版方《标题》（日期）`、`年报·章节（原文第 N 页）`；认不出的编号原样保留。
    没给 `sections_pages` 时年报章节编号按写的名称渲染（无页码）。"""
    ids = _Ids(corpus, "", dict.fromkeys(sections_pages or {}, ""), annual_tag)

    def sub(m: re.Match) -> str:
        kind, key, _tag = _id_parts(m)
        if kind == "D":
            doc = ids.doc(key)
            if doc is None:
                return m.group(0)
            pub = getattr(doc, "published", None)
            return (f"{getattr(doc, 'publisher', '') or ''}《{getattr(doc, 'title', '')}》"
                    + (f"（{pub}）" if pub else ""))
        if not key:
            return annual_tag
        if sections_pages is None:
            return f"{annual_tag}·{key}"
        hit = ids.section(key)
        if hit is None:
            return m.group(0)
        page = sections_pages.get(hit[0])
        return f"{annual_tag}·{hit[0]}" + (f"（原文第 {page} 页）" if page else "")

    return ID_RE.sub(sub, text or "")


def render_ids_prose(text: str, corpus, sections_pages: dict[str, int] | None = None,
                     annual_tag: str = "年报") -> str:
    """人读产物用的 `render_ids`：编号换回出处前补上分隔，读起来同旧写法 ——
    `「原文」〔D:…〕` → `「原文」——出版方《标题》（日期）`；`转述〔D:a〕〔D:b〕` → `转述：A、B`。
    认不出的编号原样保留；没有编号的文本逐字不变。"""
    t = text or ""
    if not ID_RE.search(t):
        return t
    marks = []

    def mark(m: re.Match) -> str:
        marks.append(m.group(0))
        return f"\x00{len(marks) - 1}\x00"
    t = ID_RE.sub(mark, t)                                   # 先占位，分隔只按编号的位置补
    t = re.sub(r"」[ \t]*(?=\x00)", "」——", t)
    t = re.sub(r"(转述)[ \t]*(?=\x00)", r"\1：", t)
    t = re.sub(r"(\x00\d+\x00)[ \t]*(?=\x00)", r"\1、", t)
    t = re.sub(r"\x00(\d+)\x00", lambda m: marks[int(m.group(1))], t)
    return render_ids(t, corpus, sections_pages, annual_tag)

