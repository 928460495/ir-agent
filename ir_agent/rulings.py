"""签字前逐条落实审核意见（第二批第 7 项）。

审核停下时，每条没解决的意见写进 `审核裁决.json`。人有两条出路：
1. 改掉稿子里的那一句（代码核对原句确实变了）；
2. 判定审核意见不成立：`decision` 写「审核意见不成立」、`reason` 写理由 —— 记录在案，照样能签。
读不进去的格式行只有第 1 条路（改好或删掉），否则签了字代码也用不上。

旧存档没有这个文件：一律不查、不报错。"""
from __future__ import annotations

import datetime
import json
from pathlib import Path

from ir_agent import sentences as S
from ir_agent.escalation import MARKER, MARKER_RE

FILE = "审核裁决.json"
EDITED, OVERRULE = "已改", "审核意见不成立"
HOWTO = (f"每条二选一：① 改掉稿子里的那一句；② 认为审核意见不成立，就在 {FILE} 里把这一条的 decision 写成"
         f"「{OVERRULE}」，reason 写明理由（会记录在案）")


def _load(out) -> list[dict]:
    p = Path(out) / FILE
    if not p.exists():
        return []
    try:
        items = json.loads(p.read_text(encoding="utf-8"))["items"]
        if not all(isinstance(x, dict) and x.get("module") and "anchor" in x for x in items):
            raise ValueError("items 里有缺 module 或 anchor 的条目")
        for x in items:                          # 人手写的：去掉多余空格，数字、列表也当文字读
            x["decision"] = str(x.get("decision") or "").strip()
            r = x.get("reason")
            x["reason"] = "；".join(map(str, r)) if isinstance(r, list) else str(r if r is not None else "")
        return items
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise SystemExit(f"{p} 读不回（{e.__class__.__name__}: {str(e)[:100]}），无法确认哪些审核意见已经处理 —— "
                         "把它改回合法的 JSON 再继续") from e


def _save(out, items: list[dict]) -> None:
    (Path(out) / FILE).write_text(json.dumps({"version": 1, "howto": HOWTO, "items": items},
                                             ensure_ascii=False, indent=2), encoding="utf-8")


def clear(out, module: str) -> None:
    """模块重新生成：上一轮的意见与裁决都不再适用。"""
    items = _load(out)
    if any(x["module"] == module for x in items):
        _save(out, [x for x in items if x["module"] != module])


def record(out, module: str, disputes: list, draft: str = "", *, texts: dict | None = None,
           unread_ok: bool = False) -> None:
    """停下时写出待裁决的条目。`draft` 是停下时的稿子（按句号取原句）；没有整稿的（因子结论）给 `texts`。
    `unread_ok`：读不进去的行也可以写理由放行 —— 判断项的底稿是 JSON，那一行根本不在里面，没有东西可删。"""
    sents = S.split(MARKER_RE.sub("", draft))
    new = []
    for d in disputes:
        got = (texts or {}).get(d.anchor) or [sents[n - 1].text.strip() for n in d.sentences if 1 <= n <= len(sents)]
        unread = bool(getattr(d, "unread", False))
        new.append({"id": f"{module}-{len(new) + 1}", "module": module, "anchor": d.anchor, "item": f"[{d.kind}] {d.item}",
                    "nature": getattr(d, "nature", ""), "finding": getattr(d, "finding", "") or "（见争议记录）",
                    "suggest": getattr(d, "suggest", ""), "sentences": got, "draft": "" if got else S._norm(MARKER_RE.sub("", draft)),
                    "unread": unread, "can_overrule": unread_ok or not unread, "decision": "", "reason": "", "outcome": "", "by": "", "at": ""})
    _save(out, [x for x in _load(out) if x["module"] != module] + new)


def overruled(x: dict) -> bool:
    return bool(x.get("decision") == OVERRULE and str(x.get("reason") or "").strip() and x.get("can_overrule", True))


def text_changed(x: dict, text: str) -> bool:
    """意见点名的原句是否已经改过（有一句不在了就算）；没点名句子的，看整稿变没变。"""
    now = S._norm(MARKER_RE.sub("", text))
    if x.get("sentences"):
        return any(S._norm(s) not in now for s in x["sentences"])
    return now != x.get("draft", "")


def open_items(out, module: str, changed) -> list[dict]:
    """还没处理的条目，各带 `why_open`。`changed(条目)`：对应的内容改过没有。"""
    left = []
    for x in _load(out):
        if x["module"] != module or overruled(x) or changed(x):
            continue
        if x.get("decision") == OVERRULE:
            why = ("这一行读不进去，不能靠写理由放行，要改好或删掉" if not x.get("can_overrule", True)
                   else f"写了「{OVERRULE}」但没写理由")
        else:
            why = "原句还在，也没有写明理由"
        left.append({**x, "why_open": why})
    return left


def describe(items: list[dict], where: str) -> str:
    """停下时给人看的原话。`where`：要改哪个文件。"""
    rows = []
    for i, x in enumerate(items, 1):
        rows += [f"{i}. {x['item']}（{x['module']}{'，' + x['nature'] if x.get('nature') else ''}）—— {x['why_open']}",
                 f"   审核意见：{x['finding']}"]
        if x.get("suggest"):
            rows.append(f"   建议：{x['suggest']}")
        rows += [f"   原句：{s}" for s in x.get("sentences") or []]
        if x.get("unread") and x.get("can_overrule"):
            rows.append(f"   怎么处理：把这一行按能读的写法补进 {where}；不需要这一行，就在 {FILE} 里把这一条的 decision "
                        f"写成「{OVERRULE}」、reason 写明为什么不要")
            continue
        rows.append(f"   怎么处理：{x.get('how') or f'改 {where} 里这一处'}" + (
            f"；或在 {FILE} 里把这一条的 decision 写成「{OVERRULE}」、reason 写明理由" if x.get("can_overrule", True)
            else "（改成能读的写法，或删掉这一行）"))
    return "\n".join(rows)


def strip_overruled(out, module: str, path) -> None:
    """已写明理由判定不成立的条目：把稿子里对应的「待人工裁决」标记删掉（只删标记，不动正文）。
    锚点不含类别，同一条目的两条意见共用一种标记：都写了理由才删。"""
    path = Path(path)
    if not path.exists():
        return
    text = new = path.read_text(encoding="utf-8")
    mine = [x for x in _load(out) if x["module"] == module]
    for anchor in {x["anchor"] for x in mine} - {x["anchor"] for x in mine if not overruled(x)}:
        new = new.replace(MARKER.format(module=module, anchor=anchor), "")
    if new != text:
        path.write_text(new, encoding="utf-8")


def stamp(out, module: str, who: str) -> None:
    """签字通过：给还没盖章的条目记下结果、签字人与时间。"""
    items = _load(out)
    todo = [x for x in items if x["module"] == module and not x.get("outcome")]
    for x in todo:
        x["outcome"] = OVERRULE if overruled(x) else EDITED
        x["by"] = x.get("by") or who.strip()
        x["at"] = x.get("at") or datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    if todo:
        _save(out, items)


def lines(out) -> list[str]:
    """已处理的条目，列给后面各步签字的人看。"""
    rows = []
    for x in _load(out):
        if not (overruled(x) or x.get("outcome")):
            continue
        who = f"（{x['by']}，{x['at'][:10]}）" if x.get("by") else ""
        rows.append(f"- {x['item']}（{x['module']}）：" + (
            f"判定审核意见不成立{who}。理由：{x['reason'].strip()}" if overruled(x) else f"已改{who}") + f"　审核意见：{x['finding']}")
    return rows
