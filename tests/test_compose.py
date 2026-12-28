"""分章写研报（compose）：每一步的核对、只补没做完的、失败时怎么退。模型全部是假的。"""
from __future__ import annotations

import json
import re
import threading
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from ir_agent import analyst, citable, compose as C, full, materials, sentences as S
from ir_agent.analyst import AnalystRefused, FactCatalog
from ir_agent.attribution import Evidence
from ir_agent.clients.claude_cli import ClaudeCliError
from ir_agent.ledger import Fact, FactLedger, Method

AS_OF = date(2026, 12, 16)
REV, MARGIN, VALUE = "[[revenue@2025FY]]", "[[gross_margin@2025FY]]", "[[valuation.value_per_share@2025FY]]"
KINDS = ["industry", "business", "financials", "forecast", "valuation", "risks"]


def _cat():
    led = FactLedger()
    for k, v, u in (("revenue", "1234567890", "CNY"), ("gross_margin", "0.42", "ratio"),
                    ("valuation.value_per_share", "12.34", "CNY")):
        led.put(Fact(key=k, value=Decimal(v), unit=u, period="2025FY", as_of=date(2026, 3, 1), source_id="s1",
                     method=Method.REPORTED))
    return FactCatalog.from_ledger(led, period="2025FY", as_of=AS_OF)


def _thesis(**kw):
    t = {"view": f"公司的定价权被低估，关键看毛利率 {MARGIN}。",
         "reasons": [{"claim": f"理由{x}", "evidence": "证据"} for x in "甲乙丙"],
         "debates": [{"question": f"问题{x}", "bull": "好", "bear": "坏", "our_view": "站好的一边", "wrong_if": "提价后销量下滑"}
                     for x in "甲乙丙"],
         "versus_market": {"available": False, "text": "没有取到市场预期数据。"},
         "catalysts": [{"date": "2027-02-10", "event": "公布年报", "effect": "验证毛利率"}],
         "chapters": [{"kind": k, "title": f"{C.KINDS[k].name}这一章的判断是向好", "question": "为什么", "points": ["要点一", "要点二"]}
                      for k in KINDS]}
    return {**t, **kw}


SOURCES = "公司将于 2027 年 2 月 10 日公布年报。"
NO_GAPS = {"scores": dict.fromkeys(C.DIMS, 4), "reasons": dict.fromkeys(C.DIMS, "够"), "gaps": []}


class Model:
    """按提示词认出是哪一步，给合格的回答；`over[步骤]` 可以换成别的回答（函数或文字）。"""

    def __init__(self, **over):
        self.over, self.calls, self.prompts, self.lock = over, [], [], threading.Lock()
        self.total_cost_usd = 0.0

    @staticmethod
    def step(p):
        if "**要补的**" in p:
            return "fill"
        for head, name in (("你是首席分析师。研报动笔", "thesis"), ("你是分析师，负责", "chapter"), ("你是研报总编", "edit"),
                           ("你是研究总监，检查", "depth"), ("你是研报的最后一位校对", "clash"), ("你是首席分析师。研报正文已经定稿", "first")):
            if p.startswith(head):
                return name
        return "other"

    def __call__(self, p):
        k = self.step(p)
        with self.lock:
            self.calls.append(k)
            self.prompts.append((k, p))
        if k in self.over:
            got = self.over[k]
            got = got(p) if callable(got) else got
            if got is not None:
                return got
        if k == "thesis":
            return json.dumps(_thesis(), ensure_ascii=False)
        if k in ("chapter", "fill"):
            title = re.search(r"你写的这一章\*\*：第 \d 章「(.+)」", p).group(1)
            extra = f"补充了原因，毛利率为 {MARGIN}。" if k == "fill" else ""
            return f"## {title}\n\n收入为 {REV}，说明需求稳定。{extra}\n"
        return {"edit": "无需改动", "depth": json.dumps(NO_GAPS), "clash": '{"issues": []}',
                "first": f"## {C.FIRST_PAGE}\n\n收入为 {REV}，每股价值 {VALUE}。"}[k]

    def of(self, k):
        return [p for n, p in self.prompts if n == k]


def _write(m, tmp_path, notes=None, **kw):
    kw = {"context": SOURCES, "valuation": f"每股价值 {VALUE}", **kw}
    return C.write_report(_cat(), m, code="600519", period="2025FY", as_of=AS_OF, out=tmp_path, model="sonnet",
                          notes=notes, **kw)


# ── 开关 ──
def test_默认旧写法_写错报错(monkeypatch):
    monkeypatch.delenv(C.ENV, raising=False)
    assert C.flow() == C.SINGLE
    monkeypatch.setenv(C.ENV, "chapters")
    assert C.flow() == C.CHAPTERS
    monkeypatch.setenv(C.ENV, "章节")
    with pytest.raises(ValueError):
        C.flow()


# ── 整个流程 ──
def test_顺序与成稿(tmp_path):
    m = Model()
    text = _write(m, tmp_path)
    assert m.calls == ["thesis"] + ["chapter"] * 6 + ["depth", "edit", "first"]
    assert C._h2(text) == [C.FIRST_PAGE] + [c["title"] for c in _thesis()["chapters"]]
    assert not analyst._violations(text, _cat())
    rec = (tmp_path / C.RECORD).read_text(encoding="utf-8")
    assert "站好的一边" in rec and "4 分" in rec


