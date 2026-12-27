# -*- coding: utf-8 -*-
"""A股 DCF 模板 — 工作簿生成层。只认 calibrate() 的输出，不知道数据从哪来。"""
from __future__ import annotations
import numpy as np, pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.comments import Comment
from openpyxl.utils import get_column_letter as CL
from openpyxl.chart import LineChart, BarChart, Reference, Series
from openpyxl.chart.title import Title
from openpyxl.chart.text import RichText, Text
from openpyxl.chart.label import DataLabelList
from openpyxl.chart.marker import Marker
from openpyxl.chart.axis import ChartLines
from openpyxl.chart.shapes import GraphicalProperties
from openpyxl.chart.layout import Layout, ManualLayout
from openpyxl.drawing.line import LineProperties
from openpyxl.drawing.text import (Paragraph, ParagraphProperties, CharacterProperties,
                                   RegularTextRun)
import ashare_data as D
import ashare_calibrate as _CAL
import nol

NAVY="1F4E79"; LBLUE="D9E1F2"; GREY="F2F2F2"; YEL="FFF2CC"; ORG="FCE4D6"
F_HDR=Font(color="FFFFFF",bold=True,size=11); F_COL=Font(bold=True,size=10)
F_IN=Font(color="0000FF",size=10); F_FX=Font(color="000000",size=10)
F_LNK=Font(color="008000",size=10); F_H=Font(size=10,italic=True,color="404040")
P_N=PatternFill("solid",fgColor=NAVY); P_B=PatternFill("solid",fgColor=LBLUE)
P_G=PatternFill("solid",fgColor=GREY); P_Y=PatternFill("solid",fgColor=YEL); P_O=PatternFill("solid",fgColor=ORG)
BX=Border(bottom=Side(style="thin",color="BFBFBF"))
NUM="#,##0.00"; PCT="0.0%"; PCT2="0.00%"; CNY="¥#,##0.00"; MX="0.00\"x\""; Z="0.00000000"; D1="0.0"

# 判断项覆盖的年数；其后为过渡期（spec 2026-11-16：第 6–10 年按规则向稳态收敛，工作簿里是活公式）
LT_LBL = "长期借款（含应付债券）"        # 验证器按「长期借款」前缀查行
JUDGED_YEARS = 5
OPEX_ITEMS = (("销售费用率", "sell"), ("管理费用率", "admin"), ("研发费用率", "rd"))
VERSION = nol.VERSION             # 算法版本：1 = 2026-12-26 以前（没有这一行的工作簿）；2 = 亏损年份按负税额算；验算按各自的规则复算
FADE_LBL = "季度估算：同比逐季折扣（未公布季度）"
WACC_OFFS = (-0.02, -0.01, 0.0, 0.01, 0.02)         # 敏感性表与引擎的 WACC 档
# 首年 = 已公布季度实际 + 判断的全年比率 × 其余季度营收：判断项 → (校准键, 实际数所在的行)
FIRST_YEAR = {"销售费用率": ("sell", "已公布季度销售费用合计"), "管理费用率": ("admin", "已公布季度管理费用合计"),
              "研发费用率": ("rd", "已公布季度研发费用合计"), "资本开支 / 营收": ("capex", "已公布季度资本开支合计")}
WC_YEARS = 5                      # 营运资金从基期实际值走到目标值的年数
# 营运资金：目标值行 → (基期实际值行, 期初科目, 分母, 倍数)
WC_BASE = {"应收周转天数 DSO": ("基期 应收周转天数", "应收票据及应收账款", "基期营业总收入", 365),
           "存货周转天数 DIO": ("基期 存货周转天数", "存货", "基期营业成本", 365),
           "应付周转天数 DPO": ("基期 应付周转天数", "应付票据及应付账款", "基期营业成本", 365),
           "其他流动资产 / 营收": ("基期 其他流动资产占营收", "其他流动资产", "基期营业总收入", 1),
           "其他流动负债 / 营收": ("基期 其他流动负债占营收", "其他流动负债", "基期营业总收入", 1)}
AMZ_LBL = "可摊销资产（无形、开发支出、长期待摊、使用权）"


def _bridge(cal: dict) -> dict:
    """权益桥余额；校准结果里没有（旧的存档）时按年报余额、季报日 = 年末。"""
    O = cal["open"]
    return cal["dcf"].get("bridge") or dict(
        end=cal["periods"]["annual"][-1], years=0.0, cash=O["cash"] + O["tfa"], debt=O["st"] + O["cur"] + O["lt"],
        mi=O["mi"], note="用年报余额")


def _rate_note(meta: dict, name: str, old: str) -> str:
    """折现率一个输入的来源备注；旧的校准结果没有 `rate_inputs`，用 `old`。"""
    from ashare_data import rate_label
    x = next((i for i in meta.get("rate_inputs") or [] if i["name"] == name), None)
    return rate_label(x) if x else old


def _rf_note(meta: dict) -> str:
    return _rate_note(meta, "无风险利率", f"AkShare bond_zh_us_rate，{meta.get('rf_date', '?')}")


