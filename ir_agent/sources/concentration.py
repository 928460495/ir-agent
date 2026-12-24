"""客户与供应商集中度：前五名合计、关联方、第一大（A 股年报）。

每个数都带**分母**，分母不同不能互比。「没有取到」不能读成「不集中」。只提供材料，不下判断，也不让流程停下。
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

from ir_agent.ledger import Fact, Method

SIDES = ("客户", "供应商")
FOUND, MISSING = "有数字", "没有取到"
TOP5, RELATED, FIRST = "前五名合计", "前五名中的关联方", "第一大"
_SIDE_KEY = {"客户": "customer", "供应商": "supplier"}
_WHO_KEY = {TOP5: "top5", RELATED: "related", FIRST: "first"}


@dataclass(frozen=True)
class Share:
    side: str
    who: str
    pct: Decimal                 # 小数：0.297
    base: str                    # 分母，照公司的说法


@dataclass
class Concentration:
    rows: list[Share] = field(default_factory=list)

    def state(self, side: str) -> str:
        return FOUND if any(x.side == side for x in self.rows) else MISSING


# ---------- A 股年报 ----------

_N = r"(\d+(?:\.\d+)?)"
_AMT = r"[\d,.]+(?:亿|万|百万|千)?元"
_WORD = {"客户": ("销售", r"(年度销售总额|营业收入|(?:全年|年度)?销售总额)"),
         "供应商": ("采购", r"(年度采购总额|全年采购总额|(?:本)?年采购总额)")}


def _annual_patterns(side: str) -> list[tuple[re.Pattern, tuple[str, str]]]:
    act, base = _WORD[side]
    five = rf"前(?:五|5)(?:名|大){side}"
    return [
        # 沪市：「前五名客户销售额…万元，占年度销售总额29.71%；其中前五名客户销售额中关联方销售额…占年度销售总额0」
        (re.compile(rf"{five}{act}额{_AMT}，占{base}{_N}%[；;]其中{five}{act}额中关联方{act}额{_AMT}，占(?:{base[1:-1]}){_N}"), (TOP5, RELATED)),
        (re.compile(rf"{five}{act}额{_AMT}，占{base}{_N}%"), (TOP5, "")),
        # 深市的表：标签与数字各占一格
        (re.compile(rf"{five}合计{act}金额占{base}比例{_N}%(?:{five}{act}额中关联方{act}额占(?:{base[1:-1]})比例{_N}%)?"), (TOP5, RELATED)),
        # 同时在香港上市的：「本集团对前五大客户的收入合计为…，占本集团营业收入的59.5%。其中，本集团对关联方的收入为…」
        (re.compile(rf"{five}的(?:收入|销售额|采购额)合计为{_AMT}，占(?:本集团|本公司)?{base}的{_N}%(?:（[^）]{{0,20}}）)?"
                    rf"(?:[。；]其中，?(?:本集团|本公司)?对?关联方的(?:收入|销售额|采购额)为{_AMT}，占(?:本集团|本公司)?(?:{base[1:-1]})的{_N}%)?"), (TOP5, RELATED)),
    ]


def _first_row(text: str, side: str) -> Decimal | None:
    """深市「公司前5大客户资料」表的第一行。去掉空白后金额与占比连在一起：金额恒为两位小数，据此切开。"""
    act = _WORD[side][0]
    m = re.search(rf"公司前(?:五|5)(?:名|大){side}资料序号{side}名称{act}额（元）占年度{act}总额比例1(\D{{1,40}}?)[\d,]+\.\d\d{_N}%", text)
    return _pct(m.group(2)) if m else None


def _pct(s: str) -> Decimal | None:
    try:
        v = Decimal(s) / 100
    except InvalidOperation:
        return None
    return v if 0 <= v <= 1 else None


def parse_annual(text: str) -> Concentration:
    """A 股年报全文 → 集中度。应收占比、销售量占比的句子不匹配（分母不是收入或采购）。"""
    t = re.sub(r"\s+", "", text or "").replace("(", "（").replace(")", "）")
    out = Concentration()
    for side in SIDES:
        for pat, whos in _annual_patterns(side):
            if not (m := pat.search(t)):
                continue
            base, *nums = m.groups()
            for who, n in zip(whos, nums):
                if who and n is not None and (v := _pct(n)) is not None:
                    out.rows.append(Share(side, who, v, base))
            if (v := _first_row(t, side)) is not None:
                out.rows.append(Share(side, FIRST, v, base))
            break
    return out


# ---------- 入账、渲染、存取 ----------

def _keyed(c: Concentration) -> list[tuple[str, Share]]:
    return [(f"conc.{_SIDE_KEY[x.side]}.{_WHO_KEY[x.who]}", x) for x in c.rows]


def facts(c: Concentration, period: str, as_of: date, source_id: str) -> list[Fact]:
    return [Fact(key=k, value=x.pct, unit="ratio", period=period, as_of=as_of, source_id=source_id,
                 method=Method.REPORTED) for k, x in _keyed(c)]


def label(key: str) -> str | None:
    p = key.split(".")
    if p[0] != "conc" or len(p) != 3:
        return None
    side = next((s for s, k in _SIDE_KEY.items() if k == p[1]), None)
    if side is None:
        return None
    base = "占年度销售总额或营业收入" if side == "客户" else "占年度采购总额"
    short = {"top5": f"前五名{side}占比（{base}）", "related": f"前五名{side}中关联方占比（{base}）", "first": f"第一大{side}占比（{base}）"}
    return short.get(p[2])


def render(c: Concentration | None, period: str) -> str:
    """给战略、产业链写作者的材料。数字走账本占位符。"""
    c = c or Concentration()
    lines = ["客户与供应商集中度（代码从年报取数）"]
    keyed = _keyed(c)
    for side in SIDES:
        st = c.state(side)
        if st == FOUND:
            lines += [f"  {side}：{x.who} 占{x.base} [[{k}@{period}]]" for k, x in keyed if x.side == side]
        else:
            lines.append(f"  {side}：没有取到前五名{side}占比，不能据此说{side}分散。")
    lines.append("  用法：写到集中度时引用上面的占位符并说清占什么的比例；分母不同（收入、采购）不能互比；"
                 "没有取到就直说没有取到。集中不等于议价弱，要结合合同、依赖程度判断。")
    return "\n".join(lines)


def to_json(c: Concentration) -> dict:
    return {"rows": [{**asdict(x), "pct": str(x.pct)} for x in c.rows]}


def from_json(d: dict) -> Concentration:
    return Concentration([Share(**{**x, "pct": Decimal(x["pct"])}) for x in d.get("rows") or []])
