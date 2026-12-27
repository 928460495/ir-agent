# -*- coding: utf-8 -*-
"""A股 DCF 模板 — 数据层。只负责取数与归一化，不含业务判断。"""
from __future__ import annotations
import warnings, json, urllib.request, urllib.error, datetime as dt
warnings.filterwarnings("ignore")
import numpy as np, pandas as pd

YI = 1e8  # 亿

class DataError(RuntimeError): pass

# 金融企业特征科目——命中即判定为金融企业
# 银行/保险核心业务科目（包含式匹配——各家披露口径不同，如「发放贷款及垫款」vs
# 「发放贷款及垫款净额」、「吸收存款及同业存放」vs「吸收存款」）。
# 刻意排除「拆出资金」「客户资金存款」「存出保证金」：实业公司的财务公司子公司
# 同样会出现这些科目（如贵州茅台），但主业并非金融。
FIN_BS_MARKERS = ["发放贷款及垫款", "吸收存款", "保户储金", "向中央银行借款"]
FIN_IS_MARKERS = ["已赚保费", "赔付支出", "提取保险责任准备金", "手续费及佣金净收入"]

# 营业总收入里「营业收入」之外的部分（利息、手续费及佣金、保费）占比达到此数就是金融业务为主。有财务公司的实业公司
# 只有几个百分点（茅台 1.9%）；东方财富 2025 年报 78%：只按营业收入建模，管理费用率会变成 77%，毛利率却有 85%
FIN_INCOME_SHARE = 0.20
MIN_YEARS = 3                  # 招股说明书带三年报表，刚上市的公司至少有这么多

def _mk(code: str) -> str:
    """交易所前缀：6/9 开头沪市，其余深市/北交所"""
    return "sh" if code[0] in "69" else ("bj" if code[0] == "8" or code[:2] == "43" else "sz")

def _secid(code: str) -> str:
    return ("1." if _mk(code) == "sh" else "0.") + code

def validate_code(code: str) -> str:
    code = str(code).strip().upper()
    for suf in (".SH", ".SZ", ".BJ", ".SS"):
        if code.endswith(suf): code = code[:-3]
    if not (code.isdigit() and len(code) == 6):
        raise DataError(f"「{code}」不是 6 位 A 股代码。本模板仅支持沪深 A 股（港股/美股请用其他工具）。")
    return code

# ---------- 财务报表 ----------
def fetch_statements(code: str) -> dict[str, pd.DataFrame]:
    import akshare as ak
    sym = _mk(code) + code
    out = {}
    import time
    for key, cn in [("income", "利润表"), ("balance", "资产负债表"), ("cashflow", "现金流量表")]:
        d = None; last = None
        for attempt in range(3):       # 新浪接口偶发 ChunkedEncodingError，重试即可
            try:
                d = ak.stock_financial_report_sina(stock=sym, symbol=cn); break
            except Exception as e:
                last = e; time.sleep(1.5 * (attempt + 1))
        if d is None:
            raise DataError(f"取 {cn} 失败（新浪接口，已重试3次）：{type(last).__name__}: {str(last)[:120]}")
        if d is None or d.empty:
            raise DataError(f"{cn} 返回为空，可能是新上市或代码有误：{code}")
        d["报告日"] = d["报告日"].astype(str)
        out[key] = d.set_index("报告日")
    return out

def _cols_matching(df: pd.DataFrame, keys: list[str]) -> list[str]:
    return [c for c in df.columns if any(k in str(c) for k in keys)]

def assert_modelable(inc: pd.DataFrame, annuals: list[str]) -> None:
    """本模板以毛利率驱动。无「营业成本」的报表（保险等）不适用。"""
    have = sum(1 for p in annuals if val(inc, "营业成本", p) is not None)
    if have < len(annuals) - 1:
        raise DataError(
            "利润表缺少「营业成本」科目（近5年仅 %d 年有值）。\n"
            "本模板以毛利率驱动三表，保险等以「已赚保费/赔付支出」列报的主体不适用，"
            "请改用行业专用模型。" % have)

