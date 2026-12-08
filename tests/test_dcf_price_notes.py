"""DCF 结果的行情 / β 来源说明（2026-12-08 格力：取价加了腾讯备用，β 可能退到不复权价格）。"""
from ir_agent import dcf

META = dict(quote_source="2026-12-04 收盘（不复权，腾讯日线（新浪不可用：SSLError））；股本取 push2",
            beta=1.05, beta_raw=1.08, beta_n=1180)


def test_β来源写进notes():
    notes, warns = dcf._price_notes(dict(META, beta_src="新浪前复权日线；指数 新浪指数日线"))
    assert len(notes) == 1 and "腾讯日线" in notes[0] and "β 1.05" in notes[0]
    assert "β 行情 新浪前复权日线；指数 新浪指数日线" in notes[0] and warns == []


def test_β退到不复权价格时进warnings交审核():
    src = "⚠ 腾讯不复权日线 —— 新浪、腾讯前复权都不可用，除权除息日的跳空未剔除，β 有偏差"
    notes, warns = dcf._price_notes(dict(META, beta_src=src + "；指数 新浪指数日线"))
    assert len(warns) == 1 and "不复权" in warns[0] and "β" in warns[0]


def test_旧校准没有β来源时照旧():
    notes, warns = dcf._price_notes(META)
    assert notes == ["行情源 2026-12-04 收盘（不复权，腾讯日线（新浪不可用：SSLError））；股本取 push2"
                     "　β 1.05（原始 1.08，1180 期）"] and warns == []
