"""行业周期判断有据可依（移植自 us-ir-agent，spec 2026-12-04-industry-cycle-design §4.3–4.6）。

本仓只做 A 股：不接行业官方统计，宏观定性输入写明「A 股无代码接入的行业官方统计」，
行业周期依据用同业聚合增速与开放网络「需求领先指标」栏位找到的统计局月度发布、行业协会数据。
"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

from ir_agent.ledger import FactLedger

AS_OF = date(2026, 10, 26)


# ── Task 3：宏观定性的「行业周期」一行 ─────────────────────────

from ir_agent import macro_view as MV                               # noqa: E402

LINE = "行业周期: 放缓 | 滞后 | 行业整体营收同比 [[industry.revenue_yoy@2025FY]] 回落，统计局本行业增加值增速放缓"


def test_解析行业周期一行():
    v = MV.parse(f"政策取向: 宽松 | x\n{LINE}")
    assert v.industry_cycle == MV.IndustryCycle("放缓", "滞后", LINE.split(" | ", 2)[2])
    s = v.summary()
    assert "行业周期：放缓（与总量周期滞后）" in s
    assert s.index("政策取向") < s.index("行业周期")


def test_行业周期写依据不足也读进来():
    v = MV.parse("行业周期: 扩张 | 同步 | 依据不足：没有行业官方统计，同业聚合未取到")
    assert v.industry_cycle and v.industry_cycle.basis.startswith("依据不足")


def test_行业周期取值不合规只记说明():
    v = MV.parse("行业周期: 景气 | 同步 | x")
    assert v.industry_cycle is None and any("复苏/扩张/放缓/收缩" in n for n in v.read_notes)
    v = MV.parse("行业周期: 扩张 | 正相关 | x")
    assert v.industry_cycle is None and any("同步/领先/滞后/背离" in n for n in v.read_notes)
    v = MV.parse("行业周期: 扩张 | 同步")
    assert v.industry_cycle is None and any("字段不足" in n for n in v.read_notes)


def test_缺行业周期不抛_交审核者():
    v = MV.parse("政策取向: 宽松 | x")
    assert v.industry_cycle is None
    assert any("没有给出行业周期" in f for f in MV.facts(v, FactLedger(), AS_OF))


def test_审核清单含行业周期():
    items = MV.checklist(MV.parse(LINE))
    assert items[:2] == [("取向", "政策取向"), ("行业", "行业周期")]
    assert "行业" in MV.KINDS
    assert "行业周期" in MV.RULES and "方向" in MV.RULES


def test_提示词含行业周期必填说明():
    assert "行业周期: <复苏|扩张|放缓|收缩> | <同步|领先|滞后|背离> | <依据>" in MV.PROMPT
    assert "依据不足" in MV.PROMPT
    assert MV.PROMPT.index("政策取向: <") < MV.PROMPT.index("行业周期: <") < MV.PROMPT.index("二、传导路径")
    assert "行业周期的领先指标" in MV.PROMPT


def test_A股行业段写明无代码接入():
    b = MV.industry_block("行业整体营收同比 [[industry.revenue_yoy@2025FY]]", us=False)
    assert "A 股无代码接入的行业官方统计" in b and "industry.revenue_yoy" in b
    assert b.startswith("行业资料")


def test_行业资料为空时写明():
    assert "本次未取到" in MV.industry_block("", us=False)


def test_assess把行业段交给撰写者与审核者():
    from judge_stub import Judge
    from ir_agent.sources.external import Corpus, Document, Tier
    c = Corpus(as_of=AS_OF)
    c.add(Document(doc_id="M1", url="https://example.com/m", title="宏观周报", publisher="甲证券",
                   tier=Tier.SELLSIDE, published=date(2026, 10, 1), retrieved=AS_OF, text="央行降息。"))

    class Client:
        prompts: list = []

        def __call__(self, p):
            self.prompts.append(p)
            return f"政策取向: 宽松 | 「央行降息」\n{LINE}"
    cl, judge = Client(), Judge()
    block = MV.industry_block("行业整体营收同比 [[industry.revenue_yoy@2025FY]]", us=False)
    v, ev = MV.assess(cl, c, FactLedger(), AS_OF, judge=judge, industry=block, max_rounds=1)
    assert block in cl.prompts[0] and block in ev and block in judge.prompts[0]
    assert v.industry_cycle.phase == "放缓"


# ── Task 4：宏观定性接上行业资料 ────────────────────────────────

def _macro_r(code):
    from ir_agent.sources.external import Corpus, Document, Tier
    c = Corpus(as_of=AS_OF)
    c.add(Document(doc_id="M1", url="https://example.com/m", title="宏观周报", publisher="甲证券",
                   tier=Tier.SELLSIDE, published=date(2026, 10, 1), retrieved=AS_OF, text="央行降息。"))
    return SimpleNamespace(code=code, corpus=c, ledger=FactLedger(), period="2025FY")


def _spy_assess(monkeypatch):
    seen = {}

    def assess(*a, **k):
        seen.update(k)
        return MV.MacroView(), ""
    monkeypatch.setattr(MV, "assess", assess)
    return seen


def test_宏观定性拿到行业段_A股写明无代码接入(monkeypatch):
    from ir_agent import full
    seen = _spy_assess(monkeypatch)
    full._load_macro_view(_macro_r("600519"), AS_OF, None, "宏观",
                          industry="行业整体营收同比 [[industry.revenue_yoy@2025FY]]")
    assert "A 股无代码接入的行业官方统计" in seen["industry"] and "industry.revenue_yoy" in seen["industry"]


def test_阶段调用处把行业资料传给宏观定性(monkeypatch, tmp_path):
    from ir_agent import full
    from ir_agent.sources.external import Corpus
    got = {}
    monkeypatch.setattr(full, "_collect_module", lambda *a, **k: [])
    monkeypatch.setattr(full, "_business_brief", lambda code, r: "")
    monkeypatch.setattr(full, "_industry_path", lambda code: "某行业")
    monkeypatch.setattr(full, "make_client", lambda **k: SimpleNamespace(total_cost_usd=0.0))
    monkeypatch.setattr(full, "_load_strategy", lambda *a, **k: ("战略", "战略", ""))
    monkeypatch.setattr(full, "_load_value_chain", lambda *a, **k: ("产业链", "产业链", ""))

    def macro(*a, **k):
        got.update(k)
        return "宏观", "宏观", ""
    monkeypatch.setattr(full, "_load_macro_view", macro)
    md, pr = {}, {"宏观": "", "行业": "行业整体营收同比 [[industry.revenue_yoy@2025FY]]"}
    r = SimpleNamespace(code="600519", quotes=None, corpus=Corpus(as_of=AS_OF), as_of=AS_OF)
    full._analyse_qualitative("600519", r, AS_OF, None, md, pr, [], out=tmp_path, stops=[],
                              statuses=[], research_client="client")
    assert got["industry"] == pr["行业"]


# ── Task 5：开放网络栏位与撰写规则 ──────────────────────────────

from ir_agent.sources import openweb                                # noqa: E402

CN_SLOTS = {"政策与监管", "需求领先指标", "竞争格局与份额", "替代品与新进入者", "公司重大动态",
            "行业规模与增速", "上下游价格与供需"}


def test_A股领先指标栏位找统计局月度发布():
    t = openweb.THEME_GUIDE_CN["需求领先指标"]
    assert "行业周期位置" in t and "国家统计局月度发布" in t and "产能利用率" in t


def test_栏位个数不变():
    assert set(openweb.THEME_GUIDE_CN) == CN_SLOTS


def test_撰写规则以行业周期一行为准():
    from ir_agent.analyst import INDUSTRY_CYCLE_RULE, FactCatalog, build_prompt
    assert "以宏观定性的「行业周期」一行为准" in INDUSTRY_CYCLE_RULE and "依据不足" in INDUSTRY_CYCLE_RULE
    for code in ("600183",):
        for brief in (True, False):
            assert INDUSTRY_CYCLE_RULE in build_prompt(FactCatalog(entries=[]), code=code,
                                                       period="2025FY", brief=brief)


# ── 最终审查修复（2026-12-04）──────────────────────────────────

def test_关系一格带标签也读进来():
    """终审 I1：模板曾写「<与总量周期的关系：同步|…>」，模型照抄标签整行被丢。"""
    for cell in ("与总量周期的关系：领先", "与总量周期：背离", "关系: 同步"):
        v = MV.parse(f"行业周期: 阶段：扩张 | {cell} | 依据甲")
        assert v.industry_cycle and v.industry_cycle.phase == "扩张", cell
        assert v.industry_cycle.relation in MV.RELATIONS


def test_模板第二格只列四个取值():
    assert "行业周期: <复苏|扩张|放缓|收缩> | <同步|领先|滞后|背离> | <依据>" in MV.PROMPT


def test_阅读版把行业周期排成小节_审核意见挂上():
    """终审 I2：阅读版不认这一行，审核意见落进「其他审核意见」。"""
    from ir_agent.fieldview import layout
    from ir_agent.methodology_review import ReviewResult, Verdict
    out = layout("macro_view", "政策取向: 宽松 | 甲\n行业周期: 放缓 | 滞后 | 依据乙",
                 ReviewResult(verdicts=[Verdict("行业", "行业周期", "提醒", "理由丙", "", "")]))
    assert "行业周期: 放缓 | 滞后" not in out and "其他审核意见" not in out
    assert out.index("### 行业周期") < out.index("理由丙")
    assert "| 行业周期 | — | 放缓 滞后 |" in out and "**依据**：依据乙" in out
