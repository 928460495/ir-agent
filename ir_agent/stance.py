# -*- coding: utf-8 -*-
"""多空辩论 —— 两个子 agent 采集对立证据，裁决出带数值区间的平衡点。

**与 debate.py 的分工。** 那边批判**已成稿的正文**，抓不住「这批证据被单向
挑选过」；这边让多空双方从**同一份证据**里各自挑对自己有利的，再由裁决者在
两侧划出的区间内选一个平衡点。debate.py 仍服务第二阶段的成稿辩论，不动。

**行格式是管道分隔的四段/六段**，不是自由文本: 自由文本要靠猜，而猜错时
失败模式是「静默丢掉一条证据」—— 那比报错糟得多。
"""

from __future__ import annotations

import re

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from ir_agent import review_prompts as RP
from ir_agent.basis import Basis
from ir_agent.spread import CASE_DEF

SIDES = ("多方", "空方")
_SEP = "｜"
_NONE = ("—", "-", "", "无")


class StanceFailed(Exception):
    """多空辩论产出不可用。`raw` 带着最后一次的完整模型输出。"""

    def __init__(self, msg: str, raw: str = "") -> None:
        super().__init__(msg)
        self.raw = raw


@dataclass(frozen=True)
class Evidence:
    side: str                    # 多方 | 空方
    subject: str                 # 驱动主题（辩论①）或因子标签（辩论②）
    claim: str
    bases: list[Basis] = field(default_factory=list)
    # 代码核验不过时的说明。**空串 = 核验通过。** 不阻断 —— 见 `annotate`。
    unverified: str = ""
    # 引文出自哪里（`Document.cite()` 或「年报原文」）。核验通过时记下，
    # 门② 的人据此点开原文 —— 「核验通过」本身不告诉人该去哪看。
    source: str = ""
    # 引文在出处里**逐字**找到（`provenance.resolve` 的 `verbatim`）。spec 5.7：不要求逐字，
    # 但逐字可核的要标出来 —— 门② 的人据此区分「原话」与「转述」，转述的忠实度更需要看一眼。
    verbatim: bool = False
    # 依据段的原文（`parse_evidence` 记下）。`annotate` 据此交 `provenance.resolve` 解出处 ——
    # `Basis` 只留了引文，丢了「——出处」。
    basis_raw: str = ""


@dataclass(frozen=True)
class Balance:
    subject: str
    bear: Decimal | None         # 辩论① 三个都是 None（只有文字结论）
    mid: Decimal | None
    bull: Decimal | None
    note: str


def _num(tok: str, what: str, raw: str) -> Decimal | None:
    """把一个数值字段解析成 Decimal；破折号给 None。

    **模糊写法必须报错而不是给 None。** 「约 8%」静默变成 None 会让区间校验
    （Task 2）失去对象 —— 一个本该被拦的平衡点会因为写法模糊而通过。
    """
    t = tok.strip()
    if t in _NONE:
        return None
    pct = t.endswith("%")
    # **pp 写的是百分点数字本身**：「0.5pp」读作 0.5，与判断项 pp 因子的读法一致。
    # 贵州茅台 2026-10-17：裁决者写对了「0.5pp」，此前这里不认、还提示「请写成
    # 0.08 或 8%」，辩论② 连挂三次作废 —— 生益科技把 5.47 个百分点写成 0.0547
    # 也是被这句报错引过去的。
    pp = t.lower().endswith("pp")
    body = t[:-1] if pct else (t[:-2].rstrip() if pp else t)
    try:
        v = Decimal(body)
    except InvalidOperation as e:
        raise StanceFailed(
            f"{what} 的数值 {t!r} 解析不出来 —— 请写成可解析的数：变化率写 8% 或 "
            f"0.08，pp 写百分点数字本身（0.5 或 0.5pp，不要换成小数）；不要写「约」"
            f"「左右」这类模糊词。", raw=raw) from e
    return v / 100 if pct else v


# 「发布者《标题》（日期，分级）」——**这正是我们在提示词里展示文档的格式**
# （`Document.cite()`）。模型照抄它当依据，说明它确实读过那篇文档 —— 按 spec 5.7
# 这是合法的转述出处（不要求逐字）。生益科技 2026-10-13 试跑：一条证据写成这样，整场辩论② 作废。
_CITE = re.compile(r"《([^》]{2,})》")


def _cited_doc(basis_raw: str, corpus):
    """依据若是「《标题》」式的文档引用，按标题找语料库里的那篇。"""
    m = _CITE.search(basis_raw or "")
    if not m or corpus is None:
        return None
    from ir_agent import provenance

    # spec 5.7 第 2 步：与出处解析同一套标题匹配（去标点与「关于」「的」后包含即认）
    return provenance._by_title(m.group(1).strip(), corpus)


