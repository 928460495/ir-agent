"""战略、产业链、因子分析用长期数据（`ir_agent/long_view.py`）。不联网，不调模型。"""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace as NS

import pytest

from ir_agent import full, history, long_view, methodology
from ir_agent.analyst import FactCatalog
from ir_agent.citation import REF_RE
from ir_agent.ledger import FactLedger
from ir_agent.sources import topics
from ir_agent.sources.external import Corpus, Document, Tier
from test_history import AS_OF, _led

CODE = "600519"
OLD = "[[cite.hist.roe@2018FY]]"


def _corpus(text="产量：2015 年 10 万吨，2016 年 11 万吨，2017 年 12 万吨，2018 年 9 万吨，2019 年 10 万吨；2035 年远景目标。"):
    c = Corpus(as_of=AS_OF)
    if text:
        c.add(Document(doc_id="H1", url="https://www.stats.gov.cn/h", title="行业历年产量", publisher="国家统计局", tier=Tier.OFFICIAL,
                       published=date(2026, 3, 1), retrieved=AS_OF, text=text, slot=topics.HISTORY))
    return c


def _r(led=None, corpus=None):
    led = led or _led()
    history.attach(led, "2025FY", AS_OF)
    return NS(code=CODE, ledger=led, period="2025FY", as_of=AS_OF, corpus=corpus or _corpus(), annual_url="", quotes=None, store=None)


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(topics.ENV, topics.TOPICS)


def _seen(monkeypatch, tmp_path, r):
    """三处实际交给模型的提示词。"""
    from ir_agent import methodology_review as MR
    from ir_agent import strategy, value_chain
    got = {}

    class Stop(Exception):
        pass

    def grab(name):
        def run(*a, **k):
            got[name] = k
            raise Stop
        return run
    monkeypatch.setattr(full, "_load_sections", lambda r: (None, ""))
    monkeypatch.setattr(full, "_moat_table", lambda *a: {"rows": [], "wacc": None, "peer": {}})
    monkeypatch.setattr(full, "_industry_path", lambda code: "食品饮料")
    monkeypatch.setattr(strategy.Q, "run", grab("战略"))
    with pytest.raises(Stop):
        full._load_strategy(r, AS_OF, None, catalog=full._qual_catalog(r, AS_OF, history=long_view.on()))
    monkeypatch.setattr(value_chain.Q, "run", grab("产业链"))
    with pytest.raises(Stop):
        full._load_value_chain(r, AS_OF, None, catalog=full._qual_catalog(r, AS_OF, history=long_view.on()))
    monkeypatch.setattr(MR, "propose_and_review", grab("因子"))
    with pytest.raises(Stop):
        full._research_methodology(CODE, r, tmp_path, None, judge=None, md={})
    return got


def test_关着时_三处提示词里没有任何长期数据(monkeypatch, tmp_path):
    monkeypatch.delenv(topics.ENV, raising=False)
    got = _seen(monkeypatch, tmp_path, _r())
    for name, k in got.items():
        text = k["prompt"] + k.get("catalog", "")
        assert "【长期数据】" not in text and "cite.hist." not in text and "年份表" not in text, name
    r = _r()
    plain = FactCatalog.from_ledger(r.ledger, period="2025FY", as_of=AS_OF)
    before = plain.render_for_prompt()
    assert long_view.catalog(plain, OLD, period="2025FY").render_for_prompt() == before
    assert long_view.note(long_view.CHAIN, ledger=r.ledger, period="2025FY", as_of=AS_OF, corpus=r.corpus) == ""


def test_打开后_三处都拿到年份表与说明_审核者看到同一份(on, monkeypatch, tmp_path):
    got = _seen(monkeypatch, tmp_path, _r())
    for name in ("战略", "产业链"):
        k = got[name]
        assert "【长期数据】" in k["prompt"] and "【长期数据】" in k["materials"], name
        assert "2016–2025 年数据" in k["catalog"] and "只供引用和画图" not in k["catalog"], name
        assert "2015–2019" in k["prompt"] and "2035" not in k["prompt"].split("出现的年份：")[1].splitlines()[0], name
    p = got["因子"]["prompt"]
    assert "2016–2025 年数据" in p and "【长期数据】" in p and "2017 年 12 万吨" in p      # 因子分析另给资料正文


def test_不看未来的年份(on):
    r = _r()
    text = long_view.note(long_view.STRATEGY, ledger=r.ledger, period="2025FY", as_of=date(2025, 6, 1), corpus=r.corpus)
    assert "2016–2024 共 9 年" in text


@pytest.mark.parametrize("years,say", [(range(2024, 2026), "看不出趋势"), (range(2022, 2026), "不写长期趋势"), ((), "没有取到年度数据")])
def test_年数不够时写明(on, years, say):
    led = _led(years) if years else FactLedger()
    text = long_view.note(long_view.STRATEGY, ledger=led, period="2025FY", as_of=AS_OF, corpus=_corpus())
    assert say in text.split("- 行业：")[0]


@pytest.mark.parametrize("text,say", [("", "没有找到多年数据"), ("2024 年 5 万吨，2025 年 6 万吨", "看不出行业的长期趋势")])
def test_行业资料没有或只有一两年时写明(on, text, say):
    got = long_view.note(long_view.CHAIN, ledger=_led(), period="2025FY", as_of=AS_OF, corpus=_corpus(text))
    assert say in got


def test_后面几步的清单只补引用过的往年数(on):
    r = _r()
    cat = FactCatalog.from_ledger(r.ledger, period="2025FY", as_of=AS_OF)
    n, before = len(cat.entries), cat.render_for_prompt()
    long_view.catalog(cat, f"回报率 {OLD}，营收 [[revenue@2019FY]]，编的 [[cite.hist.roe@2003FY]]", period="2025FY")
    assert {e.token for e in cat.entries[n:]} == {OLD, "[[revenue@2019FY]]"}
    text = cat.render_for_prompt()
    assert text.startswith(before) and "2018" in text and "毛利率｜" not in text
    long_view.catalog(cat, OLD, period="2025FY")
    assert len(cat.entries) == n + 2                                                # 再补一次不重复


def test_说明里举的占位符写法都读得出_且真能引用(on):
    r = _r()
    refs = REF_RE.findall(long_view._STEP[long_view.FACTORS])
    have = set(FactCatalog.from_ledger(r.ledger, period="2025FY", as_of=AS_OF, history=True).tokens)
    assert refs and all(f"[[{k}@{p}]]" in have for _, k, p in refs)


def test_往年数当因子基期时代码不取(on):
    """引用区的数不进估值：数据线索写了 cite. 也取不到。"""
    from ir_agent import assume
    r = _r()
    f = NS(source_hint=OLD, unit="比率")
    assert assume.ledger_base(f, r.ledger, AS_OF).value is None


def test_因子提示词不传时逐字不变():
    a = methodology.build_prompt("食品饮料", CODE, facts="甲", corpus_note="乙")
    assert methodology.build_prompt("食品饮料", CODE, facts="甲", corpus_note="乙", long="") == a
    assert methodology.build_prompt("食品饮料", CODE, facts="甲", corpus_note="乙", long="丙丙") == a.replace("甲\n\n", "甲\n\n丙丙\n\n")


def test_行业多年数据的说明():
    t = topics.topics(CODE)[-1]
    assert "招股说明书" in t.guide and "图片" in t.guide and "{" not in t.guide and "EIA" not in t.guide
