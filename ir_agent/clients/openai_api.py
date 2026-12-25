"""GPT 系列：直连 OpenAI 的 Responses 接口。密钥取环境变量 `OPENAI_API_KEY`。"""
from __future__ import annotations

from datetime import datetime

from ir_agent.clients import http_base

KEY = "OPENAI_API_KEY"
URL = "https://api.openai.com/v1/responses"
# 美元 / 百万 token：(输入, 缓存命中, 缓存写入, 输出)。2026-12-25 查自
# developers.openai.com/api/docs/pricing。超过 27.2 万输入 token 整次按长上下文价。
PRICES = {"gpt-6.3-astra": (8.0, 0.40, 10.0, 40.0), "gpt-6.2-sol": (2.0, 0.10, 2.50, 10.0),
          "gpt-6.1-terra": (1.0, 0.05, 1.25, 5.0), "gpt-6-luna": (0.10, 0.01, 0.125, 0.50)}
LONG_FROM = 272_000
SEARCH_USD = 0.01          # 联网搜索每次


def _request(prompt: str, model: str, key: str, web: bool):
    body = {"model": model, "input": prompt, "store": False, "reasoning": {"effort": http_base.EFFORT}}
    if web:
        body["tools"] = [{"type": "web_search"}]       # 自带打开网页
    return URL, {"Authorization": f"Bearer {key}"}, body


def _cost(model: str, r: http_base.Reply, when: datetime) -> float | None:
    if model not in PRICES:
        return None
    inp, hit, write, out = PRICES[model]
    if r.total_input > LONG_FROM:
        inp, hit, write, out = inp * 2, hit * 2, write * 2, out * 1.5
    return ((r.input_tokens * inp + r.cached_tokens * hit + r.cache_write_tokens * write
             + r.output_tokens * out) / 1e6 + r.searches * SEARCH_USD)


VENDOR = http_base.Vendor("OpenAI", KEY, _request, http_base.read_responses, _cost)


def make_client(model: str, **kw):
    return http_base.build(VENDOR, model, **kw)
