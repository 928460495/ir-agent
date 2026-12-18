import pytest

from ir_agent import numcheck as N


def test_豁免_占位符年份期间句号代码章节序号():
    t = "[[revenue@2025FY]] 2025年 2025Q3 2026-09-04 [S12] 600183 第 3 节 （1） CR5 沪深300 增长 4.3"
    assert N.numbers(t) == ["4.3"]


def test_千分位与全角():
    assert N.numbers("营收 1,099 亿，毛利率 ４８.７９%") == ["1099", "48.79"]


def test_互认_中文整数与万亿后缀():
    assert N.has_number("预计规模达十二万亿元", "12")
    assert N.has_number("产能两千吨", "2000")
    assert N.has_number("一千二百家门店", "1200")
    assert N.has_number("第五轮", "5")
    assert not N.has_number("十二万亿", "13")


def test_找不到的数字():
    out = N.check("出货 ⟨78 万台⟩", ["出货约 77 万台"], sentence_id=3)
    assert [(i.sentence_id, i.text, i.kind) for i in out] == [(3, "78", "数字找不到")]


def test_算式_通过_百分数取v或100v():
    src = ["今年 15 亿，去年 12 亿"]
    assert N.check("增长 25%（算式：15 ÷ 12 − 1）", src) == []
    assert N.check("增长 0.25（算式：15/12-1）", src) == []


def test_算式_末位容差():
    src = ["收入 10 亿，成本 3 亿"]
    assert N.check("占比 33.3%（算式：10 ÷ 3）", src)[0].kind == "算式不等"
    assert N.check("比值 3.33（算式：10 ÷ 3）", src) == []
    assert N.check("比值 3.3（算式：10 ÷ 3）", src) == []
    assert N.check("比值 3.4（算式：10 ÷ 3）", src)[0].kind == "算式不等"


def test_算式_操作数找不到_与无法解析():
    assert N.check("增长 25%（算式：15 ÷ 13 − 1）", ["15 与 12"])[0].kind == "算式操作数找不到"
    assert N.check("增长 25%（算式：15 ÷ ）", ["15"])[0].kind == "算式无法解析"


def test_算式结果不再作为普通数字报找不到():
    assert [i.text for i in N.check("增长 25%（算式：15 ÷ 12 − 1）", ["15 12"])] == []


def test_算式支持全角括号与嵌套():
    assert N.check("合计 3（算式：(1.5 + 1.5) × 1）", ["1.5"]) == []


def test_算式_除零与危险写法都归无法解析():
    assert N.check("比值 1（算式：5 ÷ 0）", ["5"])[0].kind == "算式无法解析"
    assert N.check("比值 4（算式：2 ** 2）", ["2"])[0].kind == "算式无法解析"
    assert N.check("比值 4（算式：__import__('os')）", ["2"])[0].kind == "算式无法解析"


def test_算式_负结果按绝对值比对():
    src = ["今年 9 亿，去年 10 亿"]
    assert N.check("下降 10%（算式：9 ÷ 10 − 1）", src) == []
    assert N.check("下降 12%（算式：9 ÷ 10 − 1）", src)[0].kind == "算式不等"


def test_算式_破折号当减号():
    src = ["今年 9 亿，去年 10 亿"]
    assert N.check("下降 10%（算式：9 ÷ 10 – 1）", src) == []
    assert N.check("下降 10%（算式：9 ÷ 10 — 1）", src) == []


# ---- 数字声明制（spec 2026-12-07-declared-numbers）----
def test_未声明的小整数不报问题():
    s = "不确定性第1条，1级能效，10家"
    assert N.check(s, [""]) == []
    assert N.undeclared(s) == ["1", "10"]
    assert N.unverified_fact(s, 23) == "S23 未核数字：1、10"
    assert N.unverified_fact(s) == "未核数字：1、10"
    assert N.unverified_fact("没有数字", 2) is None


def test_标签数字找不到_报数字找不到():
    out = N.check("毛利率 ⟨8.4%⟩", ["毛利率 7.9%"])
    assert len(out) == 1 and out[0].kind == "数字找不到" and "8.4" in out[0].detail


def test_标签数字找到_不报():
    assert N.check("总销量 ⟨19,839 万台⟩", ["总销量19,839万台"]) == []


def test_标签内区间逐个核():
    assert N.check("⟨3–5%⟩", ["3%至5%"]) == []
    out = N.check("⟨3–6%⟩", ["3%至5%"])
    assert [i.text for i in out] == ["6"]


def test_引号内数字视为已声明():
    out = N.check("「同比下降8.4%」", [""])
    assert [i.text for i in out] == ["8.4"]
    assert N.declared("「同比下降8.4%」第2条") == ["8.4"]
    assert N.undeclared("「同比下降8.4%」共 2 家") == ["2"]   # 2026-12-18：序数「第2条」已豁免，例子换非序数


def test_算式照核且算式内标签被忽略():
    assert N.check("增长 25%（算式：⟨15⟩ ÷ 12 − 1）", ["15 12"]) == []
    assert N.check("增长 ⟨25%⟩（算式：15 ÷ 12 − 1）", ["15 12"]) == []


