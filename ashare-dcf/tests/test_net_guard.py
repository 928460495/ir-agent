"""本目录的测试也受仓库 tests/conftest.py 的断网守卫保护（审查 2026-12-14 3.19）：此前不在守卫内，
被测代码漏了桩就会真的去连网、卡在重试上。"""
import socket

import pytest


def test_本目录测试也受断网守卫(_no_network):
    with pytest.raises(OSError) as e:
        socket.create_connection(("192.0.2.1", 80), timeout=1)
    assert type(e.value).__name__ == "NetworkBlocked"
    _no_network.clear()          # 故意联网：清空记录，免得收尾判失败
