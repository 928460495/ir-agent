"""交接表接进三份稿子、判断项、签名、附录（第三批第 2 项）。"""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal as D
from pathlib import Path

import pytest

from ir_agent import assume, assume_review as AR, full, handoff as H, macro_view as MV, strategy as ST, value_chain as VC
from ir_agent import qual_review as Q
from ir_agent.ledger import FactLedger

US = (Path(__file__).resolve().parent.parent / "us-dcf").is_dir()
AS_OF = date(2026, 12, 1)
LINE = "交接: 居民收入放缓压低销量 | 销量 | 第2-3年 | 降低 | 无法量化：没有口径一致的数据 | 「收入放缓」〔D:abcd〕"
TEXT = "\n".join(f"假设: {k} | 第{y}年 | {a} | {b} | {c} | 理由" for y in (1, 2)
                 for k, a, b, c in (("营收增速", "1%", "5%", "9%"), ("毛利率", "40%", "45%", "50%")))


@pytest.mark.parametrize("mod, name", [(MV, "宏观"), (ST, "战略"), (VC, "产业链")])
def test_三份稿子_读得进_提示词有格式_审核有一条(mod, name):
    v = mod.parse(LINE)
    assert [h.title for h in v.handoffs] == ["居民收入放缓压低销量"]
    assert ("交接", "交给估值的结论") in mod.checklist(v) and "交接" in mod.KINDS and "- 交接：" in mod.RULES
    assert "{handoff}" in mod.PROMPT
    old = mod.parse("旧稿没有交接行")
    assert old.handoffs == [] and not any("交接" in x for x in old.read_notes) and all(k != "交接" for k, _ in mod.checklist(old))


def test_交接行读不进去_当场点名():
    bad = "交接: 甲 | 心情 | 第2年 | 提高 | 1% | 「x」"
    for mod in (MV, ST, VC):
        assert any("没读进来" in n for n in mod.parse(bad).read_notes)


def test_没写交接行_只退回一次():
    once = Q.ask_handoff()
    v = MV.parse("旧稿")
    a = once("第一稿", v)
    assert [x.level for x in a] == ["致命"] and a[0].new and "交接" in a[0].why
    assert once("第一稿", v) == [] and once("第二稿", v) == []      # 补过一次仍没有：不再退回，留给审核者看事实
    assert Q.ask_handoff()("稿", MV.parse(LINE)) == []


def _items():
    h = H.read(LINE, "宏观")[0][0]
    i = H.item_id("宏观", h)
    return i, H.block([{"id": i, "module": "宏观", "title": h.title, "target": h.target, "years": h.years, "way": h.way,
                        "size": h.size, "basis": h.basis, "need_reply": True}])


def _a(extra="", block=None):
    a = assume.parse(TEXT + "\n" + extra, 2, us=US)
    a.labels = ["FY2026E", "FY2027E"]
    a.handoff = _items()[1] if block is None else block
    assume.check(a, 2, ledger=FactLedger(), body="", as_of=AS_OF)
    return a


def test_判断项_没回应退回_回应了就过():
    i, _ = _items()
    a = _a()
    got = [v for v in AR.code_issues(TEXT, hay="", facts=a.facts, view=a) if v.subject == H.ITEM]
    assert len(got) == 1 and got[0].level == "致命" and i in got[0].why
    b = _a(f"回应: {i} | 采用 | 营收增速 | 第2年 | -1pp | 收入放缓")
    assert not [v for v in AR.code_issues(TEXT, hay="", facts=b.facts, view=b) if v.subject == H.ITEM]
    assert b.handoff_rows[0]["hints"] == [] and "收入放缓" in b.describe() and i in AR.facts_for_judge(b)


def test_回应行写坏了_说明读不进():
    assert any("没读进来" in n for n in _a("回应: 甲 | 采用").read_notes)


def test_提示词有表和格式_没有表时一字不加():
    i, d = _items()
    p = assume.build_prompt({"handoff": d}, ["FY2026E"], "", us=US)
    assert i in p and "回应: <编号>" in p
    assert assume.build_prompt({"handoff": {}}, ["FY2026E"], "", us=US) == assume.build_prompt({}, ["FY2026E"], "", us=US)


def test_存档读写_旧存档没有这块不报错():
    i, _ = _items()
    a = _a(f"回应: {i} | 不采用 | 幅度太小")
    j = json.loads(json.dumps(assume.to_json(a, code="X")))
    assert j[H.KEY][i]["decision"] == "不采用" and j["handoff"]["rows"][0]["id"] == i
    b, _ = assume.from_json(j)
    assert b.handoff_replies == a.handoff_replies and b.handoff["items"] == a.handoff["items"]
    j.pop("handoff"); j.pop(H.KEY)
    c, _ = assume.from_json(j)
    assert c.handoff == {} and c.handoff_replies == {} and "交接" not in c.describe()
    assert "handoff" not in assume.to_json(c)


