"""端到端流程 —— 一次跑完，估值假设由模型自主决定（见 research.py 模块说明）。

独立成模块而非塞进 __main__: CLI 已经有十来个开关，再叠一段长分支会让
两种用法互相纠缠。这里的流程是线性的、可单独测试的。
"""

from __future__ import annotations

import json
import re
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from ir_agent.analyst import AnalystRefused, FactCatalog, write_body
from ir_agent.audit import audit
from ir_agent.clients.claude_cli import ClaudeCliError
from ir_agent.clients.llm import make_client
from ir_agent import cost_log, models, run_inputs
from ir_agent.dashboard import build_dashboard
from ir_agent.debate import Challenge, DebateRefused, run_debate
from ir_agent.drivers import DecompositionInvalid
from ir_agent.market import market_of
from ir_agent import dcf, escalation, long_view, reading
from ir_agent.research import (
    ASSUMPTIONS_FAILED_JSON,
    ASSUMPTIONS_MD,
    ASSUMPTIONS_ROUNDS_MD,
    ResearchOutcome,
    Stage,
    next_actions,
)
from ir_agent.revision import RevisionFailed, revise_in_loop
from ir_agent.sources import eastmoney, topics
from ir_agent.xlsx import build_workbook

FORECAST_YEARS = 5


def _prior_period(period: str) -> str | None:
    """上年同期。2025FY → 2024FY，2025H1 → 2024H1。"""
    if len(period) < 5 or not period[:4].isdigit():
        return None
    return f"{int(period[:4]) - 1}{period[4:]}"


def _load_macro(r, as_of: date) -> tuple[str, str, str]:
    """宏观事实入账本。返回 (给人看的摘要, 给模型看的口径, 失败说明)。

    两份摘要不能合一: 看板要读数，提示词要占位符。给模型看数值而它又
    无法引用，就是在诱导它写裸数字然后驳回它 —— 自相矛盾的契约。
    """
    from ir_agent.sources.macro import MacroSnapshot, MacroUnavailable, fetch_macro

    try:
        facts, missing = fetch_macro()
    except MacroUnavailable as e:
        return "", "", f"宏观事实（{e}）"
    for f in facts:
        r.ledger.put(f)
    snap = MacroSnapshot(facts, as_of=as_of)

    # 周期定位需要利率曲线（期限利差是政策维度的信号），而利率在
    # _load_capm 里加载 —— 那一步在本函数之后。因此这里只出指标，
    # 周期定位交给 _load_cycle 在两者都就绪后再做。
    return snap.describe(), snap.for_prompt(), f"宏观事实（部分指标没取到：{'；'.join(missing)}）" if missing else ""


def _external_md(corpus, consensus) -> str:
    """外部资料清单的人读版。**唯一一处渲染口径。**

    此前这段拼接只写在 `_load_external` 里，于是它渲染的是「券商研报入库
    那一刻」的语料库；`_load_openweb` 随后往**同一个** Corpus 里再加最多
    10 篇文档，清单却不会重算。实测（600183 第一阶段）终端与看板都写
    「外部资料 9 篇 / [卖方研究] 9 篇」，而进了战略/产业链/宏观定性三节
    提示词的是 19 篇、其中 10 篇【财经媒体】——清单于是成了一句**主动的
    假陈述**：读者据此以为本轮的外部依据全部来自卖方研究。

    这正是本项目「缺什么必须显式列出来」的反面：只列一部分，读者会以为
    那就是全部。渲染口径收在这一个函数里，两个阶段共用。
    """
    from ir_agent import corpus as C

    if corpus is None:
        return ""
    return corpus.summary() + "\n\n" + C.consensus_md(consensus)


def _refresh_external_md(r, md: dict) -> None:
    """开放网络文档入库之后，把清单按**语料库的实际内容**重渲染一遍。

    `md` 会原样写进 state.json、进看板、并在第二阶段读回——不重渲染，
    这三处说的都是采集之前的那个语料库。
    """
    if getattr(r, "corpus", None) is None:
        return
    md["外部资料"] = _external_md(r.corpus, getattr(r, "consensus", None))


def _load_external(code: str, r, as_of: date) -> tuple[str, str, str]:
    """公司之外的资料入语料库。返回 (给人看的, 给模型看的, 失败说明)。

    此前宏观、行业、战略三块的资料全部来自数字接口与公司自己的年报 ——
    没有一句话来自公司和交易所之外。取不到时如实说「外部视角缺位」，
    不静默降级: 读者会以为那些判断有外部印证。
    """
    from ir_agent import corpus as C

    from ir_agent.sources.reports import tls_mark, tls_since
    tls_at = tls_mark()                     # 只报本次取数期间的降级事件（推迟次要 #13、终审 I1）
    try:
        path = str(getattr(getattr(getattr(r, "peer_set", None), "classification", None), "path", "") or "")
        cp, cs, fetch_notes = C.gather(as_of=as_of, code=code, path=path)
    except Exception as e:                                  # noqa: BLE001
        return "", "", f"外部资料（{e.__class__.__name__}: {e}）"
    from ir_agent.sources import cn_consensus
    store = getattr(r, "store", None)           # 没有存档目录就不用第二来源：之后的阶段读不回来，占位符会解析不了
    cs, cs_notes = cn_consensus.settle(cs, cn_consensus.fetch(code, as_of, store) if cs is not None and store is not None else None)
    r.corpus, r.consensus = cp, cs
    if cs is not None and cs.has_data():
        from ir_agent.sources.reports import consensus_facts
        second = cs if cs.backup else cs.check
        for f in ([] if cs.backup else consensus_facts(cs)) + (cn_consensus.check_facts(second) if second else []):
            r.ledger.put(f)
    md = _external_md(cp, cs)
    # **缺什么都要说出来，一致预期也不例外。** 原来只为「一篇研报都没
    # 取到」设了话，一致预期为空时直接静默返回——实测（生益科技 600183
    # 第一阶段）研报取到 9 篇、一致预期一条没有，于是 brief.md 里
    # 零条 `consensus.*`（长电那轮有 14 条），「同业比较与一致预期对照」
    # 整节失去外部校验，而终端产物清单一个字没提。
    #
    # 研报有、一致预期没有，是很常见的组合，正因为常见才更要说出来：读者会默认那一节有外部数据背书。
    # 出错与确实没有分开说（spec 2026-12-22-batch2 §3.3）。
    notes: list[str] = list(fetch_notes)
    if not cp.docs:
        notes.append("未取到任何券商研报正文，外部视角缺位")
    if cs is None or not cs.has_data():
        why = {"error": f"⚠ 东财个股研报取数失败（{getattr(cs, 'why', '')}）——不代表没有券商覆盖，建议稍后重跑",
               "none": "近 24 个月没有券商研报（接口正常返回 0 条）"}.get(
                   getattr(cs, "status", ""), "近 180 天给出盈利预测的券商不足两家，不构成一致预期")
        notes.append(f"{why}；同业比较与一致预期对照一节缺外部校验")
    if (hosts := tls_since(tls_at)):
        notes.append("东财研报：证书校验失败，已降级为不校验取数（主机 " + "、".join(hosts)
                     + "）—— 内容可能被中间人篡改，引用前核对")
    if not notes and cs_notes:                  # 什么都没缺，只是两个来源对不上或用了备用来源
        return md, C.consensus_prompt(cs), "外部资料（提醒：" + "；".join(cs_notes) + "）"
    notes += cs_notes
    if notes:
        some = cp.docs or (cs is not None and cs.has_data())       # 取到了一部分：不能写成「未生成」
        return md, C.consensus_prompt(cs), f"外部资料（{'部分缺失：' if some else ''}" + "；".join(notes) + "）"
    return md, C.consensus_prompt(cs), ""


def _dcf_kw(r) -> dict:
    """估值层的额外参数：年报网址 —— 估值层读附注判定非经营性金融资产（spec 2026-11-20-nonop-financial-assets）。"""
    url = getattr(r, "annual_url", "") or ""
    kw = {"annual_url": url} if url else {}
    # 申万路径：研发资本的摊销年限按它映射（spec 2026-11-24）。取分析层已有的分类，不再联网
    path = getattr(getattr(getattr(r, "peer_set", None), "classification", None), "used_path", "") or ""
    if path:
        kw["industry"] = path
    return kw


def _company_name(code: str) -> str:
    """公司简称。取不到就退回代码 —— 搜索提示词里写代码也能用。"""
    try:
        from ir_agent.sources.taxonomy import Taxonomy
        rows = Taxonomy.load().entries
    except Exception:                                       # noqa: BLE001
        return code
    me = next((e for e in rows if e.code == code), None)
    return me.name if me is not None else code


# ── 按模块采集（spec 2026-11-21-staged-collection）────────────────────

_MODULE_SHORT = {"macro": "宏观", "strategy": "战略", "value_chain": "产业链"}
RIVALS_MAX = 6
_CHANNELS_HINT = ("利率、信贷、资产价格与财富、汇率、预期与信心、财政、监管与产业政策、大宗商品与成本、外需与贸易"
                  " —— 找能说明这些渠道如何作用于本行业的政策原文与数据")


def _business_brief(code: str, r) -> str:
    """公司业务摘要（检索方向用）：年报「业务情况」一节开头。取不到给空串。"""
    try:
        secs, _ = _load_sections(r)
        s = secs.sections.get("business") if secs is not None else None
        return (s.text[:400] if s is not None else "")
    except Exception:                                       # noqa: BLE001
        return ""


def _rivals(r) -> str:
    """战略检索点名的对手：可比公司的名称（最多 `RIVALS_MAX` 家）。"""
    try:
        names = {m.code: m.name for m in r.peer_set.members}
    except AttributeError:
        return ""
    codes = list(getattr(r, "comps_codes", None) or [])
    return "、".join(names.get(c, c) for c in codes[:RIVALS_MAX])


def _chain_context(strategy_md: str) -> str:
    """产业链检索带上战略对供应商、买方两力的结论（战略没通过时为空）。"""
    return "\n".join(x.strip(" ·") for x in (strategy_md or "").splitlines()
                     if "供应商议价能力" in x or "买方议价能力" in x)


def _refilled_line(what: str, names: list[str]) -> str:
    return (f"{what}：" if what else "") + f"{len(names)} 项 Haiku 漏采、已由 Sonnet 补采：{'、'.join(names)}"


def _track_macro(code: str, r, as_of: date, out: Path, client, md: dict, pr: dict, fallback=None) -> list[str]:
    """宏观审核通过后按 `跟踪:` 行定向取最新读数（spec 2026-11-21-staged-collection §4），追加到宏观产物、
    落盘 `macro_track.json`。重跑时沿用已检索的指标，只补搜人工新增的。返回清单条目。

    `fallback`（采集用便宜模型时才给）：没有一篇已打开出处的指标由它再搜一次。看出处而不看 `failed` ——
    `failed` 只记接口异常，「没搜到」不进它。"""
    from ir_agent import macro_track as MT
    from ir_agent import macro_view as MV

    f = out / "macro_view.md"
    if not f.exists():
        return []
    view = MV.parse(escalation.MARKER_RE.sub("", f.read_text(encoding="utf-8")))
    if not view.tracks:
        return []
    done = MT.load(out / MT.TRACK_JSON, None)
    try:
        res = MT.track(client, view, industry=_industry_path(code), as_of=as_of, corpus=r.corpus,
                       us=False, done=done)
    except Exception as e:                                  # noqa: BLE001
        return [f"宏观跟踪指标检索未执行（{e.__class__.__name__}: {str(e)[:120]}）"]
    notes: list[str] = []
    lost = [i.indicator for i in res.items if not i.sources]
    if lost and fallback is not None:
        try:
            again = MT.track(fallback, view, industry=_industry_path(code), as_of=as_of, corpus=r.corpus,
                             us=False, done=res)
            again.removed = res.removed
            res = again
        except Exception as e:                              # noqa: BLE001
            notes.append(f"宏观跟踪指标补采未执行（{e.__class__.__name__}: {str(e)[:120]}）")
        got = [i.indicator for i in res.items if i.sources and i.indicator in lost]
        if got:
            notes.append(_refilled_line("宏观跟踪指标", got))
    try:
        MT.save(res, out / MT.TRACK_JSON)
    except OSError as e:
        notes.append(f"宏观跟踪指标未能落盘（{e.__class__.__name__}）——第二阶段读不到这些读数")
    # 看板与门①（md）给结论原文与出处；撰写提示词（pr）只给不带数字的版本（终审 2）
    md["宏观定性"] = md["宏观定性"] + "\n" + MT.summary(res)
    pr["宏观定性"] = (pr.get("宏观定性") or "") + "\n" + MT.writer_summary(res)
    _refresh_external_md(r, md)
    return notes + [f"宏观跟踪指标检索失败：{x}" for x in res.failed]


def _collect_module(module: str, code: str, r, as_of: date, out: Path | None, client,
                    context: dict[str, str], fallback=None) -> list[str]:
    """一个定性模块开工前的开放网络采集。`openweb_<模块>.json` 已在 → 读回、不重采（第一次调用重跑时，
    模块看到的资料与首跑相同）；否则检索、入库、落盘。失败只记清单，不阻断模块。返回清单条目。"""
    from ir_agent.sources import openweb
    from ir_agent.sources.external import Corpus

    name, label = openweb.MODULE_NAME[module], _MODULE_SHORT[module]
    path = out / f"openweb_{module}.json" if out is not None else None
    if client is None and (path is None or not path.exists()):
        return []                       # 没有联网客户端（离线调用）也没有落盘结果：不采集
    if getattr(r, "corpus", None) is None:
        r.corpus = Corpus(as_of=as_of)
    if path is not None and path.exists():
        return _openweb_notes(openweb.load(path, r.corpus), label)
    try:
        res = openweb.gather_module(client, module, code=code, company=_company_name(code),
                                    industry=_industry_path(code), as_of=as_of, corpus=r.corpus,
                                    context=context, fallback=fallback)
    except Exception as e:                                  # noqa: BLE001
        return [f"{name}：开放网络采集未执行（{e.__class__.__name__}: {str(e)[:120]}）"]
    notes: list[str] = []
    if path is not None:
        try:
            openweb.save(res, path)
        except Exception as e:                              # noqa: BLE001
            notes.append(f"{name}：开放网络资料未能落盘（{e.__class__.__name__}: {str(e)[:120]}）"
                         "——本阶段可用，但第二阶段读不到，相关外部引文到时可能核验不过")
    return notes + _openweb_notes(res, label)


def _load_openweb(code: str, r, as_of: date, out: Path, client,
                  industry: str) -> list[str]:
    """开放网络文档入语料库。返回要记进产物清单的条目。

    **这里不能放进 `_analyse_facts`。** 那一层的不变量写在它自己的
    docstring 上：「不调模型，因此两个阶段都要跑」。而本函数要调模型，
    放进去有两个后果，第二个是致命的：

      1. 成本翻倍 —— 两个阶段各跑一次
      2. 第二阶段可能取到**与第一阶段不同的文档**，于是第一阶段正文里
         写下的外部引文，在第二阶段核验不过

    第 2 条是本项目已经吃过的那类亏。根因同一个：**一个不可复现的产物
    被放在了会被重跑的位置上。** corpus.gather 能待在确定性层，是因为
    东财接口同 as_of 返回同一批研报；discover 没有这个性质，网页本身
    也会变。因此第一阶段落盘、第二阶段读回（见 `_restore_openweb`）。
    """
    from ir_agent.sources import openweb
    from ir_agent.sources.external import Corpus

    if r.corpus is None:
        r.corpus = Corpus(as_of=as_of)
    try:
        res = openweb.gather(client, code=code, company=_company_name(code),
                             industry=industry, as_of=as_of, corpus=r.corpus)
    except Exception as e:                                  # noqa: BLE001
        return [f"开放网络采集未执行（{e.__class__.__name__}: {str(e)[:120]}）"]

    skipped: list[str] = []
    try:
        openweb.save(res, out / openweb.OPENWEB_JSON)
    except Exception as e:                                  # noqa: BLE001
        # **落盘失败不能连带毁掉本轮研究。** `save()` 底层是
        # `Path.write_text`，输出目录被回收、磁盘写满、权限被收回都会在
        # 这里炸——这些是运行环境的事，不是采集失败，不该把整轮 analyse
        # 一起拖下水。
        #
        # 但也不能只说「保存失败」了事：`res.docs` 里的文档此刻已经在
        # `r.corpus` 里，本轮简报仍能引用它们、核验也能通过；跨阶段却
        # 存活不了——`_restore_openweb` 读的正是这里本该写出的文件，
        # 读不到就是空语料库。于是简报正文里写下的开放网络引文，到了
        # 第二阶段会被自己的核验闸门拒掉。这个具体后果必须说出来，
        # 不能让读者以为"保存失败"只是无关痛痒的一句话。
        skipped.append(
            f"开放网络资料未能落盘（{e.__class__.__name__}: {str(e)[:120]}）"
            "——本阶段采集到的文档仍在本轮语料库中、可支撑当前简报，"
            "但不会跨阶段存活：第二阶段读不到这份文件，"
            "简报中写下的相关外部引文到时可能核验不过")

    if not res.docs:
        # **「一篇都没取到」不等于「没有可说的细节」。** 候选一个都没
        # 抓成功、与候选找到了但逐个抓取失败，是两种不同的现场——前者
        # 该去查采集提示词或联网工具，后者该去查抓取环节；不把
        # fetch_failed/missing_slots 带出来，两者在终端上长得一模一样。
        extra: list[str] = []
        if res.fetch_failed:
            extra.append(f"{res.fetch_failed} 篇抓取失败")
        if res.missing_slots:
            extra.append("缺失主题：" + "、".join(res.missing_slots))
        detail = "（" + "；".join(extra) + "）" if extra else ""
        skipped.append(f"开放网络资料：一篇都没取到{detail}，"
                       "定性判断的外部依据仍只有券商研报一类来源")
        return skipped

    return skipped + _openweb_notes(res)


def _openweb_notes(res, label: str = "") -> list[str]:
    """采集结果里要记进产物清单的条目。**两个阶段共用同一份措辞。**

    两处各写一遍同一组说明，早晚会分叉——而且已经分叉过：
    `_restore_openweb` 此前只报 `model_dated`，把 `missing_slots` 与
    `fetch_failed` 整个丢掉，而第二阶段产出的恰恰是 report.md 这个最终
    交付物。第一阶段说了「竞争格局与份额：未取到」，第二阶段的读者却
    什么都看不到，只能以为资料是全的。

    缺口口径是产品承诺的一部分，不是某一个阶段的内部细节，因此单一定义
    放在这里，两个阶段都调它。

    **格式：一行一条，缩进的 `·`，跟 `openweb.summary()` 同构，不是
    `；` 拼成一整行。** 此前这里把「N 篇抓取失败：原因 1；原因
    2」「缺口 1：未取到」「缺口 2：未取到」全部揉进同一段用 `；` 连
    的文字，而失败原因本身也带着 `：`（`f"{url}：{诊断}"`）——三层
    「用『；』分隔的条目」「条目内部又用『：』分隔的字段」叠在一行，
    读者（以及任何做字符串切分的下游）分不出「行业规模与增速：未取到」
    到底是第四条抓取失败原因，还是缺口清单里独立的一条。十条失败原因
    时这行能长到一千六百字符，直接糊进 md/state.json/看板。`openweb.
    summary()` 早就用「每行一条、缩进 `·`」的格式解决了同一个问题——
    这里改成同一种格式，携带的信息一个字都没少，只是换成人和程序都能
    分清边界的排布。仍然只返回**一个**列表元素（内部用换行分隔），不
    改变 `_load_openweb`/`_restore_openweb` 把它拼进 `skipped`（每个
    元素对应清单里一行）的既有语义。
    """
    # 前缀与「开放网络资料：一篇都没取到…」刻意分开。那条是真缺口、
    # 该落 `_mark` 的「未生成」；本条是**采到了之后**的注意事项清单
    # （抓取失败几篇、哪个槽位没取到、主机校验是否降级），把它也
    # 标成「未生成」就是在说没采到——而 docs 里明明有东西。
    # 见 `research._PREFIX` 的注释：这是同一个失败的第四次。
    lines: list[str] = [f"开放网络资料采集（{label}）：" if label else "开放网络资料采集："]
    for note in getattr(res, "search_failed", []):
        lines.append(f"  · {note}")
    if res.fetch_failed:
        # `fetch_failed` 曾经是个不透明的数字——「模型给了个 PDF」「模型
        # 给了个内网地址」「这个域名 DNS 解析不出来」「正文提取为空」
        # 四种截然不同的诊断，打印出来长得一模一样。带代理的机器上尤其
        # 会撞见其中一种把全部候选一次性打光（见 openweb.OpenWebResult.
        # fetch_failed_reasons 的注释），读者必须能分清是哪一种，而不是
        # 只看到一个数字猜。
        lines.append(f"  · {res.fetch_failed} 篇抓取失败")
        for reason in res.fetch_failed_reasons:
            lines.append(f"    - {reason}")
    if res.model_dated:
        lines.append(f"  · {res.model_dated} 篇的发布日期由模型给出，"
                     "未经代码核验")
    if res.host_check_degraded:
        # 环境决定的降级，不是缺陷——但读者无从从「N 篇入库」里看出
        # 「这一轮的内网地址拦截靠的是代理、不是本代码」。见
        # `openweb.OpenWebResult.host_check_degraded` 与
        # `openweb._reject_unsafe_host` 里那段实跑事故记录。
        lines.append(f"  · {res.host_check_degraded} 篇入库时主机安全校验"
                     "降级（本机 DNS 被代理劫持，IP 层校验无从进行）"
                     "——内网地址拦截本轮依赖代理侧")
    if getattr(res, "refilled", None):
        lines.append("  · " + _refilled_line("", res.refilled))
    for slot in res.missing_slots:
        # 按模块采集时缺口带模块名（spec 2026-11-21-staged-collection §3）：「战略：替代品与新进入者 未取到」
        lines.append(f"  · {label}：{slot} 未取到" if label else f"  · {slot}：未取到")
    if len(lines) == 1:
        return []
    return ["\n".join(lines)]


def _media_tier_note(corpus) -> list[str]:
    """依据引用了 Tier.MEDIA 级来源、核验仍然通过——不拒绝，但必须在
    产物清单里说出来。

    `TIER_RULE[Tier.MEDIA]` 写死「仅作线索，不得作为依据」，但
    `Corpus.verify()`（`basis.validate()` 的核验基准）对任何分级的
    文档一视同仁地放行，只要引文逐字出现——这条分级规矩此前只活在
    提示词里，代码毫无察觉。两轮评审都指出这个洞。用户的决定是警告、
    不是硬拒绝：产业链分析已经因为一次引文核验失败整节夭折过三次，
    「引文找不到」和「引文找得到但来源分级不够格」是两种严重程度
    截然不同的问题，不能用同一种「拒绝」处置。

    `Corpus.verify()` 每命中一次**此前没见过的** (文档, 引文) 组合就往
    `corpus.media_cited` 追加一条记录，按这个键去重（见该字段与
    `verify()` 的文档字符串）——`validate()` 从 strategy.py/
    value_chain.py/macro_view.py/assume.py 好几个模块调用，且每个模块
    自己的 `check()` 循环里 `max_attempts=3`，被打回重试的草稿也会
    重新跑一遍 `validate()`。不去重的话，这里报的「N 处」数的是"重试
    了几次"，跟读者关心的"最终定稿实际依赖了几条 MEDIA 依据"是两件
    不同的事，且会随重试次数虚高——这行文案是产物清单里一条肯定性
    声明，报错比不报更糟。去重之后，`len(corpus.media_cited)` 数的是
    不同的 (文档, 引文) 组合数，即下文「N 处」里的**处**：同一篇文档
    的两条不同引文算两处，同一条引文（哪怕来自不同依据对象、不同
    重试轮次）只算一处。这里不去每个调用点分别处理，只在本阶段研究
    流程收尾、写 `ResearchOutcome.skipped` 之前读一次
    `corpus.media_cited` 的总数，与 `_openweb_notes` 汇总
    `res.fetch_failed_reasons` 是同一个思路：调用方各自往同一个
    累加器上记账，产物清单在最后统一渲染一次。
    """
    if corpus is None or not corpus.media_cited:
        return []
    from ir_agent.sources.external import TIER_RULE, Tier
    return [f"依据引用财经媒体级来源 {len(corpus.media_cited)} 处，"
           f"核验通过但分级规则是「{TIER_RULE[Tier.MEDIA]}」"]


def _factor_host_check_note(factor_data: dict) -> list[str]:
    """`gaps.collect` ④外部网络分支——轮次级主机安全校验降级聚合。

    **与 `_openweb_notes` 里「N 篇入库时主机安全校验降级」说的是同一件
    事**（`Fetched.host_check_degraded` 的契约，见 openweb.py:770-773：
    「降级不阻断抓取，但必须一路传到产物清单」），但两条聚合覆盖的是
    两个不同的 fetch 调用点：`_openweb_notes` 读的是 `openweb.gather`
    自己记的 `OpenWebResult.host_check_degraded`；`gaps.collect` ④分支
    走的是 `openweb.verify_finding` 这第二个调用点，从来没有往
    `OpenWebResult` 记过账，此前因此一直是真实的欠计数（见
    `gaps.py` 第 394-410 行、`FactorData.host_check_degraded` 字段
    上的注释）——不是已经解决、只是换了个地方展示。

    **不并进 `_openweb_notes` 那一条，两条分开报。** 那一条数的单位是
    **文档**（`res.docs` 里入库的篇数）；这里数的单位是**因子**
    （`gaps.FactorData`，一个因子的证据可能对应好几条 finding/文档，
    只要其中任意一条降级过，这个因子就算一次）。两种不同的计数单位
    拼进同一句话，算出来的数字谁都解释不清是「几篇」还是「几个」。

    **只读结构化字段 `FactorData.host_check_degraded`，不碰
    `note` 文本。** `note` 是拼给人看的展示字符串，`gaps.collect` 已经
    把同一个谓词写成人话塞进它自己那条 note 里——但这里不能从 note
    正则反解同一个事实：`assume._match_excerpt` 上面记着这类下游代码
    从 `note` 里正则反解结构化事实、note 措辞一变就悄悄失效的实跑事故。
    `host_check_degraded` 这个布尔字段正是为了让这次聚合不必重蹈覆辙
    才加的（见该字段自己的注释）。
    """
    n = sum(1 for fd in factor_data.values() if fd.host_check_degraded)
    if not n:
        return []
    # **这个前缀是 `research._PREFIX` 的一个键，不是装饰。** 此前整句以
    # 数字起头，任何字面前缀都匹配不上，`research._mark` 落到默认分支，
    # 把一条降级提示印成「– 未生成：3 个因子采集时…」——而这些因子明明
    # 采到了。前缀与 `gaps.collect` 的真缺口条目「因子数据采集（…失败）」
    # 刻意分开（后者是整体没采到，该落「未生成」）；冒号之后的正文与
    # `_openweb_notes` 的「N 篇入库时主机安全校验降级（…）——…」同一份
    # 措辞，只换计数单位。
    return [f"因子外部资料采集：{n} 个因子采集时主机安全校验降级（本机 DNS "
           "被代理劫持，IP 层校验无从进行）——内网地址拦截本轮依赖代理侧"]


def _restore_openweb(r, out: Path) -> list[str]:
    """第二、三次调用：读回第一次调用落盘的开放网络文档。**不重新采集。**

    按模块落盘（spec 2026-11-21-staged-collection §3）：按 宏观 → 战略 → 产业链 的顺序读回
    `openweb_<模块>.json`；一个模块文件都没有时（改动前的产物）退回读整份 `openweb.json`。"""
    from ir_agent import citable
    from ir_agent.sources import openweb
    from ir_agent.sources.external import Corpus

    # 引用区里的外部数字出自这些文档，跟着一起读回
    cited = citable.load(r.ledger, out) if getattr(r, "ledger", None) is not None else []
    files = [(m, out / f"openweb_{m}.json") for m in openweb.MODULES]
    if not any(f.exists() for _, f in files):
        return cited + _restore_openweb_legacy(r, out)
    from ir_agent import macro_track as MT
    if r.corpus is None:
        r.corpus = Corpus(as_of=r.as_of)
    code = getattr(r, "code", "") or ""
    notes: list[str] = list(cited)
    for m, f in files:
        label = _MODULE_SHORT[m]
        if not f.exists():
            notes.append(f"开放网络资料（{label}）：{label}：未跨阶段存活（未找到 {f.name}），外部引文可能核验不过")
            continue
        res = openweb.load(f, r.corpus)
        if res.docs:
            notes += _openweb_notes(res, label)
        elif set(res.missing_slots) == set(openweb.module_slots(m, code)):
            # 与旧逻辑同一信号：第一阶段零文档时缺口等于本模块槽位全集；损坏文件读出来缺口为空
            notes.append(f"开放网络资料（{label}）：{label}：第一阶段确实一篇都没采到（并非本次读取丢失）")
        else:
            notes.append(f"开放网络资料（{label}）：{label}：未跨阶段存活（落盘文件读不出文档，可能已损坏或为空），"
                         "外部引文可能核验不过")
    MT.load(out / MT.TRACK_JSON, r.corpus)      # 宏观跟踪指标的文章（没有这份文件 = 没有跟踪指标）
    return notes


def _restore_openweb_legacy(r, out: Path) -> list[str]:
    """改动前的产物：读回整份 `openweb.json`。**不重新采集。**

    落盘文件缺失或损坏时照常继续，只记清单 —— 重跑 discover 会引入第一
    阶段没有的文档，那正是这套落盘机制要防的事。
    """
    from ir_agent.sources import openweb
    from ir_agent.sources.external import Corpus

    path = out / openweb.OPENWEB_JSON
    if not path.exists():
        return ["开放网络资料未跨阶段存活（未找到 "
                f"{openweb.OPENWEB_JSON}），外部引文可能核验不过"]
    if r.corpus is None:
        r.corpus = Corpus(as_of=r.as_of)
    res = openweb.load(path, r.corpus)
    if not res.docs:
        # **零文档有两种截然不同的成因，不能用同一句话交代。**
        #
        #   (a) 第一阶段 gather() 确实一篇都没采到——这不是本次读取丢了
        #       什么，语料库从一开始就是空的。
        #   (b) 落盘文件存在但已损坏/为空——openweb.load() 对结构性损坏
        #       的 JSON 会整体降级为空 `OpenWebResult()`，这时才是真的
        #       "跨阶段没存活"，本该在的文档丢了。
        #
        # 用 missing_slots 分辨两者：gather() 在零文档时，SLOTS 里每个
        # 固定槽位都没有命中任何候选，`missing_slots` 因此必然等于
        # `SLOTS` 全集（见 openweb.gather 末尾的
        # `res.missing_slots = [s for s in SLOTS if not per_slot.get(s)]`）。
        # 而 load() 对损坏文件的降级路径构造的是一个全新的
        # `OpenWebResult()`，其 `missing_slots` 用的是 dataclass 默认值
        # 空列表——不会凑巧等于 SLOTS 全集。因此
        # `set(missing_slots) == set(SLOTS)` 是「第一阶段真的什么都没
        # 采到」独有的信号，损坏文件产生不出这个信号。
        if set(res.missing_slots) == set(openweb.SLOTS):
            return ["开放网络资料：第一阶段确实一篇都没采到（并非本次读取"
                    "丢失），定性判断的外部依据仍只有券商研报一类来源"]
        return ["开放网络资料未跨阶段存活（落盘文件读不出文档，"
                "可能已损坏或为空），外部引文可能核验不过"]
    # **第一阶段记下的缺口在这里同样要报。** 落盘文件里
    # `missing_slots`/`fetch_failed` 都在，此前只挑了 `model_dated` 出来讲，
    # 其余两项读回后被丢掉——第二阶段的产物是 report.md，读者不会再回头
    # 去看第一阶段的终端输出。措辞与第一阶段同源，见 `_openweb_notes`。
    return _openweb_notes(res)


def _restore_announce(r, out: Path) -> list[str]:
    """第二阶段：读回第一阶段落盘的公司公告。**不重新采集。**

    与 `_restore_openweb` 同一条理由：公告的挑选要调模型，重跑会挑出
    与第一阶段不同的公告，第一阶段正文里的公告引文因此核验不过。公告
    又是 `Tier.COMPANY`——这套设计里唯一够格直接支撑因子取值的第一手
    披露——最好的证据不能是最不耐久的那一类。

    读回照样走时点守卫（`announce.load` 内部走 `corpus.add_if_visible`）。

    **零文档的成因这里只能分辨一部分，不能照抄 `_restore_openweb`。**
    那边靠 `set(missing_slots) == set(SLOTS)` 区分「第一阶段真的什么都
    没采到」与「文件损坏」，该信号之所以存在，是因为 `openweb.gather`
    在零文档时把 `missing_slots` 填成槽位全集，而损坏文件降级出来的
    `OpenWebResult()` 里它是空列表。公告没有槽位，`candidates` 在
    「第一阶段确实没有候选」与「文件损坏」两种情形下都是 0——那个信号
    不存在。于是分三种情形：

      (a) 文件不存在——没落过盘。
      (b) 有候选但没入库——可分辨：数字是第一阶段亲手记下的。
      (c) 候选为零——**分辨不出**，如实把两种可能都说出来。

    不去找一个替代信号，也不挑更可能的那一种猜：本项目的原则是
    「缺什么必须显式列出来」，一份声称了自己并不知道的成因的清单，
    比一句「不知道」更糟。
    """
    from ir_agent.sources import announce
    from ir_agent.sources.external import Corpus

    path = out / announce.ANNOUNCE_JSON
    if not path.exists():
        # 文件不存在也有不止一种成因：第一阶段采集抛了异常没走到落盘、
        # 落盘失败（第一阶段已有清单条目）、或这是本机制上线之前产出的
        # 阶段一产物。这里同样分辨不出，列出来而不是挑一种。
        return ["公司公告未跨阶段存活（未找到 "
                f"{announce.ANNOUNCE_JSON}——第一阶段可能采集未执行或落盘"
                "失败，也可能是本机制上线前产出的阶段一产物），"
                "公告引文可能核验不过"]
    if r.corpus is None:
        r.corpus = Corpus(as_of=r.as_of)
    res = announce.load(path, r.corpus)
    if res.docs:
        # 第二阶段的产物是 report.md，读者不会再回头去看第一阶段的终端
        # 输出——候选/挑选/取文失败这些计数要在这里再说一遍。
        # **前缀不能省**：`research._mark` 按前缀给标记，不认识的一律打成
        # 「– 未生成：」——而这条是成功读回。键见 `research._PREFIX`。
        #
        # **子行的缩进与符号也要处理。** `announce.summary` 的多行输出里
        # 子行是 `  – …`（`–` 在本清单里就是「未生成」的符号），而
        # `research.summary` 只给条目的第一行加前缀：不处理的话，读回成功
        # 的子细节（取文失败、被忽略的挑选）会以 `  – ` 起头、缩进还比
        # 父行浅，读起来像一条条顶层的「未生成」。这里把子行整体再缩进
        # 一层（落在父行之下）、把 `–` 换成 `·`。`announce.summary(res,
        # lead=…)` 才是不做字符串手术的做法，已明确推迟。
        head, *kids = announce.summary(res).removeprefix("公司公告 ") \
            .split("\n")
        kids = ["    " + re.sub(r"^(\s*)– ", r"\1· ", k) for k in kids]
        return ["公司公告读回：" + "\n".join([head, *kids])]
    if res.candidates:
        return [f"公司公告：一篇都没入库（候选 {res.candidates} 条，"
                f"按分类代码排除 {res.rejected} 条、入库 {res.picked} 条，"
                f"取文失败 {res.fetch_failed} 篇）"]
    return ["公司公告：读回 0 篇且候选数为 0——分辨不出是第一阶段确实没有候选"
            f"公告，还是落盘文件（{announce.ANNOUNCE_JSON}）已损坏或为空"
            "（损坏的文件整份降级为零候选，与前者读回来一模一样）；"
            "若是后者，公告引文可能核验不过"]


