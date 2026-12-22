"""取数结果的三种状态：取到、确实没有、出错（spec 2026-12-22-batch2-data-reliability）。

此前各取数函数出错时返回空，下游分不清「没有」与「没取到」：研报照样写「多数 A 股公司无券商跟踪」，
五处还把一次故障存成定论。规则是**白名单**：只有明确长成「确实没有」的才返回空列表，其余一律抛
`SourceError`。只有取到与确实没有可以落快照。

疑似限流（403、429、返回网页、空响应、解析不了）不重试，本进程内也不再请求那个主机 —— 继续请求只会让
限流更久；其余主机照常。超时、连接失败、5xx 由 `with_retry` 重试。
"""
from __future__ import annotations

import urllib.error
from typing import Callable, TypeVar

import requests

from ir_agent.sources.retry import RetryExhausted, with_retry

T = TypeVar("T")
_BLOCKED: set[str] = set()          # 本进程内疑似限流的主机


class SourceError(Exception):
    """取数出错。`kind`：blocked（疑似限流）/ error（其余）。文字里不带网址（可能含 key）。"""

    def __init__(self, source: str, kind: str, detail: str):
        super().__init__(f"{source}取数失败（{detail}）")
        self.source, self.kind, self.detail = source, kind, detail


def reset() -> None:
    _BLOCKED.clear()


def _classify(source: str, e: Exception) -> SourceError:
    if isinstance(e, SourceError):
        return e
    if isinstance(e, RetryExhausted) and isinstance(e.__cause__, Exception):
        e = e.__cause__
    code = e.code if isinstance(e, urllib.error.HTTPError) else getattr(getattr(e, "response", None), "status_code", None)
    if code in (403, 429):
        return SourceError(source, "blocked", f"HTTP {code}，疑似限流")
    if code is not None:
        return SourceError(source, "error", f"HTTP {code}")
    if isinstance(e, ValueError):                 # 含各家的 JSONDecodeError
        return SourceError(source, "blocked", "返回的不是数据，疑似限流")
    if isinstance(e, urllib.error.URLError) and isinstance(e.reason, Exception):
        e = e.reason
    return SourceError(source, "error", e.__class__.__name__)


def guard(source: str, host: str, call: Callable[[], T]) -> T:
    """跑一次取数：瞬时错误重试，失败统一成 `SourceError`；疑似限流后本进程不再请求该主机。"""
    if host in _BLOCKED:
        raise SourceError(source, "blocked", "该网站本次运行内已疑似限流，未再请求")
    try:
        return with_retry(call)
    except Exception as e:                        # noqa: BLE001 —— 上游异常五花八门，统一归类
        err = _classify(source, e)
        if err.kind == "blocked":
            _BLOCKED.add(host)
        raise err from None                       # 原异常的文字可能带网址与 key


def report_rows(payload, source: str) -> list[dict]:
    """东财研报接口：`hits==0` 且 `data` 是列表 = 确实没有。"""
    d = payload if isinstance(payload, dict) else {}
    hits, data = d.get("hits"), d.get("data")
    if isinstance(data, list) and (data or hits == 0) and hits is not None:
        return data
    raise SourceError(source, "error", "返回内容不完整")


def em_rows(payload, source: str) -> list[dict]:
    """东财数据中心：`code==9201`（返回数据为空）= 确实没有；它用 HTTP 200 表示报错，须看 code。"""
    d = payload if isinstance(payload, dict) else {}
    data = (d.get("result") or {}).get("data") if isinstance(d.get("result"), dict) else None
    if isinstance(data, list) and data:
        return data
    if d.get("code") == 9201:
        return []
    raise SourceError(source, "error", f"接口返回 code {d.get('code')}" if d.get("code") else "返回内容不完整")
