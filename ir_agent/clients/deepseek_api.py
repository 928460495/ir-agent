"""DeepSeek：直连它的 Responses 接口。密钥取环境变量 `DEEPSEEK_API_KEY`。

联网用它自己的 `deepseek_web_search` / `deepseek_read_url`（通用名 `web_search` 在 flash 上会被忽略；
联网工具说明页只点名了 flash，v4-pro 上能不能用要拿真密钥试）。模型发起的搜索和读网页不另收费，只算 token。
"""
from __future__ import annotations

from datetime import datetime, timezone

from ir_agent.clients import http_base

KEY = "DEEPSEEK_API_KEY"
URL = "https://api.deepseek.com/responses"
# 美元 / 百万 token 的**非高峰价**：(输入, 缓存命中, 输出)；高峰加倍。2026-12-25 查自
# api-docs.deepseek.com/quick_start/pricing。
PRICES = {"deepseek-flash": (0.15, 0.003, 0.60), "deepseek-v4-pro": (0.66, 0.022, 1.98)}


def _peak(when: datetime) -> bool:
    """高峰：周一到周五 UTC 01–04 点、06–10 点。中国法定节假日实际按非高峰收，这里没扣，只会多估。"""
    t = when.astimezone(timezone.utc)
    return t.weekday() < 5 and (1 <= t.hour < 4 or 6 <= t.hour < 10)


def _request(prompt: str, model: str, key: str, web: bool):
    body = {"model": model, "input": prompt}
    if web:
        body["tools"] = [{"type": "deepseek_web_search"}, {"type": "deepseek_read_url"}]
    return URL, {"Authorization": f"Bearer {key}"}, body


def _cost(model: str, r: http_base.Reply, when: datetime) -> float | None:
    if model not in PRICES:
        return None
    inp, hit, out = PRICES[model]
    base = ((r.input_tokens + r.cache_write_tokens) * inp + r.cached_tokens * hit + r.output_tokens * out) / 1e6
    return base * (2 if _peak(when) else 1)


VENDOR = http_base.Vendor("DeepSeek", KEY, _request, http_base.read_responses, _cost)


def make_client(model: str, **kw):
    return http_base.build(VENDOR, model, **kw)
