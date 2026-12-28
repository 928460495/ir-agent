"""断句、句号与补丁（spec 5.2）。

写手出稿后由代码给每句编号 [S1]、[S2]…；审核者按句号点名；
第 2、3 轮写手只输出补丁（改 / 删 / 增），由 apply 套用。
未点名的句子由代码保证一字不变。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ir_agent import lineparse

ABBREV = {"U.S", "Inc", "Co", "Ltd", "Corp", "Mr", "Mrs", "Dr", "e.g", "i.e", "vs", "No"}

_CN_END = "。！？"
_OPEN = "「“"
_CLOSE = "」”"
_TAIL = "。！？」”)）"
_URL = re.compile(r"https?://[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+")
_LABEL = re.compile(r"\[S\d+\] ?")
_MARK = re.compile(r"【待人工裁决：[^】]*】")
# 有序列表序号（2026-12-14 ADBE-1213 门②）：行首「1. 」「- 3. 」的句点不是句末，序号与条目同句 ——
# 单独成句的「1.」被逐句裸数字核对当成字面值，简报顶部挂了三条误报。
_LIST_NO = re.compile(r"(?:[-*+]\s*)?\d{1,3}")
_QUOTES = "「」“”\"'‘’"


@dataclass
class Sent:
    text: str
    sep: str  # 句后的空白与换行


def _prev_word(buf: str) -> str:
    """buf 末尾（不含当前 '.'）到上一个空白之间的词。"""
    m = re.search(r"(\S+)$", buf)
    return m.group(1).lstrip("([{\"'“「") if m else ""


# 断句规则的版本：改了 `split` 的断法就加一。存着句号的检查点（stage4_ckpt）把它算进指纹 ——
# 否则旧句号会指到别的句子上。2 = 2026-12-21 标题行整行一句、粗体收尾归上一句。
SPLIT_VERSION = 2

CHART = re.compile(r"\s*\{\{图[:：]")            # 图表标记行（`charts.MARK`）：整行一句，改稿不许动
CODE_ROW = re.compile(r"\s*\|.*\[\[cite\.asm\.")      # 假设取值表的数字行（`plan_table`），由代码写，改稿不许动
_HEADING = re.compile(r"\s{0,3}(#{1,6})(?:\s|$)")


def _row_kind(line: str) -> str:
    """一行的类型：「格式」（行首「关键词：」且含 `|`，判定在 lineparse）、「表格」（行首 `|`）、「标题」
    （Markdown `#`，2026-12-21：此前标题按普通句补「。」，「## 风险提示。」审核者亲改也改不掉），否则空串。
    这几类行整行是一句（审查 2026-12-14 3.6 甲方案）：行内的「。」不断句 —— 此前格式行在理由栏的
    句号处被切开，依据与占位符落到下一句，核对拿到半行（ce29af5 IndexError、推迟项 M3）。"""
    if _HEADING.match(line):
        return "标题"
    if CHART.match(line):
        return "图"
    if lineparse.row_head(line):
        return "格式"
    return "表格" if line.lstrip().startswith("|") else ""


def split(text: str) -> list[Sent]:
    out: list[Sent] = []
    n = len(text)
    i = 0
    start = 0  # 当前句起点
    quote = 0
    ls = 0       # 当前行的行首位置；随吞掉的换行增量更新（推迟次要 #8：此前每个句首 rfind，单行超长时平方级）
    done_ls = -1  # 已判断过行类型的那一行的行首

    def emit(end: int) -> int:
        """以 text[start:end] 为一句，吞掉其后的空白；返回新起点。"""
        nonlocal quote, ls
        raw = text[start:end]
        body = raw.rstrip()
        j = end
        while j < n and text[j].isspace():
            j += 1
        if (k := text.rfind("\n", end, j)) >= 0:
            ls = k + 1
        sep = raw[len(body):] + text[end:j]
        quote = 0
        if not body and out:
            out[-1].sep += sep
        elif not body:
            return start  # 开头纯空白：并入首句文本
        else:
            out.append(Sent(body, sep))
        return j

    while i < n:
        # 每行第一个非空白字符处判断一次行类型；本句从行首（或文首空白）开始才算（推迟次要 #7：
        # 此前要求 i == start，文首有空行时 start 停在 0，第一行的格式行照旧被句号切开）
        if ls != done_ls and i >= ls and not text[i].isspace():
            done_ls = ls
            if not text[start:i].strip():
                eol = text.find("\n", i)
                eol = n if eol < 0 else eol
                if _row_kind(text[i:eol]):      # 行首：格式行 / 表格行整行一句，只在换行处断
                    start = emit(eol)
                    i = start
                    continue
        c = text[i]
        m = _URL.match(text, i) if c in "hH" else None
        if m:
            i = max(i + 1, len(text[:m.end()].rstrip(".")))
            continue
        if text.startswith("[[", i):
            eol = text.find("\n", i)
            close = text.find("]]", i + 2, n if eol < 0 else eol)
            if close >= 0:  # 同一行内闭合才保护；否则当普通文本
                i = close + 2
                continue
        if c == "\n":
            new = emit(i)
            if new != start or out:
                start = new
                i = new
                continue
            i += 1
            continue
        if c in _OPEN:
            quote += 1
        elif c in _CLOSE:
            quote = max(0, quote - 1)
        elif quote == 0:
            if c in _CN_END:
                j = i + 1
                while j < n:
                    if text[j] in _TAIL:
                        j += 1
                    elif (mk := _MARK.match(text, j)):
                        j = mk.end()      # 待人工裁决标记留在它所标注的句子上
                    elif text.startswith("**", j) and text.count("**", start, j) % 2:
                        j += 2            # 粗体小标题「**综合区间。**」的收尾归本句（2026-12-21）
                    else:
                        break
                start = emit(j)
                i = start
                continue
            if c in ".!?" and (i + 1 >= n or text[i + 1].isspace()):
                if c == "." and (_prev_word(text[start:i]) in ABBREV
                                 or _LIST_NO.fullmatch(text[start:i])):
                    i += 1
                    continue
                start = emit(i + 1)
                i = start
                continue
        i += 1
    if start < n:
        raw = text[start:]
        body = raw.rstrip()
        if body:
            out.append(Sent(body, raw[len(body):]))
        elif out:
            out[-1].sep += raw
        elif raw:
            out.append(Sent(raw, ""))  # 全是空白：保持往返不变
    return out


def numbered(text: str) -> str:
    return "".join(f"[S{k}] {s.text}{s.sep}" for k, s in enumerate(split(text), 1))


def strip_labels(text: str) -> str:
    return _LABEL.sub("", text)


@dataclass(frozen=True)
class Patch:
    op: str  # "改" / "删" / "增"
    target: int | None  # None = 末尾
    text: str = ""
    group: str = ""


_RE_GROUP = re.compile(r"^\[([^\[\]]+)\]$")
_RE_EDIT = re.compile(r"^改\s*S(\d+)\s*[:：]\s*(.+)$")
_RE_DEL = re.compile(r"^删\s*S(\d+)$")
_RE_ADD = re.compile(r"^增\s*S(\d+)\s*后\s*[:：]\s*(.+)$")
_RE_TAIL = re.compile(r"^增\s*末尾\s*[:：]\s*(.+)$")


def parse_patches(raw: str) -> tuple[list[Patch], list[str]]:
    patches: list[Patch] = []
    bad: list[str] = []
    group = ""
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        m = _RE_GROUP.match(line)
        if m and not re.fullmatch(r"S\d+", m.group(1)):
            group = m.group(1).strip()
            continue
        if m := _RE_EDIT.match(line):
            patches.append(Patch("改", int(m.group(1)), m.group(2).strip(), group))
        elif m := _RE_DEL.match(line):
            patches.append(Patch("删", int(m.group(1)), "", group))
        elif m := _RE_ADD.match(line):
            patches.append(Patch("增", int(m.group(1)), m.group(2).strip(), group))
        elif m := _RE_TAIL.match(line):
            patches.append(Patch("增", None, m.group(1).strip(), group))
        else:
            bad.append(f"无法识别的补丁行：{line}")
    return patches, bad


@dataclass
class Applied:
    text: str
    rejected: list[str] = field(default_factory=list)
    old_to_new: dict[int, list[int]] = field(default_factory=dict)
    touched: set[int] = field(default_factory=set)


def _has_end(t: str) -> bool:
    """文本（忽略末尾收口引号括号）是否以句末标点结尾。"""
    t = _MARK.sub("", t).rstrip()
    while t and t[-1] in "」”)）*":
        t = t[:-1]
    return bool(t) and t[-1] in "。！？.!?"


# 格式行（2026-12-13 D2）：行首「关键词：」且含 `|` —— 假设、基期、因子、常量、政策取向……
# ADBE-1210：审核者亲改只写了「理由：…」，整句替换把行头与三档数值一起丢了。
# 判定只在 lineparse 一处（审查 2026-12-14 3.5）。


def _row_head(t: str) -> tuple[str, int] | None:
    """格式行的 (行头, 竖线数)；不是格式行返回 None。"""
    head = lineparse.row_head(t.lstrip("\n"))
    # 数竖线不算引号里的（2026-12-18 F）：与 row_head 判定同一口径，否则「理由「a|b|c」」能冒充多栏
    return (head, lineparse._QUOTED.sub("", t).count("|")) if head else None


# 可以互换的行头（2026-12-14 ADBE-1213 S14）：同一类声明的两种写法，换行头是正当改法 ——
# 「覆盖: 价格 | 创意增速」被判错配，改成「未覆盖: 价格 | 为什么不能因子化」。
_SWAPPABLE = ({"覆盖", "未覆盖"},)


def _same_kind(a: str, b: str) -> bool:
    return a == b or any(a in g and b in g for g in _SWAPPABLE)


def _row_guard(k: int, old: str, new: str, at_line_start: bool = True) -> str:
    """改写格式行：新句行头相同（或同组可互换）、竖线不少于原句才收；改写表格行：新句仍是表格行、
    竖线不少于原句才收（审查 2026-12-14 3.6）。否则返回拒绝理由，并给出合法改法（3.11）。"""
    # 带待人工裁决标记的句子不许删（推迟次要 #10）：那时不给「删 + 增」这条走不通的路
    other = "" if _MARK.search(old) else f"；要换成别的行：删 S{k}，再 增 S{k}后: <新行>"
    if at_line_start and _row_kind(old.lstrip("\n")) == "表格":     # 行中间以 | 开头的不是表格行（#11）
        if _row_kind(new.lstrip("\n")) == "表格" and new.count("|") >= old.count("|"):
            return ""
        return f"S{k} 是表格行，要整行重写，竖线分栏都保留{other}"
    if at_line_start and (h := _HEADING.match(old.lstrip("\n"))):
        g = _HEADING.match(new.lstrip("\n"))
        if g and g.group(1) == h.group(1) and "\n" not in new.strip():
            return ""
        return f"S{k} 是标题行，只能改成同级标题（{h.group(1)} 开头）{other}"
    head = _row_head(old)
    if head is None:
        return ""
    got = _row_head(new)
    if got is not None and _same_kind(got[0], head[0]) and got[1] >= head[1]:
        return ""
    alt = [h for g in _SWAPPABLE if head[0] in g for h in sorted(g - {head[0]})]
    hint = "".join(f"；也可以整行改成「{h}：」行，同样用竖线分栏" for h in alt)
    return f"S{k} 是「{head[0]}：」格式行，要整行重写，行头和各栏都保留{hint}{other}"


_SOFT_END = tuple("：:；;")


def apply(text: str, patches: list[Patch], *, named: set[int], allow_append: bool) -> Applied:
    sents = split(text)
    n = len(sents)
    rejected: list[str] = []
    final: dict[int, Patch] = {}  # 改/删：同句以最后一条为准
    adds: dict[int, list[Patch]] = {}
    tail: list[Patch] = []
    for p in patches:
        desc = f"{p.op} S{p.target}" if p.target is not None else f"{p.op} 末尾"
        if p.target is None:
            if p.op != "增":
                rejected.append(f"{desc}：只有「增」可以指向末尾")
            elif not allow_append:
                rejected.append(f"{desc}：本轮未获新增许可")
            else:
                tail.append(p)
            continue
        if not 1 <= p.target <= n:
            rejected.append(f"{desc}：S{p.target} 不存在")
        elif p.target not in named:
            rejected.append(f"{desc}：S{p.target} 未被点名")
        elif p.op == "增":
            adds.setdefault(p.target, []).append(p)
        elif p.op in ("改", "删") and CHART.match(sents[p.target - 1].text):
            rejected.append(f"{desc}：该句是图表，不得改动或删除")
        elif p.op in ("改", "删") and CODE_ROW.match(sents[p.target - 1].text):
            rejected.append(f"{desc}：该行是代码写的假设取值，不得改动或删除")
        elif p.op == "删" and _MARK.search(sents[p.target - 1].text):
            rejected.append(f"{desc}：该句带待人工裁决标记，不得删除")
        elif p.op == "改" and (why := _row_guard(p.target, sents[p.target - 1].text, p.text,
                                                 p.target == 1 or "\n" in sents[p.target - 2].sep)):
            rejected.append(f"{desc}：{why}")
        elif p.op in ("改", "删"):
            final[p.target] = p
        else:
            rejected.append(f"{desc}：未知操作")

    def fix(t: str, at_line_start: bool) -> str:
        # 行首的格式行、表格行不补「。」（审查 3.6）。行中间写成「行」的不算行（切句只在行首认行），
        # 照旧补「。」—— 否则它会和下一句粘成一句，下一句的句号对应丢失（终审 2026-12-15 I1）
        if _has_end(t) or not t.strip() or (at_line_start and _row_kind(t.lstrip("\n"))):
            return t
        return t + "。"

    chunks: list[tuple[int | None, str]] = []  # (原句号或 None, 文本)
    touched: set[int] = set()
    for k, s in enumerate(sents, 1):
        p = final.get(k)
        if p is None:
            chunks.append((k, s.text + s.sep))
        elif p.op == "改":
            touched.add(k)
            at_start = k == 1 or "\n" in sents[k - 2].sep
            # 原句就以冒号、分号收尾（列表引语、分号列举）而改后同样收尾：切句边界本来就成立，不补「。」
            # （2026-12-22 试跑：「差异有两点：。」）
            same_tail = p.text.rstrip()[-1:] in _SOFT_END and s.text.rstrip()[-1:] in _SOFT_END
            new = p.text if same_tail else fix(p.text, at_start)
            lost = [m for m in _MARK.findall(s.text) if m not in new]
            sep = s.sep
            if at_start and k < n and "\n" not in sep and _row_kind(new.lstrip("\n")):
                sep = "\n"        # 改成了行（标题、表格、格式行），同一行后面还有句子：另起一行，免得粘进去（终审 I2）
            chunks.append((k, new + "".join(lost) + sep))
        else:
            touched.add(k)
            # 删去行末/段末句：保留它后面的换行，免得上一句与下一行并成一行
            if "\n" in s.sep and chunks and not adds.get(k):
                prev = chunks[-1][1]
                if "\n" not in prev[len(prev.rstrip()):]:
                    chunks.append((None, s.sep))
        for a in adds.get(k, []):
            chunks.append((None, fix(a.text, "\n" in s.sep) + s.sep))
    for a in tail:
        sep = sents[-1].sep if sents else ""
        at_start = not sents or "\n" in sep
        lead = "\n" if sents and not sep and not _has_end(sents[-1].text) else ""
        if not at_start and _row_kind(a.text.lstrip("\n")):
            lead, at_start = "\n", True          # 追加的是行：另起一行，才认得出是行
        chunks.append((None, lead + fix(a.text, at_start) + sep))

    new_text = "".join(c for _, c in chunks)
    spans: list[tuple[int, int, int | None]] = []
    pos = 0
    for tag, c in chunks:
        spans.append((pos, pos + len(c), tag))
        pos += len(c)
    o2n: dict[int, list[int]] = {k: [] for k in range(1, n + 1)}
    off = 0
    for j, s in enumerate(split(new_text), 1):
        for lo, hi, tag in spans:
            if lo <= off < hi:
                if tag is not None:
                    o2n[tag].append(j)
                break
        off += len(s.text) + len(s.sep)
    return Applied(new_text, rejected, o2n, touched)


def before_after(old: str, applied: Applied) -> str:
    old_s = split(old)
    new_s = split(applied.text)
    mapped = {j for ids in applied.old_to_new.values() for j in ids}
    lines: list[str] = []
    for k in sorted(applied.old_to_new):
        ids = applied.old_to_new[k]
        changed = k in applied.touched
        if not changed:
            continue
        arrow = "、".join(f"S{j}" for j in ids) if ids else "（已删除）"
        lines.append(f"【S{k} → {arrow}】")
        lines.append(f"改前：{old_s[k - 1].text}")
        lines.append("改后：" + ("".join(new_s[j - 1].text for j in ids) if ids else "（已删除）"))
    for j, s in enumerate(new_s, 1):
        if j not in mapped:
            lines.append(f"【新增 S{j}】")
            lines.append("改前：（无）")
            lines.append(f"改后：{s.text}")
    if not lines:
        lines.append("（本轮没有应用任何改动）")
    table = "；".join(
        f"S{k}→" + ("、".join(f"S{j}" for j in ids) if ids else "（删除）")
        for k, ids in sorted(applied.old_to_new.items())
    )
    lines.append("句号对应（旧→新）：" + (table or "（无）"))
    return "\n".join(lines)


def _norm(t: str) -> str:
    t = re.sub(r"\s+", "", t)
    return "".join(ch for ch in t if ch not in _QUOTES)


def locate(text: str, passage: str) -> list[int]:
    p = _norm(passage)
    if not p:
        return []
    hits = []
    for k, s in enumerate(split(text), 1):
        q = _norm(s.text)
        if q and (p in q or q in p):
            hits.append(k)
    return hits
