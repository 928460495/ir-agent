"""方法论预研的审核者（spec 2026-10-14 子项目二）。不调模型。"""
from __future__ import annotations

from datetime import date
from decimal import Decimal as D

import pytest

from ir_agent import methodology_review as R
from ir_agent.ledger import Fact, FactLedger, Method
from ir_agent.methodology import parse as parse_meth
from judge_stub import Judge, items

# 条目名对不上任何清单条目的回答（三次原文都要落盘，所以带上条目名前缀）
_UNRECOGNIZED = "[因子] 份额增速（不在清单）：通过"

AS_OF = date(2026, 10, 14)

CHANGE = """模式: 变化
因子: 份额增速 | 本司市占率（占全行业规模，非公司内部占比）同比增速 | 变化率 | [[company.market_share_delta]] | 市场份额
因子: 行业增速 | 行业全球市场规模同比增速 | 变化率 | Prismark | Prismark
因子: 提价 | 提价对毛利率的累计贡献 | pp | 调价函 | 调价
因子: 原料 | 原材料对毛利率的累计侵蚀 | pp | 年报风险因素 | 原材料价格
常量: 上期稼动率 | 78% | 年报经营情况讨论「产能利用率约78%」
公式: 营收 = 上期(营收) × (1 + 行业增速) × (1 + 份额增速)
公式: 毛利率 = 基期(毛利率) + (提价 + 原料) / 100
覆盖: 份额 | 份额增速
"""

LEVEL = """模式: 水平
因子: 量 | 出货量 | 万吨 | 年报 | 出货量
因子: 价 | 单价 | 元 | [[ccl.asp]] | 单价
因子: 本 | 单位成本 | 元 | 年报 | 单位成本
公式: 营收 = 量 × 价
公式: 毛利率 = (价 − 本) ÷ 价
"""


def _model(text):
    return parse_meth(text).model


def _ledger(**kv):
    """值写 (期间, 数) 或 (期间, 数, 单位)；不写单位记 x。"""
    led = FactLedger()
    for key, (per, v, *unit) in kv.items():
        led.put(Fact(key=key.replace("__", "."), value=D(v), unit=(unit or ["x"])[0], period=per,
                     as_of=date(2026, 4, 1), source_id="t", method=Method.REPORTED))
    return led


class TestChecklist:
    def test_七类条目(self):
        got = R.checklist(_model(CHANGE), ["需求", "份额"])
        kinds = [k for k, _ in got]
        assert kinds[0] == "模式" and kinds.count("因子") == 4
        assert ("正交", "份额增速 × 行业增速") in got     # 按声明顺序
        assert ("正交", "提价 × 原料") in got
        assert ("公式", "营收") in got and ("公式", "毛利率") in got
        assert ("常量", "上期稼动率") in got
        assert ("账本", "份额增速 [[company.market_share_delta]]") in got
        assert [s for k, s in got if k == "覆盖"] == ["需求", "份额"]

    def test_共用因子对只列一次_无主题不列覆盖(self):
        got = R.checklist(_model(LEVEL), [])
        assert got.count(("正交", "价 × 本")) == 1
        assert ("正交", "量 × 价") in got
        assert not any(k == "覆盖" for k, _ in got)


class TestParse:
    EXP = [("模式", "模式"), ("因子", "份额增速（本司市占率（占全行业规模，非公司内部占比）同比增速）"),
           ("公式", "营收")]

    def test_按预期条目名匹配_条目名里有括号和冒号也行(self):
        raw = ("- [模式] 模式：通过\n"
               "**[因子] 份额增速（本司市占率（占全行业规模，非公司内部占比）同比增速）：提醒"
               "　分母是全行业：口径需对齐**\n"
               "[公式] 营收：待采集　缺行业规模数据\n")
        got = R.parse(raw, self.EXP)
        assert [v.level for v in got] == ["通过", "提醒", "待采集"]
        assert got[1].why.startswith("分母是全行业：口径需对齐")

    def test_漏答与没写理由都算不完整(self):
        with pytest.raises(R.ReviewIncomplete, match=r"没有给出结论.*\[公式\] 营收"):
            R.parse("[模式] 模式：通过\n[因子] 份额增速（本司市占率（占全行业规模，"
                    "非公司内部占比）同比增速）：通过", self.EXP)
        with pytest.raises(R.ReviewIncomplete, match="没写理由"):
            R.parse("[模式] 模式：致命\n[因子] 份额增速（本司市占率（占全行业规模，"
                    "非公司内部占比）同比增速）：通过\n[公式] 营收：通过", self.EXP)

    def test_四级之外的结论不认(self):
        with pytest.raises(R.ReviewIncomplete):
            R.parse("[模式] 模式：还行　x\n[因子] 份额增速（本司市占率（占全行业规模，"
                    "非公司内部占比）同比增速）：通过\n[公式] 营收：通过", self.EXP)


# ── 2026-12-14 审查 3.2：阶段② 试算与展示用换算后的基期，与阶段③ 同一口径（ADBE-1213）──
ADBE_LV = """模式: 水平
因子: 体验 | 数字体验收入 | 百万美元 | [[seg_rev.de]] | Digital Experience
因子: 媒体 | 数字媒体收入 | 百万美元 | [[seg_rev.dm]] | Digital Media
公式: 营收 = 体验 + 媒体
公式: 毛利率 = 0.89
"""


def _usd_ledger():
    led = FactLedger()
    for k, v in (("seg_rev.de", "5864000000"), ("seg_rev.dm", "17650000000"),
                 ("revenue", "23514000000")):
        led.put(Fact(key=k, value=D(v), unit="美元", currency="USD", period="2025FY",
                     as_of=date(2026, 4, 1), source_id="t", method=Method.REPORTED))
    led.put(Fact(key="gross_margin", value=D("0.89"), unit="ratio", period="2025FY",
                 as_of=date(2026, 4, 1), source_id="t", method=Method.REPORTED))
    return led


