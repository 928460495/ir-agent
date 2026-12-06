"""外部行业规模挂它自己引用的那篇文档（移植自 us-ir-agent 513584f 的市场中性部分）。不联网。

此前 `_load_value_chain` 写死 `corpus.docs[0]` —— 语料库第一篇是谁就算谁。
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace

from ir_agent.basis import Basis
from ir_agent.ledger import FactLedger
from ir_agent.sources.external import Corpus, Document, Tier
from ir_agent.sources.snapshot import SnapshotStore
from ir_agent.value_chain import ChainView, SizeClaim

AS_OF = date(2026, 10, 26)


def _doc(doc_id, url, text, tier=Tier.MEDIA, publisher="中国酒业协会"):
    return Document(doc_id=doc_id, url=url, title=doc_id, publisher=publisher, tier=tier,
                    published=date(2026, 10, 8), retrieved=AS_OF, text=text)


def _corpus():
    c = Corpus(as_of=AS_OF)
    c.add(_doc("cninfo_600519_q3", "https://cninfo/x", "本公司第三季度报告", tier=Tier.COMPANY,
               publisher="贵州茅台"))
    c.add(_doc("ow_cada", "https://cada.cn/baijiu", "2025 年规模以上白酒企业销售收入 7963 亿元"))
    return c


def _size(*bases):
    return SizeClaim(label="规模以上白酒企业销售收入", value=D("7963"), unit="亿元",
                     period="2025FY", bases=list(bases))


def test_外部行业规模的来源是它引用的文档_不是语料库第一篇(tmp_path):
    from ir_agent import full
    store = SnapshotStore(tmp_path)
    sid, why = full._size_source(_size(Basis.report("规模以上白酒企业销售收入 7963 亿元")),
                                 _corpus(), store)
    assert why == "" and sid != "cninfo_600519_q3"
    snap = store.load(sid)
    assert snap.url == "https://cada.cn/baijiu" and "7963 亿元" in snap.payload["text"]


def test_外部依据按网址对上语料库文档(tmp_path):
    from ir_agent import full
    store = SnapshotStore(tmp_path)
    b = Basis.external("https://cada.cn/baijiu", "销售收入 7963 亿元", AS_OF)
    sid, why = full._size_source(_size(b), _corpus(), store)
    assert why == "" and store.load(sid).payload["doc_id"] == "ow_cada"


def test_外部行业规模找不到引用文档时不入账并说明(tmp_path):
    from ir_agent import full
    sid, why = full._size_source(_size(Basis.report("查无此句")), _corpus(), SnapshotStore(tmp_path))
    assert sid is None and "找不到" in why


def test_产业链落账用引用文档的快照_找不到则不入账并报缺(tmp_path, monkeypatch):
    from ir_agent import full
    from ir_agent import value_chain as VC
    monkeypatch.setattr(VC, "cross_check", lambda *a, **k: [])

    def run(size):
        monkeypatch.setattr(VC, "analyse", lambda *a, **k: (ChainView(size=size),))
        r = SimpleNamespace(corpus=_corpus(), sections=None, ledger=FactLedger(),
                            store=SnapshotStore(tmp_path), period="2025FY", code="600519")
        _md, _md2, err = full._load_value_chain(r, AS_OF, client=None)
        facts = [f for (k, _p), fs in r.ledger._facts.items()
                 if k == "industry.size_external" for f in fs]
        return r, facts, err

    r, facts, err = run(_size(Basis.report("规模以上白酒企业销售收入 7963 亿元")))
    assert err == "" and len(facts) == 1
    assert r.store.load(facts[0].source_id).url == "https://cada.cn/baijiu"

    _r, facts, err = run(_size(Basis.report("查无此句")))
    assert facts == [] and "外部行业规模未入账本" in err
