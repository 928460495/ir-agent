"""分层材料包（spec 5.8、R21）：说明表、规则、三层、本阶段产物标注、降级、旧目录。"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

from ir_agent import materials, review_prompts
from ir_agent.ledger import Fact, FactLedger, Method
from ir_agent.stance import Balance, Evidence, StanceResult

AS_OF = date(2026, 11, 20)

LOOP = {"rounds": [
    {"n": 1, "patches": [{"op": "改", "target": 12}], "rejected": [], "incomplete": False,
     "fatal": [{"kind": "数字", "subject": "营收", "sentences": [12], "why": "出处里找不到 4.3 亿。建议：改成 4.0 亿",
                "new": False}],
     "general": [], "passed": [{"kind": "逻辑", "subject": "份额", "sentences": [15], "why": "ok"}],
     "remaining_fatal": []},
    {"n": 2, "patches": [], "rejected": [], "incomplete": False, "fatal": [], "general": [],
     "passed": [], "remaining_fatal": []}],
    "escalated": False, "disputes": [], "escalation": {}}

STANCE = StanceResult(round_="A",
                      evidence=[Evidence(side="多方", subject="需求", claim="出货回升", bases=[])],
                      balances=[Balance("需求", None, None, None, "方向中性偏多。其余略")])


def _ledger():
    led = FactLedger()
    led.put(Fact(key="revenue", value=Decimal("39374532100"), unit="元", currency="CNY", period="2025FY",
                 as_of=date(2026, 3, 30), source_id="eastmoney_a1", method=Method.REPORTED))
    return led


def _w(d, name, text):
    (d / name).write_text(text, encoding="utf-8")


def _run_dir(tmp_path, *, report=False, loops=True, pr=None):
    d = tmp_path
    for f in ("macro_view.md", "strategy.md", "value_chain.md"):
        _w(d, f, f"{f} 定稿 GATE1-{f}")
    for f in ("stance_a.md", "stance_b.md", "drivers.md", "sources.md"):
        _w(d, f, f"{f} 正文")
    _w(d, "factors.json", json.dumps({"schema": 2, "factors": {"f_出货": {
        "status": "外部来源", "note": "NOTE-LONG", "conclusions": [
            {"claim": "出货同比增长 1.9%", "articles": [{"publisher": "IDC", "published": "2026-01-13"}]}]}}},
        ensure_ascii=False))
    _w(d, "stance_a.json", json.dumps(STANCE.to_json(), ensure_ascii=False))
    _w(d, "stance_b.json", json.dumps(STANCE.to_json(), ensure_ascii=False))
    if loops:
        for stem in ("macro_view", "strategy", "value_chain", "drivers"):
            _w(d, f"{stem}_loop.json", json.dumps(LOOP, ensure_ascii=False))
        _w(d, "factor_conclusions_loop.json", json.dumps({"f_出货": LOOP}, ensure_ascii=False))
    _w(d, "state.json", json.dumps({"pr": pr if pr is not None else {
        "宏观": "宏观摘要", "商业周期": "周期口径 CYCLE-TEXT", "分部": "分部口径 SEG-TEXT",
        "战略": "STRATEGY-PR-DUP"}}, ensure_ascii=False))
    if report:
        _w(d, "brief.md", "简报 BRIEF-BODY")
        _w(d, "assumptions.md", "判断项 ASSUME-BODY")
        _w(d, "review.md", "# 待核\n\n## 小节\n普通行\n⚠ 警示行 WARN\n")
        _w(d, "assumptions_loop.json", json.dumps(LOOP, ensure_ascii=False))
    return d


def _table(text: str) -> list[str]:
    return [l for l in text.splitlines() if l.startswith("| ") and not l.startswith("| 层")]


def test_说明表与实际文件一一对应_缺的标本轮未生成(tmp_path):
    d = _run_dir(tmp_path, report=True)
    (d / "sources.md").unlink()
    text, _ = materials.build_pack(d, _ledger(), AS_OF, stage="report")
    rows = _table(text)
    present = [r for r in rows if "本轮未生成" not in r]
    # 列了的每份都有正文小标题；没生成的不能列成有
    for r in present:
        label = r.split("|")[2].strip().replace(materials.BRIEF_MARK, "")
        assert f"### {label}" in text, label
    miss = [r for r in rows if "本轮未生成" in r]
    assert any("sources.md" in r for r in miss)
    assert any("争议记录" in r for r in miss), "没有争议记录的两行也要列，标本轮未生成"
    assert "### sources.md" not in text
    # 结构：HEAD → 说明表 → 规则 → 第一层 → 第二层 → 第三层
    idx = [text.index(s) for s in (materials.HEAD, "## 文件说明", materials.RULES_TEXT,
                                   "## 第一层", "## 第二层", "## 第三层")]
    assert idx == sorted(idx)
    assert text.count(review_prompts.DISPUTE_NOTE.strip()) == 1


def test_研报阶段才有简报与判断项_简报阶段没有(tmp_path):
    d = _run_dir(tmp_path, report=True)
    b, _ = materials.build_pack(d, _ledger(), AS_OF, stage="brief")
    r, _ = materials.build_pack(d, _ledger(), AS_OF, stage="report")
    assert "BRIEF-BODY" not in b and "ASSUME-BODY" not in b and "WARN" not in b
    assert "BRIEF-BODY" in r and "ASSUME-BODY" in r and "WARN" in r


def test_不收的文件不在材料里(tmp_path):
    d = _run_dir(tmp_path, report=True)
    for name in ("brief_阅读版.md", "drivers_rounds.md", "drivers_failed_raw.md", "openweb_macro.json",
                 "announce.json", "dashboard.html", "model.xlsx", "run_brief.log"):
        _w(d, name, "SECRET-MARK")
    for stage in ("brief", "report"):
        text, _ = materials.build_pack(d, _ledger(), AS_OF, stage=stage)
        assert "SECRET-MARK" not in text
        assert "STRATEGY-PR-DUP" not in text, "pr 里的战略摘要与 strategy.md 重复，不收"


def test_简报阶段_本阶段产物标注尚未经人审(tmp_path):
    d = _run_dir(tmp_path)
    text, _ = materials.build_pack(d, _ledger(), AS_OF, stage="brief")
    for title in ("stance_a.md", "stance_b.md", "drivers.md", "stance_a.json", "stance_b.json"):
        assert f"### {title}{materials.BRIEF_MARK}" in text, title
    assert f"### factors.json（渲染成文字）{materials.BRIEF_MARK}" in text
    assert f"### drivers_loop.json（驱动因子分解）{materials.BRIEF_MARK}" in text
    assert f"### macro_view.md{materials.BRIEF_MARK}" not in text
    assert "尚未经人审" in materials.RULES_TEXT
    r, _ = materials.build_pack(d, _ledger(), AS_OF, stage="report")
    assert materials.BRIEF_MARK not in r.split("## 第一层")[1]


def test_简报含商业周期与分部_研报也含(tmp_path):
    d = _run_dir(tmp_path, report=True)
    for stage in ("brief", "report"):
        text, _ = materials.build_pack(d, _ledger(), AS_OF, stage=stage)
        assert "CYCLE-TEXT" in text and "SEG-TEXT" in text, stage


def test_第二层是逐轮概要_不含建议原文(tmp_path):
    text, _ = materials.build_pack(_run_dir(tmp_path), _ledger(), AS_OF, stage="brief")
    assert "第 1 轮：致命 1" in text and "改 S12" in text
    assert "改成 4.0 亿" not in text
    assert "多空辩论A" in text and "出货回升" in text


def test_超长降级_第一层原样_说明写明降了什么(tmp_path):
    d = _run_dir(tmp_path, report=True)
    full_text, _ = materials.build_pack(d, _ledger(), AS_OF, stage="report")
    assert "NOTE-LONG" in full_text and "普通行" in full_text
    text, notes = materials.build_pack(d, _ledger(), AS_OF, stage="report", budget=1)
    assert len(notes) == 4 and all("材料包超长" in n for n in notes)
    for n in notes:
        assert n in text, "降了什么要写进材料包的说明"
    assert "NOTE-LONG" not in text and "出货同比增长 1.9%" in text       # factors 只留结论行
    assert "普通行" not in text and "WARN" in text                         # review 只留 ⚠
    assert "CYCLE-TEXT" in text                                           # 无占位符的口径行留下
    for f in ("macro_view.md", "strategy.md", "value_chain.md", "stance_a.md", "drivers.md",
              "brief.md", "assumptions.md"):          # 第一层原样
        assert f"{f} " in text
    assert "GATE1-macro_view.md" in text and "BRIEF-BODY" in text and "ASSUME-BODY" in text
    assert "第 1–1 轮" not in text


def test_降级按序_够了就停(tmp_path):
    d = _run_dir(tmp_path, report=True)
    _w(d, "factors.json", json.dumps({"factors": {"f": {"note": "N" * 2000, "conclusions": [{"claim": "C"}]}}}))
    full_text, _ = materials.build_pack(d, _ledger(), AS_OF, stage="report")
    _, notes = materials.build_pack(d, _ledger(), AS_OF, stage="report", budget=len(full_text) - 500)
    assert len(notes) == 1 and "factors.json" in notes[0]


def test_旧目录无loop_json_不崩(tmp_path):
    d = _run_dir(tmp_path, loops=False)
    _w(d, "drivers_loop.json", "{坏的")
    text, notes = materials.build_pack(d, _ledger(), AS_OF, stage="brief")
    rows = _table(text)
    # macro_view.md 在、loop 不在：旧目录如实写无结构化记录，不标「本轮未生成」（终审 I7）
    assert any("macro_view_loop.json" in r and "本轮未生成" not in r for r in rows)
    assert "宏观定性：（本轮无结构化审核记录）" in text
    assert "（本轮无结构化审核记录）" in text           # 读不回的 JSON 给占位而不是崩
    assert "GATE1-macro_view.md" in text


def test_争议记录_人工裁决在第一层_讨论在第二层(tmp_path):
    d = _run_dir(tmp_path)
    _w(d, "争议记录_战略.md", "# 争议记录：战略\n\n## [数字] 份额　#a1\n\n- 条目与类别：x\n- 争议句（终稿句号）：S3\n\n"
       "### 每轮记录\n\n- 第1轮　涉及句：…　审核：份额对不上。建议：改　撰写者补丁：无\n\n"
       "## 请选择\n\n- [x] 采用审核者亲改稿\n- [ ] 自行修改\n")
    text, _ = materials.build_pack(d, _ledger(), AS_OF, stage="brief")
    t1, t2 = text.split("## 第一层")[1].split("## 第二层")[0], text.split("## 第二层")[1]
    assert "人工裁决：采用审核者亲改稿" in t1
    assert "原致命项" in t2 and "### 争议记录_战略.md（讨论部分）" in t2


def test_stage非法():
    import pytest
    with pytest.raises(ValueError):
        materials.build_pack(None, None, AS_OF, stage="x")


def test_manifest行内容取自spec(tmp_path):
    assert [r.tier for r in materials.MANIFEST].count(materials.TIER1) == 6
    ext = next(r for r in materials.MANIFEST if "外部资料" in r.name)
    assert "仅作对照，不得反推本报告假设" in ext.helps
    assert next(r for r in materials.MANIFEST if r.name == "brief.md").stages == ("report",)


def test_no_out_dir(tmp_path):
    assert materials.build_pack(None, _ledger(), AS_OF, stage="report") == ("", [])
    assert materials.build_pack(tmp_path / "nope", _ledger(), AS_OF, stage="brief") == ("", [])


def test_neutralize_unresolvable():
    out = materials.neutralize_refs("x [[nope.key@2026FY]] y", _ledger(), AS_OF)
    assert "（前序阶段数值，未入本阶段账本）" in out and "[[" not in out


def test_neutralize_keeps_resolvable():
    assert materials.neutralize_refs("营收 [[revenue@2025FY]]", _ledger(), AS_OF) == "营收 [[revenue@2025FY]]"


def test_正文里取不到的占位符被中和(tmp_path):
    d = _run_dir(tmp_path)
    _w(d, "drivers.md", "毛利 [[nope.key@2026FY]]")
    text, _ = materials.build_pack(d, _ledger(), AS_OF, stage="brief")
    assert "[[nope.key" not in text


# ── 第 1 轮修复（I1–I8）──────────────────────────────────────────

def _state(d, *, pr=None, md=None):
    _w(d, "state.json", json.dumps({"pr": pr or {}, "md": md or {}}, ensure_ascii=False))


def test_公司公告摘要进第三层_简报研报都有(tmp_path):
    d = _run_dir(tmp_path, report=True)
    _state(d, pr={"宏观": "宏观摘要"}, md={"公司公告": "公告摘要 ANNOUNCE-SUM"})
    for stage in ("brief", "report"):
        text, _ = materials.build_pack(d, _ledger(), AS_OF, stage=stage)
        assert "ANNOUNCE-SUM" in text, stage
        assert "公司公告" not in materials.PR_ORDER


def test_stance读不回给占位_摘要出错不吞(tmp_path, monkeypatch):
    import pytest
    d = _run_dir(tmp_path)
    _w(d, "stance_a.json", "{坏的")
    text, _ = materials.build_pack(d, _ledger(), AS_OF, stage="brief")
    assert "（stance_a.json 读不回）" in text
    (tmp_path / "x").mkdir()
    d2 = _run_dir(tmp_path / "x")
    monkeypatch.setattr(materials.round_digest, "stance_digest",
                        lambda s: (_ for _ in ()).throw(RuntimeError("bug")))
    with pytest.raises(RuntimeError):
        materials.build_pack(d2, _ledger(), AS_OF, stage="brief")


def test_宏观跟踪指标说明在macro_view存在时仍保留(tmp_path):
    from ir_agent import macro_track as MT
    d = _run_dir(tmp_path)
    tracking = MT.WRITER_HEAD + "\n    · PMI（对应「需求」）：最新读数已入库"
    _state(d, pr={"宏观定性": "宏观定性 DUP-BODY\n" + tracking})
    text, _ = materials.build_pack(d, _ledger(), AS_OF, stage="brief")
    assert "PMI（对应「需求」）" in text and "DUP-BODY" not in text
    (d / "macro_view.md").unlink()
    text, _ = materials.build_pack(d, _ledger(), AS_OF, stage="brief")
    assert "DUP-BODY" in text and "PMI（对应「需求」）" in text


def test_研报正文争议记录不进材料包(tmp_path):
    d = _run_dir(tmp_path, report=True)
    _w(d, "争议记录_研报正文.md", "# 争议记录：研报正文\n\n## [数字] 旧　#a1\n\n- 争议句（终稿句号）：S1\n\n"
       "## 请选择\n\n- [x] STALE-RULING\n")
    text, _ = materials.build_pack(d, _ledger(), AS_OF, stage="report")
    assert "STALE-RULING" not in text and "研报正文" not in text


def test_简报阶段_本阶段争议记录也标未经人审(tmp_path):
    d = _run_dir(tmp_path)
    rec = "# x\n\n## [数字] 份额　#a1\n\n- 争议句（终稿句号）：S3\n\n## 请选择\n\n- [x] 采用撰写者稿\n"
    _w(d, "争议记录_因子联网结论.md", rec)
    _w(d, "争议记录_战略.md", rec)
    _w(d, "争议记录_驱动因子分解.md", rec)
    text, _ = materials.build_pack(d, _ledger(), AS_OF, stage="brief")
    m = materials.BRIEF_MARK
    assert f"### 争议记录_驱动因子分解.md（人工裁决）{m}" in text
    assert f"### 争议记录_驱动因子分解.md（讨论部分）{m}" in text
    assert f"### 争议记录_因子联网结论.md（人工裁决）{m}" in text
    assert f"### 争议记录_因子联网结论.md（讨论部分）{m}" in text
    assert f"### 争议记录_战略.md（人工裁决）{m}" not in text
    r, _ = materials.build_pack(d, _ledger(), AS_OF, stage="report")
    assert m not in r.split("## 第一层")[1]


def test_外部资料一行带说明差异从何而来():
    ext = next(r for r in materials.MANIFEST if "外部资料" in r.name)
    assert ext.helps.endswith("仅作对照，不得反推本报告假设；说明差异从何而来")


def test_降级第四步_合并行出现_口径说明去掉占位符行(tmp_path):
    d = _run_dir(tmp_path, report=True)
    many = {"rounds": [dict(LOOP["rounds"][0], n=i) for i in (1, 2, 3)]}
    _w(d, "strategy_loop.json", json.dumps(many, ensure_ascii=False))
    _state(d, pr={"商业周期": "口径行 KEEP-LINE\n数据行 DROP-LINE [[macro.pmi@2026-10]]"})
    text, notes = materials.build_pack(d, _ledger(), AS_OF, stage="report", budget=1)
    assert len(notes) == 4
    assert "第 1–2 轮：致命 2 项" in text
    assert "KEEP-LINE" in text and "DROP-LINE" not in text


def test_旧目录有模块稿无loop_json_写无结构化审核记录_模块没产出才写本轮未生成(tmp_path):
    """终审 I7：<stem>.md 在、<stem>_loop.json 不在 → 「（本轮无结构化审核记录）」；模块本身没产出才「本轮未生成」。"""
    d = _run_dir(tmp_path, loops=False, report=True)
    (d / "assumptions_loop.json").unlink()
    (d / "value_chain.md").unlink()
    text, _ = materials.build_pack(d, _ledger(), AS_OF, stage="report")
    rows = _table(text)
    for stem, title in (("macro_view", "宏观定性"), ("strategy", "战略"), ("drivers", "驱动因子分解"),
                        ("factor_conclusions", "因子联网结论"), ("assumptions", "DCF 判断项")):
        row = next(r for r in rows if f"{stem}_loop.json" in r)
        assert "本轮未生成" not in row, stem
        assert f"{title}：（本轮无结构化审核记录）" in text, stem
    row = next(r for r in rows if "value_chain_loop.json" in r)
    assert "本轮未生成" in row
    assert "产业链：（本轮无结构化审核记录）" not in text


def test_简报阶段不收后续阶段的争议记录(tmp_path):
    """终审 I1(f)：简报阶段目录里的 争议记录_DCF判断项.md 只会是上一轮留下的旧文件。"""
    d = _run_dir(tmp_path)
    _w(d, "争议记录_DCF判断项.md", "# 争议记录：DCF判断项\n\n## [后果] 营收路径　#营收路径\n\n"
       "- 争议句（终稿句号）：S1\n\n## 请选择\n\n- [ ] 采用撰写者稿\n")
    b, _ = materials.build_pack(d, _ledger(), AS_OF, stage="brief")
    assert "争议记录_DCF判断项.md" not in b
    r, _ = materials.build_pack(d, _ledger(), AS_OF, stage="report")
    assert "争议记录_DCF判断项.md（人工裁决）" in r


# ── 出处编号（spec 2026-12-06 Task 4）：材料包与门清单不出现裸编号 ──

def _id_corpus():
    from ir_agent.sources.external import Corpus, Document, Tier
    c = Corpus(as_of=AS_OF)
    c.docs.append(Document(doc_id="ow_0e344a608a8b", url="https://x.com/g", title="空调行业竞争格局",
                           publisher="电器杂志", tier=Tier.MEDIA, published=date(2026, 5, 4),
                           retrieved=AS_OF, text="格力空调市占率保持行业第一"))
    return c


def test_材料包与门清单不出现裸编号(tmp_path):
    from types import SimpleNamespace

    from ir_agent import full
    d = _run_dir(tmp_path, report=True)
    _w(d, "strategy.md", "护城河: 品牌 | 宽 | 「格力空调市占率保持行业第一」〔D:0e344a〕；「精准」〔年报·核心竞争力分析〕")
    _w(d, "stance_a.md", "  ⚠ [空方] 需求：出处不存在：〔D:ffffff〕（最接近：〔D:0e344a〕）")
    text, _ = materials.build_pack(d, _ledger(), AS_OF, stage="report", corpus=_id_corpus(),
                                   sections_pages={"核心竞争力分析": 11})
    assert "〔D:0e344a〕" not in text and "〔年报·" not in text
    assert "电器杂志《空调行业竞争格局》（2026-05-04）" in text
    assert "年报·核心竞争力分析（原文第 11 页）" in text
    # 门② review.md
    ev = Evidence(side="空方", subject="需求", claim="需求走弱", bases=[],
                  unverified="出处不存在：〔D:ffffff〕（最接近：〔D:0e344a〕）")
    r = SimpleNamespace(code="000651", corpus=_id_corpus(), sections=None)
    full._write_review(tmp_path, StanceResult(round_="A", evidence=[ev]), None, (), None, r=r)
    rv = (tmp_path / "review.md").read_text(encoding="utf-8")
    assert "〔D:0e344a〕" not in rv and "最接近：电器杂志《空调行业竞争格局》" in rv


def test_旧目录旧写法材料包_渲染不变(tmp_path):
    """Review Focus 4：旧目录里全是「——标题」旧写法，传语料库与否，材料包逐字相同。"""
    d = _run_dir(tmp_path, report=True)
    _w(d, "strategy.md", "护城河: 品牌 | 宽 | 「格力空调市占率保持行业第一」——电器杂志《空调行业竞争格局》")
    old, _ = materials.build_pack(d, _ledger(), AS_OF, stage="report")
    new, _ = materials.build_pack(d, _ledger(), AS_OF, stage="report", corpus=_id_corpus(),
                                  sections_pages={"核心竞争力分析": 11})
    assert new == old


# ── 来源清单精简（2026-12-21）：只删机器编号、本地路径、网址；审核意见与可靠程度备注一字不动 ──
_SOURCES = """# 资料来源清单（门①：请逐条核验）

