"""材料复用缓存（2026-12-21，spec shared-materials-cache）。

同一组里的撰写者、审核者、辩论各方拿的是同一份材料，却各开各的会话、每次整份重发：NVDA-1221 不联网
调用的输入 78% 是重复的。直接开缓存读不回来（整段提示词是一块），要让材料自成一段：先开一个**只放材料**
的会话，之后每次从它分叉提问，材料按缓存价读回。

**只共享调用方登记过的资料段**（事实、证据、公告正文、简报……）。任务指令与输出格式必须留在各角色自己的
提示词里：曾改成自动比对「两边逐字相同的段」，判断项审核者的材料里含整份填写提示词，结果把「硬性要求」
和行格式也搬进了「先只回答好」那一轮（终审 2026-12-21 I1）。

三条不变：
- **内容一字不少**：材料块逐字出现且只出现一次才剪，原位换成占位；去掉开头那句 `GO`、占位换回原文，
  就等于原提示词。剪不干净就整份发送。
- **角色互相看不到**：每次都从材料会话分叉，不接任何人（包括自己上一轮）的对话 —— 审核者每轮重新看。
- **出错不影响结果**：会话开不成、失效就退回整份发送；额度用尽、登录过期、超时照旧原样抛出。
"""
from __future__ import annotations

import sys
from contextlib import nullcontext

from ir_agent.clients.claude_cli import SessionGone

MIN_TOTAL = 20_000      # 材料合计不足这么多字不值得开会话（开一次要按 1.25 倍写入）
# 分叉提示词的开头：开会话那一轮说的是「先只回答好」，这里要明说现在做事
GO = "（材料已给全，见上文。现在执行下面的任务。）\n\n"


def marker(i: int) -> str:
    return f"（材料 {i}：全文见上文）"


def cut(prompt: str, blocks: list[str]) -> str | None:
    """把各材料块从提示词里剪掉、换成占位。任何一块不是恰好出现一次、块之间有重叠、或提示词里本来就有
    占位字样，都返回 None（整份发送）。"""
    if not blocks or any(marker(i) in prompt for i in range(1, len(blocks) + 1)):
        return None
    spans = []
    for i, b in enumerate(blocks, 1):
        at = prompt.find(b)
        if not b or at < 0 or prompt.find(b, at + 1) >= 0:
            return None
        spans.append((at, at + len(b), i))
    spans.sort()
    if any(x[1] > y[0] for x, y in zip(spans, spans[1:])):
        return None
    out, pos = [], 0
    for lo, hi, i in spans:
        out += [prompt[pos:lo], marker(i)]
        pos = hi
    return "".join(out) + prompt[pos:]


def is_shared(client) -> bool:
    return isinstance(client, Shared)


def wrap(client, blocks: list[str]):
    """用法与 `client` 相同的客户端；没开共享、或材料太少时原样返回 `client`。花费与次数记在 `client` 上。"""
    inner = client.inner if is_shared(client) else client
    blocks = [b for b in blocks if b and b.strip()]
    if not getattr(inner, "share", False) or sum(map(len, blocks)) < MIN_TOTAL:
        return client
    return Shared(inner, blocks)


class Shared:
    def __init__(self, inner, blocks: list[str]):
        self.inner, self.blocks, self.warned = inner, list(blocks), False

    def __getattr__(self, name):             # total_cost_usd、calls 等一律看原客户端
        if name in ("inner", "blocks", "warned"):
            raise AttributeError(name)
        return getattr(self.inner, name)

    def _opening(self) -> str:
        return ("下面是后续任务要用的材料。先只回答「好」，不要做别的。\n\n"
                + "\n\n".join(f"==== 材料 {i} ====\n{b}" for i, b in enumerate(self.blocks, 1)))

    def __call__(self, prompt: str) -> str:
        bases, key = self.inner.bases, tuple(self.blocks)
        tail = cut(prompt, self.blocks)
        if tail is None and not self.warned:
            self.warned = True               # 升级环节本来就有角色看不到全部材料；别的环节出现就是登记错了
            print("这次整份发送：提示词里没有逐字含全部材料", file=sys.stderr)
        if tail is None or bases.get(key) is False:
            return self.inner(prompt)
        try:
            with getattr(self.inner, "lock", None) or nullcontext():      # 几章同时要用时，等第一个开好，不各开一份
                if key not in bases:         # 用到才开；同一客户端、同一组材料只开一次
                    bases[key] = self.inner.open_base(self._opening())
                elif bases[key] is False:    # 等的时候别人已经开失败
                    raise SessionGone("本组材料会话已判定不可用")
            return self.inner.fork(GO + tail, bases[key])
        except SessionGone as e:
            bases[key] = False
            print(f"材料会话不可用，本组改为整份发送：{str(e)[:120]}", file=sys.stderr)
            return self.inner(prompt)
