"""因子联网续跑（2026-12-20 token 评估：每次 `--brief` 都把全部因子重新联网采一遍，重跑一次约 $2–3）。
只缓存「代码阶梯都没命中、要联网」的那一步；按因子指纹复用，文章放回语料库。"""
from __future__ import annotations

import json
from datetime import date

import pytest

from ir_agent import factor_ckpt as FC
from ir_agent import gaps, research
from ir_agent.drivers import Decomposition, Factor, Op
from ir_agent.escalation import Dispute
from ir_agent.ledger import FactLedger
from ir_agent.sources.conclusions import Article, Conclusion
from ir_agent.sources.external import Corpus, Document, Tier

AS_OF = date(2026, 12, 16)


def _f(key, label, hint="联网"):
    return Factor(key=key, label=label, unit="变化率", source_hint=hint)


def _dec(*fs):
    return [Decomposition(target="revenue", op=Op.MULTIPLY, factors=list(fs))]


class _Web:
    """假的 `_from_web`：计数；往语料库加一篇文章；返回一条结论 + 一项争议。"""
    def __init__(self):
        self.calls: list[str] = []
        self.fail = False

    def __call__(self, client, f, corpus, industry, as_of, *rest):
        self.calls.append(f.key)
        if self.fail:
            return gaps.FactorData(factor=f, status=gaps.MISSING, note="联网结论采集出错（X）")
        corpus.add_if_visible(Document(
            doc_id=f"web_{f.key}_{len(corpus.docs)}", url="https://ex.com/a", title=f"{f.label}：文章1",
            publisher="ex", tier=Tier.MEDIA, published=date(2026, 12, 1), retrieved=as_of,
            text="正文" * 10, prompt_limit=2000, date_source="model"))
        art = Article(no="1", url="https://ex.com/a", publisher="ex", published=date(2026, 12, 1),
                      final_url="https://ex.com/a", tier=Tier.MEDIA, opened=True, text="正文" * 10)
        c = Conclusion(factor_key=f.key, claim=f"{f.label}约增长 ⟨10%⟩", articles=[art])
        d = Dispute(kind="结论", item=f"{f.key}·S1", sentences=(1,), history=["第1轮：致命"],
                    anchor=f"{f.key}-1")
        return gaps.FactorData(factor=f, status=gaps.EXTERNAL, findings=[c], note="1 条模型综合结论",
                               disputes=[d], escalation={"x": 1}, web_done=True)


def _run(tmp_path, monkeypatch, web, fs, *, as_of=AS_OF, pending=frozenset(), refresh=False, corpus=None):
    monkeypatch.setattr(gaps, "_from_web", web)
    corpus = corpus if corpus is not None else Corpus(as_of=as_of)
    wc = FC.WebCache(tmp_path, context=dict(as_of=as_of, base_end=None, industry="半导体", us=True,
                                            model="sonnet", pending=pending), refresh=refresh)
    data = gaps.collect(object(), _dec(*fs), FactLedger(), corpus, "半导体", as_of,
                        pending=pending, web_cache=wc)
    return data, corpus, wc


def test_首跑联网后存_再跑不联网且结果与文章复原(tmp_path, monkeypatch):
    web, a, b = _Web(), _f("a", "甲因子"), _f("b", "乙因子")
    d1, c1, _ = _run(tmp_path, monkeypatch, web, [a, b])
    assert web.calls == ["a", "b"] and (tmp_path / FC.FILE).exists()
    d2, c2, wc = _run(tmp_path, monkeypatch, web, [a, b])
    assert web.calls == ["a", "b"]                           # 没有再联网
    assert d2["a"].status == gaps.EXTERNAL and d2["a"].findings[0].claim == "甲因子约增长 ⟨10%⟩"
    assert [d.doc_id for d in c2.docs] == [d.doc_id for d in c1.docs]
    assert d2["a"].disputes[0].sentences == (1,) and d2["a"].escalation == {"x": 1}
    assert any(n.startswith("因子联网 检查点：") and "沿用 2 个因子" in n for n in wc.notes())


def test_复用时文章不重复加入(tmp_path, monkeypatch):
    web, a = _Web(), _f("a", "甲因子")
    _, c1, _ = _run(tmp_path, monkeypatch, web, [a])
    _, c2, _ = _run(tmp_path, monkeypatch, web, [a], corpus=c1)    # 同一个语料库里已有那篇
    assert len(c2.docs) == 1


