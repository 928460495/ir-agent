"""估值检查与只展示的参考项（设计 docs/design/2026-12-26-dcf-assumptions-v2.md 第三节）。

- `split_ideas()` 从判断项稿子里摘出「参考项:」行：还没成形、没进主估值的业务，例如特斯拉的机器人。
- `compute()` 建表前算好四件事，写进假设页最上面：现价要求营收或毛利率再高多少、营收下降情景、采购承诺、未成形业务。
  全部用 `V.recompute`（独立复算）算，**不改主估值**。
- `messages()` 把检查区里「请核对」的几项写成一句话，进估值摘要。
"""
from __future__ import annotations

import copy
import re

KEY = "ideas"
FORMAT = "参考项: <业务名> | <第10年营收> | <做成后的营业利润率> | <做成的概率> | <主预测以外还要再投入多少> | <理由与依据>"
_LINE = re.compile(r"^\s*(?:[-*]\s*)?\**参考项\**\s*[:：]\s*(.+?)\s*$")
DECLINE = -0.05                    # 营收下降情景：第二年起每年的增速
_FIELDS = ("name", "revenue", "margin", "prob", "note")


def _num(s: str) -> float | None:
    m = re.search(r"-?\d[\d,]*(?:\.\d+)?", s or "")
    if not m:
        return None
    v = float(m.group(0).replace(",", ""))
    return v / 100 if "%" in s else v


def clean(items) -> list[dict]:
    """读回 JSON 或稿子里的参考项；不合格的丢掉（只展示，不值得为它停下来）。"""
    out = []
    for x in items or []:
        try:
            d = dict(name=str(x["name"]).strip(), revenue=float(x["revenue"]), margin=float(x["margin"]),
                     prob=float(x["prob"]), note=str(x.get("note") or "").strip())
            if x.get("spend") is not None:              # 2026-12-27 起；旧文件没有
                d["spend"] = float(x["spend"])
        except (KeyError, TypeError, ValueError):
            continue
        if d["name"] and d["revenue"] > 0 and -1 < d["margin"] < 1 and 0 <= d["prob"] <= 1 and d.get("spend", 0) >= 0:
            out.append(d)
    return out


def split_ideas(text: str, unit: str) -> tuple[str, list[dict], list[str]]:
    """→ (其余文字, 参考项, 没读进来的说明)。`unit`：营收应写的单位（亿元 / 百万美元）。"""
    keep, got, notes = [], [], []
    for x in text.splitlines():
        m = _LINE.match(x)
        if not m:
            keep.append(x)
            continue
        p = [c.strip().strip("`") for c in m.group(1).split("|")]
        rev = _revenue(p[1], unit) if len(p) > 1 else None
        spend = _revenue(p[4], unit) if len(p) > 5 else None      # 没写再投入（旧写法五段）→ 说明里写明没有扣
        one = clean([dict(name=p[0], revenue=rev, margin=_num(p[2]), prob=_num(p[3]), spend=spend,
                          note=" | ".join(p[4 if spend is None else 5:]))]) \
            if len(p) >= 4 and None not in (rev, _num(p[2]), _num(p[3])) and "%" in p[2] and "%" in p[3] else []
        if one:
            got += one
        else:
            notes.append(f"参考项一行没读进来（需写业务名、第10年营收（单位{"亿美元" if unit == "百万美元" else unit}）、带 % 的利润率与概率、理由）：{m.group(1)}")
    return "\n".join(keep), got, notes


def _revenue(s: str, unit: str) -> float | None:
    """第 10 年营收 → 工作簿单位。认「亿美元」「百万美元」「亿元」；单位不认识就不读，免得差一百倍。"""
    v = _num(s)
    if v is None:
        return None
    t = s.replace(" ", "")
    if unit == "百万美元":
        return v * 100 if "亿美元" in t else v if "百万美元" in t else v * 1000 if "十亿美元" in t else None
    return v * 10000 if "万亿元" in t else v if "亿元" in t else None


def prompt(us: bool) -> str:
    unit = "亿美元" if us else "亿元"
    return "\n".join([
        "**还没成形的业务（可选，只展示，不进估值）**",
        "如果市场很看重某项还没有像样营收的业务（例如无人驾驶、机器人），不要把它塞进营收增速，另起一行写在这里；没有就不写。"
        "代码会算出它做成后每股值多少、乘上概率、减去再投入以后是多少，放在表里供参考。分解式里列了「新业务」的，每个都要写。",
        f"`{FORMAT}`（营收与再投入写成「300 {unit}」，利润率与概率带 %；"
        f"再投入只写主预测的研发费用、资本开支里还没有算进去的部分，都算进去了写「0 {unit}」）",
    ])


