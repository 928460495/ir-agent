"""角色 → 模型（2026-12-21，spec cost-and-nvda1221-fixes）。

只分三个角色，因为只有这两处值得和其余不同：
- `collect`：联网采集。文章由代码重新打开、数字由代码在原文里核对、因子结论还有不联网的审核者 —— 错了
  抓得住，适合便宜模型。**方法论预研也联网，但它是分析，归 `default`。**
- `judgment`：阶段③ 判断项的撰写与审核。稳态毛利率、成本涨幅这类取值直接决定每股价值，适合更强的模型。
- `default`：其余（定性撰写与审核、辩论、简报、研报）。审核是质量来源，不降档。

**默认表现在全是 sonnet**：改表之前要先试跑达标（spec 第四节）。

优先级：`--model-for 角色=模型` > `--model` > 默认表。
"""
from __future__ import annotations

from dataclasses import dataclass, field

# 材料复用缓存（`shared`，2026-12-21）默认开不开；对照试跑达标后再改成 True
SHARE_DEFAULT = False

DEFAULTS = {"collect": "sonnet", "judgment": "sonnet", "default": "sonnet"}


@dataclass(frozen=True)
class Plan:
    """命令行给了 `--model-for` 时的选择；没给时沿用旧的 `str | None`。"""
    all_: str | None = None
    overrides: dict = field(default_factory=dict)
    share: bool | None = None            # --share-materials；随模型选择一起传，免得各阶段函数再加一个参数


def parse(model: str | None, items: list[str] | None, share: bool | None = None):
    """`--model` 与若干 `--model-for 角色=模型` → 交给各阶段的 `model` 实参。写错抛 ValueError。"""
    if not items:
        return model if share is None else Plan(model, {}, share)
    out: dict[str, str] = {}
    for x in items:
        role, eq, name = (s.strip() for s in x.partition("="))
        if not eq or not name or role not in DEFAULTS:
            raise ValueError(f"「{x}」读不懂：要写成 角色=模型，角色只能是 {'、'.join(DEFAULTS)}（如 collect=haiku）")
        out[role] = name
    return Plan(model, out, share)


def shares(choice) -> bool:
    """本次是否复用材料缓存：命令行说了算，没说按默认。"""
    s = choice.share if isinstance(choice, Plan) else None
    return SHARE_DEFAULT if s is None else s


def resolve(choice, role: str) -> str:
    """某角色本次实际用的模型名。未知角色抛 KeyError —— 拼错了不能悄悄落到默认模型。"""
    base = DEFAULTS[role]
    if isinstance(choice, Plan):
        return choice.overrides.get(role) or choice.all_ or base
    return choice or base
