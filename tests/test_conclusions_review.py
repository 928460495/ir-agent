"""因子联网结论的审核者与统一循环（Task 12，spec 5.6、5.5 U9）。

撰写者、审核者、抓取全部脚本化，不联网、不调模型。
"""
from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from judge_stub import Judge, items  # noqa: E402

from ir_agent import gaps as G  # noqa: E402
from ir_agent.drivers import Decomposition, Factor, Op  # noqa: E402
from ir_agent.ledger import FactLedger  # noqa: E402
from ir_agent.sources import conclusions as C  # noqa: E402
from ir_agent.sources import conclusions_review as CR  # noqa: E402
from ir_agent.sources.external import Corpus  # noqa: E402
from ir_agent.sources.openweb import Fetched, FetchFailed  # noqa: E402

AS_OF = date(2026, 10, 13)
A1 = "https://www.stats.gov.cn/a"
A2 = "https://www.stats.gov.cn/b"
PAGES = {A1: "名义产能约120万吨。", A2: "同比增长35%。"}
ART1 = f"文章: 1 | {A1} | 国家统计局 | 2026-07-01"
ART2 = f"文章: 2 | {A2} | 国家统计局 | 2026-07-02"
BAD = "结论: capacity | 名义产能约120万吨，同比增长⟨35%⟩ | 依据 1"      # 35% 不在文章 1 里
GOOD = "结论: capacity | 名义产能约120万吨 | 依据 1"
MARK = "【待人工裁决：争议记录_因子联网结论.md#"


def _num_fatal():
    """审核者对代码事实 `[数字] S2` 判致命（2026-12-13 C 类：数字核对是事实，致命由审核者下）。"""
    return Judge({"数字": "致命"}, sentences={"数字": (2,)})


class Writer:
    """脚本化撰写者：第 n 次调用给第 n 份回答（用完沿用最后一份）。"""

    def __init__(self, *replies):
        self.replies, self.prompts = list(replies), []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        return self.replies[min(len(self.prompts), len(self.replies)) - 1]


@pytest.fixture
def fetched(monkeypatch):
    calls: list[str] = []

    def f(url, **k):
        calls.append(url)
        if url not in PAGES:
            raise FetchFailed("404")
        return Fetched(final_url=url, text=PAGES[url], meta_published=None)
    monkeypatch.setattr(C, "fetch", f)
    return calls


def _factor():
    return Factor(key="capacity", label="名义产能", unit="变化率", source_hint="")


def _web(writer, judge, **k):
    return G._from_web(writer, _factor(), Corpus(as_of=AS_OF), "电子/元件", AS_OF,
                       None, judge=judge, **k)


def test_结论数字在引用文章里找不到_代码事实_审核者判致命退回(fetched):
    writer = Writer(f"{ART1}\n{BAD}\n", "改 S2: " + GOOD)
    fd = _web(writer, _num_fatal())
    first = fd.loop.rounds[0]
    facts = [v for v in first.code if v.level == "事实"]
    assert facts and facts[0].origin == "code" and facts[0].kind == "代码"
    assert "35" in facts[0].why and facts[0].sentences == (2,)
    assert len(writer.prompts) == 2, "审核者对事实判致命必须退回撰写者，而不是只在结论上标 ⚠"
    assert fd.status == "外部来源" and not fd.disputes
    assert [c.claim for c in fd.findings] == ["名义产能约120万吨"]
    assert not fd.findings[0].missing_numbers()


def test_第二轮撰写者可补文章_需审核者写句新增(fetched):
    """补文章 = `增 末尾`，只有审核者写了「句：新增」才收；已打开的文章不重复抓取。"""
    needs = ("[转述] capacity·结论1：致命　理由：依据单薄　句：S2　建议：补一篇文章并改引\n"
             "补充：致命　缺第二篇来源　句：新增　建议：补一行文章")
    ok = ("增 末尾: " + ART2 + "\n"
          "改 S2: 结论: capacity | 名义产能约120万吨，同比增长⟨35%⟩ | 依据 1,2")

    def judge(prompt):
        judge.n += 1
        if judge.n == 1:
            return "\n".join(f"[{k}] {s}：通过" if k != "转述" else needs.split("\n")[0]
                             for k, s in items(prompt)) + "\n" + needs.split("\n")[1]
        return "\n".join(f"[{k}] {s}：通过" for k, s in items(prompt))
    judge.n = 0
    writer = Writer(f"{ART1}\n{BAD}\n", ok)
    fd = _web(writer, judge)
    c = fd.findings[0]
    assert [a.no for a in c.articles] == ["1", "2"] and not fd.disputes
    assert not c.missing_numbers()
    assert fetched.count(A1) == 1, "第二轮重读时不得重新抓取已打开的文章"


