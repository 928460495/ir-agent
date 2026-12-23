"""判断项的审核者（spec 2026-10-15 子项目三）。不调模型。"""
from __future__ import annotations

import re
from datetime import date
from decimal import Decimal as D

import pytest

from ir_agent import assume
from ir_agent import assume_review as AR
from ir_agent.ledger import Fact, FactLedger, Method
from ir_agent.methodology import parse as parse_meth
from ir_agent.stance import Balance
from judge_stub import Judge, items

AS_OF = date(2026, 10, 15)
BODY = "行业需求结构性向上，份额温和扩张。提价使毛利率上半年提升 5.47 个百分点。"
JUDG = {"g_stats": (), "gm_stats": ()}
LABELS = ["2026E", "2027E"]

MODEL = parse_meth("""模式: 变化
因子: 行业 | 行业需求增速 | 变化率 | 研报 | 行业规模
因子: 份额 | 市占率变化 | 变化率 | 研报 | 市占率
因子: 提价 | 提价传导 | pp | 调价函 | 调价
因子: 原料 | 原材料成本冲击 | pp | 年报 | 原材料价格
常量: 基期市占率 | 0.08 | 年报
公式: 营收 = 上期(营收) × (1 + 行业) × (1 + 份额 / 基期市占率)
公式: 毛利率 = 基期(毛利率) + (提价 + 原料) / 100
""").model


def _ledger() -> FactLedger:
    led = FactLedger()
    for key, v in (("revenue", "20000000000"), ("gross_margin", "0.2647")):
        led.put(Fact(key=key, value=D(v), unit="x", period="2025FY",
                     as_of=date(2026, 4, 1), source_id="t", method=Method.REPORTED))
    return led


def _draft(gm_bull="5.47", year2=True) -> str:
    rows = []
    for y in (1, 2) if year2 else (1,):
        rows += [f"假设: 行业 | 第{y}年 | 10% | 20% | 30% | 平衡点 | 无数据（估计），参照行业",
                 f"假设: 份额 | 第{y}年 | 0.2% | 0.6% | 1.2% | 温和扩张 | 无数据（估计），参照份额",
                 f"假设: 提价 | 第{y}年 | 1 | 3.5 | {gm_bull} | 上半年提升 5.47 个百分点 | 无数据（估计），研报",
                 f"假设: 原料 | 第{y}年 | -8 | -4 | -1 | 铜箔高位 | 无数据（估计），年报"]
    return "\n".join(rows)


class _Filler:
    def __init__(self, *outs):
        self.outs, self.prompts = list(outs), []

    def __call__(self, p):
        self.prompts.append(p)
        return self.outs[min(len(self.prompts), len(self.outs)) - 1]


def _row(i: int, **kw) -> str:
    """`_draft(**kw)` 的第 i 行（句号 S{i}：每行一句，行内没有句号）。"""
    return _draft(**kw).splitlines()[i - 1]


def _run(filler, judge, **kw):
    return AR.fill_and_review(filler, judge, judg=kw.pop("judg", JUDG), labels=LABELS,
                              context="上下文",
                              ledger=kw.pop("ledger", None) or _ledger(), body=BODY,
                              as_of=AS_OF, code="600183",
                              decomps=kw.pop("decomps", MODEL),
                              base_margin=D("0.2647"), **kw)


class TestChecklist:
    def test_五类_有平衡点的因子才列平衡点(self):
        a = assume.parse(_draft(), 2, decomps=MODEL)
        got = AR.checklist(a, [Balance("提价传导", D("1"), D("3.5"), D("6"), "x")])
        kinds = [k for k, _ in got]
        assert kinds.count("取值") == 4 and kinds.count("依据") == 4
        assert [s for k, s in got if k == "平衡点"] == ["提价（提价传导）"]
        assert [s for k, s in got if k == "合成"] == ["营收", "毛利率"]
        assert [s for k, s in got if k == "后果"] == ["营收路径"]

    def test_两标量模式只有依据合成后果(self):
        a = assume.AssumptionSet(code="", labels=LABELS)
        assert {k for k, _ in AR.checklist(a, [])} == {"依据", "合成", "后果"}


class TestParse:
    EXP = [("取值", "提价（提价传导）"), ("后果", "营收路径")]

    def test_补充选填_不会并进上一条(self):
        raw = ("[取值] 提价（提价传导）：通过\n"
               "补充：提醒　应付天数 17 分位，与占款叙事相反　建议：删掉占款那句\n"
               "[后果] 营收路径：通过")
        got = AR.parse(raw, self.EXP)
        assert got[0].why == "" and got[-1].kind == "补充"
        assert got[-1].suggest == "删掉占款那句"
        assert len(AR.parse("[取值] 提价（提价传导）：通过\n[后果] 营收路径：通过",
                            self.EXP)) == 2

    def test_补充判致命也要附建议(self):
        with pytest.raises(AR.ReviewIncomplete, match="补充"):
            AR.parse("[取值] 提价（提价传导）：通过\n[后果] 营收路径：通过\n"
                     "补充：致命　产能撑不住", self.EXP)


