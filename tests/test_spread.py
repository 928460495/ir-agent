"""第二批第 3 项：悲观、乐观按「约十次里最差、最好的一次」合成；全部同向改名「压力情形」。

工作簿里用公式收窄，复核脚本独立重算；中性值必须一分不变。两个仓库用同一份测试。"""
from __future__ import annotations

import copy
import importlib.util
import json
import math
import pickle
import re
from datetime import date
from decimal import Decimal as D
from pathlib import Path

import pytest
from openpyxl import load_workbook

from ir_agent import assume, dcf, opex_judg, spread
from ir_agent.ledger import FactLedger
from ir_agent.methodology import parse as parse_meth

ROOT = Path(__file__).resolve().parent.parent
US = (ROOT / "us-dcf").is_dir()
CODE, MARKET = ("AAPL", "us") if US else ("600183", "cn")
AS_OF = date(2026, 10, 26)
_, C_, B_, V_ = (dcf._load_for(CODE) if US else dcf._load(dcf.DEFAULT_DIR))
Q = "「依据原文」"
A_SHEET = "1_Assumptions" if US else "1_假设"


def _cal():
    if US:
        s = importlib.util.spec_from_file_location("us_dcf_conftest", ROOT / "us-dcf" / "tests" / "conftest.py")
        m = importlib.util.module_from_spec(s); s.loader.exec_module(m)
        return m.load_cal()
    with open(ROOT / "ashare-dcf" / "tests" / "fixtures" / "cal_600183.pkl", "rb") as f:
        return pickle.load(f)


MODEL = """模式: 变化
因子: 量增 | 出货量同比变化率 | 变化率 | 年报 | 出货量
因子: 价增 | 平均售价同比变化率 | 变化率 | 年报 | 平均售价
因子: 结构 | 产品结构对毛利率的贡献 | pp | 年报 | 结构
公式: 营收 = 上期(营收) × (1 + 量增) × (1 + 价增)
公式: 毛利率 = 上期(毛利率) + 结构 / 100
"""
ROWS = {"量增": ("-3%", "2%", "5%"), "价增": ("-2%", "1%", "3%"), "结构": ("-0.4", "0.2", "0.8")}
OPEX = {"us": {"研发费用率": ("9%", "8%", "7.5%"), "销售及管理费用率": ("7%", "6.5%", "6%"),
               "其他经营费用率": ("0.3%", "0.1%", "0%")},
        "cn": {"销售费用率": ("3%", "2.5%", "2.2%"), "管理费用率": ("5%", "4.5%", "4%"),
               "研发费用率": ("5.5%", "5%", "4.6%")}}[MARKET]
STEADY = {"稳态毛利率": ("38%", "44%", "47%") if US else ("22%", "25%", "28%"), "终值ROIC溢价": ("1%", "3%", "5%"),
          **{f"稳态{k}": v for k, v in OPEX.items()}}
CASH = {"资本开支率": ("4%", "3%", "2.5%"), "有效税率": ("20%", "18%", "17%")} if US else {}


def _assumptions(cal, model=True):
    m = parse_meth(MODEL).model if model else None
    rows = ROWS if model else {"营收增速": ("-3%", "4%", "9%"), "毛利率": ("38%", "44%", "47%") if US
                               else ("22%", "25%", "28%")}
    n = 5
    text = [f"假设: {k} | 第{y}年 | {a} | {b} | {c} | 理由 {Q}" for y in range(1, n + 1) for k, (a, b, c) in rows.items()]
    a = assume.parse("\n".join(text), n, decomps=m) if model else assume.parse("\n".join(text), n)
    from ir_agent.assume import Row

    def pct(x):
        return D(x.rstrip("%")) / 100
    a.market = MARKET
    a.opex_rows = [Row(driver=f"opex:{k}", year=y, bear=pct(v[0]), base=pct(v[1]), bull=pct(v[2]))
                   for k, v in (OPEX | CASH).items() for y in range(1, n + 1)]
    a.steady_rows = [Row(driver=f"steady:{k}", year=0, bear=pct(v[0]), base=pct(v[1]), bull=pct(v[2]))
                     for k, v in STEADY.items()]
    a.labels = list(cal["periods"]["proj"])
    return a


_MADE: dict = {}


def _build(tmp_path, name="w.xlsx", with_spread=True, model=True):
    """同一种工作簿只建一次（建表加逐项重算要十几秒），各测试拿自己的副本去改。"""
    if (with_spread, model) not in _MADE:
        import tempfile
        d = Path(tempfile.mkdtemp())
        p, sp = _make(d, name, with_spread, model)
        _MADE[(with_spread, model)] = (p.read_bytes(), sp)
    raw, sp = _MADE[(with_spread, model)]
    q = tmp_path / name; q.write_bytes(raw)
    return q, copy.deepcopy(sp)


