"""可比公司按主营业务归类：同一行业不等于同一门生意（第三批第 5 项）。

此前只按市值就近取六家：生益科技六成多收入是覆铜板，取到的全是下游电路板厂；苹果取到医疗设备公司。
只比产品名称也不行 —— 一家写「生猪」、一家写「肉猪类」就对不上（2026-12-24 试算）。所以由模型用一次短调用
归类，代码核对每家都有归类、引用的产品名确实在资料里，再按「同业务 → 部分重叠」、同类按市值远近选取。

归类失败不停流程：退回按市值就近，并写明。归成的结果按公司与年报落盘，同一年报重跑不再调用；另存一份在这份研报的
目录里（`FILE`），后面各步只认这一份 —— 否则别的研报归过类，会把没归过类的旧存档的可比公司也换掉。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from ir_agent.comparables import DEFAULT_N, Sized, nearest

CLASSES = ("同业务", "部分重叠", "上下游", "其他")
OWN = CLASSES[:2]                 # 可以进可比的两类
MIN_OWN = 4                       # 这两类不足四家时按市值补足到 DEFAULT_N 家
NEAR = 20                         # 送去归类的：市值最近的 20 家，加产品名相近的
SIMILAR = 10
OTHER_SIC = 5                     # 美股：同 SIC 之外、同一 FF49 行业的
FILE = "可比归类.json"
FILLED = "按市值补足"
FAILED = "归类没有成功，这次仍按市值选取。"
RULE_NOTE = "可比公司选取规则已更新：先看主营业务是否相同，再看市值远近。"


@dataclass(frozen=True)
class Candidate:
    sized: Sized
    business: str                 # A 股：产品与收入占比；美股：10-K 业务介绍的开头


@dataclass
class Match:
    cls: dict[str, tuple[str, str]] = field(default_factory=dict)      # 代码 → (类别, 一句依据)
    notes: list[str] = field(default_factory=list)
    ok: bool = True


# ---------- 候选 ----------

_STOP = re.compile(r"业务|产品|及其|制品|销售|收入|服务|制造|其他|其它|其中|[\d.%()（）、,，:：\s]")


def _grams(text: str) -> set[str]:
    out: set[str] = set()
    for w in _STOP.split(text):
        out |= {w[i:i + 2] for i in range(len(w) - 1)}
    return out


def by_distance(target: Sized, sized: list[Sized]) -> list[Sized]:
    """按市值排名离标的远近排（与 `comparables.nearest` 同一口径）；标的没有市值时按市值从大到小。"""
    ordered = sorted({s.code: s for s in sized}.values(), key=lambda s: s.market_cap, reverse=True)
    rank = {s.code: i for i, s in enumerate(ordered)}
    me = rank.get(target.code)
    others = [s for s in ordered if s.code != target.code]
    return others if me is None or target.market_cap <= 0 else sorted(others, key=lambda s: abs(rank[s.code] - me))


def shortlist(target: Candidate, peers: list[Candidate]) -> list[Candidate]:
    """送去归类的公司：市值最近的 20 家；另加名单外产品名与标的有重合的（同业务的小公司往往市值差得远）。"""
    have = {p.sized.code: p for p in peers if p.business.strip()}
    order = [have[s.code] for s in by_distance(target.sized, [target.sized, *(p.sized for p in have.values())])]
    mine = _grams(target.business)
    far = sorted((p for p in order[NEAR:] if mine & _grams(p.business)),
                 key=lambda p: -len(mine & _grams(p.business)))[:SIMILAR]
    return order[:NEAR] + far


# ---------- 归类 ----------

_PROMPT = """判断下面每家公司与「{name}」的业务关系，供挑选估值可比公司。只看给出的主营业务，不凭印象。

{name} 的主营业务：{business}

类别（只能选一个）：
- 同业务：主要收入来自与{name}主业相同的产品或服务（叫法不同也算）
- 部分重叠：有一块重要业务相同，但主业不同
- 上下游：买{name}的产品，或卖东西给它
- 其他：以上都不是

每家一行，不得遗漏，不要写别的：
归类: 代码 | 类别 | 「从该公司主营业务里照抄的一个词」 | 一句依据

