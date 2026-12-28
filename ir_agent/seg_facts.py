"""A 股分部与产销量：两源合并、勾稽、写成账本事实（spec 2026-12-05 6.1）。

规则（代码只决定写不写、记什么说明，不驳回）：
- 每个维度东财优先；东财没有的维度用年报。同维度、规范化名相同的分部，营收相对差 > 0.5% 以年报为准
  （「公告原文裁定」，与 `validate/adjudicate` 同一条规则）；差得小的，东财没有的同比与上年金额从年报补。
- 维度合计 > 营业收入 × 1.005 → 判为解析错位，整个维度不写；< × 0.8 → 照写并说明覆盖不足。
- 毛利率一律由 1 − 成本 ÷ 营收 计算（COMPUTED），报告值与它差 > 0.01 个百分点时记说明。
"""
from __future__ import annotations

import re

from datetime import date
from decimal import Decimal

from ir_agent.ledger import Fact, Method
from ir_agent.sources.segments import AXES, AXIS_CN, SegRow, VolRow, norm_name

MISMATCH = Decimal("0.005")
OVER = Decimal("1.005")
UNDER = Decimal("0.8")
GM_TOL = Decimal("0.0001")


def _merge(axis: str, em: list[SegRow], pdf: list[SegRow], em_sid: str | None, pdf_sid: str | None,
           notes: list[str]) -> list[tuple[SegRow, str, SegRow | None]]:
    """(选用的行, 它的来源, 可用来补同比与上年金额的年报行)。"""
    if not em:
        return [(r, pdf_sid, None) for r in pdf]
    by_name = {norm_name(r.name): r for r in pdf}
    out = []
    for r in em:
        p = by_name.get(norm_name(r.name))
        if p is not None and p.rev and abs(r.rev - p.rev) / abs(p.rev) > MISMATCH:
            notes.append(f"{AXIS_CN[axis]}「{r.name}」东财 {r.rev} 元与年报 {p.rev} 元相差"
                         f" {abs(r.rev - p.rev) / abs(p.rev):.1%}，以年报为准")
            out.append((p, pdf_sid, None))
        else:
            out.append((r, em_sid, p))
    return out


