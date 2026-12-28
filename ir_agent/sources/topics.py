"""分主题收集（2026-12-28）：每个主题一个 agent 上网找资料，几个同时进行。

以前宏观、战略、产业链各由一个 agent 收集，一次要查两三类，试跑里 51 个主题有 13 个只有一篇。现在：

- 主题清单只有一份（`topics`）：七个固定主题（客户并在上下游价格与供需里；美股单列，共八个）、最多两个行业专属主题、一个行业多年数据。
  行业指南以后往 `extra` 里填主题名和要找什么，就各有各的 agent；没有指南时由一个 agent 自己定最多两个。
- 每个 agent 交出网址，代码去打开。不够数就把打不开的网址和原因告诉它，请它换别的网址再找一次。
  一般主题至少两篇；多年数据有一份官方的多年资料就够，缺的年份留空，不拼不补。
- 每个主题做完就存（`topics.json`），额度中断后重跑只补没做完的。全部做完后由调用方按清单顺序一次放进资料库，
  写成原来的 `openweb_<模块>.json`，所以后面各步、各阶段的读法都不变。

`IR_COLLECT=topics` 打开；不设就是原来的按模块收集。
"""
from __future__ import annotations

import os
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path

from ir_agent import parallel
from ir_agent.sources import openweb
from ir_agent.sources.external import Corpus, Tier
from ir_agent.stage4_ckpt import fingerprint

ENV, MODULES, TOPICS = "IR_COLLECT", "modules", "topics"
STORE = "topics.json"
NEED, EXTRA_MAX, ASK = 2, 2, 2                 # 一般主题至少几篇；行业专属主题最多几个；同一个 agent 最多找几次
EXTRA, HISTORY = "行业专属主题", "行业多年数据"
# 多年数据的要求。2026-12-28 逐个打开过：国家统计局近年的年鉴表是图片，部委公报的五年图也是图片；美国商务普查局、
# 运输统计局、医疗保险中心的历史表多为 Excel。代码读得了网页文字、PDF 文字层和 .xlsx（`workbook`，只有这个主题收），所以要写明哪些地方的数字读得到。
_HISTORY = ("能看出本行业长期变化的多年数据：销量或产量、价格、市场规模、产能、集中度、主要成本，至少连续五年，十年以上更好。"
            "优先给一份就列出多年数字的官方资料，一份就够；口径中途变过的写明哪一年变；没有的年份空着，不要拿别的口径去补。"
            "年份数字必须在网页正文、PDF 的文字或 .xlsx 表格里（这个主题可以直接给 .xlsx 文件的网址）："
            "图片、旧格式 .xls、压缩包、要点选条件才出数的查询页，代码都读不到，不要给。"
            "{where}不要给只有最近一期、没有往年数的解读文章。下面「给最近一期」的要求对这个主题不适用")
HISTORY_GUIDE_CN = _HISTORY.format(where=(
    "**先找**：统计局与行业主管部门（工信部、发改委、能源局、交通运输部、农业农村部、商务部、药监局、海关等）的长期回顾、"
    "发展报告、行业规划和白皮书，省市统计局年鉴里「主要年份」的网页表格；国家统计局近年年鉴的表是图片，不要给。"
    "**没有一份列出多年的**，就给同一部门同一份年度统计公报的不同年份，隔一年给一份（每份都有当年数和上年同比）。"
    "**再补一份**口径更细的：行业协会的历年数据页，或同行近年的招股说明书（巨潮资讯网，「行业基本情况」一节常列多年数字并注明来源）；"
    "这类不算官方资料，不能代替上面的。"))


def flow() -> str:
    """用哪种收集办法。写错了直接报错，不悄悄退回旧办法。"""
    v = os.environ.get(ENV, "").strip() or MODULES
    if v not in (MODULES, TOPICS):
        raise ValueError(f"{ENV}={v} 读不懂，只能是 {MODULES} 或 {TOPICS}")
    return v


@dataclass(frozen=True)
class Topic:
    name: str
    module: str                 # 存进哪个 `openweb_<模块>.json`
    guide: str                  # 这个主题要回答什么
    need: int = NEED            # 至少几篇才算够
    official: bool = False      # 够不够只数官方资料
    shared: bool = False        # 三个模块都看得到
    free: bool = False          # 主题名由 agent 自己定（没有行业指南时的行业专属主题）


def topics(code: str, extra: dict[str, str] | None = None) -> list[Topic]:
    """这家公司的主题清单。`extra`：{主题名: 要找什么}，来自行业指南，最多取两个。"""
    guide = openweb.THEME_GUIDE_CN
    out = [Topic(s, m, guide[s]) for m in openweb.MODULES for s in openweb.module_slots(m, code)]
    if extra:
        out += [Topic(k, "value_chain", v) for k, v in list(extra.items())[:EXTRA_MAX] if k not in guide and k != HISTORY]
    else:
        out.append(Topic(EXTRA, "value_chain", "", need=1, free=True))
    return out + [Topic(HISTORY, "value_chain", HISTORY_GUIDE_CN, need=1, official=True, shared=True)]


# ══ 一个主题 ══

_AGAIN = """

**你上一次找的还不够。** 这个主题要至少 {need} 篇{official}能打开的资料，现在有 {got} 篇。
{failed}{have}请换别的网页再找，不要重复上面的网址；同一份资料可以给别的官方转载页或 PDF。确实没有就什么都不要输出。
"""


def _prompt(t: Topic, **kw) -> str:
    return openweb.topic_prompt(t.name, "" if t.free else t.guide, **kw)


