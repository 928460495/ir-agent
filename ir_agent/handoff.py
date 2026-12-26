"""交接表（第三批第 2 项）：宏观、战略、产业链的结论怎样进估值，或为什么不进；填判断项时逐条回应。

此前三份稿子只有摘要进判断项，依据丢掉，也没有写影响哪个数、哪几年、多大。现在三份稿子各多写几行
「交接:」，代码编号；填判断项的人逐条写「回应:」，没有回应的退回，停下时由人补理由。

**编号由内容算出**：结论、影响、年份、方向、幅度任何一处改了，编号就变。所以旧回应不可能悄悄套到
改过的结论上 —— 对不上的回应移到 `stale`，写明原来说的是哪一条。

旧存档没有「交接:」行：没有表，一律不查、不停。
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from ir_agent.lineparse import keyed, pick

SCHEMA = 1
# 稿子文件 → （模块名，编号前的字母）
MODULES = {"macro_view.md": ("宏观", "M"), "strategy.md": ("战略", "S"), "value_chain.md": ("产业链", "C")}
_LETTER = {name: letter for name, letter in MODULES.values()}
OUT, SENS = "不进模型", "敏感性表"
TARGETS = ("销量", "价格", "份额", "产品结构", "毛利率", "费用率", "营运资本", "资本开支", "稳态利润率", SENS, OUT)
FIXED = ("折现率", "WACC", "永续增长", "资本开支", "营运资本")    # 判断项里没有这一行时（营运资本；A 股的资本开支）写进去也没有出口
WAYS = ("提高", "降低", "不定")
ADOPT, PART, REJECT = "采用", "部分采用", "不采用"
DECISIONS = (PART, REJECT, ADOPT)
MAX = 5
ITEM = "前面分析的结论没有回应"                       # 审核意见的名称；处理办法见 full._assume_gate
LOST = "原来的结论没有记下"                          # 作废的旧回应找不到原标题时
KEY = "handoff_replies"                              # assumptions.json 里人可以改的那一块

FORMAT = f"交接: <结论> | <{'|'.join(TARGETS)}> | <第N年|第N-M年|稳态|—> | <{'|'.join(WAYS)}|—> | <幅度与算法，或「无法量化：原因」> | <依据>"
REPLY = f"回应: <编号> | <{ADOPT}|{PART}|{REJECT}> | <因子或科目> | <年份> | <对中性值的影响> | <理由>"

_LINE = keyed("交接")
_YEARS = re.compile(r"第\s*(\d+)\s*(?:年)?\s*(?:[-–—~～至到]\s*(?:第\s*)?(\d+)\s*)?年")
_BLANK = re.compile(r"^[\s—\-–/无]*$")
_ID = re.compile(r"[MSC][0-9a-f]{4,8}")
_MARK = re.compile(r"【待人工裁决：[^】]*】")


@dataclass
class Handoff:
    """一条交接。`bases`、`cites` 与三份稿子里的其他条目同一写法，一起核对出处。"""

    title: str
    target: str
    years: str = ""
    way: str = ""
    size: str = ""
    basis: str = ""
    bases: list = field(default_factory=list)
    cites: list = field(default_factory=list)


def _cells(line: str) -> list[str]:
    return [p.strip() for p in line.split("|")]


def _empty(s: str) -> str:
    return "" if _BLANK.match(s) else s


def read(text: str, module: str, corpus=None) -> tuple[list[Handoff], list[str]]:
    """稿子里的交接行 → (条目, 读数时的问题)。只读，不驳回。"""
    from ir_agent import qual_review as Q

    items, notes = [], []
    for m in _LINE.finditer(_MARK.sub("", text)):
        p = _cells(m.group(1))
        if len(p) < 6:
            notes.append(f"交接一行字段不足（需 6 段，实际 {len(p)} 段），没读进来：{m.group(1)}")
            continue
        got = pick(p[1], TARGETS)
        if got is None:
            hint = "；利率的影响已经在折现率里，不要再写一次" if module == "宏观" and re.search(r"折现率|WACC", p[1]) else ""
            notes.append(f"交接「{p[0]}」的影响「{p[1]}」不在可选的几类里（{'、'.join(TARGETS)}），没读进来{hint}")
            continue
        way = pick(p[3], WAYS) or ""
        h = Handoff(p[0], got, _empty(p[2]), way, p[4], " | ".join(p[5:]))
        h.bases, prob, h.cites = Q.basis(h.basis, corpus)
        if prob:
            notes.append(f"交接「{h.title}」的依据：{prob}")
        if got == OUT:
            if not _empty(h.size):
                notes.append(f"交接「{h.title}」写了不进模型，第五段没有写原因")
        else:
            if not way:
                notes.append(f"交接「{h.title}」的方向「{p[3]}」不是 {'/'.join(WAYS)} 之一")
            if got != SENS and not (years_of(h.years) or "稳态" in h.years):
                notes.append(f"交接「{h.title}」没写清影响哪几年（写成「第2-3年」或「稳态」）")
            if not re.search(r"\d", h.size) and not re.match(r"无法量化\s*[:：]\s*\S", h.size):
                notes.append(f"交接「{h.title}」的幅度没有写数，也没有写「无法量化：原因」")
        items.append(h)
    return items, notes


def facts(items: list[Handoff]) -> list[str]:
    """交给本模块审核者的事实。缺行、超数都不判死，由审核者看。"""
    if not items:
        return ["没有写「交接:」行（方法论要求：至少一条，说明结论怎样进估值，或为什么不进）"]
    return [f"交接写了 {len(items)} 条，超过 {MAX} 条：只留最要紧的"] if len(items) > MAX else []


WRITER = f"""**交接给估值**（一到 {MAX} 条，必填）
后面填估值假设的人要逐条回应这几行，所以写清楚：哪条结论、影响哪一类数、哪几年、多大。
格式（六段，用 | 分隔）：
`{FORMAT}`

