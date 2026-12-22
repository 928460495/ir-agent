"""终审（spec 2026-12-22-model-roles-final-review）：判断项、研报各一次，用最强的模型，之后只剩人看。

规则两道相同：原有审核循环通过后才跑，**只审一次**；查出致命才开一轮改稿（原撰写者改、原审核者复查，不再叫终审），
带句号的提醒搭这一轮一起改；没有致命就不改稿、不复查，提醒只列出。终审本身失败（额度、读不出）记说明、跳过，
不阻断产出。

为什么是「首稿便宜、终审贵」：2026-12-21/22 对照里，首稿的关键误读（把预测修订写成同比增长）是 Opus 写的、也是
Opus 审出来的；同一份研报终审提示词，Sonnet 一条都没查出 Opus 那 7 条。"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

from ir_agent import sentences as S
from ir_agent.methodology_review import UNANSWERED_LEVEL, Verdict

ASSUME, REPORT = "判断项", "研报正文"
REPORT_MODULE, REPORT_LOOP_JSON = "研报终审", "report_final_loop.json"      # 改稿那一轮自己的记录，不动回写的
TRIES = 2                     # 审一次；读不出格式时补答一次

NOTE = ("你是**终审**：这份稿子已通过前面各轮审核，你之后只有签名的人。逐条作答照旧，重点找前面漏掉的实质问题："
        "引文被断章取义或改变原意、把预测与修订写成已发生的事实、两个来源口径不同却直接相比、取值与所引证据方向相反、"
        "对结论不利的证据没有提。会让每股价值明显出错的才判「致命」，其余判「提醒」。")


def assume_note(flagged: list[Verdict]) -> str:
    """附在判断项审核提示词末尾的终审说明；前面审核留下的意见一并给出，免得重复。"""
    prev = ("\n**前面审核留下的意见（不必重复，除非你判得更重）**\n" + "\n".join(f"- {v.line()}" for v in flagged) + "\n"
            if flagged else "")
    return f"\n{NOTE}\n{prev}"


@dataclass
class Record:
    stage: str                      # ASSUME | REPORT
    model: str                      # 实际模型名；关闭时为 "none"
    status: str = "done"            # "done" | "off" | "skipped"
    verdicts: list[Verdict] = field(default_factory=list)      # 致命、提醒、待采集、未作答（通过的不留）
    note: str = ""
    raw: str = ""
    loop: object = None             # 改稿那一轮的 LoopResult；没开时为 None
    fixed: list | None = None       # 与 verdicts 对应：该句改了没有；没开改稿轮时为 None
    disputes: int = 0               # 改稿与升级之后仍有争议的条数（研报：正文带标记继续）

    @property
    def fatal(self) -> list[Verdict]:
        return [v for v in self.verdicts if v.level == "致命"]

    @property
    def reminders(self) -> list[Verdict]:
        """能搭改稿轮的提醒：指得出句子的（或要新增的）。"""
        return [v for v in self.verdicts if v.level == "提醒" and (v.sentences or v.new)]

    def mark_fixed(self, before: str, after: str) -> None:
        """看被点名的句子在改后的稿里还在不在原样 —— 只说改没改，改得对不对由审核者判。"""
        old = {i: s.text.strip() for i, s in enumerate(S.split(before), 1)}
        grown = len(S.split(after)) > len(old)
        self.fixed = [any(old.get(n) and old[n] not in after for n in v.sentences) or (v.new and grown)
                      for v in self.verdicts]


def file_name(stage: str) -> str:
    return f"终审记录_{stage}.md"


def summary_line(rec: Record) -> str:
    """进运行清单的一句。逐字格式由 `research._PREFIX` 认前缀，改了要同步。"""
    if rec.status == "off":
        return f"终审（{rec.stage}）：已关闭"
    if rec.status == "skipped":
        return f"⚠ 终审（{rec.stage}，{rec.model}）未完成：{rec.note}"
    n = {lv: sum(v.level == lv for v in rec.verdicts) for lv in ("致命", "提醒", "待采集")}
    return (f"终审（{rec.stage}，{rec.model}）：致命 {n['致命']} 条、提醒 {n['提醒']} 条、待采集 {n['待采集']} 条，"
            f"详见 {file_name(rec.stage)}"
            + (f"；{rec.disputes} 项改后仍有争议，相关句子带「待人工裁决」标记，见 争议记录_{REPORT_MODULE}.md"
               if rec.disputes else "")
            + (f"；致命项没有改：{rec.note}" if rec.fatal and rec.fixed is None and rec.note else ""))


def item_lines(rec: Record) -> list[str]:
    """逐条：级别、句号、理由与建议；致命与提醒写明改了没有。"""
    out = []
    for i, v in enumerate(rec.verdicts):
        tag = "" if v.level in ("待采集", UNANSWERED_LEVEL) else ("（已改）" if rec.fixed and rec.fixed[i] else "（未改）")
        out.append(f"- {tag}{v.line()}")
        if passage := getattr(v, "passage", ""):
            out.append(f"  - 原文：{passage}")
    return out


def markdown(rec: Record) -> str:
    lines = [f"# 终审记录：{rec.stage}", "", summary_line(rec) + "。", ""]
    if rec.status == "done":
        if rec.fixed is not None:
            lines += ["有致命项，已由原撰写者改一轮、原审核者复查；提醒搭同一轮一起改。「已改」只表示该句动过。", ""]
        elif rec.fatal:
            lines += [f"有致命项，但**没有改稿**：{rec.note or '原因未记'}。请自行处理。", ""]
        elif rec.verdicts:
            lines += ["没有致命项，所以没有另开改稿与复查；以下提醒**原样留在稿子里**，是否采纳由你决定。", ""]
        else:
            lines += ["未见实质问题。", ""]
        lines += ["句号指终审时的稿子，改稿后可能错位。", ""] if rec.verdicts else []
        lines += item_lines(rec)
        if rec.note and (rec.fixed is not None or not rec.fatal):
            lines += ["", f"说明：{rec.note}"]
    return "\n".join(lines).rstrip() + "\n"


def write(rec: Record, out) -> Path | None:
    """写 `终审记录_<阶段>.md`；关闭时清掉上次留下的，返回 None。"""
    path = Path(out) / file_name(rec.stage)
    if rec.status == "off":
        path.unlink(missing_ok=True)
        return None
    from ir_agent.numcheck import strip_number_tags          # 人读：数字标签去掉
    path.write_text(strip_number_tags(markdown(rec)), encoding="utf-8")
    return path


def to_json(rec: Record) -> dict:
    return {"stage": rec.stage, "model": rec.model, "status": rec.status, "note": rec.note, "fixed": rec.fixed,
            "verdicts": [{"kind": v.kind, "subject": v.subject, "level": v.level, "why": v.why, "suggest": v.suggest,
                          "sentences": list(v.sentences), "new": v.new, "passage": getattr(v, "passage", "")}
                         for v in rec.verdicts]}


# ══ 研报终审 ══

@dataclass(frozen=True)
class Finding(Verdict):
    passage: str = ""


_REPORT_ROLE = """
你的角色是**终审**：这份研报正文已经过质疑、裁决、三轮修改与复核，你之后只有客户自己看。
只找前面各关漏掉的**实质问题**，不重复下面列出的已处理挑战（除非改后仍然错，或改动引出了新问题）。
逐条对照前序阶段材料与可用事实，重点看：
  · 正文与前面各阶段的结论、判断项、估值结果不一致，或正文前后自相矛盾
  · 转述走样：夸大、把预测或估计写成事实、偷换时间或口径
  · 论证跳步或因果不成立；风险被说轻、对结论不利的证据没有提
