"""判断项环节的公式化写法（spec 2026-10-14 子项目一 三、四）。

旧的乘/加分解式由 `tests/test_assume.py` 守着（翻译后逐位等价）；这里只测新写法。
"""
from __future__ import annotations

import re
from datetime import date
from decimal import Decimal as D

import pytest

from ir_agent import assume
from ir_agent.assume import AssumeFailed, Case
from ir_agent.ledger import Fact, FactLedger, Method
from ir_agent.methodology import parse as parse_meth


def _notes(a) -> str:
    """代码读数/核对时记下的事实（子项目三：只报事实，不驳回）。"""
    return "\n".join(a.read_notes + list(getattr(getattr(a, "facts", None), "problems", [])))

AS_OF = date(2026, 10, 14)

CHANGE = parse_meth("""模式: 变化
因子: 量增 | 出货量同比增速 | 变化率 | 年报产销量 | 产销量
因子: 价增 | 平均单价同比变化率 | 变化率 | 研报价格跟踪 | 平均单价
因子: 提价 | 提价对毛利率的累计贡献 | pp | 调价函 | 调价
因子: 原料 | 原材料对毛利率的累计侵蚀 | pp | 年报风险因素 | 原材料价格
公式: 营收 = 上期(营收) × (1 + 量增) × (1 + 价增)
公式: 毛利率 = 基期(毛利率) + (提价 + 原料) / 100
""").model

LEVEL = parse_meth("""模式: 水平
因子: 量 | 覆铜板出货量 | 万平方米 | 年报产销量 | 产销量
因子: 价 | 覆铜板平均单价 | 元/平方米 | [[ccl.asp]] | 平均单价
因子: 本 | 覆铜板单位成本 | 元/平方米 | 年报成本构成 | 单位成本
公式: 营收 = 量 × 价
公式: 毛利率 = (价 − 本) ÷ 价
""").model

Q = "「依据原文」"


def _change_lines(years=2):
    out = []
    for y in range(1, years + 1):
        out += [f"假设: 量增 | 第{y}年 | 2% | 5% | 8% | 扩产 {Q}",
                f"假设: 价增 | 第{y}年 | -3% | 0% | 2% | 价格 {Q}",
                f"假设: 提价 | 第{y}年 | -1 | 0.5 | 1.5 | 调价 {Q}",
                f"假设: 原料 | 第{y}年 | -2 | -1 | -0.5 | 原料 {Q}"]
    return "\n".join(out)


def _level_lines(years=1, base=True):
    out = []
    for y in range(1, years + 1):
        out += [f"假设: 量 | 第{y}年 | 100 | 110 | 120 | 扩产 {Q}",
                f"假设: 价 | 第{y}年 | 9 | 10 | 11 | 价格 {Q}",
                f"假设: 本 | 第{y}年 | 7.5 | 7.4 | 7.3 | 成本 {Q}"]
    if base:
        out += [f"基期: 量 | 100 | 年报产销量 {Q}",
                f"基期: 本 | 7.2 | 年报成本构成 {Q}"]
    return "\n".join(out)


def _ledger(asp="9.5"):
    led = FactLedger()
    for key, per, v in (("revenue", "2025FY", "2000000000"),
                        ("gross_margin", "2025FY", "0.25"),
                        ("ccl.asp", "2025FY", asp)):
        led.put(Fact(key=key, value=D(v), unit="x", period=per,
                     as_of=date(2026, 4, 1), source_id="t",
                     method=Method.REPORTED))
    return led


def _check(a, years, model, ledger=None, base_margin=D("0.25")):
    return assume.check(a, years, ledger=ledger or _ledger(), body=f"正文 {Q} 依据原文",
                 as_of=AS_OF, decomps=model, base_margin=base_margin)


