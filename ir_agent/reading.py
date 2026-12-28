"""读长资料（2026-12-28）：最多三个 agent，各分到一批资料，从头读到尾，挑出有用的句子交给后面各步。

以前资料进提示词前先被切短：网页只给前 2,000 字，电话会议前 8,000 字，年报每节 3,000 到 6,000 字，后面的内容
没有一个模型看过。现在：

- **只有三个 agent**（用户 2026-12-28 决定，省 token）：公司年报；公司公告；电话会议、同行年报和网页；
- **只交编号，不抄原句**。全文先由代码切成句子、编好号，agent 只回答选哪几号，句子由代码从原文里取，所以不会抄错，
  也省下抄写的 token；
- 后面各步看到的就是这些原句，照样能逐字引用、逐字核对，资料编号不变；
- 本来就不超过长度限制的不读，照旧整篇给；一批超过 `BATCH` 时，长的几份只读前面一部分，并记下来；读不成的沿用原来的前若干字；
- 每个 agent 读完就存（`reading.json`），额度中断后重跑只补没读的；以后各阶段读回同一份，不再调模型。原文变了就不用旧的摘录。

和分主题收集同一个开关（`topics.flow`）。
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, replace
from pathlib import Path

from ir_agent import parallel
from ir_agent.analyst import AnalystRefused
from ir_agent.sources.external import norm
from ir_agent.stage4_ckpt import fingerprint

STORE = "reading.json"
USED = "annual_read"                         # `state.json` 里的键
BATCH = 120_000                              # 一个 agent 最多读多少 token（`tokens` 的估计，偏高）
QUOTE_MIN, QUOTE_MAX = 8, 600
ATTEMPTS = 2
WEB, CALL, SECTION, MDA = 3_000, 10_000, 8_000, 12_000    # 每份最多留多少字：网页；电话会议、同行年报；本公司年报每节；管理层讨论整章
_LIMIT = {"transcript": CALL, "peer_filing": CALL}
ANNUAL, FILED, TALK = "公司年报", "公司公告", "电话会议、同行年报和网页"      # 三个 agent 各读什么
READERS = (ANNUAL, FILED, TALK)

_PROMPT = """你在为一份公司研究报告读资料。下面共 {n} 份资料，每句话前面有编号。请从头读到尾，挑出对研究这家公司有用的句子，只回答编号。

**研究对象**：{subject}

**挑什么**
- 需求、价格、产能、成本、份额、客户、竞争对手、政策与监管的事实，优先挑带数字的；
- 一次给出多年数字的句子或表格行，几年都要留；
- 公司自己公布的经营数据、业绩指引和它的前提；管理层回答提问时说出的具体情况；
- 风险、一次性因素、口径或会计处理的变化；和常见看法相反的事实也要挑。
**不挑什么**：套话、口号、法律声明、目录、与这家公司和它所在行业无关的内容。

**怎么答**
- 每份资料各挑各的，按重要程度从高到低排，字数不要超过那份资料标明的上限；没有有用的内容就给空的。
- 单独看不懂的句子，把前后能让人看懂的那几句一起选上；表格行要连同它的表头一起选。
- 连着的几句写成 "12-15"。

只输出一个 JSON，键是资料的序号，值是编号：{{"1": [12, "15-18", 7], "2": []}}