class TestLedgerBaseShared:
    def test_试算用换算后的基期_与阶段3合成一致_ADBE1213(self):
        from ir_agent import assume
        led, m = _usd_ledger(), _model(ADBE_LV)
        txt = R.extra_facts(m, ledger=led, as_of=AS_OF)
        assert "营收：公式第 0 年 = 23514；" in txt        # ir 报表栏固定按亿元显示（市场差异）
        a = assume.AssumptionSet(code="ADBE", labels=["2026"])
        a.model = m
        assume._fill_from_ledger(a, led, AS_OF)
        assert assume._simulate(a, assume.Case.BASE, D("0.89")).revenue0 == D("23514")

    def test_账本声明展示写出换算(self):
        txt = R.extra_facts(_model(ADBE_LV), ledger=_usd_ledger(), as_of=AS_OF)
        assert "= 5864000000 美元，已换算为 5864 百万美元（代码按此填基期）" in txt

    def test_账本声明展示_单位相同只写一个值(self):
        lv = ADBE_LV.replace("百万美元", "美元")
        txt = R.extra_facts(_model(lv), ledger=_usd_ledger(), as_of=AS_OF)
        assert "seg_rev.de@2025FY = 5864000000 美元（代码按此填基期）" in txt

    def test_账本声明展示_相除线索写明不由代码填(self):
        lv = ADBE_LV.replace("| [[seg_rev.de]] |", "| [[seg_rev.de]] 除以 [[revenue]] |")
        txt = R.extra_facts(_model(lv), ledger=_usd_ledger(), as_of=AS_OF)
        assert "线索是两个 key 相除，基期由 AI 补" in txt
        assert "缺 体验 的基期值" in txt

    def test_账本声明展示_单位换不了写明(self):
        lv = ADBE_LV.replace("数字体验收入 | 百万美元", "数字体验收入 | 亿元")
        txt = R.extra_facts(_model(lv), ledger=_usd_ledger(), as_of=AS_OF)
        assert "账本单位 美元 换不成因子单位 亿元，基期由 AI 补" in txt


class TestAnnotate:
    def test_引文与占位符核验不过只标注(self):
        led = _ledger(company__market_share=("2025FY", "0.08"))
        vs = [R.Verdict("因子", "a", "提醒", "据「产能利用率约78%」与 [[company.market_share@2025FY]]"),
              R.Verdict("因子", "b", "提醒", "据「凭空捏造的一句话」与 [[foo.bar@2025FY]]")]
        got = R.annotate_quotes(vs, hay="……产能利用率约78%……", ledger=led, as_of=AS_OF)
        assert got[0].quote_note == ""
        assert "找不到" in got[1].quote_note and "foo.bar" in got[1].quote_note
        assert got[1].level == "提醒", "只标注，不改结论"


class TestExtraFacts:
    def test_账本取值_命中次数_覆盖(self):
        led = _ledger(company__market_share_delta=("2025FY", "0.0087"))
        m = parse_meth(CHANGE)
        txt = R.extra_facts(m.model, ledger=led, as_of=AS_OF,
                            sections="Prismark 数据。", themes=["份额", "政策"],
                            coverage_decl=m.coverage_decl)
        assert "company.market_share_delta@2025FY = 0.0087" in txt
        assert "Prismark:1" in txt
        assert "份额：✓" in txt and "政策：？" in txt

    def test_水平模式第0年试算与报表并排(self):
        led = _ledger(ccl__asp=("2025FY", "10", "元"), revenue=("2025FY", "1000000000", "元"),
                      gross_margin=("2025FY", "0.25", "ratio"))
        txt = R.extra_facts(_model(LEVEL), ledger=led, as_of=AS_OF)
        assert "缺 量、本 的基期值" in txt

    def test_水平模式基期齐全时给出试算(self):
        lv = LEVEL.replace("| 年报 | 出货量", "| [[ccl.qty]] | 出货量") \
                  .replace("| 年报 | 单位成本", "| [[ccl.cost]] | 单位成本")
        led = _ledger(ccl__asp=("2025FY", "10", "元"), ccl__qty=("2025FY", "100", "万吨"),
                      ccl__cost=("2025FY", "7.5", "元"), revenue=("2025FY", "100000000000", "元"),
                      gross_margin=("2025FY", "0.25", "ratio"))
        txt = R.extra_facts(_model(lv), ledger=led, as_of=AS_OF)
        assert "营收：公式第 0 年 = 1000；报表 = 1000（亿元）" in txt
        assert "毛利率：公式第 0 年 = 0.25；报表 = 0.25" in txt


ANNUAL = "年报经营情况讨论：产能利用率约78%，全年平稳。"


def _run(proposer, judge, **kw):
    kw.setdefault("sections", ANNUAL)
    return R.propose_and_review(proposer, judge, industry="电子", code="600183",
                                prompt="预研提示词", materials="资料",
                                themes=kw.pop("themes", ["份额"]),
                                ledger=FactLedger(), as_of=AS_OF, **kw)


class _Proposer:
    def __init__(self, *outs):
        self.outs, self.prompts = list(outs), []

    def __call__(self, p):
        self.prompts.append(p)
        return self.outs[min(len(self.prompts), len(self.outs)) - 1]


# CHANGE 的句号：S1 模式、S2-S5 因子、S6 常量、S7 公式·营收、S8 公式·毛利率、S9 覆盖
FIX_MODE = "改 S1: 模式: 变化"


