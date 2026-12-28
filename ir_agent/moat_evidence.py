"""护城河的多年证据，以及它与估值假设的对照（第三批第 6 项）。

此前护城河多半只引用一年数据；判「窄」却让超额回报一直保持下去，也没有人问。这里做两件事：
1. 把账本里最近十年的投入资本回报率、毛利率、营业利润率排成一张表，写战略稿时给模型看；
2. 拿宽窄、趋势与判断项对照，**只提示，不改数，也不停**。

回报率用 `operators/ratios.py` 的同一个公式，只读账本、不往里写 —— 写进去会改变历史分位和可引用的事实目录。
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

YEARS = 10
TAX_OK = (-0.1, 0.5)               # 实际税率在这以外的年份，税后回报率失真（可口可乐 2017 年税改，81%）
JUMP = 0.4                        # 投入资本与营收之比一年变动超过四成：多半是科目缺失或换了口径
ENOUGH, BAD_YEARS = 7, 3          # 判「宽」至少要有的可用年份；低于资本成本达到几年就提示
NARROW_MAX = 0.03
FIELDS = ("kind", "strength", "years", "trend", "counter", "wrong")
_KEYS = ("operating_profit", "income_tax", "total_profit", "total_equity", "cash_and_equivalents")


def _pc(x) -> str:
    return "—" if x is None else f"{float(x):.1%}"


# ── 证据表 ─────────────────────────────────────────────────────

def _year(ledger, period: str, as_of: date) -> dict:
    from ir_agent.operators import ratios as R

    f = lambda k: R._get(ledger, k, period, as_of, None)
    prof = R._profitability(f)
    val = lambda k: float(prof[k][0]) if k in prof and prof[k][0] is not None else None
    rev = f("revenue_total") or f("revenue")
    row = {"period": period, "roic": None, "gm": val("gross_margin"), "om": val("operating_margin"),
           "invested": None, "revenue": float(rev.value) if rev else None, "why": "", "note": ""}
    got = {k: f(k) for k in _KEYS}
    if any(v is None for v in got.values()):
        return {**row, "why": "科目不全"}
    debt = R._debt_of(f)
    row["invested"], row["debt"] = float(got["total_equity"].value + debt - got["cash_and_equivalents"].value), float(debt)
    tp, tax = got["total_profit"].value, got["income_tax"].value
    rate = float(tax / tp) if tp > 0 else None              # 亏损年份的税率没有意义，不据此剔除
    if rate is not None and not TAX_OK[0] <= rate <= TAX_OK[1]:
        row["tax_why"] = f"这一年实际税率 {rate:.0%}，不正常，回报率跟着失真"
    if row["invested"] <= 0:
        return {**row, "why": "投入资本为负"}
    if (hit := R._market(f).get("roic")) and hit[0] is not None:
        row["roic"] = float(hit[0])
    elif got["operating_profit"].currency != "USD" and f("interest_expense_fe") is None:
        if debt:
            return {**row, "why": "没有利息费用"}
        tp = got["total_profit"].value                  # 没有有息负债：利息按零算（中国准则的营业利润已扣利息，公式要加回；茅台 2018–2020 接口不列这一项）
        rate = Decimal(0) if tp == 0 else got["income_tax"].value / tp
        row["roic"] = float(got["operating_profit"].value * (1 - rate)) / row["invested"]
        row["note"] = "没有有息负债，利息按零算"
    if row["roic"] is not None and abs(row["roic"]) > 1:
        return {**row, "roic": None, "why": "投入资本太小，回报率没有意义"}      # 不留 -122998.82% 这样的数
    return row


def _flag_jumps(rows: list[dict]) -> None:
    """投入资本与营收对不上的年份标出来。既与上一年比，也与最近一个可用的年份比，都对不上才标 ——
    只有一年数据坏了时，恢复正常的那一年不受牵连。

    有息负债突然消失是另一回事：真用现金还债，投入资本（权益 + 负债 − 现金）不会变；变了就是科目缺失，
    一直标到负债重新出现为止（否则连缺五年只标第一年，后四年虚高的回报率都成了依据）。"""
    good = prev = None
    had = 0.0                                               # 负债消失前有多少；0 = 没有这回事
    for b in rows:
        if b["why"] or b["roic"] is None:
            prev = None
            continue
        jumps = []
        for a in (prev, good):
            if a is not None:
                raw = b["invested"] / a["invested"]
                rel = raw * a["revenue"] / b["revenue"] if a["revenue"] and b["revenue"] else raw
                jumps.append((raw - 1, abs(raw - 1) > JUMP and abs(rel - 1) > JUMP))
        if jumps and all(x for _, x in jumps):
            b["why"] = f"投入资本变动 {jumps[0][0]:+.0%}，与营收对不上：多半是科目缺失、换了口径，或一次大额融资、回购"
            if prev is not None and jumps[0][0] < 0 < prev["debt"] and b["debt"] <= prev["debt"] * .1:
                had = prev["debt"]
        elif had and b["debt"] <= had * .1:
            b["why"] = "有息负债从前面某一年起突然消失，投入资本偏小，多半是科目缺失"
        if not b["why"]:
            good, had = b, 0.0
        prev = b


def build(ledger, as_of: date, wacc: float | None = None, years: int = YEARS) -> dict:
    """{rows, wacc, peer}。`why` 非空的年份不作依据；`rows` 为空表示账本里没有年度数据。"""
    from ir_agent.operators import ratios as R

    try:
        periods = R.annual_periods(ledger, as_of, years=years + 1)
    except Exception:                                   # noqa: BLE001 —— 证据表是附带的，取不到就没有
        periods = []
    rows = [_year(ledger, p, as_of) for p in periods]
    _flag_jumps(rows)
    for r in rows:
        tax_why = r.pop("tax_why", "")
        r["why"] = r["why"] or tax_why
        r.pop("debt", None)
    rows = [r for r in rows[-years:] if r["roic"] is not None or r["gm"] is not None]
    peer = {}
    if rows:
        for k, key in (("roic", "roic"), ("gm", "gross_margin"), ("om", "operating_margin")):
            hit = R._get(ledger, f"{key}.peer_median", rows[-1]["period"], as_of, None)
            if hit is not None:
                peer[k] = float(hit.value)
    return {"rows": rows, "wacc": wacc, "peer": peer}


def _good(ev: dict) -> list[dict]:
    return [r for r in ev.get("rows") or [] if r["roic"] is not None and not r["why"]]


def usable(ev: dict) -> int:
    return len(_good(ev))


def below(ev: dict) -> int:
    return sum(r["roic"] < ev["wacc"] for r in _good(ev)) if ev.get("wacc") else 0


def wacc_of(cal: dict | None) -> float | None:
    """校准结果 → 现在的加权资本成本（与工作簿同一公式）。"""
    try:
        d = cal["dcf"]
        return float((1 - d["wd"]) * (d["rf"] + d["beta"] * d["erp"]) + d["wd"] * d["kd"] * (1 - cal["gen"]["tax"]))
    except (KeyError, TypeError):
        return None


def table(ev: dict) -> list[str]:
    rows, w = ev.get("rows") or [], ev.get("wacc")
    if not rows:
        return []
    out = [f"多年证据表（最近 {len(rows)} 个年度，代码由账本算出）",
           f"各年都与**现在的**资本成本 {_pc(w)} 比，这是近似：过去各年的资本成本并不相同。" if w else
           "资本成本这次没有取到，只列回报率本身。", "",
           "| 年度 | 投入资本回报率 | 减资本成本（百分点） | 毛利率 | 营业利润率 | 说明 |", "| --- | --- | --- | --- | --- | --- |"]
    for r in rows:
        ok = r["roic"] is not None and not r["why"]
        gap = f"{(r['roic'] - w) * 100:+.1f}" if ok and w else "—"
        say = f"⚠ 不作依据：{r['why']}" if r["why"] else r["note"] or ("" if ok else "回报率算不出")
        out.append(f"| {r['period']} | {_pc(r['roic'])} | {gap} | {_pc(r['gm'])} | {_pc(r['om'])} | {say or '—'} |")
    if (p := ev.get("peer")):
        out.append(f"| 同业中位数（{rows[-1]['period']}） | {_pc(p.get('roic'))} | — | {_pc(p.get('gm'))} | {_pc(p.get('om'))} | — |")
    out += ["", f"回报率可用的有 {usable(ev)} 年" + (f"，其中低于资本成本的有 {below(ev)} 年。" if w else "。")]
    return out


def for_strategy(ev: dict, *, history: bool = False) -> str:
    """给战略稿的那一段：表，加上哪些年份能用占位符引用。`history`：账本事实目录带十年年份表，往年也能引用。"""
    t = table(ev)
    if not t:
        return ""
    if history:
        return "\n".join([*t, "用法：判断宽窄要看多年，不能只引用最近一年；标了「不作依据」的年份不要用。要引用往年的数，用账本事实目录里年份表的占位符。"])
    return "\n".join([*t, "用法：判断宽窄要看多年，不能只引用最近一年；标了「不作依据」的年份不要用。最近几年能用占位符引用的见上面的账本事实，"
                         "更早的年份用文字说（例如「多数年份高于资本成本」），不写数字。"])


# ── 战略稿：写全了没有，与多年数据对不对得上 ─────────────────────

def strategy_facts(moats: list, ev: dict) -> list[str]:
    """撰写时交给审核者的事实。读回旧稿时不调用。"""
    out = []
    for m in moats:
        if m.kind.name == "NONE":
            continue
        lack = [n for n, v in (("能维持多少年", m.years), ("趋势", m.trend), ("最强的反面证据", m.counter),
                               ("什么情况说明判断错了", m.wrong)) if not v]
        if lack:
            out.append(f"护城河「{m.kind.value}」没有写或没有读到：{'、'.join(lack)}（这一行应有七段，第四段写 加强 / 不变 / 减弱）")
    if width([{"strength": m.strength} for m in moats]) == "宽" and ev.get("rows"):
        n, bad = usable(ev), below(ev)
        if n < ENOUGH:
            out.append(f"护城河判为宽，但回报率可用的只有 {n} 年（不足 {ENOUGH} 年）。请说明凭什么很有把握维持十年以上，或改判。")
        if bad >= BAD_YEARS:
            out.append(f"护城河判为宽，但可用的 {n} 年里有 {bad} 年回报率低于资本成本（按现在的资本成本，近似）。请解释，或改判。")
    return out


def width(moats: list[dict]) -> str:
    """几条护城河按最宽的算；一条都读不出时为空。"""
    got = {m.get("strength") for m in moats or []}
    return next((w for w in ("宽", "窄", "无") if w in got), "")


# ── 与判断项对照 ───────────────────────────────────────────────

def _om_hist(judg: dict, market: str) -> list[tuple[float, str]]:
    """与工作簿同口径的历史营业利润率：毛利率 − 税金及附加 − 各费用率。毛利率历史末尾可能带中报，按年份个数截。"""
    from ir_agent import opex_judg as OJ
    h, gm = (judg or {}).get("opex_hist") or {}, (judg or {}).get("gm_hist") or []
    if (gy := (judg or {}).get("gm_years")):               # A 股：缺营业成本的年份只从毛利率历史里剔除，按年份对齐
        by = dict(zip(gy, gm))
        h = {**h, "years": h.get("years") or []}
        keep = [i for i, y in enumerate(h["years"]) if y in by]
        gm = [by[h["years"][i]] for i in keep]
        h = {k: [v[i] for i in keep if i < len(v)] for k, v in h.items()}
    years, tsur, out = h.get("years") or [], float((judg or {}).get("tsur") or 0) if market == "cn" else 0.0, []
    for i, y in enumerate(years[:len(gm)]):
        cost = [h[x][i] for x in OJ.OPEX_ITEMS.get(market, ()) if i < len(h.get(x) or [])]
        if len(cost) == len(OJ.OPEX_ITEMS.get(market, ())) and None not in cost:
            out.append((float(gm[i]) - tsur - sum(map(float, cost)), str(y)))
    return out


def block(out_dir, ev: dict, judg: dict, *, market: str = "us", industry_growth: float | None = None) -> dict:
    """判断项那一步用的一块：护城河判断（读 strategy.md，人可能改过）、证据表、历史极值。没有战略稿给 {}。"""
    from ir_agent import opex_judg as OJ
    from ir_agent import strategy

    p = Path(out_dir) / "strategy.md"
    if not p.exists():
        return {}
    moats = [{**{k: getattr(m, k) for k in FIELDS[1:]}, "kind": m.kind.value} for m in strategy.parse(p.read_text(encoding="utf-8")).moats]
    if not moats:
        return {}
    om = _om_hist(judg, market) + [(r["om"], r["period"]) for r in ev.get("rows") or [] if r["om"] is not None]
    h = (judg or {}).get("opex_hist") or {}
    low = {}
    for x in OJ.OPEX_ITEMS.get(market, ()):
        got = [(float(v), str(y)) for v, y in zip(h.get(x) or [], h.get("years") or []) if v is not None]
        if got and x != getattr(OJ, "OTHER", None):                       # 重组、减值这类本来就该往零走
            low[x] = list(min(got))
    return {"schema": 1, "moats": moats, "evidence": ev, "om_max": list(max(om)) if om else None, "cost_min": low,
            "tsur": float((judg or {}).get("tsur") or 0) if market == "cn" else 0.0, "industry_growth": industry_growth}


def hints(a, b: dict, growth: list | None = None) -> list[dict]:
    """[{item, text}]：`item` 是稳态行的内部名（网站把提示放在那一行旁边），与哪一行都无关时为空。"""
    from ir_agent import opex_judg as OJ

    if not b or not b.get("moats"):
        return []
    st = {OJ.row_label(r): r for r in a.steady_rows}
    out: list[dict] = []
    say = lambda item, text: out.append({"item": item, "text": text})
    w, prem = width(b["moats"]), st.get(OJ.ROIC_PREMIUM)
    if prem is not None:
        v = float(prem.base)
        if w == "窄" and v >= NARROW_MAX - 1e-9:
            say(OJ.ROIC_PREMIUM, f"护城河判为窄，{OJ.show(OJ.ROIC_PREMIUM)}取 {_pc(v)}。窄只对应约 10 年，请说明 10 年后为什么还有超额回报。")
        elif w == "无" and v > 0:
            say(OJ.ROIC_PREMIUM, f"判断没有护城河，{OJ.show(OJ.ROIC_PREMIUM)}却取 {_pc(v)}。没有护城河时长期超额回报应当接近 0，请说明理由。")
    costs = ["稳态" + x for x in OJ.OPEX_ITEMS.get(a.market, ())]
    if b.get("om_max") and OJ.STEADY_GM in st and all(c in st for c in costs):
        top, when = b["om_max"]
        for case, name in (("base", "中性"), ("bull", "乐观")):
            om = float(getattr(st[OJ.STEADY_GM], case)) - float(b.get("tsur") or 0) - sum(float(getattr(st[c], case)) for c in costs)
            if om > top + 5e-4:
                say(OJ.STEADY_GM, f"稳态营业利润率{name}档 {_pc(om)}，高过历史最高的 {_pc(top)}（{when}）。请说明为什么成熟以后会比历史上最好的一年还高。")
                break
    for x, (low, when) in (b.get("cost_min") or {}).items():
        r = st.get("稳态" + x)
        if r is not None and float(r.base) < low - 5e-4 and not any(k in (r.note or "") for k in ("规模", "护城河", "摊薄", "杠杆")):
            say("稳态" + x, f"稳态{x}中性档 {_pc(r.base)}，低于历史最低的 {_pc(low)}（{when}），理由里没有提到规模或护城河。请补上依据。")
    g = b.get("industry_growth")
    if g is not None and growth and len(growth) >= 5 and any(m.get("trend") == "减弱" for m in b["moats"]) and growth[4] > g + 5e-4:
        say("", f"护城河判断为减弱，但第 5 年营收增速 {_pc(growth[4])} 仍高于行业多年增速 {_pc(g)}。请说明份额为什么还能扩大。")
    return out


def terminal_hint(dv: dict) -> str:
    """建模之后：预测期最后一年算出来的回报率低于长期资本成本，却假设以后的新增投资有超额回报。"""
    calc, w, roic = dv.get("roic_calc"), dv.get("wacc_term") or dv.get("wacc"), dv.get("roic")
    if calc is None or w is None or roic is None or not (calc < w and roic > w + 1e-9):
        return ""
    return (f"预测期最后一年投入资本回报率算出来是 {_pc(calc)}，低于长期资本成本 {_pc(w)}，却假设以后新增投资的回报比资本成本高 "
            f"{(roic - w) * 100:.1f} 个百分点。请说明为什么成熟以后反而会变好。")


def lines(b: dict, hs: list[dict]) -> list[str]:
    """给审核者、待签清单和研报附录：护城河判断、多年证据、对照提示。"""
    if not b:
        return []
    out = ["**护城河判断与多年证据**（对照只提示，不改数，也不拦签名）", ""]
    for m in b["moats"]:
        more = "；".join(f"{n}：{m[k]}" for n, k in (("能维持", "years"), ("趋势", "trend"), ("最强的反面证据", "counter"),
                                                   ("什么情况说明判断错了", "wrong")) if m.get(k))
        out.append(f"- {m['kind']}（{m['strength']}）" + (f"：{more}" if more else ""))
    out += ["", *table(b.get("evidence") or {}), ""]
    return out + ([f"- ⚠ {h['text']}" for h in hs] if hs else ["- 与稳态假设对照，没有发现对不上的地方。"])


def prompt(b: dict) -> str:
    """填判断项时看的一段。"""
    return "\n".join(["**护城河与长期回报**（填稳态值时用）", "", *lines(b, [])[2:-2], "",
                      "宽窄的定义：窄 = 大概率能维持十年；宽 = 十年很有把握、二十年大概率。稳态行的理由要与上面的判断对得上。"])


def note(hs: list[dict]) -> str:
    return f"护城河与估值假设对照有 {len(hs)} 条提示（只提示，没有改数）：" + " ".join(h["text"] for h in hs) if hs else ""


def wrong(d) -> str:
    """读回时的格式检查：空串 = 没问题。"""
    if not isinstance(d, dict) or not isinstance(d.get("moats"), list) or not all(isinstance(m, dict) for m in d["moats"]):
        return "moats 应是一组 {…}，不用手改"
    return ""
