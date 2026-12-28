"""年报与同行年报的漏读（2026-12-28）：章节标题的几种写法、整章查因子、各类公司文件各有名额。"""
from datetime import date

import pytest

from ir_agent import gaps
from ir_agent.attribution import Evidence
from ir_agent.sources import annual_sections as S
from ir_agent.sources.external import Corpus, Document, Tier

BODY = "本公司主要从事生猪养殖与屠宰，" * 12


def _extract(monkeypatch, pages, **kw):
    monkeypatch.setattr(S, "_page_texts", lambda pdf: pages)
    return S.extract(b"", "000000", **kw)


@pytest.mark.parametrize("heading", [
    "一、报告期内公司从事的业务情况",                                 # 沪市
    "一、报告期内公司从事的主要业务",                                 # 深市（牧原、格力、美的……此前全部漏掉）
    "一、报告期内公司所从事的主要业务、经营模式、行业情况说明",       # 科创板
])
def test_业务一节的三种标题都认得(monkeypatch, heading):
    got = _extract(monkeypatch, [f"{heading}\n{BODY}\n二、其他事项\n无\n"])
    assert got.sections["business"].text.startswith(heading)


@pytest.mark.parametrize("heading", ["（四）可能面临的风险和采取的措施", "3.未来发展面临的主要风险",
                                     "（四）公司可能面对的风险及应对措施", "（三）公司可能面临的行业风险"])
def test_风险一节的几种标题都认得(monkeypatch, heading):
    assert "risks" in _extract(monkeypatch, [f"{heading}\n{BODY}\n十二、其他\n"]).sections


def test_非主营业务分析不是业务一节(monkeypatch):
    got = _extract(monkeypatch, [f"五、非主营业务分析\n{BODY}\n六、资产\n"])
    assert "business" in got.missing


def test_正文里提到关键词的句子不是标题(monkeypatch):
    got = _extract(monkeypatch, [f"详见，可能面对的风险。\n{BODY}\n"])
    assert "risks" in got.missing


def test_没认出的章节要说出来(monkeypatch):
    got = _extract(monkeypatch, [f"一、报告期内公司从事的主要业务\n{BODY}\n二、其他\n"])
    note = got.gap_note()
    assert "可能面对的风险" in note and "业务情况" not in note


def test_整章正文不含目录与下一章(monkeypatch):
    pages = ["第三节 管理层讨论与分析\n第四节 公司治理\n",
             f"第三节 管理层讨论与分析\n{BODY}\n出栏均重 128 公斤\n第四节 公司治理\n治理内容\n"]
    mda = _extract(monkeypatch, pages).mda
    assert "出栏均重" in mda and "治理内容" not in mda


def _sections(excerpt, whole):
    s = S.SectionSet(code="x", pages=1)
    s.sections["business"] = S.Section("business", "业务情况", "一、", 1, excerpt, True)
    s.full["business"] = whole
    return s


def test_查因子时会看摘录以外的正文():
    s = _sections("开头", "开头……" + "公司全年生猪出栏量保持增长。")
    hit = gaps._match_annual(s, "生猪出栏量")
    assert hit and "生猪出栏量" in hit[0] and hit[1] == "《业务情况》"


def test_摘录以外不用模型给的检索词():
    s = _sections("开头", "开头……销量增长。")
    assert gaps._match_annual(s, "高端产品放量节奏", "销量") is None


def test_摘录以外的原句认得出是年报():
    ev = Evidence(annual="开头", annual_full="开头……公司全年出栏量保持增长。")
    assert ev.find("公司全年出栏量保持增长") == "年报原文"
    assert ev.find("公司全年出栏量大幅下降") is None


def _doc(i, *, module="", rank=2, day=1):
    return Document(doc_id=f"a_{i}", url=f"http://x/{i}", title=f"t{i}", publisher="p", tier=Tier.COMPANY,
                    published=date(2026, 1, day), retrieved=date(2026, 2, 1), text="x", module=module, rank=rank)


def test_公告再多也挤不掉联网查到的公司披露():
    c = Corpus(as_of=date(2026, 2, 1))
    for i in range(20):
        c.add(_doc(f"own{i}", rank=1, day=20))
    c.add(_doc("web", module="strategy"))
    ids = {d.doc_id for d in c.prompt_docs(module="strategy")}
    assert "a_web" in ids and len(ids) == 9