def test_有缺口的章才补写_首页在补写之后(tmp_path):
    gap = {**NO_GAPS, "gaps": [{"chapter": 2, "missing": "没讲清原因", "use": "drivers.md"}]}
    m = Model(depth=json.dumps(gap))
    text = _write(m, tmp_path)
    assert m.calls[-4:] == ["depth", "fill", "edit", "first"]
    assert text.count("补充了原因") == 1 and "补充了原因" in m.of("first")[0]
    parts = C.split_chapters(text)
    assert "补充了原因" in parts[2]                      # parts[0] 是首页
    assert "没讲清原因" in m.of("fill")[0] and "drivers.md" in m.of("fill")[0]


def test_重跑不再调用模型_改了材料全部重做(tmp_path):
    a = _write(Model(), tmp_path)
    m, notes = Model(), []
    assert _write(m, tmp_path, notes) == a and m.calls == []
    assert any(n.startswith("分章写作：沿用") for n in notes)
    m = Model()
    _write(m, tmp_path, context=SOURCES + "新材料")
    assert m.calls[0] == "thesis" and m.calls.count("chapter") == 6


def test_额度用完_已写的章留着_重跑只补没写的(tmp_path):
    def quota(p):
        if "第 6 章「" in p.split("你写的这一章")[1]:
            raise ClaudeCliError("额度用完")
    with pytest.raises(ClaudeCliError):
        _write(Model(chapter=quota), tmp_path)
    m = Model()
    _write(m, tmp_path)
    assert m.calls == ["chapter", "depth", "edit", "first"]


# ── 失败怎么退 ──
def test_一章一直不合格就不出研报(tmp_path):
    bad = Model(chapter=lambda p: "## 随便\n\n收入 123 亿元。")
    with pytest.raises(AnalystRefused) as e:
        _write(bad, tmp_path)
    assert e.value.raw


@pytest.mark.parametrize("step", ["edit", "depth"])
def test_统稿与深度检查做不成_保留上一稿并说明(tmp_path, step):
    notes = []
    text = _write(Model(**{step: "看不懂的回答"}), tmp_path, notes)
    assert C.FIRST_PAGE in text and any("没有做成" in n and n.startswith("分章写作：") for n in notes)


def test_统稿时额度用完_中止而不是跳过(tmp_path):
    def quota(p):
        raise ClaudeCliError("额度用完")
    with pytest.raises(ClaudeCliError):
        _write(Model(edit=quota), tmp_path)


def test_退回时带上一稿和问题(tmp_path):
    first = {"n": 0}

    def once(p):
        first["n"] += 1
        return f"## {C.FIRST_PAGE}\n\n增速 35%，收入 {REV}。" if first["n"] == 1 else None
    m = Model(first=once)
    _write(m, tmp_path)
    assert len(m.of("first")) == 2 and "增速 35%" in m.of("first")[1] and "35%" in m.of("first")[1].split("必须改掉")[1]


# ── 论点 ──
def _check(t, sources=SOURCES):
    return C.check_thesis(json.dumps(t, ensure_ascii=False), _cat(), AS_OF, sources)


def test_合格的论点没有问题():
    t, bad = _check(_thesis())
    assert bad == [] and [c["kind"] for c in t["chapters"]] == KINDS


def test_预测估值风险的顺序由代码保证():
    t = _thesis()
    t["chapters"].reverse()
    got, bad = _check(t)
    assert bad == [] and [c["kind"] for c in got["chapters"]] == ["financials", "business", "industry", *C.TAIL]


@pytest.mark.parametrize("date_, word", [("2027-03-01", "找不到"), ("2026-02-10", "早于"), ("明年春天", "格式"),
                                         ("2027-13", "不存在")])
def test_日期要在材料里_还没过去(date_, word):
    t = _thesis(catalysts=[{"date": date_, "event": "事件", "effect": "影响"}])
    assert any(word in b for b in _check(t)[1])


def test_季度日期():
    t = _thesis(catalysts=[{"date": "2027年第一季度", "event": "新品上市", "effect": "影响"}])
    assert _check(t, "新品计划在 2027Q1 上市")[1] == []
    assert _check(t, "没有写时间")[1]


@pytest.mark.parametrize("title", ["行业分析", "财务分析", "估值", "风险提示", "收入增长 35% 超预期", ""])
def test_标题要有结论_不写数字(title):
    t = _thesis()
    t["chapters"][0]["title"] = title
    assert any("标题" in b for b in _check(t)[1])


def test_缺必写的章与裸数字():
    t = _thesis(view=f"毛利率 42% 被低估，收入 {REV}")
    t["chapters"] = [c for c in t["chapters"] if c["kind"] != "valuation"]
    bad = "；".join(_check(t)[1])
    assert "valuation" in bad and "42%" in bad


def test_不是JSON():
    assert C.check_thesis("好的", _cat(), AS_OF, "")[0] is None
    assert _check([])[1]


# ── 章节、统稿、首页 ──
def test_章节只能有自己的标题_不写内部说法():
    ok = f"## 判断\n\n收入 {REV}。"
    assert C.check_section(ok, "判断", _cat())[1] == []
    assert C.check_section(ok + "\n\n## 另一章\n", "判断", _cat())[1]
    assert any("内部说法" in b for b in C.check_section(ok + "门③批准的判断项。", "判断", _cat())[1])
    assert C.check_section(ok + "公司做分布式账本。", "判断", _cat())[1] == []


def test_补写不许丢原稿的事实():
    old = f"## 判断\n\n收入 {REV}，毛利率 {MARGIN}。"
    assert any("丢掉" in b for b in C.check_section(f"## 判断\n\n收入 {REV}。", "判断", _cat(), old=old)[1])


def _draft():
    return "## 甲\n\n" + "".join(f"第{c}句，收入 {REV}。" for c in "一二三四五六七八九十") + "\n"


