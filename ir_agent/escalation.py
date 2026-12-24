"""三轮后仍致命的升级流程与争议记录（spec 5.4、5.5）。

亲改（`judge`）→ 第二审核者（`judge2`，新提示词、不带前序对话）→ 合成。
未解决的条目**从不删句**：保留撰写者第 3 轮的句子，加标记 `【待人工裁决：…】`，
并写入 `争议记录_<模块>.md` 交人工。

返回的 `Disputes` 是 `list[Dispute]` 的子类，另带 `record`（每个升级条目的亲改补丁、
第二审核者的那一行、最终判定），供 `review_loop` 写进 `*_loop.json` 的 `escalation`。
"""
from __future__ import annotations

import re
import string
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from ir_agent import methodology_review as MR
from ir_agent import review_loop as RL
from ir_agent import review_prompts as RP
from ir_agent import sentences as S
from ir_agent.methodology_review import JUDGE_TRIES, Verdict

MARKER = "【待人工裁决：争议记录_{module}.md#{anchor}】"
MARKER_RE = re.compile(r"【待人工裁决：[^】]*】")

UNANSWERED = "（第二审核者未作答）"
RESOLVED, DISMISSED, STILL_FATAL, UNDECIDED = "已解决", "不成立", "仍致命", "未定论"
FINAL_RESOLVED = "已解决（采用亲改稿）"
FINAL_DISMISSED = "不成立（保留撰写者稿，撤销致命）"
FINAL_FATAL = "仍致命（交人工）"
# 第二审核者补问后仍认不出（2026-12-13 D4）：不是「仍致命」，是没有结论 —— 同样交人工，但如实标注
FINAL_UNDECIDED = "未定论（第二审核者的回答未能识别，交人工）"


@dataclass
class Dispute:
    kind: str
    item: str
    sentences: tuple = ()
    history: list = field(default_factory=list)
    self_edit: str = ""
    second: str = ""
    anchor: str = ""
    finding: str = ""            # 意见原文（停下时原样给人看）
    suggest: str = ""            # 审核者的建议（只进 审核裁决.json，不进 *_loop.json）
    nature: str = ""             # 事实 / 看法 / 空
    unread: bool = False         # 格式行读不进去：只能改或删，不能靠写理由放行


class Disputes(list):
    """交人工的条目；`record` 为全部升级条目的记录（含已解决、不成立的）。"""
    record: dict

    def __init__(self, items=(), record=None):
        super().__init__(items)
        self.record = record if record is not None else {}


@dataclass
class _Item:
    kind: str
    subject: str
    sentences: tuple
    new: bool
    verdicts: list
    code: bool                   # 全是代码核出的问题：复核者无权撤销

    @property
    def key(self) -> tuple:
        return (self.kind, self.subject)

    @property
    def label(self) -> str:
        return f"[{self.kind}] {self.subject}"


def anchor_of(item: str) -> str:
    keep = [ch for ch in item
            if unicodedata.category(ch)[0] not in "PZC" and ch not in string.punctuation]
    return "".join(keep) or "条目"


def _group(fatal: list) -> list[_Item]:
    by: dict = {}
    for v in fatal:
        by.setdefault((v.kind, v.subject), []).append(v)
    out = []
    for (k, s), vs in by.items():
        sents = tuple(sorted({n for v in vs for n in v.sentences}))
        out.append(_Item(k, s, sents, any(v.new for v in vs), vs,
                         all(v.origin == "code" for v in vs)))
    return out


# ---------- 历史 ----------

def _history(item: _Item, rounds: list) -> list[str]:
    out = []
    for r in rounds:
        vs = [v for v in (list(r.review.verdicts) if r.review else []) + list(r.code)
              if (v.kind, v.subject) == item.key]
        sents = tuple(sorted({n for v in vs for n in v.sentences})) or item.sentences
        split = S.split(r.draft)
        orig = "；".join(f"S{n}：{split[n - 1].text}" for n in sents if 1 <= n <= len(split)) or "（无）"
        judged = "；".join(v.line() for v in vs if v.origin != "code") or "（无）"
        code_vs = [v for v in r.code if (v.kind, v.subject) == item.key
                   or set(v.sentences) & set(sents)]
        code = "；".join(v.line() for v in code_vs) or "（无）"
        if r.n > 1 and (r.patches or r.rejected):
            patch = r.raw.strip().replace("\n", " ｜ ")
        else:
            patch = "（全稿）" if r.n == 1 else "（无补丁）"
        out.append(f"第{r.n}轮　涉及句：{orig}　审核：{judged}　撰写者补丁：{patch}　代码：{code}")
    return out


