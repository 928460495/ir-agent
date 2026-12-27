"""假设页最上面的检查区与只展示的参考项（设计 2026-12-26 第三节）。两个仓库同一份，不联网。"""
import copy
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import test_spread as TS

from ir_agent import assume, dcf, value_checks as VC

if TS.US:
    dcf._load_for("AAPL")
else:
    dcf._load(dcf.DEFAULT_DIR)
import checks_sheet as K

UNIT = "百万美元" if TS.US else "亿元"
WORD = "亿美元" if TS.US else "亿元"


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    p, _ = TS._build(tmp_path_factory.mktemp("vc"), with_spread=False)
    return TS._cal(), TS.V_.read_inputs(str(p)), p


# ---------- 参考项 ----------
def test_参考项从稿子里摘出来并换成工作簿单位():
    rest, got, notes = VC.split_ideas(f"上文\n参考项: 机器人 | 300 {WORD} | 25% | 20% | 量产时间不定\n下文", UNIT)
    assert rest == "上文\n下文" and not notes
    assert got == [dict(name="机器人", revenue=30000.0 if TS.US else 300.0, margin=.25, prob=.2, note="量产时间不定")]


@pytest.mark.parametrize("line", [f"机器人 | 300 | 25% | 20% | x", f"机器人 | 300 {WORD} | 25 | 20% | x", "机器人 | 300", f"机器人 | 300 {WORD} | 25% | 120% | x"])
def test_参考项写得不清楚就不读并说明(line):
    _, got, notes = VC.split_ideas("参考项: " + line, UNIT)
    assert not got and len(notes) == 1


def test_参考项进出JSON不丢也不改估值(base):
    cal, _, _ = base
    a = TS._assumptions(cal)
    a.ideas = VC.clean([dict(name="机器人", revenue=300, margin=.2, prob=.1, note="n")])
    b, _ = assume.from_json(assume.to_json(a, code=TS.CODE, approved_by="", approved_at=""), code=TS.CODE)
    assert b.ideas == a.ideas
    assert assume.apply_to(cal, a)["judg"]["growth"] == assume.apply_to(cal, TS._assumptions(cal))["judg"]["growth"]


# ---------- 现价要求什么 ----------
def test_现价要求的变化代回去正好等于现价(base):
    cal, inp, _ = base
    ps = TS.V_.recompute(inp)[1]["ps"]
    for target in (ps * 1.3, ps * .7):
        c = copy.deepcopy(cal); c["meta"]["price"] = target
        x = VC.compute(TS._assumptions(cal), c, inp, TS.V_, TS.US)
        for key, d in (("need_g", "dg"), ("need_m", "dm")):
            i = copy.deepcopy(inp); i[d] = float(i.get(d) or 0) + x[key]
            assert TS.V_.recompute(i)[1]["ps"] == pytest.approx(target, rel=1e-6)
            assert (x[key] > 0) == (target > ps)


def test_得不到现价时给空而不是边界值(base):
    cal, inp, _ = base
    c = copy.deepcopy(cal); c["meta"]["price"] = 1e9
    x = VC.compute(TS._assumptions(cal), c, inp, TS.V_, TS.US)
    assert x["need_g"] is None and x["need_m"] is None


def test_营收下降情景更低_采购承诺按股数摊(base):
    cal, inp, _ = base
    c = copy.deepcopy(cal); c["commit"] = dict(amount=1000.0, note="x")
    x = VC.compute(TS._assumptions(cal), c, inp, TS.V_, TS.US)
    assert x["decline"] < TS.V_.recompute(inp)[1]["ps"]
    assert x["commit"]["ps"] == pytest.approx(1000 / VC._shares(inp))


