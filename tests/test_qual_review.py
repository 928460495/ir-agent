"""三个定性模块共用的审核引擎（spec 2026-10-17 子项目四）。不调模型。"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

import pytest

from ir_agent import qual_review as Q
from judge_stub import Judge


class _Doc:
    def __init__(self, title, doc_id="d1"):
        self.title, self.doc_id, self.text = title, doc_id, ""


class _Corpus:
    def __init__(self, *titles):
        self.docs = [_Doc(t, f"d{i}") for i, t in enumerate(titles)]


CORPUS = _Corpus("东莞证券：玻纤行业深度报告", "国信证券《建材月报》")


class TestBasis:
    """用户决定 3：依据可以是占位符、原文引用，或写明出处的转述。都读得进，
    核对结果只作事实。"""

    def test_占位符(self):
        bases, prob, docs = Q.basis("[[payable_days@2025FY]]", CORPUS)
        assert bases[0].describe() and prob == "" and docs == []

    def test_原文引用_研报也行(self):
        bases, prob, _ = Q.basis("「玻纤价格企稳回升」——东莞证券《玻纤行业深度报告》", CORPUS)
        assert bases and bases[0].quote == "玻纤价格企稳回升" and prob == ""

    def test_转述_写明文章_在语料库里(self):
        bases, prob, docs = Q.basis("转述：综合 东莞证券《玻纤行业深度报告》", CORPUS)
        assert bases == [] and prob == "" and docs == ["玻纤行业深度报告"]

    def test_转述_文章不在语料库_只记事实(self):
        _, prob, docs = Q.basis("转述：综合 中信证券《不存在的报告》", CORPUS)
        assert "不在语料库" in prob and docs == ["不存在的报告"]

    def test_转述没写明文章(self):
        _, prob, _ = Q.basis("转述：行业普遍认为如此", CORPUS)
        assert "没有写明" in prob

    def test_什么都没给(self):
        _, prob, _ = Q.basis("我的判断", CORPUS)
        assert "没有给出依据" in prob

    def test_转述标题与语料库标题差几个虚词_仍算在语料库(self):
        """中国巨石 2026-10-17 试跑：公告原标题「…共同关于对…增资80,000万元的公告」，撰写者
        写成「关于…共同对…」，差一个「关于」就被报成「不在语料库」—— 假事实。"""
        ann = _Corpus("中国巨石关于巨石集团有限公司与巨石集团香港有限公司共同关于对"
                      "巨石集团淮安有限公司增资80,000万元的公告")
        _, prob, docs = Q.basis("转述：综合 中国巨石《关于巨石集团有限公司与巨石集团香港有限公司"
                                "共同对巨石集团淮安有限公司增资80,000万元的公告》", ann)
        assert prob == "" and docs

    def test_转述文章确实不在_写出语料库里最接近的标题(self):
        _, prob, _ = Q.basis("转述：综合 东莞证券《玻纤行业深度研究报告》", CORPUS)
        assert "不在语料库" in prob and "最接近" in prob and "玻纤行业深度报告" in prob

    def test_转述文章确实不在_没有相近的就不写最接近(self):
        _, prob, _ = Q.basis("转述：综合 中信证券《半导体设备月报》", CORPUS)
        assert "不在语料库" in prob and "最接近" not in prob

    def test_引文里出现综合_仍是原文引用(self):
        """「综合毛利率」「综合成本」是年报常见词，不是转述标记（最终审查 Important 3）。"""
        bases, prob, docs = Q.basis("「公司综合毛利率同比提升」——《2025年年度报告》", CORPUS)
        assert bases and bases[0].quote == "公司综合毛利率同比提升"
        assert prob == "" and docs == []


@dataclass
class _View:
    lines: list = field(default_factory=list)
    read_notes: list = field(default_factory=list)


def _read(raw):
    v = _View(lines=[x for x in raw.splitlines() if x.startswith("项:")])
    if "坏行" in raw:
        v.read_notes.append("一行没读进来：坏行")
    return v


def _run(writer, judge, **kw):
    kw.setdefault("as_of", date(2026, 9, 7))
    return Q.run(writer, judge, name="战略分析", prompt="撰写提示词", materials="资料",
                 read=_read, facts=lambda v: ["描述里有账本外数字：91%"],
                 checklist=lambda v: [("五力", "现有竞争强度"), ("自洽", "三部分")],
                 kinds=("五力", "自洽"), rules="审核规则", catalog="账本目录",
                 **kw)


class _Writer:
    def __init__(self, *outs):
        self.outs, self.prompts = list(outs), []

    def __call__(self, p):
        self.prompts.append(p)
        return self.outs[min(len(self.prompts), len(self.outs)) - 1]


class TestRun:
    def test_第一轮通过(self):
        view, res, rounds, disputes = _run(_Writer("项: a"), Judge())
        assert res.rounds == 1 and view.lines == ["项: a"] and res.fingerprint is not None
        assert disputes == [] and view.disputes == [] and view.loop.draft == "项: a"

    def test_致命退回带建议_第二轮只按句补丁_通过(self):
        w = _Writer("项: a", "改 S1: 项: b")
        view, res, rounds, _ = _run(w, Judge({("五力", "现有竞争强度"): "致命"}, {},
                                             sentences={("五力", "现有竞争强度"): (1,)}))
        assert res.rounds == 2 and view.lines == ["项: b"]
        assert "建议：改五力现有竞争强度" in w.prompts[1]
        assert "改 S12" in w.prompts[1], "第 2 轮起撰写者拿到补丁格式说明"

    def test_视图保留_rounds_与_review_供full使用(self):
        view, res, rounds, _ = _run(_Writer("项: a", "改 S1: 项: b"),
                                    Judge({"五力": "致命"}, {}, sentences={"五力": (1,)}))
        assert view.rounds[-1].raw == "项: b。", "full.py 用 view.rounds[-1].raw 落盘"
        assert view.review is res and len(view.rounds) == 2 == len(rounds)

    def test_审核者看到读数事实_代码事实_账本目录(self):
        j = Judge()
        _run(_Writer("项: a\n坏行"), j)
        p = j.prompts[0]
        assert "一行没读进来：坏行" in p and "账本外数字：91%" in p and "账本目录" in p
        assert "审核规则" in p and "资料" in p and "[S1]" in p

    def test_三轮仍致命_继续并返回争议_不抛ReviewStop(self):
        j = Judge({"自洽": "致命"}, sentences={"自洽": (1,)})
        view, res, rounds, disputes = _run(
            _Writer("项: a", "改 S1: 项: b", "改 S1: 项: c"), j)
        assert len(rounds) == 3 and view.loop.escalated
        assert [d.item for d in disputes] == ["三部分"] and view.disputes == disputes
        assert "项: c" in view.loop.draft and view.rounds[-1].raw == view.loop.draft

    def test_审核者答不全_仍抛ReviewStop(self):
        with pytest.raises(Q.ReviewStop, match="战略分析审核未完成") as e:
            _run(_Writer("项: a"), lambda p: "乱写一通")
        assert e.value.last == "项: a" and e.value.rounds[-1].incomplete

    def test_撰写者与审核者看到同一份账本事实目录(self):
        """中国巨石 2026-10-17 试跑：审核者有完整账本目录、撰写者只有五力锚点，审核者以
        「明明有 [[company.market_share]] 却说无数据」判致命 —— 撰写者从没见过它。"""
        w = _Writer("项: a", "改 S1: 项: b")
        _run(w, Judge({("五力", "现有竞争强度"): "致命"}, {},
                      sentences={("五力", "现有竞争强度"): (1,)}))
        assert all("账本目录" in p and "[[key@期间]]" in p for p in w.prompts)

    def test_补答不消耗撰写者轮数(self):
        class Once(Judge):
            def __call__(self, prompt):
                self.skip = {("自洽", "三部分")} if not self.prompts else set()
                return super().__call__(prompt)
        w, j = _Writer("项: a"), Once()
        _, res, rounds, _ = _run(w, j)
        assert len(j.prompts) == 2 and len(w.prompts) == 1 and res.rounds == 1
        assert "上一次回答不完整" in j.prompts[1] and len(rounds) == 1

    def test_代码事实并入_审核者判致命_数字写错被退回(self):
        """R3 端到端：只挂占位符的句子写了声明的数字 → 代码事实（2026-12-13 C 类），审核者对
        `[数字] S1` 判致命，带句号退回。"""
        w = _Writer("项: 增长 ⟨15%⟩ [[g@2025FY]]", "改 S1: 项: 增长 [[g@2025FY]]")
        view, res, rounds, _ = _run(w, Judge({"数字": "致命"}, sentences={"数字": (1,)}),
                                    ledger=_ledger())
        assert res.rounds == 2 and view.lines == ["项: 增长 [[g@2025FY]]"]
        first = rounds[0].code
        assert [(v.kind, v.level, v.origin, v.subject) for v in first] == [
            ("代码", "事实", "code", "S1 数字核对")]
        assert "[数字] S1：致命" in w.prompts[1] and "代码事实：数字找不到" in w.prompts[1]


def test_指纹不计空白_语料库指纹按文档集合():
    assert Q.fingerprint("项: a\n\n") == Q.fingerprint("  项: a")
    assert Q.fingerprint("项: a") != Q.fingerprint("项: b")
    two, three = _Corpus("a", "b"), _Corpus("a", "b", "c")
    assert Q.corpus_fingerprint(two) == Q.corpus_fingerprint(_Corpus("x", "y")), \
        "按文档 id 集合算（d0、d1），与标题无关"
    assert Q.corpus_fingerprint(two) != Q.corpus_fingerprint(three)
    assert Q.corpus_fingerprint(None) == ""


def test_规则共用段_四级定义_依据_账本外数字_格式():
    r = Q.make_rules("战略分析", "- 五力：……")
    for s in ("通过", "提醒", "致命", "待采集", "逻辑完全无法支撑结论", "转述",
              "描述里的数字", "建议：", "补充：", "- 五力：……",
              "句：S3,S7", "代码不核单位", "逐字可核"):
        assert s in r, s
    assert "隔离墙" not in r, "隔离墙属于子项目 B，不在共用审核规则里"


def test_补丁补上的句号不进模块读数():
    """补丁套用会给没有句末标点的句子补「。」；模块的行格式（末段是枚举值或占位符）读数前
    要先去掉行尾的「。」。"""
    seen = []
    Q.run(_Writer("项: a", "改 S1: 项: b"), Judge({"五力": "致命"}, {}, sentences={"五力": (1,)}),
          name="x", prompt="p", materials="m", read=lambda raw: seen.append(raw) or _read(raw),
          facts=lambda v: [], checklist=lambda v: [("五力", "现有竞争强度")],
          kinds=("五力",), rules="r", as_of=AS_OF)
    assert seen == ["项: a", "项: b"]


def test_审核规则含句号格式与数字段():
    from ir_agent import review_prompts as RP
    r = Q.make_rules("战略分析", "- 五力：……")
    assert RP.REVIEW_FORMAT in r and RP.REVIEW_NUMBERS in r and RP.REVIEW_BASIS in r
    assert "句：S3,S7" in r and "代码不核单位" in r
    assert "**账本外数字**" not in r and "代码给了核对结果：引文找不到不等于捏造" not in r


def test_审核遗留附在摘要末尾_只列提醒与待采集():
    from ir_agent.methodology_review import ReviewResult, Verdict
    res = ReviewResult(verdicts=[Verdict("五力", "现有竞争强度", "提醒", "牵强", suggest="补依据"),
                                 Verdict("自洽", "三部分", "通过", "")])
    tail = Q.review_tail(res)
    assert tail[0].startswith("  审核遗留") and "建议：补依据" in tail[1] and len(tail) == 2
    assert Q.review_tail(None) == []



def test_review_tail只列提醒待采集_事实未作答另列_M2():
    from ir_agent.methodology_review import UNANSWERED_LEVEL, ReviewResult, Verdict
    res = ReviewResult(verdicts=[
        Verdict("五力", "甲", "提醒", "牵强"), Verdict("五力", "乙", "待采集", "缺数"),
        Verdict("五力", "丙", UNANSWERED_LEVEL, "未答"),
        Verdict("五力", "丁", "通过", "", fact="15 找不到"), Verdict("五力", "戊", "通过", "")])
    tail = Q.review_tail(res)
    i = next(k for k, x in enumerate(tail) if "事实、未作答" in x)
    first, second = "\n".join(tail[:i]), "\n".join(tail[i:])
    assert "提醒/待采集" in tail[0] and "甲" in first and "乙" in first
    assert "丙" not in first and "丁" not in first
    assert "丙" in second and "丁" in second and "戊" not in "\n".join(tail)

# ── 代码致命项（spec 5.6、R3）──────────────────────────────────────

from decimal import Decimal  # noqa: E402

from ir_agent.ledger import Fact, FactLedger, Method  # noqa: E402

AS_OF = date(2026, 9, 7)


def _ledger():
    led = FactLedger()
    led.put(Fact(key="g", value=Decimal("0.15"), unit="ratio", period="2025FY",
                 as_of=date(2026, 1, 1), source_id="t", method=Method.COMPUTED))
    return led


class _D:
    def __init__(self, title, text, doc_id="d", published=None, url=""):
        self.title, self.text, self.doc_id = title, text, doc_id
        self.published, self.url = published, url


class _C:
    def __init__(self, *docs):
        self.docs = list(docs)

    def find(self, quote):
        return next((d for d in self.docs if quote in d.text), None)


RPT = _D("东莞证券：玻纤行业深度报告", "2025年行业产能增长 12.5%，集中度提升。", "r1")
CORP = _C(RPT)


def _issues(draft, **kw):
    kw.setdefault("corpus", CORP)
    kw.setdefault("annual", "")
    kw.setdefault("ledger", _ledger())
    kw.setdefault("as_of", AS_OF)
    return Q.code_issues_for(draft, **kw)


def test_只挂占位符的句子里写字面数字_视为找不到():    # R3
    out = _issues("护城河: 增长达到 ⟨15%⟩ | [[g@2025FY]]")
    assert len(out) == 1
    v = out[0]
    assert (v.kind, v.level, v.origin, v.subject) == ("代码", "事实", "code", "S1 数字核对")
    assert "15" in v.why and v.sentences == (1,) and v.suggest


def test_只挂占位符的句子_没有字面数字_通过():
    assert _issues("护城河: 增长较快 | [[g@2025FY]]") == []


def test_外部出处找得到的数字通过_找不到的成为代码事实():
    ok = "「产能增长 12.5%」——东莞证券《玻纤行业深度报告》"
    assert _issues(ok) == []
    bad = "「产能增长 13.5%」——东莞证券《玻纤行业深度报告》"
    out = _issues(bad)
    assert [(v.subject, v.level, v.origin) for v in out] == [("S1 数字核对", "事实", "code")]
    assert "13.5" in out[0].why


def test_外部出处加占位符渲染值_都算来源():
    """有外部出处的句子：来源 = 出处原文 + 本句占位符的渲染值（15.00%）。"""
    d = "「产能增长 12.5%」——东莞证券《玻纤行业深度报告》 对照 [[g@2025FY]] 的 15.00%"
    assert _issues(d) == []


def test_出处不存在成为代码致命_附最接近标题():
    out = _issues("「某个不存在的说法」——东莞证券《玻纤行业深度研究报告》")
    assert len(out) == 1 and out[0].subject == "S1 出处" and out[0].origin == "code"
    assert out[0].level == "致命" and "出处不存在" in out[0].why
    assert "最接近：东莞证券：玻纤行业深度报告" in out[0].why
    assert out[0].sentences == (1,)


def test_每句的代码致命项标题带句号_同轮内唯一():
    out = _issues("a: ⟨15%⟩ [[g@2025FY]]\nb: ⟨20%⟩ [[g@2025FY]]")
    assert [v.subject for v in out] == ["S1 数字核对", "S2 数字核对"]


def test_出处晚于研究时点成为代码致命():
    late = _D("东莞证券：玻纤行业深度报告", "增长", "r2", published=date(2026, 10, 1))
    out = _issues("「增长」——东莞证券《玻纤行业深度报告》", corpus=_C(late))
    assert out and "出处晚于研究时点" in out[0].why


def test_没有研究时点则不核():
    assert _issues("a: 15%", as_of=None) == []


class TestProvenanceFacts:
    def test_逐字可核与非逐字(self):
        d = ("「产能增长 12.5%」——东莞证券《玻纤行业深度报告》\n"
             "「产能大幅扩张」——东莞证券《玻纤行业深度报告》")
        out = Q.provenance_facts(d, corpus=CORP, annual="", as_of=AS_OF)
        assert out == ["S1 引文逐字可核（东莞证券：玻纤行业深度报告）",
                       "S2 引文非逐字（东莞证券：玻纤行业深度报告）——请判断转述是否忠实"]

    def test_没有出处的句子不列(self):
        assert Q.provenance_facts("a: 无引文 [[g@2025FY]]", corpus=CORP, annual="",
                                  as_of=AS_OF) == []

    def test_审核者拿到逐字事实(self):
        j = Judge()
        Q.run(_Writer("「产能增长 12.5%」——东莞证券《玻纤行业深度报告》"), j,
              name="x", prompt="p", materials="m", read=_read, facts=lambda v: [],
              checklist=lambda v: [("自洽", "三部分")], kinds=("自洽",), rules="r",
              corpus=CORP, as_of=AS_OF)
        assert "S1 引文逐字可核（东莞证券：玻纤行业深度报告）" in j.prompts[0]


def test_rounds_markdown渲染循环的轮记录():
    from ir_agent import assume_review as AR
    view, res, rounds, _ = _run(_Writer("项: a", "改 S1: 项: b"),
                                Judge({"五力": "致命"}, {}, sentences={"五力": (1,)}))
    md = AR.rounds_markdown(rounds, title="战略分析审核", author="撰写者")
    assert "# 战略分析审核：各轮记录" in md and "## 第 2 轮" in md
    assert "改 S1: 项: b" in md and "项: a" in md
    assert "审核：驳回" in md and "审核：通过" in md
    assert "建议：改五力现有竞争强度" in md
    md2 = AR.rounds_markdown(view.rounds, title="t", author="撰写者")
    assert "## 第 2 轮" in md2


def test_ReviewStop带轮记录可渲染():
    from ir_agent import assume_review as AR
    with pytest.raises(Q.ReviewStop) as e:
        _run(_Writer("项: a"), lambda p: "乱写一通")
    md = AR.rounds_markdown(e.value.rounds, title="战略分析审核", author="撰写者")
    assert "审核：未完成" in md and "项: a" in md


class TestCitationForms:
    """转述、无出处的裸引文：能在资料里找到的数字，不得被判成找不到。"""
    DOCS = _C(_D("甲证券：白酒行业深度", "2025年规模以上白酒企业营业收入7803亿元。", "p1"))

    def test_转述行的数字在被引文章里_无致命(self):
        d = "行业规模: 营业收入 | 7803 | 亿元 | 2025FY | 转述：综合 甲证券《白酒行业深度》"
        assert _issues(d, corpus=self.DOCS) == []

    def test_裸引文逐字在资料里_无致命(self):
        assert _issues("行业规模: 7803 | 「营业收入7803亿元」", corpus=self.DOCS) == []

    def test_转述标题不存在_出处不存在(self):
        out = _issues("规模 | 转述：综合 甲证券《白酒行业深度研究》 7803", corpus=self.DOCS)
        assert [v.subject for v in out] == ["S1 出处"] and "出处不存在" in out[0].why

    def test_提示_没有任何引用(self):
        out = _issues("增长 ⟨15%⟩", corpus=self.DOCS)
        assert "本句没有外部出处" in out[0].why
        assert "引文缺" not in out[0].why and "改用占位符" not in out[0].why

    def test_提示_引文缺出处且逐字找不到(self):
        out = _issues("规模 | 「营业收入9999亿元」", corpus=self.DOCS)
        assert "引文缺出处编号，且逐字找不到" in out[0].why
        assert "本句没有外部出处" not in out[0].why

    def test_提示_只挂占位符(self):
        out = _issues("增长 ⟨15%⟩ [[g@2025FY]]", corpus=self.DOCS)
        assert "声明的数字要有出处，或改用占位符" in out[0].why
        assert "本句没有外部出处" not in out[0].why


# ---- 数字声明制（spec 2026-12-07-declared-numbers）----
def test_格力误判三例不再致命():
    d = "不确定性第1条成立。\n行业 1 级能效[[g@2025FY]]。\n共10家。"
    assert [v for v in _issues(d) if "数字核对" in v.subject] == []
    facts = Q.number_facts(d)
    for f in ("S2 未核数字：1", "S3 未核数字：10"):
        assert f in facts, (f, facts)
    assert not any(f.startswith("S1 ") for f in facts), facts      # 2026-12-18：「第1条」序数已豁免，不再列


def test_声明数字找不到_成为事实():
    from ir_agent.sources.external import Corpus, Document, Tier
    doc = Document(doc_id="ow_0e344a608a8b", url="https://x.com/a", title="空调行业竞争格局",
                   publisher="电器杂志", tier=Tier.MEDIA, published=date(2026, 5, 4),
                   retrieved=AS_OF, text="格力空调毛利率 7.9%，市占率保持行业第一")
    c = Corpus(as_of=AS_OF)
    c.docs.append(doc)
    out = _issues("毛利率 ⟨8.4%⟩，「市占率保持行业第一」〔D:0e344a〕", corpus=c)
    assert [(v.subject, v.level) for v in out] == [("S1 数字核对", "事实")]
    assert "8.4" in out[0].why
    assert _issues("毛利率 ⟨7.9%⟩，「市占率保持行业第一」〔D:0e344a〕", corpus=c) == []


def test_只挂占位符句里的标签数字成为事实_提示改写():
    out = _issues("增长 ⟨15%⟩ [[g@2025FY]]")
    assert [(v.subject, v.level) for v in out] == [("S1 数字核对", "事实")]
    assert "声明的数字要有出处，或改用占位符" in out[0].why


def test_旧稿无标签读回_不新增致命():
    old = "a: 增长 15% [[g@2025FY]]\nb: 规模 7803 亿元"
    assert _issues(old) == []
    assert Q.number_facts(old) == ["S1 未核数字：15", "S2 未核数字：7803"]


def test_number_facts_进审核者事实():
    seen = []

    class J(Judge):
        def __call__(self, prompt):
            seen.append(prompt)
            return super().__call__(prompt)

    _run(_Writer("项: 共 1 家 [[g@2025FY]]"), J(), ledger=_ledger())   # 2026-12-18：序数已豁免，例子换非序数
    assert "S1 未核数字：1" in seen[0]


# spec 2026-12-09 ②：算式里的账本占位符（ADBE-1209 宏观第 1 轮原句）

def _adbe_ledger():
    led = FactLedger()
    for k, v in (("revenue", "23769000000"), ("seg_rev.geo.US", "12529000000")):
        led.put(Fact(key=k, value=Decimal(v), unit="USD", period="2025FY",
                     as_of=date(2026, 1, 15), source_id="t", method=Method.REPORTED))
    return led


ADBE_S24 = ("传导: 汇率 | 美元走强 | 美元升值 → 非美元收入折算减少 | 价格 | 利空 | 中：非美国收入占比约 47.3%"
            "（算式：([[revenue@2025FY]] − [[seg_rev.geo.US@2025FY]]) ÷ [[revenue@2025FY]]），影响有限")


def test_算式写账本占位符_按账本值重算_不判致命():
    assert _issues(ADBE_S24, ledger=_adbe_ledger(), as_of=date(2026, 12, 9)) == []


def test_算式写账本占位符_结果写错_仍判致命():
    out = _issues(ADBE_S24.replace("47.3%", "57.3%"), ledger=_adbe_ledger(), as_of=date(2026, 12, 9))
    assert [v.subject for v in out] == ["S1 数字核对"] and "算式不等" in out[0].why


# ── 2026-12-13 审核分工重整 C 类：数字核对改为交审核者表态的事实 ─────────────────

def test_数字核对改为事实_1213():
    out = _issues("「产能增长 13.5%」——东莞证券《玻纤行业深度报告》")
    assert [(v.subject, v.level, v.sentences) for v in out] == [("S1 数字核对", "事实", (1,))]
    assert "13.5" in out[0].why


def test_出处不存在仍致命_1213():
    out = _issues("「某个不存在的说法 13.5%」——东莞证券《玻纤行业深度研究报告》")
    assert [(v.subject, v.level) for v in out] == [("S1 出处", "致命")]
