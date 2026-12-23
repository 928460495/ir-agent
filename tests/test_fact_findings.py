"""审核意见分「事实 / 看法」并落实（第二批第 7 项）：循环内的部分。不调模型。"""
from __future__ import annotations

import json
from dataclasses import replace

import pytest

from ir_agent import escalation as E
from ir_agent import macro_view, methodology_review as MR, review_loop as RL, review_prompts as RP
from ir_agent import value_chain
from ir_agent.methodology_review import ReviewResult, Verdict

SOURCE = "美国工厂开工率 82%，产能正常运转。"
DRAFT = "甲。美国产能停摆，供给收缩。"


class Seq:
    """按次序给回答；用完沿用最后一份。"""

    def __init__(self, *outs):
        self.outs, self.prompts = list(outs), []

    def __call__(self, p):
        self.prompts.append(p)
        return self.outs[min(len(self.prompts), len(self.outs)) - 1]


def _stage(**kw):
    return RL.Stage(**{**dict(name="测试", prompt="请写稿。", read=lambda raw: raw, facts=lambda v: [],
                              checklist=lambda v: [("论点", "供给")], code_issues=lambda d, v: [],
                              rules="规则。", kinds=("论点",), materials="资料", hay=SOURCE), **kw})


FACT = "R1：提醒（事实）　原文是「产能正常运转」，不是停摆　句：S2　建议：改成开工率 82%"
VIEW = "R1：提醒（看法）　供给弹性可以更保守　句：S2　建议：写 5%"
OK = "R1：通过"


class TestParse:
    @pytest.mark.parametrize("raw,nature,why", [
        ("提醒（事实）　与原文不符", "事实", "与原文不符"), ("提醒(看法) 偏乐观", "看法", "偏乐观"),
        ("提醒　看法　偏乐观", "看法", "偏乐观"), ("提醒　事实与推断混在一起", "", "事实与推断混在一起"),
        ("提醒　偏乐观", "", "偏乐观")])
    def test_读出分类(self, raw, nature, why):
        v = MR.parse(f"[论点] 供给：{raw}", [("论点", "供给")], kinds=("论点",))[0]
        assert (v.nature, v.why) == (nature, why)

    def test_补充也读出分类(self):
        from ir_agent import assume_review as AR
        vs = AR.parse("[论点] 供给：通过\n补充：提醒（事实）　年份写错　句：S1　建议：改", [("论点", "供给")], kinds=("论点",))
        assert vs[1].nature == "事实" and vs[1].why == "年份写错"

    def test_提示词要求分类(self):
        assert "事实" in RP.REVIEW_FORMAT and "看法" in RP.REVIEW_FORMAT and "不改 S12" in RP.REVIEW_NOTE


class TestLoop:
    def test_有原文支撑的事实提醒_必须改(self):
        w = Seq(DRAFT, "改 S2: 美国开工率 82%。")
        res = RL.run(w, Seq(FACT, OK), _stage())
        assert len(res.rounds) == 2 and res.draft == "甲。美国开工率 82%。"
        v = res.rounds[0].review.verdicts[0]
        assert (v.level, v.nature, v.was) == ("致命", "事实", "提醒")
        assert "事实，原判提醒" in w.prompts[1]

    def test_一直不改_升级后仍在_停下并带原话(self):
        w = Seq(DRAFT, "改 S2: 美国产能停摆，供给收缩明显。")
        res = RL.run(w, Seq(FACT), _stage(), judge2=Seq("R1：原判定 成立　修改稿 仍致命　还是停摆"))
        assert len(res.disputes) == 1
        d = res.disputes[0]
        assert d.nature == "事实" and "产能正常运转" in d.finding

    def test_第二审核者撤回_放行(self):
        w = Seq(DRAFT, "改 S2: 美国产能停摆，供给收缩明显。")
        res = RL.run(w, Seq(FACT), _stage(), judge2=Seq("R1：原判定 不成立　修改稿 —　撤回"))
        assert res.disputes == []

    @pytest.mark.parametrize("bad", ["R1：提醒（事实）　写错了　句：S2　建议：改",                      # 没附原文
                                     "R1：提醒（事实）　原文「产能全部关闭」　句：S2　建议：改",          # 原文里没有
                                     "R1：提醒（事实）　稿子写「美国产能停摆」不对　句：S2　建议：改"])   # 只引了稿子
    def test_没有原文的事实按看法处理(self, bad):
        res = RL.run(Seq(DRAFT), Seq(bad), _stage())
        v = res.review.verdicts[0]
        assert len(res.rounds) == 1 and (v.level, v.nature) == ("提醒", "看法") and "按看法处理" in v.quote_note

    def test_待采集的事实不拦(self):
        res = RL.run(Seq(DRAFT), Seq(FACT.replace("提醒", "待采集")), _stage())
        assert len(res.rounds) == 1 and res.review.verdicts[0].level == "待采集"

    def test_看法不拦_带上现在的写法(self):
        res = RL.run(Seq(DRAFT), Seq(VIEW), _stage())
        v = res.review.verdicts[0]
        assert len(res.rounds) == 1 and v.adopted == "美国产能停摆，供给收缩。"
        line = v.line()
        assert "建议：写 5%" in line and "现在采用：美国产能停摆" in line and "撰写者没有回应" in line

    def test_撰写者说明不改的理由_审核者看得到_签字页也有(self):
        both = [("论点", "供给"), ("论点", "需求")]
        first = "R1：致命（看法）　太笼统　句：S1　建议：具体些\nR2：提醒（看法）　偏乐观　句：S2　建议：写 5%"
        second = "R1：通过\nR2：提醒（看法）　偏乐观　句：S2　建议：写 5%"
        w, j = Seq(DRAFT, "改 S1: 需求增长。\n不改 S2: 管理层已说明按 8% 规划"), Seq(first, second)
        res = RL.run(w, j, _stage(checklist=lambda v: both))
        v = res.review.verdicts[1]
        assert v.reply == "管理层已说明按 8% 规划" and "不改的理由：管理层已说明" in v.line()
        assert "管理层已说明按 8% 规划" in j.prompts[1]
        assert not any("无法识别" in x for x in res.rounds[1].rejected)

    def test_事实提醒没写句号_也能新增或定位(self):
        w = Seq(DRAFT, "增 末尾: 美国开工率 82%。")
        res = RL.run(w, Seq(FACT.replace("　句：S2", ""), OK), _stage())
        assert res.draft.endswith("美国开工率 82%。")


