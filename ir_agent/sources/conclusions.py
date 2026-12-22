"""因子联网结论 —— 模型综合判断 + 引用文章清单 + 代码机械比对 + 人工复核。

**为什么不再要求逐字原文**（用户决定，2026-10-13）。此前提示词让模型写「一句
话陈述」（允许改写），核实却要求这句话逐字出现在原页（`openweb.verify_finding`）
—— 生益科技第二次调用 15 条全部核实失败、被丢弃。单因子实验（样本见
`tests/fixtures/factor_web_experiment_600183.json`）逐条对照原页：4 条是改写或
跨段拼接，1 条抓回的是反爬挑战页。模型的一句话本来就可能是跨多篇文章取材后
的分析判断，要求逐字是错位的。

**代码不判对错，只做四件机械的事**，结果全部是标注、交给门② 的人：
1. 文章打不打得开（抓不到、或抓回的不是可读正文 —— 反爬校验页、乱码、空页）；
2. 时点（晚于 as_of 的文章剔除；结论引的文章全被剔除就丢弃）—— 唯一会丢东西的一件；
3. 结论里的每个数字在它引用的文章里有没有出处；
4. 按代码实际抓到的最终域名分级，不按模型自报的机构名。

**只核数字、不核措辞**：改写的危害集中在数字上 —— 实验第 1 条的数字大多在
原页，却混进了一个原页没有的「7628型规格」。若把规则放宽成「数字对得上就算
通过」它会被放过；这里把它标出来请人看，而不是替人判。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

from ir_agent import numcheck
from ir_agent import review_prompts as RP
from ir_agent.lineparse import keyed
from ir_agent.sources import web
from ir_agent.sources.external import Tier, norm
from ir_agent.sources.openweb import fetch, tier_of_url

_ART = keyed("文章")
_CON = keyed("结论")
_URL = re.compile(r"https?://\S+")
_CITE = re.compile(r"\d+")
_CJK = re.compile(r"[一-鿿]")
_DISPUTE = re.compile(r"【待人工裁决：[^】]*】")      # 同 `escalation.MARKER_RE`（这里不导入它，免得循环依赖）
_WORD = re.compile(r"(?<![^\s(\"'“‘])[A-Za-z][A-Za-z'’-]{1,20}(?=[\s.,;:!?)\"'”’]|$)")   # 空白隔开的单词
MIN_WORDS = 20
BLOCK_PAGE_MAX = 2500           # 反爬校验页很短；长正文里偶然出现这些措辞不算
_BLOCKED = re.compile(r"enable javascript and cookies|checking your browser|access denied|verify (?:that )?you are (?:a )?human"
                      r"|attention required|unusual traffic|you(?:'re| are) (?:not )?a (?:robot|human)|are you a robot"
                      r"|(?<!re)captcha|ddos protection|enable js and disable|undeclared automated tool", re.I)

_PROMPT = """为一份 A 股研究报告采集一个因子的数据。

行业：{industry}
要找的因子：**{factor}**

上网搜索，并**用 WebFetch 打开**相关文章，就这个因子给出结论（水平、同比
变化、行业均值皆可）。结论可以综合多篇文章、可以用你自己的话概括 —— 但每条
结论都要列出它采纳了哪几篇文章的观点，人会逐篇复核。

先列文章，每篇一行：

`文章: <编号> | <网址> | <发布机构> | <发布日期 YYYY-MM-DD>`

再列结论，每条一行：

`结论: {key} | <一句话结论> | 依据 <编号>,<编号>`

**硬性要求**
- 文章**必须给出网址与发布日期（YYYY-MM-DD）**，缺任何一样那篇文章作废；
  只引用了作废文章的结论也作废。晚于 {as_of} 的文章会被剔除：拿未来的资料
  分析过去，与账本的时点守卫是同一件事。
- 数据要具体（「稼动率约 78%」而非「稼动率偏低」）。
- 区分事实与预测：机构的预测要写明是谁、何时的预测。
- 找不到就一行都不要输出，**不要用推测填充**。