class TestParse:
    def test_按短名解析_也认完整名(self):
        txt = _change_lines(1).replace("假设: 量增 |", "假设: 出货量同比增速 |")
        a = assume.parse(txt, 1, decomps=CHANGE)
        assert {r.factor_key for r in a.rows} == {f.key for f in CHANGE.factors}
        assert a.model is CHANGE and a.decomps == []

    def test_基期行(self):
        a = assume.parse(_level_lines(), 1, decomps=LEVEL)
        assert a.base_values["量"].value == D(100)
        assert a.base_values["本"].source == "AI"

    def test_基期行重复记进读数事实(self):
        a = assume.parse(_level_lines() + f"\n基期: 量 | 99 | {Q}", 1, decomps=LEVEL)
        assert re.search("基期出现了不止一行", _notes(a)), _notes(a)

    @pytest.mark.parametrize("bad", ["110%", "110bp"])
    def test_其他单位不带百分号(self, bad):
        txt = _level_lines().replace("假设: 量 | 第1年 | 100 | 110 |",
                                     f"假设: 量 | 第1年 | 100 | {bad} |")
        a = assume.parse(txt, 1, decomps=LEVEL)
        assert re.search("单位是「|bp", _notes(a)), _notes(a)


PCT_LEVEL = parse_meth("""模式: 水平
因子: 稼动 | 产能利用率 | % | [[utilization]] | 稼动率
因子: 价 | 平均单价 | 元 | 年报 | 单价
公式: 营收 = 稼动 × 价
公式: 毛利率 = (价 − 稼动) ÷ 价
""").model

RATIO_LEVEL = parse_meth("""模式: 水平
因子: 稼动 | 产能利用率 | 变化率 | [[utilization]] | 稼动率
因子: 价 | 平均单价 | 元 | 年报 | 单价
公式: 营收 = 稼动 × 价
公式: 毛利率 = (价 − 稼动) ÷ 价
""").model


def _pct_ledger():
    led = _ledger()
    led.put(Fact(key="utilization", value=D("0.85"), unit="ratio", period="2025FY",
                 as_of=date(2026, 4, 1), source_id="t", method=Method.REPORTED))
    return led


def _pct_lines():
    return "\n".join([f"假设: 稼动 | 第1年 | 85 | 80 | 90 | 产能 {Q}",
                       f"假设: 价 | 第1年 | 9.5 | 9 | 10 | 单价 {Q}"])


class TestRatioUnitBase:
    """中国巨石 2026-10-18 试跑：账本 ratio 原值与因子声明的单位差 100 倍。"""

    def test_因子声明百分数_账本比率按声明换算(self):
        a = assume.parse(_pct_lines(), 1, decomps=PCT_LEVEL)
        _check(a, 1, PCT_LEVEL, ledger=_pct_ledger())
        bv = a.base_values["稼动"]
        assert bv.source == "账本" and bv.value == D(85), bv.value

    def test_因子声明变化率_账本比率原样取(self):
        txt = _pct_lines().replace("| 85 | 80 | 90 |", "| 0.85 | 0.8 | 0.9 |")
        a = assume.parse(txt, 1, decomps=RATIO_LEVEL)
        _check(a, 1, RATIO_LEVEL, ledger=_pct_ledger())
        assert a.base_values["稼动"].value == D("0.85")

    def test_账本不是比率单位_原样取(self):
        a = assume.parse(_level_lines(), 1, decomps=LEVEL)
        _check(a, 1, LEVEL)
        assert a.base_values["价"].value == D("9.5"), "ccl.asp 单位是 x，不该被换算"


class TestLevelMode:
    def test_账本有的基期由代码取_其余AI补(self):
        a = assume.parse(_level_lines(), 1, decomps=LEVEL)
        _check(a, 1, LEVEL)
        assert a.base_values["价"].source == "账本"
        assert a.base_values["价"].value == D("9.5")
        assert a.base_values["价"].bases[0].ref == "[[ccl.asp@2025FY]]"

    def test_缺基期明确记进事实(self):
        a = assume.parse(_level_lines(base=False), 1, decomps=LEVEL)
        facts = _check(a, 1, LEVEL)
        assert re.search("需要第 0 年.*量.*本", facts.text()), facts.text()

    def test_口径不混用_第0年由基期因子代入公式(self):
        """营收₀ = 100 × 9.5 = 950，与账本营收 20 亿无关。"""
        a = assume.parse(_level_lines(), 1, decomps=LEVEL)
        _check(a, 1, LEVEL)
        g, m = assume.synthesize(a, Case.BASE, D("0.25"))
        assert g == [D(110) * D(10) / (D(100) * D("9.5")) - 1]
        assert m == [(D(10) - D("7.4")) / D(10)]

    def test_合成后三档不拉开记进事实(self):
        txt = _level_lines().replace("假设: 价 | 第1年 | 9 | 10 | 11 |",
                                     "假设: 价 | 第1年 | 11 | 10 | 9 |")
        a = assume.parse(txt, 1, decomps=LEVEL)
        facts = _check(a, 1, LEVEL)
        assert re.search("合成后", facts.text()), facts.text()


