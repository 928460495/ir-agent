"""写研报这一步的全部输入，存成一个文件（`writing_inputs.json.gz`）。

为什么要存：估值阶段每次都重新联网取数，同一家公司隔天再跑，数字就变了。要比较新旧两种写法，
两边必须拿同一份财务数据和同一段估值文字；也不该为了改写法把建模、相对估值再跑一遍。

存的是**原料**（整本账本、资料库、估值文字），不是拼好的提示词：可引用清单、材料包的规则改了以后，
同一个文件仍然能用来试新规则。材料包读的是产物目录里的文件，这里只记它们的摘要，读回时逐个核对，
变了就说出来（`changed_files`）。

模型名、提示词、代码版本都不存：那正是试验要改的东西。
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
from dataclasses import asdict, dataclass, fields
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from ir_agent import citable
from ir_agent.attribution import Evidence
from ir_agent.ledger import Fact, FactLedger, Method
from ir_agent.sources.external import Corpus, Document, Tier

FILE = "writing_inputs.json.gz"
VERSION = 1

# 写研报这一步自己的产物，以及之后才生成的文件：不算输入
OUTPUTS = {"report.md", "debate_report.md", "report_failed_raw.md", "report_loop.json",
           "report_final_loop.json", "stage4_checkpoint.json", "chapters.json", "charts.json", "写作记录.md",
            "争议记录_研报正文.md", "争议记录_研报终审.md", "终审记录_研报正文.md", "dashboard.html",
            "cost_log.jsonl", FILE}
_LOGS = {"run_inputs.json", citable.CITES_JSON}      # 每一步都会改写的运行记录；引用区已逐条存在写作输入里


class InputsError(Exception):
    """文件读不了、版本不对，或存下来的内容与原来的不一致。"""


@dataclass(frozen=True)
class Texts:
    """估值算完后交给写作的几段文字，和研报首尾由代码写的部分。"""

    brief: str
    valuation: str            # dcf_res.summary()
    relval: str = ""          # 相对估值与自身历史估值
    caveat: str = ""          # 判断项的软处，进提示词
    head: str = ""            # 研报开头的利率提示
    appendix: str = ""        # 研报末尾的判断项说明


class _FrozenStore:
    """只回答「这条快照当时在不在」。原始快照留在原来的目录，换一台电脑也能重放。"""

    def __init__(self, ids) -> None:
        self.ids = frozenset(ids)

    def save(self, source: str, payload, url: str, fetched_at, params=None) -> str:
        """写作时才存的快照（外部数字的出处）：全文已在写作输入里，只登记编号。"""
        body = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
        sid = f"{source}_{fetched_at:%Y%m%d%H%M%S}_" + hashlib.sha256(
            f"{url}|{fetched_at.isoformat()}|{body}".encode("utf-8")).hexdigest()[:12]
        self.ids |= {sid}
        return sid

    def load(self, source_id: str) -> None:
        if source_id not in self.ids:
            raise KeyError(f"没有快照 {source_id}")


# ── 事实与文档 ──
def _fact_out(f: Fact) -> dict:
    return {"key": f.key, "value": str(f.value), "unit": f.unit, "period": f.period, "as_of": f.as_of.isoformat(),
            "source_id": f.source_id, "method": f.method.value, "currency": f.currency, "confidence": f.confidence,
            "derived_from": list(f.derived_from), "basis": f.basis}


def _fact_in(d: dict) -> Fact:
    return Fact(**{**d, "value": Decimal(d["value"]), "as_of": date.fromisoformat(d["as_of"]),
                   "method": Method(d["method"]), "derived_from": tuple(d["derived_from"])})


def _doc_out(x: Document) -> dict:
    return {**asdict(x), "tier": x.tier.value, "published": x.published.isoformat(),
            "retrieved": x.retrieved.isoformat()}


def _doc_in(d: dict) -> Document:
    known = {f.name for f in fields(Document)}
    return Document(**{**{k: v for k, v in d.items() if k in known}, "tier": Tier(d["tier"]),
                       "published": date.fromisoformat(d["published"]), "retrieved": date.fromisoformat(d["retrieved"])})


def _all_facts(ledger: FactLedger) -> list[Fact]:
    # 同一个 (key, period) 的多个版本按原顺序存：时点相同时后放的优先，顺序不能乱
    return [f for bucket in ledger._facts.values() for f in bucket]        # noqa: SLF001


def _digests(out: Path) -> dict[str, str]:
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(Path(out).iterdir())
            if p.is_file() and p.suffix in (".md", ".json") and p.name not in OUTPUTS | _LOGS
            and not p.name.endswith("_阅读版.md")}


# ── 存 ──
def save(out: Path | str, r, texts: Texts, evidence: Evidence, section_pages: dict | None) -> Path:
    """存下写作输入，再读回来核对一遍账本与资料库；对不上就删掉文件并抛 `InputsError`。"""
    out = Path(out)
    facts = _all_facts(r.ledger)
    corpus, cites = evidence.corpus, list(citable.cites(r.ledger))
    data = {
        "version": VERSION, "code": getattr(r, "code", ""), "period": r.period, "as_of": r.as_of.isoformat(),
        "texts": asdict(texts), "facts": [_fact_out(f) for f in facts],
        "cites": [c.to_json() for c in cites],
        "quotes": [_fact_out(f) for f in (r.quotes.facts if getattr(r, "quotes", None) else [])],
        "corpus": None if corpus is None else {"as_of": corpus.as_of.isoformat(),
                                               "docs": [_doc_out(x) for x in corpus.docs]},
        # 逐字段存：`Evidence` 以后加了字段，这里自动跟上
        "evidence": {f.name: getattr(evidence, f.name) for f in fields(Evidence) if f.name != "corpus"},
        "section_pages": section_pages,
        "anchor_y1": [str(x) for x in anchor] if (anchor := getattr(r, "anchor_y1", None)) else None,      # 首年锚定值
        "snapshots": sorted(_present(getattr(r, "store", None), [*facts, *cites])), "files": _digests(out),
    }
    p = out / FILE
    tmp = out / (FILE + ".tmp")
    tmp.write_bytes(gzip.compress(json.dumps(data, ensure_ascii=False).encode("utf-8"), mtime=0))
    try:
        back = _read(tmp)
        if _all_facts(back.ledger) != facts:
            raise InputsError("存下来的账本与原来的不一致")
        if list(citable.cites(back.ledger)) != cites:
            raise InputsError("存下来的引用区与原来的不一致")
        if (back.corpus.docs if back.corpus else None) != (corpus.docs if corpus is not None else None):
            raise InputsError("存下来的资料库与原来的不一致")
        if any(getattr(back.frozen_evidence, k) != getattr(evidence, k) for k in data["evidence"]):
            raise InputsError("存下来的年报原文或同业名单与原来的不一致")
        os.replace(tmp, p)
    finally:
        tmp.unlink(missing_ok=True)
    return p


def _present(store, facts) -> set[str]:
    path_for = getattr(store, "path_for", None)
    if path_for is None:
        return set()
    return {s for s in {f.source_id for f in facts} if path_for(s).exists()}


# ── 读 ──
def load(out: Path | str) -> SimpleNamespace:
    """读回，形状与流水线里的 `r` 相同（写作这一步用到的字段），另带 `texts` 与 `files`。"""
    p = Path(out) / FILE
    if not p.exists():
        raise InputsError(f"没有 {p}")
    return _read(p)


def _read(p: Path) -> SimpleNamespace:
    try:
        d = json.loads(gzip.decompress(p.read_bytes()).decode("utf-8"))
        if d.get("version") != VERSION:
            raise InputsError(f"{p} 的版本是 {d.get('version')}，这份代码只认 {VERSION}")
        ledger = FactLedger()
        for f in d["facts"]:
            ledger.put(_fact_in(f))
        for c in d.get("cites") or []:              # 引用区加入之前存的文件没有这一项
            citable.cites(ledger).add(citable.Cite.from_json(c))
        c = d["corpus"]
        corpus = None if c is None else Corpus(as_of=date.fromisoformat(c["as_of"]), docs=[_doc_in(x) for x in c["docs"]])
        pages = d["section_pages"]
        return SimpleNamespace(
            code=d["code"], period=d["period"], as_of=date.fromisoformat(d["as_of"]), ledger=ledger, corpus=corpus,
            quotes=SimpleNamespace(facts=[_fact_in(f) for f in d["quotes"]]), sections=None, section_pages=pages,
            anchor_y1=tuple(Decimal(x) for x in d["anchor_y1"]) if d.get("anchor_y1") else None,      # 早先存的没有这一项
            store=_FrozenStore(d["snapshots"]), texts=Texts(**d["texts"]), files=d["files"],
            frozen_evidence=Evidence(corpus=corpus, **{k: tuple(v) if isinstance(v, list) else v
                                                      for k, v in d["evidence"].items()}))
    except InputsError:
        raise
    except (OSError, EOFError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise InputsError(f"{p} 读不出（{e.__class__.__name__}: {str(e)[:120]}）") from e


def changed_files(out: Path | str, files: dict[str, str]) -> list[str]:
    """存下之后改过、删掉或新增的材料文件名。"""
    now = _digests(Path(out))
    return sorted(k for k in {*now, *files} if now.get(k) != files.get(k))
