"""直连 HTTP 接口的几家共用的部分：重试、错误分类、记账。各家只写「请求怎么拼、回答怎么读、多少钱」。

返回的客户端用法与 `claude_cli.make_client` 一致，异常也沿用那一套类 —— 流水线里的 `except` 不用改。
材料复用缓存（`share`）靠 `claude -p` 的会话分叉实现，这里没有，一律整份发送。
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import requests

from ir_agent import cost_log
from ir_agent.clients.claude_cli import (DEFAULT_TIMEOUT, ClaudeCliError, ClaudeCliTimeout,
                                         ClaudeCliTransient, NoAnswer, NotAuthenticated)

# 各家调用的思考档，与 claude 一侧的 DEFAULT_EFFORT 对齐
EFFORT = "medium"
TOOL_NOTE = "（下面提示词里说的 WebSearch 和 WebFetch，就是你现在可以用的联网搜索和打开网页工具。）\n\n"


@dataclass
class Reply:
    text: str = ""
    input_tokens: int = 0                 # 没命中缓存的输入
    cache_write_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0                # 含思考
    searches: int = 0
    problem: str = ""                     # 非空 = 回答不能用（截断、拦截、失败），钱照记
    transient: bool = False

    @property
    def total_input(self) -> int:
        return self.input_tokens + self.cache_write_tokens + self.cached_tokens


@dataclass
class Vendor:
    name: str
    key: str                                          # 放密钥的环境变量名
    request: Callable[[str, str, str, bool], tuple]   # (提示词, 模型, 密钥, 联网) -> (网址, 请求头, 请求体)
    read: Callable[[dict], Reply]
    cost: Callable[[str, Reply, datetime], float | None]   # 没有这个型号的价格返回 None
    finish: Callable[[str], str] = field(default=lambda t: t)


class _Response:
    def __init__(self, status_code: int, text: str):
        self.status_code, self.text = status_code, text

    def json(self):
        return json.loads(self.text)


def _post(url, headers=None, json=None, timeout=DEFAULT_TIMEOUT):
    """发请求并读完回答，`timeout` 同时是总时限：有的接口生成时一直发空行保活（DeepSeek 文档写明），
    只靠 requests 的单次读超时永远不会到点。"""
    deadline = time.monotonic() + timeout
    resp = requests.post(url, headers=headers, json=json, timeout=timeout, stream=True)
    try:
        chunks = []
        for chunk in resp.iter_content(chunk_size=None):
            chunks.append(chunk)
            if time.monotonic() > deadline:
                raise requests.exceptions.ReadTimeout()
        return _Response(resp.status_code, b"".join(chunks).decode("utf-8", "replace"))
    finally:
        resp.close()


def _quota_gone(resp) -> bool:
    try:
        return resp.json()["error"].get("code") == "insufficient_quota"
    except Exception:                                  # noqa: BLE001
        return False


def _detail(resp) -> str:
    try:
        e = resp.json()["error"]
        return str(e.get("message") or e)[:300]
    except Exception:                                  # noqa: BLE001 —— 错误页不一定是 JSON
        return str(resp.text)[:300]


def _send(v: Vendor, post, url, headers, body, timeout) -> Reply:
    try:
        resp = post(url, headers=headers, json=body, timeout=timeout)
    except requests.exceptions.ConnectTimeout as e:
        raise ClaudeCliTransient(f"{v.name} 连接超时。") from e
    except requests.exceptions.Timeout as e:
        raise ClaudeCliTimeout(f"{v.name} 调用超时（{timeout}s）。") from e
    except (requests.exceptions.ConnectionError, requests.exceptions.ChunkedEncodingError) as e:
        raise ClaudeCliTransient(f"{v.name} 连接中断：{str(e)[:200]}") from e
    except (requests.exceptions.RequestException, ValueError) as e:
        # 只报类名：请求头不合法时，异常原文里带着整个密钥
        raise ClaudeCliError(f"{v.name} 请求失败（{e.__class__.__name__}）。请检查 {v.key} 的值。") from None
    code = resp.status_code
    if code in (401, 403):
        raise NotAuthenticated(f"{v.name} 不接受这个密钥（{code}）：{_detail(resp)}。请检查环境变量 {v.key}。")
    if (code == 429 and not _quota_gone(resp)) or code >= 500:
        raise ClaudeCliTransient(f"{v.name} 返回 {code}：{_detail(resp)}")
    if code != 200:
        raise ClaudeCliError(f"{v.name} 返回 {code}：{_detail(resp)}")
    try:
        return v.read(resp.json())
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise NoAnswer(f"{v.name} 的回答读不懂：{str(resp.text)[:300]}") from e


def build(v: Vendor, model: str, *, timeout: int = DEFAULT_TIMEOUT, runner=None, tools: list[str] | None = None,
          retries: int = 2, backoff: float = 5.0, sleeper: Callable[[float], None] = time.sleep,
          retry_timeout: bool = False, log: Path | None = None, stage: str = "", share: bool = False,
          now: Callable[[], datetime] | None = None):
    """`runner` 是发 HTTP 请求的函数（默认 `requests.post`），测试里换成假的。"""
    post = runner or _post
    clock = now or (lambda: datetime.now(timezone.utc))
    web = bool(tools)
    lock = threading.Lock()                            # 几个线程共用一个客户端时，花费与次数不漏记

    def record(prompt: str, reply: Reply | None, cost: float, t0: float, err: Exception | None) -> None:
        if log is None:
            return
        r = reply or Reply()
        try:
            cost_log.append(Path(log), {
                "ts": datetime.now().isoformat(timespec="seconds"), "stage": stage, "model": model,
                "tools": ",".join(tools) if tools else "none", "prompt_chars": len(prompt),
                "prompt_sha": hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:16],
                "head": prompt.split("\n", 1)[0][:60], "seconds": round(time.monotonic() - t0, 1),
                "input_tokens": r.input_tokens, "cache_creation_input_tokens": r.cache_write_tokens,
                "cache_read_input_tokens": r.cached_tokens, "output_tokens": r.output_tokens,
                "searches": r.searches, "cost_usd": cost, "mode": "full",
                "ok": err is None, "error": err.__class__.__name__ if err else ""})
        except Exception as e:                         # noqa: BLE001 —— 记账失败不能打崩已付费的调用
            print(f"用量记录失败（{e.__class__.__name__}: {str(e)[:80]}）", file=sys.stderr)

    def once(prompt: str) -> str:
        t0, reply, cost = time.monotonic(), None, 0.0
        try:
            key = os.environ.get(v.key, "").strip()
            if not key:
                raise NotAuthenticated(f"没有设置 {v.key}。请在自己的电脑上设置这个环境变量后重试。")
            url, headers, body = v.request(TOOL_NOTE + prompt if web else prompt, model, key, web)
            reply = _send(v, post, url, headers, body, timeout)
            priced = v.cost(model, reply, clock())
            if priced is None:
                print(f"{model} 没有价格记录，这次花费记 0", file=sys.stderr)
            cost = priced or 0.0
            with lock:
                client.total_cost_usd += cost          # 回答不能用也照样扣过费
            if reply.problem:
                raise (ClaudeCliTransient if reply.transient else ClaudeCliError)(f"{v.name}：{reply.problem}")
            if not reply.text.strip():
                raise NoAnswer(f"{v.name} 返回空结果。")
        except ClaudeCliError as e:
            record(prompt, reply, cost, t0, e)
            raise
        record(prompt, reply, cost, t0, None)
        return v.finish(reply.text)

    def client(prompt: str) -> str:
        for attempt in range(retries + 1):
            try:
                text = once(prompt)
            except (ClaudeCliTimeout, ClaudeCliTransient) as e:
                if attempt == retries or (isinstance(e, ClaudeCliTimeout) and not retry_timeout):
                    raise
                with lock:
                    client.transient_retries += 1
                wait = backoff * (attempt + 1)
                print(f"传输故障，{wait:.0f}s 后重试（第 {attempt + 1}/{retries} 次）：{str(e)[:120]}",
                      file=sys.stderr)
                sleeper(wait)
                continue
            with lock:
                client.calls += 1
            return text
        raise AssertionError("不可达")

    client.share = False
    client.total_cost_usd = 0.0
    client.calls = 0
    client.transient_retries = 0
    return client


def read_responses(data: dict) -> Reply:
    """读 Responses 格式的回答（OpenAI 与 DeepSeek 同一种格式；记账和工具各家自己定）。"""
    u = data.get("usage") or {}
    detail = u.get("input_tokens_details") or {}
    cached = int(detail.get("cached_tokens") or 0)
    write = int(detail.get("cache_write_tokens") or 0)
    r = Reply(input_tokens=max(0, int(u.get("input_tokens") or 0) - cached - write),
              cache_write_tokens=write, cached_tokens=cached, output_tokens=int(u.get("output_tokens") or 0))
    messages = []
    for item in data.get("output") or []:
        if item.get("type") == "web_search_call" and (item.get("action") or {}).get("type") == "search":
            r.searches += 1
        # 联网时模型会先说一段「我去查一下」（phase=commentary）；流水线按行解析，只要答案本身
        if item.get("type") != "message" or item.get("phase") == "commentary":
            continue
        texts = []
        messages.append(texts)
        for part in item.get("content") or []:
            if part.get("type") == "output_text":
                texts.append(str(part.get("text") or ""))
            elif part.get("type") == "refusal":
                r.problem = f"模型拒绝回答：{str(part.get('refusal'))[:200]}"
    r.text = "\n".join("".join(t) for t in messages)
    status = data.get("status")
    if status == "incomplete":
        r.problem = f"回答没写完（{(data.get('incomplete_details') or {}).get('reason')}）"
    elif status == "failed":
        err = data.get("error") or {}
        r.problem = f"生成失败：{str(err.get('message') or err.get('code'))[:200]}"
        r.transient = err.get("code") == "server_error"
    return r
