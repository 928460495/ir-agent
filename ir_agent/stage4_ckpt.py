"""阶段④ 的检查点：研报初稿、成稿辩论、回写三步各存一份，原命令再跑一次就从第一个没完成的步骤接着跑。

NVDA-1216（2026-12-16）：回写撞 claude 5 小时额度，只能整个 --value 重跑，建模、撰写、辩论全部重做，
多花 $5.79。建模与相对估值是纯代码、照常每次重算；三个调用模型的步骤才值得存。

**只有指纹相同才复用。** 指纹覆盖撰写与辩论的全部输入（判断项、简报、估值摘要、材料包、模型名）——
改了任何一样就从头撰写，绝不拿旧研报冒充新判断项的结论。代码版本不进指纹：改了撰写相关的代码又想
重写，删掉检查点文件即可（产物清单的说明里写明）。
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

CKPT = "stage4_checkpoint.json"
_SEP = "\x1f"


def fingerprint(*parts: str) -> str:
    """各部分以不可见分隔符相连后取 sha256（「ab」+「c」与「a」+「bc」不同）。"""
    return hashlib.sha256(_SEP.join(p or "" for p in parts).encode("utf-8")).hexdigest()


def load(out: Path, fp: str) -> tuple[dict, str]:
    """返回 (已完成的步骤, 状态)。状态：none（没有文件）/ match / mismatch（输入变了）/ corrupt（读不出）。
    只有 match 时步骤非空。"""
    p = Path(out) / CKPT
    if not p.exists():
        return {}, "none"
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        steps = d["steps"]
        if not isinstance(steps, dict):
            raise ValueError("steps 不是字典")
    except (OSError, ValueError, KeyError, TypeError):
        return {}, "corrupt"
    return (steps, "match") if d.get("fingerprint") == fp else ({}, "mismatch")


def save(out: Path, fp: str, steps: dict) -> None:
    """整文件重写：先写临时文件再改名，写到一半中断也不会留下坏文件。"""
    p = Path(out) / CKPT
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"fingerprint": fp, "steps": steps}, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    os.replace(tmp, p)
