import pytest

from ir_agent import sentences as S

def _texts(t): return [s.text for s in S.split(t)]

def test_往返不变():
    t = "第一句。第二句！\n\n格式行: 无句号\n最后一句？ "
    assert "".join(s.text + s.sep for s in S.split(t)) == t

def test_中文句末与换行():
    assert _texts("甲。乙！丙？\n丁") == ["甲。", "乙！", "丙？", "丁"]

def test_不切引号占位符URL小数缩写():
    t = "「收入增长。利润下滑。」——年报 [[industry.revenue_yoy@2025FY]] 达 3.5%，见 https://a.com/x.html 。U.S. market grew. Next."
    assert _texts(t) == ["「收入增长。利润下滑。」——年报 [[industry.revenue_yoy@2025FY]] 达 3.5%，见 https://a.com/x.html 。",
                         "U.S. market grew.", "Next."]

def test_格式行无句末标点整行一句():
    assert _texts("因子: 出货量 | 万台\n常量: 0.3") == ["因子: 出货量 | 万台", "常量: 0.3"]

def test_编号与剥号():
    n = S.numbered("甲。乙。")
    assert n == "[S1] 甲。[S2] 乙。" and S.strip_labels(n) == "甲。乙。"

def test_补丁解析_含分组():
    ps, bad = S.parse_patches("[五力·买方]\n改 S2: 新乙。\n删 S3\n增 S1后: 插入。\n增 末尾: 尾。\n乱写一行")
    assert [(p.op, p.target, p.group) for p in ps] == [("改", 2, "五力·买方"), ("删", 3, "五力·买方"),
                                                     ("增", 1, "五力·买方"), ("增", None, "五力·买方")]
    assert bad == ["无法识别的补丁行：乱写一行"]

def test_补丁解析_全角冒号与空行():
    ps, bad = S.parse_patches("\n改 S2：新乙。\n\n")
    assert ps == [S.Patch("改", 2, "新乙。")] and bad == []

def test_只改点名句_其余一字不变():
    a = S.apply("甲。乙。丙。", [S.Patch("改", 2, "新乙。")], named={2}, allow_append=False)
    assert a.text == "甲。新乙。丙。" and a.rejected == [] and a.touched == {2}

def test_改未点名的句子被拒():
    a = S.apply("甲。乙。", [S.Patch("改", 1, "新甲。")], named={2}, allow_append=False)
    assert a.text == "甲。乙。" and "S1 未被点名" in a.rejected[0]

def test_越界句号被拒():
    a = S.apply("甲。", [S.Patch("删", 9)], named={9}, allow_append=False)
    assert a.text == "甲。" and "S9 不存在" in a.rejected[0]

def test_增末尾需要新增许可():
    assert S.apply("甲。", [S.Patch("增", None, "尾。")], named=set(), allow_append=False).rejected
    assert S.apply("甲。", [S.Patch("增", None, "尾。")], named=set(), allow_append=True).text == "甲。尾。"

def test_同句多次以最后一条为准_改出两句按两句():
    a = S.apply("甲。乙。", [S.Patch("改", 2, "错。"), S.Patch("改", 2, "新一。新二。")], named={2}, allow_append=False)
    assert _texts(a.text) == ["甲。", "新一。", "新二。"] and a.old_to_new[2] == [2, 3]

def test_删除后重新编号():
    a = S.apply("甲。乙。丙。", [S.Patch("删", 2)], named={2}, allow_append=False)
    assert a.text == "甲。丙。" and a.old_to_new == {1: [1], 2: [], 3: [2]}

def test_增在某句后_保留换行():
    a = S.apply("甲。\n乙。\n", [S.Patch("增", 1, "插。")], named={1}, allow_append=False)
    assert a.text == "甲。\n插。\n乙。\n" and a.old_to_new == {1: [1], 2: [3]}

def test_片段定位():
    assert S.locate("毛利率上升。份额扩大。", "「份额扩大」") == [2]
    assert S.locate("毛利率上升。", "完全无关") == []

