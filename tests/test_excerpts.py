"""读完长资料后留下的原句接进写作：谁看得到哪些、装不下怎么取、没有读过时提示词一字不变。模型是假的。"""
from __future__ import annotations

import json
from datetime import date
from types import SimpleNamespace

import pytest

from ir_agent import compose as C, excerpts as X, full, outside as O, reading
from ir_agent.sources.annual_sections import Section, SectionSet
from ir_agent.sources.external import Corpus, Document, Tier
from tests.test_compose import AS_OF, NO_GAPS, Model, _full, _wire, _write

SRC = [X.Source("annual:business", "公司年报「业务情况」", ("浓缩液按箱量计价。",)), X.Source("annual:risks", "公司年报「可能面对的风险」", ("糖税可能扩大。",)),
       X.Source("transcript", "三季度电话会", ("北美销量转正，主要靠无糖产品。",)), X.Source("peer_filing", "百事 10-K", ("零食降价换量。",))]


def _doc(i, digest="", **kw):
    kw = {"tier": Tier.COMPANY, "published": date(2026, 10, 1), **kw}
    return Document(doc_id=f"x_{i}", url=f"https://e.org/{i}", title=f"文{i}", publisher="某处", retrieved=AS_OF, text="很长的原文。" * 50,
                    prompt_limit=50, digest=digest, **kw)


def _corpus(*docs):
    return Corpus(as_of=AS_OF, docs=list(docs))


# ── 取哪些 ──
def test_只取读过的_网页不进来_未来的不要():
    c = _corpus(_doc(1, "公告原句。"), _doc(2), _doc(3, "公告一。\n公告二。"),
                _doc(5, "网页的话。", tier=Tier.OFFICIAL, module="strategy"), _doc(6, "以后的话。", published=date(2027, 1, 1)),
                _doc(7, "官网的话。", module="value_chain"))
    got = X.sources(c, None, AS_OF)
    assert [(s.group, len(s.quotes)) for s in got] == [("company", 1), ("company", 2)]
    assert X.sources(None, None, AS_OF) == [] and X.md([]) == ""


def _read_annual(tmp_path, text="业务。" * 4 + "套话。" * 4000):
    secs = SectionSet(code="600519", pages=1, sections={"business": Section("business", "业务情况", "业务", 3, text[:20], True)}, full={"business": text})
    reading.run(lambda p: json.dumps({"quotes": [text[:12]]}, ensure_ascii=False), corpus=None, sections=secs, subject="某公司", out=tmp_path)
    r = SimpleNamespace(period="2025FY", reading_dir=tmp_path, sections=reading.with_sections(secs, tmp_path), corpus=None)
    full._save_state(tmp_path, "600519", r, AS_OF, {}, {})
    return r


def test_写研报时不重读年报_也拿得到年报原句(tmp_path, monkeypatch):
    assert reading.annual(tmp_path) == [] and reading.annual(None) == []
    _read_annual(tmp_path)
    assert reading.annual(tmp_path) == [("business", "业务情况", ["业务。" * 4])]
    monkeypatch.setattr(full, "_peer_names", lambda code: ())
    ev = full._build_evidence(SimpleNamespace(corpus=None, reading_dir=tmp_path), "600519")
    assert ev.find("业务。业务。") == "年报原文"
    assert full._build_evidence(SimpleNamespace(corpus=None), "600519").annual == ""


def test_年报换过以后_旧的原句不再用(tmp_path):
    r = _read_annual(tmp_path)
    r.sections = SectionSet(code="600519", pages=1, sections={"business": Section("business", "业务情况", "业务", 3, "新", True)}, full={"business": "新年报"})
    full._save_state(tmp_path, "600519", r, AS_OF, {}, {})
    assert reading.annual(tmp_path) == [] and reading.USED not in json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))


def test_整篇给的资料切成句子_整章和各节重复的只留一次(tmp_path, monkeypatch):
    whole = "公司产量为 12\n万吨，同比\n增长。\n成本里饲料占大头。Net sales rose. Costs\nfell."
    [s] = X.sources(_corpus(Document(**{**_doc(1).__dict__, "text": whole, "digest": whole})), None, AS_OF)
    assert s.quotes == ("公司产量为 12 万吨，同比增长。", "成本里饲料占大头。", "Net sales rose.", "Costs fell.")
    assert len(X._split("表" * 1500)) == 3
    monkeypatch.setattr(reading, "annual", lambda out: [("mda", "整章", ["甲事已经说过。" + "乙事只在整章里。" * 90]), ("business", "业务", ["甲事已经说过。"])])
    got = X.sources(None, tmp_path, AS_OF)
    assert [s.group for s in got] == ["annual:business", "annual:mda"] and "甲事已经说过。" not in got[1].quotes


