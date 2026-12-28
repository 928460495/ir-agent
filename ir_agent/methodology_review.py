"""方法论预研的审核者（子项目二，spec `2026-10-14-methodology-judge-design.md`）。

**为什么要有审核者。** 子项目一把分解式改成「模型写公式、代码求值」，代码只查
能不能算；「分母在公司内外」「是不是同一个量被算两遍」这类判断原先靠
`drivers` 里的字面闸门近似 —— 生益科技第二次调用被「非公司内部占比」里一个带
「非」的「占比」拦了三次。这类判断改由第二个模型角色按清单逐项审。

**清单由代码出，不由审核者出**（沿用 `factor_review`）：否则可以通过少列条目
回避问题。**每条都必须作答**，沉默不等于通过。

**四级结论**（用户决定，原话）：
- 通过：逻辑完全正确，资料能够对得上；
- 提醒：逻辑部分正确，资料对得上，但结论较为牵强；
- 致命：逻辑完全无法支撑结论；
- 待采集：逻辑正确，资料尚未采集到。

有一项致命即驳回、交回提出者重写；最多 3 轮；仍不通过停下交人工 —— 不再退回
两标量模式（那条路让整套因子链路悄悄消失）。

**审核者的输入比提出者多**（门③ `factor_review` 的教训：只给同样的资料，审核
只是同一个模型换个角色再说一遍）：代码额外算出账本实际取值、检索词命中次数、
覆盖核对、水平模式第 0 年试算。审核者不联网，资料不够由「待采集」承接。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field, replace
from decimal import Decimal
from itertools import combinations

from ir_agent import citable
from ir_agent import sentences as S

LEVELS = ("通过", "提醒", "致命", "待采集")
# 补问后仍没认出的条目（2026-12-13 D4）：不算通过，不触发下一轮，列入门清单交人。审核者不能选这一级。
UNANSWERED_LEVEL = "未作答"
# 代码事实（2026-12-13 C 类）：代码核出、交审核者表态的问题，不计致命（见 review_loop.FACT）
FACT_LEVEL = "事实"
KINDS = ("模式", "业务线", "因子", "正交", "公式", "常量", "账本", "覆盖", "覆盖·披露")
# 提示词附了交易所行业披露指引段时才列（spec 2026-12-05 6.2）
DISCLOSURE_ITEM = ("覆盖·披露", "因子是否优先使用了上面列明的经营数据；用了别的指标代替的，替代指标能否采到")
# 提出者最多写几轮（统一审核循环，spec 5.6a / U6）：读不出来、代码致命、审核驳回都算一轮。
#
# **曾是 5 轮，现统一为 3 轮（有意的行为变化）。** 中国巨石 2026-10-18 连跑三次都停在这一环、
# 每次差一轮；现在第 2、3 轮只按句出补丁（未被点名的句子代码保证一字不动），不再整稿重写，
# 收敛比旧流程快；三轮仍有致命项走升级流程，仍不能解决的作为争议当场停下（`MethodologyStop`）。
MAX_ROUNDS = 3
JUDGE_TRIES = 3         # 审核者作答 1 次 + 漏答补答 2 次，不消耗提出者轮数

# 行首允许列表符号与加粗（模型常写 `- ` 或 `**[因子] …**`）。类别集合由调用方
# 给（判断项审核 `assume_review` 用另一套类别），默认是本模块的 7 类。
def _head_rx(kinds) -> re.Pattern[str]:
    return re.compile(rf"\[({'|'.join(kinds)})\]\s*(.*)", re.S)

_QUOTE = re.compile(r"「([^」]{4,})」")
_REF = re.compile(r"\[\[([^\]@]+)@([^\]]+)\]\]")
_KEY_DECL = re.compile(r"\[\[([A-Za-z_][\w.]*)(?:@[^\]]*)?\]\]")
# [账本] 条目照提出者原文列（带不带 @期间 原样保留）：审核者照它看到的原文作答。
_KEY_AS_WRITTEN = re.compile(r"\[\[([A-Za-z_][\w.]*(?:@[^\]]*)?)\]\]")
_SUGGEST = re.compile(r"\s*建议\s*[:：]\s*")
_SENT = re.compile(r"\s*句\s*[:：]\s*(新增|S\d+(?:\s*[,，、]\s*S\d+)*)")


def split_sentences(why: str) -> tuple[str, tuple[int, ...], bool]:
    """从理由段取出「句：S3,S7」/「句：新增」，返回（去掉句号的理由, 句号, 是否新增）。"""
    m = _SENT.search(why)
    if not m:
        return why, (), False
    rest = why[:m.start()] + why[m.end():]
    if m.group(1) == "新增":
        return rest, (), True
    return rest, tuple(int(n) for n in re.findall(r"S(\d+)", m.group(1))), False


_NATURE = re.compile(r"^[\s*＊]*[（(]?\s*(事实|看法)\s*(?:[）)]|(?=[\s　：:]))[*＊]*")


def split_nature(tail: str) -> tuple[str, str]:
    """结论词后面的分类：「（事实）　理由」→ ("事实", "理由")；没写分类返回空串（旧记录、漏写都照收）。"""
    m = _NATURE.match(tail)
    return (m.group(1), tail[m.end():]) if m else ("", tail)


class ReviewIncomplete(Exception):
    """审核者没有覆盖全部条目，或提醒/致命/待采集没写理由 —— 沉默不能等于通过。"""


class ReviewStop(Exception):
    """停下交人工：3 轮仍有致命项，或审核者始终答不完整。`rounds` 是全部轮次。

    `last_draft`、`draft_kind`（2026-12-13）：停下时存的底稿原文与它是哪一稿（判断项用）；
    空串表示调用方沿用各轮记录里的最后一稿。"""

    def __init__(self, msg: str, rounds: list, *, last_draft: str = "", draft_kind: str = ""):
        super().__init__(msg)
        self.rounds = rounds
        self.last_draft = last_draft
        self.draft_kind = draft_kind


@dataclass(frozen=True)
class Verdict:
    kind: str
    subject: str
    level: str
    why: str
    quote_note: str = ""     # 引文核验不过时的标注（只标注，不改结论）
    suggest: str = ""        # 审核者给提出者的修改建议（致命必写，其余可选）
    sentences: tuple = ()    # 意见涉及的句号（S3 → 3）；后续轮次按句号打补丁
    new: bool = False        # 「句：新增」—— 意见针对要新增的内容，不对应现有句子
    origin: str = "judge"    # "judge" 审核者给的 / "code" 代码检查给的
    # 审核者对「代码事实」条目（[数字] S{k}）的结论挂上代码核出的事实原文（2026-12-13 C 类），
    # 门清单上同时看到代码发现了什么、审核者怎么判
    fact: str = ""
    # 第二批第 7 项：意见分「事实」（写错了，附原文，必须落实）与「看法」（可以不改，要说理由）；
    # 空串 = 没分类（旧记录、审核者漏写），照旧处理。`was`：事实提醒按致命处理时的原判。
    nature: str = ""
    was: str = ""
    reply: str = ""          # 撰写者不改的理由（「不改 S12: …」）
    adopted: str = ""        # 定稿里对应的句子（现在采用的写法）

    def line(self) -> str:
        tail = f"（⚠ {self.quote_note}）" if self.quote_note else ""
        sug = f"　建议：{self.suggest}" if self.suggest else ""
        if self.sentences:
            sent = "　句：" + ",".join(f"S{n}" for n in self.sentences)
        else:
            sent = "　句：新增" if self.new else ""
        fact = f"　代码事实：{self.fact}" if self.fact else ""
        tag = f"（{self.nature}{'，原判' + self.was if self.was else ''}）" if self.nature else ""
        kept = ""
        if self.adopted and self.nature and self.level == "提醒":
            kept = f"　现在采用：{self.adopted}　不改的理由：{self.reply or '（撰写者没有回应）'}"
        return f"[{self.kind}] {self.subject}：{self.level}{tag}　{self.why}{tail}{sent}{sug}{kept}{fact}"


@dataclass
class ReviewResult:
    verdicts: list = field(default_factory=list)
    rounds: int = 1
    fingerprint: str = ""
    # 审核者每次作答的原文与问题（补答也算一次）。只进 drivers_rounds.md，不进 json。
    attempts: list = field(default_factory=list, compare=False)
    # 升级（spec 5.4）解决了致命项时的记录：{"[类别] 条目": {self_edit, second, final, note}}。
    # 非空 = 这份结论是升级后才通过的，签字人要看到审核者改过什么（`escalation.disclosure_lines`）。
    escalation: dict = field(default_factory=dict, compare=False)

    def fatal(self) -> list[Verdict]:
        return [v for v in self.verdicts if v.level == "致命"]

    def flagged(self) -> list[Verdict]:
        """要人看的：未作答、提醒、待采集，以及带代码事实的通过（按此顺序）。致命由 `fatal()` 单列。"""
        order = (UNANSWERED_LEVEL, "提醒", "待采集", "通过")
        return sorted((v for v in self.verdicts
                       if v.level in order[:3] or (v.level == "通过" and v.fact)),
                      key=lambda v: order.index(v.level))

    def counts(self) -> dict[str, int]:
        return {lv: sum(1 for v in self.verdicts if v.level == lv)
                for lv in (*LEVELS, UNANSWERED_LEVEL)}

    def to_json(self) -> dict:
        esc = {"escalated": True, "escalation": self.escalation} if self.escalation else {}
        return {"fingerprint": self.fingerprint, "rounds": self.rounds, **esc,
                "verdicts": [{"kind": v.kind, "subject": v.subject,
                              "level": v.level, "why": v.why,
                              "quote_note": v.quote_note, "suggest": v.suggest,
                              "sentences": list(v.sentences), "new": v.new,
                              "origin": v.origin, "fact": v.fact, "nature": v.nature,
                              "was": v.was, "reply": v.reply, "adopted": v.adopted}
                             for v in self.verdicts]}

    @classmethod
    def from_json(cls, d: dict) -> "ReviewResult":
        return cls(verdicts=[Verdict(x["kind"], x["subject"], x["level"],
                                     x.get("why", ""), x.get("quote_note", ""),
                                     x.get("suggest", ""),
                                     tuple(x.get("sentences") or ()),
                                     bool(x.get("new", False)),
                                     x.get("origin", "judge"), x.get("fact", ""),
                                     x.get("nature", ""), x.get("was", ""),
                                     x.get("reply", ""), x.get("adopted", ""))
                             for x in d.get("verdicts") or []],
                   rounds=int(d.get("rounds", 1)),
                   fingerprint=d.get("fingerprint", ""),
                   escalation=dict(d.get("escalation") or {}))

    def markdown(self) -> list[str]:
        """drivers.md「方法论审核」一节：通过只给条数，提醒/待采集逐条列。"""
        c = self.counts()
        lines = ["## 方法论审核", "",
                 f"第 {self.rounds} 轮通过：通过 {c['通过']} 条、提醒 {c['提醒']} 条、"
                 f"待采集 {c['待采集']} 条。", ""]
        lines += [f"- {v.line()}" for v in self.flagged()]
        if self.flagged():
            lines.append("")
        if self.escalation:
            from ir_agent import escalation as E
            lines += E.disclosure_lines(self.escalation)
        return lines


@dataclass
class Round:
    """一轮的完整记录：提出者原文、代码检查结果、审核者逐项结论。"""

    n: int
    raw: str
    code_error: str = ""
    review: ReviewResult | None = None
    incomplete: str = ""
    attempts: list = field(default_factory=list)   # [(审核者原文, 不完整原因)]


def fingerprint(dsl: str) -> str:
    """分解式定义的指纹。重跑读回时比对，变了 = 人改过（决定 8）。"""
    return hashlib.sha256(dsl.strip().encode("utf-8")).hexdigest()[:16]


# 分解式层面的四项检查（2026-12-27）：每家公司都要答，不分业务线的公司也要答「为什么一条就够」
LINE_ITEMS = ("业务线是否齐全", "基期是否有一次性收入或处在周期高低点", "销量与产能、投资是否对得上", "有费用没收入的业务是否列出")


def checklist(model, themes: list[str], disclosure: bool = False) -> list[tuple[str, str]]:
    """代码生成「必须作答的条目」（spec 二）。`themes` 为空时不列 [覆盖]；`disclosure` 为真时末尾加 [覆盖·披露]。"""
    items: list[tuple[str, str]] = [("模式", "模式"), *(("业务线", x) for x in LINE_ITEMS)]
    items += [("因子", f"{f.short}（{f.label}）") for f in model.factors]
    seen: set[tuple[str, str]] = set()
    for t in ("revenue", "gross_margin"):
        if t not in model.formulas:
            continue
        for a, b in combinations([f.short for f in model.factors_of(t)], 2):
            if (a, b) not in seen:
                seen.add((a, b))
                items.append(("正交", f"{a} × {b}"))
    items += [("公式", x.partition(" = ")[0]) for x in model.written()]
    items += [("常量", c.name) for c in model.constants]
    items += [("账本", f"{f.short} [[{k}]]") for f in model.factors
              for k in dict.fromkeys(_KEY_AS_WRITTEN.findall(f.source_hint or ""))]
    items += [("覆盖", th) for th in themes]
    if disclosure:
        items.append(DISCLOSURE_ITEM)
    return items


def _subject_rx(kind: str, subject: str) -> re.Pattern[str]:
    """条目名的匹配式。审核者照它看到的原文写条目名（生益科技第二次调用第 3 轮漏掉
    [公式] 与 [账本] 共 4 条，审核未完成）：`[[key]]` 带不带 `@期间` 都认；[公式]
    条目名后面抄了「= …」也认（判断项审核的 [合成] 同理）。"""
    base = re.sub(r"@[^\]]*(?=\]\])", "", subject)
    pat = re.escape(base).replace(r"\]\]", r"(?:@[^\]]*)?\]\]")
    if kind in ("公式", "合成"):
        pat += r"(?:\s*[=＝][^：:\n]*)?"
    if kind == "公告" and (m := re.match(r"第\d+条", subject)):
        # 公告标题很长、条目名截断过：审核者补全标题、加书名号、只写序号都按序号认（序号在清单里唯一）
        pat = rf"(?:{pat}(?=\s*[：:])|{m.group(0)}(?!\d)[^\n]*?(?=[：:]\s*\**(?:{'|'.join(LEVELS)})))"
    return re.compile(pat)


# 编号作答（2026-12-13 审核分工重整 D1）：清单每条带 `[R3]`，审核者写 `R3：…` 即可，不必照抄条目名。
# 编号加粗（`**R1**：`、`**R1：**`、`**[R1]**`）也认（审查 2026-12-14 3.4，终审 M1：认不出时三次作答
# 全部落空、整环节停下）。三处解析（审核者、第二审核者、亲改分组）共用这一个正则。
_ID = re.compile(r"^[ \t]*[-*•·＊]*[ \t]*[*＊]*\[?R(\d+)\]?(?!\w)[*＊]*[ \t]*[：:]?[*＊]*[ \t　]*")
_NAME_TAIL = "：:，,。；;、 \t　"


def item_id(line: str) -> int | None:
    """行首的清单编号（`R3：`、`[R3] `）；没有返回 None。"""
    m = _ID.match(line)
    return int(m.group(1)) if m else None


def _norm(s: str) -> str:
    """条目名规整：全角转半角、空白合并、去首尾空白与末尾标点（ADBE-1213：截断出的尾空格）。"""
    import unicodedata
    t = " ".join(unicodedata.normalize("NFKC", s or "").split())
    return t.strip(_NAME_TAIL)


def match_item(rest: str, cands: list[str], kind: str = "") -> tuple[str, int] | None:
    """`[类别]` 之后的文本 `rest` 对应哪个条目：返回 (条目名, 名字在 rest 里的结束位置)，
    结束位置之后（跳过空白）应是冒号。依次认：原文全名 → 规整后全名 → `_subject_rx` 容错 →
    同类唯一短名（撞名不认）。三处解析（审核者、第二审核者、亲改分组）共用。"""
    cands = sorted(cands, key=len, reverse=True)
    # **先精确、后容错。** 容错（忽略 @期间、[公式] 后抄了「= …」）会让不同的条目撞名 ——
    # 贵州茅台 2026-10-17：同一 key 声明了 @2025FY 与 @2026H1 两期，忽略期间后两条匹配式相同。
    for s in cands:
        if rest.startswith(s) and rest[len(s):].lstrip()[:1] in ("：", ":"):
            return s, len(s)
    from ir_agent.opex_judg import SHOWN                # 清单里是内部名，给人看的是另一个名字：两个都认
    for s in cands:
        new = SHOWN.get(s)
        if new and rest.startswith(new) and rest[len(new):].lstrip()[:1] in ("：", ":"):
            return s, len(new)
    colons = [i for i, c in enumerate(rest) if c in "：:"]
    for s in cands:
        ns = _norm(s)
        for i in colons:
            if _norm(rest[:i]) == ns:
                return s, i
    if kind:
        for s in cands:
            if (h := _subject_rx(kind, s).match(rest)) and rest[h.end():].lstrip()[:1] in ("：", ":"):
                return s, h.end()
    # 最后一道：只写了短名（「商业增速」而非「商业增速（美国商业收入…）」）。PLTR 2026-11-16：
    # 10 条全按短名作答，全被判漏答。短名在同类条目里唯一才认（宁可漏答重问，不能张冠李戴）。
    shorts = [s for s in cands if s.split("（", 1)[0] != s
              and rest.startswith(s.split("（", 1)[0])
              and rest[len(s.split("（", 1)[0]):].lstrip()[:1] in ("：", ":")]
    same = [s for s in cands if shorts and s.split("（", 1)[0] == shorts[0].split("（", 1)[0]]
    if len(shorts) == 1 and len(same) == 1:
        return shorts[0], len(shorts[0].split("（", 1)[0])
    return None


def parse(raw: str, expected: list[tuple[str, str]],
          kinds: tuple = KINDS, *, require_sentences: bool = False,
          ids: bool = False, allow_missing: bool = False) -> list[Verdict]:
    """解析审核者的回答。**按预期条目匹配**，不靠正则切条目名 —— 完整名里可能带冒号、括号。
    `ids=True`：清单带编号，`R{i}` 对应 `expected[i-1]`；编号与写出的条目名指向不同条目时这一行不认。
    缺条目、或提醒/致命/待采集没写理由 → ReviewIncomplete。"""
    by_kind: dict[str, list[str]] = {}
    for k, s in expected:
        by_kind.setdefault(k, []).append(s)
    got: dict[tuple[str, str], Verdict] = {}
    alt = r"|\[?R\d+\]?(?!\w)" if ids else ""
    item_rx = re.compile(rf"(?m)^[ \t]*[-*•·]*[ \t]*[*＊]*(?=\[(?:{'|'.join(kinds)})\]{alt})")
    head_rx = _head_rx(kinds)
    for block in item_rx.split(raw):
        text = block.strip()
        iid = item_id(text) if ids else None
        if iid is not None:
            if not 1 <= iid <= len(expected):
                continue
            kind, subj = expected[iid - 1]
            tail = _ID.sub("", text, count=1)
            if (m := head_rx.match(tail)):
                hit = match_item(m.group(2).strip(), by_kind.get(m.group(1), []), m.group(1))
                if hit is None or (m.group(1), hit[0]) != (kind, subj):
                    continue
                tail = m.group(2).strip()[hit[1]:].lstrip()
                if not tail or tail[0] not in "：:":
                    continue
                tail = tail[1:]
        else:
            m = head_rx.match(text)
            if not m:
                continue
            kind, rest = m.group(1), m.group(2).strip()
            hit = match_item(rest, by_kind.get(kind, []), kind)
            if hit is None:
                continue
            subj = hit[0]
            tail = rest[hit[1]:].lstrip()
            if not tail or tail[0] not in "：:":
                continue
            tail = tail[1:]
        tail = tail.strip().lstrip("*＊ \t　：:")         # 加粗、冒号写在编号或结论两侧都认
        level = next((lv for lv in sorted(LEVELS, key=len, reverse=True)
                      if tail.startswith(lv)), None)
        if level is None:
            continue
        nature, rest_ = split_nature(tail[len(level):])
        why, sug = (_SUGGEST.split(rest_, 1) + [""])[:2]
        why, sents, new = split_sentences(why)
        why, sug = (" ".join(x.strip(" 　\t*：:").split()) for x in (why, sug))
        got[(kind, subj)] = Verdict(kind, subj, level, why, suggest=sug,
                                    sentences=sents, new=new, nature=nature)
    if allow_missing:
        # 最后一次补问（2026-12-13 D4）：缺的条目记「未作答」、缺理由/建议/句号的照收；
        # 一条都没认出 = 模型本身出了故障，仍按不完整停下。
        if not got:
            raise ReviewIncomplete("以下条目没有给出结论（每一条都必须回答，沉默不等于通过）："
                                   + "、".join(f"[{k}] {s}" for k, s in expected[:10]))
        return [got.get(e) or Verdict(e[0], e[1], UNANSWERED_LEVEL, "审核者补问两次仍未作答")
                for e in expected]
    missing = [e for e in expected if e not in got]
    no_reason = [v for v in got.values() if v.level != "通过" and not v.why]
    no_suggest = [v for v in got.values() if v.level == "致命" and v.why and not v.suggest]
    no_sent = ([v for v in got.values() if v.level == "致命" and v.why
                and not v.sentences and not v.new] if require_sentences else [])
    if missing or no_reason or no_suggest or no_sent:
        parts = []
        if missing:
            parts.append("以下条目没有给出结论（每一条都必须回答，沉默不等于通过）："
                         + "、".join(f"[{k}] {s}" for k, s in missing[:10]))
        if no_reason:
            parts.append("以下条目判为提醒/致命/待采集却没写理由："
                         + "、".join(f"[{v.kind}] {v.subject}" for v in no_reason[:10]))
        if no_suggest:
            parts.append("以下条目判为致命却没给修改建议（理由之后写「建议：…」）："
                         + "、".join(f"[{v.kind}] {v.subject}" for v in no_suggest[:10]))
        if no_sent:
            parts.append("以下条目判为致命却没写句号（理由之后写「句：S3」）："
                         + "、".join(f"[{v.kind}] {v.subject}" for v in no_sent[:10]))
        raise ReviewIncomplete("；".join(parts))
    return [got[e] for e in expected]


_ELLIPSIS = re.compile(r"…+|\.{3,}")
MIN_FRAGMENT, QUOTE_SPAN = 4, 1000        # 省略号两侧片段的最短长度；整条引文在原文里的跨度上限


def _quote_in(q: str, hays: list[str]) -> bool:
    """引文在不在任一段原文里。审核者常用省略号截短长句 —— 各片段按原文顺序都在就算。"""
    from ir_agent.sources.external import norm

    parts = [p for x in _ELLIPSIS.split(q) if (p := norm(x))]
    if not parts:
        return False
    if len(parts) == 1:
        return any(parts[0] in h for h in hays)
    if min(map(len, parts)) < MIN_FRAGMENT:          # 「公司…毛利率…下降」这样的碎片在哪都凑得齐
        return False
    for h in hays:
        start = h.find(parts[0])
        while start >= 0:
            at = start + len(parts[0])
            for p in parts[1:]:
                i = h.find(p, at, start + QUOTE_SPAN)
                if i < 0:
                    break
                at = i + len(p)
            else:
                return True
            start = h.find(parts[0], start + 1)
    return False


def annotate_quotes(verdicts: list[Verdict], *, hay: str, ledger, as_of, draft: str = "") -> list[Verdict]:
    """理由里引的原文「…」与账本占位符能否找到。**只标注，不改结论**（与多空
    辩论同一处理）。审核者也会用「」引被审的稿子（`draft`）——NVDA 2026-11-25 的 37 条「找不到」
    多是引稿子原句或用省略号截短，没有一条是编造；稿子里的占位符不参与比对。"""
    from ir_agent.sources.external import norm

    hays = [norm(hay or ""), norm(draft or ""), norm(_REF.sub("", draft or ""))]
    out: list[Verdict] = []
    for v in verdicts:
        notes = []
        for q in _QUOTE.findall(v.why):
            if not _quote_in(q, hays):
                notes.append(f"引文「{q[:20]}」在语料、年报与所审稿子里找不到")
        for key, per in _REF.findall(v.why):
            try:
                citable.lookup(ledger, key, per, as_of)
            except Exception:                              # noqa: BLE001
                notes.append(f"[[{key}@{per}]] 账本里没有")
        out.append(replace(v, quote_note="；".join(notes)))
    return out


NO_SOURCE = "没附可核对的原文，按看法处理"


def grade_facts(verdicts: list[Verdict], *, hay: str, ledger, as_of, draft: str = "") -> list[Verdict]:
    """事实类意见要落实（第二批第 7 项）。排在 `annotate_quotes` 之后。

    - 「事实」要附资料里找得到的原文「…」或账本占位符；没附、找不到、只引了稿子 → 降为「看法」。
    - 附了依据的「事实 · 提醒」按致命处理：改掉、或由第二审核者撤回，否则停下交人工。
    - 待采集不拦；没分类的不动。"""
    from ir_agent import sentences as S
    from ir_agent.sources.external import norm

    src = [norm(hay or "")]
    out = []
    for v in verdicts:
        if v.nature != "事实" or v.level == "通过":
            out.append(v)
            continue
        quotes = _QUOTE.findall(v.why)
        ok = not v.quote_note and (any(_quote_in(q, src) for q in quotes) or bool(_REF.search(v.why)))
        if not ok:
            v = replace(v, nature="看法", quote_note="；".join(x for x in (v.quote_note, NO_SOURCE) if x))
        elif v.level == "提醒":
            sents = v.sentences
            if not sents and not v.new:            # 没写句号：按它引的稿子原句定位，定位不到就允许新增
                sents = tuple(sorted({n for q in quotes for n in S.locate(draft, q)}))
            v = replace(v, level="致命", was="提醒", sentences=sents, new=v.new or not sents,
                        suggest=v.suggest or "按意见里引的原文改正")
        out.append(v)
    return out


def _num(v) -> str:
    """Decimal 去掉多余的 0 与科学计数（5864.000000 → 5864）。"""
    s = format(v.normalize(), "f") if v == v.to_integral_value() else format(v, "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


def ledger_decl_lines(model, *, ledger, as_of) -> list[str]:
    """因子数据线索里 `[[key]]` 声明在账本里实际取到的值。方法论审核者与判断项
    审核者（子项目三）共用 —— 第 2 轮那个 100 倍量级错误就是靠这一段对出来的
    （叙述里 0.87pp，账本里 0.00871）。需要基期的因子再写出代码怎么填（`assume.ledger_base`，
    与阶段③④ 的填充同一处判断）：换算后的值，或不填的理由。"""
    from ir_agent import assume, gaps

    decl = [(f, k) for f in model.factors
            for k in dict.fromkeys(_KEY_DECL.findall(f.source_hint or ""))]
    if not decl:
        return []
    need = {f.short for f in model.needs_base()}
    bases = {f.short: assume.ledger_base(f, ledger, as_of) for f in model.factors if f.short in need}
    lines = ["【账本 key 声明的实际取值】"]
    for f, k in decl:
        have, _ = gaps.ledger_refs(f"[[{k}]]", ledger, as_of) if ledger else ([], [])
        if not have:
            lines.append(f"- {f.short} [[{k}]]：账本里没有（或晚于研究时点才披露）")
            continue
        key, per = have[0].rsplit("@", 1)
        fact = ledger.get(key, per, as_of=as_of)
        unit = "" if fact.unit in ("", "x", "ratio") else f" {fact.unit}"
        line = f"- {f.short} [[{k}]]：账本 {key}@{per} = {_num(fact.value)}{unit}"
        lb = bases.get(f.short)
        if lb is not None and lb.ref == f"{key}@{per}":
            if lb.value is None:
                line += f"（{lb.reason}）"
            elif lb.value != fact.value:
                line += f"，已换算为 {_num(lb.value)} {f.unit}（代码按此填基期）"
            else:
                line += "（代码按此填基期）"
        lines.append(line)
    return lines


def _hay_of(sections, corpus) -> str:
    """年报叙述与语料全文：核对引文用的资料原文。"""
    from ir_agent.strategy import annual_text

    return "\n".join(x for x in [
        sections if isinstance(sections, str)
        else (annual_text(sections) if sections is not None else ""),
        *[getattr(d, "text", "") or "" for d in (getattr(corpus, "docs", None) or [])]]
        if x)


def extra_facts(model, *, ledger, as_of, sections=None, corpus=None,
                themes=(), coverage_decl=()) -> str:
    """只给审核者看的、代码现算的事实（spec 二）。"""
    from ir_agent import gaps, methodology
    from ir_agent.formula import FormulaError, year0

    # 1. [[key]] 声明在账本里实际取到的值
    lines: list[str] = ledger_decl_lines(model, ledger=ledger, as_of=as_of)
    # 2. 检索词命中次数
    hits = methodology.term_hits(model, sections=sections, corpus=corpus)
    lines += ["", "【因子候选词在本轮语料里的命中次数】"]
    lines += [f"- {lab}：" + "　".join(f"{c}:{n}" for c, n in pairs)
              for lab, pairs in hits.items()]
    # 3. 覆盖核对
    if themes:
        cov, notes = methodology.coverage(
            methodology.Methodology(model=model,
                                    coverage_decl=list(coverage_decl)), list(themes))
        lines += ["", "【辩论主题覆盖（代码核对提出者的声明；未交代的按字面匹配）】"]
        lines += [f"- {c.theme}：{c.mark} {c.detail}" for c in cov]
        lines += [f"- ⚠ {x}" for x in notes]
    if not model.legacy and ledger is not None:
        from ir_agent import backtest
        got = backtest.run(model, ledger, as_of, hay=_hay_of(sections, corpus))
        lines += ["", "【历史回算（把公式套回过去几年，与实际并排）】", *backtest.lines(got, model)]
    from ir_agent import unit_checks
    if (same := unit_checks.shared_source_hints(model)):
        lines += ["", "【可能算重的因子】"] + [f"- {x}" for x in same]
    # 4. 第 0 年试算（水平、分业务线）
    if model.base_computed:
        lines += ["", f"【{model.mode}第 0 年试算（账本基期值代入公式，与报表并排）】"]
        from ir_agent import assume
        base, lacking = {}, []
        for f in model.needs_base():
            lb = assume.ledger_base(f, ledger, as_of)
            if lb.value is not None:
                base[f.short] = lb.value          # 与阶段③④ 填进的基期同一个数（已换算）
            else:
                lacking.append((f.short, lb.reason))
        if lacking:
            why = "；".join(f"{s}：{r}" for s, r in lacking)
            lines.append(f"- 缺 {'、'.join(s for s, _ in lacking)} 的基期值（{why}），无法试算")
        else:
            for t, cn, key, scale in (("revenue", "营收", "revenue", Decimal(10) ** 8),
                                      ("gross_margin", "毛利率", "gross_margin", 1)):
                try:
                    got = year0(model, base, base_margin=_latest_annual(ledger, "gross_margin", as_of))[cn]
                except FormulaError as e:
                    lines.append(f"- {cn}：试算失败（{e}）")
                    continue
                actual = _latest_annual(ledger, key, as_of)
                act = (f"{actual / scale}" if actual is not None else "报表里没有")
                lines.append(f"- {cn}：公式第 0 年 = {got}；报表 = {act}"
                             + ("（亿元）" if t == "revenue" else ""))
    return "\n".join(lines)


def _latest_annual(ledger, key: str, as_of):
    from ir_agent.operators.ratios import annual_periods

    if ledger is None:
        return None
    pers = annual_periods(ledger, as_of, years=1)
    try:
        return ledger.get(key, pers[-1], as_of=as_of).value if pers else None
    except Exception:                                     # noqa: BLE001
        return None


RULES = """你是研究总监，正在审核一份**驱动因子分解式**能不能用。你不直接改写
分解式，而是逐项给结论、理由与修改建议 —— 有一项「致命」，提出者就要按你的建议
重写。