class TestUnread:
    def _stage(self, mod, **kw):
        return _stage(read=mod.parse, unread=lambda line: mod.parse(line).read_notes, **kw)

    def test_行业周期写错_退回并说明位置原文与写法(self):
        bad = "正文。\n行业周期: 高位震荡 | 同步 | 依据"
        w = Seq(bad, "改 S2: 行业周期: 扩张 | 同步 | 依据")
        res = RL.run(w, Seq(OK), self._stage(macro_view))
        v = res.rounds[0].code[0]
        assert v.level == "致命" and v.sentences == (2,) and "没读进来" in v.subject
        for x in ("第 2 行", "高位震荡", "扩张", "行业周期: "):
            assert x in v.why + v.suggest
        assert res.view.industry_cycle is not None and res.disputes == []

    def test_传导漏字段_一直读不进去_停下点名那一行(self):
        bad = "传导: 成本 | 关税 | 上调 | 毛利率 | 利空"
        res = RL.run(Seq(bad, "没改"), Seq(OK), self._stage(macro_view), judge2=Seq("R1：原判定 不成立　修改稿 —　没问题"))
        assert len(res.disputes) == 1 and res.disputes[0].unread and "关税" in res.disputes[0].finding

    def test_没给unread的模块不查(self):
        res = RL.run(Seq("行业周期: 高位震荡 | 同步 | 依据"), Seq(OK), _stage(read=macro_view.parse))
        assert len(res.rounds) == 1

    def test_产业链议价读不出也算(self):
        got = RL.unread_verdicts(self._stage(value_chain), "议价: 上游 | 很强")
        assert len(got) == 1 and "议价: " in got[0].suggest


class TestRecords:
    def test_新字段存得下读得回(self):
        v = Verdict("论点", "甲", "提醒", "w", nature="看法", was="", reply="r", adopted="a")
        got = ReviewResult.from_json(json.loads(json.dumps(ReviewResult([v]).to_json()))).verdicts[0]
        assert got == v

    def test_旧档案没有分类_显示未分类_不报错(self):
        old = {"verdicts": [{"kind": "论点", "subject": "甲", "level": "提醒", "why": "w"}], "rounds": 1}
        v = ReviewResult.from_json(old).verdicts[0]
        assert v.nature == "" and v.line() == "[论点] 甲：提醒　w"

    def test_逐轮记录带分类(self):
        res = RL.run(Seq(DRAFT), Seq(VIEW), _stage())
        g = json.loads(RL.dump(res))["rounds"][0]["general"][0]
        assert g["nature"] == "看法"

    def test_争议记录带意见原文(self):
        res = RL.run(Seq(DRAFT, "没改"), Seq(FACT), _stage(), judge2=Seq("R1：原判定 成立　修改稿 仍致命　x"))
        d = json.loads(RL.dump(res))["disputes"][0]
        assert d["nature"] == "事实" and "产能正常运转" in d["finding"] and d["unread"] is False
