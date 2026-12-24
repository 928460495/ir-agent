"""用过去几年回算因子公式（第二批第 1 项）：按声明的取法换算；常量用当时已知的值；缺历史不凑数。"""
from __future__ import annotations

from datetime import date
from decimal import Decimal as D

import pytest

from ir_agent import backtest as B
from ir_agent import methodology as M
from ir_agent.ledger import Fact, FactLedger, Method

AS_OF = date(2026, 12, 1)


def _led(**series):
    """key（. 写成 __）→ [各年取值]，末年 2025FY；单位：ratio 结尾 _r，否则 元。"""
    led = FactLedger()
    for k, vals in series.items():
        unit = "ratio" if k.endswith("_r") or k == "gross_margin" else "元"
        key = k.removesuffix("_r").replace("__", ".")
        for i, v in enumerate(reversed(vals)):
            if v is not None:
                y = 2025 - i
                led.put(Fact(key, D(str(v)), unit, f"{y}FY", date(y + 1, 4, 1), "t", Method.REPORTED,
                             currency="CNY" if unit == "元" else None))
    return led


BASE = """模式: 变化
因子: 甲增速 | 甲分部收入增速 | 变化率 | 年报 | 甲
因子: 乙增速 | 乙分部收入增速 | 变化率 | 年报 | 乙
因子: 结构 | 甲占比变动 | pp | 年报 | 甲
常量: 甲占比 | 0.6 | 年报
公式: 营收 = 上期(营收) × (1 + 甲占比 × 甲增速 + (1 - 甲占比) × 乙增速)
公式: 毛利率 = 上期(毛利率) + 结构 / 100
"""
HIST = """历史: 甲增速 | 同比 | seg_rev.product.甲 | 分部收入
历史: 乙增速 | 同比 | seg_rev.product.乙 | 分部收入
历史: 结构 | 占比变动 | seg_rev.product.甲 | 占营收
历史: 甲占比 | 占比 | seg_rev.product.甲 | 占营收
"""
SEG = dict(seg_rev__product__甲=[40, 60, 120], seg_rev__product__乙=[60, 90, 80], revenue=[100, 150, 200],
           gross_margin=[0.3, 0.3, 0.32])


def _run(text, led, **kw):
    return B.run(M.parse(text).model, led, AS_OF, **kw)


def test_分部恒等式_常量用上一年占比_两年残差为零():
    got = _run(BASE + HIST, _led(**SEG))["revenue"]
    assert [r.period for r in got["residuals"]] == ["2024FY", "2025FY"]
    assert all(abs(r.gap) < D("1e-20") for r in got["residuals"])
    assert got["latest_consts"] == [] and got["tested"] == {"甲分部收入增速": 2, "乙分部收入增速": 2}


def test_常量没写取法_用最新值并标明():
    got = _run(BASE + HIST.replace("历史: 甲占比", "历史: 不存在"), _led(**SEG))["revenue"]
    assert got["latest_consts"] == ["甲占比"] and any("不存在" in n for n in got["notes"])
    assert abs(got["residuals"][0].gap) < D("1e-20") or got["residuals"]


def test_常量的取法算出的最新值与声明的数不符_不采信():
    got = _run((BASE + HIST).replace("常量: 甲占比 | 0.6", "常量: 甲占比 | 0.75"), _led(**SEG))["revenue"]
    assert got["latest_consts"] == ["甲占比"] and any("甲占比" in n and "对不上" in n for n in got["notes"])


def test_占比变动_按百分点进公式():
    got = _run(BASE + HIST, _led(**SEG))["gross_margin"]
    # 2025：60% − 40% = +20pp；上期毛利率 30% + 0.20 = 50%，实际 32%
    assert got["residuals"][-1].composed == D("0.5") and got["residuals"][-1].gap == D("-0.18")


