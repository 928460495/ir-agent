"""Gemini：直连 Google 的 generateContent 接口。密钥取环境变量 `GEMINI_API_KEY`。

联网用 `google_search` + `url_context`。搜索结果里的网址是 Google 的跳转链接，流水线要按原网址
重新打开核对，所以回答里出现的跳转链接在这里换回原网址。
"""
from __future__ import annotations

import dataclasses
import re
from datetime import date, datetime

import requests

from ir_agent.clients import http_base

KEY = "GEMINI_API_KEY"
URL = "https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent"
# 美元 / 百万 token：(输入, 缓存命中, 输出)。2026-12-25 查自 ai.google.dev/gemini-api/docs/pricing。
# 3.8 / 3.6 flash 从 2027-01-01 起翻倍；3.1 pro 输入超过 20 万 token 整次按高价。
PRICES = {"gemini-4-argon": (4.0, 0.20, 20.0), "gemini-3.8-flash": (0.75, 0.075, 3.75),
          "gemini-3.6-flash": (0.75, 0.075, 3.75), "gemini-3.5-flash-lite": (0.30, 0.03, 2.50),
          "gemini-3.1-pro-preview": (2.0, 0.20, 12.0)}
_DOUBLES_2027 = ("gemini-3.8-flash", "gemini-3.6-flash")
SEARCH_USD = 0.014         # 每条搜索查询；每月前 5000 条免费，这里不扣，只会多估
_JUMP = re.compile(r"https://vertexaisearch\.cloud\.google\.com/grounding-api-redirect/[A-Za-z0-9_\-=]+")


def _request(prompt: str, model: str, key: str, web: bool):
    body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"thinkingConfig": {"thinkingLevel": http_base.EFFORT}}}
    if web:
        body["tools"] = [{"google_search": {}}, {"url_context": {}}]
    return URL.format(model), {"x-goog-api-key": key}, body


def _read(data: dict) -> http_base.Reply:
    u = data.get("usageMetadata") or {}
    cached = int(u.get("cachedContentTokenCount") or 0)
    total = int(u.get("promptTokenCount") or 0) + int(u.get("toolUsePromptTokenCount") or 0)
    r = http_base.Reply(input_tokens=max(0, total - cached), cached_tokens=cached,
                        output_tokens=int(u.get("candidatesTokenCount") or 0)
                        + int(u.get("thoughtsTokenCount") or 0))
    blocked = (data.get("promptFeedback") or {}).get("blockReason")
    if blocked:
        r.problem = f"提示词被拦截（{blocked}）"
        return r
    cand = (data.get("candidates") or [{}])[0]
    parts = (cand.get("content") or {}).get("parts") or []
    r.text = "".join(str(p.get("text") or "") for p in parts if not p.get("thought"))
    r.searches = len((cand.get("groundingMetadata") or {}).get("webSearchQueries") or [])
    finish = cand.get("finishReason")
    if finish and finish != "STOP":
        r.problem = f"回答没写完（{finish}）"
    return r


def _cost(model: str, r: http_base.Reply, when: datetime) -> float | None:
    if model not in PRICES:
        return None
    inp, hit, out = PRICES[model]
    if model in _DOUBLES_2027 and when.date() >= date(2027, 1, 1):
        inp, hit, out = inp * 2, hit * 2, out * 2
    if model == "gemini-3.1-pro-preview" and r.total_input > 200_000:
        inp, hit, out = 4.0, 0.40, 18.0
    return ((r.input_tokens * inp + r.cached_tokens * hit + r.output_tokens * out) / 1e6
            + r.searches * SEARCH_USD)


def _follow(url: str) -> str:
    """跳转链接 → 原网址；取不到就原样留着（后面核对打不开，那一条按规则作废）。"""
    try:
        return requests.head(url, allow_redirects=False, timeout=10).headers.get("location") or url
    except requests.exceptions.RequestException:
        return url


VENDOR = http_base.Vendor("Gemini", KEY, _request, _read, _cost)


def make_client(model: str, resolve=_follow, **kw):
    def finish(text: str) -> str:
        real = {u: resolve(u) for u in set(_JUMP.findall(text))}
        return _JUMP.sub(lambda m: real[m.group(0)], text)
    return http_base.build(dataclasses.replace(VENDOR, finish=finish), model, **kw)