# ---------- 亲改 ----------

_HEAD = re.compile(r"^\[([^\[\]]+)\]\s*(.*)$")


def _match_header(line: str, items: list[_Item]) -> _Item | None:
    text = line.strip().lstrip("-*＊•· ").rstrip()
    iid = MR.item_id(text)
    if iid is not None:                    # 分组头写编号（`R1`、`[R1] [类别] 条目`）
        rest = MR._ID.sub("", text, count=1).strip()
        if not 1 <= iid <= len(items) or rest.rstrip("：:") and _match_header(rest, items) is not items[iid - 1]:
            return None
        return items[iid - 1]
    m = _HEAD.match(text)
    if not m or re.fullmatch(r"S\d+", m.group(1)):
        return None
    head, rest = m.group(1).strip(), m.group(2).strip().rstrip("：:").strip()
    if rest:
        by_len = sorted(items, key=lambda i: len(i.subject), reverse=True)
        for it in items:                       # 先精确，再最长前缀
            if it.kind == head and it.subject == rest:
                return it
        for it in by_len:
            if it.kind == head and rest.startswith(it.subject):
                return it
        # 规整全名、唯一短名：与审核者、第二审核者同一个匹配函数，只在同类条目里认（终审 I2：
        # 判断项的 [取值] 与 [依据] 常是同一条目名，不核类别会把补丁归错组）
        same = [it for it in items if it.kind == head]
        hit = MR.match_item(rest + "：", [it.subject for it in same], head)
        return next((it for it in same if it.subject == hit[0]), None) if hit else None
    same = [it for it in items if it.subject == head]
    return same[0] if len(same) == 1 else None   # 同名跨类别（[取值] 与 [依据]）不猜（审查 3.10）


def _split_groups(raw: str, items: list[_Item]) -> tuple[dict, list[str]]:
    """{item.key: [补丁行…]}，以及无法归组的问题。"""
    groups: dict = {}
    order: list = []
    cur = None
    problems: list[str] = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        bare = line.strip().lstrip("-*＊•· ")
        if MR.item_id(bare) is not None and not re.match(
                r"\[?R\d+\]?[*＊]*[ \t]*[：:]?[*＊]*[ \t]*(?:\[[^\[\]]+\][^：:]*)?[：:]?[*＊]*$", bare):
            pass                               # 编号后面还有内容（不是分组头），按普通行处理
        elif MR.item_id(bare) is not None:
            it = _match_header(line, items)
            if it is None:
                cur = None
                problems.append(f"无法对应条目的分组：{line.strip()}")
                continue
            cur = it.key
            groups.setdefault(cur, [])
            if cur not in order:
                order.append(cur)
            continue
        if _HEAD.match(bare):
            it = _match_header(line, items)
            hm = _HEAD.match(line.strip().lstrip("-*＊•· "))
            if it is not None:
                cur = it.key
                groups.setdefault(cur, [])
                if cur not in order:
                    order.append(cur)
                continue
            if not re.fullmatch(r"S\d+", hm.group(1).strip()):
                cur = None
                problems.append(f"无法对应条目的分组：{line.strip()}")
                continue
        if cur is None:
            problems.append(f"不属于任何条目分组的行：{line.strip()}")
        else:
            groups[cur].append(line.strip())
    return {k: groups[k] for k in order}, problems


def _self_edit_prompt(stage, draft: str, items: list[_Item]) -> str:
    lines = []
    for i, it in enumerate(items, 1):
        sent = ("涉及句：" + ",".join(f"S{n}" for n in it.sentences)) if it.sentences else "涉及句：新增"
        lines.append(f"- [R{i}] {it.label}（{sent}）")
        lines += [f"    {v.line()}" for v in it.verdicts]
    return (f"{RP.SELF_EDIT}\n{RP.REVIEW_NOTE}\n**当前稿（已编句号）**\n{S.numbered(draft)}\n\n"
            f"**升级条目**\n" + "\n".join(lines) + "\n")