def assert_non_financial(bal: pd.DataFrame, last: str, inc: pd.DataFrame | None = None,
                         threshold: float = 0.15) -> None:
    """按【占总资产比重】判定，而非科目是否存在——很多实业公司有财务公司子公司，
    报表里同样出现「发放贷款及垫款」，但主业并非金融。"""
    if inc is not None:
        total, sales = val(inc, "营业总收入", last), val(inc, "营业收入", last)
        if total and sales is not None and (total - sales) / total > FIN_INCOME_SHARE:
            raise DataError(
                f"营业总收入 {total:.1f} 亿，其中营业收入只有 {sales:.1f} 亿，其余 {total - sales:.1f} 亿是利息、手续费等金融业务收入。\n"
                "银行/保险/券商的自由现金流不可定义，DCF 不适用——请改用股利折现（DDM）或超额收益模型。")
        ins = {c: val(inc, c, last) for c in _cols_matching(inc, FIN_IS_MARKERS)}
        ins = {k: v for k, v in ins.items() if v}
        rev = val(inc, "营业总收入", last) or val(inc, "营业收入", last)
        if ins and rev and max(ins.values()) / rev > 0.20:
            top = sorted(ins.items(), key=lambda x: -x[1])[:3]
            raise DataError(
                "利润表出现金融业务科目：" + "、".join(f"{k} {v:.0f}亿" for k, v in top) +
                "。\n银行/保险/券商的自由现金流不可定义，DCF 不适用——请改用股利折现（DDM）、内含价值（EV）或剩余收益模型。")
    ta = val(bal, "资产总计", last)
    if not ta: return
    parts = {}
    for m in _cols_matching(bal, FIN_BS_MARKERS):
        v = val(bal, m, last)
        if v: parts[m] = v
    ratio = sum(parts.values()) / ta
    if ratio > threshold:
        top = sorted(parts.items(), key=lambda x: -x[1])[:3]
        raise DataError(
            f"金融资产占总资产 {ratio*100:.0f}%（阈值 {threshold*100:.0f}%），判定为金融企业：" +
            "、".join(f"{k} {v:.0f}亿" for k, v in top) +
            "。\n银行/保险/券商的自由现金流不可定义，DCF 不适用——请改用股利折现（DDM）或超额收益模型。")

def annual_periods(inc: pd.DataFrame, n: int = 5) -> list[str]:
    """最近 n 个年报期；不满 n 年但至少 MIN_YEARS 年时有几年给几年。"""
    ann = sorted([p for p in inc.index if p.endswith("1231")], reverse=True)
    if len(ann) < MIN_YEARS:
        raise DataError(f"仅有 {len(ann)} 个完整年度数据（至少需要 {MIN_YEARS} 年）。上市时间可能不足。")
    return list(reversed(ann[:n]))

def latest_interim(inc: pd.DataFrame, annuals: list[str]) -> str | None:
    later = sorted([p for p in inc.index if p > annuals[-1]], reverse=True)
    return later[0] if later else None

def val(df: pd.DataFrame, item: str, period: str) -> float | None:
    if item not in df.columns or period not in df.index: return None
    v = df.loc[period, item]
    if isinstance(v, pd.Series): v = v.iloc[0]
    try: v = float(v)
    except (TypeError, ValueError): return None
    return None if pd.isna(v) else v / YI

# ---------- 行情 ----------
def _http(url: str, referer: str | None = None, timeout: int = 12) -> bytes:
    h = {"User-Agent": "Mozilla/5.0"}
    if referer: h["Referer"] = referer
    return urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=timeout).read()

def _opt(v, scale=1.0):
    """东财字段的缺值兜底：None/"-"/空 给 NaN，不给 0（理由见 `_num`）。"""
    if v is None or v == "" or v == "-":
        return np.nan
    try:
        return float(v) * scale
    except (TypeError, ValueError):
        return np.nan


def _num(parts, i, scale=1.0):
    """取第 i 个字段并乘以 scale；缺字段或空串给 NaN，不给 0。

    原先写的是 `(d.get(k) or 0)` 式的 0 兜底——0 会一路算下去（除零、
    或者算出一个「看起来只是很小」的数），NaN 会在工作簿的 NaN 检测那里
    被吼出来。**兜底值该选最弱的那个断言。**
    """
    if i >= len(parts) or not parts[i]:
        return np.nan
    try:
        return float(parts[i]) * scale
    except ValueError:
        return np.nan


def _parse_tencent(text: str) -> dict:
    """解析腾讯 qt.gtimg.cn 的 `~` 分隔行情串。

    **下标必须逐个对过账，不能照抄。** 实测事故（生益科技 600183）: 这里
    原先把 `p[38]` 当成总股本读走，而它是**换手率**——

        p[3]  = 129.96        现价
        p[38] = 1.47          换手率（%），被读成总股本后又 /1e4
        p[45] = 3156.73       总市值（亿元），被又除了一次 1e4
        p[72] = 2411748857    流通股（股）
        p[73] = 2429003670    **总股本（股）**

    于是总股本成了 0.000147 亿股，每股内在价值算出 2507 万元（现价
    129.96）。校验这种错的办法不是把下标再核对一遍（下一次字段漂移照样
    中招），而是 `_check_quote` 那条对账。
    """
    p = text.split('="')[1].split("~")
    return dict(source="腾讯", name=p[1], price=_num(p, 3),
                shares=_num(p, 73, 1 / YI),      # 总股本（股）→ 亿股
                mktcap=_num(p, 45),              # 总市值，已是亿元
                pe=_num(p, 39), pb=_num(p, 46))


