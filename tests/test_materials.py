"""成稿辩论的前序材料包（spec 2026-12-03-debate-materials）：撰写、辩论三方、回写看同一份材料。"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

from ir_agent import materials
from ir_agent.ledger import Fact, FactLedger, Method

AS_OF = date(2026, 11, 20)


def _ledger():
    led = FactLedger()
    led.put(Fact(key="revenue", value=Decimal("39374532100"), unit="元", currency="CNY", period="2025FY",
                 as_of=date(2026, 3, 30), source_id="eastmoney_a1", method=Method.REPORTED))
    led.put(Fact(key="future", value=Decimal("1"), unit="ratio", period="2026FY",
                 as_of=date(2027, 3, 30), source_id="x", method=Method.REPORTED))
    return led


def _run_dir(tmp_path, *, pr=True, skip=()):
    files = {"brief.md": "简报正文 BRIEF-BODY", "stance_a.md": "辩论一", "drivers.md": "分解",
             "stance_b.md": "辩论二", "review.md": "待核", "assumptions.md": "判断项"}
    for name, text in files.items():
        if name not in skip:
            (tmp_path / name).write_text(text, encoding="utf-8")
    if pr:
        (tmp_path / "state.json").write_text(json.dumps(
            {"pr": {"宏观": "宏观摘要", "战略": "创始人复任 CEO", "产业链": "链"}}, ensure_ascii=False),
            encoding="utf-8")
    return tmp_path


def test_pack_order_and_titles(tmp_path):
    text, notes = materials.build_pack(_run_dir(tmp_path), _ledger(), AS_OF, for_writer=False)
    assert text.startswith("**前序阶段材料**")
    i1, i2, i3 = text.index("### 阶段①·宏观"), text.index("### 阶段②·研究简报"), text.index("### 阶段③·DCF 判断项")
    assert i1 < i2 < i3
    assert "创始人复任 CEO" in text and "BRIEF-BODY" in text and notes == []


def test_missing_file_marked(tmp_path):
    text, _ = materials.build_pack(_run_dir(tmp_path, skip=("drivers.md",)), _ledger(), AS_OF, for_writer=False)
    assert "### 阶段②·驱动因子分解\n（本轮未生成）" in text


def test_writer_pack_excludes_pr(tmp_path):
    text, _ = materials.build_pack(_run_dir(tmp_path), _ledger(), AS_OF, for_writer=True)
    assert "阶段①·" not in text and "### 阶段②·研究简报" in text


def test_excluded_files_never_read(tmp_path):
    d = _run_dir(tmp_path)
    for name in ("sources.md", "brief_阅读版.md", "drivers_rounds.md"):
        (d / name).write_text("SECRET-MARK", encoding="utf-8")
    text, _ = materials.build_pack(d, _ledger(), AS_OF, for_writer=False)
    assert "SECRET-MARK" not in text


def test_no_state_json(tmp_path):
    text, _ = materials.build_pack(_run_dir(tmp_path, pr=False), _ledger(), AS_OF, for_writer=False)
    assert "阶段①·" not in text and "### 阶段③·DCF 判断项" in text


def test_no_out_dir(tmp_path):
    assert materials.build_pack(None, _ledger(), AS_OF, for_writer=False) == ("", [])
    assert materials.build_pack(tmp_path / "nope", _ledger(), AS_OF, for_writer=False) == ("", [])


def test_neutralize_unresolvable():
    out = materials.neutralize_refs("x [[nope.key@2026FY]] y", _ledger(), AS_OF)
    assert "（前序阶段数值，未入本阶段账本）" in out and "[[" not in out


def test_neutralize_keeps_resolvable():
    assert materials.neutralize_refs("营收 [[revenue@2025FY]]", _ledger(), AS_OF) == "营收 [[revenue@2025FY]]"


def test_neutralize_lookahead():
    out = materials.neutralize_refs("未来 [[future@2026FY]]", _ledger(), AS_OF)
    assert "[[" not in out and "（前序阶段数值，未入本阶段账本）" in out


def test_pack_neutralizes_refs(tmp_path):
    d = _run_dir(tmp_path)
    (d / "assumptions.md").write_text("依据 [[nope.key@2026FY]]", encoding="utf-8")
    text, _ = materials.build_pack(d, _ledger(), AS_OF, for_writer=False)
    assert "[[nope.key@2026FY]]" not in text


_ASSUME = ("# 判断项\n\n## 逐因子\n" + "因子理由" * 200 + "\n\n## 合成结果\n合成表 SYN\n"
           "\n## 费用率\n费用 OPEX\n\n## 稳态值\n稳态 SS\n\n## 如何批准\n批准说明\n")
_DRIVERS = "# 分解\n\n## 方法论审核\n" + "审核" * 200 + "\n\n## 公式\n营收 = a × b\n"


def test_budget_degrades_in_order(tmp_path):
    d = _run_dir(tmp_path)
    (d / "assumptions.md").write_text(_ASSUME, encoding="utf-8")
    (d / "drivers.md").write_text(_DRIVERS, encoding="utf-8")
    full, _ = materials.build_pack(d, _ledger(), AS_OF, for_writer=False, budget=10**9)
    budget = len(full) - 500           # 只需降第一步（判断项逐因子约 800 字）
    text, notes = materials.build_pack(d, _ledger(), AS_OF, for_writer=False, budget=budget)
    assert "因子理由" not in text and "合成表 SYN" in text and "稳态 SS" in text and "批准说明" not in text
    assert "审核审核" in text                      # 第二步未触发
    assert len(notes) == 1 and "assumptions.md" in notes[0]


def test_budget_never_drops_brief_or_pr(tmp_path):
    d = _run_dir(tmp_path)
    (d / "assumptions.md").write_text(_ASSUME, encoding="utf-8")
    (d / "drivers.md").write_text(_DRIVERS, encoding="utf-8")
    (d / "review.md").write_text("# 待核\n普通行\n⚠ 疑点行\n", encoding="utf-8")
    text, notes = materials.build_pack(d, _ledger(), AS_OF, for_writer=False, budget=10)
    assert "BRIEF-BODY" in text and "创始人复任 CEO" in text and "### 阶段①·产业链" in text
    assert "营收 = a × b" in text and "审核审核" not in text
    assert "⚠ 疑点行" in text and "普通行" not in text
    assert len(notes) == 3


def test_header_says_review_suggestions_are_not_conclusions():
    """终审 I2：材料里混有审核者的「建议 / 提醒 / 待采集」—— 人未必采纳，不能当作有据。"""
    assert "审核意见，不是结论" in materials.HEAD


def test_debate_rules_exclude_review_suggestions():
    from ir_agent import debate
    assert "审核者的「建议」当成结论" in debate._RULES
