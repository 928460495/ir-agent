"""逐份阅读（2026-12-28）：每份长资料由一个 agent 读全文，挑出原句，代码核对后交给后面各步。

以前资料进提示词前先被切短：网页只给前 2,000 字，电话会议前 8,000 字，年报每节 3,000 到 6,000 字，后面的内容
没有一个模型看过。现在每份一个 agent 读完全文，交回对研究有用的原句：

- **只交原句，不交转述**。代码逐句到原文里找，找不到的直接删掉；留下的按原文先后排好；
- 后面各步看到的就是这些原句，照样能逐字引用、逐字核对，资料编号不变；
- 本来就不超过长度限制的不读，照旧整篇给；只超出一点、放宽后放得下的，也直接整篇给，不必问模型；读不成的沿用原来的前若干字，并记下来；
- 每份读完就存（`reading.json`），额度中断后重跑只补没读的；以后各阶段读回同一份，不再调模型。原文变了就不用旧的摘录。

和分主题收集同一个开关（`topics.flow`）。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from pathlib import Path

from ir_agent import parallel
from ir_agent.analyst import AnalystRefused
from ir_agent.sources.external import norm
from ir_agent.stage4_ckpt import fingerprint

STORE = "reading.json"
USED = "annual_read"                         # `state.json` 里的键
PART = 100_000                              # 一次最多读多少字；更长的分段，每段一次，读完合在一起
QUOTE_MIN, QUOTE_MAX = 8, 600
ATTEMPTS = 2
WEB, CALL, SECTION, MDA = 3_000, 10_000, 8_000, 12_000    # 每份最多留多少字：网页；电话会议、同行年报；本公司年报每节；管理层讨论整章
_LIMIT = {"transcript": CALL, "peer_filing": CALL}

_PROMPT = """你在为一份公司研究报告读资料。下面是一份资料{part}的全文，请从头读到尾，挑出对研究这家公司有用的原句。

**研究对象**：{subject}
**这份资料**：{title}

**挑什么**
- 需求、价格、产能、成本、份额、客户、竞争对手、政策与监管的事实，优先挑带数字的；
- 一次给出多年数字的句子或表格行，几年都要留；
- 公司自己公布的经营数据、业绩指引和它的前提；管理层回答提问时说出的具体情况；
- 风险、一次性因素、口径或会计处理的变化；和常见看法相反的事实也要挑。
**不挑什么**：套话、口号、法律声明、目录、与这家公司和它所在行业无关的内容。

**怎么写**
- quote：逐字照抄原文的一句或相邻的几句，不翻译、不改字、不省略、不把两处拼在一起，每条不超过 {quote_max} 字。
  表格行要连同能看懂它的表头一起抄；抄不全就不要。
- 按重要程度从高到低排，合计不超过 {limit} 字。没有有用的内容就交空的。

只输出一个 JSON：{{"quotes": ["…", "…"]}}