class TestFacts:
    def test_原文与读数并排_单位错一眼可见(self):
        """生益科技 2026-10-15：理由栏「5.47 个百分点」、表里 0.0547。"""
        a = assume.parse(_draft(gm_bull="0.0547"), 2, decomps=MODEL)
        assume.check(a, 2, ledger=_ledger(), body=BODY, as_of=AS_OF,
                     decomps=MODEL, base_margin=D("0.2647"))
        txt = AR.facts_for_judge(a, balances=[Balance("提价传导", D("0.02"), D("0.035"),
                                                      D("0.05"), "辩论②")])
        assert "提价传导 第1年：原文 1 / 3.5 / 0.0547 → 读作 +1.00pp / +3.50pp / +0.05pp" in txt
        assert "提价传导：悲观 0.02 / 平衡 0.035 / 乐观 0.05" in txt
        assert "【代码按公式合成的三档】" in txt


class TestRounds:
    def test_第一轮通过(self):
        a, res, rounds = _run(_Filler(_draft()), Judge())
        assert res.rounds == 1 and len(rounds) == 1 and a.judge_review is res
        assert a._m() is MODEL or a.model is MODEL

    def test_致命即退回_建议交给填写者_第二轮只出补丁通过(self):
        """统一循环：第 2 轮撰写者只按点名的句号出补丁（spec 5.3）。"""
        # 第 1、2 年都写成了 0.0547（理由写 5.47 个百分点）：第 2 年那行由代码点名（第二批第 4 项）
        f = _Filler(_draft(gm_bull="0.0547"), "改 S3: " + _row(3) + "\n改 S7: " + _row(7))
        j = Judge({("取值", "提价（提价传导）"): "致命"}, {},
                  sentences={("取值", "提价（提价传导）"): (3,)})
        a, res, rounds = _run(f, j)
        assert res.rounds == 2 and rounds[0].review.fatal()
        assert "建议：改取值提价（提价传导）" in f.prompts[1]
        assert "[S3]" in f.prompts[1], "第 2 轮提示词带编了句号的当前稿"
        key = next(f.key for f in MODEL.factors if f.short == "提价")
        assert next(r.bull for r in a.rows if r.factor_key == key and r.year == 1) \
            == D("5.47"), "采用的是套用补丁后的第二稿"

    def test_三轮仍致命_升级后仍致命_停下并带争议(self):
        """spec 5.5：判断项有争议 → 当场停下，`ReviewStop.disputes` 带争议列表。"""
        j = Judge({("后果", "营收路径"): "致命"}, sentences={("后果", "营收路径"): (1,)})
        with pytest.raises(AR.ReviewStop, match="三轮.*1 项争议") as e:
            _run(_Filler(_draft(), "改 S1: " + _row(1)), j)
        s = e.value
        assert s.disputed is True
        assert [(d.kind, d.item) for d in s.disputes] == [("后果", "营收路径")]
        assert len(s.rounds) == 3 and s.last is not None and s.last.rows
        assert s.loop.escalated is True

    def test_审核者答不全就停下_不当通过(self):
        with pytest.raises(AR.ReviewStop, match="审核未完成") as e:
            _run(_Filler(_draft()), lambda p: "乱写一通")  # 一条都认不出才停（2026-12-13 D4）
        assert e.value.disputed is False and e.value.last is not None, \
            "停下时 last 是读得出的最后一稿（AssumptionSet），供人改"

    def test_补答不消耗填写者轮数(self):
        class Once(Judge):
            def __call__(self, prompt):
                self.skip = {("后果", "营收路径")} if not self.prompts else set()
                return super().__call__(prompt)
        f, j = _Filler(_draft()), Once()
        _, res, rounds = _run(f, j)
        assert len(j.prompts) == 2 and len(f.prompts) == 1 and res.rounds == 1

    def test_审核通过但合成失败_成为代码致命并计轮(self):
        """缺第 2 年：代码算不下去。旧行为是审核通过后直接 ReviewStop「已通过，但无法计算」；
        现在是代码致命项「合成失败」，计一轮、退回补丁、可以改好通过（spec 5.6a）。"""
        fix = "\n".join("增 末尾: " + x for x in _draft().splitlines()[4:])
        f = _Filler(_draft(year2=False), fix)
        a, res, rounds = _run(f, Judge())            # 审核者每轮都放行
        assert res.rounds == 2 and len(rounds) == 2
        v = next(v for v in rounds[0].code if v.subject == "合成失败")
        assert (v.kind, v.level, v.origin) == ("代码", "致命", "code")
        assert "缺第 [2] 年" in v.why
        assert "合成失败" in f.prompts[1], "反馈把代码致命项交给撰写者"
        assert a.facts.blocking == [] and len(a.rows) == 8

    def test_合成失败也走升级_三轮不好就停下带争议(self):
        with pytest.raises(AR.ReviewStop) as e:
            _run(_Filler(_draft(year2=False), "增 末尾: " + _row(5)), Judge())
        # 两轮都补同一行：重复行也由代码点名（第二批第 4 项）
        assert e.value.disputed and [d.item for d in e.value.disputes] == ["行业 第 2 年 重复", "合成失败"]
        assert "已通过，但无法计算" not in str(e.value)

    def test_不退回两标量模式(self):
        """因子名全写错：代码一行没读进来，交给审核者；绝不悄悄换成两标量。"""
        bad = _draft().replace("假设: ", "假设: 不存在-")
        fix = "\n".join(f"改 S{i}: {x}" for i, x in enumerate(_draft().splitlines(), 1))
        j = Judge({("取值", "行业（行业需求增速）"): "致命"}, {},
                  sentences={("取值", "行业（行业需求增速）"): tuple(range(1, 9))})
        a, res, _ = _run(_Filler(bad, fix), j)
        assert a.model is MODEL and res.rounds == 2
        assert "未知的因子 '不存在-" in j.prompts[0]

    def test_审核者看到的比填写者多(self):
        j = Judge()
        _run(_Filler(_draft()), j, catalog="  营收  100亿  写作 [[revenue@2025FY]]",
             method_review=["- [因子] 提价：提醒　x"])
        p = j.prompts[0]
        assert "代码核对出的事实" in p and "原文 10% / 20% / 30%" in p
        assert "账本事实目录" in p and "[[revenue@2025FY]]" in p
        assert "【方法论审核遗留】" in p and "填写者看到的资料" in p
        assert "[S1]" in p, "审核者看到编了句号的稿子"

    def test_各轮记录(self):
        j = Judge({"后果": "致命"}, sentences={"后果": (1,)})
        with pytest.raises(AR.ReviewStop) as e:
            _run(_Filler(_draft(), "改 S1: " + _row(1)), j)
        md = AR.rounds_markdown(e.value.rounds)
        assert md.count("## 第 ") == 3 and "### 填写者原文" in md
        assert "### 补丁" in md and "审核者原文（第 1 次作答）" in md
        assert "[后果] 营收路径：致命" in md


