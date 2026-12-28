"""外部数字：从已经取回的资料里挑出研报用得上的数，核对原文后放进引用区（2026-12-28）。

以前查到的市场规模、出货量、公司指引一律不准写进正文，因为账本里没有。现在模型只负责**挑**（哪句话、哪个数、
说的是谁、什么口径、哪一期），**数值由代码从原文里取**：

- 原句必须逐字出自那篇资料，数字和单位必须在原句里挨着；
- 年份、月份要在原句附近、标题里找得到，或就是发布那一年；
- 预测只收公司自己的指引和官方机构的，媒体与券商的预测不收（`external.TIER_RULE`）；
- 媒体转述的事实可以引用，口径里写明是转述。

核不过的直接丢掉，记下原因。只进引用区（`citable`），估值代码看不见。
"""
from __future__ import annotations

import json
import re
from calendar import monthrange
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from ir_agent import citable, parallel
from ir_agent.analyst import AnalystRefused
from ir_agent.citable import Cite, Kind
from ir_agent.sources.external import TIER_LABEL, Document, Tier, norm
from ir_agent.stage4_ckpt import fingerprint

PREFIX = "cite.ext."
PER_DOC, OWN_DOC = 6_000, 12_000                              # 每篇的字数；公司自己的文件指引常在后半，多给一些
BATCH, TOTAL, KEEP = 45_000, 160_000, 40                      # 每组、合计的字数；最多留几条
ATTEMPTS = 2
_ORDER = {"value_chain": 0, "strategy": 1, "": 2}              # 宏观数据账本里已有，不在这里挑


# ══ 给模型看什么 ══

def excerpt(text: str, limit: int = PER_DOC, known: str = "") -> str:
    """只留带数字的句子。每句仍是原文，去掉的地方用省略号断开。`known` 里已经有的句子不再给。"""
    known = norm(known)
    flat = re.sub(r"\s*\n\s*", " ", text)
    out, gap, size = [], False, 0
    for s in re.split(r"(?<=[。；！？])|(?<=[.;!?])\s+", flat):
        s = (s or "").strip()
        if not re.search(r"\d", s) or len(s) > 1500 or (known and norm(s) in known):          # 过长的是没有标点的表格，读不出哪个数对哪一栏
            gap = True
            continue
        if size + len(s) > limit:
            break
        out.append(("…… " if gap and out else "") + s)
        size, gap = size + len(s), False
    return "\n".join(out)


def shown(d: Document, limit: int) -> str:
    """一篇资料给模型看的句子。读过全文的（`reading`），先给挑出的原句，剩下的字数再从全文里摘；核对始终按全文。"""
    kept, size, digest = [], 0, getattr(d, "digest", "")
    for q in (digest.split("\n") if digest != d.text else ()):      # 整篇给的没有挑过，照旧从全文里摘
        if re.search(r"\d", q) and size + len(q) <= limit:
            kept.append(q)
            size += len(q)
    if not kept:
        return excerpt(d.text, limit)
    rest = excerpt(d.text, limit - size, "\n".join(kept))
    return "（读完全文后挑出的原句，一行一处）\n" + "\n".join(kept) + (f"\n（另外摘出的句子）\n{rest}" if rest else "")


def batches(corpus, as_of: date) -> list[list[tuple[str, Document, str]]]:
    """[(编号, 文档, 摘出来的句子)]，按字数分组。"""
    if corpus is None:
        return []
    docs = [d for d in corpus.docs if d.published <= as_of and d.module in _ORDER and getattr(d, "channel", "") != "peer_filing"]
    docs.sort(key=lambda d: (_ORDER[d.module], d.rank, d.tier is Tier.MEDIA))       # 稳定排序
    groups, size, total = [], BATCH + 1, 0
    for d in docs:
        t = shown(d, OWN_DOC if d.tier is Tier.COMPANY else PER_DOC)
        if not t or total + len(t) > TOTAL:
            continue
        if size + len(t) > BATCH:
            groups.append([])
            size = 0
        groups[-1].append((corpus.ref_of(d), d, t))
        size, total = size + len(t), total + len(t)
    return groups