def test_改前改后对照():
    old = "甲。乙。丙。"
    a = S.apply(old, [S.Patch("改", 2, "新乙。"), S.Patch("删", 3)], named={2, 3}, allow_append=False)
    out = S.before_after(old, a)
    assert "改前" in out and "改后" in out
    assert "乙。" in out and "新乙。" in out
    assert "S3→" in out and "S1→S1" in out


def _unnamed_kept(old, a, unnamed):
    o = S.split(old)
    n = [s.text for s in S.split(a.text)]
    for k in unnamed:
        assert len(a.old_to_new[k]) == 1
        assert n[a.old_to_new[k][0] - 1] == o[k - 1].text


def test_改写无句末标点补句号_未点名句不被吞():
    old = "甲。乙。丙。"
    a = S.apply(old, [S.Patch("改", 2, "新乙")], named={2}, allow_append=False)
    assert a.text == "甲。新乙。丙。" and a.old_to_new == {1: [1], 2: [2], 3: [3]}
    _unnamed_kept(old, a, [1, 3])


def test_增在某句后无句末标点补句号():
    old = "甲。乙。丙。"
    a = S.apply(old, [S.Patch("增", 1, "插入")], named={1}, allow_append=False)
    assert a.text == "甲。插入。乙。丙。" and a.old_to_new == {1: [1], 2: [3], 3: [4]}
    _unnamed_kept(old, a, [1, 2, 3])


def test_增末尾接在无句号格式行后另起一行():
    old = "因子: 出货量\n常量: 0.3"
    a = S.apply(old, [S.Patch("增", None, "尾。")], named=set(), allow_append=True)
    assert a.text == "因子: 出货量\n常量: 0.3\n尾。" and a.old_to_new == {1: [1], 2: [2]}
    _unnamed_kept(old, a, [1, 2])


def test_URL后紧跟中文标点仍断句():
    ss = S.split("详见https://a.com/x.html。下一句。再一句。")
    assert [s.text for s in ss] == ["详见https://a.com/x.html。", "下一句。", "再一句。"]


def test_未闭合双方括号不吞后文():
    t = "甲。[[a.b 乙。\n丙。丁。"
    ss = S.split(t)
    assert [s.text for s in ss] == ["甲。", "[[a.b 乙。", "丙。", "丁。"]
    assert "".join(s.text + s.sep for s in ss) == t


# ---- 待人工裁决标记（Task 7 fix 1）----
MK = "【待人工裁决：争议记录_m.md#乙】"


def test_标记紧跟句末_留在前一句():
    t = f"甲。乙。{MK}丙。"
    ss = S.split(t)
    assert [s.text for s in ss] == ["甲。", f"乙。{MK}", "丙。"]
    assert "".join(s.text + s.sep for s in ss) == t


def test_标记在全稿末尾_留在最后一句():
    t = f"甲。乙。{MK}"
    ss = S.split(t)
    assert [s.text for s in ss] == ["甲。", f"乙。{MK}"]
    assert "".join(s.text + s.sep for s in ss) == t


def test_删除带标记的句子_被拒():
    t = f"甲。乙。{MK}丙。"
    a = S.apply(t, [S.Patch("删", 2)], named={2}, allow_append=False)
    assert a.text == t
    assert any("待人工裁决标记，不得删除" in r for r in a.rejected)


def test_改带标记的句子_补回原标记():
    t = f"甲。乙。{MK}丙。"
    a = S.apply(t, [S.Patch("改", 2, "乙改。")], named={2}, allow_append=False)
    assert a.text == f"甲。乙改。{MK}丙。" and not a.rejected
    b = S.apply(t, [S.Patch("改", 2, f"乙改。{MK}")], named={2}, allow_append=False)
    assert b.text == a.text


def test_删段末句_保留段落换行():
    t = "## 二、经营\n\n收入增长。利润下滑。\n\n## 三、风险"
    a = S.apply(t, [S.Patch("删", 3)], named={3}, allow_append=False)
    assert a.text == "## 二、经营\n\n收入增长。\n\n## 三、风险"
    assert a.old_to_new == {1: [1], 2: [2], 3: [], 4: [3]}


