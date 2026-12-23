"""A 股终值税率：默认法定 25%，用优惠税率要写依据并签字（2026-12-24）。不联网。"""


import pytest

from ir_agent import opex_judg as OJ

LINE = "假设: 终值所得税率 | 稳态 | {} | {} | {} | {}"
REF = "高新技术企业资格2025年续期三年 [[tax_note@2025FY]]"


def _row(b="15%", m="15%", u="15%", why=REF):
    _, st, _ = OJ.parse(LINE.format(b, m, u, why), "cn")
    return st


class A:
    market = "cn"
    opex_rows: list = []

    def __init__(self, st):
        self.steady_rows = st


def test_读得进_且不在必填清单里():
    assert [OJ.row_label(r) for r in _row()] == [OJ.TERM_TAX]
    assert OJ.TERM_TAX not in OJ.steady_items("cn")


def test_没写就是法定税率():
    assert OJ.terminal_tax(A([]), 0.15) == (0.25, "")


def test_写了且有依据才用优惠税率():
    st = _row()
    for r in st:
        r.bases = [object()]
    assert OJ.terminal_tax(A(st), 0.15) == (0.15, "")


@pytest.mark.parametrize("st,rate,word", [
    (lambda: _row(why="一直是15%"), 0.15, "依据"),
    (lambda: _row("25%", "20%", "15%"), 0.15, "同一个数"),
    (lambda: _row(), 0.25, "平时"),
    (lambda: _row("5%", "5%", "5%"), 0.05, "15%"),
])
def test_不合格的写法停下(st, rate, word):
    rows = st()
    if word != "依据":
        for r in rows:
            r.bases = [object()]
    else:
        for r in rows:
            r.bases = []
    assert word in OJ.terminal_tax(A(rows), rate)[1]


def test_提示词告诉它可以不写():
    t = OJ.prompt_section("cn", {})
    assert OJ.TERM_TAX in t and "不用写" in t
    assert OJ.TERM_TAX not in OJ.prompt_section("us", {}) if "us" in OJ.OPEX_ITEMS else True


def test_依据指向账本里没有的数_不算有依据():
    from datetime import date
    from types import SimpleNamespace

    from ir_agent import assume
    from ir_agent.ledger import FactLedger
    st = _row()
    assert st[0].bases
    a = SimpleNamespace(market="cn", opex_rows=[], steady_rows=st, rows=[], base_values={}, decomps=[])
    out = assume._basis_problems(a, ledger=FactLedger(), body="", as_of=date(2026, 12, 24), decomps=None)
    assert any(OJ.TERM_TAX in x for x in out)
    assert "依据" in OJ.terminal_tax(a, 0.15)[1]


def test_平时税率不依附季报锚定():
    """年报已出、一季报未出时没有锚定，25% 的公司写 15% 也要在第三阶段就停下。"""
    import inspect

    from ir_agent import assume_review, full
    assert 'a.normal_tax = (judg or {}).get("tax")' in inspect.getsource(assume_review.fill_and_review)
    assert "a.normal_tax = " in inspect.getsource(full)


def test_清单写明终值税率():
    a = A([])
    a.opex_rows, a.labels = [], []
    a.steady_rows = _row()
    assert "只在终值处生效" in "\n".join(OJ.describe_lines_tax(a))
    a.steady_rows = []
    assert "25%" in "\n".join(OJ.describe_lines_tax(a))