def _self_edit(judge, stage, draft: str, items: list[_Item]):
    """返回 ({key: (补丁列表, 原文)}, 组顺序, {key: 原文})。补丁不合法时重答一次。"""
    base = _self_edit_prompt(stage, draft, items)
    prompt = base
    by_key = {it.key: it for it in items}
    for attempt in range(2):
        raw = judge(prompt)
        groups, problems = _split_groups(S.strip_labels(raw), items)
        valid: dict = {}
        texts: dict = {}
        for key, lines in groups.items():
            text = "\n".join(lines)
            texts[key] = text
            patches, bad = S.parse_patches(text)
            it = by_key[key]
            ap = S.apply(draft, patches, named=set(it.sentences), allow_append=it.new)
            errs = list(bad) + list(ap.rejected)
            if not patches and not bad:
                errs.append("没有可识别的补丁")
            if errs:
                problems += [f"{it.label}：{e}" for e in errs]
            else:
                valid[key] = patches
        if not problems or attempt == 1:
            return valid, texts
        prompt = (f"{base}\n---\n**上一次的补丁不合法**：\n" + "\n".join(f"- {p}" for p in problems)
                  + "\n请重新输出全部条目的补丁。\n")
    return valid, texts


# ---------- 第二审核者 ----------

_SECOND = re.compile(r"^[：:]?\s*原判定\s*(不成立|成立)\s*修改稿\s*(已解决|仍致命|—+|-+)\s*(.*)$")


def _second_lines(raw: str, items: list[tuple[str, str]]) -> dict:
    """{(类别, 条目): ((原判定, 修改稿, 理由), 原行)}。认编号（`R2：…`）或条目名（`[类别] 条目：…`，
    与审核者同一个匹配函数：规整全名、唯一短名都认）；编号与条目名不符的行不认。"""
    got: dict = {}
    for line in raw.splitlines():
        text = line.strip().lstrip("-*＊•· ").strip()
        iid = MR.item_id(text)
        if iid is not None:
            if not 1 <= iid <= len(items):
                continue
            key = items[iid - 1]
            rest = MR._ID.sub("", text, count=1)
            if (m := _HEAD.match(rest)) and not re.fullmatch(r"S\d+", m.group(1)):
                hit = MR.match_item(m.group(2), [s for k, s in items if k == m.group(1)], m.group(1))
                if hit is None or (m.group(1), hit[0]) != key:
                    continue
                rest = m.group(2)[hit[1]:]
        else:
            m = _HEAD.match(text)
            if not m:
                continue
            hit = MR.match_item(m.group(2), [s for k, s in items if k == m.group(1)], m.group(1))
            if hit is None:
                continue
            key, rest = (m.group(1), hit[0]), m.group(2)[hit[1]:]
        sm = _SECOND.match(rest.lstrip())
        if sm and key not in got:
            got[key] = ((sm.group(1), sm.group(2), sm.group(3).strip()), text)
    return got


def parse_second(raw: str, items: list[tuple[str, str]]) -> dict:
    """{(类别, 条目): (原判定, 修改稿, 理由)}；没答到（或认不出）的条目不出现。"""
    return {k: v[0] for k, v in _second_lines(raw, items).items()}


def _second_review(judge2, stage, edited: str, items: list[_Item], histories: dict,
                   code_lines: list[str]) -> tuple[dict, dict]:
    expected = [it.key for it in items]
    listing = "\n".join(f"- [R{i}] [{k}] {s}" for i, (k, s) in enumerate(expected, 1))
    hist = "\n\n".join(f"**{it.label}**\n" + "\n".join(histories[it.key]) for it in items)
    code = "\n".join(f"- {x}" for x in code_lines) or "（亲改后代码核对没有发现问题）"
    base = (f"{RP.SECOND_REVIEW}\n{stage.materials}\n\n"
            f"**必须逐条作答的条目**\n{listing}\n\n"
            f"**最终稿（含亲改，已编句号）**\n{S.numbered(edited)}\n\n"
            f"**每个升级条目的完整记录**\n{hist}\n\n"
            f"**仍存在的代码核出问题**\n{code}\n")
    prompt = base
    got: dict = {}
    lines: dict = {}
    for _ in range(JUDGE_TRIES):
        raw = judge2(prompt)
        for k, (v, line) in _second_lines(raw, expected).items():
            got.setdefault(k, v)
            lines.setdefault(k, line)
        missing = [e for e in expected if e not in got]
        if not missing:
            break
        prompt = (f"{base}\n---\n**上一次回答不完整**：以下条目没有按格式作答："
                  + "、".join(f"[{k}] {s}" for k, s in missing)
                  + "\n请补全后重新输出全部条目。\n")
    return got, lines


# ---------- 主流程 ----------

def _read(stage, text: str):
    try:
        return stage.read(text)
    except RL.Unreadable:
        return None