def test_标签写坏_报数字标签():
    assert any(i.kind == "数字标签" for i in N.check("毛利率 ⟨8.4%", [""]))
    assert any(i.kind == "数字标签" for i in N.check("⟨百分之十⟩", [""]))


def test_形近括号当标签():
    for x in ("<8.4%>", "〈8.4%〉", "＜8.4%＞"):
        assert N.declared(x) == ["8.4"], x
        assert N.strip_number_tags(x) == "8.4%", x
        assert [i.text for i in N.check(x, [""])] == ["8.4"], x
    assert N.strip_number_tags("⟨19,839 万台⟩") == "19,839 万台"
    assert N.declared("〈2.5亿美元〉") == ["2.5"]


def test_形近括号非数值不当标签():
    for x in ("PE<10", "a<10、b>5", "〈管理层讨论〉第3节", "（同比 8.4%）", "(8.4%)"):
        assert N.check(x, [""]) == [], x
        assert N.strip_number_tags(x) == x, x
        assert N.declared(x) == [], x


def test_numbers语义不变():
    assert N.numbers("⟨8.4%⟩ 共 1 家") == ["8.4", "1"]   # 2026-12-18：序数已豁免，例子换非序数


def test_strict_未声明数字也核():
    """方法论的 `常量:` 数值、`因子:` 数据线索本身就是数据位，格式即声明（Task 3 裁决）。"""
    assert N.check("80% | 年报", ["78%"]) == []
    out = N.check("80% | 年报", ["78%"], strict=True)
    assert [(i.text, i.kind) for i in out] == [("80", "数字找不到")]
    assert N.check("⟨78%⟩ | 年报", ["78%"], strict=True) == []


# ---- 终审修复（2026-12-07）----
def test_形近括号_比较式与书名不当标签_终审I2():
    for x in ("PE<10，PB>1", "a<10, b>5", "增速<5%或>10%", "毛利率<5%且净利率>3%",
              "x<5 y>3", "1<2>3", "温度 <5\n> 引用", "〈2024年度报告〉"):
        assert N.strip_number_tags(x) == x, x
        assert N.declared(x) == [], x
        assert N.check(x, [""]) == [], x


def test_形近括号_正例仍认_终审I2():
    for x, want in (("<3–5%>", ["3", "5"]), ("<19,839 万台>", ["19839"]),
                    ("〈2.5亿美元〉", ["2.5"]), ("毛利率<8.4%>，同比", ["8.4"]),
                    ("<3个百分点>。", ["3"])):
        assert N.declared(x) == want, x


def test_去标签不吃代码自己写的说明_终审M1():
    for x in ("没加 ⟨⟩，出处里也找不到", "要求加 `⟨⟩` 标签", "写成 `⟨数值⟩`"):
        assert N.strip_number_tags(x) == x, x
    assert N.strip_number_tags("毛利率 ⟨8.4%⟩") == "毛利率 8.4%"


# ── spec 2026-12-09 ②：算式里的账本占位符；标签体套用正文豁免（原推迟项 M5）─────────

from datetime import date  # noqa: E402
from decimal import Decimal  # noqa: E402

REV, US = "[[revenue@2025FY]]", "[[seg_rev.geo.US@2025FY]]"
REFS = {REV: Decimal("23769000000"), US: Decimal("12529000000")}
ADBE_R1 = f"非美国收入占比约 47.3%（算式：({REV} − {US}) ÷ {REV}），本公司比行业更敏感"


def test_算式占位符_换成账本值重算_对得上不报():
    assert N.check(ADBE_R1, [], refs=REFS) == []


def test_算式占位符_重算对不上_报算式不等():
    out = N.check(ADBE_R1.replace("47.3%", "52.3%"), [], refs=REFS)
    assert [i.kind for i in out] == ["算式不等"]


def test_算式占位符_账本取不到值_说清楚不报语法错误():
    out = N.check(ADBE_R1, [], refs={REV: REFS[REV]})
    assert [i.kind for i in out] == ["算式占位符取不到值"]
    assert US in out[0].detail
    out = N.check(ADBE_R1, [])                         # 不传 refs 同样说清楚
    assert {i.kind for i in out} == {"算式占位符取不到值"}


def test_算式占位符与字面操作数混用_字面数仍要有出处():
    # 系数用 7：10 的整数次幂是单位换算常数，免出处（审查 2026-12-14 3.7）
    t = f"折算 3.3（算式：({REV} − {US}) ÷ {REV} × 7）"
    assert N.check(t, [], refs=REFS)[0].kind == "算式操作数找不到"
    assert N.check(t, ["系数 7"], refs=REFS) == []


def test_标签里写占位符算式_期间年份不当声明数字():
    t = f"非美国收入占比 ⟨({REV} - {US}) / {REV}⟩，影响有限"
    assert N.check(t, []) == []
    assert N.declared(t) == []


