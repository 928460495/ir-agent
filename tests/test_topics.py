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


def asked_for(prompt: str) -> list[str]:
    """这一次要找的主题；要它自己定行业专属主题时另加「续费率」「装机量」。"""
    part = prompt.split("主题名照抄")[1].split("每条一行")[0]
    return re.findall(r"^- (.+?)：", part, re.M) + (["续费率", "装机量"] if "行业专属主题" in part else [])


def module_of(prompt: str) -> str:
    return re.search(r"研究报告的「(.+?)」一节", prompt).group(1)


def full(p, base="https://www.stats.gov.cn", n=2):
    return "\n".join(line(t, f"{base}/{t}/{i}") for t in asked_for(p) for i in range(n))


def test_the_list():
    cn = topics.topics("600519")
    assert len([t for t in cn if not t.free and t.name != topics.HISTORY]) == 7
    assert cn[-2].free and cn[-1].name == topics.HISTORY and cn[-1].official and cn[-1].shared
    named = topics.topics("600519", {"同店销售": "同店销售增速", "门店数": "开关店", "第三个": "不要"})
    assert [t.name for t in named[-3:]] == ["同店销售", "门店数", topics.HISTORY] and not any(t.free for t in named)


def test_three_agents_cover_every_topic_and_files_keep_the_old_form(tmp_path):
    asked, lock = [], threading.Lock()

    def client(p):
        with lock:
            asked.append((module_of(p), asked_for(p)))
        return full(p) + ("\n" + line("第三个", "https://example.org/3") if "行业专属主题" in p else "")
    got = topics.run(client, out=tmp_path, **KW)
    assert got.halted is None and got.notes == []
    assert sorted(m for m, _ in asked) == sorted(openweb.MODULE_NAME.values())                 # 三个，各一次
    assert ({t for _, ts in asked for t in ts} - {"续费率", "装机量"} == {t.name for t in topics.topics("600519") if not t.free})
    corpus = Corpus(as_of=AS_OF)
    by = {m: openweb.load(tmp_path / f"openweb_{m}.json", corpus) for m in openweb.MODULES}
    assert by["value_chain"].extra_slots == ["续费率", "装机量"] and not any(r.missing_slots for r in by.values())
    assert all(sum(d.slot == t for d in corpus.docs) == 2 for _, ts in asked for t in ts)
    history = [d for d in corpus.docs if d.slot == topics.HISTORY]
    assert history and all(d in corpus.visible("macro") for d in history)          # 多年数据三个模块都看得到
    assert [d for d in corpus.docs if d.slot == "竞争格局与份额"][0] not in corpus.visible("macro")


def test_the_same_agent_is_asked_again_only_for_what_is_short(tmp_path):
    prompts = []

    def client(p):
        if module_of(p) != "战略分析":
            return full(p)
        prompts.append(p)
        if len(prompts) == 1:
            return "\n".join([x for x in full(p).split("\n") if "候选: 竞争格局与份额 |" not in x]
                             + [line("竞争格局与份额", "https://dead.org/x"), line("竞争格局与份额", "https://example.org/1")])
        return line("竞争格局与份额", "https://example.org/2")
    topics.run(client, out=tmp_path, **KW)
    assert len(prompts) == 2 and asked_for(prompts[1]) == ["竞争格局与份额"]
    assert "https://dead.org/x：HTTP 403" in prompts[1] and "https://example.org/1" in prompts[1] and "现在有 1 篇" in prompts[1]
    res = openweb.load(tmp_path / "openweb_strategy.json", Corpus(as_of=AS_OF))
    assert sum(d.slot == "竞争格局与份额" for d in res.docs) == 2 and res.fetch_failed == 1


def test_history_needs_an_official_page(tmp_path):
    asked = []

    def client(p):
        asked.append(asked_for(p))
        return full(p, "https://example.org")
    got = topics.run(client, out=tmp_path, **KW)
    assert len(asked) == 4 and asked.count([topics.HISTORY]) == 1
    assert got.notes[0].endswith("：" + topics.HISTORY)                            # 不够就说出来


def test_a_page_two_modules_found_is_seen_by_every_module(tmp_path):
    def client(p):
        return "\n".join([line(asked_for(p)[0], "https://www.stats.gov.cn/same"), full(p)])
    topics.run(client, out=tmp_path, **KW)
    corpus = Corpus(as_of=AS_OF)
    for m in openweb.MODULES:
        openweb.load(tmp_path / f"openweb_{m}.json", corpus)
    same = [d for d in corpus.docs if d.url.endswith("/same")]
    assert len(same) == 1 and all(same[0] in corpus.visible(m) for m in openweb.MODULES)


def test_quota_stops_and_a_rerun_only_does_the_rest(tmp_path):
    asked, broke = [], []

    def client(p):
        if module_of(p) == "战略分析" and not broke:
            broke.append(1)
            raise ClaudeCliError("usage limit reached")
        asked.append(module_of(p))
        return full(p)
    got = topics.run(client, out=tmp_path, **KW)
    assert got.halted is not None and "原命令再跑一次" in got.notes[0]
    assert not list(tmp_path.glob("openweb_*.json"))                              # 没收齐不写，免得被当成收完了
    assert topics.run(client, out=tmp_path, **KW).halted is None
    assert sorted(asked) == sorted(openweb.MODULE_NAME.values())


def test_quota_on_the_second_try_is_not_stored_as_done(tmp_path):
    n = []

    def client(p):
        if module_of(p) == "战略分析":
            n.append(1)
            if len(n) == 2:
                raise ClaudeCliError("usage limit reached")
            return line("竞争格局与份额", "https://dead.org/x")
        return full(p)
    assert topics.run(client, out=tmp_path, **KW).halted is not None
    assert "战略分析" not in json.loads((tmp_path / topics.STORE).read_text(encoding="utf-8"))


def test_one_broken_agent_leaves_the_others(tmp_path):
    from ir_agent.clients.claude_cli import ClaudeCliTimeout

    def client(p):
        if module_of(p) == "战略分析":
            raise ClaudeCliTimeout("慢")
        return full(p)
    assert topics.run(client, out=tmp_path, **KW).halted is None
    res = openweb.load(tmp_path / "openweb_strategy.json", Corpus(as_of=AS_OF))
    assert "竞争格局与份额" in res.missing_slots and "ClaudeCliTimeout" in res.search_failed[0] and not res.docs
    assert openweb.load(tmp_path / "openweb_macro.json", Corpus(as_of=AS_OF)).docs


def test_switch_is_checked(monkeypatch):
    monkeypatch.delenv(topics.ENV, raising=False)
    assert topics.flow() == topics.MODULES
    monkeypatch.setenv(topics.ENV, "topic")
    with pytest.raises(ValueError, match="IR_COLLECT"):
        topics.flow()
