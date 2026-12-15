"""首年已有季报时，门③ 首年营收增速 / 毛利率直接取锚定值（A 股 + 美股，spec 2026-11-17-year1-anchor）。

生益 600183：门③ 批准首年 27.66% / 27.23%，第④步被锚定覆盖为 50.05% / 31.27%，清单、终端、研报按批准值讲，
模型按锚定值算。不联网。"""

from __future__ import annotations

from datetime import date
from decimal import Decimal as D

import pytest

from ir_agent import assume, dcf
from ir_agent.ledger import FactLedger
from tests.test_assume import _anchor_600183, _cal_600183, _two_year_set

AS_OF = date(2026, 10, 21)
G1, M1 = dcf.anchored_year1(fy_rev=426.596379280956, fy_cogs=293.2044922458345, base_rev=284.3113845944)


def _checked(anchor=_anchor_600183(), **kw):
    a, ds = _two_year_set(**kw)
    facts = assume.check(a, 2, ledger=FactLedger(), body="正文", as_of=AS_OF, decomps=ds,
                         base_margin=D("0.2647"), anchor=anchor)
    return a, facts


# ── Task 2 ──

def test_锚定值换算只有一份():
    g, m = assume.anchor_y1_of(_anchor_600183())
    assert (g, m) == (D(str(round(G1, 6))), D(str(round(M1, 6))))
    assert assume.anchor_y1_of(None) is None


def test_synthesize首年取锚定值_三档相同():
    a, _ = _checked()
    for c in assume.Case:
        g, m = assume.synthesize(a, c, D("0.2647"), a.margin_bases)
        assert (g[0], m[0]) == a.anchor_y1
    assert f"{a.anchor_y1[0]:.2%}" == "50.05%" and f"{a.anchor_y1[1]:.2%}" == "31.27%"


def test_无锚定时首年照合成():
    a, _ = _checked(anchor=None)
    assert a.anchor_y1 is None
    g, m = assume.synthesize(a, assume.Case.BASE, D("0.2647"), None)
    assert float(m[0]) == pytest.approx(0.2647 + 0.007, abs=1e-9)


def test_锚定首年三档相同不算不单调():
    _, facts = _checked()
    assert "第 1 年的营收增速合成后不单调" not in facts.text()
    assert "第 1 年的毛利率合成后不单调" not in facts.text()


def test_apply_to写入锚定值_不再报批准与实际不符():
    a, _ = _two_year_set()
    out = assume.apply_to(_cal_600183(), a)
    for c in ("bull", "base", "bear"):
        assert out["judg"]["growth_scen"][c][0] == pytest.approx(G1, abs=1e-6)
        assert out["judg"]["gm_scen"][c][0] == pytest.approx(M1, abs=1e-6)
    inp = {"it": {"sw": 1, "fy_rev": 426.596379280956, "fy_cogs": 293.2044922458345},
           "o": {"基期营业总收入": 284.3113845944}}
    assert dcf._effective_first_year(inp) is not None
    assert dcf._anchor_note(out["judg"], inp) == ""


def test_旧JSON读回无anchor_y1不报错():
    a, _ = _two_year_set()
    b, edits = assume.from_json(assume.to_json(a))
    assert b.anchor_y1 is None and edits == []


# ── Task 3 ──

def _scalar(y1_growth="0.10", with_y1=True):
    rows = []
    for y in (1, 2):
        if y == 1 and not with_y1:
            continue
        g = D(y1_growth) if y == 1 else D("0.08")
        rows.append(assume.Row(driver="growth", year=y, bear=g - D("0.02"), base=g, bull=g + D("0.02"), note="理由"))
        rows.append(assume.Row(driver="gm", year=y, bear=D("0.25"), base=D("0.27"), bull=D("0.29"), note="理由"))
    return assume.AssumptionSet(code="600183", labels=["2026E", "2027E"], rows=rows)


def _check_scalar_set(a, anchor=_anchor_600183()):
    return assume.check(a, 2, ledger=FactLedger(), body="正文", as_of=AS_OF, anchor=anchor)


