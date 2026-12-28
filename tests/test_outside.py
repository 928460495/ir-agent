"""外部数字（outside）：模型只挑，数值由代码从原文取；核不过的不收。模型是假的。"""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace

import pytest

from ir_agent import analyst, citable, compose as C, full, outside as O, parallel
from ir_agent.analyst import FactCatalog
from ir_agent.citable import Cite, Kind
from ir_agent.clients.claude_cli import ClaudeCliError
from ir_agent.ledger import FactLedger
from ir_agent.sources.external import Corpus, Document, Tier
from ir_agent.sources.snapshot import SnapshotStore

AS_OF = date(2026, 12, 16)
CN = "10\n月份，家用空调出厂量\n304.5\n万台，同比下降\n7.7%\n。行业规模达1.2万亿元，2025年为1.1万亿元。预计2027年增长3%。"
EN = ("Third Quarter 2026 results. Net revenues grew 7% to $12.5 billion. The company expects organic revenue growth of 5% to 6% "
      "in 2027. Unit volume was 38.5 million cases.")


def _doc(text, tier=Tier.OFFICIAL, i="aaaaaa01", published=date(2026, 11, 16), **kw):
    kw = {"title": "2026年10月数据", "module": "value_chain", **kw}
    return Document(doc_id=f"ow_{i}", url=f"https://x/{i}", publisher="某协会", tier=tier, published=published,
                    retrieved=AS_OF, text=text, **kw)


def _row(doc="D:1", **kw):
    return {"doc": doc, "quote": "家用空调出厂量304.5万台，同比下降7.7%", "number": "304.5", "unit": "万台", "noun": "",
            "label": "中国家用空调出厂量", "entity": "中国家用空调行业", "basis": "工厂出货", "period": "2026-10", **kw}


def _cite(row, d):
    return O.to_cite(row, {"D:1": d}, AS_OF, lambda _d: "corpus_doc_1")


def test_取数由代码从原文取():
    c = _cite(_row(), _doc(CN))
    assert (c.value, c.unit, c.kind, c.verified) == (D("304.5"), "万台", Kind.EXTERNAL, True)
    assert "某协会" in c.source and c.locator.startswith("https://") and c.disclosed == date(2026, 11, 16)


def test_下降写成负数_金额换成账本的单位():
    assert _cite(_row(number="7.7", unit="%", label="出厂量同比增速"), _doc(CN)).value == D("-7.7")
    c = _cite(_row(quote="行业规模达1.2万亿元，2025年为1.1万亿元", number="1.1", unit="万亿元", period="2025"), _doc(CN))
    assert (c.value, c.unit, c.currency) == (D("1.1E+12"), "元", "CNY")


@pytest.mark.parametrize("text, want", [("增速 -5.1%", "-5.1"), ("降幅收窄——5.1%", "5.1"), ("增速降至5.1%", "5.1"),
                                        ("价格下降约5.1%", "-5.1"), ("volume declined 5.1%", "-5.1"), ("volume grew 5.1%", "5.1")])
def test_正负号(text, want):
    t = f"2026年10月，某个行业的{text}。"
    assert _cite(_row(quote=t, number="5.1", unit="%"), _doc(t)).value == D(want)


def test_英文资料():
    d = _doc(EN, Tier.COMPANY, title="Q3 2026 Results")
    c = _cite(_row(quote="Net revenues grew 7% to $12.5 billion.", number="12.5", unit="billion", period="2026Q3"), d)
    assert (c.value, c.unit, c.kind) == (D("12.5") * 10 ** 9, "美元", Kind.DISCLOSED)
    vol = _row(quote="Unit volume was 38.5 million cases.", number="38.5", unit="million", noun="箱", period="2026Q3")
    c = _cite(vol, d)
    assert (c.value, c.unit) == (D("3850"), "万箱")
    with pytest.raises(O.Rejected, match="什么单位"):
        _cite({**vol, "noun": ""}, d)


def test_公司指引是预测_区间分两条():
    d = _doc(EN, Tier.COMPANY, title="Q3 2026 Results")
    g = _row(quote="The company expects organic revenue growth of 5% to 6% in 2027.", unit="%", period="2027")
    for n, end in (("5", "下限"), ("6", "上限")):
        c = _cite({**g, "number": n, "label": f"有机收入增速指引{end}"}, d)
        assert (c.value, c.kind) == (D(n), Kind.FORECAST)
        with pytest.raises(O.Rejected, match="区间"):
            _cite({**g, "number": n, "label": "有机收入增速指引"}, d)


@pytest.mark.parametrize("row, why", [
    ({"doc": "D:9"}, "没有编号"), ({"quote": "家用空调出厂量305.5万台"}, "找不到"), ({"number": "305"}, "原句里没有"),
    ({"number": "04.5"}, "原句里没有"), ({"unit": "万辆"}, "原句里没有"), ({"period": "2024-10"}, "2024 年"),
    ({"period": "2026-08"}, "8 月"), ({"period": "去年"}, "写法不对"), ({"period": "2026-13"}, "不存在"), ({"basis": ""}, "缺"),
    ({"number": None}, "写法不对")])
def test_核不过的不收(row, why):
    with pytest.raises(O.Rejected, match=why):
        _cite(_row(**row), _doc(CN))


