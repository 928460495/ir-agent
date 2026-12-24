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
    from ir_agent.disclosed import switch
    return n + bool(switch(d.get("days_adjust")))


# 每一步写出、人可以在两步之间改的文件 → 由哪一步写。改过的记哈希：两版改得不一样，就不能说输入相同
HAND = {"macro_view.md": "analyse", "strategy.md": "analyse", "value_chain.md": "analyse", "drivers.md": "brief", "factors.json": "brief",
        "stance_a.json": "brief", "stance_b.json": "brief", "brief.md": "brief", "assumptions.json": "assume"}


def _hand(out: Path) -> dict:
    got = {}
    for n in HAND:
        try:
            t = (out / n).read_text(encoding="utf-8")
            if n == "assumptions.json":                          # 只看内容；签名与排版不算改动
                d = json.loads(t)
                t = json.dumps({k: v for k, v in d.items() if k not in ("approved_by", "approved_at")}, sort_keys=True, ensure_ascii=False)
            got[n] = _sha(t)
        except (OSError, ValueError, AttributeError):
            continue
    return got


def _whole(out: Path) -> dict:
    try:
        d = json.loads((Path(out) / FILE).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _dict(x) -> dict:
    return x if isinstance(x, dict) else {}


def edited(out) -> dict:
    """{人改过的文件: 内容哈希}。"""
    return _dict(_whole(out).get("edited"))


def usable(rec) -> bool:
    """这一步的记录能不能拿来比：没跑完、或被改坏的，当作没有记录。"""
    return (isinstance(rec, dict) and rec.get("finished") is not False
            and all(isinstance(rec.get(k) or {}, dict) for k in ("models", "facts")) and isinstance(rec.get("prompts", {}), dict)
            and isinstance(rec.get("docs", []), list) and all(isinstance(d, dict) and "id" in d and "sha" in d for d in rec.get("docs", [])))


def _listing(out: Path) -> list:
    return sorted((p.name, p.stat().st_mtime_ns, p.stat().st_size) for p in out.iterdir() if p.name != FILE)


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
    return dict(_dict(_whole(out).get("steps")))


def _write(step: str, rec: dict, out: Path, was: dict | None = None) -> None:
    """`was`：开跑时那几个文件的哈希（只在结束时给）。"""
    rec = {**rec, "docs": docs_of(out), "prompts": _prompts(out, rec["ts"]),
           "human_edits": human_edits(out) if step == "value" else 0}
    out.mkdir(parents=True, exist_ok=True)
    old, now, hand = _whole(out), _hand(out), dict(edited(out))
    if was is None:                                              # 开跑：与上一步结束时不同的，是人改的
        if isinstance(old.get("files"), dict):
            hand.update({n: h for n, h in now.items() if old["files"].get(n) != h})
    else:
        for n, h in now.items():
            if n in hand and was.get(n) != h:                    # 本步动过：调过模型又归本步写的是重新生成，其余只是删标记
                if HAND[n] == step and rec["prompts"]:
                    del hand[n]
                else:
                    hand[n] = h
    (out / FILE).write_text(json.dumps({"schema": 1, "steps": {**read(out), step: rec}, "files": now, "edited": hand},
                                       ensure_ascii=False, indent=1), encoding="utf-8")


def recorded(step: str):
    """给 `full.run_*` 用：开跑时记一次（本步中途就要拿来比较），结束后补上本步取到的资料与提示词哈希。"""
    def wrap(fn):
        sig = inspect.signature(fn)

        @functools.wraps(fn)
        def go(*args, **kw):
            rec = out = was = before = None
            old = ""

            def save(**k):
                try:
                    _write(step, {**rec, **k}, out, was)
                except Exception as e:                      # noqa: BLE001
                    print(f"输入记录没写成（{e.__class__.__name__}: {str(e)[:80]}）", file=sys.stderr)
            try:
                b = sig.bind(*args, **kw).arguments
                out, rec = Path(b["out_dir"]), snapshot(b["r"], b["as_of"], b.get("model"))
            except Exception as e:                          # noqa: BLE001
                print(f"输入记录没写成（{e.__class__.__name__}: {str(e)[:80]}）", file=sys.stderr)
            if rec and out.is_dir():
                f = out / FILE
                old, before = f.read_text(encoding="utf-8") if f.exists() else "", _listing(out)
                save()
                was = _hand(out)
            was = was or {}
            try:
                got = fn(*args, **kw)
            except BaseException:
                if rec and before is not None and _listing(out) == before:       # 什么都没写就停了：结果还是上次的，记录也留上次的
                    (out / FILE).write_text(old, encoding="utf-8") if old else (out / FILE).unlink(missing_ok=True)
                elif rec:
                    save(finished=False)
                raise
            if rec:
                save()
            return got
        go.recorded_as = step
        return go
    return wrap