**四级结论**（只能用这四个词）：
- **通过**：逻辑完全正确，资料能够对得上；
- **提醒**：逻辑部分正确，资料对得上，但结论较为牵强；
- **致命**：逻辑完全无法支撑结论；
- **待采集**：逻辑正确，资料尚未采集到。

提醒、致命、待采集**必须写理由**。凡涉及资料的判断，引原文「…」或账本占位符
[[key@期间]] —— 代码会核对你的引文能否在语料、年报、账本里找到。

**每类要判什么**（下面用「类别名：」说明，作答时才写成 [类别]）：
- 模式：选「变化」还是「水平」，与这个行业的特性、手里拿得到的资料是否相符；
  `路径:` 行声明的预测路径（自下而上 / 自上而下 / 混合）与因子是否一致，交叉验证能否执行。
- 业务线（四项，每项都要给结论；引年报原文或账本占位符说明你查了哪里）：
  · 业务线是否齐全：对照公司披露的产品、分部收入。收入占比超过 10%、增速或毛利率与其他业务明显不同、
    或会让五年后收入相差 5% 以上的业务，没有单独成线就是致命。只有一种业务的公司不分线是对的。
    资料里根本没有分业务的收入时判待采集。
  · 基期是否有一次性收入或处在周期高低点：上年有一次性的授权费、大额补贴、处置收入却没从起点里剔除，致命；
    商品、化工、航运、养殖、存储芯片、汽车这类周期公司，把高点或低点当常态往后推，致命。
  · 销量与产能、投资是否对得上：制造、资源、公用事业公司，销量要以有效产能乘利用率上限为界，产能增加要有
    对应的资本开支或在建工程。不适用的行业写「不适用」并判通过。
  · 有费用没收入的业务是否列出：年报里写了在投钱、还没有像样收入的业务，要有一行「新业务:」；混进主业务的
    公式里也不行。没有这类业务就判通过。