{docs}
"""


def tokens(text: str) -> int:
    """大约多少 token：汉字算一个，其他每三个字符算一个。"""
    han = sum("\u3000" <= c <= "\u9fff" or "\uff00" <= c <= "\uffef" for c in text)
    return han + (len(text) - han) // 3


def split(text: str) -> list[str]:
    """切成句子，跨行的句子接回来；没有标点的长表格按 `QUOTE_MAX` 字切开，不切在一个数字中间。"""
    flat = re.sub(r"(?<=[\u4e00-\u9fff，、])\s*\n\s*(?=[\u4e00-\u9fff])", "", text)
    flat = re.sub(r"\s*\n\s*", " ", flat)
    out = []
    for s in re.split(r"(?<=[。；！？])|(?<=[.;!?])\s+", flat):
        s = (s or "").strip()
        while len(s) > QUOTE_MAX:
            cut = s.rfind(" ", QUOTE_MAX // 2, QUOTE_MAX)
            cut = cut if cut > 0 else QUOTE_MAX
            out.append(s[:cut].strip())
            s = s[cut:].strip()
        if s:
            out.append(s)
    return out


@dataclass(frozen=True)
class Item:
    """要读的一份。`key`：文档编号，或年报章节 `annual:<章节>`。
    `inside`：全文已包含在这一份里的章节 (key, 全文)，不重复读，挑出的句子落在哪一节就归哪一节。"""

    key: str
    title: str
    text: str
    limit: int
    reader: str
    inside: tuple[tuple[str, str], ...] = ()

    @property
    def fits(self) -> bool:
        return not self.inside and len(self.text) <= self.limit


def _stamp(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass
class Read:
    notes: list[str]
    halted: BaseException | None = None


# ══ 读什么 ══

def _doc_items(corpus) -> list[Item]:
    """资料库里进提示词时会被切短的那些；同一编号只读一次。"""
    out, seen = [], set()
    for d in (corpus.docs if corpus is not None else ()):
        if d.prompt_limit is None or len(d.text) <= d.prompt_limit or d.doc_id in seen:
            continue
        seen.add(d.doc_id)
        web, channel = bool(d.module or d.slot), getattr(d, "channel", "")
        out.append(Item(d.doc_id, f"{d.publisher}《{d.title}》（{d.published}）", d.text, WEB if web else _LIMIT.get(channel, d.prompt_limit),
                        TALK if web or channel in ("transcript", "peer_filing") else FILED))
    return out


def _section_items(secs) -> list[Item]:
    """本公司年报：「管理层讨论与分析」整章，和不在这一章里的各节。

    整章必读：四份真实 A 股年报里，认出的几节合计只有几千到两万字，经营情况、产销量、成本构成都在各节之外。"""
    if secs is None:
        return []
    from ir_agent.sources.annual_sections import MDA_LABEL

    whole = norm(secs.mda or "")
    out, inside = [], []
    for k, s in secs.sections.items():
        if len(full := secs.full.get(k, "")) <= len(s.text):
            continue
        if len(secs.mda or "") > MDA and norm(full) in whole:
            inside.append((f"annual:{k}", full))
        else:
            out.append(Item(f"annual:{k}", f"公司年报「{s.label}」", full, SECTION, ANNUAL))
    if secs.mda and not any(whole in norm(t) for t in secs.full.values()):
        out.append(Item("annual:mda", f"公司年报「{MDA_LABEL}」", secs.mda, MDA + SECTION * len(inside), ANNUAL, tuple(inside)))
    return out


# ══ 一个 agent 读一批 ══

def _share(sizes: list[int]) -> list[int]:
    """合计不超过 `BATCH`：短的读全，长的平分剩下的。"""
    left, room, out = sorted(range(len(sizes)), key=lambda i: sizes[i]), BATCH, [0] * len(sizes)
    while left:
        i = left.pop(0)
        out[i] = min(sizes[i], room // (len(left) + 1))
        room -= out[i]
    return out


def parse(raw: str) -> dict[int, list[int]] | None:
    """{资料序号: [句子编号]}，按回答的先后。读不懂时为 None。"""
    lo, hi = raw.find("{"), raw.rfind("}")
    try:
        got = json.loads(raw[lo:hi + 1]) if lo >= 0 else None
        if not isinstance(got, dict):
            return None
        out: dict[int, list[int]] = {}
        for k, xs in got.items():
            row = out.setdefault(int(k), [])
            for x in xs if isinstance(xs, list) else [xs]:
                m = re.fullmatch(r"\s*\[?(\d+)\]?\s*(?:[-–—~至到]\s*\[?(\d+)\]?)?\s*", str(x))
                if m is None:
                    row.append(-1)                               # 读不懂的一条，算作没有这句
                    continue
                a, b = int(m[1]), int(m[2] or m[1])
                row += range(a, b + 1) if a <= b < a + 500 else [-1]
        return out
    except (ValueError, TypeError):
        return None


def pick(units: list[str], order: list[int], limit: int) -> list[str]:
    """按重要程度装到 `limit` 字为止，再按原文先后排好。`order`：在 `units` 里的位置。"""
    kept, seen, size = set(), set(), 0
    for i in order:
        u, n = units[i], norm(units[i])
        if i in kept or n in seen or len(u) < QUOTE_MIN or size + len(u) > limit:
            continue
        kept.add(i)
        seen.add(n)
        size += len(u)
    return [units[i] for i in sorted(kept)]


def _keep(item: Item, units: list[str], order: list[int]) -> dict[str, dict]:
    """这一份选中的句子。落在 `inside` 某一节里的归那一节，不在两处重复。"""
    out, rest = {}, list(order)
    for key, text in item.inside:
        whole = norm(text)
        mine = [i for i in rest if norm(units[i]) in whole]
        rest = [i for i in rest if i not in set(mine)]
        out[key] = {"stamp": _stamp(text), "quotes": pick(units, mine, SECTION)}
    out[item.key] = {"stamp": _stamp(item.text), "quotes": pick(units, rest, MDA if item.inside else item.limit)}
    return out


def _read(items: list[Item], client, subject: str) -> dict:
    """返回 {"docs": {编号: {stamp, quotes}}, "read": 读了几份, "cut": 没读到底的, "empty": 没挑出句子的, "bad": 几个对不上的编号}。"""
    docs = {x.key: {"stamp": _stamp(x.text), "quotes": [x.text]} for x in items if x.fits}
    ask = [x for x in items if not x.fits]
    out = {"docs": docs, "read": len(ask), "cut": [], "empty": [], "bad": 0}
    if not ask:
        return out
    units = [split(x.text) for x in ask]
    shares, blocks, spans, n = _share([sum(tokens(u) + 4 for u in us) for us in units]), [], [], 0      # 4：编号占的
    for k, (x, us, room) in enumerate(zip(ask, units, shares), 1):
        first, rows = n + 1, []
        for u in us:
            room -= tokens(u) + 4
            if room < 0:
                break
            n += 1
            rows.append(f"[{n}] {u}")
        spans.append((first, n))
        if len(rows) < len(us):
            out["cut"].append(f"{x.title}（读了前 {round(100 * sum(map(len, us[:len(rows)])) / sum(map(len, us)))}%）")
        blocks.append(f"## 资料 {k}：{x.title}（最多选 {x.limit} 字）\n" + "\n".join(rows))
    p = _PROMPT.format(n=len(ask), subject=subject, docs="\n\n".join(blocks))
    got, raw = None, ""
    for i in range(ATTEMPTS):
        raw = client(p + ("\n上一次的回答读不出 JSON，请只输出 JSON。\n" if i else ""))
        if (got := parse(raw)) is not None:
            break
    if got is None:
        raise AnalystRefused("读不出 JSON", raw=raw)
    for k, (x, us, (lo, hi)) in enumerate(zip(ask, units, spans), 1):
        chosen = got.get(k, [])
        good = [i - lo for i in chosen if lo <= i <= hi]
        out["bad"] += len(chosen) - len(good)
        kept = _keep(x, us, good)
        docs.update(kept)
        if not any(v["quotes"] for v in kept.values()):
            out["empty"].append(x.title)
    return out


# ══ 全部 ══

def run(client, *, corpus, sections, subject: str, out: Path, model: str = "") -> Read:
    """读完全部长资料并存下。用的时候调 `apply` 和 `with_sections`。"""
    items = _section_items(sections) + _doc_items(corpus)
    groups = {g: xs for g in READERS if (xs := [x for x in items if x.reader == g])}
    jobs = [parallel.Job(g, fingerprint(model, _PROMPT, subject, str(BATCH), *(f"{x.key}|{x.title}|{x.limit}|{x.text}" for x in xs)),
                         lambda xs=xs: _read(xs, client, subject)) for g, xs in groups.items()]
    done = parallel.run(jobs, store=parallel.Store(Path(out) / STORE), label="阅读·")
    if done.halted is not None:
        return Read([f"读长资料：{done.note()}"], done.halted)
    rows = [x for x in done.results.values() if x["read"]]
    notes = []
    if rows:
        fits = {x.key for x in items if x.fits}
        kept = sum(len(v["quotes"]) for x in rows for k, v in x["docs"].items() if k not in fits)
        notes.append(f"读长资料：{len(rows)} 个 agent 读了 {sum(x['read'] for x in rows)} 份，留下 {kept} 句"
                     + (f"，{n} 个编号对不上，没有采用" if (n := sum(x["bad"] for x in rows)) else ""))
    if cut := [t for x in rows for t in x["cut"]]:
        notes.append("读长资料：这几份太长，没有读到底：" + "、".join(cut))
    if done.failed:
        notes.append("读长资料：这几份没读成，仍只看开头一段：" + "、".join(x.title for g in done.failed for x in groups[g] if not x.fits))
    if empty := [t for x in rows for t in x["empty"]]:
        notes.append("读长资料：这几份没有挑出可用的句子，仍只看开头一段：" + "、".join(empty))
    return Read(notes)


def _saved(out: Path | None) -> dict[str, dict]:
    if out is None or not (Path(out) / STORE).exists():
        return {}
    return {k: v for row in parallel.Store(Path(out) / STORE).rows.values() if isinstance(row["result"], dict)
            for k, v in (row["result"].get("docs") or {}).items() if isinstance(v, dict) and isinstance(v.get("quotes"), list)}


def _digest(saved: dict[str, dict], key: str, text: str) -> str:
    """这一份存下的原句；没读过、原文变了、或没有原句时为空串。"""
    got = saved.get(key)
    if not got or got.get("stamp") != _stamp(text):
        return ""
    return "\n".join(q for q in got["quotes"] if isinstance(q, str))


def apply(corpus, out: Path | None) -> None:
    """把存下的原句放到资料库对应的文档上（每个阶段读回资料后调一次）。没有存过就什么都不变。"""
    if corpus is None or not (saved := _saved(out)):
        return
    corpus.docs[:] = [replace(d, digest=x) if not d.digest and (x := _digest(saved, d.doc_id, d.text)) else d for d in corpus.docs]


def annual_used(secs, out: Path | None) -> dict[str, dict[str, str]]:
    """本公司年报里，哪几节现在用的是读出来的原句（逐节核对过原文没变）。存进 `state.json`，后面不重读年报的阶段据此取用。"""
    if secs is None or not (saved := _saved(out)):
        return {}
    from ir_agent.sources.annual_sections import MDA_LABEL

    texts = {k: (secs.sections[k].label, secs.full.get(k, "")) for k in secs.sections if k != "mda"} | {"mda": (MDA_LABEL, secs.mda)}
    return {k: {"label": label, "stamp": saved[f"annual:{k}"]["stamp"]} for k, (label, text) in texts.items()
            if text and _digest(saved, f"annual:{k}", text)}


def annual(out: Path | None) -> list[tuple[str, str, list[str]]]:
    """写研报时用：[(章节, 名称, 原句)]。只取 `annual_used` 记下的、存着的原句还是那一份的几节；没有就是空的。"""
    if not (saved := _saved(out)):
        return []
    try:
        used = json.loads((Path(out) / "state.json").read_text(encoding="utf-8")).get(USED)
    except (OSError, ValueError, AttributeError):
        return []
    rows = ((k, v, saved.get(f"annual:{k}")) for k, v in used.items() if isinstance(v, dict)) if isinstance(used, dict) else ()
    return [(k, v.get("label") or k, qs) for k, v, got in rows
            if got and got.get("stamp") == v.get("stamp") and (qs := [q for q in got["quotes"] if isinstance(q, str)])]


def with_sections(secs, out: Path | None):
    """年报各节的摘录换成读完全文后挑出的原句。原来的整节正文（`full`、`mda`）不动，核对依据仍看全文。"""
    if secs is None or not (saved := _saved(out)):
        return secs
    from ir_agent.sources.annual_sections import MDA_LABEL, Section

    new = dict(secs.sections)
    for k, s in secs.sections.items():
        if x := _digest(saved, f"annual:{k}", secs.full.get(k, "")):
            new[k] = replace(s, text=x, truncated=False)
    if secs.mda and (x := _digest(saved, "annual:mda", secs.mda)):
        new["mda"] = Section(key="mda", label=MDA_LABEL, heading=MDA_LABEL, page=0, text=x)
    return replace(secs, sections=new)


