"""多空辩论 —— 范围收窄到纯基本面后，唯一的系统性证伪机制。

**辩论的价值在证伪，不在多产出散文。** 所以这里不做「多头再夸一遍」，
而是三方: 质疑者提出挑战 → 分析师回应 → 裁决者判定哪些成立。

挑战必须**指向原文的具体片段**并归类，否则「风险依然存在」这类空话会淹没
真问题。实测两类才是该抓的:

  · 逻辑错误 —— 茅台正文写「净利润降幅小于营收降幅」，实际是大于
  · 无据断言 —— 招行正文写「历史周期中常见的两位数水平」，事实清单里没有

第二类尤其重要: 占位符契约拦得住编造的**数字**，拦不住编造的**背景**。

轮次由计数器控制，不问模型「够了吗」（见架构手册原理 4）。
占位符契约对所有参与者一视同仁 —— 质疑者与裁决者同样不得写裸数字。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable

from ir_agent import sentences as S
from ir_agent.analyst import (PLACEHOLDER_RULES, FactCatalog,
                              _violations, is_bare_number,
                              is_fabrication)

Client = Callable[[str], str]

_CHALLENGE = re.compile(
    r"\[挑战\s*(\d+)\]\s*类型[：:]\s*(?P<kind>[^\n]+)\n"
    r"(?:原文[：:]\s*(?P<passage>[^\n]+)\n)?"
    r"质疑[：:]\s*(?P<body>.+?)(?=\n\s*\[挑战|\Z)",
    re.S)
# 列表编号在任何写法下都是**结构**不是内容，审计裸数字前必须剥掉 ——
# 否则每一稿都会因自己的编号被驳回，辩论走不出第一轮。实测同一 prompt
# 两次运行用了不同格式（[挑战 1] 与裸编号），只剥一种不够。
# 但不能剥过头: 「1688.38 亿元」「4.50%」「2025 年」都必须留下。
_STRUCT = re.compile(
    r"\[(?:挑战|裁决)?\s*\d{1,2}\]"          # [挑战 1] / [裁决 2] / [1]
    r"|(?:挑战|裁决)\s*\d{1,2}(?=[：:\s])"      # 挑战 1： / 裁决 2
    r"|^\s*\d{1,2}\s*[.、)）](?=\s|\S)",       # 行首 3. / 2、 / 1)
    re.M)


def strip_structure(text: str) -> str:
    """剥掉列表编号等结构标记，保留内容中的真实数字。"""
    return _STRUCT.sub(" ", text)
_VERDICT = re.compile(r"\[裁决\s*(\d+)\]\s*(?P<stand>成立|不成立)\s*(?P<why>.*?)"
                      r"(?=\n\s*\[裁决|\Z)", re.S)
# 裁决里可选的「句：S12」或「句：S3,S7」（裁决者替对不上句子的挑战补写句号）
_VERDICT_SENTS = re.compile(r"句[：:]\s*(S\d+(?:\s*[,，、]\s*S?\d+)*)\s*[，,；;]?")


class DebateRefused(Exception):
    """参与者反复违反占位符契约，中止辩论。"""


class ChallengeKind(str, Enum):
    LOGIC = "逻辑错误"
    UNSOURCED = "无据断言"
    IGNORED = "反面证据被忽略"
    ASSUMPTION = "假设不当"
    OTHER = "其他"


@dataclass
class Challenge:
    index: int
    kind: ChallengeKind
    passage: str
    objection: str
    response: str = ""
    verdict: str = ""          # "成立" | "不成立"
    rationale: str = ""
    # 原文片段在正文里的句号（`sentences.locate`）；对不上时由裁决者补写（spec 5.6a）。
    # 回写按它把成立的挑战变成致命项（`revision.revise_in_loop`）。
    sentences: tuple[int, ...] = ()
    found: tuple[str, ...] = ()      # 判「无据」时，代码在写作材料里找到的对应原话（`grounds`）

    @property
    def upheld(self) -> bool:
        return self.verdict == "成立"

    def to_json(self) -> dict:
        """阶段④ 检查点用（`stage4_ckpt`）：Enum 存值、tuple 存列表。"""
        return {"index": self.index, "kind": self.kind.value, "passage": self.passage,
                "objection": self.objection, "response": self.response, "verdict": self.verdict,
                "rationale": self.rationale, "sentences": list(self.sentences),
                **({"found": list(self.found)} if self.found else {})}

    @classmethod
    def from_json(cls, d: dict) -> "Challenge":
        return cls(index=d["index"], kind=ChallengeKind(d["kind"]), passage=d["passage"],
                   objection=d["objection"], response=d.get("response", ""),
                   verdict=d.get("verdict", ""), rationale=d.get("rationale", ""),
                   sentences=tuple(d.get("sentences") or ()), found=tuple(d.get("found") or ()))


@dataclass
class DebateResult:
    challenges: list[Challenge] = field(default_factory=list)
    transcript: list[tuple[str, str]] = field(default_factory=list)
    rounds: int = 0
    # 放宽审计时留下的说明（见 `_ask` 的 `allowed`）。**放行不等于不说。**
    notes: list[str] = field(default_factory=list)

    @property
    def upheld_count(self) -> int:
        return sum(1 for c in self.challenges if c.upheld)

    def summary(self) -> str:
        if not self.challenges:
            # 没有挑战也要列说明（材料包降级、放宽审计）—— 放行不等于不说
            lines = ["多空辩论：质疑者未提出可核验的挑战。"]
        else:
            lines = [f"多空辩论：{len(self.challenges)} 项挑战，"
                     f"{self.upheld_count} 项成立（{self.rounds} 轮）"]
        for c in self.challenges:
            mark = "✗ 成立" if c.upheld else "· 不成立" if c.verdict else "· 未裁决"
            lines.append(f"  {mark}　[{c.kind.value}] {' '.join(c.passage.split())}")
            if c.upheld and c.rationale:
                lines.append(f"        {' '.join(c.rationale.split())}")
        # 放宽审计的说明排在末尾、逐条列出 —— 放行不等于不说。
        for n in dict.fromkeys(self.notes):
            lines.append(f"  ⚠ {n}")
        return "\n".join(lines)


def parse_challenges(raw: str) -> list[Challenge]:
    """解析质疑者输出。**不指向具体原文片段的挑战直接丢弃** —— 无法核验。"""
    out: list[Challenge] = []
    for m in _CHALLENGE.finditer(raw):
        passage = (m.group("passage") or "").strip()
        if not passage:
            continue
        kind_text = m.group("kind").strip()
        kind = next((k for k in ChallengeKind if k.value in kind_text),
                    ChallengeKind.OTHER)
        out.append(Challenge(index=int(m.group(1)), kind=kind,
                             passage=passage, objection=m.group("body").strip()))
    return out


def should_continue(round_no: int, max_rounds: int, open_count: int) -> bool:
    """轮次由计数器决定，不问模型。没有待议挑战时提前收敛。"""
    return round_no < max_rounds and open_count > 0


# 与撰写者**同一份**纪律 —— 不是「也提到了占位符」的简版。
# 原先这里是两行自己写的概述，没提事实清单「数值」列是渲染结果这条坑，
# 于是质疑者照抄分位数（17、67、50）被驳回三次、辩论中止（生益科技第六
# 轮）。契约的执行一视同仁而指令不对等时，吃亏的一方是只能看见指令的那个。
_RULES = f"""本轮为内部研究评审。

