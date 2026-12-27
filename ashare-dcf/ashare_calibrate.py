# -*- coding: utf-8 -*-
"""A股 DCF 模板 — 假设校准层。从历史推导可推导的假设；判断项只给保守默认。"""
from __future__ import annotations
import warnings, datetime as dt
warnings.filterwarnings("ignore")
import numpy as np, pandas as pd
import ashare_data as D
import opening as OP

def _v(df, item, p): return D.val(df, item, p)
def _v0(df, item, p):
    x = D.val(df, item, p)
    return 0.0 if x is None else x
# 所有被上下限截断 / 落到默认值的校准项，集中记录在这里。
# 静默 clamp 会把「口径错误」伪装成「推导结果」——均胜电子实测税率 29.75%
# 被 hi=.25 悄悄截断，工作簿里只看得到 25%，看不出它曾被动过手脚。
_CLAMPS: list = []
# 本次校准 β 回归用的行情来源（2026-12-08 取价加了腾讯备用；`calibrate` 开头清空，同 _CLAMPS）
_PRICE_SRC: dict = {}


def _mean(xs, lo=None, hi=None, default=None, what=None):
    xs = [x for x in xs if x is not None and np.isfinite(x)]
    if not xs:
        if what is not None and default is not None:
            _CLAMPS.append(f"{what}：无可用历史数据，取默认值 {default:.4g}")
        return default
    m = raw = float(np.mean(xs))
    if lo is not None: m = max(m, lo)
    if hi is not None: m = min(m, hi)
    if what is not None and abs(m - raw) > 1e-12:
        rng = f"{'' if lo is None else f'{lo:.4g}'}–{'' if hi is None else f'{hi:.4g}'}"
        _CLAMPS.append(f"{what}：原值 {raw:.4g} 被截断至 {m:.4g}（允许区间 {rng}，样本 {len(xs)} 个）")
    return m


def _yoy_hedge(base_level, itm_now, itm_prev, lo=None, hi=None, what=None):
    """季节性对冲：基准水平 +（本期中期 − 去年同期中期）。

    **M2（final-review-plan2a 终审）**：形参曾叫 `last_annual`、这里的文档字符串
    与调用方 `note` 的键都曾写"最近年报值"——但 `_apply_expense_hedge` 传进来的
    从来不是单年年报值，而是近3年年报均值（`_mean(ratio(...))` 的结果）。三处
    改准，不再描述一个没被传进来的东西；`base_level` 具体是什么口径由调用方
    决定，本函数只管"在这个基准上加一份中期同比差分"。

    **为什么不直接用中期值当全年。** 两个方向的季节性都会系统性带偏：
    年末计提奖金、研发集中在下半年，H1 费用率偏低；而中期"×2 年化"会
    因收入非均匀分布抬高周转天数（生益 DPO 126→164，见下方 `_wc` 的注释）。
    同比差分只取"今年比去年同期多/少了多少"这一份增量，加到季节性干净的
    年报口径上，两种偏差各自抵消。

    任一中期缺失 → 退回年报原值。**缺数据不是"同比没变"**，但在没有更好
    信息时，年报口径本身是可辩护的；而硬凑一个差分会把噪声当增量。
    """
    if base_level is None:
        return None
    if itm_now is None or itm_prev is None:
        return float(base_level)
    m = raw = float(base_level) + (float(itm_now) - float(itm_prev))
    if lo is not None: m = max(m, lo)
    if hi is not None: m = min(m, hi)
    if what is not None and abs(m - raw) > 1e-12:
        rng = f"{'' if lo is None else f'{lo:.4g}'}–{'' if hi is None else f'{hi:.4g}'}"
        _CLAMPS.append(f"{what}（季节性对冲后）：原值 {raw:.4g} 被截断至 {m:.4g}（允许区间 {rng}）")
    return m


# 费用率三项**不设上下限**——原 `_mean(ratio("销售费用"), default=.02, ...)` 调用
# 本来就没有 lo/hi，只有 default。写计划时一度给了 (0, 0.30) 这类区间，那是
# 凭空引入的新截断：对冲只是换了个估计口径，没有理由顺手给它加一道原先不存在
# 的闸门。真出现异常值，应该在 _hedge_note 里看得见，而不是被悄悄夹住。
_EXPENSE_BOUNDS = {"sell": (None, None), "admin": (None, None), "rd": (None, None)}
_EXPENSE_LABEL = {"sell": "销售费用率", "admin": "管理费用率", "rd": "研发费用率"}


def _apply_expense_hedge(gen, itm_now, itm_prev, note):
    """把 gen 里的 sell/admin/rd 三项就地换成季节性对冲值，并在 note 里留痕。

    **留痕是硬要求。** 交付物写着这些参数「由历史校准」，读者有权知道
    校准用的是裸年报均值还是对冲后的值——没对冲就不留痕，留了痕就必须
    是真对冲过，两者不能含糊。
    """
    if not itm_now or not itm_prev:
        return
    for k, (lo, hi) in _EXPENSE_BOUNDS.items():
        base = gen.get(k)
        if base is None or itm_now.get(k) is None or itm_prev.get(k) is None:
            continue
        hedged = _yoy_hedge(base, itm_now[k], itm_prev[k],
                            lo=lo, hi=hi, what=_EXPENSE_LABEL[k])
        if hedged is None:
            continue
        # M2：键名曾叫 "annual"，但这里的 base 是近3年年报均值，不是单年年报值——
        # 改叫 "base"，与 _yoy_hedge 的形参改名同步，不再描述一个没被传进来的东西。
        note[k] = {"base": base, "hedged": round(hedged, 6)}
        gen[k] = hedged


# 非经营性金融资产（财务公司等，spec 2026-11-20-nonop-financial-assets）。茅台：拆出资金 990.96 亿、
# 占营收 59%，此前进「其他流动资产」随营收增长扣自由现金流，又没作为现金加回。
FIN_ASSET_CUR = ("拆出资金", "买入返售金融资产")
FIN_ASSET_NC = ("债权投资", "其他债权投资")
FIN_LIAB = ("吸收存款及同业存放", "卖出回购金融资产款")
NCA1Y = "一年内到期的非流动资产"


def fin_bridge(bal, p, fin_notes: dict | None = None) -> dict:
    """财务公司 / 类现金金融资产的净额（亿元）。

    fa_cur = 拆出资金 + 买入返售 + 一年内到期的非流动资产中附注确认为金融资产的部分（无附注 = 0，保守）
    fa_nc  = 债权投资 + 其他债权投资
    fl     = 吸收存款及同业存放 + 卖出回购（财务公司负债，配对扣除）
    restr  = 附注里质押 / 冻结 / 保证金等权利受限的（类）现金；法定准备金（对应已扣的吸收存款）与
             定期 / 不能随时支取的存款（期限限制）不扣 —— 台账裁定 2026-11-20
    net    = fa_cur + fa_nc − fl − restr
    `fin_notes` 金额单位为元（ir-agent 读年报附注得到），这里换成亿元。"""
    g = lambda k: _v0(bal, k, p)
    yi = lambda x: float(x) / 1e8
    items: list = []
    remarks: list = []      # 不改数的说明（不进明细小节：多数公司都有一年内到期科目，0 值进明细会改版式，终审 I3）
    fa_cur = 0.0
    for k in FIN_ASSET_CUR:
        if g(k):
            fa_cur += g(k); items.append((k, round(g(k), 4), "报表"))
    if g(NCA1Y):
        fin = (fin_notes or {}).get("nca1y_fin")
        if fin is None:
            remarks.append(f"未取到附注：{NCA1Y} {g(NCA1Y):.2f} 亿按经营性处理（保守）")
        else:
            v = min(g(NCA1Y), yi(fin))
            if v:
                fa_cur += v; items.append((f"{NCA1Y}（金融部分）", round(v, 4), "年报附注：一年内到期的债权投资等"))
    fa_nc = 0.0
    for k in FIN_ASSET_NC:
        if g(k):
            fa_nc += g(k); items.append((k, round(g(k), 4), "报表"))
    fl = 0.0
    for k in FIN_LIAB:
        if g(k):
            fl += g(k); items.append((f"减：{k}", round(-g(k), 4), "报表（财务公司负债）"))
    restr = sum(yi(v) for v in ((fin_notes or {}).get("encumbered") or {}).values())
    if restr:
        items.append(("减：质押 / 冻结等受限（类）现金", round(-restr, 4), "年报附注：所有权或使用权受限资产"))
    net = fa_cur + fa_nc - fl - restr
    kind = ("finance" if (fa_cur or fa_nc or fl) else "restricted_only" if restr else "none")
    return dict(fa_cur=fa_cur, fa_nc=fa_nc, fl=fl, restr=restr, net=net, items=items, remarks=remarks, kind=kind)