def build(cal: dict, path: str) -> dict:
    M, PR, O, GEN, JU, DC = cal["meta"], cal["periods"], cal["open"], cal["gen"], cal["judg"], cal["dcf"]
    DA_SRC = cal.get("da_src") or "未标注"
    FIN = cal.get("fin") or dict(new_shares=0.0, issue_price=float(M["price"]), fee=.015,
                                 year=1, use_capex=0.0, use_debt=0.0, build_years=3, disc_years=0.0)
    IS, BS, CF = cal["stmts"]["income"], cal["stmts"]["balance"], cal["stmts"]["cashflow"]
    HP, HL, YE = PR["all"], PR["labels"], PR["proj"]
    NH, NY = len(HL), len(YE)
    HC = [CL(2+i) for i in range(NH)]                 # 历史列
    CC = [CL(2+NH+i) for i in range(NY)]              # 预测列
    BASE = HC[len(PR["annual"])-1]                    # 最近年报列 = 预测基数
    def prevc(c):
        i = CC.index(c)
        return BASE if i == 0 else CC[i-1]
    A="'1_假设'"; P="'2_利润表'"; B_="'3_资产负债表'"; K="'4_现金流量表'"
    wb = Workbook()

    # ================= 1_假设 =================
    ws = wb.active; ws.title="1_假设"; ws.sheet_properties.tabColor=NAVY
    ws.column_dimensions["A"].width=36
    for c in "BCDE": ws.column_dimensions[c].width=14
    ws.column_dimensions["F"].width=58
    ws["A1"]=f"{M['name']}（{M['code']}）— 三表预测 + DCF 全公式模型"
    ws["A1"].font=Font(bold=True,size=15,color=NAVY)
    ws["A2"]=(f"CAS 口径 ｜ 单位 亿元 ｜ 生成 {M['asof']} ｜ 行情源 {M['quote_source']} "
              f"｜ 财报源 新浪 stock_financial_report_sina")
    ws["A2"].font=Font(size=9,italic=True)
    ws["A3"]="蓝色=可编辑输入　黑色=公式　绿色=跨表链接　黄底=判断项（必须自行复核）"
    ws["A3"].font=Font(size=10,color="C00000",bold=True)
    def sec(r,t,span=6):
        ws.cell(r,1,t).font=F_HDR
        for c in range(1,span+1): ws.cell(r,c).fill=P_N
        return r+1
    r=5; r=sec(r,"一、情景开关")
    SCEN=r
    ws.cell(r,1,"选择情景  1=Bull乐观 / 2=Base中性 / 3=Bear悲观").font=Font(bold=True,size=10)
    c=ws.cell(r,2,2); c.font=F_IN; c.fill=P_O; c.number_format="0"
    ws.cell(r,6,"◀ 改这一格切换全模型情景").font=Font(size=10,color="C00000",bold=True); r+=1
    ws.cell(r,1,"当前情景").font=Font(bold=True,size=10)
    ws.cell(r,2,f'=CHOOSE(B{SCEN},"Bull 乐观","Base 中性","Bear 悲观")').font=F_LNK; r+=1
    NJ=min(JUDGED_YEARS, NY)
    ws.cell(r,1,"判断项年数（其后为过渡期）").font=Font(size=10)
    cc=ws.cell(r,2,NJ); cc.font=F_FX; cc.number_format="0"
    ws.cell(r,6,(f"第 1–{NJ} 年为判断项；第 {NJ+1}–{NY} 年按规则向下方稳态值线性收敛、增速回落到永续增长率"
                 if NY>NJ else "预测期全部为判断项（无过渡期）")).font=Font(size=9,color="808080")
    r+=1
    ws.cell(r,1,"算法版本").font=Font(size=10)
    cc=ws.cell(r,2,VERSION); cc.font=F_FX; cc.number_format="0"
    ws.cell(r,6,"请勿修改：验算按它选择复算规则").font=Font(size=9,color="808080")
    r+=2
    import checks_sheet
    CHK=r; r+=checks_sheet.height(cal)              # 结果与检查区：先留行，5_DCF 建好后填（_dcf_sheet 末尾）
    # ---------- 稳态与终值 ----------
    # 过渡期公式与终值引用这一区。来源：ir-agent 第③步判断项；没有时用校准值（毛利率近 3 年均值、
    # 费用率近 3 年均值、ROIC 溢价 3%）。
    ST=JU.get("steady") or {}
    r=sec(r,"稳态与终值（过渡期收敛的目标；Damodaran：成熟后利润率向同业成熟水平收敛、Beta 向 1）")
    for i,t in enumerate(["稳态项","Bull","Base","Bear","生效值"]):
        cc=ws.cell(r,i+1,t); cc.font=F_COL; cc.fill=P_B; cc.alignment=Alignment(horizontal="center")
    r+=1
    STR={}
    _st_spec=[("稳态毛利率","稳态毛利率",JU["gm_stats"][0],"公司成熟后的长期毛利率，参照同业成熟公司")]
    _st_spec+=[(f"稳态 {lbl}",f"稳态{lbl}",GEN[k],f"成熟后的{lbl}") for lbl,k in OPEX_ITEMS]
    _st_spec+=[("终值 ROIC 收敛溢价（三档）","终值ROIC溢价",0.03,
                "成熟后 ROIC 超出 WACC 的部分 —— 护城河越宽越高；过高等于把超额回报永续化")]
    for lbl,key,dflt,note in _st_spec:
        v=ST.get(key)
        v3=[v[k] for k in ("bull","base","bear")] if v else [dflt]*3
        ws.cell(r,1,lbl).font=Font(size=10); ws.cell(r,1).border=BX
        for j in range(3):
            cc=ws.cell(r,2+j,round(float(v3[j]),6)); cc.font=F_IN; cc.number_format=PCT; cc.fill=P_Y
        cc=ws.cell(r,5,f"=CHOOSE($B${SCEN},B{r},C{r},D{r})"); cc.font=F_FX; cc.number_format=PCT
        ws.cell(r,6,note+("" if v else "（未给判断项：用校准值）")).font=Font(size=9,color="808080")
        STR[lbl]=r; r+=1
    r+=1

    def _fade_cells(rr, i, target):
        """第 NJ+1 年起的过渡期公式：同列第 NJ 年 → 目标线性收敛（target(col) 给目标引用；None 沿用）。"""
        for j in range(3):
            L=CL(2+j); last=f"{L}{rr-i+NJ-1}"
            f=(f"={last}+({target(L)}-{last})*{i+1-NJ}/{NY-NJ}" if target else f"={last}")
            cc=ws.cell(rr,2+j,f); cc.font=F_FX; cc.number_format=PCT; cc.fill=P_G

    r=sec(r,"二、判断项 —— 第 1–5 年三档；过渡期为公式（灰色），改上方稳态值即可")
    for i,t in enumerate(["假设项","Bull","Base","Bear","生效值"]):
        cc=ws.cell(r,i+1,t); cc.font=F_COL; cc.fill=P_B; cc.alignment=Alignment(horizontal="center")
    ws.cell(r,6,"历史参考").font=F_COL; ws.cell(r,6).fill=P_B; r+=1
    gm_, gs_ = JU["gm_stats"], JU["g_stats"]

    def _scen(key, i, fallback):
        """三档取值。上游（ir-agent 的 assume.py）给出 *_scen 时按档分列，
        否则沿用单列值填满三档 —— 模板原本就是三档同值并提示自行拉开。
        顺序与列一致: B=Bull, C=Base, D=Bear。"""
        sc = JU.get(key)
        if not sc:
            return [fallback] * 3
        return [sc["bull"][i], sc["base"][i], sc["bear"][i]]
    G_ROW=r
    for i,y in enumerate(YE):
        ws.cell(r,1,f"{y} 营收增速").font=Font(size=10); ws.cell(r,1).border=BX
        if i>=NJ:
            _fade_cells(r,i,lambda L:"§G§")          # 永续增长率的行号建到 DR 时回填
        else:
            _v3=_scen("growth_scen", i, JU["growth"][min(i,len(JU["growth"])-1)])
            for j in range(3):
                cc=ws.cell(r,2+j,_v3[j]); cc.font=F_IN; cc.number_format=PCT; cc.fill=P_Y
        cc=ws.cell(r,5,f"=CHOOSE($B${SCEN},B{r},C{r},D{r})"); cc.font=F_FX; cc.number_format=PCT
        if i==0:
            ws.cell(r,6,f"近3年CAGR {JU['cagr3']*100:.1f}%｜历史均值 {gs_[0]*100:.1f}% 标准差 {gs_[1]*100:.1f}pp "
                        f"区间 {gs_[2]*100:.1f}%~{gs_[3]*100:.1f}%").font=Font(size=9,color="C00000")
            ws.cell(r,1).comment=Comment("判断项：默认为近3年CAGR向永续增速线性衰减。模板不对情景幅度做暗示，必须自行复核并拉开三档。","Template")
        r+=1
    M_ROW=r
    for i,y in enumerate(YE):
        ws.cell(r,1,f"{y} 毛利率").font=Font(size=10); ws.cell(r,1).border=BX
        if i>=NJ:
            _fade_cells(r,i,lambda L:f"{L}${STR['稳态毛利率']}")
        else:
            _v3=_scen("gm_scen", i, JU["gm"][min(i,len(JU["gm"])-1)])
            for j in range(3):
                cc=ws.cell(r,2+j,_v3[j]); cc.font=F_IN; cc.number_format=PCT; cc.fill=P_Y
        cc=ws.cell(r,5,f"=CHOOSE($B${SCEN},B{r},C{r},D{r})"); cc.font=F_FX; cc.number_format=PCT
        if i==0:
            ws.cell(r,6,f"最近一期 {JU['gm_hist'][-1]*100:.1f}%｜历史均值 {gm_[0]*100:.1f}% 标准差 {gm_[1]*100:.1f}pp "
                        f"区间 {gm_[2]*100:.1f}%~{gm_[3]*100:.1f}%").font=Font(size=9,color="C00000")
            ws.cell(r,1).comment=Comment("判断项：默认为最近一期毛利率向历史均值线性回归。毛利率对估值的杠杆通常大于营收增速。","Template")
        r+=1
    OPS=JU.get("opex_scen") or {}; OH=JU.get("opex_hist") or {}
    OPEX_ROW={}
    for lbl,k in OPEX_ITEMS:
        OPEX_ROW[lbl]=r
        hist=[x for x in (OH.get(lbl) or []) if x is not None]
        for i,y in enumerate(YE):
            ws.cell(r,1,f"{y} {lbl}").font=Font(size=10); ws.cell(r,1).border=BX
            if i>=NJ:
                _fade_cells(r,i,lambda L,lbl=lbl:f"{L}${STR['稳态 '+lbl]}")
            else:
                sc=OPS.get(lbl)
                v3=[sc[c][min(i,len(sc[c])-1)] for c in ("bull","base","bear")] if sc else [GEN[k]]*3
                for j in range(3):
                    cc=ws.cell(r,2+j,v3[j]); cc.font=F_IN; cc.number_format=PCT; cc.fill=P_Y
            cc=ws.cell(r,5,f"=CHOOSE($B${SCEN},B{r},C{r},D{r})"); cc.font=F_FX; cc.number_format=PCT
            if i==0:
                ws.cell(r,6,(f"历史 {'／'.join(f'{x*100:.1f}%' for x in hist)}｜" if hist else "")
                        +"第③步判断项（未给时用近3年均值）").font=Font(size=9,color="808080")
            r+=1
        r+=1
    CX_ROW=r
    # 资本开支由各档营收增速推出（见 _capex_from_growth）：三档因此自动一致，
    # 不会出现 Bull 档 45% 增速却配 Base 档资本开支这种「只调有利项」。
    # base_rev 与下方「五、期初余额」小节的「基期营业总收入」同源（cal["rev"][最近年报]），
    # 不另算一份——那一节此时还没写到工作表，OR_ 字典要等到那里才建好。
    OR_base_rev = cal["rev"][PR["annual"][-1]]
    # C2（final-review-plan2a 终审）：锚定开启（默认开关=1）时，首个预测年的
    # 营收由已披露季度估算，上方该年的营收增速判断项被完全覆盖——资本开支必须
    # 用真正生效的首年增速去算，不能用那个不生效的判断项。
    IT = cal.get("interim")
    # 首个预测年按季度估算（ashare_calibrate.interim_block）：三档相同。旧版 calibrate
    # 的中期块（缓存的 pickle）没有季度明细，_it_fy 为 None，不做首年估算。
    _it_fy = IT.get("fy_rev") if IT else None
    _growth3_for_cx = {k: [_scen("growth_scen", i, JU["growth"][min(i,len(JU["growth"])-1)])[j]
                           for i in range(min(NJ,len(YE)))]
                        for j, k in enumerate(("bull", "base", "bear"))}
    for k in _growth3_for_cx:        # 过渡期：与工作簿公式同一规则（线性回落到永续 g），资本开支是静态值
        _l=_growth3_for_cx[k][-1]
        _growth3_for_cx[k] += [_l+(DC["g"]-_l)*(i+1-NJ)/(NY-NJ) for i in range(NJ,NY)]
    if _it_fy:
        _g1 = float(IT["fy_rev"]) / float(OR_base_rev) - 1.0
        for k in ("bull", "base", "bear"):
            _growth3_for_cx[k][0] = _g1
    _cx3 = _CAL._capex_from_growth(
        growth3=_growth3_for_cx, fa_turnover=JU.get("fa_turn", 2.0),
        maint_rate=JU.get("maint_rate", 0.05))
    for i,y in enumerate(YE):
        ws.cell(r,1,f"{y} 资本开支 / 营收").font=Font(size=10); ws.cell(r,1).border=BX
        for j,k in enumerate(("bull","base","bear")):
            cc=ws.cell(r,2+j,_cx3[k][i]); cc.font=F_IN; cc.number_format=PCT
        cc=ws.cell(r,5,f"=CHOOSE($B${SCEN},B{r},C{r},D{r})"); cc.font=F_FX; cc.number_format=PCT
        if i==0:
            _cx_note = ("自动：Δ营收÷目标固定资产周转率＋维持性投资（≈折旧），按本档营收增速反推"
                        "——三档因此自动一致，增速越高、所需投入越大，不再沿时间线性衰减")
            if _it_fy:
                _cx_note += ("｜锚定开启（默认）时，本年已改按季度估算的首年增速反推（三档相同），"
                             "不是上方被忽略的判断项——本格为静态值，之后若手改季度数据或"
                             "锚定开关，需重新生成工作簿本格才会跟着变")
            ws.cell(r,6,_cx_note).font=Font(size=9,color="808080")
        r+=1
    TX_ROW=r                      # 逐年税率：三档相同，公式在 GR、DR 建好后回填
    for i,y in enumerate(YE):
        ws.cell(r,1,f"{y} 所得税率").font=Font(size=10); ws.cell(r,1).border=BX
        cc=ws.cell(r,5); cc.font=F_FX; cc.number_format=PCT
        if i==0:
            ws.cell(r,6,"第 1–5 年用下方「实际所得税率」，过渡期线性走到终值所得税率（三档相同）").font=Font(size=9,color="808080")
        r+=1
    DG_ROW=r
    ws.cell(r,1,"营收增速 Δ（敏感性平移，平时保持 0）").font=Font(size=10); ws.cell(r,1).border=BX
    cc=ws.cell(r,2,0.0); cc.font=F_IN; cc.number_format=PCT2; cc.fill=P_O
    ws.cell(r,6,"对上面整条增速路径（含过渡期）整体加减。原生模拟运算表以此格为「行输入单元格」").font=Font(size=9,color="808080"); r+=1
    DM_ROW=r
    ws.cell(r,1,"毛利率 Δ（敏感性平移，平时保持 0）").font=Font(size=10); ws.cell(r,1).border=BX
    cc=ws.cell(r,2,0.0); cc.font=F_IN; cc.number_format=PCT2; cc.fill=P_O
    ws.cell(r,6,"对上面整条毛利率路径（含过渡期）整体加减").font=Font(size=9,color="808080"); r+=2
    for i in range(len(YE)):
        ws.cell(G_ROW+i,5).value=f"=CHOOSE($B${SCEN},B{G_ROW+i},C{G_ROW+i},D{G_ROW+i})+$B${DG_ROW}"
        ws.cell(M_ROW+i,5).value=f"=CHOOSE($B${SCEN},B{M_ROW+i},C{M_ROW+i},D{M_ROW+i})+$B${DM_ROW}"
    IT_ROWS={}
    if _it_fy:
        # 首个预测年按季度估算（规则见 ashare_calibrate.anchor_quarterly，这里用活公式
        # 实现同一规则，ashare_verify 独立重算）：已公布季度用实际；未公布季度 =
        # 去年同季 × (1 + 最近一季同比 × 折扣的 j 次方)，营收与营业成本各用各的同比。首年三档相同。
        k = int(IT["k"]); lastc = "BCDE"[k - 1]
        yr = IT["period"][:4]
        qs = "Q1" + (f"–Q{k}" if k > 1 else "")
        _how=("其余季度营收按最近一季同比逐季打折外推、营业成本按本年已公布季度毛利率外推（去年同季有一次性项目）"
              if IT.get("cogs_mode") == "ytd_gm" else "其余季度按最近一季同比逐季打折外推")
        r=sec(r,f"三、首个预测年按季度估算（{yr}年{qs}已公布，用实际；{_how}）")
        def _row(lbl, note=None, color="808080"):
            ws.cell(r,1,lbl).font=Font(size=10); ws.cell(r,1).border=BX
            if note: ws.cell(r,6,note).font=Font(size=9,color=color)
        SW_LBL='锚定开关（1=锚定 0=按增速外推）'
        _row(SW_LBL, "1 时首个预测年的营收与毛利率取下方季度合计（三档相同），"
                     "忽略上方该年的增速与毛利率判断项；0 时回到判断项")
        cc=ws.cell(r,2,1); cc.font=F_IN; cc.number_format="0"; cc.fill=P_O
        IT_ROWS[SW_LBL]=r; r+=1
        from ashare_calibrate import cogs_mode_note
        MODE_LBL="季度估算：营业成本外推方式（0=按营业成本最近一季同比 1=按本年已公布季度毛利率）"
        _row(MODE_LBL, cogs_mode_note(IT), color="C00000" if IT.get("one_off") else "808080")
        cc=ws.cell(r,2,1 if IT.get("cogs_mode")=="ytd_gm" else 0); cc.font=F_IN; cc.number_format="0"
        MR=r; IT_ROWS[MODE_LBL]=r; r+=1
        _row("季度估算：已公布季度数", "本年已公布的季度数；其后各季外推")
        cc=ws.cell(r,2,k); cc.font=F_IN; cc.number_format="0"; r+=1
        _row(FADE_LBL, "离最近一季越远，同比打的折越多。0.9 是用历史数据检验后定的")
        cc=ws.cell(r,2,IT["fade"]); cc.font=F_IN; cc.number_format="0.00"; FR=r; r+=1
        _row("季度估算：季度")
        for j in range(4):
            ws.cell(r,2+j,f"Q{j+1}").font=Font(bold=True,size=10)
        r+=1
        def _quarter_block(item, prev, cur, g_lbl, rev_row=None):
            nonlocal r
            pr=r
            _row(f"季度估算：去年{item}（单季）", f"{int(yr)-1} 年各季实际（累计数相减）")
            for j in range(4):
                cc=ws.cell(r,2+j,round(float(prev[j]),4)); cc.font=F_LNK; cc.number_format=NUM
            r+=1
            cr=r; gr=r+1
            _row(f"季度估算：本年{item}（单季）",
                 f"{qs} 为实际；其余 = 去年同季 × (1 + 最近一季同比 × 折扣的 j 次方)"
                 + ("；外推方式=1 时 = 本季营收 ×（1 − 本年已公布季度毛利率）" if rev_row else ""),
                 color="C00000")
            for j in range(4):
                if j < k:
                    cc=ws.cell(r,2+j,round(float(cur[j]),4)); cc.font=F_LNK
                elif rev_row:
                    col='BCDE'[j]
                    cc=ws.cell(r,2+j,f"=IF($B${MR}=1,{col}{rev_row}*SUM(B{r}:{lastc}{r})/SUM(B{rev_row}:{lastc}{rev_row}),"
                                     f"{col}{pr}*(1+$B${gr}*$B${FR}^{j-k+1}))"); cc.font=F_FX; cc.fill=P_Y
                else:
                    cc=ws.cell(r,2+j,f"={'BCDE'[j]}{pr}*(1+$B${gr}*$B${FR}^{j-k+1})"); cc.font=F_FX; cc.fill=P_Y
                cc.number_format=NUM
            r+=1
            _row(g_lbl, f"本年第 {k} 季 ÷ 去年同季 − 1")
            cc=ws.cell(r,2,f"={lastc}{cr}/{lastc}{pr}-1")
            cc.font=F_FX; cc.number_format=PCT2; r+=1
            return cr
        cur_r=_quarter_block("营业总收入", IT["q_prev_rev"], IT["q_cur_rev"], "季度估算：营收最近一季同比")
        cur_c=_quarter_block("营业成本", IT["q_prev_cogs"], IT["q_cur_cogs"], "季度估算：营业成本最近一季同比",
                             rev_row=cur_r)
        ws.cell(r,1,"已披露期营业总收入（实际）").font=Font(size=10); ws.cell(r,1).border=BX
        cc=ws.cell(r,2,f"=SUM(B{cur_r}:{lastc}{cur_r})"); cc.font=F_FX; cc.number_format=NUM
        IT_ROWS["rev"]=r; ws.cell(r,6,f"{IT['period']} 累计实际值").font=Font(size=9,color="808080"); r+=1
        ws.cell(r,1,"已披露期营业成本（实际）").font=Font(size=10); ws.cell(r,1).border=BX
        cc=ws.cell(r,2,f"=SUM(B{cur_c}:{lastc}{cur_c})"); cc.font=F_FX; cc.number_format=NUM
        IT_ROWS["cogs"]=r; r+=1
        for lbl,(k_,name) in FIRST_YEAR.items():
            if (IT.get("act") or {}).get(k_) is None: continue
            _row(name, "取自季报（累计数）。首年该项 = 已公布实际 + 判断的全年比率 × 其余季度营收")
            cc=ws.cell(r,2,float(IT["act"][k_])); cc.font=F_LNK; cc.number_format=NUM
            IT_ROWS[lbl]=r; r+=1
        ws.cell(r,1,"→ 隐含全年营业总收入").font=Font(bold=True,size=10)
        cc=ws.cell(r,2,f"=SUM(B{cur_r}:E{cur_r})"); cc.font=Font(bold=True,size=10); cc.number_format=NUM
        IT_ROWS["fy_rev"]=r
        ws.cell(r,6,"锚定开关=1 时，首个预测年营收即取此值").font=Font(size=9,color="006400"); r+=1
        ws.cell(r,1,"→ 隐含全年营业成本").font=Font(bold=True,size=10)
        cc=ws.cell(r,2,f"=SUM(B{cur_c}:E{cur_c})"); cc.font=Font(bold=True,size=10); cc.number_format=NUM
        IT_ROWS["fy_cogs"]=r; r+=2
    elif cal.get("interim_skip"):
        # 有已披露中期却没锚定：如实写原因（终审 2026-10-19：此前是静默的）。
        r=sec(r,f"三、首个预测年未锚定（{cal['interim_skip']}），首年取上方增速与毛利率判断项")
        r+=1

    r=sec(r,"四、自动校准假设（从历史推导；可覆盖）")
    # C1：三项费用率的单元格值可能是「近3年年报均值」，也可能是季节性对冲后的
    # 值（近3年均值 + 中期同比差分，见 _apply_expense_hedge）——两者取值不同，
    # F 列说明必须如实反映格子里到底写的是哪一个，不能不论口径一律写「近3年均值」。
    # _hedge_note 由 calibrate() 产出，没有对应键时说明未对冲（或被 I4 按中期期别
    # 排除），此时说明文字照旧退回「近3年均值」。
    _hn = GEN.get("_hedge_note") or {}
    _rev_yoy = _hn.get("_rev_yoy")
    def _fee_note(key, base_label):
        h = _hn.get(key)
        if not h:
            return base_label
        delta_pp = (h["hedged"] - h["base"]) * 100
        txt = (f"近3年均值 {h['base']*100:.2f}% + 中期同比差分 {delta_pp:+.2f}pp"
               f" = {h['hedged']*100:.2f}%")
        if _rev_yoy is not None:
            # I2：顺周期偏差的留痕——费用率被下调的同时，营收本身也在同比高增，
            # 摊薄效应会被外推到全部预测年+终值，读者必须能看到这层关联。
            txt += f"｜该调整期营收同比 {_rev_yoy*100:+.1f}%，下调中含营收增长带来的摊薄，是否可持续请自行判断"
        return txt
    GEN_SPEC=[("税金及附加率",GEN["tsur"],PCT,"近3年均值"),
      ("其他收益 / 营收",GEN["other_inc"],PCT,"近3年均值"),("投资收益 / 营收",GEN["inv_inc"],PCT,"近3年均值"),
      ("有息负债利率",GEN["irate"],PCT,"财务费用 ÷ 期初有息负债，近3年均值"),("现金收益率",GEN["cash_yield"],PCT,"常量"),
      ("实际所得税率",GEN["tax"],PCT,GEN.get("tax_note") or "近3年 所得税费用 ÷ 利润总额"),
      *((lbl,v,{"num":NUM,"pct":PCT,"int":"0"}[f],note) for lbl,v,f,note in nol.params(False,GEN["tax"])),
      ("少数股东损益占比",GEN["mi_share"],PCT,
        "最近年报实际（结构性比率，用均值会在单向抬升时严重滞后）｜历史："+("｜".join(f"{x*100:.1f}%" for x in JU.get("mish_hist",[])))),
      ("其他经营损益 / 营收",GEN.get("other_op",0.0),PCT,
        "信用/资产减值损失、公允价值变动、资产处置收益合计，近3年均值。不计入会系统性高估营业利润"),
      ("其他流动资产 / 营收",GEN["ocap"],PCT,"第 5 年起的水平：近3年均值，四年同向变化时取最新值；从下方基期实际值线性走过来"),
      ("其他流动负债 / 营收",GEN["oclp"],PCT,"同上"),
      ("应收周转天数 DSO",GEN["dso"],D1,"同上。应收 ÷ 营收 × 365；没有该科目为 0"),
      ("存货周转天数 DIO",GEN["dio"],D1,"同上。存货 ÷ 营业成本 × 365"),
      ("应付周转天数 DPO",GEN["dpo"],D1,"同上。应付 ÷ 营业成本 × 365"),
      ("折旧率（占期初固定资产净额）",GEN["deprate"],PCT,
        f"分子来源：{DA_SRC}。÷ 期初固定资产净额。"
        "OCF 倒推法的残差会把减值、公允价值变动、递延税等全部非现金项吸收进来，分子虚高"),
      ("资本开支投向无形/长期待摊的比重",GEN.get("cx_intan",0.0),PCT,
        "现金流量表「购建固定资产、【无形资产】和其他长期资产」本就同时买了两类资产。"
        "全额记入固定资产会让摊销变成只出不进的单向抽干。默认按【申报折旧 : 申报摊销】比例分配"),
      ("非现金减值减记中固定资产占比",GEN.get("imp_ppe",1.0),PCT,
        "非现金减值在加回现金的同时必须减记资产（否则表不平）。减记哪一项是真歧义："
        "信用减值对应应收、存货跌价对应存货，而两者由周转天数驱动、动不得。"
        "默认按期初账面余额在固定资产与其他非流动资产之间分摊；余下部分记入其他非流动资产"),
      ("无形摊销 / 营收",GEN.get("amortrate",0.0),PCT,
        f"无形资产 + 长期待摊费用 + 使用权资产 摊销合计 ÷ 营收。来源：{DA_SRC}。"
        "与折旧分开建模：折旧对固定资产计提、摊销按营收比例，最多摊到可摊销资产摊完为止"),
      ("归母分红率",GEN["payout"],PCT,"默认 40%，请按公司分红政策调整"),("少数股东分红率",GEN["mipay"],PCT,"默认 30%"),
      ("最低现金余额（亿）",GEN["mincash"],NUM,"低于此触发循环贷"),("现金归集阈值（亿）",GEN["sweep"],NUM,"超出最低现金此数则还短贷")]
    GEN_ROW=r
    for lbl,v,f,note in GEN_SPEC:
        ws.cell(r,1,lbl).font=Font(size=10); ws.cell(r,1).border=BX
        cc=ws.cell(r,2,round(float(v),6)); cc.font=F_IN; cc.number_format=f
        ws.cell(r,6,note).font=Font(size=9,color="808080"); r+=1
    GR={s[0]:GEN_ROW+i for i,s in enumerate(GEN_SPEC)}
    r+=1
    r=sec(r,f"五、{PR['annual'][-1][:4]}A 期初余额（模型起点，来自实际财报）")
    OP=[("货币资金",O["cash"]),("交易性金融资产",O["tfa"]),("应收票据及应收账款",O["ar"]),("存货",O["inv"]),
        ("其他流动资产",O["oca"]),("固定资产净额",O["ppe"]),("在建工程",O["cip"]),("其他非流动资产",O["onca"]),
        ("短期借款",O["st"]),("应付票据及应付账款",O["ap"]),("其他流动负债",O["ocl"]),("一年内到期非流动负债",O["cur"]),
        (LT_LBL,O["lt"]),("其他非流动负债",O["oncl"]),("少数股东权益",O["mi"]),("归母权益",O["eq"]),
        (AMZ_LBL,GEN.get("amortizable",O["onca"])),
        ("基期营业总收入",cal["rev"][PR["annual"][-1]]),("基期营业成本",cal["cogs"][PR["annual"][-1]] or 0.0),("总股本（亿股）",M["shares"]),("现价（元）",M["price"])]
    OPEN_ROW=r
    for lbl,v in OP:
        ws.cell(r,1,lbl).font=Font(size=10); ws.cell(r,1).border=BX
        cc=ws.cell(r,2,float(v)); cc.font=F_IN; cc.number_format=NUM; r+=1
    OR_={s[0]:OPEN_ROW+i for i,s in enumerate(OP)}
    ws.cell(OR_[AMZ_LBL],6,GEN.get("amortizable_note") or "").font=Font(size=9,color="808080")
    for lbl,(base,num,den,k_) in WC_BASE.items():
        ws.cell(r,1,base).font=Font(size=10); ws.cell(r,1).border=BX
        cc=ws.cell(r,2,f"=IF(B{OR_[den]}=0,0,B{OR_[num]}/B{OR_[den]}*{k_})")
        cc.font=F_FX; cc.number_format=D1 if k_>1 else PCT
        GR[base]=r; r+=1
    BD=_bridge(cal); _e=str(BD["end"]); _e=f"{_e[:4]}-{_e[4:6]}-{_e[6:]}"
    ws.cell(r,1,f"　最近一期余额（{_e}），从企业价值算到股东价值用").font=Font(bold=True,size=10); r+=1
    for lbl,v,f,note in (("年末到季报日（年）",BD["years"],"0.000",f"季报日 {_e}：企业价值里只扣到这一天为止已收到的现金流"),
                         ("桥：现金与金融资产",BD["cash"],NUM,BD["note"]+"。含交易性金融资产、财务公司净额，已扣受限资金"),
                         ("桥：有息负债",BD["debt"],NUM,"短期借款 + 一年内到期 + 长期借款 + 应付债券"),
                         ("桥：少数股东权益",BD["mi"],NUM,"账面")):
        ws.cell(r,1,lbl).font=Font(size=10); ws.cell(r,1).border=BX
        cc=ws.cell(r,2,round(float(v),6)); cc.font=F_IN; cc.number_format=f
        ws.cell(r,6,note).font=Font(size=9,color="808080")
        OR_[lbl]=r; r+=1
    if IT_ROWS.get("fy_rev"):
        # 首年「生效值」内置锚定分支：显示真正生效的增速/毛利率，而非被忽略的输入。
        # 只引用假设页内单元格，不引用利润表 —— 避免结构性循环引用。
        SW=IT_ROWS['锚定开关（1=锚定 0=按增速外推）']; BR=OR_['基期营业总收入']
        ws.cell(G_ROW,5).value=(f"=IF($B${SW}=1,B{IT_ROWS['fy_rev']}/$B${BR}-1,"
                                f"CHOOSE($B${SCEN},B{G_ROW},C{G_ROW},D{G_ROW})+$B${DG_ROW})")
        ws.cell(M_ROW,5).value=(f"=IF($B${SW}=1,1-B{IT_ROWS['fy_cogs']}/B{IT_ROWS['fy_rev']},"
                                f"CHOOSE($B${SCEN},B{M_ROW},C{M_ROW},D{M_ROW})+$B${DM_ROW})")
        for rr in (G_ROW, M_ROW):
            for cc_ in (2,3,4):
                ws.cell(rr,cc_).fill=P_G
                ws.cell(rr,cc_).font=Font(color="808080",size=10,italic=True)
            ws.cell(rr,6,"⚠ 锚定开启时本行输入不生效——生效值由已披露中期反推（见上方第三小节）").font=Font(size=9,color="C00000")
        for lbl in FIRST_YEAR:        # 费用率与资本开支：已公布季度用实际，其余季度用判断
            if lbl in IT_ROWS:
                rr=OPEX_ROW.get(lbl,CX_ROW); pick=f"CHOOSE($B${SCEN},B{rr},C{rr},D{rr})"; fy=f"B{IT_ROWS['fy_rev']}"
                ws.cell(rr,5).value=f"=IF($B${SW}=1,(B{IT_ROWS[lbl]}+{pick}*({fy}-B{IT_ROWS['rev']}))/{fy},{pick})"
    ws.cell(r,1,"★ 期初平衡校验 = 资产 −（负债+权益）").font=Font(bold=True,size=10)
    cc=ws.cell(r,2,f"=SUM(B{OR_['货币资金']}:B{OR_['其他非流动资产']})-SUM(B{OR_['短期借款']}:B{OR_['归母权益']})")
    cc.font=F_FX; cc.number_format=Z; cc.fill=P_O
    ws.cell(r,6,"必须为 0").font=Font(size=9,color="006400"); r+=2
    # 财务公司 / 类现金金融资产（spec 2026-11-20-nonop-financial-assets）：净额已并入上方「交易性金融资产」
    # （预测期按基期持有、不进营运资本，净负债已减去它 = 按账面加回）。只在有这些科目时出现，
    # 没有的公司版式与数值逐位不变。
    FB=cal.get("fin_bridge") or {}
    if FB.get("items"):
        ws.cell(OR_["交易性金融资产"],6,f"含非经营性金融资产（财务公司等）净额 {FB['net']:.2f} 亿，"
                "逐项见下方小节").font=Font(size=9,color="C00000")
        r=sec(r,"五（补）、非经营性金融资产（财务公司等）—— 净额已并入上方「交易性金融资产」")
        # 只读列示（终审 I6）：改这里不影响模型；要调整就改上方「交易性金融资产」，验算器核对两者一致
        F_RO=Font(size=10,color="808080",italic=True)
        ws.cell(r,1,"报表列报的交易性金融资产").font=Font(size=10); ws.cell(r,1).border=BX
        cc=ws.cell(r,2,round(float(O["tfa"])-float(FB["net"]),6)); cc.font=F_RO; cc.number_format=NUM
        ws.cell(r,6,"报表原值（不含下列并入项）").font=Font(size=9,color="808080"); r+=1
        r0=r
        for lbl,v,src in FB["items"]:
            ws.cell(r,1,lbl).font=Font(size=10); ws.cell(r,1).border=BX
            cc=ws.cell(r,2,float(v)); cc.font=F_RO; cc.number_format=NUM
            ws.cell(r,6,src).font=Font(size=9,color="808080"); r+=1
        if FB.get("rev_adj"):
            ws.cell(r,1,"附：营收口径剔除财务公司利息等收入").font=Font(size=10)
            cc=ws.cell(r,2,float(FB["rev_adj"])); cc.font=F_RO; cc.number_format=NUM
            ws.cell(r,6,"资产已按账面加回，它产生的收入不再在经营价值里资本化（营业总收入改取营业收入）").font=Font(size=9,color="808080")
            r+=1
        for x in FB.get("remarks") or []:
            ws.cell(r,6,x).font=Font(size=9,color="808080"); r+=1
        ws.cell(r,1,"净额（已并入交易性金融资产，按账面在股权桥加回）").font=Font(bold=True,size=10)
        cc=ws.cell(r,2,f"=SUM(B{r0}:B{r0+len(FB['items'])-1})"); cc.font=F_FX; cc.number_format=NUM
        ws.cell(r,6,"不随营收增长、不进营运资本；依据 McKinsey《Valuation》第16章、Damodaran（多余现金按账面加回）").font=Font(size=9,color="808080")
        r+=2
    r=sec(r,"六、DCF 参数")
    DP=[("无风险利率 Rf（中债10Y）",DC["rf"],PCT2,_rf_note(M)),
        ("股权风险溢价 ERP",DC["erp"],PCT2,_rate_note(M,"股权风险溢价","固定假设")),
        ("Beta（5年对上证综指回归+Blume）",DC["beta"],"0.000",f"原始 {M['beta_raw']}，样本 {M['beta_n']} 个交易日"),
        ("股权成本人工调整",DC.get("ke_adj",0.0),PCT2,DC.get("ke_adj_note") or
         "默认 0。与外部来源的折现率差得多、又有理由时在这里加减；明确期和终值一起变"),
        ("股权成本 Ke",None,PCT2,"Ke = Rf + Beta × ERP + 人工调整"),
        ("债务成本 Kd（税前）",DC["kd"],PCT2,
         f"来源：{cal.get('kd_src','?')}。取【实测付息成本】与【中债10Y+120bp】的较大者；"
         "现金远超有息负债时财务费用净额为负，倒推利率无意义，此时只用下限"),
        ("债务权重 D/(D+E)",DC["wd"],PCT2,f"按实际资本结构算：有息负债 ÷（有息负债 + 现价×总股本）。若你相信内在价值远低于现价，此权重应上调"),
        ("WACC",None,PCT2,"WACC = (1−Wd)×Ke + Wd×Kd×(1−t)"),
        ("永续增长率 g",DC["g"],PCT2,"取 3% 与十年期国债利率的较小者：长期增长不应快于无风险利率"),
        ("终值所得税率 t_term",DC["t_term"],PCT2,"默认法定 25%：永续期不假设税收优惠永存；低于 25% 须在判断项写明资格依据并签字。过渡期税率从第 5 年线性走到这里"),
        ("期中折现开关（1=是 0=否）",DC["midyear"],"0","现金流全年均匀发生时取 1"),
        ("估值基准日滚动年数",DC["roll"],"0.000",f"{PR['annual'][-1][:4]}-12-31 → {M['asof']}"),
        ("非经营资产（加回）",DC["nonop"],NUM,"长期股权投资+投资性房地产+其他非流动金融资产+其他权益工具投资，最近一期账面"),
        ("少数股东扣除方式（1=账面 2=价值）",DC["mi_mode"],"0","价值法按其利润分成折算"),
        ("少数股东利润占比",None,PCT2,"链接自上方自动校准值，避免两处副本发散"),
        ("终值 ROIC 处理（1=沿用末年 2=收敛至 WACC+溢价）",DC.get("roic_mode",2),"0",
         "沿用末年 = 假设当前超额回报永续；收敛 = 竞争终将侵蚀超额回报（Damodaran / 麦肯锡 RONIC）"),
        ("终值 ROIC 收敛溢价（模式2 用）",f"=E{STR['终值 ROIC 收敛溢价（三档）']}",PCT2,
         "收敛后的终值 ROIC = 终值 WACC + 本溢价。取自上方「稳态与终值」区当前情景"),
        ("终值 Beta（向 1 收敛）",DC.get("beta_term") or 1.0,"0.000",
         "成熟公司 Beta 靠近 1（Damodaran：稳定增长期 0.8～1.2）。默认把上方 Beta 限在这个范围；只用于终值 WACC")]
    # 研发资本化（spec 2026-11-24）。校准结果没有 rdcap（旧校准）时开关记 0、无形部分记 0 —— 与改动前一致
    RDC=cal.get("rdcap")
    if RDC:
        _cov=(f"研发历史 {RDC['covered']} 年，"
              + ("覆盖摊销期" if RDC["complete"] else f"不足 {RDC['life']+1} 年，研发资本被系统性低估"))
        DP+=[("研发资本化开关（1=开 0=关）",DC.get("rd_cap",1),"0",
              "Damodaran：研发是投资不是费用。开启后 NOPAT 加回研发、扣摊销，投入资本加研发资本；"
              "【不改 FCFF】（研发从费用挪到资本开支，现金流不变）。默认终值模式（收敛至 WACC+溢价）下每股价值不变"),
             ("研发摊销年限（年）",DC.get("rd_life",5),"0","按申万行业映射（软件/传媒 3、电子与器械 5、制药/通信设备/汽车 10、其余 5），可改"),
             ("期初研发资本",RDC["asset"],NUM,"历年费用化研发的未摊销部分之和。"+_cov),
             ("基期非无形部分（长投、商誉等，预测期不变）",RDC["nonintan0"],NUM,
              "基期其他非流动资产 −（无形资产 + 开发支出）。预测期该行增减全部归到无形部分"),
             ("研发资本化率（年报）",RDC["rate"] if RDC.get("rate") is not None else "未取到",PCT2,
              "年报「研发投入」表：资本化研发投入 ÷ 研发投入。公司自行资本化的部分已在无形资产与开发支出里，不重复计算")]
    else:
        DP+=[("研发资本化开关（1=开 0=关）",0,"0","旧校准结果没有研发资本化数据，按关闭处理"),
             ("研发摊销年限（年）",5,"0",""),("期初研发资本",0,NUM,""),
             ("基期非无形部分（长投、商誉等，预测期不变）","未取到（旧校准，无形部分记 0）",NUM,""),
             ("研发资本化率（年报）","未取到",PCT2,"")]
    DCF_ROW=r
    for lbl,v,f,note in DP:
        ws.cell(r,1,lbl).font=Font(size=10); ws.cell(r,1).border=BX
        cc=ws.cell(r,2,None if v is None else (v if isinstance(v,str) else (round(float(v),6) if abs(float(v))>=1e-9 or v==0 else float(v))))
        cc.font=F_FX if (v is None or (isinstance(v,str) and v.startswith("="))) else F_IN
        cc.number_format=f; ws.cell(r,6,note).font=Font(size=9,color="808080"); r+=1
    DR={s[0]:DCF_ROW+i for i,s in enumerate(DP)}
    for i in range(NJ,NY):      # 回填营收增速过渡期的收敛目标：永续增长率 g
        for j in range(3):
            cc=ws.cell(G_ROW+i,2+j); cc.value=str(cc.value).replace("§G§",f"$B${DR['永续增长率 g']}")
    for i in range(NY):
        t0,t1=f"$B${GR['实际所得税率']}",f"$B${DR['终值所得税率 t_term']}"
        ws.cell(TX_ROW+i,5).value=f"={t0}" if i<NJ else f"={t0}+({t1}-{t0})*{i+1-NJ}/{NY-NJ}"
    KE=DR["股权成本 Ke"]; WC=DR["WACC"]
    ws.cell(DR["少数股东利润占比"],2).value=f"=B{GR['少数股东损益占比']}"
    ws.cell(DR["少数股东利润占比"],2).font=F_LNK
    ws.cell(KE,2).value=f"=B{DR['无风险利率 Rf（中债10Y）']}+B{DR['Beta（5年对上证综指回归+Blume）']}*B{DR['股权风险溢价 ERP']}+B{DR['股权成本人工调整']}"
    ws.cell(WC,2).value=(f"=(1-B{DR['债务权重 D/(D+E)']})*B{KE}+B{DR['债务权重 D/(D+E)']}"
                         f"*B{DR['债务成本 Kd（税前）']}*(1-B{GR['实际所得税率']})")
    r+=1
    # ---------- 七、股本与融资 ----------
    # 设计要点：净负债在 DCF 桥里按【基期】计量，因此募资到账的现金对 EV 不可见 ——
    # 必须在权益桥单列「加：募资净额现值」，否则股本增加而权益价值不变 = 机械性过度稀释。
    # 又因 EBIT = 营业利润 + 财务费用（利息收支相抵），FCFF 与现金/循环贷无关，
    # 把募资现金打进三表【不会】通过利息收入二次抬高 EV，无重复计价。
    r=sec(r,"七、股本与融资（增发 / 配股）")
    FN_SPEC=[
        ("增发股数（亿股）",FIN["new_shares"],"0.0000",None,"0 = 关闭本模块。全部效应（稀释、募资、募投）均由此开关驱动"),
        ("发行价（元/股）",FIN["issue_price"],CNY,None,"默认=现价；定增实务多为定价基准日前20日均价×80%"),
        ("发行费用率",FIN["fee"],PCT,None,"承销+保荐+律师+审计，A股定增通常 1%–2%"),
        ("募资总额（亿元）",None,NUM,"=B{ns}*B{ip}",None),
        ("募资净额（亿元）",None,NUM,"=B{gross}*(1-B{fee})",None),
        ("到账年份序号（1=首个预测年）",FIN["year"],"0",None,f"取 1..{NY}；超出范围则本模块在预测期内不发生"),
        ("投向 — 资本开支（亿元）",FIN["use_capex"],NUM,None,"⚠ 只有这一项会改变经营现金流：它进资本开支、压 FCFF。若不同步上调增速/毛利率，模型会告诉你「无回报的资本开支毁灭价值」——这是对的"),
        ("投向 — 偿还债务（亿元）",FIN["use_debt"],NUM,None,"先还短期借款、不足部分还长期借款（各自以期初余额封顶）。对估值无影响（净负债不含未来募资、利息不进 FCFF），只影响报表与净利润"),
        ("投向 — 补充流动资金（亿元）",None,NUM,"=B{net}-B{ucx}-B{udb}",None),
        ("募投资本开支建设期（年）",FIN["build_years"],"0",None,"自到账年份起平均投入；不得为 0"),
        ("年度回购金额 / 营收",FIN.get("buyback_rate",0.0),PCT,None,
         "A股回购远不如美股常规，默认 0。回购是【筹资】行为：现金流出、归母权益减少、股本减少，"
         "但【不改变 FCFF 与企业价值】——所以「每股内在价值」仍按【基期股本】计算，不因未来回购而抬高。"
         "回购真正的增厚来自「以低于内在价值的价格买回」，那属于第二层效应，本模板不自动计入"),
        ("回购均价（元/股）",FIN.get("buyback_price",0.0),CNY,None,"默认=现价；用于把回购金额折成股数"),
        ("桥接折现年数（0=视同已完成）",FIN["disc_years"],"0.00",None,"募资净额在权益桥里按 WACC 折现的年数。0 = 按已完成的备考口径（卖方惯例）；填 0.5/1 则体现发行未落地的时间价值"),
    ]
    FIN_ROW=r
    for lbl,v,f,_fx,note in FN_SPEC:
        ws.cell(r,1,lbl).font=Font(size=10); ws.cell(r,1).border=BX
        cc=ws.cell(r,2,None if v is None else round(float(v),6))
        cc.font=F_FX if v is None else F_IN; cc.number_format=f
        if note: ws.cell(r,6,note).font=Font(size=9,color="808080")
        r+=1
    FN={s_[0]:FIN_ROW+i for i,s_ in enumerate(FN_SPEC)}
    _map=dict(ns=FN["增发股数（亿股）"],ip=FN["发行价（元/股）"],fee=FN["发行费用率"],
              gross=FN["募资总额（亿元）"],net=FN["募资净额（亿元）"],
              ucx=FN["投向 — 资本开支（亿元）"],udb=FN["投向 — 偿还债务（亿元）"])
    for lbl,v,f,fx,note in FN_SPEC:
        if fx: ws.cell(FN[lbl],2).value=fx.format(**_map)
    ws.cell(r,1,"★ 投向校验 = 补充流动资金（须 ≥ 0）").font=Font(bold=True,size=10)
    cc=ws.cell(r,2,f"=B{FN['投向 — 补充流动资金（亿元）']}"); cc.font=F_FX; cc.number_format=NUM; cc.fill=P_O
    ws.cell(r,6,"为负说明「资本开支+还债」已超过募资净额，方案不自洽").font=Font(size=9,color="006400"); r+=1
    ws.cell(r,1,"　摊薄比例 = 增发股数 /（原股本 + 增发股数）").font=Font(size=10)
    cc=ws.cell(r,2,f"=IF(B{FN['增发股数（亿股）']}=0,0,B{FN['增发股数（亿股）']}/(B{OR_['总股本（亿股）']}+B{FN['增发股数（亿股）']}))")
    cc.font=F_FX; cc.number_format=PCT; r+=2
    # ---------- 八、数据来源与交叉校验 ----------
    # 之前 da_src 与 xcheck 只打印在命令行，随会话消失 —— README 不足 #7 要的是
    # 可追溯的审计痕迹，必须落在工作簿里，且「不可用」要和「一致」显著区分。
    r=sec(r,"八、数据来源与交叉校验（审计痕迹）")
    def _note(lbl, val, color="808080", bold=False):
        nonlocal r
        ws.cell(r,1,lbl).font=Font(size=10,bold=bold); ws.cell(r,1).border=BX
        c_=ws.cell(r,2,val); c_.font=Font(size=10,bold=bold,color=color); r+=1
    _note("财报来源","新浪（AkShare stock_financial_report_sina）")
    _note("行情来源",f"{M.get('quote_source','?')}｜现价基准日 {M.get('asof','?')}")
    if M.get("beta_src"):      # 取价有腾讯备用；退到不复权价格时带 ⚠，标红（2026-12-08）
        _note("β 行情来源", M["beta_src"], "C00000" if "⚠" in M["beta_src"] else "808080")
    _note("无风险利率",f"中债10Y {M.get('rf',0)*100:.3f}%（{_rf_note(M)}）")
    _note("折旧摊销来源",DA_SRC,"C00000" if "⚠" in DA_SRC else "006400",True)
    # 标签刻意不以「债务成本 Kd」开头 —— 验证器按前缀查行，同前缀会触发歧义报错
    _note("Kd（债务成本）来源",cal.get("kd_src","?"))
    for per,dp,am in (cal.get("da_detail") or []):
        _note(f"　{per[:4]} 申报折旧 / 摊销",
              f"{'—' if dp is None else f'{dp:.4f}'}　/　{'—' if am is None else f'{am:.4f}'}（亿元）")
    _CL = cal.get("clamps") or []
    _note("自动校准被截断项",
          "（无）" if not _CL else f"{len(_CL)} 项 —— 这些数字不是纯推导结果，已被上下限动过手脚",
          "808080" if not _CL else "C00000", bool(_CL))
    for x in _CL: _note("　⚠", x, "C00000")
    XC = cal.get("xcheck") or {}
    _st = XC.get("ok")
    _txt = {True:"✅ 一致", False:"❌ 存在不一致", None:"⚠ 不可用（不等于一致）"}.get(_st,"⚠ 未执行")
    _note("新浪 ↔ 东财 交叉校验",_txt,{True:"006400",False:"C00000"}.get(_st,"C00000"),True)
    _note("　比对覆盖",f"{XC.get('n_compared','?')}/{XC.get('n_expected','?')} 项"
                      f"（{XC.get('coverage',0)*100:.0f}%）｜分表 {XC.get('per_sheet','—')}")
    _note("　说明",str(XC.get("note","—")))
    if XC.get("detail"): _note("　取数错误",str(XC["detail"])[:120],"C00000")
    for x in (XC.get("rows") or [])[:8]:
        _note(f"　差异 {x['期'][:4]} {x['科目']}",f"新浪 {x['新浪']} vs 东财 {x['东财']}（{x['偏差']}）","C00000")
    r+=1
    ws.freeze_panes="A5"
    cal["_rows"]=dict(SCEN=SCEN,G_ROW=G_ROW,M_ROW=M_ROW,CX_ROW=CX_ROW,GR=GR,OR_=OR_,DR=DR,FN=FN,DG=DG_ROW,DM=DM_ROW,IT=IT_ROWS,
                      OPEX_ROW=OPEX_ROW,STR=STR,NJ=NJ,TX_ROW=TX_ROW,
                      HC=HC,CC=CC,BASE=BASE,NH=NH,NY=NY,CHK=CHK)

    # 驱动因子分解：只有当上游（ir-agent 的方法论预研）给出 drivers 时才建表。
    # 没有分解式是降级路径（预研失败），此时 1_假设 保持原样，工作簿形状
    # 与从前完全一致 —— 见 _build_driver_sheet 的文档字符串。
    DRV = JU.get("drivers")
    SP = JU.get("spread")                  # 悲观、乐观的合成（ir-agent 第二批第 3 项）；没有时三档照旧
    frows = _build_driver_sheet(wb, DRV, YE, ws, G_ROW, M_ROW, live_levels=bool(SP)) if DRV else []
    if SP:
        import spread_sheet
        cells = {"f:growth": (ws.title, [G_ROW+i for i in range(NJ)]), "f:gm": (ws.title, [M_ROW+i for i in range(NJ)])}
        for f in (DRV or {}).get("factors") or []:
            cells[f"f:{f['short']}"] = ("1b_驱动分解", [x[f["short"]] for x in frows])
        for lbl, _k in OPEX_ITEMS:
            cells[f"o:{lbl}"] = (ws.title, [OPEX_ROW[lbl]+i for i in range(NJ)])
            cells[f"s:稳态{lbl}"] = (ws.title, [STR[f"稳态 {lbl}"]])
        cells["s:稳态毛利率"] = (ws.title, [STR["稳态毛利率"]])
        cells["s:终值ROIC溢价"] = (ws.title, [STR["终值 ROIC 收敛溢价（三档）"]])
        # 资本开支随各档增速反推：增速收窄后要跟着变；首年锚定时三档相同，不改
        spread_sheet.attach(wb, SP, {x["key"]: cells[x["key"]] for x in SP["items"]}, ws.title,
                            capex=[(CX_ROW+i, G_ROW+i) for i in range(1 if _it_fy else 0, NY)])

    import layout_sheet
    where={"营收增速":[G_ROW+i for i in range(NJ)],"毛利率":[M_ROW+i for i in range(NJ)],
           **{lbl:[OPEX_ROW[lbl]+i for i in range(NJ)] for lbl,_k in OPEX_ITEMS},
           **{f"稳态{lbl}":[STR[f"稳态 {lbl}"]] for lbl,_k in OPEX_ITEMS},
           "稳态毛利率":[STR["稳态毛利率"]],"终值ROIC溢价":[STR["终值 ROIC 收敛溢价（三档）"]]}
    layout_sheet.annotate(ws,[q for q in range(1,ws.max_row+1) if ws.cell(q,1).value in ("稳态项","假设项")],where,JU.get("notes"))
    layout_sheet.same_tiers(ws,[(q[0],q[-1]) for q in where.values()])
    layout_sheet.fold_default(ws)
    return _sheets(wb, cal, path)