def parse_evidence(raw: str, *, corpus=None,
                   dropped: list[str] | None = None) -> list[Evidence]:
    """解析两侧采集到的证据。格式：`侧别｜主题｜论点｜依据`。

    **依据写不成可核验形态的那条，保留并标注，不让整场作废。** spec 定的是
    「多空证据的依据核验不阻断，核验不过的逐条标注」，理由是「实测三场辩论
    被契约杀掉（占位符缺失、裸数字……），每次损失一整场」。第一版在这里对
    缺依据直接抛异常 —— 生益科技试跑时 25 条证据里 1 条依据写成了文档标题，
    辩论② 两次模型调用白花。

    `dropped` 给了列表时，**格式**错的行（段数不对、侧别写错）也跳过并记进
    列表，而不是抛异常；不给（单元测试的直接调用）则照旧抛 —— 让格式错误在
    测试里可见。整份输出一条可用证据都没有时，无论如何都失败。
    """
    from ir_agent.assume import _basis

    out: list[Evidence] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line or _SEP not in line:
            continue
        bits = [x.strip() for x in line.split(_SEP)]
        if len(bits) != 4:
            msg = (f"每条证据必须是四段「侧别｜主题｜论点｜依据」，"
                   f"得到 {len(bits)} 段：{line[:60]}")
            if dropped is None:
                raise StanceFailed(msg, raw=raw)
            dropped.append(msg)
            continue
        side, subject, claim, basis_raw = bits
        if side not in SIDES:
            msg = f"侧别只能是「多方」或「空方」，得到 {side!r}"
            if dropped is None:
                raise StanceFailed(msg, raw=raw)
            dropped.append(f"{msg}：{line[:60]}")
            continue
        bases, prob = _basis(basis_raw)
        if prob:
            from ir_agent.provenance import ID_RE

            doc = _cited_doc(basis_raw, corpus)
            if ID_RE.search(basis_raw or ""):
                # `转述〔D:…〕〔D:…〕`（spec 2026-12-06）：编号存在与否、是否晚于研究时点、论点数字，
                # 都交 `annotate` 按编号核（那里有 as_of 与年报章节）。编号只顶替「缺少可核验的依据」：
                # 依据里别处的问题（坏占位符 `[[bad key]]〔D:…〕`）照标，不被有效编号清掉（终审 I4）
                note = "" if prob.startswith("缺少可核验的依据") else prob
                src = ""
            elif doc is not None:
                # spec 5.7（U12）：转述一篇确实存在的文档不再因「没给逐字原文」而标注；
                # 出处是否晚于研究时点、数字找不找得到，留给 `annotate`（那里才有 as_of）
                note = ""
                src = doc.cite()
            elif corpus is not None and _CITE.search(basis_raw or ""):
                from ir_agent import qual_review as _qr

                title = _CITE.search(basis_raw).group(1).strip()
                near = _qr._nearest(title, corpus)
                note = f"出处不存在：《{title}》" + (f"（最接近：{near}）" if near else "")
                src = ""
            else:
                note = f"缺少可核验的依据：{basis_raw[:60] or '（空）'}"
                src = ""
            out.append(Evidence(side=side, subject=subject, claim=claim,
                                bases=[], unverified=note, source=src,
                                basis_raw=basis_raw))
            continue
        out.append(Evidence(side=side, subject=subject, claim=claim, bases=bases,
                            basis_raw=basis_raw))
    if not out:
        raise StanceFailed("一条可用证据都没有解析出来。", raw=raw)
    return out


def parse_balance(raw: str) -> list[Balance]:
    """解析裁决者的平衡点。格式：`平衡｜主题｜空方值｜平衡值｜多方值｜理由`。"""
    out: list[Balance] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line.startswith("平衡") or _SEP not in line:
            continue
        bits = [x.strip() for x in line.split(_SEP)]
        if len(bits) != 6:
            raise StanceFailed(
                f"平衡点必须是六段「平衡｜主题｜空方值｜平衡值｜多方值｜理由」，"
                f"得到 {len(bits)} 段：{line[:60]}", raw=raw)
        _, subject, bear, mid, bull, note = bits
        from ir_agent.numcheck import strip_number_tags   # 值栏多写了 ⟨⟩ 也照读
        bear, mid, bull = (strip_number_tags(x) for x in (bear, mid, bull))
        vals = [_num(x, f"「{subject}」的平衡点", raw) for x in (bear, mid, bull)]
        given = [v is not None for v in vals]
        if any(given) and not all(given):
            raise StanceFailed(
                f"「{subject}」的三档要么全给数值、要么全写破折号，"
                f"不能只给一部分 —— 缺一个就无从校验区间。", raw=raw)
        out.append(Balance(subject=subject, bear=vals[0], mid=vals[1],
                           bull=vals[2], note=note))
    if not out:
        raise StanceFailed("一条平衡点都没有解析出来。", raw=raw)
    return out