@pytest.mark.parametrize("bad", [{"M1": "采用"}, ["x"]])
def test_回应写法不对_停下说清(bad):
    j = assume.to_json(_a(), code="X")
    with pytest.raises(assume.AssumeFailed, match="decision"):
        assume.from_json({**j, H.KEY: bad})


# ── 签名前 ──
def _out(tmp_path, reply=None):
    (tmp_path / "macro_view.md").write_text("# 宏观\n" + LINE + "\n", encoding="utf-8")
    i, _ = _items()
    a = _a(f"回应: {i} | {reply}" if reply else "", H.block(H.load(tmp_path)))
    (tmp_path / full.ASSUMPTIONS_JSON).write_text(json.dumps(assume.to_json(a, code="X"), ensure_ascii=False), encoding="utf-8")
    return i


def test_签名前_没回应停下_写了理由放行(tmp_path):
    i = _out(tmp_path)
    got = full._assume_gate(tmp_path)
    assert f"{i}（宏观：居民收入放缓压低销量）" in got and "handoff_replies" in got and got.startswith("交接表有 1 条没有回应")
    p = tmp_path / full.ASSUMPTIONS_JSON
    d = json.loads(p.read_text(encoding="utf-8"))
    d[H.KEY] = {i: {"decision": "不采用", "reason": "幅度太小"}}
    p.write_text(json.dumps(d), encoding="utf-8")                 # 网站：普通 JSON 写法
    assert full._assume_gate(tmp_path) == ""


def test_签名前_稿子改过_旧回应不沿用(tmp_path):
    i = _out(tmp_path, "采用 | 营收增速 | 第2年 | -1pp | 收入放缓")
    assert full._assume_gate(tmp_path) == ""
    f = tmp_path / "macro_view.md"
    f.write_text(f.read_text(encoding="utf-8").replace("降低", "提高"), encoding="utf-8")
    got = full._assume_gate(tmp_path)
    assert "没有回应" in got and "没有沿用" in got and i in got and "收入放缓" in got


def test_签名前_旧存档没有这块_不停不改(tmp_path):
    _out(tmp_path)
    p = tmp_path / full.ASSUMPTIONS_JSON
    d = json.loads(p.read_text(encoding="utf-8")); d.pop("handoff"); d.pop(H.KEY)
    p.write_text(json.dumps(d), encoding="utf-8")
    before = p.read_bytes()
    assert full._assume_gate(tmp_path) == "" and p.read_bytes() == before


def test_审核停下时记了这条_回应写了就算处理(tmp_path):
    from ir_agent import escalation as E, rulings as R
    i = _out(tmp_path)
    p = tmp_path / full.ASSUMPTIONS_JSON
    (tmp_path / full.ASSUMPTIONS_FAILED_JSON).write_text(p.read_text(encoding="utf-8"), encoding="utf-8")
    R.record(tmp_path, "DCF判断项", [E.Dispute("代码", H.ITEM, (), anchor="h", finding=i)], TEXT)
    got = full._assume_gate(tmp_path)
    assert got.count(i) == 1                                      # 不重复说两遍
    d = json.loads(p.read_text(encoding="utf-8")); d[H.KEY] = {i: {"decision": "采用", "reason": "y"}}
    p.write_text(json.dumps(d), encoding="utf-8")
    assert full._assume_gate(tmp_path) == ""


def test_pending与关口一致_交接表也算_只读(tmp_path):
    from ir_agent import rulings as R
    i = _out(tmp_path, "采用 | 营收增速 | 第2年 | -1pp | 收入放缓")
    assert R.pending(tmp_path) == [] and full._assume_gate(tmp_path) == ""
    f = tmp_path / "macro_view.md"
    f.write_text(f.read_text(encoding="utf-8").replace("降低", "提高"), encoding="utf-8")
    before = {x: x.read_bytes() for x in tmp_path.iterdir()}
    got = R.pending(tmp_path)
    assert [x["id"] for x in got] == [H.load(tmp_path)[0]["id"]] and "交接表" in got[0]["why"] and "没写采用还是不采用" in got[0]["why"]
    assert {x: x.read_bytes() for x in tmp_path.iterdir()} == before
    assert full._assume_gate(tmp_path) and R.pending(tmp_path) == got       # 关口落盘之后仍一致


def test_pending_旧存档没有交接表_空(tmp_path):
    from ir_agent import rulings as R
    _out(tmp_path)
    p = tmp_path / full.ASSUMPTIONS_JSON
    d = json.loads(p.read_text(encoding="utf-8")); d.pop("handoff"); d.pop(H.KEY)
    p.write_text(json.dumps(d), encoding="utf-8")
    assert R.pending(tmp_path) == []
    p.unlink()
    assert R.pending(tmp_path) == []


def test_研报附录带上对照_没有这块时不加():
    i, _ = _items()
    line, md = full._assumption_caveats(_a(f"回应: {i} | 不采用 | 幅度太小"))
    assert "幅度太小" in md and "怎样进估值" in line and not any(c.isdigit() for c in line)
    assert full._assumption_caveats(_a(block={})) == ("", "")