class TestCodeIssues:
    """理由栏、依据栏里的数字交 numcheck；三档取值与年份标签不核（spec 5.6）。"""

    def _bad(self):
        return _draft().replace("铜箔高位", "铜箔涨价 ⟨37.5%⟩", 1)

    def test_理由里的数字在简报和因子原文里找不到_代码事实_审核者判致命退回(self):
        f = _Filler(self._bad(), "改 S4: " + _row(4))
        a, res, rounds = _run(f, Judge({"数字": "致命"}, sentences={"数字": (4,)}))
        (v,) = rounds[0].code
        assert (v.kind, v.level, v.origin) == ("代码", "事实", "code")
        assert v.sentences == (4,) and "37.5" in v.why and v.subject.endswith("数字核对")
        assert res.rounds == 2 and "37.5" in f.prompts[1]

    def test_数字出自简报_因子原文_事实目录_历史参考都放行(self):
        from ir_agent.gaps import FactorData
        fac = next(x for x in MODEL.factors if x.short == "原料")
        fd = FactorData(factor=fac, source_excerpt="铜箔价格同比上涨 37.5% 后高位震荡")
        # 因子原文片段
        _, _, rounds = _run(_Filler(self._bad()), Judge(), factor_data={fac.key: fd})
        assert len(rounds) == 1 and rounds[0].code == []
        # 事实目录
        _, _, rounds = _run(_Filler(self._bad()), Judge(), catalog="铜价涨幅 37.5%")
        assert rounds[0].code == []
        # 历史参考段（填写者提示词里的「模型给出的历史参考」）
        judg = {"g_stats": (0.1, 0.05, 0.0, 0.2), "cagr3": 0.375, "gm_stats": ()}
        _, _, rounds = _run(_Filler(self._bad()), Judge(), judg=judg)
        assert rounds[0].code == []

    def test_三档取值不核(self):
        """三档取值 -8 / 0.2% / 91.3% 都不在任何资料里；年份标签「第N年」同样不核。"""
        d = _draft().replace("| 10% | 20% | 30% |", "| 10.7% | 20.9% | 91.3% |")
        _, res, rounds = _run(_Filler(d), Judge())
        assert res.rounds == 1 and rounds[0].code == []

    def test_算式要重算(self):
        d = _draft().replace("铜箔高位", "铜箔涨价 25%（算式：15 ÷ 12 − 1）", 1)
        _, _, rounds = _run(_Filler(d), Judge(), catalog="15 12")
        assert rounds[0].code == []
        d = _draft().replace("铜箔高位", "铜箔涨价 30%（算式：15 ÷ 12 − 1）", 1)
        _, _, rounds = _run(_Filler(d, "改 S4: " + _row(4)), Judge(), catalog="15 12")
        assert any("算式" in v.why for v in rounds[0].code)