@dataclass
class StanceResult:
    round_: str                  # "A"（预研之前）| "B"（因子采集之后）
    evidence: list[Evidence] = field(default_factory=list)
    balances: list[Balance] = field(default_factory=list)
    manual: str = ""             # 人工补写时的署名
    # 因格式错误被跳过的证据行（段数不对、侧别写错）。**跳过要说出来**，
    # 否则读的人以为模型只采了这么多。
    dropped: list[str] = field(default_factory=list)
    # 代码核对得到的疑点：量级（`unit_doubts`）、billion 换算、理由里核不上的数字
    # （`_note_number_problems`，2026-12-13）。**只标注，不驳回** —— 列入门②、交判断项审核者
    doubts: list[str] = field(default_factory=list)
    # 读回 JSON 时写坏、读不成数字的平衡值（审查 3.15）。**不进 to_json**：入口重算 doubts 时要并上它，
    # 否则被直接赋值冲掉（终审 2026-12-15 I2）
    read_doubts: list[str] = field(default_factory=list)

    @property
    def unverified(self) -> list[Evidence]:
        return [e for e in self.evidence if e.unverified]

    def by_side(self, side: str) -> list[Evidence]:
        return [e for e in self.evidence if e.side == side]

    def summary(self) -> str:
        """辩论摘要。**结论不截断** —— 它不只给人看：A 轮喂给方法论预研、B 轮喂给简报撰写。此前截到
        70 / 50 字，历史 151 条全被截断，后一步的模型只看到半句话（用户 2026-11-25）。"""
        lines = [f"多空辩论{self.round_}：多方 {len(self.by_side('多方'))} 条，"
                 f"空方 {len(self.by_side('空方'))} 条，"
                 f"平衡点 {len(self.balances)} 项"]
        if self.manual:
            lines.append(f"  ⚠ 本轮多空输入由 {self.manual} **人工补写**")
        verbatim = [e for e in self.evidence if e.verbatim]
        if verbatim:
            lines.append(f"  · {len(verbatim)} 条证据引文逐字可核（其余为转述或账本占位符，"
                         "转述是否忠实需人工看一眼）")
        if self.unverified:
            lines.append(f"  ⚠ {len(self.unverified)} 条证据代码核验不过"
                         "（已标注，未阻断，需人工复核）")
        for b in self.balances:
            if b.mid is None:
                lines.append(f"  · {b.subject}：{' '.join(b.note.split())}")
            else:
                lines.append(f"  · {b.subject}：空 {b.bear} / 平 {b.mid} / "
                             f"多 {b.bull} —— {' '.join(b.note.split())}")
        for e in verbatim:
            lines.append(f"  · [{e.side}] {e.subject}：逐字可核（{e.source or '出处见原文'}）")
        for e in self.unverified:
            lines.append(f"  ⚠ [{e.side}] {e.subject}：{e.unverified}")
        lines += [f"  ⚠ {x}" for x in self.doubts]
        if self.dropped:
            lines.append(f"  ⚠ {len(self.dropped)} 行因格式错误被跳过：")
            lines += [f"    – {x}" for x in self.dropped]
        return "\n".join(lines)

    def to_json(self) -> dict:
        return {
            "round": self.round_,
            "manual": self.manual,
            "evidence": [{"side": e.side, "subject": e.subject, "claim": e.claim,
                          "bases": [b.ref for b in e.bases],
                          "quotes": [b.quote for b in e.bases],
                          "unverified": e.unverified,
                          "source": e.source,
                          "verbatim": e.verbatim} for e in self.evidence],
            "dropped": list(self.dropped),
            "doubts": list(self.doubts),
            "balances": [{"subject": b.subject,
                          "bear": None if b.bear is None else str(b.bear),
                          "mid": None if b.mid is None else str(b.mid),
                          "bull": None if b.bull is None else str(b.bull),
                          "note": b.note} for b in self.balances],
        }

    @classmethod
    def from_json(cls, d: dict) -> "StanceResult":
        """**占位符类依据的 `quote` 本来就是空串。**

        写成 `Basis.report(q)` 会在读回时抛 `InvalidBasis`（`basis.py:75`
        对空引文直接拒绝）—— 而读回发生在 `run_assume` 的开头，等于
        `stance_b.json` 一落盘就再也读不回来。按 `ref` 的形状分派，
        两者都给不出来的那一条跳过而不是崩掉整份文件。
        """
        evs = []
        for x in d.get("evidence") or []:
            bases = []
            for r, q in zip(x.get("bases") or [], x.get("quotes") or []):
                if (r or "").startswith("[["):
                    bases.append(Basis.fact(r))
                elif (q or "").strip():
                    bases.append(Basis.report(q))
            evs.append(Evidence(side=x["side"], subject=x["subject"],
                                claim=x.get("claim", ""), bases=bases,
                                unverified=x.get("unverified", ""),
                                source=x.get("source", ""),
                                verbatim=bool(x.get("verbatim", False))))
        bals, bad = [], []
        for x in d.get("balances") or []:
            def g(k, x=x):
                if x.get(k) in (None, ""):
                    return None
                try:
                    v = Decimal(str(x[k]))
                    if v.is_finite():
                        return v
                except (InvalidOperation, ValueError, TypeError):   # 人在门② 写成「8%」：置空，不崩（审查 3.15）
                    pass
                bad.append(f"平衡值「{x.get('subject', '')}」{k} 写成「{x[k]}」，读不成数字，已置空")
                return None
            bals.append(Balance(subject=x["subject"], bear=g("bear"),
                                mid=g("mid"), bull=g("bull"),
                                note=x.get("note", "")))
        return cls(round_=d.get("round", ""), evidence=evs, balances=bals,
                   manual=d.get("manual", ""),
                   dropped=list(d.get("dropped") or []),
                   doubts=list(d.get("doubts") or []) + bad, read_doubts=bad)


def check_interval(balances: list[Balance]) -> list[str]:
    """平衡值必须落在两侧划出的区间内。返回问题列表，空列表 = 通过。

    **裁决者不能自己造数，它只能在两侧给出的区间里选。** 这是这套设计里
    唯一能确定性保证的东西 —— 平衡点对两侧可问责。若允许它越界，「平衡点」
    就变成第三个独立观点，而那个观点没有任何一侧为它背书。

    端点算通过：平衡点取在端点上是合法结论（一侧完全说服了裁决者）。
    纯文字的平衡点（辩论①）跳过 —— 这条检查对它无从适用。

    **不管两侧谁大谁小。** 此前空方值高于多方值即判「倒挂、搞反了」—— 暗含
    「数值越大越利好」。贵州茅台 2026-10-17：「拖累」类因子按幅度写，空方（拖累
    大）数值更大，辩论② 连挂三次作废。因子往哪个方向算悲观，代码判断不了；符号
    与分解式是否对得上，交判断项审核者的 [平衡点]、[取值] 判断。
    """
    out: list[str] = []
    for b in balances:
        if b.mid is None or b.bear is None or b.bull is None:
            continue                     # 端点读不成数字已记 read_doubts（终审 2026-12-15 I2），区间无从核起
        lo, hi = sorted((b.bear, b.bull))
        if not (lo <= b.mid <= hi):
            out.append(f"「{b.subject}」的平衡值 {b.mid} 落在两侧区间 "
                       f"[{b.bear}, {b.bull}] 之外 —— 裁决者只能在两侧给出的"
                       f"区间里选，不能自己造一个数")
    return out


def _unchecked_missing(text: str, sources: list[str]) -> list[str]:
    """没声明（不在 ⟨⟩、引号、算式里）、且在 `sources` 里也找不到的数字（数字声明制 Task 4 裁决）。"""
    from ir_agent import numcheck

    pages = [numcheck.page_form(s) for s in sources]
    return [n for n in numcheck.undeclared(text)
            if not any(numcheck.has_number(p, n) for p in pages)]


def _num_problems(claim: str, texts: list[str], ledger, as_of, refs: str = "") -> list[str]:
    """论点里**声明过**的数字（⟨⟩、引号、算式）要能在所引出处，或本条占位符（论点里写的、依据列里
    挂的）的渲染值里找到（U1–U4）。没声明的数字在出处里也找不到的，标一条「未核数字」交门② 的人看
    （裁决者看不到这些标注，spec 2026-12-07 Task 4 裁决）。`refs` 是依据列里的占位符文字。"""
    from ir_agent import numcheck
    from ir_agent.qual_review import _fmt_refs

    sources = list(texts) + _fmt_refs(claim + " " + refs, ledger, as_of)
    out = [f"{i.kind}：{i.detail}" for i in numcheck.check(
        claim, sources, refs=numcheck.ref_values(claim, ledger, as_of))]
    if (miss := _unchecked_missing(claim, sources)):
        out.append(f"未核数字：{'、'.join(miss)}（没加 ⟨⟩，出处里也找不到，请看是不是数据）")
    return out