def _enough(t: Topic, docs) -> int:
    return sum(1 for d in docs if not t.official or d.tier is Tier.OFFICIAL)


def _collect(t: Topic, client, *, fallback, as_of: date, kw: dict) -> dict:
    """一个 agent 的全部工作。只用自己的临时资料库，不碰共用的，返回能写成 JSON 的结果。"""
    mine, res, per = Corpus(as_of=as_of), openweb.OpenWebResult(), {}
    cap = openweb.PER_SLOT
    slots, most = (() if t.free else (t.name,)), cap * (EXTRA_MAX if t.free else 1)
    base = _prompt(t, as_of=as_of, **kw)
    failed: list[str] = []

    def ask(who, prompt: str) -> None:
        openweb._ingest(who(prompt), slots, res, mine, as_of, per, cap, most, "" if t.shared else t.module, failed=failed, sheets=t.name == HISTORY)
        if t.free and len(res.extra_slots) > EXTRA_MAX:             # 只收前两个主题
            keep = set(res.extra_slots[:EXTRA_MAX])
            res.docs = [d for d in res.docs if d.slot in keep]
            mine.docs = list(res.docs)
            res.extra_slots = res.extra_slots[:EXTRA_MAX]

    ask(client, base)
    askers = [client] * (ASK - 1) + ([fallback] if fallback is not None else [])
    for who in askers:
        if (got := _enough(t, res.docs)) >= t.need:
            break
        bad = "这些网址用不了：\n" + "\n".join(f"- {x[:300]}" for x in failed[-12:]) + "\n" if failed else ""
        have = "已经有的：\n" + "\n".join(f"- {d.title}　{d.url}" for d in res.docs) + "\n" if res.docs else ""
        try:
            ask(who, base + _AGAIN.format(need=t.need, official="官方" if t.official else "", got=got, failed=bad, have=have))
        except Exception as e:                                      # noqa: BLE001
            if parallel.hopeless(e):                                # 额度、登录：这个主题没做完，不能存成做完了
                raise
            res.search_failed.append(f"{t.name}再找一次：检索调用失败（{e.__class__.__name__}: {str(e)[:80]}）")
        else:
            if who is fallback and who is not client and _enough(t, res.docs) > got:
                res.refilled = [t.name]
    if not t.free and not res.docs:
        res.missing_slots = [t.name]
    out = openweb.dump(res)
    out["enough"] = _enough(t, res.docs) >= t.need
    return out


# ══ 全部主题 ══

@dataclass
class Collected:
    notes: list[str]
    halted: BaseException | None = None        # 额度用完、登录过期：做完的已存，调用方停下，重跑只补没做完的


def run(client, *, code: str, company: str, industry: str, as_of: date, out: Path, context: dict[str, str] | None = None,
        fallback=None, model: str = "", extra: dict[str, str] | None = None) -> Collected:
    """收集全部主题，写出 `openweb_<模块>.json`。文件写齐之后，各模块照原来的办法读回。"""
    todo = topics(code, extra)
    kw = dict(code=code, company=company, industry=industry, context=context or {})
    jobs = [parallel.Job(t.name, fingerprint(model, _prompt(t, as_of=as_of, **kw), str((t.need, t.official, ASK, fallback is not None))),
                         lambda t=t: _collect(t, client, fallback=fallback, as_of=as_of, kw=kw))
            for t in todo]
    done = parallel.run(jobs, store=parallel.Store(Path(out) / STORE), label="收集·")
    if done.halted is not None:
        return Collected([f"开放网络资料采集：{done.note()}"], done.halted)
    _write(todo, done, as_of, Path(out))
    short = [t.name for t in todo if not t.free and (g := done.results.get(t.name)) and g["docs"] and not g["enough"]]
    return Collected([f"开放网络资料采集：这些主题找了 {ASK} 次仍不够数：{'、'.join(short)}"] if short else [])


def _write(todo: list[Topic], done: parallel.Outcome, as_of: date, out: Path) -> None:
    """按清单顺序合到一起。同一篇被不同模块的主题找到时，三个模块都看得到，不会只归先找到的那个。"""
    parts = {m: openweb.OpenWebResult() for m in openweb.MODULES}
    seen: dict[str, tuple[str, int]] = {}
    for t in todo:
        res = parts[t.module]
        if t.name not in done.results:
            res.search_failed.append(f"{t.name}：检索没做成（{_why(done.failed.get(t.name))}）")
            if not t.free:
                res.missing_slots.append(t.name)
            continue
        got = openweb.restore(done.results[t.name], Corpus(as_of=as_of))
        for d in got.docs:
            if d.url in seen:
                m, i = seen[d.url]
                old = parts[m].docs[i]
                if old.module and old.module != d.module:
                    parts[m].docs[i] = replace(old, module="")
                continue
            seen[d.url] = (t.module, len(res.docs))
            res.docs.append(d)
        for f in ("missing_slots", "refilled", "search_failed", "extra_slots"):
            getattr(res, f).extend(x for x in getattr(got, f) if x != HISTORY or f != "extra_slots")
        for x in got.fetch_failed_reasons:
            if x.split("：", 1)[-1] not in {y.split("：", 1)[-1] for y in res.fetch_failed_reasons}:
                res.fetch_failed_reasons.append(x)
        for f in ("fetch_failed", "model_dated", "host_check_degraded"):
            setattr(res, f, getattr(res, f) + getattr(got, f))
    for m, res in parts.items():
        openweb.save(res, out / f"openweb_{m}.json")


def _why(e: BaseException | None) -> str:
    return f"{e.__class__.__name__}: {str(e)[:80]}" if e is not None else "没有开始"
