"""政策方向：看政策利率最近一次变动，不看期限利差的平坦与陡峭（第三批第 3 项）。"""
from __future__ import annotations

from datetime import date
from decimal import Decimal as D

import pytest

from ir_agent import cycle, macro_view as MV
from ir_agent.ledger import Fact, FactLedger, Method

AS_OF = date(2026, 12, 15)
FED = "rate.fed_upper"


def _led(**series):
    led = FactLedger()
    for key, points in series.items():
        for d, v in points:
            led.put(Fact(key=key.replace("__", "."), value=D(v), unit="ratio", period=d, as_of=date.fromisoformat(d),
                         source_id="t", method=Method.REPORTED))
    return led


# 2026 年实例：前一年秋天三次降息，之后两次加息。「十二个月净变动」会读成宽松
FED_PATH = [("2025-09-18", "0.0425"), ("2025-10-30", "0.0400"), ("2025-12-11", "0.0375"), ("2026-08-30", "0.0375"), ("2026-09-17", "0.0400"), ("2026-12-10", "0.0425")]


def _v(stance):
    return MV.MacroView(stance=MV.Stance(stance))


def test_看最近一次变动_不看十二个月净变动():
    got = cycle.policy_direction(_led(rate__fed_upper=FED_PATH), date(2026, 10, 1))
    assert [(s.name, s.way) for s in got.signals] == [("联邦基金利率目标上限", "收紧")]
    assert cycle.policy_direction(_led(rate__fed_upper=FED_PATH), date(2026, 3, 1)).signals[0].way == "宽松"


def test_不看以后的变动():
    got = cycle.policy_direction(_led(rate__fed_upper=FED_PATH), date(2026, 9, 1))
    assert got.signals[0].way == "宽松"


def test_一年内没有变动_没有方向():
    led = _led(rate__lpr_1y=[("2025-04-20", "0.031"), ("2025-05-20", "0.030"), ("2026-11-20", "0.030")])
    got = cycle.policy_direction(led, AS_OF)
    assert [s.way for s in got.signals] == [""] and MV.cross_check(_v("宽松"), led, AS_OF) == []


def test_准备金率也算_与利率方向不一致时要求说明():
    led = _led(rate__lpr_1y=[("2026-05-20", "0.030"), ("2026-08-20", "0.029"), ("2026-11-20", "0.029")],
               rate__rrr_large=[("2025-05-07", "0.09"), ("2026-10-07", "0.095")])
    got = cycle.policy_direction(led, AS_OF)
    assert [s.way for s in got.signals] == ["宽松", "收紧"]
    x, = MV.cross_check(_v("宽松"), led, AS_OF)
    assert "不一致" in x and "更看重哪一个" in x


def test_全部相反才提示_中性不提示():
    led = _led(rate__fed_upper=FED_PATH)
    x, = MV.cross_check(_v("宽松"), led, AS_OF)
    assert "方向相反" in x and "上调" in x
    assert MV.cross_check(_v("收紧"), led, AS_OF) == [] and MV.cross_check(_v("中性"), led, AS_OF) == []


@pytest.mark.parametrize("ten, two, way", [("0.020", "0.026", "收紧"), ("0.022", "0.020", ""), ("0.030", "0.020", "")])
def test_期限利差只有倒挂才给方向(ten, two, way):
    days = ("2026-12-10", "2026-12-11")
    led = _led(rate__cgb_10y=[(d, ten) for d in days], rate__cgb_2y=[(d, two) for d in days],
               rate__lpr_1y=[("2026-05-20", "0.030"), ("2026-12-20", "0.030")])
    assert next(s.way for s in cycle.policy_direction(led, AS_OF).signals if "利差" in s.name) == way
    us = _led(macro__term_spread=[(d, str(D(ten) - D(two))) for d in days], rate__fed_upper=FED_PATH)
    assert next(s.way for s in cycle.policy_direction(us, AS_OF).signals if "利差" in s.name) == way


