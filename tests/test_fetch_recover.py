"""存档类取数：先故障、后恢复，恢复后必须重取；出错不得落成定论（spec 2026-12-22-batch2 §3.2、§3.3）。不联网。"""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace

import pytest

from ir_agent import beta, full, relval_data
from ir_agent.sources import annual_pdf, annual_segments, em_mainop, macro, taxonomy
from ir_agent.sources import eastmoney as em
from ir_agent.sources import fetch_status as S
from ir_agent.sources.snapshot import SnapshotStore
from tests.test_full_segments import AS_OF as SEG_AS, _run

FIX = Path(__file__).parent / "fixtures"
NONE = {"success": False, "code": 9201, "message": "返回数据为空", "result": None}
BAD = {"success": False, "code": 9501, "message": "报表配置不存在", "result": None}


@pytest.fixture(autouse=True)
def _nosleep(monkeypatch):
    from ir_agent.sources import retry
    monkeypatch.setattr(retry.time, "sleep", lambda s: None)
    monkeypatch.setattr(em.time, "sleep", lambda s: None)


class _Resp:
    text, content, status_code = "x", b"x", 200

    def __init__(self, p):
        self.p = p

    def raise_for_status(self):
        pass

    def json(self):
        return self.p


def _session(payload):
    return SimpleNamespace(get=lambda *a, **k: _Resp(payload))


# ── 财报与公司类型 ──
def test_财报接口报错时抛出_不当成空报表():
    with pytest.raises(S.SourceError):
        em.fetch_statements_em("600519", session=_session(BAD), company_type=em.CompanyType.GENERAL)
    assert em.fetch_statements_em("600519", session=_session(NONE), company_type=em.CompanyType.GENERAL)[0] == []


def test_判断公司类型时出错要抛_不当成通用企业(monkeypatch):
    em._TYPE_CACHE.pop("600036", None)
    with pytest.raises(S.SourceError):
        em.detect_company_type("600036", "SH", _session(BAD))
    assert em.detect_company_type("600036", "SH", _session(NONE)) is em.CompanyType.GENERAL
    assert "600036" not in em._TYPE_CACHE


def test_主营构成接口报错时抛出_不落快照(monkeypatch, tmp_path):
    monkeypatch.setattr(em_mainop.requests, "get", lambda *a, **k: _Resp(BAD))
    with pytest.raises(S.SourceError):
        em_mainop.fetch("600519", SnapshotStore(tmp_path))
    assert not list(tmp_path.rglob("em_mainop*"))


# ── 五处存档 ──
def test_扩样本空报表不存_下次重取(monkeypatch, tmp_path):
    from tests.test_relval_regression_v2 import AS_OF, _quotes, _r, _tax, facts_years
    _quotes(monkeypatch)
    r = _r()
    tgt, sample, *_ = relval_data.gather(r, AS_OF, tmp_path)
    _, notes, _ = relval_data.expand_sample(r, AS_OF, tmp_path, tgt, sample, taxonomy=_tax(), fetch=lambda c: [])
    assert any("没有财报" in n for n in notes)
    asked = []

    def good(c):
        asked.append(c)
        return list(facts_years().values())
    assert relval_data.expand_sample(r, AS_OF, tmp_path, tgt, sample, taxonomy=_tax(), fetch=good)[0] and asked