class TestRounds:
    def test_第一轮通过(self):
        m, res, rounds, disputes = _run(_Proposer(CHANGE), Judge())
        assert res.rounds == 1 and not res.fatal() and len(rounds) == 1
        assert m.model.mode == "变化" and res.fingerprint and disputes == []

    def test_致命即驳回_第二轮补丁通过_反馈带上致命项(self):
        j = Judge({("正交", "份额增速 × 行业增速"): "致命"}, {},
                  sentences={("正交", "份额增速 × 行业增速"): (7,)})
        p = _Proposer(CHANGE, "改 S7: 公式: 营收 = 上期(营收) × (1 + 行业增速)")
        m, res, rounds, _ = _run(p, j)
        assert res.rounds == 2 and len(rounds) == 2 and rounds[0].review.fatal()
        assert "致命" in p.prompts[1] and "份额增速 × 行业增速" in p.prompts[1]
        assert "当前稿（已编句号）" in p.prompts[1], "第 2 轮只出补丁，附编了句号的当前稿"
        assert m.rationale.count("公式: 营收") == 1 and "(1 + 份额增速)" not in m.rationale

    def test_提醒与待采集不驳回(self):
        _, res, _, _ = _run(_Proposer(CHANGE), Judge({"因子": "提醒", "常量": "待采集"}))
        assert res.rounds == 1 and len(res.flagged()) == 5

    def test_代码检查不过也算一轮_见读不出来(self):
        p = _Proposer("胡言乱语", CHANGE)
        _, res, rounds, _ = _run(p, Judge())
        assert res.rounds == 2 and rounds[0].review is None and rounds[0].code

    def test_最多三轮(self):
        assert R.MAX_ROUNDS == 3
        assert "最多 3 轮" in R.__doc__ and "最多 5" not in R.__doc__

    def test_三轮仍致命_返回争议_不抛(self):
        """spec 5.6a：三轮仍致命 → 升级流程，争议随返回值交给调用方（full 当场停下）。"""
        j = Judge({"模式": "致命"}, sentences={"模式": (1,)})
        m, res, rounds, disputes = _run(
            _Proposer(CHANGE, FIX_MODE, FIX_MODE), j)
        assert len(rounds) == R.MAX_ROUNDS == 3
        assert [d.item for d in disputes] == ["模式"] and m.loop.escalated
        assert m.model.mode == "变化", "争议时仍返回撰写者第 3 轮稿的读数"

    def test_第一轮读不出来_不调审核者_下一轮允许全稿(self):
        j, p = Judge(), _Proposer("胡言乱语", CHANGE)
        m, res, rounds, _ = _run(p, j)
        assert len(j.prompts) == 1, "第 1 轮读不出来：不调审核者"
        r1 = rounds[0]
        assert r1.review is None and len(r1.code) == 1
        v = r1.code[0]
        assert (v.kind, v.level, v.origin) == ("代码", "致命", "code")
        assert v.why.startswith("无法读数：")
        assert "整稿" not in p.prompts[0] and "输出**全稿**" in p.prompts[1]
        # 修复轮 1：整稿重写的提示词也要带当前（读不出的）编了句号的稿子，撰写者才有的放矢
        assert "当前稿（已编句号）" in p.prompts[1] and "[S1] 胡言乱语" in p.prompts[1]
        assert res.rounds == 2 and m.model.mode == "变化"

    def test_三轮都读不出来_停下并带最后一稿(self):
        with pytest.raises(R.ReviewStop, match="读不出") as e:
            _run(_Proposer("胡言乱语"), Judge())
        assert len(e.value.rounds) == 3 and e.value.last == "胡言乱语"

    def test_常量行数字在年报里找不到_成为代码事实_审核者判致命退回(self):
        p = _Proposer(CHANGE, "改 S6: 常量: 上期稼动率 | 80% | 年报「产能利用率约80%」")
        _, res, rounds, _ = _run(p, Judge({"数字": "致命"}, sentences={"数字": (6,)}),
                                 sections="年报：产能利用率约80%。")
        c = rounds[0].code
        assert [(v.kind, v.level, v.origin, v.subject, v.sentences) for v in c] == [
            ("代码", "事实", "code", "S6 数字核对", (6,))]
        assert "数字找不到" in c[0].why and "78" in c[0].why
        assert res.rounds == 2 and not res.fatal()
        assert rounds[0].review is not None, "能读数的稿子照常送审核者，代码致命并入本轮"

    def test_因子行数字也核_公式行不核_无数字的行不产生结论(self):
        raw = CHANGE.replace("[[company.market_share_delta]]", "年报称 9999 点")
        _, _, rounds, _ = _run(_Proposer(raw, raw, raw), Judge())
        subs = [v.subject for v in rounds[0].code]
        assert subs == ["S2 数字核对"], "只有含数字且找不到的因子行；公式里的 100、常量里的 78 不报"

    def test_占位符里的期间不当数字核(self):
        raw = CHANGE.replace("[[company.market_share_delta]]",
                             "[[company.market_share_delta@2025FY]]")
        _, res, rounds, _ = _run(_Proposer(raw), Judge())
        assert rounds[0].code == [] and res.rounds == 1

    def test_带列表前缀_加粗_编号的常量与因子行也核数字(self):
        raw = ("模式: 变化\n"
               "**因子**: 份额增速 | 本司市占率同比增速 | 变化率 | 线索里有 9999 点 | 市场份额\n"
               "因子: 行业增速 | 行业增速 | 变化率 | Prismark | Prismark\n"
               "- 常量: 上期稼动率 | 8888% | 年报\n"
               "1. 常量: 另一个 | 78% | 年报\n"
               "公式: 营收 = 上期(营收) × (1 + 行业增速) × (1 + 份额增速)\n"
               "公式: 毛利率 = 基期(毛利率) + 份额增速 / 100\n")
        _, _, rounds, _ = _run(_Proposer(raw, raw, raw), Judge(), themes=[])
        assert sorted(v.subject for v in rounds[0].code) == ["S2 数字核对", "S4 数字核对"]

    def test_因子行只核数据线索_名称单位检索词里的数字不核(self):
        base = ("模式: 变化\n"
                "因子: 先进制程占比 | 28nm及以下制程收入占比变化 | 3个月环比 | 年报 | 28nm 制程\n"
                "因子: 行业增速 | 行业增速 | 变化率 | Prismark | Prismark\n"
                "公式: 营收 = 上期(营收) × (1 + 行业增速) × (1 + 先进制程占比)\n"
                "公式: 毛利率 = 基期(毛利率) + 先进制程占比 / 100\n")
        _, _, rounds, _ = _run(_Proposer(base), Judge(), themes=[])
        assert rounds[0].code == []
        bad = base.replace("| 年报 | 28nm", "| 年报称先进制程占比 7777 | 28nm")
        _, _, rounds, _ = _run(_Proposer(bad, bad, bad), Judge(), themes=[])
        assert [v.subject for v in rounds[0].code] == ["S2 数字核对"]
        assert "7777" in rounds[0].code[0].why and "28" not in rounds[0].code[0].why

    def test_常量行只核数值与出处两栏_名称里的数字不核(self):
        raw = CHANGE.replace("常量: 上期稼动率 |", "常量: 稼动率28nm |")
        _, _, rounds, _ = _run(_Proposer(raw), Judge())
        assert rounds[0].code == []

    def test_第三轮改好也通过_不升级(self):
        """原 test_第四轮改好也算通过 在 3 轮上限下的对应：第 3 轮才改好 = 通过，不升级。"""
        F = {"模式": "致命"}
        j = Judge(F, F, {}, sentences={"模式": (1,)})
        m, res, rounds, disputes = _run(_Proposer(CHANGE, FIX_MODE, FIX_MODE), j)
        assert res.rounds == 3 and not res.fatal() and len(rounds) == 3
        assert disputes == [] and not m.loop.escalated

    def test_补丁给常量行补句号后仍能读数(self):
        p = _Proposer(CHANGE, "改 S6: 常量: 上期稼动率 | 78% | 年报「产能利用率约78%」")
        j = Judge({("常量", "上期稼动率"): "致命"}, {},
                  sentences={("常量", "上期稼动率"): (6,)})
        m, res, _, _ = _run(p, j)
        assert res.rounds == 2 and m.model.constants[0].value is not None

    def test_审核者漏答先补答_不消耗提出者轮数(self):
        class Once(Judge):
            def __call__(self, prompt):
                self.skip = {("模式", "模式")} if not self.prompts else set()
                return super().__call__(prompt)
        j, p = Once(), _Proposer(CHANGE)
        _, res, rounds, _ = _run(p, j)
        assert len(j.prompts) == 2 and len(p.prompts) == 1 and res.rounds == 1
        assert "上一次回答不完整" in j.prompts[1]

    def test_审核者始终一条都没认出就停下_不当通过(self):    # 2026-12-13 D4：部分漏答记未作答，全没认出才停
        with pytest.raises(R.ReviewStop, match="审核未完成"):
            _run(_Proposer(CHANGE), lambda p: _UNRECOGNIZED)

    def test_审核者看到的比提出者多(self):
        j = Judge()
        _run(_Proposer(CHANGE), j)
        assert "代码核对出的事实" in j.prompts[0]
        assert "命中次数" in j.prompts[0] and "资料" in j.prompts[0]

    def test_审核者看到编号原文_规范化DSL进事实(self):
        from ir_agent import methodology
        j = Judge()
        m, _, _, _ = _run(_Proposer(CHANGE), j)
        p = j.prompts[0]
        head, facts = p.split("**撰写者交的稿子（已编句号）**")[1].split("**代码核对出的事实**")
        assert "[S1] 模式: 变化" in head and "[S6] 常量: 上期稼动率 | 78%" in head
        assert "[S9] 覆盖: 份额 | 份额增速" in head, "每个格式行各算一句"
        dsl = methodology._to_dsl(m)
        assert "代码读数（规范化）：" in facts and dsl.splitlines()[0] in facts
        assert "[S1]" not in facts.split("代码读数（规范化）：")[1][:50]

    def test_各轮记录(self):
        j = Judge({"模式": "致命"}, sentences={"模式": (1,)})
        _, _, rounds, _ = _run(_Proposer("胡言乱语", CHANGE, FIX_MODE), j)
        from ir_agent import assume_review as AR
        md = AR.rounds_markdown(rounds, title="方法论预研", author="提出者")
        assert md.count("## 第 ") == 3 and "无法读数" in md
        assert "审核：驳回" in md and "[模式] 模式：致命" in md