def test_两标量首年由代码写入锚定值():
    a = _scalar()
    facts = _check_scalar_set(a)
    for drv, v in (("growth", a.anchor_y1[0]), ("gm", a.anchor_y1[1])):
        r = [r for r in a.rows if r.driver == drv and r.year == 1][0]
        assert (r.bear, r.base, r.bull) == (v, v, v) and r.note.startswith("锚定")
    assert any("锚定" in n and "10" in n for n in a.read_notes)
    assert "第 1 年的营收增速三档未拉开" not in facts.text()
    b, edits = assume.from_json(assume.to_json(a))
    assert edits == []                                           # 代码写入不算人工修改


def test_两标量首年未填也不算缺年份():
    a = _scalar(with_y1=False)
    facts = _check_scalar_set(a)
    assert not facts.blocking
    assert [r.year for r in a.rows if r.driver == "growth"] == [1, 2]


def test_两标量无锚定时首年照AI判断():
    a = _scalar()
    _check_scalar_set(a, anchor=None)
    assert [r for r in a.rows if r.driver == "growth" and r.year == 1][0].base == D("0.10")


def _explaining_set(extra_pp=0.0):
    """首年拆解恰好解释锚定值（± extra_pp 个百分点的毛利率）。"""
    a, ds = _two_year_set()
    cap = D(str(round((1 + G1) / 1.01 - 1, 6)))
    spread = D(str(round((M1 - 0.2647) * 100 - 0.5 + extra_pp, 6)))
    for r in a.rows:
        if r.year != 1:
            continue
        v = {"cap": cap, "asp": D("0.01"), "spread": spread, "util": D("0.5")}[r.factor_key]
        r.bear = r.base = r.bull = v
    return a, ds


def test_分解首年拆解解释不了锚定值记问题_不阻断():
    _, facts = _checked()                                # 固件首年合成 6.05%，锚定 50.05%
    assert not facts.blocking
    assert "拆解解释不了锚定值" in facts.text()


def test_分解首年拆解在半个百分点内不记问题():
    for extra, hit in ((0.3, False), (1.0, True)):
        a, ds = _explaining_set(extra)
        facts = assume.check(a, 2, ledger=FactLedger(), body="正文", as_of=AS_OF, decomps=ds,
                             base_margin=D("0.2647"), anchor=_anchor_600183())
        assert ("拆解解释不了锚定值" in facts.text()) is hit, (extra, facts.text())


# ── Task 4 ──

def test_方法论预研提示词写明首年锚定规则与方法():
    from ir_agent import methodology
    p = methodology.build_prompt("电子-元件-印制电路板", "600183")
    for k in ("首年锚定", "已公布季度用实际", "年初至今同比", "三档相同", "锚定说明", "一次性项目"):
        assert k in p, k


def _judg():
    return {"g_stats": (0.1, 0.05, 0.0, 0.2), "gm_stats": (0.25, 0.01, 0.24, 0.27), "gm_hist": [0.2647], "cagr3": 0.1}


def test_判断项提示词给出本公司锚定结果():
    _, ds = _two_year_set()
    p = assume.build_prompt(_judg(), ["2026E", "2027E"], "ctx", decomps=ds, anchor=_anchor_600183())
    assert "50.05%" in p and "31.27%" in p and "锚定说明" in p and "Q1–Q2" in p
    p2 = assume.build_prompt(_judg(), ["2026E", "2027E"], "ctx", decomps=None, anchor=_anchor_600183())
    assert "不用填" in p2
    p0 = assume.build_prompt(_judg(), ["2026E", "2027E"], "ctx", decomps=ds, anchor=None)
    assert "本公司首年锚定结果" not in p0


def test_审核者拿到的填写提示词带锚定():
    import inspect
    from ir_agent import assume_review
    src = inspect.getsource(assume_review.fill_and_review)
    assert "anchor=anchor" in src[src.index("assume.build_prompt("):]


def test_清单首年标锚定():
    a, _ = _checked()
    a.base_margin = D("0.2647")
    md = a.describe()
    assert "2026E（锚定）" in md
    a0, _ = _checked(anchor=None)
    a0.base_margin = D("0.2647")
    assert "（锚定）" not in a0.describe()


