"""模型入口的分发（2026-12-25）：按模型名决定走哪一家，各家各有一个文件。

名字以 `gpt-` 开头走 OpenAI，`gemini-` 走 Google，`deepseek-` 走 DeepSeek，其余照旧交给 `claude -p`。
所以换模型不用新参数：`--model deepseek-flash`、`--model-for collect=gemini-3.8-flash` 即可，不同角色可以混用。
"""
from __future__ import annotations

import os

from ir_agent import models
from ir_agent.clients import claude_cli, deepseek_api, gemini_api, openai_api

VENDORS = {"openai": openai_api, "gemini": gemini_api, "deepseek": deepseek_api}
_PREFIX = {"gpt-": "openai", "gemini-": "gemini", "deepseek-": "deepseek"}


def provider(model: str | None) -> str:
    return next((v for p, v in _PREFIX.items() if str(model or "").startswith(p)), "claude")


def make_client(model: str | None = None, **kw):
    """参数同 `claude_cli.make_client`。"""
    who = provider(model)
    if who == "claude":
        return claude_cli.make_client(model=model, **kw)
    return VENDORS[who].make_client(model=model, **kw)


def missing_keys(choice) -> list[str]:
    """本次选到的模型里缺哪些密钥环境变量。开跑前查，免得取完数才发现调不了模型。"""
    need = {VENDORS[w].KEY for role in models.DEFAULTS
            if (w := provider(models.resolve(choice, role))) != "claude"}
    return sorted(k for k in need if not os.environ.get(k))
