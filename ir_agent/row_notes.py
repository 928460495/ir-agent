"""判断项右侧三列「外部对照、理由、来源与日期」的内容（设计 2026-12-26 第四节），写进工作簿假设页。

外部对照只用已经取到的三种：公司指引（`disclosed`）、同业费用率（`opex_peers`，仅美股）、同规模公司的历史增速分布。
没有的就留空，不编。券商研报的数字按版权约定不进工作簿。
"""
from __future__ import annotations

GROWTH, GM = "营收增速", "毛利率"
_METRIC = {"营收增速": GROWTH, "毛利率": GM, "经营费用率": "经营费用率", "有效税率": "有效税率", "资本开支率": "资本开支率"}
MAX = 400                                               # 一格最多写这么多字


def _short(s: str) -> str:
    s = " ".join((s or "").split())
    return s if len(s) <= MAX else s[:MAX - 1] + "…"


def _plain(s: str) -> str:
    from ir_agent.handoff import _plain as p
    return _short(p(s))


def _sources(bases, as_of) -> str:
    out = []
    for b in bases or []:
        k = b.kind.value
        d = f"，{b.retrieved.isoformat()} 取得" if b.retrieved else ""
        out.append({"fact": "账本数据", "report": "本报告正文", "external": b.ref}.get(k, k) + d)
    when = f"填写于 {as_of.isoformat()}" if as_of else ""
    text = "；".join(dict.fromkeys(out))
    return _short(f"{text}（{when}）" if text and when else text or when)


def _guidance(rows: list[dict], year: dict) -> dict:
    """`year`：事项编号 → 财年。返回 {(判断项, 财年): 文字}。区间与单点都按对照表里换算好的比率写。"""
    out: dict = {}
    for r in rows or []:
        name = _METRIC.get(r.get("metric"))
        if name is None or r.get("assumed") is None or (r["low"] is None and r["high"] is None):
            continue
        lo, hi = r["low"], r["high"]
        v = (f"{lo:.1%}" if lo is not None and hi is not None and abs(hi - lo) < 1e-9
             else f"{lo:.1%}～{hi:.1%}" if None not in (lo, hi) else f"不低于 {lo:.1%}" if hi is None else f"不高于 {hi:.1%}")
        out.setdefault((name, year.get(r["id"])), []).append(f"公司指引（{r['period']}）{v}")
    return {k: "；".join(dict.fromkeys(v)) for k, v in out.items()}


def _base_rate(cal: dict, us: bool) -> str:
    import checks_sheet as K
    ends = cal["periods"]["annual"]
    rev = float(cal["rev"][ends[-1]])
    return (f"同规模公司五年年复合增速：九成低于 {K._limit(rev, us, 1):.1%}，九成五低于 {K._limit(rev, us, 2):.1%}")


def build(a, cal: dict, as_of, us: bool) -> dict:
    """→ {判断项: {第几年（稳态 0）: {ext, why, src, judged}}}。"""
    from ir_agent import opex_judg as OJ
    out: dict = {}

    def put(name, year, **kw):
        d = out.setdefault(name, {}).setdefault(year, {})
        for k, v in kw.items():
            if v:
                d[k] = v if k == "judged" else (d[k] + "；" + v if d.get(k) else v)
    for r in list(a.opex_rows) + list(a.steady_rows):
        put(OJ.row_label(r), r.year, why=_plain(r.note), src=_sources(r.bases, as_of), judged=True)
    if a._m() is not None:                              # 分解模式：各因子的理由在自己的表里
        for name in (GROWTH, GM):
            put(name, 1, why="由「1b_驱动分解」逐个因子合成，各因子的取值见那张表", src=_sources([], as_of))
        labels = {f.key: f.label for f in a._m().factors}
        for y in sorted({r.year for r in a.rows}):
            for r in (x for x in a.rows if x.year == y and x.note):
                name = GM if r.driver == "gross_margin" else GROWTH
                out.setdefault(name, {}).setdefault(y, {}).setdefault("_f", []).append(f"{labels.get(r.factor_key, r.factor_key)}：{_plain(r.note)}")
        for name in (GROWTH, GM):
            for y, d in out.get(name, {}).items():
                if (fs := d.pop("_f", None)):
                    d["why"] = _short("；".join(([d["why"]] if d.get("why") else []) + fs))
    else:
        for r in a.rows:
            put(GROWTH if r.driver == "growth" else GM, r.year, why=_plain(r.note), src=_sources(r.bases, as_of), judged=True)
    if a.anchor_y1 is not None:
        for name in (GROWTH, GM):
            out.setdefault(name, {})[1] = {"why": "首年按已公布季度推算，不是判断项", "src": "季报"}
    put(GROWTH, 2, ext=_base_rate(cal, us))
    first = _years(cal)
    known = {it["id"]: it.get("year") for it in (a.disclosed or {}).get("items") or []}
    for (name, fy), text in _guidance(a.disclosed_rows, known).items():
        y = first.get(fy)
        targets = [k for k in OJ.OPEX_ITEMS["us" if us else "cn"]] if name == "经营费用率" else [name]
        for t in targets:
            if y and (t in out or t in (GROWTH, GM)):
                put(t, y, ext=text if len(targets) == 1 else "合计" + text)
    items = (getattr(a, "opex_peers", None) or {}).get("items") or {}
    for item in items:
        from ir_agent import opex_peers
        put(f"稳态{item}", 0, ext=opex_peers.head(a.opex_peers, item))
    return out


def _years(cal: dict) -> dict:
    """财年 → 第几个预测年。"""
    return {int("".join(c for c in str(p) if c.isdigit())[:4]): i for i, p in enumerate(cal["periods"]["proj"], 1)}