def test_删行末句_保留行内换行():
    t = "- 论断：A。B\n- 依据：C。"
    a = S.apply(t, [S.Patch("删", 2)], named={2}, allow_append=False)
    assert a.text == "- 论断：A。\n- 依据：C。"
    assert a.old_to_new == {1: [1], 2: [], 3: [2]}


def test_删整段唯一句_不多出空行():
    t = "甲。\n\n乙。\n\n丙。"
    a = S.apply(t, [S.Patch("删", 2)], named={2}, allow_append=False)
    assert a.text == "甲。\n\n丙。"


def test_删末句后再增_不重复换行():
    t = "甲。乙。\n\n丙。"
    a = S.apply(t, [S.Patch("删", 2), S.Patch("增", 2, "新。")], named={2}, allow_append=False)
    assert a.text == "甲。新。\n\n丙。"


def test_删末句修复后_往返与空补丁不变():
    for t in ("## 二、经营\n\n收入增长。利润下滑。\n\n## 三、风险", "- 论断：A。B\n- 依据：C。"):
        assert "".join(s.text + s.sep for s in S.split(t)) == t
        assert S.apply(t, [], named=set(), allow_append=False).text == t


# ---- 数字声明制（spec 2026-12-07 §5）：断句、补丁遇到 ⟨⟩ 与形近标签不出错 ----
def test_断句不被标签打断():
    assert [s.text for s in S.split("毛利率 ⟨29.9%⟩。下一句。")] == ["毛利率 ⟨29.9%⟩。", "下一句。"]
    assert [s.text for s in S.split("毛利率 <29.9%>。下一句。")] == ["毛利率 <29.9%>。", "下一句。"]


def test_补丁行带标签正常应用():
    ps, bad = S.parse_patches("改 S1: 毛利率 ⟨30.1%⟩。")
    assert bad == [] and ps[0].text == "毛利率 ⟨30.1%⟩。"
    a = S.apply("毛利率 ⟨29.9%⟩。下一句。", ps, named={1}, allow_append=False)
    assert a.text == "毛利率 ⟨30.1%⟩。下一句。"


# ---- 2026-12-13 格式行整行替换（审核分工重整 D2）----

ROW = "假设: 稳态销售及管理费用率 | 稳态 | 35.0% | 33.0% | 31.8% | 理由：甲。依据：乙。\n"


def test_格式行改写丢了行头_拒绝且原行保留():          # ADBE-1210 S101 亲改
    from ir_agent import sentences as S
    ap = S.apply(ROW, [S.Patch("改", 1, "理由：简报称费用端是利润率下行风险。", "")],
                 named={1}, allow_append=False)
    assert ap.rejected and "格式行" in ap.rejected[0]
    assert "假设: 稳态销售及管理费用率 | 稳态 | 35.0%" in ap.text


def test_格式行竖线变少_拒绝():
    from ir_agent import sentences as S
    ap = S.apply(ROW, [S.Patch("改", 1, "假设: 稳态销售及管理费用率 | 稳态 | 35.0% 理由：丙。", "")],
                 named={1}, allow_append=False)
    assert ap.rejected and "35.0% | 33.0%" in ap.text


def test_格式行整行改写_生效():
    from ir_agent import sentences as S
    new = "假设: 稳态销售及管理费用率 | 稳态 | 35.0% | 33.0% | 31.8% | 理由：丙。"
    ap = S.apply(ROW, [S.Patch("改", 1, new, "")], named={1}, allow_append=False)
    assert not ap.rejected and "理由：丙。" in ap.text


def test_普通句子改写_不受影响():
    from ir_agent import sentences as S
    ap = S.apply("甲。乙。", [S.Patch("改", 1, "丙。", "")], named={1}, allow_append=False)
    assert not ap.rejected and ap.text == "丙。乙。"


