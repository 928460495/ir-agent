"""`rulings.pending`：网站只读地问「还有哪些审核意见挡着签字」，必须与真实关口逐条一致；
以及意见处理完后标记由代码删。不调模型、不联网。"""
from __future__ import annotations

import datetime
import hashlib
import json

import pytest

from ir_agent import escalation as E, full, rulings as R
from ir_agent import strategy as ST
from tests.test_qual_stage import _Reached
from tests.test_rulings import TestAssumptions, TestDrivers, TestGapReasons, _read, _rule

DAY = datetime.date(2026, 10, 17)
QUAL = {"宏观定性": "macro_view.md", "战略分析": "strategy.md", "产业链": "value_chain.md"}
OLD = "甲成立。乙存疑。丙成立。"


# ---------- 六个模块：造一份停下时的存档 ----------

def _qual(out, module, ds=None, draft=OLD):
    ds = ds or [E.Dispute("五力", "乙", (2,), anchor="乙", finding="口径不对")]
    R.record(out, module, ds, draft)
    (out / QUAL[module]).write_text(E.mark(draft, ds, module), encoding="utf-8")


def _edit(out, name, old, new):
    p = out / name
    s = p.read_text(encoding="utf-8")
    assert old in s
    p.write_text(s.replace(old, new), encoding="utf-8")


def _factors(out, *, ascii_=False):
    m = E.MARKER.format(module="因子联网结论", anchor="f份额")
    (out / full.FACTORS_JSON).write_text(json.dumps({"factors": {"f": {"note": "", "conclusions": [
        {"claim": "份额 30%。" + m}, {"claim": "别的结论。"}]}}}, ensure_ascii=ascii_), encoding="utf-8")
    R.record(out, "因子联网结论", [E.Dispute("结论", "份额", (), anchor="f份额", finding="原文 20%")], texts={"f份额": ["份额 30%。"]})


def _drivers(out, now=lambda s: s):
    TestDrivers()._setup(out, now)


def _dcf(out, now="3"):
    TestAssumptions()._setup(out, now)


# ---------- 真实关口：放行返回 True，停下返回 False ----------

@pytest.fixture
def gate(tmp_path, monkeypatch):
    def reached(*a, **k):
        raise _Reached()

    def run(module):
        with monkeypatch.context() as mp:
            mp.setattr(R, "stamp", reached)
            for f in (full.BRIEF, full.STANCE_B):
                (tmp_path / f).write_text("{}", encoding="utf-8")
            try:
                if module in QUAL:
                    full.run_brief("600176", None, DAY, tmp_path, "xhl")
                elif module == "驱动因子分解":
                    full._research_methodology("600176", None, tmp_path, None, judge=None)
                    return True
                elif module == "因子联网结论":
                    full.run_assume("600176", None, DAY, tmp_path, "xhl")
                else:
                    full.run_valuation("600176", None, DAY, tmp_path, "xhl")
            except _Reached:
                return True
            except (SystemExit, full.MethodologyStop):
                return False
        raise AssertionError("既没放行也没停下")
    return run


def _hash(out):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in out.iterdir()}


def _agree(out, gate, module, blocked: list[str]):
    """pending 不改任何文件；返回的 id 如预期；真实关口与它一致。"""
    before = _hash(out)
    got = R.pending(out)
    assert _hash(out) == before, "pending 不许写文件"
    assert [x["id"] for x in got] == blocked, got
    assert all(set(x) == {"id", "why"} and x["why"].strip() for x in got)
    assert gate(module) is (not blocked)
    return got


