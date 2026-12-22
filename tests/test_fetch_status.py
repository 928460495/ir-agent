"""取数状态：取到 / 确实没有 / 出错（spec 2026-12-22-batch2）。白名单 —— 只有明确长成「确实没有」的才算没有。不联网。"""
from __future__ import annotations

import io
import json
import re
import urllib.error
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from ir_agent import corpus as C
from ir_agent import full, relval_data
from ir_agent.ledger import FactLedger
from ir_agent.sources import fetch_status as S
from ir_agent.sources import reports as R

AS = date(2026, 12, 21)
FX = json.loads((Path(__file__).parent / "fixtures" / "em_reports_cn.json").read_text(encoding="utf-8"))
NONE = json.dumps({"hits": 0, "size": 0, "data": [], "TotalPage": 0})


def _http(code):
    return urllib.error.HTTPError("https://x", code, "x", {}, io.BytesIO(b""))


@pytest.fixture(autouse=True)
def _nosleep(monkeypatch):
    from ir_agent.sources import retry
    monkeypatch.setattr(retry.time, "sleep", lambda s: None)


def _serve(monkeypatch, body, calls=None):
    """`body`：网址 → 文本 / 异常。"""
    def get(url, timeout=30):
        if calls is not None:
            calls.append(url)
        b = body(url) if callable(body) else body
        if isinstance(b, Exception):
            raise b
        return b
    monkeypatch.setattr(R, "_get", get)


# ── 判定 ──
@pytest.mark.parametrize("body,kind", [
    (_http(403), "blocked"), (_http(429), "blocked"), ("<html>验证</html>", "blocked"), ("", "blocked"),
    (_http(500), "error"), (_http(404), "error"), (TimeoutError("x"), "error"), (urllib.error.URLError(OSError("断网")), "error"),
    (json.dumps({"hits": 3, "data": []}), "error"), (json.dumps({"hits": 0}), "error"), (json.dumps({"data": []}), "error"),
    (json.dumps([1]), "error"), (json.dumps({"hits": 0, "data": None}), "error")])
def test_研报接口每种返回的状态(monkeypatch, body, kind):
    _serve(monkeypatch, body)
    with pytest.raises(S.SourceError) as e:
        R.search(as_of=AS, code="600519")
    assert e.value.kind == kind and "http" not in str(e.value).lower().replace("http 4", "").replace("http 5", "")


def test_确实没有才返回空(monkeypatch):
    _serve(monkeypatch, NONE)
    assert R.search(as_of=AS, code="600519") == []


@pytest.mark.parametrize("payload,want", [
    ({"success": False, "code": 9201, "message": "返回数据为空", "result": None}, []),
    ({"success": True, "code": 0, "result": {"data": [{"a": 1}]}}, [{"a": 1}])])
def test_数据中心取到与确实没有(payload, want):
    assert S.em_rows(payload, "甲") == want


@pytest.mark.parametrize("payload", [{"success": False, "code": 9501, "message": "报表配置不存在"}, {}, None, [],
                                     {"result": {"data": []}}, {"result": None}])
def test_数据中心其余一律出错(payload):
    with pytest.raises(S.SourceError) as e:
        S.em_rows(payload, "甲")
    assert e.value.kind == "error"


def test_瞬时错误重试三次_限流不重试且之后不再请求该网站(monkeypatch):
    calls = []
    _serve(monkeypatch, _http(502), calls)
    with pytest.raises(S.SourceError):
        R.search(as_of=AS, code="600519")
    assert len(calls) == 3
    calls.clear()
    _serve(monkeypatch, _http(403), calls)
    for _ in range(2):
        with pytest.raises(S.SourceError):
            R.search(as_of=AS, code="600519")
    assert len(calls) == 1
    assert S.guard("甲", "other.example.com", lambda: 7) == 7                  # 别的网站照常


def test_requests的限流也认得():
    r = requests.Response(); r.status_code = 403
    with pytest.raises(S.SourceError) as e:
        S.guard("甲", "h", lambda: (_ for _ in ()).throw(requests.HTTPError("https://x?key=秘密", response=r)))
    assert e.value.kind == "blocked" and "秘密" not in str(e.value)


# ── 翻页与按券商去重（真实返回） ──
def _pages(code):
    return lambda url: json.dumps(FX[code][int(re.search(r"pageNo=(\d+)", url).group(1)) - 1])


def test_翻页取全(monkeypatch):
    _serve(monkeypatch, _pages("600519"))
    assert len(R.search(as_of=AS, code="600519")) == 140


@pytest.mark.parametrize("code,brokers,median", [("600519", 14, "67.005"), ("600183", 6, "3.305")])
def test_覆盖家数按券商_每家只取最新一篇(monkeypatch, code, brokers, median):
    _serve(monkeypatch, _pages(code))
    c = R.consensus(R.search(as_of=AS, code=code), AS)
    assert c.eps[2026].n == brokers and float(c.eps[2026].median) == pytest.approx(float(median))


def _rep(org, d, eps):
    return R.Report(info_code=org + d, title="t", org=org, published=date.fromisoformat(d), eps={2026: R.Decimal(eps)}, rating="买入")


