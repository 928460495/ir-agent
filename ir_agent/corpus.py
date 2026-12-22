"""把外部资料装配成语料库 —— 各适配器的汇流处。

**取多少、取哪些，本身是判断。** 煤炭行业近两年 564 篇研报，全取既无必要
也会把提示词撑爆。两条筛选:

1. **按篇型排序。** 周报、日报讲的是本周煤价涨了多少，对「产业链结构是
   什么」没有帮助；深度、专题、年度策略才有结构性论述。这不是给机构打
   分，是分辨文章体裁 —— 因此**只排序不剔除**，深度报告不足时仍会用到
   点评类，只是排在后面。

2. **正文按需取。** 列表接口一次拿回全部元数据（标题、机构、评级、盈利
   预测），正文要逐篇请求。因此一致预期用全部元数据算，正文只取排序靠前
   的若干篇。

**时点守卫贯穿始终。** 检索时 endTime 传 as_of，入库时 Corpus 再滤一遍
发布日 —— 时间参数是我传的，传错了接口不报错，只会静默地把未来讲给过去。
"""

from __future__ import annotations

import re
from datetime import date

from ir_agent.sources import reports as R
from ir_agent.sources.fetch_status import SourceError
from ir_agent.sources.external import Corpus

# 篇型权重。数值只用于排序，不构成任何分析结论。
_DEEP = re.compile(r"深度|专题|框架|年度策略|投资策略|行业报告|全景|梳理|研究")
_THIN = re.compile(r"周报|日报|晨报|月报|快报|数据点评|跟踪")
# 宏观报告里，境外主题对 A 股单个标的的分析帮助有限，排在后面。
_OFFSHORE = re.compile(r"美国|美联储|海外|欧洲|日本|全球")
# 区域研究属于宏观类，但要的是全国层面的政策取向 —— 实测《海南省经济
# 发展研究》会因标题含「研究」而排到前面，对判断茅台的宏观环境没有用。
_REGIONAL = re.compile(r"[省市区]经济|区域经济|自贸|地方债|"
                       r"(?:广东|江苏|浙江|山东|河南|四川|湖北|湖南|"
                       r"福建|安徽|河北|陕西|江西|辽宁|云南|广西|山西|"
                       r"贵州|海南|甘肃|新疆|内蒙|西藏|青海|宁夏|吉林|"
                       r"黑龙江|重庆|天津|北京|上海)省?市?")


def _rank(r: R.Report) -> tuple[int, date]:
    score = 0
    if _DEEP.search(r.title):
        score += 2
    if _THIN.search(r.title):
        score -= 2
    return (score, r.published)


def _rank_macro(r: R.Report) -> tuple[int, date]:
    """宏观报告的排序。**这是启发式，不是分析结论** —— 它只决定读哪几篇，
    读错了最坏情况是浪费提示词长度，不会污染任何判断。"""
    score, _ = _rank(r)
    if _OFFSHORE.search(r.title):
        score -= 1
    if _REGIONAL.search(r.title):
        score -= 2
    return (score, r.published)


def gather(*, as_of: date, code: str = "", industry_code: str = "",
           company_texts: int = 3, industry_texts: int = 4,
           macro_texts: int = 2,
           months: int = 24, path: str = "") -> tuple[Corpus, R.Consensus | None, list[str]]:
    """取回公司与行业研报，装配语料库并算出一致预期。

    返回 (语料库, 一致预期, 说明)。个股、行业、宏观三块**各取各的**：一块出错写一条说明，不连带丢掉别的。
    一致预期没有数据时 `status` / `why` 写明是接口出错还是确实没有券商研报 —— 两者对读者是两回事。
    `path`：公司的申万分类路径；个股研报读不出所属行业时用它找行业研报。
    """
    corpus, notes = Corpus(as_of=as_of), []
    consensus, no_text = None, 0

    def ingest(rs, key, n) -> None:
        nonlocal no_text
        for r in sorted(rs, key=key, reverse=True)[:n]:
            no_text += not _ingest(corpus, r, as_of)

    def part(fn, default):
        try:
            return fn()
        except SourceError as e:
            notes.append(f"⚠ {e}，建议稍后重跑")
            return default

    if code:
        rs = []
        try:
            rs = R.search(as_of=as_of, code=code, months=months)
            consensus = R.consensus(rs, as_of)
            consensus.status = "ok" if rs else "none"
        except SourceError as e:
            consensus = R.Consensus(as_of=as_of, window_days=R.CONSENSUS_WINDOW.days, status="error", why=e.detail)
        ingest(rs, _rank, company_texts)
        if not industry_code:
            # 行业代码先从公司自己的研报里读；读不出再按申万分类的名称找
            industry_code = part(lambda: R.industry_code_of(rs)[0] or R.industry_code_by_path(path), "")

    if industry_code:
        ingest(part(lambda: R.search(as_of=as_of, industry_code=industry_code, months=months, limit=200), []),
               _rank, industry_texts)

    if macro_texts:
        # 宏观报告时效性强得多 —— 半年前对政策取向的判断多半已经作废，
        # 因此窗口比行业与个股短。
        ingest(part(lambda: R.search_macro(as_of=as_of, months=6, limit=100), []), _rank_macro, macro_texts)

    if no_text:
        notes.append(f"⚠ {no_text} 篇研报的正文取不到，未入资料库")
    return corpus, consensus, notes


def _ingest(corpus: Corpus, r: R.Report, as_of: date) -> bool:
    text = R.fetch_text(r)
    if text:
        corpus.add_if_visible(R.to_document(r, text, as_of))
    return bool(text)