CASES = {
    "宏观定性": (lambda o: _qual(o, "宏观定性"), lambda o: _edit(o, "macro_view.md", "乙存疑", "乙有据")),
    "战略分析": (lambda o: _qual(o, "战略分析"), lambda o: _edit(o, "strategy.md", "乙存疑", "乙有据")),
    "产业链": (lambda o: _qual(o, "产业链"), lambda o: _edit(o, "value_chain.md", "乙存疑", "乙有据")),
    "驱动因子分解": (_drivers, lambda o: _drivers(o, lambda s: s.replace("提价对毛利率的累计贡献", "提价对毛利率的当年贡献"))),
    "因子联网结论": (_factors, lambda o: _edit(o, full.FACTORS_JSON, "30%", "20%")),
    "DCF判断项": (_dcf, lambda o: _dcf(o, "4")),
}


@pytest.mark.parametrize("module", CASES)
class TestSixModules:
    def test_没处理_挡住(self, tmp_path, gate, module):
        CASES[module][0](tmp_path)
        assert "没有写明理由" in _agree(tmp_path, gate, module, [f"{module}-1"])[0]["why"]

    def test_改了那一处_标记没删也放行(self, tmp_path, gate, module):
        CASES[module][0](tmp_path)
        CASES[module][1](tmp_path)
        _agree(tmp_path, gate, module, [])

    def test_写了理由_放行(self, tmp_path, gate, module):
        CASES[module][0](tmp_path)
        _rule(tmp_path, decision=R.OVERRULE, reason="口径不同")
        _agree(tmp_path, gate, module, [])

    def test_只写不成立没写理由_挡住(self, tmp_path, gate, module):
        CASES[module][0](tmp_path)
        _rule(tmp_path, decision=R.OVERRULE, reason=" ")
        assert "没写理由" in _agree(tmp_path, gate, module, [f"{module}-1"])[0]["why"]


# ---------- 试跑查出的四种情况 ----------

@pytest.mark.parametrize("module", QUAL)
def test_一_只在句末加字_原句还在_仍挡住_说清楚(tmp_path, gate, module):
    _qual(tmp_path, module)
    _edit(tmp_path, QUAL[module], "乙存疑。", "乙存疑。但有新证据。")
    assert "原句还在" in _agree(tmp_path, gate, module, [f"{module}-1"])[0]["why"]


def test_一_因子结论末尾加字_仍挡住(tmp_path, gate):
    _factors(tmp_path)
    _edit(tmp_path, full.FACTORS_JSON, "份额 30%。", "份额 30%。另见年报。")
    assert "原句还在" in _agree(tmp_path, gate, "因子联网结论", ["因子联网结论-1"])[0]["why"]


@pytest.mark.parametrize("module", QUAL)
def test_二_改了原句没删标记_关口放行时标记已由代码删掉(tmp_path, gate, module):
    _qual(tmp_path, module)
    _edit(tmp_path, QUAL[module], "乙存疑", "乙有据")
    _agree(tmp_path, gate, module, [])
    assert (tmp_path / QUAL[module]).read_text(encoding="utf-8") == "甲成立。乙有据。丙成立。"


@pytest.mark.parametrize("ascii_", [False, True])
def test_二_因子结论改了没删标记_由代码删掉_别处不动(tmp_path, gate, ascii_):
    _factors(tmp_path, ascii_=ascii_)
    _edit(tmp_path, full.FACTORS_JSON, "30%", "20%")
    _agree(tmp_path, gate, "因子联网结论", [])
    got = json.loads((tmp_path / full.FACTORS_JSON).read_text(encoding="utf-8"))["factors"]["f"]["conclusions"]
    assert [c["claim"] for c in got] == ["份额 20%。", "别的结论。"]


def test_三_两条差距只写了一条理由_仍挡住_点名缺哪条(tmp_path, gate):
    TestGapReasons()._setup(tmp_path, {"D1": "基数影响"})
    why = _agree(tmp_path, gate, "DCF判断项", ["DCF判断项-1"])[0]["why"]
    assert "D3" in why and "D1" not in why
    TestGapReasons()._setup(tmp_path, {"D1": "基数影响", "D3": "剥离未计入"})
    _agree(tmp_path, gate, "DCF判断项", [])