# ── 装进字数 ──
def test_装不下时按比例分_用不完的让给别的_顺序不变():
    long = lambda g, n: X.Source(g, g, tuple(f"第{k:03d}句说的是某件事。" for k in range(n)))
    got = [long("transcript", 400), long("peer_filing", 400), long("company", 3)]
    cut = X.fit(got, 2000)
    assert sum(s.size for s in cut) <= 2000 and cut[2] == got[2]
    assert 2.5 < cut[0].size / cut[1].size < 3.5
    for s in cut:
        assert list(s.quotes) == sorted(s.quotes)
    assert cut[0].quotes[-1] > "第300" and cut[0].quotes[0] < "第050"                      # 不是只留开头


def test_先留和这一章有关的_再留带数字的():
    qs = tuple(f"一般的说明文字{k}号".replace(str(k), "甲乙丙丁戊己庚辛"[k]) for k in range(8)) + ("铝价上涨推高成本", "产量为 12 万吨整的")
    [s] = X.fit([X.Source("transcript", "t", qs)], 26, about="成本为什么上升，铝价怎么走")
    assert s.quotes[0] == "铝价上涨推高成本" and "产量为 12 万吨整的" in s.quotes


@pytest.mark.parametrize("n", [1, 2, 3, 7, 8, 9])
def test_均匀取法不漏不重(n):
    assert sorted(X._spread(n)) == list(range(n))


# ── 接进写作 ──
def test_各步看到的(tmp_path):
    gap = {**NO_GAPS, "gaps": [{"chapter": 3, "missing": "没讲糖税的影响", "use": ""}]}
    m = Model(depth=json.dumps(gap, ensure_ascii=False))
    _write(m, tmp_path, read=SRC)
    for step in ("thesis", "depth"):
        assert all(q in m.of(step)[0] for s in SRC for q in s.quotes)
    by = {k: next(p for p in m.of("chapter") if f"「{C.KINDS[k].name}这一章" in p.split("你写的这一章")[1][:60]) for k in C.KINDS}
    assert "浓缩液按箱量" in by["business"] and "糖税" not in by["business"] and "零食降价" in by["industry"]
    assert "糖税" in by["risks"] and "糖税可能扩大" not in by["financials"] and "北美销量转正" in by["financials"]
    fill = m.of("fill")[0]
    assert "糖税可能扩大" in fill.split("**要补的**")[1] and "北美销量转正" not in fill.split("**要补的**")[1]


def test_没有读过时提示词一字不变(tmp_path):
    a, b = Model(), Model()
    _write(a, tmp_path / "a")
    _write(b, tmp_path / "b", read=[])
    assert sorted(a.prompts) == sorted(b.prompts) and not any("摘出的原句" in p for _, p in a.prompts)
    assert C.after_notes("估值", "因子", "附录") == C.after_notes("估值", "因子", "附录", "")


def test_审稿看得到写作时用的原句(monkeypatch, tmp_path):
    m, seen = Model(), {}
    _wire(monkeypatch, m)
    c = _corpus(_doc(1, "北美销量转正，主要靠无糖产品。"))
    monkeypatch.setattr(full, "_build_evidence", lambda r, code: SimpleNamespace(corpus=c, catalogue=lambda: "", annual=""))
    monkeypatch.setattr(C, "_violations", lambda *a, **k: [])

    def debate(cat, body, client, period, materials="", sources="", **k):
        seen.update(materials=materials, sources=sources)
        return body, 0, "辩论", ""
    monkeypatch.setattr(full, "_debate_and_revise", debate)
    monkeypatch.setenv(C.ENV, C.CHAPTERS)
    _full(tmp_path)
    assert "北美销量转正" in m.of("thesis")[0] and "北美销量转正" in m.of("clash")[0]
    assert all("北美销量转正" in v for v in seen.values())
    monkeypatch.setenv(C.ENV, C.SINGLE)
    _full(tmp_path)
    assert "北美销量转正" not in seen["materials"]


# ── 外部数字 ──
def test_挑数字先看原句_再看全文摘句_不重复():
    text = "开头 1 句。" + "2024 年销量为 10 万台。" * 3 + "没有数字的话。" * 5 + "2025 年出货 304.5 万台，创新高。"
    d = _doc(1)
    d = Document(**{**d.__dict__, "text": text, "digest": "2025 年出货 304.5 万台，创新高。\n没有数字的话。"})
    got = O.shown(d, 200)
    assert got.index("304.5") < got.index("开头 1 句") and got.count("304.5") == 1 and "没有数字" not in got
    assert O.shown(Document(**{**d.__dict__, "digest": ""}), 200) == O.excerpt(text, 200)
    assert O.shown(Document(**{**d.__dict__, "digest": text}), 200) == O.excerpt(text, 200)      # 整篇给的，照旧
    assert "304.5" in O.shown(d, 25) and "304.5" not in O.excerpt(text, 25)                 # 排在后面的数，以前看不到
