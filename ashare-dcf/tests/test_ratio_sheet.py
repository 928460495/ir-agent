# -*- coding: utf-8 -*-
"""7_财务比率与杜邦：中期列口径与负值显示。

**问题一**：中期列直接拿半年流量除以存量，得到的「净利率」还算对，但
「总资产周转率」「ROE」这类含流量÷存量的比率会系统性偏低约一半——读者
看到的是「今年效率腰斩」，实际只是少算了半年。

**问题二（I6，final-review-plan2a 终审改写）**：EBIT 利息保障倍数用
IFERROR 包着，旧注释以为"EBIT 为负时会触发 IFERROR、被藏成空白"，但这个
前提是假的——IFERROR(-5/2,"")=−2.5，Excel 照常显示负数，EBIT 为负从不
触发 IFERROR。真正会触发 #DIV/0! 的是【财务费用恰为 0】（现金充裕的公司
很容易过零），此时旧公式会显示一句反话「利润不足」——利息为零、覆盖倍数
本应是无穷大，不是"利润不够付利息"。下面两条测试分别构造这两个真实场景
（用 formulas 引擎真正算一遍，而不是 grep 公式文本）。
"""
import copy, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import pickle
import pytest
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter as CL
import ashare_build as B

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "cal_600183.pkl")


def _wb(tmp_path):
    cal = pickle.load(open(FIX, "rb"))
    out = str(tmp_path / "t.xlsx")
    B.build(cal, out)
    return load_workbook(out), cal


def test_中期列的流量类比率已年化(tmp_path):
    ws, _ = _wb(tmp_path)
    ws = ws["7_财务比率与杜邦"]
    hit = [c for row in ws.iter_rows() for c in row
           if c.value and isinstance(c.value, str) and "年化" in str(c.value)]
    assert hit, "中期列的流量类比率必须标明已年化，否则读者会当成全年口径"


def test_ROE中期列公式已按share倒数年化(tmp_path):
    """ROE 是「流量÷平均存量」，中期列须对分子（归母净利）乘以 1/share。

    fixture 的 share=0.4785 → 年化因子 1/0.4785≈2.0899，而不是固定的 2.0
    （固定 ×2 正是 `_wc` 注释里说会系统性带偏的做法）。
    """
    wb, cal = _wb(tmp_path)
    ws = wb["7_财务比率与杜邦"]
    row = [r for r in ws.iter_rows() if r[0].value == "ROE（归母，平均净资产）"]
    assert row, "找不到 ROE 行"
    # M4（final-review-plan2a 终审）：NH 曾硬编码为 6（"5 个年报 + 1 个中报"，
    # 只在夹具恰好是这个形状时凑巧对），build() 结束后已把真正的 NH 写回
    # cal["_rows"]["NH"]——本文件其余测试有的已改用这个活的来源，这里统一。
    NH = cal["_rows"]["NH"]
    itm_cell = row[0][1 + (NH - 1)]  # B=索引1 对应第0列，中期列是第 NH-1 列（0-based）
    f = itm_cell.value
    assert isinstance(f, str) and f.startswith("="), "ROE 中期列必须是活公式"
    factor = round(1.0 / cal["interim"]["share"], 6)
    assert str(factor) in f or f"{factor:.6f}" in f, (
        f"ROE 中期列公式未按 1/share={factor} 年化，公式为：{f}")
    # 年报列不应被年化——不能一刀切
    annual_cell = row[0][1]  # 第一个年报列
    af = annual_cell.value
    assert af and str(factor) not in af and f"{factor:.6f}" not in af, (
        "年报列的 ROE 不应被年化因子污染")


def test_DSO中期列分母已年化(tmp_path):
    """DSO 是「存量÷流量×365」，中期列须对分母（营收）乘以 1/share，
    而不是像旧实现那样直接拿半年营收算，导致天数虚高约一倍。
    """
    wb, cal = _wb(tmp_path)
    ws = wb["7_财务比率与杜邦"]
    row = [r for r in ws.iter_rows() if r[0].value == "应收周转天数 DSO"]
    assert row, "找不到 DSO 行"
    NH = cal["_rows"]["NH"]
    itm_cell = row[0][1 + (NH - 1)]
    f = itm_cell.value
    factor = round(1.0 / cal["interim"]["share"], 6)
    assert isinstance(f, str) and (str(factor) in f or f"{factor:.6f}" in f), (
        f"DSO 中期列公式未按 1/share={factor} 年化分母，公式为：{f}")


