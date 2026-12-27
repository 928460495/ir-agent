"""分解式公式化的计算引擎（spec 2026-10-14 子项目一）。"""
from __future__ import annotations

from decimal import Decimal as D

import pytest

from ir_agent.drivers import Decomposition, Factor, Op, compose
from ir_agent.formula import (Constant, FormulaError, FormulaInvalid,
                              FormulaModel, from_decomps, parse_formula,
                              parse_constant, short_from_label, simulate)


def _f(short, label=None, unit="变化率"):
    return Factor(key=f"f_{short}", label=label or short, unit=unit, short=short)


def _model(mode, factors, rev, gm, consts=()):
    declared = {f.short for f in factors} | {c.name for c in consts}
    m = FormulaModel(mode=mode, factors=list(factors), constants=list(consts),
                     formulas={"revenue": parse_formula(rev, "revenue", declared),
                               "gross_margin": parse_formula(gm, "gross_margin",
                                                             declared)})
    m.validate()
    return m


class TestParse:
    def test_全角与数学符号等价(self):
        f = parse_formula("上期（营收）×（1＋量）÷ 2 − 价", "revenue", {"量", "价"})
        assert f.names() == {"量", "价", "营收"}
        assert ("上期", "营收") in f.lagged()

    @pytest.mark.parametrize("rhs,frag", [
        ("max(量, 价)", "只允许 上期"),
        ("量 ** 2", "加减乘除以外"),
        ("量 if 价 else 1", "白名单之外"),
        ("上期(量, 价)", "只能带一个名字"),
        ("上期(1)", "只能带一个名字"),
        ("营收 * 量", "裸写了「营收」"),
        ("未声明 * 量", "未声明的名字「未声明」"),
        ("上期(未声明)", "未声明的名字「未声明」"),
        ("'a' + 量", "不是数字"),
        ("量 +", "解析不了"),
        ("", "空的"),
    ])
    def test_白名单外的写法被拒绝并指明位置(self, rhs, frag):
        with pytest.raises(FormulaInvalid, match=frag):
            parse_formula(rhs, "revenue", {"量", "价"})

    def test_数字按原文转Decimal不经float(self):
        f = parse_formula("量 * 0.035", "revenue", {"量"})
        assert ("num", "0.035") in f.tokens()

    def test_记号全括号(self):
        f = parse_formula("上期(营收) * (1 + 量) - 价", "revenue", {"量", "价"})
        assert f.tokens() == [
            ("lp", "("), ("lp", "("), ("prev", "营收"), ("op", "*"),
            ("lp", "("), ("num", "1"), ("op", "+"), ("name", "量"), ("rp", ")"),
            ("rp", ")"), ("op", "-"), ("name", "价"), ("rp", ")")]

    def test_常量取值(self):
        assert parse_constant("78%") == D("0.78")
        assert parse_constant("１,２３４.5") == D("1234.5")
        with pytest.raises(FormulaInvalid):
            parse_constant("约八成")


class TestValidate:
    def test_缺一条公式(self):
        m = FormulaModel(mode="变化", factors=[_f("量")], formulas={
            "revenue": parse_formula("上期(营收)*(1+量)", "revenue", {"量"})})
        with pytest.raises(FormulaInvalid, match="缺少 毛利率"):
            m.validate()

    def test_模式只能二选一(self):
        with pytest.raises(FormulaInvalid, match="模式"):
            FormulaModel(mode="混合", factors=[]).validate()

    @pytest.mark.parametrize("bad", ["基期", "营收", "1量", "量 价", "量(吨)"])
    def test_短名不合法(self, bad):
        m = _model("变化", [_f("量")], "上期(营收)*(1+量)", "基期(毛利率)+量/100")
        m.factors.append(_f(bad))
        with pytest.raises(FormulaInvalid, match="不合法"):
            m.validate()

    def test_名字重复(self):
        m = _model("变化", [_f("量")], "上期(营收)*(1+量)", "基期(毛利率)+量/100")
        m.constants.append(Constant("量", D(1), "x"))
        with pytest.raises(FormulaInvalid, match="重复"):
            m.validate()