def _load_announce(code: str, r, as_of: date, out: Path,
                   md: dict) -> list[str]:
    """公司公告入语料库并落盘。返回要记进产物清单的条目。

    **没有 `client`，也没有 `factors`。** 挑选改为 `announce.is_substantive`
    的确定性标题分类：`factors` 此前来自方法论预研的分解式，而预研已挪到
    辩论① 之后 —— 那条依赖会让挑选的唯一判据恒为空。因子定向挪到消费端，
    由 `gaps._match_announce` 按因子做全文检索，那时因子已经知道了。

    **仍然不能放进 `_analyse_facts`。** 挑选确定性化之后，原本禁止它的
    理由（模型会在第二阶段重新挑、挑出与第一阶段不同的公告）已经消失；
    但搬进去会让第二阶段每轮重抓 PDF，而收益只是省掉一套正在正常工作的
    落盘读回机制（`_restore_announce`）。那是独立的清理，不混进这次重构。
    下面这段原有的说明保留，因为它记着那个洞当初是怎么出现的：

    这个失败在 Task 7.5 之前**无条件成立**——公告当时既不落盘也无读回，
    第二阶段的语料库里压根没有它们，不是什么假想的理由。是本函数的落盘
    加 `_restore_announce` 的读回才把它消除。消除的前提是第二阶段**只读回、
    不重采**，所以它仍然不能进 `_analyse_facts`：那样读回就形同虚设。
    根因与 `_load_openweb` 同一个：不可复现的产物不能放在会被重跑的位置。

    与 `_load_openweb` 不同的是**本函数不需要联网工具的 client**：
    模型只从代码取回的清单里挑下标，不上网。
    """
    from ir_agent.sources import announce
    from ir_agent.sources.external import Corpus

    if r.corpus is None:
        r.corpus = Corpus(as_of=as_of)
    try:
        res = announce.gather(code=code, company=_company_name(code),
                              as_of=as_of, corpus=r.corpus,
                              cache_dir=out / "pdf")
    except Exception as e:                                  # noqa: BLE001
        return [f"公司公告采集未执行（{e.__class__.__name__}: {str(e)[:120]}）"]

    skipped: list[str] = []
    try:
        announce.save(res, out / announce.ANNOUNCE_JSON)
    except Exception as e:                                  # noqa: BLE001
        # **落盘失败不能连带毁掉本轮研究，也不能只说「保存失败」**——
        # 理由与 `_load_openweb` 里同一处完全相同：`save()` 底层是
        # `Path.write_text`，输出目录被回收/磁盘写满/权限被收回都是运行
        # 环境的事，不是采集失败；而 `res.docs` 此刻已在 `r.corpus` 里，
        # 本轮简报仍能引用、核验也能通过，跨阶段却存活不了——
        # `_restore_announce` 读的正是这里本该写出的文件。简报里写下的
        # 公告引文到第二阶段会被自己的核验闸门拒掉，这个具体后果必须说出来。
        skipped.append(
            f"公司公告未能落盘（{e.__class__.__name__}: {str(e)[:120]}）"
            "——本阶段采集到的公告仍在本轮语料库中、可支撑当前简报，"
            "但不会跨阶段存活：第二阶段读不到这份文件，"
            "简报中写下的公告引文到时可能核验不过")

    md["公司公告"] = announce.summary(res)
    if not res.docs:
        return skipped + [
            f"公司公告：一篇都没入库（候选 {res.candidates} 条，"
            f"按分类代码排除 {res.rejected} 条、入库 {res.picked} 条，"
                f"取文失败 {res.fetch_failed} 篇）"]

    notes: list[str] = []
    if res.fetch_failed:
        notes.append(f"{res.fetch_failed} 篇取文失败")
        notes += [f"  - {x}" for x in res.fetch_failed_reasons]
    notes += [f"忽略了一条挑选：{x}" for x in res.ignored]
    if not notes:
        return skipped
    # 同上，与「公司公告：一篇都没入库…」分开：走到这里 res.docs 非空，
    # 公告是**采到了**的，notes 只是取文失败与被忽略挑选的注意事项。
    return skipped + ["公司公告采集：\n"
                      + "\n".join(f"  · {x}" for x in notes)]


def _annual_cache_dir() -> Path:
    """年报 PDF 的缓存目录。**`_load_sections` 与门① 清单共用这一处。**

    文件名由 `annual_pdf._download` 取网址末段。两处若各写一遍目录，门①
    清单列出的路径与实际缓存的路径会悄悄分开。
    """
    return Path("snapshots") / "pdf"


def _annual_tag(r) -> str:
    """年报编号的标签 `〔年报·…〕`（spec 2026-12-06 出处编号）。本仓只做 A 股，恒为「年报」；
    与 us-ir-agent 保持同名入口（那边美股返回「10-K」），调用处两仓一致。"""
    return "年报"


def _id_kw(r) -> dict:
    """`render_ids` 系列的参数：本次语料库、章节页码（年报叙述章节没读时为 None：章节编号只渲染名称）、年报标签。"""
    from ir_agent import provenance
    secs = getattr(r, "sections", None)
    pages = (provenance.section_pages(secs) if secs is not None
             else getattr(r, "section_pages", None))      # 后续阶段不重读年报：用 state.json 里存的页码表
    return dict(corpus=getattr(r, "corpus", None), sections_pages=pages, annual_tag=_annual_tag(r))


def _restore_section_pages(r, out: Path) -> None:
    """读回第一、二次调用存进 `state.json` 的章节页码表（`section_pages`），挂到 `r.section_pages`。
    后续阶段（重出阅读版、判断项、估值、研报）不重读、不重解析年报 PDF，章节编号照样渲染出「原文第 N 页」。
    旧目录没有这一项、或读不出来：不挂，章节编号按名称渲染（不带页码），不报错。"""
    try:
        got = json.loads((Path(out) / STATE).read_text(encoding="utf-8")).get("section_pages")
        pages = {str(k): int(v) for k, v in got.items()} if isinstance(got, dict) else None
    except (OSError, ValueError, TypeError, AttributeError):
        pages = None
    if pages is not None:
        r.section_pages = pages


def _render_ids(r, text: str) -> str:
    """人看的产物（门清单、辩论摘要）里的资料编号 → `出版方《标题》（日期）` / `年报·章节（原文第 N 页）`。
    `r` 为 None（单元测试直接调用）时只去数字标签。"""
    if r is None:
        from ir_agent.numcheck import strip_number_tags
        return strip_number_tags(text)
    from ir_agent import provenance
    return provenance.render_ids_prose(text, **_id_kw(r))


def _use_reading(r, out: Path | None) -> None:
    """用上逐份阅读存下的原句：资料库里的文档现在就换，年报各节在 `_load_sections` 读取时换。没有读过就照旧。"""
    r.reading_dir = out
    reading.apply(getattr(r, "corpus", None), out)


def _load_sections(r):
    """年报叙述章节 —— 战略与产业链分析的证据基础。"""
    from ir_agent.sources.annual_sections import extract
    from ir_agent.sources.annual_pdf import _download

    if not r.annual_url:
        return None, "年报叙述章节（未找到年报公告）"
    try:
        data = _download(r.annual_url, _annual_cache_dir())
        return reading.with_sections(extract(data, code=r.code), getattr(r, "reading_dir", None)), ""
    except Exception as e:                                  # noqa: BLE001
        return None, f"年报叙述章节（{e.__class__.__name__}: {e}）"


_FACT_FIELDS = ("key", "unit", "period", "source_id", "currency", "confidence", "basis")


def _segments_cache(r, code: str, as_of: date) -> Path:
    return Path(r.store.root) / "_cache" / f"segments_{code}_{as_of.isoformat()}.json"


def _load_concentration(code: str, r, as_of: date) -> tuple[str, str, str]:
    """客户与供应商集中度进账本与战略、产业链的材料（`sources/concentration.py`）。只在 FY 运行。

    第一次取到就落盘（`_cache/concentration_*`），之后各阶段读回、不再取。取不到不停：材料里写明「没有取到」。"""
    from ir_agent.ledger import Fact, Method
    from ir_agent.sources import concentration as C

    period = str(getattr(r, "period", "") or "")
    if not period.endswith("FY") or getattr(r, "store", None) is None or getattr(r, "ledger", None) is None:
        return "", "", ""
    cache = Path(r.store.root) / "_cache" / f"concentration_{code}_{as_of.isoformat()}.json"
    err = ""
    try:
        if cache.exists():
            d = json.loads(cache.read_text(encoding="utf-8"))
            c, sid, seen = C.from_json(d), d["source_id"], date.fromisoformat(d["as_of"])
        else:
            c, sid, seen = _read_concentration(code, r, as_of)
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps({**C.to_json(c), "source_id": sid, "as_of": seen.isoformat()},
                                        ensure_ascii=False, indent=1), encoding="utf-8")
        for f in C.facts(c, period, seen, sid):
            r.ledger.put(f)
    except Exception as e:                                  # noqa: BLE001
        c, err = None, f"客户与供应商集中度没有取到（{e.__class__.__name__}），不能据此说客户或供应商分散"
    r.concentration = C.render(c, period)
    return r.concentration, r.concentration, err


def _read_concentration(code: str, r, as_of: date) -> tuple:
    """返回（集中度，快照编号，披露日）。"""
    from datetime import datetime

    from ir_agent.sources import annual_pdf, annual_segments
    from ir_agent.sources import concentration as C

    if not getattr(r, "annual_url", ""):
        raise LookupError("没有年报")
    c = C.parse_annual("\n".join(annual_segments.pages_of(annual_pdf._download(r.annual_url, _annual_cache_dir()))))
    sid = r.store.save(source="annual_concentration", payload=C.to_json(c), url=r.annual_url, fetched_at=datetime.now())
    return c, sid, r.ledger.get("revenue", r.period, as_of).as_of


def _segments_summary(facts) -> str:
    from ir_agent.sources.segments import AXIS_CN

    axes = sorted({f.key.split(".")[1] for f in facts if f.key.startswith("seg_rev.")},
                  key=list(AXIS_CN).index)
    vols = {f.key.split(".", 1)[1] for f in facts if f.key.startswith("vol_")}
    return (f"分部与产销量：账本写入 {len(facts)} 条（分部维度：{'、'.join(AXIS_CN[a] for a in axes) or '无'}；"
            f"产销量 {len(vols)} 项）")


def _load_segments(code: str, r, as_of: date) -> tuple[str, str, str]:
    """A 股分部收入 / 成本 / 毛利率与产销量进账本（spec 2026-12-05 6.1）。只对标的公司、只在 FY 运行。

    东财主营构成为主、年报兜底并比对（`seg_facts.build`）。**第一次取到就落盘**（`_cache/segments_*`），
    之后各阶段 `_analyse_facts` 读回放进账本、不再联网 —— 与 `industry.*` 一样每阶段重建。两源都取不到、
    或东财取数出错时不落盘（下一阶段还能再试），也不抛：只少了分部数据。说明进 `r.warnings`，前缀「分部收入：」。"""
    from datetime import datetime

    from ir_agent import citable, seg_facts
    from ir_agent.ledger import Fact, Method
    from ir_agent.sources import annual_pdf, annual_segments, em_mainop

    period = str(getattr(r, "period", "") or "")
    if (not period.endswith("FY") or getattr(r, "store", None) is None
            or getattr(r, "ledger", None) is None):
        return "", "", ""
    cache = _segments_cache(r, code, as_of)
    if cache.exists():
        d = json.loads(cache.read_text(encoding="utf-8"))
        facts = [Fact(**{k: x.get(k) for k in _FACT_FIELDS}, value=Decimal(x["value"]),
                      as_of=date.fromisoformat(x["as_of"]), method=Method(x["method"]),
                      derived_from=tuple(x.get("derived_from") or ())) for x in d["facts"]]
        notes = d.get("notes", [])
        long = [citable.Cite.from_json(x) for x in d.get("long") or []]
    else:
        year = int(period[:4])
        try:
            rev = r.ledger.get("revenue", f"{year}FY", as_of)
        except Exception:                                   # noqa: BLE001
            return "", "", "分部收入（账本没有本期营业收入，无从勾稽）"
        try:
            as_of_prev = r.ledger.get("revenue", f"{year - 1}FY", as_of).as_of
        except Exception:                                   # noqa: BLE001
            as_of_prev = None
        notes: list[str] = []
        em, em_sid, em_failed = {}, None, False
        older: dict = {}
        far: dict = {}                               # 更早的年份：只供引用和画图，不进账本
        try:
            rows, em_sid = em_mainop.fetch(code, r.store)
            em, em_notes = em_mainop.parse(rows, year)
            notes += em_notes
            for y in range(year - 1, year - seg_facts.HIST_YEARS, -1):   # 同一份响应里的往年；取不到营收的年份不要
                try:
                    old = r.ledger.get("revenue", f"{y}FY", as_of)
                    got = em_mainop.parse(rows, y)[0]
                except Exception:                           # noqa: BLE001
                    continue
                if got:
                    far[y] = (got, old.value, old.as_of)
                    if y >= year - 2:                       # 近两年进账本，供因子历史回算
                        older[y] = far[y]
            if not em:
                notes.append(f"东财主营构成没有 {year} 年报期数据，全部取自年报")
        except Exception as e:                              # noqa: BLE001
            em_failed = True
            notes.append(f"⚠ 东财主营构成取数失败（{getattr(e, 'detail', e.__class__.__name__)}），全部取自年报；重跑时会再取")
        pdf, vols, pdf_sid, pdf_failed = {}, [], None, False
        if getattr(r, "annual_url", ""):
            try:
                pages = annual_segments.pages_of(annual_pdf._download(r.annual_url, _annual_cache_dir()))
                pdf, seg_txt = annual_segments.parse_segments(pages)
                vols, vol_txt = annual_segments.parse_volumes(pages)
                if seg_txt or vol_txt:
                    pdf_sid = r.store.save(source="annual_segments",
                                           payload={"segments": seg_txt, "volumes": vol_txt},
                                           url=r.annual_url, fetched_at=datetime.now())
            except Exception as e:                          # noqa: BLE001
                pdf_failed = True
                notes.append(f"⚠ 年报分部表读取失败（{e.__class__.__name__}），产销量与核对缺位；重跑时会再取")
        if not em and not pdf and not vols:
            return "", "", "分部收入（东财主营构成与年报都取不到）"
        facts, more = seg_facts.build(em, pdf, vols, revenue=rev.value, year=year, as_of=rev.as_of,
                                      as_of_prev=as_of_prev, em_sid=em_sid, pdf_sid=pdf_sid, older=older)
        notes += more
        try:
            long = seg_facts.history(facts, {**far, year: (em, rev.value, rev.as_of)}, revenue=rev.value, year=year, em_sid=em_sid)
        except Exception as e:                              # noqa: BLE001
            long = []
            notes.append(f"多年分业务没有排出来（{e.__class__.__name__}: {str(e)[:120]}）")
        if not em_failed and not pdf_failed:                # 只有一边的结果不落盘，否则另一边恢复后也不再取
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps({"facts": [
                {**{k: getattr(f, k) for k in _FACT_FIELDS}, "value": str(f.value), "as_of": f.as_of.isoformat(),
                 "method": f.method.value, "derived_from": list(f.derived_from)} for f in facts],
                "notes": notes, "long": [c.to_json() for c in long]}, ensure_ascii=False, indent=1), encoding="utf-8")
    for f in facts:
        r.ledger.put(f)
    citable.cites(r.ledger).rebuild("cite.seg_", long)
    if getattr(r, "warnings", None) is not None:
        r.warnings.extend(f"分部收入：{n}" for n in notes)
    text = _segments_summary(facts)
    return text, text, ""


def _load_macro_view(r, as_of: date, client, macro_pr: str, *, industry: str = "",
                     out: Path | None = None, sink: list | None = None, catalog: str = ""):
    """宏观定性: 政策取向、行业周期与传导路径。补的是读数之外的那一半。撰写者 + 审核者（子项目四）。

    `industry`：行业段的模型口径（`pr["行业"]`：同业聚合）。此前宏观定性看不到行业数据，行业周期
    只能凭印象写（spec 2026-12-04-industry-cycle-design §1；本仓只做 A 股，无行业官方统计）。"""
    from ir_agent import macro_view as MV

    if r.corpus is None or not r.corpus.docs:
        return "", "", "宏观定性（无外部宏观资料，政策取向缺文字依据）"

    def run():
        return MV.assess(client, r.corpus, r.ledger, as_of, macro_pr,
                         judge=client, catalog=catalog,
                         sensitivity=MV.sensitivity_block(r.ledger, r.period, as_of),
                         industry=MV.industry_block(industry, us=False),
                         annual_tag=_annual_tag(r))[0]
    if out is None:
        view = run()
    else:
        view, st = _qual_module(
            out, prefix="macro_view", label="宏观定性", corpus=r.corpus,
            parse=lambda raw: MV.parse(raw, r.corpus),
            facts=lambda v: MV.facts(v, r.ledger, as_of, r.corpus), run=run,
            render=lambda t: _render_ids(r, t))
        if sink is not None:
            sink.append(st)
    view.conflicts = MV.cross_check(view, r.ledger, as_of)
    return _marked_summary(view), _marked_summary(view), ""