class TestResult:
    def test_json往返_markdown只列提醒待采集(self):
        _, res, _, _ = _run(_Proposer(CHANGE), Judge({"常量": "待采集"}))
        back = R.ReviewResult.from_json(res.to_json())
        assert back.verdicts == res.verdicts and back.fingerprint == res.fingerprint
        md = "\n".join(res.markdown())
        assert "第 1 轮通过" in md and "[常量] 上期稼动率：待采集" in md
        assert "[模式] 模式" not in md, "通过的只给条数"

    def test_清单与提示词里的条目一致(self):
        j = Judge()
        _run(_Proposer(CHANGE), j)
        assert items(j.prompts[0]) == R.checklist(_model(CHANGE), ["份额"])


def test_规则正文不出现与清单同形的条目行():
    """规则里若写 `- [模式] …`，审核者会把它当成要作答的条目（假审核者就当真
    了）。说明一律用「类别名：」。"""
    import re
    assert not re.search(r"(?m)^\s*-\s*\[(模式|因子|正交|公式|常量|账本|覆盖)\]", R.RULES)


# ══ 生益科技第二次调用试跑后的修订（2026-10-14）════════════════════════════
# 第 3 轮审核「未完成」：漏掉 [公式] 营收、[公式] 毛利率 与两条 [账本]，审核者
# 原文没落盘，原因只能推测。用户决定：A 原文落盘、B 条目名容错、C [正交] 口径、
# 并且审核者要给提出者修改建议。

class TestJudgeRawSaved:
    """A：审核者每次作答（含被退回补答的）都落进 drivers_rounds.md。"""

    def test_通过时_被退回补答的那次也落盘(self):
        class Once(Judge):
            def __call__(self, prompt):
                self.skip = {("模式", "模式")} if not self.prompts else set()
                return super().__call__(prompt)
        from ir_agent import assume_review as AR
        _, res, rounds, _ = _run(_Proposer(CHANGE), Once())
        md = AR.rounds_markdown(rounds, title="方法论预研", author="提出者")
        assert "审核者原文（第 1 次作答）" in md and "审核者原文（第 2 次作答）" in md
        assert "没有给出结论" in md.split("审核者原文（第 2 次作答）")[0]

    def test_未完成时_三次原文都落盘(self):
        with pytest.raises(R.ReviewStop) as e:
            _run(_Proposer(CHANGE), lambda p: _UNRECOGNIZED)
        from ir_agent import assume_review as AR
        md = AR.rounds_markdown(e.value.rounds, title="方法论预研", author="提出者")
        assert "审核者原文（第 3 次作答）" in md
        assert md.count("[因子] 份额增速（") >= 3

    def test_原文里有三个反引号也不破坏围栏(self):
        rounds = [R.Round(1, "```text\n模式: 变化\n```", code_error="x")]
        md = R.rounds_markdown(rounds)
        assert "````text" in md