def test_媒体的事实注明转述_媒体的预测不收():
    assert "媒体转述" in _cite(_row(), _doc(CN, Tier.MEDIA)).basis
    f = _row(quote="预计2027年增长3%。", number="3", unit="%", period="2027")
    with pytest.raises(O.Rejected, match="预测不收"):
        _cite(f, _doc(CN, Tier.MEDIA))
    assert _cite(f, _doc(CN)).kind is Kind.FORECAST


def test_摘句只留带数字的():
    t = O.excerpt("没有数字的一句。销量\n304.5\n万台。又一句空话。增长 3%。")
    assert "没有数字" not in t and "304.5 万台" in t and "…… 增长 3%" in t


def test_不看分析时点之后和宏观资料():
    docs = [_doc(CN), _doc(CN, i="bbbbbb02", published=date(2027, 1, 1)), 
            _doc(CN, i="dddddd04", module="macro")]
    c = Corpus(as_of=AS_OF, docs=docs)
    assert [d.doc_id for g in O.batches(c, AS_OF) for _, d, _ in g] == ["ow_aaaaaa01"]
    assert O.batches(None, AS_OF) == []


# ── 整个过程 ──
def _run(tmp_path, answer, led=None):
    r = SimpleNamespace(ledger=FactLedger() if led is None else led, as_of=AS_OF, store=SnapshotStore(tmp_path / "snap"),
                        corpus=Corpus(as_of=AS_OF, docs=[_doc(CN)]))
    calls = []

    def client(p):
        calls.append(p)
        if isinstance(answer, Exception):
            raise answer
        return answer
    return r, O.collect(r, client, code="600519", model="m", store=parallel.Store(tmp_path / "s.json")), calls


def _answer(*rows):
    return "好的\n" + json.dumps({"rows": list(rows)}, ensure_ascii=False)


REF = "D:aaaaaa"


def test_放进引用区_进清单_重跑同一编号不再调用(tmp_path):
    ans = _answer(_row(REF), _row(REF), _row(REF, number="999"))
    r, got, calls = _run(tmp_path, ans)
    assert len(got.kept) == 1 and len(got.dropped) == 1 and len(calls) == 1
    assert "1 条核对过原文" in got.note() and "1 条核不过" in got.note()
    cat = FactCatalog.from_ledger(r.ledger, period="2025FY", as_of=AS_OF)
    assert "[[cite.ext.01@2026-10]]" in cat.render_for_prompt() and "媒体转述" not in cat.render_for_prompt()
    assert not analyst._violations("出厂量 [[cite.ext.01@2026-10]]。", cat)
    assert r.store.load(got.kept[0].source_id).payload["title"] == "2026年10月数据"
    r2, again, calls = _run(tmp_path, ans)
    assert calls == [] and again.kept == got.kept


def test_只换掉上次挑的_别的引用不动(tmp_path):
    led = FactLedger()
    keep = Cite(key="cite.seg", period="2020FY", value=D(1), unit="元", label="分部收入", kind=Kind.DISCLOSED, entity="本公司",
                basis="合并", source="年报", source_id="s", disclosed=date(2021, 3, 1))
    citable.cites(led).add(keep)
    citable.cites(led).add(Cite(**{**keep.__dict__, "key": "cite.ext.01"}))
    r, got, _ = _run(tmp_path, _answer(), led)
    assert list(citable.cites(r.ledger)) == [keep] and "没有挑出" in got.note()


def test_读不出回答就跳过_额度用完就中止(tmp_path):
    _, got, calls = _run(tmp_path, "我看完了")
    assert got.kept == [] and len(calls) == O.ATTEMPTS and "核不过" in got.note()
    with pytest.raises(ClaudeCliError):
        _run(tmp_path, ClaudeCliError("额度用完"))


def test_写研报时先挑数_旧写法不带(monkeypatch, tmp_path):
    from tests.test_compose import Model, _wire
    m = Model(other=_answer(_row(REF)))
    _wire(monkeypatch, m)
    monkeypatch.setattr(analyst.FactCatalog, "from_ledger", REAL_FROM_LEDGER)
    from tests.test_compose import _cat
    r = SimpleNamespace(ledger=_cat().ledger, period="2025FY", as_of=AS_OF, store=SnapshotStore(tmp_path / "snap"),
                        corpus=Corpus(as_of=AS_OF, docs=[_doc(CN)]))

    def go():
        notes = []
        body, *_ = full._write_full_report("600519", r, "简报", None, SimpleNamespace(
            summary=lambda: "每股价值 [[valuation.value_per_share@2025FY]]"), out=tmp_path, ck_notes=notes)
        return body, notes
    monkeypatch.setenv(C.ENV, C.CHAPTERS)
    body, notes = go()
    assert body and any(n.startswith("外部数字：1 条") for n in notes)
    assert "cite.ext.01" in m.of("thesis")[0] and "cite.ext.01" in (tmp_path / citable.CITES_JSON).read_text(encoding="utf-8")
    monkeypatch.setenv(C.ENV, C.SINGLE)
    go()
    assert not len(citable.cites(r.ledger)) and (tmp_path / citable.CITES_JSON).read_text(encoding="utf-8") == "[]"


REAL_FROM_LEDGER = analyst.FactCatalog.from_ledger