def test_标签里的年份期间豁免_只核数据数字_M5():
    t = "⟨2025 年营收 38.2 亿⟩"
    assert N.declared(t) == ["38.2"]
    assert N.check(t, ["营收 38.2 亿元"]) == []


def test_标签里本来就没有阿拉伯数字_照旧报数字标签():
    assert N.check("规模 ⟨百分之十⟩", [])[0].kind == "数字标签"


class _Led:
    def __init__(self, vals):
        self.vals = vals

    def get(self, key, period, as_of):
        try:
            return type("F", (), {"value": self.vals[(key, period)]})()
        except KeyError:
            raise KeyError(key) from None


def test_ref_values_取账本值_取不到的跳过():
    led = _Led({("revenue", "2025FY"): Decimal("23769000000")})
    got = N.ref_values(f"{REV} 与 {US}", led, date(2026, 12, 9))
    assert got == {REV: Decimal("23769000000")}
    assert N.ref_values(REV, None, date(2026, 12, 9)) == {}


# 终审 C1：标签体只豁免占位符、编号与期间标签，不用正文的裸年份 / 六位代码规则（那会放走数据）

@pytest.mark.parametrize("t, want", [
    ("员工 ⟨2,050 人⟩", ["2050"]),
    ("合同 ⟨2,000 万美元⟩", ["2000"]),
    ("产量 ⟨150,000 吨⟩", ["150000"]),
    ("⟨123,456⟩", ["123456"]),
    ("⟨1999 元⟩", ["1999"]),
    ("<2,000 万>", ["2000"]),
    ("⟨2025 年营收 38.2 亿⟩", ["38.2"]),
    ("⟨2025FY 营收 38.2 亿⟩", ["38.2"]),
    ("⟨2026-09-04 收盘 40.6⟩", ["40.6"]),
])
def test_标签体里的数据数字照核_期间标签豁免(t, want):
    assert N.declared(t) == want
    assert N.check(t, ["无关"])                       # 找不到就要报


def test_账本值不是有限数_算式报取不到值不崩():
    out = N.check(ADBE_R1, [], refs={REV: Decimal("NaN"), US: REFS[US]})
    assert [i.kind for i in out] == ["算式占位符取不到值"]


# ── 2026-12-14 审查 3.7：算式写得出单位换算（÷ 1000000、÷ 10^6、末尾 × 100%）──
SRC_1214 = ["分部收入 3.01 亿元，营收 6.87 亿元"]
REFS_1214 = {"[[seg_rev.de@2025FY]]": __import__("decimal").Decimal("5864000000")}


@pytest.mark.parametrize("text", [
    "体验收入 5864（算式：[[seg_rev.de@2025FY]] ÷ 1000000）",
    "体验收入 5864（算式：[[seg_rev.de@2025FY]] ÷ 10^6）",
])
def test_十的整数次幂换算免出处(text):
    assert N.check(text, SRC_1214, refs=REFS_1214) == []


@pytest.mark.parametrize("text", ["占比 43.8%（算式：3.01 ÷ 6.87 × 100%）",
                                  "占比 43.8（算式：3.01 ÷ 6.87 × 100%）"])
def test_末尾乘百分之百按百分数比(text):
    assert N.check(text, SRC_1214) == []


def test_非十次幂操作数照旧要出处():
    got = N.check("占比 0.43（算式：3.01 ÷ 7）", SRC_1214)
    assert [i.kind for i in got] == ["算式操作数找不到"]


def test_换算后结果不等照旧报():
    got = N.check("体验收入 586（算式：[[seg_rev.de@2025FY]] ÷ 10^6）", SRC_1214, refs=REFS_1214)
    assert [i.kind for i in got] == ["算式不等"]


@pytest.mark.parametrize("expr", ["10^13", "2^3", "9^9^9", "10^-1", "10^1.5"])
def test_越界幂次不真算(expr):
    got = N.check(f"x 1（算式：6.87 × {expr}）", SRC_1214)
    assert [i.kind for i in got] == ["算式无法解析"]


def test_提示词写明单位换算写法_审查1214():
    from ir_agent import methodology
    from ir_agent import review_prompts as RP
    assert "÷ 10^6" in RP.NUMBER_RULES and "× 100%" in RP.NUMBER_RULES
    assert "÷ 10^6）" in methodology.build_prompt("食品饮料-白酒Ⅱ-白酒Ⅲ", "600519")


def test_算式只有免出处的数_不能凭空成立_终审I1():
    """10^6、10 × 100 这类只含豁免数的算式，结果等于凭空写；必须有占位符或一个有出处的操作数。"""
    for t in ("规模 1000000（算式：10^6）", "规模 1000（算式：10 × 100）"):
        assert [i.kind for i in N.check(t, SRC_1214)] == ["算式操作数找不到"]
    assert N.check("规模 1000（算式：10 × 100）", SRC_1214, strict=True)[0].kind == "算式操作数找不到"


def test_不带括号的算式含括号_3_9():
    assert N.check("增长 25%，算式：(15 − 12) ÷ 12", ["15 和 12"]) == []