class TestCodeIssuesSources:
    """代码自己给了填写者的数字，不能再判它们「找不到」（复审 1）。"""

    def _with_reason(self, reason: str, idx: int = 0) -> str:
        rows = _draft().splitlines()
        cells = rows[idx].split(" | ")
        cells[5] = reason
        rows[idx] = " | ".join(cells)
        return "\n".join(rows)

    def test_本行三档取值里的数字写进理由不算找不到(self):
        d = self._with_reason("中性取 ⟨20%⟩，高于历史", 0)       # 本行三档 10% | 20% | 30%
        _, _, rounds = _run(_Filler(d), Judge())
        assert rounds[0].code == []

    def test_别的行的取值写进理由仍要核(self):
        d = self._with_reason("中性取 ⟨27%⟩，高于历史", 0)
        _, _, rounds = _run(_Filler(d, "改 S1: " + _row(1)), Judge())
        assert [v.subject for v in rounds[0].code] == ["S1 数字核对"]

    def test_锚定说明里的锚定数字出自首年锚定提示(self):
        d = _draft() + "\n锚定说明: 首年合成偏离锚定值，锚定营收增速 ⟨50.05%⟩、毛利率 ⟨31.27%⟩"
        _, _, rounds = _run(_Filler(d), Judge(), anchor=ANCHOR)
        assert rounds[0].code == []

    def test_年份口径里的数字放行(self):
        d = self._with_reason("基期营收 ⟨37.5 亿⟩，行业参照", 0)
        _, _, rounds = _run(_Filler(d), Judge(), year_frame="基期营收 37.5 亿元")
        assert rounds[0].code == []

    def test_换算后的平衡点写成算式_操作数是给出的平衡点原值(self):
        bal = [Balance("提价传导", D("0.02"), D("0.035"), D("0.05"), "辩论②")]
        d = self._with_reason("平衡点 3.5（算式：0.035 × 100）对齐中性档", 2)
        _, _, rounds = _run(_Filler(d), Judge(), balances=bal)
        assert rounds[0].code == []
        d = self._with_reason("平衡点 3.5（算式：0.036 × 100）对齐中性档", 2)
        _, _, rounds = _run(_Filler(d, "改 S3: " + _row(3)), Judge(), balances=bal)
        assert any("0.036" in v.why for v in rounds[0].code)

    def test_提示词让填写者把换算写成算式(self):
        txt = assume.build_prompt({"g_stats": (), "gm_stats": ()}, ["2026E"], "")
        para = txt.split("**平衡点由辩论② 给出")[1].split("**硬性要求**")[0]
        assert "算式" in para


class TestProvenanceFatal:
    """出处不存在、出处晚于研究时点是代码致命（spec 5.3、5.7）。"""

    def _with_basis(self, basis: str) -> str:
        rows = _draft().splitlines()
        cells = rows[0].split(" | ")
        cells[5] = basis
        rows[0] = " | ".join(cells)
        return "\n".join(rows)

    def test_账本里没有的占位符_代码致命(self):
        d = self._with_basis("行业需求向上 [[nosuch@2025FY]]")
        _, _, rounds = _run(_Filler(d, "改 S1: " + _row(1)), Judge())
        v = next(v for v in rounds[0].code if v.subject == "S1 出处")
        assert (v.kind, v.level, v.origin, v.sentences) == ("代码", "致命", "code", (1,))
        assert "nosuch" in v.why

    def test_晚于研究时点的出处_代码致命(self):
        led = _ledger()
        led.put(Fact(key="capex", value=D("1"), unit="x", period="2025FY",
                     as_of=date(2026, 12, 1), source_id="t", method=Method.REPORTED))
        d = self._with_basis("行业需求向上 [[capex@2025FY]]")
        _, _, rounds = _run(_Filler(d, "改 S1: " + _row(1)), Judge(), ledger=led)
        assert any(v.subject == "S1 出处" for v in rounds[0].code)

    def test_存在出处的转述不是致命(self):
        d = self._with_basis("「行业需求向上，份额扩张」")        # 简报里是另一种说法：转述
        _, res, rounds = _run(_Filler(d), Judge())
        assert res.rounds == 1 and rounds[0].code == []

    def test_存在的占位符不是致命(self):
        d = self._with_basis("行业需求向上 [[revenue@2025FY]]")
        _, _, rounds = _run(_Filler(d), Judge())
        assert rounds[0].code == []

    def test_提示词与审核规则没有说谎(self):
        assert "代码会直接拦下" in "".join(assume._BASIS_RULES)       # 现在确实拦
        assert "出处不存在" in AR.RULES

    def test_第一类依据写法按spec_可以引用那一段而不是逐字引用(self):
        txt = "".join(assume._BASIS_RULES)
        assert "可以引用那一段（能逐字就逐字）" in txt
        assert "你可以**逐字**引用那一段" not in txt and "按正文引用处理" not in txt


class TestEscalationDisclosure:
    """升级后判过的稿子，门③ 的签字人要看到审核者改过什么（复审 3）。"""

    @staticmethod
    def _judge():
        from ir_agent import review_prompts as RP

        class J(Judge):
            def __call__(self, prompt):
                if prompt.startswith(RP.SECOND_REVIEW[:10]):
                    self.prompts.append(prompt)
                    return "[后果] 营收路径：原判定 成立　修改稿 已解决　亲改后已写清隐含份额"
                if prompt.startswith(RP.SELF_EDIT[:10]):
                    self.prompts.append(prompt)
                    return "[后果] 营收路径\n改 S1: " + _row(1).replace("平衡点", "平衡点（审核者亲改）")
                return super().__call__(prompt)
        return J({("后果", "营收路径"): "致命"}, sentences={("后果", "营收路径"): (1,)})

    def _go(self):
        return _run(_Filler(_draft(), "改 S1: " + _row(1)), self._judge())

    def test_升级解决后返回的审核结果带升级记录_致命已改判(self):
        a, res, rounds = self._go()
        assert a.loop.escalated and not a.loop.disputes
        assert res.fatal() == [] and res.escalation, "不再带着第 3 轮的致命项冒充通过"
        item = res.escalation["[后果] 营收路径"]
        assert "已解决" in item["final"]
        assert any("升级后已解决" in v.why for v in res.verdicts if v.kind == "后果")

    def test_清单与各轮记录都有升级一节(self):
        a, res, rounds = self._go()
        a.code, a.labels = "600183", LABELS
        a.base_margin = D("0.2647")
        md = a.describe()
        assert "审核者亲改" in md and "[后果] 营收路径" in md and "已解决" in md
        rmd = AR.rounds_markdown(rounds, escalation=res.escalation)
        assert "## 升级" in rmd and "[后果] 营收路径" in rmd

    def test_审核记录json写明升级状态(self):
        import json
        a, res, _ = self._go()
        d = json.loads(AR.dump_review(res, passed=True))
        assert d["escalated"] is True and "[后果] 营收路径" in d["escalation"]
        assert all(v["level"] != "致命" for v in d["verdicts"])
        back = AR.ReviewResult.from_json(d)
        assert back.escalation == res.escalation