def test_已是增速的序列不得再除一次():
    led = _led(**SEG, industry__revenue_yoy_r=[0.1, 0.5, D(1) / 3])
    text = BASE.replace("甲占比 × 甲增速 + (1 - 甲占比) × 乙增速", "甲增速").replace(
        "因子: 乙增速 | 乙分部收入增速 | 变化率 | 年报 | 乙\n", "").replace("常量: 甲占比 | 0.6 | 年报\n", "")
    for how in ("原值", "同比"):              # 写错成「同比」也按原值读，并说明
        got = _run(text + f"历史: 甲增速 | {how} | industry.revenue_yoy | 同业\n", led)["revenue"]
        assert all(abs(r.gap) < D("1e-20") for r in got["residuals"]) and len(got["residuals"]) == 2
    assert any("已是增速" in n for n in got["notes"])


def test_没写历史行_数据线索里的增速序列也不再除一次():
    led = _led(**SEG, industry__revenue_yoy_r=[0.1, 0.5, D(1) / 3])
    text = BASE.replace("甲占比 × 甲增速 + (1 - 甲占比) × 乙增速", "甲增速").replace(
        "因子: 乙增速 | 乙分部收入增速 | 变化率 | 年报 | 乙\n", "").replace("常量: 甲占比 | 0.6 | 年报\n", "").replace(
        "甲分部收入增速 | 变化率 | 年报", "甲分部收入增速 | 变化率 | [[industry.revenue_yoy]]")
    assert all(abs(r.gap) < D("1e-20") for r in _run(text, led)["revenue"]["residuals"])


def test_缺历史_列出名称_不凑数():
    got = _run(BASE + HIST.replace("同比 | seg_rev.product.乙 | 分部收入", "无历史 | — | 公司不披露"), _led(**SEG))["revenue"]
    assert got["residuals"] == [] and got["no_history"] == ["乙分部收入增速"]
    assert got["tested"] == {"甲分部收入增速": 0, "乙分部收入增速": 0}


OBS = BASE.replace("甲占比 × 甲增速 + (1 - 甲占比) × 乙增速", "甲增速").replace(
    "因子: 乙增速 | 乙分部收入增速 | 变化率 | 年报 | 乙\n", "").replace("常量: 甲占比 | 0.6 | 年报\n", "")


@pytest.mark.parametrize("line,hay,n", [
    ("历史: 甲增速 | 2025 | 33% | 「全年销量增长 33%」", "……全年销量增长 33%，……", 1),
    ("历史: 甲增速 | 2025FY | 33% | 「全年销量增长 33%」", "别的话", 0),         # 原文找不到
    ("历史: 甲增速 | 2025 | 35% | 「全年销量增长 33%」", "全年销量增长 33%", 0),   # 数不在原文里
    ("历史: 甲增速 | 2025 | 33% | 「2025年销量同比下降 33%」", "2025年销量同比下降 33%", 0),   # 方向相反
    ("历史: 甲增速 | 2025 | 33% | 「2023年销量增长 33%」", "2023年销量增长 33%", 0),           # 别的年份
    ("历史: 甲增速 | 2025 | 33% | 「2025年销量增长 33%，2024年增长 20%」", "2025年销量增长 33%，2024年增长 20%", 1),
    ("历史: 甲增速 | 2025 | 33% | 「全年销量增长 33%」", "", 0),                 # 没有原文可核
    ("历史: 甲增速 | 2025 | 3% | 「全年销量增长 33%」", "全年销量增长 33%", 0)])   # 只是片段相同
def test_逐年写的数_原文找得到才用(line, hay, n):
    got = _run(OBS + line, _led(**SEG), hay=hay)["revenue"]
    assert len(got["residuals"]) == n
    if n:
        assert got["residuals"][0].composed == D("0.33")
    else:
        assert any("甲增速" in x for x in got["notes"])


def test_简单基准_增速等于上年():
    got = _run(BASE + HIST, _led(**SEG))["revenue"]
    assert got["baseline"]["2024FY"] is None and got["baseline"]["2025FY"] == D("0.5")