def test_毛利率等流量比流量不年化(tmp_path):
    """毛利率、营业利润率、EBIT 利润率、归母净利率——本来就对，不能被一刀切年化。"""
    wb, cal = _wb(tmp_path)
    ws = wb["7_财务比率与杜邦"]
    factor = round(1.0 / cal["interim"]["share"], 6)
    NH = cal["_rows"]["NH"]
    for label in ("毛利率", "营业利润率", "EBIT 利润率", "归母净利率"):
        row = [r for r in ws.iter_rows() if r[0].value == label]
        assert row, f"找不到 {label} 行"
        itm_cell = row[0][1 + (NH - 1)]
        f = itm_cell.value
        assert isinstance(f, str)
        assert str(factor) not in f and f"{factor:.6f}" not in f, (
            f"{label} 是流量÷流量，中期列不该被年化，公式为：{f}")


def test_总资产周转率三处口径一致(tmp_path):
    """总资产周转率在本表出现三处：营运效率区块独立展示一次、杜邦三因子②、
    杜邦五因子④。三处都是「流量÷平均存量」，中期列必须年化，且年化后必须
    是同一个数——不能出现「杜邦里一个数、营运效率区块另一个数」，那会让
    读者看到同名指标两个不同的值，只会认为表错了。

    这条测试要能在有人将来只改一处（例如只改了营运效率区块，漏了杜邦区块，
    或反过来）时变红：断言用的是公式原文的逐字相等，任何一处的年化因子或
    年化对象（分子/分母）与另外两处不一致都会导致失败。
    """
    wb, cal = _wb(tmp_path)
    ws = wb["7_财务比率与杜邦"]
    NH = cal["_rows"]["NH"]
    # 精确匹配三处指标行的标签（不用子串匹配，避免连表头说明文字里提到
    # 「总资产周转率」的那一整段说明也被算进来）。
    labels = {"总资产周转率", "② 总资产周转率 = 营收 / 平均总资产", "④ 总资产周转率"}
    rows = [r for r in ws.iter_rows() if r[0].value in labels]
    assert len(rows) == 3, f"预期三处「总资产周转率」（营运效率/杜邦三因子②/杜邦五因子④），实际找到 {len(rows)} 处"
    itm_formulas = [r[1 + (NH - 1)].value for r in rows]
    assert all(isinstance(f, str) and f.startswith("=") for f in itm_formulas), \
        f"总资产周转率三处中期列都应是活公式，实际：{itm_formulas}"
    assert len(set(itm_formulas)) == 1, (
        "总资产周转率三处中期列公式不一致——同一张表出现了两个数值不同的"
        f"「总资产周转率」：{itm_formulas}")
    factor = round(1.0 / cal["interim"]["share"], 6)
    assert all(str(factor) in f or f"{factor:.6f}" in f for f in itm_formulas), (
        f"总资产周转率中期列未按 1/share={factor} 年化，公式为：{itm_formulas}")


def test_固定资产周转率中期列已年化(tmp_path):
    """固定资产周转率＝营收(流量)/平均固定资产(存量)，与总资产周转率同类，
    也必须对分子年化，否则中期列会显示成腰斩的效率。"""
    wb, cal = _wb(tmp_path)
    ws = wb["7_财务比率与杜邦"]
    NH = cal["_rows"]["NH"]
    row = [r for r in ws.iter_rows() if r[0].value == "固定资产周转率"]
    assert row, "找不到固定资产周转率行"
    itm_cell = row[0][1 + (NH - 1)]
    f = itm_cell.value
    factor = round(1.0 / cal["interim"]["share"], 6)
    assert isinstance(f, str) and (str(factor) in f or f"{factor:.6f}" in f), (
        f"固定资产周转率中期列未按 1/share={factor} 年化，公式为：{f}")