## ⚠ 时点提示

报价早于分析时点。

## ⚠ 以下来源不具备完整可溯源性

- `em_macro`：未保留原始接口响应（本轮涉及 3 条引用）

## 账本事实（2 项）

| 名称 | 出处 | 本地文件 | 日期 | 备注 |
| --- | --- | --- | --- | --- |
| 45 条事实（如 seg@2024FY） | sec_x_b52a7e9f2e6b | snapshots/sec_x_b52a7e9f2e6b.json | 2026-02-25 |  |
| 1 条事实（如 pb@2026-12-18） | calc_pb | — | 2026-12-18 |  |

## 外部文档（2 项）

| 名称 | 出处 | 本地文件 | 日期 | 备注 |
| --- | --- | --- | --- | --- |
| Global Sales | https://www.dqindia.com/x | — | 2026-12-11 | SIA(转载页为 DQ India)｜宏观定性 |
| A | B 标题带竖线 | https://ex.com/y | — | 2026-12-01 | 路透 |

## 同业样本（1 项）

| 名称 | 出处 | 本地文件 | 日期 | 备注 |
| --- | --- | --- | --- | --- |
| 189 家 | SEC SIC → Fama-French 49 行业 | — |  |  |

## 定性分析审核

- 宏观定性：第 1 轮审核通过
  - **[补充] 第 1 条**：提醒
    - 建议：口径未覆盖经云厂商的采购，见 https://ex.com/z ，暂不作主链。