def test_表格行不算格式行():                           # 行首没有「关键词：」
    # 2026-12-15 审查 3.6：表格行有自己的守卫 —— 改成普通句被拒（说的是「表格行」不是「格式行」），
    # 要换掉整行走「删 + 增」
    from ir_agent import sentences as S
    ap = S.apply("| 甲 | 乙 |\n", [S.Patch("改", 1, "丙。", "")], named={1}, allow_append=False)
    assert ap.rejected and "表格行" in ap.rejected[0] and "格式行" not in ap.rejected[0]
    ap = S.apply("| 甲 | 乙 |\n", [S.Patch("删", 1, "", ""), S.Patch("增", 1, "丙。", "")],
                 named={1}, allow_append=False)
    assert not ap.rejected and "丙。" in ap.text and "| 甲 |" not in ap.text


def test_删格式行_不受这条规则影响():
    from ir_agent import sentences as S
    ap = S.apply(ROW + "丁。", [S.Patch("删", 1, "", "")], named={1}, allow_append=False)
    assert not ap.rejected


# ---- 2026-12-14 ADBE-1213：「覆盖」与「未覆盖」可以互换行头 ----
# 撰写者两轮、审核者亲改都写「改 S14: 未覆盖: 价格 | …」，三次被「行头和各栏都保留」拒掉，
# 第二审核者看到原句判「仍致命」。两种都是覆盖声明，换行头是正当改法。

COVER = "覆盖: 价格 | 创意增速\n"
UNCOVER = "未覆盖: 价格 | 资料没有同口径单价、实现价格或客单价，无法因子化；价格影响只体现在板块增速里"


def test_覆盖改成未覆盖_生效():
    from ir_agent import sentences as S
    ap = S.apply(COVER, [S.Patch("改", 1, UNCOVER, "")], named={1}, allow_append=False)
    assert not ap.rejected and ap.text.startswith("未覆盖: 价格 | 资料没有")


def test_未覆盖改成覆盖_生效():
    from ir_agent import sentences as S
    ap = S.apply(UNCOVER + "\n", [S.Patch("改", 1, "覆盖: 价格 | 价格拖累", "")],
                 named={1}, allow_append=False)
    assert not ap.rejected and ap.text.startswith("覆盖: 价格 | 价格拖累")


def test_覆盖改成未覆盖但没有竖线_仍拒绝():
    from ir_agent import sentences as S
    ap = S.apply(COVER, [S.Patch("改", 1, "未覆盖: 价格，资料没有单价", "")],
                 named={1}, allow_append=False)
    assert ap.rejected and ap.text == COVER


def test_覆盖改成别的行头_仍拒绝_说明里点出可互换():
    from ir_agent import sentences as S
    ap = S.apply(COVER, [S.Patch("改", 1, "陷阱: 价格 | 创意增速不是价格", "")],
                 named={1}, allow_append=False)
    assert ap.rejected and ap.text == COVER
    assert "未覆盖" in ap.rejected[0]


# ---- 2026-12-14 ADBE-1213：有序列表序号「1.」不单独成句 ----

def test_有序列表序号与条目同句():
    from ir_agent import sentences as S
    t = "风险如下。\n\n1. **营收增速（方向下调）。** 竞争加剧。\n12. 毛利率回落。\n- 3. 费用率上行。\n"
    texts = [s.text for s in S.split(t)]
    assert texts[1] == "1. **营收增速（方向下调）。**"
    assert "12. 毛利率回落。" in texts and "- 3. 费用率上行。" in texts
    assert "".join(s.text + s.sep for s in S.split(t)) == t


def test_英文句末的数字照旧断句():
    from ir_agent import sentences as S
    assert [s.text for s in S.split("Revenue grew 5. Margin fell.")] == ["Revenue grew 5.", "Margin fell."]


# ── 2026-12-15 审查 3.5：格式行前缀只定义一处，守卫与解析器判定一致 ──
from ir_agent import lineparse as _LP                   # noqa: E402


@pytest.mark.parametrize("line, key", [
    ("1. 传导: a | b | c", "传导"), ("2、假设: x | 1", "假设"), ("3) 假设: x | 1", "假设"),
    ("一、假设: x | 1", "假设"), ("`假设: x | 1`", "假设"), ("**假设**: x | 1", "假设"),
    ("  - 假设: x | 1", "假设"),
])
def test_格式行前缀两边一致(line, key):
    assert _LP.keyed(key).search(line)
    assert S._row_head(line)[0] == key