{PLACEHOLDER_RULES}
**有据的范围**：正文表述能在「可用事实」或「前序阶段材料」（门审核过的各阶段结论）里
找到对应、意思一致的，算有据 —— 转述不必逐字。
引文不要求逐字：出处是否存在由代码核对；转述是否走样由**裁决者**判断，被引段落附在材料里。
对这些表述，质疑者只能质疑**转述走样**
（夸大、把「可能」写成「确定」、偷换时间或范围、把材料里标了 ⚠ / 待核的项写成确定、
把审核者的「建议」当成结论）或推理本身；可用事实和前序阶段材料里都找不到的，才判「无据断言」。
**有依据的明确判断不是错误**：研报本来就要下结论。不能只因为它没有写另一面、语气肯定或与市场预期不同
就质疑或判成立；要求改稿时也不得把判断改回两边都说。
"""

_CHALLENGER = _RULES + """
你的角色是**质疑者**。目标不是唱反调，是找出正文中**站不住的地方**。

只提**可核验**的挑战，每条必须指向正文的具体原句。优先找这三类：
  · 逻辑错误 —— 结论与所引数据的方向或大小关系矛盾
  · 无据断言 —— 用了「可用事实」和前序阶段材料里都没有的信息（历史增速、行业排名、市占率等）
  · 反面证据被忽略 —— 清单里有对结论不利的数字而正文回避了