_SCEN_COLS = ("B", "C", "D")          # Bull / Base / Bear —— 与 1_假设 一致


_PCT_UNITS = ("变化率", "%", "百分比")


def _build_driver_sheet(wb, drv, YE, assum_ws, g_row, m_row, live_levels=False):
    """建「1b_驱动分解」，并把 1_假设 的增速/毛利率改为跨表引用。

    **公式化（ir-agent 2026-10-14，drivers schema 2）。** ir-agent 交来模式、因子、
    常量、基期值、每档逐年取值，以及两条公式的**已校验记号序列**。这里**不做
    解析**，只把记号换成单元格引用（`_ref_tokens`）——解析只在 ir-agent 一处。

    布局：常量区 → 基期（各因子第 0 年、营收₀、毛利率₀）→ 每年：各因子三档取值
    （黄底可手改）、「营收（合成）」「营收增速」「毛利率（合成）」。1_假设 的营收
    增速与毛利率引用「营收增速」「毛利率（合成）」两行。改一个因子或常量，合成格
    与下游估值随之重算。

    **列序必须与 1_假设 一致（B=Bull C=Base D=Bear）**，它与 CHOOSE($B$SCEN,…)
    绑定。写反不会让验算失败 —— 公式本身没错，只是「选悲观」会选出乐观值。
    """
    ds = wb.create_sheet("1b_驱动分解", 2)
    ds.column_dimensions["A"].width = 34
    for c in "BCD": ds.column_dimensions[c].width = 12
    ds.column_dimensions["E"].width = 12
    ds.column_dimensions["F"].width = 40
    r = 1
    ds.cell(r, 1, f"驱动因子分解（{drv['mode']}模式）").font = Font(bold=True, size=12)
    r += 1
    texts = drv.get("formula_text") or {}
    for txt in drv.get("explain") or [texts.get("revenue"), texts.get("gross_margin")]:
        if txt:
            ds.cell(r, 1, txt).font = Font(size=9, color="808080"); r += 1
    r += 1
    for i, t in enumerate(["项目 / 年", "Bull", "Base", "Bear", "单位", "出处"]):
        c = ds.cell(r, i + 1, t); c.font = F_COL; c.fill = P_B
    r += 1

    factors = drv["factors"]
    const_row: dict[str, int] = {}
    for c in drv.get("constants") or []:
        ds.cell(r, 1, f"常量 {c['name']}").font = Font(size=10)
        cc = ds.cell(r, 2, c["value"]); cc.font = F_IN; cc.fill = P_Y
        ds.cell(r, 6, c.get("source", "")).font = Font(size=9, color="808080")
        const_row[c["name"]] = r; r += 1

    base = drv["base"]
    base_row: dict[str, int] = {}
    for f in factors:
        if f["short"] not in (base.get("factors") or {}):
            continue
        ds.cell(r, 1, f"基期 {f['label']}").font = Font(size=10)
        cc = ds.cell(r, 2, base["factors"][f["short"]]); cc.font = F_IN; cc.fill = P_Y
        cc.number_format = PCT if f["unit"] in _PCT_UNITS else "0.00"
        ds.cell(r, 5, f["unit"]).font = Font(size=9, color="808080")
        base_row[f["short"]] = r; r += 1

    def prev_rev(yi, col, rows):
        """第 yi 年的 上期(营收)：首年锚定时第 2 年取锚定后的营收水平（三档相同），与增速分母同一个数。"""
        if yi == 0:
            return f"$B${rows['rev0']}"
        if yi == 1 and drv.get("anchor_rev_y1"):
            return repr(float(drv["anchor_rev_y1"]))
        return f"{col}{rows['rev'][yi - 1]}"

    def ref(tokens, yi, col, case, rows):
        """记号 → Excel 公式文本。yi 为第几年（0 起），-1 表示基期。"""
        out = []
        for kind, val in tokens:
            if kind in ("num", "op"):
                out.append(val)
            elif kind == "lp":
                out.append("(")
            elif kind == "rp":
                out.append(")")
            elif kind == "fn":                     # 只有 MIN；它后面的括号是另外的记号
                out.append(val)
            elif kind == "sep":
                out.append(",")
            elif kind == "name":
                if val in const_row:
                    out.append(f"$B${const_row[val]}")
                elif yi < 0:
                    out.append(f"$B${base_row[val]}")
                else:
                    out.append(f"{col}{rows['f'][yi][val]}")
            elif kind == "prev":
                if yi < 0:
                    raise ValueError(f"第 0 年取不到 上期({val})")
                if val == "营收":
                    out.append(prev_rev(yi, col, rows))
                elif val == "毛利率":
                    anc = drv.get("anchor_y1")
                    if yi == 0:
                        out.append(f"$B${rows['gm0']}")
                    elif yi == 1 and anc:
                        out.append(f"{anc[case]}")
                    else:
                        out.append(f"{col}{rows['gm'][yi - 1]}")
                else:
                    out.append(f"$B${base_row[val]}" if yi == 0
                               else f"{col}{rows['f'][yi - 1][val]}")
            elif kind == "base":
                if val == "营收":
                    out.append(f"$B${rows['rev0']}")
                elif val == "毛利率":
                    bls = drv.get("base_levels")
                    if live_levels and bls and yi >= 1 and case != "base":
                        # 乐观、悲观被收窄后，第 1 年合成值跟着变：平移量用本列现算（与 margin_bases 同一式子），
                        # 中性列仍用交来的数，中性值不变
                        out.append(f"($B${rows['gm0']}+{drv['anchor_y1'][case]}-{col}{rows['gm'][0]})")
                        continue
                    out.append(f"{bls[case][max(yi, 0)]}" if bls and yi >= 0
                               else f"$B${rows['gm0']}")
                else:
                    out.append(f"$B${base_row[val]}")
        return "".join(out)

    rows = {"f": [], "rev": [], "growth": [], "gm": []}
    fm = drv["formulas"]
    lines = drv.get("lines") or []
    # 业务线第 0 年：公式读 上期/基期 的取报表数（给定），其余由基期因子代入公式
    for ln in lines:
        for key, name, fmt in (("revenue", ln["rev"], "#,##0.00"), ("margin", ln["gm"], PCT)):
            fx = ln[key]
            if not fx:
                continue
            ds.cell(r, 1, f"基期 {name}").font = Font(size=10)
            cc = ds.cell(r, 2)
            if fx["given"] is None:
                cc.value = "=" + ref(fx["tokens"], -1, "B", "base", rows); cc.font = F_FX
            else:
                cc.value = fx["given"]; cc.font = F_IN; cc.fill = P_Y
            cc.number_format = fmt
            ds.cell(r, 6, ln.get("source", "")).font = Font(size=9, color="808080")
            base_row[name] = r; r += 1
    # 第 0 年的营收、毛利率：变化模式取账本（亿元），水平、分业务线由公式算出。
    ds.cell(r, 1, "基期 营收（亿元）").font = Font(size=10, bold=True)
    if drv["mode"] != "变化":
        ds.cell(r, 2, "=" + ref(fm["revenue"], -1, "B", "base", rows)).font = F_FX
    else:
        ds.cell(r, 2, base["revenue"]).font = F_IN
    ds.cell(r, 2).number_format = "#,##0.00"
    rows["rev0"] = r; r += 1
    ds.cell(r, 1, "基期 毛利率").font = Font(size=10, bold=True)
    if drv["mode"] == "水平" or (drv["mode"] != "变化" and
                                not any(k in ("prev", "base") for k, _ in fm["gross_margin"])):
        ds.cell(r, 2, "=" + ref(fm["gross_margin"], -1, "B", "base", rows)).font = F_FX
    else:
        ds.cell(r, 2, base["margin"]).font = F_IN
    ds.cell(r, 2).number_format = PCT
    rows["gm0"] = r; r += 2

    # 覆盖年数以 values 实际给出的档数为准，不强行对齐 YE 全长 —— 未覆盖的年份
    # 1_假设 保留原直接取值，不被本表覆盖。
    n_cov = len(drv["values"]["base"])
    cases = ("bull", "base", "bear")
    for yi, y in enumerate(YE[:n_cov]):
        frow = {}
        for fi, f in enumerate(factors):
            ds.cell(r, 1, f"{y} {f['label']}").font = Font(size=10)
            for ci, case in enumerate(cases):
                cc = ds.cell(r, 2 + ci, drv["values"][case][yi][fi])
                cc.font = F_IN; cc.fill = P_Y
                cc.number_format = PCT if f["unit"] in _PCT_UNITS else "0.00"
            ds.cell(r, 5, f["unit"]).font = Font(size=9, color="808080")
            frow[f["short"]] = r; r += 1
        rows["f"].append(frow)
        for ln in lines:                           # 按计算顺序写，后面的线可以引用前面的
            for key, name, fmt in (("revenue", ln["rev"], "#,##0.00"), ("margin", ln["gm"], PCT)):
                if not ln[key]:
                    continue
                ds.cell(r, 1, f"{y} {name}（合成）").font = Font(size=10)
                for ci, col in enumerate(_SCEN_COLS):
                    cc = ds.cell(r, 2 + ci, "=" + ref(ln[key]["tokens"], yi, col, cases[ci], rows))
                    cc.font = F_FX; cc.number_format = fmt
                frow[name] = r; r += 1
        for key, label, toks, fmt in (("rev", "营收（合成）", fm["revenue"], "#,##0.00"),
                                      ("gm", "毛利率（合成）", fm["gross_margin"], PCT)):
            ds.cell(r, 1, f"{y} {label}").font = Font(size=10, bold=True)
            for ci, col in enumerate(_SCEN_COLS):
                cc = ds.cell(r, 2 + ci, "=" + ref(toks, yi, col, cases[ci], rows))
                cc.font = F_FX; cc.number_format = fmt
            rows[key].append(r); r += 1
            if key == "rev":
                ds.cell(r, 1, f"{y} 营收增速（合成）").font = Font(size=10, bold=True)
                for ci, col in enumerate(_SCEN_COLS):
                    cc = ds.cell(r, 2 + ci, f"={col}{rows['rev'][yi]}/{prev_rev(yi, col, rows)}-1")
                    cc.font = F_FX; cc.number_format = PCT
                rows["growth"].append(r); r += 1
        r += 1

    # 1_假设 的判断项改为引用本表 —— 只覆盖本表实际分解到的年份
    for start, key in ((g_row, "growth"), (m_row, "gm")):
        for yi, r_ in enumerate(rows[key]):
            for ci, col in enumerate(_SCEN_COLS):
                assum_ws.cell(start + yi, 2 + ci,
                              f"='1b_驱动分解'!{col}{r_}").font = F_FX
    return rows["f"]