def test_无竖线关键词行不是格式行():
    assert S._row_head("注：甲。乙。") is None


# ── 2026-12-15 审查 3.6（甲方案）：格式行与表格行整行一句 ──
_ROW_CASES = [
    ("假设: 营收 | 第1年 | 5% | 6% | 7% | 理由一。依据[[revenue@2025FY]]\n下一段。",
     ["假设: 营收 | 第1年 | 5% | 6% | 7% | 理由一。依据[[revenue@2025FY]]", "下一段。"]),
    ("| 指标 | 值。 | 说明 |\n", ["| 指标 | 值。 | 说明 |"]),
    ("注：甲。乙。", ["注：甲。", "乙。"]),
    ("A | B 两种口径。下一句。", ["A | B 两种口径。", "下一句。"]),
    ("x。\n假设: a | 1。2", ["x。", "假设: a | 1。2"]),
    ("1. 传导: a。b | c。\n  | x | y。 |\n正文一。正文二。",
     ["1. 传导: a。b | c。", "| x | y。 |", "正文一。", "正文二。"]),
]


@pytest.mark.parametrize("text, want", _ROW_CASES)
def test_格式行与表格行整行一句(text, want):
    assert [s.text for s in S.split(text)] == want


@pytest.mark.parametrize("text, _w", _ROW_CASES)
def test_整行一句往返不变(text, _w):
    assert "".join(s.text + s.sep for s in S.split(text)) == text


def test_提示词说明表格行整行一句():
    from ir_agent import review_prompts as RP
    assert "表格行" in RP.REVIEW_NOTE


# ── 2026-12-15 审查 3.6/3.11：补丁不给行补句号；表格行守卫；拒绝信息给出删 + 增 ──
def _ap(text, patch, k=1):
    ps, bad = S.parse_patches(patch)
    assert not bad
    return S.apply(text, ps, named={k}, allow_append=False)


def test_改表格行不补句号():
    ap = _ap("| a | b |\n正文。", "改 S1: | a | c |")
    assert not ap.rejected and ap.text.startswith("| a | c |\n")


def test_改格式行不补句号():
    ap = _ap("假设: 营收 | 第1年 | 1 | 2 | 3 | 理由。\n正文。", "改 S1: 假设: 营收 | 第1年 | 1 | 2 | 3 | 理由")
    assert not ap.rejected and ap.text.startswith("假设: 营收 | 第1年 | 1 | 2 | 3 | 理由\n")


def test_表格行改成无竖线被拒():
    ap = _ap("| a | b |\n正文。", "改 S1: 普通一句。")
    assert ap.rejected and "表格行" in ap.rejected[0] and "| a | b |" in ap.text


def test_格式行守卫拒绝给删加增的改法():
    ap = _ap("假设: 营收 | 第1年 | 1 | 2 | 3 | 理由。\n正文。", "改 S1: 常量: x | 1 | 出处")
    assert ap.rejected and "删 S1，再 增 S1后:" in ap.rejected[0]


def test_普通句改成表格行照收():
    ap = _ap("正文。\n下一句。", "改 S1: | a | b |")
    assert not ap.rejected and ap.text.startswith("| a | b |\n")


# ── 2026-12-15 终审 I1：只在行首免补句号；行中改 / 增成「行」照旧补「。」，不吞下一句 ──
def test_行中句改成格式行_照旧补句号不粘下一句():
    ap = _ap("甲。乙。丙。", "改 S2: 结论: a | b", k=2)
    assert ap.text == "甲。结论: a | b。丙。" and ap.old_to_new[3] == [3]


def test_行中句后增表格行_不吞下一句():
    ps, _ = S.parse_patches("增 S1后: | x | y |")
    ap = S.apply("甲。乙。", ps, named={1}, allow_append=False)
    assert "乙。" in ap.text and ap.old_to_new[2]