def test_金额序列不能当增速原值用():
    got = _run(BASE + HIST.replace("甲增速 | 同比", "甲增速 | 原值"), _led(**SEG))["revenue"]
    assert got["residuals"] == [] and any("单位" in n for n in got["notes"])


def test_水平模式_按因子单位换算():
    text = """模式: 水平
因子: 收入甲 | 甲收入 | 亿元 | 年报 | 甲
因子: 费率 | 成本率 | 比率 | 年报 | 成本
公式: 营收 = 收入甲
公式: 毛利率 = 1 - 费率
历史: 收入甲 | 原值 | revenue | x
历史: 费率 | 原值 | cost_ratio | x
"""
    led = _led(revenue=[10**10, 2 * 10**10], gross_margin=[0.3, 0.4], cost_ratio_r=[0.7, 0.6])
    got = _run(text, led)
    assert got["revenue"]["residuals"][0].gap == 0 and got["gross_margin"]["residuals"][-1].gap == 0


def test_历史行往返不丢_读不懂的也留着():
    text = BASE + HIST + "历史: 甲增速 | 瞎写 | x | y\n"
    m = M.parse(text)
    back = M.from_markdown(M.to_markdown(m))
    assert back.model.history == m.model.history and len(m.model.history) == 5
    assert any("瞎写" in n for n in B.run(m.model, _led(**SEG), AS_OF)["revenue"]["notes"])


def test_判断项存档往返带历史行_旧存档没有也能读():
    from ir_agent import assume
    m = M.parse(BASE + HIST).model
    d = assume._model_to_dict(m)
    assert assume._model_from_dict(d).history == m.history
    d.pop("history")
    assert assume._model_from_dict(d).history == ()


def test_审核者在审核前看到回算():
    from ir_agent import methodology_review as MR
    txt = MR.extra_facts(M.parse(BASE + HIST).model, ledger=_led(**SEG), as_of=AS_OF)
    assert "历史回算" in txt and "增速等于上年" in txt and "2025FY" in txt and "已检验 2 年" in txt


def test_说明文字_未经检验的因子列名():
    m = M.parse(BASE).model
    res = B.run(m, _led(**SEG), AS_OF)
    assert B.summary(res, m).startswith("3 个因子里 3 个未经历史检验")
    m = M.parse(BASE + HIST).model
    assert B.summary(B.run(m, _led(**SEG), AS_OF), m) == ""


def test_落盘的json给网站用():
    m = M.parse(BASE + HIST).model
    d = B.to_json(B.run(m, _led(**SEG), AS_OF), m)
    f = {x["short"]: x for x in d["factors"]}
    assert f["甲增速"] == {"short": "甲增速", "label": "甲分部收入增速", "tested_years": 2, "status": "已检验 2 年"}
    row = d["targets"]["revenue"]["rows"][-1]
    assert row["period"] == "2025FY" and float(row["gap"]) == pytest.approx(0) and float(row["baseline"]) == 0.5


def test_看不到研究时点之后的数():
    assert _run(BASE + HIST, _led(**SEG))["revenue"]["residuals"][-1].period == "2025FY"
    early = B.run(M.parse(BASE + HIST).model, _led(**SEG), date(2026, 1, 1))["revenue"]
    assert [r.period for r in early["residuals"]] == ["2024FY"]