class TestSubjectTolerance:
    """B：审核者照提出者原文写条目名 —— 带不带 @期间、[公式] 后面抄不抄公式都认。"""

    def test_账本条目照提出者原文列_保留期间(self):
        m = _model(CHANGE.replace("[[company.market_share_delta]]",
                                  "[[company.market_share_delta@2025FY]]"))
        assert ("账本", "份额增速 [[company.market_share_delta@2025FY]]") \
            in R.checklist(m, [])

    @pytest.mark.parametrize("exp,ans", [
        ("份额增速 [[company.market_share_delta]]",
         "份额增速 [[company.market_share_delta@2025FY]]"),
        ("份额增速 [[company.market_share_delta@2025FY]]",
         "份额增速 [[company.market_share_delta]]"),
    ])
    def test_账本条目_期间写不写都认(self, exp, ans):
        got = R.parse(f"[账本] {ans}：提醒　口径待对齐 [[x.y@2025FY]]", [("账本", exp)])
        assert got[0].subject == exp and got[0].level == "提醒"
        assert got[0].why == "口径待对齐 [[x.y@2025FY]]", "理由里的占位符不能被剥"

    def test_公式条目后面抄了公式也认(self):
        raw = ("[公式] 营收 = 上期(营收) × (1 + 行业需求增速/100)：致命　量纲错　建议：去掉 /100\n"
               "[公式] 毛利率=基期(毛利率) + (a + b) / 100：通过")
        got = R.parse(raw, [("公式", "营收"), ("公式", "毛利率")])
        assert [v.level for v in got] == ["致命", "通过"]


class TestOrthogonalRule:
    def test_共用证据来源不判致命(self):
        """C：[正交] 只看量是否重复；两个不同的量共用一条证据是资料问题。
        第 2 轮「成本转嫁 × 高端认证进度」因共用 Q2 环比 +4.53pct 被判致命，提出者
        第 3 轮改成残差估算，反而更牵强。"""
        rule = [l for l in R.RULES.splitlines() if l.startswith("- 正交：")][0]
        block = R.RULES.split(rule)[1].split("\n- 公式：")[0]
        text = rule + block
        assert "证据" in text and "不判致命" in text


class TestSuggestions:
    """审核者要给提出者修改建议：致命必写「建议：…」，提醒/待采集可选。"""

    EXP = [("模式", "模式"), ("公式", "营收")]

    def test_致命必须附建议_否则算不完整(self):
        with pytest.raises(R.ReviewIncomplete, match="没给修改建议.*\\[公式\\] 营收"):
            R.parse("[模式] 模式：通过\n[公式] 营收：致命　重复计算", self.EXP)

    def test_建议与理由分开存(self):
        got = R.parse("[模式] 模式：提醒　牵强　建议：改水平\n"
                      "[公式] 营收：致命　重复计算　建议：删掉份额增量", self.EXP)
        assert got[1].why == "重复计算" and got[1].suggest == "删掉份额增量"
        assert got[0].suggest == "改水平"
        assert "建议：删掉份额增量" in got[1].line()

    def test_反馈给提出者带上建议(self):
        p = _Proposer(CHANGE, "改 S7: 公式: 营收 = 上期(营收) × (1 + 行业增速)")
        _run(p, Judge({("正交", "份额增速 × 行业增速"): "致命"}, {},
                      sentences={("正交", "份额增速 × 行业增速"): (7,)}))
        assert "建议：" in p.prompts[1]

    def test_json往返保留建议(self):
        res = R.ReviewResult(verdicts=[R.Verdict("模式", "模式", "提醒", "x", suggest="y")])
        assert R.ReviewResult.from_json(res.to_json()).verdicts == res.verdicts

    def test_规则写明致命要给建议(self):
        assert "建议：" in R.RULES and "致命" in R.RULES.split("建议：")[0]


def test_解析器可换一套类别_合成条目后抄了公式也认():
    """判断项审核（子项目三）复用同一个解析器，类别换成 [取值]…[后果]。"""
    raw = ("[取值] 提价（提价对毛利率的累计贡献）：致命　按小数填了　建议：0.0547 改为 5.47\n"
           "[合成] 毛利率 = 基期(毛利率) + (提价 + 原料) / 100：通过")
    got = R.parse(raw, [("取值", "提价（提价对毛利率的累计贡献）"), ("合成", "毛利率")],
                  kinds=("取值", "平衡点", "依据", "合成", "后果"))
    assert [v.level for v in got] == ["致命", "通过"]
    assert got[0].suggest == "0.0547 改为 5.47"


def test_同一key声明了两个期间_两条各认各的():
    """贵州茅台 2026-10-17 第二次调用：提出者在同一个因子里声明了
    [[operating_tax_surcharge@2025FY]] 与 [[operating_tax_surcharge@2026H1]]。
    容错匹配（忽略 @期间）下两条的匹配式一模一样，审核者对 @2026H1 的回答被
    @2025FY 那条先认领，@2026H1 那条成了「没答」，补答两次照旧 → 审核未完成、整轮
    停下。审核者照抄了条目名时，必须先精确匹配。"""
    exp = [("账本", "税金附加率变动_pp [[operating_tax_surcharge@2025FY]]"),
           ("账本", "税金附加率变动_pp [[operating_tax_surcharge@2026H1]]")]
    raw = ("[账本] 税金附加率变动_pp [[operating_tax_surcharge@2025FY]]：致命　全年口径　建议：改 H1\n"
           "[账本] 税金附加率变动_pp [[operating_tax_surcharge@2026H1]]：提醒　半年口径无误")
    got = R.parse(raw, exp)
    assert [v.level for v in got] == ["致命", "提醒"]
    # 顺序反过来也一样
    got = R.parse("\n".join(reversed(raw.splitlines())), exp)
    assert [v.level for v in got] == ["致命", "提醒"]


# ── PLTR 2026-11-16：审核者用短名作答，10 条全被判漏答，判断项审核卡死 ──

def test_审核者只写短名时按短名认_短名唯一():
    from ir_agent.methodology_review import parse
    exp = [("取值", "商业增速（美国商业收入同比增速（8-K 披露为 Q3 单季美国口径，用作商业分部增速的代理））"),
           ("取值", "商业占比（上一年商业分部收入占总营收的比重（权重，非独立驱动））")]
    raw = "[取值] 商业增速：通过\n[取值] 商业占比：提醒　理由在此"
    vs = parse(raw, exp, kinds=("取值",))
    assert [v.subject for v in vs] == [s for _, s in exp] and vs[1].level == "提醒"


def test_短名撞名时不按短名认():
    import pytest
    from ir_agent.methodology_review import ReviewIncomplete, parse
    exp = [("取值", "增速（商业）"), ("取值", "增速（政府）")]
    with pytest.raises(ReviewIncomplete):
        parse("[取值] 增速：通过", exp, kinds=("取值",))


