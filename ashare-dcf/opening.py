# -*- coding: utf-8 -*-
"""期初口径（设计 docs/design/2026-12-26-dcf-assumptions-v2.md）：税率、营运资金目标、可摊销资产、
今年已公布的费用与资本开支、最近一期季报的权益桥。金额亿元。规则与 us-dcf/opening.py 相同，两包各留一份。"""
from __future__ import annotations
import datetime as dt
import numpy as np
import ashare_data as D

YTD_TAX_GAP = 0.05                       # 今年累计税率离近三年中位数超过此数，多半有一次性税款
TREND_GAP = 0.10                         # 四年同向且最新值离均值超过此比例，目标取最新值
TAX_DEFAULT, TAX_RANGE = 0.25, (0.05, 0.45)   # 取不到时用法定税率
JOINT = ("对联营企业和合营企业的投资收益", "其中:对联营企业和合营企业的投资收益")   # 权益法收益，已是税后
AMORTIZABLE = ("无形资产", "开发支出", "长期待摊费用", "使用权资产")
NONOP = ("长期股权投资", "投资性房地产", "其他非流动金融资产", "其他权益工具投资")   # 收益不进经营利润，按账面加回
CAPEX = "购建固定资产、无形资产和其他长期资产所支付的现金"


def _v(df, item, p):
    return D.val(df, item, p)


# ---------- 税率 ----------
def tax_at(inc, p) -> float | None:
    """`p` 期有效税率，分母不含权益法投资收益（那部分已是税后）；亏损或缺数为 None。"""
    pt, tx = _v(inc, "利润总额", p), _v(inc, "所得税费用", p)
    if not pt or tx is None:
        return None
    pt -= next((v for k in JOINT if (v := _v(inc, k, p)) is not None), 0.0)
    return tx / pt if pt > 0 else None


def tax_rate(hist: list, ytd: float | None = None) -> tuple[float, str]:
    """第 1–5 年有效税率与说明：近三年中位数（一次性税款不拉偏）；今年已公布季度相差不大时用今年的。"""
    xs = [x for x in hist if x is not None and np.isfinite(x)][-3:]
    if not xs:
        return TAX_DEFAULT, f"没有可用的历史税率，暂用法定 {TAX_DEFAULT:.0%}，请核对"
    med = float(np.clip(np.median(xs), *TAX_RANGE))
    note = f"近三年 {'／'.join(f'{x:.1%}' for x in xs)}，中位数 {np.median(xs):.1%}"
    if ytd is None or not 0 < ytd < 0.60:
        return med, note
    if abs(ytd - med) <= YTD_TAX_GAP:
        return float(np.clip(ytd, *TAX_RANGE)), note + f"；取今年已公布季度的 {ytd:.1%}"
    return med, note + f"；今年已公布季度为 {ytd:.1%}，相差较大，可能有一次性税款，未采用"


# ---------- 营运资金 ----------
def wc_target(hist: list) -> float:
    """周转天数或占比在第 5 年要到的水平：近三年均值；四年同向变化且最新值已明显偏离时取最新值。没有数据为 0。"""
    xs = [float(x) for x in hist if x is not None and np.isfinite(x)]
    if not xs:
        return 0.0
    mean, d = float(np.mean(xs[-3:])), np.diff(xs[-4:])
    if len(d) == 3 and (all(d > 0) or all(d < 0)) and abs(xs[-1] - mean) > TREND_GAP * abs(mean):
        return xs[-1]
    return mean


def notes_at(bal, p, last, fin_notes: dict | None) -> dict | None:
    """年报附注只有最近一年的：一年内到期的非流动资产里金融资产的部分，其他期按同一比例拆，各期口径才一致。

    `p` 不是最近年报时去掉受限资产（历史年份不知道当时的金额）。"""
    if not fin_notes or p == last:
        return fin_notes
    fin, tot = fin_notes.get("nca1y_fin"), _v(bal, "一年内到期的非流动资产", last)
    if fin is None or not tot:
        return None
    share = min(1.0, float(fin) / 1e8 / tot)
    return dict(nca1y_fin=share * (_v(bal, "一年内到期的非流动资产", p) or 0.0) * 1e8)


# ---------- 余额 ----------
def amortizable(bal, p, onca: float) -> tuple[float, str]:
    """其他非流动资产里会逐年摊销的部分。四个科目都没有取到时不设上限（返回整个科目）。"""
    got = {k: v for k in AMORTIZABLE if (v := _v(bal, k, p)) is not None}
    if not got:
        return float(onca), "没有取到明细科目，按整个其他非流动资产算"
    return min(float(sum(got.values())), float(onca)), "、".join(got) + "；摊完为止，长期股权投资、商誉等不摊"


def nonop(bal, p) -> float:
    return round(sum(_v(bal, k, p) or 0.0 for k in NONOP), 4)


def bridge(bal, last: str, interim: str | None, balances, fin_notes: dict | None = None) -> dict:
    """企业价值到股东价值用的余额，取年报之后最近一期季报；没有季报就是年报数。

    `balances`：`ashare_calibrate.opening_balances`。受限资金、财务公司科目的处理与期初相同；受限金额只有年报
    附注披露，沿用年报。季报缺货币资金或负债合计时整段退回年报，不混用两期。"""
    def at(p, notes):
        o = balances(bal, p, notes)
        return dict(cash=o["cash"] + o["tfa"], debt=o["st"] + o["cur"] + o["lt"], mi=o["mi"], nonop=nonop(bal, p))
    out = dict(at(last, fin_notes), end=last, years=0.0, note="年报之后没有季报，用年报余额")
    if not interim:
        return out
    day = f"{interim[:4]}-{interim[4:6]}-{interim[6:]}"
    if _v(bal, "货币资金", interim) is None or _v(bal, "负债合计", interim) is None:
        return dict(out, note=f"{day} 季报没有取到货币资金或负债合计，用年报余额")
    notes = notes_at(bal, interim, last, fin_notes)
    kept = (fin_notes or {}).get("encumbered")
    if kept:
        notes = dict(notes or {}, encumbered=kept)
    b = at(interim, notes)
    note = f"取自 {day} 季报" + ("；受限资金季报不披露，沿用年报" if kept else "")
    if out["debt"] and b["debt"] < 0.5 * out["debt"]:
        note += f"；⚠ 有息负债 {b['debt']:,.1f}，不到年报 {out['debt']:,.1f} 的一半，请核对是还清了还是没取到"
    f = lambda p: dt.date(int(p[:4]), int(p[4:6]), int(p[6:]))
    return dict(b, end=interim, years=round((f(interim) - f(last)).days / 365.0, 4), note=note)


# ---------- 首年已公布 ----------
def first_year(inc, cf, interim: str | None) -> dict:
    """今年已公布季度的费用与资本开支（累计数）；没有取到的科目不给，首年该项仍按判断的全年比率。"""
    if not interim:
        return {}
    got = dict(sell=_v(inc, "销售费用", interim), admin=_v(inc, "管理费用", interim),
               rd=_v(inc, "研发费用", interim), capex=_v(cf, CAPEX, interim))
    return {k: round(float(v), 6) for k, v in got.items() if v is not None}