# 现价 × 总股本 与总市值的允许偏差。行情源的总市值可能按另一时点的价格
# 算，留 2% 的余量；而字段漂移或单位错位造成的偏差都是**成百上千倍**，
# 两者之间有好几个数量级的空隙，阈值怎么取都不敏感。
QUOTE_GAP_TOL = 0.02


def _check_quote(d: dict) -> dict:
    """对账：现价 × 总股本 必须等于同一条响应里的总市值。

    **这条对账是免费的** —— 两个数来自同一次请求，而它们的乘积关系是
    定义式，不是经验规律。下标错位、单位错位、字段漂移都会被它抓住，
    而逐个核对下标只能抓住今天这一次。

    生益科技那次事故里，下游每一道闸门都放行了: 三表勾稽通过（股本不参与
    资产=负债+权益）、140 格独立复算通过（复算的是同一套公式，自洽不等于
    正确）、健全性检查只报了终值占比。**所有校验都在模型内部查一致性，
    没有一个拿模型外的事实去校准它** —— 而那个事实就在这条响应里。

    对不上就抛错让调用方降级到下一个通道，而不是挑一个看起来对的数：
    两个数矛盾时我们并不知道哪个对。降到最后拿到 NaN 也比拿到一个
    「看起来只是有点小」的股本好 —— NaN 会被工作簿的 NaN 检测吼出来。

    **已知的误报可能**: A+H 或 A+B 股公司，若行情源的总市值只含 A 股而
    总股本含全部股份，这条会判矛盾并拦下。真遇到了再按实际响应处理，
    不要为了避免假想的误报先把这条放宽 —— 它拦住的那种错是致命的。
    """
    px, sh, mc = d.get("price"), d.get("shares"), d.get("mktcap")
    if any(x is None or (isinstance(x, float) and np.isnan(x)) for x in (px, sh, mc)):
        return d                        # 缺数不是矛盾
    if px <= 0 or sh <= 0 or mc <= 0:
        return d
    gap = abs(px * sh - mc) / mc
    if gap > QUOTE_GAP_TOL:
        raise DataError(
            f"行情自相矛盾: 现价 {px} × 总股本 {sh:.6g} 亿股 = "
            f"{px * sh:.4g} 亿元，而同一条响应里的总市值是 {mc:.4g} 亿元"
            f"（差 {gap * 100:.0f}%）—— 股本或市值的字段/单位读错了，"
            f"此通道的数不可用。")
    return d


def fetch_quote(code: str) -> dict:
    """行情/总股本/PE/PB。push2delay 优先（东财 push2 常被代理拦截），逐级降级。"""
    errs = []
    try:
        F = "f43,f57,f58,f84,f116,f117,f162,f167"
        d = json.loads(_http(f"https://push2delay.eastmoney.com/api/qt/stock/get?secid={_secid(code)}&fields={F}",
                             "https://quote.eastmoney.com/")).get("data")
        if d and d.get("f43"):
            # 这条通道的字段本来是对的（f84 总股本/股、f116 总市值/元），
            # 但对账同样挂上去 —— 它拦的是「将来某次字段漂移」，而不是
            # 「今天这一处写错」。只在出错的那条分支加检查，等于假设其余
            # 分支不会出错。
            return _check_quote(dict(
                source="push2delay", name=d.get("f58"), price=d["f43"]/100,
                shares=_opt(d.get("f84"), 1/YI), mktcap=_opt(d.get("f116"), 1/YI),
                pe=_opt(d.get("f162"), 0.01), pb=_opt(d.get("f167"), 0.01)))
    except Exception as e: errs.append(f"push2delay: {type(e).__name__}")
    try:
        return _check_quote(_parse_tencent(
            _http(f"https://qt.gtimg.cn/q={_mk(code)}{code}").decode("gbk", "replace")))
    except Exception as e: errs.append(f"腾讯: {type(e).__name__}: {e}")
    try:
        t = _http(f"https://hq.sinajs.cn/list={_mk(code)}{code}", "https://finance.sina.com.cn").decode("gbk", "replace")
        p = t.split('="')[1].split(",")
        return dict(source="新浪", name=p[0], price=float(p[3]), shares=np.nan,
                    mktcap=np.nan, pe=np.nan, pb=np.nan)
    except Exception as e: errs.append(f"新浪: {type(e).__name__}")
    raise DataError("三个行情通道全部失败：" + "；".join(errs))

# 腾讯日 K（新浪日线的备用，2026-12-08 格力 000651：新浪 stock.finance.sina.com.cn 间歇性 SSLEOF /
# 读超时，而这里原来只走新浪，一个源抖动就让阶段三崩溃）。行 = [日期, 开, 收, 高, 低, 量]。
_TX_KLINE = "https://web.ifzq.gtimg.cn/appstock/app/kline/kline"         # 不复权
_TX_FQKLINE = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"      # 前复权（回 qfqday）
_TX_PAGE = 640          # 每页最多这么多根：取区间内最后 640 根，长序列按日期倒着翻页
_TX_TIMEOUT = 15