def test_审核规则说首年取锚定值():
    from ir_agent import assume_review
    assert "第 1 年取锚定值" in assume_review.RULES and "解释得了锚定值" in assume_review.RULES


def test_清单横幅说首年取锚定值():
    from ir_agent import full
    b = full._anchor_banner(_cal_600183(), ["2026E", "2027E"])
    assert "取锚定值" in b and "不进模型" not in b


# ── 验收发现（生益 2026-11-17 第④步）：回读拿锚定首年与工作簿情景列的原样合成比 ──

def test_回读校验锚定时首年与生效值比_不与原样合成比():
    """实跑：批准首年 0.500455（锚定），工作簿情景列首年 0.50050758528（AI 拆解原样合成），报「本结果不可采信」。
    锚定生效时真正参与估值的是第三小节的生效值，首年应与它比。"""
    judg = {"growth": [0.500455, 0.180283116], "gm": [0.312689, 0.3072319304950495],
            "growth_scen": {}, "gm_scen": {}}
    inp = {"growth": [0.5005075852800001, 0.18028311600000002],
           "gm": [0.3127895903030302, 0.3072319304950495],
           "it": {"sw": 1, "fy_rev": 426.596379280956, "fy_cogs": 293.2044922458345},
           "o": {"基期营业总收入": 284.3113845944}}
    assert dcf._readback_check(judg, inp) == []
    bad = dict(judg, growth=[0.500455, 0.17])                        # 第 2 年真错了照报
    assert any("营收增速" in x and "不可采信" in x for x in dcf._readback_check(bad, inp))
    off = dict(inp, it={"sw": 0})                                    # 锚定没开：首年照常与情景列比
    assert any("营收增速" in x for x in dcf._readback_check(judg, off))


def test_研报提示不把锚定首年当成确定性弱的保留():
    """验收：研报写「首年取值来自锚定而非独立出处，确定性弱于有出处的项目」。锚定值是已公布季度的实际
    加外推，是数据；基期平移是计算说明，也不是弱项 —— 不能并进「不要写得同等确定」那句。"""
    from types import SimpleNamespace
    from ir_agent import full
    a = SimpleNamespace(code="600183", margin_rebased=lambda: True, anchor_y1=(D("0.500455"), D("0.312689")),
                        rows=[], base_values={}, opex_rows=[], steady_rows=[])
    import ir_agent.assume as A
    orig = (A.unverified_labels, A.estimated_labels)
    A.unverified_labels = lambda a: []
    A.estimated_labels = lambda a: []
    try:
        prompt, body = full._assumption_caveats(a)
    finally:
        A.unverified_labels, A.estimated_labels = orig
    assert "同等确定" not in prompt and "保留" not in prompt
    assert "首年取锚定值" in prompt and "数据" in prompt
    a.margin_rebased = lambda: False                       # 只剩锚定：附录不留一个空的「依据核验」标题
    A.unverified_labels = lambda a: []
    A.estimated_labels = lambda a: []
    try:
        prompt, body = full._assumption_caveats(a)
    finally:
        A.unverified_labels, A.estimated_labels = orig
    assert "首年取锚定值" in prompt and body == ""


# ── 终审修复（2026-11-20 独立审查）──

def test_I1_首年填写值被锚定替换时说出来():
    """两标量：人在门③ 前把首年改成 30%，第④步被锚定换成 50.05%，终端与研报一字不提。"""
    a = _scalar(y1_growth="0.30")
    msg = assume.year1_override_note(a, _anchor_600183())
    assert "30.00%" in msg and "50.05%" in msg and "未进模型" in msg
    a2 = _scalar()
    for r in a2.rows:
        if r.year == 1:
            v = dict(growth=D("0.500455"), gm=D("0.312689"))[r.driver]
            r.bear = r.base = r.bull = v
    assert assume.year1_override_note(a2, _anchor_600183()) == ""
    assert assume.year1_override_note(_scalar(), None) == ""