**全文**
{text}
"""


@dataclass(frozen=True)
class Item:
    """要读的一份。`key`：文档编号，或年报章节 `annual:<章节>`。"""

    key: str
    title: str
    text: str
    limit: int

    @property
    def stamp(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()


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
        limit = WEB if d.module or d.slot else _LIMIT.get(d.channel, d.prompt_limit)
        out.append(Item(d.doc_id, f"{d.publisher}《{d.title}》（{d.published}）", d.text, limit))
    return out


def _section_items(secs) -> list[Item]:
    """本公司年报：认出的每一节读全文，再读「管理层讨论与分析」整章。

    整章必读：四份真实 A 股年报里，认出的几节合计只有几千到两万字，经营情况、产销量、成本构成都在各节之外。"""
    if secs is None:
        return []
    from ir_agent.sources.annual_sections import MDA_LABEL

    out = [Item(f"annual:{k}", f"公司年报「{s.label}」", secs.full[k], SECTION)
           for k, s in secs.sections.items() if len(secs.full.get(k, "")) > len(s.text)]
    if secs.mda and not any(norm(secs.mda) in norm(t) for t in secs.full.values()):
        out.append(Item("annual:mda", f"公司年报「{MDA_LABEL}」", secs.mda, MDA))
    return out


# ══ 读一份 ══

def _parts(text: str) -> list[str]:
    """太长的按段落切开，不在一句中间断。"""
    out = []
    while len(text) > PART:
        cut = max(text.rfind("\n", PART // 2, PART), text.rfind("。", PART // 2, PART) + 1)
        cut = cut if cut > PART // 2 else PART
        out.append(text[:cut])
        text = text[cut:]
    return [*out, text]


def parse(raw: str) -> list[str] | None:
    lo, hi = raw.find("{"), raw.rfind("}")
    try:
        got = json.loads(raw[lo:hi + 1])["quotes"] if lo >= 0 else None
    except (ValueError, KeyError, TypeError):
        return None
    return [x for x in got if isinstance(x, str)] if isinstance(got, list) else None


def check(quotes: list[str], text: str, limit: int) -> tuple[list[str], int]:
    """（留下的原句，按原文先后；删掉的条数）。逐句核对，重复的、包在别句里的只留一次，按重要程度装到 `limit` 字为止。"""
    whole = norm(text)
    kept: list[tuple[int, str, str]] = []
    bad = size = 0
    for q in quotes:
        q = " ".join(q.split())
        n = norm(q)
        at = whole.find(n) if n else -1
        if at < 0 or not QUOTE_MIN <= len(q) <= QUOTE_MAX:
            bad += 1
            continue
        if any(n in old for _, old, _ in kept) or size + len(q) > limit:
            continue
        kept.append((at, n, q))
        size += len(q)
    return [q for _, _, q in sorted(kept)], bad


def _read(item: Item, client, subject: str) -> dict:
    if len(item.text) <= item.limit:
        return {"stamp": item.stamp, "quotes": [item.text], "dropped": 0, "whole": True}
    parts, quotes, bad = _parts(item.text), [], 0
    share = item.limit // len(parts)
    for i, text in enumerate(parts, 1):
        p = _PROMPT.format(part=f"（共 {len(parts)} 段，这是第 {i} 段）" if len(parts) > 1 else "", subject=subject, title=item.title,
                           quote_max=QUOTE_MAX, limit=share, text=text)
        got, raw = None, ""
        for n in range(ATTEMPTS):
            raw = client(p + ("\n上一次的回答读不出 JSON，请只输出 JSON。\n" if n else ""))
            if (got := parse(raw)) is not None:
                break
        if got is None:
            raise AnalystRefused(f"{item.title}：读不出 JSON", raw=raw)
        ok, n_bad = check(got, text, share)
        quotes, bad = quotes + ok, bad + n_bad
    return {"stamp": item.stamp, "quotes": quotes, "dropped": bad}


# ══ 全部 ══

def run(client, *, corpus, sections, subject: str, out: Path, model: str = "") -> Read:
    """读完全部长资料并存下。用的时候调 `apply` 和 `with_sections`。"""
    items = _section_items(sections) + _doc_items(corpus)
    jobs = [parallel.Job(x.key, fingerprint(model, subject, x.title, str(x.limit), x.text), lambda x=x: _read(x, client, subject)) for x in items]
    done = parallel.run(jobs, store=parallel.Store(Path(out) / STORE), label="阅读·")
    if done.halted is not None:
        return Read([f"逐份阅读：{done.note()}"], done.halted)
    if not items:
        return Read([])
    rows = [x for x in done.results.values() if not x.get("whole")]
    title = {x.key: x.title for x in items}
    notes = [f"逐份阅读：读了 {len(rows)} 份全文，留下 {sum(len(x['quotes']) for x in rows)} 条原句"
             + (f"，删掉 {n} 条在原文里找不到的" if (n := sum(x["dropped"] for x in rows)) else "")]
    if done.failed:
        notes.append("逐份阅读：这几份没读成，仍只看开头一段：" + "、".join(title[k] for k in done.failed))
    if empty := [title[k] for k, v in done.results.items() if not v["quotes"]]:
        notes.append("逐份阅读：这几份没有挑出可用的原句，仍只看开头一段：" + "、".join(empty))
    return Read(notes if rows or done.failed else [])


def _saved(out: Path | None) -> dict[str, dict]:
    if out is None or not (Path(out) / STORE).exists():
        return {}
    return {k: v["result"] for k, v in parallel.Store(Path(out) / STORE).rows.items()
            if isinstance(v["result"], dict) and isinstance(v["result"].get("quotes"), list)}


def _digest(saved: dict[str, dict], key: str, text: str) -> str:
    """这一份存下的原句；没读过、原文变了、或没有原句时为空串。"""
    got = saved.get(key)
    if not got or got.get("stamp") != hashlib.sha256(text.encode("utf-8")).hexdigest():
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


