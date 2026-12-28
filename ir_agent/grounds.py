"""某句话在写作材料里有没有依据：由代码逐段去找，不靠模型回忆。

2026-12-28 可口可乐第二次对比试跑：辩论把「模拟里营收增速与毛利率的相关系数取零」「每股价值与上一版不同，
差异见附录」判成无据、删掉了，两句在估值说明和附录里都有原话。按字面相近找，只提供原话；算不算依据由裁决者说明。"""
from __future__ import annotations

import re

from ir_agent.citation import REF_RE

NEAR = 0.5                    # 半句话里的相邻两字有这么多出现在同一段材料里，就把那段原话拿出来
MIN = 6                       # 少于六个字的半句不单独找
_CUT = re.compile(r"[。；！？\n]")
_CLAUSE = re.compile(r"[，,。；;：:！？!?\n|]")


def _pairs(s: str) -> set[str]:
    t = "".join(re.findall(r"[\u4e00-\u9fffA-Za-z]", REF_RE.sub("", s)))
    return {t[i:i + 2] for i in range(len(t) - 1)}


class Sources:
    """写作时用到的全部材料，切成一段段备查。"""

    def __init__(self, text: str) -> None:
        self.units = [(u.strip(), p) for u in dict.fromkeys(_CUT.split(text)) if len(p := _pairs(u)) >= 4]

    def find(self, passage: str) -> list[str]:
        """每个半句最接近的那段原话；超过三分之一的半句找不到，就算没有依据，返回空。"""
        out, total = [], 0
        for c in _CLAUSE.split(passage):
            want = _pairs(c)
            if len(want) < MIN - 1:
                continue
            total += 1
            best = max(self.units, key=lambda u: len(want & u[1]), default=None)
            if best is not None and len(want & best[1]) >= NEAR * len(want):
                out.append(best[0])
        return list(dict.fromkeys(out)) if len(out) * 3 >= total * 2 else []


def kept(old: str, text_sents: list[str]) -> bool:
    """改稿之后这句话还在不在（改写过也算）。"""
    want = _pairs(old)
    return not want or any(len(want & _pairs(s)) >= 0.3 * len(want) for s in text_sents)
