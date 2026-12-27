# -*- coding: utf-8 -*-
"""首个预测年按季度估算（2026-10-18，取代「已披露 ÷ 历史同期占比」的三档锚定）。

**为什么改。** 牧原股份 2026 中报：旧规则用近 4 年上半年占全年比重的均值
（0.44）反推全年营收约 1346 亿元，而按三季度销售简报与四季度量价推算只有约
1185 亿元——高估 13.6%，且首年是后续年份复合的基数，高估一路传到估值。周期
股的上半年占比随价格周期大幅摆动（牧原近 4 年 0.355～0.530），历史均值不可靠。

**新规则（用户决定）。** 已公布的季度用实际；未公布的季度 = 去年同季 ×
（1 + 最近一季同比，逐季打九折），营收与营业成本各用各的同比；首年三档
相同——它是实际 + 机械外推，不是判断，情景分化从第 2 年开始。
"""
import os, sys
import pandas as pd
import pytest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ashare_calibrate as C

# 牧原股份（002714）单季，亿元。2025 四季全年；2026 已公布 Q1、Q2。
MY_PREV_REV = [360.6, 404.0, 353.3, 323.5]
MY_PREV_COGS = [289.2, 318.5, 300.8, 276.1]
MY_CUR_REV = [298.9, 295.2]
MY_CUR_COGS = [283.5, 320.0]


class TestSingleQuarters:
    def test_累计口径相减得单季(self):
        assert C.single_quarters([100, 250, 330, 500]) == [100, 150, 80, 170]

    def test_缺一个累计值_该季及之后都算不出(self):
        assert C.single_quarters([100, None, 330, 500]) == [100, None, None, None]

    def test_本年只到中报(self):
        assert C.single_quarters([100, 250, None, None]) == [100, 150, None, None]


class TestAnchorQuarterly:
    def test_未公布季度跟着最近一季_营收与成本各用各的(self):
        r = C.anchor_quarterly(MY_PREV_REV, MY_PREV_COGS, MY_CUR_REV, MY_CUR_COGS)
        g, c = 295.2 / 404.0 - 1, 320.0 / 318.5 - 1
        assert r["k"] == 2 and (r["g_rev"], r["g_cogs"]) == pytest.approx((g, c))
        assert r["est_rev"] == pytest.approx([298.9, 295.2, 353.3 * (1 + g * 0.9), 323.5 * (1 + g * 0.81)])
        assert r["est_cogs"] == pytest.approx([283.5, 320.0, 300.8 * (1 + c * 0.9), 276.1 * (1 + c * 0.81)])
        assert r["fy_rev"] == pytest.approx(sum(r["est_rev"])) and r["fy_cogs"] == pytest.approx(sum(r["est_cogs"]))

    def test_一季报也能估算(self):
        r = C.anchor_quarterly(MY_PREV_REV, MY_PREV_COGS, [298.9], [283.5])
        g = 298.9 / 360.6 - 1
        assert r["k"] == 1 and r["fy_rev"] == pytest.approx(
            298.9 + sum(x * (1 + g * 0.9 ** j) for j, x in enumerate((404.0, 353.3, 323.5), 1)))

    def test_三季报只外推第四季(self):
        r = C.anchor_quarterly(MY_PREV_REV, MY_PREV_COGS, [298.9, 295.2, 280.0], [283.5, 320.0, 300.0])
        assert r["k"] == 3 and r["est_rev"][3] == pytest.approx(323.5 * (1 + (280.0 / 353.3 - 1) * 0.9))

    @pytest.mark.parametrize("prev_rev", [[360.6, None, 353.3, 323.5], [360.6, 404.0, 353.3, None]])
    def test_去年缺任一季度_不锚定(self, prev_rev):
        assert C.anchor_quarterly(prev_rev, MY_PREV_COGS, MY_CUR_REV, MY_CUR_COGS) is None

    def test_本年缺已公布季度_不锚定(self):
        assert C.anchor_quarterly(MY_PREV_REV, MY_PREV_COGS, [], []) is None
        assert C.anchor_quarterly(MY_PREV_REV, MY_PREV_COGS, [298.9, None], [283.5, 320.0]) is None

    def test_去年同期合计不为正_不锚定(self):
        assert C.anchor_quarterly([0, 0, 1, 1], MY_PREV_COGS, [5, 5], MY_CUR_COGS) is None