_PROMPT = """你在为一份公司研究报告准备数据。下面是已经取回的资料，每篇前面有编号。请挑出写这份研报用得上的数字。

**挑什么**：市场规模、行业销量或出货量、价格、份额、渗透率、产能，公司自己公布的经营数据和业绩指引，对手的关键数据。
**不挑什么**：公司财报里的收入、利润这类基本数字（已经有了）；股价、市值、评级、目标价；媒体或券商自己的预测；
和这家公司的需求、竞争、成本没有关系的数字。宁缺毋滥，每篇最多 5 条，合计最多 {n} 条。

**每条怎么写**
- doc：资料编号，照抄。
- quote：包含这个数字的一句原文，逐字照抄，不翻译，不改动，不把两处拼在一起。
- number：原文里的数字，照抄，例如 304.5。不带正负号和单位。
- unit：原文里紧跟在数字后面的单位，照抄，例如 %、万辆、亿元、billion、million。
- noun：英文资料的数量单位用中文写出是什么，例如 台、箱；百分比和金额留空。
- label：这个数是什么，用中文写清对象和指标，例如 中国家用空调出厂量同比增速。增速一律叫同比增速，不叫降幅。
  区间要分成两条，label 里写明下限或上限。
- entity：说的是谁，哪家公司、哪个行业或地区。
- basis：统计口径，例如 工厂出货、零售额、规模以上企业、不变汇率。原文没写就写 原文未说明口径。
- period：数字对应的时间：2025、2025H1、2025Q3、2025-10、2025FY（公司财年）、2025-10-31 之一。1 到 9 月累计写 2025Q1-Q3。
- 原文没有写清时间或对象的，不要收。

只输出一个 JSON：{{"rows": [{{"doc": "…", "quote": "…", "number": "…", "unit": "…", "noun": "", "label": "…",
"entity": "…", "basis": "…", "period": "…"}}]}}；没有合适的就写 {{"rows": []}}。

**标的**：{code}　**分析时点**：{as_of}

{docs}
"""


# ══ 核对 ══

_NUMBER = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?")
_EN = {"trillion": 12, "tn": 12, "billion": 9, "bn": 9, "million": 6, "mn": 6, "thousand": 3}
_CN = {"万亿": 12, "亿": 8, "千万": 7, "百万": 6, "万": 4, "千": 3}
_SIGN = {"US$": "美元", "$": "美元", "€": "欧元", "£": "英镑"}
_DOWN = re.compile(r"(?:下降|减少|下滑|回落|降低|萎缩|下跌|跌|降)(?:了|约|近|超|超过|幅度为)?$"
                   r"|(?:down|declined|decreased|fell|dropped)(?:by|about|approximately)?$", re.I)
_RANGE = r"(?:-|~|～|至|到|to|and)"
_FORWARD = re.compile(r"预计|预期|预测|有望|指引|目标|expect|forecast|guidance|outlook|project|anticipat|target|will be", re.I)
_PERIOD = re.compile(r"(20\d{2})(?:(FY)|(H[12])|(Q[1-4])(-Q[2-4])?|-(\d{2})(?:-(\d{2}))?)?")
_MONTHS = "January February March April May June July August September October November December".split()


class Rejected(ValueError):
    """这一条不能用，内容是原因。"""


def _amount(quote: str, number: str, unit: str, noun: str, label: str, raw: str) -> tuple[Decimal, str, str | None]:
    """从原句里取数 → (数值, 单位, 币种)。`quote` 已规范化（去空白、统一破折号），`raw` 是原样，用来分清负号和破折号。"""
    if not _NUMBER.fullmatch(number):
        raise Rejected(f"数字「{number}」写法不对")
    u = norm(unit).replace("％", "%")
    if not u:
        raise Rejected("缺单位")
    q = quote.replace("％", "%")
    hit = re.search(rf"(?<![\d.,]){re.escape(number)}(?:({_RANGE})[$€£]?\d[\d.,]*)?{re.escape(u)}", q, re.I)
    if not hit:
        raise Rejected(f"原句里没有「{number}{unit}」")
    before = q[:hit.start()]
    # 「增长 7% 至 125 亿美元」不是区间：两头要是同一种数
    pct = u in ("%", "percent")
    head, tail = (r"\d%?", r"\d[\d.]*%") if pct else (r"\d(?:[a-z]+|[万亿千百]*[\u4e00-\u9fff]?)?", r"[$€£]?\d[\d.,]*(?![\d.,%])")
    ranged = hit.group(1) or re.match(rf"{_RANGE}{tail}", q[hit.end():], re.I) \
        or re.search(rf"{head}{_RANGE}[$€£]?$", before, re.I)
    if ranged and not re.search(r"下限|上限", label):
        raise Rejected("这是一个区间，要分成下限和上限两条")
    v = Decimal(number.replace(",", ""))
    minus = not ranged and before.endswith("-") and re.search(rf"(?<![-−－])[-−－]\s*{re.escape(number)}", raw)
    if pct:
        if minus or _DOWN.search(before):
            v = -v
        return v, "%", None
    if minus:
        v = -v
    if u in ("个百分点", "percentagepoints", "pp"):
        return (-v if _DOWN.search(before) else v), "个百分点", None
    low = u.lower()
    sign = re.search(r"([A-Z]*)([$€£])$", before)
    if low in _EN or (sign and re.fullmatch(r"[A-Za-z]+", u)):
        exp = _EN.get(low)
        if exp is None:
            raise Rejected(f"单位「{unit}」不认识")
        v *= Decimal(10) ** exp
        if sign:
            cur = _SIGN.get(sign.group(1) + sign.group(2))
            if cur is None:
                raise Rejected(f"币种「{sign.group(0)}」不认识")
            return _money(v, cur)
        if (cur := re.match(r"(?:U\.?S\.?)?dollars|euros", q[hit.end():], re.I)):
            return _money(v, "欧元" if cur.group(0).lower() == "euros" else "美元")
        if not re.fullmatch(r"[\u4e00-\u9fff]{1,6}", noun):
            raise Rejected("英文资料的数量要写明是什么单位")
        return (v / 10 ** 8, "亿" + noun, None) if v >= 10 ** 8 else (v / 10 ** 4, "万" + noun, None)
    m = re.fullmatch(r"(万亿|亿|千万|百万|万|千)?(元|人民币|美元|美金|港元|欧元)", u)
    if m:
        cur = {"人民币": "元", "美金": "美元"}.get(m.group(2), m.group(2))
        return _money(v * Decimal(10) ** _CN.get(m.group(1) or "", 0), cur)
    if re.search(r"\d", u) or len(u) > 12:
        raise Rejected(f"单位「{unit}」不对")
    return v, u, None


