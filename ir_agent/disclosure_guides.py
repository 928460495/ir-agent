"""交易所行业信息披露指引对照表（spec 2026-12-05 6.2）：按申万行业与上市交易所，给方法论预研一段
「本行业交易所要求披露的经营数据」。只是给模型的参考 —— 告诉它哪些指标公司依规必须披露、大概率采得到。

- 申万「一级-二级」优先、「一级」兜底（同 `rd_life`）。
- 6 开头（含科创板 688：实测没有科创板专用的行业披露规则）→ 上交所第 3 号附件；0 / 3 开头 → 深交所第 3 号
  （2025 年修订版同时适用主板与创业板）。本所没有该行业的，用另一所的并注明「参照××所指引」。
- 北交所（4 / 8 / 92 开头）、无映射 → 不出段。
"""
from __future__ import annotations

import functools
import json
from pathlib import Path

_FILE = Path(__file__).parent / "data" / "disclosure_guides.json"
_EX_CN = {"SSE": "上交所", "SZSE": "深交所"}
_TAIL = ("这些是公司依规必须披露的指标，选作因子时优先考虑 —— 它们大概率能在年报或经营数据公告里采到。\n"
         "不是必须全用；没有用的不必解释。")
# 参照另一所时公司并不受那份指引约束，不能说「依规必须披露」
_TAIL_REF = ("本所对这个行业没有专门指引，以上是另一交易所对同行业的要求，公司未必披露 —— 可作选因子的参考，"
             "选用前先确认能否采到。\n不是必须全用；没有用的不必解释。")


@functools.lru_cache(maxsize=1)
def load() -> dict:
    return json.loads(_FILE.read_text(encoding="utf-8"))


def _exchange(code: str) -> str | None:
    code = (code or "").strip()
    if code.startswith("6"):
        return "SSE"
    if code.startswith(("0", "3")):
        return "SZSE"
    return None


def guides_for(sw_path: str, code: str) -> tuple[list[dict], str]:
    """(选中的指引, 「参照××所指引」或空串)。无映射或北交所返回 ([], "")。"""
    ex = _exchange(code)
    parts = [p.strip() for p in (sw_path or "").split("-") if p.strip()]
    if ex is None or not parts:
        return [], ""
    d = load()
    refs = None
    if len(parts) >= 2:
        refs = d["sw_map"].get(f"{parts[0]}-{parts[1]}")
    if refs is None:
        refs = d["sw_map"].get(parts[0])
    if not refs:
        return [], ""
    by_id = {g["id"]: g for g in d["guides"]}
    picked = [by_id[i] for i in refs if by_id[i]["exchange"] == ex]
    if picked:
        return picked, ""
    other = [by_id[i] for i in refs]
    return other, f"参照{_EX_CN[other[0]['exchange']]}指引"


def render_block(sw_path: str, code: str) -> str:
    """方法论预研提示词里的那一段（spec 6.2 原文格式）；没有对应指引返回空串。"""
    guides, note = guides_for(sw_path, code)
    if not guides:
        return ""
    src = "；".join(f"《{_EX_CN[g['exchange']]}行业信息披露指引 {g['title']}》，{g['version']}" for g in guides)
    lines = [f"**本行业交易所要求披露的经营数据**（{src}{'；' + note if note else ''}）："]
    lines += [f"- {m['name']}（{m['freq']}，{m['clause']}）" for g in guides for m in g["metrics"]]
    lines.append(_TAIL_REF if note else _TAIL)
    return "\n".join(lines)