def _doc_cite(d) -> str:
    """门② 的人据此点开原文：语料库文档给 `cite()`；年报章节给「年报·章节」，整份年报给「年报原文」。"""
    c = getattr(d, "cite", None)
    if callable(c):
        return c()
    title = getattr(d, "title", "") or ""
    return title if "·" in title else "年报原文"


def annotate(evs: list[Evidence], *, ledger, as_of, body: str = "",
             corpus=None, evidence=None, context: str = "",
             sections: dict[str, str] | None = None, annual_tag: str = "年报") -> list[Evidence]:
    """逐条核验证据的依据，**核验不过的打标记，不丢弃、不驳回**。

    为什么不阻断: 实测三场辩论被占位符契约杀掉，每次损失一整场。这个项目
    已经有一个现成的折中 —— 判断项那边的「N 行依据未能逐字核验（已标注，
    未阻断，需人工复核）」。核验+标注不降低成功率，又保留检出能力。

    **引文不要求逐字**（spec 5.7 / U12）。出处交 `provenance.resolve` 解：代码只拦
    「出处不存在：」「出处晚于研究时点：」两件事；引文在出处里逐字找到的标
    `verbatim`（摘要显示「逐字可核」），转述一篇存在且不晚于研究时点的出处**不算**
    未核验 —— 转述忠不忠实交人看。论点里的数字再按 U1–U4 对出处原文核一遍
    （`numcheck`，中文数字与阿拉伯数字互认），找不到的写进 `unverified`。

    **引文类依据对着什么核验。** 辩论没有「正文」—— 第一版把引文拿去和空串
    比（`body=""`），于是所有引文都判「在正文中找不到 —— 与凭空捏造无异」。
    生益科技试跑辩论① 的 10 条标注里：2 条逐字出现在语料库里（冤枉的），
    8 条引的是**本系统自己的定性分析结论**（「周期定位：衰退」「政策取向：
    宽松」）。现在：

    - 核验面用 `evidence`（`attribution.Evidence`，**撰写简报时用的同一个**：
      年报正文 + 语料库）。找到就核验通过，并记下出处供门② 点开
    - 只在 `context`（喂给辩手的本系统分析结论）里找到 —— **单独标出**：
      那是循环论证，不是证据；但也不是捏造，不能那么说
    - 哪里都找不到才说找不到
    - 占位符与外部资料（URL+引文）照旧走 `basis.validate`
    - 依据在解析时就写不成（`bases` 为空）的，保留解析时的标注
    - 依据带资料编号（`「原文」〔D:…〕`、`转述〔D:…〕`、`〔年报·章节〕`，spec 2026-12-06）：整段依据交
      `provenance.resolve` 按编号核，不再按《标题》改写；`sections` / `annual_tag`（美股 "10-K"）让章节编号查得到
    """
    from ir_agent import provenance
    from ir_agent.basis import BasisKind, validate
    from ir_agent.sources.external import norm

    ctx = norm(context or "")
    plain = norm(body or "")
    corp = getattr(evidence, "corpus", None) if evidence is not None else None
    corp = corp if corp is not None else corpus
    annual = (getattr(evidence, "annual", "") or "") if evidence is not None else ""
    out: list[Evidence] = []

    excerpts = annual

    def _resolve(sentence):
        return (provenance.resolve(sentence, corp, annual=annual, as_of=as_of,
                                   sections=sections, annual_tag=annual_tag)
                if as_of is not None else provenance.Resolved())

    for e in evs:
        # 引文出自年报摘录以外的正文：只把这几句补进来，不把整章拿去核数字
        annual = "\n".join([excerpts, *(b.quote for b in e.bases or () if b.quote and b.kind is BasisKind.REPORT
                                         and hasattr(evidence, "in_full") and evidence.in_full(b.quote))]).strip()
        if not e.bases:
            if provenance.ID_RE.search(e.basis_raw or ""):     # 解析时的标注由 _annotate_ids 并入
                out.append(_annotate_ids(e, _resolve(e.basis_raw), ledger=ledger, as_of=as_of))
                continue
            out.append(_annotate_titled(e, corpus=corp, ledger=ledger, as_of=as_of))
            continue
        probs: list[str] = []
        src = ""
        texts: list[str] = []
        flags: list[bool] = []
        rest = []
        for b in e.bases:
            if b.kind is not BasisKind.REPORT:
                rest.append(b)
                continue
            q = norm(b.quote)
            raw = e.basis_raw or ""
            if (provenance.ID_RE.search(raw) or provenance._CITE.search(raw)
                    or provenance._URL.search(raw)):
                sentence = raw              # 有编号时整段交编号路径，不走下面的《标题》改写
            elif provenance._TITLE.search(raw):
                # 引文后写了《标题》（括号、前置都行）：当作声明的出处，同「——《标题》」
                sentence = f"「{b.quote}」——《{provenance._TITLE.search(raw).group(1)}》"
            else:
                sentence = f"「{b.quote}」"
            r = _resolve(sentence)
            hit = evidence.find(b.quote) if evidence is not None else None
            if r.problems:
                probs += r.problems
            elif r.docs:
                src = src or _doc_cite(r.docs[0])
                texts += [getattr(d, "text", "") or "" for d in r.docs]
                flags.append(r.verbatim)
            elif hit:
                src = src or hit
                texts.append(annual if hit == "年报原文" else b.quote)
                flags.append(True)
            elif q and q in plain:
                src = src or "正文"
                texts.append(body)
                flags.append(True)
            elif q and q in ctx:
                probs.append(f"引的是本系统的分析结论「{b.quote[:30]}」，不是原始"
                             "资料（循环论证）—— 请人工判断这条论点另有何据")
            else:
                probs.append(f"出处不存在：引文「{b.quote[:30]}」在年报与语料库里都"
                             "找不到")
        if rest:
            probs += validate(rest, ledger, body, as_of, corpus=corpus)
        if not probs and as_of is not None:
            refs = " ".join(b.ref for b in rest if b.kind is BasisKind.FACT)
            probs += _num_problems(e.claim, texts, ledger, as_of, refs)
        out.append(Evidence(side=e.side, subject=e.subject, claim=e.claim,
                            bases=e.bases, source=src,
                            verbatim=bool(flags) and all(flags) and not probs,
                            basis_raw=e.basis_raw,
                            unverified="；".join(probs)[:300] if probs else ""))
    return out