def test_统稿只改点到的句子():
    d = _draft()
    new, bad = C.check_edits(f"改 S3: 改过的句子，收入 {REV}。\n删 S4", d, ["甲"], _cat())
    assert bad == []
    want = d.replace(f"第二句，收入 {REV}。", f"改过的句子，收入 {REV}。").replace(f"第三句，收入 {REV}。", "")
    assert new == want
    assert C.check_edits("无需改动。", d, ["甲"], _cat()) == (d, [])


@pytest.mark.parametrize("raw", ["删 S2\n删 S3\n删 S4", "删 S1", "改 S2: 收入 99 亿元。", "整体不错"])
def test_统稿不许多删_删标题_写裸数字(raw):
    assert C.check_edits(raw, _draft(), ["甲"], _cat())[1]


def test_首页不许有正文没有的数字():
    page = f"## {C.FIRST_PAGE}\n\n收入 {REV}，毛利率 {MARGIN}。"
    assert any("没有的数字" in b for b in C.check_first(page, _cat(), f"正文 {REV}")[1])
    assert C.check_first(page, _cat(), f"正文 {REV} {MARGIN}")[1] == []


def test_深度检查格式():
    assert C.check_depth(json.dumps(NO_GAPS), 6)[1] == []
    assert C.check_depth(json.dumps({**NO_GAPS, "scores": {"complete": 9}}), 6)[1]
    assert C.check_depth(json.dumps({**NO_GAPS, "gaps": [{"chapter": 7, "missing": "x"}]}), 6)[1]
    assert "篇幅长短不计分" in C._DEPTH


# ── 按章给材料 ──
def _pack(tmp_path):
    for n in ("macro_view", "strategy", "value_chain", "drivers", "brief", "assumptions", "stance_a", "sources"):
        (tmp_path / f"{n}.md").write_text(f"{n} 的内容\n\n### 文件里自己的小标题\n{n} 的第二段", encoding="utf-8")
    (tmp_path / "state.json").write_text(json.dumps({"pr": {"行业": "行业口径", "可比": "可比口径"}}), encoding="utf-8")
    return materials.build_pack(tmp_path, FactLedger(), AS_OF, stage="report")[0]


def test_材料包拆开再拼回去逐字相同(tmp_path):
    p = _pack(tmp_path)
    parts = C.split_pack(p)
    assert "".join(t for _, t in parts) == p
    names = [n for n, _ in parts if n]
    assert "strategy.md" in names and "阶段①·行业" in names and "文件里自己的小标题" not in names


def test_每章只拿自己用得到的材料(tmp_path):
    p = _pack(tmp_path)
    ind, val = C.pick(p, "industry"), C.pick(p, "valuation")
    assert "strategy 的第二段" in ind and "assumptions 的内容" not in ind and "可比口径" not in ind
    assert "assumptions 的第二段" in val and "可比口径" in val and "strategy 的内容" not in val
    for t in (ind, val):
        assert "brief 的内容" in t and materials.RULES_TEXT in t and "本章没有附上的材料" in t
    assert C.pick("只有简报", "industry") == "只有简报"


def test_要求里点到的材料文件名都认得(tmp_path):
    """材料包改了文件名，这里要跟着改，否则那一章会悄悄少拿一份。"""
    known = " ".join(r.name for r in materials.MANIFEST) + " " + " ".join(f"阶段①·{k}" for k in materials.PR_ORDER) \
        + " 阶段①·公司公告 阶段①·折现率输入 争议记录_"
    for k in C.KINDS.values():
        for f in k.files:
            assert f in known, f


# ── 接进估值这一步 ──
def _wire(monkeypatch, m):
    cat = _cat()
    monkeypatch.setattr(analyst, "write_body", lambda *a, **k: (f"旧写法 {REV}。", 1))
    monkeypatch.setattr(analyst.FactCatalog, "from_ledger", lambda *a, **k: cat)
    monkeypatch.setattr(full, "_catalog_periods", lambda r: ())
    monkeypatch.setattr(full, "_build_evidence", lambda r, code: Evidence())
    monkeypatch.setattr(full, "make_client", lambda model=None, **_: m)
    monkeypatch.setattr(materials, "build_pack", lambda *a, **k: (SOURCES, []))
    monkeypatch.setattr(full, "_debate_and_revise", lambda cat, body, *a, **k: (body, 0, "辩论", ""))


def _full(tmp_path):
    r = SimpleNamespace(ledger=FactLedger(), period="2025FY", as_of=AS_OF, corpus=None)
    notes: list[str] = []
    return full._write_full_report("600519", r, "简报", None, SimpleNamespace(summary=lambda: f"每股价值 {VALUE}"),
                                   out=tmp_path, ck_notes=notes), notes


def test_切换写法会重写_不拿另一种写法的稿子(monkeypatch, tmp_path):
    m = Model()
    _wire(monkeypatch, m)
    monkeypatch.setenv(C.ENV, C.CHAPTERS)
    (body, *_), _n = _full(tmp_path)
    assert body.startswith(f"## {C.FIRST_PAGE}") and (tmp_path / C.RECORD).exists()
    monkeypatch.setenv(C.ENV, C.SINGLE)
    (body, *_), notes = _full(tmp_path)
    assert body.startswith("旧写法") and any("不一致" in n for n in notes) and not (tmp_path / C.RECORD).exists()


