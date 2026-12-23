"""每一步用了什么输入（第二批第 6 项）：`run_inputs.json`，一步一条，重跑只换那一步。

用途只有一个：两版结论不同时，能说清输入有没有变（`compare`）。只记编号与哈希 —— 不存提示词原文、密钥、
签名人和本机路径。记录失败不拦流程。
"""
from __future__ import annotations

import functools
import hashlib
import inspect
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

FILE = "run_inputs.json"
ROOT = Path(__file__).resolve().parent.parent


def _sha(x) -> str:
    return hashlib.sha256(x if isinstance(x, bytes) else str(x).encode("utf-8")).hexdigest()[:16]


def _git(*args) -> str:
    try:
        p = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, timeout=10)
        return p.stdout.strip() if p.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


@functools.lru_cache(maxsize=1)
def code_version() -> dict:
    """提交号给人看；是否同一份代码看 `code_sha`（全部 .py 的内容，没提交的改动也算进去）。"""
    h = hashlib.sha256()
    for d in ("ir_agent", "us-dcf", "ashare-dcf"):
        for p in sorted((ROOT / d).rglob("*.py")):
            if "tests" not in p.parts:
                h.update(str(p.relative_to(ROOT)).encode() + b"\0" + p.read_bytes())
    return {"commit": _git("rev-parse", "HEAD"), "dirty": bool(_git("status", "--porcelain", "--untracked-files=no")),
            "code_sha": h.hexdigest()[:16]}


def facts_of(ledger) -> dict:
    """账本内容的哈希。不含来源编号：它带取数时间，同样的数重取一次也会变。"""
    rows = sorted(f"{f.key}|{f.period}|{f.value}|{f.unit}|{f.as_of}" for b in getattr(ledger, "_facts", {}).values() for f in b)
    return {"n": len(rows), "sha": _sha("\n".join(rows))}


def docs_of(out: Path) -> list[dict]:
    """已落盘的公告与联网文章：编号 + 正文哈希。"""
    got = {}
    for p in [out / "announce.json", *sorted(out.glob("openweb*.json"))]:
        try:
            docs = json.loads(p.read_text(encoding="utf-8")).get("docs") or []
        except (OSError, ValueError, AttributeError):
            continue
        for d in docs:
            got[str(d.get("doc_id") or d.get("url") or "")] = _sha(d.get("text") or "")
    return [{"id": k, "sha": got[k]} for k in sorted(got)]


def human_edits(out: Path) -> int:
    """判断项里人改过几格（与模型原值不同）。"""
    try:
        d = json.loads((out / "assumptions.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    n = 0
    for r in [*(d.get("rows") or []), *(d.get("opex_rows") or []), *(d.get("steady_rows") or [])]:
        n += sum(1 for k, v in (r.get("proposed") or {}).items() if v is not None and float(v) != float(r.get(k) or 0))
    return n + bool(d.get("days_adjust"))


def _prompts(out: Path, since: str) -> dict:
    """每个阶段名本次第一个提示词的哈希（后面的提示词带着模型前面写的话，本来就会不同）。"""
    from ir_agent import cost_log
    got: dict = {}
    for r in cost_log._rows(out / cost_log.FILE):
        if str(r.get("ts") or "") >= since and r.get("prompt_sha"):
            got.setdefault(str(r.get("stage") or ""), r["prompt_sha"])
    return got


def snapshot(r, as_of, model) -> dict:
    from ir_agent import models
    return {"ts": datetime.now().isoformat(timespec="seconds"), **code_version(), "as_of": str(as_of),
            "models": {k: models.resolve(model, k) for k in models.DEFAULTS}, "facts": facts_of(getattr(r, "ledger", None))}


def read(out) -> dict:
    """{步: 记录}；没有或读不了是空的。"""
    try:
        return dict(json.loads((Path(out) / FILE).read_text(encoding="utf-8")).get("steps") or {})
    except (OSError, ValueError, AttributeError):
        return {}


def _write(step: str, rec: dict, out: Path) -> None:
    rec = {**rec, "docs": docs_of(out), "prompts": _prompts(out, rec["ts"]),
           "human_edits": human_edits(out) if step == "value" else 0}
    out.mkdir(parents=True, exist_ok=True)
    (out / FILE).write_text(json.dumps({"schema": 1, "steps": {**read(out), step: rec}}, ensure_ascii=False, indent=1),
                            encoding="utf-8")


def recorded(step: str):
    """给 `full.run_*` 用：开跑时记一次（本步中途就要拿来比较），结束后补上本步取到的资料与提示词哈希。"""
    def wrap(fn):
        sig = inspect.signature(fn)

        @functools.wraps(fn)
        def go(*args, **kw):
            rec = out = None

            def save():
                try:
                    _write(step, rec, out)
                except Exception as e:                      # noqa: BLE001
                    print(f"输入记录没写成（{e.__class__.__name__}: {str(e)[:80]}）", file=sys.stderr)
            try:
                b = sig.bind(*args, **kw).arguments
                out, rec = Path(b["out_dir"]), snapshot(b["r"], b["as_of"], b.get("model"))
            except Exception as e:                          # noqa: BLE001
                print(f"输入记录没写成（{e.__class__.__name__}: {str(e)[:80]}）", file=sys.stderr)
            if rec and out.is_dir():
                save()
            try:
                return fn(*args, **kw)
            finally:
                if rec:
                    save()
        go.recorded_as = step
        return go
    return wrap
