"""交接表（第三批第 2 项）：读行、编号、回应、旧回应对不上、停下的原话、旧存档不受影响。"""
from __future__ import annotations

import json

import pytest

from ir_agent import handoff as H

M1 = "交接: 居民收入放缓压低销量 | 销量 | 第2-3年 | 降低 | -1%~-2%：历史上同类时期的降幅 | 「收入增速回落」〔D:abcd〕"
M2 = "交接: 汇率影响很小 | 不进模型 | — | — | 海外收入占比低 | [[revenue@2025FY]]"
S1 = "交接: 客户集中 | 份额 | 第2年 | 降低 | 无法量化：没有取到流失率 | 「前五名客户」〔年报·主要客户〕"
C1 = "交接: 原料涨价 | 毛利率 | 第1年 | 降低 | -0.5pp：原料占比乘涨幅 | 「铜价上涨」〔D:ef01〕"


def _write(out, macro=(M1, M2), strat=(S1,), chain=(C1,)):
    for n, ls in (("macro_view.md", macro), ("strategy.md", strat), ("value_chain.md", chain)):
        (out / n).write_text("# 稿\n正文。\n" + "\n".join(ls) + "\n", encoding="utf-8")
    return H.load(out)


def _ids(items):
    return {x["title"]: x["id"] for x in items}


# ── 读稿 ──
def test_读出六段_列表前缀也认():
    items, notes = H.read("- **" + M1.replace("交接:", "交接**:") + "\n2. " + S1, "宏观")
    assert [(i.title, i.target, i.years, i.way) for i in items] == [
        ("居民收入放缓压低销量", "销量", "第2-3年", "降低"), ("客户集中", "份额", "第2年", "降低")]
    assert notes == []


@pytest.mark.parametrize("line, word", [
    ("交接: 甲 | 销量 | 第2年", "字段不足"),
    ("交接: 甲 | 折现率 | 第2年 | 提高 | 1% | 「x」", "折现率里"),
    ("交接: 甲 | 心情 | 第2年 | 提高 | 1% | 「x」", "没读进来"),
    ("交接: 甲 | 销量 | 第2年 | 提高 | 很多 | 「x」", "幅度没有写数"),
    ("交接: 甲 | 销量 | 以后 | 提高 | 1% | 「x」", "哪几年"),
    ("交接: 甲 | 销量 | 第2年 | 变化 | 1% | 「x」", "方向"),
    ("交接: 甲 | 不进模型 | — | — | — | 「x」", "没有写原因")])
def test_写法不对时说明(line, word):
    assert word in "；".join(H.read(line, "宏观")[1])


def test_没写交接行_只是事实():
    assert "没有写" in H.facts([])[0]
    assert H.facts(H.read(M1, "宏观")[0]) == []


# ── 编号 ──
def test_编号不随顺序和标点变_内容变了就变(tmp_path):
    a = _ids(_write(tmp_path))
    b = _ids(_write(tmp_path, macro=(M2, M1.replace("居民收入放缓压低销量", "居民收入放缓，压低销量"))))
    assert set(a.values()) == set(b.values()) and len(set(a.values())) == 4
    c = _ids(_write(tmp_path, macro=(M1.replace("-1%~-2%", "-3%"), M2)))
    assert c["居民收入放缓压低销量"] != a["居民收入放缓压低销量"] and c["客户集中"] == a["客户集中"]


def test_提示词里的写法和代码读的一致():
    for m in ("宏观", "战略", "产业链"):
        assert H.FORMAT in H.writer(m)
    assert "折现率" in H.writer("宏观")


# ── 旧存档 ──
def test_旧稿没有交接行_没有表_什么都不查(tmp_path):
    assert _write(tmp_path, (), (), ()) == [] and H.load(tmp_path / "没有") == []
    assert H.block([]) == {} and H.prompt({}) == "" and H.lines({}) == [] and H.rows({}, {}) == [] and H.missing(None) == []
    p = tmp_path / "assumptions.json"
    p.write_text('{"rows": []}', encoding="utf-8")
    _write(tmp_path)
    before = p.read_bytes()
    assert H.save_synced(p, H.load(tmp_path)) == ([], []) and p.read_bytes() == before


# ── 回应 ──
def test_读回应_不采用可以省中间三段():
    text, got, notes = H.split_replies(
        "假设: 营收增速 | 第1年 | 1% | 2% | 3% | 理由\n- 回应: M1a2b | 采用 | 销量 | 第2-3年 | -1pp | 收入放缓\n回应: S0c1d | 不采用 | 已算过\n回应: C9 | 随便")
    assert text == "假设: 营收增速 | 第1年 | 1% | 2% | 3% | 理由"
    assert got["M1a2b"] == {"decision": "采用", "factor": "销量", "years": "第2-3年", "effect": "-1pp", "reason": "收入放缓"}
    assert got["S0c1d"]["decision"] == "不采用" and got["S0c1d"]["reason"] == "已算过"
    assert len(notes) == 1 and "没读进来" in notes[0]


def test_缺回应_写了理由就过_不进模型的不用回应(tmp_path):
    items = _write(tmp_path)
    i = _ids(items)
    d = H.block(items)
    assert {r["title"] for r in H.missing(H.rows(d, {}))} == {"居民收入放缓压低销量", "客户集中", "原料涨价"}
    rep = {i["居民收入放缓压低销量"]: {"decision": "不采用", "reason": "幅度太小"},
           i["客户集中"]: {"decision": "采用", "reason": ""}, i["原料涨价"]: {"decision": "", "reason": "x"}}
    lack = {r["title"]: r["lack"] for r in H.missing(H.rows(d, rep))}
    assert set(lack) == {"客户集中", "原料涨价"} and "理由" in lack["客户集中"] and "不采用" in lack["原料涨价"]
    v, = H.issues(H.rows(d, rep))
    assert v.level == "致命" and v.subject == H.ITEM and i["客户集中"] in v.why and "回应:" in v.suggest
    assert H.issues(H.rows(d, {k: {"decision": "采用", "reason": "y"} for k in i.values()})) == []