def strip_fin_income(inc, bal, p_last):
    """有财务公司金融资产时，营收口径用「营业收入」（剔除利息收入、手续费及佣金收入）——资产已按账面加回，它产生
    的收入就不能再在经营价值里资本化（终审 I1：茅台营业总收入 1720.54 = 营业收入 1688.38 + 利息收入 32.16）。
    返回 (income 表, 最近年报剔除额·亿元)；没有财务公司科目时原样返回。"""
    has = any(_v0(bal, k, p_last) for k in FIN_ASSET_CUR + FIN_ASSET_NC + FIN_LIAB)
    if not has or "营业收入" not in inc.columns or "营业总收入" not in inc.columns:
        return inc, 0.0
    out = inc.copy()
    out["营业总收入"] = inc["营业收入"].where(inc["营业收入"].notna(), inc["营业总收入"])
    adj = _v0(inc, "营业总收入", p_last) - _v0(inc, "营业收入", p_last)
    return out, adj


# ── 研发资本化（spec 2026-11-24-rd-capitalization；Damodaran *R&D Expenses*）──────────
# 与 us-dcf/valuation_lib.capitalize_rd 同式同键（两包不互相依赖，各留一份）。
RD_LIFE_DEFAULT = 5


def capitalize_rd(rd_hist: list, life: int) -> dict:
    """把历年费用化研发还原成一项资产。rd_hist 按时间升序，最后一个是当期（None 跳过）。
    · 研发资本 = 各年未摊销部分之和：t−i 年的支出还剩 (life−i)/life
    · 当期摊销 = 过去 life 年各摊 1/life（当期支出当年不摊）
    covered < life + 1 时研发资本被【系统性低估】（更早的支出取不到），complete=False 须提示。"""
    rd = [float(x) for x in rd_hist if x is not None and x == x]
    if not rd:
        return dict(asset=0.0, amort=0.0, life=life, covered=0, complete=False)
    asset = sum(rd[-1 - i] * (life - i) / life for i in range(min(life, len(rd))))
    amort = sum(rd[-1 - i] / life for i in range(1, min(life + 1, len(rd))))
    return dict(asset=round(asset, 4), amort=round(amort, 4), life=life,
                covered=len(rd), complete=len(rd) >= life + 1)


def _rd_series(inc, last: str) -> list[tuple[str, float]]:
    """[(年报期, 研发费用亿元)] 升序，截至 last；缺失年跳过。"""
    out = []
    for p in sorted(str(x) for x in inc.index if str(x).endswith("1231") and str(x) <= last):
        v = _v(inc, "研发费用", p)
        if v is not None:
            out.append((p, v))
    return out


def rd_history(inc, last: str) -> list[float]:
    """年报期研发费用（亿元）升序，截至 last；缺失年跳过。A 股利润表 2018 年起单列研发费用，更早取不到。"""
    return [v for _, v in _rd_series(inc, last)]


def _rd_block(inc, last: str, o: dict, rd_life: int | None, disc: dict | None, bal=None) -> dict:
    """cal["rdcap"]：研发资本、基期无形部分与非无形部分、年报研发投入表（取到时）。金额单位亿元。
    by_period：每个年报期按「截至该年的研发历史」资本化的 {asset, amort} —— 比率页历史列的研发资本化 ROIC 用它，
    不让历史列退回报表口径、与预测期混在一条线上（终审 I1）。notes：缺科目、历史不足的提示（终审 I3）。"""
    life = int(rd_life or RD_LIFE_DEFAULT)
    ser = _rd_series(inc, last)
    hist = [v for _, v in ser]
    r = capitalize_rd(hist, life)
    by_period = {}
    for k, (p, _) in enumerate(ser):
        c = capitalize_rd(hist[:k + 1], life)
        by_period[p] = dict(asset=c["asset"], amort=c["amort"])
    notes = []
    if bal is not None:
        miss = [k for k in ("无形资产", "开发支出") if k not in bal.columns]
        if miss:
            notes.append("资产负债表缺「" + "」「".join(miss) + "」，按 0 计入投入资本（ROIC 可能偏高）")
    if hist and not r["complete"]:
        notes.append("研发历史年数不足摊销期加一年，研发资本被系统性低估（研发资本化 ROIC 偏高）")
    disc = disc or {}
    tot = disc.get("total"); cap = disc.get("capitalized"); rate = disc.get("rate")
    tot = None if tot is None else float(tot) / 1e8
    cap = None if cap is None else float(cap) / 1e8
    if rate is None and tot and cap is not None:
        rate = cap / tot
    return dict(r, by_period=by_period, notes=notes, rd_hist=[round(x, 4) for x in hist][-12:], intan0=o["intan"],
                # 不取整：与期初 onca 精确相减，工作簿无形部分基期列才对得上
                nonintan0=o["onca"] - o["intan"], total=tot, capitalized=cap,
                rate=None if rate is None else float(rate))


def long_debt(bal, p) -> float:
    """长期有息债务（亿元）= 长期借款 + 应付债券。工作簿「长期借款（含应付债券）」一行就是它。"""
    return _v0(bal, "长期借款", p) + _v0(bal, "应付债券", p)


def debt_total(bal, p) -> float:
    """有息负债合计（亿元）：短期借款 + 一年内到期 + 长期借款 + 应付债券。"""
    return _v0(bal, "短期借款", p) + _v0(bal, "一年内到期的非流动负债", p) + long_debt(bal, p)


def opening_balances(bal, p, fin_notes: dict | None = None) -> dict:
    """最近年报期初余额，8 项资产 + 8 项负债权益，保证恒等。

    财务公司 / 类现金金融资产（`fin_bridge`）从其他流动 / 非流动资产与其他流动负债里移出，**净额并入
    交易性金融资产**：该格预测期按基期持有、不进营运资本，净负债已减去它 —— 等于按账面加回
    （台账裁定 2026-11-20）。质押冻结的受限部分从中扣出、移入其他非流动资产，恒等不变。"""
    g = lambda k: _v0(bal, k, p)
    ca, nca = g("流动资产合计"), g("非流动资产合计")
    o = dict(
        cash=g("货币资金"), tfa=g("交易性金融资产"),
        ar=g("应收票据及应收账款") or (g("应收票据") + g("应收账款")),
        inv=g("存货"))
    o["oca"] = ca - o["cash"] - o["tfa"] - o["ar"] - o["inv"]
    o["ppe"] = g("固定资产净额") or g("固定资产")
    o["cip"] = g("在建工程合计") or g("在建工程")
    o["onca"] = nca - o["ppe"] - o["cip"]
    # 无形资产与开发支出（公司自行资本化的研发在这里）—— 在倒挤的 onca 之内，投入资本要单独算它
    o["intan"] = g("无形资产") + g("开发支出")
    o["st"] = g("短期借款")
    o["ap"] = g("应付票据及应付账款") or (g("应付票据") + g("应付账款"))
    o["cur"] = g("一年内到期的非流动负债")
    o["ocl"] = g("流动负债合计") - o["st"] - o["ap"] - o["cur"]
    o["lt"] = long_debt(bal, p)
    o["oncl"] = g("负债合计") - g("流动负债合计") - o["lt"]
    o["mi"] = g("少数股东权益")
    o["eq"] = g("资产总计") - g("负债合计") - o["mi"]
    fb = fin_bridge(bal, p, fin_notes)
    if fb["fa_cur"] or fb["fa_nc"] or fb["fl"] or fb["restr"]:
        o["tfa"] += fb["net"]
        o["oca"] -= fb["fa_cur"]
        o["onca"] -= fb["fa_nc"] - fb["restr"]
        o["ocl"] -= fb["fl"]
    o["_check"] = (o["cash"]+o["tfa"]+o["ar"]+o["inv"]+o["oca"]+o["ppe"]+o["cip"]+o["onca"]) - \
                  (o["st"]+o["ap"]+o["ocl"]+o["cur"]+o["lt"]+o["oncl"]+o["mi"]+o["eq"])
    return o