- 结论：一句话，不写数字。只交接上面已经写过的结论，不要另起新判断。
- 影响哪一类：只能照抄上面列的词，一行只写一类；影响两类就写两行。
- 幅度：写区间和算法，算式的写法同下面的数字规则；资料撑不起就写「无法量化：原因」，**不要为了填满编一个数**。
- 折现率、永续增长率在三种情景里取同一个值，写进假设没有出口：影响它们的结论写「{SENS}」。
  营运资本没有单独的判断行：写了要说明应当换算到哪一类。资本开支落在「资本开支率」（A 股随营收增速推算，没有单独的行）。
- 不影响估值的结论写「{OUT}」，第三、四段写「—」，第五段写原因。
{{extra}}"""
_EXTRA = {"宏观": "- **利率变动的影响已经算在折现率里**，不要再写一次；只写利率之外经需求、价格、成本传到公司的影响。\n",
          "战略": "- 上面的关键不确定性都要在这里有着落：进哪一类、放进敏感性表，或写明为什么不进模型。\n",
          "产业链": "- 客户或供应商集中、议价变化、原料涨跌，都写到它影响的那一类数上。\n"}


def prose(items: list[Handoff]) -> dict[str, str]:
    """结论那一段会进提示词与附录：不许带账本外的数字。"""
    return {f"交接「{h.title[:12]}」": h.title for h in items}


def check_items(items: list[Handoff]) -> list[tuple[str, str]]:
    """审核清单里的一条；没写交接行时不列（旧稿、补过一次仍没有的），看代码事实。"""
    return [("交接", "交给估值的结论")] if items else []


def writer(module: str) -> str:
    return WRITER.replace("{extra}", _EXTRA[module])


RULES = """
- 交接：每条是不是正文已有的结论；类别、年份、方向对不对；幅度的算法说不说得通，「无法量化」的原因是否属实；同一影响
  有没有在别处已经算过（利率已在折现率里）。没有写交接行、写不出幅度，判提醒，不判致命；与正文矛盾、方向写反才判致命。"""


# ── 编号与读取 ───────────────────────────────────────────────────
def _norm(s: str) -> str:
    return re.sub(r"[\s。，,；;、「」《》“”\"'()（）*＊`]", "", s or "").lower()


def item_id(module: str, h: Handoff, taken=()) -> str:
    d = hashlib.sha1("|".join(map(_norm, (h.title, h.target, h.years, h.way, h.size))).encode()).hexdigest()
    n = next(n for n in range(4, 41) if _LETTER[module] + d[:n] not in taken)
    return _LETTER[module] + d[:n]


def load(out) -> list[dict]:
    """三份定性稿里现在的交接条目，带编号。旧稿没有交接行时返回空列表。"""
    got, seen = [], set()
    for name, (module, _) in MODULES.items():
        p = Path(out) / name
        if not p.exists():
            continue
        for h in read(p.read_text(encoding="utf-8"), module)[0]:
            same = tuple(map(_norm, (module, h.title, h.target, h.years, h.way, h.size)))
            if same in seen:
                continue
            seen.add(same)
            got.append({"id": item_id(module, h, {x["id"] for x in got}), "module": module, "title": h.title, "target": h.target,
                        "years": h.years, "way": h.way, "size": h.size, "basis": h.basis, "need_reply": h.target != OUT})
    return got


def block(items: list[dict]) -> dict:
    return {"schema": SCHEMA, "items": items} if items else {}


_KEYS = ("id", "module", "title", "target", "years", "way", "size", "basis")


def wrong(d) -> str:
    """存盘或手改过的 handoff 能不能用；能用返回空串。"""
    if not isinstance(d, dict):
        return "应是一组 {…}"
    for k in ("items", "rows", "stale"):
        if not isinstance(d.get(k, []), list) or not all(isinstance(x, dict) for x in d.get(k, [])):
            return f"{k} 应是列表"
    for it in d.get("items", []):
        if bad := [k for k in _KEYS if not isinstance(it.get(k), str)]:
            return f"items 里有一条缺内容或写法不对：{'、'.join(bad)}"
    return ""


def wrong_replies(d) -> str:
    want = f'应写成 {{"M1a2b": {{"decision": "{ADOPT}", "reason": "理由"}}}}'
    if not isinstance(d, dict) or not all(isinstance(v, dict) for v in d.values()):
        return f"{KEY} {want}"
    return ""


def clean_replies(d: dict | None) -> dict:
    """人手写的：值一律当文字读，去掉多余空格。`title`、`module` 可不写；写了，结论以后改掉时作废列表用它。"""
    text = lambda v, x: _empty(str("" if v.get(x) is None else v[x]).strip())
    return {str(k).strip(): {**{x: text(v, x) for x in ("decision", "reason", "factor", "years", "effect")},
                             **{x: text(v, x) for x in ("title", "module") if text(v, x)}}
            for k, v in (d or {}).items()}


# ── 回应 ─────────────────────────────────────────────────────────
_REPLY = re.compile(r"^[\s\-*•·`\d.、]*回应\s*[*＊]{0,2}\s*[:：]\s*(.+?)`?\s*$")


def split_replies(text: str) -> tuple[str, dict, list[str]]:
    """把「回应:」行从判断项稿子里摘出来 → (其余文字, {编号: 回应}, 读不进去的说明)。"""
    keep, got, notes = [], {}, []
    for x in text.splitlines():
        m = _REPLY.match(x)
        if not m:
            keep.append(x)
            continue
        p = _cells(m.group(1))
        i, d = _ID.search(p[0]), pick(p[1], DECISIONS) if len(p) > 1 else None
        if not i or d is None:
            notes.append(f"回应一行没读进来（第一段写编号，第二段写 {'/'.join(DECISIONS)}）：{m.group(1)}")
            continue
        if d == REJECT and len(p) < 6:                # 不采用时中间三段可以省
            p = [p[0], p[1], "", "", "", " | ".join(y for y in p[2:] if not _BLANK.match(y))]
        if len(p) < 6:
            notes.append(f"回应一行字段不足（需 6 段，实际 {len(p)} 段），没读进来：{m.group(1)}")
            continue
        got[i.group(0)] = {"decision": d, "factor": _empty(p[2]), "years": _empty(p[3]), "effect": _empty(p[4]),
                           "reason": _empty(re.sub(r"^[<＜]?理由[>＞]?$", "", " | ".join(p[5:])))}
    return "\n".join(keep), got, notes


def _plain(s: str) -> str:
    """给人看：去掉数字标签，占位符换成一句话。"""
    from ir_agent.numcheck import strip_number_tags
    return re.sub(r"\[\[[^\]]*\]\]", "账本数据", strip_number_tags(s))


def years_of(s: str) -> set:
    out = set()
    for m in _YEARS.finditer(s or ""):
        a, b = int(m.group(1)), int(m.group(2) or m.group(1))
        out |= set(range(min(a, b), min(max(a, b), min(a, b) + 9) + 1))
    return out


def _lack(r: dict) -> str:
    """这条回应还缺什么；不缺返回空串。"""
    if r.get("decision") not in DECISIONS:
        return f"没写{ADOPT}还是{REJECT}"
    return "" if r.get("reason", "").strip("。 ") else "没写理由"


def _sign(s: str) -> int:
    """回应写的是加还是减：正负号（「1-2」「55%-56%」里的是区间，不算），或「降低 1 个百分点」这样的词。"""
    if (m := re.search(r"(?:^|[^\d%％\s])\s*([+＋\-−–])\s*\d", s or "")):
        return 1 if m.group(1) in "+＋" else -1
    m = re.search(r"(提高|上调|增加|上升|降低|下调|减少|下降)了?\s*约?\s*\d", s or "")
    return 0 if not m else 1 if m.group(1) in ("提高", "上调", "增加", "上升") else -1


def rows(d: dict, replies: dict, names: list[str] | None = None) -> list[dict]:
    """逐条对照：每条结论 + 它的回应 + 还缺什么 + 代码看到的疑点（只提示）。`names`：判断项里真有的因子与科目名。"""
    out = []
    for it in (d or {}).get("items") or []:
        r = {k: "" for k in ("decision", "reason", "factor", "years", "effect")} | (replies or {}).get(it["id"], {})
        need = it.get("need_reply", it["target"] != OUT)
        row = {"id": it["id"], "module": it["module"], "title": it["title"], "target": it["target"], "years": it["years"], "way": it["way"],
               "size": _plain(it["size"]), "decision": r["decision"], "reason": r["reason"], "factor": r["factor"], "reply_years": r["years"],
               "effect": r["effect"], "lack": _lack(r) if need else "", "hints": []}
        out.append(row)
        if not need or r["decision"] not in (ADOPT, PART):
            continue
        if it["target"] == SENS:
            continue
        if not r["factor"]:
            row["hints"].append(f"写了{r['decision']}，没写落在哪个因子")
        elif names is not None and not (used := _match(r["factor"], names)):
            fixed = any(x.lower() in r["factor"].lower() for x in FIXED)
            row["hints"].append(f"「{r['factor']}」" + ("三种情景取同一个值，写了采用也不会起作用" if fixed else "不在这次的判断项里"))
        else:
            row["used"] = used if names is not None else [r["factor"]]
        row["reply_years"] = r["years"] or it["years"]    # 没写年份：就是结论自己的年份
        if not (years_of(row["reply_years"]) or "稳态" in row["reply_years"]):
            row["hints"].append("没写清哪几年")
        a, b = {"提高": 1, "降低": -1}.get(it["way"], 0), _sign(r["effect"])
        if a and b and a != b and it["target"] in (r["factor"], *(row.get("used") or [])):
            row["hints"].append(f"结论说{it['way']}，回应写的是 {r['effect']}，方向相反")
    for i, a in enumerate(out):
        for b in out[:i]:
            if (same := set(a.get("used") or []) & set(b.get("used") or [])) and (
                    years_of(a["reply_years"]) & years_of(b["reply_years"]) or ("稳态" in a["reply_years"] and "稳态" in b["reply_years"])):
                a["hints"].append(f"与 {b['id']} 落在同一处（{'、'.join(sorted(same))}），看看是不是同一件事算了两遍")
    for r in out:
        r.pop("used", None)
    return out


def _match(factor: str, names: list[str]) -> list[str]:
    from ir_agent.opex_judg import SHOWN                # 内部名与显示名都认
    for old, new in SHOWN.items():
        factor = factor.replace(new, old)
    parts = [x for x in re.split(r"[、,，/＋+]|和|与", factor) if x.strip()]
    return [n for n in names if any(_norm(n) in (_norm(x), _norm(x) + "率") or (len(_norm(n)) >= 2 and _norm(n) in _norm(x)) for x in [factor, *parts])]


def missing(rs: list[dict] | None) -> list[dict]:
    return [r for r in rs or [] if r.get("lack")]


def unknown(d: dict, replies: dict) -> list[str]:
    have = {it["id"] for it in (d or {}).get("items") or []}
    return [k for k in replies or {} if k not in have]


def _titled(x: dict) -> dict:
    """作废的旧回应总要说得出是哪一条：标题没存下就直说，来自哪份稿子看编号的字母。"""
    module = next((m for m, letter in _LETTER.items() if str(x.get("id") or "").startswith(letter)), "")
    return {**x, "title": x.get("title") or LOST, "module": x.get("module") or module}


def sync(d: dict, replies: dict, now: list[dict]) -> tuple[dict, dict, list[dict]]:
    """稿子改过以后重新对照 → (新的表, 还对得上的回应, 这次新对不上的)。

    编号由内容算出，所以对得上 = 结论一个字没变（标点、空格除外）。对不上的回应不删，移进 `stale` 并写明原来说的是哪一条。"""
    ids, was = {x["id"] for x in now}, {x["id"]: x for x in d.get("items") or []}
    gone = [_titled({"id": k, "title": was.get(k, {}).get("title", ""), "module": was.get(k, {}).get("module", ""), **v})
            for k, v in replies.items() if k not in ids and (v.get("decision") or v.get("reason"))]
    old = [_titled(x) for x in d.get("stale") or [] if x.get("id") not in ids | {g["id"] for g in gone}]
    back = {x["id"]: {k: str(x.get(k) or "") for k in ("decision", "reason", "factor", "years", "effect")}
            for x in d.get("stale") or [] if x.get("id") in ids and x["id"] not in replies}      # 稿子改回去了：原来的回应又对得上
    new = {**d, "schema": SCHEMA, "items": now, "stale": old + gone}
    return new, {**back, **{k: v for k, v in replies.items() if k in ids}}, gone


# ── 审核与停下 ───────────────────────────────────────────────────
def _name(r: dict) -> str:
    return f"{r['id']}（{r['module']}：{r['title']}）"


def issues(rs: list[dict]) -> list:
    """缺回应：退回填写者补。疑点只作事实（见 lines），不在这里判。"""
    from ir_agent.methodology_review import Verdict

    if not (todo := missing(rs)):
        return []
    return [Verdict("代码", ITEM, "致命", "；".join(f"{_name(r)}{r['lack']}" for r in todo),
                    suggest="每条加一行：" + "；".join(REPLY.replace("<编号>", r["id"]) for r in todo[:1])
                            + ("" if len(todo) == 1 else "；编号还有 " + "、".join(r["id"] for r in todo[1:])),
                    new=True, origin="code")]


def describe(todo: list[dict], where: str, gone: list[dict] = ()) -> str:
    """停下时给人看的原话。"""
    out = []
    if todo:
        out += [f"交接表有 {len(todo)} 条没有回应：", *(f"- {_name(r)}：{r['lack']}" for r in todo),
                f"怎么处理：在 {where} 的 {KEY} 里给每个编号写 decision（{ADOPT} 或 {REJECT}）和 reason（理由）。写了就能继续，不要求改数。"]
    if gone:
        out += ["以下回应对应的结论已经改了或删了，没有沿用，原文留在 handoff.stale：",
                *(f"- {x['id']}（{x['module'] or '不明'}：{x['title'] or LOST}）：{x['decision']}，{x['reason']}" for x in gone)]
    return "\n".join(out)


# ── 给人和模型看 ─────────────────────────────────────────────────
def _c(s: str) -> str:
    return (s or "—").replace("|", "／").replace("\n", " ")


def table(d: dict) -> list[str]:
    return ["| 编号 | 来自 | 结论 | 影响 | 哪几年 | 方向 | 幅度或原因 | 依据 |", "| --- | --- | --- | --- | --- | --- | --- | --- |",
            *("| " + " | ".join(_c(it[k]) for k in _KEYS[:2] + ("title", "target", "years", "way", "size", "basis")) + " |" for it in d["items"])]


def prompt(d: dict) -> str:
    """给填写者的一段。"""
    if not (d or {}).get("items"):
        return ""
    return "**前面分析交接过来的结论**\n" + "\n".join(table(d)) + f"""