def test_解析句号与新增():
    exp = [("因子", "出货量"), ("常量", "税率")]
    raw = ("[因子] 出货量：致命　口径不一　句：S3,S7　建议：改口径\n"
           "[常量] 税率：待采集　缺数据　句：新增")
    v = R.parse(raw, exp, require_sentences=True)
    assert v[0].sentences == (3, 7) and v[0].suggest == "改口径" and v[0].why == "口径不一"
    assert v[1].new and v[1].sentences == ()


def test_致命缺句号_要求补答():
    with pytest.raises(R.ReviewIncomplete, match="没写句号"):
        R.parse("[因子] 出货量：致命　口径不一　建议：改", [("因子", "出货量")], require_sentences=True)


def test_不要求句号时旧格式照旧():
    assert R.parse("[因子] 出货量：致命　口径不一　建议：改", [("因子", "出货量")])[0].sentences == ()


def test_旧json无句号字段可读():
    r = R.ReviewResult.from_json({"verdicts": [{"kind": "因子", "subject": "x", "level": "通过"}]})
    assert r.verdicts[0].sentences == () and r.verdicts[0].origin == "judge"


def test_line_带句号():
    v = R.Verdict("因子", "x", "致命", "理由", suggest="改", sentences=(2,))
    assert v.line() == "[因子] x：致命　理由　句：S2　建议：改"


def test_line_新增_与json往返():
    v = R.Verdict("常量", "x", "待采集", "缺", new=True, origin="code")
    assert v.line() == "[常量] x：待采集　缺　句：新增"
    r = R.ReviewResult([v, R.Verdict("因子", "y", "致命", "r", suggest="s", sentences=(1, 4))])
    r2 = R.ReviewResult.from_json(r.to_json())
    assert r2.verdicts == r.verdicts and r2.verdicts[1].sentences == (1, 4)


def test_句号全角冒号与顿号():
    v = R.parse("[因子] a：致命　理由　句：S1、S2，S5　建议：改", [("因子", "a")])[0]
    assert v.sentences == (1, 2, 5) and v.why == "理由"


def test_judge_stub_致命写句号():
    j = Judge({"因子": "致命"}, sentences={("因子", "a"): (2, 5)})
    out = j("**必须逐条作答的条目**\n- [因子] a\n- [因子] b\n\n**x**")
    assert "[因子] a：致命　理由：因子a　句：S2,S5　建议：改因子a" in out
    assert "[因子] b：致命　理由：因子b　建议：改因子b" in out


class TestDeclaredNumbers:
    """数字声明制（spec 2026-12-07）：方法论的常量数值、数据线索本身就是数据位，照旧全核；
    写了 ⟨⟩ 标签也不能把 `|` 分列与常量读数弄坏。"""

    def test_方法论表格行带标签_分列不坏(self):
        from ir_agent import methodology as M
        ok = CHANGE.replace("常量: 上期稼动率 | 78%", "常量: 上期稼动率 | ⟨78%⟩")
        assert ok != CHANGE
        m = M.parse(ok)
        assert m.model.constants[0].value is not None
        _, _, rounds, _ = _run(_Proposer(ok), Judge(), sections="年报：产能利用率约78%。")
        assert rounds[0].code == []
        bad = ok.replace("⟨78%⟩", "⟨77%⟩")
        _, _, rounds, _ = _run(_Proposer(bad, bad, bad), Judge(),
                               sections="年报：产能利用率约78%。")
        assert [v.subject for v in rounds[0].code] == ["S6 数字核对"]
        assert "77" in rounds[0].code[0].why

    def test_常量数值不带标签照旧核(self):
        bad = CHANGE.replace("常量: 上期稼动率 | 78%", "常量: 上期稼动率 | 77%")
        _, _, rounds, _ = _run(_Proposer(bad, bad, bad), Judge(),
                               sections="年报：产能利用率约78%。")
        assert [v.subject for v in rounds[0].code] == ["S6 数字核对"]


class TestLedgerConstants:
    """方法论常量可以取自账本（spec 2026-12-07-methodology-ledger-constants，格力 000651 阶段②）。"""

    @staticmethod
    def _led():
        led = FactLedger()
        for k, v, u in (("seg_gm.geo.内销_主营业务", "0.3452418199902464712458254707", "ratio"),
                        ("seg_gm.geo.外销_主营业务", "0.2453830781419105747989532274", "ratio"),
                        ("depreciation_amortization", "5055000000", "元")):
            led.put(Fact(key=k, value=D(v), unit=u, period="2025FY", as_of=date(2026, 4, 30),
                         source_id="t", method=Method.REPORTED))
        return led

    def _issues(self, line):
        return R.code_issues("模式: 变化\n" + line, "年报全文里没有这些数", ledger=self._led(), as_of=AS_OF)

    def test_常量取自账本_原值通过(self):
        assert self._issues("常量: 内销毛利率 | 0.3452418199902464712458254707 | "
                            "[[seg_gm.geo.内销_主营业务@2025FY]]") == []

    def test_常量取自账本_渲染值通过(self):
        assert self._issues("常量: 内销毛利率 | 34.52% | [[seg_gm.geo.内销_主营业务@2025FY]]") == []
        assert self._issues("常量: 折旧摊销 | 50.55 | [[depreciation_amortization@2025FY]]，单位亿元") == []

    def test_常量不在账本里_仍致命(self):
        out = self._issues("常量: 内销毛利率 | 36.1% | [[seg_gm.geo.内销_主营业务@2025FY]]")
        assert [v.subject for v in out] == ["S2 数字核对"]

    def test_占位符不存在_仍致命(self):
        out = self._issues("常量: 内销毛利率 | 34.52% | [[seg_gm.geo.不存在@2025FY]]")
        assert [v.subject for v in out] == ["S2 数字核对"]

    def test_自行舍入_仍致命(self):
        out = self._issues("常量: 内销毛利率 | 0.3452 | [[seg_gm.geo.内销_主营业务@2025FY]]")
        assert [v.subject for v in out] == ["S2 数字核对"]

    def test_别行占位符不算来源(self):
        out = self._issues("常量: 甲 | 34.52% | 年报\n"
                           "常量: 乙 | 0.1 | [[seg_gm.geo.内销_主营业务@2025FY]]")
        assert "S2 数字核对" in [v.subject for v in out]

    def test_晚于研究时点的账本值不算来源(self):
        led = FactLedger()
        led.put(Fact(key="g", value=D("0.5"), unit="ratio", period="2025FY",
                     as_of=date(2027, 1, 1), source_id="t", method=Method.REPORTED))
        out = R.code_issues("常量: 甲 | 50.00% | [[g@2025FY]]", "", ledger=led, as_of=AS_OF)
        assert [v.subject for v in out] == ["S1 数字核对"]