def _tencent_daily(symbol: str, start: dt.date, end: dt.date, fq: str = "") -> pd.DataFrame:
    """腾讯日 K 收盘，[start, end]。fq="qfq" 前复权：接口只回 `day`（不复权数据）时报错，不当前复权用。"""
    import requests
    url, key = (_TX_FQKLINE, "qfqday") if fq else (_TX_KLINE, "day")
    got: dict = {}
    hi = end
    for _ in range(20):                                    # 6 年约 3 页；上限防死循环
        r = requests.get(url, params={"param": f"{symbol},day,{start.isoformat()},{hi.isoformat()},{_TX_PAGE},{fq}"},
                         timeout=_TX_TIMEOUT)
        r.raise_for_status()
        node = (((r.json() or {}).get("data") or {}).get(symbol) or {})
        if fq and key not in node and node.get("day"):
            raise DataError("腾讯前复权接口只回了不复权数据")
        page = [(str(x[0])[:10], float(x[2])) for x in (node.get(key) or []) if len(x) > 2]
        page = [(d, c) for d, c in page if start.isoformat() <= d <= hi.isoformat()]
        if not page:
            break
        first = min(d for d, _ in page)
        new = {d: c for d, c in page if d not in got}
        got.update(new)
        if not new or len(page) < _TX_PAGE or first <= start.isoformat():
            break
        hi = dt.date.fromisoformat(first) - dt.timedelta(days=1)
    if not got:
        raise DataError(f"腾讯日 K 没有 {symbol} 在 {start}–{end} 的数据")
    s = pd.Series(got, name="close")
    s.index = pd.to_datetime(s.index)
    return s.sort_index().to_frame()


_DIV_STEP = 0.002        # 累计分红的变动小于它算报价舍入噪声（腾讯前复权三位小数）


def _tencent_ratio_adjusted(symbol: str, start: dt.date, end: dt.date) -> pd.DataFrame:
    """用腾讯日 K 重建**等比**前复权收盘（β 回归要的是收益率口径）。

    腾讯 fqkline 的「前复权」是**等差**复权：前复权 = 不复权 − 之后才派的累计分红。直接拿来回归，
    价格被减小、日涨跌幅被放大（2026-12-09 格力：与不复权日收益相差 >0.5% 的有 325 天，β 0.74→0.88）。
    这里反推：c = 不复权 − 前复权 是「之后累计分红」，除息日 c 下降的量即每股分红 div；
    日收益按 (不复权 + div) / 前收 计，累乘后锚在最新不复权价。

    c 不像等差复权（变动天数超过 5%、出现负的或超过前收三成的「分红」、或按反推的分红复算前复权
    与腾讯给的差 1 分钱以上）就不重建、报错 —— 口径不明的序列不拿来算 β。"""
    q = _tencent_daily(symbol, start, end, "qfq")["close"]
    r = _tencent_daily(symbol, start, end)["close"]
    j = pd.concat([r, q], axis=1, keys=["r", "q"]).dropna()
    if len(j) < 2:
        raise DataError("腾讯不复权与前复权对不齐")
    c = j["r"] - j["q"]
    step = c.shift(1) - c
    step = step.where(step.abs() > _DIV_STEP, 0.0).fillna(0.0)
    hits = step[step != 0]
    if len(hits) > 0.05 * len(j):
        raise DataError(f"腾讯前复权不像等差复权（累计分红 {len(hits)} 天在变）")
    if (hits < 0).any() or (hits > 0.3 * j["r"].shift(1).reindex(hits.index)).any():
        raise DataError("腾讯前复权反推出负的或过大的分红（可能有送转），口径不明")
    fut = step[::-1].cumsum()[::-1].shift(-1).fillna(0.0)          # t 之后（不含 t）的累计分红
    if (j["r"] - fut - j["q"]).abs().max() > 0.01:
        raise DataError("按反推的分红复算前复权与腾讯不符，口径不明")
    ret = (j["r"] + step) / j["r"].shift(1)
    adj = ret.fillna(1.0).cumprod()
    return (adj / adj.iloc[-1] * j["r"].iloc[-1]).to_frame("close")


def _sina_daily(symbol: str, adjust: str) -> pd.DataFrame:
    import akshare as ak
    d = ak.stock_zh_a_daily(symbol=symbol, adjust=adjust)[["date", "close"]]
    d["date"] = pd.to_datetime(d["date"])
    return d.set_index("date").sort_index()


def _why(e: Exception) -> str:
    return f"{e.__class__.__name__}: {str(e)[:80]}"


