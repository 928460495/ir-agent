"""单位与重复检查（第二批第 4 项）。不调模型、不联网。"""
from __future__ import annotations

import json
import re
from decimal import Decimal as D
from pathlib import Path

import pytest

from ir_agent import assume
from ir_agent import methodology_review as MR
from ir_agent import unit_checks as U
from ir_agent.methodology import parse as parse_meth

ARCHIVED = json.loads((Path(__file__).parent / "fixtures" / "archived_formulas.json").read_text(encoding="utf-8"))

HEAD = """模式: 变化
因子: 量 | 销量同比 | {u1} | 年报 | 销量
因子: 价 | 提价幅度 | {u2} | 年报 | 提价
因子: 本 | 成本对毛利率的影响 | {u3} | 年报 | 成本
常量: 上期份额 | {const} | 年报
公式: 营收 = {rev}
公式: 毛利率 = {gm}
"""


def _dsl(rev="上期(营收) × (1 + 量) × (1 + 价 / 100)", gm="上期(毛利率) + 本 / 100",
         u1="变化率", u2="pp", u3="百分点", const="25%"):
    return HEAD.format(rev=rev, gm=gm, u1=u1, u2=u2, u3=u3, const=const)


def _issues(**kw):
    return U.formula_issues(parse_meth(_dsl(**kw)).model)


class TestFamily:
    @pytest.mark.parametrize("unit,fam", [
        ("pp", "pp"), ("百分点", "pp"), ("个百分点", "pp"), ("PP", "pp"), ("变化率", "ratio"),
        ("变化率（小数）", "ratio"), ("小数（0.01=1pp）", "ratio"), ("比例", "ratio"), ("比率", "ratio"),
        ("百万美元", "money"), ("元/公斤", "money"), ("万头", "quantity"), ("公斤/头", "quantity"),
        ("倍数", "quantity"), ("GWh", "quantity"), ("美元/桶", "money"), ("bp", "bp")])
    def test_认得的单位(self, unit, fam):
        assert U.family(unit) == fam

    @pytest.mark.parametrize("unit", ["%", "％", "百分比", "百分率", "pct", "percent", "份额%"])
    def test_说不清是百分点还是比率的单位不认(self, unit):
        assert U.family(unit) is None