def _wc_expr(b0, b1, year):
    """营运资金第 `year` 年的水平：`b0` 基期实际值，`b1` 第 5 年起的目标值。"""
    x = min(year, WC_YEARS) / WC_YEARS
    return b1 if x == 1 else f"({b0}+({b1}-{b0})*{x:g})"


def _sheets(wb, cal, path):
    M,PR,O,GEN,JU,DC = cal["meta"],cal["periods"],cal["open"],cal["gen"],cal["judg"],cal["dcf"]
    IS,BS,CF = cal["stmts"]["income"],cal["stmts"]["balance"],cal["stmts"]["cashflow"]
    R=cal["_rows"]; HC,CC,BASE,NH,NY = R["HC"],R["CC"],R["BASE"],R["NH"],R["NY"]
    GR,OR_,DR,SCEN,G_ROW,M_ROW,CX_ROW = R["GR"],R["OR_"],R["DR"],R["SCEN"],R["G_ROW"],R["M_ROW"],R["CX_ROW"]
    FN=R["FN"]
    _K_NET="募资净额（亿元）"; _K_DBT="投向 — 偿还债务（亿元）"
    HP,HL,YE = PR["all"],PR["labels"],PR["proj"]
    A="'1_假设'"; P="'2_利润表'"; B_="'3_资产负债表'"; K="'4_现金流量表'"
    # 融资模块的「年度触发式」表达式：年序号 t 是 Python 字面量，直接写进公式，无需辅助列。
    FYR=f"{A}!$B${FN['到账年份序号（1=首个预测年）']}"
    def _fin_at(i, cell):            # 仅在到账年份发生
        return f"IF({FYR}={i+1},{cell},0)"
    def _fin_capex(i):               # 建设期内平摊的募投资本开支（正数）
        BY=f"{A}!$B${FN['募投资本开支建设期（年）']}"
        UC=f"{A}!$B${FN['投向 — 资本开支（亿元）']}"
        return f"IF(AND({BY}>0,{i+1}>={FYR},{i+1}<={FYR}+{BY}-1),{UC}/{BY},0)"
    def _fin_shares(i):              # 到账年份及以后的增发股数
        return f"IF({FYR}<={i+1},{A}!$B${FN['增发股数（亿股）']},0)"
    def pc(c):
        i=CC.index(c); return BASE if i==0 else CC[i-1]
    def H(df,item,p):
        v=D.val(df,item,p); return None if v is None else round(v,4)
    def hrow(df,item): return [H(df,item,p) for p in HP]
    def bs_der(kind,p):
        g=lambda k:(D.val(BS,k,p) or 0.0)
        if kind=="oca":  return round(g("流动资产合计")-g("货币资金")-g("交易性金融资产")-(g("应收票据及应收账款") or g("应收票据")+g("应收账款"))-g("存货"),4)
        if kind=="onca": return round(g("非流动资产合计")-(g("固定资产净额") or g("固定资产"))-(g("在建工程合计") or g("在建工程")),4)
        if kind=="ocl":  return round(g("流动负债合计")-g("短期借款")-(g("应付票据及应付账款") or g("应付票据")+g("应付账款"))-g("一年内到期的非流动负债"),4)
        if kind=="oncl": return round(g("负债合计")-g("流动负债合计")-g("长期借款")-g("应付债券"),4)
        if kind=="lt":   return None if D.val(BS,"长期借款",p) is None and D.val(BS,"应付债券",p) is None else round(g("长期借款")+g("应付债券"),4)
        if kind=="eqp":  return round(g("资产总计")-g("负债合计")-g("少数股东权益"),4)
        if kind=="te":   return round(g("资产总计")-g("负债合计"),4)
    def sheet(title,tab=None):
        w=wb.create_sheet(title)
        if tab: w.sheet_properties.tabColor=tab
        w.column_dimensions["A"].width=34
        for i in range(2,2+NH+NY): w.column_dimensions[CL(i)].width=13
        w.cell(1,1,f"{M['name']} {M['code']} — {title[2:]}（亿元，CAS）").font=Font(bold=True,size=13,color=NAVY)
        w.cell(2,1,f"{HC[0]}:{HC[-1]} = 历史实际（斜体静态）　｜　{CC[0]}:{CC[-1]} = 公式预测　｜　⚠ 预测以 {HL[len(PR['annual'])-1]}（{BASE}列）为基数").font=Font(size=9,italic=True,color="C00000")
        w.cell(4,1,title[2:]).font=F_HDR
        for c in range(1,2+NH+NY): w.cell(4,c).fill=P_N
        w.cell(5,1,"科目（亿元）").font=F_COL; w.cell(5,1).fill=P_B
        for i,y in enumerate(HL+YE):
            cc=w.cell(5,2+i,y); cc.font=F_COL; cc.alignment=Alignment(horizontal="center")
            cc.fill=P_G if i<NH else P_B
        w.freeze_panes="B6"; return w
    def emit(w,row,label,hist,fx,fmt=NUM,bold=False,note=None,link=None,fill=None):
        c0=w.cell(row,1,label); c0.font=Font(bold=bold,size=10); c0.border=BX
        if note: c0.comment=Comment(note,"Template")
        for i in range(NH):
            cc=w.cell(row,2+i,hist[i] if hist else None); cc.number_format=fmt; cc.font=F_H
        if link is not None:
            cc=w.cell(row,1+len(PR["annual"]),link); cc.font=F_LNK; cc.number_format=fmt
        for i,c in enumerate(CC):
            cc=w.cell(row,2+NH+i,fx(c,i)); cc.number_format=fmt
            cc.font=Font(bold=True,size=10) if bold else F_FX
            if fill: cc.fill=fill
        return row+1

    # ---------- 利润表 ----------
    wi=sheet("2_利润表","2E75B6")
    RV,RG,RC,RGP,RGM,RTS,RSE,RAD,RRD,ROI,RII,RFIN,ROP,RPBT,RTAX,RNI,RMI,RNIP,REPS,RROE,RPE,REBIT,RLP,RBP,RLE,RBE = range(6,32)
    NOL={k:f"{A}!$B${GR[k]}" for k in (nol.OPENING,nol.CAP,nol.YEARS)}
    def losses(have,base,profit,what):
        """两行：年初可抵扣亏损、计税利润。`what`：按哪个利润算。"""
        at=lambda row:lambda k:f"{CC[k-1]}{row}"
        both=lambda i:nol.cells(i+1,at(profit),at(have),at(base),NOL)
        emit(wi,have,f"（算税用）年初可抵扣亏损 — {what}",[None]*NH,lambda c,i:"="+both(i)[0],NUM,False,
             "亏损那年不退税，记到这里，以后盈利先抵；过期的不再算")
        emit(wi,base,f"（算税用）计税利润 — {what}",[None]*NH,lambda c,i:"="+both(i)[1],NUM,False,
             "盈利 − 当年抵掉的以前亏损；亏损年份为 0")
    revh=hrow(IS,"营业总收入")
    if all(x is None for x in revh): revh=hrow(IS,"营业收入")
    IT=R.get("IT") or {}
    emit(wi,RV,"营业总收入",revh,lambda c,i:f"={pc(c)}{RV}*(1+{A}!$E${G_ROW+i})",NUM,True,
         "预测 = 上年营收 ×(1+生效营收增速)；首个预测列以最近年报为基数，跳过中期报告列",f"={A}!B{OR_['基期营业总收入']}")
    na=len(PR["annual"])
    # 中期报告列不计算同比：半年报 ÷ 上年全年 是无意义的比较
    gh=[None]+[round(revh[i]/revh[i-1]-1,6) if i<na and revh[i] and revh[i-1] else None for i in range(1,NH)]
    emit(wi,RG,"  营收增速",gh,lambda c,i:f"={c}{RV}/{pc(c)}{RV}-1",PCT)
    emit(wi,RC,"营业成本",hrow(IS,"营业成本"),lambda c,i:f"={c}{RV}*(1-{A}!$E${M_ROW+i})")
    cg=hrow(IS,"营业成本")
    emit(wi,RGP,"毛利",[round(revh[i]-cg[i],4) if revh[i] is not None and cg[i] is not None else None for i in range(NH)],
         lambda c,i:f"={c}{RV}-{c}{RC}",NUM,True)
    emit(wi,RGM,"  毛利率",[round(1-cg[i]/revh[i],6) if revh[i] and cg[i] is not None else None for i in range(NH)],
         lambda c,i:f"={c}{RGP}/{c}{RV}",PCT)
    for row,lbl,item,key in [(RTS,"税金及附加","营业税金及附加","税金及附加率"),(RSE,"销售费用","销售费用","销售费用率"),
        (RAD,"管理费用","管理费用","管理费用率"),(RRD,"研发费用","研发费用","研发费用率"),
        (ROI,"其他收益","其他收益","其他收益 / 营收"),(RII,"投资收益","投资收益","投资收益 / 营收")]:
        if key in R["OPEX_ROW"]:      # 费用率逐年判断（2026-11-16）
            emit(wi,row,lbl,hrow(IS,item),lambda c,i,k=key:f"={c}{RV}*{A}!$E${R['OPEX_ROW'][k]+i}")
        else:
            emit(wi,row,lbl,hrow(IS,item),lambda c,i,k=key:f"={c}{RV}*{A}!$B${GR[k]}")
    emit(wi,RFIN,"财务费用",hrow(IS,"财务费用"),
         lambda c,i:f"=({B_}!{pc(c)}18+{B_}!{pc(c)}21+{B_}!{pc(c)}22)*{A}!$B${GR['有息负债利率']}-{B_}!{pc(c)}6*{A}!$B${GR['现金收益率']}",
         NUM,False,"期初有息负债×利率 − 期初现金×收益率（用期初值，避免循环引用）")
    emit(wi,ROP,"营业利润",hrow(IS,"营业利润"),
         lambda c,i:(f"={c}{RGP}-{c}{RTS}-{c}{RSE}-{c}{RAD}-{c}{RRD}+{c}{ROI}"
                     f"+{c}{RV}*{A}!$B${GR['其他经营损益 / 营收']}-{c}{RFIN}"),NUM,True,
         "已剔除投资收益（长期股权投资按非经营资产单独加回，避免重复计价）；已计入其他经营损益（减值等）")
    emit(wi,RPBT,"利润总额",hrow(IS,"利润总额"),lambda c,i:f"={c}{ROP}",NUM,True)
    emit(wi,RTAX,"所得税费用",hrow(IS,"所得税费用"),lambda c,i:f"={c}{RBP}*{A}!$E${R['TX_ROW']+i}",NUM,False,
         "计税利润（见本页最下方）× 当年税率")
    emit(wi,RNI,"净利润",hrow(IS,"净利润"),lambda c,i:f"={c}{RPBT}-{c}{RTAX}",NUM,True)
    emit(wi,RMI,"  少数股东损益",hrow(IS,"少数股东损益"),lambda c,i:f"={c}{RNI}*{A}!$B${GR['少数股东损益占比']}")
    emit(wi,RNIP,"归属于母公司股东净利润",hrow(IS,"归属于母公司所有者的净利润"),lambda c,i:f"={c}{RNI}-{c}{RMI}",NUM,True)
    nip=hrow(IS,"归属于母公司所有者的净利润"); sh=M["shares"]
    emit(wi,REPS,"EPS（元/股）",[round(x/sh,4) if x is not None and sh==sh else None for x in nip],
         lambda c,i:f"={c}{RNIP}/({A}!$B${OR_['总股本（亿股）']}+{_fin_shares(i)}-{K}!{c}32)",CNY,True,
         "历史 EPS 按现有总股本折算；预测期自增发到账年份起按摊薄后股本计算")
    emit(wi,RROE,"ROE（归母，平均净资产）",[None]*NH,lambda c,i:f"={c}{RNIP}/AVERAGE({B_}!{pc(c)}25,{B_}!{c}25)",PCT)
    emit(wi,RPE,"对应 PE（现价）",[None]*NH,lambda c,i:f"={A}!$B${OR_['现价（元）']}/{c}{REPS}",MX)
    oph=hrow(IS,"营业利润"); fnh=hrow(IS,"财务费用")
    emit(wi,REBIT,"EBIT（营业利润+财务费用）",
         [round((oph[i] or 0)+(fnh[i] or 0),4) if oph[i] is not None else None for i in range(NH)],
         lambda c,i:f"={c}{ROP}+{c}{RFIN}",NUM,True,"DCF 用")
    losses(RLP,RBP,RPBT,"按利润总额")
    losses(RLE,RBE,REBIT,"按 EBIT，FCFF 用")

    # ---------- 资产负债表（行号固定 6..31）----------
    wbs=sheet("3_资产负债表","2E75B6")
    def wc(lbl,i):
        """第 i+1 年的周转天数或占比：从基期实际值起，五年线性走到目标值。"""
        return _wc_expr(f"{A}!$B${GR[WC_BASE[lbl][0]]}",f"{A}!$B${GR[lbl]}",i+1)
    def eb(row,label,hk,fx,fmt=NUM,bold=False,note=None,link=None,der=None,fill=None):
        hist=[bs_der(der,p) for p in HP] if der else (hrow(BS,hk) if hk else [None]*NH)
        emit(wbs,row,label,hist,fx,fmt,bold,note,link,fill)
    eb(6,"货币资金","货币资金",lambda c,i:f"={K}!{c}23",NUM,False,"模型 plug = 现金流量表期末现金",f"={A}!B{OR_['货币资金']}")
    eb(7,"交易性金融资产","交易性金融资产",lambda c,i:f"={pc(c)}7",NUM,False,None,f"={A}!B{OR_['交易性金融资产']}")
    eb(8,"应收票据及应收账款","应收票据及应收账款",lambda c,i:f"={P}!{c}{RV}*{wc('应收周转天数 DSO',i)}/365",NUM,False,None,f"={A}!B{OR_['应收票据及应收账款']}")
    eb(9,"存货","存货",lambda c,i:f"={P}!{c}{RC}*{wc('存货周转天数 DIO',i)}/365",NUM,False,None,f"={A}!B{OR_['存货']}")
    eb(10,"其他流动资产",None,lambda c,i:f"={P}!{c}{RV}*{wc('其他流动资产 / 营收',i)}",NUM,False,None,f"={A}!B{OR_['其他流动资产']}","oca")
    eb(11,"流动资产合计","流动资产合计",lambda c,i:f"=SUM({c}6:{c}10)",NUM,True)
    eb(12,"固定资产净额","固定资产净额",
       lambda c,i:(f"={pc(c)}12-{K}!{c}14*(1-{A}!$B${GR['资本开支投向无形/长期待摊的比重']})"
                   f"-{K}!{c}29-{K}!{c}33*{A}!$B${GR['非现金减值减记中固定资产占比']}"),NUM,False,
       "期初 + 资本开支中的非无形部分(CF为负故相减) − 折旧 − 非现金减值（减值加回现金的同时必须减记资产，否则表不平）",
       f"={A}!B{OR_['固定资产净额']}")
    eb(13,"在建工程","在建工程合计",lambda c,i:f"={pc(c)}13",NUM,False,None,f"={A}!B{OR_['在建工程']}")
    eb(14,"其他非流动资产",None,
       lambda c,i:(f"={pc(c)}14-{K}!{c}14*{A}!$B${GR['资本开支投向无形/长期待摊的比重']}-{K}!{c}30"
                   f"-{K}!{c}33*(1-{A}!$B${GR['非现金减值减记中固定资产占比']})"),NUM,False,
       "期初 + 资本开支中的无形部分(CF为负故相减) − 摊销（A股表内无单列无形资产行，在此消化）",
       f"={A}!B{OR_['其他非流动资产']}","onca")
    eb(15,"非流动资产合计","非流动资产合计",lambda c,i:f"=SUM({c}12:{c}14)",NUM,True)
    eb(16,"资产总计","资产总计",lambda c,i:f"={c}11+{c}15",NUM,True)
    wbs.cell(17,1,"负债与所有者权益").font=F_HDR
    for c in range(1,2+NH+NY): wbs.cell(17,c).fill=P_N
    eb(18,"短期借款","短期借款",lambda c,i:f"={pc(c)}18+{K}!{c}18+{K}!{c}27",NUM,False,"期初 + 循环贷净变动 + 募资偿还",f"={A}!B{OR_['短期借款']}")
    eb(19,"应付票据及应付账款","应付票据及应付账款",lambda c,i:f"={P}!{c}{RC}*{wc('应付周转天数 DPO',i)}/365",NUM,False,None,f"={A}!B{OR_['应付票据及应付账款']}")
    eb(20,"其他流动负债",None,lambda c,i:f"={P}!{c}{RV}*{wc('其他流动负债 / 营收',i)}",NUM,False,None,f"={A}!B{OR_['其他流动负债']}","ocl")
    eb(21,"一年内到期非流动负债","一年内到期的非流动负债",lambda c,i:f"={pc(c)}21",NUM,False,None,f"={A}!B{OR_['一年内到期非流动负债']}")
    eb(22,LT_LBL,None,lambda c,i:f"={pc(c)}22+{K}!{c}28",NUM,False,"期初 + 募资偿还（无自动摊还计划）",f"={A}!B{OR_[LT_LBL]}","lt")
    eb(23,"其他非流动负债",None,lambda c,i:f"={pc(c)}23",NUM,False,None,f"={A}!B{OR_['其他非流动负债']}","oncl")
    eb(24,"负债合计","负债合计",lambda c,i:f"=SUM({c}18:{c}23)",NUM,True)
    eb(25,"归属于母公司股东权益",None,lambda c,i:f"={pc(c)}25+{P}!{c}{RNIP}+{K}!{c}16+{K}!{c}26+{K}!{c}31",NUM,False,"期初 + 归母净利 + 分红(CF为负) + 增发募资净额 + 回购(负)",f"={A}!B{OR_['归母权益']}","eqp")
    eb(26,"少数股东权益","少数股东权益",lambda c,i:f"={pc(c)}26+{P}!{c}{RMI}+{K}!{c}17",NUM,False,None,f"={A}!B{OR_['少数股东权益']}")
    eb(27,"所有者权益合计",None,lambda c,i:f"={c}25+{c}26",NUM,True,None,None,"te")
    eb(28,"负债和股东权益总计",None,lambda c,i:f"={c}24+{c}27",NUM,True)
    eb(29,"★ 平衡校验 = 资产 −（负债+权益）",None,lambda c,i:f"={c}16-{c}28",Z,True,"必须为 0",None,None,P_O)
    eb(30,"净负债（有息负债−现金−交易性金融资产）",None,lambda c,i:f"={c}18+{c}21+{c}22-{c}6-{c}7")
    # 历史列此前为空 → 比率页历史 ROIC 实为 EBIT(1−t)/固定资产（2026-11-24 研发资本化时补上）。
    # **历史列写本列公式，不写静态原始值**：基期列的应收/存货/其他流动资产链接的是剔除财务公司金融资产后的
    # 期初值，静态原始值（含拆出资金等）会让基期 IC 与首个预测年断崖（茅台实算 1825 → 1058 亿）
    emit(wbs,31,"营运资本 NWC",[None]*NH,lambda c,i:f"={c}8+{c}9+{c}10-{c}19-{c}20",NUM,False,
         "应收+存货+其他流动资产 − 应付 − 其他流动负债")
    # ---- 备查行（不进资产总计，不影响平衡）：研发资本化与投入资本（spec 2026-11-24）----
    _BC=CL(1+len(PR["annual"]))                     # 基期（最近年报）列
    _SW=f"{A}!$B${DR['研发资本化开关（1=开 0=关）']}"; _LF=f"{A}!$B${DR['研发摊销年限（年）']}"
    _NI=f"{A}!$B${DR['基期非无形部分（长投、商誉等，预测期不变）']}"
    _RDC=cal.get("rdcap")
    # 历史年报列：按「截至该年的研发历史」资本化的静态值（终审 I1）；中期列留空
    _BP=(_RDC or {}).get("by_period") or {}
    emit(wbs,32,"〔备查〕研发摊销",[(_BP.get(p) or {}).get("amort") for p in HP],lambda c,i:f"={pc(c)}33/{_LF}",NUM,False,
         "上期研发资本 ÷ 摊销年限（直线法近似逐年归集口径）。历史列为按校准年限算的静态值",(round(_RDC["amort"],6) if _RDC else 0))
    emit(wbs,33,"〔备查〕研发资本（Damodaran）",[(_BP.get(p) or {}).get("asset") for p in HP],
         lambda c,i:f"={pc(c)}33+{P}!{c}{RRD}-{c}32",NUM,False,
         "期初 + 本期研发费用 − 本期摊销（基期值由「1_假设」的期初研发资本给定；历史列为按校准年限、"
         "截至该年的研发历史资本化的静态值，改年限不随之重算）",
         f"={A}!B{DR['期初研发资本']}")
    _ih=([round((H(BS,'无形资产',p) or 0)+(H(BS,'开发支出',p) or 0),4) for p in HP] if _RDC else [0]*NH)
    emit(wbs,34,"〔备查〕无形资产与开发支出",_ih,
         (lambda c,i:f"=MAX(0,{c}14-{_NI})") if _RDC else (lambda c,i:0),NUM,False,
         "公司自行资本化的研发在这里。预测期 = MAX(0, 其他非流动资产 − 基期非无形部分)",
         (f"=MAX(0,{_BC}14-{_NI})" if _RDC else 0))
    emit(wbs,35,"〔备查〕投入资本 IC（报表口径）",[None]*NH,lambda c,i:f"={c}31+{c}12+{c}34",NUM,True,
         "营运资本 + 固定资产净额 + 无形资产与开发支出（在建工程、长投、商誉不计）")
    for _i in range(NH):                            # 历史列（含基期、中期列）也写本列公式
        _c=CL(2+_i)
        for _rw,_fx in ((31,f"={_c}8+{_c}9+{_c}10-{_c}19-{_c}20"),(35,f"={_c}31+{_c}12+{_c}34")):
            _cc=wbs[f"{_c}{_rw}"]; _cc.value=_fx; _cc.number_format=NUM
    emit(wbs,36,"〔备查〕投入资本 IC（含研发资本）",[None]*NH,lambda c,i:f"={c}35+{c}33",NUM,True,None,
         f"={_BC}35+{_BC}33")
    emit(wbs,37,"〔备查〕生效投入资本 IC",[None]*NH,lambda c,i:f"=IF({_SW}=1,{c}36,{c}35)",NUM,True,
         "研发资本化开关决定；供 DCF 终值与比率页使用",f"=IF({_SW}=1,{_BC}36,{_BC}35)")

    # ---------- 现金流量表（行号固定 6..25）----------
    wk=sheet("4_现金流量表","2E75B6")
    wk.cell(3,1,"注：历史列仅填报表已披露科目；营运资本明细变动与循环贷为模型专用行，历史留空。").font=Font(size=9,color="808080")
    MC=f"{A}!$B${GR['最低现金余额（亿）']}"; SW=f"{A}!$B${GR['现金归集阈值（亿）']}"
    def ek(row,label,hist,fx,fmt=NUM,bold=False,note=None,link=None):
        emit(wk,row,label,hist,fx,fmt,bold,note,link)
    ek(6,"净利润",hrow(IS,"净利润"),lambda c,i:f"={P}!{c}{RNI}")
    ek(7,"加：折旧摊销合计",[None]*NH,lambda c,i:f"={c}29+{c}30",NUM,False,"折旧 + 摊销；两者分列于第 29/30 行")
    for row,lbl,r_ in [(8,"减：应收账款增加",8),(9,"减：存货增加",9),(10,"减：其他流动资产增加",10)]:
        ek(row,lbl,[None]*NH,lambda c,i,rr=r_:f"=-({B_}!{c}{rr}-{B_}!{pc(c)}{rr})")
    ek(11,"加：应付账款增加",[None]*NH,lambda c,i:f"={B_}!{c}19-{B_}!{pc(c)}19")
    ek(12,"加：其他流动负债增加",[None]*NH,lambda c,i:f"={B_}!{c}20-{B_}!{pc(c)}20")
    # 减值/公允价值变动/资产处置合计是【非现金】的，却进了营业利润和 EBIT。
    # 不加回等于把同一笔成本算两次：一次在当年买资产的资本开支里，一次在减值里。
    ek(33,"加：非现金其他经营损益（减值/公允价值变动等）",[None]*NH,
       lambda c,i:f"=-{P}!{c}{RV}*{A}!$B${GR['其他经营损益 / 营收']}",NUM,False,
       "该科目为负（损失）时此行为正。标准 FCFF 做法：非现金项按全额加回，不做税后折算")
    ek(13,"经营活动现金流量净额",hrow(CF,"经营活动产生的现金流量净额"),
       lambda c,i:f"=SUM({c}6:{c}12)+{c}33",NUM,True)
    cxh=hrow(CF,"购建固定资产、无形资产和其他长期资产所支付的现金")
    ek(14,"购建固定资产（资本开支）",[None if x is None else -x for x in cxh],
       lambda c,i:f"=-{P}!{c}{RV}*{A}!$E${CX_ROW+i}-{_fin_capex(i)}",NUM,False,
       "经营性资本开支（营收×资本开支率）+ 募投项目资本开支（建设期内平摊）")
    ek(15,"投资活动现金流量净额",hrow(CF,"投资活动产生的现金流量净额"),lambda c,i:f"={c}14",NUM,True)
    ek(16,"分配股利 — 归母",[None]*NH,lambda c,i:f"=-{P}!{c}{RNIP}*{A}!$B${GR['归母分红率']}")
    ek(17,"分配股利 — 少数股东",[None]*NH,lambda c,i:f"=-{P}!{c}{RMI}*{A}!$B${GR['少数股东分红率']}")
    # 归集上限必须是【募资偿还之后】的短贷余额（{c}27 为负）——否则同一笔短贷会被
    # 「定向偿还」与「现金归集」重复偿还，短期借款会出现负数。
    ek(18,"循环贷净变动",[None]*NH,lambda c,i:(f"=IF({c}22<{MC},{MC}-{c}22,"
       f"IF(AND({c}22>{MC}+{SW},{B_}!{pc(c)}18+{c}27>0),"
       f"-MIN({B_}!{pc(c)}18+{c}27,{c}22-({MC}+{SW})),0))"),
       NUM,False,"现金低于最低余额则借入；高于阈值且仍有短贷则归还（上限＝募资偿还后的余额）")
    ek(26,"增发募资净额",[None]*NH,lambda c,i:f"={_fin_at(i, f'{A}!$B${FN[_K_NET]}')}",
       NUM,False,"到账年份一次性流入；同时计入归母权益（不走利润表）")
    ek(27,"偿还债务 — 短期借款",[None]*NH,
       lambda c,i:f"=-MIN({_fin_at(i, f'{A}!$B${FN[_K_DBT]}')},{B_}!{pc(c)}18)",
       NUM,False,"以期初短期借款余额封顶")
    ek(28,"偿还债务 — 长期借款",[None]*NH,
       lambda c,i:(f"=-MIN(MAX({_fin_at(i, f'{A}!$B${FN[_K_DBT]}')}-{B_}!{pc(c)}18,0),{B_}!{pc(c)}22)"),
       NUM,False,"短贷不足以覆盖时的剩余部分，以期初长期借款封顶")
    ek(31,"股份回购",[None]*NH,
       lambda c,i:f"=-{P}!{c}{RV}*{A}!$B${FN['年度回购金额 / 营收']}",NUM,False,
       "营收 × 回购率，负数=流出")
    ek(32,"　累计回购股数（亿股）",[None]*NH,
       lambda c,i:(f"={'0' if i==0 else f'{pc(c)}32'}"
                   f"+IF({A}!$B${FN['回购均价（元/股）']}>0,"
                   f"-{c}31/{A}!$B${FN['回购均价（元/股）']},0)"),NUM,False,
       "逐年累加；用于摊薄股数与 EPS，不进入 DCF 的每股计算")
    ek(19,"筹资活动现金流量净额",hrow(CF,"筹资活动产生的现金流量净额"),
       lambda c,i:f"={c}16+{c}17+{c}18+{c}26+{c}27+{c}28+{c}31",NUM,True)
    ek(20,"现金及现金等价物净增加额",hrow(CF,"现金及现金等价物净增加额"),lambda c,i:f"={c}13+{c}15+{c}19",NUM,True)
    ek(21,"期初现金",[None]*NH,lambda c,i:f"={pc(c)}23",NUM,False,None,f"={A}!B{OR_['货币资金']}")
    ek(22,"（辅助）筹资前现金余额",[None]*NH,lambda c,i:f"={c}21+{c}13+{c}15+{c}16+{c}17+{c}26+{c}27+{c}28+{c}31",NUM,False,
       "含募资流入与偿债流出——循环贷应在募资到位【之后】才判断是否触发")
    ek(23,"期末现金",hrow(CF,"期末现金及现金等价物余额"),lambda c,i:f"={c}21+{c}20",NUM,True,None,f"={A}!B{OR_['货币资金']}")
    ocfh=hrow(CF,"经营活动产生的现金流量净额")
    ek(24,"自由现金流 FCF（OCF − 资本开支）",
       [None if ocfh[i] is None or cxh[i] is None else round(ocfh[i]-cxh[i],4) for i in range(NH)],
       lambda c,i:f"={c}13+{c}14",NUM,True)
    ek(29,"　折旧（对固定资产计提）",[None]*NH,
       lambda c,i:f"={B_}!{pc(c)}12*{A}!$B${GR['折旧率（占期初固定资产净额）']}",NUM,False,
       "期初固定资产净额 × 折旧率。只有它减记固定资产")
    ek(30,"　摊销（无形/长期待摊/使用权）",[None]*NH,
       lambda c,i:(f"=MIN({P}!{c}{RV}*{A}!$B${GR['无形摊销 / 营收']},MAX(0,{B_}!{pc(c)}14"
                   f"-({A}!$B${OR_['其他非流动资产']}-{A}!$B${OR_[AMZ_LBL]})))"),NUM,False,
       "营收 × 摊销率，最多摊到可摊销资产摊完为止（长期股权投资、商誉等不摊）。减记「其他非流动资产」")
    ek(25,"FCFF（无杠杆自由现金流）",[None]*NH,
       lambda c,i:f"={P}!{c}{REBIT}-{P}!{c}{RBE}*{A}!$E${R['TX_ROW']+i}+{c}7+{c}14+SUM({c}8:{c}12)+{c}33",NUM,True,
       "EBIT − 计税利润×当年税率 + 折旧摊销 − 资本开支 + 营运资本变动 + 非现金其他经营损益")
    for c in CC: wk[f"{c}22"].font=Font(size=10,color="808080",italic=True)
    cal["_ref"]=dict(RV=RV,RC=RC,RGP=RGP,ROP=ROP,RPBT=RPBT,RTAX=RTAX,
                     RNI=RNI,RMI=RMI,RNIP=RNIP,REPS=REPS,REBIT=REBIT,RRD=RRD,RBE=RBE)
    return _dcf_sheet(wb,cal,path)