def _code_all(stage, text: str) -> list:
    """代码核出的全部问题（致命与事实）；稿子读不出时为空。"""
    view = _read(stage, text)
    return [] if view is None else list(stage.code_issues(text, view)) + RL.unread_verdicts(stage, text)


def _code_issues(stage, text: str) -> list:
    return [v for v in _code_all(stage, text) if v.level == "致命"]


def _map(sents, o2n: dict) -> tuple:
    return tuple(sorted({j for n in sents for j in o2n.get(n, [])}))


def _finish(disputes: list, record: dict) -> Disputes:
    seen: dict = {}
    for d in disputes:
        base = anchor_of(d.item)
        seen[base] = seen.get(base, 0) + 1
        d.anchor = base if seen[base] == 1 else f"{base}-{seen[base]}"
    return Disputes(disputes, record)


def escalate(judge, judge2, stage, rounds: list, draft: str, fatal: list):
    """返回 (合成后的最终稿, 交人工条目)。"""
    items = [it for it in _group([v for v in fatal
                                  if not (v.origin == "code" and v.subject == RL.FORMAT)])]
    record: dict = {}
    disputes: list = []
    direct = [it for it in items if not it.sentences and not it.new]
    work = [it for it in items if it.sentences or it.new]
    for it in direct:
        hist = _history(it, rounds)
        record[it.label] = {"self_edit": "", "second": "", "final": FINAL_FATAL,
                            "note": "没有句号，无法亲改与复核，直接交人工"}
        disputes.append(Dispute(it.kind, it.subject, (), hist, "", ""))
    if not work:
        return draft, _finish(disputes, record)

    histories = {it.key: _history(it, rounds) for it in work}
    valid, texts = _self_edit(judge, stage, draft, work)
    order = [it for it in work if it.key in valid]
    all_patches = [p for it in order for p in valid[it.key]]
    named_all = {n for it in order for n in it.sentences}
    edited = S.apply(draft, all_patches, named=named_all,
                     allow_append=any(it.new for it in order)).text if order else draft
    # 亲改稿上的代码发现全给第二审核者看，事实也在内（终审 I3）；「无权撤销」只针对致命
    edited_all = _code_all(stage, edited)
    remaining = [v for v in edited_all if v.level == "致命"]
    got, lines = _second_review(judge2, stage, edited, work, histories,
                                [v.line() for v in edited_all])
    rem_keys = {(v.kind, v.subject) for v in remaining}

    resolved, still, verdict_of = [], [], {}
    for it in work:
        first, second, _why = got.get(it.key, ("", "", ""))
        if it.code and it.key in rem_keys:
            res = STILL_FATAL                      # R4：复核者无权撤销
        elif it.key not in got:
            res = UNDECIDED                        # R5：补问后仍认不出 → 未定论，交人工
        elif first == DISMISSED:
            res = DISMISSED
        elif second == RESOLVED and it.key in valid:
            res = RESOLVED
        else:
            res = STILL_FATAL                      # 成立 + 仍致命，或没有可用的亲改稿
        verdict_of[it.key] = res
        (resolved if res == RESOLVED else still if res in (STILL_FATAL, UNDECIDED) else []).append(it)

    res_patches = [p for it in resolved for p in valid[it.key]]
    res_named = {n for it in resolved for n in it.sentences}
    ap = S.apply(draft, res_patches, named=res_named, allow_append=any(it.new for it in resolved))
    final = ap.text

    notes: dict = {}
    touch: dict = {}
    for it in resolved:
        for p in valid[it.key]:
            if p.target is not None and p.op in ("改", "删"):
                touch.setdefault(p.target, [])
                if it.key not in touch[p.target]:
                    touch[p.target].append(it.key)
    for n, keys in sorted(touch.items()):
        if len(keys) > 1:
            msg = (f"S{n} 被多个已解决条目改动，取最后一组「[{keys[-1][0]}] {keys[-1][1]}」；"
                   "覆盖了：" + "、".join(f"[{k}] {s}" for k, s in keys[:-1]))
            for k in keys:
                notes.setdefault(k, []).append(msg)

    for it in work:
        res = verdict_of[it.key]
        final_txt = {RESOLVED: FINAL_RESOLVED, DISMISSED: FINAL_DISMISSED,
                     STILL_FATAL: FINAL_FATAL, UNDECIDED: FINAL_UNDECIDED}[res]
        entry = {"self_edit": texts.get(it.key, ""), "second": lines.get(it.key, UNANSWERED),
                 "final": final_txt}
        if notes.get(it.key):
            entry["note"] = "；".join(notes[it.key])
        record[it.label] = entry
    for it in still:
        hist = list(histories[it.key]) + [f"注：{m}" for m in notes.get(it.key, [])]
        disputes.append(Dispute(it.kind, it.subject, _map(it.sentences, ap.old_to_new), hist,
                                texts.get(it.key, ""), lines.get(it.key, UNANSWERED)))

    # 合成后重跑代码核对：新出现的、或回到撰写者版本后仍存在的致命项，直接交人工。
    # 亲改新引入的代码事实（撰写者第 3 轮稿上没有）无人表态过，同样交人工（终审 I3）
    by_item = {(d.kind, d.item): d for d in disputes}
    new_code: dict = {}
    old_facts = {v.why for v in _code_all(stage, draft) if v.level == RL.FACT}
    fact_keys: set = set()
    for v in _code_all(stage, final):
        if v.level == RL.FACT:
            if v.why in old_facts:
                continue
            fact_keys.add((v.kind, v.subject))
        elif v.level != "致命":
            continue
        new_code.setdefault((v.kind, v.subject), []).append(v)
    for key, vs in new_code.items():
        sents = tuple(sorted({n for v in vs for n in v.sentences}))
        line = "；".join(v.line() for v in vs)
        if key in by_item:
            d = by_item[key]
            d.sentences = tuple(sorted(set(d.sentences) | set(sents)))
            d.history.append(f"合成后代码核对：{line}")
        elif (esc := next((it for it in work if it.key == key), None)) is not None:
            # 复核判不成立，但回到撰写者版本后代码核对仍不过：沿用已有记录
            d = Dispute(key[0], key[1], sents,
                        list(histories[key]) + [f"合成后代码核对：{line}"],
                        texts.get(key, ""), lines.get(key, UNANSWERED))
            disputes.append(d)
            record[esc.label].update({"final": FINAL_FATAL,
                                      "note": "复核判不成立，但合成后代码核对仍不过"})
        else:
            d = Dispute(key[0], key[1], sents, [f"合成后代码核对：{line}"], "", "")
            disputes.append(d)
            record[f"[{key[0]}] {key[1]}"] = {
                "self_edit": "", "second": "", "final": FINAL_FATAL,
                "note": ("合成后新出现的代码事实（亲改引入，审核者未表态）" if key in fact_keys
                         else "合成后新出现的代码致命项")}
    return final, _finish(disputes, record)