def test_估值说明和附录给到辩论_定稿检查在最后(monkeypatch, tmp_path):
    m, seen = Model(), {}
    _wire(monkeypatch, m)

    def debate(cat, body, client, period, materials="", sources="", **k):
        seen.update(materials=materials, sources=sources)
        return body.replace("说明需求稳定", "说明需求平稳", 1), 1, "辩论", ""
    monkeypatch.setattr(full, "_debate_and_revise", debate)
    monkeypatch.setenv(C.ENV, C.CHAPTERS)
    r = SimpleNamespace(ledger=FactLedger(), period="2025FY", as_of=AS_OF, corpus=None)
    (body, *_) = full._write_full_report("600519", r, "简报", None, SimpleNamespace(summary=lambda: f"每股价值 {VALUE}"),
                                         out=tmp_path, ck_notes=[], appendix="与上一版比较：每股价值不同")
    assert "需求平稳" in body and m.calls[-1] == "clash"
    assert all("与上一版比较" in seen[k] and f"每股价值 {VALUE}" in seen[k] for k in seen)
    assert "又单独改过的句子" in m.of("clash")[0] and "与上一版比较" in m.of("clash")[0]
    monkeypatch.setenv(C.ENV, C.SINGLE)
    _full(tmp_path)
    assert "估值说明" not in seen["materials"] and not seen["sources"]           # 旧写法不变


def test_写到一半额度用完_说明没写成(monkeypatch, tmp_path):
    def quota(p):
        raise ClaudeCliError("额度用完")
    _wire(monkeypatch, Model(first=quota))
    monkeypatch.setenv(C.ENV, C.CHAPTERS)
    (body, _c, err, *_), _n = _full(tmp_path)
    assert body is None and "额度用完" in err and (tmp_path / C.STORE).exists()


# ── 按章挑事实 ──
def _big_cat():
    led = _cat().ledger
    for k, v, u, p in (("inventory", "5", "CNY", "2025FY"), ("seg_rev.product.酒", "6", "CNY", "2025FY"),
                       ("macro.cpi_yoy", "0.01", "ratio", "2025FY"), ("某个新加的.指标", "7", "x", "2025FY")):
        led.put(Fact(key=k, value=Decimal(v), unit=u, period=p, as_of=date(2026, 3, 1), source_id="s1", method=Method.REPORTED))
    for y in ("2016FY", "2017FY"):
        citable.cites(led).add(citable.Cite(key="cite.revenue", period=y, value=Decimal("987654"), unit="CNY", label="营业收入（历年）",
                                            kind=citable.Kind.DISCLOSED, entity="本公司", basis="合并", source="年报", source_id="s1",
                                            disclosed=date(2018, 3, 1)))
    return FactCatalog.from_ledger(led, period="2025FY", as_of=AS_OF)


def test_每章只看用得到的数值_其余仍能引用():
    cat = _big_cat()
    for kind in C.KINDS:
        text = C.facts_for(cat, kind)
        assert all(e.token in text for e in cat.entries), "每条事实的写法都要看得到"
        assert REV in text.split("**其余事实**")[0] and "某个新加的" in text.split("**其余事实**")[0]
    ind, fin = C.facts_for(cat, "industry"), C.facts_for(cat, "financials")
    assert "营业收入（历年）：[[cite.revenue@2016FY]]、[[cite.revenue@2017FY]]" in ind and "987654" not in ind
    assert "987654" in fin and "inventory" in fin.split("**其余事实**")[0]
    assert "inventory" in ind.split("**其余事实**")[1] and "macro.cpi_yoy" in ind.split("**其余事实**")[0]


def test_统稿和首页只看引用过的事实():
    text = C.facts_in(_big_cat(), f"收入 {REV}")
    assert REV in text and MARGIN not in text and "inventory" not in text


# ── 图表（真的 charts 模块由数据和图表组写，这里按约好的接口给一个假的）──
class _Charts:
    MARK = re.compile(r"\{\{图:([a-z_]+)(?:\|([^{}\n]*))?\}\}")
    ALL = [SimpleNamespace(id=i, title=t, question="问题", refs=r) for i, t, r in
           (("margins", "利润率", ("gross_margin@2025FY", "inventory@2025FY")), ("cash", "现金流", ("revenue@2025FY",)))]

    @classmethod
    def menu(cls, ledger, period, as_of):
        return cls.ALL

    @classmethod
    def check(cls, text, charts):
        got = [m.group(1) for m in cls.MARK.finditer(text)]
        return [f"没有图 {i}" for i in got if i not in {c.id for c in charts}] + ["重复"] * (len(got) != len(set(got)))


PIC = "{{图:margins|毛利率靠产品结构回升。原因在后面}}"


def _with_chart(**kw):
    t = _thesis()
    t["chapters"][2]["charts"] = ["margins"]

    def chapter(p):
        title = re.search(r"你写的这一章\*\*：第 \d 章「(.+)」", p).group(1)
        return f"## {title}\n\n收入为 {REV}。\n\n" + (f"{PIC}\n\n图说明了原因。\n" if "- margins：" in p.split("**格式**")[1] else "")
    return Model(thesis=json.dumps(t, ensure_ascii=False), chapter=chapter, **kw)


def test_选图_写进安排的那一章(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "_charts", lambda: _Charts)
    m = _with_chart()
    text = _write(m, tmp_path)
    assert text.count(PIC) == 1 and PIC in C.split_chapters(text)[3]
    assert "可以用的图表" in m.of("thesis")[0] and any("- margins：" in p and "[[inventory@2025FY]]" in p for p in m.of("chapter"))


def test_漏图或自己加图都退回(monkeypatch):
    monkeypatch.setattr(C, "_charts", lambda: _Charts)
    sec = f"## 判断\n\n收入 {REV}。"
    assert any("漏了" in b for b in C.check_section(sec, "判断", _cat(), charts=_Charts.ALL[:1])[1])
    assert C.check_section(f"{sec}\n\n{PIC}\n", "判断", _cat(), charts=_Charts.ALL[:1])[1] == []
    assert C.check_section(f"{sec}\n\n{PIC}\n", "判断", _cat())[1]
    page = f"## {C.FIRST_PAGE}\n\n收入 {REV}。\n\n{PIC}"
    assert C.check_first(page, _cat(), REV)[1]