def _dcf_sheet(wb, cal, path):
    M,PR,DC,GEN = cal["meta"],cal["periods"],cal["dcf"],cal["gen"]
    R=cal["_rows"]; RF=cal["_ref"]; CC=R["CC"]; NY=R["NY"]
    GR,OR_,DR,FN = R["GR"],R["OR_"],R["DR"],R["FN"]
    A="'1_假设'"; P="'2_利润表'"; B_="'3_资产负债表'"; K="'4_现金流量表'"
    YE=PR["proj"]; DCOL=[CL(2+i) for i in range(NY)]
    w=wb.create_sheet("5_DCF"); w.sheet_properties.tabColor="C00000"
    w.column_dimensions["A"].width=40
    for i in range(2,3+NY): w.column_dimensions[CL(i)].width=14
    w.column_dimensions[CL(3+NY)].width=52
    w.cell(1,1,f"{M['name']} {M['code']} — DCF 估值（全公式）").font=Font(bold=True,size=15,color=NAVY)
    w.cell(2,1,"绿色单元格链接自「1_假设」，改假设本页自动重算").font=Font(size=9,italic=True)
    NOTE=3+NY
    def sec(r,t):
        w.cell(r,1,t).font=F_HDR
        for c in range(1,3+NY): w.cell(r,c).fill=P_N
        return r+1
    def put(r,label,val,fmt=NUM,bold=False,note=None,link=False):
        c0=w.cell(r,1,label); c0.font=Font(bold=bold,size=10); c0.border=BX
        cc=w.cell(r,2,val); cc.font=F_LNK if link else (Font(bold=True,size=10) if bold else F_FX)
        cc.number_format=fmt
        if note: w.cell(r,NOTE,note).font=Font(size=9,color="808080")
        return r+1
    def row(r,label,fx,fmt=NUM,bold=False,note=None):
        c0=w.cell(r,1,label); c0.font=Font(bold=bold,size=10); c0.border=BX
        for i,src in enumerate(CC):
            cc=w.cell(r,2+i,fx(CL(2+i),src,i)); cc.number_format=fmt
            cc.font=Font(bold=True,size=10) if bold else F_FX
        if note: w.cell(r,NOTE,note).font=Font(size=9,color="808080")
        return r+1
    r=4; r=sec(r,"一、折现率 WACC")
    RFr=r; r=put(r,"无风险利率 Rf（中债10Y）",f"={A}!B{DR['无风险利率 Rf（中债10Y）']}",PCT2,False,None,True)
    ERPr=r;r=put(r,"股权风险溢价 ERP",f"={A}!B{DR['股权风险溢价 ERP']}",PCT2,False,None,True)
    BEr=r; r=put(r,"Beta（5年回归 Blume 调整）",f"={A}!B{DR['Beta（5年对上证综指回归+Blume）']}","0.000",False,f"原始 {M['beta_raw']}，样本 {M['beta_n']} 天",True)
    AJr=r; r=put(r,"股权成本人工调整",f"={A}!B{DR['股权成本人工调整']}",PCT2,False,None,True)
    KEr=r; r=put(r,"股权成本 Ke = Rf + β×ERP + 人工调整",f"=B{RFr}+B{BEr}*B{ERPr}+B{AJr}",PCT2,True)
    KDr=r; r=put(r,"债务成本 Kd（税前）",f"={A}!B{DR['债务成本 Kd（税前）']}",PCT2,False,None,True)
    TXr=r; r=put(r,"实际所得税率 t",f"={A}!B{GR['实际所得税率']}",PCT2,False,"只用于明确期债务税盾",True)
    WDr=r; r=put(r,"债务权重 D/(D+E)",f"={A}!B{DR['债务权重 D/(D+E)']}",PCT2,False,None,True)
    WCr=r; r=put(r,"WACC",f"=(1-B{WDr})*B{KEr}+B{WDr}*B{KDr}*(1-B{TXr})",PCT2,True)
    BTr=r; r=put(r,"终值 Beta（向 1 收敛）",f"={A}!B{DR['终值 Beta（向 1 收敛）']}","0.000",False,
                 "成熟公司 Beta 靠近 1；只用于终值 WACC",True)
    TTr=r; r=put(r,"终值所得税率 t_term",f"={A}!B{DR['终值所得税率 t_term']}",PCT2,False,"永续期不应假设税收优惠永存",True)
    WTr=r; r=put(r,"终值 WACC（终值 Beta）",f"=(1-B{WDr})*(B{RFr}+B{BTr}*B{ERPr}+B{AJr})+B{WDr}*B{KDr}*(1-B{TTr})",PCT2,True,
                 "终值的分母与 ROIC 收敛基准用它；过渡期折现率从上方 WACC 线性走到这里")
    GTr=r; r=put(r,"永续增长率 g",f"={A}!B{DR['永续增长率 g']}",PCT2,False,None,True)
    MYr=r; r=put(r,"期中折现开关（1=期中 0=期末）",f"={A}!B{DR['期中折现开关（1=是 0=否）']}","0",False,"现金流全年均匀发生时取 1",True)
    r+=1
    r=sec(r,"二、自由现金流 FCFF 与现值")
    w.cell(r,1,"科目（亿元）").font=F_COL; w.cell(r,1).fill=P_B
    for i,y in enumerate(YE):
        cc=w.cell(r,2+i,y); cc.font=F_COL; cc.fill=P_B; cc.alignment=Alignment(horizontal="center")
    r+=1
    Er=r;  r=row(r,"EBIT",lambda c,s,i:f"={P}!{s}{RF['REBIT']}")
    TYr=r; r=row(r,"当年税率",lambda c,s,i:f"={A}!$E${R['TX_ROW']+i}",PCT2,False,
                 "第 1–5 年为实际税率，过渡期线性走到终值税率")
    BPr=r; r=row(r,"计税利润",lambda c,s,i:f"={P}!{s}{RF['RBE']}",NUM,False,
                 "亏损年份为 0（不退税）；以前的亏损先抵再交税，见 2_利润表最下方")
    EAr=r; r=row(r,"EBIT − 所得税",lambda c,s,i:f"={c}{Er}-{c}{BPr}*{c}{TYr}")
    DPr=r; r=row(r,"加：折旧摊销",lambda c,s,i:f"={K}!{s}7")
    CXr=r; r=row(r,"减：资本开支",lambda c,s,i:f"={K}!{s}14")
    WKr=r; r=row(r,"营运资本变动（现金影响）",lambda c,s,i:f"=SUM({K}!{s}8:{s}12)")
    NCr=r; r=row(r,"加：非现金其他经营损益",lambda c,s,i:f"={K}!{s}33",NUM,False,
                 "减值/公允价值变动/资产处置：已在 EBIT 中扣除，但不耗现金，按全额加回")
    FFr=r; r=row(r,"FCFF",lambda c,s,i:f"={c}{EAr}+{c}{DPr}+{c}{CXr}+{c}{WKr}+{c}{NCr}",NUM,True)
    NJ=R["NJ"]
    def rate(i):       # 第 1–5 年用 WACC，过渡期线性走到终值 WACC（与税率、各判断项同一条线）
        return f"$B${WCr}" if i<NJ else f"$B${WCr}+($B${WTr}-$B${WCr})*{i+1-NJ}/{NY-NJ}"
    WYr=r; r=row(r,"当年折现率",lambda c,s,i:f"={rate(i)}",PCT2,False,
                 "第 1–5 年用 WACC，过渡期线性走到终值 WACC：风险随公司成熟逐步变化，不在终值那一年突然跳")
    CEr=r; r=row(r,"年末累计折现系数",lambda c,s,i:f"=(1+{c}{WYr})"+(f"*{CL(1+i)}{r}" if i else ""),"0.0000")
    DFr=r; r=row(r,"折现因子（含期中折现开关）",lambda c,s,i:f"=(1+{c}{WYr})^(0.5*$B${MYr})/{c}{CEr}","0.0000",False,
                 "期中折现：当年现金流平均在年中收到")
    PVr=r; r=row(r,"FCFF 现值",lambda c,s,i:f"={c}{FFr}*{c}{DFr}",NUM,True)
    r+=1
    r=sec(r,"三、终值（Damodaran 一致性：稳态再投资率 = g / ROIC）")
    TEr=r; r=put(r,f"{YE[-1]} 正常化 EBIT（加回非现金损益）",
                 f"={CL(1+NY)}{Er}+{CL(1+NY)}{NCr}",NUM,False,
                 "终值年 EBIT 里同样含非现金减值。明确期加回而终值不加回 = 自相矛盾，"
                 "故终值 ROIC 与终值 FCFF 均使用正常化口径")
    TNr=r; r=put(r,f"{YE[-1]} 营运资本 NWC",f"={B_}!{CC[-1]}31")
    TPr=r; r=put(r,f"{YE[-1]} 固定资产净额",f"={B_}!{CC[-1]}12")
    _SWd=f"{A}!$B${DR['研发资本化开关（1=开 0=关）']}"
    TIr=r; r=put(r,f"{YE[-1]} 无形资产与开发支出",f"={B_}!{CC[-1]}34")
    ICRr=r; r=put(r,"报表口径投入资本 = NWC + 固定资产 + 无形资产与开发支出",f"=B{TNr}+B{TPr}+B{TIr}",NUM,True)
    TRDr=r; r=put(r,f"{YE[-1]} 研发资本（Damodaran）",f"={B_}!{CC[-1]}33",NUM,False,
                  "报表外调整项：不进资产总计，只用于投入资本与 ROIC")
    ICr=r; r=put(r,"投入资本 IC（生效）",f"=IF({_SWd}=1,B{ICRr}+B{TRDr},B{ICRr})",NUM,True,
                 "研发资本化开关打开时 = 报表口径 + 研发资本")
    NAr=r; r=put(r,"调整后 NOPAT = EBIT×(1−t_term) + 研发 − 研发摊销",
                 f"=B{TEr}*(1-B{TTr})+IF({_SWd}=1,{P}!{CC[-1]}{RF['RRD']}-{B_}!{CC[-1]}32,0)",NUM,False,
                 "Damodaran：研发全额抵扣，税盾保留，故不是 (EBIT+研发−摊销)×(1−t)。终值 FCFF 仍按报表口径（资本化不改现金流）")
    RBr=r; r=put(r,"终值 ROIC（计算值）= 调整后 NOPAT / IC",f"=B{NAr}/B{ICr}",PCT2,False,"把末年超额回报直接永续化")
    RCr=r; r=put(r,"终值 ROIC（收敛口径）",f"=B{WTr}+{A}!$B${DR['终值 ROIC 收敛溢价（模式2 用）']}",PCT2,False,
                 "竞争终将侵蚀超额回报：终值 ROIC = 终值 WACC + 溢价")
    ROr=r; r=put(r,"终值 ROIC（生效）",
                 f"=IF({A}!$B${DR['终值 ROIC 处理（1=沿用末年 2=收敛至 WACC+溢价）']}=2,B{RCr},B{RBr})",PCT2,True,
                 "必须可持续，否则终值不成立")
    RRr=r; r=put(r,"稳态再投资率 RR = g / ROIC",f"=B{GTr}/B{ROr}",PCT2,True,"Damodaran：g = RR × ROIC，三者不可自由设定")
    TFr=r; r=put(r,"终值 FCFF = EBIT(1+g)(1−t_term)(1−RR)",f"=B{TEr}*(1+B{GTr})*(1-B{TTr})*(1-B{RRr})",NUM,True)
    TVr=r; r=put(r,"终值 TV = FCFF终 /(终值 WACC − g)",f"=B{TFr}/(B{WTr}-B{GTr})",NUM,True)
    PTr=r; r=put(r,"终值现值 PV(TV)",f"=B{TVr}*{CL(1+NY)}{DFr}",NUM,True,"与末年现金流用同一个折现因子")
    r+=1
    r=sec(r,"四、企业价值 → 每股内在价值")
    S1=r; r=put(r,"明确期 FCFF 现值合计",f"=SUM(B{PVr}:{CL(1+NY)}{PVr})")
    S2=r; r=put(r,"终值现值",f"=B{PTr}")
    EV0=r;r=put(r,f"企业价值 EV（{PR['annual'][-1][:4]}-12-31 基准）",f"=B{S1}+B{S2}",NUM,True)
    RLr=r;r=put(r,"估值基准日滚动年数",f"={A}!B{DR['估值基准日滚动年数']}","0.000",False,"折现回基期年末后需滚回评估日",True)
    RQr=r;r=put(r,"年末到季报日（年）",f"={A}!B{OR_['年末到季报日（年）']}","0.000",False,"最近一期季报的日期；下面的净负债取自这一期",True)
    EVr=r;r=put(r,"企业价值 EV（滚动至评估日）",
                f"=B{EV0}*(1+B{WCr})^B{RLr}-B{FFr}*B{RQr}*(1+B{WCr})^(B{RLr}-B{RQr}/2)",NUM,True,
                "扣掉年末到季报日已经收到的自由现金流：这部分已在季报的现金和债务里")
    NDr=r;r=put(r,"减：净负债（最近一期季报）",f"={A}!B{OR_['桥：有息负债']}-{A}!B{OR_['桥：现金与金融资产']}",NUM,False,
                "有息负债 − 货币资金 − 交易性金融资产（含财务公司净额）")
    NOr=r;r=put(r,"加：非经营资产",f"={A}!B{DR['非经营资产（加回）']}",NUM,False,"长期股权投资、投资性房地产、其他非流动金融资产、其他权益工具投资",True)
    # 净负债按【基期】计量 → 未来募资的现金对 EV 不可见，必须在桥里单列，否则股本增加而权益不变 = 假稀释。
    FNr=r;r=put(r,"加：增发募资净额（现值）",
                f"={A}!B{FN['募资净额（亿元）']}/(1+B{WCr})^{A}!B{FN['桥接折现年数（0=视同已完成）']}",NUM,False,
                "募投若投向资本开支，该笔开支已在上方 FCFF 中扣减 —— 一进一出，无重复计价",True)
    GXr=r;r=put(r,"归属全体股东权益价值",f"=B{EVr}-B{NDr}+B{NOr}+B{FNr}",NUM,True)
    MMr=r;r=put(r,"少数股东扣除方式",f"={A}!B{DR['少数股东扣除方式（1=账面 2=价值）']}","0",False,"1=账面 2=按利润占比价值",True)
    MSr=r;r=put(r,"少数股东利润占比",f"={A}!B{DR['少数股东利润占比']}",PCT2,False,None,True)
    MIr=r;r=put(r,"减：少数股东权益",f"=IF(B{MMr}=1,{A}!B{OR_['桥：少数股东权益']},B{GXr}*B{MSr})",NUM,False,"账面法低估其价值份额")
    EQr=r;r=put(r,"归母股权价值",f"=B{GXr}-B{MIr}",NUM,True)
    SHr=r;r=put(r,"总股本（亿股，含增发）",
                f"={A}!B{OR_['总股本（亿股）']}+{A}!B{FN['增发股数（亿股）']}",NUM,False,
                "增发股数为 0 时等于现有股本")
    PSr=r;r=put(r,"每股内在价值",f"=B{EQr}/B{SHr}",CNY,True)
    PRr=r;r=put(r,"现价",f"={A}!B{OR_['现价（元）']}",CNY)
    UPr=r;r=put(r,"上行 / 下行空间",f"=B{PSr}/B{PRr}-1",PCT,True)
    TWr=r;r=put(r,"终值占 EV 比重",f"=B{S2}/B{EV0}",PCT,False,"超过 75% 说明估值高度依赖终值假设")
    r+=1
    r=sec(r,"五、反向 DCF：现价隐含什么")
    IEr=r;r=put(r,"现价隐含归母股权价值",f"=B{PRr}*B{SHr}",NUM,True)
    IGr=r;r=put(r,"现价隐含全体股东权益价值",f"=IF(B{MMr}=1,B{IEr}+{A}!B{OR_['桥：少数股东权益']},B{IEr}/(1-B{MSr}))")
    IVr=r;r=put(r,"现价隐含 EV（评估日）",f"=B{IGr}+B{NDr}-B{NOr}-B{FNr}",NUM,True)
    IZr=r;r=put(r,"现价隐含 EV（折回基期年末）",f"=(B{IVr}+B{FFr}*B{RQr}*(1+B{WCr})^(B{RLr}-B{RQr}/2))/(1+B{WCr})^B{RLr}")
    ITr=r;r=put(r,"现价隐含终值现值",f"=B{IZr}-B{S1}")
    IMr=r;r=put(r,"现价隐含终值 TV",f"=B{ITr}/{CL(1+NY)}{DFr}")
    IXr=r;r=put(r,"现价隐含 终值FCFF 倍数",f"=B{IMr}/B{TFr}",MX,True)
    TMr=r;r=put(r,"模型理论倍数 = 1/(终值 WACC − g)",f"=1/(B{WTr}-B{GTr})",MX,False,"与终值公式同一折现率，否则 Beta 不为 1 时倍数差异里混进折现率之差")
    r=put(r,"倍数差异（隐含 ÷ 理论）",f"=B{IXr}/B{TMr}",MX,True,"倍数 >1 表示现价隐含的终值远高于模型")
    r+=1
    # 各 WACC 档的折现因子：整条折现率路径平移。敏感性表与「6_敏感性引擎」共用
    w.cell(r,1,"〔辅助〕WACC 平移后的折现因子").font=Font(bold=True,size=10,color="808080"); r+=1
    DFO={}
    for off in WACC_OFFS:
        ce=r; r=row(r,f"〔辅助〕{off:+.0%} 年末累计折现系数",
                    lambda c,s,i:f"=(1+{c}{WYr}+{off})"+(f"*{CL(1+i)}{r}" if i else ""),"0.0000")
        DFO[off]=r; r=row(r,f"〔辅助〕{off:+.0%} 折现因子",lambda c,s,i:f"=(1+{c}{WYr}+{off})^(0.5*$B${MYr})/{c}{ce}","0.0000")
    r+=1
    r=sec(r,"六、敏感性：每股内在价值（行 = WACC，列 = 永续增长率 g；本表只变终值 g，过渡期增速按基准 g ——"
            "过渡期跟着 g 变的完整重算见引擎各表）")
    SHROW=r
    w.cell(r,1,"WACC \\ g").font=F_COL; w.cell(r,1).fill=P_B
    for i,off in enumerate((-.01,-.005,0.0,.005,.01)):      # 等距，中间档 = 生效 g（公式引用；g 随国债利率变，不能写死）
        cc=w.cell(r,2+i,f"=$B${GTr}+{off}"); cc.font=F_COL; cc.fill=P_B; cc.number_format=PCT2
    r+=1
    for off in WACC_OFFS:     # 等距，且中间档 = 生效 WACC（公式引用，非硬编码）
        cc=w.cell(r,1,f"=$B${WCr}+{off}"); cc.font=F_COL; cc.fill=P_G; cc.number_format=PCT2
        for i in range(5):
            col=CL(2+i)
            pv="+".join(f"${CL(2+t)}${FFr}*${CL(2+t)}${DFO[off]}" for t in range(NY))
            wt=f"($A{r}+$B${WTr}-$B${WCr})"             # 终值 WACC 与 WACC 一起平移
            roic=(f"IF({A}!$B${DR['终值 ROIC 处理（1=沿用末年 2=收敛至 WACC+溢价）']}=2,"
                  f"{wt}+{A}!$B${DR['终值 ROIC 收敛溢价（模式2 用）']},($B${NAr}/$B${ICr}))")   # 调整后 NOPAT / 生效 IC，与终值节同口径
            tf=(f"$B${TEr}*(1+{col}${SHROW})*(1-$B${TTr})"
                f"*(1-{col}${SHROW}/({roic}))")
            tvpv=f"({tf})/({wt}-{col}${SHROW})*${CL(1+NY)}${DFO[off]}"
            ev=(f"(({pv})+{tvpv})*(1+$A{r})^$B${RLr}"
                f"-$B${FFr}*$B${RQr}*(1+$A{r})^($B${RLr}-$B${RQr}/2)")
            gx=f"({ev}-$B${NDr}+$B${NOr}+$B${FNr})"
            eq=f"{gx}*(1-IF($B${MMr}=1,0,$B${MSr}))-IF($B${MMr}=1,{A}!$B${OR_['桥：少数股东权益']},0)"
            f=f"=({eq})/$B${SHr}"
            cc=w.cell(r,2+i,f); cc.font=F_FX; cc.number_format=CNY
        r+=1
    r+=1
    _engine(wb, cal, dict(WC=WCr,WT=WTr,GT=GTr,MY=MYr,TT=TTr,RL=RLr,RQ=RQr,ND=NDr,NO=NOr,MM=MMr,MS=MSr,SH=SHr,DFO=DFO,
                          FN=FNr,PS=PSr,PR=PRr,EV0=EV0,SHROW=SHROW,GSTART=r))
    _ratios(wb, cal, dict(WC=WCr,TX=TXr))      # 比率页各年用公司实际税率，终值税率只管永续期
    d,z,z3="'5_DCF'!",CL(1+NY),CC[-1]
    IT=R["IT"]
    import checks_sheet
    span=lambda q: f"SUM({d}B{q}:{z}{q})"
    checks_sheet.fill(wb["1_假设"],R["CHK"],cal,dict(
        ps=f"{d}B{PSr}",price=f"{d}B{PRr}",up=f"{d}B{UPr}",
        lo=f"{d}D{SHROW+1+WACC_OFFS.index(0.01)}",hi=f"{d}D{SHROW+1+WACC_OFFS.index(-0.01)}",
        g=f"{d}B{GTr}",rf=f"{d}B{RFr}",rr=f"{d}B{RRr}",tv=f"{d}B{TVr}",tw=f"{d}B{TWr}",
        nopat_t=f"({d}B{TEr}*(1-{d}B{TTr}))",nopat_n=f"{d}{z}{EAr}",netinv_n=f"(-{d}{z}{CXr}-{d}{z}{DPr}-{d}{z}{WKr})",
        cx_sum=f"(-{span(CXr)})",da_sum=span(DPr),
        rev0=f"{P}!{R['BASE']}{RF['RV']}",rev5=f"{P}!{CC[4]}{RF['RV']}",rev_n=f"{P}!{z3}{RF['RV']}",
        cap0=f"{B_}!{R['BASE']}12", cap_n=f"{B_}!{z3}12",
        pub=(f'IF({A}!B{IT["锚定开关（1=锚定 0=按增速外推）"]}=1,{A}!B{IT["rev"]}/{A}!B{IT["fy_rev"]},"{checks_sheet.NA}")'
             if IT.get("fy_rev") and "rev" in IT else None)),False,CNY)
    wb.save(path)
    return dict(path=path, dcf_rows=dict(FF=FFr,PS=PSr,UP=UPr,TF=TFr,RO=ROr,RR=RRr,IC=ICr,
                TE=TEr,TN=TNr,S1=S1,S2=S2,EV0=EV0,EV=EVr,ND=NDr,NO=NOr,GX=GXr,MI=MIr,EQ=EQr,
                SH=SHr,WC=WCr,GT=GTr,MY=MYr,RL=RLr,TT=TTr,MM=MMr,MS=MSr,TW=TWr,IX=IXr,TM=TMr,FN=FNr))