def fetch_prices(code: str, years: int = 6) -> pd.DataFrame:
    """β 回归用的前复权收盘。新浪前复权 → 腾讯日 K 按分红等比重建（腾讯自己的前复权是等差复权，
    不能直接用）→ 腾讯不复权（标 ⚠：除权除息跳空未剔除，用户 2026-12-08 定退回不复权并标注）。
    来源记在 `attrs["src"]`。"""
    sym = _mk(code) + code
    errs = []
    try:
        d = _sina_daily(sym, "qfq")
        d.attrs["src"] = "新浪前复权日线"
        return d
    except Exception as e:                                  # noqa: BLE001
        errs.append(f"新浪前复权：{_why(e)}")
    today = dt.date.today()
    start = today - dt.timedelta(days=366 * years)
    try:
        d = _tencent_ratio_adjusted(sym, start, today)
        d.attrs["src"] = f"腾讯日线按分红等比复权（新浪不可用：{errs[0]}）"
        return d
    except Exception as e:                                  # noqa: BLE001
        errs.append(f"腾讯等比复权：{_why(e)}")
    try:
        d = _tencent_daily(sym, start, today)
        d.attrs["src"] = ("⚠ 腾讯不复权日线 —— 新浪前复权与腾讯等比复权都不可用，除权除息日的跳空未剔除，β 有偏差"
                          f"（{'；'.join(errs)}）")
        return d
    except Exception as e:                                  # noqa: BLE001
        errs.append(f"腾讯不复权：{_why(e)}")
    raise DataError(f"{code} 日线取不到 —— " + "；".join(errs))

# 分析时点的收盘距时点超过这么多天就不算「当时的价格」（长期停牌）
MAX_QUOTE_GAP_DAYS = 10


def last_close_on_or_before(df: pd.DataFrame, as_of: dt.date) -> tuple[dt.date, float]:
    """分析时点当日或之前最后一个交易日的收盘。之后的价格一律不看。"""
    d = df[df.index <= pd.Timestamp(as_of)]
    if d.empty:
        raise DataError(f"{as_of} 之前没有任何收盘价。")
    day = d.index[-1].date()
    if (as_of - day).days > MAX_QUOTE_GAP_DAYS:
        raise DataError(f"最近一笔收盘在 {day}，距分析时点 {as_of} 已 {(as_of - day).days} 天"
                        "（停牌？）—— 不能当作分析时点的价格。")
    return day, float(d["close"].iloc[-1])


def close_asof(code: str, as_of: dt.date) -> tuple[dt.date, float, str]:
    """不复权收盘 —— 与总股本相乘得当时市值；前复权价会被之后的分红送转改写。
    新浪日线 → 腾讯日 K（两者都是不复权收盘，数值同一口径）。返回 (日, 收盘, 来源)。"""
    sym = _mk(code) + code
    errs = []
    for name, get in (("新浪日线", lambda: _sina_daily(sym, "")),
                      ("腾讯日线", lambda: _tencent_daily(sym, as_of - dt.timedelta(days=MAX_QUOTE_GAP_DAYS + 30),
                                                         as_of))):
        try:
            df = get()
        except Exception as e:                              # noqa: BLE001
            errs.append(f"{name[:2]}：{_why(e)}")
            continue
        day, px = last_close_on_or_before(df, as_of)
        return day, px, name if not errs else f"{name}（新浪不可用：{errs[0]}）"
    raise DataError(f"{code} 在 {as_of} 的收盘取不到 —— " + "；".join(errs))


def fetch_index(symbol: str = "sh000001") -> pd.DataFrame:
    """β 回归的指数收盘。新浪 → 腾讯日 K（指数没有复权问题）。来源记在 `attrs["src"]`。"""
    try:
        import akshare as ak
        d = ak.stock_zh_index_daily(symbol=symbol)[["date", "close"]]
        d["date"] = pd.to_datetime(d["date"])
        d = d.set_index("date").sort_index()
        d.attrs["src"] = "新浪指数日线"
        return d
    except Exception as e:                                  # noqa: BLE001
        sina = _why(e)
    today = dt.date.today()
    try:
        d = _tencent_daily(symbol, today - dt.timedelta(days=366 * 6), today)
    except Exception as e:                                  # noqa: BLE001
        raise DataError(f"{symbol} 指数日线取不到 —— 新浪：{sina}；腾讯：{_why(e)}") from e
    d.attrs["src"] = f"腾讯指数日线（新浪不可用：{sina}）"
    return d

RF_CONST, RF_MAX_AGE = 0.01681, 14      # 最后退路的常量；日度序列超过这么多天没有新值，当作没取到


def fetch_riskfree(as_of: dt.date | None = None) -> tuple[float, str]:
    """10 年国债收益率（东财），取分析时点当日或之前最近一笔（不给时点即今天）。取不到抛错，退路见 `riskfree_input`。"""
    import akshare as ak
    end = as_of or dt.date.today()
    b = ak.bond_zh_us_rate(start_date=(end - dt.timedelta(days=45)).strftime("%Y%m%d"))
    return _latest_yield(b.dropna(subset=["中国国债收益率10年"]), "中国国债收益率10年", end)


