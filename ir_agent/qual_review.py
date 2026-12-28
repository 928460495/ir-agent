"""第一次调用三个定性模块（宏观定性、战略分析、产业链）的审核引擎（子项目四，
spec `2026-10-17-qualitative-judge-design.md`）。

**为什么要有它。** 三个模块是同一套写法、同一类代码闸门：可选词、条数、账本外
数字、依据必须逐字出自原文 —— 不过就重试，三次仍不过整节缺失。中国巨石
（600176）第一次调用：五力引了研报，连挂三次，战略分析整节空着。用户决定：
三个模块都改由审核者审核，**沿用各模块的方法论**，只改审核标准。

**流程走统一审核循环**（`review_loop`，spec 5.3、5.6a）：撰写者交稿 → 代码读数、核对
出处与数字（致命项并入审核）→ 审核者按清单逐条作答（四级结论、致命必附建议与句号）→
有致命带建议退回，第 2、3 轮撰写者只按句出补丁；三轮仍有致命 → 升级（亲改 → 第二审核者
→ 争议记录），**不再停下**；审核者答不全 → `ReviewStop`。各模块的读数、事实、清单、
规则由模块自己给，这里只管构造 `Stage`。
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re

from ir_agent import assume_review as AR
from ir_agent import methodology_review as MR
from ir_agent import review_loop as RL
from ir_agent import review_prompts as RP
from ir_agent import sentences as S
from ir_agent.basis import Basis, InvalidBasis
from ir_agent.methodology_review import ReviewIncomplete, ReviewResult, Verdict

ReviewStop = AR.ReviewStop
Round = AR.Round
MAX_ROUNDS = 3
JUDGE_TRIES = MR.JUDGE_TRIES

_REF = re.compile(r"\[\[[^\]]+\]\]")
_QUOTE = re.compile(r"[「\"'“](.+?)[」\"'”]", re.DOTALL)
_TITLE = re.compile(r"《([^》]{2,})》")
_PARAPHRASE = re.compile(r"转述|综合")

# 撰写者提示词里统一的依据写法（三个模块共用，提示词稿 §1.3）。
BASIS_RULES = """**依据的三种写法**（任选其一，写在每行最后一段）：
- 账本占位符：`[[key@期间]]`（只能用资料里给出的）；
- 原文引用：`「原文」〔编号〕`，编号照抄资料前面标的那个（如 `〔D:0e344a〕`、`〔年报·核心竞争力分析〕`，整份年报写 `〔年报〕`）；能逐字就逐字，概括也可以，但意思不能走样，数字必须照抄；
- 转述/综合：`转述〔编号〕〔编号〕`—— 写明采纳了哪几篇资料，由人复核。
不要自己写文章标题、章节名或网址当出处，只写编号。
写「占比 / 比重」就给比例占位符，或同时给分子、分母两个占位符；不要只挂一个金额占位符。
代码会核对编号是否存在、数字能否在该资料里找到，结果交给审核者看。
区分事实与预测：机构的预测要写明是谁、何时的预测，不能写成既成事实。"""

# 撰写提示词里的依据段 + 数字写法（三个模块的撰写提示词都用这一段）。
WRITER_RULES = BASIS_RULES + "\n\n" + RP.NUMBER_RULES


def writer_rules(annual_tag: str = "年报") -> str:
    """撰写提示词的依据段 + 数字写法；美股传 `annual_tag="10-K"`，示例里的「年报」换成「10-K」。"""
    if annual_tag == "年报":
        return WRITER_RULES
    return WRITER_RULES.replace("年报", annual_tag)

# 第 1 轮的审核说明：循环自己在第 2、3 轮附上完整的补丁说明（`RP.REVIEW_NOTE`），第 1 轮
# 要的是全稿，所以只取它的前半（审核与句号的说明），不带「只输出改动」。
REVIEW_NOTE = (RP.REVIEW_NOTE.split("**只改被点名的句子**")[0]
               + "第 1 轮输出全稿；被退回后的第 2、3 轮，按退回时给的格式只输出补丁。\n")


_LEVELS_TEXT = """**四级结论**（只能用这四个词）：
- **通过**：逻辑完全正确，资料能够对得上；
- **提醒**：逻辑部分正确，资料对得上，但结论较为牵强；
- **致命**：逻辑完全无法支撑结论；
- **待采集**：逻辑正确，资料尚未采集到。"""


def make_rules(subject: str, what_to_judge: str) -> str:
    """审核规则提示词：各模块只写「每类判什么」，其余三个模块共用（四级定义、依据、
    数字与算式、描述里的数字、作答格式、补充）。说明一律用「类别名：」，不写成 `- [类别]` —— 那会被
    当成要作答的条目（子项目二的教训）。"""
    return f"""你是研究总监，正在审核一份**{subject}**稿子能不能用。你不直接改写，而是逐项