公司：
{rows}
"""


def prompt(target: Candidate, peers: list[Candidate]) -> str:
    return _PROMPT.format(name=target.sized.name, business=target.business,
                          rows="\n".join(f"{p.sized.code} {p.sized.name}：{p.business}" for p in peers))


_ROW = re.compile(r"^[\s\-*]*归类[*\s]*[:：][*\s]*(.+)$", re.M)
_QUOTED = re.compile(r"[「“\"](.+?)[」”\"]")


def _flat(s: str) -> str:
    return re.sub(r"\s+", "", s).replace("(", "（").replace(")", "）").lower()


def check(raw: str, target: Candidate, peers: list[Candidate]) -> Match:
    """读归类并核对：代码在名单里、类别是规定的四种、引用的词在那家公司的主营业务里、一家一行。
    不合格的那一家算没归类；一半以上没归类就整份不用。"""
    out, seen, by = Match(), {}, {p.sized.code: p for p in peers}
    for m in _ROW.finditer(raw or ""):
        p = [x.strip().strip("*") for x in m.group(1).split("|")]
        if p[0] in by:
            seen.setdefault(p[0], []).append(p)
    for code, c in by.items():
        rows = seen.get(code) or []
        why = ""
        if not rows:
            why = "没有归类"
        elif len({tuple(r[1:2]) for r in rows}) > 1:
            why = "写了两种归类"
        elif len(rows[0]) < 4 or rows[0][1] not in CLASSES:
            why = "写法不对"
        elif not (q := _QUOTED.search(rows[0][2])):
            why = "没有引用产品名"
        elif _flat(q.group(1)) not in _flat(c.business):
            why = f"引用的「{q.group(1)}」不在它的主营业务里"
        if why:
            out.notes.append(f"{c.sized.name}（{code}）：{why}")
        else:
            out.cls[code] = (rows[0][1], rows[0][3])
    out.ok = bool(by) and len(out.cls) * 2 > len(by)
    return out


def load(cache: Path, report: str) -> Match | None:
    """读回存下的归类；年报换了、没有存、写坏了都是 None。人改过的照用，类别写得不对的那一家当没归类。"""
    try:
        d = json.loads(cache.read_text(encoding="utf-8"))
        if d["report"] != report:
            return None
        return Match({x["code"]: (x["class"], str(x.get("why") or "")) for x in d["rows"] if x["class"] in CLASSES},
                     [str(x) for x in d.get("notes") or []], bool(d["ok"]))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _write(path: Path, report: str, m: Match, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"report": report, "ok": m.ok, "rows": rows, "notes": m.notes}, ensure_ascii=False, indent=1), encoding="utf-8")


def for_report(build, ask, cache: Path, own: Path | None, *, report: str) -> Match | None:
    """这份研报用的归类。第一步（有 `ask`）归类并存进研报目录，没归成也存（后面各步的说法才一致）；
    后面各步只读研报目录里的。"""
    if ask is None:
        return load(own, report) if own is not None else None
    m = classify(build, ask, cache, report=report)
    if own is not None:
        if m.ok:
            own.parent.mkdir(parents=True, exist_ok=True)
            own.write_text(cache.read_text(encoding="utf-8"), encoding="utf-8")
        else:
            _write(own, report, m, [])
    return m


def classify(build, ask, cache: Path, *, report: str) -> Match | None:
    """归类一次并落盘。`build`：() → (标的, 候选)，要用时才取数；`ask`：提示词 → 回答，None = 这一步不许调模型、
    只读存下的。返回 None = 没归过类（旧存档、没有模型），调用方照旧规则、不写任何说明。
    没归成的不落盘：一次答坏不能让这份年报以后都不再归类，下次重跑第一步再问（一次短调用）。"""
    m = load(cache, report)
    if ask is None or (m is not None and m.ok):
        return m
    try:
        target, peers = build()
        if not target.business.strip() or not peers:
            return Match(notes=["没有主营业务资料，无从归类"], ok=False)
        m = check(ask(prompt(target, peers)), target, peers)
    except Exception as e:                                  # noqa: BLE001 —— 归类失败不停流程；不落盘，下次再试
        return Match(notes=[f"调用没有成功（{e.__class__.__name__}）"], ok=False)
    if not m.ok:
        return m
    rows = [{"code": p.sized.code, "name": p.sized.name, "class": m.cls.get(p.sized.code, ("", ""))[0],
             "why": m.cls.get(p.sized.code, ("", ""))[1], "business": p.business} for p in peers]
    _write(cache, report, m, rows)
    return m


# ---------- 选取 ----------

def choose(target: Sized, sized: list[Sized], match: Match, n: int = DEFAULT_N, *, pool: list[Sized] | None = None
           ) -> tuple[list[Sized], dict[str, str], str]:
    """返回（按市值从大到小的可比公司，代码 → 业务关系或「按市值补足」，说明）。`sized` 含标的自己（有市值时）；
    `pool`：旧规则用的名单（美股按 SIC 收窄过），补足与退回时先用它。"""
    if not match.ok:
        return nearest(pool or sized, target.code, n)[0], {}, FAILED
    order = by_distance(target, sized)

    def of(*kinds) -> list[Sized]:
        return [s for k in kinds for s in order if match.cls.get(s.code, ("",))[0] == k]
    own = of(*OWN)[:n]
    how = {s.code: match.cls[s.code][0] for s in own}
    fill: list[Sized] = []
    note = ""
    if len(own) < MIN_OWN:
        first = {s.code for s in pool or []}
        rest = sorted((s for s in order if s.code not in how),
                      key=lambda s: (match.cls.get(s.code, ("",))[0] == "上下游", bool(first) and s.code not in first))
        fill = rest[:n - len(own)]
        how.update({s.code: FILLED for s in fill})
        fill.sort(key=lambda s: s.market_cap, reverse=True)
        if fill:
            what = "同业务的公司" if all(how[s.code] == "同业务" for s in own) else "同业务或部分重叠的公司"
            note = (f"{what}只有 {len(own)} 家，另外 {len(fill)} 家按市值补足：" + "、".join(s.name for s in fill))
    return sorted(own + fill, key=lambda s: s.market_cap, reverse=True), how, note