class TestChangeMode:
    def test_营收0取账本_亿元(self):
        a = assume.parse(_change_lines(), 2, decomps=CHANGE)
        _check(a, 2, CHANGE)
        assert a.base_revenue == D(20)
        g, m = assume.synthesize(a, Case.BASE, D("0.25"))
        assert g == [D("0.05"), D("0.05")]
        assert m == [D("0.25") + D("-0.5") / 100] * 2


class TestDescribe:
    def test_清单有公式_基期_合成_按单位格式化(self):
        a = assume.parse(_level_lines(), 1, decomps=LEVEL)
        _check(a, 1, LEVEL)
        a.labels = ["2026E"]
        txt = a.describe()
        assert "## 分解式（水平模式）" in txt and "营收 = 量 × 价" in txt
        assert "| 覆铜板平均单价 | 9.5 元/平方米 | 账本 |" in txt
        assert "## 合成结果" in txt and "15.79%" in txt
        assert "110 万平方米" in txt


class TestPrompt:
    def test_提示词头部(self):
        p = assume.build_prompt({}, ["2026E"], "", decomps=LEVEL,
                                ledger_bases={"价": assume.BaseValue(D("9.5"))})
        assert "公式化分解填写（水平模式）" in p and "营收 = 量 × 价" in p
        assert "价 = 9.5（账本，已取到）" in p
        assert "需要你补：量、本" in p
        assert "`假设: <短名> |" in p and "**引文只能出自三处**" in p

    def test_旧分解式的提示词不变(self):
        from ir_agent.drivers import Decomposition, Factor, Op
        d = Decomposition("revenue", Op.MULTIPLY, [Factor("a", "产能", "变化率"),
                                                   Factor("b", "单价", "变化率")])
        p = assume.build_prompt({}, ["2026E"], "", decomps=[d])
        assert "**本次按驱动因子分解填写。**" in p and "公式化" not in p


class TestJson:
    def test_schema2往返保留公式与基期(self):
        a = assume.parse(_level_lines(), 1, decomps=LEVEL)
        _check(a, 1, LEVEL)
        a.labels = ["2026E"]
        d = assume.to_json(a)
        assert d["schema"] == 2 and d["model"]["mode"] == "水平"
        back, edits = assume.from_json(d, code="600183")
        assert back.model.describe("gross_margin") == LEVEL.describe("gross_margin")
        assert back.base_values["价"].source == "账本"
        assert back.base_values["量"].value == D(100)
        assert edits == []
        assert assume.synthesize(back, Case.BASE, D("0.25")) == \
            assume.synthesize(a, Case.BASE, D("0.25"))

    def test_人手改坏公式给看得懂的话(self):
        a = assume.parse(_level_lines(), 1, decomps=LEVEL)
        d = assume.to_json(a)
        d["model"]["formulas"]["revenue"] = "量 × 未声明"
        with pytest.raises(AssumeFailed, match="请重跑第一阶段"):
            assume.from_json(d)


class TestReconcile:
    def test_按数据线索的key取历史(self):
        led = FactLedger()
        for per, asp, rev in (("2023FY", "8", "800"), ("2024FY", "9", "990"),
                              ("2025FY", "9.5", "1100")):
            for k, v in (("ccl.asp", asp), ("revenue", rev)):
                led.put(Fact(key=k, value=D(v), unit="x", period=per,
                             as_of=date(2026, 4, 1), source_id="t",
                             method=Method.REPORTED))
        res = assume._reconcile_model(LEVEL, led, AS_OF)
        assert "覆铜板出货量" in res["revenue"]["no_history"]
        assert "覆铜板平均单价" not in res["revenue"]["no_history"]


class TestDriverBlock:
    def test_水平模式带基期因子(self):
        a = assume.parse(_level_lines(), 1, decomps=LEVEL)
        _check(a, 1, LEVEL)
        cal = {"periods": {"annual": ["2025"]}, "rev": {"2025": 20.0},
               "cogs": {"2025": 15.0}, "judg": {"gm_hist": [0.25]}}
        drv = assume.to_driver_block(a, cal)
        assert drv["mode"] == "水平"
        assert drv["base"]["factors"] == {"量": 100.0, "价": 9.5, "本": 7.2}
        assert drv["values"]["base"] == [[110.0, 10.0, 7.4]]
        assert ["name", "量"] in drv["formulas"]["revenue"]


