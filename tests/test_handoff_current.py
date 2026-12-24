"""给网站的只读对照表 `handoff.current`；差距理由没写时，改了什么才算处理。"""
from __future__ import annotations

import json

import pytest

from ir_agent import assume, disclosed as DI, escalation as E, full, handoff as H, rulings as R
from tests.test_disclosed_wiring import _a, _d, _item

M1 = "交接: 收入放缓压低销量 | 销量 | 第2年 | 降低 | 无法量化：没有数据 | 「x」"
M2 = "交接: 原料涨价 | 毛利率 | 第1年 | 降低 | -0.5pp：占比乘涨幅 | 「y」"
M3 = "交接: 汇率影响小 | 不进模型 | — | — | 海外占比低 | 「z」"


def _draft(out, *ls):
    (out / "macro_view.md").write_text("# 稿\n" + "\n".join(ls) + "\n", encoding="utf-8")
    return {x["title"]: x["id"] for x in H.load(out)}


def _archive(out, **replies):
    """真的判断项存档；`replies`：标题 → 回应。对照表是填假设那一步写的（还没有回应）。"""
    ids = _draft(out, M1, M2, M3)
    a = _a(d={})
    a.handoff = H.block(H.load(out))
    a.handoff_rows = H.rows(a.handoff, {}, assume._judged_names(a))
    d = assume.to_json(a, code="X", approved_by="", approved_at="")
    d[H.KEY] = {ids[k]: v for k, v in replies.items()}
    p = out / full.ASSUMPTIONS_JSON
    p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    return ids, p


def _files(out):
    return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in out.iterdir()}


def _same_as_gate(out):
    """先看 current（不许动文件），再过关口，两边必须一样。"""
    before = _files(out)
    got = H.current(out)
    want = {x["id"] for x in R.pending(out)}
    assert _files(out) == before
    assert {r["id"] for r in got["rows"] if r["lack"]} == want
    full._assume_gate(out)
    d = json.loads((out / full.ASSUMPTIONS_JSON).read_text(encoding="utf-8"))["handoff"]
    assert got == {"items": d["items"], "rows": d["rows"], "stale": d.get("stale") or []}
    assert H.current(out) == got
    return got


OK = {"decision": "采用", "reason": "已下调", "factor": "营收增速", "years": "第2年", "effect": "-1pp"}


@pytest.mark.parametrize("replies", [
    {}, {"收入放缓压低销量": OK}, {"收入放缓压低销量": OK, "原料涨价": {"decision": "不采用", "reason": "已锁价"}},
    {"收入放缓压低销量": {**OK, "reason": "—"}},
    {"收入放缓压低销量": {**OK, "factor": "单价"}}, {"收入放缓压低销量": {**OK, "factor": "WACC"}}])
def test_和关口写回去的一样_不写文件(tmp_path, replies):
    _archive(tmp_path, **replies)
    _same_as_gate(tmp_path)


def test_关口更新对照表时_不丢落在哪个因子的提示(tmp_path):
    _archive(tmp_path, 收入放缓压低销量={**OK, "factor": "单价"})
    got = _same_as_gate(tmp_path)
    assert "「单价」不在这次的判断项里" in got["rows"][0]["hints"]


def test_只改因子_对照表也更新(tmp_path):
    ids, p = _archive(tmp_path, 收入放缓压低销量=OK)
    full._assume_gate(tmp_path)
    d = json.loads(p.read_text(encoding="utf-8"))
    d[H.KEY][ids["收入放缓压低销量"]]["factor"] = "毛利率"
    p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    assert _same_as_gate(tmp_path)["rows"][0]["factor"] == "毛利率"


def test_只改稿子里的依据_编号不变_也更新(tmp_path):
    ids, _ = _archive(tmp_path)
    assert _draft(tmp_path, M1.replace("「x」", "「新依据」"), M2, M3) == ids
    assert "新依据" in _same_as_gate(tmp_path)["items"][0]["basis"]


def test_改了结论_新编号和旧回应都看得到_改回去又对上(tmp_path):
    ids, _ = _archive(tmp_path, 收入放缓压低销量=OK)
    old = ids["收入放缓压低销量"]
    new = _draft(tmp_path, M1.replace("收入放缓压低销量", "收入明显放缓"), M2, M3)["收入明显放缓"]
    got = _same_as_gate(tmp_path)
    assert new != old and new in {x["id"] for x in got["items"]} and old not in {x["id"] for x in got["rows"]}
    assert [(x["id"], x["reason"]) for x in got["stale"]] == [(old, "已下调")]
    _draft(tmp_path, M1, M2, M3)
    back = _same_as_gate(tmp_path)
    assert back["stale"] == [] and back["rows"][0]["reason"] == "已下调"


def test_没有或写坏_返回空(tmp_path):
    assert H.current(tmp_path) is None
    ids, p = _archive(tmp_path)
    good = json.loads(p.read_text(encoding="utf-8"))
    for bad in ("{坏", "[]", "null", json.dumps({**good, "handoff": {}}), json.dumps({k: v for k, v in good.items() if k != "handoff"}),
                json.dumps({**good, "handoff": "x"}), json.dumps({**good, "handoff": {"items": [{"id": "M1"}]}}),
                json.dumps({**good, H.KEY: {"M1": "采用"}}), json.dumps({**good, H.KEY: ["x"]})):
        p.write_text(bad, encoding="utf-8")
        assert H.current(tmp_path) is None, bad
    p.write_bytes(b"\xff\xfe")
    assert H.current(tmp_path) is None