def implied_da(inc, bal, cf, periods) -> list[float]:
    """OCF 倒推 D&A：OCF − 净利润 + Δ经营性营运资本。累计折旧增量会被处置冲减，不用。"""
    out = []
    for i in range(1, len(periods)):
        p0, p1 = periods[i-1], periods[i]
        def nwc(p):
            # 拆出资金、吸收存款等**留在**这里（终审 I5，2026-11-20）：合并现金流量表把「拆出资金净增加额」
            # 「客户存款和同业存放款项净增加额」列在经营活动，经营现金流已含它们，与这里的营运资本变动相互抵消。
            return (_v0(bal,"流动资产合计",p) - _v0(bal,"货币资金",p) - _v0(bal,"交易性金融资产",p)) - \
                   (_v0(bal,"流动负债合计",p) - _v0(bal,"短期借款",p) - _v0(bal,"一年内到期的非流动负债",p))
        ocf = _v(cf, "经营活动产生的现金流量净额", p1)
        ni = _v(inc, "净利润", p1)
        if ocf is None or ni is None: continue
        out.append(ocf - ni + (nwc(p1) - nwc(p0)))
    return out

def _gm_std_annual(gm_hist, ann, rev, cogs):
    """历史年度毛利率标准差——按与 gm_mean 相同的过滤条件（`n_ann_gm`）数
    年度项数，不把 gm_hist 末项（半年报）算进"历史年度"的离散度。

    I2（final-fix-D 终审）：ashare_build.py 写进 F 列给人看的是「Bull/Bear
    ＝±1 个历史年度毛利率标准差」，实际却一直拿 `round(np.std(gm_hist), 4)`
    喂给 anchor_three——gm_hist 最后一项就是本期中报毛利率，σ 因此混进了
    中报，且把 Base 值自己（往往正是那个离群的中报数）算进了它自己的
    离散度。600183 实跑：σ(全部 6 项) = 0.0383，σ(年度 5 项) = 0.0292，
    宽 31%。`gm_mean`（`gm_stats[0]`）早就用 `n_ann_gm` 过滤过同一件事
    （见 b13b276），这里复用同一套判据，不新写一份。
    """
    n_ann_gm = sum(1 for p_ in ann if rev.get(p_) and cogs.get(p_))
    return float(np.std(gm_hist[:n_ann_gm])) if n_ann_gm else float(np.std(gm_hist))


def _capex_from_growth(growth3, fa_turnover, maint_rate):
    """由各档营收增速推出各档资本开支（以占当年营收比表示）。

    **三档同值是情景分析的作弊方式。** 原实现三档都用「近三年 capex/营收
    均值线性收敛到折旧率」，于是 Bull 档 45% 的营收增速也配同样的资本
    开支——等于假设增长不需要投入，只把有利项调高。

    当年资本开支 = Δ营收 ÷ 目标固定资产周转率 + 维持性投资。
    前一项是扩产所需的新增固定资产，后一项≈折旧（维持现有产能）。
    营收下滑时增量项归零而非转负：**收缩不等于卖厂房**。

    以营收占比表示后代数上化简为：
        capex_ratio_t = (max(g_t, 0) / fa_turnover + maint_rate) / (1 + g_t)
    —— **只依赖当年自己的 g_t**，不依赖任何"上一年营收基数"。原实现带着
    `base_rev` 参数逐年滚动 rev_prev/rev_now 来算 delta，但 delta 与
    rev_prev*maint_rate 都正比于同一个 rev_prev，分子分母的 rev_prev 恒等
    约掉——base_rev 取什么值、递推顺序对不对，都不影响输出。I5（final-review-
    plan2a 终审）：这曾是一个不影响任何输出的"惰性参数"，三条测试对"删掉
    rev_prev=rev_now""base_rev 写死 1.0"这两个突变体全绿，删掉参数后签名
    与实现都不再暗示一个不存在的依赖关系。
    """
    out = {}
    for case, gs in growth3.items():
        seq = []
        for g in gs:
            g = float(g)
            capex_ratio = (max(g, 0.0) / fa_turnover + maint_rate) / (1.0 + g)
            seq.append(round(capex_ratio, 4))
        out[case] = seq
    return out


QUARTER_ENDS = ("0331", "0630", "0930", "1231")
_INTERIM_LABEL = {"0331": "一季报", "0630": "半年报", "0930": "三季报"}


def single_quarters(cum: list) -> list:
    """累计口径（Q1、H1、Q1–Q3、全年）→ 单季。A 股财报一律是累计数。

    任一累计值缺失，该季**及之后**都算不出（Q3 单季要 Q1–Q3 减 H1，H1 缺了就
    无从减起），记 None —— 不拿 0 顶替，顶替会把「缺数据」伪装成「这季为零」。
    """
    out, prev = [], 0.0
    for i, c in enumerate(cum):
        if c is None or (i and out[-1] is None):
            out.append(None)
            continue
        out.append(c - prev)
        prev = c
    return out


G_RANGE = (-0.75, 2.0)   # 年初至今同比的合理范围（用户决定，2026-10-19）


FADE = 0.9          # 首年未公布季度：最近一季同比逐季打的折（历史检验后定，2026-12-27）
ONE_OFF_PP = 0.05   # 去年同季一次性项目的识别阈值（毛利率相差 5 个百分点，2026-12-02）


def _gm(rev, cogs):
    return 1 - sum(cogs) / sum(rev)


def one_off_quarters(prev_rev, prev_cogs, cur_rev, cur_cogs) -> list[dict]:
    """去年参与年初至今同比的季度（第 1..k 季）里，哪些有一次性项目。两条同时成立才算：

    - 该季毛利率与去年其余三季合计毛利率相差超过 `ONE_OFF_PP`；
    - 该季毛利率与本年同季毛利率也相差超过 `ONE_OFF_PP` —— 强季节性公司本年同季会同样偏离，不算。

    NVDA 2026-11：去年 Q1（截至 2025-04-27）毛利率 60.5%，其余三季 73.8%，本年 Q1 74.9%。按营业成本
    同比外推，Q3、Q4 毛利率被推到 80%、81%，全年锚定 78.27%，已公布季度只有 74.9%～75.0%。"""
    out = []
    for j in range(len(cur_rev)):
        gm = 1 - prev_cogs[j] / prev_rev[j]
        rest = _gm([x for i, x in enumerate(prev_rev) if i != j], [x for i, x in enumerate(prev_cogs) if i != j])
        cur = 1 - cur_cogs[j] / cur_rev[j]
        if abs(gm - rest) > ONE_OFF_PP and abs(gm - cur) > ONE_OFF_PP:
            out.append(dict(q=j + 1, gm=gm, rest_gm=rest, cur_gm=cur))
    return out