def test_四_改了别的格子不算_改了点名的格子不用另作标注(tmp_path, gate):
    _dcf(tmp_path)
    d = json.loads((tmp_path / full.ASSUMPTIONS_JSON).read_text(encoding="utf-8"))
    row = next(i for i, x in enumerate(d["rows"]) if "提价" not in json.dumps(x, ensure_ascii=False))
    d["rows"][row]["note"] = "改了别处"
    (tmp_path / full.ASSUMPTIONS_JSON).write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    _agree(tmp_path, gate, "DCF判断项", ["DCF判断项-1"])
    _dcf(tmp_path, "4")
    _agree(tmp_path, gate, "DCF判断项", [])


# ---------- 边界 ----------

def test_没有裁决文件_空列表(tmp_path):
    assert R.pending(tmp_path) == []
    _qual(tmp_path, "战略分析")
    (tmp_path / R.FILE).unlink()
    assert R.pending(tmp_path) == []


@pytest.mark.parametrize("module", CASES)
def test_稿子还不存在_会重做_不算挡住(tmp_path, module):
    CASES[module][0](tmp_path)
    (tmp_path / {**QUAL, "驱动因子分解": full.DRIVERS_MD, "因子联网结论": full.FACTORS_JSON,
                 "DCF判断项": full.ASSUMPTIONS_JSON}[module]).unlink()
    assert R.pending(tmp_path) == []


def test_同一锚点两条意见_只处理一条_标记留着(tmp_path, gate):
    ds = [E.Dispute("取值", "乙", (1,), anchor="乙", finding="甲"), E.Dispute("依据", "乙", (2,), anchor="乙", finding="乙")]
    _qual(tmp_path, "战略分析", ds)
    _edit(tmp_path, "strategy.md", "甲成立", "甲有据")
    _agree(tmp_path, gate, "战略分析", ["战略分析-2"])
    assert "待人工裁决" in (tmp_path / "strategy.md").read_text(encoding="utf-8")
    _rule(tmp_path, 1, decision=R.OVERRULE, reason="理由")          # 一条改了、一条写理由
    _agree(tmp_path, gate, "战略分析", [])
    assert "待人工裁决" not in (tmp_path / "strategy.md").read_text(encoding="utf-8")


def test_标记没有对应的裁决条目_照旧挡住_id为空(tmp_path, gate):
    _qual(tmp_path, "战略分析")
    _rule(tmp_path, decision=R.OVERRULE, reason="理由")
    p = tmp_path / "strategy.md"
    p.write_text(p.read_text(encoding="utf-8") + E.MARKER.format(module="战略分析", anchor="别的"), encoding="utf-8")
    why = _agree(tmp_path, gate, "战略分析", [""])[0]["why"]
    assert "strategy.md" in why and "别的" in why


def test_改完有一行读不进去_挡住_id为空(tmp_path, gate):
    _qual(tmp_path, "宏观定性")
    _edit(tmp_path, "macro_view.md", "乙存疑", "乙有据")
    p = tmp_path / "macro_view.md"
    p.write_text(p.read_text(encoding="utf-8") + "\n行业周期: 高位震荡 | 同步 | 依据", encoding="utf-8")
    (tmp_path / "macro_view_loop.json").write_text('{"rules": 2}', encoding="utf-8")
    why = _agree(tmp_path, gate, "宏观定性", [""])[0]["why"]
    assert "macro_view.md" in why and "高位震荡" in why


def test_裁决文件写坏_说一条_不抛错(tmp_path, gate):
    _qual(tmp_path, "战略分析")
    (tmp_path / R.FILE).write_text("{坏", encoding="utf-8")
    assert "读不回" in _agree(tmp_path, gate, "战略分析", [""])[0]["why"]


def test_因子文件写坏_挡住(tmp_path, gate):
    _factors(tmp_path)
    (tmp_path / full.FACTORS_JSON).write_text("{坏", encoding="utf-8")
    assert "读不回" in _agree(tmp_path, gate, "因子联网结论", [""])[0]["why"]