def _annotate_ids(e: Evidence, r, *, ledger, as_of) -> Evidence:
    """依据只有编号、没有引文（`转述〔D:…〕`）的那条：出处问题照标；出处都在时核论点数字。"""
    from dataclasses import replace

    probs = list(r.problems)
    if not probs and as_of is not None:
        probs = _num_problems(e.claim, [getattr(d, "text", "") or "" for d in r.docs], ledger, as_of)
    # 解析时已标的问题（坏占位符等）在前，编号核出的问题在后；再跑一遍不叠加（终审 I4）
    pre = [x for x in (e.unverified or "").split("；") if x]
    probs = pre + [p for p in probs if p not in pre]
    src = _doc_cite(r.docs[0]) if r.docs else ""
    return replace(e, source=src, verbatim=False, unverified="；".join(probs)[:300] if probs else "")


def _annotate_titled(e: Evidence, *, corpus, ledger, as_of) -> Evidence:
    """依据只写了「《标题》」式文档引用（`parse_evidence` 已认出文档）的那条：
    补查出处是否晚于研究时点、论点数字在不在那篇文档里。解析时已标注的原样保留。"""
    from dataclasses import replace

    if e.unverified or not e.source or as_of is None:
        return e
    doc = _cited_doc(e.basis_raw, corpus)
    if doc is None:
        return e
    pub = getattr(doc, "published", None)
    if pub is not None and pub > as_of:
        probs = [f"出处晚于研究时点：{doc.title}（{pub}，研究时点 {as_of}）"]
    else:
        probs = _num_problems(e.claim, [getattr(doc, "text", "") or ""], ledger, as_of)
    return replace(e, unverified="；".join(probs)[:300])


_RULES_COMMON = """本轮为内部研究评审。你的产出只进辩论记录，不进研报正文。

**格式严格如下，每条一行，用全角竖线分隔，不要表格、不要编号：**

  <侧别>｜<主题>｜<论点>｜<依据>

  例（只示意写法）：多方｜覆铜板价格｜建滔宣布涨价 ⟨10%⟩｜「建滔积层板宣布覆铜板价格上调10%」〔编号〕

依据只能是三种之一：
  · 账本占位符    [[字段@期间]]
  · 资料引文      「原文」〔编号〕（能逐字就逐字；概括须不走样，数字照抄）
  · 转述          转述〔编号〕〔编号〕

引公告、研报、网页、年报时，依据写原文引文加编号：`「原文」〔编号〕`，编号照抄下面「语料库原文」每篇前标的那个；整份年报写 `〔年报〕`。不要只写文档标题，也不要自己写标题或网址当出处。

**依据是这套机制的全部价值所在。** 给不出依据的论点请直接不写 —— 写了会被
标注为「代码核验不过」并原样交给人复核，那对谁都没有帮助。

""" + RP.NUMBER_RULES

_BULL = _RULES_COMMON + """
你的角色是**多方**，相当于投行里写看多报告的分析师。从下面给定的证据里，挑出**支持更高估值**的材料。

只挑你能找到依据的。不要编造，不要为了凑数把中性的材料说成利好。
每个主题先想清楚空方最强的论点是什么，你的论点要能正面回应它，不要挑软柿子。
每条用「多方」开头。
"""

_BEAR = _RULES_COMMON + """
你的角色是**空方**，相当于投行里写看空报告的分析师。从下面给定的证据里，挑出**不利于估值**的材料。

只挑你能找到依据的。不要编造，不要为了凑数把中性的材料说成利空。
每个主题先想清楚多方最强的论点是什么，你的论点要能正面回应它，不要挑软柿子。
每条用「空方」开头。
"""

_JUDGE_A = """你的角色是**裁决者**，相当于投行研究部主持多空辩论的研究总监。多空两侧各自挑出了材料，请就
每个主题给出一个双方都能接受的平衡判断。

**本轮还没有因子分解式，因此只给文字结论，三个数值位一律写破折号：**

  平衡｜<主题>｜—｜—｜—｜<平衡判断>

平衡判断要说清：多方的哪一条成立、空方的哪一条成立、合起来指向什么方向。
再写一句：这项争议的胜负由哪个可观察的指标判定、大约何时能看到。
依据走样的论点（夸大、偷换时间或范围、原文没有的结论）不采信，在平衡判断里点明。
""" + RP.NUMBER_RULES

_JUDGE_B = """你的角色是**裁决者**。多空两侧各自挑出了材料，请就每个因子给出
三档取值。

  平衡｜<因子>｜<空方值>｜<平衡值>｜<多方值>｜<理由>

**硬性约束：平衡值必须落在空方值与多方值之间**（端点可取）。你不能自己造一个
区间外的数 —— 平衡点要对两侧可问责。

空方值、多方值就是这个因子的悲观、乐观取值。""" + CASE_DEF + """

**每个因子按它自己标明的单位填**（见上面的因子清单，取值会直接代入分解式）：
pp 填百分点数字本身，+1.4 个百分点写 1.4 或 1.4pp，不写 0.014，也不写 1.4%；
变化率、比例写 8% 或 0.08；其他单位按原数写。
**取值是全年口径的年度值**：单季同比、环比、年初至今的数要先换算成全年；换算
不了就在理由里写明，不要直接填。每条公式下注明了其中的因子是相对上一年的逐年
变动还是相对基期的累计值，照公式下注明的参照点填；相对基期累计的不要再换算。分解式写明的陷阱逐条对照，与陷阱冲突的取值不要用。
数值要能直接解析，不要写「约」「左右」。
理由里写清：这项争议的胜负由哪个可观察的指标判定、大约何时能看到；依据走样的论点不采信。
平衡值要能用历史基率（本公司近几年的实际、同业的增速分布）解释；明显偏离的，理由里写明为什么。
理由里的数字只能写语料库原文、可用事实或你自己这一行三档数值里有的数，不要自己估一个。
空方值、平衡值、多方值三栏只写数值，不加 `⟨⟩`（那是你的判断，不是引用）；理由里引用的原文数据才加。
""" + RP.NUMBER_RULES