class TestPhase2:
    def test_只有model时校验仍走因子路径(self):
        """第二阶段从 assumptions.json 读回，公式化写法下只有 `model`、没有
        `decomps`。传 `decomps=a._m()` 才走因子校验；传 `a.decomps or None`
        （改动前的写法）会退回两标量校验 —— 那条路找不到营收增速/毛利率行。"""
        a = assume.parse(_level_lines(), 1, decomps=LEVEL)
        _check(a, 1, LEVEL)
        back, _ = assume.from_json(assume.to_json(a))
        assert back.decomps == [] and back._m() is not None
        _check(back, 1, back._m())                       # 走因子路径，通过
        # 改动前的写法：退回两标量校验，把因子行当成营收增速/毛利率行去查
        # （`path()` 是两标量路径专用的措辞）。
        facts = _check(back, 1, back.decomps or None)
        assert re.search("缺第", facts.text()), facts.text()


def test_判断项清单顶部有方法论审核遗留():
    """子项目二决定 7：预研阶段审核者的提醒/待采集，人在批准判断项时要看得到。"""
    a = assume.parse(_level_lines(), 1, decomps=LEVEL)
    _check(a, 1, LEVEL)
    a.labels = ["2026E"]
    a.method_review = ["- [因子] 本（覆铜板单位成本）：待采集　年报未披露单位成本"]
    txt = a.describe()
    assert "方法论审核遗留" in txt and "年报未披露单位成本" in txt
    assert txt.index("方法论审核遗留") < txt.index("## 分解式")



def test_旧写法翻译成的FormulaModel也能出提示词():
    """第三次调用传的是 drivers.md 读回的 `FormulaModel`（旧「分解:」写法翻译过来，
    legacy=True），此前 build_prompt 把它当分解式列表迭代，直接 TypeError。"""
    m = parse_meth("分解: 营收 | 乘 | 出货量:变化率:年报:出货量 | 单价:变化率:年报:单价\n"
                   "分解: 毛利率 | 加 | 铜箔:pp:年报:铜箔 | 稼动率:pp:年报:稼动率\n").model
    assert m.legacy
    txt = assume.build_prompt({"g_stats": (), "gm_stats": ()}, ["2026E"], "上下文",
                              decomps=m, factor_data={})
    assert "出货量" in txt and "公式" in txt


class TestMarginRebased:
    """牧原股份 2026-10-18：水平模式下毛利率公式不读 上期/基期(毛利率)，锚定的基期
    平移对它不起作用；可批准清单横幅、终端与研报附录都按 `margin_bases` 非空说
    「第 2 年起毛利率的基期已换成锚定后的首年水平」——对人说了一句假话。"""

    def test_水平模式毛利率不读上期基期_平移不生效(self):
        a = assume.parse(_level_lines(), 1, decomps=LEVEL)
        a.margin_bases = {c: [D("0.30"), D("0.31")] for c in ("bull", "base", "bear")}
        assert not a.margin_rebased()

    def test_变化模式读基期毛利率_平移生效(self):
        a = assume.parse(_change_lines(1), 1, decomps=CHANGE)
        a.margin_bases = {c: [D("0.30"), D("0.31")] for c in ("bull", "base", "bear")}
        assert a.margin_rebased()

    def test_没锚定就谈不上平移(self):
        a = assume.parse(_change_lines(1), 1, decomps=CHANGE)
        assert not a.margin_rebased()


# ── PLTR 2026-11-16：比例因子「商业占比」的基期被取成美元金额 28.87 亿，第 1 年营收增速爆成千亿 % ──

def _fill(hint, unit, facts):
    from datetime import date as _d
    from types import SimpleNamespace as NS
    from ir_agent.assume import _fill_from_ledger
    from ir_agent.ledger import FactLedger
    led = FactLedger()
    for f in facts:
        led.put(f)
    f = NS(short="商业占比", unit=unit, source_hint=hint)
    a = NS(_m=lambda: NS(needs_base=lambda: [f]), base_values={}, base_revenue=1)
    _fill_from_ledger(a, led, _d(2026, 11, 15))
    return a.base_values


