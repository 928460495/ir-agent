"""A 股一致预期第二来源：核对研报中位数，研报缺位时顶上（spec 2026-12-22-batch3 §4）。不联网。"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal as D
from types import SimpleNamespace

import pytest

from ir_agent import corpus as C
from ir_agent import full, research
from ir_agent.ledger import FactLedger
from ir_agent.sources import cn_consensus as CC
from ir_agent.sources import fetch_status
from ir_agent.sources import reports as R
from ir_agent.sources.snapshot import SnapshotStore
from tests.test_prompt_contract import assert_prompt_safe

TODAY = date.today()
EMPTY = {"code": 9201, "result": None}
THS = """<caption class="hltip m_cap"><span class="fr tip">单位：元</span>汇总--预测年报每股收益 </caption>
<thead><tr><th>年度</th><th>预测机构数</th><th>最小值</th><th>均值</th><th>最大值</th><th>行业平均数</th></tr></thead><tbody>
<tr> <th>2026</th> <td class="tc">18</td> <td>2.48</td> <td>3.39</td> <td>4.23</td> <td>2.75</td> </tr>
<tr> <th>2027</th> <td class="tc">1</td> <td>3.40</td> <td>5.13</td> <td>7.01</td> <td>4.35</td> </tr></tbody></table>
<caption>汇总--预测年报净利润</caption><tbody><tr><th>2028</th><td>18</td><td>60</td><td>82</td><td>102</td><td>49</td></tr></tbody></table>"""


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    fetch_status.reset()
    monkeypatch.setattr("tests.test_prompt_contract.AS_OF", TODAY)
    monkeypatch.setattr("ir_agent.sources.retry.time.sleep", lambda s: None)
    yield
    fetch_status.reset()


def _em(n=18, **years):
    row = {"SECURITY_CODE": "600183", "RATING_ORG_NUM": n}
    for i, (y, mark, eps) in enumerate(years.get("rows", [(2025, "A", 1.37), (2026, "E", 3.44), (2027, "E", 5.23)]), 1):
        row |= {f"YEAR{i}": y, f"YEAR_MARK{i}": mark, f"EPS{i}": eps}
    return {"code": 0, "result": {"data": [row]}}


def _net(monkeypatch, em=None, ths=None):
    seen = []

    def pick(name, v):
        def go(code):
            seen.append(name)
            if isinstance(v, Exception):
                raise v
            return v
        return go
    monkeypatch.setattr(CC, "_em_payload", pick("em", em))
    monkeypatch.setattr(CC, "_ths_page", pick("ths", ths))
    return seen


def test_按年份与标记取_不按位置(monkeypatch, tmp_path):
    _net(monkeypatch, _em(rows=[(2026, "E", 3.44), (2025, "A", 1.37), (2027, "E", 5.23), (2028, "E", None)]))
    c = CC.fetch("600183", TODAY, SnapshotStore(tmp_path))
    assert {y: e.median for y, e in c.eps.items()} == {2026: D("3.44"), 2027: D("5.23")}
    assert c.status == "ok" and c.stat == "均值" and c.eps[2026].n == 18 and c.eps[2026].low is None
    assert c.source_id.startswith("cn_consensus_em") and "东方财富" in c.provider


def test_确实没有与出错分开_出错不存_恢复后重取(monkeypatch, tmp_path):
    st = SnapshotStore(tmp_path)
    _net(monkeypatch, {"code": 9501}, "<html>改版了</html>")
    assert CC.fetch("600183", TODAY, st).status == "error" and not list(tmp_path.iterdir())
    fetch_status.reset()
    _net(monkeypatch, _em())
    assert CC.fetch("600183", TODAY, st).eps[2026].median == D("3.44")
    seen = _net(monkeypatch, EMPTY)
    c = CC.fetch("600768", TODAY, st)
    assert c.status == "none" and not c.has_data() and seen == ["em"]          # 东财说没有，不再问同花顺
    assert CC.fetch("600768", TODAY, st).status == "none" and seen == ["em"]   # 读回存档


@pytest.mark.parametrize("page,status,years", [
    (THS, "ok", [2026]),                                                       # 2027 只有一家，不算一致预期
    ("业绩预测 本年度暂无机构做出业绩预测", "none", []),
    ("F10_同花顺金融服务网", "error", [])])
def test_东财出错时改问同花顺(monkeypatch, tmp_path, page, status, years):
    seen = _net(monkeypatch, OSError("x"), page)
    c = CC.fetch("600183", TODAY, SnapshotStore(tmp_path))
    assert c.status == status and sorted(c.eps) == years and "ths" in seen
    if years:
        assert (c.eps[2026].low, c.eps[2026].median, c.eps[2026].high, c.eps[2026].n) == (D("2.48"), D("3.39"), D("4.23"), 18)
        assert "同花顺" in c.provider and c.source_id.startswith("cn_consensus_ths")


def test_只有一家机构不算一致预期(monkeypatch, tmp_path):
    _net(monkeypatch, _em(n=1))
    c = CC.fetch("600231", TODAY, SnapshotStore(tmp_path))
    assert not c.has_data() and c.status == "ok"


def test_旧时点不用_但能读回当时的快照(monkeypatch, tmp_path):
    st, old = SnapshotStore(tmp_path), TODAY - timedelta(days=4)
    seen = _net(monkeypatch, _em())
    assert CC.fetch("600183", old, st) is None and seen == []
    assert CC.fetch("600183", old, st, today=old).eps[2026].median == D("3.44") and seen == ["em"]
    assert CC.fetch("600183", old, st).eps[2026].median == D("3.44") and seen == ["em"]      # 签名后隔几天再跑，读回
    # 别的时点的存档不能顶替：之后跑过的会带进时点之后的预测
    _net(monkeypatch, _em(rows=[(2026, "E", 3.90)]))
    assert CC.fetch("600183", old + timedelta(1), st, today=old + timedelta(1)).eps[2026].median == D("3.9")
    assert CC.fetch("600183", old, st).eps[2026].median == D("3.44")
    assert CC.fetch("600519", old, st) is None


# ── 怎么用 ───────────────────────────────────────────────

def _main(status="ok", eps="2.97", n=6):
    e = {2026: R.Estimate(2026, n, D(eps), D("2.5"), D("3.1"))} if eps else {}
    return R.Consensus(as_of=TODAY, window_days=180, eps=e, n_reports=n, status=status, why="HTTP 403")


def _other(eps="3.44", status="ok"):
    e = {2026: R.Estimate(2026, 18, D(eps), None, None)} if eps else {}
    return R.Consensus(as_of=TODAY, window_days=0, eps=e, stat="均值", provider="东方财富盈利预测汇总",
                       source_id="cn_consensus_em_20261222000000_ab", status=status)


def test_相差超过一成才提醒():
    c, notes = CC.settle(_main(), _other())
    assert c.eps[2026].median == D("2.97") and c.check.eps[2026].median == D("3.44") and not c.backup
    assert len(notes) == 1 and all(x in notes[0] for x in ("超过 10%", "2.97", "3.44", "6 家", "18 家", "东方财富盈利预测汇总"))
    m, o = _main(eps="2.9700000000"), _other()
    m.eps[2027], o.eps[2027] = R.Estimate(2027, 6, D("4.60"), D(4), D(5)), R.Estimate(2027, 18, D("5.2314"), None, None)
    both = CC.settle(m, o)[1]                                                  # 多个年度合成一条，数字取两位
    assert len(both) == 1 and "2026 年" in both[0] and "2027 年" in both[0] and "2.9700" not in both[0]
    assert CC.settle(_main(), _other("3.23"))[1] == []                         # 差 8.8%
    md = C.consensus_md(c)
    assert "3.44" in md and "⚠" in md.split("第二来源")[1]


@pytest.mark.parametrize("main,words", [
    (_main("error", None), ("取数失败", "备用来源", "均值")),
    (_main("ok", None), ("不足两家", "备用来源", "均值")),
    (_main("none", None), ("可疑", "备用来源", "均值"))])
def test_研报缺位时顶上并说明(main, words):
    c, notes = CC.settle(main, _other())
    assert c.backup and c.eps[2026].median == D("3.44") and len(notes) == 1
    assert all(w in notes[0] for w in words) and "没有券商" not in notes[0]
    md = C.consensus_md(c)
    assert "备用来源" in md and "None" not in md and "离散" not in md
    led = FactLedger()
    for f in CC.check_facts(c):
        led.put(f)
    assert_prompt_safe(C.consensus_prompt(c), led)


def test_第二来源没核成要说出来():
    c, notes = CC.settle(_main(), _other(None, "error"))
    assert c.eps and len(notes) == 1 and "没取到" in notes[0]
    c, notes = CC.settle(_main(), None)                                        # 时点太旧：写进资料，不进清单
    assert notes == [] and "未核对" in C.consensus_md(c)
    m = _main("error", None)
    assert CC.settle(m, None)[0] is m and CC.settle(None, None) == (None, [])


def test_核对值入账_提示词只有占位符_清单收得到():
    c, _ = CC.settle(_main(), _other())
    led = FactLedger()
    for f in R.consensus_facts(c) + CC.check_facts(c.check):
        led.put(f)
    p = C.consensus_prompt(c)
    assert "[[consensus_check.eps@2026FY]]" in p and "不得混算" in p and "相差超过一成" in p
    assert_prompt_safe(p, led)
    f = led.get("consensus_check.eps", "2026FY", as_of=TODAY)
    assert f.value == D("3.44") and f.unit == "元" and f.source_id.startswith("cn_consensus")
    led2 = FactLedger()
    for f in CC.check_facts(_other()):
        led2.put(f)
    r = SimpleNamespace(ledger=led2, quotes=None, period="2025FY", as_of=TODAY)
    assert "2026FY" in full._catalog_periods(r)
    from ir_agent.labels import fact_label, source_label
    assert "第二来源" in fact_label("consensus_check.eps") and "盈利预测" in source_label("cn_consensus_em_2026")


def _load(monkeypatch, tmp_path, main, other):
    monkeypatch.setattr(C, "gather", lambda **k: (SimpleNamespace(docs=[1], summary=lambda: "资料"), main, []))
    monkeypatch.setattr(CC, "fetch", lambda *a, **k: other)
    r = SimpleNamespace(peer_set=None, ledger=FactLedger(), store=SnapshotStore(tmp_path))
    return r, full._load_external("600183", r, TODAY)


def test_接进外部资料一步(monkeypatch, tmp_path):
    r, (md, pr, why) = _load(monkeypatch, tmp_path, _main(), _other())
    assert r.ledger.get("consensus.eps", "2026FY", as_of=TODAY).value == D("2.97")
    assert r.ledger.get("consensus_check.eps", "2026FY", as_of=TODAY).value == D("3.44")
    line = research._format_skipped(why)
    assert "超过 10%" in line and "未生成" not in line and "部分缺失" not in line and "⚠" in line
    r, (md, pr, why) = _load(monkeypatch, tmp_path, _main("error", None), _other())
    assert r.ledger.get("consensus_check.eps", "2026FY", as_of=TODAY).value == D("3.44") and "备用来源" in why
    assert "缺外部校验" not in why and "consensus.eps" not in {k for k, _ in r.ledger._facts}


@pytest.mark.parametrize("first,later", [((_main, ()), (_main, ("error", None))), ((_main, ("error", None)), (_main, ()))])
def test_各阶段主备来源不同时_占位符的含义不变(monkeypatch, tmp_path, first, later):
    """提示词文字是第一阶段写下的，数值由后面阶段重建的账本给。两种数共用一个键，「中位 3.31」会变成「中位 3.44」。"""
    from ir_agent.citation import REF_RE
    r1, (_, pr, _) = _load(monkeypatch, tmp_path, first[0](*first[1]), _other())
    r2, _ = _load(monkeypatch, tmp_path, later[0](*later[1]), _other())
    refs = {(m.group(2), m.group(3)) for m in REF_RE.finditer(pr)}
    both = [(k, p) for k, p in refs if (k, p) in r2.ledger._facts]             # 缺了会被中性化标注，不会换数
    assert ("consensus_check.eps", "2026FY") in both
    for k, p in both:
        assert r1.ledger.get(k, p, as_of=TODAY).value == r2.ledger.get(k, p, as_of=TODAY).value, k


def _ntm_led(kind):
    as_of, led = date(2026, 12, 22), FactLedger()
    c = R.Consensus(as_of=as_of, window_days=0, source_id="cn_consensus_em_1",
                    eps={y: R.Estimate(y, 18, D(y - 2022), D(1), D(9)) for y in (2026, 2027)})
    for f in (CC.check_facts(c) if kind == "backup" else R.consensus_facts(c) + CC.check_facts(c)):
        led.put(f)
    return led, as_of


def test_预期PE_研报缺位时用第二来源并写明():
    from ir_agent.relval_ntm import ntm_from_ledger
    n = ntm_from_ledger(_ntm_led("backup")[0], "1231", date(2026, 12, 22))[1]
    assert "（均值，备用来源：东方财富盈利预测汇总" in n and "同业用的是研报中位数" in n
    assert "中位，东财研报" in ntm_from_ledger(_ntm_led("main")[0], "1231", date(2026, 12, 22))[1]


def test_预期PE的口径差别读者看得到(tmp_path):
    from openpyxl import Workbook, load_workbook
    from ir_agent.relval_ntm import ntm_from_ledger
    from ir_agent.relval_sheet import SHEET, write_sheet
    from tests.test_relval_sheet import DCF_BARE, _res
    res = _res()
    band = next(b for b in res.comps.values() if b is not None)
    res.comps["pe_ntm"] = band
    p = tmp_path / "w.xlsx"
    for kind, seen in (("backup", True), ("main", False)):
        res.target.eps_ntm, res.target.ntm_basis = ntm_from_ledger(_ntm_led(kind)[0], "1231", date(2026, 12, 22))
        Workbook().save(p)
        write_sheet(str(p), res, DCF_BARE)
        row = next(r for r in load_workbook(p)[SHEET].iter_rows(values_only=True) if str(r[0]).startswith("NTM EPS"))
        assert row[2] == res.target.ntm_basis
        assert ("本司的预期每股收益取自备用来源" in res.summary()) is seen


def test_年初时预期不会把没出年报的年度当成最近完整年度():
    from ir_agent.ledger import Fact, Method
    from ir_agent.operators.ratios import annual_periods
    led, day = FactLedger(), date(2027, 2, 15)
    led.put(Fact("revenue", D(1), "元", "2025FY", date(2026, 4, 20), "em", Method.REPORTED))
    c = R.Consensus(as_of=day, window_days=0, eps={2026: R.Estimate(2026, 5, D(3), D(1), D(5))}, source_id="cn_consensus_em_1")
    for f in R.consensus_facts(c) + CC.check_facts(c):
        led.put(f)
    assert annual_periods(led, day) == ["2025FY"]


def test_字段类型变了算出错_不拖垮外部资料也不存档(monkeypatch, tmp_path):
    bad = _em()
    bad["result"]["data"][0]["RATING_ORG_NUM"] = "十八"
    _net(monkeypatch, bad, "占位页")
    c = CC.fetch("600183", TODAY, SnapshotStore(tmp_path))
    assert c.status == "error" and not list(tmp_path.iterdir())