def _debater_rules(base: str, annual_tag: str = "年报") -> str:
    """辩手规则（`_BULL` / `_BEAR`）按年报标签出示例：美股辩手被教 `〔10-K〕`，不教 `〔年报〕`（Task 3 裁定）。"""
    return base if annual_tag == "年报" else base.replace("〔年报〕", f"〔{annual_tag}〕")


def _corpus_block(corpus) -> str:
    """语料库原文，喂给辩手。与 `strategy` / `value_chain` / `macro_view`
    同一种渲染（分级规矩 + 每篇的引用行与截断正文）、同一份文档
    （`prompt_docs()`）。"""
    if corpus is None or not getattr(corpus, "docs", None):
        return ""
    from ir_agent.sources.external import TIER_LABEL, TIER_RULE

    docs = corpus.prompt_docs()
    lines = []
    for t in sorted({d.tier for d in docs}, key=lambda t: t.value):
        lines.append(f"  [{TIER_LABEL[t]}] 的可引用范围：{TIER_RULE[t]}")
    for d in docs:
        lines.append(f"  ——【{TIER_LABEL[d.tier]}】〔{corpus.ref_of(d)}〕 {d.cite()}")
        lines.append("  " + d.for_prompt().replace("\n", "\n  "))
    return "\n".join(lines)


PP_UNITS = frozenset({"pp", "百分点", "个百分点", "pct"})
PP_TINY = Decimal("0.2")          # 三档绝对值都小于它的百分点因子，多半是按小数填的
RATE_BIG = Decimal("5")           # 变化率、比例三档绝对值都不小于它（500%），多半是按百分数填的
FALLBACK_UNITS = {"营收增速": "变化率", "毛利率": "比例"}      # 不分解时辩论② 的两项（`assume.DRIVERS`）
_PP_HOW = "填百分点数字本身，+1.4 个百分点写 1.4 或 1.4pp，不写 0.014，也不写 1.4%"


def _is_rate(unit: str) -> bool:
    """按小数参与计算的单位：变化率（含「变化率（小数）」）、比例、百分比。"""
    return unit in ("%", "百分比", "比例") or unit.startswith("变化率") or "小数" in unit


def _how(unit: str) -> str:
    if unit in PP_UNITS:
        return _PP_HOW
    if unit == "比例":
        return "55% 写 55% 或 0.55，不写 55"
    if _is_rate(unit):
        return "+8% 写 8% 或 0.08，不写 8"
    return f"按原数填（单位 {unit}）"


def _norm(s: str) -> str:
    return re.sub(r"[（(][^）)]*[）)]|\s+", "", s or "")


def units_of(meth) -> dict[str, str]:
    """辩论② 各因子的单位，完整名与短名都能查。没有分解式时是两项回退。"""
    if meth is None:
        return dict(FALLBACK_UNITS)
    out: dict[str, str] = {}
    for f in meth.factors():
        out[f.label] = f.unit
        if getattr(f, "short", ""):
            out.setdefault(f.short, f.unit)
    return out


def _unit_for(subject: str, units: dict[str, str]) -> str | None:
    """平衡点的因子名 → 单位。裁决者常把完整名缩写：依次试原文、去括号、短名、前缀；
    前缀同时命中单位不同的因子就当对不上，不猜。"""
    if subject in units:
        return units[subject]
    n = _norm(subject)
    if not n:
        return None
    hit = {u for k, u in units.items() if _norm(k) == n}
    if not hit and len(n) >= 2:
        hit = {u for k, u in units.items()
               if len(_norm(k)) >= 2 and (_norm(k).startswith(n) or n.startswith(_norm(k)))}
    if not hit:                       # 主名（首个标点前）相同：括号嵌套、逗号后的补充说明不影响
        c = _core(subject)
        hit = {u for k, u in units.items() if len(c) >= 4 and _core(k) == c}
    return hit.pop() if len(hit) == 1 else None


def _core(s: str) -> str:
    return re.split(r"[，,（(；;：:]", (s or "").strip(), maxsplit=1)[0].replace(" ", "")


def corpus_text(corpus, as_of=None) -> str:
    """语料库全文。给了 `as_of` 就只取不晚于它的文档 —— 晚于研究时点的文档当数字来源是未来函数。"""
    return "\n".join(getattr(d, "text", "") or "" for d in (getattr(corpus, "docs", None) or [])
                     if as_of is None or getattr(d, "published", None) is None
                     or d.published <= as_of)


def unit_doubts(balances: list[Balance], units: dict[str, str]) -> list[str]:
    """平衡点的量级核对。**只报疑点，不驳回**：真有 0.1 个百分点的变动、真有五倍的增长，由判断项审核者判。"""
    if not units:
        return []
    out = []
    for b in balances:
        if b.mid is None:
            continue
        unit = _unit_for(b.subject, units)
        if unit is None:
            out.append(f"平衡点「{b.subject}」对不上分解式里的任何因子，单位无从核对 —— 由判断项审核者对照因子清单")
            continue
        vals = [v for v in (b.bear, b.mid, b.bull) if v is not None]
        top = max(abs(v) for v in vals)
        tri = " / ".join("—" if v is None else str(v) for v in (b.bear, b.mid, b.bull))
        if unit in PP_UNITS and 0 < top < PP_TINY:
            t = f"{(top * 100).normalize():f}"
            out.append(f"「{b.subject}」单位是{unit}，三档 {tri} 疑似按小数填写"
                       f"（若本意是 {t} 个百分点，应写 {t}）—— 代码没有改动，由判断项审核者判断")
        elif _is_rate(unit) and min(abs(v) for v in vals) >= RATE_BIG:
            t = f"{top.normalize():f}"
            out.append(f"「{b.subject}」单位是{unit}，三档 {tri} 疑似按百分数填写"
                       f"（若本意是 {t}%，应写 {t}% 或 {(top / 100).normalize():f}）—— 代码没有改动，由判断项审核者判断")
    return out