def _make(tmp_path, name, with_spread, model):
    cal = _cal(); a = _assumptions(cal, model)
    out = assume.apply_to(cal, a)
    if model:
        out["judg"]["drivers"] = assume.to_driver_block(a, cal)
    old = tmp_path / ("old_" + name)
    B_.build(copy.deepcopy(out), str(old))
    if not with_spread:
        return old, None
    sp = spread.compute(a, cal, V_.read_inputs(str(old)), V_, C_)
    out["judg"]["spread"] = sp
    p = tmp_path / name
    B_.build(out, str(p))
    return p, sp


# ---------- 表与公式 ----------
def test_相关系数表带来源_样本数_年份():
    ids = {c.id for c in spread.TABLE}
    assert {"rev_gm", "rev_admin", "rev_sell", "same_factor", "early_steady"} <= ids
    for c in spread.TABLE:
        assert -1 <= c.value <= 1 and c.source
        assert c.measured or "假设" in c.source or "借用" in c.source or "取 0" in c.source, c.id
    m = spread.by_id()
    assert (m["rev_admin"].value, m["rev_sell"].value, m["same_factor"].value) == (0.55, 0.35, 0.3)
    assert spread.SAMPLE["years"] == "2015–2025" and spread.SAMPLE["companies"] == 5128
    t = spread.source_text()
    assert "52,489" in t and "经营利润" in t
    assert "没有检验" not in t and "20%" in t and "悲观" in t and "亏损" in t      # 用以前年份的区间检验过，悲观一侧偏窄，要写出来


@pytest.mark.skipif(US, reason="只有 A 股可以填终值所得税率")
def test_填了终值所得税率_照样算得出(stub, tmp_path):
    """它三档必须同值，不是有好有坏的判断项：不进合成名单，也不能让合成出错。"""
    cal = _cal(); a = _assumptions(cal)
    from ir_agent.assume import Row
    a.steady_rows.append(Row(driver="steady:终值所得税率", year=0, bear=D("0.25"), base=D("0.25"), bull=D("0.25")))
    assert "终值所得税率" not in {x.label for x in spread.items_of(a)}
    kw = dict(as_of=AS_OF, ledger=FactLedger(), approved_by="t")
    (tmp_path / "a").mkdir(); (tmp_path / "b").mkdir()
    x = dcf.run(CODE, tmp_path / "a", assumptions=a, **kw)
    y = dcf.run(CODE, tmp_path / "b", assumptions=_assumptions(cal), **kw)
    assert set(x.scenario_ps) == {"bear", "base", "bull"} and x.scenario_ps == y.scenario_ps


def test_单项影响_稳态值真的写进重算(monkeypatch):
    """样例只有五年、没有过渡期，稳态不影响每股价值；这里换成只认稳态的重算，防止漏写。"""
    cal = _cal(); a = _assumptions(cal)
    keys = {"gm": 0.0, **{spread._ITEM_GROUP[n]: 0.0 for n in OPEX}}
    seen = []
    V = type("V", (), {"recompute": staticmethod(lambda i: seen.append((dict(i["steady"]), i["dcf"]["终值 ROIC 收敛溢价"])) or (0, {"ps": 1.0}))})
    inp = {"nj": 5, "ny": 5, "judged": {}, "steady": dict(keys), "dcf": {"终值 ROIC 收敛溢价": 0.0, "永续增长率 g": 0.02}}
    pct = lambda x: float(x.rstrip("%")) / 100              # noqa: E731
    spread._priced(spread._moved(a, {"s:稳态毛利率": 1.0}, "bear"), cal, inp, V, C_, False)
    st, prem = seen[-1]
    assert st["gm"] == pytest.approx(pct(STEADY["稳态毛利率"][0])) and prem == pytest.approx(pct(STEADY["终值ROIC溢价"][1]))
    for n, v in OPEX.items():
        assert st[spread._ITEM_GROUP[n]] == pytest.approx(pct(v[1])), n


def test_收窄比例_手算():
    assert spread.shrink([1, 1], [[1, 0], [0, 1]]) == pytest.approx(1 / math.sqrt(2))
    assert spread.shrink([1, 1], [[1, 1], [1, 1]]) == pytest.approx(1)
    assert spread.shrink([3, 1], [[1, .5], [.5, 1]]) == pytest.approx(math.sqrt(13) / 4)
    assert spread.shrink([0, 0], [[1, 0], [0, 1]]) == 1           # 三档都一样：没有可收窄的
    assert spread.shrink([3, -2.5], [[1, 0], [0, 1]]) is None     # 方向相反的项抵消：全部同向反而比「十次里一次」还浅，算不出
    assert spread.shrink([-1, -1], [[1, 0], [0, 1]]) is None