def test_多个模块一起列出(tmp_path):
    _qual(tmp_path, "战略分析")
    _factors(tmp_path)
    _dcf(tmp_path)
    assert [x["id"] for x in R.pending(tmp_path)] == ["战略分析-1", "因子联网结论-1", "DCF判断项-1"]


def test_没点名句子的意见_说明是整份没动(tmp_path, gate):
    _qual(tmp_path, "战略分析", [E.Dispute("缺项", "买方议价", (), anchor="买方议价", finding="没写")])
    why = _agree(tmp_path, gate, "战略分析", ["战略分析-1"])[0]["why"]
    assert "没有点名" in why and "原句还在" not in why


def test_因子说明里并排的几条争议_改一条不算处理了另一条(tmp_path, gate):
    m = {a: E.MARKER.format(module="因子联网结论", anchor=a) for a in ("f甲", "f乙")}
    note = f"没搜到结论；数值 f·甲 的争议记在这里：{m['f甲']}；数值 f·乙 的争议记在这里：{m['f乙']}"
    (tmp_path / full.FACTORS_JSON).write_text(json.dumps({"factors": {"f": {"note": note, "conclusions": []}}},
                                                         ensure_ascii=False), encoding="utf-8")

    class FD:
        disputes = [E.Dispute("数值", "f·甲", (), anchor="f甲", finding="x"), E.Dispute("数值", "f·乙", (), anchor="f乙", finding="y")]
    full._record_factor_rulings(tmp_path, {"f": FD()})
    _agree(tmp_path, gate, "因子联网结论", ["因子联网结论-1", "因子联网结论-2"])
    _edit(tmp_path, full.FACTORS_JSON, "数值 f·甲 的争议记在这里：", "甲已核对：")
    _agree(tmp_path, gate, "因子联网结论", ["因子联网结论-2"])
    s = (tmp_path / full.FACTORS_JSON).read_text(encoding="utf-8")
    assert m["f甲"] not in s and m["f乙"] in s


def test_读不进去的行_写理由也挡住_改好才放行(tmp_path, gate):
    bad = "护城河: 宽"
    _qual(tmp_path, "战略分析", [E.Dispute("代码", "S1", (1,), anchor="S1", finding="没读进来", unread=True)], bad)
    _rule(tmp_path, decision=R.OVERRULE, reason="没问题")
    assert "不能靠写理由放行" in _agree(tmp_path, gate, "战略分析", ["战略分析-1"])[0]["why"]
    _edit(tmp_path, "strategy.md", bad, "护城河: 无形资产 | 宽 | 依据")
    _agree(tmp_path, gate, "战略分析", [])


def test_一条意见点名两条因子结论_只改一条仍挡住(tmp_path, gate):
    m = E.MARKER.format(module="因子联网结论", anchor="f文章1")
    (tmp_path / full.FACTORS_JSON).write_text(json.dumps({"factors": {"f": {"note": "", "conclusions": [
        {"claim": "产能 120 万吨。" + m}, {"claim": "价格上涨。" + m}]}}}, ensure_ascii=False), encoding="utf-8")

    class FD:
        disputes = [E.Dispute("文章", "f·文章1", (), anchor="f文章1", finding="文章是旧的")]
    full._record_factor_rulings(tmp_path, {"f": FD()})
    _edit(tmp_path, full.FACTORS_JSON, "120", "100")
    assert "原句还在" in _agree(tmp_path, gate, "因子联网结论", ["因子联网结论-1"])[0]["why"]
    assert (tmp_path / full.FACTORS_JSON).read_text(encoding="utf-8").count(m) == 2
    _edit(tmp_path, full.FACTORS_JSON, "价格上涨", "价格持平")
    _agree(tmp_path, gate, "因子联网结论", [])
    assert m not in (tmp_path / full.FACTORS_JSON).read_text(encoding="utf-8")
