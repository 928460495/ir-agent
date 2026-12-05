"""年报分部表与产销量表解析：上交所（茅台）、深交所（德赛西威）两种格式（spec 2026-12-05 6.1 来源二）。"""
from decimal import Decimal
from pathlib import Path

from ir_agent.sources.annual_segments import parse_segments, parse_volumes

FIX = Path(__file__).parent / "fixtures"


def _pages(name: str) -> list[str]:
    return (FIX / name).read_text(encoding="utf-8").split("\f")


def _by(rows):
    return {r.name: r for r in rows}


# ── 上交所：主营业务分行业、分产品、分地区、分销售模式情况 ─────────────

def test_上交所四个维度都读到():
    segs, snippet = parse_segments(_pages("annual_seg_600519.txt"))
    assert set(segs) == {"industry", "product", "geo", "channel"}
    assert [r.name for r in segs["product"]] == ["茅台酒", "其他系列酒"]
    assert [r.name for r in segs["channel"]] == ["批发代理", "直销"]
    assert "主营业务分行业情况" in snippet


def test_上交所金额毛利率同比():
    segs, _ = parse_segments(_pages("annual_seg_600519.txt"))
    wine = segs["industry"][0]
    assert wine.name == "酒类"
    assert wine.rev == Decimal("168774585187.65")
    assert wine.cost == Decimal("14805900139.59")
    assert wine.gm == Decimal("0.9123")
    assert wine.rev_yoy == Decimal("-0.0108")
    assert wine.rev_prev is None
    assert _by(segs["channel"])["直销"].rev_yoy == Decimal("0.1296")


def test_上交所跨页与单页结果相同():
    one, _ = parse_segments(_pages("annual_seg_600519.txt"))
    split, _ = parse_segments(_pages("annual_seg_600519_split.txt"))
    assert split == one


def test_单位万元换算成元():
    pages = [p.replace("单位：元币种：人民币", "单位：万元币种：人民币") for p in _pages("annual_seg_600519.txt")]
    segs, _ = parse_segments(pages)
    assert segs["industry"][0].rev == Decimal("168774585187.65") * 10000


def test_上交所产销量():
    vols, snippet = parse_volumes(_pages("annual_seg_600519.txt"))
    assert len(vols) == 1
    v = vols[0]
    assert (v.name, v.unit) == ("酒类", "吨")
    assert v.prod == Decimal("116123.73")
    assert v.sales == Decimal("85104.14")
    assert v.inv == Decimal("339977.86")
    assert (v.prod_yoy, v.sales_yoy, v.inv_yoy) == (Decimal("0.1125"), Decimal("0.0213"), Decimal("0.0967"))
    assert "产销量" in snippet


# ── 深交所：营业收入构成 + 占 10% 以上的情况 ─────────────────────────

def test_深交所营业收入构成全部分部带上期():
    segs, _ = parse_segments(_pages("annual_seg_002920.txt"))
    assert set(segs) == {"industry", "product", "geo"}
    prod = _by(segs["product"])
    assert list(prod) == ["智能座舱", "智能驾驶", "网联服务及其他"]
    assert prod["智能座舱"].rev == Decimal("20585274894.61")
    assert prod["智能座舱"].rev_prev == Decimal("18229912963.02")
    assert prod["智能座舱"].rev_yoy == Decimal("0.1292")
    assert all("合计" not in r.name for rows in segs.values() for r in rows)


def test_深交所十分之一以上的分部补上成本与毛利率():
    segs, _ = parse_segments(_pages("annual_seg_002920.txt"))
    prod = _by(segs["product"])
    assert prod["智能驾驶"].cost == Decimal("8113614020.63")
    assert prod["智能驾驶"].gm == Decimal("0.1636")
    assert prod["网联服务及其他"].cost is None                 # 不到 10%，只有营收
    assert prod["网联服务及其他"].gm is None
    assert _by(segs["geo"])["境外销售"].cost is None


def test_深交所产销量跨页且夹着页眉():
    vols, _ = parse_volumes(_pages("annual_seg_002920.txt"))
    assert len(vols) == 1
    v = vols[0]
    assert (v.name, v.unit) == ("汽车电子", "台（套）")
    assert v.sales == Decimal("40345867.00")
    assert v.prod == Decimal("43041412.00")
    assert v.inv == Decimal("6569139.00")
    assert v.inv_yoy == Decimal("0.6959")


def test_没有这些表_返回空():
    assert parse_segments(["第一节 释义\n本报告中…"]) == ({}, "")
    assert parse_volumes(["第一节 释义\n本报告中…"]) == ([], "")


# ── 实跑缓存年报抽查出的三种情形（生益科技、牧原股份 2025 年报原文片段）────────────

_SYTECH = "\n".join("""主营业务分行业、分产品、分地区、分销售模式情况
单位：元
币种：人民币
主营业务分行业情况
分行业
营业收入
营业成本
毛利率
（%）
营业收入
比上年增
减（%）
营业成本
比上年增
减（%）
毛利率比
上年增减
（%）
印制线路板
9,144,009,119.00
6,528,111,852.61
28.61
103.93
80.70
增加9.18
个百分点
房地产
93,840,211.06
92,283,707.55
1.66
不适用
不适用
不适用
废弃资源综
合利用
855,482,445.46
727,825,325.90
14.92
20.50
11.70
增加6.71
个百分点
合计
27,867,432,387.35
20,871,826,432.31
25.10
39.44
31.50
增加4.52
个百分点
(2). 产销量情况分析表""".split("\n"))


def test_不适用当空值_合计行丢弃():
    segs, _ = parse_segments([_SYTECH])
    rows = _by(segs["industry"])
    assert list(rows) == ["印制线路板", "房地产", "废弃资源综 合利用"]
    assert rows["房地产"].rev == Decimal("93840211.06")
    assert rows["房地产"].rev_yoy is None


_MUYUAN = "\n".join("""实物销售收入是否大于劳务收入
是 □否
行业分类
项目
单位
2025 年
2024 年
同比增减
商品猪
销售量
万头
7,798.1
6,547.7
19.10%
生产量
万头
7,798.1
6,547.7
19.10%
库存量
 
 
 
猪肉产品
销售量
吨
3,228,817.55
1,415,911.55
128.04%
库存量
吨
78,176.06
39,988.56
95.50%
相关数据同比发生变动30%以上的原因说明""".split("\n"))


def test_产销量空行不串进下一产品():
    vols, _ = parse_volumes([_MUYUAN])
    assert [v.name for v in vols] == ["商品猪", "猪肉产品"]
    pig, pork = vols
    assert pig.inv is None and pig.sales == Decimal("7798.1")
    assert pork.inv == Decimal("78176.06") and pork.unit == "吨"


def test_表后说明里出现增减_不丢销售模式维度():
    # 终审：子表切片延伸到表后说明，说明里的「增减」曾被当成表头末行，整轴读空
    pages = [p.replace("直销营业成本增长主要是直销销量增加及生产成本上涨。",
                       "直销营业成本增长主要是直销销量增加及生产成本上涨，同比增减幅度较大。")
             for p in _pages("annual_seg_600519.txt")]
    segs, _ = parse_segments(pages)
    assert [r.name for r in segs["channel"]] == ["批发代理", "直销"]