def test_改了一个因子的定义只重采那一个(tmp_path, monkeypatch):
    web = _Web()
    _run(tmp_path, monkeypatch, web, [_f("a", "甲因子"), _f("b", "乙因子")])
    _, _, wc = _run(tmp_path, monkeypatch, web, [_f("a", "甲因子", hint="改过的线索"), _f("b", "乙因子")])
    assert web.calls == ["a", "b", "a"]
    assert any("1 个因子" in n and "重采" in n for n in wc.notes())


def test_分析时点变了重采(tmp_path, monkeypatch):
    web, a = _Web(), _f("a", "甲因子")
    _run(tmp_path, monkeypatch, web, [a])
    _run(tmp_path, monkeypatch, web, [a], as_of=date(2026, 12, 17))
    assert web.calls == ["a", "a"]


def test_待采集名单变了不重采(tmp_path, monkeypatch):
    """终审 I1：名单只决定走不走联网，不影响联网结果；此前整份名单进了指纹，b 一变 a 也重采。"""
    web, a, b = _Web(), _f("a", "甲因子"), _f("b", "乙因子")
    _run(tmp_path, monkeypatch, web, [a, b])
    _run(tmp_path, monkeypatch, web, [a, b], pending=frozenset({"b"}))
    assert web.calls == ["a", "b"]


def test_联网提示词变了重采(tmp_path, monkeypatch):
    """终审 I2：改了提示词再跑 --brief，不能照用旧结论（「改 agent 不改单轮产物」）。"""
    from ir_agent.sources import conclusions
    web, a = _Web(), _f("a", "甲因子")
    _run(tmp_path, monkeypatch, web, [a])
    orig = conclusions.prompt_for
    monkeypatch.setattr(conclusions, "prompt_for", lambda *x, **k: orig(*x, **k) + "\n新规则")
    _, _, wc = _run(tmp_path, monkeypatch, web, [a])
    assert web.calls == ["a", "a"]
    assert any("提示词" in n for n in wc.notes())


def test_refresh全部重采(tmp_path, monkeypatch):
    web, a = _Web(), _f("a", "甲因子")
    _run(tmp_path, monkeypatch, web, [a])
    _run(tmp_path, monkeypatch, web, [a], refresh=True)
    assert web.calls == ["a", "a"]


def test_没跑完的联网结果不存(tmp_path, monkeypatch):
    web, a = _Web(), _f("a", "甲因子")
    web.fail = True
    _run(tmp_path, monkeypatch, web, [a])
    web.fail = False
    _run(tmp_path, monkeypatch, web, [a])
    assert web.calls == ["a", "a"]


def test_文件损坏全部重采并说明_不崩(tmp_path, monkeypatch):
    web, a = _Web(), _f("a", "甲因子")
    (tmp_path / FC.FILE).write_text("{坏的", encoding="utf-8")
    _, _, wc = _run(tmp_path, monkeypatch, web, [a])
    assert web.calls == ["a"] and any("读不出" in n for n in wc.notes())


@pytest.mark.parametrize("mutate", [
    lambda e: e.pop("fd"),
    lambda e: e["docs"][0].pop("published"),
    lambda e: e.__setitem__("disputes", "不是列表"),
    lambda e: e["fd"].__setitem__("conclusions", [{"没有claim": 1}]),
])
def test_单条坏了只重采那一个(tmp_path, monkeypatch, mutate):
    web = _Web()
    _run(tmp_path, monkeypatch, web, [_f("a", "甲因子"), _f("b", "乙因子")])
    p = tmp_path / FC.FILE
    d = json.loads(p.read_text(encoding="utf-8"))
    mutate(d["factors"]["a"])
    p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    data, _, wc = _run(tmp_path, monkeypatch, web, [_f("a", "甲因子"), _f("b", "乙因子")])
    assert web.calls == ["a", "b", "a"] and data["a"].status == gaps.EXTERNAL
    assert any("不完整" in n for n in wc.notes())


def test_带争议复用后争议记录照常写出(tmp_path, monkeypatch):
    from ir_agent import full
    web, a = _Web(), _f("a", "甲因子")
    _run(tmp_path, monkeypatch, web, [a])
    data, _, _ = _run(tmp_path, monkeypatch, web, [a])
    written = full._write_factor_records(tmp_path, data)
    assert any(p.name.startswith("争议记录_") for p in written)


def test_检查点说明渲染成警示():
    note = "因子联网 检查点：沿用 2 个因子（不再联网）"
    assert "⚠" in research._mark(note)


def test_refresh_factors只配brief():
    from ir_agent import __main__ as M
    a = M.build_parser().parse_args(["NVDA", "--year", "2026", "--refresh-factors", "--assume", "out/x", "--reviewed-by", "xl"])
    assert M._check_args(a) and "--refresh-factors" in M._check_args(a)