def _money(v: Decimal, cur: str) -> tuple[Decimal, str, str | None]:
    if cur in ("元", "美元"):
        return v, cur, "CNY" if cur == "元" else "USD"
    code = {"港元": "HKD", "欧元": "EUR", "英镑": "GBP"}[cur]
    return (v / 10 ** 8, "亿" + cur, code) if v >= 10 ** 8 else (v / 10 ** 4, "万" + cur, code)


def _period(p: str, quote: str, d: Document) -> date:
    """期间的最后一天；在原文里找不到依据就拒绝。"""
    m = _PERIOD.fullmatch(p)
    if not m:
        raise Rejected(f"期间「{p}」写法不对")
    y, _fy, half, q1, q2, mo, day = m.groups()
    month = (int(half[1]) * 6 if half else int((q2 or q1)[-1]) * 3 if q1 else int(mo) if mo else 12)
    if not 1 <= month <= 12:
        raise Rejected(f"期间「{p}」不存在")
    try:
        end = date(int(y), month, int(day) if day else monthrange(int(y), month)[1])
    except ValueError:
        raise Rejected(f"期间「{p}」不存在") from None
    whole = norm(d.text)
    at = whole.find(quote)
    near = norm(d.title) + whole[max(0, at - 300):at + len(quote) + 100]
    if y not in near and int(y) != d.published.year and f"{y[2:]}年" not in near:
        raise Rejected(f"原句附近找不到 {y} 年")
    if mo and not (re.search(rf"(?<!\d)0?{month}月", near) or f"{y}-{mo}" in near or _MONTHS[month - 1] in near):
        raise Rejected(f"原句附近找不到 {month} 月")
    return end


def to_cite(row: dict, docs: dict[str, Document], as_of: date, source_id) -> Cite:
    """一条候选 → 引用区的一条（编号先占位）；不能用就抛 `Rejected`。`source_id(doc)` 存快照并给编号。"""
    g = {k: row.get(k).strip() if isinstance(row.get(k), str) else "" for k in
         ("doc", "quote", "number", "unit", "noun", "label", "entity", "basis", "period")}
    d = docs.get(g["doc"].strip("〔〕[]"))
    if d is None:
        raise Rejected(f"没有编号为「{g['doc']}」的资料")
    if miss := [k for k in ("label", "entity", "basis") if not g[k]]:
        raise Rejected(f"缺 {'、'.join(miss)}")
    q = norm(g["quote"])
    if not 8 <= len(q) <= 400 or q not in norm(d.text):
        raise Rejected("原句在资料里找不到")
    value, unit, cur = _amount(q, g["number"], g["unit"], g["noun"], g["label"], g["quote"])
    end = _period(g["period"], q, d)
    ahead = end > d.published and not (g["period"][:4] == str(d.published.year) and len(g["period"]) == 4
                                       and not _FORWARD.search(q))
    kind = Kind.FORECAST if ahead or _FORWARD.search(q) else Kind.EXTERNAL
    own = d.tier is Tier.COMPANY
    if kind is Kind.FORECAST and not (own or d.tier is Tier.OFFICIAL):
        raise Rejected(f"{TIER_LABEL[d.tier]}的预测不收")
    basis = g["basis"] + ("（媒体转述，未见一手资料）" if d.tier is Tier.MEDIA else "（券商转述）" if d.tier is Tier.SELLSIDE else "")
    if ahead and kind is Kind.FORECAST and end.year > d.published.year + 30:
        raise Rejected(f"期间「{g['period']}」不合理")
    return Cite(key=PREFIX + "x", period=g["period"], value=value, unit=unit, label=g["label"],
                kind=Kind.DISCLOSED if own and kind is Kind.EXTERNAL else kind, entity=g["entity"], basis=basis,
                source=f"{d.publisher}《{d.title}》", source_id=source_id(d), disclosed=d.published, currency=cur,
                locator=d.url, quote=" ".join(g["quote"].split()), data_date=d.published, verified=True)