def test_第二轮未获新增许可时增末尾被拒(fetched):
    judge = Judge({("转述", "capacity·结论1"): "致命"}, sentences={"转述": (2,)})
    writer = Writer(f"{ART1}\n{GOOD}\n",
                    "增 末尾: " + ART2 + "\n改 S2: 结论: capacity | 名义产能约120万吨，同比增长⟨35%⟩ | 依据 1,2")
    fd = _web(writer, judge)
    rejected = [x for r in fd.loop.rounds for x in r.rejected]
    assert any("新增" in x for x in rejected)


def test_三轮仍致命_结论保留并带标记_写争议记录(fetched, tmp_path):
    from ir_agent import full
    writer = Writer(f"{ART1}\n{BAD}\n", "改 S2: " + BAD)       # 撰写者始终不改
    fd = _web(writer, _num_fatal())
    assert fd.status == "外部来源", "争议结论保留，不停下"
    assert fd.disputes and fd.loop.escalated
    claim = fd.findings[0].claim
    assert claim.startswith("名义产能约120万吨，同比增长⟨35%⟩") and MARK in claim
    anchor = fd.disputes[0].anchor
    assert MARK + anchor + "】" in claim
    assert fd.findings[0].missing_numbers() == ["35"]      # 标记里的数字不进核对
    full._write_factor_records(tmp_path, {"capacity": fd})
    rec = (tmp_path / "争议记录_因子联网结论.md").read_text(encoding="utf-8")
    assert f"#{anchor}" in rec and "35%" in rec
    dumped = json.loads((tmp_path / "factor_conclusions_loop.json").read_text(encoding="utf-8"))
    assert dumped["capacity"]["escalated"] is True


def test_规则不含隔离墙行():
    assert "隔离墙" not in CR.RULES
    assert "督导分析师" in CR.RULES and "因子联网结论" in CR.RULES
    for kind in CR.KINDS:
        assert f"- {kind}：" in CR.RULES
    assert CR.KINDS == ("转述", "算式", "时效", "分级", "相关")


def test_清单每条结论一项_有算式加算式项(fetched):
    got = C.read(f"{ART1}\n结论: capacity | 增长 25%（算式：15 ÷ 12 − 1） | 依据 1\n{GOOD}\n", AS_OF)
    assert CR.checklist(got) == [("转述", "capacity·结论1"), ("算式", "capacity·结论1"),
                                 ("转述", "capacity·结论2")]


