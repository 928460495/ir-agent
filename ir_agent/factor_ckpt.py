"""因子联网检查点：`--brief` 重跑时，已经联网采过、输入没变的因子不再联网（2026-12-20 token 评估：
每次 --brief 都把全部因子重采一遍，NVDA 约 7 个因子 × 撰写 + 审核，重跑一次约 $2–3）。

**只缓存联网这一步。** 账本 / 年报 / 公告 / 研报这几级代码阶梯每次照常重算（不花钱，还能吃到新数据）；
走到联网那一步才查这里（`gaps.collect` 的 `web_cache`）。

**按因子指纹复用。** 指纹 = 因子的全部字段 + 这次联网的提示词全文 + 联网与审核相关源文件的哈希 +
`CKPT_VERSION` + 分析时点、基期末、行业、市场、模型名。哪个因子变了只重采哪个；改了提示词或审核代码
全部重采（「改 agent 不改单轮产物」）。「待采集」名单**不进指纹**：它只决定走不走联网这一步，不影响
联网结果（终审 I1：此前整份名单进了指纹，一个因子的状态变了全部重采）。只存正常跑完的联网结果（`FactorData.web_done`）；采集出错、不能联网、审核流程
中断的不存。带「待人工裁决」争议的照存 —— 复用后争议记录照常写出，门② 照样要人清零。

文件坏了全部重采、单条坏了只重采那一条，都写说明，不崩。
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
from datetime import date
from pathlib import Path

FILE = "factor_web_checkpoint.json"
_PREFIX = "因子联网 检查点："
# 联网审核的逻辑有改动、但下面三个文件都没动时（例如改了别处被它们调用的函数），手动加一
CKPT_VERSION = 1
# 联网撰写与审核的提示词所在：任何改动都让旧结果作废（注释改动也算 —— 宁可多花一次钱）
_SOURCES = ("sources/conclusions.py", "sources/conclusions_review.py", "review_prompts.py")


def _code_hash() -> str:
    root = Path(__file__).parent
    h = hashlib.sha256(str(CKPT_VERSION).encode())
    for rel in _SOURCES:
        try:
            h.update((root / rel).read_bytes())
        except OSError:
            h.update(b"missing:" + rel.encode())
    return h.hexdigest()


def _doc_json(d) -> dict:
    x = dataclasses.asdict(d)
    x["tier"] = d.tier.value
    x["published"], x["retrieved"] = d.published.isoformat(), d.retrieved.isoformat()
    return x


def _doc_from(x: dict):
    from ir_agent.sources.external import Document, Tier
    y = dict(x)
    y["tier"] = Tier(y["tier"])
    y["published"], y["retrieved"] = date.fromisoformat(y["published"]), date.fromisoformat(y["retrieved"])
    return Document(**y)


class WebCache:
    def __init__(self, out: Path, *, context: dict, refresh: bool = False):
        self.path = Path(out) / FILE
        self.ctx = {k: str(v) if v is not None else "" for k, v in context.items() if k != "pending"}
        self.code = _code_hash()
        self.refresh = refresh
        self.reused: list[str] = []
        self.changed: list[str] = []
        self.broken: list[str] = []
        self.warn: list[str] = []
        self.entries: dict = {}
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if not isinstance(raw.get("factors"), dict):
                    raise ValueError("factors 不是字典")
                self.entries = raw["factors"]
            except (OSError, ValueError, AttributeError):
                self.warn.append(f"{_PREFIX}文件读不出，已全部重新联网")

    def _fp(self, f, prompt: str) -> str:
        parts = {**self.ctx, "factor": repr(f), "prompt": prompt, "code": self.code}
        return hashlib.sha256(json.dumps(parts, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()

    def get(self, f, corpus, prompt: str = ""):
        """指纹相同就复用（文章按 doc_id 放回语料库、已有的不重复加）；否则 None。"""
        if self.refresh:
            return None
        e = self.entries.get(f.key)
        if e is None:
            return None
        if not isinstance(e, dict) or e.get("fp") != self._fp(f, prompt):
            self.changed.append(f.label)
            return None
        from ir_agent import gaps
        from ir_agent.escalation import Dispute
        try:
            fd = gaps.fd_from_json(f, e["fd"])
            docs = [_doc_from(x) for x in e["docs"]]
            if not isinstance(e["disputes"], list):
                raise TypeError("disputes 不是列表")
            fd.disputes = [Dispute(**{**d, "sentences": tuple(d.get("sentences") or ())})
                           for d in e["disputes"]]
            fd.escalation = dict(e.get("escalation") or {})
            fd.loop_dump = str(e.get("loop_dump") or "")
            if fd.loop_dump:
                json.loads(fd.loop_dump)
        except (KeyError, TypeError, ValueError, AttributeError):
            self.broken.append(f.label)
            return None
        fd.web_done = True
        if corpus is not None:
            have = {d.doc_id for d in corpus.docs}
            for d in docs:
                if d.doc_id not in have:
                    corpus.add_if_visible(d)
        self.reused.append(f.label)
        return fd

    def put(self, f, fd, docs, prompt: str = "") -> None:
        """只存跑完的联网结果；写盘失败只记说明（不能在付过费的调用之后崩）。"""
        if not getattr(fd, "web_done", False):
            return
        from ir_agent import gaps, review_loop
        loop = getattr(fd, "loop", None)
        self.entries[f.key] = {
            "fp": self._fp(f, prompt), "fd": gaps.fd_json(fd),
            "loop_dump": review_loop.dump(loop) if loop is not None else (fd.loop_dump or ""),
            "escalation": fd.escalation or {},
            "disputes": [dataclasses.asdict(d) for d in (fd.disputes or [])],
            "docs": [_doc_json(d) for d in docs]}
        tmp = self.path.with_suffix(".json.tmp")
        try:
            tmp.write_text(json.dumps({"factors": self.entries}, ensure_ascii=False, indent=1),
                           encoding="utf-8")
            os.replace(tmp, self.path)
        except (OSError, TypeError, ValueError) as e:
            msg = f"{_PREFIX}写盘失败（{e.__class__.__name__}），本次结果不受影响，下次无法复用"
            if msg not in self.warn:
                self.warn.append(msg)

    def notes(self) -> list[str]:
        out = list(self.warn)
        if self.reused:
            out.append(f"{_PREFIX}沿用 {len(self.reused)} 个因子的上次联网结果（不再联网）："
                       f"{'、'.join(self.reused)}；要重采加 --refresh-factors")
        if self.changed:
            out.append(f"{_PREFIX}{len(self.changed)} 个因子的输入变了（因子定义、分析时点、行业、模型，"
                       f"或联网与审核的提示词），已重采："
                       f"{'、'.join(self.changed)}")
        if self.broken:
            out.append(f"{_PREFIX}{len(self.broken)} 个因子的记录不完整，已重采：{'、'.join(self.broken)}")
        return out
