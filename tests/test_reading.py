"""逐份阅读（2026-12-28）。不联网，不调模型。"""
from __future__ import annotations

import json
from datetime import date

from ir_agent import reading
from ir_agent.clients.claude_cli import ClaudeCliError
from ir_agent.sources.annual_sections import Section, SectionSet
from ir_agent.sources.external import Corpus, Document, Tier

AS_OF = date(2026, 11, 20)
FACT = "2025 年行业销量为 1,234 万台，比 2015 年的 800 万台增长五成。"
LATE = "管理层预计 2026 年资本开支约 22 亿美元，前提是汇率不变。"
LONG = "开头的话。\n" + "无关内容。" * 800 + "\n" + FACT + "\n" + "无关内容。" * 800 + "\n" + LATE


def doc(i="a", text=LONG, limit=2000, **kw):
    return Document(doc_id=f"ow_{i}", url=f"https://e.org/{i}", title=f"文 {i}", publisher="某机构", tier=Tier.OFFICIAL,
                    published=date(2026, 10, 1), retrieved=AS_OF, text=text, prompt_limit=limit, module="macro", **kw)


def corpus(*docs):
    c = Corpus(as_of=AS_OF)
    for d in docs:
        c.add(d)
    return c


def say(*quotes):
    return json.dumps({"quotes": list(quotes)}, ensure_ascii=False)


def run(client, c, tmp_path, secs=None):
    return reading.run(client, corpus=c, sections=secs, subject="某公司", out=tmp_path)


def test_the_whole_text_is_read_and_only_real_sentences_stay(tmp_path):
    seen = []

    def client(p):
        seen.append(p)
        return say(LATE, FACT, "2025 年行业销量为 1,243 万台。")          # 最后一句数字抄错
    c = corpus(doc(), doc("短", text="很短，整篇都给。"))
    got = run(client, c, tmp_path)
    assert len(seen) == 1 and LATE in seen[0]                              # 短的不读；长的读到最后
    assert "删掉 1 条" in got.notes[0]
    before = c.docs[0].for_prompt()
    assert FACT not in before
    reading.apply(c, tmp_path)
    after = c.docs[0].for_prompt()
    assert after.index(FACT) < after.index(LATE) and "1,243" not in after    # 按原文先后
    assert c.docs[0].text == LONG and c.verify(LATE) == ""                 # 全文还在，照样能核对
    assert c.docs[1].for_prompt() == "很短，整篇都给。"


def test_nothing_read_changes_nothing(tmp_path):
    c = corpus(doc())
    before = c.docs[0].for_prompt()
    reading.apply(c, tmp_path)
    reading.apply(c, None)
    assert c.docs[0].for_prompt() == before


def test_a_changed_text_does_not_get_the_old_sentences(tmp_path):
    run(lambda p: say(FACT), corpus(doc()), tmp_path)
    c = corpus(doc(text=LONG + "改过了"))
    reading.apply(c, tmp_path)
    assert c.docs[0].digest == ""


def test_unreadable_and_empty_answers_fall_back(tmp_path):
    c = corpus(doc("a"), doc("b"), doc("c"))
    calls = []

    def client(p):
        calls.append(p)
        return "不是 JSON" if "《文 a》" in p else say() if "《文 b》" in p else say(FACT)
    got = run(client, c, tmp_path)
    assert len(calls) == 4 and got.halted is None                          # 读不出的再问一次
    assert "《文 a》" in got.notes[1] and "《文 b》" in got.notes[2]
    reading.apply(c, tmp_path)
    assert [bool(d.digest) for d in c.docs] == [False, False, True]


def test_quota_stops_and_a_rerun_reads_the_rest(tmp_path):
    read, broke = [], []

    def client(p):
        if "《文 c》" in p and not broke:
            broke.append(1)
            raise ClaudeCliError("usage limit reached")
        read.append(p)
        return say(FACT)
    c = corpus(doc("a"), doc("b"), doc("c"), doc("d"))
    assert run(client, c, tmp_path).halted is not None
    assert run(client, c, tmp_path).halted is None
    assert len(read) == 4


def test_very_long_texts_are_read_in_parts(tmp_path, monkeypatch):
    monkeypatch.setattr(reading, "PART", 3000)
    seen = []

    def client(p):
        seen.append(p.split("**全文**\n")[1])
        return say(*(q for q in (FACT, LATE) if q in p))
    c = corpus(doc())
    run(client, c, tmp_path)
    assert len(seen) > 2 and "".join(x[:-1] for x in seen) == LONG          # 一个字不漏
    reading.apply(c, tmp_path)
    assert c.docs[0].digest == FACT + "\n" + LATE


def test_limit_keeps_the_most_important():
    text = "甲" * 30 + "。" + "乙" * 30 + "。" + "丙" * 30 + "。"
    kept, bad = reading.check(["丙" * 30, "甲" * 30, "乙" * 30, "丙" * 20, "短"], text, 60)
    assert kept == ["甲" * 30, "丙" * 30] and bad == 1


def secs(missing=()):
    s = Section(key="business", label="业务情况", heading="业务", page=9, text=LONG[:3000], truncated=True)
    return SectionSet(code="600519", pages=100, sections={"business": s}, missing=list(missing), full={"business": LONG},
                      mda="整章。" + LONG)


def test_annual_sections_and_the_whole_chapter(tmp_path, monkeypatch):
    monkeypatch.setattr(reading, "SECTION", 4000)
    monkeypatch.setattr(reading, "MDA", 4000)
    run(lambda p: say(LATE), None, tmp_path, secs())
    got = reading.with_sections(secs(), tmp_path)
    assert list(got.sections) == ["business", "mda"] and all(s.text == LATE for s in got.sections.values())
    assert got.sections["business"].page == 9 and got.full["business"] == LONG
    assert reading.with_sections(secs(), None).sections["business"].text == LONG[:3000]


def test_what_fits_is_given_whole_without_asking(tmp_path):
    def client(p):
        raise AssertionError("放得下的不必问模型")
    text = "第一句。" * 600
    s = secs()
    s.mda, s.sections["business"] = "", Section(key="business", label="业务情况", heading="业务", page=9, text=text[:1000], truncated=True)
    s.full["business"] = text
    c = corpus(doc(text=text))
    assert run(client, c, tmp_path, s).notes == []
    reading.apply(c, tmp_path)
    assert c.docs[0].for_prompt() == text and reading.with_sections(s, tmp_path).sections["business"].text == text