# ---------- 标记与记录 ----------

def mark(draft: str, disputes: list, module: str) -> str:
    """在每个争议句末尾加标记；没有句号的争议，标记加在全稿末尾。"""
    sents = S.split(draft)
    add: dict = {}
    for d in disputes:
        m = MARKER.format(module=module, anchor=d.anchor)
        idx = [n for n in d.sentences if 1 <= n <= len(sents)]
        add.setdefault(max(idx) if idx else len(sents), []).append(m)
    if not sents:
        return "".join(add.get(0, []))
    return "".join(s.text + "".join(add.get(k, [])) + s.sep for k, s in enumerate(sents, 1))


_ROUNDS = {1: "一", 2: "两", 3: "三"}      # 撰写者改了几轮之后才升级（终审后的改稿只有一轮）


def disclosure_lines(record: dict, rounds: int = 3) -> list[str]:
    """升级把致命项解决了、稿子判过之后，给签字人看的一节（判断项清单、drivers.md、各轮记录共用）：
    哪些条目是审核者亲改解决的、哪些是第二审核者判不成立撤销的。"""
    items = [(k, v) for k, v in (record or {}).items() if isinstance(v, dict)]
    if not items:
        return []
    n = _ROUNDS[rounds]
    lines = [f"## 升级处理（{n}轮后仍致命，经审核者亲改与第二审核者复核）", "",
             f"下列条目撰写者{n}轮未能解决。**审核者改写了稿子里的句子**（亲改）或经第二审核者"
             "判定原致命意见不成立；签字前请核对：", ""]
    for label, e in items:
        lines.append(f"- {label}：{e.get('final', '')}")
        if e.get("self_edit"):
            lines.append("  - 审核者亲改：" + str(e["self_edit"]).strip().replace("\n", " ｜ "))
        if e.get("second"):
            lines.append("  - 第二审核者：" + str(e["second"]).strip())
        if e.get("note"):
            lines.append("  - 备注：" + str(e["note"]))
    for k, v in (record or {}).items():
        if not isinstance(v, dict):
            lines.append(f"- {k}：{v}")
    lines.append("")
    return lines


