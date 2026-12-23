"""统一审核循环（spec 5.3、5.6a）：撰写者写稿，代码核对、审核者判断，第 2、3 轮只按句补丁。

循环规则（测试逐条覆盖）：
1. 第 1 轮：撰写者出全稿（`start_draft` 给出时跳过撰写者，直接进入代码核对 → 审核）。
2. 第 2、3 轮：给撰写者的提示词 = 第 1 轮提示词 + `numbered(当前稿)` + 上一轮反馈（审核致命项
   与代码致命项都带句号，另有提醒与待采集）。撰写者输出补丁；`named` = 上一轮所有非「通过」
   条目（任一级别、审核者与代码）句号之并，`allow_append` = 任一非通过条目 `new`。整稿重写与
   格式重试仍只看致命项（`prev_fatal`）。
3. 被拒的补丁（越界、格式行不完整、解析不了、没有可识别的补丁）一律不进稿，原句保留，记
   `Verdict(kind="代码", subject="补丁未生效", level="提醒", origin="code")`，不带句号（不扩大下一轮
   点名），不算致命，进审核结论与门清单（2026-12-13 D3：一条补丁写错只作废它自己，不多耗一轮）。
   原来的致命项若还在，审核者下一轮照样点名。都不额外调用模型。
4. `read` 抛 `Unreadable`：本轮记为一轮，代码致命项写「无法读数：<原因>」，**不调用审核者**；
   下一轮提示词附 `FULL_REDRAFT`，撰写者的输出整体作为新稿（唯一允许整稿重写的情形）。
5. 审核者看到 `numbered(稿)`；第 2 轮起附 `REVIEW_ROUND2`、上一轮结论和 `before_after`。
6. 每轮通过的条件：审核致命项和代码致命项都为零。
7. 审核者答不全：补问到第 `JUDGE_TRIES` 次时，缺的条目记「未作答」（不算通过、不触发下一轮、进门清单），
   缺理由/建议/句号的照收（2026-12-13 D4）；一条清单条目都没认出才抛 `AR.ReviewStop`。
   `start_fatal`（与 `start_draft` 同给）：正文已存在、致命项由调用方给出（辩论回写）——第 1 轮撰写者
   直接按这些致命项出补丁，之后与其余轮相同。
8. `max_rounds` 轮后仍有致命项：升级（`_escalate` → `escalation.escalate`），`escalated=True`。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from typing import Any, Callable

from ir_agent import assume_review as AR
from ir_agent import methodology_review as MR
from ir_agent import review_prompts as RP
from ir_agent import sentences as S
from ir_agent import shared
from ir_agent.methodology_review import ReviewIncomplete, ReviewResult, Verdict

JUDGE_TRIES = MR.JUDGE_TRIES
MAX_ROUNDS = 3
FORMAT = "补丁格式"
OUT_OF_SCOPE = PATCH_VOID = "补丁未生效"
# 代码事实（2026-12-13 C 类）：代码核出、但不由代码判的问题。循环把每句一条事实转成审核者
# 必须表态的条目 `[数字] S{k}`；「事实」本身不计致命、不进审核结论。
FACT, FACT_KIND = MR.FACT_LEVEL, "数字"
_OUT_OF_SCOPE_ENDS = ("未被点名", "本轮未获新增许可")


class Unreadable(Exception):
    """`read()` 读不出稿子；`str(e)` 是原因。"""


@dataclass
class Stage:
    name: str
    prompt: str
    read: Callable[[str], Any]
    facts: Callable[[Any], list]
    checklist: Callable[[Any], list]
    code_issues: Callable[[str, Any], list]
    rules: str
    kinds: tuple
    materials: str
    catalog: str = ""
    hay: str = ""
    extra_kinds: tuple = ("代码",)
    # 撰写者改完稿、读数之前的逐轮检查：`round_check(改前稿, 改后稿, 本轮点名句号) -> [Verdict]`
    # （补丁轮的点名句号是 `named`，整稿重写轮是空集），结果并入本轮代码致命项。
    # 辩论回写的「删句数不得超过点名句数」守卫用它（spec 5.6）；第 1 轮出全稿时不调用。
    round_check: Callable[[str, str, set], list] | None = None
    # 读一行、返回读数说明：给了它，读不进去的格式行就是代码致命（第二批第 7 项）
    unread: Callable[[str], list] | None = None
    # 撰写者与审核者都逐字拿到的**资料**段（不含任务指令、输出格式），供 `shared` 复用缓存
    shared: tuple = ()


@dataclass
class LoopRound:
    n: int
    raw: str
    draft: str
    patches: list = field(default_factory=list)
    rejected: list = field(default_factory=list)
    code: list = field(default_factory=list)
    review: ReviewResult | None = None
    incomplete: str = ""
    attempts: list = field(default_factory=list)   # 审核者每次作答：(原文, 不完整的原因；完整则为空串)


@dataclass
class LoopResult:
    view: Any
    draft: str
    review: ReviewResult
    rounds: list = field(default_factory=list)
    disputes: list = field(default_factory=list)
    escalated: bool = False
    escalation: dict = field(default_factory=dict)


def _escalate(judge, judge2, stage, rounds, draft, fatal):
    from ir_agent import escalation
    return escalation.escalate(judge, judge2, stage, rounds, draft, fatal)


def _code_v(subject: str, why: str) -> Verdict:
    return Verdict("代码", subject, "致命", why, origin="code")


RULES_VERSION = 2            # 写进 *_loop.json：2 = 意见分事实/看法、读不进去的行要改好；旧存档没有，照旧放行
UNREAD = "没读进来"
_UNREAD_RE = re.compile(r"没读进来|读不出")


def unread_verdicts(stage: Stage, draft: str) -> list:
    """格式行读不进去（字段不够、用词不在规定范围）→ 代码致命，写明第几行、原文、原因、可接受的写法。

    逐行交给模块自己的解析器：与正式读数同一套规则，人改完再读也走这里。"""
    from ir_agent import lineparse

    if stage.unread is None:
        return []
    out, first, buf = [], 0, ""
    sents = S.split(draft)
    for k, sent in enumerate(sents, 1):
        first = first or k
        buf += sent.text + sent.sep
        if "\n" not in sent.sep and k < len(sents):
            continue
        k0, first = first, 0
        line, buf = buf.strip("\n"), ""
        text = re.sub(r"。+\s*$", "", line.strip())
        head = lineparse.row_head(text)
        if head is None:
            continue
        for why in [str(n) for n in stage.unread(text) if _UNREAD_RE.search(str(n))][:1]:
            no = draft[:draft.find(line)].count("\n") + 1
            fmt = lineparse.FORMATS.get(head, "")
            out.append(Verdict("代码", f"S{k0} {UNREAD}", "致命", f"第 {no} 行没读进来：「{text}」。原因：{why}",
                               suggest="整行改成能读的写法" + (f"：`{fmt}`" if fmt else "") + "；不需要这一行就删掉",
                               sentences=(k0,), origin="code"))
    return out


_KEEP = re.compile(r"^\s*[-*•·]?\s*`?不改\s*\[?S(\d+)\]?\s*[:：]\s*(.+?)`?\s*$")


def split_replies(raw: str) -> tuple[str, dict]:
    """补丁里「不改 S12: 理由」的行 → (其余补丁, {句号: 理由})。"""
    rest, got = [], {}
    for line in raw.splitlines():
        if (m := _KEEP.match(line)):
            got[int(m.group(1))] = m.group(2).strip()
        else:
            rest.append(line)
    return "\n".join(rest), got


def with_adopted(verdicts: list, draft: str, replies: dict) -> list:
    """给没改的意见补上「现在采用的写法」与「不改的理由」，签字的人对着看。"""
    sents = S.split(draft)
    out = []
    for v in verdicts:
        if v.level == "提醒" and v.nature:
            ks = [n for n in v.sentences if 1 <= n <= len(sents)]
            v = replace(v, adopted=" ".join(sents[n - 1].text.strip() for n in ks),
                        reply="；".join(dict.fromkeys(replies[n] for n in ks if n in replies)))
        out.append(v)
    return out


def _outcome(verdicts: list) -> list:
    """进审核结论（模块总结、门清单、提醒计数）的条目。「补丁未生效」也进 —— 签名的人要看到
    哪些改动没落下（2026-12-13 D3）。"""
    return list(verdicts)


def _reject_v(why: str) -> Verdict:
    """被拒补丁 → 代码提醒「补丁未生效」：补丁没进稿，原句保留（2026-12-13 D3）。"""
    hint = "只能改审核者点名的句子，" if why.endswith(_OUT_OF_SCOPE_ENDS) else ""
    return Verdict("代码", PATCH_VOID, "提醒", f"{why} —— {hint}原句保留", origin="code")


def _feedback(n: int, verdicts: list, seeded: bool = False, named=frozenset()) -> str:
    fatal = [v for v in verdicts if v.level == "致命"]
    note = [v for v in verdicts if v.level == "提醒"]
    todo = [v for v in verdicts if v.level == "待采集"]
    head = ("**待落实的致命项（来自调用方，如辩论裁决）**：以下必须修改（每条带句号与理由）："
            if seeded else
            f"**上一轮审核结果（第 {n} 轮）**：以下为致命项，必须修改"
            "（每条带句号与审核者的修改建议）：")
    lines = [head]
    lines += [f"- {v.line()}" for v in fatal]
    if note:
        lines += ["以下为提醒（可改可不改）："] + [f"- {v.line()}" for v in note]
    if todo:
        lines += ["以下为待采集："] + [f"- {v.line()}" for v in todo]
    if named:
        # 列出具体句号（NVDA-1216：撰写者四个环节 6 次去改未点名的句子，被拒后多耗一轮）
        lines += ["**本轮只能改、删或在其后新增的句子："
                  + "、".join(f"S{k}" for k in sorted(named)) + "**；其余句子的补丁代码会拒绝"]
    return "\n".join(lines)


def _fact_items(facts: list) -> dict:
    """{("数字", "S{k}"): 该句代码事实原文}，按句号首次出现的顺序。"""
    out: dict = {}
    for v in facts:
        for n in v.sentences:
            key = (FACT_KIND, f"S{n}")
            out[key] = f"{out[key]}；{v.why}" if key in out else v.why
    return out


def _recognized(raw: str, expected: list, kinds: tuple) -> dict:
    """一次不完整的回答里已认出的条目结论 {(类别, 条目): Verdict}（不含「未作答」与补充）。"""
    try:
        vs = AR.parse(raw, expected, kinds=kinds, require_sentences=True, ids=True,
                      allow_missing=True)
    except ReviewIncomplete:
        return {}
    keys = set(expected)
    return {(v.kind, v.subject): v for v in vs
            if v.level != MR.UNANSWERED_LEVEL and (v.kind, v.subject) in keys}


def _review(judge, stage: Stage, view, draft: str, facts_txt: str, extra: str,
            ledger, as_of, facts: list = (), tries: int = JUDGE_TRIES) -> ReviewResult:
    fact_of = _fact_items(list(facts))
    expected = list(stage.checklist(view)) + list(fact_of)
    # 编号作答（2026-12-13 D1）：审核者写 `R3：…` 即可，不必照抄条目名
    items = "\n".join(f"- [R{i}] [{k}] {s}" for i, (k, s) in enumerate(expected, 1))
    rules = stage.rules if RP.REVIEW_FORMAT in stage.rules else f"{stage.rules}\n{RP.REVIEW_FORMAT}"
    base = (f"{rules}\n{stage.materials}\n\n"
            f"**必须逐条作答的条目**\n{items}\n\n"
            f"**撰写者交的稿子（已编句号）**\n{S.numbered(draft)}\n\n"
            f"**代码核对出的事实**\n{facts_txt}\n\n"
            f"**账本事实目录**（可引用的占位符）\n{stage.catalog or '（无）'}\n"
            f"{extra}")
    prompt, last, attempts = base, "", []
    kinds = tuple(stage.kinds) + tuple(stage.extra_kinds) + ((FACT_KIND,) if fact_of else ())
    # 前几次已认出的条目结论（终审 I1）：补问时审核者常只答漏掉的条目，最后一次仍漏的从这里补，
    # 不能把第 1 次判的致命记成「未作答」放行。同一条目以较新的回答为准。
    seen: dict = {}
    for attempt in range(tries):
        raw = judge(prompt)
        final = attempt == tries - 1
        try:
            verdicts = AR.parse(raw, expected, kinds=kinds, require_sentences=True, ids=True,
                                allow_missing=final)
        except ReviewIncomplete as e:
            last = str(e)
            attempts.append((raw, last))
            if final and seen:
                verdicts = [seen.get(k) or MR.Verdict(k[0], k[1], MR.UNANSWERED_LEVEL,
                                                      "审核者补问两次仍未作答") for k in expected]
            else:
                seen.update(_recognized(raw, expected, kinds))
                prompt = f"{base}\n---\n**上一次回答不完整**：{last}\n请补全后重新输出全部条目。\n"
                continue
        else:
            attempts.append((raw, ""))
            if final:
                verdicts = [seen.get((v.kind, v.subject), v) if v.level == MR.UNANSWERED_LEVEL
                            else v for v in verdicts]
        verdicts = [replace(v, fact=fact_of[(v.kind, v.subject)]) if (v.kind, v.subject) in fact_of
                    else v for v in verdicts]
        noted = MR.annotate_quotes(verdicts, hay=stage.hay, ledger=ledger, as_of=as_of, draft=draft)
        return ReviewResult(verdicts=MR.grade_facts(noted, hay=stage.hay, ledger=ledger, as_of=as_of, draft=draft),
                            attempts=attempts)
    err = ReviewIncomplete(last)
    err.attempts = attempts
    raise err


def _facts_text(stage: Stage, view, code: list) -> str:
    notes = list(getattr(view, "read_notes", []) or []) + list(stage.facts(view)) + [v.line() for v in code]
    return "\n".join(f"- {x}" for x in notes) or "（代码读数与核对没有发现问题）"


def audit(judge, stage: Stage, draft: str, *, extra: str = "", tries: int = JUDGE_TRIES,
          ledger=None, as_of=None) -> ReviewResult:
    """对定稿单独审一次（终审用）：条目、材料、代码事实与循环里那一轮相同，不改稿、不计轮。"""
    view = stage.read(draft)
    code = list(stage.code_issues(draft, view)) + unread_verdicts(stage, draft)
    return _review(judge, stage, view, draft, _facts_text(stage, view, code), extra, ledger, as_of,
                   facts=[v for v in code if v.level == FACT], tries=tries)


def _share(stage: Stage, *clients) -> list:
    """材料复用缓存（`shared`，2026-12-21）：`stage.shared` 登记的资料段放进一个材料会话，各角色从它分叉。
    没登记、没开共享、调用方已经包好的（阶段④）原样返回。"""
    return [c if shared.is_shared(c) else shared.wrap(c, list(stage.shared)) for c in clients]


def run(writer, judge, stage: Stage, *, max_rounds: int = MAX_ROUNDS, judge2=None,
        ledger=None, as_of=None, start_draft: str | None = None,
        start_fatal: list | None = None) -> LoopResult:
    judge2 = judge2 if judge2 is not None else judge
    writer, judge, judge2 = _share(stage, writer, judge, judge2)
    rounds: list[LoopRound] = []
    draft = ""
    prev_verdicts: list = []     # 上一轮全部结论（审核者 + 代码）
    prev_fatal: list = []
    prev_unreadable = ""
    prev_named: set = set()
    prev_append = False
    view = None
    last_ok = None               # (稿, 读数)：最后一次读得出的稿
    res = ReviewResult()
    replies: dict = {}           # {句号: 撰写者不改的理由}，句号随补丁平移
    seeded = start_draft is not None and bool(start_fatal)
    if seeded:                   # 正文已存在、致命项由调用方给出：第 1 轮撰写者直接出补丁
        draft = start_draft
        prev_verdicts = list(start_fatal)
        prev_fatal = [v for v in start_fatal if v.level == "致命"]
    for n in range(1, max_rounds + 1):
        old = draft
        applied = None
        patches: list = []
        rejected: list = []
        code: list = []
        first_seed = seeded and n == 1
        if n == 1 and start_draft is not None and not seeded:
            raw, draft = "", start_draft
        else:
            full = (n == 1 and not seeded) or bool(prev_unreadable)
            named: set = set()
            append = False
            if (n > 1 or first_seed) and not full:
                for v in prev_verdicts:      # 点名范围：上一轮所有非「通过」条目（审核者 + 代码）
                    if v.level != "通过":
                        named |= set(v.sentences)
                        append = append or v.new
                fatal_named = any(v.sentences or v.new for v in prev_fatal)
                if not fatal_named:          # 整稿重写/格式重试只看致命项
                    if prev_fatal and all(v.subject == FORMAT for v in prev_fatal):
                        # 只是格式不对：重来一次 —— 上上轮点名的句子仍可改，上一轮提醒/待采集
                        # 点名的句子也可改（不能被覆盖掉）
                        named |= set(prev_named)
                        append = append or prev_append
                    else:
                        full = True      # 致命项都没有句号：整稿重写
            if n == 1 and not seeded:
                wp = stage.prompt
            elif full:
                reason = prev_unreadable or "致命项没有对应的句号"
                # 撰写者手里要有稿子：当前稿读不出时用最后一份读得出的稿（都没有就用当前稿）
                base = last_ok[0] if (prev_unreadable and last_ok) else draft
                shown = (f"**当前稿（已编句号）**\n{S.numbered(base)}\n\n" if base.strip() else "")
                wp = (f"{stage.prompt}\n\n{RP.FULL_REDRAFT.format(reason=reason)}\n{shown}"
                      f"{_feedback(n - 1, prev_verdicts)}\n")
            else:
                wp = (f"{stage.prompt}\n\n{RP.REVIEW_NOTE}\n**当前稿（已编句号）**\n"
                      f"{S.numbered(draft)}\n\n{_feedback(n - 1, prev_verdicts, first_seed, named)}\n")
            raw = writer(wp)
            if (n == 1 and not seeded) or full:
                draft = raw
            else:
                patch_text, said = split_replies(S.strip_labels(raw))
                patches, bad = S.parse_patches(patch_text)
                applied = S.apply(draft, patches, named=named, allow_append=append)
                replies = {j: why for k, why in {**replies, **said}.items() for j in applied.old_to_new.get(k, ())}
                draft = applied.text
                rejected = list(applied.rejected) + bad
                if not patches and not bad:
                    rejected.append("没有可识别的补丁")
                # 只有 apply 给出的拒绝按越界分类；解析失败的行与「没有可识别的补丁」一律补丁格式致命
                code += [_reject_v(r) for r in applied.rejected]
                code += [_reject_v(r) for r in rejected[len(applied.rejected):]]
                prev_named, prev_append = named, append
        if stage.round_check is not None and not (n == 1 and not seeded):
            code += list(stage.round_check(old, draft, set() if full else set(named)))
        try:
            view = stage.read(draft)
        except Unreadable as e:
            prev_unreadable = str(e)
            code.append(_code_v("读数", f"无法读数：{e}"))
            rounds.append(LoopRound(n, raw, draft, patches, rejected, code))
            prev_verdicts = list(code)
            prev_fatal = [v for v in code if v.level == "致命"]   # 越界提醒不进升级
            res = ReviewResult(verdicts=_outcome(code), rounds=n)
            continue
        prev_unreadable = ""
        last_ok = (draft, view)
        code += list(stage.code_issues(draft, view)) + unread_verdicts(stage, draft)
        facts_txt = _facts_text(stage, view, code)
        extra = ""
        if first_seed and applied is not None:
            todo_lines = "\n".join(f"- {v.line()}" for v in prev_verdicts if v.level == "致命")
            ride = "\n".join(f"- {v.line()}" for v in prev_verdicts if v.level != "致命")
            extra = (f"\n**调用方交给撰写者的致命项（本轮要核对是否已落实）**\n{todo_lines}\n\n"
                     + (f"**搭这一轮一起改的提醒（没落实不判致命，最多写提醒）**\n{ride}\n\n" if ride else "") +
                     f"**本轮改动（改前 / 改后）**\n{S.before_after(old, applied)}\n")
        elif n > 1 and applied is not None:
            prev_lines = "\n".join(f"- {v.line()}" for v in prev_verdicts)
            kept = "\n".join(f"- S{k}：{why}" for k, why in sorted(replies.items()))
            extra = (f"\n{RP.REVIEW_ROUND2.format(n=n)}\n**你上一轮的结论**\n{prev_lines}\n\n"
                     + (f"**撰写者没有改、写了理由的句子**\n{kept}\n\n" if kept else "") +
                     f"**本轮改动（改前 / 改后）**\n{S.before_after(old, applied)}\n")
        elif n > 1:
            prev_lines = "\n".join(f"- {v.line()}" for v in prev_verdicts)
            extra = (f"\n{RP.REVIEW_ROUND2.format(n=n)}\n**你上一轮的结论**\n{prev_lines}\n")
        try:
            jr = _review(judge, stage, view, draft, facts_txt, extra, ledger, as_of,
                         facts=[v for v in code if v.level == FACT])
        except ReviewIncomplete as e:
            rounds.append(LoopRound(n, raw, draft, patches, rejected, code,
                                    incomplete=str(e), attempts=list(getattr(e, "attempts", []))))
            raise AR.ReviewStop(f"{stage.name}审核未完成：审核者补答 {JUDGE_TRIES - 1} 次仍不全"
                                f"（{str(e)[:120]}）", rounds, last=draft) from e
        jr.rounds = n
        rounds.append(LoopRound(n, raw, draft, patches, rejected, code, review=jr,
                                attempts=list(jr.attempts)))
        allv = list(jr.verdicts) + [v for v in code if v.level != FACT]
        res = ReviewResult(verdicts=with_adopted(_outcome(allv), draft, replies), rounds=n, attempts=jr.attempts)
        prev_verdicts = allv
        prev_fatal = [v for v in allv if v.level == "致命"]
        if not prev_fatal:
            return LoopResult(view, draft, res, rounds)
    if last_ok is None:
        raise AR.ReviewStop(f"三轮均读不出：{prev_unreadable}", rounds, last=draft)
    final, disputes = _escalate(judge, judge2, stage, rounds, draft, prev_fatal)
    escalation: dict = dict(getattr(disputes, "record", None) or {})
    res = replace(res, verdicts=[replace(v, adopted=v.adopted if v.adopted in final else "（升级时改写过，见升级处理）")
                                 if v.adopted else v for v in res.verdicts])
    try:
        fview = stage.read(final)
    except Unreadable as e:       # 合成稿读不出：弃用升级的改动，退回最后可读稿
        escalation["合成稿读不出"] = str(e)
        final, fview = last_ok
        disputes = _unresolved_to_disputes(list(disputes), escalation, prev_fatal, str(e))
    _explain(disputes, prev_fatal + unread_verdicts(stage, final))
    return LoopResult(fview, final, res, rounds, list(disputes), True, escalation)


def _explain(disputes: list, verdicts: list) -> None:
    """争议条目带上意见原文、分类、是不是读不进去的行 —— 停下时原样给人看（第二批第 7 项）。"""
    by: dict = {}
    for v in verdicts:
        by.setdefault((v.kind, v.subject), v)
    for d in disputes:
        if (v := by.get((getattr(d, "kind", None), getattr(d, "item", None)))) is not None:
            d.finding, d.suggest = v.why, v.suggest
            d.nature = v.nature or ("事实" if v.origin == "code" else "")
            d.unread = v.origin == "code" and v.subject.endswith(UNREAD)
        elif not getattr(d, "finding", "") and getattr(d, "history", None):
            d.finding = d.history[-1]


UNREADABLE_REASON = "审核者亲改稿读不出，退回第 3 稿，原致命仍在：{why}"


def _unresolved_to_disputes(disputes: list, record: dict, fatal: list, why: str) -> list:
    """亲改稿读不出、退回第 3 稿时：第 3 稿里仍在的致命项一律成为争议（不论升级时审核者与第二审核者
    说「已解决」—— 那是对读不出的稿子说的）。代码致命项也一样（R4：复核者无权撤销）。
    补丁格式（被拒的补丁没进稿）不算。"""
    from ir_agent import escalation as E

    have = {(getattr(d, "kind", None), getattr(d, "item", None)) for d in disputes}
    used = {getattr(d, "anchor", "") for d in disputes}
    by: dict = {}
    for v in fatal:
        if v.origin == "code" and v.subject == FORMAT:
            continue
        by.setdefault((v.kind, v.subject), []).append(v)
    reason = UNREADABLE_REASON.format(why=why)
    out = list(disputes)
    for (kind, item), vs in by.items():
        label = f"[{kind}] {item}"
        entry = record.get(label) if isinstance(record.get(label), dict) else {}
        record[label] = {**entry, "final": E.FINAL_FATAL, "note": reason}
        if (kind, item) in have:
            continue
        sents = tuple(sorted({n for v in vs for n in v.sentences}))
        base = E.anchor_of(item)
        anchor, n = base, 1
        while anchor in used:
            n += 1
            anchor = f"{base}-{n}"
        used.add(anchor)
        out.append(E.Dispute(kind, item, sents, [f"第 3 稿仍有致命：{v.line()}" for v in vs],
                             entry.get("self_edit", ""), reason, anchor))
    return out


def _vj(v: Verdict) -> dict:
    """结论的存档形式：不含建议。"""
    return {"kind": v.kind, "subject": v.subject, "level": v.level, "why": v.why,
            "sentences": list(v.sentences), "new": v.new, "origin": v.origin,
            "fact": getattr(v, "fact", ""), "nature": getattr(v, "nature", ""), "was": getattr(v, "was", ""),
            "reply": getattr(v, "reply", ""), "adopted": getattr(v, "adopted", "")}


def _dispute_json(d) -> dict:
    """交人工条目的存档形式：不含 history（其中有审核者的建议）。"""
    return {"kind": d.kind, "item": d.item, "sentences": list(d.sentences),
            "anchor": d.anchor, "second": d.second, "finding": getattr(d, "finding", ""),
            "nature": getattr(d, "nature", ""), "unread": bool(getattr(d, "unread", False))}


def dump(result: LoopResult) -> str:
    """`*_loop.json`：每轮的致命、一般、通过条目（含句号、理由，不含建议）、补丁的操作与
    句号、轮末剩余致命项。"""
    out_rounds = []
    for r in result.rounds:
        vs = (list(r.review.verdicts) if r.review else []) + list(r.code)
        fatal = [v for v in vs if v.level == "致命"]
        out_rounds.append({
            "n": r.n,
            "patches": [{"op": p.op, "target": p.target} for p in r.patches],
            "rejected": list(r.rejected),
            "incomplete": r.incomplete,
            "fatal": [_vj(v) for v in fatal],
            "general": [_vj(v) for v in vs if v.level in ("提醒", "待采集")],
            "passed": [_vj(v) for v in vs if v.level == "通过"],
            # 终审推迟项 M5：事实与未作答此前不进记录
            "facts": [_vj(v) for v in vs if v.level == MR.FACT_LEVEL],
            "unanswered": [_vj(v) for v in vs if v.level == MR.UNANSWERED_LEVEL],
            "remaining_fatal": [{"kind": v.kind, "subject": v.subject,
                                 "sentences": list(v.sentences), "new": v.new}
                                for v in fatal],
        })
    return json.dumps({"rules": RULES_VERSION, "rounds": out_rounds, "escalated": result.escalated,
                       "disputes": [_dispute_json(d) for d in result.disputes],
                       "escalation": result.escalation},
                      ensure_ascii=False, indent=2)
