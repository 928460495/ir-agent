"""东财研报 TLS（审查 2026-12-14 3.14，甲方案）：默认校验证书；只有证书校验失败时降级为不校验重试一次，
并记下主机，调用方写进产物清单。其他网络错误照旧抛出。"""
from __future__ import annotations

import ssl
import urllib.error
import urllib.request

import pytest

from ir_agent.sources import reports as R


class _Resp:
    def __init__(self, body=b"ok"):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture(autouse=True)
def _clean():
    R._TLS_DEGRADED.clear()
    yield
    R._TLS_DEGRADED.clear()


def test_默认开启证书校验(monkeypatch):
    seen = []
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=0, context=None: seen.append(context) or _Resp())
    assert R._get("https://reportapi.eastmoney.com/x") == "ok"
    assert seen[0].verify_mode == ssl.CERT_REQUIRED and seen[0].check_hostname
    assert R.tls_degraded() == []


def test_证书错误降级一次并记录(monkeypatch):
    seen = []

    def urlopen(req, timeout=0, context=None):
        seen.append(context)
        if len(seen) == 1:
            raise urllib.error.URLError(ssl.SSLCertVerificationError("self signed"))
        return _Resp()
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    assert R._get("https://reportapi.eastmoney.com/x") == "ok"
    assert seen[1].verify_mode == ssl.CERT_NONE
    assert R.tls_degraded() == ["reportapi.eastmoney.com"]


def test_非证书错误不降级(monkeypatch):
    def urlopen(req, timeout=0, context=None):
        raise urllib.error.URLError(TimeoutError("timed out"))
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    with pytest.raises(urllib.error.URLError):
        R._get("https://reportapi.eastmoney.com/x")
    assert R.tls_degraded() == []


def test_研报降级写进产物清单(monkeypatch):
    from datetime import date

    from ir_agent import corpus as C
    from ir_agent import full

    class _Cs:
        as_of, backup = date(2026, 9, 14), False
        def has_data(self):
            return True

    class _Cp:
        docs = ["一篇研报"]

    class _R:
        corpus = consensus = ledger = None

    def gather(**kw):
        R._record_degraded("reportapi.eastmoney.com")
        return _Cp(), _Cs(), []
    monkeypatch.setattr(C, "gather", gather)
    monkeypatch.setattr(C, "consensus_prompt", lambda cs: "")
    monkeypatch.setattr(full, "_external_md", lambda *a, **k: "")
    monkeypatch.setattr(R, "consensus_facts", lambda cs, **k: [])
    _, _, err = full._load_external("600183", _R(), date(2026, 9, 14))
    assert "证书校验失败" in err and "reportapi.eastmoney.com" in err


# ── 2026-12-15 推迟次要 #12、#13 ──
def test_降级重试也失败不记主机(monkeypatch):
    def urlopen(req, timeout=0, context=None):
        if context.verify_mode == ssl.CERT_REQUIRED:
            raise urllib.error.URLError(ssl.SSLCertVerificationError("self signed"))
        raise urllib.error.URLError(TimeoutError("timed out"))
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    with pytest.raises(urllib.error.URLError):
        R._get("https://reportapi.eastmoney.com/x")
    assert R.tls_degraded() == []


def test_同进程第二次只报本次新增的降级(monkeypatch):
    from datetime import date

    from ir_agent import corpus as C
    from ir_agent import full

    class _Cs:
        as_of, backup = date(2026, 9, 14), False
        def has_data(self):
            return True

    class _Cp:
        docs = ["一篇研报"]

    class _R:
        corpus = consensus = ledger = None

    R._record_degraded("old.example.com")                 # 上一次 _load_external 留下的
    monkeypatch.setattr(C, "gather", lambda **kw: (_Cp(), _Cs(), []))
    monkeypatch.setattr(C, "consensus_prompt", lambda cs: "")
    monkeypatch.setattr(full, "_external_md", lambda *a, **k: "")
    monkeypatch.setattr(R, "consensus_facts", lambda cs, **k: [])
    _, _, err = full._load_external("600183", _R(), date(2026, 9, 14))
    assert "old.example.com" not in (err or "")


# ── 2026-12-15 终审 I1：按降级事件记，同一主机在同一进程里第二次降级也要报 ──
def test_同一主机第二次降级也要报(monkeypatch):
    from datetime import date

    from ir_agent import corpus as C
    from ir_agent import full

    class _Cs:
        as_of, backup = date(2026, 9, 14), False
        def has_data(self):
            return True

    class _Cp:
        docs = ["一篇研报"]

    class _R:
        corpus = consensus = ledger = None

    def gather(**kw):
        R._record_degraded("reportapi.eastmoney.com")      # 每次取数都降级（本机代理常态）
        return _Cp(), _Cs(), []
    monkeypatch.setattr(C, "gather", gather)
    monkeypatch.setattr(C, "consensus_prompt", lambda cs: "")
    monkeypatch.setattr(full, "_external_md", lambda *a, **k: "")
    monkeypatch.setattr(R, "consensus_facts", lambda cs, **k: [])
    for _ in range(2):
        _, _, err = full._load_external("600183", _R(), date(2026, 9, 14))
        assert "reportapi.eastmoney.com" in (err or "")


def test_tls_since只给标记之后的降级():
    m = R.tls_mark()
    assert R.tls_since(m) == []
    R._record_degraded("a.example.com"); R._record_degraded("a.example.com")
    assert R.tls_since(m) == ["a.example.com"]