def no_consensus(c: R.Consensus | None, *, prompt: bool) -> str:
    """没有一致预期时的说法。**出错与没有必须分开**：出错写成「没有券商跟踪」就是一句假话。
    `prompt=True` 给模型看，不带阿拉伯数字。"""
    status = c.status if c is not None else ""
    if status == "error":
        if prompt:
            return ("一致预期：券商研报本次取数失败，没有取到 —— 无从对照。"
                    "正文不得写成「没有券商跟踪」「无卖方覆盖」，只能写本次未取到券商研报。")
        return f"一致预期：⚠ 东财个股研报取数失败（{c.why}）—— 不代表没有券商覆盖，无从对照"
    if status == "none":
        return ("一致预期：近两年没有券商研报（接口正常返回零条）—— 无从对照" if prompt else
                "一致预期：近 24 个月没有券商研报（接口正常返回 0 条）—— 无从对照")
    return "一致预期：近半年给出盈利预测的券商不足两家，不构成一致预期 —— 无从对照"


def _head(c: R.Consensus, reports: str) -> str:
    if c.backup:
        return f"一致预期（⚠ 备用来源：{c.provider}，{c.stat}；券商研报这次用不上，这不是研报中位数）"
    return f"一致预期（{c.provider}）" if c.provider else reports


def _check_prompt(c: R.Consensus) -> list[str]:
    """第二来源的核对值，只有占位符。"""
    if c.check is None or not c.check.has_data():
        return []
    from ir_agent.sources.cn_consensus import far
    wide = far(c)
    out = [f"  第二来源核对（{c.check.provider}，{c.check.stat}；与上面的{c.stat}数口径不同，不得混算，家数不得相加）："]
    out += [f"  FY{y}　EPS [[consensus_check.eps@{y}FY]]（[[consensus_check.brokers@{y}FY]]）"
            + ("　⚠ 两个来源相差超过一成，引用一致预期时要写明这一差距" if y in wide else "") for y in sorted(c.check.eps)]
    return out


def _check_md(c: R.Consensus) -> list[str]:
    k = c.check
    if k is None:
        return []
    if not k.has_data():
        why = {"error": f"没取到（{k.why}）", "stale": "只有当前值，分析时点距今超过三天，不能用",
               "none": f"{k.provider}没有机构预测"}.get(k.status, f"{k.provider}给出预测的机构不足两家")
        return [f"  第二来源：{why} —— 上面的数未核对"]
    from ir_agent.sources.cn_consensus import far
    wide = far(c)
    return [f"  第二来源（{k.provider}，{k.stat}；口径不同，只作核对）："] + [
        f"  FY{y} EPS {k.stat} {e.median:.2f}（{e.n} 家）" + ("　⚠ 与上面相差超过 10%" if y in wide else "")
        for y, e in sorted(k.eps.items())]


def consensus_prompt(c: R.Consensus | None) -> str:
    """给模型看的一致预期: **只有占位符，没有读数**。

    与宏观、行业、可比三处同一条约定 —— 提示词里出现裸数字、正文里却
    禁止引用，是自相矛盾的契约。
    """
    if c is None or not c.has_data():
        return no_consensus(c, prompt=True)
    head = _head(c, "一致预期（窗口内若干篇研报，覆盖若干家券商，每家取最新一篇）")
    lines = [head,
             "  ⚠ 卖方预测仅作本报告结论的**对照**，"
             "不得作为本报告任何假设的依据。"]
    if c.backup:                                # 第二来源始终用自己的键，见 `cn_consensus`
        return "\n".join(lines + [f"  FY{y}　EPS {c.stat} [[consensus_check.eps@{y}FY]]（[[consensus_check.brokers@{y}FY]]）"
                                  for y in sorted(c.eps)])
    for y in sorted(c.eps):
        lines.append(
            f"  FY{y}　EPS {c.stat} [[consensus.eps@{y}FY]]"
            f"（覆盖 [[consensus.brokers@{y}FY]]，区间 "
            f"[[consensus.eps_low@{y}FY]]~[[consensus.eps_high@{y}FY]]）")
    for y in sorted(c.drift):
        lines.append(f"  FY{y}　较早前的一致预期已修正 "
                     f"[[consensus.eps_revision@{y}FY]]"
                     f" —— 修正方向本身是信息，值得在正文中解释")
    if c.ratings:
        lines.append("  评级分布见看板（评级是他人观点，不入账本）")
    return "\n".join(lines + _check_prompt(c))


def consensus_md(c: R.Consensus | None) -> str:
    """一致预期的人读版。**这是对照物，不是依据** —— 措辞上必须说死，
    否则下游会拿它当论据。"""
    if c is None or not c.has_data():
        return no_consensus(c, prompt=False)
    head = _head(c, f"一致预期（近 {c.window_days} 天 {c.n_reports} 篇研报，每家券商取最新一篇）")
    lines = [head,
             "  ⚠ 卖方预测仅作本报告结论的**对照**，"
             "不得作为本报告任何假设的依据。"]
    for y, e in sorted(c.eps.items()):
        lines.append(f"  FY{y} EPS {c.stat} {e.median if e.low is not None else round(e.median, 2)}（{e.n} 家"
                     + (f"，区间 {e.low}~{e.high}，离散 {e.spread:.0%}）" if e.low is not None else "）"))
    for y, (prev, now) in sorted(c.drift.items()):
        if prev.median:
            d = (now.median - prev.median) / prev.median
            lines.append(f"  FY{y} 修正：{prev.median}（{prev.n} 家）"
                         f"→ {now.median}（{now.n} 家），{d:+.1%}"
                         f" —— 修正方向本身是信息")
    if c.ratings:
        lines.append("  评级分布：" +
                     "、".join(f"{k} {v} 家" for k, v in
                               sorted(c.ratings.items(), key=lambda x: -x[1])))
    return "\n".join(lines + _check_md(c))