@pytest.mark.parametrize("got, word", [(["roic"], "没有这些图"), (["margins", "margins"], "两章")])
def test_选图要在清单里_一张只给一章(got, word):
    t = _thesis()
    t["chapters"][0]["charts"], t["chapters"][1]["charts"] = got[:1], got[1:]
    bad = C.check_thesis(json.dumps(t, ensure_ascii=False), _cat(), AS_OF, SOURCES, ("margins",))[1]
    assert any(word in b for b in bad)


def test_没有图表模块时照常写_不许写标记(monkeypatch):
    monkeypatch.setattr(C, "_charts", lambda: None)
    assert C._chart_bad("正文", []) == [] and C._chart_bad(PIC, [])


def test_改稿不许动图表行():
    d = f"## 甲\n\n第一句。\n\n{PIC}\n\n第二句。\n"
    sents = S.split(d)
    k = next(i for i, s in enumerate(sents, 1) if s.text == PIC)
    n = set(range(1, len(sents) + 1))
    for raw in (f"改 S{k}: 换成文字", f"删 S{k}"):
        got = S.apply(d, S.parse_patches(raw)[0], named=n, allow_append=False)
        assert got.text == d and "图表" in got.rejected[0]
    got = S.apply(d, S.parse_patches(f"删 S{k - 1}\n增 S{k}后: 补一句\n改 S{k + 1}: 新的第二句")[0], named=n, allow_append=False)
    assert not got.rejected and PIC in got.text.splitlines() and "补一句。" in got.text


def test_真的图表模块_从选图到成稿(tmp_path):
    """选图、写进章节、换成一行文字、存数据，用真的 `charts` 走一遍（模型是假的）。"""
    from ir_agent import charts
    import test_charts as TC
    led, per, as_of = TC._full(), TC.PER, TC.AS_OF
    menu = charts.menu(led, per, as_of)
    cat = FactCatalog.from_ledger(led, period=per, as_of=as_of, extra_periods=("2026-12-24",), history=True)
    rev = f"[[revenue@{per}]]"
    t = json.loads(json.dumps(_thesis(), ensure_ascii=False).replace(MARGIN, rev))
    for i, c in enumerate(menu):
        t["chapters"][i % len(KINDS)].setdefault("charts", []).append(c.id)

    def chapter(p):
        title = re.search(r"你写的这一章\*\*：第 \d 章「(.+)」", p).group(1)
        ids = re.findall(r"^  - ([a-z_]+)：", p.split("**格式**")[1], re.M)
        return f"## {title}\n\n收入为 {rev}。\n\n" + "".join(f"{{{{图:{i}|{i[0]}类的变化来自经营}}}}\n\n" for i in ids)
    m = Model(thesis=json.dumps(t, ensure_ascii=False), chapter=chapter,
              first=f"## {C.FIRST_PAGE}\n\n**公司值得关注。**\n\n收入为 {rev}。")
    text = C.write_report(cat, m, code="600519", period=per, as_of=as_of, context=SOURCES, valuation=f"收入 {rev}", out=tmp_path)
    assert [x.group(1) for x in charts.MARK.finditer(text)] and charts.check(text, menu) == []
    assert {x.group(1) for x in charts.MARK.finditer(text)} == {c.id for c in menu}
    body, notes = charts.place(tmp_path, text, led, per, as_of)
    assert not notes and "{{" not in body and body.count("见图表数据") == len(menu)


# ── 前后矛盾检查（2026-12-28 可口可乐对比试跑：区域一章前面说拉美转化率更高，章末说不如北美）──
HIGH, LOW = "拉美的利润转化率高于北美。", "新兴分部利润转化不如北美。"
TWO = f"## 甲\n\n收入为 {REV}。{HIGH}\n\n## 乙\n\n| 地区 | 判断 |\n| --- | --- |\n| 北美 | 稳 |\n\n{LOW}\n"


def _at(body, text):
    return next(i for i, x in enumerate(S.split(body), 1) if text in x.text)


def _clash(body=TWO, **kw):
    a, b = _at(body, HIGH), _at(body, LOW)
    return {"type": C.CLASH, "quotes": [{"s": a, "quote": HIGH}, {"s": b, "quote": LOW}], "why": "拉美属于新兴分部，分部表支持前一句",
            "fix": [{"s": b, "new": "新兴分部里拉美的利润转化好于北美，亚太不如北美。"}], **kw}


def _clash_check(*issues, body=TWO, **kw):
    return C.check_clash(json.dumps({"issues": list(issues)}, ensure_ascii=False), body, ["甲", "乙"], _cat(), **kw)


def test_矛盾_引出两边原句才改_只改有问题的那句():
    (text, kept), bad = _clash_check(_clash())
    assert not bad and HIGH in text and LOW not in text and "亚太不如北美" in text
    assert kept[0]["fix"][0]["old"] == LOW and len(S.split(text)) == len(S.split(TWO))


@pytest.mark.parametrize("change, word", [
    ({"quotes": [{"s": 2, "quote": "拉美的利润转化率远高于北美"}, {"s": 7, "quote": LOW}]}, "没有所引的原话"),
    ({"quotes": [{"s": 7, "quote": LOW}]}, "两句"),
    ({"fix": [{"s": 1, "new": "## 丙"}]}, "只能改引到的句子"),
    ({"fix": [{"s": 7, "new": "利润转化率为 35%。"}]}, "数字"),
    ({"fix": []}, "fix"), ({"why": ""}, "why"), ({"type": "重复"}, "type")])
