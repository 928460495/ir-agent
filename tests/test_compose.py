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
                           ("你是研究总监，检查", "depth"), ("你是首席分析师。研报正文已经定稿", "first")):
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
        return {"edit": "无需改动", "depth": json.dumps(NO_GAPS),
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
    assert m.calls == ["thesis"] + ["chapter"] * 6 + ["edit", "depth", "first"]
    assert C._h2(text) == [C.FIRST_PAGE] + [c["title"] for c in _thesis()["chapters"]]
    assert not analyst._violations(text, _cat())
    rec = (tmp_path / C.RECORD).read_text(encoding="utf-8")
    assert "站好的一边" in rec and "4 分" in rec


def test_有缺口的章才补写_首页在补写之后(tmp_path):
    gap = {**NO_GAPS, "gaps": [{"chapter": 2, "missing": "没讲清原因", "use": "drivers.md"}]}
    m = Model(depth=json.dumps(gap))
    text = _write(m, tmp_path)
    assert m.calls[-3:] == ["depth", "fill", "first"]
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
    assert m.calls == ["chapter", "edit", "depth", "first"]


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