def test_分部收入东财出错时不存只含年报的结果(monkeypatch, tmp_path):
    payload = json.loads((FIX / "em_mainop_600519.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(annual_pdf, "_download", lambda url, cache_dir=None: b"%PDF")
    monkeypatch.setattr(annual_segments, "pages_of",
                        lambda data: (FIX / "annual_seg_600519.txt").read_text(encoding="utf-8").split("\f"))
    monkeypatch.setattr(em_mainop.requests, "get", lambda *a, **k: _Resp(BAD))
    r1 = _run(tmp_path)
    full._load_segments("600519", r1, SEG_AS)
    assert any("取数失败" in w for w in r1.warnings) and not list(tmp_path.rglob("segments_*"))
    monkeypatch.setattr(em_mainop.requests, "get", lambda *a, **k: _Resp(payload))
    r2 = _run(tmp_path)
    full._load_segments("600519", r2, SEG_AS)
    assert r2.ledger.get("seg_rev.industry.酒类", "2025FY", SEG_AS).source_id.startswith("em_mainop")
    assert list(tmp_path.rglob("segments_*"))


def test_年报不是PDF就报错不存_坏的旧缓存删掉重取(monkeypatch, tmp_path):
    url, f = "http://x/1.PDF", tmp_path / "1.PDF"
    monkeypatch.setattr(annual_pdf, "_get", lambda u: b"<html>busy</html>")
    with pytest.raises(annual_pdf.ExtractionFailed):
        annual_pdf._download(url, tmp_path)
    assert not f.exists()
    f.write_bytes(b"<html>old</html>")
    monkeypatch.setattr(annual_pdf, "_get", lambda u: b"%PDF-1.7 ok")
    assert annual_pdf._download(url, tmp_path) == b"%PDF-1.7 ok" == f.read_bytes()


ROW = {"SECURITY_CODE": "600519", "SECURITY_NAME_ABBR": "茅台", "BOARD_NAME_LEVEL": "食品饮料-白酒Ⅱ-白酒Ⅲ"}


@pytest.mark.parametrize("second,declared", [(([], 3), 3), (([ROW], 200), 200)])
def test_分类表页数不全就报错(monkeypatch, second, declared):
    monkeypatch.setattr(taxonomy, "_fetch_page", lambda p: ([ROW], declared) if p == 1 else second)
    with pytest.raises(taxonomy.TaxonomyUnavailable):
        taxonomy.fetch_all()


def test_一次运行分类表只取一次(monkeypatch):
    n = []
    monkeypatch.setattr(taxonomy, "fetch_all", lambda: n.append(1) or [taxonomy.Entry("600519", "贵州茅台", ROW["BOARD_NAME_LEVEL"])])
    assert full._company_name("600519") == "贵州茅台" and full._peer_names("600519") == ("贵州茅台",)
    assert full._industry_path("600519") == ROW["BOARD_NAME_LEVEL"] and len(n) == 1


# ── 宏观 ──
def _macro(monkeypatch, bad):
    def get(url, params=None, **k):
        rep = params["reportName"]
        if any(b in rep for b in bad):
            return _Resp(BAD)
        return _Resp({"code": 0, "result": {"data": [{"TIME": "2026年07月份", "REPORT_DATE": "2026-07-01", "NATIONAL_SAME": 0.5,
                                                      "BASE_SAME": 3.5, "MAKE_INDEX": 50.1, "NMAKE_INDEX": 50.2,
                                                      "CURRENCY_SAME": 5, "BASIC_CURRENCY_SAME": 8}]}})
    monkeypatch.setattr(macro.requests, "get", get)


def test_宏观各指标分开取_缺哪个写哪个(monkeypatch):
    _macro(monkeypatch, ("GDP", "PPI"))
    facts, notes = macro.fetch_macro()
    assert "macro.cpi_yoy" in {f.key for f in facts} and "macro.ppi_yoy" not in {f.key for f in facts}
    assert len(notes) == 2 and notes[0].startswith("GDP") and notes[1].startswith("PPI")


def test_宏观缺项写进清单_且不写成未生成(monkeypatch):
    from ir_agent import research
    from ir_agent.ledger import FactLedger
    _macro(monkeypatch, ("GDP", "PPI"))
    human, _, err = full._load_macro(SimpleNamespace(code="600519", ledger=FactLedger(), store=None), date(2026, 12, 1))
    assert "CPI" in human and "PPI" in err and "GDP" in err
    assert "未生成" not in research._mark(err)


# ── β ──
def _bars(n):
    return {f"{2020 + i // 336}-{i % 336 // 28 + 1:02d}-{i % 28 + 1:02d}": D(100 + i) for i in range(n)}


def test_行情只回一两根时试下一个来源(monkeypatch):
    monkeypatch.setattr(beta, "_BENCH_CACHE", {})
    monkeypatch.setattr(beta, "_tencent", lambda c, w: _bars(2))
    monkeypatch.setattr(beta, "_eastmoney", lambda c, b, e: _bars(200))
    assert len(beta._closes("600519", date(2026, 12, 1), 2)) == 200


def test_两个来源都少时给较长的_由上层说明观测不足(monkeypatch):
    monkeypatch.setattr(beta, "_BENCH_CACHE", {})
    monkeypatch.setattr(beta, "_tencent", lambda c, w: _bars(20))
    monkeypatch.setattr(beta, "_eastmoney", lambda c, b, e: _bars(2))
    assert len(beta._closes("600519", date(2026, 12, 1), 2)) == 20
    beta._closes(beta.BENCHMARK, date(2026, 12, 1), 2)
    assert beta._BENCH_CACHE == {}                              # 残缺的基准不留到下一家
