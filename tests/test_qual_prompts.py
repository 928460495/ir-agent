"""定性三模块与多空辩论的提示词：资料前标编号，依据写法教「照抄编号」（Task 3，source-id-citations）。"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from ir_agent import macro_view as MV
from ir_agent import qual_review as Q
from ir_agent import stance, strategy
from ir_agent import value_chain as VC
from ir_agent.ledger import FactLedger
from ir_agent.sources.annual_sections import Section, SectionSet
from ir_agent.sources.external import Corpus, Document, Tier

AS_OF = date(2026, 9, 30)
P = "2025FY"


def _corpus():
    c = Corpus(as_of=AS_OF)
    c.add(Document(doc_id="M1", url="https://news.example.com/m1", title="空调旺季",
                   publisher="电器杂志", tier=Tier.MEDIA, published=date(2026, 9, 4),
                   retrieved=AS_OF, text="空调旺季销量回升。"))
    return c


def _sections():
    ss = SectionSet(code="600519", pages=143)
    ss.sections["core_competency"] = Section(
        key="core_competency", label="核心竞争力分析", heading="四、核心竞争力分析",
        page=11, text="品牌与产区是核心竞争力。")
    return ss


def _ref(c):
    return c.ref_of(c.docs[0])


def test_战略提示词_外部资料与年报章节都带编号():
    c = _corpus()
    txt = strategy.for_prompt(FactLedger(), P, AS_OF, _sections(), corpus=c)
    assert "【核心竞争力分析】〔年报·核心竞争力分析〕 原文第 11 页" in txt
    assert f"——【财经媒体】〔{_ref(c)}〕 电器杂志《空调旺季》（2026-09-04，财经媒体）" in txt
    us = strategy.for_prompt(FactLedger(), P, AS_OF, _sections(), corpus=c, annual_tag="10-K")
    assert "〔10-K·核心竞争力分析〕" in us and "〔年报·" not in us


def test_产业链提示词_带编号():
    c = _corpus()
    txt = VC.for_prompt(c, FactLedger(), P, AS_OF, _sections())
    assert "【年报·核心竞争力分析】〔年报·核心竞争力分析〕" in txt
    assert f"——【财经媒体】〔{_ref(c)}〕 电器杂志《空调旺季》" in txt
    us = VC.for_prompt(c, FactLedger(), P, AS_OF, _sections(), annual_tag="10-K")
    assert "〔10-K·核心竞争力分析〕" in us and "〔年报·" not in us


def test_宏观提示词_带编号():
    c = _corpus()
    txt = MV.for_prompt(c)
    assert f"——【财经媒体】〔{_ref(c)}〕 电器杂志《空调旺季》（2026-09-04，财经媒体）" in txt


def test_BASIS_RULES_要求写编号_不再教标题写法():
    assert "`「原文」〔编号〕`" in Q.BASIS_RULES
    assert "〔年报·核心竞争力分析〕" in Q.BASIS_RULES and "整份年报写 `〔年报〕`" in Q.BASIS_RULES
    assert "不要自己写文章标题、章节名或网址当出处，只写编号。" in Q.BASIS_RULES
    for old in ("——出处", "机构《文章标题》", "标题照资料里的写"):
        assert old not in Q.BASIS_RULES
    us = Q.writer_rules("10-K")
    assert "整份10-K写 `〔10-K〕`" in us and "〔10-K·核心竞争力分析〕" in us and "年报" not in us
    assert Q.writer_rules() == Q.WRITER_RULES


def test_撰写提示词_美股用10K_A股逐字不变():
    prompt = VC.PROMPT.format(evidence="E", basis_rules=Q.writer_rules("10-K"), review_note="", handoff="")
    assert "〔10-K〕" in prompt


def test_辩手提示词_教编号():
    r = stance._RULES_COMMON
    assert "`「原文」〔编号〕`" in r and "整份年报写 `〔年报〕`" in r
    assert "——公告《标题》" not in r and "URL（抓取日期）" not in r
    c = _corpus()
    assert f"——【财经媒体】〔{_ref(c)}〕 电器杂志《空调旺季》" in stance._corpus_block(c)