def build(em: dict[str, list[SegRow]], pdf: dict[str, list[SegRow]], vols: list[VolRow], *,
          revenue: Decimal, year: int, as_of: date, as_of_prev: date | None,
          em_sid: str | None, pdf_sid: str | None,
          older: dict | None = None) -> tuple[list[Fact], list[str]]:
    """`older`：{往年: (axis → 行, 当年营收, 当年披露日)}，只写与本年同名的分部（改过名的接不上，记说明）。"""
    facts: list[Fact] = []
    notes: list[str] = []
    period, prev_period = f"{year}FY", f"{year - 1}FY"
    prev_as_of = as_of_prev or as_of
    prev_noted = False

    def put(key, value, unit, sid, *, per=period, when=as_of, method=Method.REPORTED, derived=()):
        f = Fact(key, value, unit, per, when, sid, method, currency="CNY" if unit == "元" else None,
                 derived_from=tuple(derived))
        facts.append(f)
        return f

    for axis in AXES:
        rows = _merge(axis, em.get(axis) or [], pdf.get(axis) or [], em_sid, pdf_sid, notes)
        if not rows:
            continue
        if axis not in em and axis in pdf:
            notes.append(f"{AXIS_CN[axis]}：东财主营构成没有这一维度，取自年报")
        total = sum((r.rev for r, _, _ in rows), Decimal(0))
        if revenue and total > revenue * OVER:
            notes.append(f"{AXIS_CN[axis]}维度合计 {total} 元超出营业收入 {revenue} 元 0.5% 以上，"
                         "疑为解析错位，该维度不写入")
            continue
        if revenue and total < revenue * UNDER:
            notes.append(f"{AXIS_CN[axis]}维度覆盖不足：合计占营业收入 {float(total / revenue):.1%}")
        seen: set[str] = set()
        for r, sid, extra in rows:
            name = norm_name(r.name)
            if not name or name in seen:
                continue
            seen.add(name)
            rev_f = put(f"seg_rev.{axis}.{name}", r.rev, "元", sid)
            if r.cost is not None:
                cost_f = put(f"seg_cost.{axis}.{name}", r.cost, "元", sid)
                if r.rev:
                    gm = 1 - r.cost / r.rev
                    put(f"seg_gm.{axis}.{name}", gm, "ratio", sid, method=Method.COMPUTED,
                        derived=(rev_f.ref, cost_f.ref))
                    if r.gm is not None and abs(r.gm - gm) > GM_TOL:
                        notes.append(f"{AXIS_CN[axis]}「{r.name}」报告毛利率 {r.gm:.2%} 与 1 − 成本 ÷ 营收"
                                     f" {gm:.2%} 不一致，账本取计算值")
            yoy, yoy_sid = (r.rev_yoy, sid) if r.rev_yoy is not None else (
                (extra.rev_yoy, pdf_sid) if extra is not None else (None, None))
            if yoy is not None:
                put(f"seg_rev_yoy.{axis}.{name}", yoy, "ratio", yoy_sid)
            prev, prev_sid = (r.rev_prev, sid) if r.rev_prev is not None else (
                (extra.rev_prev, pdf_sid) if extra is not None else (None, None))
            if prev is not None:
                put(f"seg_rev.{axis}.{name}", prev, "元", prev_sid, per=prev_period, when=prev_as_of)
                if as_of_prev is None and not prev_noted:
                    notes.append(f"上年分部营收取不到上年年报的披露日，按本期披露日 {as_of} 记")
                    prev_noted = True

    done = {(f.key, f.period) for f in facts}
    now = {axis: {f.key.split(".", 2)[2] for f in facts if f.key.startswith(f"seg_rev.{axis}.") and f.period == period}
           for axis in AXES}
    for y, (axes, rev_y, when) in sorted((older or {}).items(), reverse=True):
        for axis in AXES:
            rows = {norm_name(r.name): r for r in axes.get(axis) or []}
            if not rows or not now[axis]:
                continue
            total = sum((r.rev for r in rows.values()), Decimal(0))
            if rev_y and total > rev_y * OVER:
                notes.append(f"{y} 年{AXIS_CN[axis]}维度合计超出当年营业收入，往年数不写入")
                continue
            if (gone := sorted(n for n in now[axis] - set(rows) if (f"seg_rev.{axis}.{n}", f"{y}FY") not in done)):
                notes.append(f"{y} 年{AXIS_CN[axis]}没有与本年同名的「{'、'.join(gone)}」，历史接不上")
            for name in sorted(now[axis] & set(rows)):
                r, per = rows[name], f"{y}FY"
                if (f"seg_rev.{axis}.{name}", per) in done:        # 本年年报给的上年数（可能重述过）优先
                    continue
                rev_f = put(f"seg_rev.{axis}.{name}", r.rev, "元", em_sid, per=per, when=when)
                if r.cost is not None:
                    cost_f = put(f"seg_cost.{axis}.{name}", r.cost, "元", em_sid, per=per, when=when)
                    if r.rev:
                        put(f"seg_gm.{axis}.{name}", 1 - r.cost / r.rev, "ratio", em_sid, per=per, when=when,
                            method=Method.COMPUTED, derived=(rev_f.ref, cost_f.ref))

    for v in vols:
        name = norm_name(v.name)
        if not name:
            continue
        for k in ("sales", "prod", "inv"):
            if (q := getattr(v, k)) is not None:
                put(f"vol_{k}.{name}", q, v.unit, pdf_sid)
            if (y := getattr(v, f"{k}_yoy")) is not None:
                put(f"vol_{k}_yoy.{name}", y, "ratio", pdf_sid)
                if q is not None and q > 0 and y > -1:            # 上年数由本年数与同比倒推，标为计算值
                    put(f"vol_{k}.{name}", q / (1 + y), v.unit, pdf_sid, per=prev_period, method=Method.COMPUTED,
                        derived=(f"vol_{k}.{name}@{period}", f"vol_{k}_yoy.{name}@{period}"))
    return facts, notes


# ── 多年分业务：只供引用和画图 ────────────────────────────────────