class TestLedgerConstantsReview:
    """方法论常量取自账本：审查修复（2026-12-07）。"""

    @staticmethod
    def _issues(line, value, unit="ratio"):
        led = FactLedger()
        led.put(Fact(key="k", value=value, unit=unit, period="2025FY", as_of=date(2026, 4, 30),
                     source_id="t", method=Method.REPORTED))
        return R.code_issues(line, "", ledger=led, as_of=AS_OF)

    def test_尾随零_按撰写者看到的写法也认_I2(self):
        assert self._issues("常量: 甲 | 0.5 | [[k@2025FY]]", D("0.50")) == []
        assert self._issues("常量: 甲 | 50.00% | [[k@2025FY]]", D("0.50")) == []

    def test_科学记数_按定点写法认_不放宽_I2(self):
        v = D("100") / D("0.1")                     # str → '1.00E+3'
        assert self._issues("常量: 甲 | 1000 | [[k@2025FY]]", v, unit="x") == []
        assert [x.subject for x in self._issues("常量: 甲 | 3 | [[k@2025FY]]", v, unit="x")] == [
            "S1 数字核对"]

    def test_同一行多个占位符都算来源(self):
        led = FactLedger()
        for k, v in (("a", "0.3452"), ("b", "0.2454")):
            led.put(Fact(key=k, value=D(v), unit="ratio", period="2025FY", as_of=date(2026, 4, 30),
                         source_id="t", method=Method.REPORTED))
        line = "常量: 差 | 34.52% | [[a@2025FY]] 减 [[b@2025FY]] 24.54%"
        assert R.code_issues(line, "", ledger=led, as_of=AS_OF) == []

    def test_致命建议不再叫撰写者把数值栏换成占位符_I1(self):
        (v,) = self._issues("常量: 甲 | 0.51 | [[k@2025FY]]", D("0.50"))
        assert "换成账本占位符" not in v.suggest and "数值栏不能写占位符" in v.suggest
        assert "账本值" in v.why


# ── 2026-12-13 编号作答与统一匹配（审核分工重整 D1）──────────────────────────

def test_编号作答_按清单顺序对应条目():
    exp = [("不确定性", "第1条 创意业务在生成式和智能体 AI "), ("自洽", "护城河、五力与不确定性")]
    raw = "R1：提醒　理由甲　句：S34　建议：乙\nR2：通过"
    vs = R.parse(raw, exp, kinds=("不确定性", "自洽"), ids=True)
    assert [(v.subject, v.level) for v in vs] == [(exp[0][1], "提醒"), (exp[1][1], "通过")]
    assert vs[0].sentences == (34,) and vs[0].suggest == "乙"


def test_编号带方括号与条目名也认():
    exp = [("因子", "甲"), ("因子", "乙")]
    vs = R.parse("[R1] [因子] 甲：通过\n- R2：[因子] 乙：提醒　理由", exp, kinds=("因子",), ids=True)
    assert [v.level for v in vs] == ["通过", "提醒"]


def test_条目名尾空格与全角冒号_照认():          # ADBE-1213 战略分析审核者原话
    exp = [("不确定性", "第1条 创意业务在生成式和智能体 AI ")]
    vs = R.parse("[不确定性] 第1条 创意业务在生成式和智能体 AI：提醒　理由　句：S34　建议：乙", exp,
                 kinds=("不确定性",))
    assert vs[0].level == "提醒" and vs[0].subject == exp[0][1]


def test_编号与名字指向不同条目_不认():
    exp = [("因子", "甲"), ("因子", "乙")]
    with pytest.raises(R.ReviewIncomplete):
        R.parse("R2：[因子] 甲：通过\nR1：通过", exp, kinds=("因子",), ids=True)


def test_编号超出清单_不认():
    with pytest.raises(R.ReviewIncomplete):
        R.parse("R5：通过", [("因子", "甲")], kinds=("因子",), ids=True)


def test_match_item_短名唯一才认():
    full = "AI成本率变动（AI 推理与云算力成本占营收比例的逐年变动）"
    got = R.match_item("AI成本率变动：通过", [full])
    assert got is not None and got[0] == full
    assert R.match_item("增速：通过", ["增速（甲）", "增速（乙）"]) is None


def test_match_item_规整全名():
    got = R.match_item("第1条　创意业务 ：通过", ["第1条 创意业务 "])
    assert got is not None and got[0] == "第1条 创意业务 "


def test_item_id():
    assert R.item_id("R3：通过") == 3 and R.item_id("- [R12] [因子] 甲：通过") == 12
    assert R.item_id("[因子] R3：通过") is None and R.item_id("R3a：通过") is None


def test_allow_missing_缺的条目记未作答():
    vs = R.parse("[因子] 甲：通过", [("因子", "甲"), ("因子", "乙")], kinds=("因子",), allow_missing=True)
    assert [(v.subject, v.level) for v in vs] == [("甲", "通过"), ("乙", R.UNANSWERED_LEVEL)]


def test_allow_missing_一条都没认出_仍抛():
    with pytest.raises(R.ReviewIncomplete):
        R.parse("乱写", [("因子", "甲")], kinds=("因子",), allow_missing=True)


def test_allow_missing_致命缺建议缺句号_照收():
    vs = R.parse("[因子] 甲：致命　理由", [("因子", "甲")], kinds=("因子",),
                 require_sentences=True, allow_missing=True)
    assert vs[0].level == "致命" and vs[0].sentences == ()


def test_带代码事实的结论_line与json往返():
    v = R.Verdict("数字", "S2", "通过", "", fact="操作数 87.0 在所引出处里找不到")
    assert "代码事实：操作数 87.0" in v.line()
    back = R.ReviewResult.from_json(R.ReviewResult(verdicts=[v]).to_json()).verdicts[0]
    assert back.fact == v.fact


def test_flagged_排序_带事实的通过排最后():
    vs = [R.Verdict("数字", "S2", "通过", "", fact="x"), R.Verdict("因子", "甲", "提醒", "y"),
          R.Verdict("因子", "乙", R.UNANSWERED_LEVEL, "z"), R.Verdict("因子", "丙", "通过", "")]
    assert [v.subject for v in R.ReviewResult(verdicts=vs).flagged()] == ["乙", "甲", "S2"]


