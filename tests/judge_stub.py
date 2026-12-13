"""脚本化的假审核者（子项目二测试共用）。

从提示词里读出代码生成的清单（`- [类别] 条目` 行），按给定规则逐条作答。
不调模型。"""
from __future__ import annotations

import re

# 清单行可带编号前缀 `[R3] `（2026-12-13 编号作答）；假审核者默认仍按名字作答，`ids=True` 时按编号作答。
_ITEM = re.compile(r"^- (?:\[(R\d+)\] )?\[([^\]\s]{1,4})\] (.+)$", re.M)


def items(prompt: str) -> list[tuple[str, str]]:
    # 条目块到下一个「空行 + **标题**」为止（方法论审核与判断项审核共用）。
    head = prompt.split("**必须逐条作答的条目**")[-1].split("\n\n**")[0]
    return [(k, s) for _, k, s in _ITEM.findall(head)]


def item_ids(prompt: str) -> dict[tuple[str, str], str]:
    head = prompt.split("**必须逐条作答的条目**")[-1].split("\n\n**")[0]
    return {(k, s): i for i, k, s in _ITEM.findall(head) if i}


class Judge:
    """`levels`：{(类别, 条目) 或 类别: 结论}；没列的答「通过」。可给多轮剧本
    `script=[levels_1, levels_2, ...]`，第 n 次调用用第 n 份（用完沿用最后一份）。"""

    def __init__(self, *script, skip=(), suggest=True, extra=(), sentences={}, ids=False):
        self.script = list(script) or [{}]
        self.extra = list(extra)       # 原样附在回答末尾的行（如「补充：…」）
        self.skip = set(skip)          # 故意漏答的条目
        self.suggest = suggest         # 致命时附「建议：…」（规则要求必写）
        self.sentences = sentences     # {(类别, 条目) 或 类别: (句号, …)}；致命时写「句：S2,S5」
        self.ids = ids                 # 按清单编号作答（`R3：通过`）
        self.prompts: list[str] = []

    def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        levels = self.script[min(len(self.prompts), len(self.script)) - 1]
        out = []
        for k, s in items(prompt):
            if (k, s) in self.skip:
                continue
            lv = levels.get((k, s), levels.get(k, "通过"))
            why = "" if lv == "通过" else f"理由：{k}{s}"
            sent = self.sentences.get((k, s), self.sentences.get(k))
            if lv == "致命" and sent:
                why += "　句：" + ",".join(f"S{n}" for n in sent)
            if lv == "致命" and self.suggest:
                why += f"　建议：改{k}{s}"
            head = item_ids(prompt).get((k, s)) if self.ids else None
            out.append((f"{head}：{lv}　{why}" if head else f"[{k}] {s}：{lv}　{why}").rstrip())
        return "\n".join(out + self.extra)
