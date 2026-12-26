"""公司已公布事项与假设对照（第二批第 2 项）：原文、数字、方向由代码核；指引只作对照；取不到时写明，不拦。"""
from __future__ import annotations

import json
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
    assert d["status"] == "none" and "没有找到" in DI.lines(d)[-1] and "不等于公司没有公布" in DI.lines(d)[-1]


@pytest.mark.parametrize("docs", [None, [], [_doc(tier="media")], [_doc(when=date(2024, 1, 1))]])
def test_公告没读到_写没有取到_并提醒(docs):
    d = DI.extract(lambda p: "无", docs, as_of=AS_OF, us=True, company="测试")
    assert d["status"] == "failed" and "没有取到" in DI.lines(d)[0] and "没有取到" in DI.note(d, [])


def test_有公告但没选出段落_或模型答无_都不说公司没有公布():
    for d in (_run("无"), DI.extract(lambda p: "无", [_doc("Hello.")], as_of=AS_OF, us=True, company="测试")):
        assert d["status"] == "none" and "没有找到" in DI.lines(d)[0] and "没有已公布事项" not in DI.lines(d)[0]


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


ACT = "已公布实际数"


def _one(t, us=True, title=None, **kw):
    lo = kw.pop("lo"); hi = kw.pop("hi", lo)
    d = _run(_row(lo=lo, hi=hi, q=kw.pop("q", t), **kw), docs=[_doc(("Outlook\n" if us else "") + t, title=title or ("8-K 业绩发布" if us else "2026年度业绩预告"))], us=us)
    return d["items"][0] if d["items"] else d["rejected"][0]["why"]


@pytest.mark.parametrize("t,lo,us,want", [
    (QUOTE_REV, "104 million", True, "单位"),
    ("(in thousands) Full year 2026 net sales 1,234,567", "1,234,567 million", True, "单位"),
    ("(in thousands) Full year 2026 net sales 1,234,567", "1,234,567 thousand", True, 1234.567),
    ("(in millions) Full year 2026 net sales 1,234,567", "1,234,567 million", True, 1234567.0),
    ("Full year 2026 net sales 1,234,567", "1,234,567 million", True, "单位"),
    ("Full year 2026 revenue of $104B", "104 billion", True, 104000.0),
    ("2026年全年实现营业收入 5,230.5 百万元", "5,230.5百万元", False, 52.305),
    ("2026年全年实现营业收入 120.5 亿元", "120.5万元", False, "单位"),
    ("单位：万元。2026年全年营业收入 1,205,000", "1,205,000万元", False, 120.5)])
def test_营收单位要与原文一致(t, lo, us, want):
    it = _one(t, us, kind=ACT, lo=lo)
    assert (want in it) if isinstance(want, str) else it["low"] == pytest.approx(want)


@pytest.mark.parametrize("t,metric,lo,us,want", [
    ("Net sales for fiscal 2026 were $46.4 billion, a decrease of 3 percent.", "营收", "46.4 billion", True, 46400.0),
    ("Net sales for fiscal 2026 were $46.4 billion, a decrease of 3 percent.", "营收增速", "-3%", True, -0.03),
    ("Net sales for fiscal 2026 were $46.4 billion, a decrease of 3 percent.", "营收增速", "3%", True, "方向"),
    ("2026年全年实现营业收入120.5亿元，同比下降5.2%", "营收", "120.5亿元", False, 120.5),
    ("2026年全年营业收入同比增长不少于5%", "营收增速", "5%", False, 0.05),
    ("a 4 percent headwind to fiscal 2026 net sales growth", "营收增速", "4%", True, "方向"),
    ("a 4 percent headwind to fiscal 2026 net sales growth", "营收增速", "-4%", True, -0.04),
    ("In 2026 net sales grow 10 percent, including a headwind of 2 percent", "营收增速", "-10%", True, "方向"),
    ("In 2026 net sales grow 10 percent, including a headwind of 2 percent", "营收增速", "10%", True, 0.10),
    ("In 2026 a decline of more than 5% is expected", "营收增速", "5%", True, "方向"),
    ("Fiscal 2026 revenue growth of (8)%", "营收增速", "-8%", True, -0.08),
    ("Fiscal 2026 net sales increased $3 billion", "营收", "3 billion", True, "变动额"),
    ("Fiscal 2026 net sales increased to $30 billion", "营收", "30 billion", True, 30000.0)])
def test_方向只看离这个数最近的词_营收金额不看增减(t, metric, lo, us, want):
    it = _one(t, us, kind=ACT, metric=metric, lo=lo)
    assert (want in it) if isinstance(want, str) else it["low"] == pytest.approx(want)


@pytest.mark.parametrize("t,q,ok", [
    ("We expect fourth quarter fiscal 2026 net sales of $30 billion.", None, False),
    ("We expect Q4 FY2026 net sales of $30 billion.", None, False),
    ("Outlook for the fourth quarter of fiscal 2026:\nNet sales are expected to be $30 billion.", "Net sales are expected to be $30 billion.", False),
    ("Full year 2026 outlook:\nNet sales are expected to be $30 billion.", "Net sales are expected to be $30 billion.", True),
    ("We expect fiscal 2026 net sales of $30 billion.", None, True),
    ("We expect fiscal 2025 net sales of $30 billion. See 2026.", "We expect fiscal 2025 net sales of $30 billion.", False)])
