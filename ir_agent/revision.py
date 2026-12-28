"""辩论结论回写 —— 让证伪真正落到正文上（spec 5.6、5.6a）。

挑战成立却不改正文，辩论就只是留痕。回写走统一审核循环（`review_loop`），正文已存在，所以：

  · 成立的挑战是第 1 轮的致命项（`kind="挑战"`、`subject="第 i 项"`、带句号），撰写者第 1 轮直接出
    **补丁**（改 / 删 / 增），代码保证未点名的句子一字不动；
  · **裁决者兼任审核者**：逐条判「已落实 / 致命」，可按 U7 提出新的致命项。
    「改了等于没改」由他判，不再靠「原句不得原样存在」的机械检查（那条检查反过来奖励删除）；
  · 代码致命项有两类：`analyst._violations`（裸数字、未知占位符、出处）按句定位；
    **「删句数不得超过被点名的句数」**（取代旧的「丢章节、缩水 40%」守卫 —— 贵州茅台第一阶段
    曾被回写从八节掏成三节）；
  · 三轮仍致命 → 升级；仍有争议则正文带标记继续（`--value` 之后没有门），写争议记录。

正文只许占位符，沿用既有的裸数字审计；numcheck 不跑（spec 5.6 表）。
"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace
from typing import Callable

from ir_agent import assume_review as AR
from ir_agent import escalation
from ir_agent import methodology_review as MR
from ir_agent import review_loop as RL
from ir_agent import review_prompts as RP
from ir_agent import sentences as S
from ir_agent.analyst import (BARE_NUMBER_MSG, FactCatalog, _violations,
                              audit_bare_numbers)
from ir_agent.citation import UnresolvedReferenceError, audit_unit_duplication, render
from ir_agent.debate import _JUDGE_ROLE, _RULES as _DEBATE_RULES, Challenge
from ir_agent.grounds import kept
from ir_agent.methodology_review import Verdict

Client = Callable[[str], str]

MODULE = "研报正文"
# 争议记录页脚：--value 之后没有门，研报已成稿，人直接在 report.md 里处理
HOWTO = "研报已成稿（--value 之后没有门）：采用哪一版、或自行修改后，直接改 report.md 正文里对应的句子并删掉标记，无需重跑。"
KIND = "挑战"
LOOP_JSON = "report_loop.json"

_WS = re.compile(r"\s+")
_QUOTES = '"\'「」『』“”‘’ '


def _norm(s: str) -> str:
    """比对用的规范化: 去空白、剥引号 —— 质疑者常把原句加引号引用。"""
    return _WS.sub("", s.strip().strip(_QUOTES))


class RevisionFailed(Exception):
    """回写走不下去（审核者反复答不全等）。"""


def unaddressed(challenges: list[Challenge], revised: str) -> list[Challenge]:
    """返回**成立但片段仍原样存在**的挑战。空列表 = 都处理了。回写循环不再用它（改没改对由
    裁决者判），保留给需要机械核对的调用方。"""
    body = _norm(revised)
    return [c for c in challenges
            if c.upheld and _norm(c.passage) and _norm(c.passage) in body]


# 提示词稿 12.6（已去掉 ▲ 改动标记）。
_RULES = """你正在根据研究总监的裁决修订自己的研报正文。

**数字写法不变**：一律使用占位符 [[字段@期间]]，清单外的字段不得引用，
不得写出任何字面数字。

**如何修订**
- 逻辑错误 → **修正**结论，使其与所引数据一致
- 无据断言 → **降级为可支撑的表述，或删除**该断言
- 反面证据被忽略 → 补上该证据并调整结论
- 差异化观点站不住 → 补上前文的证据，或把差异收窄到证据撑得住的程度；不得为了贴近
  现价改写前文结论

**不要整段删光。** 把被质疑处连同可支撑的分析一起铲平，会得到一篇正确但
空洞的报告 —— 保留仍然成立的分析，只改站不住的部分。

正文每句前有句号 [S1]、[S2]…。**只改成立的挑战点名的句子**，只输出改动，每条一行：
  改 S12: <改好的整句>
  删 S12
  增 S12后: <新增的整句>