def test_杜邦恒等式中期列成立(tmp_path):
    """杜邦三因子/五因子分解的连乘结果必须与直接计算的 ROE 相等（中期列也不
    例外）。这是把 brief 里「保住恒等式」这条约束写成可执行断言，而不是只
    靠人读公式判断——用 formulas 引擎真正把工作簿算一遍，取「★ 恒等式校验」
    那一行在中期列的数值，断言其等于 0（浮点误差内）。
    """
    import formulas
    cal = pickle.load(open(FIX, "rb"))
    out = str(tmp_path / "t_dupont.xlsx")
    B.build(cal, out)
    rr = cal["_ratio_rows"]
    NH = cal["_rows"]["NH"]
    col_idx = 2 + (NH - 1)  # 1-based 列号：B=2 是第一个历史列，中期是第 NH 列
    from openpyxl.utils import get_column_letter as CL
    col = CL(col_idx)
    sol = formulas.ExcelModel().loads(out).finish().calculate()
    fn = os.path.basename(out)

    def G(sheet, cell):
        v = sol.get(f"'[{fn}]{sheet}'!{cell}")
        assert v is not None, f"formulas 引擎未能算出 {sheet}!{cell}"
        return float(v.value[0, 0])

    chk3 = G("7_财务比率与杜邦", f"{col}{rr['chk3']}")
    chk5 = G("7_财务比率与杜邦", f"{col}{rr['chk5']}")
    assert abs(chk3) < 1e-6, f"三因子恒等式在中期列未成立：连乘−直接计算 = {chk3}"
    assert abs(chk5) < 1e-6, f"五因子恒等式在中期列未成立：连乘−直接计算 = {chk5}"


def _interim_col(cal):
    NH = cal["_rows"]["NH"]
    return CL(2 + (NH - 1))


def _proj_col(cal, i=0):
    NH = cal["_rows"]["NH"]
    return CL(2 + NH + i)


def _eval_cell(path, sheet, cell):
    import formulas
    sol = formulas.ExcelModel().loads(path).finish().calculate()
    fn = os.path.basename(path)
    v = sol.get(f"'[{fn}]{sheet}'!{cell}")
    assert v is not None, f"formulas 引擎未能算出 {sheet}!{cell}"
    val = v.value[0, 0]
    return val.item() if hasattr(val, "item") else val


def _row_of(ws, label):
    row = [r for r in ws.iter_rows() if r[0].value == label]
    assert row, f"找不到「{label}」行"
    return row[0][0].row


def test_利息为零时显示无利息支出(tmp_path):
    """I6 实测复现：现金收益恰好抵消利息支出、财务费用净额为 0 时，IFERROR
    不会触发（0 不是错误），旧公式 `IFERROR(EBIT/0,"利润不足")` 会真的除以 0
    触发 IFERROR 从而显示「利润不足」——但真相是"没有净利息支出"，覆盖倍数
    该是无穷大，不是"利润不够付利息"。这里把有息负债利率与现金收益率都设成
    0，财务费用公式 `期初有息负债×利率 − 期初现金×现金收益率` 对任意期初值
    都精确算出 0，构造出真实的 #DIV/0! 场景。
    """
    cal = pickle.load(open(FIX, "rb"))
    cal["gen"]["irate"] = 0.0
    cal["gen"]["cash_yield"] = 0.0
    out = str(tmp_path / "t_zero_interest.xlsx")
    B.build(cal, out)
    ws = load_workbook(out)["7_财务比率与杜邦"]
    r_idx = _row_of(ws, "EBIT 利息保障倍数")
    col = _proj_col(cal, 0)
    val = _eval_cell(out, "7_财务比率与杜邦", f"{col}{r_idx}")
    assert val == "无利息支出", f"财务费用为 0 时应显示「无利息支出」，实际算出 {val!r}"


def test_EBIT为负时保留负值不显示利润不足(tmp_path):
    """I6：EBIT 为负从不触发 IFERROR（IFERROR(-5/2,"")=−2.5，Excel 照常显示
    负数）——这里把毛利率判断项压到 −90%，制造真实的深度亏损年份，同时保留
    正常的有息负债利率（财务费用 > 0），断言该格直接显示负数，而不是"利润
    不足"或空字符串。锚定默认开启会覆盖首个预测年的毛利率，这里关掉锚定
    开关，让判断项在首年也生效。
    """
    cal = pickle.load(open(FIX, "rb"))
    n = len(cal["periods"]["proj"])
    cal["judg"] = dict(cal["judg"])
    cal["judg"]["gm"] = [-0.9] * n
    out = str(tmp_path / "t_neg_ebit.xlsx")
    B.build(cal, out)
    wb = load_workbook(out)
    a = wb["1_假设"]
    m = {a.cell(rr, 1).value: rr for rr in range(1, a.max_row + 1)
         if isinstance(a.cell(rr, 1).value, str)}
    # 旧格式夹具没有季度明细、不建锚定小节，判断项首年本就生效；有开关时才关。
    if "锚定开关（1=锚定 0=按增速外推）" in m:
        a.cell(m["锚定开关（1=锚定 0=按增速外推）"], 2).value = 0
    wb.save(out)
    ws = load_workbook(out)["7_财务比率与杜邦"]
    r_idx = _row_of(ws, "EBIT 利息保障倍数")
    col = _proj_col(cal, 0)
    val = _eval_cell(out, "7_财务比率与杜邦", f"{col}{r_idx}")
    assert isinstance(val, (int, float)), f"EBIT 为负时应直接显示负数，实际算出 {val!r}"
    assert val < 0, f"毛利率 −90% 应把 EBIT 打到深度亏损，实际算出 {val}"