class TestFormula:
    def test_写对的不报(self):
        assert _issues() == []

    @pytest.mark.parametrize("kw,who", [
        (dict(rev="上期(营收) × (1 + 量) × (1 + 价)"), "价"),               # 忘除以 100
        (dict(gm="上期(毛利率) + 本"), "本"),
        (dict(gm="上期(毛利率) + (价 + 本)"), "本"),                       # 整组忘除
        (dict(rev="上期(营收) × (1 + 量 + 价 / 上期份额)"), "价"),          # 除了份额，没除 100
        (dict(gm="上期(毛利率) − 本 × 上期份额"), "本"),
    ])
    def test_百分点忘除以100(self, kw, who):
        got = _issues(**kw)
        assert len(got) == 1 and f"「{who}」" in got[0].why and "没有除以 100" in got[0].why

    @pytest.mark.parametrize("kw", [
        dict(rev="上期(营收) × (1 + 量 / 100) × (1 + 价 / 100)"),
        dict(rev="上期(营收) × (1 + (量 + 价) / 100)"),                     # 混在一组里除
        dict(gm="上期(毛利率) + 量 / 100 + 本 / 100")])
    def test_比率多除了100(self, kw):
        got = _issues(**kw)
        assert len(got) == 1 and "「量」" in got[0].why and "又除以 100" in got[0].why

    @pytest.mark.parametrize("kw", [
        dict(gm="上期(毛利率) + (价 + 本) / 100"),
        dict(gm="上期(毛利率) + 本 × 0.01"),
        dict(rev="上期(营收) × (1 + 量 + 价 / 100 / 上期份额)"),
        dict(rev="上期(营收) × (1 + 量 + 价 / 上期份额)", const="25"),       # 常量也按百分数写，单位抵消
        dict(rev="上期(营收) × (100 + 价) / 100 × (1 + 量)"),               # 指数写法
        dict(rev="上期(营收) × (1 + 量 × 上期份额 + 价 ÷ 100)"),
        dict(gm="上期(毛利率) + 价 / 100 − 本 ÷ 100 / (1 + 价 / 100)"),
    ])
    def test_合理写法不误报(self, kw):
        assert _issues(**kw) == []

    @pytest.mark.parametrize("kw", [
        dict(gm="上期(毛利率) + (本 − 上期份额) / 100", const="1.2"),        # 常量按百分点写
        dict(gm="上期(毛利率) + 本 / 100 − 上期份额 / 100", const="1.2"),
        dict(gm="上期(毛利率) + (本 + 0.5) / 100"),
        dict(rev="上期(营收) × (1 + 量 + 1 / 100) × (1 + 价 / 100)"),
        dict(gm="上期(毛利率) + 本 × 上期份额", const="0.01"),               # 换算常量
        dict(rev="上期(营收) × (1 + 量 × 上期份额 / 100) × (1 + 价 / 100)", const="1.2")])
    def test_数字和常量说不清口径时_有一种读法对得上就不拦(self, kw):
        assert _issues(**kw) == []

    def test_提示里没有残句(self):
        m = parse_meth(_dsl(rev="上期(营收) × (1 + 上期份额 / 100 + 量)", const="30%")).model
        assert all("单位是（" not in i.why for i in U.formula_issues(m))

    def test_带实物单位的换算不管(self):
        m = parse_meth("""模式: 水平
因子: 量 | 出货量 | 万吨 | 年报 | 出货量
因子: 价 | 单价 | 元/吨 | 年报 | 单价
因子: 本 | 单位成本 | 元/吨 | 年报 | 单位成本
公式: 营收 = 量 × 价 / 100
公式: 毛利率 = (价 − 本) ÷ 价
""").model
        assert U.formula_issues(m) == []


@pytest.mark.parametrize("name", sorted(ARCHIVED))
def test_已有研报的公式一条都不误拦(name):
    model = assume._model_from_dict(ARCHIVED[name])
    assert U.verdicts(model, "") == []


def test_已有公式删掉除以100就会被拦():
    """拿真公式造错：凡是有「/100」的，删掉后都要报。"""
    hit = tried = 0
    for d in ARCHIVED.values():
        for tgt, text in d["formulas"].items():
            bad = re.sub(r"[/÷]\s*100(?!\d)", "", text)
            if bad == text:
                continue
            tried += 1
            m = assume._model_from_dict({**d, "formulas": {**d["formulas"], tgt: bad}})
            for c in m.constants:                         # 现行提示词要求比率常量写 %；没写的说不清口径，不拦
                object.__setattr__(c, "raw", f"{c.value * 100}%")
            hit += bool(U.formula_issues(m))
    assert (tried, hit) == (16, 16)


class TestVerdicts:
    def test_致命且指到公式那一句(self):
        draft = _dsl(gm="上期(毛利率) + 本")
        got = MR.code_issues(draft, "", model=parse_meth(draft).model)
        v = next(v for v in got if v.subject.endswith("单位"))
        assert (v.level, v.origin) == ("致命", "code") and v.suggest
        from ir_agent import sentences as S
        assert "毛利率 =" in S.split(draft)[v.sentences[0] - 1].text

    def test_单位名称不清楚_指到因子那一句(self):
        draft = _dsl(u2="%")
        got = [v for v in U.verdicts(parse_meth(draft).model, draft) if "单位名称" in v.subject]
        assert len(got) == 1 and "「%」" in got[0].why and "百分点" in got[0].suggest
        assert got[0].sentences == (3,)


MODEL = parse_meth(_dsl()).model


