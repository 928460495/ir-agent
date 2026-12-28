"""读长资料（2026-12-28）。不联网，不调模型。"""
from __future__ import annotations

import json
import re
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
    return Document(doc_id=f"ow_{i}", url=f"https://e.org/{i}", title=f"文 {i}", publisher="某机构", published=date(2026, 10, 1),
                    retrieved=AS_OF, text=text, prompt_limit=limit, **{"tier": Tier.OFFICIAL, "module": "macro", **kw})


def corpus(*docs):
    c = Corpus(as_of=AS_OF)
    for d in docs:
        c.add(d)
    return c


def say(**kw):
    return json.dumps({k.strip("_"): v for k, v in kw.items()})


def number(p, sentence):
    return int(re.search(r"^\[(\d+)\] " + re.escape(sentence), p, re.M).group(1))


def numbers(p, sentence):
    return [int(x) for x in re.findall(r"^\[(\d+)\] " + re.escape(sentence), p, re.M)]


def run(client, c, tmp_path, secs=None):
    return reading.run(client, corpus=c, sections=secs, subject="某公司", out=tmp_path)


def test_the_whole_text_is_read_and_the_code_copies_the_sentences(tmp_path):
    seen = []

    def client(p):
        seen.append(p)
        return say(_1=[number(p, LATE), number(p, FACT), 99999])           # 最后一个编号不存在
    c = corpus(doc(), doc("短", text="很短，整篇都给。"))
    got = run(client, c, tmp_path)
    assert len(seen) == 1 and LATE in seen[0]                              # 短的不读；长的读到最后
    assert "1 个编号对不上" in got.notes[0] and "留下 2 句" in got.notes[0]
    before = c.docs[0].for_prompt()
    assert FACT not in before
    reading.apply(c, tmp_path)
    after = c.docs[0].for_prompt()
    assert after.index(FACT) < after.index(LATE)                           # 按原文先后
    assert c.docs[0].text == LONG and c.verify(LATE) == ""                 # 全文还在，照样能核对
    assert c.docs[1].for_prompt() == "很短，整篇都给。"


def test_at_most_three_agents_each_with_its_own_batch(tmp_path):
    seen = []

    def client(p):
        seen.append(p)
        return "{}"
    kw = dict(tier=Tier.COMPANY, module="")
    c = corpus(*(doc(f"网{i}") for i in range(6)), *(doc(i, text=LONG * 2, **kw) for i in "会告同"))
    for d, channel in zip(c.docs[6:], ("transcript", "", "peer_filing")):
        d.__dict__["channel"] = channel                                   # A 股的资料没有这一栏
    run(client, c, tmp_path, secs())
    assert len(seen) == 3
    by = [sorted(re.findall(r"^## 资料 \d+：(.+?)（", p, re.M)) for p in seen]
    assert sorted(map(len, by)) == [1, 1, 8]
    assert ["某机构《文 告》"] in by


def test_nothing_read_changes_nothing(tmp_path):
    c = corpus(doc())
    before = c.docs[0].for_prompt()
    reading.apply(c, tmp_path)
    reading.apply(c, None)
    assert c.docs[0].for_prompt() == before


def test_a_changed_text_does_not_get_the_old_sentences(tmp_path):
    run(lambda p: say(_1=[number(p, FACT)]), corpus(doc()), tmp_path)
    c = corpus(doc(text=LONG + "改过了"))
    reading.apply(c, tmp_path)
    assert c.docs[0].digest == ""


def test_unreadable_and_empty_answers_fall_back(tmp_path):
    c = corpus(doc("a"), doc("b", module="", tier=Tier.COMPANY), doc("c", module="", tier=Tier.COMPANY))
    calls = []

    def client(p):
        calls.append(p)
        return "不是 JSON" if "《文 a》" in p else say(_1=[], _2=[numbers(p, FACT)[1]])
    got = run(client, c, tmp_path)
    assert len(calls) == 3 and got.halted is None                          # 读不出的再问一次
    assert "没读成" in got.notes[1] and "《文 a》" in got.notes[1] and "《文 b》" in got.notes[2] and "《文 c》" not in got.notes[2]
    reading.apply(c, tmp_path)
    assert [bool(d.digest) for d in c.docs] == [False, False, True]