def test_门二_有标记拒绝签名(tmp_path):
    from ir_agent import full
    (tmp_path / full.BRIEF).write_text("简报", encoding="utf-8")
    (tmp_path / full.STANCE_B).write_text("{}", encoding="utf-8")
    marker = MARK + "capacity结论1数字核对】"
    (tmp_path / full.FACTORS_JSON).write_text(json.dumps({"schema": 2, "factors": {"capacity": {
        "status": "外部来源", "conclusions": [{"claim": "产能 120万吨" + marker, "articles": []}]}}},
        ensure_ascii=False), encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        full.run_assume("600183", None, AS_OF, tmp_path, "xhl")
    msg = str(e.value)
    assert "仍有待人工裁决的因子结论，改 factors.json 后再签名：" in msg and marker in msg
    # 人改写或删掉标记 = 已裁决
    (tmp_path / full.FACTORS_JSON).write_text(json.dumps({"schema": 2, "factors": {"capacity": {
        "status": "外部来源", "conclusions": [{"claim": "产能 120万吨", "articles": []}]}}},
        ensure_ascii=False), encoding="utf-8")
    assert full._unresolved_factor_marks(tmp_path) == []


def test_没有传审核者时用撰写者的client审核_不存在不审核的生产路径(fetched):
    seen: list[str] = []

    def client(prompt):                             # 同一个 client 既撰写又审核
        seen.append(prompt)
        if "必须逐条作答的条目" in prompt:
            return "\n".join(f"[{k}] {s}：通过" for k, s in items(prompt))
        return f"{ART1}\n{GOOD}\n"
    fd = _web(client, None)
    assert fd.status == "外部来源"
    assert len(seen) == 2 and "必须逐条作答的条目" in seen[1]


def test_结论带标记时汇总提示不得作为依据(fetched):
    writer = Writer(f"{ART1}\n{BAD}\n", "改 S2: " + BAD)
    fd = _web(writer, _num_fatal())
    assert "尚未定论，不得作为依据" in G.summary({"capacity": fd})


def test_结论引的文章晚于研究时点_作废是代码致命_撰写者改引后通过(fetched):
    late = f"文章: 2 | {A2} | 国家统计局 | 2026-12-01"
    writer = Writer(f"{ART1}\n{late}\n结论: capacity | 名义产能约120万吨 | 依据 2\n",
                    "改 S3: 结论: capacity | 名义产能约120万吨 | 依据 1")
    fd = _web(writer, Judge())
    fatal = [v for v in fd.loop.rounds[0].code if v.level == "致命"]
    assert fatal and "晚于" in fatal[0].why and fatal[0].sentences == (3,)
    assert fd.status == "外部来源" and not fd.disputes
    assert [a.no for a in fd.findings[0].articles] == ["1"]


def test_带标记的结论落盘往返_标记保留_标记里的数字不进核对(fetched):
    writer = Writer(f"{ART1}\n{BAD}\n", "改 S2: " + BAD)
    fd = _web(writer, _num_fatal())
    back, _ = G.from_json(json.loads(json.dumps(G.to_json({"capacity": fd}))),
                          [Decomposition(target="r", op=Op.MULTIPLY, factors=[_factor()])])
    c = back["capacity"].findings[0]
    assert c.disputed() and MARK in c.claim
    assert c.missing_numbers() == ["35"]


# ───────── Fix round 1 ─────────

def _fac(key):
    return Factor(key=key, label=key, unit="变化率", source_hint="")


def _web_k(writer, judge, key="capacity", **k):
    return G._from_web(writer, _fac(key), Corpus(as_of=AS_OF), "电子/元件", AS_OF,
                       None, judge=judge, **k)


def _fake_escalate(monkeypatch, disputes, record, draft=None):
    from ir_agent import escalation as E
    from ir_agent import review_loop as RL

    def esc(judge, judge2, stage, rounds, d, fatal):
        return (d if draft is None else draft), E.Disputes(disputes, record)
    monkeypatch.setattr(RL, "_escalate", esc)


class TestFix1幸存结论里的作废出处:
    def test_出处晚于研究时点_代码致命(self, fetched):
        late = f"文章: 2 | {A2} | 国家统计局 | 2026-12-01"
        w = Writer(f"{ART1}\n{late}\n结论: capacity | 名义产能约120万吨 | 依据 1,2\n",
                   "改 S3: 结论: capacity | 名义产能约120万吨 | 依据 1")
        fd = _web(w, Judge())
        fatal = [v for v in fd.loop.rounds[0].code if v.level == "致命"]
        assert fatal and "出处晚于研究时点" in fatal[0].why and fatal[0].sentences == (3,)
        assert len(w.prompts) == 2 and not fd.disputes

    def test_出处未列出_代码致命(self, fetched):
        w = Writer(f"{ART1}\n结论: capacity | 名义产能约120万吨 | 依据 1,9\n",
                   "改 S2: 结论: capacity | 名义产能约120万吨 | 依据 1")
        fd = _web(w, Judge())
        fatal = [v for v in fd.loop.rounds[0].code if v.level == "致命"]
        assert fatal and "出处不存在" in fatal[0].why and fatal[0].sentences == (2,)

    def test_出处都有效_没有代码致命(self, fetched):
        w = Writer(f"{ART1}\n{ART2}\n结论: capacity | 名义产能约120万吨，同比增长⟨35%⟩ | 依据 1,2\n")
        fd = _web(w, Judge())
        assert not [v for v in fd.loop.rounds[0].code if v.level == "致命"]
        assert len(w.prompts) == 1


def test_两个因子各有补充争议_锚点标记各不相同_记录写明因子(fetched, tmp_path):
    from ir_agent import full

    def judge(prompt):
        return "\n".join([f"[{k}] {s}：通过" for k, s in items(prompt)]
                         + ["补充：致命　某问题　句：S2　建议：改一改"])
    fa = _web_k(Writer(f"{ART1}\n结论: f_a | 名义产能约120万吨 | 依据 1\n"), judge, "f_a")
    fb = _web_k(Writer(f"{ART1}\n结论: f_b | 名义产能约120万吨 | 依据 1\n"), judge, "f_b")
    assert fa.disputes and fb.disputes
    ma, mb = fa.findings[0].disputed(), fb.findings[0].disputed()
    assert ma and mb and not set(ma) & set(mb)
    assert len({d.anchor for d in [*fa.disputes, *fb.disputes]}) == len(fa.disputes) + len(fb.disputes)
    full._write_factor_records(tmp_path, {"f_a": fa, "f_b": fb})
    rec = (tmp_path / "争议记录_因子联网结论.md").read_text(encoding="utf-8")
    assert "f_a·" in rec and "f_b·" in rec


def test_search不带审核循环说明_循环路径带(monkeypatch):
    seen = []
    C.search(lambda p: seen.append(p) or "", "名义产能", "capacity", "电子", AS_OF)
    assert all("审核" not in p and "最多 3 轮" not in p for p in seen)
    loop_prompt = C.prompt_for("名义产能", "capacity", "电子", AS_OF)
    assert "最多 3 轮" in loop_prompt and "数字的写法" in loop_prompt


def test_规则保留分级参照里的行业五力一句():
    assert "把公司自身优势当成行业五力" in CR.RULES


def test_混合升级结果_已解决的不再致命_争议的仍致命并记录(fetched, monkeypatch):
    from ir_agent import escalation as E
    d = E.Dispute("数字", "S2", (2,), [], "", "", "数字S2")
    rec = {"[转述] capacity·结论1": {"final": E.FINAL_RESOLVED},
           "[数字] S2": {"final": E.FINAL_FATAL}}
    _fake_escalate(monkeypatch, [d], rec)
    w = Writer(f"{ART1}\n{BAD}\n", "改 S2: " + BAD)
    fd = _web(w, Judge({("转述", "capacity·结论1"): "致命", "数字": "致命"},
                       sentences={"转述": (2,), "数字": (2,)}))
    assert fd.disputes and fd.loop.escalated
    assert [v.subject for v in fd.review.fatal()] == ["S2"]
    assert "转述" not in [v.kind for v in fd.review.fatal()]


class TestFix6争议落不到幸存结论:
    VOID = "结论: capacity | x | 依据 9"

    def _d(self, n):
        from ir_agent import escalation as E
        return E.Dispute("代码", "结论作废 x", (n,), [], "", "", "结论作废x")

    def test_作废行上的争议不标到无关结论_仍在记录与note里并挡签名(self, fetched, monkeypatch, tmp_path):
        from ir_agent import full
        _fake_escalate(monkeypatch, [self._d(2)], {"[代码] 结论作废 x": {"final": "仍致命（交人工）"}})
        w = Writer(f"{ART1}\n{self.VOID}\n{GOOD}\n", f"改 S2: {self.VOID}")
        fd = _web(w, Judge())
        assert fd.status == "外部来源" and fd.disputes
        assert not fd.findings[0].disputed(), "不能标到无关的结论上"
        assert MARK in fd.note
        (tmp_path / full.FACTORS_JSON).write_text(
            json.dumps(G.to_json({"capacity": fd}), ensure_ascii=False), encoding="utf-8")
        assert full._unresolved_factor_marks(tmp_path)

    def test_没有结论幸存_仍返回争议与记录(self, fetched, monkeypatch, tmp_path):
        from ir_agent import full
        _fake_escalate(monkeypatch, [self._d(2)], {"[代码] 结论作废 x": {"final": "仍致命（交人工）"}})
        w = Writer(f"{ART1}\n{self.VOID}\n", f"改 S2: {self.VOID}")
        fd = _web(w, Judge())
        assert fd.status == "无数据" and fd.disputes and fd.loop is not None
        assert MARK in fd.note
        full._write_factor_records(tmp_path, {"capacity": fd})
        assert (tmp_path / "争议记录_因子联网结论.md").exists()


class TestFix7致命带句号:
    def test_结论内含句号且数字找不到_补丁而非整稿重写(self, fetched):
        # 2026-12-15 格式行整行一句（审查 3.6）：结论行内的句号不再把行切成 S2、S3
        w = Writer(f"{ART1}\n结论: capacity | 名义产能约120万吨。同比增长⟨35%⟩ | 依据 1\n",
                   "改 S2: 结论: capacity | 名义产能约120万吨 | 依据 1")
        fd = _web(w, Judge({"数字": "致命"}, sentences={("数字", "S2"): (2,)}))
        facts = [v for v in fd.loop.rounds[0].code if v.level == "事实"]
        assert facts and facts[0].sentences == (2,)
        assert "上一稿整体读不出来" not in w.prompts[1] and "当前稿（已编句号）" in w.prompts[1]
        assert not fd.disputes

    def test_作废行含句号_致命带句号(self, fetched):
        w = Writer(f"{ART1}\n结论: capacity | 产能。很大\n",
                   "改 S2: 结论: capacity | 名义产能约120万吨 | 依据 1")
        fd = _web(w, Judge())
        fatal = [v for v in fd.loop.rounds[0].code if v.level == "致命"]
        assert fatal and fatal[0].sentences == (2,)                 # 整行一句（审查 3.6）
        assert "上一稿整体读不出来" not in w.prompts[1]


def test_factors_json读不回_门二拒签(tmp_path):
    from ir_agent import full
    (tmp_path / full.FACTORS_JSON).write_text("{坏的", encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        full._unresolved_factor_marks(tmp_path)
    assert "factors.json" in str(e.value) and "读不回" in str(e.value)


# ══ 子项目 A Task 13：门② review.md 列出因子争议与升级披露（spec 5.4、5.5） ══════════════

def _gate2(tmp_path, factor_data):
    """像 run_brief 那样：先落记录与 factors.json，再写 review.md。返回 review.md 文本。"""
    from ir_agent import full
    full._write_factor_records(tmp_path, factor_data)
    (tmp_path / full.FACTORS_JSON).write_text(
        json.dumps(G.to_json(factor_data), ensure_ascii=False), encoding="utf-8")
    full._write_review(tmp_path, None, None, (), factor_data)
    return (tmp_path / full.REVIEW_MD).read_text(encoding="utf-8")


def test_待核清单列出因子争议与记录路径(fetched, tmp_path):
    fd = _web(Writer(f"{ART1}\n{BAD}\n", "改 S2: " + BAD), _num_fatal())
    d = fd.disputes[0]
    rv = _gate2(tmp_path, {"capacity": fd})
    assert "## 待人工裁决" in rv
    assert d.item in rv and f"#{d.anchor}" in rv and MARK + d.anchor + "】" in rv
    assert "[争议记录_因子联网结论.md](争议记录_因子联网结论.md)" in rv
    assert "名义产能" in rv and "不得作为判断项的依据" in rv


def test_删掉部分标记_只列剩余(fetched, tmp_path):
    from ir_agent import full

    def judge(prompt):
        return "\n".join([f"[{k}] {s}：通过" for k, s in items(prompt)]
                         + ["补充：致命　某问题　句：S2　建议：改一改"])
    fa = _web_k(Writer(f"{ART1}\n结论: f_a | 名义产能约120万吨 | 依据 1\n"), judge, "f_a")
    fb = _web_k(Writer(f"{ART1}\n结论: f_b | 名义产能约120万吨 | 依据 1\n"), judge, "f_b")
    ma, mb = fa.findings[0].disputed(), fb.findings[0].disputed()
    assert ma and mb
    data = {"f_a": fa, "f_b": fb}
    _gate2(tmp_path, data)
    # 人在门② 前删掉 f_a 的标记；内存里的 factor_data 仍带着旧争议，清单要以现在的 factors.json 为准
    raw = json.loads((tmp_path / full.FACTORS_JSON).read_text(encoding="utf-8"))
    for m in E_MARKS(ma):
        c = raw["factors"]["f_a"]["conclusions"][0]
        c["claim"] = c["claim"].replace(m, "")
    (tmp_path / full.FACTORS_JSON).write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    full._write_review(tmp_path, None, None, (), data)
    rv = (tmp_path / full.REVIEW_MD).read_text(encoding="utf-8")
    assert "## 待人工裁决" in rv
    sect = rv.split("## 待人工裁决", 1)[1].split("\n## ", 1)[0]     # 以 factors.json 现状为准的这一节
    for m in E_MARKS(mb):
        assert m in sect
    for m in E_MARKS(ma):
        assert m not in sect
    assert full._unresolved_factor_marks(tmp_path)          # 还剩 f_b 的，仍拒签
    # 全部删掉：没有这一节，签名放行
    for k in ("f_a", "f_b"):
        c = raw["factors"][k]["conclusions"][0]
        c["claim"] = E_RE().sub("", c["claim"])
    (tmp_path / full.FACTORS_JSON).write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    full._write_review(tmp_path, None, None, (), data)
    rv = (tmp_path / full.REVIEW_MD).read_text(encoding="utf-8")
    assert "## 待人工裁决" not in rv
    assert full._unresolved_factor_marks(tmp_path) == []


def E_MARKS(x):
    return list(x)


def E_RE():
    from ir_agent import escalation as E
    return E.MARKER_RE


def test_孤儿争议在因子说明里_也列出并带警示(fetched, monkeypatch, tmp_path):
    from ir_agent import escalation as E
    d = E.Dispute("代码", "结论作废 x", (2,), [], "", "", "结论作废x")
    _fake_escalate(monkeypatch, [d], {"[代码] 结论作废 x": {"final": "仍致命（交人工）"}})
    void = "结论: capacity | x | 依据 9"
    fd = _web(Writer(f"{ART1}\n{void}\n{GOOD}\n", f"改 S2: {void}"), Judge())
    assert MARK in fd.note and not fd.findings[0].disputed()
    rv = _gate2(tmp_path, {"capacity": fd})
    sect = rv.split("## 待人工裁决", 1)[1].split("\n## ", 1)[0]
    assert "结论作废 x" in sect and "#capacity结论作废x" in sect
    assert "因子说明" in sect and "不得作为判断项的依据" in sect


_REC = {"[转述] capacity·结论1": {"self_edit": "改 S2: 结论: capacity | 名义产能约120万吨 | 依据 1",
                                 "second": "[转述] capacity·结论1：原判定成立　修改稿已解决　改对了",
                                 "final": "已解决（采用亲改稿）"}}


def test_因子升级解决_review_md按因子披露亲改_进程内(fetched, monkeypatch, tmp_path):
    _fake_escalate(monkeypatch, [], _REC, draft=f"{ART1}\n{GOOD}\n")
    fd = _web(Writer(f"{ART1}\n{BAD}\n", "改 S2: " + BAD), Judge({("转述", "capacity·结论1"): "致命"},
                                                               sentences={"转述": (2,)}))
    assert fd.loop.escalated and not fd.disputes and fd.escalation
    rv = _gate2(tmp_path, {"capacity": fd})
    assert "名义产能" in rv and "审核者亲改" in rv and "第二审核者" in rv
    assert "[转述] capacity·结论1：已解决（采用亲改稿）" in rv
    assert "## 待人工裁决" not in rv


def test_因子升级披露_跨进程读_factor_conclusions_loop_json(fetched, monkeypatch, tmp_path):
    from ir_agent import full
    _fake_escalate(monkeypatch, [], _REC, draft=f"{ART1}\n{GOOD}\n")
    fd = _web(Writer(f"{ART1}\n{BAD}\n", "改 S2: " + BAD), Judge({("转述", "capacity·结论1"): "致命"},
                                                               sentences={"转述": (2,)}))
    full._write_factor_records(tmp_path, {"capacity": fd})
    # 新进程：FactorData 没有 escalation/loop，只有盘上的 json
    fresh = G.from_json(json.loads(json.dumps(G.to_json({"capacity": fd}))),
                        [Decomposition(target="r", op=Op.MULTIPLY, factors=[_factor()])])[0]
    assert not fresh["capacity"].escalation and fresh["capacity"].loop is None
    full._write_review(tmp_path, None, None, (), fresh)
    rv = (tmp_path / full.REVIEW_MD).read_text(encoding="utf-8")
    assert "capacity" in rv and "审核者亲改" in rv and "已解决（采用亲改稿）" in rv
    # 连 factor_data 都没有（只有盘上的 json）也能披露
    full._write_review(tmp_path, None, None, (), None)
    assert "审核者亲改" in (tmp_path / full.REVIEW_MD).read_text(encoding="utf-8")


def test_旧目录没有loop_json也没有factors_json_不崩(tmp_path):
    from ir_agent import full
    full._write_review(tmp_path, None, None, (), None)
    assert "## 待人工裁决" not in (tmp_path / full.REVIEW_MD).read_text(encoding="utf-8")
    (tmp_path / full.FACTORS_JSON).write_text(json.dumps({"schema": 2, "factors": {"capacity": {
        "status": "外部来源", "conclusions": [{"claim": "产能 120万吨", "articles": []}]}}}),
        encoding="utf-8")
    (tmp_path / "factor_conclusions_loop.json").write_text("{坏的", encoding="utf-8")   # 坏 json 也不崩
    full._write_review(tmp_path, None, None, (), None)
    assert "审核者亲改" not in (tmp_path / full.REVIEW_MD).read_text(encoding="utf-8")


def test_因子联网结论争议记录页脚_与门二拒签消息同一做法(fetched, tmp_path, monkeypatch):
    import datetime

    from ir_agent import full
    writer = Writer(f"{ART1}\n{BAD}\n", "改 S2: " + BAD)
    fd = _web(writer, _num_fatal())
    full._write_factor_records(tmp_path, {"capacity": fd})
    rec = (tmp_path / "争议记录_因子联网结论.md").read_text(encoding="utf-8")
    howto = "改掉 factors.json 里的那条结论，或在 审核裁决.json 里写明理由，即视为已裁决"
    assert howto in rec and "再签门②" in rec
    assert "--analyse" not in rec
    # 门② 拒签消息说的是同一做法
    (tmp_path / full.BRIEF).write_text("x", encoding="utf-8")
    (tmp_path / full.STANCE_B).write_text("{}", encoding="utf-8")
    (tmp_path / full.FACTORS_JSON).write_text(json.dumps(
        {"factors": {"capacity": {"status": "外部来源", "findings": [{"claim": fd.findings[0].claim}]}}},
        ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(full, "_factor_left", lambda out, save: (["m"], []))

    class _RR:
        period = "2025FY"
    with pytest.raises(SystemExit) as e:
        full.run_assume("600584", _RR(), datetime.date(2026, 10, 1), tmp_path, "xhl")
    assert howto in str(e.value)


def test_单个因子联网出错_只该因子缺失_其余因子照常采集(fetched):
    """终审 I4：一个因子的审核循环里模型接口出错（ClaudeCliError 一族），不能把全部因子数据丢掉。"""
    from ir_agent.clients.claude_cli import ClaudeCliTimeout

    class W:
        def __call__(self, prompt):
            if "坏因子" in prompt:
                raise ClaudeCliTimeout("调用超时 900s")
            return f"{ART1}\n{GOOD}\n"

    broken = Factor(key="broken", label="坏因子", unit="变化率", source_hint="")
    d = Decomposition(target="revenue", op=Op.MULTIPLY, factors=[broken, _factor()])
    data = G.collect(W(), [d], FactLedger(), Corpus(as_of=AS_OF), "电子/元件", AS_OF,
                     sections=None, judge=Judge())
    assert data["broken"].status == G.MISSING
    assert data["broken"].note.startswith("联网结论采集出错（ClaudeCliTimeout")
    assert data["broken"].note.endswith("—— 取值为估计")
    assert data["capacity"].status == G.EXTERNAL
    assert [c.claim for c in data["capacity"].findings] == ["名义产能约120万吨"]


def test_审核者调用出错_同样只该因子缺失(fetched):
    from ir_agent.clients.claude_cli import ClaudeCliTransient

    def judge(prompt):
        raise ClaudeCliTransient("Response stalled mid-stream")

    d = Decomposition(target="revenue", op=Op.MULTIPLY, factors=[_factor()])
    data = G.collect(Writer(f"{ART1}\n{GOOD}\n"), [d], FactLedger(), Corpus(as_of=AS_OF),
                     "电子/元件", AS_OF, sections=None, judge=judge)
    assert data["capacity"].status == G.MISSING
    assert "联网结论采集出错（ClaudeCliTransient" in data["capacity"].note


class _Signed(Exception):
    pass


def _disputed_factor_state(tmp_path, fetched_fd):
    """跑过一次 --brief、因子结论有争议：state.json 的 md["因子数据"] 里带着因子争议标记。"""
    summ = G.summary({"capacity": fetched_fd})
    assert MARK in summ
    for f in ("macro_view.md", "strategy.md", "value_chain.md"):
        (tmp_path / f).write_text("定稿。", encoding="utf-8")
    (tmp_path / "state.json").write_text(json.dumps(
        {"md": {"战略": "摘要", "因子数据": summ}, "pr": {"战略": "摘要"}}, ensure_ascii=False),
        encoding="utf-8")


def test_因子争议后重跑brief_不被state里的因子标记挡住(fetched, tmp_path, monkeypatch):
    """终审 I3(a)：state.json 的旧标记检查只看门① 的三段（宏观定性、战略、产业链）。"""
    import datetime

    from ir_agent import full
    fd = _web(Writer(f"{ART1}\n{BAD}\n", "改 S2: " + BAD), _num_fatal())
    _disputed_factor_state(tmp_path, fd)

    def signed(*a, **k):
        raise _Signed()
    monkeypatch.setattr(full, "_sign_sources", signed)
    with pytest.raises(_Signed):
        full.run_brief("600176", None, datetime.date(2026, 10, 17), tmp_path, "xhl")


def test_门一三段state里留着旧标记_重跑brief仍被挡(tmp_path, monkeypatch):
    import datetime

    from ir_agent import full
    mk = "【待人工裁决：争议记录_战略分析.md#买方议价】"
    for f in ("macro_view.md", "strategy.md", "value_chain.md"):
        (tmp_path / f).write_text("定稿。", encoding="utf-8")
    for md, pr in (({"产业链": "x" + mk}, {}), ({}, {"宏观定性": "x" + mk})):
        (tmp_path / "state.json").write_text(json.dumps({"md": md, "pr": pr}, ensure_ascii=False),
                                             encoding="utf-8")
        monkeypatch.setattr(full, "_sign_sources", lambda *a, **k: pytest.fail("不得签名"))
        with pytest.raises(SystemExit, match="state.json 里还留着旧的争议条目"):
            full.run_brief("600176", None, datetime.date(2026, 10, 17), tmp_path, "xhl")


def test_assume的判断项材料按人裁决后的factors_json重渲染因子数据(fetched, tmp_path, monkeypatch):
    """终审 I3(b)：run_assume 交给判断项的 md["因子数据"] 不能是 state.json 里带旧标记的那份。"""
    import datetime
    from types import SimpleNamespace

    from ir_agent import full
    from ir_agent.stance import StanceResult
    fd = _web(Writer(f"{ART1}\n{BAD}\n", "改 S2: " + BAD), _num_fatal())
    _disputed_factor_state(tmp_path, fd)
    raw = G.to_json({"capacity": fd})
    for c in raw["factors"]["capacity"]["conclusions"]:        # 人在门② 改写结论、删掉标记
        c["claim"] = "名义产能约120万吨（人工改写）"
    (tmp_path / full.FACTORS_JSON).write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    (tmp_path / full.BRIEF).write_text("简报", encoding="utf-8")
    (tmp_path / full.STANCE_B).write_text(json.dumps(StanceResult(round_="B").to_json(),
                                                     ensure_ascii=False), encoding="utf-8")
    meth = SimpleNamespace(model=[Decomposition(target="revenue", op=Op.MULTIPLY,
                                                factors=[_factor()])])
    seen = {}

    def propose(code, r, body, md, *a, **k):
        seen["md"] = dict(md)
        return ""
    monkeypatch.setattr(full, "_read_drivers", lambda out: (meth, ""))
    monkeypatch.setattr(full, "_propose_assumptions", propose)
    monkeypatch.setattr(full, "_method_review_lines", lambda out, m: [])
    monkeypatch.setattr(full, "_analyse_facts", lambda *a, **k: None)
    monkeypatch.setattr(full, "_restore_corpus", lambda *a, **k: [])
    monkeypatch.setattr(full, "make_client", lambda **k: SimpleNamespace(total_cost_usd=0.0))
    monkeypatch.setattr(full, "_save_state", lambda *a, **k: None)
    monkeypatch.setattr(full, "_readable_views", lambda *a, **k: None)
    r = SimpleNamespace(code="600176", period="2025FY")
    full.run_assume("600176", r, datetime.date(2026, 10, 17), tmp_path, "xhl")
    from ir_agent import escalation
    got = seen["md"]["因子数据"]
    assert not escalation.MARKER_RE.search(got), "人已裁决，旧标记不得再进判断项材料"
    assert "以下因子结论经三轮审核与升级仍有争议" not in got
    assert "名义产能约120万吨（人工改写）" in got


# ---- 数字声明制（spec 2026-12-07）----
def test_联网结论未声明数字不驳回_列为事实(fetched):
    raw = f"{ART1}\n结论: capacity | 名义产能约120万吨，同比增长35% | 依据 1\n"
    got = C.read(raw, AS_OF)
    assert [v for v in CR.code_issues(raw, got) if "数字核对" in v.subject] == []
    assert any("未核数字：120、35" in f for f in CR.facts(got, raw)), CR.facts(got, raw)


def test_联网结论声明数字找不到仍驳回(fetched):
    raw = f"{ART1}\n{BAD}\n"
    got = C.read(raw, AS_OF)
    assert [v.subject for v in CR.code_issues(raw, got)] == ["capacity·结论1 数字核对"]


def test_number_marks仍覆盖全部数字(fetched):
    got = C.read(f"{ART1}\n{BAD}\n", AS_OF)
    assert [(m.number, bool(m.found_in)) for m in got.items[0].marks] == [
        ("120", True), ("35", False)]


# ── 2026-12-13 审核分工重整 C 类：数字核对改为交审核者表态的事实 ─────────────────

def test_联网结论数字核对改为事实_1213(fetched):
    raw = f"{ART1}\n{BAD}\n"
    got = C.read(raw, AS_OF)
    out = CR.code_issues(raw, got)
    assert [(v.subject, v.level, v.sentences) for v in out] == [
        ("capacity·结论1 数字核对", "事实", (2,))]


def test_联网结论出处作废仍致命_1213(fetched):
    raw = f"文章: 1 | {A1} | 国家统计局 | 2026-12-01\n{GOOD}\n"
    got = C.read(raw, AS_OF)
    out = CR.code_issues(raw, got)
    assert any(v.level == "致命" and ("结论作废" in v.subject or "出处作废" in v.subject)
               for v in out)
    assert all(v.level == "致命" for v in out if "作废" in v.subject)
