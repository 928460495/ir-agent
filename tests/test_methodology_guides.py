"""方法论预研附交易所披露指引段、审核清单加 [覆盖·披露]（spec 2026-12-05 6.2）。"""
from ir_agent import disclosure_guides, methodology
from ir_agent import methodology_review as R
from ir_agent.methodology import parse as parse_meth

ITEM = "因子是否优先使用了上面列明的经营数据；用了别的指标代替的，替代指标能否采到"
LEVEL = """模式: 水平
因子: 量 | 出货量 | 万吨 | 年报 | 出货量
因子: 价 | 单价 | 元 | 年报 | 单价
因子: 本 | 单位成本 | 元 | 年报 | 单位成本
公式: 营收 = 量 × 价
公式: 毛利率 = (价 − 本) ÷ 价
"""


def _block():
    return disclosure_guides.render_block("食品饮料-白酒Ⅱ-白酒Ⅲ", "600519")


def test_指引段插在举例之后_第三步之前():
    p = methodology.build_prompt("食品饮料-白酒Ⅱ-白酒Ⅲ", "600519", guides=_block())
    i = p.index("本行业交易所要求披露的经营数据")
    assert p.index("· 资产管理") < i < p.index("**第三步")


def test_不给指引时提示词与改前逐字相同():
    before = methodology.build_prompt("食品饮料-白酒Ⅱ-白酒Ⅲ", "600519")
    assert methodology.build_prompt("食品饮料-白酒Ⅱ-白酒Ⅲ", "600519", guides="") == before
    assert "本行业交易所要求披露的经营数据" not in before
    assert "· 资产管理、交易所、支付：管理规模或交易量 × 费率\n\n**第三步" in before


def test_审核清单随指引段出现与消失():
    m = parse_meth(LEVEL).model
    assert R.checklist(m, [], disclosure=True)[-1] == ("覆盖·披露", ITEM)
    assert not any(k == "覆盖·披露" for k, _ in R.checklist(m, []))


def test_覆盖披露条目能被读回():
    exp = [("模式", "模式"), ("覆盖·披露", ITEM)]
    raw = f"- [模式] 模式：通过\n- [覆盖·披露] {ITEM}：提醒　单位成本不是指引列明的指标，但年报成本构成可采\n"
    got = R.parse(raw, exp)
    assert [v.level for v in got] == ["通过", "提醒"]


def test_审核者提示词里有这一条(monkeypatch):
    seen = {}

    def judge(prompt):
        seen["p"] = prompt
        return "\n".join(f"- [{k}] {s}：通过" for k, s in R.checklist(m, [], disclosure=True))

    m = parse_meth(LEVEL).model
    R.review(judge, proposal=LEVEL, model=m, materials="x", extra="", disclosure=True)
    assert f"[覆盖·披露] {ITEM}" in seen["p"]


def test_提出与审核透传_disclosure():
    calls = []

    def judge(prompt):
        calls.append(prompt)
        return "\n".join(f"- [{k}] {s}：通过" for k, s in R.checklist(parse_meth(LEVEL).model, [], disclosure=True))

    R.propose_and_review(lambda p: LEVEL, judge, industry="x", code="600519", prompt="p",
                         materials="m", disclosure=True)
    assert "[覆盖·披露]" in calls[0]


class _Seen(Exception):
    pass


def _capture(monkeypatch, code, path):
    import ir_agent.sources.taxonomy as tax
    from ir_agent import full
    from ir_agent.sources.taxonomy import Entry

    monkeypatch.setattr(tax, "fetch_all", lambda: [Entry(code=code, name="x", path=path)])
    seen = {}

    def fake(proposer, judge, **kw):
        seen.update(kw)
        raise _Seen

    monkeypatch.setattr(R, "propose_and_review", fake)

    class _R:
        pass
    _R.code = code
    try:
        full._research_methodology(code, _R(), __import__("pathlib").Path("/nonexistent-out"),
                                   lambda p: "", judge=lambda p: "")
    except _Seen:
        pass
    return seen


def test_A股有映射时预研带指引段并开审核条目(monkeypatch, tmp_path):
    import ir_agent.full as full
    monkeypatch.setattr(full, "_read_drivers", lambda out: (None, ""))
    seen = _capture(monkeypatch, "600519", "食品饮料-白酒Ⅱ-白酒Ⅲ")
    assert "第十二号——酒制造" in seen["prompt"]
    assert seen["disclosure"] is True


def test_无映射时不带段也不开条目(monkeypatch):
    import ir_agent.full as full
    monkeypatch.setattr(full, "_read_drivers", lambda out: (None, ""))
    seen = _capture(monkeypatch, "600584", "电子-半导体-封测")
    assert "本行业交易所要求披露的经营数据" not in seen["prompt"]
    assert seen["disclosure"] is False


def test_审核规则说明覆盖披露怎么判():
    # 终审：提出者被告知「不是必须全用」，审核者不能因没用列明指标判致命
    line = next(x for x in R.RULES.splitlines() if x.startswith("- 覆盖·披露："))
    assert "不算问题" in line and "不判致命" in line


def test_提示词说明数字写法():
    """数字声明制（用户 2026-12-07 追加）：常量数值栏、数据线索照抄原文、代码都核、不必加标签。"""
    p = methodology.build_prompt("食品饮料-白酒Ⅱ-白酒Ⅲ", "600519")
    assert "**数字的写法**" in p and "不必加 `⟨⟩`" in p


def test_提示词说明账本取值常量的写法():
    """spec 2026-12-07-methodology-ledger-constants：数值栏照抄账本值、出处栏挂占位符。"""
    p = methodology.build_prompt("食品饮料-白酒Ⅱ-白酒Ⅲ", "600519")
    assert "常量取自账本时" in p and "数值栏本身不能写占位符" in p


def test_提示词说明只抄数字与单位一致_审查M1M2():
    p = methodology.build_prompt("食品饮料-白酒Ⅱ-白酒Ⅲ", "600519")
    assert "只抄数字和 %" in p and "与营收单位" in p


def test_提示词说明算出来的常量写算式_ADBE1213():
    """2026-12-14：算出来的常量，数值栏写结果、出处栏写（算式：…），代码重算核对。"""
    p = methodology.build_prompt("食品饮料-白酒Ⅱ-白酒Ⅲ", "600519")
    assert "算出来的常量" in p and "出处栏写（算式：" in p


def test_提示词说明因子基期由代码换算_审查1214():
    """因子挂账本占位符时基期由代码换算，公式里再换就除了两次（审查 3.2）。"""
    p = methodology.build_prompt("食品饮料-白酒Ⅱ-白酒Ⅲ", "600519")
    assert "代码会把账本值换算成因子单位" in p and "公式里不要再换算" in p