def quarterly_estimate(prev_rev, prev_cogs, cur_rev, cur_cogs, *,
                       ytd: bool = False, fade: float | None = None) -> tuple[dict | None, str]:
    """首个预测年按季度估算。返回 (估算, 不锚定的原因)；能估算时原因为空串。

    **规则只在这里定义一份**：工作簿第三小节用活公式实现同一规则，ashare_verify
    独立重算，ir-agent 只读本函数写进中期块的结果。

    - 已公布的季度用实际；
    - 未公布的季度 = 去年同季 × (1 + **最近一季同比** × `FADE` 的 j 次方)，j 是离最近一季的季数，营收与营业
      成本**各用各的同比**（保留各自的季节性）。最近一季比年初至今合计更能反映现在（周期反转、新品放量、
      并购并表），打折是因为高增速通常回落、深跌通常收窄；
    - **去年同季有一次性项目**（`one_off_quarters`，2026-12-02）：未公布季度的营业成本改为「该季估算营收 ×
      （1 − 本年已公布季度合计毛利率）」—— 去年同季的减值、核销会让成本同比失真。`cogs_mode` 记
      "yoy" / "ytd_gm"；
    - 首年三档相同：它是实际 + 机械外推，不是判断，情景分化从第 2 年开始。

    2026-12-27 起用最近一季的同比。此前用年初至今同比（`ytd=True` 仍可算，旧工作簿的核对与并排对照用）。
    依据是历史检验（scripts/first_year_check.py，35 家美股 391 个年度、30 家 A 股 446 个年度）：已公布 1、2、3
    季时，全年营收的平均误差美股 7.5%、4.5%、2.5% 降到 6.8%、3.9%、2.2%，A 股 14.3%、9.7%、5.8% 降到
    12.7%、8.9%、5.5%。营业成本一律按已公布季度毛利率算的做法也试过，A 股毛利率没有变准，没有采用。

    取代此前的「已披露 ÷ 近几年同期占比（最小/均值/最大）」三档锚定（2026-10-18，
    用户决定）。旧规则对周期股失灵：牧原股份近 4 年上半年占比 0.355～0.530，用
    均值 0.44 反推全年营收约 1346 亿元，按三季度销售简报推算只有约 1185 亿元，
    高估 13.6%，且首年是后续年份复合的基数。

    **不锚定**（首年回到增速判断项）的情形，原因如实写出：
    - 本年没有已公布季度；去年任一季度、本年任一已公布季度缺数据；
    - 参与计算的任一季度不为正（终审 2026-10-19：报表追溯重述后「全年 − 前三季」
      可能为负，外推出负的季度营收）；
    - 营收或营业成本的年初至今同比、最近一季同比超出 `G_RANGE`（去年同季基数极小时同比可达
      +9900%，全年营收凭空膨胀几十倍）。

    `prev_*`：去年四个单季；`cur_*`：本年已公布的 k 个单季（1 ≤ k ≤ 3）。
    """
    k = len(cur_rev)
    if not 1 <= k <= 3 or len(cur_cogs) != k:
        return None, "本年没有已公布的季度"
    if len(prev_rev) != 4 or len(prev_cogs) != 4:
        return None, "去年季度数据不全"
    for who, rows in (("去年", (("营业总收入", prev_rev), ("营业成本", prev_cogs))),
                      ("本年", (("营业总收入", cur_rev), ("营业成本", cur_cogs)))):
        for item, seq in rows:
            for i, x in enumerate(seq):
                if x is None:
                    return None, f"{who} Q{i + 1} {item}缺失"
                if x <= 0:
                    return None, f"{who} Q{i + 1} {item}不为正（{x:.2f} 亿元）"
    ytd_rev, ytd_cogs = sum(cur_rev) / sum(prev_rev[:k]) - 1, sum(cur_cogs) / sum(prev_cogs[:k]) - 1
    last_rev, last_cogs = cur_rev[-1] / prev_rev[k - 1] - 1, cur_cogs[-1] / prev_cogs[k - 1] - 1
    g_rev, g_cogs = (ytd_rev, ytd_cogs) if ytd else (last_rev, last_cogs)
    lo, hi = G_RANGE
    for item, g in (("营收年初至今", ytd_rev), ("营业成本年初至今", ytd_cogs)) if ytd else (
            ("营收年初至今", ytd_rev), ("营业成本年初至今", ytd_cogs), ("营收最近一季", last_rev), ("营业成本最近一季", last_cogs)):
        if not lo <= g <= hi:
            return None, (f"{item}同比 {g:+.1%} 超出 {lo:.0%}～+{hi:.0%} 的合理范围"
                          "（去年同季基数过小或数据异常）")
    fade = 1.0 if ytd else FADE if fade is None else fade
    est_rev = list(cur_rev) + [x * (1 + g_rev * fade ** j) for j, x in enumerate(prev_rev[k:], 1)]
    one_off = one_off_quarters(prev_rev, prev_cogs, cur_rev, cur_cogs)
    gm_ytd = _gm(cur_rev, cur_cogs)
    if one_off:
        est_cogs = list(cur_cogs) + [r * (1 - gm_ytd) for r in est_rev[k:]]
    else:
        est_cogs = list(cur_cogs) + [x * (1 + g_cogs * fade ** j) for j, x in enumerate(prev_cogs[k:], 1)]
    return dict(k=k, g_rev=g_rev, g_cogs=g_cogs, est_rev=est_rev, est_cogs=est_cogs,
                fy_rev=sum(est_rev), fy_cogs=sum(est_cogs),
                cogs_mode="ytd_gm" if one_off else "yoy", one_off=one_off, gm_ytd=gm_ytd, fade=fade), ""


def cogs_mode_note(it: dict) -> str:
    """工作簿「营业成本外推方式」行的 F 列说明（建表与 agent 说明共用一个口径）。"""
    one_off = it.get("one_off") or []
    if not one_off:
        return "按营业成本自己的最近一季同比（去年参与比较的季度里没有偏离 5 个百分点以上的一次性项目）"
    why = "；".join(f"去年第 {o['q']} 季毛利率 {o['gm']:.2%}，其余三季 {o['rest_gm']:.2%}，"
                   f"本年同季 {o['cur_gm']:.2%}，判为一次性项目" for o in one_off)
    return f"{why}：未公布季度营业成本 = 营收 ×（1 − 本年已公布季度毛利率 {it['gm_ytd']:.2%}）"


def anchor_quarterly(prev_rev, prev_cogs, cur_rev, cur_cogs) -> dict | None:
    """`quarterly_estimate` 的估算部分（不需要原因的调用方用它）。"""
    return quarterly_estimate(prev_rev, prev_cogs, cur_rev, cur_cogs)[0]