def _lossy(cal):
    """亏损公司：管理类费用率抬高 50 个百分点。营收长得越快亏得越多，增速的乐观反而拉低每股价值。"""
    a = _assumptions(cal)
    n = "销售及管理费用率" if US else "管理费用率"
    for rows, up in ((a.opex_rows, D("0.50")), (a.steady_rows, D("0.48"))):
        for r in rows:
            if r.driver.endswith(n):
                r.bear, r.base, r.bull = r.bear + up, r.base + up, r.bull + up
    return a


def test_亏损公司_算不出就不给悲观乐观_工作簿也不标(stub, tmp_path, monkeypatch):
    kw = {"us_ctx": {}} if US else {}
    res = dcf.run(CODE, tmp_path, as_of=AS_OF, ledger=FactLedger(), assumptions=_lossy(_cal()), approved_by="t", **kw)
    assert set(res.scenario_ps) == {"base"} and set(res.stress_ps) == {"bear", "bull"}
    w = next(x for x in res.warnings if "悲观、乐观没有算出" in x)
    assert "亏损" in w and "量同比" in w                       # 说明是哪几项、为什么
    j = json.loads((tmp_path / "scenario_spread.json").read_text(encoding="utf-8"))
    assert j["status"] == "failed" and set(j["per_share"]) == {"base", "stress_bear", "stress_bull"}
    assert "valuation.dcf_bear" not in {f.key for f in dcf.to_facts(res, AS_OF)}
    _no_old_names(res.workbook)


def _no_old_names(path):
    """没有收窄的工作簿：表头、选择情景、当前情景都叫压力情形。"""
    wb = load_workbook(path)
    txt = [str(c.value) for ws in wb.worksheets for r in ws.iter_rows() for c in r if isinstance(c.value, str)]
    assert not [t for t in txt if t in ("Bull", "Bear") or ("选择情景" in t and "Bull" in t) or ('"Bull' in t and "CHOOSE" in t)]
    assert any("压力情形" in t for t in txt) and any("没有算出" in t for t in txt)


def test_两项的相关系数按类别查():
    I = spread.Item
    vol, price = I("f:v", "量", "rev", "factor"), I("f:p", "价", "rev", "factor")
    adm, sadm = I("o:管理费用率", "管理费用率", "admin", "opex"), I("s:稳态管理费用率", "稳态管理费用率", "admin", "steady")
    gm, prem = I("f:g", "结构", "gm", "factor"), I("s:终值ROIC溢价", "终值ROIC溢价", "roic", "steady")
    r = spread.rho
    assert r(vol, vol) == 1 and r(vol, price) == .3 and r(vol, price, same=.6) == .6
    assert r(vol, gm) == .05 and r(vol, adm) == .55 and r(adm, sadm) == .55
    assert r(vol, sadm) == pytest.approx(.55 * .55) and r(gm, adm) == 0 and r(prem, vol) == 0
    assert r(price, vol) == r(vol, price) and r(sadm, vol) == r(vol, sadm)


# ---------- 工作簿 ----------
@pytest.mark.parametrize("model", [True, False], ids=["因子分解", "两标量"])
def test_中性值一分不变_压力情形等于原来的三档_新口径在两者之间(tmp_path, model):
    old, _ = _build(tmp_path, "a.xlsx", with_spread=False, model=model)
    new, sp = _build(tmp_path, "b.xlsx", model=model)
    v0, v1 = {}, {}
    assert V_.verify_all_scenarios(str(old), quiet=True, values=v0) == []
    assert V_.verify_all_scenarios(str(new), quiet=True, values=v1) == []
    assert v1["Base"] == v0["Base"]
    assert v1["StressBear"] == pytest.approx(v0["Bear"], rel=1e-9)
    assert v1["StressBull"] == pytest.approx(v0["Bull"], rel=1e-9)
    assert v0["Bear"] < v1["Bear"] < v0["Base"] < v1["Bull"] < v0["Bull"]
    assert set(v0) == {"Bull", "Base", "Bear"}
    # 生成时算的与工作簿公式算出来的是同一个数
    assert v1["Bear"] == pytest.approx(sp["values"]["bear"], rel=1e-6)
    assert v1["Bull"] == pytest.approx(sp["values"]["bull"], rel=1e-6)


