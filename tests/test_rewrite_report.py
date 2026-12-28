"""固定输入、只重写研报（研报升级第 0 步）：存下的写作输入读回来后，模型收到的提示词必须逐字相同。"""
from __future__ import annotations

import gzip
import json
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import rewrite_report as RR                                          # noqa: E402
from ir_agent import full, write_inputs as WI                        # noqa: E402
from ir_agent.attribution import Evidence                            # noqa: E402
from ir_agent.ledger import Fact, FactLedger, Method                 # noqa: E402
from ir_agent.sources.external import Corpus, Document, Tier         # noqa: E402
from ir_agent.sources.snapshot import SnapshotStore                  # noqa: E402

AS_OF = date(2026, 12, 16)
BODY = "## 投资要点\n收入为 [[revenue@2025FY]]。\n"


def _fact(key, value, period="2025FY", as_of=date(2026, 3, 1), sid="s1", method=Method.REPORTED, **kw):
    return Fact(key=key, value=Decimal(value), unit="CNY", period=period, as_of=as_of, source_id=sid, method=method, **kw)


def _r(tmp_path):
    led = FactLedger()
    store = SnapshotStore(tmp_path / "snap")
    (store.root / "s1.json").write_text("{}", encoding="utf-8")
    for f in (_fact("revenue", "1234567890.10"), _fact("revenue", "1234567890.12", as_of=date(2026, 4, 1)),
              _fact("revenue", "1100000000", period="2015FY", as_of=date(2016, 3, 1), sid="没有快照"),
              _fact("revenue", "9", period="2026FY", as_of=date(2027, 3, 1)),                  # 分析时点之后才披露
              _fact("valuation.value_per_share", "12.3400", period="2026-12-16", as_of=AS_OF, sid="dcf",
                    method=Method.COMPUTED, derived_from=("a", "b"), currency="CNY", basis="parent"),
              _fact("macro.gdp_yoy", "0.05", period="2026H1", as_of=date(2026, 7, 20))):
        led.put(f)
    docs = [Document(doc_id="ow_0e344a608a8b", url="https://x/1", title="行业「一」", publisher="某协会", tier=Tier.OFFICIAL,
                     published=date(2026, 5, 1), retrieved=AS_OF, text="出货量增长。\n第二行", prompt_limit=2000,
                     module="value_chain", slot="竞争格局")]
    return SimpleNamespace(code="600519", period="2025FY", as_of=AS_OF, ledger=led, store=store, sections=None,
                           section_pages={"经营情况": 12}, corpus=Corpus(as_of=AS_OF, docs=docs),
                           quotes=SimpleNamespace(facts=[_fact("market_cap", "100", period="2026-12-15", as_of=date(2026, 12, 15))]))


def _dir(tmp_path, name="run"):
    d = tmp_path / name
    d.mkdir()
    (d / "state.json").write_text(json.dumps({"code": "600519", "period": "2025FY", "as_of": AS_OF.isoformat(),
                                              "md": {}, "pr": {}}), encoding="utf-8")
    (d / "strategy.md").write_text("战略结论〔D:0e344a〕，见 [[revenue@2025FY]]。", encoding="utf-8")
    (d / "brief.md").write_text("简报", encoding="utf-8")
    (d / "assumptions.json").write_text("{}", encoding="utf-8")
    return d


TEXTS = WI.Texts(brief="简报", valuation="估值 [[valuation.value_per_share@2026-12-16]]", relval="相对估值", caveat="软处",
                 head="> 利率提示\n\n", appendix="\n\n附录：判断项")


def _save(tmp_path, d, r):
    r.frozen_evidence = Evidence(annual="年报「原文」", annual_full="年报全文", corpus=r.corpus, peers=("甲公司", "乙公司"))
    return WI.save(d, r, TEXTS, r.frozen_evidence, r.section_pages)


class _Client:
    """记下收到的提示词；初稿照 BODY 写。"""

    def __init__(self, seen):
        self.seen, self.total_cost_usd = seen, 0.0

    def __call__(self, prompt, *a, **k):
        self.seen.append(str(prompt))
        self.total_cost_usd += 0.5
        return BODY


@pytest.fixture
def seen(monkeypatch):
    got: list[str] = []
    monkeypatch.setattr(full, "make_client", lambda **k: _Client(got))

    def debate(cat, body, client, period, materials="", material_notes=None, **k):
        got.append(f"辩论材料：{materials}\n目录：{cat.render_for_prompt()}\n同业：{cat.evidence.peers}")
        return body, 0, "辩论记录", ""
    monkeypatch.setattr(full, "_debate_and_revise", debate)
    return got


