"""A 股分部与产销量键：名称规范化与中文标签（spec 2026-12-05 6.1）。"""
from ir_agent import analyst
from ir_agent.sources.segments import label, norm_name


def test_规范化去空白与非词字符():
    assert norm_name(" 其他 (补充) ") == "其他_补充"
    assert norm_name("海外.港澳台@#") == "海外_港澳台"
    assert norm_name("台（套）") == "台_套"
    assert norm_name("系列酒") == "系列酒"
    assert norm_name("［直销］:批发|代理") == "直销_批发_代理"


def test_分部键标签():
    assert label("seg_gm.industry.酒类") == "分部毛利率（行业：酒类）"
    assert label("seg_rev.channel.直销") == "分部营收（销售模式：直销）"
    assert label("seg_rev_yoy.geo.国内") == "分部营收同比（地区：国内）"


def test_产销量键标签():
    assert label("vol_sales.酒类") == "销售量（酒类）"
    assert label("vol_prod.酒类") == "生产量（酒类）"
    assert label("vol_inv_yoy.酒类") == "库存量同比（酒类）"


def test_不是本模块的键返回_None():
    assert label("seg_rev.segment.X") is None          # 美股经营分部交给 xbrl_instance
    assert label("revenue") is None
    assert label("vol_sales") is None


def test_事实目录先查_A股分部标签():
    assert analyst.catalog_label("seg_cost.geo.国内") == "分部营业成本（地区：国内）"
    assert analyst.catalog_label("seg_rev.segment.Services") == "seg_rev.segment.Services"   # 本仓无美股，原样返回


def test_来源中文名():
    from ir_agent.labels import source_label
    assert source_label("em_mainop_20260501090000_abc") == "东方财富主营构成"
    assert source_label("annual_segments_20260501090000_abc") == "年报分部与产销量表"