def test_只有一家券商时不算一致预期():
    c = R.consensus([_rep("甲", "2026-12-01", "1"), _rep("甲", "2026-11-01", "2")], AS)
    assert not c.has_data() and c.ratings == {"买入": 1}


def test_最新一篇没给某年预测时用该券商上一篇给过的():
    a = R.Report(info_code="n", title="t", org="甲", published=date(2026, 12, 1), eps={})
    c = R.consensus([a, _rep("甲", "2026-11-01", "2"), _rep("乙", "2026-11-01", "4")], AS)
    assert c.eps[2026].n == 2 and c.eps[2026].median == 3


# ── 读者看到什么 ──
class _Run(SimpleNamespace):
    def __init__(self):
        super().__init__(ledger=FactLedger(), corpus=None, consensus=None, store=None, peer_set=SimpleNamespace(
            classification=SimpleNamespace(path="食品饮料-白酒Ⅱ-白酒Ⅲ")))


BK = json.dumps({"hits": 1, "data": [{"bkName": "白酒Ⅱ", "bkCode": "1277"}]})
IND = json.dumps({"hits": 1, "TotalPage": 1, "data": [dict(title="白酒行业深度", orgSName="乙", publishDate="2026-12-01", infoCode="AP1")]})
MACRO = json.dumps({"hits": 1, "TotalPage": 1, "data": [dict(title="政策展望", orgSName="丙", publishDate="2026-12-01", encodeUrl="abc")]})
PAGE = '<div class="ctx-content">正文内容</div>'


def _world(monkeypatch, company=NONE, industry=IND, macro=MACRO, page=PAGE, bk=BK):
    monkeypatch.setattr(R, "_BK_CACHE", {})
    _serve(monkeypatch, lambda u: bk if "/report/bk" in u else macro if "/report/jg" in u else page if "/report/list" not in u
           else company if "code=" in u.replace("industryCode=", "") else industry)


def _load(monkeypatch, **kw):
    S.reset()
    _world(monkeypatch, **kw)
    r = _Run()
    return (*full._load_external("600519", r, AS), r)


def test_四种情况的清单与提示词互不相同(monkeypatch):
    got = [_load(monkeypatch, company=x)[:3] for x in (_http(500), _http(403), NONE, json.dumps(FX["600183"][0]))]
    assert len({g[2] for g in got}) == 4 and len({g[1] for g in got}) >= 3
    for md, prompt, note in got[:2]:
        assert "不代表没有券商覆盖" in note and "建议稍后重跑" in note and "取数失败" in md
        assert "不得写成" in prompt and not re.search(r"\d", prompt)
    assert "接口正常返回 0 条" in got[2][2] and "取数失败" not in got[2][2] and not re.search(r"\d", got[2][1])
    assert got[3][2] == ""
    assert all("多数 A 股公司" not in g[1] + g[0] for g in got)


def test_个股研报出错不连带丢掉行业研报(monkeypatch):
    *_, r = _load(monkeypatch, company=_http(500))
    assert {d.title for d in r.corpus.docs} == {"白酒行业深度", "政策展望"}


@pytest.mark.parametrize("kw,say", [(dict(industry=_http(500)), "行业研报"), (dict(macro=_http(500)), "宏观研报"),
                                    (dict(bk=_http(500)), "行业代码"), (dict(page="<html>滑块</html>"), "正文")])
def test_任一块失败都有说明(monkeypatch, kw, say):
    _, _, note, r = _load(monkeypatch, company=json.dumps(FX["600183"][0]), **kw)
    assert say in note


def test_正文取不到的研报不拿标题冒充(monkeypatch):
    *_, r = _load(monkeypatch, company=json.dumps(FX["600183"][0]), page="<html>滑块</html>")
    assert r.corpus.docs == []


# ── 同业一致预期存档 ──
def test_同业一致预期先故障后恢复必须重取(monkeypatch, tmp_path):
    _serve(monkeypatch, _http(500))
    assert relval_data.peer_ntm(["600183"], AS, tmp_path) == {}
    S.reset()
    _serve(monkeypatch, _pages("600183"))
    assert set(relval_data.peer_ntm(["600183"], AS, tmp_path)) == {"600183"}


def test_旧存档里的空值重取一次_确实没有则记下不再问(monkeypatch, tmp_path):
    p = tmp_path / f"peer_consensus_{AS.isoformat()}.json"
    p.write_text(json.dumps({"600183": None}), encoding="utf-8")
    calls = []
    _serve(monkeypatch, NONE, calls)
    assert relval_data.peer_ntm(["600183"], AS, tmp_path) == {} and len(calls) == 1
    assert relval_data.peer_ntm(["600183"], AS, tmp_path) == {} and len(calls) == 1
    assert json.loads(p.read_text(encoding="utf-8")) == {"600183": "none"}


def test_同业一致预期取不到时交出原因(monkeypatch, tmp_path):
    _serve(monkeypatch, _http(403))
    notes = []
    relval_data.peer_ntm(["600183", "600519"], AS, tmp_path, notes)
    assert len(notes) == 1 and "2 家" in notes[0] and "不代表没有券商覆盖" in notes[0]