# ── C3（final-review-plan2a 终审）：成长性三行中期列显示隐含全年增速估计 ──

@pytest.mark.slow                # 整表公式引擎重算，单条 >20 秒（审查 2026-12-14 第 6 节）
def test_成长性三行中期列不再是荒谬的半年比全年(tmp_path):
    """终审实测复现：600183 中期列改前显示 −33.1%/−1.4%（半年直接除以上一
    整年，分子分母期间长度不同，本来就没意义），而真实 H1 同比其实是
    +50.0%/+130.4%——一家利润翻 1.3 倍的公司被显示成在萎缩。改用 ann="num"
    对分子年化后，中期列应变成正的、量级合理的隐含全年增速估计（不是真实
    同比，但至少方向与量级不再说反话）。用 formulas 引擎实算，不是 grep
    公式文本。
    """
    import formulas
    cal = pickle.load(open(FIX, "rb"))
    out = str(tmp_path / "t_growth.xlsx")
    B.build(cal, out)
    ws = load_workbook(out)["7_财务比率与杜邦"]
    col = _interim_col(cal)
    for label, lo, hi in (("营业收入增速", 0.2, 0.6), ("归母净利增速", 0.3, 2.0),
                           ("EBIT 增速", 0.3, 2.0)):
        r_idx = _row_of(ws, label)
        val = _eval_cell(out, "7_财务比率与杜邦", f"{col}{r_idx}")
        assert isinstance(val, (int, float)), f"{label} 中期列应算出数值，实际 {val!r}"
        assert lo < val < hi, (
            f"{label} 中期列={val:.4f}，改前会显示负值（腰斩/萎缩），"
            f"改后应是正的、量级合理的隐含全年增速估计")


def test_成长性三行未年化时是荒谬的负值(tmp_path):
    """对照组：证明"改前会显示反话"这件事本身是真的，而不是臆测——直接拿
    半年数除以上一整年（不年化，即改前的公式），600183 的营业收入增速会
    算出负值，尽管公司 H1 同比其实是正增长 50%。直接用 cal 里的原始财报
    数据算，不依赖 Excel 公式引擎，两条测试各自独立地钉住"改前/改后"。
    """
    cal = pickle.load(open(FIX, "rb"))
    it = cal["interim"]
    base_rev = cal["rev"][cal["periods"]["annual"][-1]]
    raw = it["rev"] / base_rev - 1   # 改前公式：半年直接除以上一整年，不年化
    assert raw < 0, f"对照：未年化的半年/整年比值应为负（改前的错误行为），实际={raw}"


# ── I3（final-review-plan2a 终审）：有息负债/EBITDA 中期列年化 ──

def test_有息负债EBITDA中期列已年化(tmp_path):
    """终审实测复现：600183 中期列未年化显示 1.03x，同口径年化后应为
    0.49x，2025A 为 0.80x——不年化时读者会看到杠杆从 0.80x 跳到 1.03x，
    年化后其实是降到 0.49x，方向都反了。排除理由曾是"它是存量÷流量而不是
    流量÷存量"，但 DSO/DIO/DPO/CCC 同样是存量÷流量×365 并且已经被
    ann="den" 纳入年化，这条理由分不清两者。"""
    import formulas
    cal = pickle.load(open(FIX, "rb"))
    out = str(tmp_path / "t_debt_ebitda.xlsx")
    B.build(cal, out)
    ws = load_workbook(out)["7_财务比率与杜邦"]
    r_idx = _row_of(ws, "有息负债 / EBITDA")
    NH = cal["_rows"]["NH"]
    itm_col = _interim_col(cal)
    f = ws.cell(r_idx, 2 + (NH - 1)).value
    factor = round(1.0 / cal["interim"]["share"], 6)
    assert isinstance(f, str) and (str(factor) in f or f"{factor:.6f}" in f), (
        f"有息负债/EBITDA 中期列未按 1/share={factor} 年化分母，公式为：{f}")
    val = _eval_cell(out, "7_财务比率与杜邦", f"{itm_col}{r_idx}")
    # 年化系数 = 1/share。2026-10-18 起 share 是「已披露营收 ÷ 季度估算的首年营收」
    # （0.446，与模型首年同口径），此前是近 4 年同期占比均值（0.4785，当时约 0.49x）。
    # 2026-12-24 起含应付债券：2026 年中期有 19.03 亿（此前漏掉，0.457 × 63.05/44.02 = 0.655）
    assert val == pytest.approx(0.655, abs=0.02), (
        f"年化后应约为 0.66x（含应付债券），实际算出 {val}")


