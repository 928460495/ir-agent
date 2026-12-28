"""多个 agent 同时做一组互不依赖的活（2026-12-28）：分章撰写、分主题收集、逐份阅读都用这一份。

调用方给一组 `Job`（名字、指纹、要做的事），拿回一份按给入顺序排好的结果：

    done = parallel.run([Job("公司", fp, lambda: write(...)), ...], store=parallel.Store(out / "chapters.json"))
    done.raise_first()             # 有没做成的就把第一个原因抛出来；做成的已经存好
    text = done.results["公司"]

- **最多同时 `LIMIT` 个**，全流程共用这一个上限；
- **做成一个存一个**：额度用完或中途退出，原命令再跑一次只补没做完的。指纹变了的重做，不拿旧结果顶替；
- **一个出错不连累别的**。登录过期、额度用尽这类再试也没用的错误出现后，不再开始新的，已经在跑的等它跑完存下；
- 结果必须能写成 JSON。每个 `Job` 只读共用的材料，不改共用的对象；要写进账本或资料库的，等 `run` 返回后由
  调用方按顺序一次写入，这样编号不会随完成的先后变化。
"""
from __future__ import annotations

import json
import os
import sys
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ir_agent.clients.claude_cli import ClaudeCliError, ClaudeCliTimeout, ClaudeCliTransient, NoAnswer, SessionGone

LIMIT = 3              # 用户 2026-12-28 决定
_ONE_OFF = (ClaudeCliTimeout, ClaudeCliTransient, NoAnswer, SessionGone)      # 只怪这一次调用，别的照常开始


@dataclass(frozen=True)
class Job:
    name: str
    fingerprint: str            # `stage4_ckpt.fingerprint(...)`：盖住这件活的全部输入与模型名
    work: Callable[[], Any]


@dataclass
class Outcome:
    results: dict[str, Any] = field(default_factory=dict)          # 按给入的顺序
    failed: dict[str, BaseException] = field(default_factory=dict)
    not_started: list[str] = field(default_factory=list)
    reused: list[str] = field(default_factory=list)                # 上次已做完、这次直接用的
    halted: BaseException | None = None                            # 让后面的都没再开始的那个错误（额度、登录）

    @property
    def complete(self) -> bool:
        return not self.failed and not self.not_started

    def raise_first(self) -> None:
        for e in self.failed.values():
            raise e

    def note(self) -> str:
        """没做完时给人看的一句；都做完了为空串。"""
        if self.complete:
            return ""
        bad = [f"{n}（{e.__class__.__name__}: {str(e)[:80]}）" for n, e in self.failed.items()]
        return (f"{len(self.results)} 项已做完并存下；没做成：{'、'.join(bad + self.not_started)}。"
                "原命令再跑一次只补这几项")


class Store:
    """已做完的结果，一组活一个文件。只由 `run` 的主线程写。"""

    def __init__(self, path: Path):
        self.path = Path(path)
        try:
            got = json.loads(self.path.read_text(encoding="utf-8"))
            self.rows = {k: v for k, v in got.items() if isinstance(v, dict) and {"fingerprint", "result"} <= v.keys()}
        except (OSError, ValueError, AttributeError):
            self.rows = {}

    def get(self, job: Job) -> tuple[bool, Any]:
        row = self.rows.get(job.name)
        return (True, row["result"]) if row and row["fingerprint"] == job.fingerprint else (False, None)

    def put(self, job: Job, result: Any) -> None:
        rows = {**self.rows, job.name: {"fingerprint": job.fingerprint, "result": result}}
        text = json.dumps(rows, ensure_ascii=False, indent=1)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, self.path)
        self.rows = rows


def hopeless(e: BaseException) -> bool:
    """再试也没用的错误：额度用尽、登录过期、没装命令行。"""
    return isinstance(e, ClaudeCliError) and not isinstance(e, _ONE_OFF)


def run(jobs: list[Job], *, store: Store | None = None, limit: int = LIMIT, label: str = "") -> Outcome:
    names = [j.name for j in jobs]
    if len(set(names)) != len(names):
        raise ValueError(f"同一组里有重名：{names}")
    out, got, todo = Outcome(), {}, []
    for j in jobs:
        hit, value = store.get(j) if store else (False, None)
        if hit:
            got[j.name] = value
            out.reused.append(j.name)
        else:
            todo.append(j)
    stop = False
    with ThreadPoolExecutor(max_workers=max(1, min(limit, LIMIT))) as pool:
        running: dict = {}
        while todo or running:
            while todo and not stop and len(running) < max(1, min(limit, LIMIT)):
                j = todo.pop(0)
                running[pool.submit(j.work)] = j
            if not running:
                break
            finished, _ = wait(running, return_when=FIRST_COMPLETED)
            for f in finished:
                j = running.pop(f)
                if (e := f.exception()) is not None:
                    out.failed[j.name] = e
                    if hopeless(e):
                        stop, out.halted = True, out.halted or e
                    print(f"{label}{j.name}：没做成（{e.__class__.__name__}: {str(e)[:120]}）", file=sys.stderr)
                    continue
                got[j.name] = f.result()
                if store:
                    store.put(j, got[j.name])
    out.results = {n: got[n] for n in names if n in got}
    out.failed = {n: out.failed[n] for n in names if n in out.failed}
    out.not_started = [j.name for j in todo]
    return out