def test_I1_分解首年拆解在容差内不报_超出才报():
    a, _ = _explaining_set(0.3)
    a.base_margin = D("0.2647")
    assert assume.year1_override_note(a, _anchor_600183()) == ""
    a, _ = _two_year_set()
    a.base_margin = D("0.2647")
    assert "未进模型" in assume.year1_override_note(a, _anchor_600183())


def test_I1_第二阶段在check之前取证并进研报():
    import inspect
    from ir_agent import full
    src = inspect.getsource(full.run_valuation)
    assert src.index("_year1_note(") < src.index("facts = assume.check(")   # 2026-12-15：经 _year1_note（先重填基期）


def test_I2_替换记录送到审核者():
    a = _scalar(y1_growth="0.30")
    facts = _check_scalar_set(a)
    assert any("已由锚定值" in p and "填写值" in p for p in facts.problems), facts.problems
    assert not any("AI 填" in p for p in facts.problems)


def test_M1_锚定行不算偏离平衡点():
    a = _scalar()
    _check_scalar_set(a)
    bal = [type("B", (), {"subject": "营收增速", "mid": D("0.10")})()]
    out = assume.check_deviation(a, bal)
    assert not any("第 1 年" in x for x in out), out


def test_M2_清单上锚定行不标没有可核验的依据():
    a = _scalar()
    _check_scalar_set(a)
    md = a.describe()
    line = [l for l in md.splitlines() if l.startswith("| 2026E") and "锚定" in l]
    assert line and "没有可核验的依据" not in line[0]


def test_M3_两标量模式研报提示不说因子拆解():
    from types import SimpleNamespace
    from ir_agent import full
    import ir_agent.assume as A
    a = SimpleNamespace(code="600183", margin_rebased=lambda: False, anchor_y1=(D("0.5"), D("0.3")),
                        rows=[], base_values={}, opex_rows=[], steady_rows=[], _m=lambda: None)
    orig = (A.unverified_labels, A.estimated_labels)
    A.unverified_labels = A.estimated_labels = lambda a: []
    try:
        prompt, _ = full._assumption_caveats(a)
    finally:
        A.unverified_labels, A.estimated_labels = orig
    assert "首年取锚定值" in prompt and "拆解" not in prompt


def test_M5_腾讯返回空数据时降级新浪():
    from ir_agent.sources import quotes
    import json as _j

    class _R:
        def __init__(self, p): self.p = p
        def raise_for_status(self): pass
        def json(self): return self.p

    class _S:
        def get(self, url, params=None, timeout=None):
            if "gtimg" in url:
                return _R({"code": 1, "msg": "param error", "data": {}})
            return _R([{"day": "2026-10-21", "close": "118.990"}])
    assert quotes.close_asof("sh600183", date(2026, 10, 21), session=_S()) == (date(2026, 10, 21), D("118.990"))


# ---- #2c（2026-12-02）：锚定毛利率越出已公布与可比季度范围时标疑点；规则说明随外推方式变化 ----
NV_Q = dict(q_prev_rev=[44062, 46743, 57006, 68127], q_prev_cogs=[17394, 12890, 15157, 17034],
            q_cur_rev=[81615, 96221], q_cur_cogs=[20458, 24079])
OLD_NV = dict(k=2, fy_rev=422901.27, fy_cogs=91878.52, cogs_mode="yoy", one_off=[], **NV_Q)   # 旧规则：78.27%
NEW_NV = dict(k=2, fy_rev=422901.27, fy_cogs=422901.27 * (1 - 0.749561), cogs_mode="ytd_gm", gm_ytd=0.749561,
              one_off=[dict(q=1, gm=0.605238, rest_gm=0.737712, cur_gm=0.749335)], **NV_Q)
DESAY = dict(k=2, fy_rev=331.2794476735531, fy_cogs=272.3178470640971, cogs_mode="yoy", one_off=[],
             q_prev_rev=[67.9196, 78.5226, 76.9233, 102.2063], q_prev_cogs=[53.9822, 62.6923, 62.6864, 84.1289],
             q_cur_rev=[64.9518, 84.0577], q_cur_cogs=[52.8731, 67.7105])