若正文给出综合估值区间：检查上下端是否取自估值结果里已有方法的端点、
更信哪种方法的取舍理由是否与前文判断一致 —— 这是全文最需要被质疑的一处。

严格按以下格式，每条一段；确实找不到问题就只回复「正文未见明显问题。」

[挑战 1] 类型：逻辑错误
原文：（原封不动引用被质疑的那一句）
质疑：（为什么站不住，需要时引用占位符）
"""

_RESPONDER = _RULES + """
你的角色是**原分析师**。对每条挑战逐一回应：接受并说明如何改，
或据理反驳。不要含糊其辞 —— 「已注意到该风险」不是回应。
"""

# 裁决者的角色段：辩论裁决（`_JUDGE`）与回写审核者（`revision._REVIEW_RULES`）共用。
_JUDGE_ROLE = """
你的角色是**研究总监**，就每条挑战作出裁决，标准与督导分析师相同：结论要有合理且充分的依据。
只看证据，不和稀泥。
裁决「无据断言」前先在前序阶段材料里找对应；找到了，就改判转述是否走样。
引文不要求逐字；转述是否走样由你判断，被引段落附在材料里。
"""

_JUDGE = _RULES + _JUDGE_ROLE + """
严格按以下格式，每条一行：

[裁决 1] 成立　（理由）
[裁决 2] 不成立　（理由）

