"""正文的出处核验 —— 三道闸之外的第四道。

**此前的不对称。** 战略、产业链、宏观定性三个模块内部有完整的依据闭环:
每条判断都带 Basis，引文出处必须是年报摘录或外部语料库里存在的文档（逐字与否
不再驳回，只作事实交审核者；spec 5.7），出处不存在就退回重写。但它们的结论以**摘要**形式进入撰写提示词之后，分析师写正文时
的定性表述就不再受任何约束了 —— 数字有三道闸（裸数字、伪造占位符、
至少一个占位符），文字一道都没有。

于是「据某券商研报，行业规模已达数千亿」这种句子可以畅通无阻: 格式合法、
不含裸数字、占位符齐全。**捏造一个出处比捏造一个数字容易得多，也更难
被发现** —— 读者不会去查每一句转述。

**这一闸只核验「已经作出的归属」，不强求处处标注出处。** 真实研报不会
每句话都挂脚注，硬性要求会让正文没法读，而且会造出模型无从修复的驳回项。

**触发条件收窄过一次，代价是长电那一版研报直接没跑出来。** 最初的判据是
「同句内、引文之前出现过归属标记」，实测立刻误伤:

    据同业数据显示，公司毛利率低于「行业中位数」，主因产品结构
                                    ^^^^^^^^ 这是术语加引号，不是引述

「据…显示」是标记，但它引出的是整句话的口吻，不是那个引号里的词。中文
研报大量用「」标注术语，这条判据于是把它们全判成捏造的引述，连挂三次、
整篇报告没能产出。

现在的判据要求**引文紧邻处点出了来源**（年报、研报、公告、协会、统计局、
某某证券……），而不只是有个标记:

    据年报披露，「公司主营集成电路封装测试」        ← 查
    西南证券研报指出，「终端库存得到有效去化」      ← 查
    公司毛利率低于「行业中位数」                    ← 不查，没点来源

**驳回信息必须给出逃生口。** 原来的信息只说「这句在资料里找不到」，模型
以为要去找一句真引文；而多数情况下正确的修法是**去掉引号**。不说清这一点，
约束就是不可满足的 —— 这是同一类错误的第十次。

**驳回信息必须可操作。** 每条都附上本次实际有哪些来源可引 —— 清单里
只要有一项模型无从修复，整个重试循环就变成不可满足的约束，连本来能改的
那几条也一起卡死。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ir_agent.sources.external import norm

# 归属标记。出现在引文之前即表示「下面这句话是别人说的」。
MARKERS = ("据", "根据", "援引", "引用", "摘自", "出自", "披露", "指出",
           "表示", "称", "写道", "显示", "提到", "报道")

_MARKER_RE = re.compile("|".join(MARKERS))
# 来源名词。**必须出现在引文紧邻处**，归属才算成立。
# 「本报告」指本文自身，不是外部来源，排除掉。
_SOURCE_RE = re.compile(
    r"(?<!本)报告|年报|半年报|季报|研报|公告|招股|白皮书|年鉴"
    r"|协会|统计局|工信部|发改委|海关"
    r"|[一-龥A-Za-z]{2,8}(?:证券|期货|研究所|投行|咨询)")
# 归属短语与引文之间允许的距离。真实的引述是「据XX研报指出，「……」」——
# 来源与引文紧挨着；隔得远的多半是术语加引号。
_NEAR = 24
# 引文跨度: 中文书名/引号与英文引号。非贪婪，不跨段。
_QUOTE_RE = re.compile(r"[「“\"']([^」”\"'\n]{2,200})[」”\"']")
# 断句符。归属标记与引文之间隔了句号，就不是同一句话里的归属。
_BREAK_RE = re.compile(r"[。；！？\n]")

# 「X证券」这类机构名，出现在同一句的研究类词汇附近才检查 —— 否则会把
# 「中信证券」作为**可比公司**分析的那种正当用法一并误伤。
_ORG_RE = re.compile(r"[一-龥A-Za-z]{2,8}(?:证券|期货|研究所|投行)")
# 机构名左侧常粘连的字。**必须剥掉** —— 最自然的写法就是「据西南证券
# 研报」，若把「据西南证券」当作机构名，它与语料库里的「西南证券」永远
# 对不上，正确归属的句子反而被判捏造，重试也修不好。实测踩到。
_PREFIX_RE = re.compile("^(?:" + "|".join(sorted(MARKERS, key=len, reverse=True))
                        + "|如|含|和|与|及|或|等|自|由|经|向|被)")


def _strip_prefix(name: str) -> str:
    while True:
        trimmed = _PREFIX_RE.sub("", name)
        if trimmed == name or len(trimmed) < 4:
            return name if len(trimmed) < 4 else trimmed
        name = trimmed
_RESEARCH_RE = re.compile(r"研报|研究报告|研究所|分析师|覆盖|评级|盈利预测|观点")


# 逃生口。**驳回信息必须说清怎么改才能通过**，否则约束不可满足 ——
# 多数误报的正确修法是去掉引号，而不是去找一句真引文。
_ESCAPE = ("若这里本来就不是引述（只是给术语加引号），"
           "请去掉引号改成普通表述，而不是去找一句原文来凑。")


@dataclass
class Evidence:
    """本次实际取回的、可供引述的东西。**只有这里面的才算数。**"""

    annual: str = ""
    corpus: object = None
    peers: tuple[str, ...] = field(default=())
    # 年报章节未截断的正文，只用来认引文（查因子时会摘到提示词以外的句子）。
    # 核数字仍只看 `annual`：全文里数字太多，拿它核等于不核
    annual_full: str = ""

    def find(self, quote: str) -> str | None:
        """引文出自哪里；找不到返回 None。"""
        q = norm(quote)
        if not q:
            return None
        if (self.annual and q in norm(self.annual)) or self.in_full(quote):
            return "年报原文"
        if self.corpus is not None:
            d = self.corpus.find(quote)
            if d is not None:
                return d.cite()
        return None

    def in_full(self, quote: str) -> bool:
        q = norm(quote)
        return bool(q and self.annual_full) and q in norm(self.annual_full)

    def publishers(self) -> list[str]:
        if self.corpus is None:
            return []
        return sorted({d.publisher for d in self.corpus.docs})

    def catalogue(self) -> str:
        """本次可引的来源清单。附在驳回信息里，让重试是可满足的。"""
        parts = []
        if self.annual:
            parts.append("公司年报原文")
        parts += self.publishers()
        return "、".join(parts) if parts else "（本次未取到任何可引述的资料）"

    def is_empty(self) -> bool:
        return not self.annual and not self.publishers()


def attributed_quotes(body: str) -> list[str]:
    """正文里**被归属给某个来源**的引文。

    判据是引文之前、同一句之内出现归属标记。用于强调的「护城河」不会
    跟在「据」后面，因此不受影响。
    """
    out = []
    for m in _QUOTE_RE.finditer(body):
        cut = _BREAK_RE.split(body[:m.start()])[-1]      # 只看同一句
        near = cut[-_NEAR:]
        # 标记可在同句任意处，来源必须紧邻引文 —— 否则「据…显示，
        # 公司毛利率低于「行业中位数」」会把术语判成引述。
        if _MARKER_RE.search(cut) and _SOURCE_RE.search(near):
            out.append(m.group(1))
    return out


def named_sources(body: str) -> list[str]:
    """正文里点名的研究机构。只取与研究类词汇同句出现的 ——
    把「中信证券」作为可比公司分析是正当用法，不该误伤。"""
    out = []
    for sentence in _BREAK_RE.split(body):
        if not _RESEARCH_RE.search(sentence):
            continue
        out += [_strip_prefix(x) for x in _ORG_RE.findall(sentence)]
    return sorted(set(out))


def audit(body: str, evidence: Evidence) -> list[str]:
    """正文的出处核验，返回问题列表。空列表 = 通过。"""
    out: list[str] = []

    quotes = attributed_quotes(body)
    if quotes and evidence.is_empty():
        return [f"正文引述了外部来源（如「{quotes[0][:20]}」），"
                "但本次未取到任何可引述的资料 —— 无从核验的转述与捏造无异。"
                "请改为不依赖外部来源的表述；"
                f"{_ESCAPE}"]

    for q in quotes:
        if evidence.find(q) is None:
            out.append(
                f"引文「{q[:30]}」在本次取回的资料中找不到 —— "
                f"归属给一个查不到的出处与捏造无异。"
                f"可引述的来源：{evidence.catalogue()}。"
                f"{_ESCAPE}")

    # **包含式匹配，不用全等。** 语料库里记的是「国泰君安」，正文可能写
    # 「国泰君安证券研究所」；同一家机构的两种写法若因全等比较对不上，
    # 又是一条修不好的驳回。
    known = list(evidence.publishers()) + list(evidence.peers)

    def _seen(org: str) -> bool:
        return any(k in org or org in k for k in known)

    for org in named_sources(body):
        if _seen(org):
            continue
        out.append(
            f"正文点名了「{org}」的研究观点，但本次并未取回该机构的报告 —— "
            f"实际取到的是：{evidence.catalogue()}")
    return out