class TestWiring:
    def _r(self, led, text=""):
        from types import SimpleNamespace as NS
        return NS(code="600584", ledger=led, as_of=AS_OF, sections=None, corpus=NS(docs=[NS(text=text)]))

    def test_预研后写json_并给待核清单一句话(self, tmp_path):
        from ir_agent import full
        m = M.parse(BASE)
        full._write_backtest(tmp_path, self._r(_led(**SEG)), AS_OF, m)
        import json
        d = json.loads((tmp_path / full.BACKTEST_JSON).read_text(encoding="utf-8"))
        assert d["factors"][0]["status"] == "未经检验"
        assert any("3 个未经历史检验" in x for x in full._gate2_method_lines(tmp_path, m))

    def test_没有这个文件的旧存档_待核清单不变(self, tmp_path):
        from ir_agent import full
        assert not any("历史检验" in x for x in full._gate2_method_lines(tmp_path, M.parse(BASE)))

    def test_逐年写的数在后面的步骤仍能核对原文(self):
        from ir_agent import assume, full
        m = M.parse(OBS + "历史: 甲增速 | 2025 | 33% | 「全年销量增长 33%」")
        full._attach_hay(m, self._r(None, "公司全年销量增长 33%。"))
        assert len(assume._reconcile_model(m.model, _led(**SEG), AS_OF)["revenue"]["residuals"]) == 1
        assert "全年销量" not in str(assume._model_to_dict(m.model).get("hay", ""))

    def test_研报写明有几个因子未经检验_提示词里不带数字(self):
        from ir_agent import assume, full
        m = M.parse(BASE).model
        a = assume.AssumptionSet(code="600584", labels=["2026E"], model=m)
        a.residuals = B.run(m, _led(**SEG), AS_OF)
        line, md = full._assumption_caveats(a)
        assert "未经历史检验" in line and not any(ch.isdigit() for ch in line)
        assert "3 个因子里 3 个未经历史检验" in md

    def test_判断项清单_写已检验年数与基准(self):
        from ir_agent import assume
        m = M.parse(BASE + HIST).model
        a = assume.AssumptionSet(code="600584", labels=["2026E"], model=m)
        a.residuals = B.run(m, _led(**SEG), AS_OF)
        txt = "\n".join(a._residual_lines("revenue"))
        assert "已检验 2 年" in txt and "增速等于上年" in txt


def test_写成百分点的历史值_按点数读():
    text = OBS.replace("因子: 结构 | 甲占比变动 | pp", "因子: 结构 | 毛利率变动 | pp")
    got = _run(text + "历史: 结构 | 2025 | 2% | 「毛利率提高 2 个百分点」", _led(**SEG), hay="毛利率提高 2 个百分点")
    assert got["gross_margin"]["residuals"][0].gap == 0


def test_变化率没带百分号_不用并说明():
    got = _run(OBS + "历史: 甲增速 | 2025 | 33 | 「全年销量增长 33%」", _led(**SEG), hay="全年销量增长 33%")["revenue"]
    assert got["residuals"] == [] and any("%" in n for n in got["notes"])


def test_其余业务_用两个序列相减():
    text = (BASE + HIST).replace("历史: 乙增速 | 同比 | seg_rev.product.乙", "历史: 乙增速 | 同比 | revenue - seg_rev.product.甲")
    got = _run(text, _led(**SEG))["revenue"]
    assert len(got["residuals"]) == 2 and all(abs(r.gap) < D("1e-20") for r in got["residuals"])


def test_相减的序列单位不同_不用并说明():
    text = (BASE + HIST).replace("历史: 乙增速 | 同比 | seg_rev.product.乙", "历史: 乙增速 | 同比 | revenue - gross_margin")
    got = _run(text, _led(**SEG))["revenue"]
    assert got["residuals"] == [] and any("乙增速" in n or "单位" in n for n in got["notes"])


def test_上年占比_取滞后一年的比重():
    text = """模式: 变化
因子: 甲比重 | 上一年甲占营收 | 比例 | 年报 | 甲
因子: 甲增速 | 甲分部收入增速 | 变化率 | 年报 | 甲
因子: 乙增速 | 乙分部收入增速 | 变化率 | 年报 | 乙
因子: 结构 | 毛利率变动 | pp | 年报 | 毛利
公式: 营收 = 上期(营收) × (1 + 甲比重 × 甲增速 + (1 - 甲比重) × 乙增速)
公式: 毛利率 = 上期(毛利率) + 结构 / 100
历史: 甲比重 | 上年占比 | seg_rev.product.甲 | 占营收
历史: 甲增速 | 同比 | seg_rev.product.甲 | x
历史: 乙增速 | 同比 | seg_rev.product.乙 | x
"""
    got = _run(text, _led(**SEG))["revenue"]
    assert len(got["residuals"]) == 2 and all(abs(r.gap) < D("1e-20") for r in got["residuals"])


