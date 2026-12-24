"""产业链与行业真实规模。"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from ir_agent import value_chain as VC
from ir_agent.ledger import Fact, FactLedger, Method
from ir_agent.sources.external import Corpus, Document, Tier
from ir_agent.value_chain import ChainFailed, Power, Role
from judge_stub import Judge

D = Decimal
AS_OF = date(2026, 9, 7)
P = "2025FY"

Q_UP = "上游高粱小麦由数万家农户分散种植，采购集中度低"
Q_DOWN = "经销商需先款后货，公司对渠道保持较强掌控"
Q_SIZE = "2025年规模以上白酒企业营业收入7803亿元"
DOC = f"{Q_UP}。{Q_DOWN}。{Q_SIZE}。"


def _corpus(text=DOC, published=date(2026, 3, 1)):
    c = Corpus(as_of=AS_OF)
    c.add(Document(doc_id="R1", url="https://data.eastmoney.com/report/info/R1.html",
                   title="白酒行业深度", publisher="甲证券", tier=Tier.SELLSIDE,
                   published=published, retrieved=AS_OF, text=text))
    return c


def _led(**kv):
    led = FactLedger()
    for k, v in kv.items():
        led.put(Fact(key=k.replace("__", "."), value=D(str(v)), unit="ratio",
                     period=P, as_of=date(2025, 1, 1), source_id="t",
                     method=Method.COMPUTED))
    return led


def _out(links=None, powers=None, size=True):
    links = links if links is not None else [
        f"环节: 上游 | 高粱与小麦种植 | 采购分散，本公司是少数大买家 | 「{Q_UP}」",
        f"环节: 本环节 | 白酒酿造与灌装 | 本公司所处环节 | 「{Q_UP}」",
        f"环节: 下游 | 经销商与终端 | 先款后货 | 「{Q_DOWN}」"]
    powers = powers if powers is not None else ["议价: 上游 | 强", "议价: 下游 | 强"]
    s = [f"行业规模: 规模以上白酒企业营业收入 | 7803 | 亿元 | 2025FY | 「{Q_SIZE}」"] if size else []
    return "\n".join([*links, *powers, *s, f"交接: 需求变化影响出货 | 销量 | 第2-3年 | 降低 | 无法量化：资料没有给出幅度 | 「{Q_UP}」"])


class _Client:
    def __init__(self, *replies):
        self.replies, self.prompts = list(replies), []

    def __call__(self, p):
        self.prompts.append(p)
        return self.replies.pop(0)


# ── 解析 ─────────────────────────────────────────────────────

def test_解析三部分():
    v = VC.parse(_out())
    assert [x.role for x in v.links] == [Role.UPSTREAM, Role.FOCAL, Role.DOWNSTREAM]
    assert v.power[Role.UPSTREAM] is Power.STRONG
    assert v.size.value == D("7803") and v.size.period == "2025FY"


def test_未知环节位置_记进读数事实():
    v = VC.parse(f"环节: 中游 | x | y | 「{Q_UP}」")
    assert "上游/本环节/下游" in "\n".join(v.read_notes)


def test_本环节给了议价_记进读数事实():
    v = VC.parse("议价: 本环节 | 强")
    assert "议价只对上游与下游" in "\n".join(v.read_notes)


def test_行业规模无数值_记进读数事实():
    v = VC.parse(f"行业规模: 口径 | 若干 | 亿元 | 2025FY | 「{Q_SIZE}」")
    assert "读不出数值" in "\n".join(v.read_notes)


def test_环节缺依据_记进读数事实():
    v = VC.parse("环节: 上游 | 种植 | 分散 | 我的判断")
    assert "没有给出依据" in "\n".join(v.read_notes)


# ── 链条必须连起来 ───────────────────────────────────────────

@pytest.mark.parametrize("drop", list(Role))
def test_缺任一环_记进事实(drop):
    """链条断了就谈不上「完整产业链」，也无从判断议价能力从何而来。"""
    keep = [f"环节: {r.value} | n | note | 「{Q_UP}」" for r in Role if r is not drop]
    v = VC.parse(_out(links=keep, size=False))
    assert any(drop.value in x for x in VC.facts(v, _led(), DOC, AS_OF, corpus=_corpus()))


def test_议价须对上下游都给():
    v = VC.parse(_out(powers=["议价: 上游 | 强"], size=False))
    assert any("对下游的议价" in x for x in VC.facts(v, _led(), DOC, AS_OF, corpus=_corpus()))


# ── 依据核验与出处判定 ───────────────────────────────────────

def test_引文出自外部资料时自动标为外部():
    from ir_agent.basis import BasisKind

    v = VC.parse(_out())
    VC.facts(v, _led(), "", AS_OF, corpus=_corpus())
    b = v.links[0].bases[0]
    assert b.kind is BasisKind.EXTERNAL and b.ref.endswith("R1.html")


def test_引文不逐字的环节不再由代码驳回():
    """spec 5.7：逐字找不到不再记「核验不过」，这一环是不是编的交模型审核者。"""
    bad = [f"环节: 上游 | 包装材料 | 玻璃瓶供应充裕 | 「本行业玻璃瓶产能严重过剩」",
           f"环节: 本环节 | 酿造 | x | 「{Q_UP}」",
           f"环节: 下游 | 经销 | y | 「{Q_DOWN}」"]
    v = VC.parse(_out(links=bad, size=False))
    assert not any("核验不过" in x for x in VC.facts(v, _led(), "", AS_OF, corpus=_corpus()))


def test_发布日晚于as_of的研报进不了语料库():
    with pytest.raises(Exception):
        _corpus(published=date(2026, 12, 1))


# ── 与账本交叉印证 ───────────────────────────────────────────

def test_对上游议价强但付款比同业还快():
    """说能占用上游资金，可应付天数低于同业中位数 —— 方向相反。"""
    led = _led(payable_days__percentile="17")
    c = VC.cross_check(VC.parse(_out()), led, P, AS_OF)
    assert len(c) == 1 and "上游" in c[0] and "方向相反" in c[0]
    assert "[[payable_days.percentile@2025FY]]" in c[0]


def test_对下游议价强且收款快则无矛盾():
    led = _led(payable_days__percentile="80",
               receivable_days__percentile="5")
    assert VC.cross_check(VC.parse(_out()), led, P, AS_OF) == []


def test_只在方向相反时才报不另设阈值():
    """「相差多少才算显著」在材料里没有依据，因此不判 ——
    只报方向相反，把分位数摆出来让读者掂量。"""
    assert VC.MEDIAN == D(50)
    led = _led(payable_days__percentile="51")
    assert VC.cross_check(VC.parse(_out()), led, P, AS_OF) == []


def test_低分位应收支持对下游强势_不报相反():
    """茅台实跑：应收天数 17 分位（低于同业中位数），此前按 0–1 刻度比较，被误报方向相反。"""
    led = _led(receivable_days__percentile="17")
    assert VC.cross_check(VC.parse(_out()), led, P, AS_OF) == []


def test_高分位应收与对下游强势相反():
    c = VC.cross_check(VC.parse(_out()), _led(receivable_days__percentile="83"), P, AS_OF)
    assert len(c) == 1 and "下游" in c[0] and "低于" in c[0]


def test_分界线与comps的分位刻度一致():
    """刻度由供数方算出来，不手写 —— comps 若改刻度，这里会红。"""
    from ir_agent.comps import percentile_of
    pop = [D(x) for x in (10, 20, 30, 40, 50)]
    assert percentile_of(D(30), pop) == VC.MEDIAN
    low, high = percentile_of(D(20), pop), percentile_of(D(40), pop)
    assert VC.cross_check(VC.parse(_out()), _led(payable_days__percentile=high,
                                                receivable_days__percentile=low), P, AS_OF) == []
    assert len(VC.cross_check(VC.parse(_out()), _led(payable_days__percentile=low,
                                                    receivable_days__percentile=high), P, AS_OF)) == 2


def test_恰在中位数两个方向都不报():
    led = _led(payable_days__percentile="50", receivable_days__percentile="50")
    assert VC.cross_check(VC.parse(_out()), led, P, AS_OF) == []


def test_不声称强势时不做交叉检查():
    v = VC.parse(_out(powers=["议价: 上游 | 弱", "议价: 下游 | 均衡"]))
    assert VC.cross_check(v, _led(payable_days__percentile="10"), P, AS_OF) == []


def test_账本无该分位数时跳过():
    assert VC.cross_check(VC.parse(_out()), FactLedger(), P, AS_OF) == []


# ── 行业规模落账本 ───────────────────────────────────────────

def test_外部抽取的规模按抽取件降权():
    """由 LLM 从文本抽取，须 method=EXTRACTED、confidence<1，
    下游据此降权并提示复核 —— 与年报 PDF 抽数同一条路。"""
    f = VC.parse(_out()).size.to_fact("R1", AS_OF)
    assert f.method is Method.EXTRACTED and f.confidence < 1.0
    assert f.key == "industry.size_external" and f.value == D("7803")


def test_没有外部规模时明说上市公司口径高估市占率():
    """此前行业规模 = A股上市公司营收之和，分母系统性偏小、
    市占率系统性偏高。缺口径时必须说出来。"""
    v = VC.parse(_out(size=False))
    assert "非上市企业未计入" in v.summary() and "高估" in v.summary()


# ── 提示词与端到端 ───────────────────────────────────────────

def test_提示词禁止凭常识补全():
    c = _Client(_out())
    VC.analyse(c, _corpus(), _led(), P, AS_OF, judge=Judge())
    assert "不要凭常识补全" in c.prompts[0] and "比缺一环更糟" in c.prompts[0]


def test_无外部资料时提示词明说覆盖有限():
    txt = VC.for_prompt(Corpus(as_of=AS_OF), _led(), P, AS_OF)
    assert "只能依据年报自述" in txt


def test_提示词带上可交叉印证的分位数():
    txt = VC.for_prompt(_corpus(), _led(payable_days__percentile="20"),
                        P, AS_OF)
    assert "[[payable_days.percentile@2025FY]]" in txt


def test_财经媒体的可引用范围出现在资料正文之前():
    """十篇【财经媒体】文档紧贴在【年报】资料块下面，唯一约束它们
    用途的是 TIER_RULE —— 必须先于正文出现，模型才是带着这条界线
    去读，而不是读完才补一句规矩。"""
    from ir_agent.sources.external import TIER_RULE

    media_text = "白酒板块情绪回暖，机构调仓迹象明显。"
    c = Corpus(as_of=AS_OF)
    c.add(Document(doc_id="M1", url="https://news.example.com/m1",
                   title="板块观察", publisher="某财经网", tier=Tier.MEDIA,
                   published=date(2026, 8, 1), retrieved=AS_OF, text=media_text))

    txt = VC.for_prompt(c, _led(), P, AS_OF)
    rule = TIER_RULE[Tier.MEDIA]
    assert rule in txt
    assert txt.index(rule) < txt.index(media_text)


def test_多档来源同时出现时可引用范围按Tier声明顺序排列():
    """Fix 5c 回归：此前用 `{d.tier for d in corpus.docs}` 这个 set 去
    遍历可引用范围，迭代顺序取决于 PYTHONHASHSEED。改成 `for t in
    Tier:` 之后，无论语料库里的文档以什么顺序加入，"可引用范围"这几行
    必须固定按 OFFICIAL → SELLSIDE → MEDIA 的声明顺序出现。"""
    from ir_agent.sources.external import TIER_RULE

    c = Corpus(as_of=AS_OF)
    c.add(Document(doc_id="M1", url="https://news.example.com/m1",
                   title="板块观察", publisher="某财经网", tier=Tier.MEDIA,
                   published=date(2026, 8, 1), retrieved=AS_OF, text="媒体正文"))
    c.add(Document(doc_id="R1", url="https://data.eastmoney.com/report/info/R1.html",
                   title="白酒行业深度", publisher="甲证券", tier=Tier.SELLSIDE,
                   published=date(2026, 3, 1), retrieved=AS_OF, text=DOC))

    txt = VC.for_prompt(c, _led(), P, AS_OF)
    sellside_rule = TIER_RULE[Tier.SELLSIDE]
    media_rule = TIER_RULE[Tier.MEDIA]
    assert txt.index(sellside_rule) < txt.index(media_rule)


def test_审核致命则带建议重写_第二轮只出补丁():
    c = _Client(_out(), "改 S4: 议价: 上游 | 均衡")
    v, _ = VC.analyse(c, _corpus(), _led(), P, AS_OF,
                      judge=Judge({("议价", "对上游"): "致命"}, {},
                                  sentences={("议价", "对上游"): (4,)}))
    assert len(c.prompts) == 2 and "上一轮审核结果" in c.prompts[1]
    assert "改 S12" in c.prompts[1] and v.power[Role.UPSTREAM] is Power.BALANCED
    assert v.rounds[-1].raw.count("议价: 上游 | 均衡") == 1


def test_三轮仍致命_不抛_争议随结论带出():
    v, _ = VC.analyse(_Client(_out(), "改 S1: 环节: 上游 | 甲 | 乙 | 「%s」" % Q_UP,
                              "改 S1: 环节: 上游 | 丙 | 丁 | 「%s」" % Q_UP),
                      _corpus(), _led(), P, AS_OF,
                      judge=Judge({"环节": "致命"}, sentences={"环节": (1,)}))
    assert v.loop.escalated and v.disputes and v.rounds[-1].raw == v.loop.draft


def test_审核者答不全_抛ReviewStop():
    from ir_agent.qual_review import ReviewStop
    with pytest.raises(ReviewStop, match="产业链审核未完成"):
        VC.analyse(_Client(_out()), _corpus(), _led(), P, AS_OF,
                   judge=(lambda p: "乱写一通"))


def test_撰写提示词按新规则写依据与数字():
    c = _Client(_out())
    VC.analyse(c, _corpus(), _led(), P, AS_OF, judge=Judge())
    p = c.prompts[0]
    assert "能逐字就逐字，概括也可以" in p and "数字的写法" in p
    assert "必须逐字" not in p


def test_审核清单按方法论生成():
    """用户决定 5：环节固定 3 条、议价固定 2 条、行业规模给了才列。"""
    assert VC.checklist(VC.parse(_out(size=False))) == [
        ("环节", "上游"), ("环节", "本环节"), ("环节", "下游"),
        ("议价", "对上游"), ("议价", "对下游"), ("交接", "交给估值的结论")]
    assert ("规模", "行业规模") in VC.checklist(VC.parse(_out()))


def test_端到端带出矛盾():
    v, _ = VC.analyse(_Client(_out()), _corpus(),
                      _led(payable_days__percentile="17"), P, AS_OF, judge=Judge())
    assert v.conflicts and "⚠" in v.summary()


def test_全部用转述_不报未提供依据():
    """转述是合法依据（用户决定 3）。整稿都用转述时没有可核对的引文，不能交给审核者
    「依据核验不过：未提供任何依据」（最终审查 Important 1）。"""
    from datetime import date

    from ir_agent.ledger import FactLedger

    class _Doc:
        title, doc_id, text = "东莞证券：玻纤行业深度报告", "d1", ""

    class _Corpus:
        docs = [_Doc()]
    P = "转述：综合 东莞证券《玻纤行业深度报告》"
    raw = "\n".join(f"环节: {r} | 玻纤 | 说明 | {P}" for r in ("上游", "本环节", "下游"))
    v = VC.parse(raw, _Corpus)
    assert len(v.links) == 3 and v.read_notes == []
    facts = VC.facts(v, FactLedger(), "", date(2026, 10, 17), _Corpus)
    assert not [x for x in facts if x.startswith("依据核验不过")], facts


# ── 数字声明制：格式说明（用户 2026-12-07 追加）──────────────────

def test_格式说明_行业规模数值栏加标签():
    assert "行业规模: <口径描述> | ⟨数值⟩ |" in VC.PROMPT


def test_行业规模数值栏带标签_读得出():
    v = VC.parse(_out().replace("| 7803 |", "| ⟨7803⟩ |"))
    assert v.size.value == D("7803") and v.size.period == "2025FY"


# ── 2026-12-15 与 us-ir-agent 对齐（8d3c424）：多条行业规模逐行读，优先取有账本外依据的那条 ──
def test_多条行业规模时取有外部依据的那条_账本复述不算外部规模():
    text = (f"行业规模: 账本同业样本营收合计 | 6000 | 亿元 | {P} | [[industry.revenue@{P}]]\n"
            f"行业规模: 规模以上白酒企业营业收入 | 7803 | 亿元 | {P} | 「{Q_SIZE}」——甲证券《白酒行业深度》\n")
    view = VC.parse(text, _corpus())
    assert view.size is not None and view.size.value == D("7803")


def test_只有账本依据的行业规模不另记外部规模_也不报错(tmp_path):
    from ir_agent import full
    from ir_agent.basis import Basis
    from ir_agent.sources.snapshot import SnapshotStore
    from ir_agent.value_chain import SizeClaim
    size = SizeClaim(label="账本合计", value=D(1), unit="亿元", period=P,
                     bases=[Basis.fact(f"[[industry.revenue@{P}]]")])
    assert full._size_source(size, Corpus(as_of=AS_OF), SnapshotStore(tmp_path)) == (None, "")