def _chinabond(as_of: dt.date | None) -> tuple[float, str]:
    """中债国债收益率曲线（备用，与东财不同源）；只用早于分析时点的。"""
    import akshare as ak
    end = (as_of or dt.date.today()) - dt.timedelta(days=1)
    b = ak.bond_china_yield(start_date=(end - dt.timedelta(days=30)).strftime("%Y%m%d"), end_date=end.strftime("%Y%m%d"))
    return _latest_yield(b[b["曲线名称"] == "中债国债收益率曲线"].dropna(subset=["10年"]), "10年", end)


def _latest_yield(b, col: str, end: dt.date) -> tuple[float, str]:
    b = b[pd.to_datetime(b["日期"]) <= pd.Timestamp(end)].sort_values("日期").tail(1)
    if b.empty:
        raise DataError("分析时点前没有数据")
    d = pd.Timestamp(b["日期"].iloc[0]).date()
    if (end - d).days > RF_MAX_AGE:
        raise DataError(f"最新一条是 {d}，太旧")
    return round(float(b[col].iloc[0]) / 100, 8), d.isoformat()


def rate_item(name: str, value: float, date: str, source: str, status: str, why: str = "") -> dict:
    """折现率一个输入的来源记录；字段与 status 的含义同 us-dcf 的 `us_rates.item`。"""
    return dict(name=name, value=round(float(value), 8), date=date, source=source, status=status, why=why)


def riskfree_input(as_of: dt.date | None = None, given: dict | None = None) -> dict:
    """无风险利率：上游从账本给的（与研报正文同一个数）→ 东财 → 中债曲线 → 常量。用了常量由上层标 ⚠
    （2026-12-22：此前静默改用常量，只在工作簿备注里写一句）。"""
    if given:
        return rate_item("无风险利率", given["value"], given["date"], given["source"], "live")
    why = []
    for src, status, fn in (("东财中美国债收益率", "live", lambda: fetch_riskfree(as_of) if as_of is not None else fetch_riskfree()),
                            ("中债国债收益率曲线", "backup", lambda: _chinabond(as_of))):
        try:
            v, d = fn()
            return rate_item("无风险利率", v, d, src, status, "；".join(why))
        except DataError as e:
            why.append(f"{src}：{e}")
        except Exception as e:                              # noqa: BLE001 —— 上游接口的异常五花八门，只留类型
            why.append(f"{src}：取数出错（{type(e).__name__}）")
    return rate_item("无风险利率", RF_CONST, "", "写死的常量", "constant", "；".join(why))


PE_SANE = (5.0, 100.0)                           # 上证综指滚动市盈率的合理范围，超出视为数据坏了
ERP_CONST, ERP_MIN, ERP_MAX = .06, .04, .07      # 取不到时的固定值；隐含值的上下限（用户 2026-12-22 定）


def _index_pe(as_of: dt.date | None = None) -> tuple[float, str]:
    """上证综指滚动市盈率（中证指数官网），取**早于**分析时点的最近一条：官网收盘后才更新当日值。"""
    import akshare as ak
    end = as_of or dt.date.today()
    b = ak.stock_zh_index_hist_csindex(symbol="000001", start_date=(end - dt.timedelta(days=45)).strftime("%Y%m%d"),
                                       end_date=end.strftime("%Y%m%d")).dropna(subset=["滚动市盈率"])
    b = b[pd.to_datetime(b["日期"]) < pd.Timestamp(end)].sort_values("日期").tail(1)
    if b.empty:
        raise DataError("分析时点前没有数据")
    d, pe = pd.Timestamp(b["日期"].iloc[0]).date(), float(b["滚动市盈率"].iloc[0])
    if (end - d).days > RF_MAX_AGE:
        raise DataError(f"最新一条是 {d}，太旧")
    if not PE_SANE[0] <= pe <= PE_SANE[1]:                  # 数据坏了时上下限会把它悄悄压成 4% 或 7%，看不出来
        raise DataError(f"{d} 的市盈率是 {pe}，不能用")
    return pe, d.isoformat()


def erp_input(rf: float, as_of: dt.date | None = None) -> dict:
    """股权风险溢价 = 1 ÷ 上证综指滚动市盈率 − 十年期国债利率，限在 4%–7%。

    与 β 用同一个指数、与 Ke 用同一个 `rf`。此前写死 6%（出处是美国市场的历史值），回测误差与偏差都更大；
    隐含值随市场变，最低到过 1%，所以加上下限。取不到退回 6%，由上层标 ⚠。"""
    name = "股权风险溢价"
    try:
        pe, d = _index_pe(as_of)
    except Exception as e:                                  # noqa: BLE001 —— 上游接口的异常五花八门
        why = str(e) if isinstance(e, DataError) else f"取数出错（{type(e).__name__}）"
        return rate_item(name, ERP_CONST, "", "写死的常量", "constant", f"上证综指滚动市盈率：{why}")
    raw = 1 / pe - rf
    v = min(ERP_MAX, max(ERP_MIN, raw))
    src = f"1 ÷ 上证综指滚动市盈率 {pe:.2f} − 无风险利率 {rf:.2%}，中证指数官网"
    if v == raw:
        return rate_item(name, round(v, 4), d, src, "live")
    side = f"低于下限 {ERP_MIN:.0%}，按下限取" if raw < v else f"高于上限 {ERP_MAX:.0%}，按上限取"
    return rate_item(name, v, d, src, "clamped", f"推算为 {raw:.2%}，{side}")


