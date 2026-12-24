"""护城河多年证据接进战略稿、判断项、估值、附录（第三批第 6 项）。"""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace as NS

from ir_agent import assume, assume_review as AR, dcf, full, moat_evidence as ME, strategy
from ir_agent.ledger import FactLedger
from test_moat_evidence import AS_OF, NEW, _block, _flat

CAL = {"dcf": {"rf": .05, "erp": .05, "beta": 1.0, "kd": .06, "wd": .0}, "gen": {"tax": .2},
       "judg": {"g_stats": (), "gm_stats": ()}, "periods": {"proj": ["2026E"]}}


def _r(led=None):
    return NS(code="KO", ledger=_flat() if led is None else led, period="2025FY", corpus=None, concentration="")


def test_证据表带上资本成本并存给网站(tmp_path, monkeypatch):
    monkeypatch.setattr(full, "_year_cal", lambda *a: CAL)
    ev = full._moat_table(_r(), AS_OF, tmp_path)
    saved = json.loads((tmp_path / full.MOAT_JSON).read_text(encoding="utf-8"))
    assert ev["wacc"] == saved["wacc"] == 0.1 and len(saved["rows"]) == 10 and saved["schema"] == 1


def test_校准失败仍有表_没有年度数据就不去校准(tmp_path, monkeypatch):
    called = []
    monkeypatch.setattr(full, "_year_cal", lambda *a: called.append(1))
    assert full._moat_table(_r(FactLedger()), AS_OF, tmp_path)["rows"] == [] and not called
    assert not (tmp_path / full.MOAT_JSON).exists()
    ev = full._moat_table(_r(), AS_OF, tmp_path)
    assert ev["wacc"] is None and ME.usable(ev) == 10


def test_证据表出错不拖垮战略稿(monkeypatch, capsys):
    monkeypatch.setattr(ME, "build", lambda *a, **k: 1 / 0)
    assert full._moat_table(_r(), AS_OF, None)["rows"] == []
    assert "没有算出来" in capsys.readouterr().err


def test_战略稿提示词里有表_没有时一字不加():
    led, ev = _flat(), ME.build(_flat(), AS_OF, wacc=.08)
    a = strategy.for_prompt(led, "2025FY", AS_OF, None, None, None, "年报", "")
    b = strategy.for_prompt(led, "2025FY", AS_OF, None, None, None, "年报", "", ev)
    assert "多年证据表" in b and "多年证据表" not in a and b.startswith(a)
    assert strategy.for_prompt(led, "2025FY", AS_OF, None, None, None, "年报", "", {"rows": []}) == a


def _propose(tmp_path, monkeypatch, strat):
    if strat:
        (tmp_path / "strategy.md").write_text(strat, encoding="utf-8")
    monkeypatch.setattr(dcf, "calibrate_only", lambda *a, **k: {**CAL, "judg": dict(CAL["judg"])})
    seen = {}

    def decide(client, judg, labels, ctx, **kw):
        seen["judg"] = judg
        raise AR.ReviewStop("停", [AR.Round(1, "x")], last=None)
    monkeypatch.setattr(assume, "decide", decide)
    monkeypatch.setattr(full, "_dcf_kw", lambda r: {})
    full._propose_assumptions("KO", _r(), "body", {}, AS_OF, tmp_path, lambda p: "", {})
    return seen["judg"]


def test_判断项拿到护城河_没有战略稿时为空(tmp_path, monkeypatch):
    assert _propose(tmp_path, monkeypatch, "")["moat"] == {}
    m = _propose(tmp_path, monkeypatch, NEW)["moat"]
    assert m["moats"][0]["strength"] == "窄" and m["evidence"]["wacc"] == 0.1


def test_提示进审核事实与待签清单_不拦签名():
    text = "\n".join(f"假设: {k} | 第{y}年 | {a} | {b} | {c} | 理由" for y in (1, 2)
                     for k, a, b, c in (("营收增速", "1%", "5%", "9%"), ("毛利率", "40%", "45%", "50%")))
    a = assume.parse(text, 2, us=False)
    a.labels = ["2026E", "2027E"]
    assume.check(a, 2, ledger=FactLedger(), body="", as_of=AS_OF)
    before = a.describe()
    a.moat = {**_block("窄"), "om_max": None}
    a.steady_rows = [assume.Row(driver="steady:终值ROIC溢价", year=0, bear=D("0.01"), base=D("0.04"), bull=D("0.05"), note="x", bases=[])]
    a.moat_hints = ME.hints(a, a.moat)
    assert len(a.moat_hints) == 1 and a.moat_hints[0]["item"] == "终值ROIC溢价"
    assert "护城河判为窄" in a.describe() and "护城河" not in before


def test_存档读写_旧存档没有这块():
    a = assume.AssumptionSet(code="KO", rows=[], labels=["2026E"])
    d = assume.to_json(a)
    assert "moat" not in d
    a.moat, a.moat_hints = _block("宽"), [{"item": "", "text": "t"}]
    back = assume.from_json(json.loads(json.dumps(assume.to_json(a), ensure_ascii=False)))
    back = back[0] if isinstance(back, tuple) else back
    assert back.moat["moats"] == a.moat["moats"] and back.moat_hints == a.moat_hints
    old = assume.from_json(d)
    assert (old[0] if isinstance(old, tuple) else old).moat == {}
