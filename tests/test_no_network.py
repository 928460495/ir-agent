"""非 live 测试不许联网：一律立即报错，而不是慢代理下卡住（2026-12-14）。

起因：test_full_context 的四次调用等 24 条测试经 run_brief → _year_cal → dcf.calibrate_only
真实联网；_year_cal 吞掉异常，网络快时悄悄连外网、网络慢时卡死 10 分钟以上。"""
import socket
import time

import pytest


def test_非live测试联网立即报错(_no_network):
    t0 = time.monotonic()
    with pytest.raises(OSError, match="测试禁止联网"):
        socket.create_connection(("192.0.2.1", 443), timeout=5)   # TEST-NET-1，永不可达
    assert time.monotonic() - t0 < 1
    _no_network.clear()                       # 本测试故意联网；清掉记录，免得收尾判失败


def test_被测代码吞掉联网异常_也记下尝试_收尾判失败(_no_network):
    """_year_cal、_company_name 都用 except Exception 吞掉异常：只抛错的话，隐藏联网只表现为
    变慢（重试退避），测试照样通过。所以每次尝试都记下，测试收尾时有记录就判失败。"""
    try:
        socket.create_connection(("192.0.2.1", 443), timeout=5)
    except Exception:                         # noqa: BLE001 —— 模拟被测代码吞异常
        pass
    assert len(_no_network) == 1 and "192.0.2.1" in _no_network[0]
    _no_network.clear()


def test_本机进程间通信不拦():
    a, b = socket.socketpair()
    a.sendall(b"x")
    assert b.recv(1) == b"x"
    a.close(), b.close()


def test_离线桩也挡住阶段二直接调用的校准(monkeypatch):
    """run_brief 在辩论② 处直接调 _year_cal（平衡点年份，7f31ec1），绕过了 _offline 对
    _year_frame 的桩；校准取数被拦后要重试退避约 9 秒，24 条测试因此慢了 4 分钟。"""
    from datetime import date

    from ir_agent import dcf, full
    from tests.test_full_context import _offline, _PhaseR

    _offline(monkeypatch, full)
    monkeypatch.setattr(dcf, "calibrate_only", lambda *a, **k: pytest.fail("离线桩漏了 DCF 校准"))
    assert full._year_cal("600183", _PhaseR(), date(2026, 10, 12)) is None