def _inc(rows: dict) -> pd.DataFrame:
    """利润表：索引为报告日 YYYYMMDD，列为科目，值以元计（与 fetch_statements 同形）。"""
    return pd.DataFrame.from_dict(rows, orient="index")


class TestInterimBlock:
    """calibrate 的中期块：由利润表的累计口径构造，写出季度明细与首年估算。"""

    def _inc_my(self):
        yi = 1e8
        cum = lambda q: [sum(q[:i + 1]) for i in range(len(q))]
        pr, pc = cum(MY_PREV_REV), cum(MY_PREV_COGS)
        cr, cc = cum(MY_CUR_REV), cum(MY_CUR_COGS)
        rows = {f"2025{e}": {"营业总收入": pr[i] * yi, "营业成本": pc[i] * yi}
                for i, e in enumerate(C.QUARTER_ENDS)}
        rows |= {f"2026{e}": {"营业总收入": cr[i] * yi, "营业成本": cc[i] * yi}
                 for i, e in enumerate(C.QUARTER_ENDS[:2])}
        return _inc(rows)

    def test_中期块含季度明细与首年估算(self):
        it = C.interim_block(self._inc_my(), "20260630")
        # 金额以亿元计（D.val 已换算），与 calibrate 其余各项同口径。
        assert it["period"] == "20260630" and it["label"] == "半年报" and it["k"] == 2
        assert it["rev"] == pytest.approx(298.9 + 295.2)
        assert it["cogs"] == pytest.approx(283.5 + 320.0)
        assert it["q_prev_rev"] == pytest.approx(MY_PREV_REV)
        assert it["q_cur_rev"] == pytest.approx(MY_CUR_REV)
        assert it["fy_rev"] == pytest.approx(1114.6, abs=1)
        # 已披露期占全年的隐含比重：中期列年化（比率表）仍按它的倒数年化。
        assert it["share"] == pytest.approx(it["rev"] / it["fy_rev"])
        assert "share3" not in it and "gm_rest3" not in it

    def test_缺去年同季_中期块为空(self):
        inc = self._inc_my().drop(index="20250930")
        assert C.interim_block(inc, "20260630") is None


class TestGuards:
    """终审（2026-10-19）：防护太薄时会静默锚定出荒谬的首年——去年某季为负（报表
    追溯重述后「全年 − 前三季」可能为负）、本年已公布季度为负、去年同季基数极小。
    参与计算的季度一律须为正；年初至今同比须在 -75%～+200% 之内（用户决定）。"""

    def test_去年某季为负_不锚定_写明哪一季(self):
        q, why = C.quarterly_estimate([10, -50, 60, 70], [5] * 4, [20], [6])
        assert q is None and "去年 Q2" in why and "不为正" in why

    def test_本年已公布季度为负_不锚定(self):
        q, why = C.quarterly_estimate([10, 20, 30, 40], [5] * 4, [-5], [6])
        assert q is None and "本年 Q1" in why

    def test_营收同比超出上限_不锚定(self):
        q, why = C.quarterly_estimate([0.1, 20, 30, 40], [5] * 4, [10], [6])
        assert q is None and "营收年初至今同比" in why and "+200%" in why

    def test_营业成本同比低于下限_不锚定(self):
        q, why = C.quarterly_estimate(MY_PREV_REV, [100, 300, 300, 300], [300.0], [20.0])
        assert q is None and "营业成本年初至今同比" in why and "-75%" in why

    @pytest.mark.parametrize("cur", [[29.0], [3.0]])        # +190%、-70%：边界之内
    def test_同比在范围内照常锚定(self, cur):
        q, why = C.quarterly_estimate([10, 20, 30, 40], [5] * 4, cur, [5.0])
        assert q is not None and why == ""

    def test_anchor_quarterly与带原因的版本一致(self):
        a = C.anchor_quarterly(MY_PREV_REV, MY_PREV_COGS, MY_CUR_REV, MY_CUR_COGS)
        b, why = C.quarterly_estimate(MY_PREV_REV, MY_PREV_COGS, MY_CUR_REV, MY_CUR_COGS)
        assert a == b and why == ""


