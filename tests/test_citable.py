"""可引用清单的统一字段与引用区（`ir_agent/citable.py`）。"""

import json
from dataclasses import replace
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from ir_agent import analyst, basis, citable, full, numcheck, qual_review, readable
from ir_agent.analyst import FactCatalog
from ir_agent.audit import audit
from ir_agent.citable import Cite, Kind
from ir_agent.citation import UnresolvedReferenceError, render, resolves
from ir_agent.ledger import Fact, FactLedger, LookAheadError, Method

AS_OF = date(2026, 12, 24)
ROW = Cite(key="cite.server_shipments", period="2025", value=Decimal("1420"), unit="万台", label="全球服务器出货量",
           kind=Kind.EXTERNAL, entity="全球服务器行业", basis="整机出货", source="某机构《服务器季报》",
           source_id="corpus_doc_x", disclosed=date(2026, 2, 10), locator="https://example.com/a",
           quote="2025 年全球服务器出货量为 1,420 万台", data_date=date(2026, 2, 10), verified=True)


def _ledger(*rows: Cite) -> FactLedger:
    led = FactLedger()
    for per, v in (("2025FY", "100"), ("2024FY", "80")):
        led.put(Fact(key="revenue", value=Decimal(v), unit="元", period=per, as_of=date(2026, 3, 1),
                     source_id="em_g_income_x", method=Method.REPORTED, currency="CNY", basis="total"))
    for c in rows:
        citable.cites(led).add(c)
    return led


def _cat(led, as_of=AS_OF):
    return FactCatalog.from_ledger(led, period="2025FY", as_of=as_of)


def test_没有引用区的数字时清单逐字不变():
    cat = _cat(_ledger())
    assert cat.render_for_prompt() == f"  {'营业收入':<4}  {'100.00 元':>14}   写作 [[revenue@2025FY]]"


def test_账本事实也填统一字段():
    e = _cat(_ledger()).entries[0]
    assert (e.id, e.kind, e.entity, e.basis, e.currency) == ("revenue@2025FY", "公司披露", "本公司", "全口径", "CNY")
    assert (e.source, e.source_id, e.disclosed, e.note) == ("东方财富财报", "em_g_income_x", date(2026, 3, 1), "")


def test_外部数字进清单并带出处与原文():
    cat = _cat(_ledger(ROW))
    e = cat.entries[-1]
    assert e.token == "[[cite.server_shipments@2025]]" and e.kind == "外部引用" and e.verified is True
    line = cat.render_for_prompt().split("\n")[-1]
    for part in ("1420 万台", "全球服务器行业", "口径：整机出货", "某机构《服务器季报》", "资料日期 2026-02-10", ROW.quote):
        assert part in line
    # 账本那一行不因多了外部数字而改变
    assert cat.render_for_prompt().split("\n")[0] == _cat(_ledger()).render_for_prompt()


def test_正文能引用并渲染():
    led = _ledger(ROW)
    text, notes = render("出货量为 [[cite.server_shipments@2025]]。", led, AS_OF)
    assert text == "出货量为 1420 万台。"
    assert notes[0].label == "全球服务器出货量" and "某机构《服务器季报》" in notes[0].origin
    assert analyst._violations("出货量为 [[cite.server_shipments@2025]]。", _cat(led)) == []
    assert resolves("[[cite.server_shipments@2025]]", led, AS_OF)


def test_编造的引用仍被拦下():
    led = _ledger(ROW)
    with pytest.raises(UnresolvedReferenceError):
        render("[[cite.nothing@2025]]", led, AS_OF)
    assert any("伪造" in v for v in analyst._violations("[[cite.nothing@2025]]", _cat(led)))


def test_分析时点之后披露的取不到():
    led, early = _ledger(ROW), date(2026, 1, 1)
    assert not [e for e in _cat(led, early).entries if e.key == ROW.key]
    with pytest.raises(LookAheadError):
        render(ROW.token, led, early)


@pytest.mark.parametrize("verified", [None, False])
def test_原文没核对过的不能引用(verified):
    led = _ledger(replace(ROW, verified=verified))
    assert not [e for e in _cat(led).entries if e.key == ROW.key]
    assert not resolves(ROW.token, led, AS_OF)


def test_估值代码看不见引用区():
    led = _ledger(ROW)
    with pytest.raises(KeyError):
        led.get(ROW.key, ROW.period, as_of=AS_OF)
    with pytest.raises(KeyError):
        led.pin(AS_OF).get(ROW.key, ROW.period)
    assert all(not k.startswith(citable.PREFIX) for k, _ in led._facts)
    assert len(led) == len(_ledger())