给结论、理由与修改建议 —— 有一项「致命」，撰写者就要按你的建议重写。代码不做判定：它
只把读到的内容、出处与数字的核对结果作为事实交给你，要不要紧由你判断。

{_LEVELS_TEXT}

提醒、致命、待采集**必须写理由**。凡涉及资料的判断，引原文「…」或账本占位符
[[key@期间]] —— 代码会核对你的引文能否在资料、账本里找到。

**每类要判什么**（下面用「类别名：」说明，作答时才写成 [类别]）：
{what_to_judge}

{RP.REVIEW_BASIS}
{RP.REVIEW_NUMBERS}
**描述里的数字**：描述会原样进入后续的辩论、简报与研报撰写，那里只允许占位符。描述里的
数字即使出处对得上，也判提醒，建议改成占位符或不带数字的说法；出处找不到的，代码已判致命。

{RP.REVIEW_FORMAT}
补充可以不写；补充判致命同样会退回修改。
"""


def review_tail(res) -> list[str]:
    """审核的提醒、待采集附在模块 summary 末尾（spec 六）—— 辩论、简报读得到。"""
    if res is None or not res.flagged():
        return []
    # 标题名实相符（终审推迟项 M2）：提醒/待采集一组；未作答与带代码事实的通过另起一组
    vs = res.flagged()
    main = [v for v in vs if v.level in ("提醒", "待采集")]
    rest = [v for v in vs if v.level not in ("提醒", "待采集")]
    out: list[str] = []
    if main:
        out += ["  审核遗留（审核者判为提醒/待采集）："] + [f"    · {v.line()}" for v in main]
    if rest:
        out += ["  审核遗留（事实、未作答，交审核者已看过）："] + [f"    · {v.line()}" for v in rest]
    return out


_NOISE = re.compile(r"[\s\W_]|关于|的")
_NEAR = 0.6       # 相似度达到它才写「最接近的是」；再低就是不相干的文章，写了反而误导


def _norm(title: str) -> str:
    """去掉标点、空白与「关于」「的」：公告原标题常带重复的「关于」、千分位逗号，撰写者
    转述时照抄不全（中国巨石 2026-10-17 试跑：差一个「关于」就被报成不在语料库）。"""
    return _NOISE.sub("", title or "")


def _titles(corpus) -> list[str]:
    return [d.title or "" for d in (getattr(corpus, "docs", None) or [])]


def _in_corpus(title: str, corpus) -> bool:
    t = _norm(title)
    return len(t) >= 4 and any(t in _norm(d) for d in _titles(corpus))


def _nearest(title: str, corpus) -> str:
    """语料库里与之最接近的标题（相似度不足 `_NEAR` 给空串），交审核者判断是不是同一篇。"""
    from difflib import SequenceMatcher
    t = _norm(title)
    best = max(((SequenceMatcher(None, t, _norm(d)).ratio(), d) for d in _titles(corpus)),
               default=(0.0, ""))
    return best[1] if best[0] >= _NEAR else ""


def basis(raw: str, corpus=None) -> tuple[list[Basis], str, list[str]]:
    """读一条依据。返回 (依据, 问题, 转述指向的文章标题)。**不驳回**：问题只作事实。

    - 占位符 → `Basis.fact`；
    - 写了「转述/综合」，或只给了《标题》没有引文 → 转述：记下标题、核对是否在语料库；
    - 原文引用 → `Basis.report`（出处由 `attribute` 补）；
    - 什么都没有 → 问题「没有给出依据」。
    """
    from ir_agent.provenance import ID_RE

    raw = (raw or "").strip()
    ref = _REF.search(raw)
    if ref:
        try:
            return [Basis.fact(ref.group(0))], "", []
        except InvalidBasis as e:
            return [], f"占位符不合法：{e}", []
    quote = _QUOTE.search(raw)
    # 转述标记与文章标题只在引号之外找：「综合毛利率」等年报常见词出现在引文里不算转述。
    outside = _QUOTE.sub("", raw)
    ids = [m.group(0) for m in ID_RE.finditer(outside)]
    if ids and (quote is None or _PARAPHRASE.search(outside)) and not _TITLE.search(outside):
        # `转述〔D:…〕〔D:…〕`（spec 2026-12-06）：编号存在与否由 `code_issues_for` 核（出处不存在即致命），
        # 这里只读数，不再要求《标题》。返回的「转述指向」是编号本身。
        return [], "", ids
    if _PARAPHRASE.search(outside) or (quote is None and _TITLE.search(outside)):
        titles = _TITLE.findall(outside)
        if not titles:
            return [], "写了转述/综合，但没有写明采纳了哪几篇文章（《标题》）", []
        miss = [t for t in titles if not _in_corpus(t, corpus)]
        prob = ("转述指向的文章不在语料库里：" + "、".join(
            f"《{t}》" + (f"（语料库里最接近的是《{n}》）" if (n := _nearest(t, corpus)) else "")
            for t in miss) if miss else "")
        return [], prob, titles
    if quote is not None:
        try:
            return [Basis.report(quote.group(1))], "", []
        except InvalidBasis as e:
            return [], f"依据不合法：{e}", []
    return [], "没有给出依据（占位符、原文引用或写明出处的转述）", []


def fingerprint(raw: str) -> str:
    """撰写者原文的指纹（去掉空白）。重跑读回时比对，变了 = 人改过（用户决定 12）。"""
    return hashlib.sha256(re.sub(r"\s+", "", raw or "").encode("utf-8")).hexdigest()[:16]


def corpus_fingerprint(corpus, module: str | None = None) -> str:
    """审核时语料库的指纹（文档 id 集合）。沿用时资料可能已变（spec 五），便于对照。

    给了 `module` 时只对该模块看得见的文档取指纹 —— 别的模块多采了资料，不该让这个模块误报「语料库已变」
    （spec 2026-11-21-staged-collection §6）。"""
    docs = (corpus.visible(module) if module is not None and hasattr(corpus, "visible")
            else (getattr(corpus, "docs", None) or []))
    ids = sorted(getattr(d, "doc_id", "") for d in docs)
    if not ids:
        return ""
    return hashlib.sha256("\n".join(ids).encode("utf-8")).hexdigest()[:16]


def dump(res: ReviewResult, *, passed: bool, corpus_fp: str = "") -> str:
    return json.dumps({**res.to_json(), "passed": passed, "corpus": corpus_fp},
                      ensure_ascii=False, indent=2)


def _fmt_refs(sentence: str, ledger, as_of) -> list[str]:
    """本句占位符的渲染值（`citation.format_value`），取不到的跳过。"""
    from ir_agent import citable
    from ir_agent.citation import REF_RE, format_value
    out = []
    if ledger is None or as_of is None:
        return out
    for m in REF_RE.finditer(sentence):
        try:
            out.append(format_value(citable.lookup(ledger, m.group(2), m.group(3), as_of)))
        except Exception:      # 账本里没有 / 未来函数：占位符本身的合法性不归这里管
            continue
    return out


def ledger_values(sentence: str, ledger, as_of) -> list[str]:
    """本句占位符在账本里的值：渲染值（`citation.format_value`，同 `_fmt_refs`）与原值的定点写法
    （`f"{v:f}"` 及去尾零的 `analyst._trim`，即撰写者在账本清单里看到的写法；不用 `str(v)`，
    免得科学记数 `1.00E+3` 里的零碎数字被当成出处）。
    账本里没有、或晚于研究时点的占位符跳过（不提供来源）。方法论常量取自账本时用它核数值
    （spec 2026-12-07-methodology-ledger-constants）。"""
    from ir_agent.analyst import _trim
    from ir_agent import citable
    from ir_agent.citation import REF_RE, format_value
    out: list[str] = []
    if ledger is None or as_of is None:
        return out
    for m in REF_RE.finditer(sentence):
        try:
            fact = citable.lookup(ledger, m.group(2), m.group(3), as_of)
        except Exception:      # 账本里没有 / 未来函数：占位符本身的合法性不归这里管
            continue
        raw = f"{fact.value:f}"
        out += [format_value(fact), raw, _trim(raw)]
    return out


def code_issues_for(draft: str, *, corpus, annual: str, ledger, as_of,
                    sections: dict[str, str] | None = None,
                    annual_tag: str = "年报") -> list[Verdict]:
    """逐句的代码核对（spec 5.6、R3）：出处解析的问题（致命）+ 数字核对（事实）。

    数字核对找不到的数是**事实**（2026-12-13 审核分工重整 C 类）：交审核者在 `[数字] S{k}`
    条目里表态；出处不存在、晚于研究时点仍是代码致命（B 类）。

    数字的来源 = 本句所引出处的原文 + 本句占位符的渲染值；**本句没有外部出处时来源为空**
    （只挂占位符的句子里写字面数字，视为找不到）。每句每类最多一条，标题带句号，保证同轮
    内唯一（升级时按标题追踪）。没有研究时点（`as_of` 为空）不核。

    `sections`（章节名 → 正文）让 `〔年报·章节〕` 查得到；`annual_tag` 美股传 "10-K"。所引编号文档的正文
    （`Resolved.docs`）就是本句数字的来源。"""
    from ir_agent import numcheck, provenance
    from ir_agent.citation import REF_RE

    if as_of is None:
        return []
    out: list[Verdict] = []
    for k, sent in enumerate(S.split(draft), 1):
        r = provenance.resolve(sent.text, corpus, annual=annual, as_of=as_of,
                               sections=sections, annual_tag=annual_tag)
        if r.problems:
            out.append(Verdict("代码", f"S{k} 出处", "致命", "；".join(r.problems),
                               suggest="改引资料里确实存在、且不晚于研究时点的出处，或删去该引用",
                               sentences=(k,), origin="code"))
        if r.problems and not r.docs:
            continue                   # 出处都没找到，数字没有可对的来源，别重复报
        sources = ([getattr(d, "text", "") or "" for d in r.docs]
                   + _fmt_refs(sent.text, ledger, as_of)) if r.docs else []
        issues = numcheck.check(sent.text, sources, sentence_id=k,
                                refs=numcheck.ref_values(sent.text, ledger, as_of))
        if issues:
            why = "；".join(f"{i.kind}：{i.detail}" for i in issues)
            if r.docs:
                hint = ""
            elif provenance._BARE.search(sent.text):
                hint = "（引文缺出处编号，且逐字找不到：请在引文后补上资料编号〔…〕，或改成资料里的原话）"
            elif REF_RE.search(sent.text):
                hint = "（声明的数字要有出处，或改用占位符）"
            else:
                hint = "（本句没有外部出处）"
            out.append(Verdict("代码", f"S{k} 数字核对", MR.FACT_LEVEL, why + hint,
                               suggest="数字照抄所引出处里的原数，或换成账本占位符 "
                                       "[[key@期间]]，或删去这个数字；算式的操作数也要照抄",
                               sentences=(k,), origin="code"))
    return out


def number_facts(draft: str) -> list[str]:
    """逐句的「未核数字」事实（spec 2026-12-07 数字声明制）：没加 ⟨⟩ 标签、不在引号与算式里的
    数字，代码不核，列给审核者判断是不是数据。"""
    from ir_agent import numcheck

    return [f for k, sent in enumerate(S.split(draft), 1)
            if (f := numcheck.unverified_fact(sent.text, k))]


def provenance_facts(draft: str, *, corpus, annual: str, as_of,
                     sections: dict[str, str] | None = None, annual_tag: str = "年报") -> list[str]:
    """逐句告诉审核者引文是否逐字（spec 5.7）：逐字找到的标「逐字可核」，没找到的作为事实
    交审核者判断转述是否忠实。没有外部出处的句子不列。"""
    from ir_agent import provenance

    if as_of is None:
        return []
    out = []
    for k, sent in enumerate(S.split(draft), 1):
        r = provenance.resolve(sent.text, corpus, annual=annual, as_of=as_of,
                               sections=sections, annual_tag=annual_tag)
        if not r.docs:
            continue
        title = "、".join(dict.fromkeys(getattr(d, "title", "") or "" for d in r.docs))
        out.append(f"S{k} 引文逐字可核（{title}）" if r.verbatim
                   else f"S{k} 引文非逐字（{title}）——请判断转述是否忠实")
    return out


def ask_handoff():
    """没写「交接:」行 → 只在第一次核对时退回撰写者补一次；以后不再退回，只作事实交审核者（第三批第 2 项）。
    所以它不会一路留到第三轮、变成要人裁决的争议。"""
    asked: list[bool] = []

    def ask(draft: str, view) -> list[Verdict]:
        if asked or not hasattr(view, "handoffs"):
            return []
        asked.append(True)
        if view.handoffs or re.search(r"交接\s*[*＊]{0,2}\s*[:：][^\n]*\|", draft):      # 写了但读不进去：另有一条说明
            return []
        from ir_agent import handoff
        return [Verdict("代码", "没有写交接行", "致命", "没有写「交接:」行：后面填估值假设的人不知道这份分析要进哪个数",
                        suggest=f"新增至少一行，只交接正文已有的结论：`{handoff.FORMAT}`", new=True, origin="code")]
    return ask


def run(writer, judge, *, name: str, prompt: str, materials: str, read, facts,
        checklist, kinds: tuple, rules: str, catalog: str = "", hay: str = "",
        ledger=None, as_of=None, max_rounds: int = MAX_ROUNDS, corpus=None,
        annual: str = "", judge2=None, start_draft: str | None = None,
        sections: dict[str, str] | None = None, annual_tag: str = "年报", shared: tuple = ()):
    """构造 `Stage`、走统一审核循环。返回 (view, ReviewResult, rounds, disputes)。

    `read(raw) -> view`（`view.read_notes` 是读数事实）；`facts(view) -> list[str]`；
    `checklist(view) -> [(类别, 条目)]`。致命项（审核者 + 代码）带建议与句号退回，第 2、3 轮
    只出补丁；三轮仍有致命 → 升级并返回争议（不抛）；审核者答不全 → `ReviewStop`
    （`last` 为最后一稿）。模型接口错误原样抛出。`sections` / `annual_tag` 交出处核对
    （`code_issues_for`、`provenance_facts`），`〔年报·章节〕` / `〔10-K·章节〕` 靠它查得到。

    `shared`：撰写提示词与 `materials` 里都逐字出现的资料段，供复用缓存（账本目录自动加上）。

    返回的 `view` 另带：`.review`、`.rounds`（每轮一份拷贝，最后一轮的 `raw` 是定稿全文，
    `full._qual_module` 用它落盘）、`.disputes`、`.loop`（完整 `LoopResult`）。"""
    if catalog:
        # 撰写者与审核者看同一份账本目录（中国巨石 2026-10-17 试跑：审核者以撰写者从没
        # 见过的 [[company.market_share]] 判致命，三轮都卡在这里）。
        prompt = (f"{prompt}\n\n**账本事实目录**（可引用的占位符 [[key@期间]]，与审核者"
                  f"看到的是同一份；用得上的就引用）\n{catalog}\n")
    seen = {"draft": ""}

    def _read(raw):
        seen["draft"] = raw
        # 补丁套用会给没有句末标点的行补「。」；模块的行格式（末段常是枚举值、占位符）
        # 读数前去掉行尾的「。」。
        return read(re.sub(r"。+[ \t]*$", "", raw, flags=re.M))

    def _facts(view):
        return list(facts(view)) + provenance_facts(
            seen["draft"], corpus=corpus, annual=annual, as_of=as_of,
            sections=sections, annual_tag=annual_tag) + (
            number_facts(seen["draft"]) if as_of is not None else [])

    ask = ask_handoff() if max_rounds > 1 and start_draft is None else lambda draft, view: []
    stage = RL.Stage(
        name=name, prompt=prompt, read=_read, facts=_facts, checklist=checklist,
        code_issues=lambda draft, view: ask(draft, view) + code_issues_for(
            draft, corpus=corpus, annual=annual, ledger=ledger, as_of=as_of,
            sections=sections, annual_tag=annual_tag),
        rules=rules, kinds=kinds, materials=materials, catalog=catalog, hay=hay,
        unread=lambda line: getattr(read(line), "read_notes", None) or [],
        shared=(*shared, catalog))
    loop = RL.run(writer, judge, stage, max_rounds=max_rounds, judge2=judge2,
                  ledger=ledger, as_of=as_of, start_draft=start_draft)
    view, res = loop.view, loop.review
    res.fingerprint = fingerprint(loop.draft)
    rounds = list(loop.rounds)
    # 供 full._qual_module：view.rounds[-1].raw 是定稿全文
    view_rounds = (rounds[:-1] + [dataclasses.replace(rounds[-1], raw=loop.draft)]
                   if rounds else [])
    view.review, view.rounds = res, view_rounds
    view.disputes, view.loop = list(loop.disputes), loop
    return view, res, rounds, list(loop.disputes)