class TestInterimBlockWhy:
    def test_缺去年同季_写明年份与季度(self):
        inc = TestInterimBlock()._inc_my().drop(index="20250930")
        it, why = C.interim_block_why(inc, "20260630")
        assert it is None and "2025" in why and "Q3" in why

    def test_正常时原因为空(self):
        it, why = C.interim_block_why(TestInterimBlock()._inc_my(), "20260630")
        assert it is not None and why == ""


# ── 去年同季一次性项目（2026-12-02，NVDA-1127）──────────────────────────────
# 去年参与年初至今同比的某季毛利率，与去年其余三季合计相差 > 5pp、且与本年同季也相差 > 5pp，判为一次性项目：
# 营收照旧按同比外推，未公布季度的营业成本 = 估算营收 ×（1 − 本年已公布季度合计毛利率）。

# NVDA 单季（百万美元，取自 out/NVDA-1127 工作簿第三节）：去年 Q1 毛利率 60.5%（其余三季 73.8%）
NV = dict(pr=[44062, 46743, 57006, 68127], pc=[17394, 12890, 15157, 17034],
          cr=[81615, 96221], cc=[20458, 24079])

# 历史五家：季度数抄自各自工作簿第三节，fy_rev / fy_cogs 是改规则之前的函数结果（冻结值）
HIST_CASES = [
    {'name': '德赛西威', 'pr': [67.9196, 78.5226, 76.9233, 102.2063], 'cr': [64.9518, 84.0577], 'pc': [53.9822, 62.6923, 62.6864, 84.1289], 'cc': [52.8731, 67.7105], 'fy_rev': 331.2794476735531, 'fy_cogs': 272.3178470640971},
    {'name': '牧原', 'pr': [360.6124, 404.0152, 353.2725, 323.5496], 'cr': [298.9367, 295.1664], 'pc': [289.2159, 318.5244, 300.8145, 276.0558], 'cc': [283.4759, 319.9881], 'fy_rev': 1119.9827671196672, 'fy_cogs': 1176.2752134725968},
    {'name': '生益', 'pr': [56.1137, 70.6853, 79.3366, 78.1758], 'cr': [81.4146, 108.8416], 'pc': [42.3092, 51.7048, 57.0077, 58.0248], 'cc': [58.536, 73.3262], 'fy_rev': 426.5964761605375, 'fy_cogs': 293.20453754015364},
    {'name': '茅台', 'pr': [506.0096, 387.884, 390.6435, 403.8439], 'cr': [539.0925, 367.9401, 402.6748], 'pc': [40.6143, 37.1606, 34.0648, 37.0831], 'cc': [55.2073, 39.5303, 41.7196], 'fy_rev': 1721.4645569360355, 'fy_cogs': 181.70281486949625},
    {'name': 'AAPL', 'pr': [124300.0, 95359.0, 94036.0, 102466.0], 'pc': [66025.0, 50492.0, 50318.0, 54125.0], 'cr': [143756.0, 111184.0, 109417.0], 'cc': [74525.0, 56403.0, 54647.0], 'fy_rev': 483371.343110346, 'fy_cogs': 245779.67452872597},
]


def test_一次性项目阈值是五个百分点():
    assert C.ONE_OFF_PP == 0.05