- 因子：有无公开可查的口径；单位对不对；分母在公司内部还是外部（分母在内部的
  占比变动不等于营收变动）；现有资料能否支撑；是否进了公式；检索词是否过短或
  过泛（下面给了实际命中次数）。
- 正交：这两个因子是不是同一个量被重复计算（销量×售价已是收入，再乘一个营收
  增速就算了两遍）；价与结构是否互不重叠（均价里已含结构变化、又单列结构因子就是重复）。只看量是否重复：两个不同的量共用同一条证据来源（比如都只能
  引同一个季度数字），是资料问题，判提醒或待采集，不判致命。
- 公式：量纲是否自洽（pp 换成变化率要除以上期水平、毛利率按小数计等）；能否
  算回营收与毛利率；`基期(·)`（相对基期累计）还是 `上期(·)`（逐年）与因子的填法
  是否一致；因子个数是否合适（每条业务线 1–4 个；全公司超过 12 个时，指出影响最小、该合并的那几个）；成本传导在营收与
  毛利率两边是否用同一个传导率。
- 常量：数值与写的出处是否对得上。常量数值栏不能写占位符；取自账本的，数值照抄账本值、出处栏挂占位符
  `[[key@期间]]`（代码按账本值核对）。
- 账本：账本里这个 key 与因子是不是同一个量、口径是否一致（下面给了实际取值）。
- 覆盖：这个多空主题有没有因子承载；声明「未覆盖」的理由是否成立。
- 覆盖·披露：没用上面列明的交易所披露指标不算问题，不判致命；只看替代指标能否采到 ——
  采不到判待采集或提醒。

