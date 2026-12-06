"""讨论过程概要（spec 5.8 第 5 条、R20）：代码生成，不调模型，「建议」不进概要。"""
from decimal import Decimal

from ir_agent import round_digest as RD
from ir_agent.stance import Balance, Evidence, StanceResult


def _vj(kind, subject, level, why, sents=(), new=False):
    return {"kind": kind, "subject": subject, "level": level, "why": why,
            "sentences": list(sents), "new": new, "origin": "model"}


def _loop(rounds):
    return {"rounds": rounds, "escalated": False, "disputes": [], "escalation": {}}


def _round(n, fatal=(), general=(), passed=0, patches=(), remaining=()):
    return {"n": n, "patches": [{"op": o, "target": t} for o, t in patches],
            "rejected": [], "incomplete": False,
            "fatal": list(fatal), "general": list(general),
            "passed": [_vj("数字", f"ok{i}", "通过", "无问题") for i in range(passed)],
            "remaining_fatal": [{"kind": "逻辑", "subject": s, "sentences": ss, "new": False}
                                for s, ss in remaining]}


F1 = _vj("数字", "营收", "致命", "出处里找不到 4.3 亿。其余说明不应出现。", [12])
F2 = _vj("逻辑", "份额", "致命", "份额与集中度矛盾", [15])
G1 = _vj("口径", "毛利", "提醒", "口径未写明", [20])


def test_只列致命与一般_通过只计数_不含建议():
    d = RD.review_digest(_loop([_round(1, [F1, F2], [G1], passed=3,
                                       patches=[("改", 12), ("删", 15)],
                                       remaining=[("份额", [15])])]), title="战略分析")
    assert d == ("第 1 轮：致命 2（[数字] S12 出处里找不到 4.3 亿。；[逻辑] S15 份额与集中度矛盾）"
                 "　一般 1（[口径] S20 口径未写明）　撰写者改 S12、删 S15"
                 "　轮末剩致命 1（S15）　其余 3 条通过")
    assert "建议" not in d and "ok0" not in d


def test_句号与轮末剩余计数正确():
    d = RD.review_digest(_loop([_round(1, [F1, F2], remaining=[("营收", [12]), ("份额", [15])]),
                                _round(2, [], [], passed=2)]), title="t")
    l1, l2 = d.splitlines()
    assert "轮末剩致命 2（S12、S15）" in l1
    assert l2 == "第 2 轮：无致命与一般　其余 2 条通过"


def test_理由截到一句():
    assert RD.cut_reason("第一句。第二句") == "第一句。"
    assert RD.cut_reason("a" * 100) == "a" * 60
    assert RD.cut_reason("没有标点" + "字" * 80) == ("没有标点" + "字" * 80)[:60]
    assert RD.cut_reason("要不要？还有") == "要不要？"
    assert RD.cut_reason("") == ""


def test_旧目录无loop_json():
    assert RD.review_digest(None, title="战略分析") == "战略分析：（本轮无结构化审核记录）"


def test_早期轮次合并():
    lines = RD.review_digest(_loop([
        _round(1, [F1, F2], remaining=[("份额", [15])]),
        _round(2, [F1], remaining=[]),
        _round(3, [], [G1], passed=1)]), title="t").splitlines()
    out = RD.merge_early(lines, keep_last=1)
    assert out[0] == "第 1–2 轮：致命 3 项，均已解决"
    assert out[1:] == lines[2:]
    assert RD.merge_early(lines, keep_last=3) == lines
    # 末个早期轮仍有致命：不能写「均已解决」
    out2 = RD.merge_early(lines, keep_last=2)
    assert out2[0] == "第 1 轮：致命 2，其中 1 项合并时仍未解决".replace("致命 2", "致命 2 项")
    assert RD.merge_early(["x：（本轮无结构化审核记录）"], 0) == ["x：（本轮无结构化审核记录）"]


def test_多空概要只标核验状态_不猜采纳():
    s = StanceResult(round_="A", evidence=[
        Evidence(side="多方", subject="需求", claim="订单增长强劲，积压订单创新高。其他"),
        Evidence(side="空方", subject="需求", claim="客户集中度过高带来风险", unverified="缺少可核验的依据"),
        Evidence(side="多方", subject="价格", claim="提价落地"),
    ], balances=[Balance(subject="需求", bear=None, mid=None, bull=None,
                         note="订单增长强劲成立，但需要观察。后文")])
    d = RD.stance_digest(s)
    assert d.splitlines()[0] == "（裁判未逐条标注采纳；采纳与理由见各议题的裁判结论）"
    assert "未采纳" not in d and "（采纳）" not in d
    assert "多方：订单增长强劲，积压订单创新高。（核验通过）" in d
    assert "空方：客户集中度过高带来风险（核验未过）" in d
    assert "裁判结论：订单增长强劲成立，但需要观察。" in d and "后文" not in d
    assert "裁判结论：（无）" in d