def _fact(key, per, v, unit, cur=None):
    from datetime import date as _d
    from decimal import Decimal as _D
    from ir_agent.ledger import Fact, Method
    return Fact(key=key, value=_D(v), unit=unit, period=per, as_of=_d(2026, 2, 1),
                source_id="s", method=Method.REPORTED, currency=cur)


def test_两个键相除的线索不由代码取第一个键():
    got = _fill("第 0 年 [[seg_rev.segment.Commercial@2025FY]] 除以 [[revenue@2025FY]]（约 0.463）", "比例",
                [_fact("seg_rev.segment.Commercial", "2025FY", "2073000000", "美元", "USD"),
                 _fact("revenue", "2025FY", "4475000000", "美元", "USD")])
    assert "商业占比" not in got                      # 留给 AI 补填并给依据


def test_金额类事实不填给比例因子():
    got = _fill("[[seg_rev.segment.Commercial@2025FY]]", "比例",
                [_fact("seg_rev.segment.Commercial", "2025FY", "2073000000", "美元", "USD")])
    assert "商业占比" not in got


def test_单个同口径键照旧由代码取():
    got = _fill("[[gross_margin@2025FY]]", "比例", [_fact("gross_margin", "2025FY", "0.82", "ratio")])
    assert got["商业占比"].value == __import__("decimal").Decimal("0.82") and got["商业占比"].source == "账本"


# ── 2026-12-14 ADBE-1213 阶段③：金额因子从账本取基期值，美元原值没换成百万美元，基期营收放大百万倍 ──

def test_账本美元换成百万美元():
    got = _fill("[[seg_rev.segment.DigitalExperience@2025FY]]", "百万美元",
                [_fact("seg_rev.segment.DigitalExperience", "2025FY", "5864000000", "美元", "USD")])
    assert got["商业占比"].value == 5864


def test_账本元换成亿元与万元():
    f = [_fact("depreciation_amortization", "2025FY", "5055000000", "元", "CNY")]
    assert _fill("[[depreciation_amortization@2025FY]]", "亿元", f)["商业占比"].value == D("50.55")
    assert _fill("[[depreciation_amortization@2025FY]]", "万元", f)["商业占比"].value == 505500


def test_账本金额单位相同_原样():
    got = _fill("[[seg_rev.segment.DigitalExperience@2025FY]]", "美元",
                [_fact("seg_rev.segment.DigitalExperience", "2025FY", "5864000000", "美元", "USD")])
    assert got["商业占比"].value == 5864000000


def test_账本币种与因子单位不一致_交AI填():
    got = _fill("[[depreciation_amortization@2025FY]]", "百万美元",
                [_fact("depreciation_amortization", "2025FY", "5055000000", "元", "CNY")])
    assert "商业占比" not in got


def test_判断项审核规则_合成对不上不是引擎错误():
    from ir_agent import assume_review as AR
    assert "不会读错" in AR.RULES and "基期值" in AR.RULES


# ── 2026-12-14 审查 3.1：按单位结构换算，不依赖币种字段；换不了交 AI ──

@pytest.mark.parametrize("fu, fcur, unit, want", [
    ("元", None, "亿元", D("5123")),            # industry.revenue：币种为空也按单位换算
    ("吨", None, "万吨", D("12.3456")),
    ("美元", "USD", "十亿美元", D("5.864")),     # 最长前缀：十亿 + 美元
    ("股", None, "亿股", D("0.00123456")),
    ("元/吨", None, "万元/吨", D("12.3456")),
])
def test_按单位结构换算(fu, fcur, unit, want):
    v = {"元": "512300000000", "美元": "5864000000"}.get(fu, "123456")
    got = _fill("[[k@2025FY]]", unit, [_fact("k", "2025FY", v, fu, fcur)])
    assert got["商业占比"].value == want


@pytest.mark.parametrize("fu, fcur, unit", [
    ("元", None, "吨"), ("元", "CNY", "美元"), ("美元", "USD", "%"),
    ("万吨", None, "台"), ("x", None, "万吨"), ("元", "USD", "亿元"),
])
def test_换不了的单位交AI(fu, fcur, unit):
    assert "商业占比" not in _fill("[[k@2025FY]]", unit, [_fact("k", "2025FY", "100", fu, fcur)])