不要输出完整正文，不要说明你改了什么。
"""

# 回写审核者 = 辩论裁决者（`debate._JUDGE_ROLE`）+ 回写专用说明 + 统一作答格式。
# 「通过」表示已落实；第 2、3 轮的 REVIEW_ROUND2 与上一轮结论由循环附上。
_REVIEW_RULES = (
    _DEBATE_RULES + _JUDGE_ROLE + """
你现在审核的是**回写**：下面「必须逐条作答的条目」就是你裁决为成立的挑战，类别写 [挑战]，
条目写「第 i 项」。撰写者按你的裁决改了正文，逐条判：
- **通过** = 已落实：被质疑的句子已按你的理由改对（修正、降级、删除或补上证据），没有引入新问题；
- **致命** = 没落实、改得不对，或口头接受却原样保留：写明句号与怎么改；
- 改动之外发现新的致命问题，用「补充：致命」另起一行写出（带句号与建议）。
撰写者只被允许改被点名的句子；整段删光不是落实。
""" + RP.REVIEW_FORMAT)


def delete_guard(before: str, after: str, named: int, sentences: tuple = ()) -> list[Verdict]:
    """本轮净删句数 > 本轮被点名的句数 → 代码致命「删除过多」。

    取代旧的「丢章节、缩水 40%」守卫（spec 5.6）：茅台那次回写把八节掏成三节，因为「被质疑的原句
    不得原样存在」反过来奖励删除。补丁路径下未点名的句子本来就改不了，这条兜住整稿重写与任何
    绕过补丁的路径。新增句不算删除，只看净减少。"""
    removed = len(S.split(before)) - len(S.split(after))
    if removed <= named:
        return []
    return [Verdict("代码", "删除过多", "致命",
                    f"本轮删去了 {removed} 句，超过被点名的 {named} 句；"
                    "被点名之外的句子不得删除，保留仍然成立的分析，只改站不住的那几句。",
                    sentences=tuple(sentences), origin="code")]


def _sentence_problems(text: str, catalog: FactCatalog) -> tuple[list[str], list[str]]:
    """单句的占位符契约问题 →（硬，软）。与 `_violations` 同一副闸门，但**不走「没有占位符就只报
    NO_REF」的短路**：无占位符的句子（如「据某研报指出，「…」」）照样要核出处。

    硬 = 伪造占位符、引文出处（B 类，代码致命）；软 = 裸数字、重复单位（2026-12-13 C 类，
    交审核者表态的事实）。"""
    hard: list[str] = []
    soft: list[str] = []
    bare = audit_bare_numbers(text)
    if bare:
        soft.append(BARE_NUMBER_MSG + "、".join(str(b) for b in bare[:10]))
    if catalog.ledger is not None and catalog.as_of is not None:
        try:
            render(text, catalog.ledger, as_of=catalog.as_of)
        except UnresolvedReferenceError as e:
            hard.append(f"以下引用在事实账本中不存在，属于伪造：{e}")
        dup = audit_unit_duplication(text, catalog.ledger, catalog.as_of)
        if dup:
            soft.append("以下占位符后重复写了单位（渲染值已自带单位）：" + "、".join(dup[:8]))
    if catalog.evidence is not None:
        from ir_agent.attribution import audit as audit_attribution
        hard += audit_attribution(text, catalog.evidence)
    return hard, soft


# 逐句能定位的整稿问题前缀（`_sentence_problems` 同一副闸门）
_LOCALIZED = (BARE_NUMBER_MSG, "以下引用在事实账本中不存在", "以下占位符后重复写了单位")


def _issues(draft: str, catalog: FactCatalog, original: str | None = None) -> list[Verdict]:
    """正文只许占位符：沿用 `analyst._violations`（裸数字、未知占位符、重复单位、出处）。

    整稿核对不过时，逐句定位（`_sentence_problems`）：伪造占位符、出处问题每句一条代码致命项
    「S{k} 校验」；裸数字、重复单位每句一条事实「S{k} 数字核对」（2026-12-13 C 类）。标题带句号，
    同轮内唯一。**本阶段绝不产出没有句号的代码致命项**（没有句号会让循环整稿重写，而撰写者手里
    没有原文）：仍定位不到的整稿问题，挂到「本轮改过的句子」上 —— 未点名的句子与原稿逐字相同，
    新问题只可能在改过的句子里。给了 `original` 时，原稿里就有的问题（逐句相同的句子、
    原稿整稿级问题）不是撰写者造成的，不计。"""
    whole = _violations(draft, catalog)
    if not whole:
        return []
    old_texts = {s.text for s in S.split(original)} if original is not None else set()
    old_whole = set(_violations(original, catalog)) if original is not None else set()
    sents = S.split(draft)
    changed = tuple(k for k, s in enumerate(sents, 1) if s.text not in old_texts) \
        if original is not None else tuple(range(1, len(sents) + 1))
    out: list[Verdict] = []
    for k, sent in enumerate(sents, 1):
        if sent.text in old_texts:
            continue
        hard, soft = _sentence_problems(sent.text, catalog)
        if hard:
            out.append(Verdict("代码", f"S{k} 校验", "致命", "；".join(hard),
                               suggest="占位符只写事实目录里有的 [[字段@期间]]；"
                                       "引述须是资料里确有的原文",
                               sentences=(k,), origin="code"))
        if soft:
            out.append(Verdict("代码", f"S{k} 数字核对", MR.FACT_LEVEL, "；".join(soft),
                               suggest="数字一律写占位符 [[字段@期间]]（清单内的字段），"
                                       "或删去这个数字",
                               sentences=(k,), origin="code"))
    # 只有事实（数字核对）时整稿问题照样要报（终审推迟项 M3：此前 out 非空就跳过）。逐句已定位过的
    # 几类（裸数字、伪造占位符、重复单位）不再按整稿重复报；剩下的（如通篇没有占位符）挂到改动句上
    rest = [w for w in whole if w not in old_whole and not w.startswith(_LOCALIZED)]
    if not any(v.level == "致命" for v in out) and rest and changed:
        out.append(Verdict("代码", "改动句校验", "致命", "；".join(rest),
                           suggest="本轮改过的句子引入了整稿核对不过的问题，请据此改正",
                           sentences=changed, origin="code"))
    return out


_PATCH_START = re.compile(r"^\s*(?:改\s*S\d+|删\s*S\d+|增\s*S\d+\s*后|增\s*末尾|\[[^\[\]]+\]\s*$)")


def _strip_preamble_lines(raw: str) -> str:
    """撰写者回复开头、第一条补丁之前的闲话（「好的，以下是修改：」）直接去掉；后面的
    无法识别的行照常被拒（记为补丁格式致命）。"""
    lines = raw.splitlines()
    for i, ln in enumerate(lines):
        if _PATCH_START.match(S.strip_labels(ln)):
            return "\n".join(lines[i:])
    return raw


def revise_in_loop(catalog: FactCatalog, draft: str, challenges: list[Challenge], client: Client,
                   *, materials: str = "", judge: Client | None = None, out: Path | None = None,
                   max_rounds: int = RL.MAX_ROUNDS, module: str = MODULE, loop_json: str = LOOP_JSON,
                   reminders: list[Verdict] = ()):
    """按成立的挑战回写正文。返回 (正文, 争议, 各轮, 说明)。

    `judge` 缺省为 `client`（同一个客户端；每次调用都是无历史的新会话，第二审核者亦然）。
    `out` 给定时写 `争议记录_研报正文.md`（有争议才写，过期的旧文件会删）与 `report_loop.json`。
    成立的挑战原文对不上任何一句（`locate` 与裁决者补写的句号都没有）→ 不进循环，
    在说明里写「挑战第 i 项无法定位原句，未回写」。

    研报终审也走这里（2026-12-22）：`max_rounds=1`，`module` / `loop_json` 给自己的文件名（只清自己的旧文件）。
    `reminders`：带句号的提醒，搭这一轮一起改 —— 交给撰写者、放开对应句子，但不进审核者的必答条目，没落实
    不算争议；没有成立的挑战时不为它们开改稿轮。"""
    judge = judge if judge is not None else client
    record = None if out is None else Path(out) / f"争议记录_{module}.md"
    if record is not None:
        record.unlink(missing_ok=True)       # 上一次运行留下的，与这次无关
    notes: list[str] = []
    seed: list[Verdict] = []
    items: list[tuple[str, str]] = []
    held: list[tuple[tuple[int, ...], list[str]]] = []          # 有依据、不能删的句子
    n_sents = len(S.split(draft))
    for c in (c for c in challenges if c.upheld):
        sents = tuple(n for n in (tuple(c.sentences) or tuple(S.locate(draft, c.passage)))
                      if 1 <= n <= n_sents)
        if not sents:
            notes.append(f"挑战第 {c.index} 项无法定位原句，未回写")
            continue
        subject = f"第 {c.index} 项"
        items.append((KIND, subject))
        said = ""
        if c.found:                          # 材料里有对应原话：只许改准，不许删
            said = "。材料里有对应的原话，照它改准，不能删：" + "　／　".join(x[:200] for x in c.found)
            held.append((sents, [S.split(draft)[n - 1].text for n in sents]))
        seed.append(Verdict(KIND, subject, "致命", c.rationale or c.objection,
                            suggest=f"按裁决修正{c.kind.value}问题（被质疑原文：{c.passage}）{said}",
                            sentences=sents, origin="judge"))
    if not seed:
        return draft, [], [], notes
    seed += [v for v in reminders if v.sentences]

    facts = catalog.render_for_prompt()
    state = {"items": items}
    allowed = {"n": 0}

    def round_check(old: str, new: str, named: set) -> list:
        # 对照**原稿**累计：每轮点名的句数累加成总额度，净删句数不得超过它（逐轮比较会被分轮蚕食绕过）。
        allowed["n"] += len(named)
        sents = tuple(sorted(named)) or tuple(range(1, len(S.split(new)) + 1))
        now = [s.text for s in S.split(new)] if held else []
        gone = [Verdict("代码", f"有依据的句子被删（{olds[0][:20]}…）", "致命", "这句话在写作材料里有对应的原话，只能改准，不能删",
                        suggest="恢复这句话，按材料里的原话改准", sentences=sents, origin="code")
                for _, olds in held if not all(kept(x, now) for x in olds)]
        return delete_guard(draft, new, allowed["n"], sents) + gone

    stage = RL.Stage(
        name="辩论回写",
        prompt=((materials + "\n\n" if materials else "") + f"{_RULES}\n**可用事实**\n{facts}\n"),
        read=lambda raw: SimpleNamespace(read_notes=[], text=raw),
        facts=lambda view: [],
        checklist=lambda view: list(state["items"]),
        code_issues=lambda text, view: _issues(text, catalog, original=draft),
        rules=_REVIEW_RULES, kinds=(KIND,), materials=materials, catalog=facts,
        hay=f"{draft}\n{materials}\n{facts}",
        round_check=round_check)

    def writer(prompt: str) -> str:
        return _strip_preamble_lines(client(prompt))

    try:
        loop = RL.run(writer, judge, stage, judge2=judge,
                      ledger=getattr(catalog, "ledger", None), as_of=getattr(catalog, "as_of", None),
                      start_draft=draft, start_fatal=seed, max_rounds=max_rounds)
    except MR.ReviewStop as e:
        raise RevisionFailed(str(e)) from e

    body = loop.draft
    disputes = list(loop.disputes)
    if disputes:
        body = escalation.mark(body, disputes, module)
        notes.append(f"{'辩论回写' if module == MODULE else module}：{len(disputes)} 项{'挑战' if module == MODULE else '意见'}经"
                     f"{escalation._ROUNDS[max_rounds]}轮审核与升级仍有争议，相关句子带"
                     f"「待人工裁决」标记，详见 {record.name if record else f'争议记录_{module}.md'}")
    notes += escalation.disclosure_lines(loop.escalation, rounds=max_rounds)
    if out is not None:
        if disputes:
            escalation.write_record(Path(out), module, disputes, howto=HOWTO, rounds=max_rounds)
        (Path(out) / loop_json).write_text(RL.dump(loop), encoding="utf-8")
    return body, disputes, list(loop.rounds), notes