# ── 存与读 ──
def test_账本与资料库往返不变(tmp_path):
    d, r = _dir(tmp_path), _r(tmp_path)
    _save(tmp_path, d, r)
    b = WI.load(d)
    assert b.ledger._facts == r.ledger._facts and list(b.ledger._facts) == list(r.ledger._facts)
    assert str(b.ledger.get("valuation.value_per_share", "2026-12-16", AS_OF).value) == "12.3400"
    assert b.corpus.docs == r.corpus.docs and b.corpus.ref_ids().keys() == r.corpus.ref_ids().keys()
    assert (b.code, b.period, b.as_of, b.section_pages, b.texts) == ("600519", "2025FY", AS_OF, {"经营情况": 12}, TEXTS)
    assert b.frozen_evidence == r.frozen_evidence and b.frozen_evidence.peers == ("甲公司", "乙公司")
    assert full._catalog_periods(b) == full._catalog_periods(r)
    b.store.load("s1")
    with pytest.raises(KeyError):
        b.store.load("没有快照")


def test_同样的输入存出同样的文件(tmp_path):
    d, r = _dir(tmp_path), _r(tmp_path)
    assert _save(tmp_path, d, r).read_bytes() == _save(tmp_path, d, r).read_bytes()


def test_没有资料库也能存(tmp_path):
    d, r = _dir(tmp_path), _r(tmp_path)
    r.corpus = r.quotes = None
    _save(tmp_path, d, r)
    assert WI.load(d).corpus is None


@pytest.mark.parametrize("raw", [b"", b"not gzip", gzip.compress(b"{"), gzip.compress(b"[]"), gzip.compress(b'{"version": 1}'),
                                 gzip.compress(b'{"version": 99}')],
                         ids=["空", "不是压缩文件", "半截", "列表", "缺字段", "版本太新"])
def test_文件坏了说清楚(tmp_path, raw):
    (tmp_path / WI.FILE).write_bytes(raw)
    with pytest.raises(WI.InputsError):
        WI.load(tmp_path)
    with pytest.raises(WI.InputsError):
        WI.load(tmp_path / "没有这个目录")


def test_材料改过能看出来_研报自己的产物不算(tmp_path):
    d, r = _dir(tmp_path), _r(tmp_path)
    _save(tmp_path, d, r)
    files = WI.load(d).files
    (d / "report.md").write_text("研报", encoding="utf-8")
    (d / "strategy_阅读版.md").write_text("阅读版", encoding="utf-8")
    assert WI.changed_files(d, files) == []
    (d / "strategy.md").write_text("改了", encoding="utf-8")
    (d / "brief.md").unlink()
    (d / "macro_view.md").write_text("新增", encoding="utf-8")
    assert WI.changed_files(d, files) == ["brief.md", "macro_view.md", "strategy.md"]


# ── 估值阶段顺手存下 ──
def test_存不下来只说明_不影响研报(tmp_path, monkeypatch):
    r = _r(tmp_path)
    d = _dir(tmp_path)
    (d / WI.FILE).write_bytes(b"old")
    monkeypatch.setattr(WI, "save", lambda *a, **k: (_ for _ in ()).throw(OSError("磁盘满")))
    args = (d, r, Evidence(corpus=r.corpus), TEXTS)
    assert "写作输入未存下" in full._save_write_inputs(*args)
    assert not (d / WI.FILE).exists(), "上一次的写作输入不能留着冒充这一次的"
    with pytest.raises(OSError):
        full._save_write_inputs(*args, strict=True)


# ── 只重写 ──
def test_重写时模型收到的内容与原流程逐字相同(tmp_path, seen, monkeypatch):
    d, r = _dir(tmp_path), _r(tmp_path)
    monkeypatch.setattr(full, "_peer_names", lambda code: ("甲公司", "乙公司"))
    notes: list[str] = []
    full._write_full_report(r.code, r, TEXTS.brief, None, SimpleNamespace(summary=lambda: TEXTS.valuation), d,
                            caveat=TEXTS.caveat, relval_summary=TEXTS.relval, ck_notes=notes,
                            head=TEXTS.head, appendix=TEXTS.appendix)
    assert not any("未存下" in x for x in notes) and WI.load(d).texts == TEXTS
    first = list(seen)
    seen.clear()
    monkeypatch.setattr(full, "_peer_names", lambda code: pytest.fail("重写时不该再查同业名单"))
    before = {p.name: p.read_bytes() for p in d.iterdir()}
    rec = RR.write(d, tmp_path / "新", None)
    assert seen == first and len(first) == 2 and "战略结论" in first[0]
    assert {p.name: p.read_bytes() for p in d.iterdir()} == before, "原目录不能动"
    md = (tmp_path / "新" / full.REPORT).read_text(encoding="utf-8")
    assert md.startswith("> 利率提示") and md.endswith("附录：判断项") and "[[" not in md
    assert rec["changed_files"] == [] and rec["error"] == "" and rec["cost_usd"] == 0.5 and rec["chars"] > 0
    assert json.loads((tmp_path / "新" / RR.RECORD).read_text(encoding="utf-8")) == rec