def test_矛盾_核对不过就退回_最后一次只收合格的(change, word):
    a, b = _at(TWO, HIGH), _at(TWO, LOW)
    move = {2: a, 7: b}
    change = {k: [{**q, "s": move.get(q["s"], q["s"])} for q in v] if isinstance(v, list) else v for k, v in change.items()}
    got, bad = _clash_check(_clash(**change))
    assert any(word in x for x in bad) and got[0] == TWO
    got, bad = _clash_check(_clash(**change), lenient=True)
    assert not bad and got == (TWO, [])


def test_矛盾_一条不合格不连累另一条():
    wrong = _clash(quotes=[{"s": 1, "quote": "稿子里没有的话"}, {"s": 2, "quote": "也没有这句话"}])
    (text, kept), bad = _clash_check(wrong, _clash(), lenient=True)
    assert len(kept) == 1 and LOW not in text and not bad


def test_与模型不符_引一处就够():
    x = _clash(type=C.OFF_MODEL, quotes=[{"s": _at(TWO, LOW), "quote": LOW}])
    assert _clash_check(x)[1] == []


def _finish(m, body, tmp_path, draft="", notes=None, **kw):
    return C.finish(_cat(), m, body, draft=draft or body, context=SOURCES, period="2025FY", as_of=AS_OF, out=tmp_path, model="sonnet",
                    notes=notes, **kw)


def test_定稿检查_标出改过的句子_写进记录_重跑不再调用(tmp_path):
    a, b = _at(TWO, HIGH), _at(TWO, LOW)
    draft = TWO.replace(LOW, "新兴分部的利润转化和北美相当。")
    m, notes = Model(clash=json.dumps({"issues": [_clash()]}, ensure_ascii=False)), []
    (tmp_path / C.RECORD).write_text("# 写作记录\n\n前面的内容\n", encoding="utf-8")
    text = _finish(m, TWO, tmp_path, draft, notes)
    assert LOW not in text and "亚太不如北美" in text and not notes
    p = m.of("clash")[0]
    assert re.search(rf"又单独改过的句子.*：S{b}\n", p) and f"S{a}、" not in p.split("又单独改过")[1].split("\n")[0]
    rec = (tmp_path / C.RECORD).read_text(encoding="utf-8")
    assert "前面的内容" in rec and f"改前：{LOW}" in rec
    again = Model()
    assert _finish(again, TWO, tmp_path, draft) == text and again.calls == []
    assert (tmp_path / C.RECORD).read_text(encoding="utf-8").count("定稿检查") == 1


@pytest.mark.parametrize("answer", ["看不懂的回答", ClaudeCliError("额度用完")])
def test_定稿检查做不成_保留原文并说明(tmp_path, answer):
    def clash(p):
        if isinstance(answer, Exception):
            raise answer
        return answer
    notes = []
    assert _finish(Model(clash=clash), TWO, tmp_path, notes=notes) == TWO and "没有做成" in notes[0]
    assert "没有做成" in (tmp_path / C.RECORD).read_text(encoding="utf-8")


LEAK = "终审指出首年箱量取值偏高，差额更可能来自浓缩液出货领先，本版未调整。"
WITH_LEAK = TWO + f"\n{LEAK}\n"


@pytest.mark.parametrize("said, hit", [
    (LEAK, True), ("中性值也低于多空辩论得出的平衡点。", True), ("因子采集阶段没有拿到按商品加权的成本涨幅。", True), ("出表的影响没有采集到。", True),
    ("终审判决支持公司的专利主张。", False), ("总统候选人的辩论影响了市场情绪。", False), ("上一版每股价值与本版不同，逐项差异见附录。", False)])
def test_工作过程的说法认得出_正常的话不误伤(said, hit):
    assert bool(C._internal(said)) is hit


def test_工作过程_定稿时必须改掉_没改就退回(tmp_path):
    k = _at(WITH_LEAK, LEAK)
    fix = {"type": C.INNER, "quotes": [{"s": k, "quote": LEAK}], "why": "读者不知道终审", "fix": [{"s": k, "new": "首年箱量取值可能偏高，差额更可能来自浓缩液出货领先。"}]}
    assert any(f"S{k}" in b and "没有改" in b for b in _clash_check(body=WITH_LEAK)[1])
    (text, kept), bad = _clash_check(fix, body=WITH_LEAK)
    assert not bad and "终审" not in text and kept[0]["type"] == C.INNER
    notes = []
    assert _finish(Model(), WITH_LEAK, tmp_path, notes=notes) == WITH_LEAK and any("终审" in n for n in notes)      # 改不成也要说


def test_工作过程_写章时提醒改掉_最后一次先收下(tmp_path):
    def chapter(p):
        title = re.search(r"你写的这一章\*\*：第 \d 章「(.+)」", p).group(1)
        return f"## {title}\n\n收入为 {REV}。" + (LEAK if "第 1 章「" in p.split("你写的这一章")[1] else "") + "\n"
    m = Model(chapter=chapter)
    assert LEAK in _write(m, tmp_path) and m.calls.count("chapter") == 5 + C.ATTEMPTS


def test_带人工裁决标记的句子不能改():
    marked = TWO.replace(LOW, LOW + "【待人工裁决：争议记录_研报终审.md#d1】")
    assert any("待人工裁决" in b for b in _clash_check(_clash(), body=marked)[1])


def test_长稿要逐个对象对过():
    body = TWO + "\n" + "\n\n".join(f"第{x}段说明需求。" for x in range(60)) + "\n"
    assert any("topics" in b for b in _clash_check(body=body)[1])
    raw = json.dumps({"topics": [{"name": str(x), "s": [x, x + 1]} for x in range(1, 7)], "issues": []})
    assert C.check_clash(raw, body, ["甲", "乙"], _cat())[1] == []