# ══ 整个过程 ══

@dataclass
class Result:
    kept: list[Cite]
    dropped: list[str]          # 每条：哪句、为什么

    def note(self) -> str:
        if not self.kept and not self.dropped:
            return "外部数字：资料里没有挑出可用的"
        why = Counter(x.rsplit("：", 1)[-1].split("「")[0] for x in self.dropped)
        return (f"外部数字：{len(self.kept)} 条核对过原文、可以引用"
                + (f"；{len(self.dropped)} 条核不过、没有采用（{'、'.join(f'{k} {n} 条' for k, n in why.most_common(3))}）"
                   if self.dropped else ""))


def clear(ledger) -> None:
    """去掉以前挑的外部数字，别的引用（多年分业务数据等）不动。"""
    old = getattr(ledger, "cites", None) or ()
    if any(c.key.startswith(PREFIX) for c in old):
        ledger.cites = citable.Cites()
        for c in old:
            if not c.key.startswith(PREFIX):
                ledger.cites.add(c)


def parse(raw: str) -> list[dict] | None:
    lo, hi = raw.find("{"), raw.rfind("}")
    try:
        rows = json.loads(raw[lo:hi + 1])["rows"] if lo >= 0 else None
    except (ValueError, KeyError, TypeError):
        return None
    return [x for x in rows if isinstance(x, dict)] if isinstance(rows, list) else None


def _ask(client, prompt: str) -> list[dict]:
    raw = ""
    for i in range(ATTEMPTS):
        raw = client(prompt + ("\n上一次的回答读不出 JSON，请只输出 JSON。\n" if i else ""))
        if (rows := parse(raw)) is not None:
            return rows
    raise AnalystRefused("挑外部数字的回答读不出 JSON", raw=raw)


def collect(r, client, *, code: str, model: str, store: parallel.Store | None) -> Result:
    """挑数、核对、放进 `r.ledger` 的引用区。登录、额度问题原样抛出；读不出回答的那一组跳过并记下。"""
    clear(r.ledger)
    groups = batches(r.corpus, r.as_of)
    jobs = []
    for i, g in enumerate(groups, 1):
        text = "\n\n".join(f"### {ref}　{d.publisher}《{d.title}》　发布 {d.published}　{TIER_LABEL[d.tier]}\n{t}" for ref, d, t in g)
        p = _PROMPT.format(n=max(10, KEEP // len(groups)), code=code, as_of=r.as_of, docs=text)
        jobs.append(parallel.Job(f"外部数字 {i}", fingerprint(model, p), lambda p=p: _ask(client, p)))
    done = parallel.run(jobs, store=store, label="研报·")
    for e in done.failed.values():
        if not isinstance(e, AnalystRefused):
            raise e
    docs = {ref: d for g in groups for ref, d, _ in g}

    def snapshot(d: Document) -> str:
        # 取回那天为准，重跑得到同一个编号
        return r.store.save(source="corpus_doc", payload={
            "doc_id": d.doc_id, "title": d.title, "publisher": d.publisher, "published": d.published.isoformat(), "text": d.text},
            url=d.url, fetched_at=datetime(d.retrieved.year, d.retrieved.month, d.retrieved.day), params={"cited_by": "outside"})

    kept, dropped, seen = [], [f"{n}：{e}" for n, e in done.failed.items()], set()
    for row in (x for rows in done.results.values() for x in rows):
        try:
            c = to_cite(row, docs, r.as_of, snapshot)
        except Rejected as e:
            dropped.append(f"{str(row.get('label', ''))[:40]}「{str(row.get('quote', ''))[:60]}」：{e}")
            continue
        same = (c.value, c.unit, c.period, c.label)
        if same in seen or len(kept) >= KEEP:
            continue
        seen.add(same)
        kept.append(citable.cites(r.ledger).add(Cite(**{**c.__dict__, "key": f"{PREFIX}{len(kept) + 1:02d}"})))
    return Result(kept, dropped)
