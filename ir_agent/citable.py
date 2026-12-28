"""可引用清单的统一字段，以及**只供引用、不进估值**的数字。

研报、辩论裁判、改稿与终审看的是同一份清单（`analyst.FactCatalog`）。清单里的数有两个来处：

1. **账本**（`ledger.FactLedger`）：估值代码也读它。
2. **引用区**（本模块，挂在账本的 `cites` 上）：外部资料里的市场规模、公司指引，以及多年分业务数据。
   这些只给正文引用和画图。`FactLedger.get` 与遍历账本的代码都看不见它们，所以多收多少条都不会改变每股价值。

引用区的键一律以 `cite.` 开头，与账本的键不会撞上。正文照样写 `[[cite.xxx@期间]]`，
核对与渲染一律用 `lookup`：先查账本，再查引用区。**只有核对文字的代码用 `lookup`，算数的代码仍用 `ledger.get`。**
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal
from enum import Enum
from pathlib import Path

from ir_agent.ledger import Fact, FactLedger, LookAheadError, Method

PREFIX = "cite."
REBUILT = ("cite.hist.", "cite.seg_")            # 每个阶段都由代码重新放进来的，不必存进 citable.json
CITES_JSON = "citable.json"
_KEY = re.compile(r"cite\.[\w.]+")
_PERIOD = re.compile(r"[A-Za-z0-9_\-]+")


class Kind(str, Enum):
    DISCLOSED = "公司披露"
    COMPUTED = "代码计算"
    EXTERNAL = "外部引用"
    FORECAST = "预测"


_METHOD = {Kind.DISCLOSED: Method.REPORTED, Kind.COMPUTED: Method.COMPUTED,
           Kind.EXTERNAL: Method.EXTRACTED, Kind.FORECAST: Method.ESTIMATED}


@dataclass(frozen=True)
class Cite:
    """引用区的一条。编号就是 `key@period`。"""

    key: str
    period: str
    value: Decimal
    unit: str
    label: str                          # 中文名，提示词与脚注都用它
    kind: Kind
    entity: str                         # 主体：哪家公司、哪个行业或地区
    basis: str                          # 口径
    source: str                         # 来源的名字（出版方《标题》、年报）
    source_id: str                      # 原始快照编号，验收按它反查
    disclosed: date                     # 披露日：晚于分析时点的取不到
    currency: str | None = None
    locator: str = ""                   # 页码、章节或网址
    quote: str = ""                     # 原文句子
    data_date: date | None = None       # 资料日期
    verified: bool | None = None        # 原文是否核对过；None = 不适用（结构化数据、代码计算）
    formula: str = ""                   # 代码计算的算式
    derived_from: tuple[str, ...] = ()  # 上游编号
    changes: tuple[str, ...] = ()       # 重述、并购、业务重新划分

    def __post_init__(self) -> None:
        if not _KEY.fullmatch(self.key):
            raise ValueError(f"{self.key!r}：引用区的键要以 {PREFIX} 开头，只用字母、数字、汉字、下划线和点")
        if not _PERIOD.fullmatch(self.period):
            raise ValueError(f"{self.id}：期间只能用字母、数字、下划线和连字符")
        if not isinstance(self.value, Decimal) or not self.value.is_finite():
            raise ValueError(f"{self.id}：数值要是有限的 Decimal")
        for name in ("unit", "label", "entity", "basis", "source", "source_id"):
            if not getattr(self, name).strip():
                raise ValueError(f"{self.id}：缺 {name}")
        if self.kind is Kind.EXTERNAL and not self.quote.strip():
            raise ValueError(f"{self.id}：外部引用要带原文句子")
        if self.kind is Kind.COMPUTED and not (self.formula.strip() and self.derived_from):
            raise ValueError(f"{self.id}：代码计算的数要带算式和上游编号")

    @property
    def id(self) -> str:
        return f"{self.key}@{self.period}"

    @property
    def token(self) -> str:
        return f"[[{self.id}]]"

    @property
    def usable(self) -> bool:
        """带原文的，原文核对通过才能引用；没有原文的（结构化数据、代码计算）不受此限。"""
        return self.verified is True if self.quote else self.verified is not False

    @property
    def fact(self) -> Fact:
        m = _METHOD[self.kind]
        return Fact(key=self.key, value=self.value, unit=self.unit, period=self.period,
                    as_of=self.disclosed, source_id=self.source_id, method=m, currency=self.currency,
                    confidence=0.9 if m in (Method.EXTRACTED, Method.ESTIMATED) else 1.0,
                    derived_from=self.derived_from)

    @property
    def origin(self) -> str:
        """脚注里的来源说明。"""
        return "，".join(x for x in (self.source, self.locator,
                                    f"资料日期 {self.data_date.isoformat()}" if self.data_date else "") if x)

    def describe(self) -> str:
        """提示词里跟在数字后面的说明。"""
        return "；".join(x for x in (
            self.kind.value, self.entity, f"口径：{self.basis}", self.origin,
            f"原文「{self.quote}」" if self.quote else "", f"算式：{self.formula}" if self.formula else "",
            f"口径变动：{'、'.join(self.changes)}" if self.changes else "") if x)

    def to_json(self) -> dict:
        d = asdict(self)
        d.update(value=str(self.value), kind=self.kind.value, disclosed=self.disclosed.isoformat(),
                 data_date=self.data_date.isoformat() if self.data_date else None)
        return d

    @classmethod
    def from_json(cls, d: dict) -> "Cite":
        d = dict(d)
        d.update(value=Decimal(str(d["value"])), kind=Kind(d["kind"]), disclosed=date.fromisoformat(d["disclosed"]),
                 data_date=date.fromisoformat(d["data_date"]) if d.get("data_date") else None,
                 derived_from=tuple(d.get("derived_from") or ()), changes=tuple(d.get("changes") or ()))
        return cls(**d)


class Cites:
    """引用区。同一编号只留一条：内容相同算重复，内容不同报错，不能悄悄换掉一个数。"""

    def __init__(self) -> None:
        self._rows: dict[tuple[str, str], Cite] = {}

    def add(self, c: Cite) -> Cite:
        old = self._rows.get((c.key, c.period))
        if old is not None and old != c:
            raise ValueError(f"{c.id} 已有一条不同的记录，请换一个编号")
        self._rows[(c.key, c.period)] = c
        return c

    def rebuild(self, prefix: str, rows: list[Cite]) -> None:
        """整批换掉某个前缀的数：代码每次都能从账本重算出来的（十年指标）用它，不与旧数比对。"""
        self._rows = {k: c for k, c in self._rows.items() if not k[0].startswith(prefix)}
        for c in rows:
            if not c.key.startswith(prefix):
                raise ValueError(f"{c.id} 不以 {prefix} 开头")
            self.add(c)

    def find(self, key: str, period: str) -> Cite | None:
        return self._rows.get((key, period))

    def visible(self, as_of: date) -> list[Cite]:
        """该时点能引用的，按编号排序。"""
        return [c for _, c in sorted(self._rows.items()) if c.usable and c.disclosed <= as_of]

    def __iter__(self):
        return iter(c for _, c in sorted(self._rows.items()))

    def __len__(self) -> int:
        return len(self._rows)


def cites(ledger) -> Cites:
    """账本的引用区；没有就新建一个挂上。"""
    if getattr(ledger, "cites", None) is None:
        ledger.cites = Cites()
    return ledger.cites


def find(ledger, key: str, period: str) -> Cite | None:
    store = getattr(ledger, "cites", None)
    return store.find(key, period) if key.startswith(PREFIX) and store is not None else None


def lookup(ledger: FactLedger, key: str, period: str, as_of: date) -> Fact:
    """核对或渲染一处引用：账本或引用区里的那条事实。找不到抛 KeyError，晚于时点抛 LookAheadError。"""
    if not key.startswith(PREFIX):
        return ledger.get(key, period, as_of=as_of)
    c = find(ledger, key, period)
    if c is None or not c.usable:
        raise KeyError(f"可引用清单中没有 {key}@{period}")
    if c.disclosed > as_of:
        raise LookAheadError(f"{c.id} 于 {c.disclosed.isoformat()} 披露，晚于分析时点 {as_of.isoformat()}")
    return c.fact


def save(ledger, out: Path) -> Path:
    path = Path(out) / CITES_JSON
    path.write_text(json.dumps([c.to_json() for c in cites(ledger) if not c.key.startswith(REBUILT)], ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def load(ledger, out: Path) -> list[str]:
    """读回上一次调用落盘的引用区，返回要告诉人的问题。坏的一条跳过并说明，不影响其余。"""
    path = Path(out) / CITES_JSON
    if not path.exists():
        return []
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(rows, list):
            raise ValueError("内容应是一个列表")
    except (OSError, ValueError) as e:
        return [f"引用区 {CITES_JSON} 读不回（{str(e)[:120]}），其中的数字本轮不能引用"]
    notes = []
    for i, d in enumerate(rows, 1):
        try:
            cites(ledger).add(Cite.from_json(d))
        except (KeyError, TypeError, ValueError, ArithmeticError, AttributeError) as e:
            notes.append(f"引用区第 {i} 条读不回，本轮不能引用（{str(e)[:120]}）")
    return notes


# 账本事实的类别：公司自己的财报与公告之外，直接取回的数都算外部引用
_COMPANY = ("eastmoney_", "em_g_", "em_mainop", "annual_segments", "annual_concentration", "sina_", "cninfo", "sec_", "ir_")
_NOT_COMPANY = ("eastmoney_report", "sina_us")


def ledger_kind(f: Fact) -> Kind:
    if f.key.startswith(("consensus.", "consensus_check.")):
        return Kind.FORECAST
    if f.method is Method.COMPUTED or f.key.startswith("valuation."):
        return Kind.COMPUTED
    if f.method is Method.REPORTED and f.source_id.startswith(_COMPANY) and not f.source_id.startswith(_NOT_COMPANY):
        return Kind.DISCLOSED
    return Kind.EXTERNAL