# ---------- 计算 ----------
def _shift(V, inp: dict, key: str, x: float) -> float:
    i = copy.deepcopy(inp)
    i[key] = float(i.get(key) or 0.0) + x
    return float(V.recompute(i)[1]["ps"])


def _need(V, inp: dict, key: str, price: float, lo: float, hi: float) -> float | None:
    """每股价值等于现价时 Δ 应为多少；范围内得不到就给 None。取离 0 最近的一段，再二分。"""
    f0 = _shift(V, inp, key, 0.0) - price
    if abs(f0) < 1e-9 * max(1.0, price):
        return 0.0
    end, a, fa = (hi if f0 < 0 else lo), 0.0, f0
    n = 24
    for k in range(1, n + 1):
        b = end * k / n
        fb = _shift(V, inp, key, b) - price
        if fa * fb <= 0:
            for _ in range(40):
                m = (a + b) / 2
                fm = _shift(V, inp, key, m) - price
                a, b, fa = (m, b, fm) if fa * fm > 0 else (a, m, fa)
            return (a + b) / 2
        a, fa = b, fb
    return None


def _decline(V, inp: dict) -> float:
    i = copy.deepcopy(inp)
    J = i.get("judged") or i
    J["growth"] = [J["growth"][0]] + [DECLINE] * (len(J["growth"]) - 1)
    return float(V.recompute(i)[1]["ps"])


def _ideas(items: list[dict], inp: dict, dv: dict, unit: str, money: str) -> list[dict]:
    """第 10 年的利润按主模型同一套终值口径折成今天的每股价值，再乘概率，减去再投入（按第 5 年折现；投了不一定做成，所以不乘概率）。"""
    D = inp["dcf"]
    tt, g, w = D["终值所得税率 t_term"], D["永续增长率 g"], dv["wacc"]
    wt, roic = dv.get("wacc_term") or w, dv["roic"]
    sh = _shares(inp)
    out = []
    for x in items:
        nopat = x["revenue"] * x["margin"] * (1 - tt)
        v = nopat * (1 + g) * max(0.0, 1 - g / roic) / (wt - g) if roic > 0 and wt > g else 0.0
        full = v / (1 + w) ** 10 / sh
        spend = x.get("spend")
        cost = (spend or 0.0) / (1 + w) ** 5 / sh
        less = "没有扣前期投入，偏高。" if spend is None else f"减去主预测以外的再投入 {spend:,.0f} {unit}（每股 {cost:.2f} {money}）。"
        out.append(dict(name=x["name"], ps=full * x["prob"] - cost,
                        text=f"第 10 年营收 {x['revenue']:,.0f} {unit}、营业利润率 {x['margin']:.0%}，做成时每股 {full:.2f} {money}，"
                             f"× 概率 {x['prob']:.0%}。{less}{x['note']}"))
    return out


def _shares(inp: dict) -> float:
    o, F = inp["o"], inp.get("fin") or {}
    base = o.get("摊薄股数（百万股）") or o.get("总股本（亿股）")
    return float(base) + float(F.get("增发股数（百万股）") or F.get("ns") or 0.0)


def compute(a, cal: dict, inp: dict, V, us: bool) -> dict:
    """`inp`：中性档工作簿的输入。返回写进 `judg["checks"]` 的一块。"""
    dv = V.recompute(inp)[1]
    price = float(cal["meta"]["price"])
    out = {"need_g": _need(V, inp, "dg", price, -.30, .30), "need_m": _need(V, inp, "dm", price, -.60, .60),
           "decline": _decline(V, inp)}
    c = cal.get("commit") or {}
    if c.get("amount"):
        out["commit"] = {"ps": c["amount"] / _shares(inp), "note": c["note"]}
    unit, money = ("百万美元", "美元") if us else ("亿元", "元")
    out[KEY] = _ideas(getattr(a, KEY, None) or [], inp, dv, unit, money)
    return out


def messages(items: list[dict], show) -> list[str]:
    """检查区「请核对」的几项 → 一句一条。常量已由折现率告警说过，不重复。"""
    return [f"检查区「{x['label']}」为 {show(x['value'], x['fmt'])}，界线 {show(x['limit'], x['fmt'])}，请核对：{x['note']}"
            for x in items or [] if x["state"] == "请核对" and x["key"] != "const"]