class TestSimulate:
    def test_变化模式第0年取账本(self):
        m = _model("变化", [_f("量"), _f("价")],
                   "上期(营收) * (1+量) * (1+价)", "上期(毛利率) + 价 * 0")
        p = simulate(m, {"量": [D("0.1"), D("0.1")], "价": [D("0"), D("0.05")]},
                     base_revenue=D(100), base_margin=D("0.2"))
        assert p.revenue == [D("110.0"), D("127.05")]
        assert p.growth == [D("0.1"), D("0.155")]
        assert p.revenue0 == D(100)

    def test_水平模式第0年由基期因子代入公式_不用账本营收(self):
        """出货量×单价未必等于报表营收 —— 分子分母必须同口径。"""
        m = _model("水平", [_f("量", unit="万吨"), _f("价", unit="元"),
                           _f("本", unit="元")],
                   "量 * 价", "(价 - 本) / 价")
        p = simulate(m, {"量": [D(11)], "价": [D(10)], "本": [D(7)]},
                     base_factors={"量": D(10), "价": D(10), "本": D(8)},
                     base_revenue=D("999999"), base_margin=D("0.9"))
        assert p.revenue0 == D(100) and p.margin0 == D("0.2")
        assert p.growth == [D("0.1")] and p.margin == [D("0.3")]

    def test_上期与基期分别取上一年与第0年(self):
        m = _model("变化", [_f("增量", unit="pp")],
                   "上期(营收) * 1", "基期(毛利率) + 增量 / 100")
        p = simulate(m, {"增量": [D(-1), D(-2), D(-3)]},
                     base_revenue=D(1), base_margin=D("0.1415"))
        assert p.margin == [D("0.1315"), D("0.1215"), D("0.1115")]
        m2 = _model("变化", [_f("增量", unit="pp")],
                    "上期(营收) * 1", "上期(毛利率) + 增量 / 100")
        p2 = simulate(m2, {"增量": [D(-1), D(-1), D(-1)]},
                      base_revenue=D(1), base_margin=D("0.1415"))
        assert p2.margin == p.margin, "逐年 −1 与相对基期累计 −1/−2/−3 等价"

    def test_锚定后第2年绝对金额按锚定营收折算(self):
        """NVDA-1221：首年营收已换成季报锚定值，第 2 年的「中国增量」却仍除以锚定前的合成营收。"""
        m = _model("变化", [_f("x"), _f("d", unit="百万美元")],
                   "上期(营收) * (1 + x) + d", "上期(毛利率) * 1")
        v = {"x": [D("0.1"), D("0.1")], "d": [D(10), D(10)]}
        kw = dict(base_revenue=D(100), base_margin=D("0.5"))
        assert simulate(m, v, **kw).growth[1] == D(142) / D(120) - 1          # 没锚定：不变
        p = simulate(m, v, anchor_g1=D("0.5"), **kw)
        assert p.growth[0] == D("0.2")                                         # 首年仍是原样合成
        assert p.growth[1] == D(175) / D(150) - 1

    def test_锚定不改水平模式的第2年增速(self):
        """水平模式不读 上期(营收)：各年水平独立算出，换分母会把首年的差额挤进第 2 年。"""
        m = _model("水平", [_f("q"), _f("p")], "q * p", "1 - 1 / p")
        v = {"q": [D(11), D(12)], "p": [D(2), D(2)]}
        kw = dict(base_factors={"q": D(10), "p": D(2)})
        assert simulate(m, v, anchor_g1=D("0.5"), **kw).growth == simulate(m, v, **kw).growth

    def test_常量参与计算(self):
        m = _model("变化", [_f("稼动率变动", unit="pp")],
                   "上期(营收) * (1 + 稼动率变动 / 100 / 上期稼动率)",
                   "基期(毛利率)", [Constant("上期稼动率", D("0.78"), "年报")])
        p = simulate(m, {"稼动率变动": [D("-3")]},
                     base_revenue=D(1), base_margin=D("0.2"))
        assert abs(p.growth[0] - D(-3) / 100 / D("0.78")) < D("1e-26")

    def test_上期因子在第1年取基期因子值(self):
        m = _model("变化", [_f("价", unit="元")],
                   "上期(营收) * 价 / 上期(价)", "基期(毛利率)")
        p = simulate(m, {"价": [D(11), D("12.1")]}, base_factors={"价": D(10)},
                     base_revenue=D(100), base_margin=D("0.2"))
        assert p.growth == [D("0.1"), D("0.1")]

    def test_除以零与缺取值明确报错(self):
        m = _model("水平", [_f("量"), _f("价")], "量 * 价", "(价 - 量) / 价")
        with pytest.raises(FormulaError, match="第 1 年毛利率.*除以零"):
            simulate(m, {"量": [D(1)], "价": [D(0)]},
                     base_factors={"量": D(1), "价": D(1)})
        with pytest.raises(FormulaError, match="缺「价」第 2 年"):
            simulate(m, {"量": [D(1), D(1)], "价": [D(1)]},
                     base_factors={"量": D(1), "价": D(1)})
        with pytest.raises(FormulaError, match="基期\\(价\\)|取不到|缺「价」"):
            simulate(m, {"量": [D(1)], "价": [D(1)]}, base_factors={"量": D(1)})

    def test_变化模式缺账本基期报错(self):
        m = _model("变化", [_f("量")], "上期(营收)*(1+量)", "基期(毛利率)")
        with pytest.raises(FormulaError, match="变化模式需要第 0 年"):
            simulate(m, {"量": [D(0)]})

    def test_需要基期值的因子(self):
        lv = _model("水平", [_f("量"), _f("价"), _f("闲置")], "量 * 价", "价 / 价")
        assert [f.short for f in lv.needs_base()] == ["量", "价"]
        ch = _model("变化", [_f("量"), _f("价")],
                    "上期(营收) * 价 / 上期(价)", "基期(毛利率) + 量")
        assert [f.short for f in ch.needs_base()] == ["价"]


