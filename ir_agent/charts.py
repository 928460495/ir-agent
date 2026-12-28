"""研报正文里的图表：代码出数据和图，AI 只挑图、写标题、写解读。

- `menu`：这家公司能画哪些图。数据不够的不给，原因看 `missing`。图上每个数都是账本或引用区里的一条，带编号。
- 正文里单独一行写 `{{图:编号}}` 或 `{{图:编号|标题}}`，`check` 核对写法。
- 成稿时 `place` 把用到的图存成 `charts.json`（与 report.md 放在一起），正文里的标记换成一行文字。
  网站按这份数据画日夜两种外观，看板用 `figure`；没有画图功能的地方就显示那一行字。

没有数的年份留空，不补、不连线；估值区间只取建模结果，不另算。
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass, field
from datetime import date
from html import escape
from pathlib import Path

from ir_agent import citable
from ir_agent import history as HI
from ir_agent.labels import source_label
from ir_agent.ledger import LookAheadError, Method

FILE = "charts.json"
VERSION = 1
MIN_YEARS = 3
TABLE_YEARS = 5
MARK = re.compile(r"^[ \t]*\{\{图[:：]\s*([a-z_]+)\s*(?:[|｜]([^{}\n]*))?\}\}[ \t]*$", re.M)
_ANY = re.compile(r"\{\{\s*图[^{}\n]*(?:\}\})?")
_DIGIT = re.compile(r"\d|\[\[|%")
_H = HI.PREFIX


@dataclass
class Series:
    name: str
    key: str
    values: list[float | None]                  # 与 years 对齐；没有数的年份是 None

    def refs(self, years: list[str]) -> list[str]:
        return [f"{self.key}@{y}" for y, v in zip(years, self.values) if v is not None]


@dataclass
class Panel:
    """同一个单位的一格图。单位不同的指标分格画，不用两条纵轴。"""
    name: str
    unit: str                                    # ratio / x / 元 / 美元
    form: str                                    # bar / line
    series: list[Series]


@dataclass
class Span:
    """估值区间的一条：低、中、高，各带编号。"""
    name: str
    low: float
    mid: float | None
    high: float
    refs: list[str]


@dataclass
class Chart:
    id: str
    title: str
    question: str
    kind: str                                    # years / range / table
    unit_note: str
    years: list[str] = field(default_factory=list)
    panels: list[Panel] = field(default_factory=list)
    spans: list[Span] = field(default_factory=list)
    line: dict | None = None                     # 参考线：{"name", "value", "ref"}
    notes: list[str] = field(default_factory=list)
    source: str = ""                             # 图下的资料来源，一句话

    @property
    def refs(self) -> list[str]:
        """图上每个数的编号（键@期间）。"""
        out = [r for p in self.panels for s in p.series for r in s.refs(self.years)] + [r for s in self.spans for r in s.refs]
        return [*out, *([self.line["ref"]] if self.line else [])]


# ── 有哪些图 ──────────────────────────────────────────────────

_MONEY = ("revenue", "net_profit_attr_parent", "cf_operating", "capex", _H + "fcf")
# 编号 → (默认标题, 回答什么问题, [(格名, 单位, 画法, [键])])
_YEARLY = {
    "revenue_growth": ("营业收入与同比增速", "收入长期增长有多快，近年在加速还是放缓",
                       [("营业收入", "money", "bar", ["revenue"]), ("同比增速", "ratio", "line", [_H + "revenue_yoy"])]),
    "margins": ("毛利率、营业利润率与归母净利率", "赚钱能力是变好还是变差，变化来自毛利还是费用",
                [("利润率", "ratio", "line", [_H + "gross_margin", _H + "operating_margin", _H + "net_margin"])]),
    "roic_wacc": ("投入资本回报率与资本成本", "投进去的钱有没有赚回资本成本，优势能不能维持",
                  [("投入资本回报率", "ratio", "line", [_H + "roic"])]),
    "dupont": ("净资产收益率的拆解", "净资产收益率的变化来自利润率、周转还是杠杆",
               [("净资产收益率", "ratio", "line", [_H + "roe"]), ("归母净利率", "ratio", "line", [_H + "net_margin"]),
                ("总资产周转率", "x", "line", [_H + "asset_turnover"]), ("权益乘数", "x", "line", [_H + "equity_multiplier"])]),
    "cash": ("经营现金流、归母净利润与资本开支", "利润有没有变成现金，现金够不够支付资本开支",
             [("金额", "money", "bar", ["cf_operating", "net_profit_attr_parent", "capex"])]),
}
# 哪些提醒与这张图有关：营收重述不影响现金流图，商誉大增影响收入和投入资本
_REV, _NP, _YOY, _DEAL = "营业收入后来重述", "归母净利润后来重述", "营业收入同比按重述前", "商誉"
_MARKS = {"revenue_growth": (_REV, _YOY, _DEAL), "margins": (_REV, _NP), "roic_wacc": (_DEAL,), "dupont": (_REV, _NP), "cash": (_NP,),
          "summary_table": (_REV, _NP, _YOY, _DEAL)}
_TABLE = ["revenue", _H + "revenue_yoy", _H + "gross_margin", _H + "operating_margin", "net_profit_attr_parent", _H + "net_margin",
          _H + "roe", _H + "roic", _H + "debt_to_assets", "cf_operating", "capex", _H + "fcf"]
_SPANS = (("DCF 三档（悲观、中性、乐观）", "valuation.dcf_bear", "valuation.dcf_base", "valuation.dcf_bull"),
          ("DCF 蒙特卡洛（P5、P50、P95）", "valuation.mc_p5", "valuation.mc_p50", "valuation.mc_p95"),
          *((f"可比公司 {n}", f"valuation.rel_{k}_lo", f"valuation.rel_{k}_mid", f"valuation.rel_{k}_hi")
            for k, n in (("pe", "PE（TTM）"), ("pe_ntm", "PE（未来十二个月）"), ("pb", "PB"), ("ev_ebitda", "EV/EBITDA"), ("ev_sales", "EV/收入"))),
          *((f"回归 {n}", f"valuation.rel_reg_{k}_lo", f"valuation.rel_reg_{k}_fit", f"valuation.rel_reg_{k}_hi")
            for k, n in (("pe", "PE"), ("pb", "PB"))))
IDS = (*_YEARLY, "valuation_range", "summary_table")


def _latest(ledger, key: str, as_of: date):
    """分析时点前最新一期。估值结果的期间是建模日，不是年度。"""
    got = [f for (k, _), fs in ledger._facts.items() if k == key for f in fs if f.as_of <= as_of]      # noqa: SLF001
    return max(got, key=lambda f: (f.as_of, f.period), default=None)


def _source(ledger, c: Chart, as_of: date) -> str:
    """图下的资料来源：数字最初从哪里取的；有自己算的就写明。"""
    names, own, todo, done = [], False, list(c.refs), set()
    while todo:
        ref = todo.pop(0)
        if ref in done:
            continue
        done.add(ref)
        key, per = ref.split("@")
        if key.startswith("valuation.") and key != "valuation.price":
            own = True
            continue
        try:
            f = citable.lookup(ledger, key, per, as_of)
        except (KeyError, LookAheadError):
            continue
        if f.method is Method.COMPUTED:
            own = True
            todo += [r for r in f.derived_from if r.count("@") == 1]
            continue
        cite = citable.find(ledger, key, per)
        names.append(cite.source if cite else source_label(f.source_id))
    names = list(dict.fromkeys(n for n in names if n))
    return "资料来源：" + "、".join([*names, *(["本报告计算"] if own else [])]) if names or own else ""


def _build(ledger, period: str, as_of: date) -> tuple[list[Chart], dict[str, str]]:
    t = HI.table(ledger, period, as_of)
    rows, out, why = {r.key: r for r in t.rows}, [], {}
    money = next((f.unit for k in _MONEY if k in rows for f in rows[k].cells.values()), "元")

    def series(key: str, years: list[str]) -> Series:
        r = rows[key]
        return Series(r.label, key, [float(r.cells[y].value) if y in r.cells else None for y in years])

    def trim(keys: list[str], years: list[str]) -> list[str]:
        have = [i for i, y in enumerate(years) if any(y in rows[k].cells for k in keys)]
        return years[have[0]:have[-1] + 1] if have else []

    def notes(keys: list[str], years: list[str], marks: tuple[str, ...]) -> list[str]:
        """空着的年份为什么空，以及与这张图有关的提醒（`marks` 是提醒里的关键词）。"""
        out = []
        for k in keys:
            by: dict[str, list[str]] = {}
            for y in years:
                if y in rows[k].gaps:
                    by.setdefault(rows[k].gaps[y], []).append(y)
            out += [f"{rows[k].label} {HI._years(ys)} 年没有数：{reason}" for reason, ys in by.items()]
        return out + [f"{y[:4]} 年{x}" for y in years for x in t.marks.get(y, []) if any(w in x for w in marks)]

    for cid, (title, question, spec) in _YEARLY.items():
        keys = [k for _, _, _, ks in spec for k in ks]
        if lack := [HI._LABEL[k] for k in keys if k not in rows]:
            why[cid] = f"{'、'.join(lack)}不足 {MIN_YEARS} 年"
            continue
        c = Chart(cid, title, question, "years", "")
        if cid == "roic_wacc":
            w = _latest(ledger, "valuation.wacc", as_of)
            if w is None:
                why[cid] = "没有资本成本"
                continue
            c.line = {"name": "现在的资本成本", "value": float(w.value), "ref": f"{w.key}@{w.period}"}
            c.notes.append("资本成本是现在的，过去各年并不相同，只作参照")
        c.years = trim(keys, t.periods)
        c.panels = [Panel(n, money if u == "money" else u, form, [series(k, c.years) for k in ks]) for n, u, form, ks in spec]
        c.unit_note = _unit(*(p.unit for p in c.panels))
        c.notes += notes(keys, c.years, _MARKS[cid])
        out.append(c)

    spans = []
    for name, lo, mid, hi in _SPANS:
        a, m, b = (_latest(ledger, k, as_of) for k in (lo, mid, hi))
        if a is not None and b is not None and a.value <= b.value:
            spans.append(Span(name, float(a.value), float(m.value) if m else None, float(b.value),
                              [f"{x.key}@{x.period}" for x in (a, m, b) if x is not None]))
    if spans:
        c = Chart("valuation_range", "各估值方法的每股价值区间", "不同方法给出的价值相差多大，现价落在哪里", "range",
                  f"单位：{money}/股", spans=spans)
        if (p := _latest(ledger, "valuation.price", as_of)) is not None:
            c.line = {"name": "现价", "value": float(p.value), "ref": f"{p.key}@{p.period}"}
        out.append(c)
    else:
        why["valuation_range"] = "没有估值区间"

    keys = [k for k in _TABLE if k in rows]
    years = trim(keys, t.periods)[-TABLE_YEARS:]
    if "revenue" in rows and len(years) >= MIN_YEARS:
        c = Chart("summary_table", "主要财务数据", "近几年的收入、利润、回报和现金流一览", "table", _unit(money), years=years,
                  notes=notes(keys, years, _MARKS["summary_table"]))
        c.panels = [Panel(rows[k].label, k_unit(rows[k]), "row", [series(k, years)]) for k in keys]
        out.append(c)
    else:
        why["summary_table"] = f"营业收入不足 {MIN_YEARS} 年"
    for c in out:
        c.source = _source(ledger, c, as_of)
    return out, why


def k_unit(row) -> str:
    return next(iter(row.cells.values())).unit


def _unit(*units: str) -> str:
    return "单位：" + "、".join(dict.fromkeys({"ratio": "%", "x": "倍"}.get(u, f"亿{u}") for u in units))


def menu(ledger, period: str, as_of: date) -> list[Chart]:
    """这家公司能画的图。`id`、`title`（默认标题）、`question`、`refs` 给写作方挑图用。"""
    return _build(ledger, period, as_of)[0]


def missing(ledger, period: str, as_of: date) -> dict[str, str]:
    """{画不了的图: 为什么}。"""
    return _build(ledger, period, as_of)[1]


# ── 正文里的标记 ──────────────────────────────────────────────

def check(text: str, charts: list[Chart]) -> list[str]:
    """标记写得对不对。空列表 = 没问题。"""
    out, ids, seen = [], {c.id for c in charts}, set()
    good = [m.span() for m in MARK.finditer(text)]
    for m in _ANY.finditer(text):
        if not any(a <= m.start() < b for a, b in good):
            out.append(f"图表标记「{m.group(0)[:40]}」要独占一行，写成 {{{{图:编号}}}} 或 {{{{图:编号|标题}}}}，编号只用小写英文字母和下划线")
    for m in MARK.finditer(text):
        cid, title = m.group(1), (m.group(2) or "").strip()
        if cid not in ids:
            out.append(f"没有编号为 {cid} 的图。能用的是：{'、'.join(sorted(ids)) or '（没有）'}")
        elif cid in seen:
            out.append(f"图 {cid} 用了不止一次，全文只能用一次")
        seen.add(cid)
        if _DIGIT.search(title):
            out.append(f"图 {cid} 的标题里不要写数字或占位符，数字由图表给出")
    return out


def used(text: str, charts: list[Chart]) -> list[tuple[Chart, str]]:
    """正文用到的图，按出现顺序：(图, 标题)。标题不合要求或与前面的图重名时用默认标题。"""
    by, out, names = {c.id: c for c in charts}, {}, set()
    for m in MARK.finditer(text):
        if (c := by.get(m.group(1))) is not None and c.id not in out:
            title = (m.group(2) or "").strip()
            title = c.title if not title or _DIGIT.search(title) or title in names else title
            names.add(title)
            out[c.id] = (c, title)
    return list(out.values())


def caption(title: str) -> str:
    return f"图表：{title}（见图表数据）"


def plain(text: str, charts: list[Chart] = ()) -> str:
    """标记换成一行文字，读者看不到大括号。同一张图的第二处、不认得的编号、写错的标记去掉。"""
    left = {c.id: caption(t) for c, t in used(text, charts)}
    text = MARK.sub(lambda m: left.pop(m.group(1), ""), text)
    return re.sub(r"\n{3,}", "\n\n", _ANY.sub("", text)) if _ANY.search(text) or "\n\n\n" in text else text


# ── 落盘 ──────────────────────────────────────────────────────

def to_json(found: list[tuple[Chart, str]]) -> dict:
    return {"version": VERSION, "charts": [{**asdict(c), "title": title, "line_text": caption(title), "refs": c.refs} for c, title in found]}


def place(out: Path | str | None, body: str, ledger, period: str, as_of: date) -> tuple[str, list[str]]:
    """成稿这一步：图的数据存成 `charts.json`，正文里的标记换成一行文字。返回 (正文, 要告诉人的问题)。

    report.md 里只有这一行文字，旧页面照常显示；会画图的页面拿 `line_text` 找到位置换成图。
    一张都没用就删掉旧的 `charts.json`。出错不影响研报本身。"""
    path = Path(out) / FILE if out is not None else None
    if path is not None:
        path.unlink(missing_ok=True)                       # 上一次的图与这次的正文对不上
    if not _ANY.search(body):
        return body, []
    try:
        charts = menu(ledger, period, as_of)
        found = used(body, charts)
        for c, _ in found:
            for r in c.refs:
                citable.lookup(ledger, *r.split("@"), as_of)
        if found and path is not None:
            path.write_text(json.dumps(to_json(found), ensure_ascii=False, indent=1, allow_nan=False), encoding="utf-8")
        return plain(body, charts), [f"图表：{x}" for x in check(body, charts)]
    except Exception as e:                                 # noqa: BLE001
        return plain(body), [f"图表没有做出来（{e.__class__.__name__}: {str(e)[:120]}），研报里没有图"]


def load(out: Path | str) -> dict | None:
    """读回 `charts.json`。旧研报没有这个文件，返回 None。"""
    try:
        d = json.loads((Path(out) / FILE).read_text(encoding="utf-8"))
        return d if d.get("version") == VERSION else None
    except (OSError, ValueError, AttributeError):
        return None


def from_json(d: dict) -> list[Chart]:
    keep = {f for f in Chart.__dataclass_fields__}
    out = []
    for x in d.get("charts") or []:
        c = Chart(**{k: v for k, v in x.items() if k in keep})
        c.panels = [Panel(**{**p, "series": [Series(**s) for s in p["series"]]}) for p in x["panels"]]
        c.spans = [Span(**s) for s in x["spans"]]
        out.append(c)
    return out


# ── 画图（看板用；网站页面自己画） ─────────────────────────────

W, LEFT, RIGHT = 720, 64, 16
NAMED = 132                      # 折线末端直接写名称和数值时，右边留的宽度
CSS = """
.chart{--c1:#24589c;--c2:#d9703a;--c3:#2f9e8f;--grid:#e7e7e7;--axis:#c2c2c2;--cs:var(--card);margin:18px 0 22px}
@media(prefers-color-scheme:dark){.chart{--c1:#5b8fd9;--c2:#d9743f;--c3:#2a9d8a;--grid:#303030;--axis:#474747}}
.chart figcaption b{display:block;font-size:1rem;line-height:1.5;padding-bottom:6px;margin-bottom:6px;border-bottom:1px solid var(--axis)}
.chart figcaption .no{margin-right:.6em;color:inherit;font-size:inherit}.chart .src{margin-top:8px;padding-top:6px;border-top:1px solid var(--grid);color:var(--dim);font-size:.8rem}
.chart figcaption span,.chart .cn{color:var(--dim);font-size:.8rem}
.chart svg{display:block;width:100%;height:auto;margin-top:8px}.chart text{font-size:12px;fill:var(--dim)}
.chart text.v{fill:var(--ink)}.chart text.u{font-weight:600}.chart .g{stroke:var(--grid)}.chart .a{stroke:var(--axis)}
.chart .ref{stroke:var(--dim);stroke-width:1.5;stroke-dasharray:6 4}
.chart .key{display:inline-block;width:10px;height:10px;border-radius:2px;margin:0 5px 0 12px}
.chart .key.dash{width:18px;height:0;border-radius:0;border-top:2px dashed var(--dim);vertical-align:middle}
.chart .pt{outline:none;cursor:pointer}.chart .hit{fill:transparent}.chart .pt:is(:hover,:focus) .hit{fill:var(--dim);fill-opacity:.1}
.chart .tip{display:none;pointer-events:none}.chart .pt:is(:hover,:focus) .tip{display:block}
.chart svg:has(.pt:hover) .pt:focus:not(:hover) :is(.tip,.hit){display:none}
.chart .tip rect{fill:var(--cs);stroke:var(--axis)}.chart .tip text{fill:var(--ink)}.chart .tip .h{font-weight:600}
.chart td:not(:first-child),.chart th:not(:first-child){text-align:right;font-variant-numeric:tabular-nums}
"""


def show(v: float | None, unit: str) -> str:
    if v is None:
        return "—"
    if unit == "ratio":
        return f"{v * 100:.1f}%"
    if unit in ("元", "美元"):
        return f"{v / 1e8:,.1f}"
    return f"{v:,.2f}"


def _ticks(lo: float, hi: float) -> list[float]:
    """三到六个整齐的刻度，盖住 lo 到 hi。"""
    if hi <= lo:
        lo, hi = lo - abs(lo or 1) * .1, hi + abs(hi or 1) * .1
    raw = (hi - lo) / 4
    mag = 10 ** math.floor(math.log10(raw))
    step = next(s * mag for s in (1, 2, 2.5, 5, 10) if s * mag >= raw * .999)
    a = math.floor(lo / step + 1e-9)
    return [i * step for i in range(a, math.ceil(hi / step - 1e-9) + 1)]


def _tick(v: float, unit: str, step: float) -> str:
    x, s = (v * 100, step * 100) if unit == "ratio" else (v / 1e8, step / 1e8) if unit in ("元", "美元") else (v, step)
    n = next((k for k in range(4) if abs(round(s, k) - s) < s * 1e-6), 3)
    return f"{x + 0:,.{n}f}" + ("%" if unit == "ratio" else "")


FADE = ' fill-opacity=".45"'       # 只有一组柱子时，往年用浅色，最近一年用实色


def _right(c: Chart) -> float:
    """右边留多宽：有一格是几条折线时，名称和数值写在线的末端。"""
    return NAMED if any(p.form == "line" and len(p.series) > 1 for p in c.panels) else RIGHT


def _labels(p: Panel, x, y, band: float) -> list[str]:
    """直接标在图上的数，只标看图要用的：一组柱子标每年（挤不下只标首尾和高低点），一条线标首尾和高低点，几条线标最后一年。"""
    say = lambda px, py, v, how="middle", name="": (
        f'<text class="v" x="{px:.1f}" y="{py:.1f}" text-anchor="{how}">{escape(name)}{show(v, p.unit)}</text>')
    last = [(s, max((i for i, v in enumerate(s.values) if v is not None), default=None)) for s in p.series]
    if len(p.series) > 1:
        if p.form != "line":
            return []
        ends = sorted(((y(s.values[i]), x(i), s.values[i], s.name) for s, i in last if i is not None), key=lambda e: e[0])
        at, out = -1e9, []
        for py, px, v, name in ends:                             # 靠得太近就往下错开
            at = max(py + 4, at + 15)
            out.append(say(max(px + 10, x(len(p.series[0].values) - 1) + 10), at, v, "start", name + " "))
        return out
    have = [(i, v) for i, v in enumerate(p.series[0].values) if v is not None]
    if p.form == "bar" and band > max(_wide(show(v, p.unit)) for _, v in have) + 4:
        pick = have
    else:
        ends = [have[0], have[-1], max(have, key=lambda t: t[1]), min(have, key=lambda t: t[1])]
        pick = []
        for t in dict.fromkeys(ends):                            # 首尾优先，挨着的不重复标
            if all(abs(t[0] - o[0]) * band > 44 for o in pick):
                pick.append(t)
    near = lambda i: [v for j, v in have if abs(j - i) == 1]
    up = lambda i, v: v >= 0 if p.form == "bar" else sum(n - v for n in near(i)) <= 0   # 线往哪边走，数就写在另一边
    return [say(x(i), y(v) + (-9 if up(i, v) else 18), v) for i, v in pick]


def _panel(p: Panel, c: Chart, top: float, h: float, named: bool) -> list[str]:
    vals = [v for s in p.series for v in s.values if v is not None] + ([c.line["value"]] if c.line else [])
    lo, hi = min(vals), max(vals)
    if p.form == "bar" or (lo > 0 and lo < hi * .6):
        lo = min(lo, 0)
    tk = _ticks(lo, max(hi, 0) if p.form == "bar" else hi)
    y = lambda v: top + h - (v - tk[0]) / (tk[-1] - tk[0]) * h
    band = (W - LEFT - _right(c)) / len(c.years)
    x = lambda i: LEFT + band * (i + .5)
    edge = W - _right(c)
    out = [f'<text class="v" x="{LEFT}" y="{top - 22:.1f}">{escape(p.name)}</text>'] if named else []
    for v in tk:
        out.append(f'<line class="{"a" if abs(v) < 1e-12 else "g"}" x1="{LEFT}" x2="{edge:.1f}" y1="{y(v):.1f}" y2="{y(v):.1f}"/>'
                   f'<text x="{LEFT - 8}" y="{y(v) + 4:.1f}" text-anchor="end">{_tick(v, p.unit, tk[1] - tk[0])}</text>')
    if p.form == "bar":
        n = len(p.series)
        w = min(24.0, (band * .72 - 2 * (n - 1)) / n)
        for j, s in enumerate(p.series):
            for i, v in enumerate(s.values):
                if v is None:
                    continue
                x0 = x(i) - (n * w + 2 * (n - 1)) / 2 + j * (w + 2)
                a, b, r = y(0), y(v), min(4.0, w / 2, abs(y(v) - y(0)))
                d = 1 if b <= a else -1                          # 朝数据那一端圆角，基线那一端平直
                out.append(f'<path fill="var(--c{j + 1})"{"" if n > 1 or i == len(s.values) - 1 else FADE} d="M{x0:.1f},{a:.1f}V{b + d * r:.1f}Q{x0:.1f},{b:.1f} {x0 + r:.1f},{b:.1f}'
                           f'H{x0 + w - r:.1f}Q{x0 + w:.1f},{b:.1f} {x0 + w:.1f},{b + d * r:.1f}V{a:.1f}Z"/>')
    if c.line:
        v = c.line["value"]
        out.append(f'<line class="ref" x1="{LEFT}" x2="{edge:.1f}" y1="{y(v):.1f}" y2="{y(v):.1f}"/>')           # 名称和数值写在图题下面，不压在折线上
    if p.form == "line":
        for j, s in enumerate(p.series):
            run: list[str] = []
            for i, v in enumerate([*s.values, None]):            # 断开的年份不连线
                if v is not None:
                    run.append(f"{x(i):.1f},{y(v):.1f}")
                    continue
                if len(run) > 1:
                    out.append(f'<polyline fill="none" stroke="var(--c{j + 1})" stroke-width="2" stroke-linejoin="round" '
                               f'stroke-linecap="round" points="{" ".join(run)}"/>')
                out += [f'<circle cx="{q.split(",")[0]}" cy="{q.split(",")[1]}" r="4" fill="var(--c{j + 1})" stroke="var(--cs)" stroke-width="2"/>'
                        for q in run]
                run = []
    out += _labels(p, x, y, band)
    for i, yr in enumerate(c.years):
        out.append(_hit(x(i) - band / 2, top, band, h, [
            (f"{yr[:4]} 年", ""), *((s.name, show(s.values[i], p.unit)) for s in p.series),
            *([(c.line["name"], show(c.line["value"], p.unit))] if c.line else [])]))
    return out


def _wide(text: str) -> float:
    """12 号字大约多宽：汉字和全角标点一个字宽，其余六成。"""
    return sum(12 if ord(ch) > 0x2E7F else 7.2 for ch in text)


def _hit(x: float, y: float, w: float, h: float, rows: list[tuple[str, str]]) -> str:
    """一块感应区：鼠标移上去或点一下就显示 `rows`（第一行是标题）。只用 CSS，看板、单独打开的网页都有效。"""
    wide = max(_wide(a) + (_wide(b) + 16 if b else 0) for a, b in rows) + 20
    tall = 18 * len(rows) + 12
    left = x + w + 6 if x + w / 2 < W / 2 else x - wide - 6         # 放在旁边，不盖住正在看的数
    if w > W / 3:                                                  # 整行的感应区：靠右放在行内
        left = W - wide - 4
    left, top = min(max(left, 2), W - wide - 2), max(y + min(0, h - tall) / 2, 2)
    text = "".join(f'<text class="{"h" if i == 0 else "d"}" x="{left + 10:.1f}" y="{top + 19 + 18 * i:.1f}">{escape(a)}</text>'
                   + (f'<text x="{left + wide - 10:.1f}" y="{top + 19 + 18 * i:.1f}" text-anchor="end">{escape(b)}</text>' if b else "")
                   for i, (a, b) in enumerate(rows))
    say = escape("，".join(f"{a} {b}".strip() for a, b in rows), quote=True)
    return (f'<g class="pt" tabindex="0" role="img" aria-label="{say}"><rect class="hit" x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}"/>'
            f'<g class="tip"><rect x="{left:.1f}" y="{top:.1f}" width="{wide:.1f}" height="{tall}" rx="8"/>{text}</g></g>')


def _years_svg(c: Chart) -> str:
    named, h = len(c.panels) > 1, {1: 220, 2: 150}.get(len(c.panels), 96)
    y, out = 14.0, []
    for p in c.panels:
        y += 34 if named else 0
        out += _panel(p, c, y, h, named)
        y += h + 16
    band = (W - LEFT - _right(c)) / len(c.years)
    out += [f'<text x="{LEFT + band * (i + .5):.1f}" y="{y + 10:.1f}" text-anchor="middle">{yr[:4]}</text>' for i, yr in enumerate(c.years)]
    return _wrap(c, y + 20, out)


def _range_svg(c: Chart) -> str:
    left, row = 196, 40
    tk = _ticks(min(0.0, *(s.low for s in c.spans)), max([s.high for s in c.spans] + ([c.line["value"]] if c.line else [])))
    x = lambda v: left + (v - tk[0]) / (tk[-1] - tk[0]) * (W - left - 40)
    top, out = 30, []
    end = top + row * len(c.spans)
    for v in tk:
        out.append(f'<line class="g" x1="{x(v):.1f}" x2="{x(v):.1f}" y1="{top}" y2="{end}"/>'
                   f'<text x="{x(v):.1f}" y="{end + 18}" text-anchor="middle">{_tick(v, "x", tk[1] - tk[0])}</text>')
    for i, s in enumerate(c.spans):
        cy = top + row * (i + .5)
        out.append(f'<text class="v" x="{left - 12}" y="{cy + 4:.1f}" text-anchor="end">{escape(s.name)}</text>'
                   f'<rect fill="var(--c1)" fill-opacity=".55" x="{x(s.low):.1f}" y="{cy - 6:.1f}" width="{max(x(s.high) - x(s.low), 2):.1f}" height="12" rx="4"/>')
        lo, hi = x(s.low) - 7, x(s.high) + 7
        if c.line:                                             # 现价那条线正好穿过数字时，数字挪到线的另一边
            at = x(c.line["value"])
            lo = at - 6 if lo - _wide(show(s.low, "")) - 4 < at < lo + 4 else lo
            hi = at + 6 if hi - 4 < at < hi + _wide(show(s.high, "")) + 4 else hi
        out.append(f'<text class="v" x="{lo:.1f}" y="{cy + 4:.1f}" text-anchor="end">{show(s.low, "")}</text>'
                   f'<text class="v" x="{hi:.1f}" y="{cy + 4:.1f}">{show(s.high, "")}</text>')
        if s.mid is not None:
            out.append(f'<circle cx="{x(s.mid):.1f}" cy="{cy:.1f}" r="5" fill="var(--c1)" stroke="var(--cs)" stroke-width="2"/>')
        out.append(_hit(left, cy - row / 2, W - left, row, [
            (s.name, ""), ("低", show(s.low, "")), *([("中", show(s.mid, ""))] if s.mid is not None else []), ("高", show(s.high, "")),
            *([(c.line["name"], show(c.line["value"], ""))] if c.line else [])]))
    if c.line:
        v, near = c.line["value"], x(c.line["value"]) > W - 120
        out.append(f'<line class="ref" x1="{x(v):.1f}" x2="{x(v):.1f}" y1="{top - 8}" y2="{end}"/>'
                   f'<text class="v" x="{x(v):.1f}" y="{top - 14}" text-anchor="{"end" if near else "middle"}">{escape(c.line["name"])} {v:,.2f}</text>')
    return _wrap(c, end + 28, out)


def _wrap(c: Chart, h: float, parts: list[str]) -> str:
    parts = sorted(parts, key=lambda x: x.startswith('<g class="pt"'))       # 感应区和数值框放最上面，不被别的线和字盖住
    return f'<svg viewBox="0 0 {W} {h:.0f}" role="img" aria-label="{escape(c.title, quote=True)}">{"".join(parts)}</svg>'


def _data_table(c: Chart) -> str:
    if c.kind == "range":
        head = ["方法", "低", "中", "高"]
        rows = [[s.name, *(show(v, "") for v in (s.low, s.mid, s.high))] for s in c.spans]
        if c.line:
            rows.append([c.line["name"], "—", show(c.line["value"], ""), "—"])
    else:
        head = ["指标", *(y[:4] for y in c.years)]
        rows = [[s.name, *(show(v, p.unit) for v in s.values)] for p in c.panels for s in p.series]
        if c.line:
            rows.append([c.line["name"], *["" for _ in c.years[1:]], show(c.line["value"], "ratio")])
    th = "".join(f'<th scope="col">{escape(x)}</th>' for x in head)
    return (f'<div class="tbl"><table><thead><tr>{th}</tr></thead><tbody>'
            + "".join("<tr>" + "".join(f"<td>{escape(x)}</td>" for x in r) + "</tr>" for r in rows) + "</tbody></table></div>")


def figures(out: Path | str) -> dict[str, str]:
    """{正文里的那一行: 图的 HTML}，给看板用。没有图时为空。"""
    d = load(out)
    return {caption(c.title): figure(c, no=i) for i, c in enumerate(from_json(d), 1)} if d else {}


def figure(c: Chart, title: str = "", no: int = 0) -> str:
    """一张图的 HTML：图号和标题、单位与期间、图、备注、资料来源、数据表。颜色随日夜外观变。"""
    span = f"{c.years[0][:4]}–{c.years[-1][:4]} 年" if c.years else ""
    names = [s.name for p in c.panels for s in p.series]
    key = "".join(f'<i class="key" style="background:var(--c{i + 1})"></i>{escape(n)}' for i, n in enumerate(names)) \
        if len(c.panels) == 1 and len(names) > 1 else ""
    if c.line and c.kind == "years":
        key += f'<i class="key dash"></i>{escape(c.line["name"])} {show(c.line["value"], "ratio")}'
    tag = f'<span class="no">图 {no}</span>' if no else ""
    head = f'<figcaption><b>{tag}{escape(title or c.title)}</b><span>{"，".join(x for x in (c.unit_note, span) if x)}{key}</span></figcaption>'
    note = f'<div class="cn">注：{escape("；".join(c.notes))}</div>' if c.notes else ""
    note += f'<div class="src">{escape(c.source)}</div>' if c.source else ""
    if c.kind == "table":
        return f'<figure class="chart">{head}{_data_table(c)}{note}</figure>'
    body = _range_svg(c) if c.kind == "range" else _years_svg(c)
    return f'<figure class="chart">{head}{body}{note}<details><summary>图表数据</summary>{_data_table(c)}</details></figure>'