# ---------- 检查区 ----------
def _with_checks(tmp_path, base, **clamp):
    cal, inp, _ = base
    a = TS._assumptions(cal)
    a.ideas = VC.clean([dict(name="机器人", revenue=300, margin=.2, prob=.1, note="n")])
    out = assume.apply_to(cal, a)
    out["judg"]["drivers"] = assume.to_driver_block(a, cal)
    out["judg"]["checks"] = VC.compute(a, cal, inp, TS.V_, TS.US)
    out.update(clamp)
    p = tmp_path / "c.xlsx"; TS.B_.build(out, str(p))
    return p


def test_检查区与独立复算一致_截断会提醒(tmp_path, base):
    p = _with_checks(tmp_path, base, clamps=["毛利率：截到上限"])
    fails, dv = TS.V_.verify(str(p), quiet=True)
    assert fails == []
    by = {x["key"]: x for x in dv["checks"]}
    assert by["clamp"]["state"] == K.BAD and by["cagr"]["state"] == K.OK
    msg = VC.messages(dv["checks"], K.show)
    assert any("被上下限截断" in m and "1" in m for m in msg)


def test_改坏检查公式验算会报错(tmp_path, base):
    from openpyxl import load_workbook
    p = _with_checks(tmp_path, base)
    wb = load_workbook(p); ws = wb[TS.A_SHEET]
    q = K.find(ws)["cagr"]
    ws.cell(q, 4).value = -1                      # 界线被改低，状态会变成「请核对」
    wb.save(p)
    assert any("前五年营收年复合增速" in f[0] for f in TS.V_.verify(str(p), quiet=True)[0])


@pytest.mark.parametrize("us,rev,p90,p95", [(True, 999, .234, .31), (True, 1000, .165, .222), (True, 4e5, .127, .155),
                                            (False, 19, .299, .395), (False, 500, .187, .228)])
def test_增速界线按基期营收分档(us, rev, p90, p95):
    assert (K._limit(rev, us, 1), K._limit(rev, us, 2)) == (p90, p95)


def test_没有检查区的旧工作簿照常():
    from openpyxl import Workbook
    assert K.verify(Workbook().active, None, [], {}, {}, True) == ([], [])


def test_写死的备用数不能出已签核的估值(tmp_path, monkeypatch, base):
    cal = copy.deepcopy(base[0])
    cal["meta"]["rate_inputs"] = [dict(name="无风险利率", value=.04, date="", source="", status="constant", why="取不到")]
    monkeypatch.setattr(dcf, "_calibrate_us" if TS.US else "_calibrate", lambda *a, **k: (cal, [], {}))
    with pytest.raises(dcf.DcfUnavailable, match="无风险利率"):
        dcf.run(TS.CODE, tmp_path, as_of=TS.AS_OF, assumptions=TS._assumptions(cal), approved_by="某人")


# ---------- 版式 ----------
def _notes(cal):
    from ir_agent import row_notes
    from ir_agent.assume import Basis, BasisKind
    a = TS._assumptions(cal)
    a.opex_rows[0].note = "=改组后下降"
    a.opex_rows[0].bases = [Basis(BasisKind.EXTERNAL, "https://example.com/x", "原文", None)]
    y = int("".join(c for c in cal["periods"]["proj"][1] if c.isdigit())[:4])
    a.disclosed = {"items": [{"id": "D1", "year": y}]}
    a.disclosed_rows = [{"id": "D1", "metric": "营收增速", "period": f"{y}财年", "low": .05, "high": .07, "assumed": .04}]
    return row_notes.build(a, cal, TS.AS_OF, TS.US)