class TestLegacy:
    """**旧格式翻译后逐位相同**（spec 五）。"""

    REV = Decomposition("revenue", Op.MULTIPLY, [
        Factor("capacity", "名义产能（万吨）", "变化率"),
        Factor("asp", "平均单价", "变化率")])
    GM = Decomposition("gross_margin", Op.ADD_PP, [
        Factor("cu", "铜箔采购价", "pp"), Factor("mix", "高端占比提升", "pp")])
    YEARS = {"capacity": ["0.035", "0.12", "-0.04"],
             "asp": ["0.02", "-0.015", "0.0725"],
             "cu": ["-1.2", "-2.5", "0.3"], "mix": ["0.8", "1.6", "2.4"]}

    def _vals(self, m):
        return {f.short: [D(x) for x in self.YEARS[f.key]] for f in m.factors}

    def test_短名生成(self):
        taken: set[str] = set()
        assert short_from_label("名义产能（万吨）", taken) == "名义产能万吨"
        assert short_from_label("名义产能(万吨)", taken) == "名义产能万吨2"
        assert short_from_label("3D封装占比", taken) == "f3D封装占比"

    def test_翻译后的公式文本(self):
        m = from_decomps([self.REV, self.GM])
        assert m.legacy and m.mode == "变化"
        assert m.describe("revenue") == "营收 = 上期(营收)*(1+名义产能万吨)*(1+平均单价)"
        assert m.describe("gross_margin") == \
            "毛利率 = 基期(毛利率)+(铜箔采购价+高端占比提升)/100"

    def test_与旧引擎逐位相同(self):
        m = from_decomps([self.REV, self.GM])
        base = D("0.2647")
        p = simulate(m, self._vals(m), base_revenue=D("20345678901.23"),
                     base_margin=base)
        for t in range(3):
            vals = {k: D(v[t]) for k, v in self.YEARS.items()}
            assert p.growth[t] == compose(self.REV, vals)
            assert p.margin[t] == compose(self.GM, vals, base=base)

    def test_锚定平移与旧margin_bases逐位相同(self):
        """旧：第 2 年起基期 = 锚定值 − 第 1 年累计 pp/100。"""
        m = from_decomps([self.REV, self.GM])
        base, a1 = D("0.2647"), D("0.306912")
        p = simulate(m, self._vals(m), base_revenue=D(1), base_margin=base,
                     anchor_y1=a1)
        cum1 = D(self.YEARS["cu"][0]) + D(self.YEARS["mix"][0])
        shifted = a1 - cum1 / 100
        vals1 = {k: D(v[0]) for k, v in self.YEARS.items()}
        assert p.margin[0] == compose(self.GM, vals1, base=base), "第 1 年不替换"
        for t in (1, 2):
            vals = {k: D(v[t]) for k, v in self.YEARS.items()}
            assert p.margin[t] == compose(self.GM, vals, base=shifted)

    def test_上期毛利率公式在锚定后自然承接(self):
        m = _model("变化", [_f("增量", unit="pp")], "上期(营收)*1",
                   "上期(毛利率) + 增量 / 100")
        p = simulate(m, {"增量": [D(0), D(1)]}, base_revenue=D(1),
                     base_margin=D("0.2"), anchor_y1=D("0.3"))
        assert p.margin == [D("0.2"), D("0.31")]


# ── 分业务线（2026-12-27）与 min ────────────────────────────────────

from ir_agent import formula as F  # noqa: E402


def _by_line(decls, forms, short=(), consts=(), margin=""):
    from ir_agent.drivers import Factor
    fs = [Factor(key=f"k_{s}", label=s, unit="x", short=s) for s in short]
    cs = [F.Constant(n, D(v), "测试") for n, v in consts]
    names = set(short) | {n for n, _ in consts}
    lines = F.build_lines([(n, D(r), None if m is None else D(m), "年报") for n, r, m in decls], forms, names)
    m = F.FormulaModel(mode=F.BY_LINE, factors=fs, constants=cs, lines=lines,
                       formulas=F.total_formulas(lines, margin, names))
    m.validate()
    return m