def test_线索_同一对象_两组中位数():
    body = ("## 甲\n\n毛利率高于 [[gross_margin.peer_median@2025FY]]。综合区间取现金流折现的两端。\n\n"
            "## 综合区间：上沿取同业最宽端点\n\n缓冲很厚，中位数只有 [[industry.gross_margin_median@2025FY]]。\n")
    got = C._clash_hints(body, topics=("综合区间", "箱量"))
    assert "都讲到「综合区间」：S3、S4" in got and "同业中位数 S2；行业中位数 S5" in got and "箱量" not in got


# ── 统稿去重 ──
def test_重复的话按字面找出来给总编():
    x = "公司税率的一次性下降会在第四季度回吐，因此全年税率不会这么低"
    body = "".join(f"## 第{c}章\n\n{t}。\n\n" for c, t in
                   zip("甲乙丙丁", (x, "需求稳定，渠道库存处在正常的水平", "需要提醒，" + x, "这项一次性下降会在第四季度回吐掉")))
    pairs, phrases = C.repeats(body)
    assert pairs[0] == (_at(body, x), _at(body, "需要提醒")) and any("第四季度回吐" in p and len(ks) == 3 for p, ks in phrases)
    assert "可能重复" in C._repeats_md(body) and C._repeats_md("## 甲\n\n只有一句话，没有重复。\n") == ""


SAME = "".join(f"## 第{c}章\n\n{t}\n\n" for c, t in zip("甲乙丙丁戊", (
    "出货时点的影响第四季度要回吐。", "出货快于箱量，会回吐。", "回吐之后增速会放慢。", "季度读数不宜外推，因为有回吐。", "利润率若回吐，回报率没有支点。")))


def _edits(raw, **kw):
    return C.check_edits(raw, SAME, [f"第{c}章" for c in "甲乙丙丁戊"], _cat(), **kw)[1]


def test_重复的判断_列全并改到底():
    good = ("重复「回吐」：留 S2；改 S4、S8；另有所指 S10\n改 S4: 出货快于箱量，季度读数偏高。\n改 S8: 季度读数不宜外推。\n")
    assert [b for b in _edits(good) if "回吐" in b] == ["重复「回吐」：S6 也有这个词，要列进留、改或另有所指"]
    full_list = good.replace("改 S4、S8", "改 S4、S6、S8")
    assert any("说要改 S6" in b for b in _edits(full_list))
    assert not [b for b in _edits(full_list + "删 S6\n", lenient=True) if "回吐" in b]
    ok = full_list + "改 S6: 明年增速会放慢。\n"
    assert not [b for b in _edits(ok) if "回吐" in b]
    assert any("最多留" in b for b in _edits("重复「回吐」：留 S2、S4、S6、S8、S10\n改 S2: 出货时点的影响第四季度会回吐。\n"))
    assert not [b for b in _edits(good, lenient=True) if "重复" in b]              # 最后一次收下已改的


def test_没有重复也没有改动():
    d = _draft()
    for raw in ("重复：无\n无需改动", "重复：无"):
        assert C.check_edits(raw, d, ["甲"], _cat()) == (d, [])


def test_重复线索进统稿提示词(tmp_path):
    m = Model(chapter=lambda p: "## " + re.search(r"你写的这一章\*\*：第 \d 章「(.+)」", p).group(1) + f"\n\n需求稳定，渠道库存处在正常的水平，收入为 {REV}。\n")
    _write(m, tmp_path)
    assert "说法很像" in m.of("edit")[0]


# ── 模型里的因子 ──
def test_因子清单给定论点_预测和估值_不给行业(tmp_path):
    m = Model()
    _write(m, tmp_path, drivers="**不影响毛利率**：浓缩液占比")
    got = {re.search(r"第 \d 章「(.+?)」", p.split("你写的这一章")[1]).group(1)[:2]: "浓缩液占比" in p for p in m.of("chapter")}
    assert got["盈利"] and got["估值"] and not got["行业"]
    assert all("浓缩液占比" in m.of(k)[0] for k in ("thesis", "depth", "first"))


# ── 可口可乐那份稿子里的真句子（2026-12-28，自己的研报）──
KO = """## 投资要点

一致预期每股收益从 [[consensus.eps@2026FY]] 平滑升至 [[consensus.eps@2030FY]]，远期覆盖的券商很少。

## 甲

北美的利润率并非最高，拉美、亚太等增长分部的利润转化率不低，打折主要来自北美。

- **利润：** 北美仍是利润主体，新兴分部拉动增速，但利润转化不如北美。

市场一致预期每股收益从下一年的 [[consensus.eps@2027FY]] 逐年升至第五年的 [[consensus.eps@2030FY]]，路径平滑。

## 乙

- **权益法持股**：按上市部分的市值计入，上市部分的账面没有披露，非上市部分未加。非上市股权按年末账面计入。

一致预期每股收益从 [[consensus.eps@2026FY]] 逐年升至 [[consensus.eps@2030FY]]，路径平滑。
"""


def _ko_cat():
    led = FactLedger()
    for y, v in (("2026FY", "3.34"), ("2027FY", "3.52"), ("2030FY", "4.25")):
        led.put(Fact(key="consensus.eps", value=Decimal(v), unit="美元", period=y, as_of=date(2026, 3, 1), source_id="s1", method=Method.REPORTED))
    return FactCatalog.from_ledger(led, period="2026FY", as_of=AS_OF)


def _q(text):
    return {"s": _at(KO, text), "quote": text}