def settle(res, record: dict):
    """升级无争议（致命项都解决了）之后，审核结果要反映最终状态：**只有记录里明确「已解决」
    或「不成立」的条目**，才把第 3 轮的致命项改判为「提醒」并写明去向。没有记录条目的致命项
    原样保留（不撒谎说「终稿已核对」）；亲改稿读不出、退回第 3 稿时（记录里有「合成稿读不出」），
    什么都不改判 —— 致命项还在稿里（R4）。

    例外：升级前轮次里被拒的补丁（`补丁格式`，代码致命）本来就没进稿，终稿由升级重新合成并
    核对过，照事实改判并如实注明。**不改审核者的原话**，只改级别并在理由前加说明。"""
    import dataclasses

    unreadable = "合成稿读不出" in (record or {})
    out = []
    for v in res.verdicts:
        if v.level != "致命" or unreadable:
            out.append(v)
            continue
        e = (record or {}).get(f"[{v.kind}] {v.subject}")
        final = e.get("final", "") if isinstance(e, dict) else ""
        if final == FINAL_RESOLVED:
            note = "（升级后已解决：审核者亲改，第二审核者复核通过）"
        elif final == FINAL_DISMISSED:
            note = "（升级后不成立：第二审核者撤销致命）"
        elif v.origin == "code" and v.subject == RL.FORMAT:
            note = "（补丁格式问题：被拒的补丁没有进稿，终稿由升级重新合成并核对）"
        else:
            out.append(v)
            continue
        out.append(dataclasses.replace(v, level="提醒", why=f"{note}{v.why}"))
    return dataclasses.replace(res, verdicts=out, escalation=dict(record or {}))


# 定性模块（宏观/战略/产业链）的处理办法；与 run_brief 拒签消息说的是同一做法。
HOWTO_QUAL = "改掉原句，或在 审核裁决.json 里写明理由（标记由代码删），再重跑 --analyse（不调模型）刷新门①清单；修改并签名即为确认。"


def write_record(out: Path, module: str, disputes: list, *, howto: str, render=None, rounds: int = 3) -> Path:
    """`howto`：记录页脚的处理办法 —— 各模块不同，要与该模块的停下 / 拒签消息说同一件事。

    `render`（text → text）：人读前的渲染，如把资料编号换回标题（spec 2026-12-06）。程序读回本文件只认
    标题行 `## [类别] 条目　#锚点`、「请选择」勾选，二者都不依赖编号；锚点由条目原文算出、与稿子里
    的标记一致，渲染改不到它（锚点已去掉标点，没有编号括号）。结构化记录（`*_loop.json`）保留原文。"""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"争议记录_{module}.md"
    parts = [f"# 争议记录：{module}\n",
             f"以下条目经「撰写者{_ROUNDS[rounds]}轮 → 审核者亲改 → 第二审核者复核」仍未解决，交人工裁决。"
             f"稿子里对应句子保留撰写者第 {rounds} 轮的版本，并加了标记。\n"]
    for d in disputes:
        sent = "、".join(f"S{n}" for n in d.sentences) or "（无句号，标记在全稿末尾）"
        parts.append(f"## [{d.kind}] {d.item}　#{d.anchor}\n")
        parts.append(f"- 条目与类别：[{d.kind}] {d.item}")
        parts.append(f"- 争议句（终稿句号）：{sent}")
        parts.append("\n### 每轮记录（涉及句原文、审核理由与建议、撰写者补丁、代码核对）\n")
        parts += [f"- {h}" for h in d.history] or ["- （无）"]
        parts.append("\n### 审核者亲改稿\n")
        parts.append(d.self_edit.strip() or "（审核者未给出可用的亲改稿）")
        parts.append("\n### 第二审核者意见\n")
        parts.append(d.second.strip() or "（无）")
        parts.append("")
    parts.append("## 请选择\n")
    parts += ["- [ ] 采用撰写者稿", "- [ ] 采用审核者亲改稿", "- [ ] 自行修改",
              "", howto, ""]
    text = "\n".join(parts)
    from ir_agent.numcheck import strip_number_tags          # 人读：数字标签无条件去掉（spec 2026-12-07）
    path.write_text(strip_number_tags(render(text) if render is not None else text), encoding="utf-8")
    return path


def unresolved(paths: list) -> list[str]:
    out: list[str] = []
    for p in paths:
        p = Path(p)
        if p.is_file():
            out += MARKER_RE.findall(p.read_text(encoding="utf-8"))
    return out