def _moat_table(r, as_of: date, out: Path | None) -> dict:
    """护城河的多年证据表（第三批第 6 项），存一份给网站。算不出时给空表：战略稿照写，只是没有这张表。"""
    from ir_agent import moat_evidence as ME

    try:
        moat = ME.build(r.ledger, as_of)
        if moat["rows"]:                                    # 账本里有年度数据才去校准（要取数，约十秒）
            moat["wacc"] = ME.wacc_of(_year_cal(r.code, r, as_of))
            if out is not None:
                (out / MOAT_JSON).write_text(json.dumps({"schema": 1, **moat}, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as e:                                  # noqa: BLE001 —— 附带的证据，不能拖垮战略稿
        print(f"护城河多年证据表没有算出来（{e.__class__.__name__}: {str(e)[:100]}）", file=sys.stderr)
        return {"rows": [], "wacc": None, "peer": {}}
    return moat


def _load_strategy(r, as_of: date, client, spot=None, *, out: Path | None = None,
                   sink: list | None = None, catalog: str = "") -> tuple[str, str, str]:
    """战略分析: 护城河、五力、关键不确定性 → 情景驱动因子。撰写者 + 审核者（子项目四）。"""
    from ir_agent import strategy

    sections, sec_err = _load_sections(r)
    if sections is None and r.corpus is None:
        return "", "", sec_err or "战略分析（无任何定性证据）"

    def run():                      # 读回旧稿时不走这里：多年证据表只在撰写时算
        moat = _moat_table(r, as_of, out)
        return strategy.assess(client, r.ledger, r.period, as_of, sections, spot,
                               judge=client, catalog=catalog, corpus=r.corpus, moat=moat,
                               annual_tag=_annual_tag(r), concentration=getattr(r, "concentration", ""),
                               long=_long_note(r, long_view.STRATEGY, as_of))[0]
    r.sections = sections           # 先挂上：争议记录渲染章节编号要页码
    if out is None:
        view = run()
    else:
        view, st = _qual_module(
            out, prefix="strategy", label="战略分析", corpus=r.corpus,
            parse=lambda raw: strategy.parse(raw, r.corpus),
            facts=lambda v: strategy.facts(v, r.ledger, strategy.annual_text(sections),
                                           as_of, r.corpus),
            run=run, render=lambda t: _render_ids(r, t))
        if sink is not None:
            sink.append(st)
    view.unquantified = [f for f in strategy.Force
                         if f not in strategy.anchors(r.ledger, r.period, as_of, spot)]
    r.strategy_view = view          # 情景分析要用它识别出的关键不确定性
    gap = sections.gap_note() if hasattr(sections, "gap_note") else ""
    return _marked_summary(view), _marked_summary(view), sec_err or gap


def _load_value_chain(r, as_of: date, client, *, out: Path | None = None,
                      sink: list | None = None, catalog: str = "") -> tuple[str, str, str]:
    """产业链与行业真实规模。撰写者 + 审核者（子项目四）。"""
    from ir_agent import value_chain as VC

    sections = getattr(r, "sections", None)
    if r.corpus is None and sections is None:
        return "", "", "产业链分析（无任何资料）"
    body = "\n".join(s.text for s in (sections.sections.values() if sections else []))

    def run():
        return VC.analyse(client, r.corpus, r.ledger, r.period, as_of, sections,
                          judge=client, catalog=catalog,
                          annual_tag=_annual_tag(r), concentration=getattr(r, "concentration", ""),
                          long=_long_note(r, long_view.CHAIN, as_of))[0]
    if out is None:
        view = run()
    else:
        view, st = _qual_module(
            out, prefix="value_chain", label="产业链", corpus=r.corpus,
            parse=lambda raw: VC.parse(raw, r.corpus),
            facts=lambda v: VC.facts(v, r.ledger, body, as_of, r.corpus, r.period),
            run=run, render=lambda t: _render_ids(r, t))
        if sink is not None:
            sink.append(st)
    view.conflicts = VC.cross_check(view, r.ledger, r.period, as_of)
    err = ""
    if view.size:
        sid, why = _size_source(view.size, r.corpus, r.store)
        if sid is not None:
            r.ledger.put(view.size.to_fact(sid, as_of))
        else:
            err = f"产业链：外部行业规模未入账本（{why}）"
    return _marked_summary(view), _marked_summary(view), err


def _size_source(size, corpus, store) -> tuple[str | None, str]:
    """外部行业规模的出处：它自己的依据所引的那篇文档，落一份快照（正文与网址）供反查。

    此前写死 `corpus.docs[0]` —— 语料库第一篇是谁就算谁（us-ir-agent AAPL 实跑：一条 IDC
    出货数挂在了 FOMC 声明名下；A 股路径同一 bug）。依据引文在语料库里找不到出处时
    **不入账**：来源都说不清的数，宁可没有。
    """
    from datetime import datetime as _dt

    from ir_agent.basis import BasisKind

    bases = getattr(size, "bases", []) or []
    if bases and all(b.kind is BasisKind.FACT for b in bases):
        return None, ""                 # 复述账本里的行业营收合计，不是外部口径，不另记
    for b in bases:
        doc = None
        if b.kind is BasisKind.REPORT and b.quote and corpus is not None:
            doc = corpus.find(b.quote)
        elif b.kind is BasisKind.EXTERNAL and corpus is not None:
            doc = next((d for d in corpus.docs if d.url == b.ref), None)
        if doc is not None:
            sid = store.save(source="corpus_doc", payload={
                "doc_id": doc.doc_id, "title": doc.title, "publisher": doc.publisher,
                "published": doc.published.isoformat(), "text": doc.text},
                url=doc.url, fetched_at=_dt.now(), params={"cited_by": "industry.size_external"})
            return sid, ""
    return None, "依据引文在语料库里找不到出处文档"


def _load_cycle(r, as_of: date) -> tuple[str, str, str]:
    """商业周期定位。必须在宏观与利率都入账之后调用。"""
    from ir_agent import cycle

    try:
        view = cycle.assess(r.ledger, as_of)
    except Exception as e:                                  # noqa: BLE001
        return "", "", f"周期定位（{e.__class__.__name__}: {e}）"
    if not view.scores:
        return "", "", "周期定位（无可用宏观信号）"
    for f in cycle.cycle_facts(view, r.period):
        r.ledger.put(f)
    r.cycle_view = view                       # 供行业传导取用
    return view.describe(), view.for_prompt(), ""


def _load_capm(code: str, r, as_of: date) -> tuple[str, str, str]:
    """无风险利率与 β 入账本。返回 (给人看的, 给模型看的, 失败说明)。

    这两个数原本被判定为「免费源拿不到，只能人工填」。前者是没找对接口
    （中债官网 404，但东财 RPTA_WEB_TREASURYYIELD 一直都在，且逐日）；
    后者根本不该抓 —— 自己回归算，窗口、基准、频率、复权才说得清楚，
    还能过 as_of 守卫。

    有了这两条，WACC 里只剩风险溢价是判断。
    """
    from ir_agent.beta import BetaUnavailable, beta_facts, estimate
    from ir_agent.sources.rates import RatesUnavailable, fetch_yields, risk_free

    human, prompt, errs = [], [], []

    try:
        ys = fetch_yields()
        for f in ys:
            r.ledger.put(f)
        rf = risk_free(ys, as_of)
        if rf is None:
            errs.append("无风险利率（该时点无可见收益率）")
        else:
            human.append("  " + rf.describe())
            # 期限用中文数字: 提示词里出现「10」而正文又无处引用它，
            # 等于诱导模型写裸数字再驳回它。
            prompt.append(f"  无风险利率（{_CN_TENOR.get(rf.tenor, '')}年期国债）"
                          f"　{rf.ref}")
    except RatesUnavailable as e:
        errs.append(f"无风险利率（{e}）")

    try:
        b = estimate(code, as_of)
        for f in beta_facts(b):
            r.ledger.put(f)
        human.append("  " + b.describe())
        per = b.as_of.isoformat()
        # 观测期数与窗口年数同样不能以裸数字出现在提示词里
        line = (f"  β（对沪深300，周频，两年窗口，前复权）"
                f"　[[beta@{per}]]　R²　[[beta.r_squared@{per}]]")
        if b.weak_fit:
            line += "\n    ⚠ R² 偏低，β 对本标的解释力有限，CAPM 适用性存疑，"\
                    "若据此定 WACC 必须在正文中说明"
        prompt.append(line)
    except BetaUnavailable as e:
        errs.append(f"β（{e}）")

    return ("\n".join(human), "\n".join(prompt), "；".join(errs))


def _load_industry(code: str, r, as_of: date) -> tuple[str, str, str]:
    """行业聚合入账本。返回 (给人看的摘要, 给模型看的口径, 失败说明)。

    逐家取同业营收要走十几到几十次网络调用，是全流程里最慢的一段。失败不
    阻断 —— 没有行业分析的报告仍然有价值，但必须在 skipped 里说清楚缺了什么，
    因为缺了它，增速假设就退回人工填写。
    """
    from ir_agent.industry_facts import aggregate, industry_facts
    from ir_agent.market import market_of
    from ir_agent.sources.eastmoney import fetch_statements_em
    from ir_agent.sources.industry import IndustryUnavailable, peer_set

    prior = _prior_period(r.period)
    if prior is None:
        return "", "", f"行业聚合（无法推出 {r.period} 的上年同期）"

    try:
        peers = peer_set(code)
    except IndustryUnavailable as e:
        return "", "", f"行业聚合（{e}）"

    cache: dict[str, dict] = {}

    def fetch(c: str, period: str, when: date):
        if c not in cache:
            facts, _ = fetch_statements_em(c, market=market_of(c))
            cache[c] = {(f.key, f.period): f for f in facts}
        f = cache[c].get(("revenue", period))
        return None if f is None or f.as_of > when else f.value

    print(f"行业聚合：{peers.classification.used_path}"
          f"（{len(peers.members) + 1} 家）…", file=sys.stderr)
    agg = aggregate(peers, r.period, prior, as_of, fetch)
    for f in industry_facts(agg):
        r.ledger.put(f)
    # 相对估值（第二阶段）的回归样本就是这批同业 —— 交出去复用，不再重取。
    r.peer_statements = cache
    r.peer_set = peers

    # ── 行业画像 ──────────────────────────────────────────
    # 逐家同业的完整报表在上面已经取过一次，cache 里躺着全部字段而只用了
    # revenue。这里复用同一批数据算集中度、生命周期与周期敏感度，
    # **不发起任何新的网络请求**。
    prof_md = prof_pr = ""
    try:
        prof_md, prof_pr = _industry_profile(peers, agg, cache, r, as_of)
    except Exception as e:                                  # noqa: BLE001
        prof_md = f"（行业画像未生成：{e.__class__.__name__}）"

    return (f"{peers.summary()}\n{agg.summary()}\n{prof_md}",
            f"{agg.for_prompt()}\n{prof_pr}".rstrip(), "")


def _latest_key(ledger, key: str, as_of: date) -> str:
    """该 key 在时点内可见的最新期间标签。"""
    from ir_agent.ledger import LookAheadError
    from ir_agent.periods import UnknownPeriod
    from ir_agent.periods import sort_key as pk

    best, bk = "", None
    for k, per in ledger._facts:                         # noqa: SLF001
        if k != key:
            continue
        try:
            ledger.get(k, per, as_of=as_of)
            s = pk(per)
        except (KeyError, LookAheadError, UnknownPeriod):
            continue
        if bk is None or s > bk:
            best, bk = per, s
    return best


def _fact_value(ledger, key: str, period: str, as_of: date):
    from ir_agent.ledger import LookAheadError
    try:
        return ledger.get(key, period, as_of=as_of).value
    except (KeyError, LookAheadError):
        return None


def _latest_annual_period(ledger, as_of: date) -> str | None:
    """最近一个完整年度的期间——**不跟着 `r.period` 走**。

    I4（终审复核）：`r.period = f"{year}{period_suffix}"`
    （`__main__.py` 的 `--period` 允许 H1/Q1-Q3/Q1），`--period H1`
    时 `r.period` 就是「2025H1」。加法链（毛利率）的基期必须是**最近
    一个完整年度**，与 `assume.apply_to`/`to_driver_block` 走的
    `_base_margin_of`（从 calibrate 的年度历史序列取）必须是同一个
    数——直接把 `r.period` 传给 `_fact_value`，会在 `--period H1` 下
    取到中报毛利率，与 apply_to/to_driver_block 用的年度值分叉，正是
    C3 注释里「必须是同一个数，而实际不是」的原话在另一个入口复现。
    """
    from ir_agent.operators.ratios import annual_periods
    periods = annual_periods(ledger, as_of, years=1)
    return periods[-1] if periods else None



def _base_end(r, as_of: date) -> date | None:
    """基期（最近完整年度）的期末日，供联网结论标「资料早于基期」（#5）。取不到给 None（不标）。"""
    from ir_agent.periods import UnknownPeriod, period_end_date

    p = _latest_annual_period(r.ledger, as_of)
    if p is None:
        return None
    try:
        return period_end_date(p)
    except UnknownPeriod:
        return None

def _industry_profile(peers, agg, cache, r, as_of: date) -> tuple[str, str]:
    """由已缓存的同业事实组装行业画像。"""
    from ir_agent import industry_profile as ip
    from ir_agent.ledger import FactLedger
    from ir_agent.operators import ratios
    from ir_agent.sources.eastmoney import CompanyType

    # cache 是 {code: {(key, period): Fact}}，转成账本以便算比率
    ledgers: dict[str, FactLedger] = {}
    for code, facts in cache.items():
        led = FactLedger()
        for f in facts.values():
            led.put(f)
        try:
            ratios.compute(led, r.period, as_of, CompanyType.GENERAL)
        except Exception:                                   # noqa: BLE001
            pass
        ledgers[code] = led

    # 行业营收的历史序列 —— 生命周期判据。同一组公司口径，
    # 否则成分变化会被误读成行业增长。
    history: dict[str, Decimal] = {}
    consistent = sorted(set(agg.revenues) & set(agg.prior))
    for per in ratios.annual_periods(r.ledger, as_of, years=6):
        vals = [v for c in consistent
                if (fs := cache.get(c)) and (f := fs.get(("revenue", per)))
                and f.as_of <= as_of and (v := f.value) is not None]
        if len(vals) == len(consistent) and vals:
            history[per] = sum(vals, Decimal(0))

    # 行业增速与名义 GDP 增速的历史序列 —— 弹性的输入。
    # 宏观事实在 run_full 里先于行业加载，此刻已在账本中。
    ind_yoy: dict[str, Decimal] = {}
    pers = sorted(history)
    for a, b in zip(pers, pers[1:]):
        if history[a]:
            ind_yoy[b] = history[b] / history[a] - 1
    gdp_yoy: dict[str, Decimal] = {}
    for per in ind_yoy:
        v = _fact_value(r.ledger, "macro.gdp_nominal_yoy", per, as_of)
        if v is not None:
            gdp_yoy[per] = v

    # 生命周期要拿行业增速与名义 GDP 增速比 —— 「快不快」必须有参照系。
    gdp_cagr = _fact_value(r.ledger, "macro.gdp_nominal_cagr",
                           _latest_key(r.ledger, "macro.gdp_nominal_cagr",
                                       as_of), as_of)
    # 行业整体利润率的历史 —— CFA 用它区分 growth（盈利改善）与 shakeout
    margins: dict[str, Decimal] = {}
    for per in history:
        num = den = Decimal(0)
        for c in consistent:
            fs = cache.get(c) or {}
            pf, rv = fs.get(("net_profit", per)), fs.get(("revenue", per))
            if pf and rv and pf.as_of <= as_of and rv.as_of <= as_of:
                num += pf.value
                den += rv.value
        if den:
            margins[per] = num / den

    prof = ip.build(
        industry=peers.classification.used_path, period=r.period, as_of=as_of,
        revenues=agg.revenues, ledgers=ledgers,
        revenue_history=history, cr5=agg.cr5,
        industry_yoy=ind_yoy, gdp_yoy=gdp_yoy,
        gdp_cagr=gdp_cagr, margin_history=margins)
    for f in ip.profile_facts(prof):
        r.ledger.put(f)
    # 本公司的宏观暴露（经营杠杆、净负债率），宏观敏感度段引用（spec 2026-11-21-staged-collection §5.1）
    for f in ip.company_exposure_facts(r.ledger, r.period, as_of):
        r.ledger.put(f)

    # ── 传导 ──────────────────────────────────────────────
    # 课程的要求: 说清楚**行业结构将如何抑制或放大经济中的预期发展**。
    # 知道处于后周期还不够，还要知道这个行业对周期有多敏感 ——
    # 同样的宏观下行，DOL 9.5 的钢铁与 DOL 1.7 的白酒不是一回事。
    trans = ""
    view = getattr(r, "cycle_view", None)
    if view is not None:
        from ir_agent import cycle as cy

        sen = prof.sensitivity
        trans = cy.transmission(
            view, sen.total_leverage if sen else None,
            peers.classification.used_path,
            elasticity=sen.gdp_elasticity if sen else None)
    human = prof.summary() + (f"\n  传导　{trans}" if trans else "")
    model = prof.for_prompt() + (f"\n  宏观传导　{trans}" if trans else "")
    return human, model


def _match_peers(code: str, r, build):
    """可比公司的业务归类（`peer_match`）。只有第一步挂了 `r.ask_peers` 时才调模型，其余各步读回存下的；
    没归过类（旧存档）返回 None，照旧按市值选。结果挂 `r.peer_match`，相对估值用同一份。"""
    from ir_agent import peer_match

    r.peer_match = None
    if getattr(r, "store", None) is None:
        return None
    r.peer_match = peer_match.for_report(
        build, getattr(r, "ask_peers", None), Path(r.store.root) / "_cache" / f"peer_match_{code}.json", getattr(r, "peer_file", None),
        report=str(getattr(r, "annual_url", "") or r.period))
    return r.peer_match


def _cn_candidates(peers, r, sized: list) -> tuple:
    """A 股送去归类的公司：东财主营构成里的产品与收入占比。"""
    from ir_agent.comparables import Sized
    from ir_agent.peer_match import Candidate, shortlist
    from ir_agent.sources import em_mainop

    biz = em_mainop.products([peers.target, *(s.code for s in sized if s.code != peers.target)], int(str(r.period)[:4]))
    me = next((s for s in sized if s.code == peers.target), Sized(peers.target, peers.target_name, Decimal(0)))
    target = Candidate(me, biz.get(peers.target, ""))
    return target, shortlist(target, [Candidate(s, biz.get(s.code, "")) for s in sized if s.code != peers.target])


def _load_comps(code: str, r, as_of: date, snapshot_dir) -> tuple[str, str, str]:
    """可比公司分析入账本。返回 (给人看的摘要, 给模型看的口径, 失败说明)。

    这是全流程最贵的一段: 每家可比公司都要跑一遍完整取数（财报 + 行情 +
    交叉验证）。因此先按市值就近挑出六家再取数 —— 对 18 家同业逐一跑完，
    多花的时间买不到任何结论，规模差两个数量级的 PE/PB 本来就不可比。
    """
    from ir_agent.comparables import NoComparables, select
    from ir_agent.comps import (
        InsufficientPeers,
        build_comps,
        comps_facts,
        fetch_row,
        peer_metrics_from_ledger,
    )
    from ir_agent.pipeline import run as run_pipeline
    from ir_agent.sources.industry import IndustryUnavailable, peer_set

    try:
        peers = peer_set(code)
        sel = select(peers, match=lambda sized: _match_peers(code, r, lambda: _cn_candidates(peers, r, sized)))
    except (IndustryUnavailable, NoComparables) as e:
        return "", "", f"可比分析（{e}）"
    # 相对估值的可比法沿用这份名单（用户决定 2）。
    r.comps_codes = [p.code for p in sel.chosen]
    r.comps_pick = sel.rows() if sel.how else []

    from ir_agent.sources.eastmoney import detect_company_type
    from ir_agent.sources.fetch_status import SourceError

    def fetch(c: str, period: str, when: date):
        pr = run_pipeline(c, year=int(period[:4]), as_of=when,
                          snapshot_dir=snapshot_dir,
                          period_suffix=period[4:] or "FY",
                          adjudicate_on_conflict=False)
        spot = next((f.period for f in (pr.quotes.facts if pr.quotes else [])
                     if f.key == "market_cap"), None)
        ct = detect_company_type(c, market_of(c))
        return {"name": c, "company_type": ct,
                "metrics": peer_metrics_from_ledger(
                    pr.ledger, period, when, spot, company_type=ct)}

    print(f"可比分析：{len(sel.chosen)} 家…", file=sys.stderr)
    rows, excluded = [], []
    spot = next((f.period for f in (r.quotes.facts if r.quotes else [])
                 if f.key == "market_cap"), None)
    # 标的自身直接用主流程已有的账本，不重复取数
    from ir_agent.comps import CompsRow
    try:
        target_ct = detect_company_type(code, market_of(code))
    except SourceError as e:
        return "", "", f"可比分析（{e}）"
    rows.append(CompsRow(code=code, name=code, period=r.period,
                         company_type=target_ct,
                         metrics=peer_metrics_from_ledger(
                             r.ledger, r.period, as_of, spot,
                             company_type=target_ct)))
    for peer in sel.chosen:
        row, exc = fetch_row(peer.code, r.period, as_of, fetch)
        (rows.append(row) if row else excluded.append(exc))

    try:
        table = build_comps(code, rows, r.period, as_of, excluded)
    except (InsufficientPeers, ValueError) as e:
        return "", "", f"可比分析（{e}）"
    comps_facts(table, r.ledger)
    return (f"{sel.summary()}\n{table.summary()}",
            f"{sel.for_prompt()}\n"
            + table.for_prompt(ledger=r.ledger, as_of=as_of, spot=spot), "")



# 挂在自己期间上（而非公司报告期）的事实前缀
_CONTEXT_PREFIXES = ("macro.", "rate.", "beta")

_CN_TENOR = {2: "两", 5: "五", 10: "十", 30: "三十"}


def _macro_periods(r) -> tuple[str, ...]:
    """宏观/利率/β 挂在自己的期间上（2026H1、2026-07、2026-09-04），
    不是公司报告期。

    不把这些期间放进目录，正文就引用不到它们 —— 而提示词里又要求写宏观
    一节、要求用 β 论证 WACC，模型只能写裸数字，然后被审计驳回。两边必须对齐。
    """
    from ir_agent.periods import UnknownPeriod
    from ir_agent.periods import sort_key as pk

    # **按 key 取各自最新一期，不是按期间取最新的几个。** 两者在有逐日
    # 序列时天差地别：`rates.fetch_yields()` 是逐日的，原来「最新 6 个
    # 期间」的写法会被最近六个交易日占满，月度的 2026-07（PMI/CPI/PPI/
    # M1/M2）与半年度的 2026H1（GDP）一个都进不去。
    #
    # 实测（生益科技 600183）：多空辩论一口气判了 4 项「无据断言」，
    # 理由是「清单中通篇检索，制造业 PMI…七个字段均不存在」——而这些
    # 事实就在账本里，摘要里也印着并进了提示词。摘要给模型看了数、
    # 清单里却引不到，模型只能照着摘要写占位符，然后被判无据。仓库自己
    # 的话：**「我往提示词里放了模型用不了的东西」**。
    #
    # 这个函数原本的文档写的就是「每个 key 只需最新一期」——意图一直是
    # 对的，是实现按期间去重把意图丢了。改回按 key 去重之后期间数天然
    # 很少（逐日利率全部收敛到同一个最新交易日），不需要再截断；留一个
    # 宽松上限只是防病理情况。
    newest: dict[str, tuple[str, tuple]] = {}
    for key, per in r.ledger._facts:                     # noqa: SLF001
        if not key.startswith(_CONTEXT_PREFIXES):
            continue
        try:
            k = pk(per)
        except UnknownPeriod:
            continue
        cur = newest.get(key)
        if cur is None or k > cur[1]:
            newest[key] = (per, k)
    out: dict[str, tuple] = {per: k for per, k in newest.values()}
    return tuple(sorted(out, key=lambda p: out[p], reverse=True)[:12])


def _industry_path(code: str) -> str:
    """申万行业分类路径。**确定性查表，与预研无关。**

    此前这个值从 `meth.industry` 取，于是「开放网络检索」隐式依赖了方法论
    预研先跑完。预研挪到辩论① 之后以后，那条依赖会让 `industry=` 恒为
    空串。它本来就不该经过模型 —— `_research_methodology` 自己也是这么
    拿的（`Taxonomy.load()` 的 `me.path`）。
    """
    try:
        from ir_agent.sources.taxonomy import Taxonomy
        rows = Taxonomy.load().entries
    except Exception:                                       # noqa: BLE001
        return ""
    me = next((e for e in rows if e.code == code), None)
    return me.path if me is not None else ""


def _peer_names(code: str) -> tuple[str, ...]:
    """本标的与同业的公司名，用于豁免出处核验里的机构名误伤。

    分析中信证券这类券商时，正文本来就会反复出现「中信证券」——
    若因为语料库里没有中信证券的研报就判它捏造出处，那是把正当用法误伤。
    """
    try:
        from ir_agent.sources.taxonomy import Taxonomy
        rows = Taxonomy.load().entries
    except Exception:                                       # noqa: BLE001
        return ()
    me = next((e for e in rows if e.code == code), None)
    if me is None:
        return ()
    return tuple(e.name for e in rows if e.path == me.path)


def _build_evidence(r, code: str):
    """正文可引述的资料面 —— 年报原文 + 外部语料库。"""
    from ir_agent.attribution import Evidence
    from ir_agent.strategy import annual_text

    if (frozen := getattr(r, "frozen_evidence", None)) is not None:      # 只重写研报：用存下来的那一份
        return frozen
    secs = getattr(r, "sections", None)
    # 写研报时不重读年报：读过全文的，用存下的原句认引文
    annual = annual_text(secs) or "\n".join(q for _, _, qs in reading.annual(getattr(r, "reading_dir", None)) for q in qs)
    return Evidence(annual=annual, corpus=r.corpus, peers=_peer_names(code),
                    annual_full="\n".join(x for _, x in secs.full_texts()) if hasattr(secs, "full_texts") else "")


def _debate_banner(debate_md: str, dnote: str) -> str:
    """成稿辩论没产出记录（`_debate_and_revise` 的失败分支）时，研报开头的警示段；跑完了给空串。

    说明原先只进终端清单（skipped），report.md、阅读版、看板都看不到 —— 拿到研报的人会以为它照常
    过了证伪环节（2026-12-09 格力阶段四：额度用完，辩论没跑）。写在 audit 之后拼上，代码写的，
    不进裸数字审计；阅读版与看板都由 report.md 生成，随之带上。"""
    if debate_md:
        return ""
    why = (dnote or "").splitlines()[0] if dnote else "多空辩论没有完成，正文的判断没有经过质疑"
    return f"> ⚠ **本研报未经成稿多空辩论。** {why}\n\n"


def _debate_and_revise(cat, body: str, client, period: str, materials: str = "",
                       material_notes: list[str] | None = None, out=None,
                       resume: dict | None = None, save_step=None, patch=None, sources: str = ""):
    """辩论 → 回写。返回 (正文, 成立挑战数, 辩论记录, 说明)。

    回写走统一审核循环（`revision.revise_in_loop`，spec 5.6a）：成立的挑战按句补丁、裁决者兼审核者。
    三轮仍有争议的句子在正文里带标记继续；给了 `out` 时写 `争议记录_研报正文.md` 与
    `report_loop.json`（调用方据文件在不在列入产物清单）。说明是一条（可多行）清单条目，
    失败说明与升级披露、争议提示、「无法定位未回写」都走它。

    **两个阶段共用这一份。** 第一阶段辩论简报、第二阶段辩论完整研报，而
    「这一步失败不该毙掉已经写好的正文」这条保证两处都要有 —— 同一条道理
    写两遍，迟早只有一处被修。本会话已经三次撞上这种缝（规范化的三份副本、
    两处 except 的元组、辩论三方的指令），不再添第四处。

    `sources`：写作时用过的全部材料（分章写作才给），代码据它替「无据断言」找依据（`debate.run_debate`）。
    `patch`：只负责出改稿补丁的客户端（角色 `patch`，2026-12-22）；不给时用 `client`。审核始终是 `client`。
    """
    # 阶段④ 检查点（2026-12-18）：`resume` 里有辩论结果就直接用；只存**真正成功**的步骤 ——
    # 辩论 / 回写失败走下面的降级返回时不存，续跑仍会重做（NVDA-1216 撞额度正是降级路径）。
    if resume and "debate" in resume:
        dj = resume["debate"]
        d = SimpleNamespace(challenges=[Challenge.from_json(x) for x in dj["challenges"]],
                            upheld_count=dj["upheld"], summary=lambda s=dj["summary"]: s)
        return _revise_step(cat, body, client, d, materials, out, resume, save_step, patch)
    print("多空辩论…", file=sys.stderr)
    try:
        d = run_debate(cat, draft=body, client=client, period=period, materials=materials,
                       **({"sources": sources} if sources else {}))
    except (DebateRefused, ClaudeCliError) as e:
        # **辩论失败不该毙掉整篇报告。** 挑战者要算账才能质疑（投资现金流
        # 与资本开支的差额、占比），而账本里没有「差额」这条事实 —— 禁止
        # 派生算术等于禁止它提出有力的质疑。
        #
        # 而且正文有独立的验收审计，辩论里的裸数字进不了正文: 修订稿仍要过
        # _violations。因此这一步失败时保留正文并说明辩论未完成，比连正文
        # 一起丢掉诚实得多。
        #
        # **ClaudeCliError 也接在这里**（生益科技第五轮踩到）: 辩论调用断流
        # （`Response stalled mid-stream`）时，这条异常原先从这个 except 旁边
        # 绕过去，落到调用方最外层那个 `except (AnalystRefused,
        # ClaudeCliError)` 上，把已经写好、已经付过钱、已经过完审计的正文
        # 一起丢掉。上面那条道理对传输故障**更**成立: DebateRefused 至少说明
        # 挑战者确实写了东西而它不合规，断流什么都没说明。调用方最外层那个
        # except 要留着 —— 撰写本身断流时手里根本没有正文可保。
        print(f"辩论未完成，保留正文：{str(e)[:80]}", file=sys.stderr)
        # 材料包未生成 / 降级的说明不能跟着丢：辩论没跑成时它们没有辩论记录可进，就进这条说明
        return body, 0, "", "\n".join([
            f"多空辩论未完成（{str(e)[:160]}）—— "
            "正文的结论**没有经过质疑**，阅读时请留意",
            *(material_notes or [])])

    # 材料包降级 / 未生成的说明与放宽审计同一通道，进辩论记录（spec 2026-12-03 a-4）
    if material_notes:
        d.notes.extend(material_notes)
    if save_step is not None:                 # 存追加了材料说明之后的记录；续跑不再追加
        save_step("debate", {"challenges": [c.to_json() for c in d.challenges],
                             "upheld": d.upheld_count, "summary": d.summary()})
    return _revise_step(cat, body, client, d, materials, out, resume, save_step, patch)


def _revise_step(cat, body, client, d, materials, out, resume, save_step, patch=None):
    """回写成立的挑战（`_debate_and_revise` 的后半段）；命中检查点的 revised 时直接用存档。"""
    if resume and "revised" in resume:
        rv = resume["revised"]
        for name, text in (rv.get("files") or {}).items():   # 回写的附带文件原样写回（争议记录、loop json）
            if out is not None:
                (Path(out) / name).write_text(text, encoding="utf-8")
        return rv["body"], d.upheld_count, d.summary(), rv.get("note", "")
    note = ""
    if d.upheld_count:
        print(f"回写 {d.upheld_count} 项成立的挑战…", file=sys.stderr)
        try:
            body, _disputes, _rounds, rnotes = revise_in_loop(
                cat, body, d.challenges, patch if patch is not None else client, materials=materials, out=out,
                **({"judge": client} if patch is not None else {}))
            if rnotes:
                note = "\n".join(rnotes)
                if not note.startswith("辩论回写："):
                    note = "辩论回写：" + note
        except (RevisionFailed, ClaudeCliError) as e:
            # **回写失败不该毙掉整篇报告。** 正文已通过全部闸门、辩论也已
            # 留痕，只是某条挑战没能落实到文字上。丢掉全部产出，读者既拿
            # 不到分析、也看不到那条挑战 —— 反而更不透明。
            #
            # 保留未修订稿并**如实标注哪条没落实**: 辩论记录里有完整的质疑
            # 与裁决，读者可以自己判断。这与「缺什么必须显式说出来」是同一
            # 条原则。
            #
            # ClaudeCliError 同样接在这里，理由与上面辩论那处一样 —— 回写
            # 调用断流不该让前两步的产出一起归零。
            note = (f"辩论回写未完成（{e}）—— "
                    "正文为**未修订稿**，上述挑战未落实到文字，"
                    "阅读时请对照辩论记录自行判断")
            print(f"回写失败，保留未修订稿：{str(e)[:80]}", file=sys.stderr)
            return body, d.upheld_count, d.summary(), note      # 降级：不存检查点，续跑重做回写
    if save_step is not None:
        files = {}
        if out is not None:
            from ir_agent import revision
            for name in (f"争议记录_{revision.MODULE}.md", revision.LOOP_JSON):
                if (Path(out) / name).exists():
                    files[name] = (Path(out) / name).read_text(encoding="utf-8")
        save_step("revised", {"body": body, "note": note, "files": files})
    return body, d.upheld_count, d.summary(), note


# 两阶段的产物名。**简报与完整研报是两个文件，不是同一个文件的两稿** ——
# 建模之前不该存在一份读起来像结论的完整研报。
BRIEF = "brief.md"
REPORT = "report.md"
# 第二阶段完整研报的辩论记录。第一阶段的成稿辩论已删除（spec「要改的
# 既有不变量」第 2 条：简报改由门② 人工审阅），它原先的 `debate.md`
# 随之不再产出 —— 但旧目录里可能还留着，所以这里仍不用那个名字。
DEBATE_REPORT = "debate_report.md"
# ASSUMPTIONS_MD 定义在 research.py 并从那里导入——`next_actions` 要按
# 「判断项文件在不在」决定教人重跑哪一阶段，两处各写一遍同一个文件名
# 早晚分叉（本仓库已经在占位符期间上踩过这种分叉）。research 不能反向
# 导入 full（full 依赖 research），所以单一定义放在被依赖的那一侧。
ASSUMPTIONS_JSON = "assumptions.json"
# 判断项审核（子项目三）：最后一轮逐条结论、是否通过与取值指纹。
ASSUMPTIONS_REVIEW_JSON = "assumptions_review.json"
ASSUMPTIONS_LOOP_JSON = "assumptions_loop.json"     # 统一审核循环的逐轮记录（review_loop.dump）
# 判断项那一步的超时。比默认的 900s 更长 —— 它是全链路输出最长的调用，
# 而输出长度不受提示词控制。配合 `retry_timeout=True`（见下方调用处）。
ASSUME_TIMEOUT = 1500

FAILED_RAW = "assumptions_failed_raw.txt"
# 撰写被驳回时最后一稿的落盘名。两个阶段各一个 —— 同一个目录，同名就会
# 把另一阶段的证据冲掉（与 debate.md / debate_report.md 同一处理）。
DRIVERS_FAILED_RAW = "drivers_failed_raw.md"
DRIVERS_DISPUTED_MD = "drivers_disputed.md"   # 有争议时的可读稿（to_markdown 格式，改后存为 drivers.md）
# 方法论审核（子项目二）：最后一轮逐项结论与指纹；每一轮的完整记录。
DRIVERS_REVIEW_JSON = "drivers_review.json"
BACKTEST_JSON = "drivers_backtest.json"       # 历史回算与各因子已检验年数（网站因子页读）
DRIVERS_ROUNDS_MD = "drivers_rounds.md"
# 旧版写进 drivers.md 顶部的横幅。人工修改并在闸门签名即为确认（用户 2026-10-19 / 2026-11-20），
# 不再标「未经审核」；读回旧文件时把它去掉。
UNREVIEWED_BANNER = "> ⚠ 本分解式人工修改后未经审核（与审核时的分解式不一致，或没有审核记录）。"
# 人改过、由签名人确认的模块状态（取代「人工修改后未经审核」）。
HUMAN_SIGNED = "人工修改（签名确认）"
DISPUTED = "待人工裁决"
# 门① 要人看过、改完才能签名的定性稿；里面还有 `【待人工裁决：…】` 标记就拒绝签名（spec 5.5）
from ir_agent.peer_match import FILE as PEER_FILE              # noqa: E402 —— 这份研报自己的可比归类
MOAT_JSON = "护城河证据.json"            # 写战略稿时看的多年证据表（网站的表格用）
GATE1_FILES = ("macro_view.md", "strategy.md", "value_chain.md")
# 门① 定性三段在 state.json（md / pr）里的键
GATE1_KEYS = ("宏观定性", "战略", "产业链")
GATE1_LABELS = {"macro_view.md": "宏观定性", "strategy.md": "战略分析", "value_chain.md": "产业链"}


class MethodologyStop(Exception):
    """方法论预研停下交人工（子项目二决定 2）：审核 3 轮未通过、审核者答不完整、
    模型接口失败。**不再退回两标量模式** —— 那条路让因子采集、辩论② 的逐因子
    取值整套悄悄消失。

    `disputed=True`：三轮审核与升级后仍有争议（`争议记录_驱动因子分解.md` + `drivers_disputed.md`
    已落盘）；停下提示据此指向争议稿，而不是看磁盘上有没有旧文件。"""

    def __init__(self, msg: str = "", *, disputed: bool = False) -> None:
        super().__init__(msg)
        self.disputed = disputed


WRITE_FAILED_BRIEF = "brief_failed_raw.md"
WRITE_FAILED_REPORT = "report_failed_raw.md"


def _dump_refused(out, raw: str, name: str) -> str:
    """把被驳回的最后一稿落盘，返回路径（没稿子就返回空串）。

    **不落盘的诊断信息等于没诊断。** 撰写是整条链上最贵的一次调用，而
    `AnalystRefused` 原先只带一句问题清单: 贵州茅台第一阶段重跑连续三次被判
    「正文没有引用任何事实占位符」，烧掉三次调用之后无从判断模型写了什么。
    assume 环节早就这么做了（assumptions_failed_raw.txt），这里是把同一条
    教训推广过来。
    """
    if not raw or not raw.strip():
        return ""
    path = Path(out) / name
    path.write_text(raw, encoding="utf-8")
    return str(path)
STATE = "state.json"
# 方法论预研（Task 4）的产出 —— 分解式落盘为独立文件，而不是塞进
# brief.md 的某一段：它要在数据采集之前就能被人看到、改坏了可以直接
# 改这个文件覆盖重跑，不必等简报写完。
DRIVERS_MD = "drivers.md"
# 第一阶段拆成三次调用之后新增的产物（Task 10）。门① 的来源清单、两轮
# 多空辩论、门② 的待核清单。
SOURCES_MD = "sources.md"
SOURCES_JSON = "sources.json"
STANCE_A = "stance_a.json"
STANCE_B = "stance_b.json"
REVIEW_MD = "review.md"
FACTORS_JSON = "factors.json"
# 争议的处理办法：停下 / 拒签消息与 `争议记录_*.md` 页脚共用同一句，免得两处说法不一（终审 I5）
_DRIVERS_HOWTO = "改 {disputed}（撰写者第 3 轮稿），存为 {drivers} 后重跑 --brief（签名即为确认）"
_FACTOR_HOWTO = "改掉 factors.json 里的那条结论，或在 审核裁决.json 里写明理由，即视为已裁决，标记由代码删"
_ASSUME_HOWTO = ("以 {failed}（{kind}）为底稿改好，存为 {final} 后跑 --value "
                 "--approved-by（签名即为确认，不再送审）")
# 多空辩论① 的五个驱动主题。预研的覆盖标注逐个核对它们 —— 同一份清单
# 两处用（辩论① 的 subjects、覆盖标注的 themes），不各写一遍。
STANCE_THEMES = ("需求", "价格", "成本", "份额", "政策")


def _analyse_facts(code: str, r, as_of: date, snapshot_dir):
    """确定性分析层：宏观 / 折现率 / 周期 / 行业 / 可比 / 外部资料。

    **不调模型，因此两个阶段都要跑。** 第二阶段跑它不是为了摘要（摘要从
    state.json 读回），是为了**把派生事实重新放回账本** —— industry.*、
    macro.*、comps.* 这些 key 只存在于内存账本里，不重建的话，喂给撰写的
    摘要里那些 [[industry.xxx]] 占位符一个都解析不了，模型照抄就被判伪造。

    实测踩到: 第二阶段写完整研报时连挂三次，
    「账本中没有 industry.revenue_yoy@2025FY，但正文引用了它」。
    这是「我往提示词里放了模型用不了的东西」的又一次。
    """
    skipped: list[str] = []
    md: dict[str, str] = {}
    pr: dict[str, str] = {}

    def take(name, fn):
        try:
            a, b, err = fn()
        except Exception as e:                              # noqa: BLE001
            md[name] = pr[name] = ""
            skipped.append(f"{name}（{e.__class__.__name__}: {str(e)[:120]}）")
            return
        md[name], pr[name] = a, b
        if err:
            skipped.append(err)

    # 顺序有讲究: 宏观 → 利率 → 周期（政策维度用期限利差）→ 行业 → 可比；
    # 外部资料必须在战略与产业链之前，它们的定性判断要引用其中的原文。
    take("宏观", lambda: _load_macro(r, as_of))
    take("折现率输入", lambda: _load_capm(code, r, as_of))
    take("商业周期", lambda: _load_cycle(r, as_of))
    take("行业", lambda: _load_industry(code, r, as_of))
    take("分部", lambda: _load_segments(code, r, as_of))       # 分部收入与产销量（spec 2026-12-05 6.1）
    take("集中度", lambda: _load_concentration(code, r, as_of))
    take("可比", lambda: _load_comps(code, r, as_of, snapshot_dir))
    take("外部资料", lambda: _load_external(code, r, as_of))
    return md, pr, skipped



def _final_client(out, stage: str, role: str, model, **kw) -> tuple:
    """一道终审的（客户端，模型名）；关闭时（None，"none"）。"""
    name = models.resolve(model, role)
    return (_client_for(out, stage, role=role, model=model, **kw) if name != models.OFF else None), name


def _refill_client(out, stage: str, model):
    """采集用便宜模型（haiku）时的补采客户端：代码发现没采到的部分由 sonnet 再采一次；否则 None。
    固定 sonnet，不随 `--model` —— `--model haiku` 时补采也得是强模型。"""
    if not models.weak(model, "collect"):
        return None
    return _client_for(out, stage + "-refill", model="sonnet", tools=["WebSearch", "WebFetch"])


def _client_for(out, stage: str, *, role: str = "default", model=None, **kw):
    """本流水线建模型客户端的唯一入口：带上用量日志（`out/cost_log.jsonl`）与阶段名（2026-12-20），
    并按角色定模型（`models.resolve`，2026-12-21）。`out` 为 None（测试、无产物目录）时不记。"""
    log = Path(out) / cost_log.FILE if out is not None else None
    if models.shares(model):
        kw["share"] = True
    return make_client(log=log, stage=stage, model=models.resolve(model, role), **kw)


def _analyse_qualitative(code: str, r, as_of: date, model,
                         md: dict, pr: dict, skipped: list[str], *,
                         out: Path | None = None, stops: list | None = None,
                         statuses: list | None = None, research_client=None, refill_client=None):
    """需要模型的定性层（宏观定性 / 战略 / 产业链）。**就地**写入调用方的
    md/pr/skipped，只返回本层用的 client —— 开销要累计到总开销里。

    独立于 `_analyse_facts` 拆开（此前两者合在一个 `_analyse` 里）：确定性层
    两阶段都要重跑，定性层要调模型、只在第一阶段之一（`run_analyse`）跑一次，
    结果落进 state.json 供后两次调用读回。

    **子项目四（spec 2026-10-17）**：三个模块各自「撰写者 + 审核者」。审核没通过或
    模型接口失败 → `QualStop`，记进 `stops`（调用方据此停下第一次调用），其余模块
    照常跑完（用户决定 9）。`statuses` 收集各模块的审核状态，供门① 清单。
    """
    stops = stops if stops is not None else []
    statuses = statuses if statuses is not None else []

    def take(name, fn):
        try:
            a, b, err = fn()
        except QualStop as e:
            md[name] = pr[name] = ""
            stops.append(str(e))
            return
        except Exception as e:                              # noqa: BLE001
            md[name] = pr[name] = ""
            skipped.append(f"{name}（{e.__class__.__name__}: {str(e)[:120]}）")
            return
        md[name], pr[name] = a, b
        if err:
            skipped.append(err)

    qual_client = _client_for(out, "analyse", model=model)
    spot = next((f.period for f in (r.quotes.facts if r.quotes else [])
                 if f.key == "market_cap"), None)
    catalog = _qual_catalog(r, as_of)
    kw = dict(out=out, sink=statuses, catalog=catalog)
    # 各模块开工前按自己的框架采集（spec 2026-11-21-staged-collection §2）；采集失败只记清单
    online = research_client is not None
    brief = _business_brief(code, r) if online else ""
    us_ctx: dict = {}                # 本仓只做 A 股（us-ir-agent 在这里取美股监管机构）

    def collect(module: str, ctx: dict) -> None:
        skipped.extend(_collect_module(module, code, r, as_of, out, research_client,
                                       {"公司业务": brief, **ctx}, fallback=refill_client))
        _refresh_external_md(r, md)

    if online and out is not None and topics.flow() == topics.TOPICS:
        # 先把全部主题收齐、长资料读完，再写三个模块；下面的 collect 只是把落盘的读回来
        halted = _collect_and_read(code, r, as_of, out, model, skipped, client=research_client, fallback=refill_client,
                                   context={"公司业务": brief, "主要对手": _rivals(r), "关注的传导渠道": _CHANNELS_HINT})
        _refresh_external_md(r, md)
        if halted:
            stops.append(halted)
            return qual_client
    collect("macro", {"关注的传导渠道": _CHANNELS_HINT, "本行业监管机构": us_ctx.get("regulators", "")})
    take("宏观定性", lambda: _load_macro_view(r, as_of, qual_client, pr["宏观"],
                                              industry=pr.get("行业", ""), **kw))
    if online and out is not None and md.get("宏观定性"):     # 审核没通过（QualStop）时为空 —— 不检索
        skipped.extend(_track_macro(code, r, as_of, out, research_client, md, pr, fallback=refill_client))
    collect("strategy", {"主要对手": _rivals(r)})
    if long_view.on():                                          # 战略、产业链看得到十年年份表；宏观照旧
        kw["catalog"] = _qual_catalog(r, as_of, history=True)
    take("战略", lambda: _load_strategy(r, as_of, qual_client, spot, **kw))
    collect("value_chain", {"战略结论（供应商与买方议价）": _chain_context(md.get("战略", ""))})
    take("产业链", lambda: _load_value_chain(r, as_of, qual_client, **kw))
    return qual_client


def _collect_and_read(code: str, r, as_of: date, out: Path, model, skipped: list[str], *, client, fallback,
                      context: dict[str, str]) -> str:
    """分主题收集，再逐份阅读（2026-12-28）。返回空串；额度用完、登录过期时返回给人看的停下原因，做完的都已存下。"""
    from ir_agent.sources import openweb
    from ir_agent.sources.external import Corpus

    if getattr(r, "corpus", None) is None:
        r.corpus = Corpus(as_of=as_of)
    files = {m: out / f"openweb_{m}.json" for m in openweb.MODULES}
    if not all(f.exists() for f in files.values()):             # 三份齐了就是以前收完的，与原来一样不重收
        got = topics.run(client, code=code, company=_company_name(code), industry=_industry_path(code), as_of=as_of, out=out,
                         context=context, fallback=fallback, model=models.resolve(model, "collect"))
        skipped.extend(got.notes)
        if got.halted is not None:
            return f"资料收集停下（{got.halted.__class__.__name__}: {str(got.halted)[:120]}）。{got.notes[0]}"
    for f in files.values():
        openweb.load(f, r.corpus)
    r.reading_dir = None                                        # 要读的是原文，不是上次挑出的原句
    secs, _ = _load_sections(r)
    reader = _client_for(out, "analyse-read", role="read", model=model)
    got = reading.run(reader, corpus=r.corpus, sections=secs, out=out, model=models.resolve(model, "read"),
                      subject=f"{_company_name(code)}（{code}），{_industry_path(code) or '行业未知'}")
    r.reading_cost = getattr(reader, "total_cost_usd", 0)
    skipped.extend(got.notes)
    if got.halted is not None:
        return f"逐份阅读停下（{got.halted.__class__.__name__}: {str(got.halted)[:120]}）。{got.notes[0]}"
    _use_reading(r, out)
    return ""


class QualStop(Exception):
    """定性模块审核没通过（或模型接口失败）—— 第一次调用停下交人工（子项目四决定 9）。
    消息里带各轮记录与最后一稿的路径。"""


def _long_note(r, step: str, as_of: date | None = None) -> str:
    """战略、产业链、因子分析里「长期数据怎么用」的那一段；开关关着时为空。"""
    if not long_view.on():
        return ""
    return long_view.note(step, ledger=r.ledger, period=r.period, as_of=as_of or r.as_of, corpus=getattr(r, "corpus", None))


def _qual_catalog(r, as_of: date, history: bool = False) -> str:
    """审核者的账本事实目录（用户决定 6）。取不到时给空串，不拦审核。`history`：末尾加十年年份表；排不出表时退回不带表的。"""
    try:
        return FactCatalog.from_ledger(r.ledger, period=r.period, as_of=as_of,
                                       extra_periods=_catalog_periods(r), history=history
                                       ).render_for_prompt().replace(*long_view.JUDGE)
    except Exception:                                       # noqa: BLE001
        if history:
            return _qual_catalog(r, as_of)
        return ""


# 定性模块落盘前缀 → 采集模块键（指纹只对该模块看得见的文档取，spec 2026-11-21-staged-collection §6）
_MODULE_OF = {"macro_view": "macro", "strategy": "strategy", "value_chain": "value_chain"}


def _with_dispute_note(text: str) -> str:
    """下游提示词里的定性材料可能带 `【待人工裁决：…】` 标记：交代清楚那些句子不得作依据。"""
    from ir_agent import review_prompts
    return f"{text}\n\n{review_prompts.DISPUTE_NOTE}" if text else review_prompts.DISPUTE_NOTE


def _marked_summary(view) -> str:
    """定性模块的摘要（进 `state.json` 的 `md`、下游提示词）。结构化读数不带句子里的标记，
    所以把没定论的条目连标记一并列在摘要后面，下游撰写者与审核者才看得到（spec 5.5）。"""
    text = view.summary()
    marks = getattr(view, "dispute_marks", None) or []
    if not marks:
        return text
    return (text + "\n\n以下条目尚未定论（交人工裁决，不得作为依据）：\n"
            + "\n".join(f"- {m}" for m in marks))


def _marker_anchor(marker: str) -> str:
    """`【待人工裁决：争议记录_战略分析.md#条目】` → `条目`。"""
    return marker.rstrip("】").rpartition("#")[2]


def _qual_module(out: Path, *, prefix: str, label: str, corpus, parse, facts, run, render=None):
    """一个定性模块的落盘、沿用与停下（spec 五）。返回 (结论, 审核状态)。

    `render`：写人读的 `争议记录_<模块>.md` 前的渲染（资料编号换回标题）；稿子与 `*_loop.json` 保留原文。

    - `<prefix>.md` 已在 → 读回、**不调模型**：指纹与审核记录一致则沿用审核结论（语料库
      若已变，重核依据并标出核对不过的处数）；不一致或没有审核记录 → 「人工修改后未经
      审核」（用户决定 11、12）。
    - 否则调 `run()`（撰写 + 审核）：通过 → 写结果、审核结论、各轮记录；审核没通过 →
      写各轮记录与最后一稿，抛 `QualStop`；模型接口失败 → 抛 `QualStop`，写明重跑即可。
    """
    from ir_agent import review_loop
    from ir_agent import qual_review as Q
    from ir_agent.methodology_review import ReviewResult

    res_f, rounds_f = out / f"{prefix}.md", out / f"{prefix}_rounds.md"
    review_f, failed_f = out / f"{prefix}_review.json", out / f"{prefix}_failed_raw.md"
    status = {"label": label, "state": "", "rounds": 0, "flagged": [], "note": "",
              "disputes": [], "dispute_lines": [], "escalation": {}}
    from ir_agent import rulings
    if res_f.exists():
        raw = _settled(out, label, res_f, save=True)        # 改掉的、写明理由的：标记由代码删
        view = parse(escalation.MARKER_RE.sub("", raw))     # 标记只留在文件里，不进解析
        left = escalation.MARKER_RE.findall(raw)
        todo = ([] if left else
                [f"{x['item']}：{x['why_open']}" for x in
                 rulings.open_items(out, label, lambda x: rulings.text_changed(x, raw))]
                + _unread_lines(out, prefix, raw, lambda line: getattr(parse(line), "read_notes", None) or []))
        if todo:                      # 标记删了，但没改也没写理由；或改完仍读不进去
            status.update(state=DISPUTED, disputes=todo, dispute_lines=todo)
            return view, status
        if left:                      # 稿子里还有标记：人还没裁决完，不能读作「审核通过」
            status.update(state=DISPUTED, disputes=[_marker_anchor(m) for m in left],
                          dispute_lines=[m for m in left])
            view.dispute_marks = list(left)
            if review_f.exists():           # 稿子上有标记的重跑：升级披露仍要给签字人看
                try:
                    status["escalation"] = dict(json.loads(review_f.read_text(encoding="utf-8"))
                                                .get("escalation") or {})
                except (OSError, ValueError, AttributeError):
                    pass
            return view, status
        rec = json.loads(review_f.read_text(encoding="utf-8")) if review_f.exists() else {}
        if rec.get("passed") and rec.get("fingerprint") == Q.fingerprint(raw):
            view.review = ReviewResult.from_json(rec)
            status.update(state="沿用审核结论", rounds=view.review.rounds,
                          flagged=[v.line() for v in view.review.flagged()],
                          escalation=dict(view.review.escalation))
            if rec.get("corpus", "") != Q.corpus_fingerprint(corpus, _MODULE_OF.get(prefix)):
                # 转述文章不在语料库由读数记在 read_notes（parse 已按本轮语料库重读），一并计入。
                n = sum(1 for x in [*(view.read_notes or []), *facts(view)]
                        if x.startswith("依据核验不过") or "不在语料库" in x)
                if n:
                    status["note"] = f"本轮语料库与审核时不同，{n} 处依据本轮核对不过"
        else:
            status["state"] = HUMAN_SIGNED
        return view, status
    # 重新生成：上一轮的争议记录与循环记录与这次无关，先清掉（读回路径不动人裁决过的记录）
    (out / f"争议记录_{label}.md").unlink(missing_ok=True)
    (out / f"{prefix}_loop.json").unlink(missing_ok=True)
    rulings.clear(out, label)
    try:
        view = run()
    except Q.ReviewStop as e:
        rounds_f.write_text(Q.AR.rounds_markdown(e.rounds, title=f"{label}审核",
                                                 author="撰写者"), encoding="utf-8")
        failed_f.write_text(e.last or "", encoding="utf-8")
        raise QualStop(f"{e} —— 各轮记录：{rounds_f}；最后一稿：{failed_f}") from e
    except ClaudeCliError as e:
        raise QualStop(f"{label}审核停下：模型接口问题（{e.__class__.__name__}: "
                       f"{str(e)[:120]}）—— 原样重跑 --analyse 即可") from e
    loop = getattr(view, "loop", None)
    disputes = list(getattr(view, "disputes", None) or [])
    if loop is not None and loop.escalated:
        # 升级解决了的条目不再算致命（`loop.review` 里还是第 3 轮的原话）；无论有无争议都要结算，
        # 并把审核者亲改、第二审核者的意见带进审核 json、各轮记录与门① 清单（spec 5.4 第 5 条）。
        view.review = escalation.settle(view.review, loop.escalation)
    raw = view.rounds[-1].raw
    if disputes:
        # 争议句保留撰写者第 3 轮的版本并加标记；下游读到的是带标记的稿子（spec 5.5）。
        rulings.record(out, label, disputes, raw)
        raw = escalation.mark(raw, disputes, label)
        try:
            marked = parse(escalation.MARKER_RE.sub("", raw))
        except Exception:                                   # noqa: BLE001
            marked = None
        if marked is not None:
            for k in ("review", "rounds", "disputes", "loop"):
                if hasattr(view, k):
                    setattr(marked, k, getattr(view, k))
            view = marked
        record = escalation.write_record(out, label, disputes, howto=escalation.HOWTO_QUAL,
                                         render=render)
    res_f.write_text(raw, encoding="utf-8")
    if disputes:
        view.review.fingerprint = Q.fingerprint(raw)    # 对得上带标记的稿子，阅读版才列审核意见
    failed_f.unlink(missing_ok=True)       # 上一轮停下留的底稿已过时
    review_f.write_text(Q.dump(view.review, passed=not disputes,
                               corpus_fp=Q.corpus_fingerprint(corpus, _MODULE_OF.get(prefix))), encoding="utf-8")
    # 各轮记录按撰写者每轮的原文渲染：升级后最后一轮的 raw 已换成定稿，不能拿它标「撰写者原文」。
    rounds_f.write_text(Q.AR.rounds_markdown(loop.rounds if loop is not None else view.rounds,
                                             title=f"{label}审核", author="撰写者",
                                             escalation=(loop.escalation if loop is not None
                                                         and loop.escalated else None)),
                        encoding="utf-8")
    if loop is not None:
        (out / f"{prefix}_loop.json").write_text(review_loop.dump(loop), encoding="utf-8")
    status.update(state=DISPUTED if disputes else "审核通过", rounds=view.review.rounds,
                  flagged=[v.line() for v in view.review.flagged()],
                  escalation=dict(view.review.escalation))
    if disputes:
        status["disputes"] = [d.anchor for d in disputes]
        status["dispute_lines"] = [f"[{d.kind}] {d.item}　→ {record.name}#{d.anchor}"
                                   for d in disputes]
        view.dispute_marks = [f"[{d.kind}] {d.item}　"
                              + escalation.MARKER.format(module=label, anchor=d.anchor)
                              for d in disputes]
    return view, status


def _unread_lines(out: Path, prefix: str, raw: str, notes) -> list[str]:
    """人改完的定性稿还有没有读不进去的格式行（与审核时同一个解析器）。旧存档（循环记录没有 `rules`）不查。"""
    from ir_agent import review_loop

    try:
        if json.loads((out / f"{prefix}_loop.json").read_text(encoding="utf-8")).get("rules", 0) < 2:
            return []
    except (OSError, ValueError, AttributeError, TypeError):
        return []
    stage = review_loop.Stage(name=prefix, prompt="", read=None, facts=None, checklist=None, code_issues=None,
                              rules="", kinds=(), materials="",
                              unread=lambda line: [n for n in notes(line) if "须回应的清单" not in str(n)])
    # 「不在须回应的清单里」取决于当时有哪些公告，不是写法问题：签字、沿用时都不查
    return [f"{v.why}　怎么改：{v.suggest}" for v in review_loop.unread_verdicts(stage, escalation.MARKER_RE.sub("", raw))]


def _settled(out: Path, label: str, path: Path, *, save: bool) -> str:
    """读一份定性稿，处理完的意见去掉标记；`save` 时写回文件（`rulings.pending` 只读，不写）。"""
    from ir_agent import rulings

    raw = path.read_text(encoding="utf-8")
    new = rulings.strip_done(out, label, raw, lambda x: rulings.text_changed(x, raw))
    if save and new != raw:
        path.write_text(new, encoding="utf-8")
    return new


def _gate1_left(out: Path, *, save: bool) -> list[tuple]:
    """门① 三份定性稿各还剩什么：[(文件名, 没处理的意见, 剩下的标记, 读不进去的行)]。
    签字关口（`save=True`，顺手删掉处理完的标记）与 `rulings.pending`（只读）都由它判断。"""
    from ir_agent import macro_view, rulings, strategy
    from ir_agent import value_chain as VC

    parsers = {"macro_view.md": macro_view.parse, "strategy.md": strategy.parse, "value_chain.md": VC.parse}
    rows = []
    for name, label in GATE1_LABELS.items():
        if not (out / name).exists():
            continue
        raw = _settled(out, label, out / name, save=save)
        rows.append((name, rulings.open_items(out, label, lambda x: rulings.text_changed(x, raw)),
                     escalation.MARKER_RE.findall(raw),
                     _unread_lines(out, name[:-3], raw, lambda line: parsers[name](line).read_notes)))
    return rows


def _gate1_open(out: Path) -> str:
    """门① 三份定性稿里还没落实的审核意见与读不进去的行；没有返回空串。"""
    from ir_agent import rulings

    rows = _gate1_left(out, save=True)
    unread = [f"- {name} {x}" for name, _i, _m, lines in rows for x in lines]
    return "\n".join([rulings.describe(items, name) for name, items, _m, _u in rows if items]
                     + (["以下几行代码读不进去，改好后再签（写理由不能放行）：", *unread] if unread else []))


def _gate1_pending(out: Path) -> list[dict]:
    from ir_agent import rulings

    return [x for name, items, marks, unread in _gate1_left(out, save=False)
            for x in [*rulings.as_pending(items), *_stray_marks(name, items, marks),
                      *({"id": "", "why": f"{name} {u}"} for u in unread)]]


def _stray_marks(name: str, items: list[dict], marks: list[str]) -> list[dict]:
    """还挡着签字、又不属于任何一条没处理意见的标记（人写坏的、裁决文件里没有的）。"""
    known = {x["anchor"] for x in items}
    return [{"id": "", "why": f"{name} 里还有标记 {m}，裁决文件里没有对应的意见，处理后删掉它"}
            for m in dict.fromkeys(marks) if _marker_anchor(m) not in known]


def _qual_section(statuses: list, r=None) -> str:
    """门① `sources.md` 的「定性分析审核」一节（spec 六）。审核意见里的资料编号渲染回标题（给了 `r` 时）。"""
    from ir_agent import mdview

    if not statuses:
        return ""
    lines = ["", "## 定性分析审核", ""]
    for s in statuses:
        if s["state"] == DISPUTED:
            n = len(s.get("disputes") or [])
            lines.append(f"- {s['label']}：⚠ 待人工裁决 {n} 条（稿子里带「待人工裁决」标记的句子"
                         "尚未定论；处理后才能签名）")
            lines += [f"  - {x}" for x in s.get("dispute_lines") or []]
        elif s["state"] == HUMAN_SIGNED:
            lines.append(f"- {s['label']}：✎ 经人工修改，以签名确认的版本为准")
        else:
            head = "沿用上轮审核结论（" if s["state"] == "沿用审核结论" else ""
            lines.append(f"- {s['label']}：{head}第 {s['rounds']} 轮审核通过"
                         + ("）" if head else ""))
        for x in s.get("flagged") or []:
            lines += [f"  {row}" for row in mdview.normalize(f"- {x}").rstrip("\n").split("\n")]
        if s.get("note"):
            lines.append(f"  - ⚠ {s['note']}")
        for row in escalation.disclosure_lines(s.get("escalation") or {}):
            # 清单里不再起二级标题：标题降成加粗行，缩进挂在本模块下面
            lines.append(f"  **{row[3:]}**" if row.startswith("## ") else (f"  {row}" if row else ""))
    return _render_ids(r, "\n".join(lines) + "\n")


def _restore_state(out: Path) -> tuple[dict, dict]:
    """读回上一次调用落盘的定性分析结果（`state.json` 的 `md` / `pr`）。

    与 `run_valuation` 读 `state.json` 的那两行同源 —— 第一阶段拆成三次
    调用之后有三处要读它，形状必须是同一个：缺文件时给空壳而不是抛错，
    因为「上一阶段没留下 md」与「state.json 不存在」对调用方是同一件事。
    `or {}` 不能省：人手改过的 state.json 里 `"md": null` 是合法 JSON，
    `.get("md")` 会返回 None，下游 `md.items()` 当场崩。
    """
    f = out / STATE
    state = json.loads(f.read_text(encoding="utf-8")) if f.exists() \
        else {"md": {}, "pr": {}}
    return state.get("md") or {}, state.get("pr") or {}


def _save_state(out: Path, code: str, r, as_of: date, md: dict, pr: dict,
                *, upheld: int | None = None, qual_unreviewed: list | None = None,
                **signoff: str) -> None:
    """落盘 `state.json`。三次调用都写它，每次把自己那道门的签名补进去。

    **先读旧的再 update，不能整份覆盖。** `upheld` 只有跑过辩论的那次调用
    算得出来；若无条件按默认值写入，后一次调用会把它清成 0 —— 读回时
    「这轮确实是 0」和「这轮没算」长得一样。这正是本项目反复踩的那条缝：
    产物上两种情形不可区分，人就看不见。
    """
    f = out / STATE
    old = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    old.update({"code": code, "period": r.period, "as_of": as_of.isoformat(),
                "md": md, "pr": pr})
    if getattr(r, "sections", None) is not None:
        # 章节页码表：后续阶段渲染 `〔年报·章节〕` 要「原文第 N 页」，又不重读年报（`_restore_section_pages`）
        from ir_agent import provenance
        old["section_pages"] = provenance.section_pages(r.sections)
        old.pop(reading.USED, None)
        if used := reading.annual_used(r.sections, getattr(r, "reading_dir", None)):
            old[reading.USED] = used
    if getattr(r, "comps_pick", None):                  # 网站可比表的「业务关系」「为什么选」；只按市值选的没有
        old["comps_pick"] = r.comps_pick
    elif hasattr(r, "comps_pick"):
        old.pop("comps_pick", None)
    if upheld is not None:
        old["upheld"] = upheld
    # 子项目四：人工修改后未经审核的定性模块，第二阶段写进研报附录。
    if qual_unreviewed is not None:
        old["qual_unreviewed"] = list(qual_unreviewed)
    old.update({k: v for k, v in signoff.items() if v})
    f.write_text(json.dumps(old, ensure_ascii=False, indent=2),
                 encoding="utf-8")


def _restore_corpus(r, out: Path, md: dict, *, sections: bool) -> list[str]:
    """第二、三次调用：读回第一次调用落盘的语料库（开放网络、公告）与年报
    分节。**不重新采集。**

    **第一版漏了这一步。** `_restore_openweb` / `_restore_announce` 只在第二
    阶段 `run_valuation` 里调，第二、三次调用里的语料库于是只剩确定性层重新
    抓的东财研报 —— 生益科技试跑时那 51 篇公告、17 篇网页、年报正文都不在：
    两轮辩论看不到它们，预研的命中次数几乎全是 0，因子采集搜不到公告。

    读回后按实际篇数重渲染 `md["外部资料"]`。两个读回函数在「文件在而读回
    0 篇」时各自已有措辞说出来，**必须 `skipped +=`**（裸调用会把那些措辞
    丢掉）。年报分节只在有消费方时读（第二次调用：辩论与撰写的核验面、
    命中次数、因子采集的年报一级）。

    第二阶段 `run_valuation` 里有同形的三行 —— 那一段按「第二阶段一行不改」
    保持原样，没有改成调用本函数。
    """
    skipped = _restore_openweb(r, out)
    skipped += _restore_announce(r, out)
    _use_reading(r, out)
    _restore_section_pages(r, out)
    if sections:
        secs, err = _load_sections(r)
        if secs is not None:
            r.sections = secs
        elif err:
            skipped.append(err)
    _refresh_external_md(r, md)
    return skipped


def _read_factors(out: Path, meth) -> tuple[dict | None, list[str]]:
    """读回第二次调用落盘的因子采集结果。没有分解式（两标量模式）时返回 None。"""
    from ir_agent import gaps

    if meth is None:
        return None, []
    f = out / FACTORS_JSON
    if not f.exists():
        return None, [f"因子采集结果未落盘（{f} 不存在）—— 判断项按「未采集」处理："
                      "「无数据（估计）」对所有因子开放、采集到的网络发现不能"
                      "作依据。重跑 --brief 可补"]
    try:
        data, notes = gaps.from_json(json.loads(f.read_text(encoding="utf-8")),
                                     meth.model)
    except (OSError, ValueError, KeyError, TypeError) as e:
        return None, [f"因子采集结果读不回（{e.__class__.__name__}: "
                      f"{str(e)[:120]}）—— 判断项按「未采集」处理"]
    return data, notes


def _read_drivers(out: Path):
    """只读 `drivers.md`，读不回就说为什么。**不联网。**

    这段逻辑原本内联在 `_research_methodology` 开头：文件在就读回、不在就
    往下走去联网预研。`run_assume` 需要的是**只有读回那一半** —— 它绝不能
    在 drivers.md 缺失时悄悄重新联网预研一个新分解式：那样人在门② 审过的
    简报与接下来要填的判断项，依据的是两个不同的分解式，而产物上看不出来。

    返回 `(分解式或 None, 说明)`。文件不存在时返回 `(None, "")` —— 调用方
    据此区分「不存在」（`_research_methodology` 往下走去预研）与「存在但读
    不回」（停下，不覆盖人的修改）。
    """
    from ir_agent import methodology

    path = out / DRIVERS_MD
    if not path.exists():
        return None, ""
    try:
        return methodology.from_markdown(path.read_text(encoding="utf-8")), ""
    except methodology.MethodologyFailed as e:
        return None, (f"方法论预研（{path} 已存在但读不回：{str(e)[:160]}）"
                      "—— 未重新联网预研（避免悄悄覆盖你的修改），"
                      "退回不分解模式，判断项仍按营收增速/毛利率两项填写")


def _drivers_gate(out: Path) -> str:
    """drivers.md 是争议稿改来的：点名的那几行改过没有、或写明理由没有。都处理了返回空串。"""
    from ir_agent import rulings

    return rulings.describe(left, DRIVERS_MD) if (left := _drivers_left(out)) else ""


def _drivers_pending(out: Path) -> list[dict]:
    from ir_agent import rulings

    return rulings.as_pending(_drivers_left(out))


def _drivers_left(out: Path) -> list[dict]:
    """驱动因子分解还没处理的审核意见；关口与 `rulings.pending` 共用。"""
    from ir_agent import methodology, rulings

    def rows(name: str) -> dict:
        got: dict = {}
        for line in methodology._to_dsl(methodology.from_markdown((out / name).read_text(encoding="utf-8"))).splitlines():
            got.setdefault(_dsl_key(line), []).append(line.strip())
        return got
    try:
        now, then = rows(DRIVERS_MD), rows(DRIVERS_DISPUTED_MD)
    except (OSError, methodology.MethodologyFailed):         # 读不回另有提示；没有争议稿可比 = 人重写的
        return []

    def changed(x) -> bool:
        keys = [k for s in x.get("sentences") or [] if (k := _dsl_key(s)) in then]
        return any(now.get(k) != then[k] for k in keys) if keys else now != then
    return rulings.open_items(out, "驱动因子分解", changed)


def _dsl_key(line: str) -> tuple:
    """分解式一行的身份：「因子: 提价 | …」→ (因子, 提价)；「公式: 营收 = …」→ (公式, 营收)。"""
    head, _, rest = re.sub(r"^[\s\-*•·`\d.、]+", "", line).replace("：", ":").replace("＝", "=").partition(":")
    return head.strip(" *＊"), re.split(r"[|=]", rest)[0].strip(" *＊`")


def _pending_factors(out: Path, meth) -> frozenset[str]:
    """方法论审核判「待采集」的因子键。读不到审核记录、或审核指纹与当前 drivers.md 不符
    （人在审核之后改过分解式），给空集（按原来的阶梯采集）—— 过期审核不该触发联网（#12）。"""
    rv, _ = _method_review(out, meth)
    if rv is None:
        return frozenset()
    want = [v.subject for v in rv.verdicts if v.kind == "因子" and v.level == "待采集"]
    return frozenset(f.key for f in meth.factors()
                     if any(s == f.label or s == f"{f.short}（{f.label}）" or (f.short and s.split("（", 1)[0] == f.short)
                            for s in want))


def _collect_factors(r, as_of: date, client, md: dict, decomps,
                     industry: str, skipped: list[str],
                     pending: frozenset[str] = frozenset(), judge=None, web_cache=None, fallback=None) -> dict:
    """按分解式定向采集因子数据。整段从 `run_analysis` 原样搬出。

    **`_refresh_external_md` 必须留在 `finally` 里，不能紧跟在 try 块成功
    路径的末尾。** `gaps.collect` 按分解出的因子逐个循环，④外部网络分支
    命中时会在循环内部调 `corpus.add_if_visible` 往 `r.corpus` 里加文档 ——
    这发生在循环体里，早于整个函数 return 或 raise。真实故障形状：第 N 个
    因子已经把文档塞进 `r.corpus`，第 N+1 个因子采集时才报错，`gaps.collect`
    整体以异常退出。此前把 `_refresh_external_md(r, md)` 放在 try 块内、
    `md["因子数据"] = ...` 之后，异常一抛，这行跟着被跳过，第 N 个因子已经
    写进语料库的文档，`md["外部资料"]` 从未被告知过，读者看到的篇数与分级
    构成停在这次采集之前那一刻。`finally` 保证不论成功、部分成功后抛异常、
    还是从一开始就抛异常，都会重渲染一次。
    """
    from ir_agent import gaps
    from ir_agent.sources.external import Corpus

    factor_data: dict = {}
    try:
        factor_data = gaps.collect(
            client, decomps, r.ledger, r.corpus or Corpus(as_of=as_of),
            industry, as_of, sections=getattr(r, "sections", None),
            annual_url=getattr(r, "annual_url", ""), pending=pending,
            base_end=_base_end(r, as_of), judge=judge, web_cache=web_cache, fallback=fallback)
        if refilled := [fd.factor.label for fd in factor_data.values() if models.REFILLED in fd.note]:
            skipped.append(_refilled_line("因子采集", refilled))
        md["因子数据"] = gaps.summary(factor_data)
    except Exception as e:                                  # noqa: BLE001
        skipped.append(f"因子数据采集（{e.__class__.__name__}: {e}）")
    finally:
        _refresh_external_md(r, md)
    # 轮次级主机安全校验降级聚合。不必放进上面的 `finally`：这里读的是已经
    # 算好的 `factor_data`。**异常路径上确有欠计数，且这一层治不好** ——
    # `gaps.collect` 跑到第 N 个因子才抛异常时，前 N-1 个因子里任何一次
    # `openweb.verify_finding` 记下的降级，都只活在那个从未 return 出来、
    # 被异常丢弃的局部字典里；`factor_data` 在这条路径上是空字典，
    # `_factor_host_check_note` 对空字典自然返回空列表，但那不是「没有漏报」，
    # 是「漏了也报不出来」。详见 `_factor_host_check_note` 自己的文档字符串。
    skipped += _factor_host_check_note(factor_data)
    return factor_data


def _write_factor_records(out: Path, factor_data: dict) -> list[Path]:
    """因子联网结论的审核记录（Task 12）：各因子的循环记录合成一份 `factor_conclusions_loop.json`；
    三轮与升级后仍有争议的条目合成一份 `争议记录_因子联网结论.md`（结论保留，claim 带标记，不停下）。
    返回写出的文件。"""
    from ir_agent import review_loop
    from ir_agent.sources import conclusions_review as CR

    # 复用检查点的因子没有 LoopResult 对象，审核记录以 dump 文本带回（factor_ckpt）
    loops = {k: (json.loads(review_loop.dump(fd.loop)) if getattr(fd, "loop", None) is not None
                 else json.loads(fd.loop_dump))
             for k, fd in factor_data.items()
             if getattr(fd, "loop", None) is not None or getattr(fd, "loop_dump", "")}
    written: list[Path] = []
    if loops:
        p = out / "factor_conclusions_loop.json"
        p.write_text(json.dumps(loops, ensure_ascii=False, indent=2), encoding="utf-8")
        written.append(p)
    disputes = [d for fd in factor_data.values() for d in getattr(fd, "disputes", None) or []]
    if disputes:
        written.append(escalation.write_record(out, CR.MODULE, disputes,
                                               howto=_FACTOR_HOWTO + "；再签门②（没处理完，签名会被拒绝）。"))
    return written


def _factor_marks(out: Path, content: str | None = None) -> list[tuple[str, str, str, list[str]]]:
    """`factors.json`（或给定的 `content`）里带「待人工裁决」标记的位置：[(因子键, "结论"/"因子说明", 原文, [标记…])]。
    **读不回就 SystemExit**（fail closed）：读不出来就无从知道有没有标记。"""
    f = out / FACTORS_JSON
    if not f.exists():
        return []
    rows: list[tuple[str, str, str, list[str]]] = []
    try:
        raw = json.loads(f.read_text(encoding="utf-8") if content is None else content)
        for key, fd in (raw.get("factors") or {}).items():
            note = str((fd or {}).get("note", ""))
            if (ms := escalation.MARKER_RE.findall(note)):
                rows.append((key, "因子说明", note, ms))
            for c in (fd or {}).get("conclusions") or []:
                claim = str((c or {}).get("claim", ""))
                if (ms := escalation.MARKER_RE.findall(claim)):
                    rows.append((key, "结论", claim, ms))
    except (OSError, ValueError, AttributeError, TypeError) as e:
        raise SystemExit(f"{f} 读不回（{e.__class__.__name__}: {str(e)[:100]}），无法确认还有没有待人工裁决的"
                         "因子结论 —— 修好 factors.json（或重跑 --brief）再签名") from e
    return rows


def _record_factor_rulings(out: Path, factor_data: dict) -> None:
    """因子结论的争议写进 审核裁决.json（要排在 factors.json 落盘之后：原句从那里取）。"""
    from ir_agent import rulings
    from ir_agent.sources import conclusions_review as CR

    disputes = [d for fd in factor_data.values() for d in getattr(fd, "disputes", None) or []]
    if not disputes:
        return
    texts: dict = {}
    for _k, where, text, ms in _factor_marks(out):
        said = [text] * len(ms)
        if where == "因子说明":          # 几条没有对应结论的争议并排写在一段说明里：各记各的，改一条不算处理了别条
            said = [s.rsplit("；", 1)[-1] or text for s in escalation.MARKER_RE.split(text)[:len(ms)]]
        for m, s in zip(ms, said):
            texts.setdefault(_marker_anchor(m), []).append(escalation.MARKER_RE.sub("", s).strip())
    rulings.record(out, CR.MODULE, disputes, texts=texts)


def _factor_gate(out: Path) -> str:
    """门② 签名前：因子结论的审核意见改了没有、或写明理由没有。都处理了返回空串。"""
    from ir_agent import rulings

    marks, todo = _factor_left(out, save=True)
    return "\n".join([*(f"- {m}" for m in marks), *([rulings.describe(todo, FACTORS_JSON)] if todo else [])])


def _factor_pending(out: Path) -> list[dict]:
    from ir_agent import rulings

    marks, todo = _factor_left(out, save=False)
    return rulings.as_pending(todo) + _stray_marks(FACTORS_JSON, todo, marks)


def _factor_left(out: Path, *, save: bool) -> tuple[list[str], list[dict]]:
    """因子联网结论还剩的标记与没处理的意见。`save`：把处理完的标记从文件里删掉（`rulings.pending` 只读，不删）。"""
    from ir_agent import rulings
    from ir_agent.sources import conclusions_review as CR

    f = out / FACTORS_JSON
    if not f.exists():
        return [], []
    _factor_marks(out)                                      # 读不回：在这里停下说明
    old = f.read_text(encoding="utf-8")
    text = "\n".join(str(t) for fd in (json.loads(old).get("factors") or {}).values()
                     for t in [(fd or {}).get("note", ""), *[(c or {}).get("claim", "") for c in (fd or {}).get("conclusions") or []]])

    def changed(x) -> bool:             # 一条意见可能标在几条结论上（都引了那篇文章）：每条都改过才算
        return all(rulings.text_changed({**x, "sentences": [s]}, text) for s in x.get("sentences") or [""])
    new = rulings.strip_done(out, CR.MODULE, old, changed)
    if save and new != old:
        f.write_text(new, encoding="utf-8")
    return _unresolved_factor_marks(out, new), rulings.open_items(out, CR.MODULE, changed)


def _unresolved_factor_marks(out: Path, content: str | None = None) -> list[str]:
    """`factors.json` 里还带「待人工裁决」标记的因子结论与因子说明（门② 签名前必须清零）。
    人改写或删掉标记 = 已裁决，所以只认**现在**盘上的标记。**读不回就拒签**（fail closed）。"""
    return [m for _k, _w, _t, ms in _factor_marks(out, content) for m in ms]


def _factor_ctx(factor_data: dict | None) -> str:
    """把因子采集结果渲染进辩论②的提示词。

    **采集失败时必须显式说出来**，不能给一个空段落 —— 见
    `test_因子采集失败时上下文显式说出来而不是留空段落`。
    """
    if not factor_data:
        return ("（本轮因子数据采集未成功；以下取值只能基于上面的定量事实"
                "与语料库，双方都应据此降低置信度）")
    from ir_agent import gaps
    return gaps.summary(factor_data)


def _stop_for_manual(code: str, r, as_of: date, out: Path, arts: dict,
                     skipped: list[str], client, *,
                     round_: str) -> ResearchOutcome:
    """多空环节失败时停下，给出两条可粘贴的命令。

    **没有「跳过」这条路。** 每份研报的多空输入要么来自模型、要么来自人。
    已知代价：某家公司反复失败时流程会卡住，直到有人手写那份 JSON。

    年度取自 `r.period` 而不是 `as_of.year`：as_of 是今天，报告期是上一个
    年度，拼错了这条命令就把人引到一个空账本上。
    """
    low = round_.lower()
    cmd = (f"python -m ir_agent {code} --year {r.period[:4]} "
           f"--brief {out} --verified-by <名字>")
    print(f"\n多空辩论{round_} 未完成。最后一稿与待填模板已落盘：\n"
          f"  {out}/stance_{low}_failed_raw.md\n"
          f"  {out}/stance_{low}.template.json\n\n"
          f"  ① 原样重试（模型重抽）\n     {cmd}\n\n"
          f"  ② 人工补写：按模板填好 {out}/stance_{low}.json，然后\n"
          f"     {cmd} --accept-manual\n", file=sys.stderr)
    skipped.append(f"多空辩论{round_} 未完成 —— 需重跑或人工补写")
    return ResearchOutcome(
        code=code, period=r.period, as_of=as_of, stage=Stage.INCOMPLETE,
        artifacts=arts, skipped=skipped,
        cost_usd=Decimal(str(client.total_cost_usd)), phase="brief")


def _methodology_failed(out: Path, e) -> tuple[None, str]:
    """预研给不出闭合的分解式 —— 退回不分解模式，整轮继续。

    从 `_research_methodology` 的 `except methodology.MethodologyFailed`
    分支整段搬出。**下面那段关于存活者偏差的注释逐字带走，一个字都没删** ——
    它记着牧原股份那次实跑事故的根因。
    """
    # **被驳回的分解式必须落盘。** 不落盘的后果不是"排查麻烦"，是**存活者
    # 偏差**: 事后拿历史产物做离线复盘时，只能看到通过了闸门的样本。实测
    # （牧原股份 002714）: 「公司出栏量占全国比重」被拒 3 次、drivers.md
    # 根本没生成，于是用 10 份存档做消融时，两个词法修复在 56 个存活因子
    # 上的效果是 0 个改变 —— 真正的拦截与漏报全在看不见的那一半。
    dumped = _dump_refused(out, getattr(e, "raw", ""), DRIVERS_FAILED_RAW)
    tail = f"（最后一稿已落盘：{dumped}）" if dumped else ""
    return None, (f"方法论预研（{str(e)[:160]}）{tail}—— "
                  "退回不分解模式，判断项仍按营收增速/毛利率两项填写")


def _methodology_api_failed(e) -> tuple[None, str]:
    """模型接口失败（额度用尽/超时/CLI 报错）—— 不是这个行业分解不了。

    从 `except ClaudeCliError` 分支整段搬出，注释同样逐字带走。
    """
    # **与 5db4ca5 修过的是同一个洞，只是换了个调用点。** 实测
    # （600584 --analyse，确定性层已跑完 2930 条事实、三表与跨源勾稽
    # 全部通过）第一个联网调用就撞上「You've hit your session limit」，
    # 而这里当时只捕 MethodologyFailed，于是 ClaudeCliError 一路冒到
    # __main__，整轮退出码 1、产物一个都没写出来。run_analysis 里其他
    # 每一个联网环节都已经把这类错误记进 skipped 后继续，唯独预研这一
    # 处漏了。**能力边界不是故障，整轮研究不该因此停摆。**
    #
    # 降级理由要说清这是**接口失败**而不是「这个行业分解不了」：
    # 两者都退回不分解模式，但前者重跑就能拿回因子分解，后者重跑
    # 多少次都一样。降级到两标量是这条产品线最不该悄悄发生的事，
    # 起码要让人一眼看出这次降级是可恢复的。
    return None, (f"方法论预研（{e.__class__.__name__}: {str(e)[:160]}）"
                  "—— 模型接口失败（额度用尽/超时/CLI 报错），不是这个"
                  # 预研已挪进第二次调用，该重跑的是 --brief 而不是
                  # --analyse。**过时的指引是会主动误导人的那种错。**
                  "行业分解不了：本轮退回不分解模式，判断项按营收增速/"
                  "毛利率两项填写；接口恢复后重跑 --brief 即可拿回"
                  "因子分解")


def _ledger_keys(r) -> tuple[str, ...]:
    """账本里已有的 key（去重、排序）。让预研优先分解成有数据的因子。

    **拿不到就返回空元组，不抛。** 与紧邻的 `_facts_digest` 一条理由：
    这两个值都是预研提示词的**可选**输入，缺了只是退回行业级预研 ——
    而 `_research_methodology` 整体的设计就是「降级但继续」（预研失败不
    中断整轮研究）。为一个可选输入炸掉整轮，与那条设计相反。
    """
    led = getattr(r, "ledger", None)
    keys = {k for k, _ in getattr(led, "_facts", {})}        # noqa: SLF001
    return tuple(sorted(keys))


def _facts_digest(r) -> str:
    """喂给预研的事实摘要。**复用撰写方那份清单，不另造一份口径。**

    另造一份的后果是预研看到的事实与简报能引用的事实不是同一批 —— 预研
    据以设计分解式的某个数字，撰写时引用不了。
    """
    for history in ((True, False) if long_view.on() else (False,)):      # 十年年份表排不出来时，退回不带表的
        try:
            cat = FactCatalog.from_ledger(r.ledger, period=r.period, as_of=r.as_of,
                                          extra_periods=_catalog_periods(r), history=history)
            return cat.render_for_prompt().replace(*long_view.JUDGE)
        except Exception:                                   # noqa: BLE001
            continue
    return ""


def _year_cal(code: str, r, as_of: date) -> dict | None:
    """阶段② 的校准结果（与阶段③ 同一个函数、同一份数据）；失败给 None，不中断预研。"""
    try:
        return dcf.calibrate_only(code, as_of=as_of, ledger=r.ledger, **_dcf_kw(r))
    except Exception:                                       # noqa: BLE001
        return None


_NO_CAL = object()


def _year_frame(code: str, r, as_of: date, cal=_NO_CAL) -> str:
    """第 0 年 / 第 1 年口径（#4，2026-12-02），给阶段② 的方法论预研与辩论②。

    与阶段③ 同一个校准函数、同一份数据（`dcf.calibrate_only`）；校准失败只给定义句，不中断预研。
    `cal`：调用方已校准过就传进来（None 表示校准失败），不再重复取数（2026-12-14）。"""
    from ir_agent import assume

    if cal is _NO_CAL:
        cal = _year_cal(code, r, as_of)
    return assume.year_frame_note(cal, us=False)   # 本仓只有 A 股


def _methodology_rounds_md(rounds: list, escalation: dict | None = None) -> str:
    """`drivers_rounds.md`：统一审核循环的各轮记录（`LoopRound`，也认旧的 `Round`）；
    有升级时末尾附升级一节。"""
    from ir_agent import assume_review as AR
    return AR.rounds_markdown(rounds, title="方法论预研", author="提出者", escalation=escalation)


def _research_methodology(code: str, r, out: Path, client, *, judge,
                          md: dict | None = None, stance_note: str = "", year_frame: str = ""):
    """方法论预研 —— **就多空争执的这几点，这家公司该怎么分解**。

    **它现在排在辩论① 之后，手里有全部证据与多空结论。** 旧位置排在所有
    采集之前，所以只能问一个行业级的通用问题（「这个行业靠什么赚钱」），
    产出是「这个行业怎么运转」而不是「这家公司此刻的争议在哪」。

    `md` 是定性分析的结果（`state.json` 的 `md`），`stance_note` 是辩论①
    的平衡结论。**`stance_note` 是「辩论① 排在预研之前」唯一的兑现处** ——
    不传它，辩论① 的结论就到不了预研，流程图上它在那儿而数据流上它不在。

    两者都可选：不传就退回行业级预研，那是两标量降级路径要走的出口。

    **不另设人工确认门。** 门的价值会被数量稀释: 现有那道判断项的门之所以
    有效，是因为它一次只要求人看一件事；再加一道，人看两次的注意力未必比
    看一次多。改用「立刻落盘 + 可中断 + 可覆盖」换取早期干预 —— 落盘为
    drivers.md，看不对就改这个文件后重跑第一阶段。

    **I2：这个「可覆盖」的承诺需要一条读回路径才成立。** drivers.md 若
    已经存在（无论是不是被人改过），说明这不是第一次跑第一阶段——直接
    读回它，不再重新联网预研，否则重跑会用新的预研结果把人的修改悄悄
    覆盖掉。读不懂就**明确报错**：这里不吞掉异常改去调用 `research()`
    静默重来一遍，那样人会以为自己的修改生效了，实际却被整个丢弃。

    **预研失败（MethodologyFailed）不中断整轮研究。** 联网拿不到闭合的
    分解式是常态而非故障（比如模型答非所问、行业太冷门搜不到方法论），
    此时退回不分解模式，判断项仍按营收增速/毛利率两项填写——降级但继续，
    损失的是精度，不是担保。
    """
    from ir_agent import methodology

    path = out / DRIVERS_MD
    from ir_agent import methodology_review as MR

    from ir_agent import rulings
    m, derr = _read_drivers(out)
    if m is not None:
        if (todo := _drivers_gate(out)):
            raise MethodologyStop(f"驱动因子分解还有没处理的审核意见，处理后重跑 --brief：\n{todo}", disputed=True)
        # 重跑读回：指纹一致沿用审核结论；不一致或没有审核记录 = 人改过，不送审，
        # 只标注（子项目二决定 8）。
        return m, _unreviewed_note(out, m)
    if derr:
        return m, derr

    industry = _industry_path(code)
    if not industry:
        return None, "方法论预研（取不到申万行业分类）"

    themes = list(STANCE_THEMES) if stance_note.strip() else []
    # 按申万行业附交易所行业披露指引段，审核清单随之加 [覆盖·披露]（spec 2026-12-05 6.2）
    from ir_agent import disclosure_guides
    guides = disclosure_guides.render_block(industry, code)
    digest = _facts_digest(r)
    corpus_note = _with_dispute_note((md or {}).get("外部资料", ""))
    qualitative = "\n\n".join(f"【{k}】\n{v}" for k, v in (md or {}).items()
                              if k in ("宏观定性", "战略", "产业链") and v)
    prompt = methodology.build_prompt(
        industry, code,
        facts=digest,
        corpus_note=corpus_note,
        qualitative=qualitative,
        stance_note=stance_note,
        available_keys=_ledger_keys(r),
        year_frame=year_frame,
        guides=guides,
        long=_long_note(r, long_view.FACTORS))
    # 重新预研：上一轮的争议记录与循环记录与这次无关，先清掉；争议稿是让人原地改的
    # 文件，不删，改名为 .prev.md 备份（覆盖更早的备份）
    for stale in ("争议记录_驱动因子分解.md", "drivers_loop.json"):
        (out / stale).unlink(missing_ok=True)
    rulings.clear(out, "驱动因子分解")
    _old_disputed = out / DRIVERS_DISPUTED_MD
    if _old_disputed.exists():
        _prev = _old_disputed.with_name(_old_disputed.stem + ".prev.md")
        _old_disputed.replace(_prev)
        print(f"上一轮的 {DRIVERS_DISPUTED_MD} 已备份为 {_prev.name}", file=sys.stderr)
    try:
        # 提出者联网（`client`）；审核者不联网（`judge`）。审核者看到的「与提出
        # 者相同的资料」就是提出者的提示词本身。
        m, review, rounds, disputes = MR.propose_and_review(
            client, judge, industry=industry, code=code, prompt=prompt,
            materials=prompt, shared=(digest, corpus_note, qualitative, stance_note), themes=themes, ledger=getattr(r, "ledger", None),
            as_of=getattr(r, "as_of", None), sections=getattr(r, "sections", None),
            corpus=getattr(r, "corpus", None), disclosure=bool(guides))
    except MR.ReviewStop as e:
        (out / DRIVERS_ROUNDS_MD).write_text(_methodology_rounds_md(e.rounds),
                                             encoding="utf-8")
        # 循环的补丁轮里 raw 只是补丁，最后一稿以 `e.last` 为准
        dumped = _dump_refused(out, getattr(e, "last", None)
                               or (e.rounds[-1].raw if e.rounds else ""),
                               DRIVERS_FAILED_RAW)
        raise MethodologyStop(
            f"{e} —— 各轮记录：{out / DRIVERS_ROUNDS_MD}"
            + (f"；最后一稿：{dumped}" if dumped else "")) from e
    except ClaudeCliError as e:
        raise MethodologyStop(_methodology_api_failed(e)[1]) from e
    from ir_agent import escalation, review_loop
    (out / DRIVERS_ROUNDS_MD).write_text(
        _methodology_rounds_md(rounds, escalation=m.loop.escalation), encoding="utf-8")
    (out / "drivers_loop.json").write_text(review_loop.dump(m.loop), encoding="utf-8")
    if disputes:
        # spec 5.5：方法论分解式有争议 → 当场停下，附争议记录路径。
        # **不写 drivers_review.json**：未改动的争议稿指纹会对上，读回时被当成「已审核」，
        # 致命项在门② 消失。**不写 drivers.md**：重跑会把它当成人已确认的版本读回。
        # 可读的争议稿落成 `to_markdown` 格式（含「分解式原始定义」代码块）供人改后存为 drivers.md。
        record = escalation.write_record(
            out, "驱动因子分解", disputes,
            howto="逐项裁决后，" + _DRIVERS_HOWTO.format(disputed=DRIVERS_DISPUTED_MD,
                                                       drivers=DRIVERS_MD) + "。",
            render=lambda t: _render_ids(r, t))
        rulings.record(out, "驱动因子分解", disputes, m.loop.draft)
        disputed = out / DRIVERS_DISPUTED_MD
        disputed.write_text(methodology.to_markdown(m), encoding="utf-8")
        raise MethodologyStop(
            f"方法论分解式经三轮审核与升级仍有 {len(disputes)} 项争议未解决，交人工裁决 —— "
            f"请按争议记录 {record} 逐项裁决，"
            + _DRIVERS_HOWTO.format(disputed=disputed, drivers=out / DRIVERS_MD)
            + f"；各轮记录：{out / DRIVERS_ROUNDS_MD}", disputed=True)
    (out / DRIVERS_REVIEW_JSON).write_text(MR.dump_review(review), encoding="utf-8")

    # ── 两段标注（都不阻断）─────────────────────────────────────
    # **没有辩论① 的结论就不做覆盖标注。** spec 对 `theme_coverage` 写的是
    # 「`themes` 为空时返回空列表 —— 不能凭空要求覆盖」，那条逻辑在调用方
    # 同样成立：没传 `stance_note`（辩论① 失败、或这是降级路径）时，模型
    # 压根没看到过主题清单，拿五个主题去核对它、再在产物上标「4 个未覆盖」
    # 就是凭空问责。
    themes = list(STANCE_THEMES) if stance_note.strip() else []
    cov, cov_notes = methodology.coverage(m, themes)
    hits = methodology.term_hits(m.model,
                                 sections=getattr(r, "sections", None),
                                 corpus=getattr(r, "corpus", None))
    refs: dict = {}
    tested: list = []
    led, as_of = getattr(r, "ledger", None), getattr(r, "as_of", None)
    if led is not None and as_of is not None:
        from ir_agent import backtest, gaps
        if hasattr(m.model, "hay") and not m.model.legacy:
            _attach_hay(m, r)
            tested = backtest.lines(backtest.run(m.model, led, as_of), m.model)
        for f in m.factors():
            have, miss = gaps.ledger_refs(f.source_hint, led, as_of)
            if have or miss:
                refs[f.label] = (have, miss)
    path.write_text(methodology.to_markdown(m, coverage=cov, hits=hits,
                                                coverage_notes=cov_notes,
                                                key_refs=refs, review=review, backtest=tested),
                    encoding="utf-8")
    note = ""
    if (open_ := [c.theme for c in cov if c.mark != "✓"]):
        note = (f"方法论预研：{len(open_)} 个辩论主题没有声明由哪个因子承载"
                f"（{'、'.join(open_)}）—— 已标注，未阻断，需在门② 复核")
    return m, note


def _method_review(out: Path, m):
    """读回方法论审核结论。返回 `(ReviewResult 或 None, 是否未经审核)`。

    指纹 = 当前 drivers.md 分解式定义（经解析再输出，空白差异不算改动）的哈希；
    与 `drivers_review.json` 记录的一致 → 沿用；否则视为人改过。"""
    from ir_agent import methodology
    from ir_agent import methodology_review as MR

    if m is None:
        return None, False
    f = out / DRIVERS_REVIEW_JSON
    fp = MR.fingerprint(methodology._to_dsl(m))
    if f.exists():
        try:
            res = MR.ReviewResult.from_json(json.loads(f.read_text(encoding="utf-8")))
        except (OSError, ValueError, KeyError, TypeError):
            res = None
        if res is not None and res.fingerprint == fp:
            return res, False
    return None, True


def _unreviewed_note(out: Path, m) -> str:
    """人改过的 drivers.md：不送审。人在闸门签名即为确认（用户 2026-11-20），只留一条中性记录；
    旧版写进文件顶部的「未经审核」横幅读回时去掉。"""
    _, unreviewed = _method_review(out, m)
    if not unreviewed:
        return ""
    path = out / DRIVERS_MD
    text = path.read_text(encoding="utf-8")
    if UNREVIEWED_BANNER in text:
        path.write_text(text.replace(UNREVIEWED_BANNER + "\n\n", "").replace(UNREVIEWED_BANNER, ""),
                        encoding="utf-8")
    return "方法论预研：drivers.md 经人工修改，以签名确认的版本为准（不再送审）"


def _method_review_lines(out: Path, m) -> list[str]:
    """门② 待核清单与门③ 判断项清单共用：方法论审核遗留的提醒与待采集。"""
    if m is None:
        return []
    res, unreviewed = _method_review(out, m)
    if unreviewed:
        return ["✎ 分解式经人工修改，以签名确认的版本为准"]
    return [f"- {v.line()}" for v in res.flagged()] if res else []


def _gate2_method_lines(out: Path, m):
    """门② 待核清单的方法论一节：未核实常量在前（spec：用户 2026-11-23 折中方案），审核遗留在后。"""
    from ir_agent.formula import unverified_lines

    from ir_agent import unit_checks
    model = getattr(m, "model", None)
    hints = [i.why for i in unit_checks.formula_issues(model)] + unit_checks.shared_source_hints(model)
    try:
        tested = json.loads((out / BACKTEST_JSON).read_text(encoding="utf-8")).get("summary") or ""
    except (OSError, ValueError, AttributeError):
        tested = ""
    return (unverified_lines(m) + [f"- ⚠ 单位提示：{x}" for x in hints]
            + ([f"- ⚠ 历史回算：{tested}"] if tested else []) + _method_review_lines(out, m))


def _attach_hay(meth, r) -> None:
    """`历史:` 行引的原文要能在资料里找到：把年报叙述与语料全文挂到分解式上，只在内存里。"""
    from ir_agent.methodology_review import _hay_of

    if hasattr(getattr(meth, "model", None), "hay"):       # 旧写法的分解式是列表，没有历史行
        meth.model.hay = _hay_of(getattr(r, "sections", None), getattr(r, "corpus", None))


def _write_backtest(out: Path, r, as_of: date, meth) -> None:
    """历史回算落盘。人改过 drivers.md 后重跑也重算，所以单独成文件。"""
    from ir_agent import backtest

    (out / BACKTEST_JSON).unlink(missing_ok=True)
    if not hasattr(getattr(meth, "model", None), "hay") or getattr(r, "ledger", None) is None:
        return
    _attach_hay(meth, r)
    got = backtest.run(meth.model, r.ledger, as_of)
    (out / BACKTEST_JSON).write_text(json.dumps(
        {**backtest.to_json(got, meth.model), "summary": backtest.summary(got, meth.model)},
        ensure_ascii=False, indent=2), encoding="utf-8")


def _stop_for_methodology(code: str, r, as_of: date, out: Path, arts: dict,
                          skipped: list[str], client, why: str, *,
                          disputed: bool = False) -> ResearchOutcome:
    """方法论预研停下交人工。两条做法：重跑，或以最后一稿为底手写 drivers.md。"""
    cmd = (f"python -m ir_agent {code} --year {r.period[:4]} "
           f"--brief {out} --verified-by <名字>")
    if disputed:
        base = f"{out}/{DRIVERS_DISPUTED_MD}（按 {out}/争议记录_驱动因子分解.md 逐项裁决）"
        fmt = ""
    else:
        base = f"{out}/{DRIVERS_FAILED_RAW}"
        fmt = "（这是未能解析的原始文本：要按 drivers.md 的格式，写进「分解式原始定义」标题下的代码块）"
    print(f"\n方法论预研停下：{why}\n\n"
          f"  ① 原样重试（重新预研）\n     {cmd}\n\n"
          f"  ② 人工给出分解式：以 {base} 为底稿改好" + fmt + f"，存为 "
          f"{out}/{DRIVERS_MD}（各轮审核意见见 {out}/{DRIVERS_ROUNDS_MD}），再跑\n"
          f"     {cmd}\n     签名即为确认，不再送审。\n", file=sys.stderr)
    skipped.append(why)
    return ResearchOutcome(
        code=code, period=r.period, as_of=as_of, stage=Stage.INCOMPLETE,
        artifacts=arts, skipped=skipped,
        cost_usd=Decimal(str(client.total_cost_usd)), phase="brief")


def _catalog_periods(r) -> tuple[str, ...]:
    """可引用清单要收进哪些期间（公司报告期之外）。**写作方与辩论裁判用同一份。**

    实测（生益科技两次第一阶段）：简报里一致预期 0 条。写作方的提示词
    （`corpus.consensus_prompt`）直接给出 `[[consensus.eps@2026FY]]` 这类占位符，
    正文校验走 `render()` 查账本，一致预期在账本里，引用能通过；辩论裁判拿的却是
    这份清单，而清单只收公司报告期与 `_macro_periods`，没有 2026FY 起的预测年。
    于是裁判判「均不在本轮可用事实清单内」、无据断言成立、回写时把一致预期的
    句子删掉——每次辩论成功就删光（长电辩论失败没回写，反而留下 14 条）。

    **同一个坑第二次（贵州茅台 600519 第二阶段）。** 当时只为 `consensus.*`
    修，没有推广。第二阶段把估值结果写进研报时，`dcf_res.summary()` 直接给出
    `[[valuation.value_per_share@2026-10-03]]` 这类占位符（期间是估值时点），
    而清单收不到它 —— 裁判判「六个占位符均系自行拼造」、无据断言成立、回写
    把估值数字全删掉，研报的估值一节变成「具体数值账本未披露，此处不作字面
    引用」。那句话是假的: `dcf.to_facts` 在撰写之前就把它们 put 进账本了。
    第一阶段不跑估值，所以这个坑一直等到辩论接进第二阶段才被踩出来。

    一般原则: **凡是提示词能递给模型的占位符，其期间都必须在裁判的清单里。**
    下面这张「提示词侧事实族」表每加一个摘要类提示词就要跟着加一条 ——
    漏一条的后果不是报错，是那一族数字在辩论成功后被静默删光。

    - 宏观/利率/β：每个 key 取最新一期（`_macro_periods`）
    - 一致预期：**全部**期间——提示词三个预测年都给了，只收最新一期等于只给
      裁判看一年
    - 估值：全部期间（实际只有一个估值时点）
    - 行情：市值所在的报价日
    """
    # 提示词侧事实族：由摘要类提示词（corpus.consensus_prompt、
    # dcf_res.summary()）直接递给模型的占位符，其期间清单里必须有。
    PROMPT_SIDE = ("consensus.", "consensus_check.", "valuation.", "hist.")
    extra = sorted({per for key, per in r.ledger._facts          # noqa: SLF001
                    if key.startswith(PROMPT_SIDE)})
    spot = next((f.period for f in (r.quotes.facts if r.quotes else [])
                 if f.key == "market_cap"), None)
    return _macro_periods(r) + tuple(extra) + ((spot,) if spot else ())


# 判断项产出后登记的产物名——`_propose_assumptions` 写成功才登记，
# 因此它就是"判断项到底写出来没有"唯一可信的信号。
ASSUMPTIONS_ART = "DCF 判断项（待核实）"


def _review_stage(arts: dict):
    """按**实际产物**定状态与指引，不按预期路径。

    实测现场（600584 --analyse，18:08）：额度用尽 → 简报没写成 → 判断项
    根本没产出，目录里只有 dashboard/model/state 三个文件。而这里当时
    无条件 `stage = AWAITING_REVIEW`，于是终端照样打出「分析完成，DCF
    判断项待人工核实。核实 out/600584/assumptions.md」以及「下一步：
    1. 核实 …/assumptions.md　3. 确认后 --value」——那个文件不存在，
    第 3 步照做只会拿模板默认值（三档同值）去建模。

    `research.next_actions` 的文档自己写着「给一条跑不通的命令比不给
    指引更糟…过时的指引是会主动误导人的那种错」，指向一个不存在的文件
    同样如此。判断项没写出来时正确的状态是 `NOT_APPLICABLE`，它给的
    指引正是「重跑第一阶段即可」——额度用尽要的就是这句。

    与「占位符有没有被替换」「批准的数有没有进工作簿」同一类：
    **只按预期路径下结论，不查结果。**
    """
    if ASSUMPTIONS_ART in arts:
        return Stage.AWAITING_ASSUME_REVIEW, (
            "分析完成，DCF 判断项待人工核实。核实 "
            f"{arts[ASSUMPTIONS_ART]}（需改数值就改 {ASSUMPTIONS_JSON}），"
            "确认后运行第二阶段建模")
    return Stage.INCOMPLETE, (
        "本轮未产出 DCF 判断项（原因见上方未生成清单）——"
        "确定性层的产物（看板、工作簿、事实账本）仍然可用，"
        "但估值尚无从谈起")


def _judged_labels(cal: dict) -> list[str]:
    """第③步只判断前五年（opex_judg.JUDGED_YEARS）；其后是过渡期，由工作簿公式按规则收敛。"""
    from ir_agent.opex_judg import JUDGED_YEARS

    return list((cal.get("periods") or {}).get("proj") or [])[:JUDGED_YEARS]


def _require_opex(a, path) -> None:
    """第④步：判断项里必须有费用率与稳态值（2026-11-16 起）。旧文件或没填的，明确停下 —— 不悄悄用
    近 3 年均值顶替（PLTR：那正是营业利润率从 31.6% 退回 19% 的原因）。"""
    if not getattr(a, "market", ""):
        raise SystemExit(f"{path} 是旧格式的判断项（没有费用率与稳态值）—— 请重跑第③步"
                         "（--assume），由 AI 补填费用率三档与稳态值、经审核后再签门③。")
    if not a.opex_rows or not a.steady_rows:
        raise SystemExit(f"{path} 里没有费用率或稳态值 —— 请重跑第③步（--assume）补填，"
                         "或按 assumptions.md 的格式在 assumptions.json 里补上 opex_rows / steady_rows。")


def _year1_note(a, ledger, as_of, anchor) -> str:
    """阶段④ 的首年说明：**先从账本重填基期，再合成**（2026-12-15）。ADBE-1213：此前直接用
    assumptions.json 里阶段③ 存下的旧基期（体验收入 5,864,000,000 美元，没换成百万美元）合成，
    研报写出「读回的首年营收增速 −100%」—— 模型用的是重填后的值，说明却按旧值算。重填只动
    数据线索在账本里取得到、单位换算得了的因子（不看来源字段）；check() 里还会再填一次，结果不变。"""
    from ir_agent import assume
    if a._m() is not None:
        assume._fill_from_ledger(a, ledger, as_of)
    return assume.year1_override_note(a, anchor)


def _refill_notes(a, ledger, as_of) -> list[str]:
    """阶段④ 按现行规则从账本重填基期，并说清对旧文件的影响（推迟次要 #2）：换算规则升级后，已签名
    旧文件里来源为「账本」的基期会被改掉（百分点类变 100 倍），或代码不再自动填、沿用旧值；AI 或人工
    填的基期，在账本取得到值时也会被覆盖（终审 I2，用户 2026-12-15 定补上）—— 都写进产物清单，不悄悄改。"""
    from ir_agent import assume
    m = a._m()
    if m is None:
        return []
    others = {k: v.value for k, v in a.base_values.items() if v.source != "账本"}
    before = {k: v.value for k, v in a.base_values.items() if v.source == "账本"}
    assume._fill_from_ledger(a, ledger, as_of)
    out: list[str] = []
    for f in m.needs_base():
        if f.short in others:
            bv = a.base_values[f.short]
            if bv.source == "账本" and bv.value != others[f.short]:
                out.append(f"判断项基期「{f.short}」原为 AI 或人工填写的 {others[f.short]}，已被账本值 "
                           f"{bv.value}（{f.unit}）覆盖 —— 数据线索在账本里取得到，代码按账本填，请核对")
            continue
        if f.short not in before:
            continue
        old, new = before[f.short], a.base_values[f.short].value
        lb = assume.ledger_base(f, ledger, as_of)
        if lb.value is None:                       # 按原因区分措辞（2026-12-18 E）
            if lb.reason == assume.LB_MISSING:
                out.append(f"判断项基期「{f.short}」本次账本取不到，沿用旧文件的值 {old}，请核对")
            else:
                out.append(f"判断项基期「{f.short}」沿用旧文件的值 {old}（代码现已不自动填：{lb.reason}），请核对")
        elif new != old:
            if lb.raw is not None and old == lb.raw:   # 旧文件存的是账本原值：规则升级（换算）造成的变化
                out.append(f"判断项基期「{f.short}」按现行换算规则重填：{old} → {new}（{f.unit}）")
            else:                                      # 既不是原值也不是现值：人在门③ 改过
                out.append(f"判断项基期「{f.short}」人改过的值 {old} 被账本值 {new}（{f.unit}）覆盖 —— "
                           "来源为账本的基期由代码每次重填，要改就改该因子的单位或数据线索")
    return out


def _stop_if_uncomputable(facts) -> None:
    """第二阶段唯一会停下的情况：批准的判断项**算不下去**（缺年份、缺基期、重复
    行、公式算不动 —— 多半是人手改坏了 JSON），或水平模式第 0 年与报表差出数量级
    （2026-12-14 用户定：第 0 年是历史，差出 50% / 10pp 是计算错误，签了名也停）。内容上的问题（三档、单调、依据、
    平衡点）不再拦人批准过的判断项（子项目三）。"""
    if facts.blocking:
        raise SystemExit("批准的判断项算不下去，无法建模：\n"
                         + "\n".join(f"  - {x}" for x in facts.blocking)
                         + "\n改 out 目录下 assumptions.json 后重新运行 --value --approved-by："
                           "来源为账本的基期由代码每次重填，要改就改该因子的单位或数据线索；"
                           "AI 来源的基期和常量可以直接改。")


def _human_edit_lines(edits: list[str]) -> list[str]:
    """门③ 签名前人改过的格子：中性的改动记录。签名即确认，不标「未经审核」（用户 2026-11-20）。"""
    return [f"判断项经人工调整：{x}（签名确认）" for x in edits]


def _assumption_caveats(a, anchor_note: str = "", *, anchor_doubt: str = "",
                        anchor_rule: str = "") -> tuple[str, str]:
    """判断项的软处要跟着交付物走：(进提示词的一句话, 追加进 report.md 的附录)。

    两件事，分别说：

    - **依据未能逐字核验**：因子依据从「核验不过就驳回」改成「标注后
      放行」（用户明确决定的取舍）之后留下的代价。
    - **取值本身是估计**：模型自己在理由里写明「无数据（估计）」的因子。
      600584 实跑里这是 **8 个因子全中**——而第一版声明只写了未核验，
      读者会以为问题仅仅是"出处是转述"，真相更重：这些数字本身就没有
      数据支撑。后者比前者更该被看见。
    - **第 2 年起毛利率的基期被换过**（I3，final-fix-D 终审）：`a.margin_bases`
      非空说明因子分解 + 锚定开启，加法链第 2 年起的基期从年报基期换成
      了锚定后的首年水平。这与上面「首年被锚定覆盖」（`anchor_note`）
      是两件不同的事——即便首年批准值恰好等于生效值（`anchor_note` 为
      空），第 2 年起的基期替换依然可能发生，不能指望其中一个把另一个
      带出来。不说这件事，读者会拿「年报基期 + 累计 pp」去手算复现清单
      上的毛利率，怎么都对不上，却查不到原因。

    三者都只到 `assumptions.md` 与终端是不够的——对外传阅的是
    `report.md`。本仓库自己的标准（`AuditResult.with_sources` 的文档）：
    算出来了不交付，等于没兑现。

    两个出口分开给，因为约束不同：

    - **进提示词的那句不能带数字。** 研报正文的每个数字都必须写成占位符，
      模型照抄一句「8 个」会被裸数字审计判掉——等于自己给自己埋雷。
      所以只讲事实、不讲数量，具体几项去看 assumptions.md。
    - **附录在 `audit()` 之后追加**（与数据来源附录同一处待遇：代码写的，
      不是模型写的），因此可以带准确条数与具体是哪些因子哪些年份。
    """
    from ir_agent import assume

    unverified = assume.unverified_labels(a)
    estimated = assume.estimated_labels(a)
    rebased = a.margin_rebased()
    anchored = getattr(a, "anchor_y1", None) is not None
    from ir_agent import backtest
    tested = (backtest.summary(a.residuals, a.model)
              if getattr(a, "residuals", None) and getattr(a, "model", None) is not None else "")
    if (not unverified and not estimated and not anchor_note and not rebased
            and not anchored and not anchor_doubt and not tested and not getattr(a, "disclosed", None)
            and not getattr(a, "handoff", None) and not getattr(a, "moat", None)):
        return "", ""

    says: list[str] = []
    # 锚定影响最大，先说：首年批准值整个没进模型，研报正文却一直按它讲。
    if anchor_note:
        says.append("**首个预测年由已披露中期锚定**，批准清单上该年的营收增速"
                    "与毛利率不进模型，估值用的是按中期实际反推的全年值")
    # 需如实说明、但**不是弱项**的事实（spec 2026-11-17）：锚定首年是已公布季度的实际加外推，
    # 基期平移是计算方式。生益验收时它们和「未核验 / 估计」并在一句「不要写得同等确定」里，
    # 撰写者写成「首年取值来自锚定而非独立出处，确定性弱」。
    info: list[str] = []
    if anchored:
        from ir_agent import assume as _A
        # 规则说明带数字（一次性项目的毛利率），不能进提示词：有规则时只说外推方式，数字在附录
        _how = ("其余季度按最近一季同比逐季打折外推，去年同季有一次性项目时营业成本改按本年已公布季度毛利率外推"
                if "一次性项目" in anchor_rule else "其余季度按最近一季同比逐季打折外推")
        info.append(f"**首年取锚定值**：已公布季度用实际、{_how}的全年数，"
                    "是数据而不是判断"
                    + ("，首年各因子的取值是对它的拆解" if _A.has_model(a) else ""))
    if rebased:
        # I3：这句不能带阿拉伯数字（进提示词，会被裸数字审计判掉）——
        # 「第二年」用汉字数字，不写成「第 2 年」。具体数字在
        # assumptions.md 与下面的 body 附录里给。
        info.append("**从第二年起，毛利率的合成基期已从年报基期改为"
                    "锚定后的首年水平**，不能用年报基期加累计变化手算复现")
    if unverified:
        says.append("部分 DCF 估值假设的依据**未能逐字核验**——出处是转述"
                    "而非原文引用")
    if estimated:
        says.append("部分驱动因子**没有任何数据支撑、取值是估计**（该因子"
                    "在公开渠道本就无口径数据），依据列里的东西只是方向性"
                    "参照，不是这个取值的证据")
    if tested:
        says.append("部分驱动因子**未经历史检验**（没有可用的历史数据，公式没能套回过去几年核对）")
    if anchor_doubt:                         # 终审修复：须在组装提示词之前，否则只进附录、正文照常笃定
        says.append("首年锚定毛利率**超出已公布与可比季度的范围**，估值一节须写明首年数字待核对")
    parts: list[str] = []
    if says:
        parts.append("**注意：以下关于估值假设的保留必须写进估值一节**（具体"
                     "条目见待核实清单 assumptions.md 上的逐行标注）："
                     + "；".join(says)
                     + "。不要把它们写得与有确凿出处的估值假设同等确定。")
    if info:
        parts.append("**估值一节还需如实说明**：" + "；".join(info) + "。")
    if (known := getattr(a, "disclosed", None)):     # 对照表在附录；正文只交代口径，不带数字（第二批第 2 项）
        parts.append("**公司已公布事项与假设的逐条对照列在附录**：指引只作对照，不能写成估值依据"
                     + ("；这次没有取到，正文不要写成公司没有公布" if known.get("status") == "failed" else "") + "。")
    if (handed := getattr(a, "handoff", None)):
        parts.append("**前面各节的结论怎样进估值，逐条列在附录**：没有采用的结论，估值一节不能写成已经计入。")
    if getattr(a, "moat", None) and a.moat_hints:
        parts.append("**护城河与长期假设对照有疑点，列在附录**：估值一节要交代长期超额回报、稳态利润率凭什么成立。")
    prompt_line = "".join(parts)

    body: list[str] = ["", "---", "", "## ⚠ 估值假设依据核验", ""]
    if handed:
        from ir_agent import handoff as H
        body += H.lines(handed, a.handoff_rows) + [""]
    if getattr(a, "moat", None):
        from ir_agent import moat_evidence as ME
        body += ME.lines(a.moat, a.moat_hints) + [""]
    if known:
        from ir_agent import disclosed as DI
        body += DI.lines(known, a.disclosed_rows) + [""]
    if anchor_doubt:
        body += [f"**锚定疑点：{anchor_doubt}。**", ""]
        # 规则只在疑点旁单独给：有 anchor_note 时那句里已带规则；只有规则、别无可说时不留 ⚠ 附录
        if anchor_rule and not anchor_note:
            body += [f"首年锚定规则（本次）：{anchor_rule}。", ""]
    if anchor_note:
        body += [f"**{anchor_note}**", "",
                 "季度估算的明细（去年各季、本年已公布各季、最近一季同比）见工作簿"
                 "「1_假设」第三小节。", ""]
    if rebased:
        body += ["**第 2 年起毛利率的加法链基期已改为锚定后的首年水平**"
                 "（不是年报基期），因此合成结果无法用「年报基期 + 累计 pp」"
                 "手算复现——这是刻意的处理（保留模型判断的逐年变化，起点换成"
                 "按季度估算的首年水平），不是取值出错。", ""]
    if estimated:
        body += [f"本报告估值所用的驱动因子中，有 {len(estimated)} 个**取值"
                 "没有任何数据支撑、是估计**（模型在待核实清单的「理由」列"
                 "已逐条写明该因子无公开口径数据）：",
                 "", "、".join(estimated), ""]
    if tested:
        body += [f"历史回算：{tested}。回算过的也只说明公式与口径对得上，不说明预测得准。", ""]
    if unverified:
        body += [f"另有 {len(unverified)} 项估值假设的依据**未能在来源里逐字"
                 "核验**（已在 assumptions.md 上逐行标注，人工批准时可见）：",
                 "", "、".join(unverified), ""]
    # 这段讲的是转述与估计，只剩锚定时对不上号，不能照印。
    if unverified or estimated:
        body += ["这是一次有意的取舍：因子分解的依据允许转述、允许在确实没有"
                 "数据时给出估计，换来分解能真正跑通；代价是上述条目无法被逐字"
                 "反查。请据此调整对相应估值假设的信任度——它们未必错，但没有"
                 "原文或数据替它们背书。", ""]
    if len(body) <= 6:                       # 只有标题（只剩首年锚定这条说明）：附录不留空节
        return prompt_line, ""
    return prompt_line, "\n".join(body)


def _report_stage(stage, arts: dict):
    """完整研报没写出来就不算「已建模完成」。

    第二阶段的同一个洞：`run_valuation` 建模成功就把 stage 设成 VALUED，
    而完整研报是**之后**才写的——`_write_full_report` 撞上额度上限时返回
    None、原因进 skipped，stage 却仍是 VALUED，于是 `complete` 为真、
    `next_actions` 返回空列表，等于告诉人「全做完了，没有待办」，而
    report.md 根本不存在。与第一阶段那次是同一类：只按预期路径下结论，
    不查结果。

    只降 VALUED 这一档：验算未通过本来就是 AWAITING_REVIEW，不该顺手
    改掉它自己的语义。
    """
    if stage is Stage.VALUED and "完整研报" not in arts:
        return Stage.INCOMPLETE
    return stage


def _audit_note(what: str, res) -> str:
    """审计发现的问题要作为非致命说明返回，供 `skipped` 用。

    **写进文件附录不等于交付了。** 两次实测都栽在这条上：600584 那次
    整段估值漏成未替换的占位符，是人读 report.md 才发现的；第二阶段那
    份研报的附录如实写了「以下引用缺少原始接口快照，无法完整回查：
    em_macro×7、eastmoney_report×13」（`audit.ok` 因此是 False），而终端
    产物清单一个字没提。终端才是读者第一眼看到的地方——降级原因、估值
    健全性告警、依据未逐字核验都往那里报，唯独审计自己发现的问题没有。

    三类一条都不吞：占位符没被替换（读者那一段根本没有数字）、引用缺
    快照（数字在，但反查不到原始接口响应）、裸数字（数字没经过账本）。
    来源名去重后再列——原始列表按脚注逐条追加，em_macro 重复 7 次，
    照抄只会刷屏；读者要知道的是哪几个来源、总共多少条。
    """
    parts: list[str] = []
    if res.unrendered:
        parts.append(f"{len(res.unrendered)} 个未替换的占位符（正文里仍是"
                     "原样的占位符，读者看不到真实数字）："
                     + "、".join(res.unrendered[:6]))
    if res.missing_snapshots:
        seen: list[str] = []
        for x in res.missing_snapshots:
            if x not in seen:
                seen.append(x)
        parts.append(f"{len(res.missing_snapshots)} 条引用缺少原始接口快照"
                     "（数字在，但反查不到当时的接口响应），来源："
                     + "、".join(seen[:6]))
    if res.bare_numbers:
        parts.append(f"{len(res.bare_numbers)} 个未经账本的裸数字："
                     + "、".join(res.bare_numbers[:6]))
    if not parts:
        return ""
    # 前缀固定以「审计未通过」开头——`research._mark` 按前缀给标记，
    # 把 what 放在前面会让它落到默认的「未生成」上，而研报其实生成了。
    return f"审计未通过（{what}）：" + "；".join(parts)


def _source_name(sid: str) -> str:
    """source_id → 来源名。快照库给的 id 形如 `{source}_{%Y%m%d%H%M%S}_{12位摘要}`
    （`SnapshotStore.save`）；不存快照的来源直接用来源名（em_macro）。"""
    return re.sub(r"_\d{14}_[0-9a-f]{12}$", "", sid.split("#")[0])


def _snapshot_gaps(r) -> list[tuple[str, int]]:
    """门①：账本里缺原始接口快照的事实，按来源汇总条数。

    **按实际查到的，不按写死的名单。** 此前按 `manifest.KNOWN_GAPS` 的两个
    来源名数前缀；生益科技第二次调用的审计报了 em_rates —— 名单里没有它，门①
    的清单于是漏了一个来源。判据与 `audit.py` 同一条：非 COMPUTED 的事实逐个
    `store.load(source_id)`，同一 source_id 只查一次。`KNOWN_GAPS` 降为「为什么
    缺」的说明表（`manifest.render` 里查不到说明的用默认措辞）。

    **`_facts` 的值是 `list[Fact]`，不是单条 Fact**（`ledger.py`）——按 bucket
    再展开，Task 6 实跑时在同形的 `manifest.collect_rows` 上踩到过。
    """
    from collections import Counter

    from ir_agent.ledger import Method

    store, led = getattr(r, "store", None), getattr(r, "ledger", None)
    if store is None or led is None:
        return []
    have: dict[str, bool] = {}
    c: Counter = Counter()
    for bucket in led._facts.values():                      # noqa: SLF001
        for f in bucket:
            if f.method is Method.COMPUTED:
                continue
            if f.source_id not in have:
                try:
                    store.load(f.source_id)
                    have[f.source_id] = True
                except KeyError:
                    have[f.source_id] = False
            if not have[f.source_id]:
                c[_source_name(f.source_id)] += 1
    return sorted(c.items())


def _missing_snapshot_notes(res) -> list:
    """门②：简报里缺原始接口快照的那些引用，逐条（同一 key@期间@来源只列一次）。

    快照有没有只取决于 source_id（`audit.py` 逐条 `store.load(n.source_id)`、
    跳过 COMPUTED），所以拿审计给出的缺失集合回头筛脚注就是精确的 —— 不改
    `audit.py`，第二阶段不受影响。
    """
    from ir_agent.ledger import Method

    miss = set(getattr(res, "missing_snapshots", None) or ())
    out, seen = [], set()
    for n in getattr(res, "footnotes", None) or ():
        ident = (n.key, n.period, n.source_id)
        if (n.method != Method.COMPUTED.value and n.source_id in miss
                and ident not in seen):
            seen.add(ident)
            out.append(n)
    return out


def _display_title(r) -> str:
    """阅读版与看板的标题：公司名 + 代码；公司名只用本轮已取到的，不为它联网。"""
    code = getattr(r, "code", "") or ""
    name = ""
    try:
        if (sid := (getattr(r, "sec_meta", None) or {}).get("submissions_sid")):
            name = r.store.load(sid).payload.get("name") or ""
        else:
            name = r.peer_set.target_name or ""
    except Exception:                                       # noqa: BLE001
        name = ""
    return " ".join(x for x in (name, code) if x)


def _readable_views(r, out: Path, md: dict, arts: dict, skipped: list | None = None, *,
                    keep_better: bool = False) -> dict:
    """写本目录已有产物的只读阅读版（`readable`，用户 2026-11-22 选方案 A），返回 `build_dashboard` 的参数：
    `context`（上下文副本，占位符换成账本数值）、`views`（阅读版正文与脚注）、`company`。**原 `md` 不动** —— 它进 state.json 与后续撰写提示词，那里要的是占位符。
    每次生成看板都重写，人改过源文件后下一次调用即刷新。"""
    from ir_agent import readable

    title, views, context = _display_title(r), {}, dict(md or {})
    skipped = skipped if skipped is not None else []
    # 阅读版是给人看的附带产物：出不来只记说明，**不能让已经花了钱的这一步崩掉**（终审 C1）
    try:
        ids = _id_kw(r)                                     # 稿子里的资料编号渲染回标题（spec 2026-12-06）
        views = readable.render_views(out, r.ledger, r.as_of, title=title, notes=skipped, **ids)
        keep = _worse_than_existing(out, views, skipped) if keep_better else frozenset()
        for f in readable.write_readables(out, r.ledger, r.as_of, views=views, keep=keep):
            arts[f"{readable.LABELS[f.name[:-len(readable.SUFFIX)]]}（阅读版）"] = str(f)
        context = {k: readable.render_inline(v, r.ledger, r.as_of, **ids) if isinstance(v, str) else v
                   for k, v in context.items()}
    except Exception as e:                                  # noqa: BLE001
        skipped.append(f"阅读版未生成（{e.__class__.__name__}: {str(e)[:120]}）")
    return dict(context=context, views=views, company=title)


def _worse_than_existing(out: Path, views: dict, notes: list) -> frozenset[str]:
    """哪些阅读版这次排出来不如已有的、该留着：新缺的**全是估值事实**（重出时没有建模），且源文件没在那之后改过。
    其余情形一律重写 —— 人改过的稿不能还挂着旧阅读版（复核 R2）。"""
    from ir_agent import readable

    rx = re.compile(r"\[\[(?:[^:\]]+:)?([\w.\-]+)@[^\]]+\]\]" + re.escape(readable._MISSING))
    src = {stem: out / name for stem, name, _l, _b in readable.VIEWS}
    got = set()
    for stem, (body, _foot) in views.items():
        dst, lack = out / f"{stem}{readable.SUFFIX}", rx.findall(body)
        if not (lack and dst.exists() and src[stem].stat().st_mtime <= dst.stat().st_mtime):
            continue
        if all(k.startswith(("valuation.", "rel", "beta")) for k in lack) \
                and readable._MISSING not in dst.read_text(encoding="utf-8"):
            got.add(stem)
            notes.append(f"{stem}{readable.SUFFIX} 保留原样：这次没有建模，估值事实取不到")
    return frozenset(got)


def _safe_dashboard(r, out: Path, arts: dict, skipped: list, **kw) -> None:
    """看板失败只记说明，不中断阶段。"""
    try:
        build_dashboard(r, path=out / "dashboard.html", **kw)
        arts["看板"] = str(out / "dashboard.html")
    except Exception as e:                                  # noqa: BLE001
        old = "；目录里的 dashboard.html 是上一次的" if (out / "dashboard.html").exists() else ""
        skipped.append(f"看板未生成（{e.__class__.__name__}: {str(e)[:120]}）{old}")


def _write_dashboard(r, out: Path, md: dict, code: str, arts: dict, skipped: list | None = None) -> None:
    """看板与工作簿。**第①②两次调用各生成一次**（spec ④）。

    它们不调模型、成本近零。门① 核来源的人需要一个交叉核对的入口；第②次
    再生成一遍是为了把「因子数据」那一节补进看板。此前它们在 `run_analysis`
    末尾生成 —— 拆函数时若没人接着做，它们会无声消失：没有任何测试断言
    这两个文件，全量绿不代表它们还在。
    """
    skipped = skipped if skipped is not None else []
    _safe_dashboard(r, out, arts, skipped, **_readable_views(r, out, md, arts, skipped))
    build_workbook(r.ledger, code=code, period=r.period, as_of=r.as_of,
                   path=out / "model.xlsx", verdicts=r.verdicts)
    arts["工作簿"] = str(out / "model.xlsx")


def _audit_from_md(text: str, store=None):
    """落盘的简报 → 看板正文用的审计结果：正文取文末「数据来源」之前，脚注从那张表读回。
    缺快照与没落地的占位符重新核对；裸数字没有原稿核不了，记 `partial`。"""
    from ir_agent.audit import _LEFTOVER, AuditResult
    from ir_agent.citation import Footnote
    from ir_agent.ledger import Method

    body, sep, tail = text.rpartition("\n---\n\n## 数据来源\n")
    if not sep:
        body, sep, tail = text.rpartition("\n## 数据来源\n")
    if sep and "| 数值 | 字段@期间 |" not in tail:            # 正文自己的一节，不是附录
        sep = ""
    if not sep:
        body = text
    notes, missing = [], []
    for ln in tail.split("\n") if sep else []:
        c = [x.strip() for x in ln.strip().strip("|").split("|")]
        if len(c) == 5 and "@" in c[1]:
            key, _, per = c[1].partition("@")
            try:
                notes.append(Footnote(len(notes) + 1, key, per, c[2], date.fromisoformat(c[3]), c[4], display=c[0]))
            except ValueError:
                continue
            if c[4] != Method.COMPUTED.value and store is not None:
                try:
                    store.load(c[2])
                except Exception:                           # noqa: BLE001
                    missing.append(c[2])
    return AuditResult(rendered=body.rstrip(), footnotes=notes, missing_snapshots=missing,
                       unrendered=list(dict.fromkeys(_LEFTOVER.findall(body))), partial=True)


def run_views(code: str, r, as_of: date, out_dir: str | Path, *, snapshot_dir: str | Path = "snapshots",
              notes: list[str] | None = None) -> list[Path]:
    """不调模型，重新生成阅读版与看板（spec 2026-11-25-readable-layout §4.7）。不写 `state.json`。

    已出研报的目录只更新阅读版：那份看板含估值卡片，不重跑建模就重出不了，不拿缺估值的盖掉它。"""
    out = Path(out_dir)
    notes = notes if notes is not None else []
    md, _pr = _restore_state(out)
    r.peer_file = out / PEER_FILE
    notes += _analyse_facts(code, r, as_of, snapshot_dir)[2]
    notes += _restore_corpus(r, out, md, sections=False)
    arts: dict[str, str] = {}
    kw = _readable_views(r, out, md, arts, notes, keep_better=True)
    done = [Path(p) for p in arts.values()]
    if (out / REPORT).exists() or any(out.glob("*_DCF_*.xlsx")):
        notes.append("已建过估值模型：看板含估值卡片与验算警示，不重出（要更新看板请重跑 --value）")
        return done
    if (out / BRIEF).exists():
        r.audit = _audit_from_md((out / BRIEF).read_text(encoding="utf-8"), r.store)
    _safe_dashboard(r, out, arts, notes, **kw)
    return [*done, *([Path(arts["看板"])] if "看板" in arts else [])]


@run_inputs.recorded("analyse")
def run_analyse(code: str, r, as_of: date, out_dir: str | Path, *,
                model: str | None = None,
                snapshot_dir: str | Path = "snapshots") -> ResearchOutcome:
    """第一阶段之一：定量采集 → 语料库入库 → 定性分析 → 门① 来源清单。

    **这一次调用不预研、不辩论、不撰写。** 它的交付物是 `sources.md`：人在
    门① 逐条核验资料的出处与本地文件，签名之后才进入第②次调用。
    """
    from ir_agent.sources.manifest import collect_rows, missing_files, render

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    arts: dict[str, str] = {}
    skipped: list[str] = []

    # 可比公司归类是事实层里唯一要问模型的一处：入口只在这一步挂上，后面各步重建事实时读回存下的归类
    peer_client = _client_for(out, "peers", role="peers", model=model, retries=1)
    r.ask_peers, r.peer_file = peer_client, out / PEER_FILE
    md, pr, facts_skipped = _analyse_facts(code, r, as_of, snapshot_dir)
    skipped += facts_skipped

    # ── 语料库入库 ──────────────────────────────────────────────
    # 开放网络要联网工具 —— 不开的话不会报错，只会安静地什么都搜不到，比
    # 直接失败更容易被忽略。`industry` 走确定性查表（`_industry_path`）：
    # 预研已挪到辩论① 之后，旧写法 `meth.industry` 在这里会恒为空。
    # 开放网络采集挪到各定性模块开工前（spec 2026-11-21-staged-collection）：这里只建联网客户端
    research_client = _client_for(out, "analyse-web", role="collect", model=model, tools=["WebSearch", "WebFetch"])
    refill_client = _refill_client(out, "analyse-web", model)
    # 公告入库**不需要 client**：挑选是确定性的标题分类（`announce.
    # is_substantive`），因子定向挪到消费端由 `gaps._match_announce` 做。
    skipped += _load_announce(code, r, as_of, out, md)
    _refresh_external_md(r, md)

    stops: list[str] = []
    statuses: list[dict] = []
    qual_client = _analyse_qualitative(code, r, as_of, model, md, pr, skipped,
                                       out=out, stops=stops, statuses=statuses,
                                       research_client=research_client, refill_client=refill_client)
    cost = Decimal(str(research_client.total_cost_usd + qual_client.total_cost_usd + getattr(r, "reading_cost", 0) + getattr(peer_client, "total_cost_usd", 0)
                       + (refill_client.total_cost_usd if refill_client is not None else 0)))
    for st in statuses:
        if st["state"] == HUMAN_SIGNED:
            skipped.append(f"定性分析经人工修改：{st['label']}（签名确认）")
        if st.get("note"):
            skipped.append(f"定性分析沿用：{st['label']} {st['note']}")
        if st["state"] == DISPUTED:
            skipped.append(f"定性分析有待人工裁决条目：{st['label']} {len(st['disputes'])} 条"
                           f"（见 争议记录_{st['label']}.md；门① 签名前要处理）")
    unreviewed: list[str] = []         # 人改过的定性模块签名即确认，不再带到研报里标注
    if stops:
        # **任一定性模块审核没通过 → 第一次调用停下交人工**（子项目四决定 9）：
        # 三个模块都已跑完（通过的已落盘，重跑沿用）；不写来源清单、不进门①。
        # 上一轮（或改动前的版本）留下的来源清单一并删掉，免得 `--brief` 拿旧清单绕过这次停下。
        for stale in (SOURCES_MD, SOURCES_JSON):
            (out / stale).unlink(missing_ok=True)
        skipped += stops
        _save_state(out, code, r, as_of, md, pr, qual_unreviewed=unreviewed)
        return ResearchOutcome(
            code=code, period=r.period, as_of=as_of, stage=Stage.INCOMPLETE,
            artifacts=arts, skipped=skipped, cost_usd=cost, phase="analyse",
            route_reason="定性分析审核没通过，第一次调用停下（原因见上方清单）")

    # ── 门①：来源清单 ───────────────────────────────────────────
    # `peers` 不在 `r` 上 —— `peer_set(code)` 的结果是 `_load_industry` 的
    # 局部变量，从未挂到 r。写成 `getattr(r, "peers", ())` 会恒取到空元组，
    # 门① 的同业样本名单就永远是空的，而 spec 要的正是让人看见「牧原 11 家
    # vs 生益 46 家」这个代表性差异。用 `_build_evidence` 已经在用的那条路。
    annual_url = getattr(r, "annual_url", "") or ""
    rows = collect_rows(
        r.ledger, corpus=getattr(r, "corpus", None), pdf_dir=out / "pdf",
        peers=_peer_names(code),
        annual=(annual_url, (_annual_cache_dir() / annual_url.rsplit("/", 1)[-1])
                if annual_url else None))
    from ir_agent.numcheck import strip_number_tags          # 人读：数字标签无条件去掉（spec 2026-12-07）
    (out / SOURCES_MD).write_text(strip_number_tags(
        render(rows, _snapshot_gaps(r)) + _qual_section(statuses, r=r)),
        encoding="utf-8")
    (out / SOURCES_JSON).write_text(
        json.dumps({"rows": [vars(x) for x in rows], "verified_by": ""},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    arts["资料来源清单"] = str(out / SOURCES_MD)
    for bad in missing_files(rows):
        skipped.append(f"来源清单：{bad}")

    _write_dashboard(r, out, md, code, arts, skipped)
    skipped += _media_tier_note(getattr(r, "corpus", None))
    _save_state(out, code, r, as_of, md, pr, qual_unreviewed=unreviewed)
    return ResearchOutcome(
        code=code, period=r.period, as_of=as_of, stage=Stage.AWAITING_SOURCES,
        artifacts=arts, skipped=skipped, cost_usd=cost, phase="analyse")


def _stance_round(client, out, fname, round_, subjects, ctx, cat, r,
                  as_of, accept_manual, by, skipped, refresh=False, brief="", units=None):
    """跑一轮多空辩论，或读回已有产物 / 人工补写。失败则落盘模板，返回 None。

    **不存在「跳过」**：每份研报的多空输入要么来自模型、要么来自人。

    **已有产物算数（spec ③）**：与 `drivers.md` 同一条规矩 —— 文件在就读回，
    不再重抽。两条理由：门② 打回来重跑一次 `--brief`，重抽就是 6 次模型
    调用全做一遍；而人若手改过 `stance_b.json` 的某个三元组，重抽会把那次
    修改悄悄冲掉，正是 `drivers.md` 当初要堵的洞。要重抽给 `--refresh-stance`。
    """
    from ir_agent import provenance, stance

    path = out / fname
    low = round_.lower()
    if path.exists() and not refresh:
        try:
            if accept_manual:
                res = stance.load_manual(path, round_=round_, by=by)
                skipped.append(f"多空辩论{round_}：由 {by} 人工补写")
            else:
                # 模型产出的已有稿。**区间校验照样走** —— 它守的是「平衡点
                # 对两侧可问责」，与这份 JSON 是谁写的、什么时候写的无关；
                # 文件可能被人手改过。
                res = stance.StanceResult.from_json(
                    json.loads(path.read_text(encoding="utf-8")))
                if (probs := stance.check_interval(res.balances)):
                    raise stance.StanceFailed("；".join(probs))
                skipped.append(f"多空辩论{round_}：沿用已有产物"
                               f"（要重抽加 --refresh-stance）")
            # 人补写的、沿用的也核对量级；理由里核不上的数字同样重核（2026-12-13：数字问题只记疑点，读回时不能丢）
            res.doubts = (res.read_doubts                       # 写坏的平衡值（终审 2026-12-15 I2）
                          + stance.unit_doubts(res.balances, units or {})
                          + stance._note_number_problems(
                              res.balances, getattr(r, "corpus", None),
                              cat.render_for_prompt() if cat is not None else "",
                              as_of, units, ledger=r.ledger))
        except (stance.StanceFailed, ValueError, KeyError, TypeError) as e:
            skipped.append(f"多空辩论{round_} 已有产物不可用（{str(e)[:160]}）"
                           f"—— 请修正 {path}，或加 --refresh-stance 重抽")
            return None
        # **`.md` 要按读回的内容重写，`.json` 不动。** 人手改过 JSON 之后，
        # 旁边那份 `.md` 还是上一轮模型的摘要 —— 两个文件说的不是同一件事，
        # 而人读的是 `.md`。`.json` 是人的输入，不该被 `to_json()` 往返一遍
        # （会把人加的未知字段抹掉）。
        (out / f"stance_{low}.md").write_text(_render_ids(r, res.summary()), encoding="utf-8")
        return res

    try:
        res = stance.run_stance(client, round_=round_, subjects=subjects,
                                context=ctx, catalog=cat, ledger=r.ledger,
                                as_of=as_of, corpus=getattr(r, "corpus", None),
                                brief=brief, units=units, annual_tag=_annual_tag(r),
                                sections=provenance.section_texts(getattr(r, "sections", None)))
    except stance.StanceFailed as e:
        _dump_refused(out, getattr(e, "raw", ""), f"stance_{low}_failed_raw.md")
        (out / f"stance_{low}.template.json").write_text(
            json.dumps(stance.template_json(round_, subjects),
                       ensure_ascii=False, indent=2), encoding="utf-8")
        skipped.append(f"多空辩论{round_} 未完成（{str(e)[:160]}）")
        return None
    path.write_text(json.dumps(res.to_json(), ensure_ascii=False, indent=2),
                    encoding="utf-8")
    (out / f"stance_{low}.md").write_text(_render_ids(r, res.summary()), encoding="utf-8")
    return res


_RECORD_HEAD = re.compile(r"^## \[([^\]]+)\] (.*)　#(\S+)\s*$", re.M)


def _factor_dispute_lines(out: Path, factor_data=None) -> list[str]:
    """门② review.md 的「待人工裁决」：**以现在的 factors.json 为准**（人在签名前删掉或改写过标记的，
    不再列），逐条给因子、条目与标记；落在因子说明里的孤儿争议（结论已作废）同样列出并带警示。"""
    try:
        rows = _factor_marks(out)
    except SystemExit as e:            # 读不回：清单不崩，拒签由 run_assume 负责
        return ["## 待人工裁决（因子联网结论）", "", f"- ⚠ {e}", ""]
    if not rows:
        return []
    items: dict[str, tuple[str, str]] = {}          # 锚点 → (类别, 条目)
    rec = out / "争议记录_因子联网结论.md"
    if rec.is_file():
        try:
            for k, it, a in _RECORD_HEAD.findall(rec.read_text(encoding="utf-8")):
                items[a] = (k, it)
        except OSError:
            pass
    for fd in (factor_data or {}).values():
        for d in getattr(fd, "disputes", None) or []:
            items[d.anchor] = (d.kind, d.item)
    labels = {k: getattr(getattr(fd, "factor", None), "label", "") or k
              for k, fd in (factor_data or {}).items()}
    n = sum(len(ms) for *_, ms in rows)
    link = "争议记录_因子联网结论.md"
    lines = [f"## 待人工裁决（因子联网结论）：{n} 条", "",
             f"下列条目经三轮审核与升级仍无定论：结论保留了模型原句并带标记，**不得作为判断项的依据**。"
             f"完整争议记录：[{link}]({link})。处理办法：改写 `factors.json` 里对应的结论，或在 审核裁决.json 里写明理由（标记由代码删），"
             "再签门②（没处理完，签名会被拒绝）。", ""]
    for key, where, text, ms in rows:
        for m in ms:
            anchor = _marker_anchor(m)
            kind, item = items.get(anchor, ("", ""))
            what = f"[{kind}] {item}" if item else "（条目见争议记录）"
            lines.append(f"- **{labels.get(key, key)}**：{what}　`#{anchor}`　{m}")
            lines.append("  - ⚠ 不得作为判断项的依据"
                         + ("（结论行已作废，争议记在因子说明里）" if where == "因子说明" else ""))
            shown = escalation.MARKER_RE.sub("", text).strip()
            lines.append(f"  - {where}：{shown[:200]}")
    lines.append("")
    return lines


def _factor_escalation_lines(out: Path, factor_data=None) -> list[str]:
    """门② review.md：因子联网结论的升级披露 —— 哪些条目是审核者亲改解决、哪些被第二审核者判不成立。
    进程内读 `FactorData.escalation`；跨进程读 `factor_conclusions_loop.json`（Task 12）；
    两边都没有（旧目录）就什么都不写。"""
    records: dict[str, dict] = {}
    f = out / "factor_conclusions_loop.json"
    if f.is_file():
        try:
            for k, v in (json.loads(f.read_text(encoding="utf-8")) or {}).items():
                if isinstance(v, dict) and isinstance(v.get("escalation"), dict) and v["escalation"]:
                    records[k] = v["escalation"]
        except (OSError, ValueError, AttributeError):
            pass
    for k, fd in (factor_data or {}).items():
        if getattr(fd, "escalation", None):
            records[k] = fd.escalation
    lines: list[str] = []
    for key, rec in records.items():
        label = getattr(getattr((factor_data or {}).get(key), "factor", None), "label", "") or key
        body = escalation.disclosure_lines(rec)
        if body:
            lines += [f"## 因子联网结论的升级处理：{label}", ""] + body[2:]
    return lines


def _review_factor_lines(factor_data) -> list[str]:
    """门②：因子联网结论（模型综合，待人工复核）。带 ⚠ 的排最前。

    用户决定 B：门② 一次签名覆盖全部结论，有异议直接改或删 `factors.json`
    里对应条目后再签 —— 所以这里要把文件名说出来。
    """
    from ir_agent.sources.conclusions import Conclusion

    rows = [(fd.factor.label, c) for fd in (factor_data or {}).values()
            for c in fd.findings if isinstance(c, Conclusion)]
    if not rows:
        return []
    rows.sort(key=lambda x: not x[1].flags())               # 稳定排序：⚠ 在前
    lines = [f"## 因子联网结论（模型综合，待人工复核）：{len(rows)} 条", "",
             "结论可以综合多篇文章、可以改写；代码只核对了文章打不打得开、结论里"
             "的数字在引用文章里有没有出处。**有异议的，直接改或删 `factors.json`"
             " 里对应条目后再签门②。**", ""]
    for label, c in rows:
        flags = c.flags()
        lines.append(f"- {'⚠ ' if flags else ''}**{label}**：{c.claim}")
        if flags:
            lines.append(f"  - ⚠ {flags}")
        for a in c.articles:
            st = "" if a.opened else f"（{a.why_not}）"
            lines.append(f"  - 文章{a.no}：[{a.publisher or a.link}]({a.link})"
                         f"　{a.tier.value}　{a.published}{st}")
        if c.marks:
            lines.append("  - 数字出处：" + "　".join(
                f"{m.number} " + ("✓ 文章" + "、".join(m.found_in)
                                  if m.found_in else "⚠ 找不到")
                for m in c.marks))
        if c.dropped:
            lines.append(f"  - 已剔除：{'；'.join(c.dropped)}")
    lines.append("")
    return lines


def _soft_banner(soft) -> str:
    """简报顶部的「未核」提示（2026-12-13）：有代码未核的数字时一行，否则空串。

    **不以 `> ` 开头**：`_sign_header` 靠「正文以 `> ` 开头」判断已签过，横幅若用引用块会把门① 签名挤掉。"""
    return f"⚠ 本稿有 {len(soft)} 处数字未经代码核对，见 review.md\n\n" if soft else ""


def _write_review(out: Path, sa, sb, missing=(), factor_data=None,
                  method=None, r=None, brief_soft=()) -> None:
    """门② 的待核清单：把所有「代码没把握」的东西聚到一处。给了 `r` 时资料编号渲染回标题。"""
    from ir_agent.sources.manifest import KNOWN_GAPS

    lines = ["# 待核清单（门②：请在批准简报结论前过一遍）", ""]
    for name, s in (("多空辩论①", sa), ("多空辩论②", sb)):
        if s is not None and s.unverified:
            lines += [f"## {name}：{len(s.unverified)} 条证据代码核验不过", ""]
            lines += [f"- [{e.side}] {e.subject}：{e.unverified}"
                      for e in s.unverified] + [""]
    if sb is not None and getattr(sb, "doubts", None):
        # 2026-12-13：平衡点理由里核不上的数字不再作废辩论，记疑点；判断项审核者也会看到
        lines += [f"## 多空辩论②：平衡点理由的疑点（{len(sb.doubts)} 条）", ""]
        lines += [f"- {x}" for x in sb.doubts] + [""]
    if brief_soft:
        lines += [f"## 简报：代码未核的数字（{len(brief_soft)} 处）", "",
                  "简报最后一稿仍有裸数字或重复单位，照常出稿；请逐句核对这些数从哪来。", ""]
        lines += [f"- {x}" for x in brief_soft] + [""]
    if method is not None:
        lines += ["## 方法论审核（预研阶段审核者的提醒与待采集）", ""]
        lines += (method or ["提醒、待采集 0 条。"]) + [""]
    lines += _factor_dispute_lines(out, factor_data)
    lines += _factor_escalation_lines(out, factor_data)
    lines += _review_factor_lines(factor_data)
    if missing:
        groups: dict[str, list] = {}
        for n in missing:
            groups.setdefault(_source_name(n.source_id), []).append(n)
        lines += [f"## 简报引用缺原始接口快照：{len(missing)} 条"
                  "（数字在，但反查不到当时的接口响应）", ""]
        for name, ns in groups.items():
            why = KNOWN_GAPS.get(name, "未保留原始接口响应")
            lines += [f"### {name}（{len(ns)} 条）—— {why}", ""]
            lines += [f"- {n.display or '—'}　`{n.key}@{n.period}`"
                      for n in ns] + [""]
    from ir_agent import rulings
    if (ruled := rulings.lines(out)):
        lines += ["## 审核意见的处理记录", ""] + ruled + [""]
    if len(lines) == 2:
        lines.append("本轮没有需要人工复核的标注项。")
    (out / REVIEW_MD).write_text(_render_ids(r, "\n".join(lines)), encoding="utf-8")


def _sign_sources(out: Path, verified_by: str) -> None:
    """把门① 的署名回填进 `sources.json`。

    `run_analyse` 落盘时写的是 `"verified_by": ""` —— 那时还没人核验。署名
    是下一次调用（`--brief --verified-by`）才带进来的，所以回填发生在这里。
    **读不回就跳过、不崩**：清单本身已经在盘上，签名写不进去是个瑕疵，不该
    让整次调用失败。
    """
    f = out / SOURCES_JSON
    if not f.exists() or not verified_by.strip():
        return
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    d["verified_by"] = verified_by.strip()
    f.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")


def _sign_header(path: Path, out: Path) -> None:
    """在产物顶部印出它的上游经谁核过（spec ①B：签名只进第一阶段产物）。

    `brief.md` 产出时门② 还没开，能印的只有门① 的核验人；`assumptions.md`
    产出时门①② 都已签过。签名从 `state.json` 读（`_save_state` 写进去的），
    不另传参数 —— 同一个事实只有一个来源。

    **最终研报的附录不改**：第二阶段一行都不动。已知代价（spec 写明）：
    半年后读最终研报的人，翻不到资料来源与简报结论有没有人核过。
    """
    if not path.exists():
        return
    try:
        st = json.loads((out / STATE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    parts = []
    if (v := st.get("verified_by")):
        parts.append(f"资料来源经 {v} 核验")
    if (v := st.get("reviewed_by")):
        parts.append(f"简报结论经 {v} 审阅")
    if not parts:
        return
    body = path.read_text(encoding="utf-8")
    line = "> " + "；".join(parts) + "\n\n"
    if line.strip() not in body.splitlines()[:3]:        # 上面可能有折现率 / 锚定横幅，不能据此当作已签过
        path.write_text(line + body, encoding="utf-8")


def _balance_context(sb) -> str:
    """辩论② 的结论进简报撰写提示词。结论全文里有不少外部转述的数字（网页、研报），不在账本里 ——
    写明不能照抄，否则撰写者抄进正文会被裸数字审计驳回。"""
    return (f"**多空平衡点**（结论里没有占位符的数字是外部读数，正文不得照抄：改用占位符，或改成不带数字的说法）"
            f"\n\n{sb.summary()}")


@run_inputs.recorded("brief")
def run_brief(code: str, r, as_of: date, out_dir: str | Path,
              verified_by: str, *, model: str | None = None,
              snapshot_dir: str | Path = "snapshots",
              accept_manual: bool = False,
              refresh_stance: bool = False, refresh_factors: bool = False) -> ResearchOutcome:
    """第一阶段之二：辩论① → 方法论预研 → 因子采集 → 辩论② → 撰写简报。

    **五个模型环节逐个立刻落盘。** 实测里这五个各自都失败过；没有中间落盘点
    的话，失败会丢掉已完成的部分。
    """
    # `assume` 必须在这里导入：`full.py` 顶部没有它（全仓库都在函数内导），
    # 下面 `list(assume.DRIVERS)` 不导就是 NameError。
    from ir_agent import assume, materials, stance

    if not verified_by.strip():
        raise SystemExit("必须署名核验人 —— 资料来源要有人核验过才谈得上可用。")

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    arts: dict[str, str] = {}
    skipped: list[str] = []
    from ir_agent import rulings
    todo = _gate1_open(out)                       # 先删掉已写明理由的标记，再看还剩哪些
    left = escalation.unresolved([out / f for f in GATE1_FILES])
    if left or todo:
        raise SystemExit("仍有待人工裁决的条目，处理后再签名：\n"
                         + "\n".join([*(f"- {m}" for m in left), *([todo] if todo else [])])
                         + "\n（见各 争议记录_*.md；改掉原句或写明理由后，标记由代码删，"
                         "再重跑 --analyse（不调模型）刷新门①清单）")
    md, pr = _restore_state(out)
    # 只看门① 的三段：因子数据等后续段里的标记由本次 --brief 重新采集、门② 另行把关（终审 I3）
    stale = [m for d in (md, pr) for k in GATE1_KEYS if isinstance(v := d.get(k), str)
             for m in escalation.MARKER_RE.findall(v)]
    if stale:
        raise SystemExit("已处理标记，请先重跑 --analyse（不调模型）刷新门①清单；"
                         "state.json 里还留着旧的争议条目：\n" + "\n".join(f"- {m}" for m in stale))
    for label in GATE1_LABELS.values():
        rulings.stamp(out, label, verified_by)
    _sign_sources(out, verified_by)

    # **两个 client，不能合成一个。** 预研要联网补方法论、`gaps.collect` 的
    # ④分支要联网找因子数据 —— 不开联网工具不会报错，只会安静地什么都搜
    # 不到。辩论与撰写**不该**开：它们只能用已入库的材料，联网会让引文出处
    # 跑到语料库之外、核验不过。见
    # `test_第一阶段之二的预研与因子采集用的是开了联网工具的client`。
    client = _client_for(out, "brief", model=model)
    research_client = _client_for(out, "brief-web", role="collect", model=model, tools=["WebSearch", "WebFetch"])
    refill_client = _refill_client(out, "brief-web", model)
    # 预研也联网，但它是分析（这家公司该怎么分解），不跟采集一起换便宜模型
    method_client = _client_for(out, "brief-method", model=model, tools=["WebSearch", "WebFetch"])

    md, pr = _restore_state(out)
    r.peer_file = out / PEER_FILE
    _analyse_facts(code, r, as_of, snapshot_dir)      # 重建派生事实，不调模型
    # **读回必须排在 `_build_evidence` 之前**：它把年报正文按调用时刻抄成
    # 字符串，晚了核验面就没有年报。
    skipped += _restore_corpus(r, out, md, sections=True)
    cat = FactCatalog.from_ledger(r.ledger, period=r.period, as_of=as_of,
                                  extra_periods=_catalog_periods(r))
    cat.evidence = _build_evidence(r, code)
    ctx = _with_dispute_note("\n\n".join(f"【{k}】\n{v}" for k, v in md.items() if v))
    cat = long_view.catalog(cat, ctx, period=r.period)      # 前面引用过的往年数补进清单（开关关着时不变）

    def _cost() -> Decimal:
        return Decimal(str(client.total_cost_usd + research_client.total_cost_usd
                           + method_client.total_cost_usd
                           + (refill_client.total_cost_usd if refill_client is not None else 0)))

    # ── 多空辩论①：定方向 ───────────────────────────────────────
    sa = _stance_round(client, out, STANCE_A, "A", list(STANCE_THEMES), ctx,
                       cat, r, as_of, accept_manual, verified_by, skipped,
                       refresh=refresh_stance)
    if sa is None:
        o = _stop_for_manual(code, r, as_of, out, arts, skipped, client,
                             round_="A")
        o.cost_usd = _cost()
        return o
    arts["多空辩论①"] = str(out / "stance_a.md")

    # ── 方法论预研：现在能看到全部证据与多空结论 ────────────────
    # `stance_note=sa.summary()` 是「辩论① 排在预研之前」唯一的兑现处 ——
    # 不传它，辩论① 的结论就到不了预研，流程图上它在那儿而数据流上它不在。
    # 第 0 年 / 第 1 年口径（#4）：方法论撰写与审核、辩论② 同一段
    # 校准一次，年份口径与辩论② 的平衡点年份共用（2026-12-14：原先两处各取一遍报表）
    year_cal = _year_cal(code, r, as_of)
    frame = _year_frame(code, r, as_of, cal=year_cal)
    try:
        meth, merr = _research_methodology(code, r, out, method_client,
                                           judge=client, md=md,
                                           stance_note=sa.summary(), year_frame=frame)
    except MethodologyStop as e:
        o = _stop_for_methodology(code, r, as_of, out, arts, skipped, client,
                                  str(e), disputed=getattr(e, "disputed", False))
        o.cost_usd = _cost()
        return o
    if merr:
        skipped.append(merr)
    if meth is not None:
        arts["驱动因子分解"] = str(out / DRIVERS_MD)
        cat = long_view.catalog(cat, str(meth.model), period=r.period)
    _write_backtest(out, r, as_of, meth)

    # ── 因子定向采集 ───────────────────────────────────────────
    # 本轮重新采集：上一轮的因子审核记录与争议记录一律先清掉（采集抛异常、没有分解式也清），
    # `_write_factor_records` 只在本轮有内容时再写（终审 I1(c)）
    (out / "factor_conclusions_loop.json").unlink(missing_ok=True)
    (out / "争议记录_因子联网结论.md").unlink(missing_ok=True)
    rulings.clear(out, "因子联网结论")
    rulings.stamp(out, "驱动因子分解", verified_by)
    factor_data: dict = {}
    if meth is not None:
        from ir_agent.factor_ckpt import WebCache
        pending = _pending_factors(out, meth)
        # 因子联网检查点（2026-12-20）：输入没变的因子复用上次的联网结果
        wc = WebCache(out, context=dict(as_of=as_of, base_end=_base_end(r, as_of), industry=meth.industry,
                                        us=False, model=models.resolve(model, "collect"),
                                        judge_model=models.resolve(model, "default"),   # 审核者的结论也在检查点里
                                        pending=pending),
                      refresh=refresh_factors)
        factor_data = _collect_factors(r, as_of, research_client, md,
                                       meth.model, meth.industry,
                                       skipped, pending,
                                       judge=client,             # 审核者用不联网的 client
                                       web_cache=wc, fallback=refill_client)
        skipped += wc.notes()
        _write_factor_records(out, factor_data)
        # 落盘给第三次调用。空字典也写 —— 让「采过、一个都没采到」与「没落盘」
        # 在第三次调用里可区分。
        from ir_agent import gaps
        (out / FACTORS_JSON).write_text(
            json.dumps(gaps.to_json(factor_data), ensure_ascii=False, indent=2),
            encoding="utf-8")
        _record_factor_rulings(out, factor_data)

    # ── 多空辩论②：定取值 ─────────────────────────────────────
    subjects = ([f.label for f in meth.factors()]
                if meth is not None else list(assume.DRIVERS))
    sb = _stance_round(client, out, STANCE_B, "B", subjects,
                       ctx + "\n\n【因子采集】\n" + _factor_ctx(factor_data),
                       cat, r, as_of, accept_manual, verified_by, skipped,
                       refresh=refresh_stance,
                       brief=stance.factor_brief(meth, year_frame=frame + "\n" + assume.balance_year_note(
                           year_cal)), units=stance.units_of(meth))
    if sb is None:
        o = _stop_for_manual(code, r, as_of, out, arts, skipped, client,
                             round_="B")
        o.cost_usd = _cost()
        return o
    arts["多空辩论②"] = str(out / "stance_b.md")

    # ── 撰写简报：应用多空平衡点 ────────────────────────────────
    print(f"撰写研究简报（{len(cat.entries)} 条可引用事实）…", file=sys.stderr)
    body = None
    try:
        # 材料经 `materials.build_pack` 一个出口（spec 5.8）：门① 全部文件加本阶段已完成的产物。
        # 读不出来退回只给平衡点结论的旧做法，不毙掉简报
        try:
            pack, pnotes = materials.build_pack(out, r.ledger, as_of, stage="brief", **_id_kw(r))
            skipped += pnotes                               # 降了什么，让人看得到
        except Exception as e:                              # noqa: BLE001
            pack = ""
            skipped.append(f"前序材料包未生成（{e.__class__.__name__}: {str(e)[:160]}）")
        body, _ = write_body(cat, client, code=code, period=r.period, brief=True, soft_ok=True,
                             context=pack or _with_dispute_note(_balance_context(sb)))
    except (AnalystRefused, ClaudeCliError) as e:
        dumped = _dump_refused(out, getattr(e, "raw", ""), WRITE_FAILED_BRIEF)
        skipped.append(f"研究简报（{e.__class__.__name__}: {str(e)[:160]}）"
                       + (f"（最后一稿已落盘：{dumped}）" if dumped else ""))
    if body:
        from ir_agent.analyst import soft_issues
        soft = soft_issues(body, cat)          # 2026-12-13：简报照常出稿，代码未核的数字留到门②
        r.audit = audit(body, r.ledger, r.store, as_of=r.as_of)
        (out / BRIEF).write_text(_soft_banner(soft) + r.audit.with_sources(), encoding="utf-8")
        arts["研究简报"] = str(out / BRIEF)
        if (note := _audit_note("研究简报", r.audit)):
            skipped.append(note)
        _write_review(out, sa, sb, _missing_snapshot_notes(r.audit), factor_data,
                      method=(_gate2_method_lines(out, meth)
                              if meth is not None else None), r=r, brief_soft=soft)
        arts["待核清单"] = str(out / REVIEW_MD)

    _write_dashboard(r, out, md, code, arts, skipped)
    skipped += _media_tier_note(getattr(r, "corpus", None))
    _save_state(out, code, r, as_of, md, pr, verified_by=verified_by)
    if body:
        _sign_header(out / BRIEF, out)
    return ResearchOutcome(
        code=code, period=r.period, as_of=as_of,
        stage=Stage.AWAITING_BRIEF_REVIEW if body else Stage.INCOMPLETE,
        artifacts=arts, skipped=skipped, cost_usd=_cost(), phase="brief")


@run_inputs.recorded("assume")
def run_assume(code: str, r, as_of: date, out_dir: str | Path,
               reviewed_by: str, *, model: str | None = None,
               snapshot_dir: str | Path = "snapshots") -> ResearchOutcome:
    """第一阶段之三：AI 填 DCF 判断项 + 四道检查。

    判断项的三档候选输入来自 `stance_b.json` 的平衡三元组；偏离该三元组的
    行必须填 `deviation`（只查存在性）。

    **没有 `accept_manual`。** 两轮辩论都在 `run_brief` 里，这一次调用没有
    任何多空环节，那个开关在这儿无物可读。
    """
    from ir_agent import stance

    out = Path(out_dir)
    brief = out / BRIEF
    sb_path = out / STANCE_B
    for f in (brief, sb_path):
        if not f.exists():
            raise SystemExit(
                f"找不到 {f} —— 请先运行第一阶段之二：\n"
                f"  python -m ir_agent {code} --year {r.period[:4]} "
                f"--brief {out} --verified-by <名字>")
    if not reviewed_by.strip():
        raise SystemExit("必须署名审阅人 —— 简报结论要有人审过才谈得上可据以建模。")
    from ir_agent import rulings
    if (left := _factor_gate(out)):
        raise SystemExit("仍有待人工裁决的因子结论，改 factors.json 后再签名：\n"
                         + left
                         + f"\n（见 争议记录_因子联网结论.md；{_FACTOR_HOWTO}）")
    rulings.stamp(out, "因子联网结论", reviewed_by)

    arts: dict[str, str] = {}
    skipped: list[str] = []
    body = brief.read_text(encoding="utf-8")
    sb = stance.StanceResult.from_json(
        json.loads(sb_path.read_text(encoding="utf-8")))
    md, pr = _restore_state(out)
    # **重建派生事实必须排在填判断项之前。** industry.* / comps.* / macro.*
    # 只存在于内存账本；判断项的依据完全可以合法地引用它们，而本次调用是
    # 一个新进程。与 `run_valuation` 里那条同源的实测教训（600584 端到端）：
    # 不重建的话，校验时账本还没建好，合法的依据会被判为不存在。
    r.peer_file = out / PEER_FILE
    _analyse_facts(code, r, as_of, snapshot_dir)
    skipped += _restore_corpus(r, out, md, sections=False)

    # **单独一个客户端，开超时重试、给更长的超时。** 这一步是全链路输出最长
    # 的一次调用，瓶颈在输出而不在提示词长度。实测（生益科技 2026-10-06）：
    # 它 900s 超时，整轮 $11.09 作废。
    assume_client = _client_for(out, "assume", role="judgment", model=model, timeout=ASSUME_TIMEOUT,
                                retry_timeout=True)
    final_judge, final_model = _final_client(out, "assume-final", "final_judgment", model, timeout=ASSUME_TIMEOUT)

    # **只读 drivers.md，不联网重新预研。** `_research_methodology` 在文件
    # 缺失时会联网预研一个新分解式 —— 若这里那样做，人在门② 审过的简报与
    # 接下来要填的判断项依据的是两个不同的分解式，而产物上看不出来。
    meth, derr = _read_drivers(out)
    if derr:
        skipped.append(derr)
    _attach_hay(meth, r)
    # **判断项要用第二次调用采集的同一份数据**，不在这里重新采集 —— 简报与
    # 辩论② 用的就是那一份。第一版传的是 `factor_data=None`。
    factor_data, fnotes = _read_factors(out, meth)
    skipped += fnotes
    if factor_data is not None:
        # state.json 里的「因子数据」是 --brief 采集时渲染的，带着门② 前的争议标记；
        # 判断项要以人签过的 factors.json 为准（终审 I3）
        from ir_agent import gaps
        md["因子数据"] = gaps.summary(factor_data)
    aerr = _propose_assumptions(
        code, r, body, md, as_of, out, assume_client, arts,
        decomps=(meth.model if meth is not None else None),
        factor_data=factor_data, balances=sb.balances,
        balance_doubts=list(getattr(sb, "doubts", None) or []),
        method_review=_method_review_lines(out, meth),
        final_judge=final_judge, final_model=final_model, notes=skipped, model=model)
    if aerr:
        skipped.append(aerr)
    _save_state(out, code, r, as_of, md, pr, reviewed_by=reviewed_by)
    if ASSUMPTIONS_ART in arts:
        _sign_header(out / ASSUMPTIONS_MD, out)
    _readable_views(r, out, md, arts, skipped)              # 门③ 的人读判断项阅读版
    # **按本轮登记的产物定状态，不看磁盘上有没有那个文件。** 上一轮残留的
    # assumptions.json 会让这一轮 `_propose_assumptions` 的失败伪装成成功 ——
    # 与「上一轮残留的 assumptions.md 把第一阶段的失败伪装成第二阶段的失败」
    # （生益科技重跑实测）同一个洞。`_review_stage` 看的是 `arts`。
    stage, reason = _review_stage(arts)
    return ResearchOutcome(
        code=code, period=r.period, as_of=as_of, stage=stage,
        artifacts=arts, skipped=skipped, route_reason=reason,
        cost_usd=Decimal(str(assume_client.total_cost_usd
                             + (final_judge.total_cost_usd if final_judge is not None else 0))), phase="assume")


def _anchor_banner(cal: dict, labels: list[str], rebased: bool = False) -> str:
    """批准清单顶部的锚定横幅：首个预测年会被已披露中期覆盖。

    人在第一阶段批准首年的营收增速与毛利率，要到第二阶段建模时才会被
    锚定覆盖——那时已经批完了。生益科技实跑正是如此：批准 22.31% /
    27.77%，生效 39.85% / 30.69%，清单上一个字没提。横幅给首年生效值：
    2026-10-18 起按季度估算（已公布季度用实际，其余季度按最近一季同比外推），
    三档相同。换算用 `dcf.anchored_year1`，与回读校验、研报附录同源。

    `rebased`（I3，final-fix-D 终审）：因子分解模式下锚定开启时，毛利率
    加法链第 2 年起的基期也已从年报基期换成锚定后的首年水平
    （`assume.margin_bases`）——不只是首年被覆盖这么简单。此前这里说
    「批准时请把注意力放在后续年份」，暗示只有首年不可信、后续年份维持
    原样，恰恰说反了：后续年份的**水平**同样被锚定抬走，清单上会出现
    「2026 27.77% → 2027 32.09%」这类用「年报基期 + 累计 pp」怎么手算
    都对不上的跳变。调用方（`_propose_assumptions`）判断项定下来之后
    从 `a.margin_bases` 是否非空得到这个信号，传进来决定要不要多说这句。
    """
    it = cal.get("interim")
    first = labels[0] if labels else "首个预测年"
    if (not it or not it.get("fy_rev")) and cal.get("interim_skip"):
        # 有已披露中期却没锚定：如实说（终审 2026-10-19，此前是静默的）。
        return (f"> ⚠ **{first} 未锚定**：本年已有中期报告，但不能按季度估算首年"
                f"（{cal['interim_skip']}），首年取下表的判断项。\n\n")
    if not it or not it.get("fy_rev") or it.get("fy_cogs") is None:
        return ""
    annual = (cal.get("periods") or {}).get("annual") or []
    base_rev = (cal.get("rev") or {}).get(annual[-1]) if annual else None
    if not base_rev:
        return ""
    g1, m1 = dcf.anchored_year1(fy_rev=float(it["fy_rev"]), fy_cogs=float(it["fy_cogs"]),
                                base_rev=float(base_rev))
    rebase_note = (
        "**第 2 年起毛利率的加法链基期也已从年报基期改为锚定后的首年"
        "水平**，因此这些年份同样不能用「年报基期 + 累计 pp」手算复现——"
        "批准时请核对下表显示的合成结果本身，而不是自己重新加总；"
        if rebased else "批准时请把注意力放在后续年份；")
    from ir_agent import assume as _A
    anchor = _A.anchor_from_cal(cal) or {}
    doubt = dcf.anchor_range_doubt(anchor)
    doubt_line = f"> ⚠ **锚定疑点**：{doubt}。\n>\n" if doubt else ""
    return (doubt_line + f"> ℹ **{first} 取锚定值**（{it.get('label') or '已披露中期'}）：按季度估算——"
            f"{_A.anchor_rule_text(anchor)}（最近一季同比：营收 "
            f"{float(it.get('g_rev') or 0):+.2%}、营业成本 {float(it.get('g_cogs') or 0):+.2%}），"
            f"三档相同：营收增速 {g1:.2%}、毛利率 {m1:.2%}。下表 {first} 已是这两个数（是数据，"
            f"不是判断；分解模式下各因子的首年取值是对它的拆解），{rebase_note}"
            "季度明细见工作簿「1_假设」第三小节。\n\n")


def _propose_assumptions(code, r, body, md, as_of, out, client, arts,
                         decomps=None, factor_data=None, balances=None,
                         method_review=None, balance_doubts=None, final_judge=None,
                         final_model: str = "none", notes: list | None = None, model=None) -> str:
    """校准 → AI 填判断项 → AI 审核 → 写出待核实清单。返回失败或保留说明。

    `decomps`/`factor_data` 给定时按因子分解填写（方法论预研 + 定向采集的
    产出），否则是两标量模式 —— 只在取不到行业分类时出现。

    **判断项合格与否全部由审核者判定**（子项目三，spec 2026-10-15）：代码只读数、
    计算、核对，把结果作为事实交给审核者；门③ 原先的两道 AI 审核（`factor_review`
    [对账]、判断项假设辩论）已并进审核者。三轮与升级后仍有争议 / 审核者答不全 → 停下交人工（算不下去是
    代码致命「合成失败」，并入循环）：写各轮记录与最后一稿，**不写 assumptions.json**（那是给门③
    批准的东西，未通过审核的稿子不能冒充它）。

    `final_judge` / `final_model`：终审（2026-12-22）；`notes` 收它的一句话说明。
    """
    from ir_agent import assume, assume_review, final_review

    try:
        cal = dcf.calibrate_only(code, as_of=as_of, ledger=r.ledger, **_dcf_kw(r))
    except dcf.DcfUnavailable as e:
        return f"DCF 判断项（校准失败：{e}）"
    # 校准完就算：后面不论通过、有争议停下还是接口出错，签名的人都要看到
    from ir_agent import rate_inputs
    r_alerts, r_infos = dcf.rate_alerts(cal, r.ledger, as_of, False)
    rate_head = rate_inputs.banner(r_alerts, r_infos)
    if notes is not None:
        notes += r_alerts + r_infos

    labels = _judged_labels(cal)
    ctx = _with_dispute_note("\n\n".join(f"【{k}】\n{v}" for k, v in md.items() if v))
    # 加法链（毛利率）的基期水平——与 assume.apply_to/to_driver_block
    # 里用的必须是同一个数，否则第一阶段判断项的口径与第二阶段建模的
    # 口径就各算各的了。I4：取「最近一个完整年度」，不跟着 r.period
    # 走——`--period H1` 时 r.period 是「year+H1」，直接用会取到中报。
    latest_annual = _latest_annual_period(r.ledger, as_of)
    base_margin = (_fact_value(r.ledger, "gross_margin", latest_annual, as_of)
                  if latest_annual else None)
    cal["judg"]["disclosed"] = _disclosed(code, r, out, as_of, cal, model, payer=client)
    from ir_agent import handoff
    cal["judg"]["handoff"] = handoff.block(handoff.load(out))
    from ir_agent import moat_evidence as ME
    from ir_agent import rate_card
    cal["judg"]["rates"] = rate_card.block(cal)
    cal["judg"]["moat"] = ME.block(out, ME.build(r.ledger, as_of, wacc=ME.wacc_of(cal)), cal["judg"], market="cn",
                                   industry_growth=float(ig) if (ig := assume._latest(r.ledger, "industry.revenue_cagr", as_of)) is not None else None)
    if notes is not None and (line := _disclosed_note(cal["judg"]["disclosed"])):
        notes.append(line)
    # 审核者的账本事实目录：原判断项假设辩论靠它发现过「应付账款天数在同业 17
    # 分位，证伪了『对供应商占款强』」—— 辩论并进审核者，这份资料一起交过去。
    try:
        catalog = long_view.catalog(FactCatalog.from_ledger(r.ledger, period=r.period, as_of=as_of,
                                                            extra_periods=_catalog_periods(r)),
                                    f"{ctx}\n{body}\n{decomps}", period=r.period).render_for_prompt()
    except Exception:                                       # noqa: BLE001
        catalog = ""
    # 重新填判断项：上一轮的争议记录与循环记录与这次无关，先清掉
    (out / "争议记录_DCF判断项.md").unlink(missing_ok=True)
    from ir_agent import rulings
    rulings.clear(out, "DCF判断项")
    (out / ASSUMPTIONS_LOOP_JSON).unlink(missing_ok=True)
    (out / final_review.file_name(final_review.ASSUME)).unlink(missing_ok=True)
    try:
        a = assume.decide(client, cal["judg"], labels, ctx, judge=client,
                          ledger=r.ledger, body=body, as_of=as_of, code=code,
                          decomps=decomps, factor_data=factor_data,
                          base_margin=base_margin,
                          # 锚定输入：清单上展示的毛利率路径与建模时同一套基期。
                          anchor=assume.anchor_from_cal(cal),
                          # 辩论② 的平衡三元组：作为事实交审核者 [平衡点]。
                          balances=balances, catalog=catalog,
                          final_judge=final_judge, final_model=final_model,
                          balance_doubts=list(balance_doubts or []),
                          # 预研阶段审核者的提醒/待采集（子项目二决定 7）。
                          method_review=list(method_review or []),
                          # 第 0 年 / 第 1 年口径（#4），与阶段② 同一段
                          # 终审 I1：填写者与审核者也要知道平衡点对应哪一年
                          year_frame=assume.year_frame_note(cal, us=False) + "\n" + assume.balance_year_note(cal, role="fill"))
    except assume_review.ReviewStop as e:
        _write_final_record(getattr(e, "final", None), out, arts, notes)
        return _stop_for_assume_review(out, arts, e, code=code, head=rate_head)
    except ClaudeCliError as e:
        # 模型接口本身失败（额度用尽、超时、CLI 报错）：**记进 skipped、让整轮
        # 继续**，写明是接口问题、重跑即可。实测 600584 第三次实跑：辩论已完成
        # 并回写了 5 项挑战，却因为下一个调用撞上额度上限而一个产物都没留下。
        return (f"DCF 判断项（{e.__class__.__name__}: {str(e)[:160]}）"
                "—— 模型接口问题，原样重跑 --assume 即可")

    from ir_agent.numcheck import strip_number_tags          # 门③ 批准清单是人读产物（终审 I5）
    (out / ASSUMPTIONS_MD).write_text(strip_number_tags(
        rate_head
        + _anchor_banner(cal, labels, rebased=a.margin_rebased()) + a.describe()
        + _APPROVE_NOTE.format(js=ASSUMPTIONS_JSON)),
        encoding="utf-8")
    (out / ASSUMPTIONS_JSON).write_text(
        json.dumps(assume.to_json(a, code=code, approved_by="",
                                  approved_at=""),
                   ensure_ascii=False, indent=2), encoding="utf-8")
    (out / ASSUMPTIONS_REVIEW_JSON).write_text(
        assume_review.dump_review(a.judge_review, passed=True), encoding="utf-8")
    (out / ASSUMPTIONS_ROUNDS_MD).write_text(
        assume_review.rounds_markdown(
            a.judge_rounds, escalation=getattr(getattr(a, "loop", None), "escalation", None),
            final=getattr(a, "final", None)),
        encoding="utf-8")
    if getattr(a, "loop", None) is not None:
        from ir_agent import review_loop
        d = json.loads(review_loop.dump(a.loop))
        if (rec := getattr(a, "final", None)) is not None:
            d["final"] = final_review.to_json(rec)
        (out / ASSUMPTIONS_LOOP_JSON).write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_final_record(getattr(a, "final", None), out, arts, notes)
    arts[ASSUMPTIONS_ART] = str(out / ASSUMPTIONS_MD)
    arts["判断项审核各轮记录"] = str(out / ASSUMPTIONS_ROUNDS_MD)
    return _assumption_caveat_note(a)


def _disclosed(code: str, r, out: Path, as_of: date, cal: dict, model, payer=None) -> dict:
    """公司已公布事项（第二批第 2 项）：读第一步落盘的公告全文，一次小模型调用整理，代码核对。任何失败都不拦。"""
    from ir_agent import assume, disclosed as DI
    docs = getattr(getattr(r, "corpus", None), "docs", None) or []
    client = _client_for(out, "disclosed", role="disclosed", model=model, retries=1)
    d = DI.load_or_extract(out, client, docs, as_of=as_of, us=False, company=code)
    rev = assume._base_revenue_of(cal)
    if payer is not None and hasattr(payer, "total_cost_usd"):      # 这一小笔并进本步总花费
        payer.total_cost_usd += getattr(client, "total_cost_usd", 0.0)
    return {**d, "base_revenue": float(rev) if rev is not None else None}


def _disclosed_note(d: dict) -> str:
    from ir_agent import disclosed as DI
    return DI.note(d, [])


def _write_final_record(rec, out: Path, arts: dict, notes: list | None) -> None:
    """终审记录落盘、进产物清单，一句话说明进 `notes`。`rec` 为 None（没走到终审）时什么都不做。"""
    if rec is None:
        return
    from ir_agent import final_review
    if (p := final_review.write(rec, out)) is not None:
        arts[f"终审记录（{rec.stage}）"] = str(p)
    if notes is not None:
        notes.append(final_review.summary_line(rec))


def _stop_for_assume_review(out: Path, arts: dict, e, *, code: str, head: str = "") -> str:
    """判断项审核停下交人工：落各轮记录、最后一稿的原文与可改的 JSON 底稿。

    底稿写 `assumptions_failed.json` 而不是 `assumptions.json` —— 后者是门③ 批准的
    对象；人以底稿改好、自己存成 assumptions.json 再跑 --value，读回时会因没有通过
    的审核记录而不再送审，签名即为确认（用户 2026-11-20）。

    **有争议**（`e.disputed`，spec 5.5：三轮与升级后仍未解决）：另写 `争议记录_DCF判断项.md`
    与 `assumptions_loop.json`，消息指向它们。是否有争议看这次停下的 `disputed` 标记，
    不看磁盘上有没有旧文件。**不写** `assumptions.json` 与 `assumptions_review.json`：
    未通过审核的稿子既不能冒充门③ 批准的对象，也不能留下会被读回时认作「已审核」的指纹。"""
    from ir_agent import assume, assume_review, escalation, review_loop

    # `head`：折现率告警。这条路不产出 assumptions.md，人改完底稿就签名，得在他会看的两份记录顶上说
    (out / ASSUMPTIONS_ROUNDS_MD).write_text(
        head + assume_review.rounds_markdown(
            e.rounds, escalation=getattr(getattr(e, "loop", None), "escalation", None),
            final=getattr(e, "final", None)),
        encoding="utf-8")
    arts["判断项审核各轮记录"] = str(out / ASSUMPTIONS_ROUNDS_MD)
    # 底稿原文与 JSON 出自同一稿（2026-12-13）：停下时选定的稿优先；否则各轮记录的最后一稿
    # （循环的轮次 LoopRound 第 2、3 轮的 raw 是补丁，稿子在 draft；旧的 Round 只有 raw）
    # 上一轮留下的正式稿不是这一轮的：留着会被当成「已经改过」而签得过去。改名备份，不删
    if (stale := out / ASSUMPTIONS_JSON).exists():
        stale.replace(out / "assumptions.prev.json")
    text = getattr(e, "last_draft", "") or (
        (getattr(e.rounds[-1], "draft", "") or e.rounds[-1].raw) if e.rounds else "")
    if text:
        (out / FAILED_RAW).write_text(text, encoding="utf-8")
        arts["判断项最后一稿（原文）"] = str(out / FAILED_RAW)
    kind = getattr(e, "draft_kind", "") or assume_review.DRAFT_WRITER
    if e.last is not None and e.last.rows:
        (out / ASSUMPTIONS_FAILED_JSON).write_text(
            json.dumps(assume.to_json(e.last, code=code, approved_by="",
                                      approved_at=""),
                       ensure_ascii=False, indent=2), encoding="utf-8")
        arts["判断项最后一稿（可改的底稿）"] = str(out / ASSUMPTIONS_FAILED_JSON)
    if getattr(e, "loop", None) is not None:
        (out / ASSUMPTIONS_LOOP_JSON).write_text(review_loop.dump(e.loop), encoding="utf-8")
    _record_assume_rulings(out, e, text)
    if getattr(e, "disputed", False):
        record = escalation.write_record(
            out, "DCF判断项", e.disputes,
            howto="逐项裁决后，" + _ASSUME_HOWTO.format(failed=ASSUMPTIONS_FAILED_JSON, kind=kind,
                                                      final=ASSUMPTIONS_JSON) + "。",
            rounds=1 if getattr(e, "final", None) is not None else 3)
        record.write_text(head + record.read_text(encoding="utf-8"), encoding="utf-8")
        arts["判断项争议记录"] = str(record)
        return (f"{e} —— 请按争议记录 {record} 逐项裁决，"
                + _ASSUME_HOWTO.format(failed=out / ASSUMPTIONS_FAILED_JSON, kind=kind,
                                       final=out / ASSUMPTIONS_JSON)
                + f"；各轮记录：{out / ASSUMPTIONS_ROUNDS_MD}")
    return f"{e} —— 各轮记录：{out / ASSUMPTIONS_ROUNDS_MD}"


def _record_assume_rulings(out: Path, e, text: str) -> None:
    """判断项停下时的待裁决条目：争议，以及终审查出却没改掉的致命。"""
    from ir_agent import rulings

    from ir_agent import sentences as S

    items = list(getattr(e, "disputes", None) or [])
    late: list = []
    rec = getattr(e, "final", None)
    have = {(d.kind, d.item) for d in items}
    for i in (getattr(rec, "unresolved", None) or []):
        v = rec.verdicts[i]
        if (v.kind, v.subject) not in have:
            late.append(escalation.Dispute(v.kind, v.subject, v.sentences, anchor=escalation.anchor_of(v.subject),
                                           finding=v.why, nature=getattr(v, "nature", ""), suggest=v.suggest))
    items += late
    if items:
        loop = getattr(e, "loop", None)
        n = len(items) - len(late)
        draft = getattr(loop, "draft", "") or text
        at = S.split(getattr(rec, "draft", "") or draft)      # 终审意见的句号按终审时的稿算
        rulings.record(out, "DCF判断项", items, draft, unread_ok=True, texts={
            d.anchor: [at[k - 1].text.strip() for k in d.sentences if 1 <= k <= len(at)] for d in items[n:]})


def _assume_gate(out: Path) -> str:
    """门③ 签名前：停下时点名的判断项改过没有、或写明理由没有。都处理了返回空串。"""
    from ir_agent import handoff, rulings

    # 交接表先对：稿子在门① 之后改过，旧回应可能对不上（第三批第 2 项）。旧存档没有这块时什么都不做。
    todo, gone = _handoff_left(out, save=True)
    said = handoff.describe(todo, ASSUMPTIONS_JSON, gone) if todo else ""
    left = _assume_left(out)
    return "\n".join(x for x in (said, rulings.describe(left, ASSUMPTIONS_JSON) if left else "") if x)


def _handoff_left(out: Path, *, save: bool) -> tuple[list[dict], list[dict]]:
    """交接表还没回应的、这次对不上的旧回应；关口（`save=True`）与 `rulings.pending` 共用。"""
    from ir_agent import handoff

    try:
        return handoff.save_synced(out / ASSUMPTIONS_JSON, handoff.load(out), save=save)
    except (OSError, ValueError, AttributeError):
        return [], []                   # 没有判断项稿，或文件本身不合法（后面会停下说明）


def _handoff_pending(out: Path) -> list[dict]:
    from ir_agent import handoff

    if (bad := handoff.broken(out / ASSUMPTIONS_JSON)):         # 读不回：签名会停，这里也要说
        return [{"id": "", "why": bad}]
    return [{"id": x["id"], "why": f"交接表这一条没有回应：{x['lack']}"} for x in _handoff_left(out, save=False)[0]]


def _assume_pending(out: Path) -> list[dict]:
    from ir_agent import rulings

    return rulings.as_pending(_assume_left(out))


def _assume_left(out: Path) -> list[dict]:
    """判断项还没处理的审核意见，与停下时的底稿逐行比；关口与 `rulings.pending` 共用。"""
    from ir_agent import assume, disclosed, handoff, opex_judg, rulings

    def rows(name: str):
        a, _ = assume.from_json(json.loads((out / name).read_text(encoding="utf-8")))
        got = {(r.factor_key or r.driver.split(":")[-1], r.year): (r.bear, r.base, r.bull, r.note, str(r.bases))
               for r in a.rows + a.opex_rows + a.steady_rows}
        got.update({(k, "基期"): (v.value, v.note, str(v.bases)) for k, v in a.base_values.items()})
        return a, got
    try:
        (a, now), (old, then) = rows(ASSUMPTIONS_JSON), rows(ASSUMPTIONS_FAILED_JSON)
    except (OSError, ValueError, KeyError, TypeError, DecompositionInvalid, assume.AssumeFailed):
        return []                       # 没有底稿可比（旧存档、人另写的），或文件本身不合法（后面会停下说明）
    m = a._m()
    names = {x: f for f in (m.factors if m is not None else []) for x in (f.short, f.label) if x}

    def key(sentence: str):
        if (h := assume._LINE.search(sentence)):
            p = assume._cells(h.group(1))
            p[0] = opex_judg.internal(p[0])
            hit = assume.pick(p[0], list(names)) if names else None
            y = re.search(r"\d+", p[1]) if len(p) > 1 else None
            items = {r.driver.split(":")[-1] for r in a.opex_rows + a.steady_rows}
            cn = assume.pick(p[0], list(assume.DRIVERS))
            name = names[hit].key if hit else assume.DRIVERS[cn] if cn else assume.pick(p[0], items) or p[0]
            return (name, int(y.group(0)) if y else 0)
        if (h := assume._BASE_LINE.search(sentence)):
            hit = assume.pick(assume._cells(h.group(1))[0], list(names)) if names else None
            return (names[hit].short, "基期") if hit else None
        return None

    # 逐条看：理由写在 gap_reasons 里，或改到了这条差距对应的中性值（至少 0.05 个百分点），才算处理；改别的数不算
    path0, path1 = assume.path_for_diff(old), assume.path_for_diff(a)
    owed = [r for r in disclosed.missing(old.disclosed_rows)
            if r["id"] not in a.gap_reasons and not disclosed.touched(r, old.disclosed, path0, path1)]
    owed_ids = "、".join(r["id"] for r in owed)

    def is_gap(x) -> bool:
        return x["item"].endswith(disclosed.GAP_ITEM)

    def is_hand(x) -> bool:
        return x["item"].endswith(handoff.ITEM)

    def changed(x) -> bool:
        if is_hand(x):                  # 该说的在 said 里，不重复列
            return True
        if is_gap(x):
            return not owed
        keys = [k for s in x.get("sentences") or [] if (k := key(s)) in then]
        return any(now.get(k) != then[k] for k in keys) if keys else now != then
    return [{**x, "why_open": "还有差距没写理由",
             "how": f"在 {ASSUMPTIONS_JSON} 的 gap_reasons 里给 {owed_ids} 各写一句理由，或改这几条对应年份的中性值（至少 0.05 个百分点，改别的数不算）"}
            if is_gap(x) and owed else x for x in rulings.open_items(out, "DCF判断项", changed)]


def _assumption_caveat_note(a) -> str:
    """判断项**产出之后**的保留意见。空串 = 没有保留。

    前缀是「判断项待复核：」而不是「DCF 判断项（…）」，这是必须的:
    `_propose_assumptions` 另有三条返回路径（校准失败 / AssumeFailed /
    调用失败）也以「DCF 判断项（」开头，而那三条是**真的没产出判断项**，
    `research._mark` 把它们标成「未生成」是对的。两种状态共用一个前缀时，
    白名单无从区分 —— 注册它会把三条真失败一起降级成警告。

    实测（贵州茅台 600519 第一阶段）: 同一份输出里一行写着
    「✓ DCF 判断项（待核实）：…/assumptions.md」，另一行写着
    「– 未生成：DCF 判断项（5 行依据未能逐字核验（已标注，**未阻断**…））」
    —— 消息自己说未阻断，标签说没生成。
    """
    notes: list[str] = []
    # 判断项审核的提醒、待采集：通过了，但审核者认为有牵强或缺资料的地方 —— 终端
    # 产物清单是读者第一眼看到的地方，不能只留在 assumptions.md 里。
    res = getattr(a, "judge_review", None)
    if res is not None and res.flagged():
        c = res.counts()
        notes.append(f"判断项审核第 {res.rounds} 轮通过，提醒 {c['提醒']} 条、"
                     f"待采集 {c['待采集']} 条（逐条见清单顶部）")
    # 引文逐字核验不过只标注、交审核者判断 —— 终端也要露出来。
    notes += [f"单位提示：{x}" for x in getattr(a, "unit_hints", None) or []]
    unverified = sum(1 for r in a.rows if getattr(r, "basis_unverified", ""))
    if unverified:
        notes.append(f"{unverified} 行依据未能逐字核验（已标注，未阻断，"
                     "需人工复核）")
    return f"判断项待复核：{'；'.join(notes)}" if notes else ""


_APPROVE_NOTE = """
---

## 如何批准

这些是**判断项**，模型无法从历史数据推出来，只能靠分析得出 —— 也正因此
必须有人看一眼再建模。费用率、周转天数、折旧率、税率、β 等由历史校准，
不在此列，也不需要你确认。

- 认可就直接进入第二阶段建模。
- 要改数值，改 `{js}` 里的 `rows`，再进入第二阶段。改过的格子**不再送 AI 审核**，
  你签名即为确认：第二阶段在终端列出改动记录；代码只查算不算得下去（缺年份、缺基期等），
  不按内容拒绝。
"""


def _compare_previous(out: Path, code: str, as_of: date, skipped: list[str]) -> dict | None:
    """同公司、同时点有上一版时比较（第二批第 6 项）。只比较、只说明；失败不拦研报。"""
    from ir_agent import compare
    try:
        got = compare.auto(out, code, as_of)
    except Exception as e:                                  # noqa: BLE001
        skipped.append(f"与上一版比较没有做成（{e.__class__.__name__}: {str(e)[:80]}）")
        return None
    if got:
        skipped.append(f"与上一版（{got['a']}）比较：{got['verdict']}")
    return got


@run_inputs.recorded("value")
def run_valuation(code: str, r, as_of: date, out_dir: str | Path,
                  approved_by: str, model: str | None = None,
                  snapshot_dir: str | Path = "snapshots", *, freeze_only: bool = False) -> ResearchOutcome:
    """第二阶段：人工批准的假设 → 三表 DCF 建模 → 完整研报。

    `freeze_only`：建完模、存下写作输入就停，不写研报、不调模型（`scripts/rewrite_report.py` 用）。"""
    from ir_agent import assume

    out = Path(out_dir)
    brief = out / BRIEF
    js = out / ASSUMPTIONS_JSON
    for f in (brief, js):
        if not f.exists():
            raise SystemExit(
                f"找不到 {f} —— 请先运行第一阶段：\n"
                f"  python -m ir_agent {code} --year <年度> --analyse {out}")
    if not approved_by.strip():
        raise SystemExit("必须署名批准人 —— 假设要有人负责才谈得上「已核实」。")
    from ir_agent import rulings
    if (todo := _assume_gate(out)):
        raise SystemExit(f"判断项还有没处理的审核意见，处理后再批准：\n{todo}")
    rulings.stamp(out, "DCF判断项", approved_by)

    arts: dict[str, str] = {}
    body = brief.read_text(encoding="utf-8")
    saved = json.loads(js.read_text(encoding="utf-8"))
    state = json.loads((out / STATE).read_text(encoding="utf-8")) \
        if (out / STATE).exists() else {"md": {}, "pr": {}}

    # **`from_json` 里 `_decomp_from_dict` 直接构造 `Factor`，构造即校验。**
    # 这里不兜的话，一份人手改坏的 assumptions.json 会以 traceback 的形式
    # 崩掉整条第二阶段命令——`run_valuation` 对 `AssumeFailed` 的捕获在
    # 下面（约 1809 行），在这一行之后，兜不到这里。措辞与上下两处
    # `SystemExit` 同源：这份文件不可用，请做什么。
    try:
        a, edits = assume.from_json(saved, code=code)
    except DecompositionInvalid as e:
        raise SystemExit(
            f"{js} 里的分解式已不合法：{e}　——请重跑第一阶段，"
            "重新预研分解式后再填判断项。")
    except assume.AssumeFailed as e:
        raise SystemExit(f"{js} 有一处写法不对：{e}　——改好后再批准。")
    if not a.rows:
        raise SystemExit(
            f"{js} 里没有判断项 —— 请先跑完第一阶段。")
    _require_opex(a, js)
    # 分解模式下重新校验要用同一套 decomps/base_margin，否则 check()
    # 会退回两标量分支，把因子模式的行误判成「营收增速缺第 N 年」而
    # 拒绝建模——那不是假设真的不合法，是校验用错了口径。
    # **人改过的数字要说出来。** 依据是为模型原来那个数写的，改了之后
    # 它未必还支撑新数字 —— 这件事代码判断不了，但必须让读者看见。
    # skipped 要累加而非被重建派生事实的结果整体覆盖——此前这里曾经是
    # `_, _, skipped = _analyse_facts(...)`，edits 非空时人工调整的说明
    # 会被那一句悄悄丢掉（edits 为空时侥幸不报错，是因为空列表压根不会
    # 走进这个 for 循环）。
    skipped: list[str] = []
    # **人改过的不再送审**（子项目三决定 5），人在门③ 签字即为确认（用户 2026-11-20）：
    # 只留改动记录（谁改了哪几格），不标「未经审核」，研报也不据此打折。
    skipped += _human_edit_lines(edits)
    skipped += [f"审核裁决：{x[2:]}" for x in rulings.lines(out)]

    # **重建派生事实必须排在校验之前。** industry.* / comps.* / macro.*
    # 这些 key 只存在于内存账本，由 _analyse_facts 算出来；第一阶段的
    # 判断项完全可以合法地引用它们（依据写成 [[industry.dtl@2025FY]]），
    # 而第二阶段是一个新进程，账本刚从接口重建、还没跑派生层。
    #
    # 实测踩到（600584 端到端）：人已经批准，第二阶段却在建模前一刻报
    # 「批准的假设不合法，拒绝建模：依据引用的事实 industry.dtl@2025FY
    # 在账本中不存在」——理由不是假设有问题，是**校验时账本还没建好**。
    # 人工批准这道关卡因此被架空：批准的东西下一步就不合法了。
    #
    # 这一层不调模型，代价只是几次网络抓取，提前跑没有副作用。
    print("重建分析层事实（不调模型）…", file=sys.stderr)
    r.peer_file = out / PEER_FILE
    _, _, facts_skipped = _analyse_facts(code, r, as_of, snapshot_dir)
    skipped += facts_skipped
    # 开放网络文档：读回第一阶段落盘的，**不重新采集**。重跑 discover
    # 会引入第一阶段没有的文档，让第一阶段正文里的外部引文核验不过。
    skipped += _restore_openweb(r, out)
    # 公司公告同理：读回，**不重新采集**。挑选要调模型，重跑会挑出与第一
    # 阶段不同的公告，第一阶段正文里的公告引文就核验不过——而公告是
    # `Tier.COMPANY`，这套设计里证明力最高的证据。理由见 `_load_announce`
    # 与 `_restore_announce` 的 docstring。**必须是 `skipped +=`**：
    # 裸调用时文档照样读回，但三种零文档措辞永远进不了产物清单。
    skipped += _restore_announce(r, out)
    _use_reading(r, out)
    _restore_section_pages(r, out)        # 阅读版、研报材料包里的章节编号要页码（不重读年报）

    # 基期毛利率也要在重建之后再取——gross_margin 同样来自派生层。
    # I4：取「最近一个完整年度」，不跟着 r.period 走——同一个理由见
    # `_propose_assumptions`，第二阶段这里必须与第一阶段用同一个基期。
    latest_annual = _latest_annual_period(r.ledger, as_of)
    base_margin = (_fact_value(r.ledger, "gross_margin", latest_annual, as_of)
                  if latest_annual else None)
    # C1（final-fix-D 终审）：check() 必须与第一阶段用同一个 anchor，否则
    # 查的是两条不同的毛利率路径——`_propose_assumptions` 传
    # anchor=anchor_from_cal(cal)，查锚定平移后的路径；这里此前压根没取
    # cal，anchor 恒为 None，查的是未平移的年报基期路径。600183 实跑
    # 复现：同一组已批准的判断项，第一阶段 PASS，第二阶段却因为查错了
    # 路径而报「第 2 年的毛利率合成后不再单调」并 SystemExit 拒绝建模——
    # 人工批准这道关卡因此被架空，见 test_assume.py 的
    # `test_两阶段用不同anchor会给出相反结论`（数字与实跑现场一致）。
    # 校准失败时退回 anchor=None（维持未平移路径）：这不是新增的失败
    # 方式，dcf.run 随后同样会遇到 DcfUnavailable，处置口径要一致。
    try:
        cal = dcf.calibrate_only(code, as_of=as_of, ledger=r.ledger, **_dcf_kw(r))
        anchor = assume.anchor_from_cal(cal)
        a.normal_tax = (cal.get("gen") or {}).get("tax")
    except dcf.DcfUnavailable:
        anchor = None
    r.anchor_y1 = assume.anchor_y1_of(anchor)              # 写研报时排假设取值表要用
    # **只计算，不再判断**（子项目三）：人在门③ 签了字，AI 审核也已在第一阶段
    # 做过；这里只看算不算得下去（缺年份、缺基期、重复行、公式算不动），或第 0 年
    # 与报表差出数量级（2026-12-14 用户定：签了名也停 —— 那是计算错误，不是内容判断）。此前
    # 这里会把人批准的判断项再按内容闸门拒绝一遍 —— 600584 实测，人批准了，
    # 建模前一刻又被拒，人工门被架空。
    # 首年填写值与锚定值不一致（人改了首年 / 旧文件）：check() 会改写两标量首年行，先取证（终审 I1）
    if a.base_margin is None:
        a.base_margin = base_margin
    skipped += _refill_notes(a, r.ledger, as_of)          # 先报重填对旧文件的影响，再算首年说明
    y1_override = _year1_note(a, r.ledger, as_of, anchor)
    if y1_override:
        skipped.append(f"判断项被锚定覆盖：{y1_override}")
    facts = assume.check(a, len(a.labels), ledger=r.ledger, body=body, as_of=as_of,
                         # **读 `a._m()`，不读 `a.decomps`**：公式化写法下 decomps
                         # 是空列表，`decomps=a.decomps or None` 会让第二阶段悄悄
                         # 退回两标量口径，人批准的公式在这里一行都不生效。
                         decomps=a._m(), base_margin=base_margin,
                         anchor=anchor)
    _stop_if_uncomputable(facts)
    if a.disclosed:                       # 人在门③ 改过数后按现值重新对照：只提示，不拦
        from ir_agent import disclosed as DI
        if (line := DI.note(a.disclosed, a.disclosed_rows)):
            skipped.append(line)
    if a.handoff:                         # 同上：疑点只提示；对不上的旧回应说明没有沿用
        from ir_agent import handoff
        if (line := handoff.note(a.handoff_rows)):
            skipped.append(line)
        if a.handoff.get("stale"):
            skipped.append(handoff.describe([], ASSUMPTIONS_JSON, a.handoff["stale"]).replace("\n", ""))
    if a.moat_hints:
        from ir_agent import moat_evidence as ME
        skipped.append(ME.note(a.moat_hints))
    skipped += [f"单位提示：{x}" for x in a.unit_hints]
    if hasattr(a.model, "hay") and not a.model.legacy:
        _attach_hay(a, r)
        a.residuals = assume._reconcile_model(a.model, r.ledger, as_of)      # 研报要写明几个因子未经检验

    # I3（final-fix-D 终审）：`check()` 通过后 `a.margin_bases` 就定了——
    # 非空、且毛利率公式读 上期/基期(毛利率) 时，第 2 年起的基期已从年报基期换成锚定后的
    # 首年水平。这与上面 `dcf_res.anchor_note`（首年批准值没参与建模）
    # 是两件不同的事，终端要能分别看到，不能指望其中一条捎带上另一条。
    if a.margin_rebased():
        skipped.append("判断项被锚定覆盖：第 2 年起毛利率的加法链基期已改为"
                       "锚定后的首年水平（不是年报基期），不能用「年报"
                       "基期 + 累计 pp」手算复现待核实清单上的毛利率")

    md = state.get("md") or {}
    # state.json 里那份清单是第一阶段渲染的；本阶段刚重建了研报语料库、
    # 又读回了开放网络文档与公司公告（后者是 `Tier.COMPANY`，直接改变分级
    # 构成），篇数与分级构成要按**现在**的语料库重算，
    # 否则看板与终端还在讲第一阶段那个口径（见 `_external_md`）。
    _refresh_external_md(r, md)

    dcf_res = None
    rel_res = None
    stage = Stage.NOT_APPLICABLE
    try:
        print("三表 DCF 建模（ashare-dcf）…", file=sys.stderr)
        dcf_res = dcf.run(code, out, as_of=as_of, ledger=r.ledger, **_dcf_kw(r),
                          assumptions=a, approved_by=approved_by)
    except dcf.DcfUnavailable as e:
        skipped.append(f"估值（{e}）")
    except Exception as e:                                  # noqa: BLE001
        skipped.append(f"估值（{e.__class__.__name__}: {str(e)[:160]}）")
    else:
        arts["DCF 模型"] = dcf_res.workbook
        if getattr(dcf_res, "moat_hint", ""):                # 要建完模才知道；进附录
            from ir_agent.opex_judg import ROIC_PREMIUM
            a.moat_hints.append({"item": ROIC_PREMIUM, "text": dcf_res.moat_hint})
            skipped.append(f"长期回报提示：{dcf_res.moat_hint}")
        md["估值"] = dcf_res.summary()
        for f in dcf.to_facts(dcf_res, as_of):
            r.ledger.put(f)
        # 相对估值：与 DCF 并列交叉验证。要用 DCF 三档与蒙特卡洛画足球场图，
        # 所以排在 DCF 之后；要进研报，所以排在撰写之前。失败只进 skipped。
        print("相对估值（可比法 + 全行业回归）…", file=sys.stderr)
        rel_res, rel_skipped = _relative_valuation(code, r, as_of, dcf_res, snapshot_dir)
        skipped += rel_skipped
        if rel_res is not None:
            from ir_agent import relval, relval_sheet
            for f in relval.to_facts(rel_res, as_of):
                r.ledger.put(f)
            md["相对估值"] = rel_res.summary()
        hist, hist_skipped = _history_valuation(code, r, as_of)
        skipped += hist_skipped
        if hist is not None:
            md["自身历史估值"] = hist.prompt()
        if rel_res is not None:
            try:
                relval_sheet.write_sheet(dcf_res.workbook, rel_res, dcf_res, hist=hist)
            except Exception as e:                          # noqa: BLE001
                skipped.append(f"相对估值页未写入工作簿（{e.__class__.__name__}: "
                               f"{str(e)[:120]}）")
        stage = Stage.VALUED if dcf_res.verified else Stage.AWAITING_REVIEW
        if not dcf_res.verified:
            skipped.append("估值（公式引擎验算未通过，结果不可采信）")
        for x in dcf_res.crosscheck:
            skipped.append(f"估值口径与账本不一致：{x}")
        # **健全性警告同样一条都不吞。** 它们此前只进了看板，没进终端
        # 产物清单 —— 而终端是读者第一眼看到的地方。实测: 终值占 EV
        # 77.7%（>75%）的警告算出来了却没交付。
        for x in dcf_res.warnings:
            # 锚定说明混在 warnings 里（回读校验报的），但它不是健全性问题，
            # 是「人批准的数没被用上」——换个前缀，不另起一条重复的。
            if dcf_res.anchor_note and x == dcf_res.anchor_note:
                skipped.append(f"判断项被锚定覆盖：{x}")
            elif dcf_res.anchor_doubt and x == dcf_res.anchor_doubt:
                skipped.append(f"首年锚定疑点：{x}")
            elif x in getattr(dcf_res, "rate_alerts", []):
                skipped.append(x)
            else:
                skipped.append(f"估值健全性：{x}")
        skipped += getattr(dcf_res, "rate_infos", [])

    cost = 0.0
    # 判断项的软处（依据未逐字核验 / 取值是估计）要跟着交付物走，见 `_assumption_caveats`。
    caveat, caveats_md = _assumption_caveats(
        a, anchor_note=((dcf_res.anchor_note if dcf_res is not None else "") or y1_override),
        anchor_doubt=(dcf_res.anchor_doubt if dcf_res is not None else ""),
        anchor_rule=(dcf_res.anchor_rule if dcf_res is not None else ""))
    if dcf_res is not None:
        from ir_agent import compare, rate_inputs
        prev = _compare_previous(out, code, as_of, skipped)
        prev_line, prev_md = compare.for_report(prev)
        caveats_md += prev_md
        if prev:
            arts["与上一版比较"] = str(out / compare.MD)
        caveat = "\n\n".join(x for x in (getattr(dcf_res, "rate_prompt", ""), caveat, prev_line) if x)
        rate_head = rate_inputs.banner(getattr(dcf_res, "rate_alerts", []), getattr(dcf_res, "rate_infos", []))
        full, cost, ferr, debate_md, dnote = _write_full_report(
            code, r, body, model, dcf_res, out,
            caveat=caveat,
            relval_summary="\n\n".join(x for x in (rel_res.summary() if rel_res is not None else "",
                                                  hist.prompt() if hist is not None else "") if x),
            ck_notes=skipped, head=rate_head, appendix=caveats_md, freeze_only=freeze_only)
        if freeze_only:
            return ResearchOutcome(code=code, period=r.period, as_of=as_of, stage=stage, artifacts=arts,
                                   skipped=skipped, upheld=0, cost_usd=Decimal("0"), route_reason="", phase="value")
        if ferr:
            skipped.append(ferr)
        if dnote:
            skipped.append(dnote)
        if debate_md:
            (out / DEBATE_REPORT).write_text(debate_md, encoding="utf-8")
            arts["辩论记录（完整研报）"] = str(out / DEBATE_REPORT)
        # 回写有争议时 report.md 里带「待人工裁决」标记，争议记录必须出现在产物清单（spec 5.5）；
        # 没成稿就没有 report.md，也就没有这份记录要列
        if full and (dispute_md := out / "争议记录_研报正文.md").exists():
            arts["争议记录（研报正文）"] = str(dispute_md)
        for name in ("写作记录", "终审记录_研报正文", "争议记录_研报终审"):
            if full and (p := out / f"{name}.md").exists():
                arts[name] = str(p)
        if full:
            from ir_agent import charts
            full, chart_notes = charts.place(out, full, r.ledger, r.period, as_of)
            skipped += chart_notes
            r.audit = audit(full, r.ledger, r.store, as_of=r.as_of)
            # 附录追加在 `audit()` **之后**：它是代码写的、不是模型写的，
            # 里面的行数不该被当成正文里的裸数字（与数据来源附录同一处
            # 待遇）。
            (out / REPORT).write_text(rate_head + _debate_banner(debate_md, dnote) + r.audit.with_sources() + caveats_md,
                                      encoding="utf-8")
            arts["完整研报"] = str(out / REPORT)
            if (note := _audit_note("完整研报", r.audit)):
                skipped.append(note)
    else:
        skipped.append("完整研报（无估值结果，第 8 节无从写起）")

    # 依据核验过、但来源分级是 MEDIA 的记录——警告，不拒绝，见
    # `_media_tier_note`。本阶段会调 `basis.validate()` 的环节
    # （`assume.check()`、完整研报的 `audit()`）此时都已跑完。
    skipped += _media_tier_note(r.corpus)

    # **没写出研报就不算做完。** 见 `_report_stage`。
    stage = _report_stage(stage, arts)

    _safe_dashboard(r, out, arts, skipped, dcf=dcf_res, **_readable_views(r, out, md, arts, skipped))

    reason = ""
    if dcf_res is not None:
        up = dcf_res.upside
        reason = (f"每股内在价值 {dcf_res.value_per_share:,.2f} 元 vs 现价 "
                  f"{dcf_res.price:,.2f} 元"
                  + (f"，空间 {up:+.1%}" if up is not None else "")
                  + f"（WACC {dcf_res.wacc:.2%}，终值占企业价值 "
                  f"{dcf_res.terminal_share:.1%}；判断项经 {approved_by} 核实）")

    return ResearchOutcome(
        code=code, period=r.period, as_of=as_of, stage=stage,
        artifacts=arts, skipped=skipped, upheld=0,
        cost_usd=Decimal(str(cost)), route_reason=reason, phase="value")


def _peer_relations(r) -> dict[str, str]:
    """代码 → 业务关系；没归过类或归类没有成功时为空，相对估值照旧按行业分类挑。"""
    m = getattr(r, "peer_match", None)
    return {c: x[0] for c, x in m.cls.items()} if m is not None and m.ok else {}


def _relative_valuation(code, r, as_of: date, dcf_res, snapshot_dir):
    """相对估值（设计 2026-10-21）：6 家可比的倍数法 + 全行业横截面回归。

    返回 (结果或 None, skipped 条目)。**任何失败都不抛出** —— 相对估值是与 DCF 并列的
    交叉验证，缺了它研报第 8 节只讲 DCF 并说明原因，不能把 DCF 与研报一起拖垮。
    """
    from ir_agent import relval, relval_data

    try:
        tgt, sample, comps, shares, price, notes = relval_data.gather(r, as_of, snapshot_dir)
        kinds = relval.kinds_for(tgt, False)
        # 样本不足时扩到申万二级（有界）：回归有效样本不足十五家、或某个倍数的三级同业不足 k 家
        # （用户 2026-11-21 决定二级公司可补进可比名单，业务距离记为同申万二级）
        rel = _peer_relations(r)            # 第一步按主营业务归过类的，这里用同一份
        need_comps = any(relval.near_count(k, sample, tgt, rel) < (relval.MIN_BAND if rel else relval.RELVAL_K)
                         for k in kinds if k != "pe_ntm")
        extra, xnotes, xlabel = relval_data.expand_sample(r, as_of, snapshot_dir, tgt, sample,
                                                          force=need_comps)
        notes = list(notes) + xnotes
        pool = sample + extra
        # 各倍数按自己的理论驱动从行业样本挑可比（spec 2026-11-21 §2）；不足四家退回市值近邻名单并写明
        by_kind: dict = {}
        selection: dict = {}
        sel_notes: list[str] = []
        ntm_short = False
        for k in kinds:
            if k == "pe_ntm":
                # 预期 PE 的可比沿用 PE 选中的名单（驱动相同），只对这几家取一致预期（有界）
                base = by_kind.get("pe") or comps
                if not relval._target_metric_ok("pe_ntm", tgt):
                    by_kind[k] = []
                    continue
                fill = relval_data.peer_ntm([p.code for p in base if p.eps_ntm is None], as_of, snapshot_dir, sel_notes)
                if (hosts := relval_data.peer_tls_degraded(as_of, snapshot_dir)):
                    sel_notes.append("PE(NTM)：同业一致预期取自东财研报时证书校验失败，已降级为不校验取数（主机 "
                                     + "、".join(hosts) + "）—— 内容可能被中间人篡改，引用前核对")
                for p in base:
                    if p.code in fill:
                        p.eps_ntm, p.ntm_basis = fill[p.code]
                kept = [p for p in base if p.eps_ntm is not None and p.price]
                by_kind[k] = kept
                selection[k] = [row for row in selection.get("pe", []) if row[0] in {p.code for p in kept}]
                if len(kept) < relval.MIN_BAND:
                    ntm_short = True
                    sel_notes.append("PE(NTM)：一致预期覆盖不足（PE 可比中有本年与下一年预期的不足四家），不适用")
                else:
                    sel_notes.append("PE(NTM)：沿用 PE 的可比名单，只保留有一致预期的公司")
                continue
            picked, rows, note = relval.select_by_drivers(k, pool, tgt, rel=rel)
            if picked:
                by_kind[k], selection[k] = picked, rows
                sel_notes.append(note)
            else:
                by_kind[k] = comps
                sel_notes.append(f"{note}，退回按市值近邻名单")
        bands, cnotes = relval.comps_bands(comps, tgt, shares, kinds=kinds, comps_by_kind=by_kind)
        if ntm_short:
            cnotes = [n for n in cnotes if not (n.startswith("PE(NTM)") and "不足四家" in n)]
        regs = {k: relval.regress(k, pool, tgt, shares) for k in relval.REG_SPEC}
        for g in regs.values():
            g.expanded = xlabel if extra else ""
        res = relval.RelvalResult(
            as_of=as_of, price=price, shares=shares, target=tgt, comps=bands,
            comps_notes=sel_notes + cnotes, regs=regs, sample_size=len(sample),
            industry=r.peer_set.classification.used_path,
            sample_notes=notes, comps_peers=comps, comps_by_kind=by_kind, selection=selection, by_business=bool(rel))
    except relval_data.RelvalUnavailable as e:
        return None, [f"相对估值（{e}）"]
    except Exception as e:                                  # noqa: BLE001
        return None, [f"相对估值（{e.__class__.__name__}: {str(e)[:160]}）"]
    skipped = [f"相对估值：{n}" for n in sel_notes if "退回" in n or "证书校验失败" in n]
    skipped += [f"相对估值：{n}" for n in cnotes]
    skipped += [f"相对估值：回归 {relval.REG_SPEC[k][2]} 不可用 —— {g.why}"
                for k, g in regs.items() if not g.usable]
    return res, skipped


def _history_valuation(code: str, r, as_of: date):
    """近五年自身历史估值分位，算出来就入账。返回 (结果或 None, 清单条目)，不抛出。

    **只在估值阶段调用**：判断项阶段的账本里没有它，它就进不了定价（用户 2026-12-22：只作参考）。
    """
    from ir_agent.operators import hist_pctl
    from ir_agent.operators.ttm import latest_visible
    from ir_agent.sources import valuation_history
    from ir_agent.sources.fetch_status import SourceError

    try:
        days, sid = valuation_history.fetch(code, as_of, r.store)
        facts = r.ledger._facts                              # noqa: SLF001
        equity = [f for (k, _), fs in facts.items() if k == "equity_attr_parent" for f in fs if f.as_of <= as_of]
        pe = max((f for (k, _), fs in facts.items() if k == "pe_ttm" for f in fs if f.as_of <= as_of),
                 key=lambda f: f.period, default=None)
        h = hist_pctl.compute(days, equity, as_of, pe, latest_visible(r.ledger, "net_profit_ttm", as_of))
    except SourceError as e:
        return None, [f"自身历史估值（{e}，建议稍后重跑）"]
    except Exception as e:                                  # noqa: BLE001 —— 只作参考，不能拖垮研报
        return None, [f"自身历史估值（{e.__class__.__name__}: {str(e)[:160]}）"]
    if not h.stats:
        return None, [f"自身历史估值（{h.why}）"]
    for f in h.facts(sid):
        r.ledger.put(f)
    return h, [f"自身历史估值提醒：{a}" for a in h.alerts]


def _save_write_inputs(out: Path, r, evidence, texts, *, strict: bool = False) -> str:
    """存下写研报这一步的全部输入，供只重写研报时使用。存不下来只返回一句说明，不影响出研报；
    `strict`（专门为存文件而跑）时照常抛出。"""
    from ir_agent import write_inputs
    (Path(out) / write_inputs.FILE).unlink(missing_ok=True)      # 上一次的与这次的估值对不上，不能留下
    try:
        write_inputs.save(out, r, texts, evidence, _id_kw(r)["sections_pages"])
    except Exception as e:                                  # noqa: BLE001 —— 只供重写试验用，不能拖垮研报
        if strict:
            raise
        return f"写作输入未存下（{e.__class__.__name__}: {str(e)[:120]}），这份研报不能只重写、不重算"
    return ""


def _write_full_report(code, r, brief, model, dcf_res, out=None, caveat="",
                       relval_summary="", ck_notes: list[str] | None = None, *, head="", appendix="",
                       freeze_only=False):
    """在简报之上补出完整研报 —— 第 8 节要拿估值结果与前面各节对账。

    `head`、`appendix`（研报首尾由代码写的部分）只随写作输入一起存下，这里不拼。
    `freeze_only`：存下写作输入就返回，不调模型。"""
    from ir_agent import citable, compose, driver_effects, excerpts, final_review, materials, outside, parallel, plan_table, review_prompts, revision
    from ir_agent import shared, write_inputs
    from ir_agent.analyst import FactCatalog, write_body

    flow = compose.flow()    # 写错了在花钱之前就报

    if out is not None:      # 上一次运行留下的回写产物与这次无关；撰写本身失败也不能留给产物清单
        (Path(out) / f"争议记录_{revision.MODULE}.md").unlink(missing_ok=True)
        (Path(out) / revision.LOOP_JSON).unlink(missing_ok=True)
        for name in (f"争议记录_{final_review.REPORT_MODULE}.md", final_review.REPORT_LOOP_JSON,
                     final_review.file_name(final_review.REPORT)):
            (Path(out) / name).unlink(missing_ok=True)
        if flow != compose.CHAPTERS:                      # 这次不分章写，上次的写作记录就不是这份研报的
            (Path(out) / compose.RECORD).unlink(missing_ok=True)

    evidence = _build_evidence(r, code)
    if out is not None and getattr(r, "frozen_evidence", None) is None:      # 重写时读的就是它，不再存一遍
        note = _save_write_inputs(out, r, evidence, write_inputs.Texts(
            brief=brief, valuation=dcf_res.summary(), relval=relval_summary, caveat=caveat, head=head,
            appendix=appendix), strict=freeze_only)
        if note and ck_notes is not None:
            ck_notes.append(note)
    if freeze_only:
        return None, 0.0, "", "", ""
    client, plan = _client_for(out, "value", model=model), None
    if flow == compose.CHAPTERS:      # 外部数字先进引用区，清单、辩论、改稿、终审、脚注才看得到同一份
        try:
            got = outside.collect(r, client, code=code, model=models.resolve(model, "default"),
                                  store=parallel.Store(Path(out) / compose.STORE) if out is not None else None)
        except ClaudeCliError as e:
            return None, client.total_cost_usd, f"完整研报（挑外部数字时中断，{e.__class__.__name__}: {str(e)[:160]}）", "", ""
        if ck_notes is not None:
            ck_notes.append(got.note())
        plan, pfail = plan_table.attach(out, r.ledger, r.as_of, anchor=getattr(r, "anchor_y1", None), appendix=appendix)
        if pfail and ck_notes is not None:
            ck_notes.append(pfail)
    else:
        outside.clear(r.ledger)       # 旧写法不用；上次分章写留下的也不能混进来
        if getattr(r.ledger, "cites", None) is not None:
            r.ledger.cites.rebuild(plan_table.PREFIX, [])
    if getattr(r.ledger, "cites", None) is not None and out is not None:
        citable.save(r.ledger, Path(out))
    cat = FactCatalog.from_ledger(r.ledger, period=r.period, as_of=r.as_of,
                                  extra_periods=_catalog_periods(r), history=True)
    cat.evidence = evidence
    if plan is not None:
        cat.assumed = plan_table.prompt(plan)
    # 前序材料包（spec 5.8）：撰写者与辩论三方、回写拿**同一份**（研报阶段：门①②③ 全部文件）。
    # 材料是增益，读不出来不能毙掉研报 —— 退回只给简报的旧行为并如实说明。
    try:
        pack, dnotes = materials.build_pack(out, r.ledger, r.as_of, stage="report", **_id_kw(r))
    except Exception as e:                                  # noqa: BLE001
        pack, dnotes = "", [f"前序材料包未生成（{e.__class__.__name__}: {str(e)[:160]}）"]
    if pack and flow == compose.CHAPTERS:                   # 材料里的悲观、乐观是收窄前的，先说清口径
        pack = plan_table.RAW_NOTE + pack
    # 退路上辩论三方同样拿到争议说明（与撰写者一致）
    dmat = pack or review_prompts.DISPUTE_NOTE
    valuation = (dcf_res.summary() + ("\n\n" + relval_summary if relval_summary else "")
                 + ("\n\n" + caveat if caveat else ""))
    drivers, read = "", []
    if flow == compose.CHAPTERS:      # 写作时看到的估值说明和附录，辩论、改稿、终审也要看到，否则会把有依据的话当成编的
        drivers, dfail = driver_effects.load(out, r.ledger, r.as_of, anchor=getattr(r, "anchor_y1", None), appendix=appendix)
        if dfail and ck_notes is not None:
            ck_notes.append(dfail)
        read = excerpts.pool(evidence.corpus, out, r.as_of)
        dmat += compose.after_notes(valuation, drivers, appendix, excerpts.md(read))
    context = pack or _with_dispute_note(f"**已完成的分析简报**\n\n{brief}")
    facts = getattr(cat, "render_for_prompt", lambda: "")()
    # 撰写者、辩论三方、改稿各轮都带同一份材料包与事实目录：放进一个材料会话（默认关闭，2026-12-21）
    talk = shared.wrap(client, [pack, facts])
    # 改稿单独一个角色；与默认模型相同时直接用 talk（保住材料会话）
    patch = (_client_for(out, "value-patch", role="patch", model=model)
             if models.resolve(model, "patch") != models.resolve(model, "default") else None)

    final, final_model = _final_client(out, "value-final", "final_report", model)

    def cost() -> float:
        return sum(c.total_cost_usd for c in (client, patch, final) if c is not None)
    # 阶段④ 检查点（2026-12-18，NVDA-1216 回写撞额度）：指纹覆盖撰写与辩论的全部输入
    steps, save_step = _stage4_resume(out, code, brief, valuation, context, dmat, model, ck_notes,
                                      catalog=facts,
                                      as_of=str(getattr(r, "as_of", "")), flow=flow)
    try:
        if "draft" in steps:
            full = steps["draft"]
        elif flow == compose.CHAPTERS:
            full = compose.write_report(cat, talk, code=code, period=r.period, as_of=r.as_of, context=context, drivers=drivers, plan=plan, read=read,
                                        valuation=valuation, out=out, model=models.resolve(model, "default"),
                                        notes=ck_notes)
            if save_step is not None:
                save_step("draft", full)
        else:
            print("撰写完整研报（含估值一节）…", file=sys.stderr)
            full, _ = write_body(cat, talk, code=code, period=r.period,
                                 valuation_summary=valuation,
                                 # 争议说明在材料包里（规则之后），退回简报时才在这里补
                                 context=context)
            if save_step is not None:
                save_step("draft", full)
        # **估值结论同样要过证伪环节。** 辩论此前只跑在第一阶段的简报上，
        # 而第二阶段把 DCF 结果写进第 8 节就直接产出 —— 整条链上最需要被
        # 质疑的一层反而没有质疑者。实测代价（生益科技）: 总股本错一个数量
        # 级，每股内在价值算出 2507 万元、结论从「低估」翻成「高估 59%」，
        # 而三表勾稽、140 格复算、健全性检查、引文审计四道闸门全部放行 ——
        # 它们都在模型内部查一致性。质疑者是唯一被要求「找出站不住的地方」
        # 的角色，荒谬的量级恰恰是最容易被看出来的那种站不住。
        full, _upheld, debate_md, dnote = _debate_and_revise(
            cat, full, talk, r.period, materials=dmat,
            material_notes=None if "debate" in steps else dnotes, out=out,
            resume=steps, save_step=save_step, patch=patch, **({"sources": dmat} if flow == compose.CHAPTERS else {}))
        # 终审（2026-12-22）：之后只剩人看。它自己的失败都在里面兜住，不影响已写好的正文
        full, rec = final_review.report_step(
            # 终审查出的致命由默认模型改、默认模型复查（用户 2026-12-22）；便宜的 `patch` 只管辩论回写
            cat, full, final=final, model=final_model, judge=talk, writer=talk, materials=dmat, facts=facts,
            handled=[c.get("passage", "") for c in (steps.get("debate") or {}).get("challenges", [])],
            out=out, resume=steps, save_step=save_step, fix_reminders=flow == compose.CHAPTERS)
        if flow == compose.CHAPTERS:
            full = compose.finish(cat, talk, full, draft=steps.get("draft", full), context=dmat, period=r.period, as_of=r.as_of, out=out,
                                  plan=plan, model=models.resolve(model, "default"), notes=ck_notes)
        if out is not None:
            _write_final_record(rec, Path(out), {}, ck_notes)
        return full, cost(), "", debate_md, dnote
    except (AnalystRefused, ClaudeCliError) as e:
        dumped = _dump_refused(out, getattr(e, "raw", ""), WRITE_FAILED_REPORT) if out else ""
        tail = f"（最后一稿已落盘：{dumped}）" if dumped else ""
        return None, cost(), \
            f"完整研报（{e.__class__.__name__}: {str(e)[:160]}）{tail}", "", "\n".join(dnotes)


def _ck_valid_steps(steps: dict) -> tuple[dict, str]:
    """逐步校验检查点内容（终审：字段缺失或类型不对时此前直接 traceback）。返回 (可用的前缀步骤, 坏在哪一步)；
    坏的那一步和之后的都丢掉、重做。"""
    from ir_agent import revision
    ok: dict = {}
    if "draft" not in steps:
        return ok, ""
    if not isinstance(steps["draft"], str):
        return ok, "研报初稿"
    ok["draft"] = steps["draft"]
    if "debate" not in steps:
        return ok, ""
    dj = steps["debate"]
    try:
        assert isinstance(dj, dict) and isinstance(dj["summary"], str) and isinstance(dj["upheld"], int)
        [Challenge.from_json(x) for x in dj["challenges"]]
    except (AssertionError, KeyError, TypeError, ValueError):
        return ok, "成稿辩论"
    ok["debate"] = dj
    if "revised" not in steps:
        return ok, ""
    rv = steps["revised"]
    allowed = {f"争议记录_{revision.MODULE}.md", revision.LOOP_JSON}   # 只写回已知的两个文件名
    if not (isinstance(rv, dict) and isinstance(rv.get("body"), str) and isinstance(rv.get("note", ""), str)
            and isinstance(rv.get("files", {}), dict)
            and all(k in allowed and isinstance(v, str) for k, v in (rv.get("files") or {}).items())):
        return ok, "辩论回写"
    ok["revised"] = rv
    from ir_agent import final_review
    for key, name in (("final", "研报终审"), ("final_revised", "终审改稿")):
        if key not in steps:
            return ok, ""
        if not final_review.valid_ck(key, steps[key]):
            return ok, name
        ok[key] = steps[key]
    return ok, ""


def _stage4_resume(out, code, brief, valuation, context, dmat, model, ck_notes, catalog="", as_of="", flow=""):
    """读阶段④ 检查点，返回 (已完成的步骤, 存步骤的回调)。没有产物目录时不做检查点。"""
    from ir_agent import stage4_ckpt as CK
    if out is None:
        return {}, None
    js = Path(out) / ASSUMPTIONS_JSON
    assumptions = js.read_text(encoding="utf-8") if js.exists() else ""
    # 指纹含撰写者看到的事实目录（账本数值）：重抓快照、修了解析代码，账本值变了就不复用旧稿（终审）
    from ir_agent import compose, sentences
    fp = CK.fingerprint(f"split{sentences.SPLIT_VERSION}", code, as_of, assumptions, brief or "", valuation, context, dmat, catalog,
                        models.resolve(model, "default"), *([flow] if flow == compose.CHAPTERS else []))
    steps, status = CK.load(Path(out), fp)
    notes = ck_notes if ck_notes is not None else []
    where = Path(out) / CK.CKPT
    bad = ""
    if status == "mismatch":
        notes.append("阶段④ 检查点：与本次输入不一致（判断项、简报、估值、账本或材料包变了），已作废、从头撰写")
    elif status == "corrupt":
        notes.append("阶段④ 检查点：文件读不出，已作废、从头撰写")
    steps, bad = _ck_valid_steps(steps) if status == "match" else ({}, "")
    if steps:                                 # 先校验、再说沿用了哪几步（坏掉的步骤不算沿用）
        done = [n for k, n in (("draft", "研报初稿"), ("debate", "成稿辩论"), ("revised", "辩论回写")) if k in steps]
        # 终审换了模型或关掉时，存着的那次不会被沿用，不能说成沿用
        if (steps.get("final") or {}).get("model") == models.resolve(model, "final_report"):
            done += [n for k, n in (("final", "研报终审"), ("final_revised", "终审改稿")) if k in steps]
        notes.append(f"阶段④ 检查点：沿用上次运行的{'、'.join(done)}（不再调用模型）；"
                     f"要从头写请删 {where}")
        print(f"沿用检查点：{'、'.join(done)}", file=sys.stderr)
    if bad:
        notes.append(f"阶段④ 检查点：内容不完整（从「{bad}」起），已从这一步起重做")
    warned: list = []

    def save_step(key, value):
        steps[key] = value
        try:
            CK.save(Path(out), fp, steps)
        except OSError as e:                 # 写盘失败不能在付过钱的调用之后崩；只是下次续跑不了
            if not warned:
                warned.append(1)
                notes.append(f"阶段④ 检查点：写盘失败（{e.__class__.__name__}: {str(e)[:80]}），"
                             "本次结果不受影响，下次无法从断点续跑")
    return steps, save_step


def report(outcome: ResearchOutcome, out_dir: str | None = None,
           year: int | None = None) -> None:
    print()
    print(outcome.summary())
    acts = next_actions(outcome.stage, outcome.code,
                        outcome.artifacts.get("假设模板"),
                        out_dir=out_dir, year=year, phase=outcome.phase)
    if acts:
        print("\n下一步：")
        for i, act in enumerate(acts, 1):
            print(f"  {i}. {act}")