挑战的「原文」若对不上编了句号的正文里的某一句，会在材料里单独标出；这样的挑战判「成立」时，
在理由里写出句号，格式 `句：S12`（或 `句：S3,S7`）。能对上的不必写。
"""


# 分章写作才附（`run_debate` 的 `sources`）
_FOUND = """
**代码在全部写作材料（含估值说明和附录）里找到的对应原话**
{listed}
这几条「无据断言」要先看上面的原话再裁决：
- 原话能支撑这句话，判「不成立」。
- 原话有、但正文转述走了样，判「成立」，理由以「走样：」开头，写明哪里走样。
- 原话只是字面相近、说的不是一回事，判「成立」，理由以「没有对应：」开头，写明差在哪里。
不写明这两种之一的，按「不成立」处理。
"""
_ANSWERED = re.compile(r"(走样|没有对应)\s*[：:]")


def _ask(client: Client, prompt: str, catalog: FactCatalog,
         max_attempts: int, allowed: list[str] | None = None) -> str:
    """调用并强制占位符契约 —— 违规驳回重写，用尽则中止辩论。

    **裸数字对辩论参与者放行。** 今天三次辩论失败里有两次是这条规则造成的
    （质疑者自己算的「238亿、3.7倍」、照抄清单数值列的「67」）。放行的理由
    本文件注释里早就写好了:「正文有独立的验收审计，辩论里的裸数字进不了
    正文 —— 修订稿仍要过 `_violations`。」三道结构保障: ①三方的文字只进
    debate.md ②正文只能由 revision.py 改，那条路径不放宽 ③本函数本来就对
    「没有引用任何事实占位符」放行过，这是同类放宽的第二条。

    算账恰恰是最有力的质疑形式（差额、占比、倍数），旧规则在系统性淘汰
    质量最高的那类挑战。

    **凭空拼造占位符仍然驳回**: 裸数字只是「没写成占位符」，拼造占位符是
    声称账本里有一条不存在的事实 —— 裁决者会据它判挑战成立，而回写会据
    那个裁决改正文。两者不是一个量级。

    放行过的，`allowed` 会收到一条说明，由 `DebateResult.summary()` 如实
    印进 debate.md —— 放行不等于不说。
    """
    p, last = prompt, []
    for _ in range(max_attempts):
        out = client(p)
        audited = strip_structure(out)
        bad = _violations(audited, catalog)
        if allowed is not None and any(is_bare_number(v) for v in bad):
            allowed.append("辩论文字中含未经账本校验的派生数字（差额、占比、"
                           "倍数等）—— 已按规则放行，它们不进研报正文，"
                           "但阅读挑战内容时请自行核对")
        # **白名单: 只有伪造类违规才拦。** 黑名单式地逐类放开，每次都会在
        # 下一轮撞上下一类 —— 实测依次毙掉过三场辩论（占位符缺失、裸数字、
        # 「分位分位」）。判据只有一条: 这条违规会不会让裁决者采信一件不
        # 存在的事，并据以改正文。
        last = [v for v in bad if is_fabrication(v)]
        if not last:
            return out
        p = (f"{prompt}\n\n---\n**上一稿被驳回，原因：**\n"
             + "\n".join(f"- {v}" for v in last) + "\n请据此重写。\n")
    raise DebateRefused(f"参与者反复违反占位符契约：{'；'.join(last)}")


def _assumption_block(assumptions, period: str) -> str:
    """把假设与其依据摊开供质疑 —— 依据看不见就无从挑战。

    取值一律写占位符: 假设已作为 ESTIMATED 事实入账本，这里再打成字面值
    会让模型照抄后被判违规 —— 往 prompt 里塞裸数字再惩罚模型引用它，
    是自相矛盾的契约。（实测辩论曾因此中止。）
    """
    lines = ["\n**估值假设（同样在评审范围内）**"]
    rows = [("折现率 WACC", [f"[[wacc@{period}]]"], "wacc"),
            ("永续增长率", [f"[[terminal_growth@{period}]]"], "terminal_growth"),
            ("预测期营收增速",
             [f"[[growth_y{i}@{period}]]"
              for i in range(1, len(assumptions.growth_rates) + 1)],
             "growth_rates")]
    for label, tokens, key in rows:
        lines.append(f"  {label}：{'、'.join(tokens)}")
        for b in assumptions.basis.get(key, []):
            lines.append(f"    依据：{b.describe()}")
    return "\n".join(lines) + "\n"


# 第 4 道：对假设的数据合理性做开放式证伪。
#
# **与 factor_review 的分工**: 那边是清单式（两两正交、对账、可测性，可枚举）；
# 这边是开放式，专攻规则写不出来的那部分 —— 五年 8 倍营收需要的产能公司有没有、
# 这个份额在竞争格局里可不可能、周期位置与增速方向是否相容。
#
# **输入必须带代码算出的算术后果。** 实测（生益科技 600183）里真正能把问题
# 说穿的那句话是「隐含份额 39.2%，而当前 CR5 才 47.13%」，而写出假设的模型
# 没看过它。只给「中性档 71.75%」，质疑者很可能说「成长期行业，份额扩张中，
# 合理」——**独立性来自输入的差异，不只是角色的差异。**
#
# 这一道之所以可行，是因为裸数字对辩论参与者已经放行（见 `_ask`）: 换算表
# 里的数字不是账本事实，若仍强制占位符，这张表压根喂不进去。
_SCALE_RULES = """
你还要审查这组**估值假设**本身是否站得住。下面是它的三档取值、理由，以及
**代码按分解式算出的算术后果**（不是模型自己填的数）。

优先找这三类，每条仍要指向上面的具体一行：
  · 增速路径与产能/投产节奏不相容 —— 做到这个收入需要的产能有没有
  · 隐含份额在竞争格局里不可能 —— 对照 CR5、当前排名、同业增速
  · 周期位置与增速方向矛盾 —— 判断是衰退期却给出加速增长
