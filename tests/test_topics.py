"""分主题收集（2026-12-28）。不联网，不调模型。"""
from __future__ import annotations

import json
import re
import threading
from datetime import date

import pytest

from ir_agent.clients.claude_cli import ClaudeCliError
from ir_agent.sources import openweb, topics
from ir_agent.sources.external import Corpus

AS_OF = date(2026, 11, 20)
KW = dict(code="600519", company="某酒", industry="白酒", as_of=AS_OF)


@pytest.fixture(autouse=True)
def pages(monkeypatch):
    """example 开头的能打开，dead 开头的打不开。"""
    def fake(url, **k):
        if "dead" in url:
            raise openweb.FetchFailed(f"{url}：HTTP 403")
        return openweb.Fetched(final_url=url, text=f"正文 {url}", meta_published=date(2026, 10, 1))
    monkeypatch.setattr(openweb, "fetch", fake)


def line(slot, url):
    return f"候选: {slot} | 标题 | {url} | 某机构 | 2026-10-01 | 年度"


def topic_of(prompt: str) -> str:
    return re.search(r"研究报告的「(.+?)」一节", prompt).group(1)


def test_the_list():
    cn = topics.topics("600519")
    assert len([t for t in cn if not t.free and t.name != topics.HISTORY]) == 7
    assert cn[-2].free and cn[-1].name == topics.HISTORY and cn[-1].official and cn[-1].shared
    named = topics.topics("600519", {"同店销售": "同店销售增速", "门店数": "开关店", "第三个": "不要"})
    assert [t.name for t in named[-3:]] == ["同店销售", "门店数", topics.HISTORY] and not any(t.free for t in named)


def test_each_topic_has_its_own_agent_and_files_keep_the_old_form(tmp_path):
    asked, lock = [], threading.Lock()

    def client(p):
        t = topic_of(p)
        with lock:
            asked.append(t)
            n = len(asked)
        if t == topics.EXTRA:
            return "\n".join(line(s, f"https://example.org/{s}") for s in ("续费率", "装机量", "第三个"))
        if t == topics.HISTORY:
            return line(t, "https://www.stats.gov.cn/history")
        return "\n".join(line(t, f"https://example.org/{t}/{i}") for i in range(2))
    got = topics.run(client, out=tmp_path, **KW)
    assert got.halted is None and got.notes == []
    assert sorted(asked) == sorted(t.name for t in topics.topics("600519"))        # 每个主题恰好一次
    corpus = Corpus(as_of=AS_OF)
    by = {m: openweb.load(tmp_path / f"openweb_{m}.json", corpus) for m in openweb.MODULES}
    assert [len(by[m].docs) for m in openweb.MODULES] == [4, 6, 7]
    assert by["value_chain"].extra_slots == ["续费率", "装机量"] and not any(r.missing_slots for r in by.values())
    history = [d for d in corpus.docs if d.slot == topics.HISTORY]
    assert len(history) == 1 and history[0] in corpus.visible("macro")            # 多年数据三个模块都看得到


def test_the_same_agent_is_asked_again_with_what_failed(tmp_path):
    prompts = []

    def client(p):
        if topic_of(p) != "竞争格局与份额":
            return line(topic_of(p), "https://www.stats.gov.cn/a") + "\n" + line(topic_of(p), "https://www.stats.gov.cn/b")
        prompts.append(p)
        return (line("竞争格局与份额", "https://dead.org/x") + "\n" + line("竞争格局与份额", "https://example.org/1")
                if len(prompts) == 1 else line("竞争格局与份额", "https://example.org/2"))
    topics.run(client, out=tmp_path, **KW)
    assert len(prompts) == 2
    assert "https://dead.org/x：HTTP 403" in prompts[1] and "https://example.org/1" in prompts[1] and "现在有 1 篇" in prompts[1]
    res = openweb.load(tmp_path / "openweb_strategy.json", Corpus(as_of=AS_OF))
    assert sum(d.slot == "竞争格局与份额" for d in res.docs) == 2 and res.fetch_failed == 1


def test_history_needs_an_official_page(tmp_path):
    asked = []

    def client(p):
        t = topic_of(p)
        asked.append(t)
        return "\n".join(line(t, f"https://example.org/{t}/{i}") for i in range(3))
    got = topics.run(client, out=tmp_path, **KW)
    assert asked.count(topics.HISTORY) == 2 and asked.count("竞争格局与份额") == 1
    assert topics.HISTORY in got.notes[0]                                         # 不够就说出来


def test_a_page_two_topics_found_is_seen_by_every_module(tmp_path):
    def client(p):
        t = topic_of(p)
        return line(t, "https://www.stats.gov.cn/same") + "\n" + line(t, f"https://example.org/{t}")
    topics.run(client, out=tmp_path, **KW)
    corpus = Corpus(as_of=AS_OF)
    for m in openweb.MODULES:
        openweb.load(tmp_path / f"openweb_{m}.json", corpus)
    same = [d for d in corpus.docs if d.url.endswith("/same")]
    assert len(same) == 1 and all(same[0] in corpus.visible(m) for m in openweb.MODULES)


def test_quota_stops_and_a_rerun_only_does_the_rest(tmp_path):
    asked, broke = [], []

    def client(p):
        t = topic_of(p)
        if t == "公司重大动态" and not broke:
            broke.append(1)
            raise ClaudeCliError("usage limit reached")
        asked.append(t)
        return "\n".join(line(t, f"https://www.stats.gov.cn/{t}/{i}") for i in range(2))
    got = topics.run(client, out=tmp_path, **KW)
    assert got.halted is not None and "原命令再跑一次" in got.notes[0]
    assert not list(tmp_path.glob("openweb_*.json"))                              # 没收齐不写，免得被当成收完了
    assert topics.run(client, out=tmp_path, **KW).halted is None
    assert len(asked) == len(set(asked)) == len(topics.topics("600519"))


def test_quota_on_the_second_try_is_not_stored_as_done(tmp_path):
    n = []

    def client(p):
        t = topic_of(p)
        if t == "竞争格局与份额":
            n.append(1)
            if len(n) == 2:
                raise ClaudeCliError("usage limit reached")
            return line(t, "https://dead.org/x")
        return "\n".join(line(t, f"https://www.stats.gov.cn/{t}/{i}") for i in range(2))
    assert topics.run(client, out=tmp_path, **KW).halted is not None
    assert "竞争格局与份额" not in json.loads((tmp_path / topics.STORE).read_text(encoding="utf-8"))


def test_one_broken_topic_leaves_the_others(tmp_path):
    from ir_agent.clients.claude_cli import ClaudeCliTimeout

    def client(p):
        t = topic_of(p)
        if t == "上下游价格与供需":
            raise ClaudeCliTimeout("慢")
        return "\n".join(line(t, f"https://www.stats.gov.cn/{t}/{i}") for i in range(2))
    assert topics.run(client, out=tmp_path, **KW).halted is None
    res = openweb.load(tmp_path / "openweb_value_chain.json", Corpus(as_of=AS_OF))
    assert res.missing_slots == ["上下游价格与供需"] and "ClaudeCliTimeout" in res.search_failed[0] and res.docs


def test_switch_is_checked(monkeypatch):
    monkeypatch.delenv(topics.ENV, raising=False)
    assert topics.flow() == topics.MODULES
    monkeypatch.setenv(topics.ENV, "topic")
    with pytest.raises(ValueError, match="IR_COLLECT"):
        topics.flow()
