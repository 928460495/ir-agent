"""前序阶段材料包 —— 撰写、成稿辩论三方、回写看同一份材料（spec 2026-12-03-debate-materials）。

NVDA-1203：撰写模型拿得到简报与各模块摘要，辩论三方只看得到账本事实，于是门① 已审核、
用户已签名、有 8-K / BIS 出处的内容（逐案审查、创始人复任 CEO）被判「无据断言」删掉。
**写的人、挑错的人、改稿的人看同一份材料。**

- 阶段① 用 `state.json` 的 `pr` 摘要 —— 撰写模型经 `_prompt_bundle` 拿的就是它，
  辩论用同一份才是真对等（`for_writer=True` 时不收，免得与 bundle 重复）。
- 阶段②③ 读定稿产物的占位符原稿；过程记录（`_rounds`、`_review.json`）、阅读版、
  `sources.md` 不收。
- 本阶段账本取不到的占位符要中和：辩论参与者照抄后会被 `is_fabrication` 当成拼造驳回。
- 超长按序降级（判断项 → 因子分解 → 待核清单），**简报与阶段① 摘要永不丢**；降了什么如实返回。
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from ir_agent.citation import REF_RE
from ir_agent.labels import fact_label
from ir_agent.readable import _lookup

MATERIALS_BUDGET = 160_000          # 字符，只算材料包；NVDA-1203 实测 8.9 万字（撰写用 6.7 万）
HEAD = ("**前序阶段材料**（门审核过的各阶段结论；正文转述须与之意思一致。其中审核者写的"
        "「建议 / 提醒 / 待采集」是审核意见，不是结论，不能当作有据）")
MISSING = "（本轮未生成）"
NEUTRAL = "（前序阶段数值，未入本阶段账本）"

PR_ORDER = ("宏观", "商业周期", "行业", "可比", "外部资料", "宏观定性", "战略", "产业链")
FILES = (("阶段②·研究简报", "brief.md"), ("阶段②·多空辩论①", "stance_a.md"),
         ("阶段②·驱动因子分解", "drivers.md"), ("阶段②·多空辩论②", "stance_b.md"),
         ("阶段②·待核清单", "review.md"), ("阶段③·DCF 判断项", "assumptions.md"))

# 降级顺序：(文件, 保留哪些「## 」节；None = 只留标题行与 ⚠ 行)
_DEGRADE = (("assumptions.md", ("合成结果", "费用率", "稳态值")),
            ("drivers.md", ("模式", "公式", "因子", "常量", "该行业估值的已知陷阱")),
            ("review.md", None))


def neutralize_refs(text: str, ledger, as_of: date) -> str:
    """本阶段账本取不到（不存在 / 晚于分析时点）的占位符 → 中文名 + 标注；取得到的原样保留。"""
    def _sub(m):
        if ledger is not None and _lookup(m, ledger, as_of) is not None:
            return m.group(0)
        return (fact_label(m.group(2)) or m.group(2)) + NEUTRAL
    return REF_RE.sub(_sub, text or "")


def _keep_sections(md: str, titles: tuple[str, ...]) -> str:
    """只留以 titles 之一开头的「## 」节；第一个「## 」之前只留「# 」标题行。"""
    out, keep = [], False
    for line in md.splitlines():
        if line.startswith("## "):
            keep = line[3:].strip().startswith(titles)
        elif line.startswith("# "):
            out.append(line)
            continue
        if keep:
            out.append(line)
    return "\n".join(out)


def _flags_only(md: str) -> str:
    return "\n".join(l for l in md.splitlines() if l.startswith("#") or "⚠" in l)


def _pr(out: Path) -> dict:
    try:
        pr = json.loads((out / "state.json").read_text(encoding="utf-8")).get("pr") or {}
    except (OSError, ValueError, AttributeError):
        return {}
    return pr if isinstance(pr, dict) else {}


def _join(parts: list[tuple[str, str]]) -> str:
    return "\n\n".join([HEAD] + [f"### {t}\n{b}" for t, b in parts])


def build_pack(out, ledger, as_of: date, *, for_writer: bool,
               budget: int = MATERIALS_BUDGET) -> tuple[str, list[str]]:
    """返回 (材料文本, 降级说明)。没有运行目录 → ("", [])，调用方保持旧行为。"""
    if out is None or not Path(out).is_dir():
        return "", []
    out = Path(out)
    parts: list[tuple[str, str]] = []
    if not for_writer:
        pr = _pr(out)
        keys = [k for k in PR_ORDER if pr.get(k)] + [k for k in pr if k not in PR_ORDER and pr.get(k)]
        parts += [(f"阶段①·{k}", neutralize_refs(str(pr[k]), ledger, as_of)) for k in keys]
    files: dict[str, int] = {}
    for title, name in FILES:
        p = out / name
        body = neutralize_refs(p.read_text(encoding="utf-8"), ledger, as_of) if p.is_file() else MISSING
        files[name] = len(parts)
        parts.append((title, body))

    notes: list[str] = []
    for name, titles in _DEGRADE:
        if len(_join(parts)) <= budget:
            break
        i = files[name]
        title, body = parts[i]
        if body == MISSING:
            continue
        parts[i] = (title, _keep_sections(body, titles) if titles else _flags_only(body))
        what = "、".join(titles) if titles else "标题与 ⚠ 行"
        notes.append(f"材料包超长（上限 {budget} 字），{name} 只保留{what}")
    return _join(parts), notes