def interim_block_why(inc, interim: str) -> tuple[dict | None, str]:
    """已披露中期 → (中期块, 不锚定的原因)。金额以亿元计（与 calibrate 其余各项同口径）。

    除季度明细与首年估算外保留 `share` = 已披露营收 ÷ 首年估算营收：比率表的
    中期列按它的倒数年化（流量 ÷ 平均存量类比率），口径与锚定的首年一致。
    """
    year, mmdd = interim[:4], interim[4:]
    if mmdd not in _INTERIM_LABEL:
        return None, f"最近一期 {interim} 不是季报 / 半年报"
    k = QUARTER_ENDS.index(mmdd) + 1
    py = str(int(year) - 1)
    R = lambda p: _v(inc, "营业总收入", p) or _v(inc, "营业收入", p)
    Cg = lambda p: _v(inc, "营业成本", p)
    prev_r = single_quarters([R(py + e) for e in QUARTER_ENDS])
    prev_c = single_quarters([Cg(py + e) for e in QUARTER_ENDS])
    cur_r = single_quarters([R(year + e) for e in QUARTER_ENDS[:k]])
    cur_c = single_quarters([Cg(year + e) for e in QUARTER_ENDS[:k]])
    q, why = quarterly_estimate(prev_r, prev_c, cur_r, cur_c)
    if q is None:
        return None, why.replace("去年 ", f"去年 {py} ").replace("本年 ", f"本年 {year} ")
    rev, cogs = sum(cur_r), sum(cur_c)
    return dict(period=interim, label=_INTERIM_LABEL[mmdd], k=k,
                rev=rev, cogs=cogs, gm=1 - cogs / rev if rev else None,
                q_prev_rev=prev_r, q_prev_cogs=prev_c, q_cur_rev=cur_r, q_cur_cogs=cur_c,
                g_rev=q["g_rev"], g_cogs=q["g_cogs"],
                est_rev=q["est_rev"], est_cogs=q["est_cogs"],
                fy_rev=q["fy_rev"], fy_cogs=q["fy_cogs"],
                cogs_mode=q["cogs_mode"], one_off=q["one_off"], gm_ytd=q["gm_ytd"], fade=q["fade"],
                share=rev / q["fy_rev"]), ""


def interim_block(inc, interim: str) -> dict | None:
    """`interim_block_why` 的中期块部分。"""
    return interim_block_why(inc, interim)[0]


def beta_blume(code: str, years: int = 5, as_of: dt.date | None = None) -> tuple[float, float, int]:
    """给了分析时点就只用时点及之前的行情回归 —— 之后的价格当时看不到。"""
    px = D.fetch_prices(code); ix = D.fetch_index()
    _PRICE_SRC["beta"] = (f"{px.attrs.get('src', '新浪前复权日线')}；"
                          f"指数 {ix.attrs.get('src', '新浪指数日线')}")
    m = px.join(ix, lsuffix="_s", rsuffix="_i").dropna()
    if as_of is not None:
        m = m[m.index <= pd.Timestamp(as_of)]
    r = np.log(m).diff().dropna()
    r = r[r.index >= r.index[-1] - pd.DateOffset(years=years)]
    if len(r) < 200: raise D.DataError(f"可用交易日仅 {len(r)} 天，不足以回归 beta（需 ≥200）。")
    raw = float(np.polyfit(r["close_i"], r["close_s"], 1)[0])
    return 0.67*raw + 0.33, raw, len(r)

def _quote_at(code: str, q: dict, as_of: dt.date, shares: float | None = None) -> dict:
    """实时报价换成分析时点收盘；市值/PE/PB 按市值同比缩放。`shares`：上游核对过的当时总股本（亿股），
    不给就沿用今天的 —— 之后有过送转或增发就不准，来源里写明。"""
    day, px, src = D.close_asof(code, as_of)
    k = px / q["price"] if q.get("price") else np.nan
    if shares and q.get("shares"):
        k *= shares / q["shares"]
    scale = lambda v: v * k if v is not None and v == v else v
    return dict(q, price=px, mktcap=scale(q.get("mktcap")), pe=scale(q.get("pe")), pb=scale(q.get("pb")),
                quote_date=day.isoformat(), shares=shares or q.get("shares"),
                source=f"{day.isoformat()} 收盘（不复权，{src}）；股本取"
                       + ("上游账本推出的（市值 ÷ 现价，核对情况见研报告警）" if shares else f"今天的股本（{q.get('source')}），之后有过送转就不准"))


