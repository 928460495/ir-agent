"""第二批代码审查的修复（2026-12-22）：两仓共用部分。不联网。"""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal as D

import pytest

from ir_agent import corpus, dcf, full, research
from ir_agent.sources import annual_pdf, annual_segments, em_mainop, shares_cn, taxonomy
from tests.test_fetch_recover import FIX, ROW, _Resp
from tests.test_full_segments import AS_OF as SEG_AS, _run


def test_年报读取失败时分部结果不存_恢复后重取(monkeypatch, tmp_path):
    payload = json.loads((FIX / "em_mainop_600519.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(em_mainop.requests, "get", lambda *a, **k: _Resp(payload))
    monkeypatch.setattr(annual_segments, "pages_of",
                        lambda data: (FIX / "annual_seg_600519.txt").read_text(encoding="utf-8").split("\f"))

    def down(url, cache_dir=None):
        raise annual_pdf.ExtractionFailed("不是 PDF")
    monkeypatch.setattr(annual_pdf, "_download", down)
    r1 = _run(tmp_path)
    full._load_segments("600519", r1, SEG_AS)
    assert not list(tmp_path.rglob("segments_*")) and any("年报分部表读取失败" in w and "⚠" in w for w in r1.warnings)
    monkeypatch.setattr(annual_pdf, "_download", lambda url, cache_dir=None: b"%PDF")
    r2 = _run(tmp_path)
    full._load_segments("600519", r2, SEG_AS)
    assert list(tmp_path.rglob("segments_*")) and any(k.startswith("vol_") for k, _ in r2.ledger._facts)


class _C:
    docs = [1]


@pytest.mark.parametrize("docs,partial", [([1], True), ([], False)])
def test_外部资料只缺一小块时不写成未生成(monkeypatch, docs, partial):
    cp = _C()
    cp.docs = docs
    monkeypatch.setattr(corpus, "gather", lambda **k: (cp, None, ["⚠ 2 篇研报的正文取不到，未入资料库"]))
    monkeypatch.setattr(full, "_external_md", lambda *a, **k: "x")

    class R:
        peer_set = None
    why = full._load_external("600519", R(), date(2026, 12, 21))[2]
    assert ("未生成" in research._format_skipped(why)) is not partial and "正文取不到" in why


def test_面值只能靠今天的股本推断时要明说():
    n, why = shares_cn.settle(D(12), None, D(60))
    assert n == 60 and "推断" in why and "面值" in why and "最近一期股本取" not in why
    n, why = shares_cn.settle(D(12), D("54.95"), D(60))
    assert "推断" in why
    assert shares_cn.settle(D(12), D(120), D(130)) == (D(120), "")          # 东财能对上倍数，不用提醒


def test_分类表没给总页数就报错(monkeypatch):
    monkeypatch.setattr(taxonomy, "_fetch_page", lambda p: ([ROW], 0))
    with pytest.raises(taxonomy.TaxonomyUnavailable):
        taxonomy.fetch_all()


def test_估值校准收到账本推出的股本(monkeypatch):
    """删掉 `kw["shares"] = sh` 这一行，本测试必须失败。"""
    import inspect
    src = inspect.getsource(dcf)
    seen = {}

    class D_:
        DataError = ValueError
        validate_code = staticmethod(lambda c: c)

    class C_:
        @staticmethod
        def calibrate(code, years, **kw):
            seen.update(kw)
            return {"meta": {}}
    monkeypatch.setattr(dcf, "ledger_shares", lambda led, d: 12.0)
    monkeypatch.setattr(dcf, "ledger_rate", lambda *a, **k: None)
    assert "ledger_shares(ledger, as_of)" in src
    dcf._calibrate(D_, C_, "600519", date(2025, 6, 30), None, 5)
    assert seen["shares"] == 12.0
    seen.clear()
    dcf._calibrate(D_, C_, "600519", date.today(), None, 5)
    assert "shares" not in seen
