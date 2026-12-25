"""GPT / Gemini / DeepSeek 三家直连入口（spec 2026-12-25 multi-llm）。全部用假的 post，不联网。"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from ir_agent import models
from ir_agent.clients import claude_cli, deepseek_api, gemini_api, llm, openai_api


class Resp:
    def __init__(self, data, status=200):
        self.status_code, self._data = status, data
        self.text = data if isinstance(data, str) else json.dumps(data)

    def json(self):
        return json.loads(self.text)


class Post:
    def __init__(self, *resps):
        self.resps, self.calls = list(resps), []

    def __call__(self, url, headers=None, json=None, timeout=None):
        self.calls.append({"url": url, "headers": headers, "body": json, "timeout": timeout})
        r = self.resps.pop(0) if len(self.resps) > 1 else self.resps[0]
        if isinstance(r, Exception):
            raise r
        return r


def responses(text="答", status="completed", usage=None, extra=()):
    return {"status": status,
            "output": [*extra, {"type": "message", "content": [{"type": "output_text", "text": text}]}],
            "usage": usage or {"input_tokens": 1000, "input_tokens_details": {"cached_tokens": 400},
                               "output_tokens": 100}}


def gemini(text="答", finish="STOP", usage=None, queries=()):
    cand = {"content": {"parts": [{"text": "想一想", "thought": True}, {"text": text}]}, "finishReason": finish}
    if queries:
        cand["groundingMetadata"] = {"webSearchQueries": list(queries)}
    return {"candidates": [cand],
            "usageMetadata": usage or {"promptTokenCount": 1000, "cachedContentTokenCount": 400,
                                       "candidatesTokenCount": 60, "thoughtsTokenCount": 40}}


@pytest.fixture(autouse=True)
def _keys(monkeypatch):
    for k in ("OPENAI_API_KEY", "GEMINI_API_KEY", "DEEPSEEK_API_KEY"):
        monkeypatch.setenv(k, "k-test")


@pytest.mark.parametrize("name,want", [
    ("sonnet", "claude"), ("claude-opus-5", "claude"), (None, "claude"), ("opus", "claude"),
    ("gpt-6.2-sol", "openai"), ("gemini-3.8-flash", "gemini"), ("deepseek-flash", "deepseek")])
def test_按模型名分给哪一家(name, want):
    assert llm.provider(name) == want


def test_claude的名字仍走claude_cli(monkeypatch):
    seen = {}
    monkeypatch.setattr(claude_cli, "make_client", lambda **kw: seen.update(kw) or "C")
    assert llm.make_client(model="sonnet", stage="x") == "C"
    assert seen == {"model": "sonnet", "stage": "x"}


def test_openai_不联网的请求与正文():
    post = Post(Resp(responses("你好")))
    c = llm.make_client(model="gpt-6.2-sol", runner=post)
    assert c("问") == "你好"
    call = post.calls[0]
    assert call["url"] == "https://api.openai.com/v1/responses"
    assert call["headers"]["Authorization"] == "Bearer k-test"
    assert call["body"]["model"] == "gpt-6.2-sol" and call["body"]["input"] == "问"
    assert "tools" not in call["body"] and call["body"]["store"] is False
    assert c.calls == 1 and c.share is False


@pytest.mark.parametrize("name,mod,tools", [
    ("gpt-6.2-sol", openai_api, [{"type": "web_search"}]),
    ("deepseek-flash", deepseek_api, [{"type": "deepseek_web_search"}, {"type": "deepseek_read_url"}]),
])
def test_联网时开各家自己的工具_并说明工具叫法(name, mod, tools):
    post = Post(Resp(responses()))
    llm.make_client(model=name, runner=post, tools=["WebSearch", "WebFetch"])("查一下")
    body = post.calls[0]["body"]
    assert body["tools"] == tools
    assert body["input"].endswith("查一下") and "WebFetch" in body["input"].split("查一下")[0]


def test_gemini_请求_联网工具_思考内容不进正文():
    post = Post(Resp(gemini("结论")))
    c = llm.make_client(model="gemini-3.8-flash", runner=post, tools=["WebSearch", "WebFetch"])
    assert c("查") == "结论"
    call = post.calls[0]
    assert call["url"].endswith("/v1beta/models/gemini-3.8-flash:generateContent")
    assert call["headers"]["x-goog-api-key"] == "k-test"
    assert call["body"]["tools"] == [{"google_search": {}}, {"url_context": {}}]


def test_gemini_跳转链接换成原网址():
    jump = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/AbC_1-2="
    post = Post(Resp(gemini(f"文章: 1 | {jump} | 机构 | 2026-12-01")))
    c = gemini_api.make_client(model="gemini-3.8-flash", runner=post, tools=["WebSearch"],
                               resolve=lambda u: "https://example.org/a")
    assert c("查") == "文章: 1 | https://example.org/a | 机构 | 2026-12-01"


def test_花费_openai():
    u = {"input_tokens": 1_000_000 // 10, "input_tokens_details": {"cached_tokens": 40_000},
         "output_tokens": 10_000}
    search = {"type": "web_search_call", "action": {"type": "search"}}
    c = llm.make_client(model="gpt-6.2-sol", runner=Post(Resp(responses(usage=u, extra=[search, search]))))
    c("x")
    # 未命中 6 万×$2 + 命中 4 万×$0.10 + 输出 1 万×$10（每百万）+ 两次搜索 $0.02
    assert c.total_cost_usd == pytest.approx(0.12 + 0.004 + 0.10 + 0.02)


def test_花费_openai_长上下文加价():
    u = {"input_tokens": 300_000, "output_tokens": 10_000}
    c = llm.make_client(model="gpt-6.2-sol", runner=Post(Resp(responses(usage=u))))
    c("x")
    assert c.total_cost_usd == pytest.approx(0.3 * 4 + 0.01 * 15)


@pytest.mark.parametrize("when,factor", [
    (datetime(2026, 12, 24, 2, 0, tzinfo=timezone.utc), 2),    # 周四高峰
    (datetime(2026, 12, 24, 5, 0, tzinfo=timezone.utc), 1),    # 两段之间
    (datetime(2026, 12, 26, 2, 0, tzinfo=timezone.utc), 1),    # 周六
])
def test_花费_deepseek_分时段(when, factor):
    u = {"input_tokens": 1_000_000, "output_tokens": 1_000_000}
    c = deepseek_api.make_client(model="deepseek-flash", runner=Post(Resp(responses(usage=u))), now=lambda: when)
    c("x")
    assert c.total_cost_usd == pytest.approx((0.15 + 0.60) * factor)


@pytest.mark.parametrize("when,price", [
    (datetime(2026, 12, 31, 12, tzinfo=timezone.utc), (0.75, 3.75)),
    (datetime(2027, 1, 1, 12, tzinfo=timezone.utc), (1.50, 7.50)),
])
def test_花费_gemini_工具内容算输入_思考算输出_年初涨价(when, price):
    u = {"promptTokenCount": 100_000, "toolUsePromptTokenCount": 100_000,
         "candidatesTokenCount": 5_000, "thoughtsTokenCount": 5_000}
    c = gemini_api.make_client(model="gemini-3.8-flash", now=lambda: when,
                               runner=Post(Resp(gemini(usage=u, queries=["a", "b"]))))
    c("x")
    assert c.total_cost_usd == pytest.approx(0.2 * price[0] + 0.01 * price[1] + 0.028)


def test_没有价格的型号记0并提示(capsys):
    c = llm.make_client(model="gpt-9-new", runner=Post(Resp(responses())))
    c("x")
    assert c.total_cost_usd == 0 and "没有价格" in capsys.readouterr().err


def test_用量记录与claude同格式(tmp_path):
    log = tmp_path / "cost_log.jsonl"
    llm.make_client(model="gpt-6.2-sol", runner=Post(Resp(responses())), log=log, stage="value")("第一行\n第二行")
    r = json.loads(log.read_text(encoding="utf-8"))
    assert (r["stage"], r["model"], r["head"], r["ok"]) == ("value", "gpt-6.2-sol", "第一行", True)
    assert (r["input_tokens"], r["cache_read_input_tokens"], r["output_tokens"]) == (600, 400, 100)
    assert r["cost_usd"] > 0


@pytest.mark.parametrize("status,err", [
    (401, claude_cli.NotAuthenticated), (403, claude_cli.NotAuthenticated),
    (400, claude_cli.ClaudeCliError), (402, claude_cli.ClaudeCliError)])
def test_不可重试的错误只发一次(status, err):
    post = Post(Resp({"error": {"message": "坏了"}}, status))
    with pytest.raises(err, match="坏了"):
        llm.make_client(model="deepseek-flash", runner=post, sleeper=lambda s: None)("x")
    assert len(post.calls) == 1


@pytest.mark.parametrize("status", [429, 500, 503])
def test_限流和服务端错误会重试(status):
    post = Post(Resp({"error": {"message": "忙"}}, status), Resp(responses("好了")))
    c = llm.make_client(model="gpt-6.2-sol", runner=post, sleeper=lambda s: None)
    assert c("x") == "好了" and c.transient_retries == 1


def test_超时默认不重试_点名才重试():
    import requests
    boom = requests.exceptions.ReadTimeout()
    post = Post(boom, Resp(responses()))
    with pytest.raises(claude_cli.ClaudeCliTimeout):
        llm.make_client(model="gpt-6.2-sol", runner=post)("x")
    post = Post(boom, Resp(responses("好")))
    assert llm.make_client(model="gpt-6.2-sol", runner=post, retry_timeout=True, sleeper=lambda s: None)("x") == "好"


@pytest.mark.parametrize("name,data,err", [
    ("gpt-6.2-sol", responses("半截", status="incomplete"), claude_cli.ClaudeCliError),
    ("gemini-3.8-flash", gemini("半截", finish="MAX_TOKENS"), claude_cli.ClaudeCliError),
    ("gemini-3.8-flash", {"promptFeedback": {"blockReason": "SAFETY"}}, claude_cli.ClaudeCliError),
    ("gpt-6.2-sol", responses("  "), claude_cli.NoAnswer),
    ("deepseek-flash", "<html>", claude_cli.NoAnswer)])
def test_截断_拦截_空答都不当成正文(name, data, err):
    with pytest.raises(err):
        llm.make_client(model=name, runner=Post(Resp(data)))("x")


def test_缺密钥_说清楚是哪一个(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    with pytest.raises(claude_cli.NotAuthenticated, match="DEEPSEEK_API_KEY"):
        llm.make_client(model="deepseek-flash", runner=Post(Resp(responses())))("x")


def test_运行前就查出缺哪些密钥(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    monkeypatch.delenv("GEMINI_API_KEY")
    assert llm.missing_keys(None) == []
    c = models.parse(None, ["collect=deepseek-flash", "default=gpt-6.2-sol"])
    assert llm.missing_keys(c) == ["DEEPSEEK_API_KEY"]


def test_claude子进程拿不到三家密钥(monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen.update(kw["env"])
        return type("P", (), {"stdout": "{}", "stderr": ""})()
    monkeypatch.setattr(claude_cli.subprocess, "run", fake_run)
    claude_cli._subprocess_runner(["claude"], "x", 1)
    assert not {"OPENAI_API_KEY", "GEMINI_API_KEY", "DEEPSEEK_API_KEY"} & set(seen)


def test_流水线按角色混用(tmp_path, monkeypatch):
    from ir_agent import full
    choice = models.parse(None, ["collect=deepseek-flash"])
    assert full._client_for(None, "x", role="collect", model=choice).share is False
    seen = {}
    monkeypatch.setattr(claude_cli, "make_client", lambda **kw: seen.update(kw) or "C")
    assert full._client_for(None, "x", model=choice) == "C" and seen["model"] == "sonnet"


def test_密钥带换行也能用_报错里不出现密钥(monkeypatch):
    import requests
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret\r\n")
    post = Post(Resp(responses()))
    llm.make_client(model="gpt-6.2-sol", runner=post)("x")
    assert post.calls[0]["headers"]["Authorization"] == "Bearer sk-secret"
    boom = requests.exceptions.InvalidHeader("Invalid header value 'Bearer sk-secret'")
    with pytest.raises(claude_cli.ClaudeCliError) as e:
        llm.make_client(model="gpt-6.2-sol", runner=Post(boom))("x")
    assert "sk-secret" not in str(e.value)


def test_过程说明不混进正文_多段之间换行():
    def msg(t, phase=None):
        m = {"type": "message", "content": [{"type": "output_text", "text": t}]}
        return {**m, "phase": phase} if phase else m
    data = {"status": "completed", "usage": {},
            "output": [msg("我先搜一下", "commentary"), msg("甲"), msg("乙", "final_answer")]}
    assert llm.make_client(model="gpt-6.2-sol", runner=Post(Resp(data)))("x") == "甲\n乙"


def test_额度用完不重试():
    post = Post(Resp({"error": {"message": "超额", "code": "insufficient_quota"}}, 429))
    with pytest.raises(claude_cli.ClaudeCliError, match="超额") as e:
        llm.make_client(model="gpt-6.2-sol", runner=post, sleeper=lambda s: None)("x")
    assert not isinstance(e.value, claude_cli.ClaudeCliTransient) and len(post.calls) == 1


def test_对方一直发空行保活_到总时限也算超时(monkeypatch):
    import requests

    from ir_agent.clients import http_base

    class Slow:
        status_code = 200
        closed = False

        def iter_content(self, chunk_size):
            while True:
                yield b"\n"

        def close(self):
            self.closed = True

    slow, ticks = Slow(), iter(range(0, 10_000, 100))
    monkeypatch.setattr(http_base.requests, "post", lambda *a, **kw: slow)
    monkeypatch.setattr(http_base.time, "monotonic", lambda: next(ticks))
    with pytest.raises(claude_cli.ClaudeCliTimeout):
        llm.make_client(model="deepseek-flash", timeout=900)("x")
    assert slow.closed


def test_默认发送读完整个回答(monkeypatch):
    from ir_agent.clients import http_base
    raw = ("\n\n" + json.dumps(responses("好"), ensure_ascii=False)).encode("utf-8")

    class Stream:
        status_code = 200

        def iter_content(self, chunk_size):
            yield raw[:7]
            yield raw[7:]

        def close(self):
            pass
    monkeypatch.setattr(http_base.requests, "post", lambda *a, **kw: Stream())
    assert llm.make_client(model="deepseek-flash")("x") == "好"