class TestRows:
    def _v(self, *rows):
        draft = "\n".join(rows)
        return U.row_verdicts(draft, MODEL)

    def test_理由与取值差100倍_退回(self):
        got = self._v("假设: 价 | 第1年 | 0.01 | 0.0547 | 0.06 | 上半年提升 5.47 个百分点 | 年报")
        assert len(got) == 1 and got[0].level == "致命" and got[0].sentences == (1,)
        assert "5.47" in got[0].why and "0.0547" in got[0].why and "单位确认" in got[0].suggest

    def test_写明单位确认后放行(self):
        assert self._v("假设: 价 | 第1年 | 0.01 | 0.0547 | 0.06 | 上半年提升 5.47 个百分点。单位确认：只有 1% 的产品提价 | 年报") == []

    def test_变化率写成裸数_退回(self):
        assert len(self._v("假设: 量 | 第1年 | 3 | 5 | 8 | 指引增长 5% | 年报")) == 1

    @pytest.mark.parametrize("row", [
        "假设: 价 | 第1年 | 1 | 5.47 | 6 | 上半年提升 5.47 个百分点 | 年报",
        "假设: 量 | 第1年 | 3% | 5% | 8% | 指引增长 5% | 年报",
        "假设: 量 | 第1年 | 3% | 5% | 8% | 占比 50%，增长 500% 不可能；中性取 5% | 年报",
        "假设: 价 | 第1年 | 1 | 2 | 3 | 销量 200 万吨，2025 年 | 年报"])
    def test_对得上或无关的数字不报(self, row):
        assert self._v(row) == []

    def test_同一因子同一年填两次_退回(self):
        got = self._v("假设: 价 | 第1年 | 1 | 2 | 3 | 甲 | 年报", "假设: 提价幅度 | 第1年 | 1 | 4 | 5 | 乙 | 年报",
                      "假设: 价 | 第2年 | 1 | 4 | 5 | 乙 | 年报")
        assert len(got) == 1 and "填了 2 次" in got[0].why and got[0].sentences == (1, 2)

    def test_费用率重复也退回(self):
        got = self._v("假设: 研发费用率 | 第1年 | 5% | 4% | 3% | 甲 | 年报", "假设: 研发费用率 | 第1年 | 6% | 4% | 3% | 乙 | 年报")
        assert len(got) == 1


class TestHints:
    ENV = dict(revenue=D(1000), margin=D("0.4"))

    def test_动一格超过5个百分点_提示(self):
        m = parse_meth(_dsl(rev="上期(营收) × (1 + 量) × (1 + 价)")).model
        cur = {"量": D("0.05"), "价": D(2), "本": D(1)}
        assert any("「价」" in x and "疑似单位" in x for x in U.hints(m, cur, prev=cur, **self.ENV))

    def test_不起作用的因子_提示(self):
        m = parse_meth(_dsl(rev="上期(营收) × (1 + 量) + 价 × 0")).model
        cur = {"量": D("0.05"), "价": D(2), "本": D(1)}
        assert any("「价」" in x and "不起作用" in x for x in U.hints(m, cur, prev=cur, **self.ENV))

    def test_只在下一年起作用的因子_不算不起作用(self):
        m = parse_meth(_dsl(rev="上期(营收) × (1 + 上期(价) / 100 × 量)")).model
        cur = {"量": D("0.05"), "价": D(2), "本": D(1)}
        assert U.hints(m, cur, prev=cur, **self.ENV) == []

    def test_份额很小时动一格影响大_不算单位错(self):
        m = parse_meth(_dsl(rev="上期(营收) × (1 + 量 / 上期份额)", gm="上期(毛利率) + (价 + 本) / 100", const="0.08")).model
        cur = {"量": D("0.005"), "价": D(2), "本": D(1)}
        assert U.hints(m, cur, prev=cur, **self.ENV) == []

    def test_正常的不提示(self):
        cur = {"量": D("0.05"), "价": D(2), "本": D(1)}
        assert U.hints(MODEL, cur, prev=cur, **self.ENV) == []

    def test_两个因子引同一账本项_提示(self):
        text = _dsl().replace("| 年报 | 销量", "| [[revenue_yoy]] | 销量").replace("| 年报 | 提价", "| [[revenue_yoy]] | 提价")
        assert any("同一" in x and "量" in x and "价" in x for x in U.shared_source_hints(parse_meth(text).model))

    def test_都引总营收不提示(self):
        text = _dsl().replace("| 年报 | 销量", "| [[revenue]] | 销量").replace("| 年报 | 提价", "| [[revenue]] | 提价")
        assert U.shared_source_hints(parse_meth(text).model) == []

    def test_只有影响相同不算重复(self):
        m = parse_meth(_dsl(rev="上期(营收) × (1 + 量 + 价 / 100)", gm="上期(毛利率) + 本 / 100")).model
        assert U.shared_source_hints(m) == []