def _clean(s) -> str:
    """简报里不能出现证据行的分隔符：辩论者照抄时会被当成格式错误的证据行。"""
    return str(s).replace("｜", "/").replace("|", "/")


def _reference(formula: str) -> str:
    """公式本身决定因子的参照点：`上期(…)` 是逐年变动，`基期(…)` 是相对基期累计。不能按模式名猜 ——
    「变化」只说明因子是变动量；历史 13 份变化模式里营收公式 11 份用的是上期。"""
    prev, base = "上期(" in formula, "基期(" in formula
    if prev and base:
        return "这条式子同时用到上期与基期，因子按各自完整名的定义填"
    if base:
        return "这条式子里的因子是相对基期的累计值，按定义填，不要再换算成每年的变动"
    if prev:
        return "这条式子里的因子是相对上一年的逐年变动（每年各填当年的变动），不要填累计值"
    return ""


def factor_brief(meth, year_frame: str = "") -> str:
    """辩论② 要看的分解式：模式、两条公式、常量，每个因子的短名、单位、填法与数据线索，作者写明的陷阱。
    `year_frame`（#4）：第 0 年 / 第 1 年口径，放在最前面。"""
    if year_frame:
        return f"**年份口径**\n{year_frame}\n\n" + factor_brief(meth)
    if meth is None:
        return "\n".join(["**本轮两项**（不分解，逐项按单位填）"]
                         + [f"- {k}；单位 {u}；{_how(u)}" for k, u in FALLBACK_UNITS.items()])
    model = getattr(meth, "model", None)
    lines = ["**分解式**（取值直接代入下面的公式，口径与单位必须一致）"]
    mode = getattr(model, "mode", "")
    if mode:
        lines.append(f"- 模式：{mode}" + {"变化": "（因子是变动量，参照点见每条公式下的注明）",
                                         "水平": "（因子是当年的水平值）",
                                         "分业务线": "（公式里读 上期(…) 的线，因子是变动量；其余的线，因子是当年的水平值）"}.get(mode, ""))
    for text in (model.explain() if model is not None else []):
        if text:
            lines.append(f"- {_clean(text)}")
            if mode != "水平" and (ref := _reference(text)):
                lines.append(f"  {ref}")
    for c in getattr(model, "constants", None) or []:
        lines.append(f"- 常量 {_clean(c.name)} = {c.value}")
    lines += ["", "**因子清单**（公式里用短名；平衡行的因子名照抄完整名，逐个按单位填）"]
    for f in meth.factors():
        name = f"{f.short}（{f.label}）" if getattr(f, "short", "") and f.short != f.label else f.label
        lines.append(f"- {_clean(name)}；单位 {f.unit}；{_how(f.unit)}"
                     + (f"；数据线索：{_clean(f.source_hint)}" if f.source_hint else ""))
    if getattr(meth, "pitfalls", None):
        lines += ["", "**分解式作者写明的陷阱**（取值前逐条对照）"]
        lines += [f"- {_clean(x)}" for x in meth.pitfalls]
    return "\n".join(lines)


def template_json(round_: str, subjects: list[str]) -> dict:
    """人工补写的待填模板。**代码给模板，不让人猜格式。**

    猜错格式的失败模式是「填完还是读不回」—— 人白做一遍工，而错在我们没给
    底本。
    """
    return {
        "round": round_,
        "manual": "",
        "evidence": [{"side": "多方", "subject": s, "claim": "",
                      "bases": [], "quotes": [], "unverified": ""}
                     for s in subjects],
        "balances": [{"subject": s, "bear": None, "mid": None, "bull": None,
                      "note": ""} for s in subjects],
    }