def test_理由来源与外部对照写到对应的行_收起的节不含警告(tmp_path, base):
    from openpyxl import load_workbook
    cal, _, _ = base
    a = TS._assumptions(cal); out = assume.apply_to(cal, a)
    out["judg"]["drivers"] = assume.to_driver_block(a, cal)
    out["judg"]["notes"] = n = _notes(cal)
    item = next(iter(TS.OPEX))
    assert n[item][1]["why"] == "=改组后下降" and "https://example.com/x" in n[item][1]["src"]
    assert "公司指引" in n["营收增速"][2]["ext"] and "5.0%～7.0%" in n["营收增速"][2]["ext"]
    p = tmp_path / "n.xlsx"; TS.B_.build(out, str(p))
    ws = load_workbook(p)[TS.A_SHEET]
    at = {ws.cell(q, 1).value: q for q in range(1, ws.max_row + 1)}
    g2 = at[f"{cal['periods']['proj'][1]} 营收增速"]
    assert "公司指引" in ws.cell(g2, 9).value and "九成" in ws.cell(g2, 9).value
    assert [ws.cell(q, 10).value for q in at.values()].count("改组后下降") == 1          # 等号去掉，不会变成公式
    hidden = [q for q in range(1, ws.max_row + 1) if ws.row_dimensions[q].hidden]
    assert hidden and not any("⚠" in str(ws.cell(q, 1).value or "") + str(ws.cell(q, 2).value or "") for q in hidden)
    assert not any(str(ws.cell(q, 1).value or "").startswith(("锚定开关", "检查：", "结果：", "稳态", "永续增长率")) for q in hidden)


def test_版式不改任何数值(tmp_path, base):
    cal, inp, _ = base
    a = TS._assumptions(cal); out = assume.apply_to(cal, a)
    out["judg"]["drivers"] = assume.to_driver_block(a, cal); out["judg"]["notes"] = _notes(cal)
    p = tmp_path / "m.xlsx"; TS.B_.build(out, str(p))
    assert TS.V_.recompute(TS.V_.read_inputs(str(p)))[1]["ps"] == TS.V_.recompute(inp)[1]["ps"]


# ---------- 折现率确认 ----------
def _rated(cal):
    from ir_agent import rate_card as RC
    a = TS._assumptions(cal); a.rates = RC.block(cal)
    return a, RC


def test_折现率列进清单_与工作簿同一个数(base):
    cal, inp, _ = base
    a, RC = _rated(cal)
    assert f"{TS.V_.recompute(inp)[0 if 'wacc' in TS.V_.recompute(inp)[0] else 1]['wacc']:.2%}" in a.describe() and "股权风险溢价" in a.describe()


def test_股权成本加减进出JSON并写进工作簿(tmp_path, base):
    cal, inp, _ = base
    a, RC = _rated(cal); a.ke_adj, a.ke_why = 0.01, "海外诉讼"
    b, edits = assume.from_json(assume.to_json(a, code=TS.CODE, approved_by="", approved_at=""), code=TS.CODE)
    assert (b.ke_adj, b.ke_why) == (0.01, "海外诉讼") and any("股权成本" in e for e in edits)
    out = assume.apply_to(cal, b); out["judg"]["drivers"] = assume.to_driver_block(b, cal)
    p = tmp_path / "k.xlsx"; TS.B_.build(out, str(p))
    got = TS.V_.read_inputs(str(p))
    assert TS.V_.recompute(got)[1]["ps"] < TS.V_.recompute(inp)[1]["ps"]


@pytest.mark.parametrize("d,word", [({"加减": 1, "理由": "x"}, "不能超过"), ({"加减": 0.01}, "写明原因"), ({"加减": "一点"}, "应写小数"), ([1], "应写成")])
def test_股权成本加减写错要说清(d, word):
    from ir_agent import rate_card as RC
    assert word in RC.clean(d)[2]


def test_建模时折现率变了要提醒(base):
    cal, _, _ = base
    a, RC = _rated(cal)
    assert RC.drift(a.rates, cal, 0) == ""
    c = {**cal, "dcf": {**cal["dcf"], "rf": cal["dcf"]["rf"] + .01}}
    assert "签字时不同" in RC.drift(a.rates, c, 0)


def test_prompt_fills_in_every_unit():
    """「写成 0 亿美元」那句曾漏了替换，提示词里留着 {unit}。"""
    for us in (True, False):
        assert "{" not in VC.prompt(us)
        assert ("0 亿美元" if us else "0 亿元") in VC.prompt(us)