def test_quota_stops_and_a_rerun_reads_the_rest(tmp_path):
    read, broke = [], []

    def client(p):
        if "《文 b》" in p and not broke:
            broke.append(1)
            raise ClaudeCliError("usage limit reached")
        read.append(p)
        return "{}"
    c = corpus(doc("a"), doc("b", module="", tier=Tier.COMPANY))
    assert run(client, c, tmp_path).halted is not None
    assert run(client, c, tmp_path).halted is None
    assert len(read) == 2


def test_a_batch_that_is_too_long_shares_the_room_and_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(reading, "BATCH", 9_000)
    seen = []

    def client(p):
        seen.append(p)
        return "{}"
    short = "短资料的一句话有二十个字左右吧对的。" * 180
    got = run(client, corpus(doc("长", text=LONG * 4), doc("中", text=short + LATE, limit=100)), tmp_path)
    assert reading.tokens(seen[0]) < 11_000 and LATE in seen[0].split("## 资料 2")[1]
    assert any("没有读到底" in x and "《文 长》" in x and "《文 中》" not in x for x in got.notes)


def test_answers_in_several_forms():
    assert reading.parse('好的：{"1": [3, "5-7", "[9]"], "2": 4, "3": []}') == {1: [3, 5, 6, 7, 9], 2: [4], 3: []}
    assert reading.parse('{"1": ["x", "9-3"]}') == {1: [-1, -1]}
    assert reading.parse("没有") is None and reading.parse('{"甲": [1]}') is None


def test_limit_keeps_the_most_important():
    units = ["甲" * 30 + "。", "乙" * 30 + "。", "丙" * 30 + "。", "短。"]
    assert reading.pick(units, [2, 0, 1, 2, 3], 62) == [units[0], units[2]]


def test_split_keeps_every_character_and_does_not_cut_a_number():
    text = "公司产量为 12\n万吨，同比\n增长。Costs fell. " + "Sales 1,234 2,345 " * 100 + "尾巴"
    got = reading.split(text)
    assert "".join("".join(got).split()) == "".join(text.split()) and max(map(len, got)) <= reading.QUOTE_MAX
    assert got[0] == "公司产量为 12 万吨，同比增长。" and all(n in ("Sales", "1,234", "2,345", "尾巴") for u in got[2:] for n in u.split())


def secs(**kw):
    s = Section(key="business", label="业务情况", heading="业务", page=9, text=LONG[:3000], truncated=True)
    return SectionSet(code="600519", pages=100, sections={"business": s}, missing=[], full={"business": LONG}, **{"mda": "", **kw})


def test_a_section_inside_the_whole_chapter_is_not_read_twice(tmp_path):
    own = "只在整章里的一句：全年产量 5,678 吨。"
    s = secs(mda=own + "\n" + LONG + "\n" + "其他内容。" * 3000)
    seen = []

    def client(p):
        seen.append(p)
        return say(_1=[number(p, own), number(p, FACT), number(p, LATE)])
    run(client, None, tmp_path, s)
    assert len(seen) == 1 and seen[0].count(FACT) == 1
    got = reading.with_sections(s, tmp_path).sections
    assert got["business"].text == FACT + "\n" + LATE and got["mda"].text == own
    assert got["business"].page == 9 and s.sections["business"].text == LONG[:3000]


def test_a_section_outside_the_chapter_is_read_on_its_own(tmp_path, monkeypatch):
    monkeypatch.setattr(reading, "SECTION", 4000)
    run(lambda p: say(_1=[number(p, LATE)]), None, tmp_path, secs())
    got = reading.with_sections(secs(), tmp_path)
    assert list(got.sections) == ["business"] and got.sections["business"].text == LATE


def test_what_fits_is_given_whole_without_asking(tmp_path):
    def client(p):
        raise AssertionError("放得下的不必问模型")
    text = "第一句。" * 600
    s = secs()
    s.sections["business"] = Section(key="business", label="业务情况", heading="业务", page=9, text=text[:1000], truncated=True)
    s.full["business"] = text
    c = corpus(doc(text=text))
    assert run(client, c, tmp_path, s).notes == []
    reading.apply(c, tmp_path)
    assert c.docs[0].for_prompt() == text and reading.with_sections(s, tmp_path).sections["business"].text == text