def test_重写不沿用旧研报的检查点_续写才沿用(tmp_path, seen):
    d, r = _dir(tmp_path), _r(tmp_path)
    _save(tmp_path, d, r)
    RR.write(d, tmp_path / "一", None)
    n = len(seen)
    RR.write(tmp_path / "一", tmp_path / "二", None)
    assert len(seen) == 2 * n, "换目录重写要从头写"
    rec = RR.write(d, tmp_path / "二", None, resume=True)
    assert len(seen) == 2 * n + 1 and rec["resumed"], "续写时初稿沿用检查点，只重跑没存下的辩论"


def test_写不成时留下记录(tmp_path, seen, monkeypatch, capsys):
    from ir_agent import analyst
    d, r = _dir(tmp_path), _r(tmp_path)
    _save(tmp_path, d, r)
    monkeypatch.setattr(analyst, "write_body", lambda *a, **k: (_ for _ in ()).throw(analyst.AnalystRefused("连续 3 次", raw="稿")))
    assert RR.main(["write", str(d), str(tmp_path / "新"), "--paid"]) == 1
    assert "没有写成" in capsys.readouterr().err
    assert json.loads((tmp_path / "新" / RR.RECORD).read_text(encoding="utf-8"))["error"]
    assert not (tmp_path / "新" / full.REPORT).exists()


def test_没有确认花额度就不跑(tmp_path, seen, capsys):
    d, r = _dir(tmp_path), _r(tmp_path)
    _save(tmp_path, d, r)
    assert RR.main(["write", str(d), str(tmp_path / "新")]) == 2
    assert "--paid" in capsys.readouterr().err and not seen and not (tmp_path / "新").exists()


def test_目录不对就拒绝(tmp_path):
    d = _dir(tmp_path)
    (tmp_path / "空").mkdir()
    for src, dst in ((tmp_path / "空", tmp_path / "新"), (d, d / "里面"), (tmp_path / "空", d), (d, d)):
        with pytest.raises(SystemExit):
            RR.copy_dir(src, dst)
    other = _dir(tmp_path, "另一个")
    with pytest.raises(SystemExit, match="已经有文件"):
        RR.copy_dir(d, other)


# ── 旧目录补存 ──
def test_补存只建模不调模型_不动原目录(tmp_path, monkeypatch):
    from ir_agent import pipeline
    d, r = _dir(tmp_path), _r(tmp_path)
    (d / full.REPORT).write_text("旧研报", encoding="utf-8")
    got = {}

    def valuation(code, rr, as_of, out, approved_by, snapshot_dir, freeze_only):
        got.update(code=code, as_of=as_of, by=approved_by, freeze_only=freeze_only)
        with pytest.raises(RuntimeError):
            full.make_client()
        _save(tmp_path, out, rr)
        return SimpleNamespace(skipped=[])
    monkeypatch.setattr(pipeline, "run", lambda code, **k: got.update(k) or r)
    monkeypatch.setattr(full, "run_valuation", valuation)
    p = RR.freeze(d, tmp_path / "固定", "甲", str(tmp_path / "snap"))
    assert p == tmp_path / "固定" / WI.FILE and p.exists()
    assert got["year"] == 2025 and got["period_suffix"] == "FY" and got["as_of"] == AS_OF
    assert got["by"] == "甲" and got["freeze_only"] is True
    assert (d / full.REPORT).exists() and not (d / WI.FILE).exists() and not (tmp_path / "固定" / full.REPORT).exists()


def test_真的估值阶段走到写作前就停(tmp_path, monkeypatch):
    """`freeze_only` 走真的 `run_valuation` 与 `_write_full_report`：存下文件，不建模型客户端。"""
    import test_assume_stage as S
    real_run, real_write = full.run_valuation, full._write_full_report

    def frozen(*a, **k):
        monkeypatch.setattr(full, "_write_full_report", real_write)
        monkeypatch.setattr(full, "_peer_names", lambda code: ())
        monkeypatch.setattr(full, "_client_for", lambda *a, **k: pytest.fail("不该建模型客户端"))
        a[1].quotes = None                                  # 桩 r 没有行情
        o = real_run(*a, **k, freeze_only=True)
        assert not (tmp_path / full.REPORT).exists()
        (tmp_path / full.REPORT).write_text("占位", encoding="utf-8")       # 桩函数最后要读它
        return o
    monkeypatch.setattr(full, "run_valuation", frozen)
    seen: dict = {}
    S._value_with_debate(tmp_path, monkeypatch, debate_md="", dnote="", seen=seen)
    assert WI.load(tmp_path).texts.valuation == "DCF"
    assert not any("写作输入未存下" in x for x in seen["skipped"])