class TestFingerprint:
    def test_改数会变_改理由不变_落盘读回不变(self):
        a = assume.parse(_draft(), 2, decomps=MODEL)
        fp = AR.fingerprint(a)
        back, _ = assume.from_json(assume.to_json(a))
        assert AR.fingerprint(back) == fp
        a.rows[0].note = "改了理由"
        assert AR.fingerprint(a) == fp
        a.rows[0].base = D("0.21")
        assert AR.fingerprint(a) != fp


def test_清单与提示词里的条目一致():
    j = Judge()
    a, _, _ = _run(_Filler(_draft()), j)
    assert items(j.prompts[0]) == AR.checklist(a, [])


def test_规则正文不出现与清单同形的条目行():
    import re
    assert not re.search(r"(?m)^\s*-\s*\[(取值|平衡点|依据|合成|后果)\]", AR.RULES)


class TestPhase2:
    """第二阶段读回人改过的判断项：不送审，只标注（spec 三、用户决定 5）。"""

    def _saved(self, tmp_path, *, passed=True):
        from ir_agent import full
        from ir_agent.methodology_review import ReviewResult
        a = assume.parse(_draft(), 2, decomps=MODEL)
        res = ReviewResult(rounds=1, fingerprint=AR.fingerprint(a))
        (tmp_path / full.ASSUMPTIONS_REVIEW_JSON).write_text(
            AR.dump_review(res, passed=passed), encoding="utf-8")
        return assume.to_json(a)

    def test_人改了数_只留中性改动记录_签名即确认(self, tmp_path):
        """用户 2026-11-20：人改过并在门③ 签名的判断项就是确认的输入，不标「未经审核」。"""
        from ir_agent import full
        d = self._saved(tmp_path)
        d["rows"][0]["base"] = "0.21"
        a, edits = assume.from_json(d)
        got = full._human_edit_lines(edits)
        assert len(got) == 1 and got[0].endswith("（签名确认）") and "未经审核" not in got[0]

    def test_研报提示不再写未经AI审核(self, tmp_path):
        from ir_agent import full
        a, _ = assume.from_json(self._saved(tmp_path))
        line, md = full._assumption_caveats(a)
        assert "未经" not in line and "未经" not in md

    def test_第二阶段比对指纹且不再按内容拒绝(self):
        import inspect

        from ir_agent import full
        src = inspect.getsource(full.run_valuation)
        assert "_human_edit_lines(" in src
        assert src.index("_human_edit_lines(") < src.index("dcf.run(")
        assert "_stop_if_uncomputable(facts)" in src
        assert src.index("_stop_if_uncomputable(facts)") < src.index("dcf.run(")
        assert 'raise SystemExit(f"批准的假设不合法' not in src

    def test_只在算不下去时停下_内容问题不拦(self):
        from ir_agent import full
        full._stop_if_uncomputable(assume.Facts(problems=["第 1 年三档未拉开"]))
        with pytest.raises(SystemExit, match="(?s)算不下去.*缺第"):
            full._stop_if_uncomputable(assume.Facts(blocking=["因子「提价」缺第 [2] 年"]))
        assert "重新校验" not in full._APPROVE_NOTE


class TestShengyiReplay:
    """生益科技 2026-10-15 第三次调用：三次被代码闸门拒绝、整个因子分解退回两标量。
    三种情形现在都不再被代码拒绝，原拒绝理由出现在审核者手里的事实里。"""

    BAL = [Balance("提价传导", D("0.02"), D("0.035"), D("0.05"), "辩论② 平衡点（单位写成了小数）")]

    def _draft(self, gm1="1 | 3.5 | 4", raw1="-8 | -4 | -1") -> str:
        return _draft().replace("假设: 提价 | 第1年 | 1 | 3.5 | 5.47",
                                f"假设: 提价 | 第1年 | {gm1}").replace(
            "假设: 原料 | 第1年 | -8 | -4 | -1", f"假设: 原料 | 第1年 | {raw1}")

    def test_第一次_偏离一个单位写错的平衡点(self):
        j = Judge()
        a, res, _ = _run(_Filler(self._draft()), j, balances=self.BAL)
        assert res.rounds == 1
        assert "偏离多空平衡点 0.035" in j.prompts[0]
        assert ("平衡点", "提价（提价传导）") in items(j.prompts[0])

    def test_第二次_两个pp因子各自拉开_加总后倒序(self):
        j = Judge()
        _run(_Filler(self._draft(raw1="-8 | -4 | -6")), j)
        assert "第 1 年的毛利率合成后不单调" in j.prompts[0]

    def test_第三次_七段的行依据在第七段(self):
        seven = self._draft().replace(
            "假设: 行业 | 第1年 | 10% | 20% | 30% | 平衡点 | 无数据（估计），参照行业",
            "假设: 行业 | 第1年 | 10% | 20% | 30% | 中性档采纳辩论平衡点20% | 无数据（估计），参照行业")
        j = Judge()
        # 理由里的 20% 是本行自己的中性档取值，数字核对不拦
        a, _, _ = _run(_Filler(seven), j)
        assert "缺少可核验的依据" not in j.prompts[0]


