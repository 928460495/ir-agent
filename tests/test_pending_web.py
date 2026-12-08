"""审核判「待采集」、只靠模型检索词命中的因子照样联网（用户 2026-11-26）。
历史 55 个待采集因子里 21 个因为检索词碰巧命中一句话就没联网；NVDA 7 个因子 0 个联网。"""

from __future__ import annotations

import json
import re
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from judge_stub import Judge  # noqa: E402

from ir_agent import gaps as G
from ir_agent.drivers import Factor
from ir_agent.ledger import FactLedger
from ir_agent.sources import conclusions
from ir_agent.sources.conclusions import Article, Conclusion
from ir_agent.sources.external import Corpus, Document, Tier

AS_OF = date(2026, 11, 25)
BY_TERM = Factor("f_a", "存储采购成本同比变化率的代理值", "变化率", "需新采集", "procurement of memory supply", "存储涨幅")
BY_LABEL = Factor("f_b", "边缘计算", "变化率", "", "Edge Computing", "边缘")


def _corpus():
    c = Corpus(as_of=AS_OF)
    c.add(Document(doc_id="a", url="https://sec/x", title="8-K", publisher="NVIDIA", tier=Tier.COMPANY, published=AS_OF,
                   retrieved=AS_OF, text="commitments primarily related to the multi-year procurement of memory supply. 边缘计算收入增长。"))
    return c


_STUB: dict = {}
_URL = "https://t.example/x"
_REPLY = f"文章: 1 | {_URL} | TrendForce | {AS_OF.isoformat()}\n结论: {{key}} | 合约价环比上涨 10% | 依据 1\n"


def _web(monkeypatch, items=1, boom=None):
    """联网结论的撰写者（开了联网的 client）与文章抓取都脚本化；联网结论现在经审核循环，
    审核者由 `_collect` 传 `Judge()`（全判通过）。旧版是替换 `conclusions.search`，那条缝已经不在。"""
    calls = []

    def client(prompt):
        calls.append(re.search(r"要找的因子：\*\*(.+?)\*\*", prompt).group(1))
        if boom:
            raise boom
        key = re.search(r"结论: (\S+) \|", prompt).group(1)
        return _REPLY.format(key=key) if items else ""
    from ir_agent.sources.openweb import Fetched
    monkeypatch.setattr(conclusions, "fetch", lambda url, **k: Fetched(
        final_url=url, text="合约价环比上涨 10%", meta_published=None))
    _STUB["client"] = client
    return calls


def _collect(factors, pending=()):
    return G.collect(_STUB.get("client"), factors, FactLedger(), _corpus(), "x", AS_OF,
                     pending=frozenset(pending), judge=Judge())


def test_待采集且靠检索词命中_照样联网_线索保留(monkeypatch):
    calls = _web(monkeypatch)
    fd = _collect([BY_TERM], ["f_a"])["f_a"]
    assert calls == [BY_TERM.label] and fd.status == G.EXTERNAL and len(fd.findings) == 1
    assert "procurement of memory supply" in fd.note and fd.source_excerpt and fd.source_url == "https://sec/x"


def test_不是待采集的不联网(monkeypatch):
    calls = _web(monkeypatch)
    assert _collect([BY_TERM])["f_a"].status == G.ANNOUNCE and calls == []


def test_待采集但按标签结构命中的不联网(monkeypatch):
    calls = _web(monkeypatch)
    assert _collect([BY_LABEL], ["f_b"])["f_b"].status == G.ANNOUNCE and calls == []


@pytest.mark.parametrize("kw", [dict(items=0), dict(boom=G.WebUnavailable("不能联网"))])
def test_联网没结果时保留原命中并说明(monkeypatch, kw):
    _web(monkeypatch, **kw)
    fd = _collect([BY_TERM], ["f_a"])["f_a"]
    assert fd.status == G.ANNOUNCE and "待采集" in fd.note and "procurement" in fd.note


def test_引用线索原文仍认得出():
    from ir_agent import assume
    fd = G.FactorData(factor=BY_TERM, status=G.EXTERNAL, source_excerpt="…multi-year procurement of memory supply…")
    assert assume._match_excerpt(fd, "procurement of memory supply")


