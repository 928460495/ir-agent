"""可比公司分析。

两个设计立场，都与「省事」相反:

**可比名单是显式输入，不按行业自动推导。** 同行业 ≠ 可比 —— 茅台与顺鑫农业
同属白酒板块却不可比。选谁做可比本身就是分析判断，应当带理由写进研报，
而不是藏在代码的行业映射表里。（东财行业成分接口也确实频繁限流，
但即使它稳定，自动推导仍然是错的默认。）

**同行披露时间不同。** 某个 as_of 上部分同行还没出年报；此时必须显式排除
并说明原因，绝不用它们的上一期数据来凑 —— 混用期间的可比表看起来完整，
实际在拿去年的同行比今年的自己，而且不会报错。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

MIN_NAMES = 3          # 含目标在内；两家公司的「分位数」没有意义

# 显示口径与标签一律取自指标登记表 —— 早期这里各维护一份，
# 新增指标要改三处，漏一处就显示成裸 key 或错误量纲。
_LEGACY_LABEL = {"pb": "PB", "pe_ttm": "PE(TTM)", "roe": "ROE"}


def render(metric: str, v: Decimal | None) -> str:
    from ir_agent.metrics import BY_KEY

    if v is None:
        return "—"
    unit = BY_KEY[metric].unit if metric in BY_KEY else "x"
    if unit == "ratio":
        return f"{v * 100:.2f}%"
    if unit == "x":
        return f"{v:.2f}x"
    if unit == "天":
        return f"{v:,.1f} 天"
    return f"{v:,.2f}"


def label(metric: str) -> str:
    from ir_agent.metrics import BY_KEY

    if metric in BY_KEY:
        return BY_KEY[metric].label
    return _LEGACY_LABEL.get(metric, metric)


def comparable_metrics(types) -> list[str]:
    """对样本中**所有**公司类型都适用的指标。

    同业集合未必同质 —— 申万二级下也可能混入报表模板不同的公司。
    拿银行的流动比率去和制造业比不是「数值不同」，是**没有可比性**:
    银行根本不区分流动与非流动。因此只比较交集，其余在摘要里说明为何不比。
    """
    from ir_agent.metrics import REGISTRY

    ts = set(types)
    return [m.key for m in REGISTRY if ts <= m.applies_to]


class InsufficientPeers(Exception):
    """可比样本太少，分位数会误导。"""


@dataclass(frozen=True)
class PeerSet:
    target: str
    peers: list[str]
    rationale: str          # 为什么这几家可比 —— 要进研报的

    def __post_init__(self) -> None:
        if not self.rationale.strip():
            raise ValueError("必须说明选择这组可比公司的理由 —— 它是分析判断，要写进研报。")
        if self.target in self.peers:
            raise ValueError(f"{self.target} 不能作为自身的可比公司。")
        if len(set(self.peers)) != len(self.peers):
            raise ValueError("可比公司名单中存在重复代码。")

    @property
    def all_codes(self) -> list[str]:
        return [self.target, *self.peers]


@dataclass(frozen=True)
class CompsRow:
    code: str
    name: str
    period: str
    metrics: dict[str, Decimal]
    # 报表模板类型。同业未必同质 —— 混入不同模板的公司时，
    # 只有对所有类型都适用的指标才有可比性。
    company_type: object | None = None


@dataclass(frozen=True)
class Exclusion:
    code: str
    name: str
    reason: str


def percentile_of(value: Decimal, population: list[Decimal]) -> Decimal | None:
    """value 在 population 中的百分位（0–100）。样本不足 2 个时返回 None。"""
    pop = sorted(population)
    if len(pop) < 2:
        return None
    below = sum(1 for v in pop if v < value)
    equal = sum(1 for v in pop if v == value)
    rank = below + (equal - 1) / 2 if equal else below
    pct = Decimal(rank) / Decimal(len(pop) - 1) * 100
    return max(Decimal(0), min(Decimal(100), pct))


@dataclass
class CompsTable:
    target: str
    period: str
    as_of: date
    rows: list[CompsRow]
    excluded: list[Exclusion] = field(default_factory=list)

    @property
    def target_row(self) -> CompsRow:
        return next(r for r in self.rows if r.code == self.target)

    @property
    def company_types(self) -> set:
        return {r.company_type for r in self.rows if r.company_type is not None}

    @property
    def mixed_types(self) -> bool:
        return len(self.company_types) > 1

    def incomparable(self) -> list[str]:
        """样本混入不同报表模板时，哪些指标失去可比性。"""
        if not self.mixed_types:
            return []
        ok = set(comparable_metrics(self.company_types))
        present = {k for r in self.rows for k in r.metrics}
        return sorted(present - ok)

    def _values(self, metric: str) -> list[Decimal]:
        return [r.metrics[metric] for r in self.rows if metric in r.metrics]

    def coverage(self, metric: str) -> int:
        """有该指标的公司数 —— 分位数只在这些公司之间计算。"""
        return len(self._values(metric))

    def percentile(self, metric: str) -> Decimal | None:
        tv = self.target_row.metrics.get(metric)
        if tv is None:
            return None
        return percentile_of(tv, self._values(metric))

    def median(self, metric: str) -> Decimal | None:
        """同业中位数，**不含本司**（2026-12-21 NVDA-1221：本司排在正中间时，应付、应收、现金转换周期
        三项都成了「与同业中位持平」—— 拿自己跟自己比，还被当作议价均衡的依据）。同业都没有该指标时 None。
        分位照旧含本司：它说的就是本司在样本里的位置，等于其余公司里有多少低于它。"""
        v = sorted(r.metrics[metric] for r in self.rows if r.code != self.target and metric in r.metrics)
        if not v:
            return None
        mid = len(v) // 2
        return v[mid] if len(v) % 2 else (v[mid - 1] + v[mid]) / 2

    def _grouped(self, keys: list[str]) -> list[tuple[str, list[str]]]:
        """按 FINC6600 的五类分组。字母序读不出结构 —— 课程要的是
        「每类至少两个指标」，分组才看得出哪一类薄弱。"""
        from ir_agent.metrics import BY_KEY, Category

        buckets: dict = {c: [] for c in Category}
        loose: list[str] = []
        for k in keys:
            (buckets[BY_KEY[k].category] if k in BY_KEY else loose).append(k)
        out = [(c.value, ks) for c, ks in buckets.items() if ks]
        if loose:
            out.append(("其他", loose))
        return out

    def summary(self, metrics: list[str] | None = None) -> str:
        keys = metrics or sorted({k for r in self.rows for k in r.metrics})
        lines = [f"可比分析 {self.target} · {self.period} @ {self.as_of.isoformat()}"
                 f"（{len(self.rows)} 家）"]
        for cat, ks in self._grouped(keys):
            lines.append(f"  ── {cat}")
            lines.extend(self._metric_lines(ks))
        bad = self.incomparable()
        if bad:
            names = "、".join(label(k) for k in bad)
            kinds = "、".join(sorted(t.name for t in self.company_types))
            lines.append(
                f"  ⚠ 样本混入不同报表模板（{kinds}）—— 以下指标失去可比性，"
                f"不应横向比较：{names}")
        for e in self.excluded:
            lines.append(f"  ✗ 已排除 {e.name}({e.code}): {e.reason}")
        return "\n".join(lines)

    def _metric_lines(self, keys: list[str]) -> list[str]:
        lines = []
        for k in keys:
            pct, med = self.percentile(k), self.median(k)
            tv = self.target_row.metrics.get(k)
            if tv is None:
                lines.append(f"    {label(k):12} 目标缺该指标")
                continue
            pos = f"{pct:.0f} 分位" if pct is not None else "样本不足"
            lines.append(f"    {label(k):12} 本司 {render(k, tv):>11}"
                         f"  中位数（不含本司） {render(k, med):>11}  {pos:>7}"
                         f"  覆盖 {self.coverage(k)}/{len(self.rows)}")
        return lines


    def for_prompt(self, ledger=None, as_of=None,
                   spot: str | None = None,
                   metrics: list[str] | None = None) -> str:
        """给模型看的口径: 数字一律写成占位符，且**每个都验证过能解析**。

        summary() 里的「本司 0.56x  中位数 0.40x  83 分位  覆盖 7/7」在提示词中
        是四个账本外的裸数字，模型照抄就会被审计驳回。分位数与中位数本来就已
        由 comps_facts 入账（正是为了让正文能引用），这里给出引用写法即可。
        「覆盖 7/7」这种比值不入账本，改为口径说明，不给数字。

        **本司自身的取值不一定挂在报告期上**: PB / PE(TTM) 是即期指标，
        挂在报价日。早前这里一律拼 self.period，产出了 [[pe_ttm@2025FY]]
        这种解析不了的占位符 —— 递给模型一个假占位符，等于教它伪造引用。
        现在候选期间依次试 spot 与 period，并逐个过 ledger 验证。
        """
        from ir_agent.citation import resolves

        def ok(ref: str) -> bool:
            if ledger is None or as_of is None:
                return True                  # 无账本可验时不拦，交给下游审计
            return resolves(ref, ledger, as_of)

        def own(metric: str) -> str | None:
            for per in ([spot] if spot else []) + [self.period]:
                ref = f"[[{metric}@{per}]]"
                if ok(ref):
                    return ref
            return None

        keys = metrics or sorted({k for r in self.rows for k in r.metrics})
        p = self.period
        lines = []
        head = f"[[peer_count@{p}]]"
        lines.append(f"可比样本共 {head} 家（含标的自身）" if ok(head)
                     else "可比样本（含标的自身）")
        for k in keys:
            if k not in self.target_row.metrics:
                lines.append(f"  – {label(k)}：标的缺该指标，本节不得比较")
                continue
            bits = []
            mine = own(k)
            if mine:
                bits.append(f"本司 {mine}")
            for suffix, name in ((".peer_median", "同业中位数（不含本司）"),
                                 (".percentile", "分位")):
                ref = f"[[{k}{suffix}@{p}]]"
                if (self.median(k) is not None if suffix == ".peer_median"
                        else self.percentile(k) is not None) and ok(ref):
                    bits.append(f"{name} {ref}")
            if not bits:
                continue
            miss = len(self.rows) - self.coverage(k)
            if miss:
                bits.append("（部分同业缺该指标，未计入）")
            lines.append(f"  · {label(k):8} " + "　".join(bits))
        for e in self.excluded:
            lines.append(f"  ✗ 已排除 {e.name}: {e.reason}")
        return "\n".join(lines)


def build_comps(
    target: str,
    rows: list[CompsRow],
    period: str,
    as_of: date,
    excluded: list[Exclusion] | None = None,
) -> CompsTable:
    if not any(r.code == target for r in rows):
        raise ValueError(f"目标公司 {target} 不在可比数据中。")

    bad = {r.period for r in rows} - {period}
    if bad:
        raise ValueError(
            f"可比表混用了期间: {sorted(bad)} 与 {period} —— "
            "拿去年的同行比今年的自己，表面完整实则失效。"
        )

    if len(rows) < MIN_NAMES:
        raise InsufficientPeers(
            f"可比样本仅 {len(rows)} 家，至少需要 {MIN_NAMES} 家 —— "
            "两家公司之间的「分位数」没有统计意义，给出会误导。"
        )
    return CompsTable(target=target, period=period, as_of=as_of,
                      rows=rows, excluded=list(excluded or []))


# ── 取数层 ────────────────────────────────────────────────────
# 「尚未披露」与「抓取失败」必须分开: 前者是正常的时点约束，
# 后者是故障。混为一谈会让故障伪装成正常，正是 SkipReason 那套分类
# 要解决的同一类问题。

def all_metrics() -> tuple[str, ...]:
    """全部登记指标。不再硬编码七个 —— 登记表是唯一来源。"""
    from ir_agent.metrics import REGISTRY

    return tuple(m.key for m in REGISTRY)


# 兼容旧调用
METRICS = ("pb", "pe_ttm", "roe", "net_margin", "gross_margin",
           "asset_turnover", "equity_multiplier")


def fetch_row(
    code: str,
    period: str,
    as_of: date,
    fetch,
) -> tuple[CompsRow | None, Exclusion | None]:
    """取一家公司的可比指标。fetch(code, period, as_of) -> {name, metrics}。

    返回 (行, None) 或 (None, 排除说明) —— 不会静默丢弃任何一家。
    """
    from ir_agent.ledger import LookAheadError

    try:
        data = fetch(code, period, as_of)
    except LookAheadError as e:
        return None, Exclusion(code, code, f"该时点尚未披露: {e}")
    except Exception as e:                          # noqa: BLE001
        return None, Exclusion(code, code,
                               f"抓取失败（{e.__class__.__name__}）: {str(e)[:60]}")

    if not data or not data.get("metrics"):
        return None, Exclusion(code, data.get("name", code) if data else code,
                               "返回空结果")

    return CompsRow(code=code, name=data.get("name", code), period=period,
                    metrics=data["metrics"],
                    company_type=data.get("company_type")), None


def peer_metrics_from_ledger(ledger, period: str, as_of: date,
                             spot: str | None = None,
                             company_type=None,
                             metrics=None) -> dict[str, Decimal]:
    """从事实账本里取可比指标。取不到的指标直接缺失，不补默认值。

    **先算再取**: 五类比率是派生量，账本里原本没有。早期这里只取七个
    预先算好的指标，新增的流动性/偿债/效率指标即使字段齐全也拿不到。

    company_type 决定算哪些 —— 银行不该出现流动比率，哪怕分母凑得出来。
    """
    from ir_agent.ledger import LookAheadError
    from ir_agent.operators import ratios
    from ir_agent.sources.eastmoney import CompanyType

    ct = company_type or CompanyType.GENERAL
    try:
        ratios.compute(ledger, period, as_of, ct, spot=spot)
    except Exception:                                # noqa: BLE001
        pass                                         # 算不出就退回只取已有的

    keys = metrics if metrics is not None else all_metrics()
    out: dict[str, Decimal] = {}
    for key in keys:
        # 倍数挂在即期期间上，基本面指标挂在会计期上
        per = spot if key in ("pb", "pe_ttm") and spot else period
        try:
            out[key] = ledger.get(key, per, as_of=as_of).value
        except (KeyError, LookAheadError):
            continue
    return out


def comps_facts(table: "CompsTable", ledger, source_id: str | None = None) -> list:
    """把可比结论写进事实账本，供分析师在正文中引用。

    不入账本，分析师就只能把「处于 100 分位」写成字面数字 —— 而审计会正确地
    把它判为裸数字驳回。占位符契约要求「每个数字都来自账本」，分位数不例外。

    同时写入 peer_count: 「100 分位」在 3 家里和在 30 家里说服力完全不同，
    读者必须能看到基数。
    """
    from ir_agent.ledger import Fact, Method

    sid = source_id or f"comps_{table.target}_{table.period}"
    out = []

    def put(key: str, value: Decimal, unit: str) -> None:
        f = Fact(key=key, value=value, unit=unit, currency=None,
                 period=table.period, as_of=table.as_of, source_id=sid,
                 method=Method.COMPUTED,
                 derived_from=tuple(f"{r.code}@{r.period}" for r in table.rows))
        ledger.put(f)
        out.append(f)

    put("peer_count", Decimal(len(table.rows)), "家")

    for metric in sorted({k for r in table.rows for k in r.metrics}):
        if metric not in table.target_row.metrics:
            continue                      # 目标没有该指标，分位数无从谈起
        pct = table.percentile(metric)
        if pct is not None:
            put(f"{metric}.percentile", pct, "分位")
        med = table.median(metric)
        if med is not None:
            # 中位数的量纲必须跟原指标一致 —— 天数写成 x、比率写成 x，
            # 渲染出来都是错的。统一取自登记表。
            from ir_agent.metrics import BY_KEY
            unit = BY_KEY[metric].unit if metric in BY_KEY else "x"
            put(f"{metric}.peer_median", med, unit)

    return out
