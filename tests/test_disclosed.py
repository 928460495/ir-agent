"""公司已公布事项与假设对照（第二批第 2 项）：原文、数字、方向由代码核；指引只作对照；取不到时写明，不拦。"""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace as NS

import pytest

from ir_agent import disclosed as DI

AS_OF = date(2026, 12, 1)
RELEASE = """EX-99.1
Results were strong. Net sales grew 9% this quarter.
Full Year 2026 Outlook
We expect full year 2026 revenue of $104 billion to $106 billion.
We expect full year 2026 GAAP gross margin of approximately 45%.
Fourth quarter 2026 results will be impacted by six fewer days as compared to fourth quarter 2025.
Full Year 2027 Considerations
Comparable net revenues (non-GAAP)
•Approx. 8% headwind from acquisitions and divestitures2
"""
QUOTE_REV = "We expect full year 2026 revenue of $104 billion to $106 billion."
QUOTE_GM = "We expect full year 2026 GAAP gross margin of approximately 45%."
QUOTE_DIV = "Approx. 8% headwind from acquisitions and divestitures"


def _doc(text=RELEASE, title="8-K 业绩发布（2026-10-27）", when=date(2026, 10, 27), channel="", tier="company", i=1):
    return NS(doc_id=f"d{i}", title=title, published=when, text=text, channel=channel, tier=NS(value=tier))


def _row(kind="指引", per="2026全年", metric="营收", lo="104 billion", hi="106 billion", basis="报告口径", seg=1, q=QUOTE_REV):
    return f"事项: {kind} | {per} | {metric} | {lo} | {hi} | {basis} | {seg} | 「{q}」"


def _run(*rows, docs=None, us=True):
    return DI.extract(lambda p: "\n".join(rows), docs or [_doc()], as_of=AS_OF, us=us, company="测试")


# ── 选材料 ──

def test_选段落_展望在正文很后面也读得到():
    segs = DI.segments([_doc("普通内容。\n" * 4000 + RELEASE)], as_of=AS_OF, us=True)
    assert any("8% headwind" in s.text for s in segs) and sum(len(s.text) for s in segs) <= DI.MAX_CHARS


def test_只看本公司已公布的_未来的_同业的_媒体的都不要():
    docs = [_doc(when=date(2026, 12, 9)), _doc(channel="peer_filing"), _doc(tier="media")]
    assert DI.segments(docs, as_of=AS_OF, us=True) == []


def test_旧一季的展望已被新的取代_不再拿来对照():
    docs = [_doc(i=1), _doc(RELEASE.replace("104", "99"), when=date(2026, 7, 28), i=2)]
    assert {s.doc_id for s in DI.segments(docs, as_of=AS_OF, us=True)} == {"d1"}


def test_A股没有这类公告_不调用模型_写没有已公布事项():
    def boom(p):
        raise AssertionError("不该调用")
    d = DI.extract(boom, [_doc("内容 2026 年", title="关于召开股东会的通知")], as_of=AS_OF, us=False, company="测试")
    assert d["status"] == "none" and "没有已公布事项" in DI.lines(d)[-1]


# ── 核对 ──

def test_核对通过_带出处和编号():
    d = _run(_row(), _row(metric="毛利率", lo="45%", hi="45%", q=QUOTE_GM))
    a, b = d["items"]
    assert (a["id"], a["low"], a["high"], a["date"], a["year"], a["span"]) == ("D1", 104000.0, 106000.0, "2026-10-27", 2026, "全年")
    assert (b["low"], b["high"]) == (0.45, 0.45) and d["status"] == "ok"


@pytest.mark.parametrize("kw,why", [
    (dict(lo="103 billion"), "数字"),
    (dict(q="We expect full year 2026 revenue of $104 billion to $109 billion."), "原文"),
    (dict(kind="剥离或并购", per="2027全年", metric="营收增速", lo="8%", hi="8%", basis="调整后", q=QUOTE_DIV), "方向"),
    (dict(kind="猜测"), "类型"),
    (dict(per="明年"), "期间"),
    (dict(lo="106 billion", hi="104 billion"), "低"),
])
def test_改一个地方_核对必须失败_列出来不采用(kw, why):
    d = _run(_row(**kw))
    assert d["items"] == [] and why in d["rejected"][0]["why"]


