"""材料复用缓存（2026-12-21，spec shared-materials-cache）。

同一组里的撰写者、审核者、辩论各方拿的是同一份材料，却各开各的会话、每次整份重发：NVDA-1221 不联网
调用的输入 78% 是重复的。直接开缓存读不回来（整段提示词是一块），要让材料自成一段：先开一个**只放材料**
的会话，之后每次从它分叉提问，材料按缓存价读回。

三条不变：
- **内容一字不少**：材料块逐字出现且只出现一次才剪，原位换成占位；占位换回原文等于原提示词。剪不干净
  就整份发送。
- **角色互相看不到**：每次都从材料会话分叉，不接任何人（包括自己上一轮）的对话 —— 审核者每轮重新看。
- **出错不影响结果**：会话开不成、失效就退回整份发送；额度用尽、登录过期、超时照旧原样抛出。
"""
from __future__ import annotations

import sys

from ir_agent.clients.claude_cli import SessionGone

MIN_TOTAL = 20_000      # 材料合计不足这么多字不值得开会话（开一次要按 1.25 倍写入）
MIN_BLOCK = 400         # 自动比对时忽略的零碎段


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


def common(a: str, b: str) -> list[str]:
    """`a` 里与 `b` 逐字相同的极大整行连续段（不短于 `MIN_BLOCK` 字），按在 `a` 里的顺序。"""
    lines, out, i = a.split("\n"), [], 0

    def hit(n: int) -> bool:
        return i + n <= len(lines) and "\n".join(lines[i:i + n]) in b
    while i < len(lines):
        if not lines[i].strip() or not hit(1):
            i += 1
            continue
        lo, hi = 1, 2
        while hit(hi):                       # 倍增找上界，再二分
            lo, hi = hi, hi * 2
        while hi - lo > 1:
            m = (lo + hi) // 2
            lo, hi = (m, hi) if hit(m) else (lo, m)
        s = "\n".join(lines[i:i + lo]).strip("\n")
        if len(s) >= MIN_BLOCK:
            out.append(s)
        i += lo
    return out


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
        self.inner, self.blocks = inner, list(blocks)

    def __getattr__(self, name):             # total_cost_usd、calls 等一律看原客户端
        if name in ("inner", "blocks"):
            raise AttributeError(name)
        return getattr(self.inner, name)

    def _opening(self) -> str:
        return ("下面是后续任务要用的材料。先只回答「好」，不要做别的。\n\n"
                + "\n\n".join(f"==== 材料 {i} ====\n{b}" for i, b in enumerate(self.blocks, 1)))

    def __call__(self, prompt: str) -> str:
        bases, key = self.inner.bases, tuple(self.blocks)
        tail = cut(prompt, self.blocks)
        if tail is None or bases.get(key) is False:
            return self.inner(prompt)
        try:
            if key not in bases:             # 用到才开；同一客户端、同一组材料只开一次
                bases[key] = self.inner.open_base(self._opening())
            return self.inner.fork(tail, bases[key])
        except SessionGone as e:
            bases[key] = False
            print(f"材料会话不可用，本组改为整份发送：{str(e)[:120]}", file=sys.stderr)
            return self.inner(prompt)