def test_去年同季有一次性项目时成本按本年已公布毛利率外推():
    q, why = C.quarterly_estimate(NV["pr"], NV["pc"], NV["cr"], NV["cc"], ytd=True)
    assert why == "" and q["cogs_mode"] == "ytd_gm"
    assert [o["q"] for o in q["one_off"]] == [1]
    assert q["one_off"][0]["gm"] == pytest.approx(0.605238, abs=1e-6)
    assert q["one_off"][0]["rest_gm"] == pytest.approx(0.737712, abs=1e-6)
    assert q["one_off"][0]["cur_gm"] == pytest.approx(0.749335, abs=1e-6)
    assert q["gm_ytd"] == pytest.approx(0.749561, abs=1e-6)
    assert 1 - q["fy_cogs"] / q["fy_rev"] == pytest.approx(0.749561, abs=1e-6)
    assert q["fy_rev"] == pytest.approx(422901.27, abs=0.01)       # 营收外推不变


@pytest.mark.parametrize("case", HIST_CASES, ids=[c["name"] for c in HIST_CASES])
def test_历史五家不触发且结果逐位不变(case):
    q, _ = C.quarterly_estimate(case["pr"], case["pc"], case["cr"], case["cc"], ytd=True)
    assert q["cogs_mode"] == "yoy" and q["one_off"] == []
    assert (q["fy_rev"], q["fy_cogs"]) == (case["fy_rev"], case["fy_cogs"])


def test_强季节性_本年同季同样偏离时不触发():
    pr, pc = [100, 100, 100, 100], [40, 60, 60, 60]                 # 去年 Q1 60%，其余 40%
    q, _ = C.quarterly_estimate(pr, pc, [110], [45], ytd=True)                # 本年 Q1 59%：同样偏离
    assert q["cogs_mode"] == "yoy" and q["one_off"] == []


@pytest.mark.parametrize("k", [1, 3])
def test_k为1和3时识别照常(k):
    pr, pc = [100, 100, 100, 100], [50, 30, 30, 30]                 # 去年 Q1 50%，其余 70%
    q, _ = C.quarterly_estimate(pr, pc, [120] * k, [36] * k, ytd=True)        # 本年各季 70%
    assert q["cogs_mode"] == "ytd_gm" and [o["q"] for o in q["one_off"]] == [1]
    assert 1 - q["fy_cogs"] / q["fy_rev"] == pytest.approx(0.70)


def test_只检查参与同比的季度_去年未公布季度的偏离不触发():
    pr, pc = [100, 100, 100, 100], [30, 30, 30, 50]                 # 去年 Q4 50%，其余 70%
    q, _ = C.quarterly_estimate(pr, pc, [120, 120], [36, 36], ytd=True)
    assert q["cogs_mode"] == "yoy"


# ── 现行规则（2026-12-27）：营收与营业成本各按最近一季同比，逐季打九折 ──
def test_现行规则_最近一季同比逐季打折_营收与成本各用各的():
    q, why = C.quarterly_estimate([100, 110, 120, 130], [60, 66, 72, 78], [110, 132], [66, 72.6])
    assert why == "" and q["fade"] == C.FADE == 0.9 and q["cogs_mode"] == "yoy"
    assert (q["g_rev"], q["g_cogs"]) == pytest.approx((0.2, 0.1))
    assert q["est_rev"] == pytest.approx([110, 132, 120 * 1.18, 130 * 1.162])
    assert q["est_cogs"] == pytest.approx([66, 72.6, 72 * 1.09, 78 * 1.081])


def test_现行规则_周期反转时跟着最近一季走():
    pr, pc = [100] * 4, [70] * 4
    now, _ = C.quarterly_estimate(pr, pc, [70, 130], [49, 91])            # 第 1 季 −30%，第 2 季 +30%
    old, _ = C.quarterly_estimate(pr, pc, [70, 130], [49, 91], ytd=True)
    assert old["fy_rev"] == pytest.approx(400) and now["fy_rev"] == pytest.approx(200 + 127 + 124.3)


def test_现行规则_最近一季同比过大时不锚定():
    q, why = C.quarterly_estimate([100, 10, 100, 100], [50, 5, 50, 50], [100, 100], [50, 50])
    assert q is None and "营收最近一季同比 +900.0% 超出" in why
