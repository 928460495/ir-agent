"""前序阶段材料包 —— 简报撰写、研报撰写、成稿辩论三方、回写看同一份材料（spec 5.8、R21）。

**唯一出口**：`build_pack(out, ledger, as_of, stage=...)`。`stage` 取 `"brief"`（门② 签名之前，
看门① 全部文件加本阶段已完成的产物）或 `"report"`（看门①②③ 全部文件）。

材料包自上而下：`HEAD`、文件说明表（只列本阶段该有的文件，没生成的写「本轮未生成」）、
`RULES_TEXT`（后面紧跟 `DISPUTE_NOTE`，所以各方只拿到一次）、第一层定论、第二层讨论过程
（逐轮概要，由代码从结构化记录生成，不调模型）、第三层参考数据。

不收：`*_阅读版.md`、`openweb_*.json`、`announce.json`、`dashboard.html`、`model.xlsx`、`run_*.log`、
`*_failed_raw.md`、`*_rounds.md`（原文）；`state.json` 只取阶段① 各段。

稿子里的资料编号（`〔D:…〕`、`〔年报·…〕`）渲染回标题（`provenance.render_ids`）：材料包给人和下游撰写者看，
不出现裸编号。

超长按序降级，**第一层永不降**，降了什么如实写进说明：
1. `factors.json` 只留结论行；2. `review.md` 只留标题与 ⚠ 行；3. 阶段① 各段只留口径说明；
4. 第二层较早轮次合并成一行。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from ir_agent.rate_inputs import strip_banner
from ir_agent import macro_track, review_prompts, round_digest
from ir_agent.citation import REF_RE
from ir_agent.labels import fact_label
from ir_agent.readable import _lookup
from ir_agent.stance import StanceResult

MATERIALS_BUDGET = 160_000          # 字符；概要化之后三层合计预计远低于此
HEAD = ("**前序阶段材料**（门审核过的各阶段结论与讨论过程；正文转述须与第一层的意思一致。"
        "审核者写的「建议 / 提醒 / 待采集」是审核意见，不是结论，不能当作有据）")
MISSING = "本轮未生成"
NEUTRAL = "（前序阶段数值，未入本阶段账本）"
BRIEF_MARK = "（本阶段产物，尚未经人审）"

TIER1, TIER2, TIER3 = "一、定论", "二、讨论过程", "三、参考数据"
BRIEF, REPORT = "brief", "report"


@dataclass(frozen=True)
class ManifestRow:
    tier: str
    name: str
    what: str
    helps: str
    basis: str
    stages: tuple[str, ...]


_BOTH = (BRIEF, REPORT)
MANIFEST: tuple[ManifestRow, ...] = (
    ManifestRow(TIER1, "macro_view.md、strategy.md、value_chain.md",
                "门① 签名的宏观定性、战略、产业链定稿（含人工修改）",
                "宏观、行业周期、五力、护城河、产业链位置的结论以此为准，你的转述须与之意思一致",
                "能。结论层面的依据", _BOTH),
    ManifestRow(TIER1, "stance_a.md、stance_b.md", "多空辩论①② 的平衡点结论",
                "各驱动因素的方向与取值区间怎么定下来的", "能", _BOTH),
    ManifestRow(TIER1, "drivers.md", "驱动因子分解（营收、毛利由哪些因子相乘相加）",
                "公司经营、盈利预测要按这个口径写，才能和判断项接上", "能", _BOTH),
    ManifestRow(TIER1, "brief.md", "门② 签名的研究简报", "研报第 1–7 节的底稿", "能", (REPORT,)),
    ManifestRow(TIER1, "assumptions.md", "门③ 批准的 DCF 判断项", "估值一节要解释的假设", "能", (REPORT,)),
    ManifestRow(TIER1, "争议记录的人工裁决结果", "人在门上对有争议条目的最终决定",
                "有争议的地方以人的裁决为准", "能，优先于其他任何文件", _BOTH),
    ManifestRow(TIER2, "各模块 *_rounds.md 与 *_review.json",
                "每轮一段概要：审核者判了哪些致命项和一般项（类别、条目、句号、一句理由）、撰写者改了哪几句、"
                "本轮结束时还剩哪些致命项",
                "知道哪些说法被质疑过、为什么改；被反复质疑的地方措辞要留余地",
                "**不能**。被否掉的说法不得写回；审核者的「建议」是意见，不是结论", _BOTH),
    ManifestRow(TIER2, "stance_a.json、stance_b.json",
                "每个议题一段：多方、空方各自的主要论点（每条一句）、裁判采纳了哪些、为什么",
                "写风险提示、投资要点里的关键争议时，知道双方最强的论据是什么",
                "**不能**直接当依据；要用其中的事实，须引它的原始出处", _BOTH),
    ManifestRow(TIER2, "争议记录的讨论部分（5.5）", "每条一段：原致命项、3 轮各自的结论、亲改与复核的判定、人工裁决",
                "知道这条为什么交给人裁决", "**不能**。以裁决结果为准", _BOTH),
    ManifestRow(TIER3, "阶段① 各段（宏观、商业周期、行业、分部、可比、外部资料）、公司公告摘要",
                "代码算出或采集的数据与口径说明",
                "查数据口径、样本量、覆盖率；外部资料（一致预期）仅作对照，不得反推本报告假设；说明差异从何而来",
                "数字只能用占位符；口径说明可以转述", _BOTH),
    ManifestRow(TIER3, "factors.json、review.md", "因子采集结果（渲染成文字）、门② 待核清单",
                "查某个因子有没有数据、哪些还待核", "数字须按 U1–U4 有出处", _BOTH),
    ManifestRow(TIER3, "sources.md", "经人核验的来源清单", "引述时确认来源是否已核验", "只作来源目录", _BOTH),
)

RULES_TEXT = """\
**使用规则**
1. 第一层与第二、三层说法冲突时，以第一层为准；人工裁决优先于一切。
2. 第二层只用来理解「为什么这样定」，不能当依据；被否掉的说法不得写回正文。
3. 所有数字仍按 U1–U4：要么用占位符，要么在原始出处里找得到。第二、三层里转述的数字不算出处；\
结论里没有占位符的数字是外部读数，正文不得照抄：改用占位符，或改成不带数字的说法。
4. 标注「本阶段产物，尚未经人审」的文件按第一层使用，但它们还会经门② 审核。"""
# 带「待人工裁决」标记的句子不得作依据：紧跟规则给，各方只拿到这一份（write_body 里不再另拼）
_RULES_BLOCK = RULES_TEXT + "\n\n" + review_prompts.DISPUTE_NOTE.rstrip()

PR_ORDER = ("宏观", "商业周期", "行业", "分部", "集中度", "可比", "外部资料")
# `pr` 里这几段是第一层定稿的摘要：对应文件在就不重复收；因子数据与 factors.json 重复，不收
_PR_DUP = {"宏观定性": "macro_view.md", "战略": "strategy.md", "产业链": "value_chain.md"}
_PR_SKIP = {"因子数据"}
# 本阶段（简报）产生的争议记录：简报阶段也标「尚未经人审」
_FRESH_RECORDS = {"因子联网结论", "驱动因子分解"}
# 描述正在写的研报本身，与 report_loop.json 同理不收（上一轮的旧记录要到回写开始才删）
_SELF_RECORDS = {"争议记录_研报正文.md", "争议记录_研报终审.md"}
# 简报之后的阶段才产生的争议记录：简报阶段目录里有，只会是上一轮留下的旧文件（终审 I1(f)）
_LATER_RECORDS = {"争议记录_DCF判断项.md"}
# 各模块的产出文件（判断这一模块本轮有没有产出）
_MODULE_OUTPUT = {"factor_conclusions": ("factors.json",),
                  "assumptions": ("assumptions.json", "assumptions.md")}
# 简报阶段才新产生的模块
_FRESH = {"drivers", "factor_conclusions"}


def neutralize_refs(text: str, ledger, as_of: date) -> str:
    """本阶段账本取不到（不存在 / 晚于分析时点）的占位符 → 中文名 + 标注；取得到的原样保留。"""
    def _sub(m):
        if ledger is not None and _lookup(m, ledger, as_of) is not None:
            return m.group(0)
        return (fact_label(m.group(2)) or m.group(2)) + NEUTRAL
    return REF_RE.sub(_sub, text or "")


def _flags_only(md: str) -> str:
    return "\n".join(l for l in md.splitlines() if l.startswith("#") or "⚠" in l)


def _caliber_only(text: str) -> str:
    """阶段① 段只留口径说明：带占位符的数据行去掉，其余（口径、样本、⚠）留下。"""
    return "\n".join(l for l in text.splitlines() if "[[" not in l or "⚠" in l)


def _read(p: Path) -> str | None:
    try:
        return p.read_text(encoding="utf-8")
    except OSError:
        return None


def _json(p: Path):
    t = _read(p)
    if t is None:
        return None
    try:
        return json.loads(t)
    except ValueError:
        return None


def _pr(out: Path) -> dict:
    d = _json(out / "state.json")
    pr = d.get("pr") if isinstance(d, dict) else None
    return pr if isinstance(pr, dict) else {}


def _md_of(out: Path) -> dict:
    d = _json(out / "state.json")
    md = d.get("md") if isinstance(d, dict) else None
    return md if isinstance(md, dict) else {}


def _render_factors(raw, claims_only: bool) -> str:
    facs = raw.get("factors") if isinstance(raw, dict) else None
    if not isinstance(facs, dict):
        return "（factors.json 读不回）"
    lines = []
    for key, fd in facs.items():
        fd = fd if isinstance(fd, dict) else {}
        lines.append(f"- {key}" if claims_only else f"- {key}（{fd.get('status', '')}）{fd.get('note', '')}")
        if not claims_only and fd.get("clue_note"):
            lines.append(f"  - 线索说明：{fd['clue_note']}")
        for c in fd.get("conclusions") or []:
            if not (isinstance(c, dict) and c.get("claim")):
                continue
            lines.append(f"  - 结论：{c['claim']}")
            if not claims_only:
                pubs = "、".join(f"{a.get('publisher', '')}（{a.get('published', '')}）"
                                for a in c.get("articles") or [] if isinstance(a, dict))
                if pubs:
                    lines.append(f"    出处：{pubs}")
    return "\n".join(lines) or "（无因子）"


@dataclass
class _Item:
    row: ManifestRow
    label: str                      # 说明表里的文件名
    body: str | None                # None = 本轮未生成
    fresh: bool = False             # 简报阶段的本阶段产物


@dataclass
class _Flags:
    factors_claims: bool = False
    review_flags: bool = False
    pr_caliber: bool = False
    merge_keep: int | None = None


def _row(prefix: str) -> ManifestRow:
    return next(r for r in MANIFEST if r.name.startswith(prefix))


def _section_lines(text: str, head: str) -> list[str]:
    for h, body in round_digest._split_sections(text):
        if h.strip() == head:
            return body
    return []


def _digest(loop_json, title: str, flags: _Flags) -> str:
    lines = round_digest.review_digest(loop_json, title=title).split("\n")
    if flags.merge_keep is not None:
        lines = round_digest.merge_early(lines, flags.merge_keep)
    return "\n".join(lines)


def _collect(out: Path, stage: str, flags: _Flags) -> list[_Item]:
    items: list[_Item] = []
    brief = stage == BRIEF

    def md_item(row: ManifestRow, fname: str, *, fresh: bool = False):
        t = _read(out / fname)
        if t is not None and fname == "assumptions.md":
            t = strip_banner(t)
        items.append(_Item(row, fname, t.rstrip() if t is not None else None, fresh and brief))

    # ── 第一层 ──
    for f in ("macro_view.md", "strategy.md", "value_chain.md"):
        md_item(_row("macro_view.md"), f)
    md_item(_row("stance_a.md"), "stance_a.md", fresh=True)
    md_item(_row("stance_a.md"), "stance_b.md", fresh=True)
    md_item(_row("drivers.md"), "drivers.md", fresh=True)
    md_item(_row("brief.md"), "brief.md")
    md_item(_row("assumptions.md"), "assumptions.md")

    skip = _SELF_RECORDS | (_LATER_RECORDS if brief else set())
    records = sorted(p for p in out.glob("争议记录_*.md") if p.name not in skip)
    r_rule, r_disp = _row("争议记录的人工裁决"), _row("争议记录的讨论部分")
    if not records:
        items += [_Item(r_rule, "争议记录_*.md（人工裁决）", None),
                  _Item(r_disp, "争议记录_*.md（讨论部分）", None)]
    for p in records:
        text = _read(p) or ""
        picked = [m.group(1) for ln in _section_lines(text, "## 请选择")
                  for m in [round_digest._RE_CHECKED.match(ln.strip())] if m]
        fresh = brief and p.stem.removeprefix("争议记录_") in _FRESH_RECORDS
        items.append(_Item(r_rule, f"{p.name}（人工裁决）",
                           f"人工裁决：{'、'.join(picked) if picked else '未裁决'}", fresh))
        items.append(_Item(r_disp, f"{p.name}（讨论部分）", round_digest.dispute_digest(text), fresh))

    # ── 第二层：逐轮概要，来自结构化记录 *_loop.json。模块产出在、记录不在（旧目录）→ 如实写
    # 「本轮无结构化审核记录」；模块本身没产出才标本轮未生成（终审 I7）──
    r_loop = _row("各模块 *_rounds.md")
    mods = [("macro_view", "宏观定性"), ("strategy", "战略"), ("value_chain", "产业链"),
            ("drivers", "驱动因子分解"), ("factor_conclusions", "因子联网结论")]
    if not brief:
        mods.append(("assumptions", "DCF 判断项"))
    for stem, title in mods:
        p = out / f"{stem}_loop.json"
        if not p.exists():
            made = any((out / f).exists() for f in _MODULE_OUTPUT.get(stem, (f"{stem}.md",)))
            body = round_digest.review_digest(None, title=title) if made else None
        else:
            raw = _json(p)
            if stem == "factor_conclusions" and isinstance(raw, dict) and raw:
                body = "\n".join(f"[{k}]\n{_digest(v, k, flags)}" for k, v in raw.items())
            else:
                body = _digest(None if stem == "factor_conclusions" else raw, title, flags)
        items.append(_Item(r_loop, f"{p.name}（{title}）", body, stem in _FRESH and brief))

    r_st = _row("stance_a.json")
    for stem in ("stance_a", "stance_b"):
        p = out / f"{stem}.json"
        body = None
        if p.exists():
            try:
                stance = StanceResult.from_json(json.loads(p.read_text(encoding="utf-8")))
            except (OSError, ValueError, KeyError, TypeError):
                body = f"（{p.name} 读不回）"
            else:
                body = round_digest.stance_digest(stance)
        items.append(_Item(r_st, p.name, body, brief))

    # ── 第三层 ──
    r_pr = _row("阶段① 各段")
    shown = 0
    pr = _pr(out)
    keys = [k for k in PR_ORDER if pr.get(k)] + [k for k in pr if k not in PR_ORDER and pr.get(k)]
    for k in keys:
        if k in _PR_SKIP:
            continue
        txt = str(pr[k])
        if k in _PR_DUP and (out / _PR_DUP[k]).exists():
            # 定稿文件在就不重复收摘要；但宏观定性里的「跟踪指标」说明（撰写者可引哪些资料）定稿里没有
            cut = txt.find(macro_track.WRITER_HEAD)
            if k != "宏观定性" or cut < 0:
                continue
            items.append(_Item(r_pr, "阶段①·宏观跟踪指标", txt[cut:]))
            shown += 1
            continue
        items.append(_Item(r_pr, f"阶段①·{k}", _caliber_only(txt) if flags.pr_caliber else txt))
        shown += 1
    ann = _md_of(out).get("公司公告")
    if ann:
        items.append(_Item(r_pr, "阶段①·公司公告", str(ann)))
        shown += 1
    if not shown:
        items.append(_Item(r_pr, "阶段① 各段", None))
    r_f = _row("factors.json")
    fraw = _json(out / "factors.json")
    items.append(_Item(r_f, "factors.json（渲染成文字）",
                       None if fraw is None else _render_factors(fraw, flags.factors_claims), brief))
    if not brief:                       # 简报阶段 review.md 在简报之后才写，目录里的只会是旧的
        t = _read(out / "review.md")
        items.append(_Item(r_f, "review.md", None if t is None else
                           (_flags_only(t) if flags.review_flags else t.rstrip())))
    t = _read(out / "sources.md")
    items.append(_Item(_row("sources.md"), "sources.md", None if t is None else _compact_sources(t).rstrip()))
    return [i for i in items if stage in i.row.stages]


def _render(items: list[_Item], notes: list[str], ledger, as_of: date, ids=None) -> str:
    tbl = ["| 层 | 文件 | 是什么 | 对你的帮助 | 能不能当依据 |", "|---|---|---|---|---|"]
    for it in items:
        label = it.label + (BRIEF_MARK if it.fresh else "") + (f"（{MISSING}）" if it.body is None else "")
        r = it.row
        tbl.append(f"| {r.tier} | {label} | {r.what} | {r.helps} | {r.basis} |")
    parts = [HEAD, "## 文件说明\n\n" + "\n".join(tbl)]
    if notes:
        parts.append("**降级说明**（材料超长，第一层未动）：\n" + "\n".join(f"- {n}" for n in notes))
    parts.append(_RULES_BLOCK)
    for tier, title in ((TIER1, "第一层：定论"), (TIER2, "第二层：讨论过程（逐轮概要，不能当依据）"),
                        (TIER3, "第三层：参考数据")):
        parts.append(f"## {title}")
        for it in items:
            if it.row.tier == tier and it.body is not None:
                parts.append(f"### {it.label}{BRIEF_MARK if it.fresh else ''}\n"
                             + neutralize_refs(it.body, ledger, as_of))
    text = "\n\n".join(parts)
    if ids is None:
        from ir_agent.numcheck import strip_number_tags     # 人读：数字标签无条件去掉（spec 2026-12-07）
        return strip_number_tags(text)
    from ir_agent.provenance import render_ids_prose
    return render_ids_prose(text, *ids)


_SRC_HEAD = "| 名称 | 出处 | 本地文件 | 日期 | 备注 |"


def _compact_sources(text: str) -> str:
    """发给模型的来源清单：去掉账本事实逐行编号、网址与本地路径（2026-12-21，用户批准的安全版）。

    `sources.md` 是材料包里最大的一份（NVDA-1221 占 22%，每次调用都重发），大半是快照哈希与路径。
    **「定性分析审核」全节与备注一字不动**：31 条意见里 22 条在材料包别处没有，简报正是靠它改正了宏观
    定稿里「公共采购几乎没有贡献」；备注里有「转载」「二手」这类可靠程度信息。只认清单自己的五栏表，
    栏数对不上的行、认不出的结构原样保留。门① 给人看的文件不经过这里。"""
    out: list[str] = []
    ledger = table = False
    for line in text.split("\n"):
        if line.startswith("## "):
            ledger, table = line.startswith("## 账本事实（"), False
            out.append(line)
            if ledger:
                out += ["", "（由代码取数，逐条出处在门① 清单里，不在此列出）", ""]
            continue
        if ledger:
            continue
        if line.strip() == _SRC_HEAD:
            table = True
            out.append("| 名称 | 出处 | 日期 | 备注 |")
            continue
        if table and not line.startswith("|"):
            table = False
        if table:
            cells = line.split("|")
            if len(cells) == 7:                       # 首尾各一个空串 + 五栏
                _, name, origin, _local, day, note, _ = cells
                if re.fullmatch(r"\s*https?://\S+\s*", origin):
                    origin = " — "
                line = "|".join(["", name, origin, day, note, ""])
        out.append(line)
    return "\n".join(out)


def build_pack(out, ledger, as_of: date, *, stage: str,
               budget: int = MATERIALS_BUDGET, corpus=None,
               sections_pages: dict[str, int] | None = None,
               annual_tag: str = "年报") -> tuple[str, list[str]]:
    """返回 (材料文本, 降级说明)。没有运行目录 → ("", [])，调用方保持旧行为。

    `stage`：`"brief"`（简报，门② 之前）或 `"report"`（研报、辩论三方、回写）。
    `corpus` / `sections_pages` / `annual_tag`：资料编号渲染回标题用。"""
    if stage not in (BRIEF, REPORT):
        raise ValueError(f"stage 只能是 brief 或 report：{stage!r}")
    if out is None or not Path(out).is_dir():
        return "", []
    out = Path(out)
    flags, notes = _Flags(), []
    ids = (corpus, sections_pages, annual_tag)
    text = _render(_collect(out, stage, flags), notes, ledger, as_of, ids)
    for attr, val, what in (("factors_claims", True, "factors.json 只保留结论行"),
                            ("review_flags", True, "review.md 只保留标题与 ⚠ 行"),
                            ("pr_caliber", True, "阶段① 各段只保留口径说明"),
                            ("merge_keep", 1, "第二层较早轮次合并为一行（只保留最后 1 轮）")):
        if len(text) <= budget:
            break
        setattr(flags, attr, val)
        notes.append(f"材料包超长（上限 {budget} 字）：{what}")
        text = _render(_collect(out, stage, flags), notes, ledger, as_of, ids)
    return text, notes