"""


def run_debate(
    catalog: FactCatalog,
    draft: str,
    client: Client,
    assumptions=None,
    period: str = "",
    max_rounds: int = 2,
    max_attempts: int = 3,
    scale: str = "",
    materials: str = "",
    sources: str = "",
) -> DebateResult:
    """`sources`：写作时用过的全部材料；给了就由代码先替「无据断言」找依据，找得到的不能直接判成立。"""
    facts = catalog.render_for_prompt()
    ctx = f"\n**可用事实**\n{facts}\n\n**待评审正文**\n{draft}\n"
    challenger = _CHALLENGER
    if scale:
        # 换算表作为**代码算出的事实**喂进去，并打开「假设不当」这一类。
        ctx += f"\n**假设的算术后果（代码算出，写假设的模型未见过）**\n{scale}\n"
        challenger += _SCALE_RULES + (
            "  · 假设不当 —— 取值与依据不匹配，或与算术后果自相矛盾\n")
    if assumptions is not None:
        # 只有真的把假设摆出来时，才让质疑者去挑它 —— 否则规则说明本身
        # 就会污染「未传假设」的场景。
        ctx += _assumption_block(assumptions, period)
        challenger += ("  · 假设不当 —— 估值假设的取值与依据不匹配，"
                       "或与正文结论自相矛盾\n")

    # 前序材料放在最前：三方共用同一前缀（便于命中提示词缓存）；为空时提示词与旧版逐字相同
    head = materials + "\n\n" if materials else ""
    result = DebateResult()
    allowed = result.notes          # 三方共用一份，summary 去重后输出
    raw = _ask(client, head + challenger + ctx, catalog, max_attempts, allowed)
    result.transcript.append(("质疑者", raw))
    result.challenges = parse_challenges(raw)
    for c in result.challenges:
        c.sentences = tuple(S.locate(draft, c.passage))
    result.rounds = 1
    if not result.challenges:
        return result

    listed = "\n".join(
        f"[挑战 {c.index}] 类型：{c.kind.value}\n原文：{c.passage}\n质疑：{c.objection}"
        for c in result.challenges)

    resp = _ask(client, head + _RESPONDER + ctx + f"\n**挑战**\n{listed}\n",
                catalog, max_attempts, allowed)
    result.transcript.append(("分析师", resp))

    lost = [c for c in result.challenges if not c.sentences]
    numbered = ""
    if lost:     # 片段对不上句子的挑战：给裁决者编了句号的正文，成立时请他补写句号
        numbered = ("\n**待评审正文（已编句号）**\n" + S.numbered(draft)
                    + "\n**原文对不上句子的挑战**：" + "、".join(f"[挑战 {c.index}]" for c in lost)
                    + "（这几条判「成立」时请在理由里补写句号）\n")
    if sources:
        from ir_agent.grounds import Sources
        book = Sources(f"{sources}\n{facts}")
        for c in result.challenges:
            if c.kind is ChallengeKind.UNSOURCED:
                c.found = tuple(book.find(c.passage))
    has = [c for c in result.challenges if c.found]
    shown = _FOUND.format(listed="\n".join(f"[挑战 {c.index}] " + "　／　".join(x[:200] for x in c.found) for c in has)) if has else ""
    verdicts = _ask(client, head + _JUDGE + ctx + f"\n**挑战**\n{listed}\n"
                    f"\n**分析师回应**\n{resp}\n{numbered}{shown}", catalog, max_attempts,
                    allowed)
    result.transcript.append(("研究总监", verdicts))

    by_idx = {int(m.group(1)): m for m in _VERDICT.finditer(verdicts)}
    for c in result.challenges:
        m = by_idx.get(c.index)
        if m:
            c.response = resp
            c.verdict = m.group("stand")
            why = m.group("why")
            sm = _VERDICT_SENTS.search(why)
            if sm:
                why = why[:sm.start()] + why[sm.end():]
                if not c.sentences:      # locate 已映射的不被覆盖
                    nums = tuple(dict.fromkeys(int(x) for x in re.findall(r"\d+", sm.group(1))))
                    c.sentences = nums
            c.rationale = why.strip()
            said = _ANSWERED.search(c.rationale) if c.upheld and c.found else None
            if said and said[1] == "没有对应":       # 找来的原话不是一回事，改稿时可以删
                c.found = ()
            elif c.upheld and c.found and not said:
                c.verdict = "不成立"
                c.rationale = f"代码在写作材料里找到了对应原话，裁决没有说明它为什么不算依据，按有据处理。原裁决：{c.rationale}"
    return result
