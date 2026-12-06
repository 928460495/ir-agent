"""讨论过程的逐轮概要（spec 5.8 第 5 条、R20）。

**全部由代码从结构化记录生成，不调模型、不读写文件**（调用方把 JSON / 文本传进来）。
第二层材料只给撰写者「为什么这样定」的线索：审核者判了哪些致命项与一般项、撰写者改了哪几句、
轮末还剩什么。**审核者的「建议」是意见不是结论，永不进概要**（R20）；通过的条目只计数不列。
"""
from __future__ import annotations

import re

from ir_agent.stance import StanceResult

REASON_MAX = 60          # 理由截到第一个句末标点或第 60 字，取先到者
HIST_MAX = 100           # 争议记录里每轮记录的字数上限
_END = "。！？；!?;"
_SEP = "　"              # 全角空格，段与段之间

_RE_ADVICE = re.compile(r"[\s　]*建议[:：].*$", re.S)
_RE_ROUND = re.compile(r"^第 (\d+) 轮：")
_RE_FATAL_N = re.compile(r"致命 (\d+)（")
_RE_REMAIN = re.compile(r"轮末剩致命 (\d+)")


def cut_reason(text: str, limit: int = REASON_MAX) -> str:
    """截到第一个句末标点（含）或第 `limit` 字，取先到者。"""
    t = " ".join((text or "").split())
    for i, ch in enumerate(t[:limit]):
        if ch in _END:
            return t[:i + 1]
    return t[:limit]


def strip_advice(text: str) -> str:
    """去掉「建议：…」一段（含其后全部内容：建议在审核格式里是最后一段）。"""
    return _RE_ADVICE.sub("", text or "")


def _lst(x) -> list[dict]:
    """列表里只留 dict；缺失或类型不对按空处理。"""
    return [i for i in x if isinstance(i, dict)] if isinstance(x, list) else []


def _sents(ns) -> str:
    return "、".join(f"S{n}" for n in ns) if isinstance(ns, (list, tuple)) else ""


def _items(vs: list[dict]) -> str:
    parts = []
    for v in vs:
        where = _sents(v.get("sentences") or []) or v.get("subject", "")
        parts.append(f"[{v.get('kind', '')}] {where} {cut_reason(strip_advice(v.get('why', '')))}".rstrip())
    return "；".join(parts)


def _patch(p: dict) -> str:
    op, t = p.get("op", ""), p.get("target")
    if op == "增":
        return "增末尾" if t is None else f"增 S{t} 后"
    return f"{op} S{t}" if t is not None else op


def review_digest(loop_json: dict | None, *, title: str) -> str:
    """每轮一行。`loop_json` 为 None（旧目录没有结构化记录）时如实说没有。

    某轮既无致命也无一般：写「无致命与一般」，再接「其余 k 条通过」（k=0 时省略）。"""
    if not isinstance(loop_json, dict):
        return f"{title}：（本轮无结构化审核记录）"
    rounds = loop_json.get("rounds")
    lines = []
    for pos, r in enumerate(rounds if isinstance(rounds, list) else [], 1):
        if not isinstance(r, dict):
            continue
        fatal, general = _lst(r.get("fatal")), _lst(r.get("general"))
        segs = []
        if fatal:
            segs.append(f"致命 {len(fatal)}（{_items(fatal)}）")
        if general:
            segs.append(f"一般 {len(general)}（{_items(general)}）")
        if not segs:
            segs.append("无致命与一般")
        patches = _lst(r.get("patches"))
        if patches:
            segs.append("撰写者" + "、".join(_patch(p) for p in patches))
        rem = _lst(r.get("remaining_fatal"))
        if fatal or rem:
            if rem:
                where = "、".join(_sents(x.get("sentences") or []) or x.get("subject", "")
                                 for x in rem)
                segs.append(f"轮末剩致命 {len(rem)}（{where}）")
            else:
                segs.append("轮末无致命")
        k = len(_lst(r.get("passed")))
        if k:
            segs.append(f"其余 {k} 条通过")
        n = r.get("n")
        lines.append(f"第 {n if isinstance(n, int) else pos} 轮：" + _SEP.join(segs))
    return "\n".join(lines) if lines else f"{title}：（无审核轮次记录）"


def merge_early(lines: list[str], keep_last: int) -> list[str]:
    """较早轮次合并为一行：「第 1–2 轮：致命 3 项，均已解决」。

    末个被合并的轮次轮末仍剩致命时不写「均已解决」，如实写剩几项。
    有不是「第 N 轮」格式的行（如无记录占位）时原样返回。"""
    keep_last = max(0, keep_last)
    if len(lines) <= keep_last or any(not _RE_ROUND.match(x) for x in lines):
        return list(lines)
    early, late = lines[:len(lines) - keep_last], lines[len(lines) - keep_last:]
    nums = [int(_RE_ROUND.match(x).group(1)) for x in early]
    total = sum(int(m.group(1)) for x in early for m in [_RE_FATAL_N.search(x)] if m)
    rem = _RE_REMAIN.search(early[-1])
    left = int(rem.group(1)) if rem else 0
    span = f"{nums[0]}" if nums[0] == nums[-1] else f"{nums[0]}–{nums[-1]}"
    tail = f"其中 {left} 项合并时仍未解决" if left else "均已解决"
    return [f"第 {span} 轮：致命 {total} 项，{tail}"] + late