{number_rules}

{review_note}
只输出上述格式的行。
"""

# 第 1 轮要的是全稿，只取 REVIEW_NOTE 的前半（审核与句号的说明，不带「只输出改动」）；被退回后的
# 第 2、3 轮，循环自己附上完整的补丁说明（`RP.REVIEW_NOTE`）。同 `qual_review.REVIEW_NOTE`。
REVIEW_NOTE = (RP.REVIEW_NOTE.split("**只改被点名的句子**")[0]
               + "第 1 轮输出全稿；被退回后的第 2、3 轮，按退回时给的格式只输出补丁"
                 "（需要补文章时，审核者会写「句：新增」，用 `增 末尾:` 补上文章行）。\n")
# 审核循环路径（`gaps._from_web`）用 PROMPT；不经审核的单次检索（`search`，宏观跟踪指标用）用
# PROMPT_PLAIN —— 不描述它没有的审核循环，数字仍按旧写法提示。
PROMPT = (_PROMPT.replace("{number_rules}", RP.NUMBER_RULES.rstrip("\n"))
          .replace("{review_note}", REVIEW_NOTE)
          .replace("「稼动率约 78%」", "「稼动率约 ⟨78%⟩」"))      # 示例按数字声明制写
PROMPT_PLAIN = (_PROMPT.replace("{number_rules}", "- 结论里的数字**尽量沿用原文的写法与单位**。代码会拿每个数字去你列的文章里\n"
                                "  找出处，找不到的会被标出来请人重点核对。")
                .replace("{review_note}\n", ""))


@dataclass
class Article:
    no: str
    url: str
    publisher: str
    published: date
    final_url: str = ""
    tier: Tier = Tier.MEDIA
    opened: bool = False
    text: str = ""
    why_not: str = ""
    degraded: bool = False          # 抓取时主机安全校验降级（见 openweb.Fetched）

    @property
    def link(self) -> str:
        return self.final_url or self.url


@dataclass(frozen=True)
class NumberMark:
    number: str
    found_in: tuple[str, ...]       # 在哪几篇文章里找到；空 = 引用的文章里都没有


@dataclass
class Conclusion:
    factor_key: str
    claim: str
    articles: list[Article]
    dropped: list[str] = field(default_factory=list)
    marks: list[NumberMark] = field(default_factory=list)
    # 基期（最近完整年度）的期末日。由 `full._base_end` 算好经 `gaps.collect` 写入：美股取 SEC
    # 实际期末（英伟达 FY2026 止于 2026-01-25，按日历 12-31 算会把几乎所有文章误标），A 股取日历期末。
    base_end: date | None = None
    src: str = ""                   # 这条结论在撰写者原稿里的那一行（`结论:` 之后的部分），审核循环据此找句号

    # ── 与 `web.Finding` 同名的三个只读属性 ──────────────────────
    # `assume._match_finding`（读 claim/url）与 `gaps.summary`（读
    # publisher/url）按这几个名字读 `FactorData.findings` 的元素。
    def _primary(self) -> Article:
        opened = [a for a in self.articles if a.opened]
        return (opened or self.articles)[0]

    @property
    def url(self) -> str:
        return self._primary().link

    def url_for(self, quote: str) -> str:
        """这段引文真正出自的那篇文章的链接：正文里有原话的已打开文章，多篇都有取来源等级高的；
        都没有（引的是模型的转述）退回 `url`。此前一律挂第一篇（NVDA-1221）。"""
        q = norm(quote).casefold()
        hit = [a for a in self.articles if a.opened and q and q in norm(a.text).casefold()]
        return web.by_tier(hit)[0].link if hit else self.url

    @property
    def publisher(self) -> str:
        return self._primary().publisher

    @property
    def tier(self) -> Tier:
        opened = [a for a in self.articles if a.opened]
        return web.by_tier(opened)[0].tier if opened else Tier.MEDIA

    def disputed(self) -> list[str]:
        """结论末尾的「待人工裁决」标记（升级后仍有争议）。人改写或删掉它 = 已裁决。"""
        return _DISPUTE.findall(self.claim)

    def bare_claim(self) -> str:
        return _DISPUTE.sub("", self.claim).strip()

    def missing_numbers(self) -> list[str]:
        return [m.number for m in self.marks if not m.found_in]

    def unopened(self) -> list[str]:
        return [a.no for a in self.articles if not a.opened]

    def flags(self) -> str:
        """门② 排序与门③ 标记共用的一句话。空串 = 没有要重点看的。"""
        out: list[str] = []
        if (miss := self.missing_numbers()):
            out.append(f"依据含 {len(miss)} 个在引用文章里找不到出处的数字"
                       f"（{'、'.join(miss)}）")
        if (shut := self.unopened()):
            out.append(f"依据引用的文章 {'、'.join(shut)} 代码无法打开")
        # #5：全部文章都早于基期末 —— 讲的是基期之前的情形，未必能说明预测期
        if self.base_end is not None and self.articles and all(
                a.published < self.base_end for a in self.articles):
            out.append(f"依据文章全部早于基期末 {self.base_end.isoformat()}（资料早于基期）")
        return "；".join(out)


@dataclass
class Searched:
    items: list[Conclusion]
    dropped: list[str]
    # 作废的**结论行**：(行内容, 说明)。审核循环据此把「这条结论作废」记成代码致命、落到那一行的句号上。
    dropped_lines: list[tuple[str, str]] = field(default_factory=list)


def parse(text: str, as_of: date) -> Searched:
    """解析 `文章:` / `结论:` 行。时点守卫在这里做完。"""
    arts: dict[str, Article] = {}
    late: dict[str, str] = {}
    dropped: list[str] = []
    dropped_lines: list[tuple[str, str]] = []
    for h in _ART.finditer(text):
        p = [x.strip() for x in h.group(1).split("|")]
        if len(p) < 4:
            dropped.append(f"文章行字段不足，作废：{h.group(1)[:60]}")
            continue
        no, u, when = p[0], _URL.search(p[1]), web.parse_date(p[-1])
        if not u:
            dropped.append(f"文章 {no} 没有网址，作废")
            continue
        if when is None:
            dropped.append(f"文章 {no} 没有可解析的发布日期（YYYY-MM-DD），作废")
            continue
        if when > as_of:
            late[no] = f"文章 {no} 发布于 {when}，晚于 {as_of}，已剔除"
            continue
        arts[no] = Article(no=no, url=u.group(0),
                           publisher="|".join(p[2:-1]).strip(), published=when)
    items: list[Conclusion] = []
    for h in _CON.finditer(text):
        p = [x.strip() for x in h.group(1).split("|")]
        if len(p) < 3 or "依据" not in p[-1]:
            dropped.append(f"结论没写依据哪几篇文章，作废：{h.group(1)[:60]}")
            dropped_lines.append((h.group(1), dropped[-1]))
            continue
        claim = "|".join(p[1:-1]).strip()
        cites = list(dict.fromkeys(_CITE.findall(p[-1])))
        use = [arts[n] for n in cites if n in arts]
        gone = [late.get(n, f"文章 {n} 未列出或已作废")
                for n in cites if n not in arts]
        if not use:
            dropped.append(f"结论「{claim[:30]}」引用的文章全部不可用"
                           f"（{'；'.join(gone) or '没有编号'}），作废")
            dropped_lines.append((h.group(1), dropped[-1]))
            continue
        items.append(Conclusion(factor_key=p[0], claim=claim, articles=use,
                                dropped=gone, src=h.group(1)))
    return Searched(items=items, dropped=dropped, dropped_lines=dropped_lines)


def number_marks(claim: str, articles: list[Article]) -> list[NumberMark]:
    """结论里每个数字，在它引用的（打开了的）文章里有没有出处。"""
    # 结论与原页同样去千分位：否则「1,099」被拆成 1 和 099，099 报找不到（NVDA-1203b）。
    # 抽数与豁免（年份、占位符、章节序号、算式）统一走 numcheck（spec 5.1）
    nums = numcheck.numbers(_DISPUTE.sub("", claim))      # 争议标记里的锚点带数字，不核
    pages = [(a.no, numcheck.page_form(a.text)) for a in articles if a.opened]
    return [NumberMark(n, tuple(no for no, pg in pages if numcheck.has_number(pg, n)))
            for n in nums]


def _readable(text: str) -> bool:
    """是不是可读正文。**不看语言**：此前要求有中文，美股的英文网页全被判打不开 —— NVDA 2026-11-25
    四个宏观跟踪指标都有结论、出处全空。英文页要求有成句的单词，且不是短小的反爬校验页。"""
    if _CJK.search(text):
        return True
    if len(_WORD.findall(text)) < MIN_WORDS:
        return False
    return not (len(text) < BLOCK_PAGE_MAX and _BLOCKED.search(text))


def open_articles(items: list[Conclusion], cache: dict | None = None) -> None:
    """逐篇抓回正文（同一篇只抓一次），再给每条结论标数字出处。

    抓回的不是可读正文（反爬挑战页、乱码、空页，见 `_readable`）记为打不开 ——
    **措辞是「无从比对」，不是「结论未能核实」**：实验里捷配返回的是阿里云 WAF
    的 JS 挑战页，旧代码把它当正文、报成「转述未能核实」，那是说错话。
    **不绕过反爬**，人可以在浏览器里看。

    `cache`（网址 → 抓取结果）供审核循环跨轮复用：第 2、3 轮重读稿子时，已抓过的文章
    （不论打开与否）不再重抓，只抓新增的。
    """
    cache = {} if cache is None else cache
    done: set[int] = set()
    for c in items:
        for a in c.articles:
            if id(a) in done:
                continue
            done.add(id(a))
            if a.url not in cache:
                cache[a.url] = _fetch_one(a.url)
            for k, v in cache[a.url].items():
                setattr(a, k, v)
        c.marks = number_marks(c.claim, c.articles)


def _fetch_one(url: str) -> dict:
    """抓一篇，返回要写回 `Article` 的字段。"""
    try:
        got = fetch(url)
    except Exception as e:                                  # noqa: BLE001
        return {"why_not": f"抓取失败：{str(e)[:80]}"}
    out = {"final_url": got.final_url, "degraded": got.host_check_degraded,
           "tier": tier_of_url(got.final_url)}
    if not _readable(got.text or ""):
        return {**out, "why_not": "抓回的不是可读正文（反爬校验页或空页），无从比对"}
    return {**out, "opened": True, "text": got.text}


def prompt_for(factor_label: str, factor_key: str, industry: str, as_of: date,
               review: bool = True) -> str:
    """`review=True`：审核循环路径的提示词（带数字写法与补丁说明）；`False`：单次检索。"""
    return (PROMPT if review else PROMPT_PLAIN).format(
        industry=industry, factor=factor_label, key=factor_key, as_of=as_of.isoformat())


def read(raw: str, as_of: date, cache: dict | None = None) -> Searched:
    """读一稿：解析 `文章:` / `结论:` 行、打开文章、标数字出处。**可重复调用**（审核循环每轮
    重读）：带上同一个 `cache`，已抓过的文章不重抓。

    补丁套用会给没有句末标点的行补「。」，行尾的「。」读数前去掉（否则日期、依据编号读不出）。"""
    got = parse(re.sub(r"。+[ \t]*$", "", raw, flags=re.M), as_of)
    open_articles(got.items, cache)
    return got


def search(client, factor_label: str, factor_key: str, industry: str,
           as_of: date) -> Searched:
    """按因子联网，返回已打开文章、已标好数字出处的结论（单次、不经审核；因子采集走
    `gaps._from_web` 的审核循环，这里留给宏观跟踪指标）。

    **调用方必须传入已开启 WebSearch/WebFetch 的 client**（同 `web.search`）。
    """
    web.require_web()
    return read(client(prompt_for(factor_label, factor_key, industry, as_of, review=False)),
                as_of)
