"""集中度接入：取数、落盘、各阶段读回、进战略与产业链的材料；取不到不停。"""
import json
from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace

import pytest

from ir_agent import full, strategy, value_chain as VC
from ir_agent.analyst import catalog_label
from ir_agent.ledger import Fact, FactLedger, Method
from ir_agent.sources import annual_pdf, annual_segments
from ir_agent.sources.snapshot import SnapshotStore
from tests.test_concentration import SSE

AS_OF = date(2026, 5, 1)


def _r(tmp_path, code="600519", period="2025FY"):
    led = FactLedger()
    led.put(Fact("revenue", D("1"), "元", "2025FY", date(2026, 4, 17), "s", Method.REPORTED))
    return SimpleNamespace(code=code, period=period, ledger=led, store=SnapshotStore(tmp_path / "snap"), warnings=[],
                           annual_url="http://static.cninfo.com.cn/finalpage/2026-04-17/1225114741.PDF")


@pytest.fixture
def pdf(monkeypatch):
    n = {"n": 0, "text": SSE, "fail": False}

    def download(url, cache_dir=None):
        n["n"] += 1
        if n["fail"]:
            raise OSError("断网")
        return b"%PDF"
    monkeypatch.setattr(annual_pdf, "_download", download)
    monkeypatch.setattr(annual_segments, "pages_of", lambda data: [n["text"]])
    return n


def test_A股_入账可溯源_材料里是占位符(tmp_path, pdf):
    r = _r(tmp_path)
    md, pr, err = full._load_concentration("600519", r, AS_OF)
    f = r.ledger.get("conc.customer.top5", "2025FY", AS_OF)
    assert err == "" and f.value == D("0.1010") and f.as_of == date(2026, 4, 17)
    r.store.load(f.source_id)
    assert md == pr == r.concentration and "[[conc.customer.top5@2025FY]]" in md
    assert catalog_label("conc.customer.top5").startswith("前五名客户占比")


def test_第二次读回_不再读年报_结果相同(tmp_path, pdf):
    a, b = _r(tmp_path), _r(tmp_path)
    x, y = full._load_concentration("600519", a, AS_OF), full._load_concentration("600519", b, AS_OF)
    assert x == y and pdf["n"] == 1
    assert a.ledger.get("conc.supplier.top5", "2025FY", AS_OF) == b.ledger.get("conc.supplier.top5", "2025FY", AS_OF)


def test_年报读不到_不停_写明没有取到_下次再取(tmp_path, pdf):
    pdf["fail"] = True
    r = _r(tmp_path)
    md, _, err = full._load_concentration("600519", r, AS_OF)
    assert "没有取到" in md and "集中度" in err
    pdf["fail"] = False
    assert "[[conc.customer.top5@2025FY]]" in full._load_concentration("600519", _r(tmp_path), AS_OF)[0]


def test_年报里没有这两句_写明没有取到(tmp_path, pdf):
    pdf["text"] = "没有相关披露"
    md, _, err = full._load_concentration("600519", _r(tmp_path), AS_OF)
    assert "不能据此说客户分散" in md and err == ""


def test_非年报期不取(tmp_path, pdf):
    assert full._load_concentration("600519", _r(tmp_path, period="2025Q3"), AS_OF) == ("", "", "") and pdf["n"] == 0


def test_战略与产业链的材料都带上_没有时不多写():
    led = FactLedger()
    for text in (strategy.for_prompt(led, "2025FY", AS_OF, None, concentration="集中度材料"),
                 VC.for_prompt(None, led, "2025FY", AS_OF, concentration="集中度材料")):
        assert "集中度材料" in text
    assert "集中度" not in strategy.for_prompt(led, "2025FY", AS_OF, None) + VC.for_prompt(None, led, "2025FY", AS_OF)


def test_写作要求_引用或直说没有():
    for m in (strategy, VC):
        assert "集中度" in m.PROMPT and "没有取到" in m.PROMPT


@pytest.mark.parametrize("mod,label", [(strategy, "assess"), (VC, "analyse")])
def test_full把集中度交给写作者(monkeypatch, mod, label):
    seen = {}

    def fake(*a, **k):
        seen.update(k)
        raise RuntimeError("到此为止")
    monkeypatch.setattr(mod, label, fake)
    monkeypatch.setattr(full, "_load_sections", lambda r: (SimpleNamespace(sections={}, missing=[]), ""))
    r = SimpleNamespace(code="600519", corpus=None, ledger=FactLedger(), period="2025FY", concentration="材料",
                        sections=SimpleNamespace(sections={}, missing=[]), annual_url="")
    with pytest.raises(RuntimeError):
        (full._load_strategy if mod is strategy else full._load_value_chain)(r, AS_OF, None)
    assert seen["concentration"] == "材料"