# ══ 生益科技 2026-10-17 试跑后：审核者判得对、填写者却改不了的两类致命 ═══════

ANCHOR = {"label": "半年报", "k": 2, "fy_rev": 426.596379280956,
          "fy_cogs": 293.2044922458345, "base_rev": 284.3113845944,
          "g_rev": 0.50045479145881, "g_cogs": 0.40258038341900093}


class TestAnchorFacts:
    """A：审核者不知道半年报锚定，三轮都把「第 2 年起毛利率比手算高约 4.22pp」判成
    致命、还在补充里建议技术侧排查合成引擎 —— 它手算得没错，缺的是这条事实。"""

    def test_事实里写明首年锚定值与第二年起的基期平移(self):
        j = Judge()
        _run(_Filler(_draft()), j, anchor=ANCHOR)
        p = j.prompts[0].split("**代码核对出的事实**")[1].split("**账本事实目录**")[0]
        assert "【首年锚定】" in p
        assert "三档相同" in p and "营收增速 50.05%" in p and "毛利率 31.27%" in p
        assert "Q1–Q2" in p and "+50.05%" in p and "+40.26%" in p, "规则与两个同比要写给审核者"
        assert re.search(r"第 2 年起.*基期平移.*中性 \+\d+\.\d+pp", p, re.S)

    def test_没有锚定就不写(self):
        j = Judge()
        _run(_Filler(_draft()), j)
        facts = j.prompts[0].split("**代码核对出的事实**")[1].split("**账本事实目录**")[0]
        assert "【首年锚定】" not in facts

    def test_规则让审核者手算时加上平移量(self):
        rule = [l for l in AR.RULES.splitlines() if l.startswith("- 合成：")][0]
        block = rule + AR.RULES.split(rule)[1].split("\n- 后果：")[0]
        assert "首年锚定" in block and "不要当成引擎" in block


class TestBalanceIsFixedInput:
    """B：平衡点是辩论② 的固定输入（门② 已给人审过），填写者改不了。生益科技第 3
    轮：填写者照审核建议写了「假设: 提价传导 | 平衡点 | 2.0 | 3.5 | 5.47」，代码读
    不进来，审核者又以「没被系统读取」判致命。"""

    def test_审核规则_平衡点自身的错不判致命_不建议重写(self):
        rule = [l for l in AR.RULES.splitlines() if l.startswith("- 平衡点：")][0]
        block = rule + AR.RULES.split(rule)[1].split("\n- 依据：")[0]
        assert "固定输入" in block and "改不了" in block
        assert "不要因为平衡点自身的错误判致命" in block
        assert "不要建议填写者重写平衡点" in block

    def test_填写者提示词_平衡点改不了_按换算后的值对齐(self):
        txt = assume.build_prompt(JUDG, LABELS, "上下文", decomps=MODEL, factor_data={})
        assert "平衡点由辩论② 给出，你改不了" in txt
        assert "不要另写平衡点行" in txt


def test_作答解析与各轮记录可换类别与称呼():
    """子项目四（三个定性模块）复用判断项审核的作答解析与各轮记录。"""
    got = AR.parse("[五力] 现有竞争强度：通过\n补充：提醒　x　建议：y",
                   [("五力", "现有竞争强度")], kinds=("护城河", "五力"))
    assert [v.kind for v in got] == ["五力", "补充"]
    md = AR.rounds_markdown([AR.Round(1, "原文")], title="战略分析审核", author="撰写者")
    assert md.startswith("# 战略分析审核：各轮记录") and "### 撰写者原文" in md


def test_reviewer_balance_header_names_year():
    """终审 I1（2026-12-03）：审核者也要知道平衡点对应哪一年 —— 与 check_deviation 同一条规则。"""
    a = assume.parse(_draft(), 2, decomps=MODEL)
    assume.check(a, 2, ledger=_ledger(), body=BODY, as_of=AS_OF, decomps=MODEL, base_margin=D("0.2647"))
    bal = [Balance("提价传导", D("0.02"), D("0.035"), D("0.05"), "辩论②")]
    assert "【辩论② 多空平衡点】（对应第 1 年；中性档只在这一年与平衡点对照）" in AR.facts_for_judge(a, balances=bal)
    a.anchor_y1 = (D("0.1"), D("0.2"))
    assert "【辩论② 多空平衡点】（对应第 2 年；" in AR.facts_for_judge(a, balances=bal)


def test_补充行认句号():
    v = AR.parse("补充：致命　问题　句：S4　建议：改", [], require_sentences=True)
    assert v[0].sentences == (4,) and v[0].why == "问题" and v[0].suggest == "改"
    v = AR.parse("补充：提醒　问题　句：新增", [])
    assert v[0].new