# ============================================================
# 敏感性引擎：每个格子 = 一次完整的 5 年 FCFF 重算
# 可行的前提：FCFF = EBIT(1−t)+折旧−资本开支+ΔNWC，而 EBIT = 营业利润+财务费用，
# 财务费用被抵消 → FCFF 不依赖现金/循环贷 plug，可在单行内闭合计算。
# ============================================================
def _engine(wb, cal, D_):
    M,PR,GEN,DC = cal["meta"],cal["periods"],cal["gen"],cal["dcf"]
    R=cal["_rows"]; GR,OR_,DR,FN = R["GR"],R["OR_"],R["DR"],R["FN"]
    NY=R["NY"]; CX_ROW=R["CX_ROW"]; G_ROW=R["G_ROW"]; M_ROW=R["M_ROW"]; IT_=R.get("IT") or {}
    OPR=R["OPEX_ROW"]; NJ=R["NJ"]; TX_ROW=R["TX_ROW"]
    A="'1_假设'"; E="'6_敏感性引擎'"; DS="'5_DCF'"; P="'2_利润表'"; B_="'3_资产负债表'"
    CC=R["CC"]; RF=cal["_ref"]
    w=wb.create_sheet("6_敏感性引擎"); w.sheet_properties.tabColor="7F7F7F"
    w.column_dimensions["A"].width=10
    for i in range(2,4): w.column_dimensions[CL(i)].width=11
    w.cell(1,1,f"{M['name']} {M['code']} — 敏感性引擎（每行 = 一次完整 {NY} 年 FCFF 重算）").font=Font(bold=True,size=13,color=NAVY)
    w.cell(2,1,"本页为计算中间层，不需要手工编辑；「5_DCF」页的敏感性表从这里取数。改「1_假设」后本页自动重算。").font=Font(size=9,italic=True,color="808080")

    # ---- 基期锚点 ----
    r=4; w.cell(r,1,"基期锚点与生效参数").font=F_HDR
    for c in range(1,4): w.cell(r,c).fill=P_N
    r+=1
    anchors=[("基期营业总收入",f"={A}!B{OR_['基期营业总收入']}"),
             ("期初固定资产净额",f"={A}!B{OR_['固定资产净额']}"),
             ("期初 NWC",f"={A}!B{OR_['应收票据及应收账款']}+{A}!B{OR_['存货']}+{A}!B{OR_['其他流动资产']}-{A}!B{OR_['应付票据及应付账款']}-{A}!B{OR_['其他流动负债']}"),
             ("税金及附加率",f"={A}!B{GR['税金及附加率']}"),
             ("其他收益+其他经营损益率",f"={A}!B{GR['其他收益 / 营收']}+{A}!B{GR['其他经营损益 / 营收']}"),
             ("非现金其他经营损益率",f"=-{A}!B{GR['其他经营损益 / 营收']}"),
             ("减值减记固定资产占比",f"={A}!B{GR['非现金减值减记中固定资产占比']}"),
             ("折旧率",f"={A}!B{GR['折旧率（占期初固定资产净额）']}"),
             ("摊销率",f"={A}!B{GR['无形摊销 / 营收']}"),
             ("无形资本开支比重",f"={A}!B{GR['资本开支投向无形/长期待摊的比重']}"),
             ("期初其他非流动资产",f"={A}!B{OR_['其他非流动资产']}"),
             ("其中不摊销部分",f"={A}!B{OR_['其他非流动资产']}-{A}!B{OR_[AMZ_LBL]}"),
             ("终值税率",f"={DS}!B{D_['TT']}"),
             ("WACC（生效）",f"={DS}!B{D_['WC']}"),
             ("永续 g（生效）",f"={DS}!B{D_['GT']}"),
             ("终值 WACC 与 WACC 之差（率）",f"={DS}!B{D_['WT']}-{DS}!B{D_['WC']}"),
             ("滚动年数",f"={DS}!B{D_['RL']}"),
             ("年末到季报日年数",f"={DS}!B{D_['RQ']}"),
             ("净负债",f"={DS}!B{D_['ND']}"),
             ("非经营资产",f"={DS}!B{D_['NO']}"),
             ("少数股东方式",f"={DS}!B{D_['MM']}"),
             ("少数股东占比",f"={DS}!B{D_['MS']}"),
             ("账面少数股东权益",f"={A}!B{OR_['桥：少数股东权益']}"),
             ("总股本",f"={DS}!B{D_['SH']}"),
             ("募资净额现值",f"={DS}!B{D_['FN']}"),
             ("终值ROIC模式",f"={A}!B{DR['终值 ROIC 处理（1=沿用末年 2=收敛至 WACC+溢价）']}"),
             ("终值ROIC溢价",f"={A}!B{DR['终值 ROIC 收敛溢价（模式2 用）']}"),
             # 研发资本化：取主模型末年值的近似（本表不滚动无形部分与研发资本；只在终值模式 1 影响价值）
             ("末年无形资产与开发支出",f"={B_}!{CC[-1]}34"),
             ("末年研发资本（生效）",f"=IF({A}!$B${DR['研发资本化开关（1=开 0=关）']}=1,{B_}!{CC[-1]}33,0)"),
             ("末年研发 NOPAT 调整",f"=IF({A}!$B${DR['研发资本化开关（1=开 0=关）']}=1,{P}!{CC[-1]}{RF['RRD']}-{B_}!{CC[-1]}32,0)")]
    _BY=f"{A}!$B${FN['募投资本开支建设期（年）']}"; _YR=f"{A}!$B${FN['到账年份序号（1=首个预测年）']}"
    _UC=f"{A}!$B${FN['投向 — 资本开支（亿元）']}"
    anchors += [(f"募投资本开支{t}",
                 f"=IF(AND({_BY}>0,{t}>={_YR},{t}<={_YR}+{_BY}-1),{_UC}/{_BY},0)") for t in range(1,NY+1)]
    AR_={}
    for lbl,f in anchors:
        w.cell(r,1,lbl).font=Font(size=10); w.cell(r,1).border=BX
        cc=w.cell(r,2,f); cc.font=F_LNK; cc.number_format=NUM if not any(k in lbl for k in ("率","开关","年数","方式","占比","比重")) else "0.0000"
        AR_[lbl]=r; r+=1
    r+=1

    C0=4                      # 年度块起始列
    W_=12                     # 每年 12 列
    NOL={k:f"{A}!$B${GR[k]}" for k in (nol.OPENING,nol.CAP,nol.YEARS)}
    def yc(t,k):              # t=1..NY, k=0..11
        return CL(C0 + W_*(t-1) + k)
    SUM0 = C0 + W_*NY
    SC={n:CL(SUM0+i) for i,n in enumerate(["PV","ROIC","RR","TF","TV","PVTV","EV0","EV","GX","MI","EQ","PS"])}
    for i in range(C0, SUM0+12): w.column_dimensions[CL(i)].width=11

    GRIDS=[]
    def block(title, xs, ys, xlabel, ylabel, mode, note):
        """mode: 'g_gterm' | 'gm_gterm' | 'g_gm' | 'wacc_gm'"""
        nonlocal r
        w.cell(r,1,title).font=F_HDR
        for c in range(1, SUM0+12): w.cell(r,c).fill=P_N
        r+=1
        w.cell(r,1,note).font=Font(size=9,color="C00000"); r+=1
        hdr=["场景",xlabel,ylabel]
        for t in range(1,NY+1):
            hdr += [f"营收{t}",f"成本{t}",f"EBIT{t}",f"固资{t}",f"折旧{t}",f"资本开支{t}",f"NWC{t}",f"FCFF{t}",f"摊销{t}",f"其他非流动{t}",f"可抵亏损{t}",f"计税利润{t}"]
        hdr += ["PV明确期","终值ROIC","再投资率","终值FCFF","TV","PV(TV)","EV0","EV","全体权益","少数股东","归母权益","每股"]
        for i,h in enumerate(hdr):
            cc=w.cell(r,1+i,h); cc.font=F_COL; cc.fill=P_B; cc.alignment=Alignment(horizontal="center")
        r+=1
        start=r
        for xi,xv in enumerate(xs):
            for yi,yv in enumerate(ys):
                w.cell(r,1,f"{xi+1}-{yi+1}").font=Font(size=9,color="808080")
                if mode=="wacc_gm":
                    off=xv  # 相对生效 WACC 的偏移
                    cx=w.cell(r,2,f"=$B${AR_['WACC（生效）']}+{off}")
                else:
                    cx=w.cell(r,2,xv)
                cx.font=F_IN; cx.number_format=PCT2
                cy=w.cell(r,3,yv); cy.font=F_IN; cy.number_format=PCT2
                # 每年的增速 / 毛利率 / WACC / g 来源
                _SW=(IT_ or {}).get('锚定开关（1=锚定 0=按增速外推）')
                def _d(t, dcell):
                    # 锚定开启时首年为既成事实，Δ 不应移动它
                    return f"IF({A}!$B${_SW}=1,0,{dcell})" if (t==1 and _SW) else dcell
                LG=lambda t:f"{A}!$E${G_ROW+t-1}"; LM=lambda t:f"{A}!$E${M_ROW+t-1}"
                LW=f"$B${AR_['WACC（生效）']}"; LGT=f"$B${AR_['永续 g（生效）']}"
                if mode=="g_gterm":   gexp=lambda t:f"({LG(t)}+{_d(t,f'$B{r}')})"; gmexp=LM; wexp=LW; gtexp=f"$C{r}"
                elif mode=="gm_gterm":gexp=LG; gmexp=lambda t:f"({LM(t)}+{_d(t,f'$B{r}')})"; wexp=LW; gtexp=f"$C{r}"
                elif mode=="g_gm":    gexp=lambda t:f"({LG(t)}+{_d(t,f'$B{r}')})"; gmexp=lambda t:f"({LM(t)}+{_d(t,f'$C{r}')})"; wexp=LW; gtexp=LGT
                else:                 gexp=LG; gmexp=lambda t:f"({LM(t)}+{_d(t,f'$C{r}')})"; wexp=f"$B{r}"; gtexp=LGT
                if gtexp!=LGT and NY>NJ:
                    # 本表变动永续 g：过渡期增速也收敛到本行的 g，与假设页同一规则 —— 从第 NJ 年的**原始**值
                    # （生效值扣掉全局 Δ）收敛，全局 Δ 与本行 Δ 加在每一年（终审 I2：此前 Δ 在第 10 年消失）
                    _g0=gexp; _DG=f"{A}!$B${R['DG']}"
                    _dr=f"+$B{r}" if mode=="g_gterm" else ""
                    _b5=f"({LG(NJ)}-{_DG})"
                    gexp=(lambda t,_g0=_g0,_gt=gtexp,_b5=_b5,_dr=_dr,_DG=_DG: _g0(t) if t<=NJ else
                          f"({_b5}+({_gt}-{_b5})*{t-NJ}/{NY-NJ}+{_DG}{_dr})")
                wt=f"({wexp}+$B${AR_['终值 WACC 与 WACC 之差（率）']})"
                DF=D_["DFO"][xv if mode=="wacc_gm" else 0.0]      # 5_DCF 里同一 WACC 档的折现因子行
                OPX=lambda t:("("+"+".join(f"{A}!$E${OPR[l]+t-1}" for l in OPR)+f"+$B${AR_['税金及附加率']})")
                for t in range(1,NY+1):
                    prev_rev = f"$B${AR_['基期营业总收入']}" if t==1 else f"{yc(t-1,0)}{r}"
                    prev_ppe = f"$B${AR_['期初固定资产净额']}" if t==1 else f"{yc(t-1,3)}{r}"
                    prev_nwc = f"$B${AR_['期初 NWC']}" if t==1 else f"{yc(t-1,6)}{r}"
                    prev_onc = f"$B${AR_['期初其他非流动资产']}" if t==1 else f"{yc(t-1,9)}{r}"
                    wc=lambda k,t=t:_wc_expr(f"{A}!$B${GR[WC_BASE[k][0]]}",f"{A}!$B${GR[k]}",t)
                    w[f"{yc(t,0)}{r}"]=f"={prev_rev}*(1+{gexp(t)})"                                   # 营收
                    w[f"{yc(t,1)}{r}"]=f"={yc(t,0)}{r}*(1-{gmexp(t)})"                                # 成本
                    w[f"{yc(t,2)}{r}"]=(f"={yc(t,0)}{r}-{yc(t,1)}{r}-{yc(t,0)}{r}*{OPX(t)}"
                                        f"+{yc(t,0)}{r}*$B${AR_['其他收益+其他经营损益率']}")                    # EBIT
                    w[f"{yc(t,4)}{r}"]=f"={prev_ppe}*$B${AR_['折旧率']}"                               # 折旧
                    w[f"{yc(t,5)}{r}"]=(f"={yc(t,0)}{r}*{A}!$E${CX_ROW+t-1}"
                                        f"+$B${AR_[f'募投资本开支{t}']}")                                # 资本开支（含募投）
                    w[f"{yc(t,3)}{r}"]=(f"={prev_ppe}+{yc(t,5)}{r}*(1-$B${AR_['无形资本开支比重']})"
                                        f"-{yc(t,4)}{r}-{yc(t,0)}{r}*$B${AR_['非现金其他经营损益率']}"
                                        f"*$B${AR_['减值减记固定资产占比']}")                              # 期末固资
                    w[f"{yc(t,6)}{r}"]=(f"={yc(t,0)}{r}*{wc('应收周转天数 DSO')}/365"
                                        f"+{yc(t,1)}{r}*{wc('存货周转天数 DIO')}/365"
                                        f"+{yc(t,0)}{r}*{wc('其他流动资产 / 营收')}"
                                        f"-{yc(t,1)}{r}*{wc('应付周转天数 DPO')}/365"
                                        f"-{yc(t,0)}{r}*{wc('其他流动负债 / 营收')}")            # NWC
                    w[f"{yc(t,8)}{r}"]=(f"=MIN({yc(t,0)}{r}*$B${AR_['摊销率']},"
                                        f"MAX(0,{prev_onc}-$B${AR_['其中不摊销部分']}))")            # 摊销（有上限）
                    w[f"{yc(t,9)}{r}"]=(f"={prev_onc}+{yc(t,5)}{r}*$B${AR_['无形资本开支比重']}-{yc(t,8)}{r}"
                                        f"-{yc(t,0)}{r}*$B${AR_['非现金其他经营损益率']}"
                                        f"*(1-$B${AR_['减值减记固定资产占比']})")                      # 期末其他非流动资产
                    lo,ba=nol.cells(t,*(lambda k,c=c:f"{yc(k,c)}{r}" for c in (2,10,11)),NOL)
                    w[f"{yc(t,10)}{r}"]="="+lo; w[f"{yc(t,11)}{r}"]="="+ba
                    w[f"{yc(t,7)}{r}"]=(f"={yc(t,2)}{r}-{yc(t,11)}{r}*{A}!$E${TX_ROW+t-1}+{yc(t,4)}{r}"
                                        f"+{yc(t,8)}{r}-{yc(t,5)}{r}"
                                        f"-({yc(t,6)}{r}-{prev_nwc})"
                                        f"+{yc(t,0)}{r}*$B${AR_['非现金其他经营损益率']}")              # FCFF
                    for k in range(W_): w[f"{yc(t,k)}{r}"].number_format=NUM; w[f"{yc(t,k)}{r}"].font=F_FX
                pv="+".join(f"{yc(t,7)}{r}*{DS}!${CL(1+t)}${DF}" for t in range(1,NY+1))
                w[f"{SC['PV']}{r}"]=f"={pv}"
                _tebit=(f"({yc(NY,2)}{r}+{yc(NY,0)}{r}*$B${AR_['非现金其他经营损益率']})")   # 正常化终值 EBIT
                w[f"{SC['ROIC']}{r}"]=(f"=IF($B${AR_['终值ROIC模式']}=2,{wt}+$B${AR_['终值ROIC溢价']},"
                                      f"({_tebit}*(1-$B${AR_['终值税率']})+$B${AR_['末年研发 NOPAT 调整']})"
                                      f"/({yc(NY,6)}{r}+{yc(NY,3)}{r}+$B${AR_['末年无形资产与开发支出']}+$B${AR_['末年研发资本（生效）']}))")
                w[f"{SC['RR']}{r}"]=f"={gtexp}/{SC['ROIC']}{r}"
                w[f"{SC['TF']}{r}"]=f"={_tebit}*(1+{gtexp})*(1-$B${AR_['终值税率']})*(1-{SC['RR']}{r})"
                w[f"{SC['TV']}{r}"]=f"={SC['TF']}{r}/({wt}-{gtexp})"
                w[f"{SC['PVTV']}{r}"]=f"={SC['TV']}{r}*{DS}!${CL(1+NY)}${DF}"
                w[f"{SC['EV0']}{r}"]=f"={SC['PV']}{r}+{SC['PVTV']}{r}"
                w[f"{SC['EV']}{r}"]=(f"={SC['EV0']}{r}*(1+{wexp})^$B${AR_['滚动年数']}-{yc(1,7)}{r}*$B${AR_['年末到季报日年数']}"
                                     f"*(1+{wexp})^($B${AR_['滚动年数']}-$B${AR_['年末到季报日年数']}/2)")
                w[f"{SC['GX']}{r}"]=(f"={SC['EV']}{r}-$B${AR_['净负债']}+$B${AR_['非经营资产']}"
                                     f"+$B${AR_['募资净额现值']}")
                w[f"{SC['MI']}{r}"]=f"=IF($B${AR_['少数股东方式']}=1,$B${AR_['账面少数股东权益']},{SC['GX']}{r}*$B${AR_['少数股东占比']})"
                w[f"{SC['EQ']}{r}"]=f"={SC['GX']}{r}-{SC['MI']}{r}"
                w[f"{SC['PS']}{r}"]=f"={SC['EQ']}{r}/$B${AR_['总股本']}"
                for n,c_ in SC.items():
                    w[f"{c_}{r}"].font=F_FX
                    w[f"{c_}{r}"].number_format=PCT2 if n in("ROIC","RR") else (CNY if n=="PS" else NUM)
                r+=1
        r+=1
        GRIDS.append(dict(title=title,xs=xs,ys=ys,xlabel=xlabel,ylabel=ylabel,start=start,note=note))
        return start

    gt=DC["g"]
    gs =[round(gt-.01,4),round(gt-.005,4),gt,round(gt+.005,4),round(gt+.01,4)]
    gxs=[-.10,-.05,0.0,.05,.10]          # 营收增速：相对生效路径的平移
    gms=[-.04,-.02,0.0,.02,.04]          # 毛利率：相对生效路径的平移
    ws_=list(WACC_OFFS)                  # WACC：相对生效 WACC 的偏移（轴格为公式，避免四舍五入）
    _g=list(cal["judg"]["growth"]); _m=list(cal["judg"]["gm"])
    _IT=cal.get("interim")
    if _IT and _IT.get("fy_rev"):       # 锚定开启时首年生效值取季度估算
        _fy_r=_IT["fy_rev"]
        _fy_c=_IT["fy_cogs"]
        _g[0]=_fy_r/cal["rev"][cal["periods"]["annual"][-1]]-1
        _m[0]=1-_fy_c/_fy_r
    gp="｜".join(f"{x*100:.1f}%" for x in _g)
    mp="｜".join(f"{x*100:.1f}%" for x in _m)
    block("模块 A：营收增速平移 × 永续增长率 g",gxs,gs,"营收增速 Δ","永续 g","g_gterm",
          f"行 = 对生效营收增速路径整体平移的百分点；列 = 永续增长率。Δ=0 行必然复现基准。生效路径：{gp}")
    block("模块 B：毛利率平移 × 永续增长率 g",gms,gs,"毛利率 Δ","永续 g","gm_gterm",
          f"行 = 对生效毛利率路径整体平移的百分点；列 = 永续增长率。Δ=0 行必然复现基准。生效路径：{mp}")
    block("模块 C：营收增速平移 × 毛利率平移",gxs,gms,"营收增速 Δ","毛利率 Δ","g_gm",
          "两个判断项互相对撞——通常是最有决策价值的一张。中心格 (0,0) 必然复现基准。")
    block("模块 D：WACC × 毛利率平移",ws_,gms,"WACC","毛利率 Δ","wacc_gm",
          "行 = WACC 绝对值（中间一行 = 生效 WACC）；列 = 毛利率平移。中心格必然复现基准。")
    cal["_grids"]=GRIDS; cal["_engine_ps"]=SC["PS"]
    _grid_tables(wb, cal, D_)