def test_数字只是另一个数字的一部分_不算找到():
    d = _run(_row(lo="4 billion", hi="6 billion"))
    assert d["items"] == []


def test_剥离拖累写成负数_通过():
    d = _run(_row(kind="剥离或并购", per="2027全年", metric="营收增速", lo="-8%", hi="-8%", basis="调整后", q=QUOTE_DIV))
    assert d["items"][0]["low"] == -0.08


@pytest.mark.parametrize("q,cell,want", [
    ("Fourth quarter 2026 results will be impacted by six fewer days as compared to fourth quarter 2025.", "-6 天", -6),
    ("Fourth quarter 2026 includes an additional week.", "1 周", 7)])
def test_天数_原文用英文数词也核得上_一周折成七天(q, cell, want):
    d = _run(_row(kind="天数", per="2026Q4", metric="天数", lo=cell, hi=cell, q=q), docs=[_doc(q)])
    assert d["items"][0]["low"] == want
    d = _run(_row(kind="天数", per="2026Q4", metric="天数", lo=cell.replace("6", "5").replace("1", "2"), hi="", q=q), docs=[_doc(q)])
    assert d["items"] == []


def test_正负百分之几_由代码算出区间():
    t = "Fourth quarter fiscal 2027 revenue is expected to be $130.0 billion, plus or minus 3%."
    d = _run(_row(per="2027Q4", lo="130.0 billion±3%", hi="", q=t), docs=[_doc(t)])
    assert (d["items"][0]["low"], d["items"][0]["high"]) == (126100.0, 133900.0)


def test_原文写明调整后口径_模型写成报告口径也改回调整后():
    t = "We expect full year 2026 non-GAAP gross margin of approximately 47%."
    d = _run(_row(metric="毛利率", lo="47%", hi="47%", q=t), docs=[_doc(t)])
    assert d["items"][0]["basis"] == "调整后"


def test_期间在原文附近找不到_不拿来算差距():
    d = _run(_row(per="2028全年"))
    assert d["items"][0]["period_checked"] is False


def test_A股金额_亿元与万元():
    t = "预计2026年度实现营业收入1,200,000万元至130亿元。"
    d = _run(_row(lo="1,200,000万元", hi="130亿元", q=t), docs=[_doc(t, title="2026年度业绩预告")], us=False)
    assert (d["items"][0]["low"], d["items"][0]["high"]) == (120.0, 130.0)


# ── 取不到 ──

def test_模型失败不拦_写没有取到():
    def bad(p):
        raise RuntimeError("超时")
    d = DI.extract(bad, [_doc()], as_of=AS_OF, us=True, company="测试")
    assert d["status"] == "failed" and "没有取到" in "".join(DI.lines(d)) and "不等于公司没有公布" in DI.prompt(d)


def test_回答读不懂也算没有取到_明确说无才算没有():
    assert _run("我看不出来")["status"] == "failed"
    assert _run("无")["status"] == "none"


# ── 对照 ──

BASE = {"years": [2026, 2027, 2028], "growth": [0.05, 0.02, 0.03], "gm": [0.45, 0.46, 0.46], "revenue": 100000.0}


def _cmp(*rows, reasons=None, base=BASE):
    return DI.compare(_run(*rows), base, reasons or {})


def test_在区间内_不用写理由():
    r = _cmp(_row())[0]
    assert r["status"] == DI.INSIDE and r["need_reason"] is False and r["assumed"] == 0.05


def test_落在区间外_要写理由_写了就够():
    base = {**BASE, "growth": [0.09, 0.02, 0.03]}
    r = _cmp(_row(), base=base)[0]
    assert r["need_reason"] and r["reason"] == "" and round(r["gap"], 4) == 0.03
    assert _cmp(_row(), base=base, reasons={"D1": "公司历来保守"})[0]["reason"] == "公司历来保守"