HIST_YEARS = 10
_MIN_COVER = 4                    # 按收入加权，主要业务平均接得上四年才算有历史
_MAX_ROWS = 6
_SMALL = Decimal("0.01")          # 占收入不到 1% 的业务不列
_ONLY = Decimal("0.95")
_NOT_SEG = re.compile(r"抵[销消]|^减|^平衡|未分配|合计")
_SRC = "东方财富主营构成（取自各年年报）"


def history(facts: list[Fact], older: dict, *, revenue: Decimal, year: int, em_sid: str | None) -> list:
    """本年各业务往前十年的收入与毛利率（`citable.Cite` 列表），**不进账本**。

    `facts`：`build` 写进账本的分部事实（本年与前两年以它为准）；`older`：{年: (axis → 行, 当年营收, 当年披露日)}，可带本年。
    行业与产品两种分法只留接得上年数更长的一种，另加地区。名称对不上的年份空着：业务改过名或重新划分，不替公司接。"""
    from ir_agent.citable import Cite, Kind

    book = {(f.key, f.period): f for f in facts}
    picked = {}
    for axis in ("product", "industry", "geo"):
        head = f"seg_rev.{axis}."
        now = {k[len(head):]: f.value for (k, p), f in book.items() if k.startswith(head) and p == f"{year}FY"}
        now = {n: v for n, v in now.items() if not _NOT_SEG.search(n) and v > 0 and (not revenue or v / revenue >= _SMALL)}
        names = sorted(now, key=lambda n: (-now[n], n))[:_MAX_ROWS]
        if len(names) == 1 and revenue and now[names[0]] / revenue >= _ONLY:
            continue                                          # 只有一项又占了全部：与公司总数重复
        cells: dict[tuple[str, int], tuple] = {}
        for y in range(year - HIST_YEARS + 1, year + 1):
            axes, rev_y, when = older.get(y) or ({}, None, None)
            rows = {norm_name(r.name): r for r in axes.get(axis) or []}
            ok = rows and rev_y and sum((r.rev for r in rows.values()), Decimal(0)) <= rev_y * OVER
            for n in names:
                if (f := book.get((f"{head}{n}", f"{y}FY"))) is not None:
                    c = book.get((f"seg_cost.{axis}.{n}", f"{y}FY"))
                    cells[n, y] = (f.value, c.value if c else None, f.as_of, f.source_id)
                elif ok and n in rows:
                    cells[n, y] = (rows[n].rev, rows[n].cost, when, em_sid)
        total = sum((now[n] for n in names), Decimal(0))
        cover = sum((now[n] * sum((n, y) in cells for y in range(year - HIST_YEARS + 1, year + 1)) for n in names), Decimal(0)) / total if total else 0
        if cover >= _MIN_COVER:
            picked[axis] = (cover, names, cells)
    if "product" in picked and "industry" in picked:
        del picked["product" if picked["industry"][0] > picked["product"][0] else "industry"]
    out = []
    for axis, (_, names, cells) in picked.items():
        full = {norm_name(r.name): re.sub(r"\s+", "", r.name) for r in (older.get(year) or ({},))[0].get(axis) or []}
        say = lambda n, what: re.sub(r"收入$", "", full.get(n, n)) + what               # 「煤炭收入」不写成「煤炭收入收入」
        for (n, y), (rev, cost, when, sid) in cells.items():
            if not sid:
                continue
            common = dict(period=f"{y}FY", entity="本公司", basis=f"{AXIS_CN[axis]}分类，当年年报的口径，没有按后来的划分重述",
                          source=_SRC, source_id=sid, disclosed=when)
            out.append(Cite(key=f"cite.seg_rev.{axis}.{n}", value=rev, unit="元", currency="CNY", label=say(n, "收入"), kind=Kind.DISCLOSED, **common))
            if cost is not None and rev > 0:
                out.append(Cite(key=f"cite.seg_gm.{axis}.{n}", value=1 - cost / rev, unit="ratio", label=say(n, "毛利率"), kind=Kind.COMPUTED,
                                formula="1 − 营业成本 ÷ 收入", derived_from=(f"cite.seg_rev.{axis}.{n}@{y}FY",), **common))
    return out