def _grid_tables(wb, cal, D_):
    """把 4 张敏感性展示表写到 5_DCF 页，取数自「6_敏感性引擎」。"""
    w=wb["5_DCF"]; NY=cal["_rows"]["NY"]; PSC=cal["_engine_ps"]; E="'6_敏感性引擎'"
    r=D_["GSTART"]
    NOTE=3+NY
    def sec(rr,t):
        w.cell(rr,1,t).font=F_HDR
        for c in range(1,3+NY): w.cell(rr,c).fill=P_N
        return rr+1
    for gi,G in enumerate(cal["_grids"]):
        r=sec(r,f"{G['title']}　—　每股内在价值")
        w.cell(r,1,G["note"]).font=Font(size=9,color="C00000"); r+=1
        cc=w.cell(r,1,f"{G['xlabel']} \\ {G['ylabel']}"); cc.font=F_COL; cc.fill=P_B
        for j,yv in enumerate(G["ys"]):
            c2=w.cell(r,2+j,yv); c2.font=F_COL; c2.fill=P_B; c2.number_format=PCT2
        r+=1
        for i,xv in enumerate(G["xs"]):
            src0=G["start"]+i*len(G["ys"])
            c1=w.cell(r,1,f"={E}!$B${src0}" if G["xlabel"]=="WACC" else xv)
            c1.font=F_COL; c1.fill=P_G; c1.number_format=PCT2
            for j in range(len(G["ys"])):
                src=G["start"]+i*len(G["ys"])+j
                c2=w.cell(r,2+j,f"={E}!{PSC}{src}"); c2.font=F_FX; c2.number_format=CNY
            r+=1
        # 基准行列高亮提示
        w.cell(r,1,"★ 中心格（Δ=0 / 生效WACC，且 g=生效值）必然等于上方「每股内在价值」——不等即模型有误").font=Font(size=9,color="006400")
        r+=2
    w.cell(r,1,"免责声明：本模型为研究性分析工具，非投资建议。判断项假设由使用者设定，非公司指引或市场一致预期。").font=Font(size=9,color="C00000")