def test_补充致命缺句号_要求补答():
    with pytest.raises(AR.ReviewIncomplete, match="没写句号.*第 1 条"):
        AR.parse("补充：致命　问题　建议：改", [], require_sentences=True)
    assert AR.parse("补充：致命　问题　建议：改", [])[0].sentences == ()


class TestUnreadableEscalatedDraft:
    """升级的亲改稿读不出 → 退回第 3 稿，原致命仍在 → 当场停下带争议（复审二）。"""

    def test_fill_and_review停下带争议_不是通过(self, monkeypatch):
        from ir_agent import review_prompts as RP
        real = assume.parse

        def parse(text, *a, **k):
            if "不可读" in text:
                raise assume.AssumeFailed("稿子读不出")
            return real(text, *a, **k)
        monkeypatch.setattr(assume, "parse", parse)

        class J(Judge):
            def __call__(self, prompt):
                if prompt.startswith(RP.SECOND_REVIEW[:10]):
                    return "[后果] 营收路径：原判定 成立　修改稿 已解决　亲改后没问题"
                if prompt.startswith(RP.SELF_EDIT[:10]):
                    return "[后果] 营收路径\n改 S1: " + _row(1) + " 不可读"
                return super().__call__(prompt)
        j = J({("后果", "营收路径"): "致命"}, sentences={("后果", "营收路径"): (1,)})
        with pytest.raises(AR.ReviewStop) as e:
            _run(_Filler(_draft(), "改 S1: " + _row(1)), j)
        s = e.value
        assert s.disputed and [(d.kind, d.item) for d in s.disputes] == [("后果", "营收路径")]
        assert "合成稿读不出" in s.loop.escalation
        assert s.last is not None and s.last.rows, "退回第 3 稿，可当底稿"


class TestDeclaredNumbers:
    """数字声明制（spec 2026-12-07）：理由栏里没加标签的数字不判致命，列为未核数字交审核者。"""

    def _with_reason(self, reason: str, idx: int = 0) -> str:
        rows = _draft().splitlines()
        cells = rows[idx].split(" | ")
        cells[5] = reason
        rows[idx] = " | ".join(cells)
        return "\n".join(rows)

    def test_判断项行未声明数字成事实不致命(self):
        j = Judge()
        d = self._with_reason("1 级能效，共7家", 0)      # 2026-12-18：「第1条」序数已豁免，例子换非序数
        _, res, rounds = _run(_Filler(d), j)
        assert rounds[0].code == [] and res.rounds == 1
        assert "S1 未核数字：1、7" in j.prompts[0]

    def test_本行取值复述不列未核(self):
        facts = AR.number_facts(self._with_reason("中性取 20%，共 3 家", 0))   # 2026-12-18：序数已豁免
        assert facts[0] == "S1 未核数字：3", facts


def test_基期行依据栏的标签照核_终审I1():
    out = AR.code_issues("基期: 稼动率 | 78% | 年报披露稼动率 ⟨80%⟩", hay="年报：稼动率78%")
    assert [v.subject for v in out] == ["S1 数字核对"] and "80" in out[0].why
    assert AR.code_issues("基期: 稼动率 | 78% | 年报披露稼动率 ⟨78%⟩", hay="年报：稼动率78%") == []


# ── 2026-12-13 审核分工重整 C 类：数字核对改为事实；出处、合成失败仍致命 ──────────

def _adbe_l() -> FactLedger:
    led = FactLedger()
    for k, v in (("gross_profit", "212.18"), ("operating_profit", "87.06"),
                 ("selling_expense", "64.88"), ("admin_expense", "15.73"), ("revenue", "237.69")):
        led.put(Fact(key=k, value=D(v), unit="x", period="2025FY", as_of=date(2026, 3, 1),
                     source_id="t", method=Method.REPORTED))
    return led


_STEADY = ("假设: 稳态毛利率 | 稳态 | 85.0% | 87.0% | 89.0% | 理由：当前毛利率较高\n"
           "假设: 稳态研发费用率 | 稳态 | 19.5% | 18.0% | 16.8% | 理由：延续第 5 年\n"
           "假设: 稳态销售及管理费用率 | 稳态 | 35.0% | 33.0% | 31.8% | 理由：使稳态营业利润率中性约 36%"
           "（算式：87.0 - 18.0 - 33.0），不高于当前水平")


def test_理由数字找不到改为事实_1213():
    out = AR.code_issues("基期: 稼动率 | 78% | 年报披露稼动率 ⟨80%⟩", hay="年报：稼动率78%")
    assert [(v.subject, v.level, v.sentences) for v in out] == [("S1 数字核对", "事实", (1,))]


def test_合成失败仍致命_1213():
    from types import SimpleNamespace
    out = AR.code_issues("基期: 稼动率 | 78% | 年报", hay="年报：稼动率78%",
                         facts=SimpleNamespace(blocking=["缺第 2 年"]))
    assert [(v.subject, v.level) for v in out] == [("合成失败", "致命")]


