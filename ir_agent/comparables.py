"""从行业同业中挑选**可比公司** —— 同业不等于可比。

行业成分可以有几十家（白酒 18 家，汽车零部件 94 家），但真实研报的可比表
只列五到八家。首钢那份首次覆盖报告列了 6 家。这不是排版取舍:

  · 可比公司的用途是**估值坐标**。规模差两个数量级的公司，PE/PB 不可比 ——
    龙头有流动性溢价和确定性溢价，小市值公司有壳价值和成长期权。
  · 每多一家可比公司要多跑一遍完整取数流程（财报 + 行情 + 交叉验证）。
    18 家要几分钟，而其中十几家对结论没有贡献。

挑选规则: **按市值排序后取标的的近邻**。既处理标的是龙头的情形（取次大的
几家），也处理标的居中的情形（两边各取几家）。取市值最大的 N 家是错的 ——
标的自己若是小市值公司，拿它和一堆龙头比分位数，结论只会是「垫底」，
而那反映的是规模差异，不是经营差异。

行情用腾讯接口批量取（一次调用拿全部同业市值），这一步很便宜；贵的是
之后对选中的少数几家做完整取数。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

import requests

from ir_agent.market import quote_symbol
from ir_agent.sources.quotes import ParseError, parse_tencent_quote

URL = "http://qt.gtimg.cn/q={symbols}"
TIMEOUT = 15
BATCH = 40                       # 单次请求的代码数上限，超出分批

DEFAULT_N = 6                    # 可比公司家数，与卖方研报惯例一致


class NoComparables(Exception):
    """一家可比公司都挑不出来。"""


@dataclass(frozen=True)
class Sized:
    code: str
    name: str
    market_cap: Decimal


def fetch_caps(codes: list[str],
               session: requests.Session | None = None) -> tuple[list[Sized],
                                                                 list[tuple[str, str]]]:
    """批量取市值。返回 (成功, [(代码, 原因)])。

    单家解析失败不影响其余 —— 停牌、退市、代码变更都会让某一条为空，
    为此放弃整批是不必要的。
    """
    s = session or requests
    ok: list[Sized] = []
    bad: list[tuple[str, str]] = []

    for i in range(0, len(codes), BATCH):
        chunk = codes[i:i + BATCH]
        try:
            resp = s.get(URL.format(symbols=",".join(
                quote_symbol(c) for c in chunk)), timeout=TIMEOUT)
            resp.raise_for_status()
            resp.encoding = "gbk"
            payload = resp.text
        except Exception as e:                          # noqa: BLE001
            bad.extend((c, f"行情批次失败（{e.__class__.__name__}）") for c in chunk)
            continue

        # 响应是 v_sh600519="…"; v_sz000858="…"; 的串联
        parts = [p for p in payload.split(";") if "=" in p]
        by_code: dict[str, str] = {}
        for p in parts:
            for c in chunk:
                if f"_{quote_symbol(c)}=" in p:
                    by_code[c] = p
                    break
        for c in chunk:
            raw = by_code.get(c)
            if raw is None:
                bad.append((c, "行情响应中无此代码"))
                continue
            try:
                q = parse_tencent_quote(raw)
            except ParseError as e:
                bad.append((c, f"行情解析失败: {e}"))
                continue
            cap = q.get("market_cap")
            if cap is None or cap <= 0:
                bad.append((c, "无总市值"))
                continue
            ok.append(Sized(c, q.get("name") or c, cap))
    return ok, bad


@dataclass
class Selection:
    target: str
    chosen: list[Sized]
    universe: int
    dropped: list[tuple[str, str]]
    target_cap: Decimal | None = None
    how: dict[str, str] = field(default_factory=dict)     # 代码 → 业务关系或「按市值补足」；空 = 只按市值选的
    why: dict[str, str] = field(default_factory=dict)     # 代码 → 归类的一句依据
    note: str = ""                                        # 补足了几家、归类没有成功

    def rows(self) -> list[dict]:
        """给网站的可比名单：业务关系、为什么选。只按市值选的没有这两项。"""
        return [{"code": s.code, "name": s.name, "relation": self.how.get(s.code, ""),
                 "why": self.why.get(s.code, "")} for s in self.chosen]

    @property
    def codes(self) -> list[str]:
        return [s.code for s in self.chosen]

    def summary(self) -> str:
        yi = lambda v: f"{v / Decimal('1e8'):,.0f} 亿"      # noqa: E731
        from ir_agent.peer_match import RULE_NOTE
        rule = "先按主营业务、再按市值远近" if self.how else "按市值就近"
        lines = ([RULE_NOTE] if self.how else []) + [
            f"可比公司 {len(self.chosen)} 家（自 {self.universe} 家同业中{rule}选取）"] + ([self.note] if self.note else [])
        if self.target_cap is not None:
            lines.append(f"  标的市值 {yi(self.target_cap)}")
        for s in self.chosen:
            tail = "：".join(x for x in (self.how.get(s.code, ""), self.why.get(s.code, "")) if x)
            lines.append(f"  · {s.name}（{s.code}） {yi(s.market_cap)}" + (f"　{tail}" if tail else ""))
        for code, why in self.dropped[:4]:
            lines.append(f"  – 未取市值 {code}: {why}")
        if len(self.dropped) > 4:
            lines.append(f"  – 另有 {len(self.dropped) - 4} 家未取到市值")
        return "\n".join(lines)


    def for_prompt(self) -> str:
        """给模型看的：只列名字，不给市值。

        同业市值没有进事实账本（它们不是标的的财务事实），写进提示词就是
        一批不可引用的裸数字。模型需要知道的是「和谁比、按什么规则选的」，
        这两件事不需要数字。
        """
        if self.how:
            names = "、".join(f"{s.name}（{self.how[s.code]}）" for s in self.chosen)
            return (f"可比公司先按主营业务是否相同、再按市值远近选取，依次为：{names}。\n"
                    "  （标「按市值补足」的业务不同，只作规模参照，不能当同业务公司比较）")
        names = "、".join(s.name for s in self.chosen)
        # 同业总数也不写 —— 它同样没有对应的账本事实（industry.peer_count
        # 统计的是「有营收数据的家数」，与这里的同业总数不是一回事）
        return (f"可比公司自同业中按市值就近选取，依次为：{names}。\n"
                "  （按市值就近而非取最大者 —— 规模差两个数量级的 PE/PB 不可比）")


def nearest(sized: list[Sized], target: str,
            n: int = DEFAULT_N) -> tuple[list[Sized], Sized | None]:
    """按市值排序后取标的的 n 家近邻（标的取不到市值时取最大的 n 家）。"""
    ordered = sorted(sized, key=lambda s: s.market_cap, reverse=True)
    me = next((s for s in ordered if s.code == target), None)
    others = [s for s in ordered if s.code != target]
    if me is None:
        return others[:n], None
    idx = ordered.index(me)
    # 以标的为中心向两侧扩张，先近后远
    chosen = sorted(others, key=lambda s: abs(ordered.index(s) - idx))[:n]
    chosen.sort(key=lambda s: s.market_cap, reverse=True)
    return chosen, me


def select(peers, n: int = DEFAULT_N,
           session: requests.Session | None = None, match=None) -> Selection:
    """从 Peers 中挑出 n 家市值近邻。

    标的自身取不到市值时退化为「取市值最大的 n 家」并在摘要中说明 ——
    没有基准就没有「就近」，此时行业龙头是次优的坐标系。

    `match`：有市值的同业（含标的）→ 按主营业务的归类（`peer_match.Match`）或 None；None 时只按市值。
    """
    codes = [peers.target] + peers.codes
    sized, bad = fetch_caps(codes, session=session)
    if not sized:
        raise NoComparables(f"{peers.target}: 同业市值全部取不到，无法挑选可比公司")

    chosen, me = nearest(sized, peers.target, n)
    if not chosen:
        raise NoComparables(f"{peers.target}: 剔除后无可比公司")
    sel = Selection(target=peers.target, chosen=chosen,
                    universe=len(peers.members), dropped=bad,
                    target_cap=me.market_cap if me else None)
    return by_business(sel, sized, match(sized) if match else None, n)


def by_business(sel: Selection, sized: list[Sized], m, n: int = DEFAULT_N, *, pool: list[Sized] | None = None) -> Selection:
    """按主营业务归类重选；没归过类（None）时原样返回。A 股、美股共用。"""
    if m is None:
        return sel
    from ir_agent import peer_match

    me = Sized(sel.target, sel.target, sel.target_cap or Decimal(0))
    sel.chosen, sel.how, sel.note = peer_match.choose(me, sized, m, n, pool=pool)
    sel.why = {c: m.cls[c][1] for c in sel.how if c in m.cls}
    return sel