# ============================================================
# 7_财务比率与杜邦：全部为活公式，引用三张报表；含恒等式自检与图表
# ============================================================
def _ratios(wb, cal, D_):
    M,PR = cal["meta"],cal["periods"]
    R=cal["_rows"]; RF=cal["_ref"]
    HC,CC,NH,NY = R["HC"],R["CC"],R["NH"],R["NY"]
    HL,YE = PR["labels"],PR["proj"]
    ALL=HC+CC
    A="'1_假设'"; P="'2_利润表'"; B_="'3_资产负债表'"; K="'4_现金流量表'"; DS="'5_DCF'"
    RV,RC,RGP,ROP,RPBT,RTAX,RNI,RMI,RNIP,REBIT = (RF[k] for k in
        ("RV","RC","RGP","ROP","RPBT","RTAX","RNI","RMI","RNIP","REBIT"))
    w=wb.create_sheet("7_财务比率与杜邦"); w.sheet_properties.tabColor="548235"
    w.column_dimensions["A"].width=32
    for i in range(2,2+NH+NY): w.column_dimensions[CL(i)].width=12
    w.cell(1,1,f"{M['name']} {M['code']} — 主要财务比率与杜邦分析").font=Font(bold=True,size=14,color=NAVY)
    w.cell(2,1,"全部为活公式，取自三张报表；改「1_假设」本页与下方图表自动重算。历史列为实际、预测列为模型输出。").font=Font(size=9,italic=True)
    # 中期列年化因子：只对「流量÷平均存量」「存量÷流量×365」这两类比率生效
    # （ann="num"/"den"，逐行指定，见下方调用），流量÷流量的比率本来就对、不动。
    # 用已披露期占全年营收比重的倒数，不用固定 ×2——固定 ×2 正是 ashare_calibrate
    # 里 _wc 注释记录过的做法：收入非均匀分布时会系统性带偏（该处示例：生益 DPO
    # 126→164），已被回测闸门拒绝过；同一个偏差不能又出现在展示层。
    #
    # 「流量÷平均存量」这一类不止 ROE/ROA/ROIC：总资产周转率（营收/平均总资产）、
    # 固定资产周转率（营收/平均固定资产）同属此类，且总资产周转率在本表出现了
    # 三处（营运效率区块独立展示一次、杜邦三因子②、杜邦五因子④）——若只年化
    # 杜邦区块里那两处、漏了营运效率区块的独立展示行，会让同一张表里出现两个
    # 数值不同的「总资产周转率」，恒等式是保住了，但读者看同名两值只会觉得表
    # 错了。三处必须用同一套 ann="num" 逻辑，公式才会逐字一致。
    _itb=cal.get("interim")
    ITM_IDX=(NH-1) if (PR.get("interim") and _itb and _itb.get("share")) else None
    ITM_FACTOR=f"{1.0/_itb['share']:.6f}" if ITM_IDX is not None else None
    if ITM_IDX is not None:
        _hdr3 = ("中期列（本期中报）：ROE/ROA/ROIC、总资产周转率、固定资产周转率、成长性三行（营收/归母净利/"
                 "EBIT 增速）的分子，DSO/DIO/DPO/CCC、有息负债/EBITDA 的分母，已按「已披露期占全年营收比重」"
                 "的倒数年化（非固定×2），单元格批注给出年化前原式；毛利率等流量÷流量的比率本来就对，未年化；"
                 "成长性三行年化后是隐含全年增速估计，不是真实同比（本表不呈现去年同期数据）。")
    elif PR.get("interim"):
        # I7（final-review-plan2a 终审）：itm_block 只在 sh_hist 非空（有去年同期数据）
        # 才会被 calibrate 构造出来；periods.interim 只要有已披露中期就无条件非空。
        # 次新股（或缺去年同期）时中期列照样存在于表里，若沿用"本报表无已披露中期"
        # 这句话，读者会被明确告知一件假的事——遗漏必须可见，不能含糊带过。
        _why = cal.get("interim_skip") or "缺季度数据"
        _hdr3 = f"本报表有已披露中期，但首年未按季度估算（{_why}），中期列未年化，与年报列不可比。"
    else:
        _hdr3 = "本报表无已披露中期，全部历史列均为整年数据。"
    w.cell(3,1,_hdr3).font=Font(size=9,color="C00000")
    def hdr(r,title):
        w.cell(r,1,title).font=F_HDR
        for c in range(1,2+NH+NY): w.cell(r,c).fill=P_N
        r+=1
        w.cell(r,1,"指标").font=F_COL; w.cell(r,1).fill=P_B
        for i,y in enumerate(HL+YE):
            cc=w.cell(r,2+i,y); cc.font=F_COL; cc.alignment=Alignment(horizontal="center")
            cc.fill=P_G if i<NH else P_B
        return r+1
    def line(r,label,fx,fmt=PCT,bold=False,note=None,fill=None,ann=None,ann_caveat=None):
        c0=w.cell(r,1,label); c0.font=Font(bold=bold,size=10); c0.border=BX
        if note: c0.comment=Comment(note,"Template")
        for i,c in enumerate(ALL):
            prev = ALL[i-1] if i>0 else None
            itm = ann is not None and i==ITM_IDX
            m = ITM_FACTOR if itm else None
            f=fx(c,prev,i,m)
            cc=w.cell(r,2+i, f if f else None); cc.number_format=fmt
            cc.font=Font(bold=True,size=10) if bold else (F_H if i<NH else F_FX)
            if fill: cc.fill=fill
            if itm:
                raw=fx(c,prev,i,None)
                side="分子" if ann=="num" else "分母"
                # I8（final-review-plan2a 终审）：默认文案「与年报列口径可比」对
                # ROE/ROA/ROIC 等【利润/EBIT 作分子】的比率不成立——年化因子取自
                # 【营收】的中期占比，而利润/EBIT 的季节性分布与营收不同（年末
                # 计提奖金、研发下半年集中，H1 利润率系统性偏高），拿营收进度去
                # 年化利润会把这份错配悄悄抹平成一句"口径可比"。调用方按行的
                # 分子性质传入 ann_caveat 覆盖默认文案；未传时保留原文案（适用于
                # 分子本身就是营收的周转率类指标，年化因子与分子同源，不存在
                # 这层错配）。
                caveat = ann_caveat or "与年报列口径可比。"
                cc.comment=Comment(
                    f"中期列已年化：对{side}乘以 1/已披露期占全年营收比重={m}"
                    f"（非固定×2，取自 calibrate 输出 interim.share）。{caveat}\n"
                    f"年化前（半年直接计算）的原式：{raw}", "Template")
        return r+1
    def avg(sheet,row,c,prev):
        return f"AVERAGE({sheet}!{prev}{row},{sheet}!{c}{row})" if prev else f"{sheet}!{c}{row}"
    IE=lambda x:f"=IFERROR({x},\"\")"
    r=4
    r=hdr(r,"一、盈利能力")
    ROWS={}
    r=line(r,"毛利率",       lambda c,p,i,m=None: IE(f"{P}!{c}{RGP}/{P}!{c}{RV}"))
    r=line(r,"营业利润率",   lambda c,p,i,m=None: IE(f"{P}!{c}{ROP}/{P}!{c}{RV}"))
    ROWS["ebitm"]=r
    r=line(r,"EBIT 利润率",  lambda c,p,i,m=None: IE(f"{P}!{c}{REBIT}/{P}!{c}{RV}"))
    ROWS["npm"]=r
    r=line(r,"归母净利率",   lambda c,p,i,m=None: IE(f"{P}!{c}{RNIP}/{P}!{c}{RV}"))
    # I8（final-review-plan2a 终审）：年化因子取自【营收】的中期占比，而 ROE/ROA/
    # ROIC 的分子是利润/EBIT——两者的季节性分布不同（年末计提奖金、研发下半年
    # 集中，H1 利润率系统性偏高），按营收进度年化利润会系统性高估这三个指标的
    # 中期列（600183 实跑：ROE 中期列 39.00% vs 年报量级 13–15%）。默认文案
    # 「与年报列口径可比」对这三行不成立，必须显式提示"未校正利润的季节性"。
    _ANN_CAVEAT_PROFIT = "按已披露期营收进度年化，未校正利润/EBIT 的季节性分布。"
    ROWS["roe"]=r
    r=line(r,"ROE（归母，平均净资产）",
           lambda c,p,i,m=None: IE(f"({P}!{c}{RNIP}{'*'+m if m else ''})/{avg(B_,25,c,p)}"),PCT,True,
           ann="num",ann_caveat=_ANN_CAVEAT_PROFIT)
    ROWS["roa"]=r
    r=line(r,"ROA（净利润 / 平均总资产）",
           lambda c,p,i,m=None: IE(f"({P}!{c}{RNI}{'*'+m if m else ''})/{avg(B_,16,c,p)}"),ann="num",
           ann_caveat=_ANN_CAVEAT_PROFIT)
    _SWr=f"{A}!$B${R['DR']['研发资本化开关（1=开 0=关）']}"; _RRD=RF["RRD"]
    # 历史列用实际税率，预测列用当年税率（过渡期走向终值税率）
    _tx=lambda c: f"{A}!$E${R['TX_ROW']+CC.index(c)}" if c in CC else f"{DS}!$B${D_['TX']}"
    _np=lambda c,m: f"({P}!{c}{REBIT}*(1-{_tx(c)}){'*'+m if m else ''})"
    _npa=lambda c,m: (f"(({P}!{c}{REBIT}*(1-{_tx(c)})+{P}!{c}{_RRD}-{B_}!{c}32)"
                      f"{'*'+m if m else ''})")
    ROWS["roic_rep"]=r
    r=line(r,"ROIC（报表口径）",
           lambda c,p,i,m=None: IE(f"{_np(c,m)}/{B_}!{c}35"),PCT,False,
           "EBIT×(1−t) ÷（营运资本 + 固定资产 + 无形资产与开发支出）",ann="num",ann_caveat=_ANN_CAVEAT_PROFIT)
    ROWS["roic_rd"]=r
    r=line(r,"ROIC（研发资本化）",
           lambda c,p,i,m=None,_r=ROWS["roic_rep"]: IE(
               f'IF({_SWr}<>1,{c}{_r},IF(OR({B_}!{c}33="",{B_}!{c}32=""),"",{_npa(c,m)}/({B_}!{c}35+{B_}!{c}33)))'),PCT,False,
           "（EBIT×(1−t) + 研发 − 研发摊销）÷（报表口径投入资本 + 研发资本）。Damodaran 口径；"
           "开关关闭时与报表口径相同；研发资本只有基期与预测期，更早的历史列留空",ann="num",ann_caveat=_ANN_CAVEAT_PROFIT)
    ROWS["roic"]=r
    _rr,_rd=ROWS["roic_rep"],ROWS["roic_rd"]
    r=line(r,"ROIC（税后 / 投入资本）",
           lambda c,p,i,m=None: f'=IF({_SWr}=1,{c}{_rd},{c}{_rr})',PCT,True,
           "生效口径：研发资本化开关打开时取「研发资本化」行（没有研发资本的列留空，不退回报表口径 —— 两种口径"
           "混在一条线上会造成假的跳变），否则取「报表口径」行；与 DCF 终值 ROIC 同口径",
           ann="num",ann_caveat=_ANN_CAVEAT_PROFIT)      # 引用的两行已年化，这里只为中期列带上同一条批注
    ROWS["wacc"]=r
    r=line(r,"（对照）WACC", lambda c,p,i,m=None: f"={DS}!$B${D_['WC']}",PCT,False,"ROIC 持续低于 WACC 即为价值毁灭")
    r+=1
    r=hdr(r,"二、营运效率")
    ROWS["dso"]=r
    r=line(r,"应收周转天数 DSO",
           lambda c,p,i,m=None: IE(f"{B_}!{c}8/({P}!{c}{RV}{'*'+m if m else ''})*365"),"0.0",ann="den")
    ROWS["dio"]=r
    r=line(r,"存货周转天数 DIO",
           lambda c,p,i,m=None: IE(f"{B_}!{c}9/({P}!{c}{RC}{'*'+m if m else ''})*365"),"0.0",ann="den")
    ROWS["dpo"]=r
    r=line(r,"应付周转天数 DPO",
           lambda c,p,i,m=None: IE(f"{B_}!{c}19/({P}!{c}{RC}{'*'+m if m else ''})*365"),"0.0",ann="den")
    ROWS["ccc"]=r
    r=line(r,"现金转换周期 CCC",
           lambda c,p,i,m=None: IE(f"{B_}!{c}8/({P}!{c}{RV}{'*'+m if m else ''})*365"
                                    f"+{B_}!{c}9/({P}!{c}{RC}{'*'+m if m else ''})*365"
                                    f"-{B_}!{c}19/({P}!{c}{RC}{'*'+m if m else ''})*365"),
           "0.0",True,"DSO + DIO − DPO；为负说明占用上游资金",ann="den")
    ROWS["ato"]=r
    # 总资产/固定资产周转率＝营收(流量)/平均资产(存量)，与 ROE 同属「流量÷平均
    # 存量」一类，中期列须对分子年化——否则会与杜邦区块里同名的①总资产周转率
    # （下方，已年化）显示成两个不同的数字，见文件头注释。
    r=line(r,"总资产周转率",
           lambda c,p,i,m=None: IE(f"({P}!{c}{RV}{'*'+m if m else ''})/{avg(B_,16,c,p)}"),MX,ann="num")
    r=line(r,"固定资产周转率",
           lambda c,p,i,m=None: IE(f"({P}!{c}{RV}{'*'+m if m else ''})/{avg(B_,12,c,p)}"),MX,ann="num")
    r+=1
    r=hdr(r,"三、偿债与资本结构")
    r=line(r,"资产负债率", lambda c,p,i,m=None: IE(f"{B_}!{c}24/{B_}!{c}16"))
    r=line(r,"净负债 / 归母权益", lambda c,p,i,m=None: IE(f"{B_}!{c}30/{B_}!{c}25"))
    # I3（final-review-plan2a 终审）：有息负债（存量）÷ EBITDA（流量）是「存量÷
    # 流量」，与 DSO/DIO/DPO/CCC 同类——它们都已经用 ann="den" 纳入年化（对分母
    # EBITDA 乘以 1/已披露期占全年营收比重）。此前排除这一行的理由是「它是存量÷
    # 流量而不是流量÷存量」，但那条理由同样适用于 DSO 等，区分不出两者：DSO 也是
    # 存量÷流量×365，一样被纳入了。600183 实跑：中期列未年化显示 1.03x，同口径
    # 年化后应为 0.49x，2025A 为 0.80x——读者会看到杠杆从 0.80x 跳到 1.03x，
    # 实际是降到 0.49x，方向都反了。
    r=line(r,"有息负债 / EBITDA",
           lambda c,p,i,m=None: IE(f"({B_}!{c}18+{B_}!{c}21+{B_}!{c}22)/(({P}!{c}{REBIT}+{K}!{c}7){'*'+m if m else ''})"),
           MX,ann="den")
    # I6（final-review-plan2a 终审）：旧注释称"EBIT 为负时这一格最该被看见"，但
    # IFERROR 根本不会因 EBIT 为负而触发——IFERROR(-5/2,"")=−2.5，Excel 照常显示
    # 负数。IFERROR 真正会触发的是 #DIV/0!，即财务费用恰为 0（现金充裕的公司很
    # 容易过零，ashare_calibrate.py 自己的注释就记着"中免实测 −13.19%"）。旧公式
    # 因此会把"利息为零、覆盖倍数无穷大"显示成一句反话"利润不足"。改为显式判断：
    # 利息<=0 时说明没有净利息支出，与 EBIT 正负无关；EBIT 为负则照常算出负数
    # 直接显示，不再假装"利润不足"专为负 EBIT 服务。
    r=line(r,"EBIT 利息保障倍数",
           lambda c,p,i,m=None: f"=IF(N({P}!{c}17)<=0,\"无利息支出\",IFERROR({P}!{c}{REBIT}/{P}!{c}17,\"—\"))",MX)
    ROWS["em"]=r
    r=line(r,"权益乘数（总资产 / 归母权益）", lambda c,p,i,m=None: IE(f"{avg(B_,16,c,p)}/{avg(B_,25,c,p)}"),MX)
    r+=1
    r=hdr(r,"四、现金流质量")
    r=line(r,"经营现金流 / 净利润", lambda c,p,i,m=None: IE(f"{K}!{c}13/{P}!{c}{RNI}"),MX,False,"持续 <1 说明利润未转化为现金")
    r=line(r,"自由现金流 / 营收", lambda c,p,i,m=None: IE(f"{K}!{c}24/{P}!{c}{RV}"))
    r=line(r,"资本开支 / 折旧", lambda c,p,i,m=None: IE(f"-{K}!{c}14/{K}!{c}7"),MX,False,">1 为扩张，≈1 为维持")
    r=line(r,"FCFF / 税后EBIT", lambda c,p,i,m=None: IE(f"{K}!{c}25/({P}!{c}{REBIT}*(1-{_tx(c)}))"),MX)
    r+=1
    r=hdr(r,"五、成长性")
    # C3（final-review-plan2a 终审）：这三行是「流量÷流量」没错，但分子分母
    # 期间长度不同——中期列的 c 是半年、p（上一列即最近年报）是整年，半年直接
    # 除以整年会算出一个没有意义的数（600183 实跑：显示 −33.1%/−1.4%，真实
    # H1 同比其实是 +130.4%/+50.0%，读者会以为利润腰斩的公司在爆发式增长）。
    # Task 4 的「流量÷流量不年化」分类漏了这第四类：同比/环比增速，本来就该
    # 归进 ann="num" 那一类——对分子（半年数）先按营收进度年化，再与上一整年
    # 比，得到的是「隐含全年增速估计」，不是真实同比（本表不呈现去年同期数据，
    # 算不出真实同比）。
    r=line(r,"营业收入增速", lambda c,p,i,m=None: IE(f"({P}!{c}{RV}{'*'+m if m else ''})/{P}!{p}{RV}-1") if p else None,
           ann="num",ann_caveat="本列为按已披露期营收进度年化后的隐含全年增速估计，不是真实同比（本表不呈现去年同期数据）。")
    r=line(r,"归母净利增速", lambda c,p,i,m=None: IE(f"({P}!{c}{RNIP}{'*'+m if m else ''})/{P}!{p}{RNIP}-1") if p else None,
           ann="num",ann_caveat=_ANN_CAVEAT_PROFIT+"且为隐含全年增速估计，不是真实同比。")
    r=line(r,"EBIT 增速",   lambda c,p,i,m=None: IE(f"({P}!{c}{REBIT}{'*'+m if m else ''})/{P}!{p}{REBIT}-1") if p else None,
           ann="num",ann_caveat=_ANN_CAVEAT_PROFIT+"且为隐含全年增速估计，不是真实同比。")
    r+=1
    # ---------- 杜邦 ----------
    r=hdr(r,"六、杜邦三因子分解（归母 ROE）")
    d3=r
    r=line(r,"① 归母净利率 = 归母净利 / 营收", lambda c,p,i,m=None: IE(f"{P}!{c}{RNIP}/{P}!{c}{RV}"))
    # 此处的②必须与「ROE（归母，平均净资产）」同步年化——否则①×②×③会与
    # 已年化的 ROE 行对不上，「★ 三因子恒等式校验」会在中期列报错。二、营运
    # 效率下的「总资产周转率」独立展示行同属「流量÷平均存量」，也已同步年化
    # （见上方该行定义处的注释）——三处必须口径一致，否则同名指标显示两个数。
    r=line(r,"② 总资产周转率 = 营收 / 平均总资产",
           lambda c,p,i,m=None: IE(f"({P}!{c}{RV}{'*'+m if m else ''})/{avg(B_,16,c,p)}"),MX,ann="num")
    r=line(r,"③ 权益乘数 = 平均总资产 / 平均归母权益", lambda c,p,i,m=None: IE(f"{avg(B_,16,c,p)}/{avg(B_,25,c,p)}"),MX)
    r=line(r,"① × ② × ③ = 归母 ROE", lambda c,p,i,m=None: IE(f"{c}{d3}*{c}{d3+1}*{c}{d3+2}"),PCT,True)
    chk3=r
    r=line(r,"★ 三因子恒等式校验（连乘 − 直接计算）", lambda c,p,i,m=None: IE(f"{c}{d3+3}-{c}{ROWS['roe']}"),Z,True,
           "必须为 0",P_O)
    r+=1
    r=hdr(r,"七、杜邦五因子分解")
    d5=r
    r=line(r,"① 税负比率 = 净利润 / 利润总额", lambda c,p,i,m=None: IE(f"{P}!{c}{RNI}/{P}!{c}{RPBT}"),MX)
    r=line(r,"② 利息负担 = 利润总额 / EBIT", lambda c,p,i,m=None: IE(f"{P}!{c}{RPBT}/{P}!{c}{REBIT}"),MX)
    r=line(r,"③ EBIT 利润率 = EBIT / 营收", lambda c,p,i,m=None: IE(f"{P}!{c}{REBIT}/{P}!{c}{RV}"))
    # 同上：④与三因子②同理，必须年化以保持与已年化 ROE 行一致，见上方注释。
    r=line(r,"④ 总资产周转率",
           lambda c,p,i,m=None: IE(f"({P}!{c}{RV}{'*'+m if m else ''})/{avg(B_,16,c,p)}"),MX,ann="num")
    r=line(r,"⑤ 权益乘数", lambda c,p,i,m=None: IE(f"{avg(B_,16,c,p)}/{avg(B_,25,c,p)}"),MX)
    r=line(r,"⑥ 归母占比 = 归母净利 / 净利润", lambda c,p,i,m=None: IE(f"{P}!{c}{RNIP}/{P}!{c}{RNI}"),MX,False,
           "五因子原式得全口径 ROE，乘此项转为归母口径")
    r=line(r,"①×②×③×④×⑤×⑥ = 归母 ROE",
           lambda c,p,i,m=None: IE(f"{c}{d5}*{c}{d5+1}*{c}{d5+2}*{c}{d5+3}*{c}{d5+4}*{c}{d5+5}"),PCT,True)
    chk5=r
    r=line(r,"★ 五因子恒等式校验（连乘 − 直接计算）", lambda c,p,i,m=None: IE(f"{c}{d5+6}-{c}{ROWS['roe']}"),Z,True,
           "必须为 0",P_O)
    cal["_ratio_rows"]=dict(ROWS=ROWS,d3=d3,d5=d5,chk3=chk3,chk5=chk5,last=r)
    _charts(w, cal, ROWS, d3, r+2)



# ============================================================
# 图表样式：对齐卖方研究报告版式
#   深红/卡其/藏蓝三色主调 · 标题左对齐红色加粗 · 图例置顶
#   仅浅色横向网格 · 无边框无填充 · 折线带圆点 · 数据标签直出
# ============================================================
C_RED="9E2B25"; C_KHAKI="C4A85A"; C_NAVY="1F3864"; C_CORAL="C0504D"
C_SLATE="8497B0"; C_GREY="A6A6A6"; C_GRID="D9D9D9"; C_TXT="595959"
PALETTE=[C_RED, C_KHAKI, C_NAVY, C_CORAL, C_SLATE, C_GREY]

def _rt(text, size=1100, bold=True, color=C_RED, align="l"):
    cp=CharacterProperties(sz=size, b=bold, solidFill=color)
    p=Paragraph(pPr=ParagraphProperties(defRPr=cp, algn=align), endParaRPr=cp,
                r=[RegularTextRun(t=text, rPr=cp)])
    t=Title(tx=Text(rich=RichText(p=[p])))
    t.overlay=False
    # 手工锚定到左上角：避免标题框居中后与其他元素争位
    t.layout=Layout(manualLayout=ManualLayout(xMode="edge", yMode="edge", x=0.01, y=0.01))
    return t

def _axis_text(size=900, color=C_TXT):
    cp=CharacterProperties(sz=size, solidFill=color)
    return RichText(p=[Paragraph(pPr=ParagraphProperties(defRPr=cp), endParaRPr=cp)])

def _skin(ch, title, num_fmt=None, labels=False, label_fmt=None, h=8.0, w_=17.5):
    ch.title=_rt(title)
    ch.height=h; ch.width=w_; ch.style=None
    ch.graphical_properties=GraphicalProperties(noFill=True, ln=LineProperties(noFill=True))
    ch.y_axis.majorGridlines=ChartLines(spPr=GraphicalProperties(
        ln=LineProperties(solidFill=C_GRID, w=6350)))
    ch.x_axis.majorGridlines=None
    for ax in (ch.x_axis, ch.y_axis):
        ax.spPr=GraphicalProperties(ln=LineProperties(solidFill=C_GRID, w=6350))
        ax.txPr=_axis_text()
        ax.majorTickMark="none"; ax.minorTickMark="none"
    ch.y_axis.delete=False; ch.x_axis.delete=False
    ch.layout=Layout(manualLayout=ManualLayout(
        xMode="edge", yMode="edge", x=0.06, y=0.14, w=0.90, h=0.68))
    if num_fmt: ch.y_axis.numFmt=num_fmt
    if ch.legend is not None:
        ch.legend.position="b"          # 底部：与标题彻底分离，杜绝重叠
        ch.legend.overlay=False
        ch.legend.txPr=_axis_text(900, C_TXT)
    if labels:
        ch.dLbls=DataLabelList()
        ch.dLbls.showVal=True; ch.dLbls.showSerName=False; ch.dLbls.showCatName=False
        ch.dLbls.showLegendKey=False; ch.dLbls.showBubbleSize=False
        ch.dLbls.txPr=_axis_text(800, C_TXT)
        if label_fmt: ch.dLbls.numFmt=label_fmt
    return ch

def _bar_series(ref, name, color):
    s=Series(ref, title=name)
    s.graphicalProperties=GraphicalProperties(solidFill=color, ln=LineProperties(noFill=True))
    return s

def _line_series(ref, name, color, marker=True):
    s=Series(ref, title=name); s.smooth=False
    s.graphicalProperties=GraphicalProperties(ln=LineProperties(solidFill=color, w=22000))
    if marker:
        s.marker=Marker(symbol="circle", size=6,
                        spPr=GraphicalProperties(solidFill=color,
                                                 ln=LineProperties(solidFill=color)))
    else:
        s.marker=Marker(symbol="none")
    return s


def _charts(w, cal, ROWS, d3, start):
    """5 张趋势图 + 1 张杜邦对比图。全部引用单元格区域，模型重算后自动跟随。"""
    R=cal["_rows"]; NH,NY=R["NH"],R["NY"]; n=NH+NY
    PR=cal["periods"]; HL,YE=PR["labels"],PR["proj"]
    CATS=Reference(w, min_col=2, max_col=1+n, min_row=5, max_row=5)
    wi=w.parent["2_利润表"]; RF=cal["_ref"]
    ref=lambda sheet,row: Reference(sheet, min_col=2, max_col=1+n, min_row=row, max_row=row)
    w.cell(start-1,1,"图表引用单元格区域，模型重算后自动更新").font=Font(size=9,italic=True,color="808080")

    # ① 营收（柱，深红）+ 归母净利（线，藏蓝，次轴）——对应参考图「出货量持续增长」版式
    bar=BarChart(); bar.type="col"; bar.gapWidth=60
    bar.series.append(_bar_series(ref(wi,RF["RV"]), "营业总收入", C_RED))
    bar.set_categories(CATS)
    _skin(bar, "营业收入与归母净利润（亿元）", labels=True, label_fmt="#,##0")
    ln=LineChart()
    ln.series.append(_line_series(ref(wi,RF["RNIP"]), "归母净利润", C_NAVY))
    ln.y_axis.axId=200; ln.y_axis.crosses="max"
    ln.y_axis.majorGridlines=None; ln.y_axis.spPr=GraphicalProperties(ln=LineProperties(solidFill=C_GRID,w=6350))
    ln.y_axis.txPr=_axis_text()
    bar += ln
    w.add_chart(bar, f"A{start}")

    # ② 盈利能力（多线，不打标签——11 期 × 4 线会糊）
    ch=LineChart()
    for row,name,col in [(ROWS["ebitm"]-2,"毛利率",C_RED),(ROWS["ebitm"]-1,"营业利润率",C_KHAKI),
                         (ROWS["ebitm"],"EBIT利润率",C_CORAL),(ROWS["npm"],"归母净利率",C_NAVY)]:
        ch.series.append(_line_series(ref(w,row), name, col))
    ch.set_categories(CATS); _skin(ch, "盈利能力趋势", num_fmt="0%")
    w.add_chart(ch, f"K{start}")

    # ③ 价值创造：ROE / ROIC vs WACC（WACC 用灰色虚线基准）
    ch=LineChart()
    ch.series.append(_line_series(ref(w,ROWS["roe"]), "ROE（归母）", C_RED))
    ch.series.append(_line_series(ref(w,ROWS["roic"]), "ROIC（税后）", C_NAVY))
    s=_line_series(ref(w,ROWS["wacc"]), "WACC（基准线）", C_GREY, marker=False)
    s.graphicalProperties.ln.dashStyle="dash"
    ch.series.append(s)
    ch.set_categories(CATS); _skin(ch, "价值创造：ROIC 高于 WACC 才创造价值", num_fmt="0%")
    w.add_chart(ch, f"A{start+17}")

    # ④ 杜邦两个倍数项
    ch=LineChart()
    ch.series.append(_line_series(ref(w,d3+1), "总资产周转率", C_KHAKI))
    ch.series.append(_line_series(ref(w,d3+2), "权益乘数", C_NAVY))
    ch.set_categories(CATS); _skin(ch, "杜邦：总资产周转率与权益乘数", num_fmt="0.00", labels=True, label_fmt="0.00")
    w.add_chart(ch, f"K{start+17}")

    # ⑤ 营运资本周转天数
    ch=LineChart()
    for row,name,col in [(ROWS["dso"],"DSO 应收",C_RED),(ROWS["dio"],"DIO 存货",C_KHAKI),
                         (ROWS["dpo"],"DPO 应付",C_SLATE),(ROWS["ccc"],"现金转换周期",C_NAVY)]:
        ch.series.append(_line_series(ref(w,row), name, col))
    ch.set_categories(CATS); _skin(ch, "营运资本周转天数（天）", num_fmt="0")
    w.add_chart(ch, f"A{start+34}")

    # ⑥ 杜邦三因子：基期 vs 预测末期 —— 对应参考图「产业链各环节毛利率分配变化」版式
    base_col=CL(1+len(PR["annual"]))          # 最近年报列
    end_col=CL(1+n)                            # 末期预测列
    sr=start+34
    w.cell(sr,13,"杜邦三因子对比（图⑥数据源）").font=Font(bold=True,size=10,color=NAVY)
    w.cell(sr+1,13,"因子").font=F_COL; w.cell(sr+1,13).fill=P_B
    w.cell(sr+1,14,HL[len(PR["annual"])-1]).font=F_COL
    w.cell(sr+1,14).fill=P_B
    w.cell(sr+1,15,YE[-1]).font=F_COL; w.cell(sr+1,15).fill=P_B
    for k,(lab,rw) in enumerate([("归母净利率",d3),("总资产周转率",d3+1),("权益乘数",d3+2)]):
        w.cell(sr+2+k,13,lab).font=Font(size=10)
        w.cell(sr+2+k,14,f"={base_col}{rw}").number_format="0.00"
        w.cell(sr+2+k,15,f"={end_col}{rw}").number_format="0.00"
    ch=BarChart(); ch.type="col"; ch.gapWidth=80
    d1=Reference(w, min_col=14, max_col=14, min_row=sr+1, max_row=sr+4)
    d2=Reference(w, min_col=15, max_col=15, min_row=sr+1, max_row=sr+4)
    s1=Series(d1, title_from_data=True); s1.graphicalProperties=GraphicalProperties(solidFill=C_SLATE, ln=LineProperties(noFill=True))
    s2=Series(d2, title_from_data=True); s2.graphicalProperties=GraphicalProperties(solidFill=C_RED, ln=LineProperties(noFill=True))
    ch.series.append(s1); ch.series.append(s2)
    ch.set_categories(Reference(w, min_col=13, min_row=sr+2, max_row=sr+4))
    _skin(ch, "杜邦三因子：基期 vs 预测末期", labels=True, label_fmt="0.00")
    w.add_chart(ch, f"K{start+34}")
