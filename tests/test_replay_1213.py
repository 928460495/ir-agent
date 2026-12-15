"""回放 ADBE-1210 / ADBE-1213 的真实误停（审核分工重整验收，spec 2026-12-13 第十一节）。不调模型。

夹具见 `tests/fixtures/replay_1213/README.md`。断言不改：不过就回到对应任务修代码。"""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal as D
from pathlib import Path

from ir_agent import assume_review as AR
from ir_agent import escalation as E
from ir_agent import methodology_review as MR
from ir_agent import sentences as S
from ir_agent.ledger import Fact, FactLedger, Method

F = Path(__file__).parent / "fixtures" / "replay_1213"
AS_OF = date(2026, 12, 10)


def _txt(name: str) -> str:
    return (F / name).read_text(encoding="utf-8")


def _json(name: str):
    return [tuple(x) for x in json.loads(_txt(name))]


def _ledger() -> FactLedger:
    led = FactLedger()
    for k, v in (("revenue", "23769000000"), ("gross_profit", "21218000000"),
                 ("operating_profit", "8706000000"), ("selling_expense", "6488000000"),
                 ("admin_expense", "1573000000"), ("seg_rev.segment.DigitalMedia", "17649000000"),
                 ("seg_rev.geo.US", "12500000000")):
        led.put(Fact(key=k, value=D(v), unit="USD", period="2025FY", as_of=date(2026, 3, 1),
                     source_id="replay", method=Method.REPORTED))
    return led


def test_战略分析审核者三次原话_认出全部条目():              # ADBE-1213
    expected = _json("strategy_expected.json")
    assert any(s.endswith(" ") for _, s in expected), "夹具保留了当时带尾空格的条目名"
    kinds = tuple(dict.fromkeys(k for k, _ in expected))
    for n in (1, 2, 3):
        vs = MR.parse(_txt(f"strategy_answer_{n}.txt"), expected, kinds=kinds,
                      require_sentences=True, ids=True)
        assert [v for v in vs if v.level == MR.UNANSWERED_LEVEL] == []
        got = {(v.kind, v.subject) for v in vs}
        assert set(expected) <= got, set(expected) - got


def test_第二审核者短名原话_认出AI成本率变动():               # ADBE-1210
    items = _json("second_items.json")
    got = E.parse_second(_txt("second_review.txt"), items)
    full = ("取值", "AI成本率变动（AI 推理与云算力成本占营收比例的逐年变动）")
    assert got[full][:2] == ("成立", "已解决")
    assert set(got) == set(items)


_ROW101 = "假设: 稳态销售及管理费用率 | 稳态 |"


def _row_no(draft: str) -> int:
    """原 S101 那一行的句号。2026-12-15 格式行整行一句（审查 3.6）后句号前移（101 → 50），按内容定位。"""
    return next(k for k, s in enumerate(S.split(draft), 1) if s.text.startswith(_ROW101))


def test_S101亲改补丁_被拒且原行保留():                     # ADBE-1210
    draft = _txt("assume_round3.txt")
    k = _row_no(draft)
    patches, bad = S.parse_patches(_txt("s101_self_edit.txt").replace("改 S101", f"改 S{k}"))
    assert not bad and [(p.op, p.target) for p in patches] == [("改", k)]
    ap = S.apply(draft, patches, named={k}, allow_append=False)
    assert ap.rejected and "格式行" in ap.rejected[0]
    assert "假设: 稳态销售及管理费用率 | 稳态 | 35.0% | 33.0% | 31.8%" in ap.text


def test_S6_S74_S101_是事实不是致命():                      # ADBE-1210
    led = _ledger()
    r2 = AR.code_issues(_txt("assume_round2.txt"), hay="", ledger=led, as_of=AS_OF)
    r3 = AR.code_issues(_txt("assume_round3.txt"), hay="", ledger=led, as_of=AS_OF)
    assert [v for v in r2 + r3 if v.level == "致命"] == []
    # 原 S6、S74 曾误报「算式无法解析」；整行一句后句号已变，改为全稿都不许有
    assert not [v for v in r2 + r3 if "算式无法解析" in v.why]
    k = _row_no(_txt("assume_round3.txt"))
    s101 = next(v for v in r3 if v.sentences == (k,))
    assert s101.level == "事实" and "87.0 等于本稿 稳态毛利率 中性档" in s101.why


def test_简报补数句_照常出稿并列入门二():                     # ADBE-1210
    from ir_agent.analyst import FactCatalog, soft_issues, write_body
    cat = FactCatalog.from_ledger(_ledger(), period="2025FY", as_of=AS_OF)
    body = "## 汇率\n" + _txt("brief_complement.txt")
    out, n = write_body(cat, lambda p: body, brief=True, soft_ok=True, max_attempts=3)
    assert n == 3 and "1 减去" in out
    (one,) = soft_issues(out, cat)
    assert one.startswith("S2「美国以外地区收入占比为 1 减去")
