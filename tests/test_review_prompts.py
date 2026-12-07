"""统一审核循环的共用提示词常量（任务 5，提示词稿 §1.2/1.4/1.7、spec 5.4/七）。"""
from __future__ import annotations

from ir_agent import review_prompts as RP


def test_review_note_has_patch_grammar():
    for kw in ("改 S12:", "删 S12", "增 S12后:", "增 末尾:"):
        assert kw in RP.REVIEW_NOTE, kw


def test_review_format_has_sentence_marker():
    assert "句：S3,S7" in RP.REVIEW_FORMAT


def test_review_round2_renders_round_and_keeps_rule():
    text = RP.REVIEW_ROUND2.format(n=2)
    assert "第 2 轮" in text
    assert "先判上一轮的致命项是否已解决" in text


def test_second_review_contract_words():
    for kw in ("原判定", "修改稿", "不得提出新条目"):
        assert kw in RP.SECOND_REVIEW, kw


def test_dispute_note_marker():
    assert "待人工裁决" in RP.DISPUTE_NOTE


def test_all_constants_are_nonempty_strings():
    for name in ("NUMBER_RULES", "REVIEW_NOTE", "REVIEW_NUMBERS", "REVIEW_BASIS",
                 "REVIEW_FORMAT", "REVIEW_ROUND2", "FULL_REDRAFT", "SELF_EDIT",
                 "SECOND_REVIEW", "DISPUTE_NOTE"):
        value = getattr(RP, name)
        assert isinstance(value, str) and value.strip(), name


def test_format_placeholders_are_safe():
    assert RP.FULL_REDRAFT.format(reason="x")
    assert RP.REVIEW_ROUND2.format(n=2)


# ---- 数字声明制（spec 2026-12-07-declared-numbers）----
def test_NUMBER_RULES_教标签():
    for kw in ("`⟨数值⟩`", "未核数字", "不要加标签"):
        assert kw in RP.NUMBER_RULES, kw
    assert "代码会拿每个数字去你引的出处里找" not in RP.NUMBER_RULES


def test_REVIEW_NUMBERS_教审核未核数字():
    for kw in ("未核数字", "判致命", "判通过"):
        assert kw in RP.REVIEW_NUMBERS, kw


def test_SELF_EDIT_说明数字写法():
    assert "`⟨数值⟩`" in RP.SELF_EDIT


def test_审核者知道常量数值栏不能写占位符():
    from ir_agent import methodology_review as MR
    for t in (RP.SELF_EDIT, MR.RULES):
        assert "常量数值栏不能写占位符" in t
