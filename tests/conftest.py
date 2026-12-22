"""全测试套件共用：非 live 测试禁止联网（2026-12-14）。

带 `@pytest.mark.live` 的测试照常联网（默认用 -m "not live" 排除）；其余测试一旦试图连
IPv4 / IPv6 地址，立即抛 NetworkBlocked（OSError），不会在慢代理下卡住。被测代码常用
`except Exception` 吞掉取数异常，只抛错的话隐藏联网只表现为重试变慢、测试照样通过 ——
所以每次尝试都记下，测试收尾时有记录就判失败，指出该在哪里打桩。
本机进程间通信（AF_UNIX、socketpair）不受影响。"""
import socket

import pytest

_REAL_CONNECT = socket.socket.connect
_REAL_CONNECT_EX = socket.socket.connect_ex
_N = 0
_INET = (socket.AF_INET, socket.AF_INET6)


class NetworkBlocked(OSError):
    pass


def _guard(real, attempts: list):
    def connect(self, address):
        if self.family in _INET:
            msg = f"测试禁止联网：{address!r}（需要联网的测试请标 @pytest.mark.live）"
            attempts.append(msg)
            raise NetworkBlocked(msg)
        return real(self, address)
    return connect


@pytest.fixture(autouse=True)
def _no_network(request, monkeypatch):
    """返回本测试的联网尝试记录（list）；测试故意联网时可自行清空。"""
    attempts: list = []
    if request.node.get_closest_marker("live") is None:
        monkeypatch.setattr(socket.socket, "connect", _guard(_REAL_CONNECT, attempts))
        monkeypatch.setattr(socket.socket, "connect_ex", _guard(_REAL_CONNECT_EX, attempts))
    yield attempts
    if attempts:
        pytest.fail(f"本测试试图联网 {len(attempts)} 次（异常可能被被测代码吞掉了），"
                    f"请给取数环节打桩；首次：{attempts[0]}", pytrace=False)


@pytest.fixture(autouse=True)
def _fresh_sources(monkeypatch, tmp_path_factory):
    """疑似限流的主机按进程记、行业分类表按用户目录缓存；测试之间互不影响，也不碰真实缓存。"""
    from ir_agent.sources import fetch_status, taxonomy
    fetch_status.reset()
    global _N
    _N += 1
    monkeypatch.setattr(taxonomy, "DEFAULT_CACHE", tmp_path_factory.getbasetemp() / "taxonomy" / f"{_N}.json")


@pytest.fixture(autouse=True)
def _finals_off(request, monkeypatch):
    """两道终审默认开（各多一次模型调用）；测试里默认关，专门测它的用例点名打开，或标 `real_finals`。"""
    if request.node.get_closest_marker("real_finals") is None:
        from ir_agent import models
        for role in ("final_judgment", "final_report"):
            monkeypatch.setitem(models.DEFAULTS, role, "none")