@pytest.mark.parametrize("fu, unit", [("x", "倍"), ("天", "天"), ("x", "元/平方米")])
def test_不带数量词的非金额单位_原值(fu, unit):
    assert _fill("[[k@2025FY]]", unit, [_fact("k", "2025FY", "7.5", fu)])["商业占比"].value == D("7.5")


@pytest.mark.parametrize("unit", ["百分比", "%", "pp"])
def test_比率填百分数因子_乘100_百分比不当前缀(unit):
    assert _fill("[[k@2025FY]]", unit, [_fact("k", "2025FY", "0.85", "ratio")])["商业占比"].value == 85


# ── 2026-12-14 审查 3.3：水平模式第 0 年合成值与报表对账（甲方案：>50% / >10pp 算不下去）──

class TestYear0Reconcile:
    # LEVEL：营收 = 量 × 价；_level_lines 基期 量=100、本=7.2；_ledger(asp) 给 价。
    # _ledger 自带 revenue=2000000000（as_of 4-1）；这里再放一条 as_of 4-2 的，get 取较晚的那条
    def _run(self, rev_yuan, asp="9.5", base_margin=D("0.25")):
        led = _ledger(asp)
        led.put(Fact(key="revenue", value=D(rev_yuan), unit="x", period="2025FY",
                     as_of=date(2026, 4, 2), source_id="t", method=Method.REPORTED))
        a = assume.parse(_level_lines(), 1, decomps=LEVEL)
        return _check(a, 1, LEVEL, ledger=led, base_margin=base_margin)

    def test_吻合不报(self):          # 100 × 9.5 = 950 亿元
        f = self._run("95000000000")
        assert not [x for x in f.blocking + f.problems if "第 0 年合成" in x]

    def test_中档偏差记事实(self):     # 950 对 1000：−5%
        f = self._run("100000000000")
        assert any("水平模式第 0 年合成营收" in x for x in f.problems)
        assert not any("第 0 年合成" in x for x in f.blocking)

    def test_数量级错误硬拦(self):     # 950 对 20：+4650%
        f = self._run("2000000000")
        assert any("水平模式第 0 年合成营收" in x and "数量级" in x for x in f.blocking)

    def test_毛利率大偏差硬拦(self):   # (9.5−7.2)/9.5 = 24.2% 对 40%
        f = self._run("95000000000", base_margin=D("0.40"))
        assert any("水平模式第 0 年合成毛利率" in x for x in f.blocking)

    def test_毛利率中档偏差记事实(self):   # 24.2% 对 30%
        f = self._run("95000000000", base_margin=D("0.30"))
        assert any("水平模式第 0 年合成毛利率" in x for x in f.problems)
        assert not any("第 0 年合成" in x for x in f.blocking)

    def test_没给基期毛利率不比(self):
        f = self._run("95000000000", base_margin=None)
        assert not any("第 0 年合成毛利率" in x for x in f.blocking + f.problems)


def test_阶段4第0年大偏差也停_签了名也停():
    from ir_agent import full
    with pytest.raises(SystemExit) as e:
        full._stop_if_uncomputable(assume.Facts(blocking=["水平模式第 0 年合成营收 950 亿元，报表 20 亿元"]))
    assert "assumptions.json" in str(e.value) and "--value" in str(e.value)


@pytest.mark.parametrize("fu, unit, want", [
    ("万", "亿", D("5")),           # 单写数量词：同为「纯数量词」，按倍数换算（终审 I2）
    ("家", "万", None),             # 一边带数量词、余下部分不同 → 不猜
    ("x", "亿", None),
])
def test_单写数量词的单位不当原值_终审I2(fu, unit, want):
    got = _fill("[[k@2025FY]]", unit, [_fact("k", "2025FY", "50000", fu)])
    assert (got["商业占比"].value if "商业占比" in got else None) == want


# ── 2026-12-15 第一批遗留：阶段④ 首年说明用了 assumptions.json 里的旧基期（ADBE-1213 研报写出 −100%）──
ADBE_Y1 = parse_meth("""模式: 水平
因子: 体验 | 数字体验收入 | 百万美元 | [[seg_rev.de]] | Digital Experience
因子: 媒体 | 数字媒体收入 | 百万美元 | [[seg_rev.dm]] | Digital Media
因子: 本 | 营业成本 | 百万美元 | 年报 | 营业成本
公式: 营收 = 体验 + 媒体
公式: 毛利率 = 1 − 本 ÷ (体验 + 媒体)
""").model