def test_锚定毛利率越界时给疑点():
    s = dcf.anchor_range_doubt(OLD_NV)
    assert "78.27%" in s and "73.41%" in s and "75.00%" in s, s
    assert "Q1–Q2" in s and "Q3–Q4" in s


def test_新规则下NV不越界_德赛西威季节性下滑不误报():
    assert dcf.anchor_range_doubt(NEW_NV) == ""
    assert dcf.anchor_range_doubt(DESAY) == ""


def test_缺季度数据或无锚定时不给疑点():
    assert dcf.anchor_range_doubt(None) == ""
    assert dcf.anchor_range_doubt({"k": 2, "fy_rev": 1.0, "fy_cogs": 0.5}) == ""


def test_规则说明随外推方式变化():
    t = assume.anchor_rule_text(NEW_NV)
    assert "按本年已公布季度毛利率" in t and "74.96%" in t and "一次性项目" in t and "60.52%" in t
    assert "年初至今同比" in assume.anchor_rule_text(OLD_NV)
    assert "8-K" in assume.anchor_rule_text({**OLD_NV, "k": 3, "cur_src": ["10-Q", "10-Q", "8-K"]})


def _nv_cal(it):
    return {"interim": {"label": "前 2 个季度", **it}, "periods": {"annual": ["FY2026"], "proj": []},
            "rev": {"FY2026": 215938.0}}


def test_anchor_from_cal带上外推方式与季度数():
    a = assume.anchor_from_cal(_nv_cal(NEW_NV))
    assert a["cogs_mode"] == "ytd_gm" and a["one_off"][0]["q"] == 1
    assert a["q_cur_rev"] == NV_Q["q_cur_rev"] and a["q_prev_cogs"] == NV_Q["q_prev_cogs"]


def test_越界疑点与外推方式进横幅():
    from ir_agent import full
    b = full._anchor_banner(_nv_cal(OLD_NV), ["FY2027"])
    assert "超出已公布与可比季度的范围" in b
    b2 = full._anchor_banner(_nv_cal(NEW_NV), ["FY2027"])
    assert "按本年已公布季度毛利率" in b2 and "超出" not in b2


def test_越界疑点与外推方式进审核者事实():
    from types import SimpleNamespace
    from ir_agent import assume_review
    a = SimpleNamespace(margin_bases={}, code="NVDA")
    text = "\n".join(assume_review._anchor_lines(a, assume.anchor_from_cal(_nv_cal(OLD_NV))))
    assert "超出已公布与可比季度的范围" in text
    text2 = "\n".join(assume_review._anchor_lines(a, assume.anchor_from_cal(_nv_cal(NEW_NV))))
    assert "按本年已公布季度毛利率" in text2


def test_锚定规则与疑点由同一函数给研报():
    rule, doubt = dcf.anchor_report_bits(_nv_cal(OLD_NV))
    assert "年初至今同比" in rule and "超出已公布与可比季度的范围" in doubt
    rule2, doubt2 = dcf.anchor_report_bits(_nv_cal(NEW_NV))
    assert "按本年已公布季度毛利率" in rule2 and doubt2 == ""
    assert dcf.anchor_report_bits({"interim": None}) == ("", "")


def test_越界疑点与外推方式进研报附录():
    from types import SimpleNamespace
    from ir_agent import full
    a = SimpleNamespace(rows=[], margin_bases={}, anchor_y1=(D("0.95"), D("0.75")), code="NVDA", decomps=None,
                        margin_rebased=lambda: False)
    rule, doubt = dcf.anchor_report_bits(_nv_cal(OLD_NV))
    line, md = full._assumption_caveats(a, anchor_doubt=doubt, anchor_rule=rule)
    assert "超出已公布与可比季度的范围" in md and "年初至今同比" in line
    assert "78.27%" not in line                       # 进提示词的那句不带数字



# ---- #3（2026-12-02）：首年因子按真实判断填，对不上锚定值时写锚定说明，不凑数 ----
def test_分解模式锚定提示要求不凑数并写锚定说明():
    p = assume._anchor_prompt(_anchor_600183(), decomposed=True)
    assert "不要扭曲因子去凑" in p and "锚定说明:" in p and "真实判断" in p
    assert "能解释锚定值" not in p


