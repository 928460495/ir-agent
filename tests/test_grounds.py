"""辩论判「无据」之前，代码先在写作材料里找依据（`grounds`）。句子取自可口可乐第二次对比试跑：两句都有依据，却被删掉了。"""
from __future__ import annotations

import pytest

from ir_agent import revision, sentences as S
from ir_agent.debate import Challenge, ChallengeKind, run_debate
from ir_agent.grounds import Sources, kept
from tests.test_revision import Script, catalog
from tests.judge_stub import Judge

NOTES = """  · 蒙特卡洛里营收增速与毛利率的相关系数用 0：历史只有 4 个年度观测，不足五个，估不准
**同一公司、同一分析时点的上一版结论不同（每股价值）**：在「不确定性」里写明这一点，说明逐项差异见附录；不取平均，不说哪一版更对。
  DCF 三档（各判断项的单项影响按相关系数合成，不是概率保证；相关系数的检验看的是 A 股公司的经营利润，不是每股价值；美股没有同类数据）
  同一组因子（如销量与价格）之间的相关系数是假设"""
CORR = "模拟里营收增速与毛利率的相关系数取零。"
PRIOR = "本公司同一时点的上一版每股价值与本版不同，逐项差异见附录。"


@pytest.mark.parametrize("said, hit", [
    (CORR, True), (PRIOR + "我们不取平均，也不判断哪一版更对。", True),
    ("同一组因子（如销量与价格）之间的相关系数是假设，检验用的是 A 股公司的经营利润，不是每股价值。……" + CORR + "原因是历史年度观测只有四个，不足五个，估不准。", True),
    ("公司在印度的市占率十年来持续上升，已经超过当地最大对手。", False), ("历史周期中常见的两位数水平。", False)])
def test_找得到原话的和编出来的分得开(said, hit):
    assert bool(Sources(NOTES).find(said)) is hit


DRAFT = f"## 估值\n\n营收同比 [[revenue.yoy@2025FY]]。\n\n{CORR}\n\n公司十年来市占率持续上升，超过当地对手。\n"
RAW = f"[挑战 1] 类型：无据断言\n原文：{CORR}\n质疑：材料里没有。\n\n[挑战 2] 类型：无据断言\n原文：公司十年来市占率持续上升，超过当地对手。\n质疑：材料里没有。\n"


def _debate(verdict, **kw):
    c = Script(RAW, "接受。", f"[裁决 1] 成立　{verdict}\n[裁决 2] 成立　无出处，删去。")
    return run_debate(catalog(), DRAFT, c, max_rounds=1, **kw), c


def test_有依据的不能直接判无据_没依据的照判():
    r, c = _debate("材料里没有，删去。", sources=NOTES)
    assert [x.upheld for x in r.challenges] == [False, True] and "按有据处理" in r.challenges[0].rationale
    assert "[挑战 1] · 蒙特卡洛里" in c.prompts[-1] and "[挑战 2] " not in c.prompts[-1].split("对应原话")[1]
    r, c = _debate("材料里没有，删去。")                                         # 旧写法不给材料，和以前一样
    assert r.upheld_count == 2 and "对应原话" not in c.prompts[-1]


@pytest.mark.parametrize("why", ["走样：材料说的是估不准所以取零，不是真的不相关。", "没有对应：原话说的是另一项假设。"])
def test_裁决说明了为什么不算依据_就照判(why):
    r, _ = _debate(why, sources=NOTES)
    assert r.challenges[0].upheld and bool(r.challenges[0].found) is why.startswith("走样")       # 不是一回事的可以删
    assert Challenge.from_json(r.challenges[0].to_json()) == r.challenges[0]


def test_有依据的句子只能改准_删了就退回():
    n = S.locate(DRAFT, CORR)[0]
    c = Challenge(index=1, kind=ChallengeKind.UNSOURCED, passage=CORR, objection="q", verdict="成立", rationale="走样：没写原因", sentences=(n,),
                  found=("相关系数用 0：历史只有几个年度观测",))
    fixed = "模拟里营收增速与毛利率的相关系数取零，因为历史年度观测太少，估不准。"
    w = Script(f"删 S{n}", f"改 S{n}: {fixed}", f"增 S{n - 1}后: {fixed}")
    body, *_ = revision.revise_in_loop(catalog(), DRAFT, [c], w, judge=Judge())
    assert "不能删" in w.prompts[0] and CORR[:-1] in body
    assert kept(CORR, [fixed]) and not kept(CORR, ["营收同比下降。"])