def test_单点_增速差五个点以内_毛利率两个点以内不用写():
    q = "We expect full year 2026 revenue growth of 10% and GAAP gross margin of 47.5%."
    d = [_doc(q)]
    got = DI.compare(_run(_row(metric="营收增速", lo="10%", hi="10%", q=q), _row(metric="毛利率", lo="47.5%", hi="47.5%", q=q), docs=d), BASE, {})
    assert [x["need_reason"] for x in got] == [False, True]


@pytest.mark.parametrize("kw", [
    dict(per="2026Q4"), dict(basis="调整后"), dict(kind="剥离或并购", per="2027全年", metric="营收增速", lo="-8%", hi="-8%", basis="调整后", q=QUOTE_DIV)])
def test_口径或期间不同_只并排_标不可直接比(kw):
    t = RELEASE + "\nfourth quarter 2026"
    r = DI.compare(_run(_row(**kw), docs=[_doc(t)]), BASE, {})[0]
    assert r["status"] == DI.NOT_COMPARABLE and r["need_reason"] is False and r["gap"] is None


def test_第二年的营收指引_按上一年假设的营收折成增速():
    t = "We expect fiscal year 2027 revenue of $115.5 billion."
    r = DI.compare(_run(_row(per="2027全年", lo="115.5 billion", hi="115.5 billion", q=t), docs=[_doc(t)]), BASE, {})[0]
    assert round(r["low"], 4) == 0.10 and r["need_reason"]


# ── 判断项里的「差异」行与引用规则 ──

def test_差异行读得出_不留在稿子里():
    text, got = DI.split_reasons("假设: 甲 | 第1年 | 1% | 2% | 3% | 理由\n- 差异: D1 | 公司历来保守，前三次都上调\n差异：D2｜")
    assert "差异" not in text and got == {"D1": "公司历来保守，前三次都上调"}


def test_只拿指引当依据_点名那一行_另有依据则不管():
    d = _run(_row(), _row(kind="已公布实际数", q=QUOTE_REV))
    draft = ("假设: 甲 | 第2年 | 1% | 2% | 3% | 理由：按 D1 指引取值\n"
             "假设: 甲 | 第3年 | 1% | 2% | 3% | 理由：高于 D1，依据 [[revenue@2025FY]]\n"
             "假设: 甲 | 第4年 | 1% | 2% | 3% | 理由：按 D2 已公布数\n")
    assert [v.sentences for v in DI.issues(draft, d, [])] == [(1,)]


def test_缺理由_一条致命_写明编号与怎么写():
    base = {**BASE, "growth": [0.09, 0.02, 0.03]}
    d = _run(_row())
    v, = DI.issues("", d, DI.compare(d, base, {}))
    assert v.level == "致命" and v.new and "D1" in v.why and "差异: D1 |" in v.suggest


def test_不写编号_只抄指引原文也算_抄事实原文可以():
    d = _run(_row(), _row(kind="剥离或并购", per="2027全年", metric="营收增速", lo="-8%", hi="-8%", basis="调整后", q=QUOTE_DIV))
    draft = "".join(f"假设: 甲 | 第{y}年 | 1% | 2% | 3% | 理由：{q}\n" for y, q in enumerate(
        (f"按「{QUOTE_REV}」", f"「{QUOTE_DIV}」", f"「{QUOTE_REV}」但「公司新产能明年才投产」"), 1))
    assert [v.sentences for v in DI.issues(draft, d, [])] == [(1,)]


def test_旧存档没有这块_全部为空():
    assert DI.lines({}) == [] and DI.compare({}, BASE, {}) == [] and DI.issues("", {}, []) == []


def test_同样的资料不重复付费(tmp_path):
    n = []
    ask = lambda p: n.append(1) or _row()                    # noqa: E731
    for _ in range(2):
        d = DI.load_or_extract(tmp_path, ask, [_doc()], as_of=AS_OF, us=True, company="测试")
    assert len(n) == 1 and d["items"]
    DI.load_or_extract(tmp_path, ask, [_doc(RELEASE + "We expect full year 2026 capex of $3 billion.")], as_of=AS_OF, us=True, company="测试")
    assert len(n) == 2