def test_末尾增格式行_另起一行():
    ps, _ = S.parse_patches("增 末尾: 结论: a | b")
    ap = S.apply("正文。", ps, named=set(), allow_append=True)
    assert ap.text == "正文。\n结论: a | b"
    assert [s.text for s in S.split(ap.text)] == ["正文。", "结论: a | b"]


# ── 2026-12-15 推迟次要 #7–#11 ──
def test_文首空行时首行格式行也整行一句_7():
    t = "\n结论: a | 甲。乙\n后。"
    assert [s.text.strip() for s in S.split(t)] == ["结论: a | 甲。乙", "后。"]
    assert "".join(s.text + s.sep for s in S.split(t)) == t


def test_文首空行无格式行时断句照旧_7():
    assert [s.text.strip() for s in S.split("\n\n甲。乙。")] == ["甲。", "乙。"]


def test_单行超长切句是线性耗时_8():
    import time
    t0 = time.perf_counter()
    n = len(S.split("甲。" * 120000))          # 改前单行约 7 秒（平方级），多行同量约 0.2 秒
    assert n == 120000 and time.perf_counter() - t0 < 1.0


def test_引号里的竖线不算_9():
    assert _LP.row_head("建议：中「a | b」说明。") is None
    assert _LP.row_head("假设: x | 1「a | b」") == "假设"
    assert [s.text for s in S.split("建议：中「a | b」说明。下一句。")] == ["建议：中「a | b」说明。", "下一句。"]


def test_带待裁决标记的格式行被拒时不提示删_10():
    mark = "【待人工裁决：争议记录_x.md#1】"
    ap = _ap(f"假设: 营收 | 第1年 | 1 | 2 | 3 | 理由{mark}\n正文。", "改 S1: 常量: x | 1 | 出处")
    assert ap.rejected and "删 S" not in ap.rejected[0]


def test_行中以竖线开头的句子不按表格行守_11():
    ap = _ap("甲。| a | 乙。", "改 S2: 普通。", k=2)
    assert not ap.rejected


# ── 2026-12-18 F、G ──
def test_守卫数竖线不算引号里的_F():
    ap = _ap("假设: 营收 | 第1年 | 1 | 2 | 3 | 理由\n正文。", "改 S1: 假设: 营收 | 理由「a | b | c | d | e」")
    assert ap.rejected and "格式行" in ap.rejected[0]


def test_落单引号不吞竖线_G():
    assert _LP.row_head("假设: 「营收 | 第1年 | 1 | 2 | 3 | 依据「年报」") == "假设"


# ── 标题行与粗体收尾（2026-12-21 NVDA-1221：重复的「## 风险提示。」审核者亲改也改不掉 ——
#    标题被当成普通句，每次改写都补上「。」；「**综合区间。**」在「。」处切开，改写后粗体残缺）──
def _hp(text, raw, named):
    ps, bad = S.parse_patches(raw)
    assert not bad
    return S.apply(text, ps, named=set(named), allow_append=False)


def test_改标题不补句号():
    r = _hp("甲。\n\n## 风险提示。\n\n乙。", "改 S2: ## 风险提示", {2})
    assert r.text == "甲。\n\n## 风险提示\n\n乙。" and not r.rejected


def test_标题里的句号不断句():
    assert [s.text for s in S.split("## 一。二\n甲。")] == ["## 一。二", "甲。"]


@pytest.mark.parametrize("new", ["这个区间不是目标价。", "### 风险提示", "#风险提示"])
def test_标题只能改成同级标题(new):
    r = _hp("甲。\n## 风险提示\n乙。", f"改 S2: {new}", {2})
    assert r.text == "甲。\n## 风险提示\n乙。"
    assert "标题" in r.rejected[0] and "删 S2" in r.rejected[0]


def test_标题可以删_可以增():
    assert _hp("甲。\n## 旧\n乙。", "删 S2", {2}).text == "甲。\n乙。"
    assert "## 新\n乙。" in _hp("甲。\n乙。", "增 S1后: ## 新", {1}).text