# ── 2026-12-13 审核分工重整 C 类：数字核对改为事实；常量挂账本占位符且数值不符仍致命 ──

class TestFacts1213:
    def test_因子数据线索找不到_改为事实(self):
        out = R.code_issues("因子: 份额 | 市占率变化 | 变化率 | 年报称 9999 点 | 市占率", "年报")
        assert [(v.subject, v.level, v.sentences) for v in out] == [("S1 数字核对", "事实", (1,))]
        assert "9999" in out[0].why

    def test_常量不挂占位符_数字找不到_改为事实(self):
        out = R.code_issues("常量: 上期稼动率 | 77% | 年报", "年报：产能利用率约78%。")
        assert [(v.subject, v.level) for v in out] == [("S1 数字核对", "事实")]

    def test_methodology_const_mismatch_ledger_still_fatal(self):
        out = R.code_issues("常量: 内销毛利率 | 36.1% | [[seg_gm.geo.内销_主营业务@2025FY]]", "",
                            ledger=TestLedgerConstants._led(), as_of=AS_OF)
        assert [(v.subject, v.level) for v in out] == [("S1 数字核对", "致命")]

    def test_数据线索里的占位符算式能重算(self):
        led = FactLedger()
        for k, v in (("a", "0.3452"), ("b", "0.2454")):
            led.put(Fact(key=k, value=D(v), unit="ratio", period="2025FY", as_of=date(2026, 4, 30),
                         source_id="t", method=Method.REPORTED))
        line = "因子: 差 | 内外销毛利差 | pp | 差为 9.98（算式：([[a@2025FY]] − [[b@2025FY]]) × 100） | 毛利"
        assert R.code_issues(line, "", ledger=led, as_of=AS_OF) == []


# ── 2026-12-14 ADBE-1213 阶段②：算出来的常量（数值栏写结果，出处栏写算式，代码重算） ──

class TestComputedConstant1214:
    """ADBE-1213 S9：「创意占比 | 0.438 | 3.01 billion ÷ 6.87 billion」没有一种写法能过核对 ——
    0.438 不在原文里、数值栏不能写算式。现在出处栏写（算式：…），代码重算后与数值栏比对。"""

    HAY = "Form 8-K. Creativity subscription revenue was $3.01 billion; total revenue $6.87 billion."
    TAIL = ("（Q4 占比，暂代上年全年占比）；分部表补齐后替换，与生产力占比之和不得超过 "
            "[[seg_rev.segment.DigitalMedia@2025FY]] ÷ [[revenue@2025FY]]")

    def _line(self, value, expr):
        return (f"常量: 创意占比 | {value} | 8-K 中 Q4 Creativity 订阅收入 3.01 billion ÷ "
                f"营收 6.87 billion（算式：{expr}）" + self.TAIL)

    def test_出处栏写算式_重算等于数值_通过(self):
        assert R.code_issues(self._line("0.438", "3.01 ÷ 6.87"), self.HAY) == []

    def test_出处栏写算式_数值写百分比_通过(self):
        assert R.code_issues(self._line("43.8%", "3.01 ÷ 6.87"), self.HAY) == []

    def test_出处栏算式重算不等_挂占位符仍致命(self):
        out = R.code_issues(self._line("0.45", "3.01 ÷ 6.87"), self.HAY)
        assert [(v.subject, v.level) for v in out] == [("S1 数字核对", "致命")]
        assert "算式不等" in out[0].why

    def test_出处栏算式操作数找不到_挂占位符仍致命(self):
        out = R.code_issues(self._line("0.438", "3.01 ÷ 6.88"), self.HAY)
        assert [(v.subject, v.level) for v in out] == [("S1 数字核对", "致命")]
        assert "6.88" in out[0].why

    def test_数值栏写算式_也能读数也能核(self):
        line = ("常量: 创意占比 | 0.438（算式：3.01 ÷ 6.87） | 8-K 中 Q4 Creativity 订阅收入 "
                "3.01 billion ÷ 营收 6.87 billion" + self.TAIL)
        assert R.code_issues(line, self.HAY) == []
        m = parse_meth(CHANGE.replace("常量: 上期稼动率 | 78%", "常量: 上期稼动率 | 78%（算式：78 ÷ 100）"))
        assert m.model.constants[0].value == D("0.78")

    def test_原样不写算式_仍致命_建议指出算式写法(self):
        line = ("常量: 创意占比 | 0.438 | 8-K 中 Q4 Creativity 订阅收入 3.01 billion ÷ "
                "营收 6.87 billion" + self.TAIL)
        out = R.code_issues(line, self.HAY)
        assert [(v.subject, v.level) for v in out] == [("S1 数字核对", "致命")]
        assert "（算式：" in out[0].suggest


# ── 2026-12-14 审查 3.4（终审 M1）：编号加粗认不出 → 三次作答全部落空、整环节停下 ──

@pytest.mark.parametrize("raw", [
    "**R1**：通过\n**R2**：通过",
    "**R1：** 通过\n**R2：** 通过",
    "- **R1** 通过\n- **R2** 通过",
    "R1：**通过**\nR2：**通过**",
    "**[R1]** [公式] revenue：通过\n**[R2]** [公式] gross_margin：通过",
])
def test_加粗编号都能认(raw):
    exp = [("公式", "revenue"), ("公式", "gross_margin")]
    assert [v.level for v in R.parse(raw, exp, ids=True)] == ["通过", "通过"]


def test_加粗编号与条目名不一致不认():
    exp = [("公式", "revenue"), ("公式", "gross_margin")]
    with pytest.raises(R.ReviewIncomplete):
        R.parse("**R1** [公式] gross_margin：通过\n**R2** [公式] revenue：通过", exp, ids=True)


# ── 2026-12-15 第一批遗留 M5（ir 只移植展示措辞：营收单位固定亿元，无三处判断）──
def test_比率填x因子_不写已换算_M5():
    lv = """模式: 水平
因子: 率 | 稼动率 | x | [[k]] | 稼动率
因子: 量 | 产能 | 万吨 | 年报 | 产能
公式: 营收 = 率 × 量
公式: 毛利率 = 0.3
"""
    txt = R.extra_facts(_model(lv), ledger=_ledger(k=("2025FY", "0.85", "ratio")), as_of=AS_OF)
    assert "= 0.85（代码按此填基期）" in txt and "已换算" not in txt