def test_两条业务线各自算_公司营收相加_毛利率按收入加权():
    m = _by_line([("汽车", 80, ".2"), ("储能", 20, ".3")],
                 {"营收_汽车": "上期(营收_汽车) * (1 + 车增速)", "毛利率_汽车": "上期(毛利率_汽车) + 车毛利变动 / 100",
                  "营收_储能": "装机 * 单价", "毛利率_储能": "1 - 单位成本 / 单价"},
                 ("车增速", "车毛利变动", "装机", "单价", "单位成本"))
    assert {f.short for f in m.needs_base()} == {"装机", "单价", "单位成本"}
    p = F.simulate(m, {"车增速": [D(".1"), D(0)], "车毛利变动": [D(1), D(0)], "装机": [D(20), D(40)],
                       "单价": [D(2), D(2)], "单位成本": [D("1.4"), D(1)]},
                   base_factors={"装机": D(10), "单价": D(2), "单位成本": D("1.4")})
    assert p.revenue0 == 100 and p.margin0 == D(".22")
    assert p.revenue == [128, 168] and p.lines["储能"]["revenue"] == [20, 40, 80]
    assert p.margin == [(88 * D(".21") + 40 * D(".3")) / 128, (88 * D(".21") + 80 * D(".5")) / 168]


def test_还没有收入的业务从零开始():
    m = _by_line([("主业", 100, None), ("新品", 0, None)],
                 {"营收_主业": "上期(营收_主业) * (1 + g)", "营收_新品": "上期(营收_新品) + 新增"}, ("g", "新增", "pp"),
                 margin="上期(毛利率) + pp / 100")
    p = F.simulate(m, {"g": [D(0)] * 2, "新增": [D(0), D(50)], "pp": [D(1)] * 2}, base_margin=D(".4"))
    assert p.growth == [0, D(".5")] and p.margin == [D(".41"), D(".42")]


def test_销量不超过产能():
    m = _by_line([("板", 60, None), ("其他", 5, None)],
                 {"营收_板": "min(需求, 产能 * 最高利用率) * 单价", "营收_其他": "上期(营收_其他)"},
                 ("需求", "产能", "单价", "pp"), [("最高利用率", ".9")], margin="上期(毛利率) + pp / 100")
    p = F.simulate(m, {"需求": [D(80), D(200)], "产能": [D(100), D(100)], "单价": [D(1)] * 2, "pp": [D(0)] * 2},
                   base_factors={"需求": D(60), "产能": D(100), "单价": D(1)}, base_margin=D(".2"))
    assert p.lines["板"]["revenue"] == [60, 80, 90]
    assert ("fn", "MIN") in m.lines[0].revenue.tokens() and ("sep", ",") in m.lines[0].revenue.tokens()


def test_后面的业务线可以用前面算好的():
    m = _by_line([("设备", 100, None), ("服务", 20, None)],
                 {"营收_设备": "上期(营收_设备) * (1 + g)", "营收_服务": "上期(营收_服务) + 营收_设备 * 挂载率"},
                 ("g", "挂载率", "pp"), margin="上期(毛利率) + pp / 100")
    assert {f.short for f in m.factors_of("revenue")} == {"g", "挂载率"}
    assert F.simulate(m, {"g": [D(".1")], "挂载率": [D(".1")], "pp": [D(0)]}, base_margin=D(".2")).revenue == [141]


@pytest.mark.parametrize("decls, forms, margin, why", [
    ([("A", 1, ".1"), ("B", 1, ".1")], {"营收_A": "g", "毛利率_A": "g", "营收_B": "g"}, "", "B 没写"),
    ([("A", 1, ".1")], {"营收_A": "g"}, "", "缺少毛利率"),
    ([("A", 1, ".1")], {"营收_A": "g", "毛利率_A": "g"}, "g", "不要再写"),
    ([("A", 1, ".1"), ("B", 1, ".1")], {"营收_A": "营收_B", "营收_B": "g"}, "g", "还没算出来"),
    ([("A", 1, ".1")], {"营收_A": "g", "营收_C": "g"}, "g", "没有对应"),
    ([("A", 1, ".1")], {}, "g", "缺营收公式"),
    ([("A", 1, ".1")], {"营收_A": "min(g)"}, "g", "至少要有两项"),
    ([("A", 1, ".1")], {"营收_A": "max(g, 1)"}, "g", "不提供 max"),
])
def test_业务线写错时说清哪里错(decls, forms, margin, why):
    with pytest.raises(F.FormulaInvalid, match=why):
        _by_line(decls, forms, ("g",), margin=margin)