def _hint(d, i, names=("销量", "价格", "毛利率"), **r):
    return next(x for x in H.rows(d, {i: {"decision": "采用", "reason": "y", **r}}, list(names)) if x["id"] == i)["hints"]


def test_代码只提示的几种疑点(tmp_path):
    items = _write(tmp_path)
    d, i = H.block(items), _ids(items)["居民收入放缓压低销量"]
    ok = dict(factor="销量", years="第2-3年", effect="-1pp")
    assert _hint(d, i, **ok) == []
    assert "不在" in _hint(d, i, **{**ok, "factor": "天气"})[0]
    assert "不会起作用" in _hint(d, i, **{**ok, "factor": "永续增长率"})[0]
    assert "方向相反" in _hint(d, i, **{**ok, "effect": "+1pp"})[0]
    assert _hint(d, i, **{**ok, "years": ""}) == [] and "哪几年" in _hint(d, i, **{**ok, "years": "以后"})[0]     # 没写：用结论自己的年份


def test_同一因子同一年落了两条_提示重复(tmp_path):
    items = _write(tmp_path)
    i = _ids(items)
    r = dict(decision="采用", reason="y", factor="销量", years="第2年", effect="-1pp")
    got = H.rows(H.block(items), {i["居民收入放缓压低销量"]: r, i["客户集中"]: r}, ["销量"])
    assert any("算了两遍" in h for x in got for h in x["hints"])
    got = H.rows(H.block(items), {i["居民收入放缓压低销量"]: r, i["客户集中"]: {**r, "years": "第4年"}}, ["销量"])
    assert not any("算了两遍" in h for x in got for h in x["hints"])


# ── 稿子改了，旧回应对不上 ──
def _saved(tmp_path, reason="已看过"):
    items = _write(tmp_path)
    p = tmp_path / "assumptions.json"
    rep = {x["id"]: {"decision": "采用", "reason": reason} for x in items if x["need_reply"]}
    p.write_text(json.dumps({"rows": [], "handoff": H.block(items), H.KEY: rep}, ensure_ascii=False), encoding="utf-8")
    return p, _ids(items)


def test_稿子没变_不改文件(tmp_path):
    p, _ = _saved(tmp_path)
    before = p.read_bytes()
    assert H.save_synced(p, H.load(tmp_path)) == ([], []) and p.read_bytes() == before


def test_结论改了_旧回应不沿用_留底_说明(tmp_path):
    p, old = _saved(tmp_path)
    now = _write(tmp_path, strat=(S1.replace("降低", "提高"),))
    todo, gone = H.save_synced(p, now)
    assert [r["title"] for r in todo] == ["客户集中"] and todo[0]["id"] != old["客户集中"]
    assert [g["id"] for g in gone] == [old["客户集中"]] and gone[0]["reason"] == "已看过"
    d = json.loads(p.read_text(encoding="utf-8"))
    assert old["客户集中"] not in d[H.KEY] and d["handoff"]["stale"][0]["title"] == "客户集中"
    msg = H.describe(todo, "assumptions.json", gone)
    assert todo[0]["id"] in msg and "客户集中" in msg and "没有沿用" in msg and H.KEY in msg
    # 稿子改回去：原来的回应又对得上
    todo, gone = H.save_synced(p, _write(tmp_path))
    d = json.loads(p.read_text(encoding="utf-8"))
    assert todo == [] and d[H.KEY][old["客户集中"]]["reason"] == "已看过" and d["handoff"]["stale"] == []


def test_重跑后不再写交接行_不停_旧回应留底(tmp_path):
    p, _ = _saved(tmp_path)
    todo, gone = H.save_synced(p, _write(tmp_path, (), (), ()))
    assert todo == [] and len(gone) == 3


# ── 人手改的写法 ──
def test_写法不对要说清():
    assert "decision" in H.wrong_replies({"M1": "采用"}) and H.wrong_replies([]) and H.wrong_replies({}) == ""
    assert H.wrong([]) and H.wrong({"items": [{"id": 1}]}) and H.wrong({"items": []}) == ""
    assert H.clean_replies({" M1 ": {"decision": None, "reason": " x "}})["M1"]["reason"] == "x"


def test_清单里的表不会被竖线弄坏(tmp_path):
    items = _write(tmp_path)
    i = _ids(items)["原料涨价"]
    ls = H.lines(H.block(items), H.rows(H.block(items), {i: {"decision": "采用", "reason": "a|b\nc"}}))
    row = next(x for x in ls if x.startswith(f"| {i}"))
    assert row.count("|") == 10 and "没有回应" in "\n".join(ls)


def test_给人看的表里没有数字标签和占位符(tmp_path):
    items = _write(tmp_path, chain=(C1.replace("-0.5pp", "⟨-0.5⟩pp，见 [[gross_margin@2025FY]]"),))
    rs = H.rows(H.block(items), {})
    txt = "\n".join(H.lines(H.block(items), rs))
    assert "-0.5pp" in txt and "⟨" not in txt and "[[" not in txt
    assert "[[gross_margin@2025FY]]" in H.prompt(H.block(items))      # 给填写者的保留，方便照引


def test_读不进时给的写法与提示词相同():
    from ir_agent.lineparse import FORMATS
    assert FORMATS["交接"] == H.FORMAT and FORMATS["回应"] == H.REPLY