def _adbe_y1():
    from ir_agent.assume import BaseValue
    led = FactLedger()
    for k, v in (("seg_rev.de", "5864000000"), ("seg_rev.dm", "17650000000")):
        led.put(Fact(key=k, value=D(v), unit="美元", currency="USD", period="2025FY",
                     as_of=date(2026, 4, 1), source_id="t", method=Method.REPORTED))
    a = assume.parse("\n".join([
        f"假设: 体验 | 第1年 | 6744 | 6744 | 6744 | 增长 {Q}",
        f"假设: 媒体 | 第1年 | 19702 | 19702 | 19702 | 增长 {Q}",
        f"假设: 本 | 第1年 | 2955 | 2955 | 2955 | 成本 {Q}",
        f"基期: 本 | 2551 | 年报 {Q}"]), 1, decomps=ADBE_Y1)
    a.base_values["体验"] = BaseValue(value=D("5864000000"), source="账本")   # 阶段③ 存下的旧值
    a.base_values["媒体"] = BaseValue(value=D("17650"), source="账本")
    a.base_margin = D("0.8915")
    return a, led


def test_阶段4首年说明先重填基期_ADBE1214():
    from ir_agent import full
    a, led = _adbe_y1()
    # 锚定值取首年拆解本身（26446 / 23514、成本 2955）：重填后拆解与锚定吻合 → 说明为空串（spec 验收）
    note = full._year1_note(a, led, AS_OF, {"fy_rev": 26446, "fy_cogs": 2955, "base_rev": 23514})
    assert note == ""
    assert a.base_values["体验"].value == 5864


def test_阶段4重填不动线索取不到的基期():
    from ir_agent import full
    a, led = _adbe_y1()
    full._year1_note(a, led, AS_OF, {"fy_rev": 26000, "fy_cogs": 2800, "base_rev": 23514})
    assert a.base_values["本"].value == D("2551") and a.base_values["本"].source == "AI"


def test_run_valuation用_year1_note():
    import inspect

    from ir_agent import full
    src = inspect.getsource(full.run_valuation)
    assert "_year1_note(" in src and "assume.year1_override_note(" not in src


def test_阶段4停下提示说明账本基期每次重填():
    from ir_agent import full
    with pytest.raises(SystemExit, match="来源为账本的基期由代码每次重填"):
        full._stop_if_uncomputable(assume.Facts(blocking=["水平模式第 0 年合成营收 …"]))


# ── 2026-12-15 第一批遗留 M2/M3：比率填百分点类因子乘 100；不填金额或带数量词的因子 ──

@pytest.mark.parametrize("unit", ["百分点", "个百分点", "％"])
def test_比率填百分点类因子乘100_M2(unit):
    assert _fill("[[k@2025FY]]", unit, [_fact("k", "2025FY", "0.0087", "ratio")])["商业占比"].value == D("0.87")


@pytest.mark.parametrize("unit", ["亿元", "百万美元", "万吨"])
def test_比率不填金额或带数量词因子_M3(unit):
    assert "商业占比" not in _fill("[[k@2025FY]]", unit, [_fact("k", "2025FY", "0.85", "ratio")])


@pytest.mark.parametrize("unit", ["比例", "变化率", "x"])
def test_比率填比例变化率x照旧原值(unit):
    assert _fill("[[k@2025FY]]", unit, [_fact("k", "2025FY", "0.85", "ratio")])["商业占比"].value == D("0.85")


@pytest.mark.parametrize("unit", ["元/吨", "美元/桶", "港元", "人民币", "RMB"])
def test_比率不填单价与其他币种因子_终审I1(unit):
    assert "商业占比" not in _fill("[[k@2025FY]]", unit, [_fact("k", "2025FY", "0.85", "ratio")])


# ── 2026-12-15 推迟次要 #2：新规则改了已签名旧文件的账本基期，要写进产物清单 ──
def test_阶段4基期按新规则重填写进清单():
    from ir_agent import full
    a, led = _adbe_y1()
    notes = full._refill_notes(a, led, AS_OF)
    assert any("体验" in n and "5864000000 → 5864" in n for n in notes)
    assert not any("「本」" in n for n in notes)                       # AI 来源不报