def calibrate(code: str, nyears: int = 5, stmts: dict | None = None,
              as_of: dt.date | None = None, fin_notes: dict | None = None,
              rd_life: int | None = None, rd_disclosure: dict | None = None,
              rf: dict | None = None, shares: float | None = None) -> dict:
    """as_of：分析时点。早于今天时，价格取当时收盘、β 与无风险利率截至当时，
    折现起点也按当时算 —— 否则内在价值与「现价」比较时掺进了当时看不到的信息。

    rf：上游账本里的十年期国债 {value, date, source}；不给就自己取（见 `ashare_data.riskfree_input`）。

    shares：分析时点早于今天时，当时的总股本（亿股）；今天的分析不用它。

    stmts 给定时不再自行取数 —— 供上游（如 ir-agent 的事实账本）注入
    已经过双源交叉验证、带披露日的报表，避免分析层与估值层各取一套数据
    而悄悄分叉。形状须与 fetch_statements 一致: {表: DataFrame}，
    索引为报告日 YYYYMMDD，列为中文科目名，值以元计。"""
    _CLAMPS.clear()      # 本次校准的截断/默认值记录，随 cal 一起交付
    _PRICE_SRC.clear()
    st = stmts if stmts is not None else D.fetch_statements(code)
    inc, bal, cf = st["income"], st["balance"], st["cashflow"]
    ann0 = D.annual_periods(inc, 5)
    D.assert_non_financial(bal, ann0[-1], inc)
    D.assert_modelable(inc, ann0)
    ann = D.annual_periods(inc, 5)
    inc, _fin_rev_adj = strip_fin_income(inc, bal, ann[-1])
    if _fin_rev_adj:
        st = dict(st, income=inc)          # 工作簿历史列与估值同一营收口径
    interim = D.latest_interim(inc, ann)
    hp = ann + ([interim] if interim else [])
    last = ann[-1]
    today = as_of or dt.date.today()
    q = D.fetch_quote(code)
    q.setdefault("quote_date", dt.date.today().isoformat())
    if as_of is not None and as_of < dt.date.today():
        q = _quote_at(code, q, as_of, shares)
    rf_in = D.riskfree_input(as_of, rf)
    rf, rfd = rf_in["value"], rf_in["date"]
    erp_in = D.erp_input(rf, as_of)
    beta, beta_raw, nobs = beta_blume(code, as_of=as_of) if as_of is not None else beta_blume(code)

    last_ann = ann[-1]
    rev = {p: _v(inc, "营业总收入", p) or _v(inc, "营业收入", p) for p in hp}
    cogs = {p: _v(inc, "营业成本", p) for p in hp}
    a3 = ann[-3:]
    ratio = lambda item: [(_v(inc, item, p) or 0)/rev[p] for p in a3 if rev.get(p)]

    # 中期费用率：本期中期与**去年同期**中期，用于季节性对冲（见 _yoy_hedge）。
    # 去年同期 = 把本期中期的报告日年份换成上一年（如 20260630 → 20250630）。
    def _ratio_at(p):
        rv = _v(inc, "营业总收入", p)
        if not rv:
            return None
        return {"sell": (_v(inc, "销售费用", p) or 0)/rv,
                "admin": (_v(inc, "管理费用", p) or 0)/rv,
                "rd": (_v(inc, "研发费用", p) or 0)/rv}
    _itm_now = _ratio_at(interim) if interim else None
    _itm_prev = None
    if interim:
        _prev_p = str(int(interim[:4]) - 1) + interim[4:]
        _itm_prev = _ratio_at(_prev_p)

    gm_hist = [1 - cogs[p]/rev[p] for p in hp if rev.get(p) and cogs.get(p)]
    g_hist = [rev[ann[i]]/rev[ann[i-1]] - 1 for i in range(1, len(ann)) if rev.get(ann[i-1])]
    _k = min(3, len(ann) - 1)               # 上市不久的公司只有三年年报：用两年的年均增速
    cagr3 = (rev[ann[-1]]/rev[ann[-1-_k]])**(1/_k) - 1 if rev.get(ann[-1-_k]) else _mean(g_hist, default=0.05)

    def _other_op(p):
        tot = 0.0; hit = False
        for k in ["信用减值损失","资产减值损失","公允价值变动收益","资产处置收益"]:
            x = _v(inc, k, p)
            if x is not None: tot += x; hit = True
        return tot if hit else None
    other_op = _mean([(_other_op(p) or 0)/rev[p] for p in a3 if rev.get(p)], lo=-.05, hi=.02, default=0.0,
                      what="其他经营损益 / 营收")

    # ---------- 折旧与摊销：改用东财【间接法补充资料】的申报明细 ----------
    # 原来只能从 OCF 倒推 D&A（新浪不给补充资料），那个残差把减值、公允价值变动、
    # 递延税等【全部非现金项】都吸收了进来，分子虚高而分母只有固定资产。
    # 实测：长电 18.04% 对上了（巧合），生益 13.13% vs 真值 9.89% —— 高估 32.8%，
    # 远超 README 不足 #8 原先记的「6–8%」。
    em = D.fetch_eastmoney(code)
    ppe_open = [_v0(bal, "固定资产净额", ann[i-1]) for i in range(1, len(ann))]
    _dep, _amo, _src = [], [], "东财间接法补充资料"
    for i in range(1, len(ann)):
        d_, a_ = D.em_depr_amort(em, ann[i])
        _dep.append(d_); _amo.append(a_)
    # 折旧与摊销【分别】设门槛。合在一起判会造出不存在的摊销：
    # 只要折旧字段在、摊销字段缺，amortrate 就会拿到 default=.002 —— 而 em_depr_amort
    # 的约定是「任一缺失返回 None，不填 0」，被上一层的 default 推翻了。
    if sum(1 for x in _dep if x) >= 2:
        deprate = _mean([d/p for d, p in zip(_dep, ppe_open) if d and p], .02, .35, None, "折旧率")
    else:
        # 降级：东财不可用时回到 OCF 倒推，并【显式标注口径不严】
        da = implied_da(inc, bal, cf, ann)
        deprate = _mean([d/p for d, p in zip(da, ppe_open) if p], .04, .30, None, "折旧率")
        _src = "⚠ 东财不可用，回退 OCF 倒推（分子含减值等非现金项，口径不严）"
    if deprate is None: deprate = .09
    if sum(1 for x in _amo if x is not None) >= 2:
        amortrate = _mean([a/rev[ann[i+1]] for i, a in enumerate(_amo)
                           if a is not None and rev.get(ann[i+1])], 0.0, .06, None, "摊销率")
        if amortrate is None: amortrate = 0.0
    else:
        # 摊销明细不可得 → 置 0 并标注，绝不用「0.2%」这种凭空默认值：
        # 它会无税盾地全额加进 FCFF，还会抽干「其他非流动资产」。
        amortrate = 0.0
        _src += "｜⚠ 摊销明细不可得，摊销率置 0（未凭空默认）"

    # 资本开支的去向拆分。现金流量表那一行是「购建固定资产、【无形资产】和其他长期资产」，
    # 本来就同时买了折旧资产与摊销资产；若全额记入固定资产，摊销就成了只出不进的单向抽干
    # （实测中免 10 年把「其他非流动资产」耗掉 98.5%）。
    # 默认按【申报折旧 : 申报摊销】的比例分配 —— 即假设两类资产以各自的消耗速度同比重置，
    # 稳态下该科目自然稳定。摊销率为 0 时该比重为 0，行为与拆分前完全一致。
    _d_ok = [d for d in _dep if d]; _a_ok = [a for a in _amo if a]
    if _d_ok and _a_ok:
        _dm = sum(_d_ok)/len(_d_ok); _am = sum(_a_ok)/len(_a_ok)
        _cx_int = _am/(_dm+_am) if (_dm+_am) > 0 else 0.0
    else:
        _cx_int = 0.0
    if _cx_int > 0.50:      # 与 _mean 一致：截断必须留痕，不能悄悄发生
        _CLAMPS.append(f"资本开支投向无形/长期待摊的比重：原值 {_cx_int:.4g} 被截断至 0.5（允许区间 0–0.5）")
    cx_intan = round(float(min(max(_cx_int, 0.0), 0.50)), 4)
    # 减值加回现金的同时必须减记资产，否则表不平。但「减记哪一项」在本模型里是真歧义：
    # 信用减值对应应收、存货跌价对应存货（两者都被周转天数驱动，动不得），
    # 资产减值/商誉/公允价值变动则分散在固定资产与其他非流动资产。
    # 折中：按【期初账面余额比例】分摊。全额压固定资产会把轻资产公司的固定资产吃掉
    # （实测中免 10 年 58 → 32.5 亿，终值 ROIC 被推到 28.4%）。
    _p0 = _v0(bal, "固定资产净额", last_ann)
    _cip0 = _v0(bal, "在建工程合计", last_ann) or _v0(bal, "在建工程", last_ann)   # 与 opening_balances 同口径
    _n0 = _v0(bal, "非流动资产合计", last_ann) - _p0 - _cip0
    imp_ppe = round(float(min(max(_p0/(_p0+_n0) if (_p0+_n0) > 0 else 1.0, 0.0), 1.0)), 4)
    debt_open = [debt_total(bal, ann[i-1]) for i in range(1, len(ann))]
    fin = [_v0(inc, "财务费用", ann[i]) for i in range(1, len(ann))]
    irate = _mean([f/d for f, d in zip(fin, debt_open) if d > 0.5], lo=.015, hi=.08, default=.035,
                   what="有息负债利率")
    # ---------- 债务成本 Kd ----------
    # 原来是硬编码 rf+120bp，与公司无关；而利润表用的是实测利率，两者从不相通。
    # 均胜电子实测付息 3.95%，折现却按 2.88% 算 —— 45.7% 的债务权重下 WACC 被低估 37bp。
    # 但实测值【不是随时可用】：现金远超有息负债时财务费用净额为负，倒推出的"利率"没有意义
    # （中免实测 −13.19%）。故设前置条件：样本年份必须同时满足 有息负债>0 且 财务费用>0。
    _kd_floor = round(rf + .012, 4)
    _kd_obs = [f/d for f, d in zip(fin, debt_open) if d > 0.5 and f > 0]
    _n_bad = sum(1 for f, d in zip(fin, debt_open) if d > 0.5 and f <= 0)
    if len(_kd_obs) >= 2:
        _obs = float(np.mean(_kd_obs))
        kd = round(max(_kd_floor, min(_obs, .12)), 4)     # 上限 12% 防脏数据
        if _obs > .12:
            _CLAMPS.append(f"实测有息负债利率：原值 {_obs:.4g} 被截断至 0.12（允许区间 –0.12）")
        kd_src = (f"实测付息成本 {_obs*100:.2f}%（{len(_kd_obs)} 个年度）"
                  + ("" if kd > _kd_floor else f"，低于下限 中债10Y+120bp={_kd_floor*100:.2f}%，取下限"))
    else:
        kd = _kd_floor
        kd_src = (f"中债10Y+120bp={_kd_floor*100:.2f}%（"
                  + ("实测不可用：财务费用净额为负，说明利息收入大于利息支出"
                     if _n_bad else "实测不可用：样本期有息负债过小") + "）")
    # 25% 是法定税率，超过它一定有原因（境外业务、以前年度亏损、递延所得税）。
    # 那是【使用者该判断的事】，模型不该替他抹平 —— 改为按实际值采用并显式提示。
    # 今年累计税率只在已公布两季及以上时参考：一季报波动大。
    taxr, tax_note = OP.tax_rate([OP.tax_at(inc, p) for p in ann],
                                 OP.tax_at(inc, interim) if interim and interim[4:] in ("0630", "0930") else None)
    if taxr > .25:
        _CLAMPS.append(f"实际所得税率 {taxr*100:.2f}% 高于 25% 法定税率：常见于境外业务占比高、"
                       f"以前年度亏损或递延所得税。已按实际值采用（未截断），请复核是否可持续")
    # 少数股东占比是结构性比率（哪些子公司并表），不是周期项。
    # 用 3 年均值会在比例单向抬升时严重滞后（生益 2023 -1.3% → 2025 14.3%，均值仅 6.6%）。
    _ni_last = _v(inc, "净利润", last_ann)
    _mi_last = (_v0(inc, "少数股东损益", last_ann) / _ni_last) if _ni_last else None
    mish = _mean([_mi_last], lo=0.0, hi=.45, default=.03, what="少数股东损益占比")
    mish_hist = [round((_v0(inc,"少数股东损益",p))/(_v(inc,"净利润",p)),4)
                 for p in ann if _v(inc,"净利润",p)]

    # 增速与毛利率的历史相关系数（蒙特卡洛用）。
    # 用报表里【全部可得年度】而非建模窗口的 5 年——4 个观测算相关系数不稳健。
    _rho=0.0; _rho_n=0
    try:
        _all=sorted(p for p in inc.index if p.endswith("1231"))
        _r=[_v(inc,"营业总收入",p) or _v(inc,"营业收入",p) for p in _all]
        _c=[_v(inc,"营业成本",p) for p in _all]
        _g=[]; _m=[]
        for i in range(1,len(_all)):
            if _r[i] and _r[i-1] and _c[i]:
                _g.append(_r[i]/_r[i-1]-1); _m.append(1-_c[i]/_r[i])
        if len(_g)>=5:
            _rho=float(np.corrcoef(np.array(_g),np.array(_m))[0,1]); _rho_n=len(_g)
            if not np.isfinite(_rho): _rho=0.0; _rho_n=0
    except Exception:
        pass

    # 已披露中期：首个预测年按季度估算（已公布季度用实际，未公布季度按年初至今
    # 同比外推，见 interim_block / anchor_quarterly）。不能估算时为 None，
    # 原因记进 itm_skip（首年回到增速判断项）。下方营运资本天数的中期年化也用它，
    # 所以必须先算。
    itm_block, itm_skip = interim_block_why(inc, interim) if interim else (None, "")
    # fin_notes：ir-agent 读最近年报附注得到（一年内到期非流动资产明细、受限资产），只对最近年报期有效
    o = opening_balances(bal, last, fin_notes)
    _rd = _rd_block(inc, last, o, rd_life, rd_disclosure, bal)
    # 营运资本天数：优先用最近中期年化（最新信息），否则用最近年报
    def _wc(p, ann_factor):
        b = opening_balances(bal, p, OP.notes_at(bal, p, last, fin_notes))
        rv = rev[p]*ann_factor; cg = cogs[p]*ann_factor
        return dict(dso=round(b["ar"]/rv*365,1), dio=round(b["inv"]/cg*365,1),
                    dpo=round(b["ap"]/cg*365,1), ocap=b["oca"]/rv, oclp=b["ocl"]/rv)
    # 用年报口径：年末余额 ÷ 全年流量，季节性干净。
    # 中期"×2 年化"会因收入非均匀分布而系统性抬高天数（生益 DPO 126→164），不可用。
    # 第 5 年要到的水平；基期实际值由工作簿从期初余额算，预测期从实际值走过来。
    _wcs = [_wc(p, 1.0) for p in ann if rev.get(p) and cogs.get(p)]
    wc = {k: OP.wc_target([x[k] for x in _wcs]) for k in ("dso", "dio", "dpo", "ocap", "oclp")}
    wc["interim_note"] = None
    if interim and itm_block:
        try:
            b = opening_balances(bal, interim)
            # 年化用首年季度估算的全年流量，与锚定、比率表中期列同口径；没有季度估算
            # （itm_block 为 None）就不年化——不另起一套「历史同期占比」的规则。
            rv = itm_block["fy_rev"]; cg = itm_block["fy_cogs"]
            wc["interim_note"] = dict(dso=round(b["ar"]/rv*365,1), dio=round(b["inv"]/cg*365,1),
                                      dpo=round(b["ap"]/cg*365,1))
        except Exception: pass
    g_term = min(0.03, rf)          # 永续增长率不超过无风险利率（Damodaran）：国债利率是名义增长的代理上限
    growth = [round(cagr3 + (g_term - cagr3)*(i+1)/nyears, 4) for i in range(nyears)]
    gm_last = gm_hist[-1]
    # gm_hist 是按「营收 *和* 营业成本都有」过滤出来的（见上面的推导式），
    # 而 assert_modelable 明文容忍近 5 年缺 1 年营业成本。所以它的长度不等于
    # len(ann) —— 直接切 [:len(ann)] 会在缺年的情形下把末尾的中报也算进
    # 「年度均值」，让一个半年度数字污染年度口径。年度项数要按与 gm_hist
    # 完全相同的过滤条件数一遍。
    n_ann_gm = sum(1 for p_ in ann if rev.get(p_) and cogs.get(p_))
    gm_mean = float(np.mean(gm_hist[:n_ann_gm])) if n_ann_gm else float(np.mean(gm_hist))
    # I2：σ 与 gm_mean 用同一套「只算年度、不含中报」的判据，见 _gm_std_annual。
    gm_std_ann = _gm_std_annual(gm_hist, ann, rev, cogs)
    gm = [round(gm_last + (gm_mean - gm_last)*(i+1)/nyears, 4) for i in range(nyears)]
    dep_over_rev = (deprate * o["ppe"] + amortrate * rev[last]) / rev[last]
    # 目标固定资产周转率：近三年实际值的均值。用它把「多长的营收」换算成
    # 「需要多少固定资产」——比手填三档资本开支更难只调有利项。三档资本
    # 开支由 build 侧调用 _capex_from_growth 按各档营收增速推出，这里只
    # 交付 fa_turn / maint_rate 两个参数。（曾经这里还产出一个 capex 单
    # 序列，注释说它是 build 里 _scen 的 fallback；那句话不成立——_scen
    # 的 fallback 只作用于 growth_scen，capex 从未被传给它，三档回退到
    # 同值是靠增速层面的回退级联到 _capex_from_growth 实现的。该序列
    # 全仓库无消费方，已删除，见 task-3-report.md。）
    fa_turn = _mean([rev[p]/_v0(bal, "固定资产净额", p) for p in a3
                     if rev.get(p) and _v0(bal, "固定资产净额", p)],
                    lo=0.3, hi=10.0, default=2.0, what="固定资产周转率")
    maint_rate = round(dep_over_rev, 5)

    # 债务权重按公司【实际】资本结构算，不能硬编码。
    # 原来固定 1%：生益碰巧接近真值(1.01%)，长电实际 7.23% → WACC 被高估 0.43pp。
    _debt = o["st"] + o["cur"] + o["lt"]
    _shares = q.get("shares") if q.get("shares") and np.isfinite(q["shares"]) else np.nan
    _mktcap = (q["price"] * _shares) if _shares == _shares else np.nan
    _wd = round(float(_debt/(_debt+_mktcap)), 4) if _mktcap == _mktcap and (_debt+_mktcap) > 0 else 0.02
    _wd = float(min(max(_wd, 0.0), 0.60))

    y_end = dt.date(int(last[:4]), 12, 31)
    roll = round((today - y_end).days / 365.0, 3)

    # 销售/管理/研发三项改用季节性对冲（年报 + 本期中期 − 去年同期中期），
    # 不再只看近三年年报均值——最新半年的费用结构变化能进来了。
    # _hedge_note 留痕：交付物写着这些参数「由历史校准」，读者有权知道
    # 用的是裸年报均值还是对冲后的值。
    _gen = dict(sell=_mean(ratio("销售费用"), default=.02, what="销售费用率"),
                admin=_mean(ratio("管理费用"), default=.04, what="管理费用率"),
                rd=_mean(ratio("研发费用"), default=.03, what="研发费用率"))
    _hedge_note = {}
    # I4：回测闸门（tests/backtest_hedge.py）只验证过半年报口径——把中期硬编码为
    # `t[:4]+"0630"`。一季报/三季报的季节性噪声（春节、年初计提节奏、Q3 尚未
    # 走完全年周期）远大于半年报，闸门对此毫无证据，不能无条件对冲。
    # 其余期别退回未对冲的年报均值，并在 _hedge_note 留下原因（不写 sell/admin/rd
    # 键——GEN_SPEC 的说明文字靠"键是否存在"判断是否真的对冲过，见 ashare_build.py C1）。
    if interim and interim[4:] == "0630":
        _apply_expense_hedge(_gen, _itm_now, _itm_prev, _hedge_note)
        # I2：费用率下调的顺周期偏差——留痕同期营收同比，供 F 列说明与读者判断
        # 这份下调有多少是"经营杠杆摊薄"而非"费用管控改善"。只在真的对冲过时才
        # 记录，避免未对冲时也挂一句无意义的营收同比。
        if _hedge_note:
            _prev_p_rev = str(int(interim[:4]) - 1) + interim[4:]
            _r_now, _r_prev = rev.get(interim), rev.get(_prev_p_rev)
            if _r_now and _r_prev:
                _hedge_note["_rev_yoy"] = round(_r_now / _r_prev - 1, 4)
    elif interim:
        _mmdd = interim[4:]
        _label = "一季报" if _mmdd == "0331" else ("三季报" if _mmdd == "0930" else _mmdd)
        _hedge_note["_skip_reason"] = (
            f"中期口径为{_label}（非半年报）——季节性对冲的回测闸门（tests/backtest_hedge.py）"
            "只验证过半年报口径，一季报/三季报噪声更大，未对冲，费用率仍取近3年年报均值")

    _amz, _amz_note = OP.amortizable(bal, last, o["onca"])
    _br = OP.bridge(bal, last, interim, opening_balances, fin_notes)
    _tsur = _mean(ratio("营业税金及附加"), default=.005, what="税金及附加率")   # gen 与 judg 共用，只记一次截断
    return dict(
        meta=dict(code=code, name=q.get("name") or code, price=q["price"],
                  shares=q.get("shares") if q.get("shares") and np.isfinite(q["shares"]) else np.nan,
                  quote_source=q["source"], quote_date=q["quote_date"], asof=today.isoformat(), rf=rf, rf_date=rfd,
                  rate_inputs=[rf_in, erp_in],
                  beta=round(beta,4), beta_raw=round(beta_raw,4), beta_n=nobs,
                  beta_src=_PRICE_SRC.get("beta", ""),
                  nyears=nyears, last_annual=last),
        periods=dict(annual=ann, interim=interim, all=hp,
                     labels=[p[:4]+"A" for p in ann] + ([interim[:4]+"H1A" if interim[4:6]=="06" else interim[:4]+"Q"+str(int(interim[4:6])//3)+"A"] if interim else []),
                     proj=[f"{int(last[:4])+i+1}E" for i in range(nyears)]),
        stmts=st,
        _rho=round(_rho,3), _rho_n=_rho_n,
        interim=dict(itm_block, act=OP.first_year(inc, cf, interim)) if itm_block else None,
        interim_skip=(itm_skip or None) if interim else None,
        open=o,
        gen=dict(sell=_gen["sell"], admin=_gen["admin"], rd=_gen["rd"],
                 _hedge_note=_hedge_note,
                 tsur=_tsur,
                 other_inc=_mean(ratio("其他收益"), default=.005, what="其他收益 / 营收"), inv_inc=_mean(ratio("投资收益"), default=.003, what="投资收益 / 营收"),
                 irate=irate, cash_yield=.015, tax=taxr, tax_note=tax_note,
                 amortizable=round(_amz, 4), amortizable_note=_amz_note, mi_share=mish,
                 ocap=wc["ocap"], oclp=wc["oclp"],
                 dso=wc["dso"], dio=wc["dio"], dpo=wc["dpo"], deprate=round(deprate, 4),
                 amortrate=round(amortrate, 5), cx_intan=cx_intan, imp_ppe=imp_ppe,
                 other_op=round(other_op, 5),
                 payout=.40, mipay=.30, mincash=round(max(o["cash"]*0.6, rev[last]*0.02), 1),
                 sweep=round(rev[last]*0.06, 1)),
        xcheck=D.cross_check(st, em, ann),
        da_src=_src, cx_intan=cx_intan, kd_src=kd_src, clamps=list(_CLAMPS), da_detail=[(ann[i+1], _dep[i], _amo[i]) for i in range(len(_dep))],
        judg=dict(growth=growth, gm=gm, fa_turn=round(fa_turn, 4), maint_rate=maint_rate,
                  g_hist=[round(x,4) for x in g_hist], gm_hist=[round(x,4) for x in gm_hist],
                  gm_years=[p[:4] + ("A" if p in ann else "中报") for p in hp if rev.get(p) and cogs.get(p)],
                  g_stats=(round(float(np.mean(g_hist)),4), round(float(np.std(g_hist)),4), round(min(g_hist),4), round(max(g_hist),4)),
                  gm_stats=(round(gm_mean,4), round(gm_std_ann,4), round(min(gm_hist),4), round(max(gm_hist),4)),
                  cagr3=round(cagr3,4), mish_hist=mish_hist, wc_interim=wc.get("interim_note"),
                  # 营业利润率展示扣税金及附加（与建模同口径，2026-11-20）
                  tsur=_tsur, tax=taxr,
                  other_op_hist=[round((_other_op(p) or 0)/rev[p],5) for p in a3 if rev.get(p)],
                  # 费用率逐年历史：第③步判断项的参照（opex_judg.history_lines）。看趋势，不取均值
                  opex_hist={"years": [p[:4]+"A" for p in ann if rev.get(p)],
                             **{lbl: [round((_v(inc, item, p) or 0)/rev[p], 4) for p in ann if rev.get(p)]
                                for lbl, item in (("销售费用率","销售费用"),("管理费用率","管理费用"),
                                                  ("研发费用率","研发费用"))}}),
        # 融资/股本变动模块：默认全部关停（增发股数=0 → 整块对估值无影响）。
        # 发行价默认取现价：定增实务上多为定价基准日前20日均价×80%，需用户按方案改。
        fin=dict(new_shares=0.0, issue_price=round(float(q["price"]), 2), fee=.015,
                 year=1, use_capex=0.0, use_debt=0.0, build_years=min(3, nyears),
                 disc_years=0.0, buyback_rate=0.0, buyback_price=round(float(q["price"]),2)),
        dcf=dict(rf=rf, erp=erp_in["value"], beta=round(beta,4), kd=kd,
                 wd=_wd, g=g_term, t_term=.25, midyear=1, roll=roll,
                 # 现金、债务、少数股东权益、非经营资产取最近一期季报（2026-12-26；此前从年末推算到评估日）
                 bridge=_br, nonop=_br["nonop"],
                 mi_mode=2,
                 # 终值 ROIC 默认收敛至 WACC + 溢价；终值 Beta 限在 0.8～1.2（稳定增长期，Damodaran）
                 roic_mode=2, beta_term=round(min(1.2, max(0.8, beta)), 4),
                 # 研发资本化（spec 2026-11-24）：默认开；年限由上游按申万行业给，缺省 5 年
                 rd_cap=1, rd_life=_rd["life"]),
        rdcap=_rd,
        rev=rev, cogs=cogs,
        # 财务公司 / 类现金金融资产的逐项明细（建表在 1_假设 列示；净额已并入交易性金融资产）
        fin_bridge=dict(fin_bridge(bal, last, fin_notes), rev_adj=round(_fin_rev_adj, 4)))
