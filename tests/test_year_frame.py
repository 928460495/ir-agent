"""#4（2026-12-02）：告诉模型第 0 年、第 1 年是什么。

NVDA-1127：方法论审核者建议「首年起点取最新季度 74.8%」，把季度水平当成了第 1 年的起点 —— 三处提示
（方法论撰写与审核、辩论②、阶段③）都没写第 0 年 = 基期全年、第 1 年 = 下一全年。不联网。"""
from __future__ import annotations

import inspect
from datetime import date
from pathlib import Path

import pytest

from ir_agent import assume, dcf, full, methodology, stance

ASHARE_DCF = Path(__file__).resolve().parent.parent / "ashare-dcf"


def _anchor_interim(itm):
    """本仓没有 us-dcf：用 A 股同一条规则函数（ashare_calibrate.quarterly_estimate）生成中期块。"""
    import sys
    sys.path.insert(0, str(ASHARE_DCF))
    import ashare_calibrate as AC
    q, why = AC.quarterly_estimate(itm["q_prev_rev"], itm["q_prev_cogs"], itm["q_cur_rev"], itm["q_cur_cogs"])
    return {**itm, **q}, why or None


NV_Q = dict(q_prev_rev=[44062, 46743, 57006, 68127], q_prev_cogs=[17394, 12890, 15157, 17034],
            q_cur_rev=[81615, 96221], q_cur_cogs=[20458, 24079])


def _cal_nv(interim=True, skip=None):
    it, _ = _anchor_interim({**NV_Q, "label": "前 2 个季度"}) if interim else (None, None)
    cal = {"periods": {"annual": ["2026-01-25"], "labels": ["FY2026A"],
                       "proj": ["FY2027E", "FY2028E", "FY2029E"]},
           "rev": {"2026-01-25": 215938.0}, "cogs": {"2026-01-25": 62475.0}, "interim": it}
    if skip:
        cal["interim"] = {**NV_Q, "fy_rev": None, "fy_cogs": None}
        cal["interim_skip"] = skip
    return cal


def test_有锚定时写基期全年数值与锚定值():
    s = assume.year_frame_note(_cal_nv(), us=True)
    assert "第 0 年 = 基期全年 FY2026" in s and "215,938 百万美元" in s and "71.07%" in s
    assert "第 1 年 = FY2027 全年" in s and "Q1–Q2" in s and "74.96%" in s and "95.84%" in s
    assert "全年相对上一全年" in s and "最新季度的水平不是第 1 年的起点" in s


def test_无已公布季度时第1年按判断填():
    s = assume.year_frame_note(_cal_nv(interim=False), us=True)
    assert "第 1 年按判断填写" in s and "第 0 年 = 基期全年 FY2026" in s


def test_不锚定时写原因():
    s = assume.year_frame_note(_cal_nv(skip="营收年初至今同比 +260% 超出合理范围"), us=True)
    assert "营收年初至今同比 +260% 超出合理范围" in s and "第 1 年按判断填写" in s


def test_A股金额用亿元():
    cal = _cal_nv(interim=False)
    cal["rev"] = {"2026-01-25": 284.3113845944}
    cal["cogs"] = {"2026-01-25": 200.0}
    assert "284.31 亿元" in assume.year_frame_note(cal, us=False)


def test_cal缺失时只给定义句不带数值():
    s = assume.year_frame_note(None, us=False)
    assert "第 0 年 = 基期全年" in s and "亿元" not in s and "全年相对上一全年" in s


def test_三处提示出现同一段():
    s = assume.year_frame_note(_cal_nv(), us=True)
    assert s in methodology.build_prompt("半导体", "NVDA", year_frame=s)
    p = methodology.build_prompt("半导体", "NVDA", facts="事实甲", year_frame=s)
    assert p.index(s) < p.index("【可用事实】")
    assert stance.factor_brief(None, year_frame=s).startswith("**年份口径**\n" + s)
    judg = {"g_stats": (0.1, 0.05, 0.0, 0.2), "gm_stats": (0.7, 0.01, 0.6, 0.75), "gm_hist": [0.71], "cagr3": 0.5}
    assert s in assume.build_prompt(judg, ["FY2027E", "FY2028E"], "ctx", us=True, year_frame=s)


def test_阶段二校准失败不中断_只给定义句(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(dcf, "calibrate_only",
                        lambda *a, **k: (_ for _ in ()).throw(dcf.DcfUnavailable("缺快照")))
    r = SimpleNamespace(code="600183", ledger=None, sec_meta={}, store=None)
    s = full._year_frame("600183", r, date(2026, 11, 27))
    assert "第 0 年 = 基期全年" in s and "亿元" not in s


def test_阶段二与阶段三都把年份口径交给提示词():
    src = inspect.getsource(full)
    assert src.count("year_frame=") >= 4         # 方法论、辩论②（两处路径）、阶段③


# ── 平衡点年份由代码定（spec 2026-12-03-debate-materials (b)）────────────────
def test_balance_year():
    assert assume.balance_year(True) == 2 and assume.balance_year(False) == 1


def test_balance_year_note_anchored():
    s = assume.balance_year_note(_cal_nv())
    assert "平衡点年份" in s and "第 2 年（FY2028）" in s and "锚定" in s


def test_balance_year_note_not_anchored():
    assert "第 1 年（FY2027）" in assume.balance_year_note(_cal_nv(interim=False))
    s = assume.balance_year_note(None)
    assert "第 1 年" in s and "（" not in s


def test_stance_b_brief_has_balance_year():
    """只给辩论②：方法论预研不填平衡点，加了反而让它以为分解式只管某一年。"""
    src = inspect.getsource(full)
    line = next(l for l in src.splitlines() if "brief=stance.factor_brief(meth" in l)
    assert "balance_year_note(" in line
    meth_call = src[src.index("_research_methodology(code, r, out"):]
    assert "balance_year_note(" not in meth_call[:meth_call.index(")")]


def test_fill_balance_year_note():
    """终审 I1：阶段③ 填写者看到的是「对照哪一年」，不是「填哪一年」。"""
    s = assume.balance_year_note(_cal_nv(), role="fill")
    assert "第 2 年（FY2028）" in s and "只与该年的中性档对照" in s and "平衡值一律填" not in s


def test_stage3_year_frame_has_balance_year():
    src = inspect.getsource(full)
    line = next(l for l in src.splitlines() if "year_frame=assume.year_frame_note(cal, us=False)" in l)
    assert 'balance_year_note(cal, role="fill")' in line