def run_stance(client, *, round_: str, subjects: list[str], context: str,
               catalog, ledger, as_of, body: str = "", corpus=None,
               max_attempts: int = 3, brief: str = "",
               units: dict[str, str] | None = None, annual_tag: str = "年报",
               sections: dict[str, str] | None = None) -> StanceResult:
    """跑一轮多空辩论：多方采证 → 空方采证 → 裁决平衡点。

    `round_` 为 "A" 时裁决只给文字结论（预研之前没有因子）；为 "B" 时给三档
    数值并强制区间校验。

    `brief` 是分解式（`factor_brief`），只在 B 轮给，三个角色都看；`units` 用于核对
    百分点因子的量级。`annual_tag`（美股 "10-K"）定辩手规则里整份年报的编号写法；`sections`
    （章节名 → 正文）交 `annotate` 核 `〔年报·章节〕` / `〔10-K·章节〕`。

    失败抛 `StanceFailed`，`raw` 带最后一次输出 —— 调用方据此落盘，人工补写
    时有底本可改。

    **`max_attempts` 管的不是「失败还是交人工」**，两者都会发生、只是先后：
    驳回重写是模型自己纠错，连续 `max_attempts` 次不行才落盘模板、停下来等人
    （`full._stop_for_manual`）。取 3 而不是 2，因为多一次模型重试约 $0.3，
    而交给人工的代价是一个人手写一份 JSON；`methodology.research` 的默认值
    同样是 3。
    """
    import sys

    facts = catalog.render_for_prompt()
    topics = "、".join(subjects)
    # **语料库原文必须给。** spec：「双方拿到同一份证据（事实清单 + 语料库 +
    # 定性结论）」。第一版只给了事实与 `context`（本系统的定性分析摘要），
    # 辩手于是只能引我们自己的结论 —— 生益科技试跑辩论① 被标注的 10 条里
    # 8 条就是这么来的。给的是 `corpus.prompt_docs()`：与定性三节**同一份**
    # 按档排好的文档，双方拿同一份。
    docs = _corpus_block(corpus)
    ctx = (f"\n**本轮要覆盖的{'因子' if round_ == 'B' else '主题'}**\n{topics}\n"
           + (f"\n{brief}\n" if brief and round_ == "B" else "")
           + f"\n**可用事实**\n{facts}\n"
           + (f"\n**语料库原文**\n{docs}\n" if docs else "")
           + f"\n**本系统的定性分析结论**（供参考；**它们不是证据**，"
             f"请引上面的原文或事实）\n{context}\n")

    from ir_agent import shared
    # 三方拿的是同一份证据：放进材料会话，各自分叉（默认关闭）；要覆盖的主题、分解式留在提示词里
    client = shared.wrap(client, [facts, docs, context])
    print(f"多空辩论{round_}：多方采证…", file=sys.stderr)
    bull_raw = client(_debater_rules(_BULL, annual_tag) + ctx)
    print(f"多空辩论{round_}：空方采证…", file=sys.stderr)
    bear_raw = client(_debater_rules(_BEAR, annual_tag) + ctx)
    dropped: list[str] = []
    evs = annotate(parse_evidence(bull_raw + "\n" + bear_raw, corpus=corpus,
                                  dropped=dropped),
                   ledger=ledger, body=body, as_of=as_of, corpus=corpus,
                   evidence=getattr(catalog, "evidence", None), context=context,
                   sections=sections, annual_tag=annual_tag)
    # **一方没有任何可用证据，这场辩论就没有意义** —— 裁决者只看到一面之词。
    # 比「总数为零才失败」更严：25 条全是多方的，同样不是辩论。
    for side in SIDES:
        if not any(e.side == side for e in evs):
            raise StanceFailed(f"{side}一条可用证据都没有 —— 单边的材料"
                               "裁决不出平衡点", raw=bull_raw + "\n" + bear_raw)

    listed = "\n".join(f"{e.side}｜{e.subject}｜{e.claim}" for e in evs)
    base = ((_JUDGE_A if round_ == "A" else _JUDGE_B) + ctx
            + f"\n**两侧挑出的材料**\n{listed}\n")
    # `raw` 要在循环外先绑定：`max_attempts` 若被传成 0，下面那句
    # `raise StanceFailed(..., raw=raw)` 会是 UnboundLocalError —— 本会话
    # 已经因为一个同形的 UnboundLocalError 崩掉过一整轮实跑。
    prompt, last, raw = base, "", ""
    for _ in range(max_attempts):
        print(f"多空辩论{round_}：裁决平衡点…", file=sys.stderr)
        raw = client(prompt)
        try:
            bals = parse_balance(raw)
        except StanceFailed as e:
            last = str(e)
            prompt = f"{base}\n---\n**上一稿被驳回**：{last}\n请据此重写全部行。\n"
            continue
        # 只有区间越界驳回重写（裁决者不能自己造数）；理由里核不上的数字记入疑点，交门② 与
        # 判断项审核者（2026-12-13 审核分工重整：此前三次不过整场辩论作废）
        probs = check_interval(bals)
        if not probs:
            return StanceResult(round_=round_, evidence=evs, balances=bals,
                                dropped=dropped,
                                doubts=unit_doubts(bals, units or {})
                                + _note_number_problems(bals, corpus, facts, as_of, units,
                                                        ledger=ledger))
        last = "；".join(probs)
        prompt = f"{base}\n---\n**上一稿被驳回**：{last}\n请据此重写全部行。\n"
    raise StanceFailed(f"连续 {max_attempts} 次给不出可用的平衡点：{last}", raw=raw)


def _own_values(b: Balance, units: dict[str, str] | None) -> list[str]:
    """本行三档数值的写法。×100 的百分数写法只给比例类单位；pp 等单位的 1.4 不能让「140」通过（U1）。"""
    unit = _unit_for(b.subject, units or {})
    return [x for v in (b.bear, b.mid, b.bull) if v is not None
            for x in ((str(v), f"{(v * 100).normalize():f}%")
                      if unit is not None and _is_rate(unit) else (str(v),))]


def _note_number_problems(bals: list[Balance], corpus, facts: str, as_of=None,
                          units: dict[str, str] | None = None, ledger=None) -> list[str]:
    """平衡点理由里的数字（U1–U4）：只能出自语料库全文、事实目录渲染，或本行自己的三档数值
    （理由常复述「取 8%」）。占位符 `[[key@期间]]` 豁免；算式里的占位符按 `ledger` 的账本值重算。

    返回的是**疑点**（2026-12-13 审核分工重整）：不驳回，进 `StanceResult.doubts`，列入门② 并交
    判断项审核者判断。"""
    from ir_agent import numcheck

    out: list[str] = []
    base = [corpus_text(corpus, as_of), facts or ""]
    for b in bals:
        own = _own_values(b, units)
        # 理由没有审核者、又会进判断项的数字来源：按「格式即声明」全核，没加 ⟨⟩ 的也核（终审 I3）
        for i in numcheck.check(b.note, base + [" ".join(own)], strict=True,
                                refs=numcheck.ref_values(b.note, ledger, as_of)):
            out.append(f"「{b.subject}」的理由里{i.kind}：{i.detail}"
                       "（对照语料库原文、可用事实与本行三档数值）")
    return out



def load_manual(path, *, round_: str, by: str) -> StanceResult:
    """读回人工补写的多空输入。

    **区间校验对人和模型一视同仁。** 它守的是「平衡点对两侧可问责」，与谁
    填的无关 —— 人也会填错，而填错的后果和模型填错一样。

    未填的模板（全 None 的平衡点）判为「还没填」而不是「没有输入」：
    「没有」这条路已经被取消，每份研报的多空输入要么来自模型、要么来自人。
    """
    import json
    from pathlib import Path

    if not by.strip():
        raise StanceFailed("人工补写必须给出署名（--accept-manual 需配合 "
                           "--verified-by/--reviewed-by）—— 要有人负责才"
                           "谈得上「已补写」。")
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    r = StanceResult.from_json(d)
    r.round_, r.manual = round_, by.strip()
    if round_ == "B" and not any(b.mid is not None for b in r.balances):
        raise StanceFailed(f"{path} 的平衡点还没填 —— 模板里的三档仍是空的。")
    probs = check_interval(r.balances)
    if probs:
        raise StanceFailed("人工补写的平衡点不合法：" + "；".join(probs))
    return r
