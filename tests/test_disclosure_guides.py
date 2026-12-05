"""交易所行业信息披露指引对照表（spec 2026-12-05 6.2）。"""
from ir_agent import disclosure_guides as G

END = "不是必须全用；没有用的不必解释。"


def test_上交所白酒命中酒制造附件():
    block = G.render_block("食品饮料-白酒Ⅱ-白酒Ⅲ", "600519")
    assert "本行业交易所要求披露的经营数据" in block
    assert "第十二号——酒制造" in block and "2022-01-07" in block
    assert "（年报，第五条）" in block
    assert block.rstrip().endswith(END)
    assert "参照" not in block


def test_深交所白酒用深交所指引():
    block = G.render_block("食品饮料-白酒Ⅱ-白酒Ⅲ", "000858")
    assert "深交所" in block and "食品及酒制造" in block
    assert "第4.1.3条" in block
    assert "第十二号" not in block


def test_创业板走深交所指引():
    guides, note = G.guides_for("汽车-汽车零部件-车身附件及饰件", "300750")
    assert [g["exchange"] for g in guides] == ["SZSE"] and note == ""


def test_科创板走上交所附件():
    guides, _ = G.guides_for("医药生物-化学制药-化学制剂", "688235")
    assert [g["id"] for g in guides] == ["SSE-6"]


def test_一级兜底():
    guides, _ = G.guides_for("房地产-房地产开发-住宅开发", "600048")
    assert [g["id"] for g in guides] == ["SSE-1"]


def test_本所没有附件_参照另一所():
    guides, note = G.guides_for("医药生物-化学制药-化学制剂", "000513")
    assert [g["id"] for g in guides] == ["SSE-6"] and note == "参照上交所指引"
    assert "参照上交所指引" in G.render_block("医药生物-化学制药-化学制剂", "000513")
    guides, note = G.guides_for("建筑材料-水泥-水泥制造", "600585")
    assert guides[0]["exchange"] == "SZSE" and note == "参照深交所指引"


def test_无映射与北交所不出段():
    assert G.render_block("银行-银行Ⅱ-国有大型银行Ⅱ", "601398") == ""
    assert G.render_block("食品饮料-白酒Ⅱ-白酒Ⅲ", "830799") == ""
    assert G.render_block("食品饮料-白酒Ⅱ-白酒Ⅲ", "920000") == ""
    assert G.render_block("", "600519") == ""


def test_数据文件结构完整():
    d = G.load()
    ids = {g["id"] for g in d["guides"]}
    for g in d["guides"]:
        assert {"id", "exchange", "title", "version", "url", "metrics"} <= set(g)
        assert g["exchange"] in ("SSE", "SZSE") and g["url"].startswith("http")
        assert g["metrics"]
        for m in g["metrics"]:
            assert {"name", "freq", "clause"} <= set(m) and m["name"] and m["clause"]
    for path, refs in d["sw_map"].items():
        assert refs and set(refs) <= ids, path


def test_参照另一所时不说依规必须披露():
    block = G.render_block("医药生物-化学制药-化学制剂", "000513")
    assert "依规必须披露" not in block
    assert "公司未必披露" in block
    assert block.rstrip().endswith(END)


def test_现行申万名称命中正确指引():
    # 终审：伊利（饮料乳品）不是酒制造；珠宝在现行申万「纺织服饰-饰品」；家具在「轻工制造-家居用品」
    guides, _ = G.guides_for("食品饮料-饮料乳品-乳品", "600887")
    assert [g["id"] for g in guides] == ["SSE-14"]
    guides, note = G.guides_for("纺织服饰-饰品-钟表珠宝", "600612")
    assert [g["id"] for g in guides] == ["SZSE-4.8"] and note == "参照深交所指引"
    guides, _ = G.guides_for("轻工制造-家居用品-定制家居", "603833")
    assert [g["id"] for g in guides] == ["SSE-15"]