def test_悲观乐观两列是公式_单项极端值另列可改(tmp_path):
    p, sp = _build(tmp_path)
    wb = load_workbook(p); a = wb[A_SHEET]
    row = {str(a.cell(r, 1).value): r for r in range(1, a.max_row + 1)}["稳态毛利率"]
    assert str(a.cell(row, 2).value).startswith("=") and str(a.cell(row, 4).value).startswith("=")
    lo, mid, hi = (float(x.rstrip("%")) / 100 for x in STEADY["稳态毛利率"])
    assert (a.cell(row, 7).value, a.cell(row, 3).value, a.cell(row, 8).value) == (hi, mid, lo)
    s = wb[spread.SHEET]
    txt = " ".join(str(c.value) for r in s.iter_rows() for c in r if c.value is not None)
    assert "压力情形" in txt and "假设" in txt and "不是概率保证" in txt and "不是每股价值" in txt
    assert ("借用 A 股" in txt) == US


def test_单项影响被改动时复核报错(tmp_path):
    p, _ = _build(tmp_path)
    wb = load_workbook(p); s = wb[spread.SHEET]
    r = next(r for r in range(1, s.max_row + 1) if str(s.cell(r, 1).value) == "出货量同比变化率")
    s.cell(r, 3).value = float(s.cell(r, 3).value) * 1.5
    q = tmp_path / "bad.xlsx"; wb.save(q)
    fails = V_.verify_all_scenarios(str(q), quiet=True)
    assert any("单项影响" in str(f) for f in fails)


def test_收窄公式被改动时复核报错(tmp_path):
    p, _ = _build(tmp_path)
    wb = load_workbook(p); s = wb[spread.SHEET]
    r = next(r for r in range(1, s.max_row + 1) if str(s.cell(r, 1).value).startswith("收窄比例（生效）"))
    s.cell(r, 2).value = 0.9
    q = tmp_path / "bad.xlsx"; wb.save(q)
    assert any("收窄比例" in str(f) for f in V_.verify_all_scenarios(str(q), quiet=True))


def test_同组相关系数改成零或零点六_悲观更浅或更深(tmp_path):
    _, sp = _build(tmp_path)
    alt = sp["alt"]
    assert alt["0"]["bear"] > sp["values"]["bear"] > alt["0.6"]["bear"] > sp["values"]["stress_bear"]
    assert alt["0"]["bull"] < sp["values"]["bull"] < alt["0.6"]["bull"] < sp["values"]["stress_bull"]


@pytest.mark.skipif(US, reason="资本开支随各档增速变，只有 A 股工作簿有")
def test_A股资本开支随收窄后的增速走(tmp_path):
    p, _ = _build(tmp_path)
    wb = load_workbook(p); a = wb[A_SHEET]
    a.cell(V_._find(V_._rowmap(a), "选择情景"), 2).value = 3
    q = tmp_path / "bear.xlsx"; wb.save(q)
    inp = V_.read_inputs(str(q)); ju = _cal()["judg"]
    want = C_._capex_from_growth({"x": inp["growth"]}, ju.get("fa_turn", 2.0), ju.get("maint_rate", 0.05))["x"]
    assert inp["capex"][1:] == pytest.approx(want[1:], abs=1e-9)


def test_很小的数不会让复核读不出公式():
    """收窄后的因子可能小于万分之一，写成 -6e-05 时原来的解析器会放弃整条算式（格力 000651 存档重算发现）。"""
    from openpyxl import Workbook
    wb = Workbook(); w = wb.active
    w["B1"], w["B2"], w["B3"] = -6e-05, 100.0, "=B2*(1+B1)"
    assert V_._cell_value(wb, w, "B3") == pytest.approx(99.994, abs=1e-12)


# ---------- 接入估值 ----------
@pytest.fixture
def stub(monkeypatch):
    monkeypatch.setattr(dcf, "_calibrate_us" if US else "_calibrate", lambda *a, **k: (_cal(), [], None))


def _run(tmp_path, **k):
    kw = {"us_ctx": {}} if US else {}
    return dcf.run(CODE, tmp_path, as_of=AS_OF, ledger=FactLedger(), assumptions=_assumptions(_cal()),
                   approved_by="t", **kw, **k)