def test_落盘往返保留线索(monkeypatch):
    _web(monkeypatch)
    data = _collect([BY_TERM], ["f_a"])
    back, _ = G.from_json(json.loads(json.dumps(G.to_json(data))), [BY_TERM])
    assert back["f_a"].status == G.EXTERNAL and back["f_a"].source_excerpt == data["f_a"].source_excerpt


def _rv():
    from ir_agent.methodology_review import ReviewResult, Verdict
    return ReviewResult(verdicts=[Verdict("因子", f"存储涨幅（{BY_TERM.label}）", "待采集", "x", "", ""),
                                  Verdict("因子", "边缘（边缘计算）", "通过", "", "", ""),
                                  Verdict("常量", "存储成本率", "待采集", "x", "", "")])


def test_从审核记录认出待采集的因子(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from ir_agent import full
    m = SimpleNamespace(factors=lambda: [BY_TERM, BY_LABEL])
    monkeypatch.setattr(full, "_method_review", lambda out, meth: (_rv(), False))
    assert full._pending_factors(tmp_path, m) == frozenset({"f_a"})


def test_审核指纹不符或读不到_不按过期审核联网(tmp_path, monkeypatch):
    """#12：drivers.md 在审核之后被人改过（指纹不符），旧审核里的「待采集」不再触发联网。"""
    from types import SimpleNamespace

    from ir_agent import full
    m = SimpleNamespace(factors=lambda: [BY_TERM, BY_LABEL])
    (tmp_path / "drivers_review.json").write_text(json.dumps(_rv().to_json()), encoding="utf-8")
    monkeypatch.setattr(full, "_method_review", lambda out, meth: (None, True))
    assert full._pending_factors(tmp_path, m) == frozenset()


def test_流程里传了待采集因子():
    import inspect

    from ir_agent import full
    assert "pending=" in inspect.getsource(full._collect_factors) and "_pending_factors(out, meth)" in inspect.getsource(full.run_brief)


def test_联网结论带上基期末_落盘往返(monkeypatch):
    """#5：base_end 由调用方给，写在每条结论上，存进 factors.json。"""
    _web(monkeypatch)
    data = G.collect(_STUB.get("client"), [BY_LABEL], FactLedger(), Corpus(as_of=AS_OF), "x", AS_OF,
                     base_end=date(2025, 12, 31), judge=Judge())
    assert data["f_b"].findings[0].base_end == date(2025, 12, 31)
    back, _ = G.from_json(json.loads(json.dumps(G.to_json(data))), [BY_LABEL])
    assert back["f_b"].findings[0].base_end == date(2025, 12, 31)


def test_旧文件没有基期末字段_读回为空(monkeypatch):
    _web(monkeypatch)
    raw = json.loads(json.dumps(G.to_json(G.collect(_STUB.get("client"), [BY_LABEL], FactLedger(), Corpus(as_of=AS_OF), "x", AS_OF, judge=Judge()))))
    for c in raw["factors"]["f_b"]["conclusions"]:
        c.pop("base_end", None)
    back, _ = G.from_json(raw, [BY_LABEL])
    assert back["f_b"].findings[0].base_end is None


def test_基期末_取日历期末(monkeypatch):
    from types import SimpleNamespace

    from ir_agent import full
    monkeypatch.setattr(full, "_latest_annual_period", lambda ledger, as_of: "2025FY")
    assert full._base_end(SimpleNamespace(code="600584", ledger=None), AS_OF) == date(2025, 12, 31)
    monkeypatch.setattr(full, "_latest_annual_period", lambda ledger, as_of: None)
    assert full._base_end(SimpleNamespace(code="600584", ledger=None), AS_OF) is None
    import inspect
    assert "base_end=_base_end(r, as_of)" in inspect.getsource(full._collect_factors)


# ── #7：门② 删光联网结论时退回原文线索 ─────────────────────────────

def test_待采集联网成功_记下原线索(monkeypatch):
    _web(monkeypatch)
    fd = _collect([BY_TERM], ["f_a"])["f_a"]
    assert fd.status == G.EXTERNAL and fd.clue_status == G.ANNOUNCE and fd.clue_doubt is True
    assert "procurement of memory supply" in fd.clue_note and "另有检索词命中" not in fd.clue_note


def test_待采集联网失败_保留命中并标疑(monkeypatch):
    _web(monkeypatch, items=0)
    fd = _collect([BY_TERM], ["f_a"])["f_a"]
    assert fd.status == G.ANNOUNCE and fd.clue_doubt is True and fd.clue_status == ""


def test_非待采集_不标疑(monkeypatch):
    _web(monkeypatch)
    assert _collect([BY_TERM])["f_a"].clue_doubt is False


def _deleted(monkeypatch):
    _web(monkeypatch)
    raw = json.loads(json.dumps(G.to_json(_collect([BY_TERM], ["f_a"]))))
    raw["factors"]["f_a"]["conclusions"] = []
    return raw


def test_门2删光结论_退回原文线索(monkeypatch):
    raw = _deleted(monkeypatch)
    fd = G.from_json(raw, [BY_TERM])[0]["f_a"]
    assert fd.status == G.ANNOUNCE and fd.clue_doubt is True
    assert fd.note.endswith("（门② 删除了全部联网结论，退回原文线索）") and "procurement" in fd.note
    assert fd.source_excerpt and fd.source_url == "https://sec/x"


def test_门2删光结论_没有线索_落无数据(monkeypatch):
    raw = _deleted(monkeypatch)
    for k in ("clue_status", "clue_note", "clue_doubt"):
        raw["factors"]["f_a"].pop(k, None)
    fd = G.from_json(raw, [BY_TERM])[0]["f_a"]
    assert fd.status == G.MISSING and fd.note == "门② 删除了全部联网结论 —— 取值为估计"
    assert (fd.clue_status, fd.clue_note, fd.clue_doubt) == ("", "", False)


# ── #8：引的是巧合命中的线索时，门③ 依据带 ⚠ ───────────────────────

_CLUE_FLAG = "引的是审核判『待采集』、只靠检索词命中的原文线索，可能是巧合命中"


def _clue_bases():
    from ir_agent.basis import Basis
    return [Basis.external(url="https://sec/x", quote="procurement of memory supply", retrieved=AS_OF)]


@pytest.mark.parametrize("status", [G.EXTERNAL, G.ANNOUNCE])
def test_引巧合线索_带警示(status):
    from ir_agent import assume
    fd = G.FactorData(factor=BY_TERM, status=status, source_url="https://sec/x",
                      source_excerpt="…multi-year procurement of memory supply…", clue_doubt=True)
    assert _CLUE_FLAG in assume._conclusion_flags(_clue_bases(), fd)


def test_线索不存疑_不带警示():
    from ir_agent import assume
    fd = G.FactorData(factor=BY_TERM, status=G.ANNOUNCE, source_url="https://sec/x",
                      source_excerpt="…multi-year procurement of memory supply…")
    assert assume._conclusion_flags(_clue_bases(), fd) == ""


def test_联网结论全作废回退到原命中_争议与审核记录随之带上(monkeypatch):
    """格力 000651 阶段三被拒（2026-12-08）：联网结论全作废、留下孤儿争议时，回退到检索词命中，
    只拼了说明（含「待人工裁决」标记）却丢了 disputes / loop —— 争议记录没写出，标记指向不存在的文件。"""
    _web(monkeypatch)
    dispute, loop, review = object(), object(), object()
    web = G.FactorData(factor=BY_TERM, status=G.MISSING,
                       note="结论全部作废 —— 取值为估计；【待人工裁决：争议记录_因子联网结论.md#fa第1条】",
                       disputes=[dispute], review=review, escalation={"x": 1}, loop=loop)
    monkeypatch.setattr(G, "_from_web_or_missing", lambda *a, **k: web)
    fd = _collect([BY_TERM], ["f_a"])["f_a"]
    assert fd.status == G.ANNOUNCE and "待人工裁决" in fd.note
    assert fd.disputes == [dispute] and fd.loop is loop and fd.review is review and fd.escalation == {"x": 1}