除了「{OUT}」的，**每一条都要回应一行**，放在所有假设行之后：
`{REPLY}`
- {ADOPT}或{PART}：写落在哪个因子或科目（名字照抄你填的假设行）、哪几年、中性值因此变了多少，再写理由。写不出多少就写「未单独量化」。
- {REJECT}：中间三段写「—」，理由写清楚，例如幅度太小、已经在别的因子里算过、依据不够。
- 几条结论说的是同一件事，只能算一次：其余写{REJECT}，说明已在哪一条里算过。
- 「{SENS}」的结论不改假设，写{ADOPT}即可，理由写它影响折现率还是永续增长率。
- 表里的幅度是前面环节的估计，可以不同意，但不能不提。"""


def lines(d: dict, rs: list[dict] | None = None) -> list[str]:
    """清单、审核事实、报告附录共用的几行。"""
    if not (d or {}).get("items"):
        return []
    rs = rs if rs is not None else rows(d, {})
    out = ["前面分析的结论怎样进估值：", "", "| 编号 | 来自 | 结论 | 影响 | 哪几年 | 幅度或原因 | 处理 | 落在哪里 | 理由 |",
           "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for r in rs:
        where = "，".join(x for x in (r["factor"], r["reply_years"], r["effect"]) if x)
        out.append("| " + " | ".join(_c(x) for x in (r["id"], r["module"], r["title"], r["target"], r["years"],
                                                     r["size"], r["decision"] or ("" if r["target"] == OUT else "没有回应"), where, r["reason"])) + " |")
    hints = [f"- {r['id']}：{h}" for r in rs for h in r.get("hints") or []]
    if hints:
        out += ["", "代码看到的疑点（只提示）：", *hints]
    if stale := d.get("stale"):
        out += ["", "已不适用的旧回应（对应的结论改了或删了）：", *(f"- {_c(x.get('title'))}：{_c(x.get('decision'))}，{_c(x.get('reason'))}" for x in stale)]
    return out


def note(rs: list[dict]) -> str:
    """终端与报告里的一句提醒；没有要说的返回空。"""
    n = [f"{r['id']} {h}" for r in rs or [] for h in r.get("hints") or []]
    return "交接表的疑点：" + "；".join(n) if n else ""


def broken(path: Path) -> str:
    """交接表或回应的写法不对、签名时会读不回的原因；没问题、没有文件、文件本身坏了都是空串。"""
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(d, dict):
        return ""
    if d.get("handoff") and (why := wrong(d["handoff"])):
        return f"handoff 这一块读不回：{why}"
    return wrong_replies(d[KEY]) if d.get(KEY) else ""


def _names(d: dict) -> list[str] | None:
    """判断项里真有的因子与科目名；判断项读不回时返回 None（不核对落在哪里，别处会停下说明）。"""
    from ir_agent import assume

    try:
        return assume._judged_names(assume.from_json(d)[0])
    except Exception:                                    # noqa: BLE001 —— 只影响提示，不影响还缺什么
        return None


def _synced(d: dict, now: list[dict]) -> tuple[dict, dict, list[dict]] | None:
    """按稿子现在的内容重新对照 → (新的表，带 rows；还对得上的回应；这次对不上的)。没有交接表或写坏时返回 None。

    签名关口、`rulings.pending`、给网站的 `current` 都从这里取。"""
    if not d.get("handoff") or wrong(d["handoff"]) or wrong_replies(d.get(KEY) or {}):
        return None                                      # 写法不对的，后面 from_json 会停下说明
    new, kept, gone = sync({k: v for k, v in d["handoff"].items() if k != "rows"}, clean_replies(d.get(KEY)), now)
    return {**new, "rows": rows(new, kept, _names(d))}, kept, gone


def current(out) -> dict | None:
    """给网站用，**只读**：现在过签名关口的话，对照表会是什么样 → {"items", "rows", "stale"}。

    没有 assumptions.json、没有交接表、写坏了都返回 None，不抛错；写坏的原因由 `rulings.pending` 给出。"""
    from ir_agent.full import ASSUMPTIONS_JSON

    try:
        got = _synced(json.loads((Path(out) / ASSUMPTIONS_JSON).read_text(encoding="utf-8")), load(out))
    except (OSError, ValueError, AttributeError, TypeError):
        return None
    return {k: got[0][k] for k in ("items", "rows", "stale")} if got else None


def save_synced(path: Path, now: list[dict], *, save: bool = True) -> tuple[list[dict], list[dict]]:
    """签字前：按三份稿子现在的内容重新对照 `assumptions.json` 里的回应 → (还没回应的, 这次对不上的旧回应)。

    `assumptions.json` 里没有 handoff（旧存档、人另写的）→ 不查。对照结果没变时不写文件；`save=False` 只算不写。"""
    d = json.loads(path.read_text(encoding="utf-8"))
    if (got := _synced(d, now)) is None:
        return [], []
    new, kept, gone = got
    old = d["handoff"]                                   # 人刚写了回应、改了稿子或因子：网站看的对照表跟着更新
    if save and (new["items"] != (old.get("items") or []) or new["stale"] != (old.get("stale") or [])
                 or (old.get("rows") and new["rows"] != old["rows"])):
        d["handoff"], d[KEY] = new, kept
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    return missing(new["rows"]), gone