def test_单季的数标成全年_算期间没核到(t, q, ok):
    assert _one(t, lo="30 billion", q=q or t)["period_checked"] is ok


def test_写着预计的_不能当已公布实际数():
    it = _one(QUOTE_REV, kind=ACT, lo="104 billion", hi="106 billion")
    assert it["kind"] == "指引" and it["as_basis"] is False
    it = _one("Full year 2026 revenue was $30 billion, better than we expected.", kind=ACT, lo="30 billion")
    assert it["kind"] == ACT


@pytest.mark.parametrize("t,lo,want", [
    ("Full year 2026 gross margin is expected to be 75.0%, plus or minus 1%.", "75.0%±1%", (0.74, 0.76)),
    ("Full year 2026 gross margin is expected to be 75.0%, plus or minus 50 basis points.", "75.0%±0.5%", (0.745, 0.755))])
def test_百分数的正负是百分点(t, lo, want):
    it = _one(t, metric="毛利率", lo=lo, hi="")
    assert (it["low"], it["high"]) == pytest.approx(want)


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


def test_差异行漏竖线或一行写两条_也读得出_照抄占位不算():
    got = DI.split_reasons("差异: D1 基数影响\n差异: D2、D3 | 剥离未计入\n差异: D4 | <理由>")[1]
    assert got == {"D1": "基数影响", "D2": "剥离未计入", "D3": "剥离未计入"}


def test_依据栏只有指引加无数据_仍算只拿指引():
    d = _run(_row())
    draft = ("假设: 甲 | 第2年 | 1% | 2% | 3% | 理由 | D1；无数据（估计）\n"
             "假设: 甲 | 第3年 | 1% | 2% | 3% | 比 D1 低，因为产能未到 | 无数据（估计）\n")
    assert [v.sentences for v in DI.issues(draft, d, [])] == [(1,)]


@pytest.mark.parametrize("bad", ["x", [{"id": "D1"}], [3], None])
def test_缓存内容不对就重取_写不进去也不停(tmp_path, bad, capsys):
    ask = lambda p: _row()                                   # noqa: E731
    d = DI.load_or_extract(tmp_path, ask, [_doc()], as_of=AS_OF, us=True, company="测试")
    (tmp_path / DI.FILE).write_text(json.dumps({**d, "items": bad}), encoding="utf-8")
    assert DI.load_or_extract(tmp_path, ask, [_doc()], as_of=AS_OF, us=True, company="测试")["items"] == d["items"]
    assert DI.load_or_extract(tmp_path / "没有这个目录", ask, [_doc()], as_of=AS_OF, us=True, company="测试")["items"] == d["items"]


def test_失败原因不带本机路径():
    def bad(p):
        raise RuntimeError("读不了 /Users/someone/x.json")
    assert "/Users" not in DI.extract(bad, [_doc()], as_of=AS_OF, us=True)["note"]


def test_只拿指引当依据_点名那一行_另有依据则不管():
    d = _run(_row(), _row(kind="已公布实际数", metric="营收增速", lo="9%", hi="9%", q="Net sales grew 9% this quarter."))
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


# ── 费用、税率、资本开支（2026-12-26）──
MORE = """EX-99.1
Full Year 2026 Outlook
We expect full year 2026 capital expenditures of $12 billion to $14 billion.
We expect the full year 2026 effective tax rate to be approximately 19%.
We expect full year 2026 operating expenses of $30 billion.
"""
MORE_BASE = {"years": [2026, 2027], "growth": [0.0, 0.1], "gm": [.5, .5], "revenue": 100_000.0, "opex": [.31, .3], "capex": [.10, .10], "tax": [.24, .2]}


def _more():
    q = [x for x in MORE.splitlines() if x.startswith("We expect")]
    return _run(_row(metric="资本开支", lo="12 billion", hi="14 billion", q=q[0]), _row(metric="有效税率", lo="19%", hi="19%", q=q[1]),
                _row(metric="经营费用", lo="30 billion", hi="30 billion", q=q[2]), docs=[_doc(MORE)])


def test_资本开支与费用金额折成占营收_税率直接比():
    d = _more()
    assert [x["metric"] for x in d["items"]] == ["资本开支", "有效税率", "经营费用"], d["rejected"]
    cx, tax, op = DI.compare(d, MORE_BASE, {})
    assert (cx["metric"], cx["low"], cx["high"], cx["need_reason"]) == ("资本开支率", pytest.approx(.12), pytest.approx(.14), True)
    assert tax["need_reason"] and tax["gap"] == pytest.approx(.05)
    assert op["metric"] == "经营费用率" and op["status"] == DI.CLOSE


def test_没有这几条路径时只并排_不出错():
    rows = DI.compare(_more(), {k: MORE_BASE[k] for k in ("years", "growth", "gm", "revenue")}, {})
    assert {r["status"] for r in rows} == {DI.NOT_COMPARABLE}


def test_改了对应的一项才算处理过():
    d = _more(); cx = DI.compare(d, MORE_BASE, {})[0]
    assert not DI.touched(cx, d, MORE_BASE, {**MORE_BASE, "tax": [.19, .2]})
    assert DI.touched(cx, d, MORE_BASE, {**MORE_BASE, "capex": [.12, .1]})


def test_五项里没有指引的写没找到():
    assert DI.not_found(_more()) == ["营收", "毛利率"]
    assert "没找到公司指引的：营收、毛利率" in "\n".join(DI.lines(_more()))
    assert DI.not_found({"status": "failed", "items": []}) == []