def rate_label(x: dict) -> str:
    """工作簿备注：来源与日期；用了常量时写明原因。"""
    if x["status"] == "constant":
        return f"⚠ 用了常量，不是市场值，请核对（{x['why']}）"
    return x["source"] + (f"，{x['date']}" if x["date"] else "") + {"backup": f"（备用来源；{x['why']}）", "clamped": f"；{x['why']}"}.get(x["status"], "")


# ============================================================
# 第二数据源：东财 datacenter（用于交叉校验 + 折旧摊销明细）
# ============================================================
# 新浪只给【直接法】现金流量表，没有「补充资料」——固定资产折旧与无形资产摊销
# 都在那一节里。所以原来只能从 OCF 倒推 D&A，分子含无形/使用权摊销而分母只有
# 固定资产，口径不严（README 不足 #8）。东财 datacenter 有完整的间接法补充资料。
#
# 注意：被本机代理拦截的是 push2.eastmoney.com / push2his.eastmoney.com，
# datacenter.eastmoney.com 实测可达（39KB / 0.2s），不要一竿子打翻。
EM_BASE = ("https://datacenter.eastmoney.com/securities/api/data/v1/get"
           "?reportName={rn}&columns=ALL&filter=(SECUCODE%3D%22{code}%22)"
           "&pageSize={n}&sortColumns=REPORT_DATE&sortTypes=-1")
EM_REPORTS = {"income": "RPT_F10_FINANCE_GINCOME",
              "balance": "RPT_F10_FINANCE_GBALANCE",
              "cashflow": "RPT_F10_FINANCE_GCASHFLOW"}
EM_HDR = {"User-Agent": "Mozilla/5.0",
          "Referer": "https://emweb.securities.eastmoney.com/"}


def _em_secucode(code: str) -> str:
    return f"{code}.{'SH' if _mk(code) == 'sh' else ('BJ' if _mk(code) == 'bj' else 'SZ')}"


def fetch_eastmoney(code: str, n: int = 24) -> dict:
    """东财 datacenter 三表。返回 {表: {报告期(YYYYMMDD): {字段: 值(亿元)}}}。

    取数失败不抛错 —— 它是【交叉校验源】与【折旧摊销明细源】，
    主链路仍走新浪。失败时降级并在诊断里标注，绝不静默当成"一致"。"""
    out, errs = {}, []
    for key, rn in EM_REPORTS.items():
        try:
            url = EM_BASE.format(rn=rn, code=_em_secucode(code), n=n)
            d = json.loads(_http(url, EM_HDR["Referer"], timeout=20).decode("utf-8", "replace"))
            rows = (d.get("result") or {}).get("data") or []
            # 东财用 HTTP 200 + success:false / code:9201「返回数据为空」表示查无此数据，
            # 不抛异常。只靠 try/except 判失败会把「空」误当成「取到了且没差异」。
            if d.get("success") is False or not rows:
                raise ValueError(f"empty(success={d.get('success')},code={d.get('code')})")
            per = {}
            for r in rows:
                p = str(r.get("REPORT_DATE", ""))[:10].replace("-", "")
                if len(p) != 8:
                    continue
                per[p] = {k: (v / YI if isinstance(v, (int, float)) else v)
                          for k, v in r.items() if not k.endswith("_YOY")}
            out[key] = per
        except Exception as e:
            errs.append(f"{key}: {type(e).__name__}")
            out[key] = {}
    out["_errors"] = errs
    return out


# 折旧与摊销的间接法字段（东财命名）
EM_DEPR = ["FA_IR_DEPR"]                                   # 固定资产折旧、油气折耗、生产性生物资产折旧
EM_AMORT = ["IA_AMORTIZE", "LPE_AMORTIZE", "USERIGHT_ASSET_AMORTIZE"]  # 无形/长期待摊/使用权


def em_depr_amort(em: dict, period: str) -> tuple[float | None, float | None]:
    """返回 (折旧, 摊销)，单位亿元。任一缺失返回 None —— 不填 0。"""
    row = (em.get("cashflow") or {}).get(period)
    if not row:
        return None, None
    dep = row.get("FA_IR_DEPR")
    amo = [row.get(k) for k in EM_AMORT]
    amo = [x for x in amo if isinstance(x, (int, float))]
    return (dep if isinstance(dep, (int, float)) else None,
            sum(amo) if amo else None)


