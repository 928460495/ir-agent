"""分主题收集（2026-12-28）：三个 agent 同时上网找资料，宏观、战略、产业链各一个（用户决定最多三个，省 token）。

以前也是三个，但一个主题只要有一篇就算够，打不开的网址也不告诉它，试跑里 51 个主题有 13 个只有一篇。现在：

- 主题清单只有一份（`topics`）：七个固定主题（客户并在上下游价格与供需里；美股单列，共八个）、最多两个行业专属主题、一个行业多年数据。
  行业指南以后往 `extra` 里填主题名和要找什么；没有指南时由产业链那个 agent 自己定最多两个。
- 每个 agent 交出网址，代码去打开。有主题不够数，就把打不开的网址和原因告诉它，请它只补那几个主题，最多再找一次。
  一般主题至少两篇；多年数据有一份官方的多年资料就够，缺的年份留空，不拼不补。
- 每个 agent 做完就存（`topics.json`），额度中断后重跑只补没做完的。全部做完后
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
NEED, EXTRA_MAX, ASK = 2, 2, 2                 # 一般主题至少几篇；行业专属主题最多几个；一个 agent 最多找几次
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


# ══ 一个 agent：一个模块的全部主题 ══

_AGAIN = """

**你上一次找的还不够。** 只补下面这几个主题，别的主题不要再给：
{short}
{failed}{have}请换别的网页再找，不要重复上面的网址；同一份资料可以给别的官方转载页或 PDF。确实没有就不要输出那个主题的行。
"""


def _prompt(module: str, ts: list[Topic], **kw) -> str:
    return openweb.topic_prompt(openweb.MODULE_NAME[module], {t.name: t.guide for t in ts if not t.free}, extra=any(t.free for t in ts), **kw)


def _got(t: Topic, docs, names: set[str]) -> int:
    """这个主题够格的篇数。行业专属主题的名字是 agent 起的：不在清单里的都算它的。"""
    return sum(1 for d in docs if (d.slot not in names if t.free else d.slot == t.name) and (not t.official or d.tier is Tier.OFFICIAL))


def _collect(module: str, ts: list[Topic], client, *, fallback, as_of: date, kw: dict) -> dict:
    """一个 agent 的全部工作。只用自己的临时资料库，不碰共用的，返回能写成 JSON 的结果。"""
    mine, res, per = Corpus(as_of=as_of), openweb.OpenWebResult(), {}
    cap = openweb.PER_SLOT
    slots, names = tuple(t.name for t in ts if not t.free), {t.name for t in ts if not t.free}
    most = cap * (len(slots) + (EXTRA_MAX if any(t.free for t in ts) else 0))
    shared = {t.name for t in ts if t.shared}
    base = _prompt(module, ts, as_of=as_of, **kw)
    failed: list[str] = []

    def ask(who, prompt: str) -> None:
        openweb._ingest(who(prompt), slots, res, mine, as_of, per, cap, most, module, failed=failed, sheets=(HISTORY,))
        keep = set(res.extra_slots[:EXTRA_MAX]) | names              # 行业专属主题只收前两个
        res.docs = [replace(d, module="") if d.slot in shared else d for d in res.docs if d.slot in keep]
        mine.docs = list(res.docs)
        res.extra_slots = res.extra_slots[:EXTRA_MAX]

    def short() -> list[Topic]:
        return [t for t in ts if _got(t, res.docs, names) < t.need]

    ask(client, base)
    askers = [client] * (ASK - 1) + ([fallback] if fallback is not None else [])
    for who in askers:
        if not (lack := short()):
            break
        want = "\n".join(f"- {t.name}：至少 {t.need} 篇{'官方' if t.official else ''}能打开的资料，现在有 {_got(t, res.docs, names)} 篇" for t in lack)
        bad = "这些网址用不了：\n" + "\n".join(f"- {x[:300]}" for x in failed[-12:]) + "\n" if failed else ""
        have = "已经有的：\n" + "\n".join(f"- {d.title}　{d.url}" for d in res.docs) + "\n" if res.docs else ""
        before = {t.name: _got(t, res.docs, names) for t in lack}
        try:
            ask(who, _prompt(module, lack, as_of=as_of, **kw) + _AGAIN.format(short=want, failed=bad, have=have))
        except Exception as e:                                      # noqa: BLE001
            if parallel.hopeless(e):                                # 额度、登录：这一批没做完，不能存成做完了
                raise
            res.search_failed.append(f"{openweb.MODULE_NAME[module]}再找一次：检索调用失败（{e.__class__.__name__}: {str(e)[:80]}）")
        else:
            if who is fallback and who is not client:
                res.refilled = [t.name for t in lack if _got(t, res.docs, names) > before[t.name]]
    res.missing_slots = [t.name for t in ts if not t.free and not any(d.slot == t.name for d in res.docs)]
    out = openweb.dump(res)
    out["short"] = [t.name for t in short() if not t.free and t.name not in res.missing_slots]
    return out


# ══ 三个 agent ══

@dataclass
class Collected:
    notes: list[str]
    halted: BaseException | None = None        # 额度用完、登录过期：做完的已存，调用方停下，重跑只补没做完的


def run(client, *, code: str, company: str, industry: str, as_of: date, out: Path, context: dict[str, str] | None = None,
        fallback=None, model: str = "", extra: dict[str, str] | None = None) -> Collected:
    """收集全部主题，写出 `openweb_<模块>.json`。文件写齐之后，各模块照原来的办法读回。"""
    todo = {m: [t for t in topics(code, extra) if t.module == m] for m in openweb.MODULES}
    kw = dict(code=code, company=company, industry=industry, context=context or {})
    jobs = [parallel.Job(openweb.MODULE_NAME[m], fingerprint(model, _prompt(m, ts, as_of=as_of, **kw), str([(t.name, t.need, t.official) for t in ts]),
                                                             str((ASK, fallback is not None))),
                         lambda m=m, ts=ts: _collect(m, ts, client, fallback=fallback, as_of=as_of, kw=kw))
            for m, ts in todo.items()]
    done = parallel.run(jobs, store=parallel.Store(Path(out) / STORE), label="收集·")
    if done.halted is not None:
        return Collected([f"开放网络资料采集：{done.note()}"], done.halted)
    _write(todo, done, as_of, Path(out))
    short = [x for g in done.results.values() for x in g["short"]]
    return Collected([f"开放网络资料采集：这些主题找了 {ASK} 次仍不够数：{'、'.join(short)}"] if short else [])


def _write(todo: dict[str, list[Topic]], done: parallel.Outcome, as_of: date, out: Path) -> None:
    """合到一起。同一篇被不同模块找到时，三个模块都看得到，不会只归先找到的那个。"""
    parts = {m: openweb.OpenWebResult() for m in openweb.MODULES}
    seen: dict[str, tuple[str, int]] = {}
    for m, ts in todo.items():
        name = openweb.MODULE_NAME[m]
        if name not in done.results:
            parts[m].search_failed.append(f"{name}：检索没做成（{_why(done.failed.get(name))}）")
            parts[m].missing_slots = [t.name for t in ts if not t.free]
            continue
        parts[m] = res = openweb.restore(done.results[name], Corpus(as_of=as_of))
        docs, res.docs = res.docs, []
        for d in docs:
            if d.url in seen:
                was, i = seen[d.url]
                if (old := parts[was].docs[i]).module != d.module:
                    parts[was].docs[i] = replace(old, module="")
                continue
            seen[d.url] = (m, len(res.docs))
            res.docs.append(d)
    for m, res in parts.items():
        openweb.save(res, out / f"openweb_{m}.json")


def _why(e: BaseException | None) -> str:
    return f"{e.__class__.__name__}: {str(e)[:80]}" if e is not None else "没有开始"