RECORD = """# 争议记录：战略分析

以下条目……

## [数字] 营收　#营收-1

- 条目与类别：[数字] 营收
- 争议句（终稿句号）：S12

### 每轮记录（涉及句原文、审核理由与建议、撰写者补丁、代码核对）

- 第 1 轮 [数字] 营收：出处里找不到 4.3 亿　句：S12　建议：改成 3.9 亿
- 第 2 轮 [数字] 营收：仍找不到。后半　建议：删掉整句

### 审核者亲改稿

收入约 3.9 亿元。这是长长的亲改稿全文。

### 第二审核者意见

复核通过，亲改稿有出处。其余略。

## 请选择

- [x] 采用撰写者稿
- [ ] 采用审核者亲改稿
- [ ] 自行修改
"""


def test_争议概要_无建议_有裁决():
    d = RD.dispute_digest(RECORD)
    assert "[数字] 营收" in d and "S12" in d
    assert "建议" not in d and "改成 3.9 亿" not in d and "删掉整句" not in d
    assert "出处里找不到 4.3 亿" in d
    assert "亲改：收入约 3.9 亿元。" in d and "长长的" not in d
    assert "复核：复核通过，亲改稿有出处。" in d
    assert "人工裁决（整份记录）：采用撰写者稿" in d


def test_争议概要_未裁决():
    d = RD.dispute_digest(RECORD.replace("[x]", "[ ]"))
    assert "人工裁决（整份记录）：未裁决" in d


def test_建议不进review_digest():
    f = _vj("数字", "营收", "致命", "出处里找不到 4.3 亿。建议：改成 3.9 亿", [12])
    d = RD.review_digest(_loop([_round(1, [f])]), title="t")
    assert "建议" not in d and "3.9" not in d and "出处里找不到 4.3 亿。" in d
    f2 = _vj("数字", "营收", "致命", "找不到 4.3 亿　建议：改成 3.9 亿", [12])
    d2 = RD.review_digest(_loop([_round(1, [f2])]), title="t")
    assert "建议" not in d2 and "3.9" not in d2


def test_残缺JSON不崩():
    assert "无结构化" in RD.review_digest("oops", title="t")
    assert "无结构化" in RD.review_digest([1], title="t")
    d = RD.review_digest({"rounds": ["x", None, {"fatal": [F1]}, {"n": None, "passed": None}]},
                         title="t")
    assert "None" not in d
    ls = d.splitlines()
    assert ls[0].startswith("第 3 轮：致命 1")      # 缺 n：按 1 起算的位置
    assert ls[1].startswith("第 4 轮：无致命与一般")
    assert RD.review_digest({"rounds": None}, title="t") == "t：（无审核轮次记录）"
    assert RD.review_digest({"rounds": [{"fatal": "bad", "patches": [3]}]}, title="t").startswith("第 1 轮")


def test_争议概要_用生产者真实历史格式(tmp_path):
    from ir_agent import escalation as E
    from ir_agent.methodology_review import Verdict

    long_sent = "公司营收在报告期内大幅增长" * 12 + "。"
    v = Verdict(kind="数字", subject="营收", level="致命", why="出处里找不到 4.3 亿。第二句不要",
                suggest="改成 3.9 亿", sentences=(12,))
    h1 = (f"第1轮　涉及句：S12：{long_sent}　审核：{v.line()}　撰写者补丁：（全稿）　代码：（无）")
    h2 = (f"第2轮　涉及句：S12：{long_sent}　审核：{v.line()}　撰写者补丁：改S12：新句　代码：（无）")
    d = E.Dispute(kind="数字", item="营收", sentences=(12,), history=[h1, h2],
                  self_edit="收入约 3.9 亿元。全文", second="复核通过。其余", anchor="营收-1")
    path = E.write_record(tmp_path, "战略分析", [d], howto=E.HOWTO_QUAL)
    out = RD.dispute_digest(path.read_text(encoding="utf-8"))
    assert "第1轮" in out and "第2轮" in out
    assert "致命" in out and "出处里找不到 4.3 亿。" in out
    assert "建议" not in out
    assert "改成 3.9 亿" not in out and "第二句不要" not in out
    assert "公司营收在报告期内" not in out        # 涉及句原文不进概要