def test_利差平坦不再说宽松有误():
    """七份 A 股旧稿写宽松，利差平坦，全被旧规则判成方向相反。"""
    days = ("2026-12-10", "2026-12-11")
    led = _led(rate__cgb_10y=[(d, "0.0168") for d in days], rate__cgb_2y=[(d, "0.0124") for d in days],
               rate__lpr_1y=[("2025-05-20", "0.030"), ("2026-11-20", "0.030")])
    assert MV.cross_check(_v("宽松"), led, AS_OF) == []


def test_取不到政策利率_写明没有核对():
    assert MV.cross_check(_v("宽松"), FactLedger(), AS_OF) == ["没有核对政策方向：取不到政策利率"]
    stale = _led(rate__fed_upper=[("2025-09-18", "0.0425"), ("2026-01-02", "0.0375")])      # 序列断更：不能当作「没有变动」
    assert "取不到" in MV.cross_check(_v("宽松"), stale, AS_OF)[0]


def test_给撰写者和审核者看的几行_没有裸数字():
    from ir_agent.citation import audit_bare_numbers
    led = _led(rate__fed_upper=FED_PATH)
    txt = cycle.policy_direction(led, AS_OF).for_prompt()
    assert "[[rate.fed_upper@2026-12-10]]" in txt and "上调" in txt and audit_bare_numbers(txt) == []
    assert audit_bare_numbers("；".join(MV.cross_check(_v("宽松"), led, AS_OF))) == []


def test_周期打分用的利差形态不变():
    days = ("2026-12-10", "2026-12-11")
    led = _led(rate__cgb_10y=[(d, "0.022") for d in days], rate__cgb_2y=[(d, "0.020") for d in days])
    assert cycle.policy_shape(led, AS_OF) == ("平坦", "收紧")


# ── 取数 ──
def test_A股_LPR与准备金率(monkeypatch):
    from ir_agent.sources import macro as M
    rows = {"RPTA_WEB_RATE": [{"TRADE_DATE": "2026-12-21 00:00:00", "LPR1Y": 3, "LPR5Y": 3.5},
                              {"TRADE_DATE": "2025-04-21 00:00:00", "LPR1Y": 3.1, "LPR5Y": 3.6},
                              {"TRADE_DATE": "2013-10-25 00:00:00", "LPR1Y": None}],
            "RPT_ECONOMY_DEPOSIT_RESERVE": [{"REPORT_DATE": "2025-05-07 00:00:00", "INTEREST_RATE_BB": 9.5, "INTEREST_RATE_BA": 9},
                                            {"REPORT_DATE": "2024-09-27 00:00:00", "INTEREST_RATE_BB": 10, "INTEREST_RATE_BA": 9.5}]}
    monkeypatch.setattr(M, "_get", lambda rep, size, sort="REPORT_DATE": rows[rep])
    got = {(f.key, f.period): (f.value, f.as_of) for f in M.fetch_policy()}
    assert got[("rate.lpr_1y", "2026-12-21")] == (D("0.03"), date(2026, 12, 21))
    assert got[("rate.rrr_large", "2025-05-07")][0] == D("0.09") and len(got) == 4


def test_美股_只留起点_变动与最新一天(monkeypatch, tmp_path):
    fred = pytest.importorskip("ir_agent.sources.fred")
    days = [(date(2026, 9, 15), D("3.75")), (date(2026, 9, 16), D("3.75")), (date(2026, 9, 17), D("4.00")), (date(2026, 9, 18), D("4.00")),
            (date(2026, 9, 19), D("4.00"))]
    monkeypatch.setattr(fred, "_history", lambda sid, a, b, store: (days, "fred_x"))
    got = fred.fetch_policy_rate(date(2026, 9, 19), None)
    assert [(f.key, f.period, f.value) for f in got] == [(FED, "2026-09-15", D("0.0375")), (FED, "2026-09-17", D("0.04")), (FED, "2026-09-19", D("0.04"))]