**每条一行，格式严格如下**（结论、理由、建议之间用全角空格）：

[类别] <条目>：<通过|提醒|致命|待采集>　<理由>　建议：<具体怎么改>

**判为致命的条目必须写「建议：…」** —— 具体怎么改：换掉哪个因子、公式怎么写、
哪两个因子合并或删掉哪一个。提醒、待采集有建议也写上；通过不必写。条目名照上面
清单原样抄，后面不要加公式或别的内容。
"""


def review(judge, *, proposal: str, model, materials: str, extra: str,
           themes=(), hay: str = "", ledger=None, as_of=None,
           disclosure: bool = False) -> ReviewResult:
    """审核者作答一次（漏答补答最多 2 次，不消耗提出者轮数）。"""
    expected = checklist(model, list(themes), disclosure=disclosure)
    items = "\n".join(f"- [{k}] {s}" for k, s in expected)
    base = (f"{RULES}\n**必须逐条作答的条目**\n{items}\n\n"
            f"**提出者给的分解式（原文）**\n{proposal}\n\n"
            f"**提出者看到的资料**\n{materials}\n\n"
            f"**只给你的、代码算出的事实**\n{extra}\n")
    prompt, last, attempts = base, "", []
    for _ in range(JUDGE_TRIES):
        raw = judge(prompt)
        try:
            verdicts = parse(raw, expected)
        except ReviewIncomplete as e:
            last = str(e)
            attempts.append((raw, last))
            prompt = f"{base}\n---\n**上一次回答不完整**：{last}\n请补全后重新输出全部条目。\n"
            continue
        attempts.append((raw, ""))
        return ReviewResult(verdicts=annotate_quotes(verdicts, hay=hay, ledger=ledger,
                                                     as_of=as_of, draft=proposal),
                            attempts=attempts)
    err = ReviewIncomplete(last)
    err.attempts = attempts
    raise err


def _feedback(n: int, res: ReviewResult) -> str:
    lines = [f"**上一轮审核驳回（第 {n} 轮）**：以下条目判为致命，必须修改"
             "（每条附审核者的修改建议）："]
    lines += [f"- {v.line()}" for v in res.fatal()]
    if res.flagged():
        lines += ["以下为提醒/待采集，可改可不改："]
        lines += [f"- {v.line()}" for v in res.flagged()]
    lines.append("请修改后重新输出全部行。")
    return "\n".join(lines)


_REF_ANY = re.compile(r"\[\[[^\]]*\]\]")


def strip_bad_refs(text: str) -> str:
    """去掉写坏的 `[[…]]`（期间缺失之类），合法占位符原样保留：numcheck 自己豁免占位符里的
    期间，算式里的占位符还要按账本值重算（2026-12-13 C 类「占位符算式」）。"""
    from ir_agent.citation import REF_RE

    return _REF_ANY.sub(lambda m: m.group(0) if REF_RE.fullmatch(m.group(0)) else "", text)


def _checked_fields(line: str) -> str:
    """一行里要核数字的那部分文本（spec 5.6：「`常量:` 行的数值，以及 `因子:` 数据线索里的数字」）。
    `业务线:` 行的上年营收、上年毛利率与出处同常量一样核。

    行首前缀（列表符号、编号、加粗、反引号）与解析器同一套（`methodology._FACTOR/_CONST`）。
    - `因子: 短名 | 完整名 | 单位 | 数据线索 | 检索词`：只核**数据线索**（名称、单位、检索词里的
      「28nm」之类是名字不是数据，提出者无从「找到」它）；
    - `常量: 名字 | 数值 | 出处`：核**数值与出处**两栏（数值本身，以及出处里引用的数）；名字不核。
    不是这两类行、或字段不够，返回空串。"""
    from ir_agent import methodology as M

    if (h := M._FACTOR.search(line)):
        parts = M._fields(h.group(1))
        return parts[3] if len(parts) > 3 else ""
    if (h := M._CONST.search(line)):
        parts = M._fields(h.group(1))
        if len(parts) < 3:
            return " | ".join(parts[1:3])
        return " | ".join(_attach_src_formula(parts[1], parts[2]))
    if (h := M._LINE.search(line)):
        parts = M._fields(h.group(1))
        value, src = _attach_src_formula(parts[1], " | ".join(parts[3:])) if len(parts) > 3 else (" | ".join(parts[1:3]), "")
        return " | ".join(x for x in (value, *parts[2:3], src) if x)
    return ""


# 业务线加总与报表的差：营收超过 2% 就是漏了线或口径不对（分部间抵消并进「其他」，可以是负数）；
# 毛利率差 2 个百分点交审核者说明，差 5 个百分点以上不能用
LINE_SUM_TOL, LINE_GM_FACT, LINE_GM_FATAL = Decimal("0.02"), Decimal("0.02"), Decimal("0.05")


def line_issues(model, ledger, as_of) -> list[Verdict]:
    """业务线的上年营收加总、按收入加权的上年毛利率，与报表对账。"""
    if model is None or not model.lines or ledger is None:
        return []
    out = []
    scale, unit = Decimal(10) ** 8, "亿元"
    rev, gm = _latest_annual(ledger, "revenue", as_of), _latest_annual(ledger, "gross_margin", as_of)
    total = sum(ln.base_revenue for ln in model.lines)
    if rev:
        dev = total * scale / rev - 1
        if abs(dev) > LINE_SUM_TOL:
            out.append(Verdict("代码", "业务线加总 营收", "致命",
                               f"各业务线上年营收合计 {total:,} {unit}，报表 {rev / scale:,.0f} {unit}，相差 {dev:+.1%}",
                               suggest="补上漏掉的业务线，或并入「其他」；分部间抵消也并进「其他」（可以是负数）；同时核对单位",
                               origin="code"))
    if gm is not None and total and all(ln.base_margin is not None for ln in model.lines):
        mix = sum(ln.base_revenue * ln.base_margin for ln in model.lines) / total
        if abs(mix - gm) > LINE_GM_FACT:
            out.append(Verdict("代码", "业务线加总 毛利率", "致命" if abs(mix - gm) > LINE_GM_FATAL else FACT_LEVEL,
                               f"各业务线上年毛利率按收入加权是 {mix:.1%}，报表 {gm:.1%}",
                               suggest="毛利率口径要与报表一致（扣的是营业成本，不是分部费用）；公司只披露分部营业利润的，"
                                       "毛利率写「未披露」，改写公司合计的毛利率公式", origin="code"))
    return out


def _attach_src_formula(value: str, src: str) -> tuple[str, str]:
    """算出来的常量（2026-12-14 ADBE-1213 S9）：出处栏里**前面没写结果**的第一个「（算式：…）」
    挪到数值栏后面，成为「数值（算式：…）」交 numcheck 重算比对；出处栏里留下其余文字。
    数值栏自己已写算式、或出处栏没有这样的算式，原样返回。"""
    from ir_agent import numcheck

    if "算式" in value:
        return value, src
    t = numcheck.page_form(src)
    for m in re.finditer(r"\(\s*算式\s*:", t):
        if numcheck._PRE_X.search(t[:m.start()]):
            continue                      # 紧挨着前面的数：那是它自己的结果，照旧在出处栏里核
        depth, i = 0, m.start()
        while i < len(t):
            depth += {"(": 1, ")": -1}.get(t[i], 0)
            if depth == 0:
                return f"{value}{t[m.start():i + 1]}", f"{t[:m.start()]} {t[i + 1:]}"
            i += 1
    return value, src


def code_issues(draft: str, hay: str, *, ledger=None, as_of=None, model=None) -> list[Verdict]:
    """`常量:`、`因子:` 行里的数字，对照年报全文 + 语料文档原文 + 本行占位符的账本值（spec 5.6、5.6a；
    账本值见 spec 2026-12-07-methodology-ledger-constants：渲染值与原值都认）。

    字段范围见 `_checked_fields`；公式里的 100、期数等不核。合法占位符保留（期间不当数字，算式里的
    按账本值重算），写坏的剥掉。每行最多一条，标题带句号，保证同轮唯一。没有数字的行不产生结论。

    级别（2026-12-13 C 类）：**`常量:` 行挂了账本占位符、数值栏与账本不符**仍是致命 —— 这个数
    直接进公式（A 类）；其余（数据线索、不挂占位符的常量）是交审核者表态的事实。

    给了 `model`：另查单位（`unit_checks.verdicts`，致命）。"""
    from ir_agent import methodology as M
    from ir_agent import numcheck, unit_checks
    from ir_agent.citation import REF_RE
    from ir_agent.qual_review import ledger_values

    out: list[Verdict] = []
    sources = [hay] if hay else []
    for k, sent in enumerate(S.split(draft), 1):
        fields = _checked_fields(sent.text)
        text = strip_bad_refs(fields)
        if not text.strip():
            continue
        # 常量数值、数据线索本身就是数据位：格式即声明，照旧全核（数字声明制 Task 3 裁决）
        srcs = sources + ledger_values(fields, ledger, as_of)
        issues = numcheck.check(text, srcs, sentence_id=k, strict=True,
                                refs=numcheck.ref_values(fields, ledger, as_of))
        if issues:
            cm = M._CONST.search(sent.text)
            cparts = M._fields(cm.group(1)) if cm else []
            value = (_attach_src_formula(cparts[1], cparts[2])[0] if len(cparts) > 2
                     else cparts[1] if len(cparts) > 1 else "")
            fatal = (cm is not None and REF_RE.search(fields) is not None
                     and bool(numcheck.check(strip_bad_refs(value), srcs, strict=True,
                                             refs=numcheck.ref_values(fields, ledger, as_of))))
            out.append(Verdict(
                "代码", f"S{k} 数字核对", "致命" if fatal else FACT_LEVEL,
                "；".join(f"{i.kind}：{i.detail}" for i in issues)
                + "（对照年报全文、语料与本行占位符的账本值）",
                suggest="数字照抄年报或语料里的原数；取自账本的，数值照抄账本值、出处栏挂占位符"
                        " [[key@期间]]（数值栏不能写占位符）；算出来的常量，数值栏写结果、出处栏写"
                        "（算式：a ÷ b），操作数照抄原文，代码重算核对；或删去这个数字",
                sentences=(k,), origin="code"))
    return out + line_issues(model, ledger, as_of) + unit_checks.verdicts(model, draft)


def propose_and_review(proposer, judge, *, industry: str, code: str,
                       prompt: str, materials: str, themes=(),
                       ledger=None, as_of=None, sections=None, corpus=None,
                       max_rounds: int = MAX_ROUNDS, disclosure: bool = False,
                       judge2=None, shared: tuple = ()):
    """提出 → 读数 → 代码核对 → 审核（统一审核循环，spec 5.6a）。
    返回 `(Methodology, ReviewResult, rounds, disputes)`。

    - 第 1 轮提出者出全稿；第 2、3 轮只按句出补丁。**读不出来**（`methodology.parse`
      失败）记一轮、代码致命「无法读数：<原因>」、不调审核者，下一轮允许整稿重写。
    - 审核者看到编了句号的提出者原文（每个格式行各一句）；规范化 DSL（`_to_dsl`）作为
      「代码读数（规范化）：…」进事实。
    - 三轮仍有致命项 → 升级；返回的 `disputes` 非空时，调用方当场停下（`MethodologyStop`）。
    - 审核者答不完整、或三轮都读不出来 → `ReviewStop`（带 `last` 最后一稿）。
      模型接口错误原样抛出。
    返回的 `Methodology` 另带 `.loop`（完整 `LoopResult`）。"""
    from ir_agent import methodology
    from ir_agent import review_loop as RL

    hay = _hay_of(sections, corpus)

    def _read(raw: str):
        # 补丁套用会给没有句末标点的行补「。」；格式行读数前去掉行尾的「。」。
        text = re.sub(r"。+[ \t]*$", "", raw, flags=re.M)
        try:
            m = methodology.parse(text)
        except methodology.MethodologyFailed as e:
            raise RL.Unreadable(str(e)) from e
        m.industry, m.rationale = industry, text.strip()
        return m

    def _facts(m):
        extra = extra_facts(m.model, ledger=ledger, as_of=as_of, sections=sections,
                            corpus=corpus, themes=themes, coverage_decl=m.coverage_decl)
        return [f"代码读数（规范化）：{methodology._to_dsl(m)}", extra]

    stage = RL.Stage(
        name="方法论", prompt=prompt, read=_read, facts=_facts,
        checklist=lambda m: checklist(m.model, list(themes), disclosure=disclosure),
        code_issues=lambda draft, m: code_issues(draft, hay, ledger=ledger, as_of=as_of, model=m.model),
        rules=RULES, kinds=KINDS, materials=f"**提出者看到的资料**\n{materials}", hay=hay,
        shared=tuple(shared))
    loop = RL.run(proposer, judge, stage, max_rounds=max_rounds, judge2=judge2,
                  ledger=ledger, as_of=as_of)
    m, res = loop.view, loop.review
    res.fingerprint = fingerprint(methodology._to_dsl(m))
    if loop.escalated and not loop.disputes:
        from ir_agent import escalation as E
        res = E.settle(res, loop.escalation)       # 升级解决了：披露审核者改过什么，不带致命项
    m.loop = loop
    return m, res, list(loop.rounds), list(loop.disputes)


def rounds_markdown(rounds: list[Round]) -> str:
    """`drivers_rounds.md`：每一轮的完整记录。此前只存最后一稿，前两次为什么被
    驳回无从查证。"""
    lines = ["# 方法论预研：各轮记录", ""]
    for r in rounds:
        lines += [f"## 第 {r.n} 轮", "", "### 提出者原文", "", *_fenced(r.raw), ""]
        if r.code_error:
            lines += ["### 代码检查：不过", "", r.code_error, ""]
        if r.incomplete:
            lines += ["### 审核：未完成", "", r.incomplete, ""]
        if r.review:
            c = r.review.counts()
            lines += [f"### 审核：{'驳回' if r.review.fatal() else '通过'}"
                      f"（致命 {c['致命']}、提醒 {c['提醒']}、待采集 {c['待采集']}、"
                      f"通过 {c['通过']}）", ""]
            lines += [f"- {v.line()}" for v in r.review.verdicts]
            lines.append("")
        for i, (raw, problem) in enumerate(r.attempts, 1):
            lines += [f"### 审核者原文（第 {i} 次作答）", "", *_fenced(raw), ""]
            if problem:
                lines += [f"→ 不完整：{problem}", ""]
    return "\n".join(lines)


def _fenced(text: str) -> list[str]:
    """围栏比原文里最长的一串反引号多一个 —— 提示词改用代码块后，模型的回答
    里也可能带 ```，三个反引号的围栏会被提前闭合。"""
    run = max((len(x) for x in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, run + 1)
    return [f"{fence}text", text.strip(), fence]


def dump_review(res: ReviewResult) -> str:
    return json.dumps(res.to_json(), ensure_ascii=False, indent=2)
