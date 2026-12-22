"""终审（spec 2026-12-22-model-roles-final-review）：判断项、研报各一次，用最强的模型，之后只剩人看。

规则两道相同：原有审核循环通过后才跑，**只审一次**；查出致命才开一轮改稿（原撰写者改、原审核者复查，不再叫终审），
带句号的提醒搭这一轮一起改；没有致命就不改稿、不复查，提醒只列出。终审本身失败（额度、读不出）记说明、跳过，
不阻断产出。

为什么是「首稿便宜、终审贵」：2026-12-21/22 对照里，首稿的关键误读（把预测修订写成同比增长）是 Opus 写的、也是
Opus 审出来的；同一份研报终审提示词，Sonnet 一条都没查出 Opus 那 7 条。"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from ir_agent import sentences as S
from ir_agent.methodology_review import UNANSWERED_LEVEL, Verdict

ASSUME, REPORT = "判断项", "研报正文"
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
            f"详见 {file_name(rec.stage)}")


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