@pytest.mark.parametrize("colon", [":", "："])
def test_解析锚定说明行(colon):
    got = assume.anchor_explain_of(f"假设: x\n锚定说明{colon} 去年 Q1 有存货减值，锚定偏高\n其他")
    assert got == "去年 Q1 有存货减值，锚定偏高"


def test_首年合成对不上时问题文字带上填写者说明():
    a, _ = _explaining_set(1.0)
    a.anchor_y1 = assume.anchor_y1_of(_anchor_600183())
    a.anchor_explain = "去年 Q1 有存货减值，锚定偏高"
    out = assume._anchor_split_problems(a, D("0.2647"))
    assert out and "填写者说明：去年 Q1 有存货减值" in out[0]


def test_没写说明时问题文字写明没有说明():
    a, _ = _explaining_set(1.0)
    a.anchor_y1 = assume.anchor_y1_of(_anchor_600183())
    out = assume._anchor_split_problems(a, D("0.2647"))
    assert out and "填写者没有说明差在哪" in out[0]


def test_锚定说明随清单落盘读回_旧JSON缺键按空串():
    a, _ = _two_year_set()
    a.anchor_explain = "说明甲"
    d = assume.to_json(a)
    assert d["anchor_explain"] == "说明甲"
    back, _ = assume.from_json(d)
    assert back.anchor_explain == "说明甲"
    d.pop("anchor_explain")
    assert assume.from_json(d)[0].anchor_explain == ""


def test_parse读出锚定说明且该行不干扰因子解析():
    _, ds = _two_year_set()
    rows = {"产能": ("1%", "5%", "9%"), "单价": ("0%", "1%", "2%"), "价差": ("0", "0.5", "1"),
            "稼动率摊薄": ("-0.2", "0.2", "0.5")}
    body = "\n".join(f"假设: {k} | 第{y}年 | {lo} | {mid} | {hi} | 理由 「依据原文」"
                     for y in (1, 2) for k, (lo, mid, hi) in rows.items())
    plain = assume.parse(body, 2, decomps=ds)
    a = assume.parse(body + "\n锚定说明：去年 Q1 有存货减值，锚定偏高", 2, decomps=ds)
    assert a.anchor_explain == "去年 Q1 有存货减值，锚定偏高"
    assert [(r.factor_key, r.year, r.base) for r in a.rows] == [(r.factor_key, r.year, r.base) for r in plain.rows]
    assert a.read_notes == plain.read_notes


# ---- 终审修复（2026-12-02）----
def _plain_a():
    from types import SimpleNamespace
    return SimpleNamespace(rows=[], margin_bases={}, anchor_y1=(D("0.95"), D("0.75")), code="NVDA",
                           decomps=None, margin_rebased=lambda: False)


def test_越界疑点那句进研报撰写提示词():
    from ir_agent import full
    rule, doubt = dcf.anchor_report_bits(_nv_cal(OLD_NV))
    line, _ = full._assumption_caveats(_plain_a(), anchor_doubt=doubt, anchor_rule=rule)
    assert "超出已公布与可比季度的范围" in line and "待核对" in line


def test_批准值与锚定值一致时不留只有规则的警示附录():
    from ir_agent import full
    rule, doubt = dcf.anchor_report_bits(_nv_cal(NEW_NV))
    assert rule and not doubt
    _, md = full._assumption_caveats(_plain_a(), anchor_note="", anchor_rule=rule)
    assert md == ""


def test_deviation_two_scalar_anchored_compares_year2():
    """两标量 + 锚定：平衡点对应第 2 年；第 1 年锚定行照旧跳过，第 2 年照常比。"""
    a = _scalar()
    _check_scalar_set(a)
    bal = [type("B", (), {"subject": "营收增速", "mid": D("0.20")})()]
    out = assume.check_deviation(a, bal)
    assert len(out) == 1 and out[0].startswith("第 2 年"), out