| 审核里自带的表 | 照留 |
"""


def test_来源清单精简_只删编号路径网址():
    t = materials._compact_sources(_SOURCES)
    assert "snapshots/" not in t and "条事实（如" not in t and "dqindia" not in t
    assert "账本事实（2 项）" in t
    assert "Global Sales" in t and "2026-12-11" in t and "转载页为 DQ India" in t
    assert "SEC SIC → Fama-French 49 行业" in t                    # 出处不是网址的留着
    assert "| A | B 标题带竖线 | https://ex.com/y | — | 2026-12-01 | 路透 |" in t   # 栏数对不上的原样
    for keep in ("报价早于分析时点。", "`em_macro`：未保留原始接口响应（本轮涉及 3 条引用）"):
        assert keep in t
    assert t.endswith(_SOURCES[_SOURCES.index("## 定性分析审核"):])   # 审核全节逐字保留


def test_来源清单精简_认不出的结构原样返回():
    assert materials._compact_sources("随便一段\n| 甲 | 乙 |") == "随便一段\n| 甲 | 乙 |"
    assert materials._compact_sources("") == ""


def test_材料包用精简清单_文件不变(tmp_path):
    d = _run_dir(tmp_path)
    _w(d, "sources.md", _SOURCES)
    t, _ = materials.build_pack(d, _ledger(), date(2026, 12, 1), stage="brief")
    assert "Global Sales" in t and "snapshots/" not in t
    assert (d / "sources.md").read_text(encoding="utf-8") == _SOURCES
