"""折现率作为签字前要确认的一项（设计 2026-12-26 第二节）。

清单列出算折现率用的每个数、来源和日期；人不同意时只改一处：`ke_adjust` 的「加减」（股权成本加几个百分点，
写小数，如 0.01）和「理由」。改 Beta 或风险溢价本身不开放：那几个数要能和来源对上。
"""
from __future__ import annotations

KEY, ADJ = "rates", "ke_adjust"
VALUE, WHY = "加减", "理由"
LIMIT = 0.03                                            # 超过三个百分点多半是把百分数写成了整数
DRIFT = 0.0025                                          # 建模时折现率与签字时差过这么多就提醒


def wacc(d: dict, tax, adj: float = 0.0) -> float:
    return (1 - d["wd"]) * (d["rf"] + d["beta"] * d["erp"] + adj) + d["wd"] * d["kd"] * (1 - float(tax or 0))


def block(cal: dict) -> dict:
    """签字清单要列的数。取不全就返回空，清单不列这一节。"""
    d = cal.get("dcf") or {}
    if any(d.get(k) is None for k in ("rf", "erp", "beta", "kd", "wd")):
        return {}
    tax = (cal.get("gen") or {}).get("tax")
    keep = ("name", "value", "date", "source", "status")
    return {**{k: float(d[k]) for k in ("rf", "erp", "beta", "kd", "wd")}, "tax": float(tax or 0), "wacc": wacc(d, tax),
            "inputs": [{k: x.get(k) for k in keep} for x in (cal.get("meta") or {}).get("rate_inputs") or []]}


def clean(d) -> tuple[float, str, str]:
    """→ (加减, 理由, 哪里写错了)。"""
    if d in (None, "", {}):
        return 0.0, "", ""
    if not isinstance(d, dict):
        return 0.0, "", f'{ADJ} 应写成 {{"{VALUE}": 0.01, "{WHY}": "……"}}'
    raw, why = d.get(VALUE), " ".join(str(d.get(WHY) or "").split())
    try:
        v = float(raw or 0)
    except (TypeError, ValueError):
        return 0.0, why, f"股权成本的加减应写小数（加一个百分点写 0.01），现在是「{raw}」"
    if not abs(v) <= LIMIT:
        return 0.0, why, f"股权成本的加减不能超过 {LIMIT:.0%}，现在是「{raw}」（加一个百分点写 0.01）"
    if v and not why:
        return 0.0, "", f"股权成本加减了 {v:+.2%}，要在「{WHY}」里写明原因"
    return v, why, ""


def dump(value: float, why: str) -> dict:
    return {VALUE: value, WHY: why}


def lines(r: dict, adj: float, why: str) -> list[str]:
    if not r:
        return []
    src = {x["name"]: "，".join(y for y in (x.get("source"), x.get("date")) if y) for x in r.get("inputs") or []}

    def by(*words):
        return next((v for w in words for k, v in src.items() if w in k), "") or "—"
    out = ["💰 **折现率**（签字即认可这几个数；不同意就在 assumptions.json 的 ke_adjust 里给股权成本加减，并写理由）：", "",
           "| 项目 | 取值 | 来源 |", "| --- | --- | --- |",
           f"| 无风险利率 | {r['rf']:.2%} | {by('无风险')} |",
           f"| 股权风险溢价 | {r['erp']:.2%} | {by('加权后', '风险溢价')} |",
           f"| Beta | {r['beta']:.3f} | 五年日收益对大盘回归，再向 1 靠拢三分之一 |",
           f"| 股权成本加减 | {adj:+.2%} | {why or '没有调整'} |",
           f"| 税前债务成本 | {r['kd']:.2%} | — |",
           f"| 债务占比 | {r['wd']:.1%} | 有息负债 ÷（有息负债 + 市值） |",
           f"| **折现率（WACC）** | **{wacc(r, r['tax'], adj):.2%}** | 由上面各项算出 |"]
    bad = [x["name"] for x in r.get("inputs") or [] if x.get("status") == "constant"]
    if bad:
        out += ["", f"⚠ {'、'.join(bad)}没有取到当天数据，用的是写死的备用数；这样签字后不会出估值，要先重跑。"]
    return out


def drift(r: dict, cal: dict, adj: float) -> str:
    """建模时重取的折现率与签字时差多少；差得不多返回空。"""
    now = block(cal)
    if not r or not now or abs(now["wacc"] - r["wacc"]) <= DRIFT:
        return ""
    return f"折现率与签字时不同：签字时 {wacc(r, r['tax'], adj):.2%}，现在 {wacc(now, now['tax'], adj):.2%}（重新取数的结果），请核对"
