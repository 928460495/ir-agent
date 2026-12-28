"""角色 → 模型（2026-12-21，spec cost-and-nvda1221-fixes；2026-12-22，spec model-roles-final-review）。

只有这几处值得和其余不同：
- `collect`：联网采集。文章由代码重新打开、数字由代码在原文里核对、因子结论还有不联网的审核者 —— 错了
  抓得住，适合便宜模型。**方法论预研也联网，但它是分析，归 `default`。**
- `judgment`：阶段③ 判断项的撰写与审核。稳态毛利率、成本涨幅这类取值直接决定每股价值，适合更强的模型。
- `patch`：阶段④ 辩论回写时按意见改句子（终审查出致命后的那一轮不归它，由 `default` 改）。每次重读十几万 token、只写几句，且有审核者复查，适合便宜模型。
- `disclosed`：把公司公告里已公布的事项整理成行（2026-12-24）。原文、数字、方向都由代码再核，适合便宜模型。
- `peers`：可比公司按主营业务归类（2026-12-24）。一次短调用，每家都由代码核对，适合便宜模型。
- `read`：逐份阅读长资料、挑原句（2026-12-28）。每句由代码在原文里核对，抄错的删掉；漏挑的查不出来，所以不用最便宜的。
- `final_judgment` / `final_report`：判断项、研报的终审，各跑一次、之后只剩人看，用最强的模型。写 `none` 关闭。
- `default`：其余（定性撰写与审核、辩论、简报、研报首稿）。审核是质量来源，不降档。

2026-12-22 试跑（NVDA）：`patch` 用 haiku 达标（回写 $1.22 对 $2.51，三轮、无争议），已改默认；`collect` 用 haiku
没达标（因子合计 $1.49 对 $1.93，只省两成多，耗时近三倍），仍用 sonnet。终审用 opus 已对照过（同一份提示词，Sonnet 查不出 Opus 那几条）。

优先级：`--model-for 角色=模型` > `--model` > 默认表。**`--model` 不影响终审** ——「整体换成 sonnet」不该把最后一关
悄悄降级，要换只能点名。
"""
from __future__ import annotations

from dataclasses import dataclass, field

# 材料复用缓存（`shared`，2026-12-21）默认开不开；对照试跑达标后再改成 True
SHARE_DEFAULT = False

DEFAULTS = {"collect": "sonnet", "judgment": "sonnet", "patch": "haiku", "disclosed": "haiku", "peers": "haiku", "read": "sonnet", "default": "sonnet",
            "final_judgment": "opus", "final_report": "opus"}
FINAL_ROLES = ("final_judgment", "final_report")
REFILLED = "Haiku 漏采，由 Sonnet 补采"    # 补采到的因子在说明里带这句（gaps.collect 写、full 计数）
OFF = "none"                             # 只对终审角色有效：这一道不跑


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
        if name.lower() == OFF:
            if role not in FINAL_ROLES:
                raise ValueError(f"「{x}」：只有终审能关闭（{'、'.join(FINAL_ROLES)}），{role} 不能写 {OFF}")
            name = OFF
        out[role] = name
    return Plan(model, out, share)


def shares(choice) -> bool:
    """本次是否复用材料缓存：命令行说了算，没说按默认。"""
    s = choice.share if isinstance(choice, Plan) else None
    return SHARE_DEFAULT if s is None else s


def resolve(choice, role: str) -> str:
    """某角色本次实际用的模型名（终审关闭时是 `none`）。未知角色抛 KeyError —— 拼错了不能悄悄落到默认模型。"""
    base = DEFAULTS[role]
    if role in FINAL_ROLES:
        return (choice.overrides.get(role) if isinstance(choice, Plan) else None) or base
    if isinstance(choice, Plan):
        return choice.overrides.get(role) or choice.all_ or base
    return choice or base


def enabled(choice, role: str) -> bool:
    """这一道终审跑不跑。"""
    return resolve(choice, role) != OFF


def weak(choice, role: str) -> bool:
    """该角色用的是便宜模型（haiku）吗 —— 是的话，代码发现没采到的部分由强模型补采。"""
    return "haiku" in resolve(choice, role).lower()