# ── 差距理由：改了什么才算处理 ──
GM = {**_item("D3", year=2027, low=0.6, high=0.6), "metric": "毛利率"}
REV = {**_item("D4", year=2027, low=2000.0, high=2000.0), "metric": "营收"}


def _gap(out, items, edit=None, reasons=None):
    """停下时的底稿，与人改过（`edit(行)`）的正式稿。"""
    a = _a(d=_d(items=items))
    d = assume.to_json(a, code="X", approved_by="", approved_at="")
    assert all(r["need_reason"] for r in d["disclosed"]["rows"])
    (out / full.ASSUMPTIONS_FAILED_JSON).write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    R.record(out, "DCF判断项", [E.Dispute("代码", DI.GAP_ITEM, (), anchor="g", finding="差距")], "稿")
    d["gap_reasons"] = reasons or {}
    for r in d["rows"]:
        if edit:
            edit(r)
    (out / full.ASSUMPTIONS_JSON).write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    got, pend = full._assume_gate(out), R.pending(out)
    assert bool(got) is bool(pend)
    return got


def _set(driver, year, case="base", v="0.0777"):
    return lambda r: r.update({case: v}) if (r["driver"], r["year"]) == (driver, year) else None


@pytest.mark.parametrize("edit", [None, _set("gm", 1), _set("growth", 2), _set("growth", 1, "bear"), _set("growth", 1, "note", "改字")])
def test_改不相关的数_不算处理(tmp_path, edit):
    got = _gap(tmp_path, [_item("D1")], edit)
    assert "D1" in got.split("怎么处理")[1] and "gap_reasons" in got


def test_改到对应那一年那一项_算处理(tmp_path):
    assert _gap(tmp_path, [_item("D1")], _set("growth", 1)) == ""


def test_差距改没了_算处理(tmp_path):
    assert _gap(tmp_path, [_item("D1")], _set("growth", 1, v="0.13")) == ""


def test_毛利率只认毛利率_营收金额前面几年也算(tmp_path):
    for i, (it, edit, ok) in enumerate([(GM, _set("gm", 2, v="0.5"), True), (GM, _set("growth", 2), False), (GM, _set("gm", 1, v="0.42"), False),
                                        (REV, _set("growth", 1), True), (REV, _set("growth", 2), True), (REV, _set("gm", 2, v="0.46"), False)]):
        out = tmp_path / str(i); out.mkdir()
        assert (_gap(out, [it], edit) == "") is ok, i


def test_两条差距_改到一条_另一条还要写(tmp_path):
    how = _gap(tmp_path, [_item("D1"), GM], _set("growth", 1)).split("怎么处理")[1]
    assert "D3" in how and "D1" not in how
    b = tmp_path / "b"; b.mkdir()
    assert _gap(b, [_item("D1"), GM], _set("growth", 1), {"D3": "产品升级"}) == ""


MODEL = {"mode": "变化", "constants": [], "history": [],
         "factors": [{"key": k, "label": n, "unit": "%", "short": n} for k, n in (("v", "销量"), ("p", "价格"), ("c", "单位成本"))],
         "formulas": {"revenue": "上期(营收) × (1 + 销量) × (1 + 价格)",
                      "gross_margin": "1 - (1 - 上期(毛利率)) × (1 + 单位成本) / (1 + 价格)"}}


@pytest.mark.parametrize("key, year, ok", [("v", 1, True), ("p", 1, True), ("c", 1, False), ("v", 2, False)])
def test_因子写法_第0年的数没存进文件_也认得出改没改到(tmp_path, key, year, ok):
    """真实存档多半是这样：分解式从「上期」推，正式稿里却没有第 0 年的营收和毛利率（在账本里）。"""
    rows = [{"driver": n, "factor_key": k, "year": y, "bear": "1", "base": "2", "bull": "3"} for y in (1, 2) for k, n in
            (("v", "销量"), ("p", "价格"), ("c", "单位成本"))]
    gap = {"id": "D1", "metric": "营收增速", "period": "2026全年", "low": .2, "high": .2, "assumed": .04, "gap": .16, "status": DI.GAP,
           "need_reason": True, "reason": ""}
    d = {"code": "X", "labels": ["FY2026E", "FY2027E"], "model": MODEL, "rows": rows, "disclosed": {**_d(items=[_item("D1")]), "rows": [gap]}}
    (tmp_path / full.ASSUMPTIONS_FAILED_JSON).write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    R.record(tmp_path, "DCF判断项", [E.Dispute("代码", DI.GAP_ITEM, (), anchor="g", finding="差距")], "稿")
    next(r for r in rows if (r["factor_key"], r["year"]) == (key, year))["base"] = "2.5"
    (tmp_path / full.ASSUMPTIONS_JSON).write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    assert (full._assume_gate(tmp_path) == "") is ok and (R.pending(tmp_path) == []) is ok