def test_粗体收尾归上一句():
    t = "**综合区间。** 下端取甲。上端取乙。"
    assert [s.text for s in S.split(t)] == ["**综合区间。**", "下端取甲。", "上端取乙。"]
    assert [s.text for s in S.split("**对账。**\n甲。")] == ["**对账。**", "甲。"]
    assert [s.text for s in S.split("甲。**重点**在乙。")] == ["甲。", "**重点**在乙。"]   # 后一个粗体的开头不吞


def test_改粗体小标题与其后的句子_粗体完整():
    t = "**综合区间。** 下端取甲。"
    assert _hp(t, "改 S2: 下端取乙。", {2}).text == "**综合区间。** 下端取乙。"
    assert _hp(t, "改 S1: **估值区间。**", {1}).text == "**估值区间。** 下端取甲。"
    assert _hp("甲。", "改 S1: **重点**", {1}).text == "**重点**。"


@pytest.mark.parametrize("t", ["## 一\n\n甲。**乙。** 丙\n| a | b。 |\n## 二。\n", "**「甲。」** 乙。", "# 一\n## 二\n**三。**",
                               "##\n甲", "#标签 甲。乙", "**未闭合。 甲。", "  ## 缩进\n甲。"])
def test_含标题粗体的全文往返不变(t):
    assert "".join(s.text + s.sep for s in S.split(t)) == t
    assert S.apply(t, [], named=set(), allow_append=False).text == t


def test_带待裁决标记的标题改写后标记仍在():
    r = _hp("甲。\n## 风险提示。【待人工裁决：争议记录_研报正文.md#第1条】\n乙。", "改 S2: ## 风险提示", {2})
    assert "## 风险提示【待人工裁决：争议记录_研报正文.md#第1条】" in r.text


def test_回放审核者亲改_只剩一个标题():
    t = "这是区间。\n\n## 风险提示。\n\n## 风险提示。\n\n以下风险。"
    r = _hp(t, "改 S2: ## 风险提示\n删 S3\n增 S1后: 这个区间不是目标价。", {1, 2, 3})
    assert not r.rejected
    assert [x for x in r.text.splitlines() if "风险提示" in x] == ["## 风险提示"]
    assert "这个区间不是目标价。" in r.text


def test_行首句改成标题_同一行后面的句子另起一行():
    """终审 I2：标题不补「。」后，后面的句子粘进标题，句号对应与争议标记一起丢。"""
    m = "【待人工裁决：争议记录_X.md#第1条】"
    r = _hp(f"甲段。乙句。{m}丙。\n丁。", "改 S1: ## 风险提示", {1})
    assert r.text == f"## 风险提示\n乙句。{m}丙。\n丁。"
    assert r.old_to_new[2] == [2] and r.old_to_new[3] == [3]
    assert _hp("甲。乙。", "改 S1: 假设: 增速 | 第1年 | 5%", {1}).text == "假设: 增速 | 第1年 | 5%\n乙。"
    assert _hp("甲。", "改 S1: ## 标题", {1}).text == "## 标题"


# ── 2026-12-22 Haiku 改稿试跑：「差异有两点：。」「……收敛判断；。」 ──
@pytest.mark.parametrize("old,new", [
    ("差异有三点：", "差异有两点："),
    ("- 更信 DCF 与蒙特卡洛；", "- 更信 DCF，蒙特卡洛只反映历史波动；"),
])
def test_原句以冒号分号收尾_改后同样收尾_不再补句号(old, new):
    t = f"第一句。\n{old}\n- 后一条。\n"
    k = next(i for i, s in enumerate(S.split(t), 1) if s.text.strip() == old)
    got = S.apply(t, [S.Patch("改", k, new)], named={k}, allow_append=False).text
    assert got == t.replace(old, new)
    assert len(S.split(got)) == len(S.split(t))                 # 切句边界没变，后面的句号不错位


def test_原句以句号收尾_改成分号收尾_仍补句号():
    got = S.apply("甲。乙。", [S.Patch("改", 1, "甲变了；")], named={1}, allow_append=False).text
    assert got == "甲变了；。乙。" and len(S.split(got)) == 2     # 同一行里不补就会和下一句粘成一句