# 新浪科目 ↔ 东财字段 的对照表，用于双源交叉校验
XCHECK_MAP = [
    ("income", "营业总收入", "TOTAL_OPERATE_INCOME"),
    ("income", "营业成本", "OPERATE_COST"),
    ("income", "营业利润", "OPERATE_PROFIT"),
    ("income", "利润总额", "TOTAL_PROFIT"),
    ("income", "净利润", "NETPROFIT"),
    ("income", "归属于母公司所有者的净利润", "PARENT_NETPROFIT"),
    ("income", "研发费用", "RESEARCH_EXPENSE"),
    ("income", "财务费用", "FINANCE_EXPENSE"),
    ("balance", "资产总计", "TOTAL_ASSETS"),
    ("balance", "负债合计", "TOTAL_LIABILITIES"),
    ("balance", "货币资金", "MONETARYFUNDS"),
    ("balance", "存货", "INVENTORY"),
    ("balance", "固定资产净额", "FIXED_ASSET"),
    ("cashflow", "经营活动产生的现金流量净额", "NETCASH_OPERATE"),
    ("cashflow", "购建固定资产、无形资产和其他长期资产所支付的现金", "CONSTRUCT_LONG_ASSET"),
]


def cross_check(sina: dict, em: dict, periods: list[str], tol: float = 0.005,
                min_cov: float = 0.60) -> dict:
    """新浪 ↔ 东财 双源比对。

    这【不是】锦上添花：美股版加上双源校验的当天就抓出一个静默错误
    （MSFT 的 D&A 少算 122 亿美元）。A 股版此前是单一数据源，
    README 不足 #7 说的就是这个。

    三态返回：一致 / 不一致 / 不可用。绝不因为"没发现不一致"就报"一致"。

    「不可用」由【实际比较对数】判定，不由异常判定 —— 曾经的写法要求抛过异常才降级，
    于是东财返回空、字段改名、或三张表里坏掉一张时，比较 0 次仍然报「全部一致」。
    现在：可比对数 ÷ 应比对数 < min_cov 一律 ok=None，并把 n_compared 交给调用方。"""
    rows, n_cmp, n_exp, missing = [], 0, 0, set()
    per_sheet = {sh: [0, 0] for sh, _, _ in XCHECK_MAP}     # 表 -> [已比对, 应比对]
    for sheet, sina_item, em_field in XCHECK_MAP:
        df = sina.get(sheet)
        emp = em.get(sheet) or {}
        if df is None:
            continue
        for p in periods:
            a = val(df, sina_item, p)
            if a is None:
                continue
            n_exp += 1                       # 新浪有值 = 本该被校验
            per_sheet[sheet][1] += 1
            b = (emp.get(p) or {}).get(em_field)
            if not isinstance(b, (int, float)):
                missing.add(f"{sheet}.{em_field}")
                continue
            n_cmp += 1; per_sheet[sheet][0] += 1
            if abs(a) < 1e-6 and abs(b) < 1e-6:
                continue
            den = max(abs(a), abs(b), 0.01)
            if abs(a - b) / den > tol:
                rows.append(dict(期=p, 科目=sina_item, 新浪=round(a, 4),
                                 东财=round(b, 4), 偏差=f"{abs(a-b)/den:.1%}"))
    cov = (n_cmp / n_exp) if n_exp else 0.0
    # 整张表颗粒无收 = 该表完全没被校验。全局覆盖率挡不住它（现金流量表只占 10/75），
    # 而资本开支率正是从现金流量表校准的 —— 必须按表单独设底线。
    blind = [sh for sh, (c_, e_) in per_sheet.items() if e_ > 0 and c_ == 0]
    base = dict(n_compared=n_cmp, n_expected=n_exp, coverage=round(cov, 4),
                per_sheet={k: f"{v[0]}/{v[1]}" for k, v in per_sheet.items()},
                detail=em.get("_errors") or [], missing=sorted(missing)[:8])
    if blind:
        return dict(ok=None, rows=[], **base,
                    note=(f"交叉校验【不可用】：{'、'.join(blind)} 整张表一项都没比对上"
                          f"（其余已比对 {n_cmp}/{n_exp} 项）—— 这不等于「一致」"))
    if n_cmp == 0 or cov < min_cov:
        return dict(ok=None, rows=[], **base,
                    note=(f"交叉校验【不可用】：仅比对了 {n_cmp}/{n_exp} 项"
                          f"（覆盖率 {cov:.0%} < 下限 {min_cov:.0%}）—— "
                          "这不等于「一致」，本次实质上仍是新浪单一来源"))
    if rows:
        return dict(ok=False, rows=rows, **base,
                    note=f"{len(rows)} 处不一致（已比对 {n_cmp}/{n_exp} 项）")
    return dict(ok=True, rows=[], **base,
                note=f"已比对 {n_cmp}/{n_exp} 项，新浪与东财全部一致")