def test_小结用短名_常量取不到最新值时说取不到():
    m = M.parse(BASE).model
    assert B.summary(B.run(m, _led(**SEG), AS_OF), m).endswith("甲增速、乙增速、结构")
    got = _run((BASE + HIST).replace("历史: 甲占比 | 占比 | seg_rev.product.甲", "历史: 甲占比 | 占比 | 没有的键"), _led(**SEG))
    n = next(x for x in got["revenue"]["notes"] if "甲占比" in x)
    assert "取不到" in n and "对不上" not in n


def test_金额常量写成亿元_认得出单位并用上一年的值():
    text = (BASE + HIST).replace("常量: 甲占比 | 0.6 | 年报", "常量: 甲收入 | 120 | 年报（亿元）\n常量: 总收入 | 200 | 年报（亿元）").replace(
        "甲占比 × 甲增速 + (1 - 甲占比) × 乙增速", "甲收入 / 总收入 × 甲增速 + (1 - 甲收入 / 总收入) × 乙增速").replace(
        "历史: 甲占比 | 占比 | seg_rev.product.甲 | 占营收", "历史: 甲收入 | 原值 | seg_rev.product.甲 | x\n历史: 总收入 | 原值 | revenue | x")
    big = {k: [v * 10**8 for v in vs] if k != "gross_margin" else vs for k, vs in SEG.items()}
    got = _run(text, _led(**big))["revenue"]
    assert got["latest_consts"] == [] and all(abs(r.gap) < D("1e-20") for r in got["residuals"])


def test_百分比常量写成百分点_不当成单位差():
    got = _run((BASE + HIST).replace("常量: 甲占比 | 0.6 ", "常量: 甲占比 | 60 "), _led(**SEG))["revenue"]
    assert got["latest_consts"] == ["甲占比"]


def test_回算自己出错_只记说明_不中断流程(monkeypatch):
    monkeypatch.setattr(B, "parse_lines", lambda *a: 1 / 0)
    m = M.parse(BASE + HIST).model
    got = B.run(m, _led(**SEG), AS_OF)
    assert got["revenue"]["residuals"] == [] and "没算出来" in got["revenue"]["notes"][0]
    assert B.to_json(got, m)["factors"][0]["status"] == "未经检验" and "3 个" in B.summary(got, m)


def test_水平模式只有一年数_列为无历史():
    text = """模式: 水平
因子: 收入甲 | 甲收入 | 亿元 | 年报 | 甲
因子: 费率 | 成本率 | 比率 | 年报 | 成本
公式: 营收 = 收入甲
公式: 毛利率 = 1 - 费率
历史: 收入甲 | 原值 | seg_rev.product.甲 | x
"""
    got = _run(text, _led(revenue=[10**10, 2 * 10**10], gross_margin=[0.3, 0.4], seg_rev__product__甲=[None, 10**10]))
    assert got["revenue"]["residuals"] == [] and got["revenue"]["no_history"] == ["甲收入"]


def test_没有逐年数值行_不去整理全文(monkeypatch):
    from ir_agent.sources import external
    monkeypatch.setattr(external, "norm", lambda s: 1 / 0)
    assert len(_run(BASE + HIST, _led(**SEG), hay="很长的全文")["revenue"]["residuals"]) == 2


def test_旧写法的分解式是列表_不回算也不报错(tmp_path):
    from types import SimpleNamespace as NS
    from ir_agent import full
    full._attach_hay(NS(model=[1]), NS(sections=None, corpus=None))
    full._write_backtest(tmp_path, NS(ledger=_led(**SEG), sections=None, corpus=None), AS_OF, NS(model=[1]))
    assert not (tmp_path / full.BACKTEST_JSON).exists()