class TestWiring:
    """接进第②③④步。"""

    DRAFT = "\n".join(f"假设: {n} | 第{y}年 | {v} | {v} | {v} | 判断 | 无数据（估计），参照历史"
                      for y in (1, 2) for n, v in (("量", "5%"), ("价", "2"), ("本", "1")))

    def _a(self, model=MODEL, draft=None):
        a = assume.parse(draft or self.DRAFT, 2, decomps=model)
        a.model, a.base_revenue, a.base_margin = model, D(1000), D("0.4")
        return a

    def test_判断项草稿的代码核对带上单位与重复(self):
        from ir_agent import assume_review as AR
        draft = self.DRAFT + "\n假设: 价 | 第2年 | 3 | 3 | 3 | 判断 | 无数据（估计），参照历史"
        got = AR.code_issues(draft, hay="", view=self._a(draft=draft))
        assert any(v.level == "致命" and v.subject.endswith("重复") for v in got)

    def test_提示进事实但不拦(self):
        bad = parse_meth(_dsl(rev="上期(营收) × (1 + 量) × (1 + 价)")).model       # 已签字的旧公式
        a = self._a(bad)
        got = U.assumption_hints(a)
        assert any("没有除以 100" in x for x in got) and any("影响过大" in x for x in got)

    def test_三档取值和影响都相同_提示(self):
        m = parse_meth(_dsl(rev="上期(营收) × (1 + 量 + 价 / 100)", gm="上期(毛利率) + 本 / 100", u2="变化率")
                       .replace("价 / 100", "价")).model
        a = self._a(m, self.DRAFT.replace("| 2 | 2 | 2 |", "| 5% | 5% | 5% |"))
        assert any("取值和影响都相同" in x for x in U.assumption_hints(a))
        assert not any("取值和影响都相同" in x for x in U.assumption_hints(self._a()))

    def test_算好的判断项没有提示(self):
        assert U.assumption_hints(self._a()) == []

    def test_没有分解式_不报错(self):
        assert U.assumption_hints(assume.AssumptionSet(code="", labels=[])) == []

    def test_旧档案第四步只提示(self):
        """已签字的判断项里公式单位有问题：check() 只进 problems，不进 blocking。"""
        from datetime import date

        from ir_agent.ledger import Fact, FactLedger, Method
        led = FactLedger()
        for k, v in (("revenue", "100000000000"), ("gross_margin", "0.4")):
            led.put(Fact(key=k, value=D(v), unit="x", period="2025FY", as_of=date(2026, 4, 1), source_id="t", method=Method.REPORTED))
        bad = parse_meth(_dsl(rev="上期(营收) × (1 + 量) × (1 + 价)")).model
        a = self._a(bad)
        facts = assume.check(a, 2, ledger=led, body="", as_of=date(2026, 5, 1), decomps=bad, base_margin=D("0.4"))
        assert not any("100" in x for x in facts.blocking)
        assert any("没有除以 100" in x for x in facts.problems)