@pytest.mark.parametrize("a, b, new", [
    ("一致预期每股收益从 [[consensus.eps@2026FY]] 平滑升至", "从下一年的 [[consensus.eps@2027FY]] 逐年升至",
     "市场一致预期每股收益从今年的 [[consensus.eps@2026FY]] 逐年升至第五年的 [[consensus.eps@2030FY]]，路径平滑。"),
    ("非上市部分未加", "非上市股权按年末账面计入", "另有一项非上市股权投资，不在权益法持股里，按年末账面计入。"),
    ("拉美、亚太等增长分部的利润转化率不低", "新兴分部拉动增速，但利润转化不如北美",
     "- **利润：** 北美仍是利润主体，拉美、亚太的利润转化不低于北美，装瓶投资的利润很薄。")])
def test_可口可乐稿子里的三处矛盾都能收下并改对(a, b, new):
    issue = {"type": C.CLASH, "quotes": [_q(a), _q(b)], "why": "两处不能同时成立", "fix": [{"s": _at(KO, b), "new": new}]}
    (text, kept), bad = C.check_clash(json.dumps({"issues": [issue]}, ensure_ascii=False), KO, [C.FIRST_PAGE, "甲", "乙"], _ko_cat())
    assert not bad and len(kept) == 1 and b not in text and new in text and a in text


def test_同一组数写了两个起点_代码先提线索():
    got = C._clash_hints(KO)
    a, b = _at(KO, "从下一年的"), [i for i, x in enumerate(S.split(KO), 1) if "路径平滑" in x.text][-1]
    assert f"S{a} 和 S{b}" in got and "consensus.eps" in got
    assert "同一组数的起点" in C._CLASH and "没有计入" in C._CLASH


# ── 假设取值表 ──
def _plan(led):
    from ir_agent import plan_table as P
    rows = []
    for name, label, vals in (("箱量", "单位箱量", ("0.005", "0.02", "0.03")), ("费用率", "费用率", ("0.31", "0.31", "0.31"))):
        rows.append(P.Row(name, label, {"2027FY": {c: citable.Cite(
            key=f"cite.asm.{c}.{name}", period="2027FY", value=Decimal(v), unit="ratio", label=label, kind=citable.Kind.FORECAST, entity="本公司",
            basis="假设", source="估值模型的假设", source_id="assumptions", disclosed=AS_OF) for c, v in zip(("bear", "base", "bull"), vals)}}))
    plan = P.Plan(rows=rows, periods=["2027FY"], narrowed=True)
    citable.cites(led).rebuild(P.PREFIX, plan.cites)
    return plan


def test_取值表由代码放进预测一章_补写不丢_各步改不动(tmp_path):
    from ir_agent import plan_table as P
    cat = _cat()
    plan = _plan(cat.ledger)
    cat.assumed = P.prompt(plan)

    def chapter(p):
        title = re.search(r"你写的这一章\*\*：第 \d 章「(.+)」", p).group(1)
        return f"## {title}\n\n收入为 {REV}。\n" + (f"\n{P.MARK}\n\n箱量取 [[cite.asm.base.箱量@2027FY]]。\n" if P.MARK in p.split("**可用事实**")[0] else "")
    n = 1 + [c["kind"] for c in _thesis()["chapters"]].index("forecast")
    m = Model(chapter=chapter, fill=chapter, depth=json.dumps({**NO_GAPS, "gaps": [{"chapter": n, "missing": "理由不够", "use": ""}]}))
    text = C.write_report(cat, m, code="600519", period="2025FY", as_of=AS_OF, context=SOURCES, valuation=f"每股价值 {VALUE}", out=tmp_path, plan=plan)
    table = P.markdown(plan)
    assert text.count(table) == 1 and table in C.split_chapters(text)[n] and P.MARK not in text
    assert not analyst._violations(text, cat)
    assert P.MARK in m.of("fill")[0] and table not in m.of("fill")[0].split("**原稿**")[1]
    assert "| 单位箱量 | 悲观 | 0.50% |" in m.of("thesis")[0]
    seen = {re.search(r"第 \d 章「(.+?)」", p.split("你写的这一章")[1]).group(1)[:2]: "悲观 | 0.50% |" in p for p in m.of("chapter")}
    assert seen["盈利"] and seen["估值"] and not seen["行业"]
    k = _at(text, "[[cite.asm.bear.箱量@2027FY]]")
    every = set(range(1, len(S.split(text)) + 1))
    for raw in (f"改 S{k}: | 单位箱量 | 高 |", f"删 S{k}"):
        assert "假设取值" in S.apply(text, S.parse_patches(raw)[0], named=every, allow_append=False).rejected[0]


def test_预测一章漏了取值表就退回_别的章不许放():
    from ir_agent import plan_table as P
    sec = f"## 判断\n\n收入 {REV}。"
    assert any("取值" in b for b in C.check_section(sec, "判断", _cat(), table=True)[1])
    assert C.check_section(f"{sec}\n\n{P.MARK}\n", "判断", _cat(), table=True)[1] == []
    assert C.check_section(f"{sec}\n\n{P.MARK}\n", "判断", _cat())[1]


def test_来源附录不逐个列假设取值():
    from ir_agent.audit import audit
    cat = _cat()
    _plan(cat.ledger)
    got = audit(f"收入 {REV}，箱量 [[cite.asm.base.箱量@2027FY]]。", cat.ledger, SimpleNamespace(load=lambda sid: None if sid == "s1" else 1 / 0), as_of=AS_OF).with_sources()
    assert "箱量 2.00%" in got and "cite.asm" not in got and "估值模型" in got and "revenue@2025FY" in got