def test_核对文字的各处都认引用区():
    led = _ledger(ROW)
    assert numcheck.ref_values(ROW.token, led, AS_OF) == {ROW.token: Decimal("1420")}
    assert "1420" in qual_review.ledger_values(ROW.token, led, AS_OF)
    assert qual_review._fmt_refs(ROW.token, led, AS_OF) == ["1420 万台"]
    assert readable.render_inline(ROW.token, led, AS_OF) == "1420 万台"
    body, notes = readable.render_readable(ROW.token, led, AS_OF)
    assert body == "1420 万台[^1]" and "全球服务器出货量" in notes["1"] and "引用原文" in notes["1"]
    assert basis.validate([basis.Basis.fact(ROW.token)], led, "", AS_OF) == []


def test_报告附录写出外部数字的出处():
    class Store:
        def load(self, sid):
            return {}
    res = audit(f"出货量为 {ROW.token}。", _ledger(ROW), Store(), AS_OF)
    text = res.with_sources()
    assert res.ok and "- 全球服务器出货量（2025）：某机构《服务器季报》" in text
    back = full._audit_from_md(text, Store())
    assert [n.key for n in back.footnotes] == [ROW.key] and back.rendered == "出货量为 1420 万台。"


@pytest.mark.parametrize("bad", [
    {"key": "revenue"}, {"key": "cite.a b"}, {"period": "2025年"}, {"value": Decimal("NaN")}, {"quote": ""},
    {"source": ""}, {"basis": " "}, {"kind": Kind.COMPUTED, "formula": ""}])
def test_缺字段或写法不对不收(bad):
    with pytest.raises(ValueError):
        replace(ROW, **bad)


def test_同一编号不能换成另一个数():
    led = _ledger(ROW)
    citable.cites(led).add(ROW)
    with pytest.raises(ValueError):
        citable.cites(led).add(replace(ROW, value=Decimal("1500")))
    assert len(citable.cites(led)) == 1


def test_存盘再读回一致_坏的一条不影响其余(tmp_path):
    calc = Cite(key="cite.seg.覆铜板.share", period="2020FY", value=Decimal("0.71"), unit="ratio", label="覆铜板收入占比",
                kind=Kind.COMPUTED, entity="本公司", basis="主营业务收入", source="账本计算", source_id="calc_seg",
                disclosed=date(2021, 3, 1), formula="覆铜板收入 / 营业收入", derived_from=("a@2020FY", "b@2020FY"),
                changes=("2020 年起业务重新划分",))
    path = citable.save(_ledger(ROW, calc), tmp_path)
    led = FactLedger()
    assert citable.load(led, tmp_path) == [] and list(citable.cites(led)) == [calc, ROW]
    rows = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps([{"key": "x"}, *rows], ensure_ascii=False), encoding="utf-8")
    led = FactLedger()
    assert len(citable.load(led, tmp_path)) == 1 and len(citable.cites(led)) == 2
    path.write_text("不是 JSON", encoding="utf-8")
    assert "读不回" in citable.load(FactLedger(), tmp_path)[0]


def test_后续阶段随资料一起读回(tmp_path):
    citable.save(_ledger(ROW), tmp_path)
    r = SimpleNamespace(ledger=FactLedger(), corpus=None, as_of=AS_OF, code="600183")
    full._restore_openweb(r, tmp_path)
    assert resolves(ROW.token, r.ledger, AS_OF)


@pytest.mark.parametrize("key,sid,method,kind", [
    ("revenue", "sec_companyfacts_x", Method.REPORTED, Kind.DISCLOSED),
    ("consensus.eps", "eastmoney_report_x", Method.ESTIMATED, Kind.FORECAST),
    ("macro.pmi", "em_macro_x", Method.REPORTED, Kind.EXTERNAL),
    ("last_price", "sina_us_daily_x", Method.REPORTED, Kind.EXTERNAL),
    ("roe", "calc_roe", Method.COMPUTED, Kind.COMPUTED)])
def test_账本事实的类别(key, sid, method, kind):
    f = Fact(key=key, value=Decimal(1), unit="x", period="2025FY", as_of=AS_OF, source_id=sid, method=method,
             confidence=0.5 if method is Method.ESTIMATED else 1.0)
    assert citable.ledger_kind(f) is kind


def test_写作输入文件带上引用区(tmp_path):
    from ir_agent import write_inputs as W
    from ir_agent.attribution import Evidence
    r = SimpleNamespace(code="600183", period="2025FY", as_of=AS_OF, ledger=_ledger(ROW), quotes=None, store=None)
    r.anchor_y1 = (Decimal("0.0814"), Decimal("0.6267"))
    W.save(tmp_path, r, W.Texts(brief="简报", valuation="估值"), Evidence(corpus=None), None)
    assert W.load(tmp_path).anchor_y1 == r.anchor_y1
    back = W.load(tmp_path)
    assert list(citable.cites(back.ledger)) == [ROW]
    assert _cat(back.ledger).render_for_prompt() == _cat(r.ledger).render_for_prompt()