# ── I7（final-review-plan2a 终审）：itm_block 为 None 但中期列存在时表头不能说假话 ──

def test_有中期列但缺去年同期时表头如实说明未年化(tmp_path):
    """`itm_block` 只在 `sh_hist` 非空（有去年同期数据）时才由 calibrate()
    构造；`periods.interim` 只要有已披露中期就无条件非空——次新股（或缺去年
    同期）时中期列照样存在于工作表里，但 `cal.get("interim")` 是 None。
    旧文案此时仍写"本报表无已披露中期，全部历史列均为整年数据"，是一句假话：
    表里明明有一列中期数据。改后要如实说明"有中期列、但未年化、不可比"。
    """
    cal = pickle.load(open(FIX, "rb"))
    cal = copy.deepcopy(cal)
    assert cal["periods"].get("interim"), "前提：夹具本身确有已披露中期"
    cal["interim"] = None   # 模拟 sh_hist 为空（次新股/缺去年同期）时 calibrate 的产出
    out = str(tmp_path / "t_no_itm_block.xlsx")
    B.build(cal, out)
    ws = load_workbook(out)["7_财务比率与杜邦"]
    hdr_text = str(ws.cell(3, 1).value)
    assert "无已披露中期" not in hdr_text, (
        f"中期列明明存在，表头却说'无已披露中期'——遗漏必须可见，不能含糊带过。实际：{hdr_text}")
    assert "未" in hdr_text and "年化" in hdr_text and "不可比" in hdr_text, (
        f"应如实说明'有中期列但未年化、与年报列不可比'，实际：{hdr_text}")


# ── I8（final-review-plan2a 终审）：ROE 批注不能声称"与年报列口径可比" ──

def test_ROE批注不再声称与年报列口径可比(tmp_path):
    """年化因子取自【营收】的中期占比，而 ROE 的分子是【利润】——两者的
    季节性分布不同（年末计提奖金、研发下半年集中，H1 利润率系统性偏高），
    拿营收进度去年化利润会把这份错配悄悄抹平成一句"口径可比"。600183 实测：
    ROE 中期列 39.00%，年报量级约 13–15%。批注必须改成如实的"未校正利润的
    季节性分布"，ROA/ROIC 是同一类错配，一并处理。"""
    cal = pickle.load(open(FIX, "rb"))
    out = str(tmp_path / "t_roe_note.xlsx")
    B.build(cal, out)
    ws = load_workbook(out)["7_财务比率与杜邦"]
    NH = cal["_rows"]["NH"]
    for label in ("ROE（归母，平均净资产）", "ROA（净利润 / 平均总资产）", "ROIC（税后 / 投入资本）"):
        r_idx = _row_of(ws, label)
        cell = ws.cell(r_idx, 2 + (NH - 1))
        assert cell.comment is not None, f"{label} 中期列应有批注"
        text = cell.comment.text
        assert "与年报列口径可比" not in text, (
            f"{label} 批注不应再声称'与年报列口径可比'：{text}")
        assert "未校正利润" in text or "季节性分布" in text, (
            f"{label} 批注应如实提示未校正利润/EBIT 的季节性分布：{text}")


def test_历史ROIC用公司实际税率_不用终值税率(tmp_path):
    """终值税率默认 25% 只管永续期；拿它算历史 ROIC 会把 15% 税率的公司整体压低（2026-12-24）。"""
    cal = pickle.load(open(FIX, "rb"))
    out = str(tmp_path / "t_tax.xlsx")
    B.build(cal, out)
    wb = load_workbook(out)
    d = {str(wb["5_DCF"].cell(r, 1).value): r for r in range(1, 40)}
    tx = next(v for k, v in d.items() if k.startswith("实际所得税率"))
    ws = wb["7_财务比率与杜邦"]
    for label in ("ROIC（报表口径）", "FCFF / 税后EBIT"):
        assert f"$B${tx})" in ws.cell(_row_of(ws, label), 4).value