def test_估值结果_事实_摘要_存档(stub, tmp_path):
    res = _run(tmp_path)
    assert res.verified, res.warnings
    assert set(res.scenario_ps) == {"bear", "base", "bull"} and set(res.stress_ps) == {"bear", "bull"}
    assert res.scenario_ps["base"] == res.value_per_share
    got = {f.key: f.value for f in dcf.to_facts(res, AS_OF)}
    assert got["valuation.dcf_stress_bear"] < got["valuation.dcf_bear"] < got["valuation.dcf_base"]
    assert got["valuation.dcf_base"] < got["valuation.dcf_bull"] < got["valuation.dcf_stress_bull"]
    for k in ("dcf_bear_corr0", "dcf_bull_corr0", "dcf_bear_corr6", "dcf_bull_corr6"):
        assert f"valuation.{k}" in got
    s = res.summary()
    assert "压力情形" in s and "不是概率保证" in s and "不是每股价值" in s and "假设" in s
    assert ("借用 A 股" in s) == US
    # 这几行进研报提示词：除占位符外不得有阿拉伯数字（裸数字审计）
    for line in s.splitlines():
        if "DCF 三档" in line or "压力情形" in line or "同一组因子" in line:
            assert not re.search(r"\d", re.sub(r"\[\[.*?\]\]", "", line)), line
    j = json.loads((tmp_path / "scenario_spread.json").read_text(encoding="utf-8"))
    assert j["schema"] == 1 and j["per_share"]["bear"] == pytest.approx(float(res.scenario_ps["bear"]), abs=0.005)
    assert j["same_group"]["value"] == 0.3 and j["same_group"]["assumed"] is True
    assert {x["same_group"] for x in j["sensitivity"]} == {0, 0.6}
    assert 0 < j["shrink"]["bear"] <= 1 and j["items"][0]["label"]
    assert j["borrowed_from_cn"] is US


def test_算不出收窄比例时不把旧口径冒充新口径(stub, tmp_path, monkeypatch):
    def boom(*a, **k):
        raise ValueError("坏了")
    monkeypatch.setattr(spread, "compute", boom)
    res = _run(tmp_path)
    assert res.verified and set(res.stress_ps) == {"bear", "bull"} and set(res.scenario_ps) == {"base"}
    _no_old_names(res.workbook)
    assert any("悲观、乐观没有算出" in w for w in res.warnings)
    assert "valuation.dcf_bear" not in {f.key for f in dcf.to_facts(res, AS_OF)}
    assert json.loads((tmp_path / "scenario_spread.json").read_text(encoding="utf-8"))["status"] == "failed"


def test_提示词写明悲观是五年合起来看():
    from ir_agent import assume_review, stance
    assert "不是每一年都最差" in spread.CASE_DEF and "五年合起来" in spread.CASE_DEF
    src = Path(assume.__file__).read_text(encoding="utf-8")
    assert "CASE_DEF" in src
    assert spread.CASE_DEF in assume_review.RULES
    assert spread.CASE_DEF in stance._JUDGE_B


def test_重算脚本没有本机路径():
    t = (ROOT / "scripts" / "estimate_scenario_corr.py").read_text(encoding="utf-8")
    assert "/Users/" not in t and "/private/" not in t and "Desktop" not in t


@pytest.mark.parametrize("model", [True, False], ids=["因子分解", "两标量"])
def test_研报取值表与工作簿三档逐格一致(tmp_path, model):
    from ir_agent import plan_table
    p, sp = _build(tmp_path, model=model)
    cal = _cal(); a = _assumptions(cal, model)
    a.base_revenue = assume._base_revenue_of(cal)
    ref = load_workbook(p); s = ref[A_SHEET]
    pick = next(s.cell(r, 2) for r in range(1, s.max_row + 1) if str(s.cell(r, 1).value).startswith("选择情景"))
    mid = V_.read_inputs(str(p))["judged"]
    k = {c: D(str(round(v, 4))) for c, v in sp["shrink"].items()}          # 存进 scenario_spread.json 的就是四位小数
    plan = plan_table.build(a, as_of=AS_OF, base_margin=assume._base_margin_of(cal), shrink=k,
                            at=assume.anchor_y1_of(assume.anchor_from_cal(cal)))
    rows = {r.name: r.cells for r in plan.rows}
    want = {"营收增速": "growth", "毛利率": "gm", **{n: spread._ITEM_GROUP[n] for n in OPEX}}
    for scen, c in ((1, "bull"), (2, "base"), (3, "bear")):
        pick.value = scen
        q = tmp_path / f"s{scen}.xlsx"; ref.save(q)
        inp = V_.read_inputs(str(q)); live = V_.live_paths(inp)
        got = {**inp["judged"], "growth": live["growth"], "gm": live["gm"]}            # 首年按季度估算替换之后的，才是每股价值用的
        assert scen == 2 or inp["judged"]["growth"] != mid["growth"]
        for name, key in want.items():
            mine = [float(x[c].value) for _, x in sorted(rows[name].items())]
            assert mine == pytest.approx([float(v) for v in got[key]][:len(mine)], abs=2e-5), (name, c)