def test_assume_placeholder_formula_recomputes():   # ADBE-1210 S74
    s = ("假设: 研发费用率 | 第1年 | 19.0% | 18.5% | 18.0% | 理由：缺口为 18.73（算式：([[gross_profit@2025FY]] − "
         "[[operating_profit@2025FY]] − [[selling_expense@2025FY]] − [[admin_expense@2025FY]]) ÷ "
         "[[revenue@2025FY]] × 100）。")
    out = AR.code_issues(s, hay="", ledger=_adbe_l(), as_of=AS_OF)
    assert not [v for v in out if v.level in ("致命", "事实")], [v.why for v in out]


def test_assume_own_value_operand_annotated():      # ADBE-1210 S101
    vs = AR.code_issues(_STEADY, hay="", ledger=_adbe_l(), as_of=AS_OF)
    assert any(v.level == "事实" and "87.0 等于本稿 稳态毛利率 中性档" in v.why for v in vs), \
        [v.why for v in vs]
    assert any("18.0 等于本稿 稳态研发费用率 中性档" in v.why for v in vs)


def test_平衡点理由疑点进审核者事实_1213():
    j = Judge()
    _run(_Filler(_draft()), j, balance_doubts=["「提价传导」的理由里数字找不到：数字 9999 在所引出处里找不到"])
    assert "9999" in j.prompts[0].split("**代码核对出的事实**")[1]


# ── 2026-12-13 审核分工重整：判断项停下时存完整可算的一稿，并写明是哪一稿 ─────────────

def _dup5(**kw) -> str:
    """S5（行业 第2年）换成重复的第 1 年行：读得出，但缺第 2 年、算不下去。"""
    lines = _draft(**kw).splitlines()
    lines[4] = _row(1)
    return "\n".join(lines)


_A, _B = ("取值", "行业（行业需求增速）"), ("后果", "营收路径")


def _stop_with_self_edit(first: str, patch5: str, edit5: str):
    """两条致命三轮：[取值] 行业（S5）亲改成 `edit5` 后第二审核者判已解决（并入合成稿）；
    [后果] 营收路径（S1）判未解决 → 争议停下。"""
    from ir_agent import review_prompts as RP

    class J(Judge):
        def __call__(self, prompt):
            if prompt.startswith(RP.SECOND_REVIEW[:10]):
                return (f"[{_A[0]}] {_A[1]}：原判定 成立　修改稿 已解决　改好了\n"
                        f"[{_B[0]}] {_B[1]}：原判定 成立　修改稿 未解决　仍有问题")
            if prompt.startswith(RP.SELF_EDIT[:10]):
                return f"[{_A[0]}] {_A[1]}\n改 S5: {edit5}\n[{_B[0]}] {_B[1]}"
            return super().__call__(prompt)
    j = J({_A: "致命", _B: "致命"}, sentences={_A: (5,), _B: (1,)})
    with pytest.raises(AR.ReviewStop) as e:
        _run(_Filler(first, f"改 S5: {patch5}\n改 S1: {_row(1)}"), j)
    return e.value


def _rows_of(a):
    return sorted((r.factor_key, r.year, tuple(r.raw)) for r in a.rows)


def _same_draft(s):
    """JSON（e.last）与原文（e.last_draft）出自同一稿。"""
    back = assume.parse(re.sub(r"。+[ \t]*$", "", s.last_draft, flags=re.M), 2, decomps=MODEL)
    assert _rows_of(back) == _rows_of(s.last)


def test_停下底稿_合成稿算得下去_存合成稿_1213():
    s = _stop_with_self_edit(_draft(), _row(5), _row(5).replace("平衡点", "平衡点，略降"))
    assert s.disputed and s.draft_kind == AR.DRAFT_MERGED
    assert "平衡点，略降" in s.last_draft
    _same_draft(s)


def test_停下底稿_合成稿缺行_存撰写者第3轮稿_1213():
    s = _stop_with_self_edit(_draft(), _row(5), _row(1))
    assert s.disputed and s.draft_kind == AR.DRAFT_WRITER
    assert _row(5) in s.last_draft and not s.last.facts.blocking
    _same_draft(s)


def test_停下底稿_两稿都算不下去_存合成稿并写明缺什么_1213():
    s = _stop_with_self_edit(_dup5(), _row(1), _row(1) + "，亲改")
    assert s.draft_kind.startswith(AR.DRAFT_MERGED + "（仍缺：")
    assert "缺第 [2] 年" in s.draft_kind and s.draft_kind.endswith("，补齐后才能签）")
    assert "亲改" in s.last_draft
    _same_draft(s)


# ── 2026-12-14 ADBE-1213 阶段③：「基期:」句子里没有竖线，代码核对取第二栏崩溃 ──

@pytest.mark.parametrize("draft", [
    "基期: 创意收入",
    "基期: 创意收入（FY2025 全年，百万美元）。 | 12030 | 8-K",
    "基期：以下为水平模式因子的第 0 年取值，单位百万美元。\n基期: 创意收入 | 12030 | 8-K 业绩发布",
])
def test_基期行缺竖线_核对不崩(draft):
    rows = list(AR._checked_sentences(draft))
    assert rows and all(isinstance(r[2], str) for r in rows)


def test_基期行完整_本行取值照旧():
    (_, _, text, own, is_row), = AR._checked_sentences("基期: 创意收入 | 12030 | 8-K 业绩发布")
    assert is_row and own == "12030" and text == "8-K 业绩发布"