数字的数值由代码核对，不必复核。措辞、文风、排版不提。没有实质问题就只回复「未见实质问题。」

每条一段，严格按以下格式：
[问题 1] 致命｜提醒　句：S12
原文：（原封不动引用）
依据：（前序材料或可用事实里与之冲突的原话，注明出自哪一份）
理由与建议：（为什么站不住，怎么改）

「致命」只给会让读者对公司或估值得出错误结论的问题，其余写「提醒」。
"""
_REDO = "\n---\n**上一次回答读不出格式**。请严格按上面的格式重新输出全部问题；没有实质问题就只回复「未见实质问题。」\n"


def report_prompt(*, materials: str, facts: str, handled: list[str], draft: str) -> str:
    """与 2026-12-22 对照用的提示词同一结构（那次查出 7 条属实的问题）。"""
    from ir_agent import debate
    done = "\n".join(f"- {' '.join(p.split())[:160]}" for p in handled) or "（无）"
    return ((materials.rstrip() + "\n\n" if materials else "") + debate._RULES + _REPORT_ROLE
            + f"\n**可用事实**\n{facts}\n\n**已处理的挑战（不要重复）**\n{done}"
            + f"\n\n**待终审正文（已编句号）**\n{S.numbered(draft)}\n")


_HEAD = re.compile(r"^[ \t>*#-]*\[问题\s*(\d+)\][ \t*]*(.*)$", re.M)
_FIELD = re.compile(r"^[ \t*]*(原文|依据|理由与建议)[ \t*]*[:：][ \t*]*", re.M)


def parse_report(raw: str, draft: str) -> list[Finding] | None:
    """终审回答 → 逐条意见；`[]` = 未见实质问题；None = 读不出（没有一条合格式，或有一条缺级别）。

    句号越界、缺失，或与所引原文对不上时，以原文定位为准 —— 不能去改没被质疑的句子。"""
    heads = list(_HEAD.finditer(raw))
    if not heads:
        return [] if "未见实质问题" in raw else None
    n, out = len(S.split(draft)), []
    for h, nxt in zip(heads, [*heads[1:], None]):
        level = next((lv for lv in ("致命", "提醒") if lv in h.group(2)), "")
        if not level:
            return None
        body = raw[h.end():nxt.start() if nxt else len(raw)]
        marks = list(_FIELD.finditer(body))
        part = {m.group(1): body[m.end():e.start() if e else len(body)].strip()
                for m, e in zip(marks, [*marks[1:], None])}
        passage = part.get("原文", "")
        said = re.split(r"[（(]", h.group(2))[0]              # 「S213（关联 S132）」只取前面的
        given = [k for k in map(int, re.findall(r"S(\d+)", said)) if 1 <= k <= n]
        found = S.locate(draft, passage) if passage else []
        sents = given if given and (not found or set(given) & set(found)) else found
        why = "　".join(f"{k}：{part[k]}" for k in ("依据", "理由与建议") if part.get(k)) or body.strip()
        out.append(Finding("终审", f"问题 {h.group(1)}", level, why, sentences=tuple(sents), passage=passage))
    return out


def _sha(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def report_step(cat, body: str, *, final, model: str, judge, patch, materials: str, facts: str, handled: list[str],
                out, resume: dict, save_step) -> tuple[str, Record]:
    """研报终审 + 有致命时改一轮 → (正文, 记录)。`final` 为 None = 关闭。

    检查点（`resume` 是阶段④ 的步骤表，`save_step` 就地写它）：`final` 存模型名与原始回答，**一拿到就存**；
    `final_revised` 存改完的正文，凭 `of`（回答的指纹）认自己属于哪次终审。回写没存档（降级）时两步都不存 ——
    续跑会重做回写，正文不同了。任何失败都保留原正文、说明原因。"""
    from ir_agent import revision
    from ir_agent.clients.claude_cli import ClaudeCliError
    from ir_agent.debate import Challenge, ChallengeKind

    if final is None:
        return body, Record(REPORT, model, "off")
    rec = Record(REPORT, model)
    keep = save_step if save_step is not None and "revised" in resume else None
    ck = resume.get("final") or {}
    if ck.get("model") == model:
        rec.raw = ck["raw"]
        rec.verdicts = parse_report(rec.raw, body) or []
    else:
        prompt = report_prompt(materials=materials, facts=facts, handled=handled, draft=body)
        got = None
        try:
            for i in range(TRIES):
                rec.raw = final(prompt + (_REDO if i else ""))
                if (got := parse_report(rec.raw, body)) is not None:
                    break
        except ClaudeCliError as e:
            rec.status, rec.note = "skipped", f"{e.__class__.__name__}: {str(e)[:120]}"
            return body, rec
        if got is None:
            rec.status, rec.note = "skipped", f"回答 {TRIES} 次都读不出格式"
            return body, rec
        rec.verdicts = got
        if keep:
            keep("final", {"model": model, "raw": rec.raw})
    lost = [v for v in rec.fatal if not v.sentences]
    if lost:
        rec.note = "、".join(v.subject for v in lost) + " 无法定位原句，未改"
    todo = [v for v in rec.fatal if v.sentences]
    if not todo:
        return body, rec

    done = resume.get("final_revised") or {}
    if done.get("of") == _sha(rec.raw):
        for name, text in done["files"].items():
            if out is not None:
                (Path(out) / name).write_text(text, encoding="utf-8")
        rec.fixed, rec.disputes, rec.note = done["fixed"], done["disputes"], done["note"]
        return done["body"], rec
    items = [Challenge(index=int(v.subject.split()[-1]), kind=ChallengeKind.OTHER, passage=v.passage, objection=v.why,
                       verdict="成立", rationale=v.why, sentences=v.sentences) for v in todo]
    try:
        new, disputes, _rounds, notes = revision.revise_in_loop(
            cat, body, items, patch if patch is not None else judge, judge=judge, materials=materials, out=out,
            max_rounds=1, module=REPORT_MODULE, loop_json=REPORT_LOOP_JSON, reminders=rec.reminders)
    except (ClaudeCliError, revision.RevisionFailed) as e:
        rec.note = "；".join(x for x in (rec.note, f"改稿没完成（{e.__class__.__name__}: {str(e)[:120]}）") if x)
        return body, rec
    rec.mark_fixed(body, new)
    rec.disputes = len(disputes)
    rec.note = "\n".join(x for x in (rec.note, *notes) if x)
    if keep:
        names = (f"争议记录_{REPORT_MODULE}.md", REPORT_LOOP_JSON)
        files = {n: (Path(out) / n).read_text(encoding="utf-8") for n in names if out is not None and (Path(out) / n).exists()}
        keep("final_revised", {"of": _sha(rec.raw), "body": new, "note": rec.note, "fixed": rec.fixed,
                               "disputes": rec.disputes, "files": files})
    return new, rec


def valid_ck(key: str, x) -> bool:
    """检查点里这两步的形状对不对（文件坏了只重做终审，不崩）。"""
    if not isinstance(x, dict):
        return False
    if key == "final":
        return isinstance(x.get("model"), str) and isinstance(x.get("raw"), str)
    files = x.get("files")
    return (all(isinstance(x.get(k), str) for k in ("of", "body", "note")) and isinstance(x.get("fixed"), list)
            and isinstance(x.get("disputes"), int) and isinstance(files, dict)
            and all(k in (f"争议记录_{REPORT_MODULE}.md", REPORT_LOOP_JSON) and isinstance(v, str)
                    for k, v in files.items()))      # 只写回已知的两个文件名