def test_阶段4新规则不再自动填的基期_沿用旧值并提示():
    from ir_agent import full
    from ir_agent.assume import BaseValue
    m = parse_meth("""模式: 水平
因子: 率 | 某比率 | 亿元 | [[k]] | 某比率
公式: 营收 = 率
公式: 毛利率 = 0.3
""").model
    led = FactLedger()
    led.put(Fact(key="k", value=D("0.85"), unit="ratio", period="2025FY", as_of=date(2026, 4, 1),
                 source_id="t", method=Method.REPORTED))
    a = assume.AssumptionSet(code="600000", labels=["2026"])
    a.model = m
    a.base_values["率"] = BaseValue(value=D("0.85"), source="账本")
    notes = full._refill_notes(a, led, AS_OF)
    assert any("「率」" in n and "沿用旧文件的值 0.85" in n for n in notes)
    assert a.base_values["率"].value == D("0.85")


# ── 推迟次要 #3、#5、#6 ──
def test_比率填带空格的百分点单位():
    assert _fill("[[k@2025FY]]", " 百分点 ", [_fact("k", "2025FY", "0.0087", "ratio")])["商业占比"].value == D("0.87")


@pytest.mark.parametrize("unit, want", [("千分比", D("8.7")), ("‰", D("8.7")), ("基点", D("87")),
                                        ("bp", D("87")), ("变化率", D("0.0087"))])
def test_比率填千分比与基点(unit, want):
    assert _fill("[[k@2025FY]]", unit, [_fact("k", "2025FY", "0.0087", "ratio")])["商业占比"].value == want


def test_基期重填说明不被渲染成未生成():
    from ir_agent import full, research
    a, led = _adbe_y1()
    notes = full._refill_notes(a, led, AS_OF)
    assert notes
    for n in notes:
        line = f"  {research._mark(n)}{n}"
        assert "未生成" not in line and "⚠" in line, line


# ── 2026-12-15 终审 I2（用户定补上）：AI / 人填的基期被账本值覆盖，也要写进清单 ──
def test_AI或人填的基期被账本值覆盖也报():
    from ir_agent import full
    from ir_agent.assume import BaseValue
    a, led = _adbe_y1()
    a.base_values["媒体"] = BaseValue(value=D("99999"), source="AI")
    notes = full._refill_notes(a, led, AS_OF)
    hit = [n for n in notes if "「媒体」" in n]
    assert hit and "99999" in hit[0] and "17650" in hit[0] and "覆盖" in hit[0]


def test_AI来源基期账本取不到时不报():
    from ir_agent import full
    a, led = _adbe_y1()
    notes = full._refill_notes(a, led, AS_OF)
    assert not any("「本」" in n for n in notes)              # 「本」没有账本线索，保持 AI 值


# ── 2026-12-18 E：重填说明按原因区分 ──
def test_重填说明_账本暂时取不到():
    from ir_agent import full
    from ir_agent.assume import BaseValue
    a, _ = _adbe_y1()
    a.base_values["体验"] = BaseValue(value=D("5864"), source="账本")
    notes = full._refill_notes(a, FactLedger(), AS_OF)            # 空账本：本次取不到
    assert any("「体验」" in n and "本次账本取不到，沿用旧文件的值 5864" in n for n in notes)


def test_重填说明_人改过的账本基期被覆盖():
    from ir_agent import full
    from ir_agent.assume import BaseValue
    a, led = _adbe_y1()
    a.base_values["体验"] = BaseValue(value=D("6000"), source="账本")   # 既不是原值也不是现值
    notes = full._refill_notes(a, led, AS_OF)
    assert any("「体验」" in n and "人改过的值 6000 被账本值 5864（百万美元）覆盖" in n for n in notes)


# ── H：比率单位不分大小写；万分比 ──
@pytest.mark.parametrize("unit, want", [("BP", D("87")), ("Bps", D("87")), ("PP", D("0.87")),
                                        ("万分比", D("87")), ("‱", D("87"))])
def test_比率单位大小写与万分比(unit, want):
    assert _fill("[[k@2025FY]]", unit, [_fact("k", "2025FY", "0.0087", "ratio")])["商业占比"].value == want