def stance_digest(stance: StanceResult) -> str:
    """每个议题：多方、空方论点各一句，只标代码核验状态；再加裁判结论的第一句。
    `StanceResult` 不记录逐条采纳，**不猜**：误标「未采纳」会让下游撰写者丢掉裁判实际用了的论点。"""
    subjects: list[str] = []
    for x in [e.subject for e in stance.evidence] + [b.subject for b in stance.balances]:
        if x not in subjects:
            subjects.append(x)
    notes = {b.subject: b.note for b in stance.balances}
    out = ["（裁判未逐条标注采纳；采纳与理由见各议题的裁判结论）", f"多空辩论{stance.round_}："]
    for s in subjects:
        out.append(f"- {s}")
        for side in ("多方", "空方"):
            for e in stance.evidence:
                if e.subject == s and e.side == side:
                    mark = "核验未过" if e.unverified else "核验通过"
                    out.append(f"  - {side}：{cut_reason(e.claim)}（{mark}）")
        out.append(f"  - 裁判结论：{cut_reason(notes[s]) if notes.get(s) else '（无）'}")
    return "\n".join(out)


_RE_HEAD = re.compile(r"^## \[(.+?)\] (.+?)　#(.+?)\s*$")
_RE_CHECKED = re.compile(r"^- \[[xX]\]\s*(.+?)\s*$")


def _split_sections(text: str) -> list[tuple[str, list[str]]]:
    secs: list[tuple[str, list[str]]] = []
    for ln in text.splitlines():
        if ln.startswith("## "):
            secs.append((ln, []))
        elif secs:
            secs[-1][1].append(ln)
    return secs


def _sub(body: list[str]) -> dict[str, str]:
    out: dict[str, list[str]] = {}
    cur = None
    for ln in body:
        if ln.startswith("### "):
            cur = ln[4:].strip()
            out[cur] = []
        elif cur is not None:
            out[cur].append(ln)
        else:
            out.setdefault("", []).append(ln)
    return {k: "\n".join(v).strip() for k, v in out.items()}


def _judgment(text: str, empty_marks: tuple[str, ...]) -> str:
    t = (text or "").strip()
    if not t or any(t.startswith(m) for m in empty_marks):
        return "无"
    return cut_reason(strip_advice(t))


_RE_HROUND = re.compile(r"^(第\s*\d+\s*轮)")
_RE_HREVIEW = re.compile(r"　审核：(.*?)(?:　撰写者补丁：|　代码：|$)", re.S)
_RE_INLINE_ADVICE = re.compile(r"[\s　]*建议[:：][^　]*")


def _history_line(h: str) -> str:
    """`第N轮　涉及句：…　审核：…　撰写者补丁：…　代码：…`（`escalation._history`）→
    `第N轮：<审核结论，去建议，截到一句>`。涉及句原文、补丁、代码段不进概要。
    不是这个格式的行：去掉建议段后按 HIST_MAX 截断。"""
    h = (h or "").strip()
    m = _RE_HREVIEW.search(h)
    if not m:
        return strip_advice(h)[:HIST_MAX]
    head = _RE_HROUND.match(h)
    seg = _RE_INLINE_ADVICE.sub("", m.group(1)).strip()
    seg = "无" if seg in ("", "（无）") else cut_reason(seg)
    return f"{head.group(1) if head else '某轮'}：{seg}"


def dispute_digest(record_text: str) -> str:
    """争议记录 → 每条一段：原致命项、各轮结论、亲改与复核判定、人工裁决。
    人工裁决 = 「请选择」里打了勾的选项；没有勾 = 「未裁决」。「建议」一律去掉。"""
    secs = _split_sections(record_text or "")
    ruling = "未裁决"
    for head, body in secs:
        if head.strip() == "## 请选择":
            picked = [m.group(1) for ln in body for m in [_RE_CHECKED.match(ln.strip())] if m]
            if picked:
                ruling = "、".join(picked)
    paras = []
    for head, body in secs:
        m = _RE_HEAD.match(head)
        if not m:
            continue
        kind, item, anchor = m.groups()
        sub = _sub(body)
        sent = ""
        for ln in sub.get("", "").splitlines():
            if ln.startswith("- 争议句"):
                sent = ln.split("：", 1)[-1].strip()
        hist_key = next((k for k in sub if k.startswith("每轮记录")), "")
        hist = [_history_line(ln[2:]) for ln in sub.get(hist_key, "").splitlines()
                if ln.startswith("- ") and ln[2:].strip() not in ("", "（无）")]
        lines = [f"### [{kind}] {item}　#{anchor}",
                 f"- 原致命项：[{kind}] {item}（争议句：{sent or '无'}）"]
        lines.append("- 各轮结论：" + ("无" if not hist else ""))
        lines += [f"  - {h}" for h in hist]
        lines.append("- 亲改：" + _judgment(sub.get("审核者亲改稿", ""), ("（审核者未给出",)))
        lines.append("- 复核：" + _judgment(sub.get("第二审核者意见", ""), ("（无）",)))
        lines.append(f"- 人工裁决（整份记录）：{ruling}")
        paras.append("\n".join(lines))
    return "\n\n".join(paras) if paras else "（无争议记录）"
