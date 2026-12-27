"""亏损年份的所得税与亏损结转（算法版本 3，2026-12-27）。两份引擎（ashare-dcf、us-dcf）共用同一份。

版本 2 及以前，每年的税 = 利润 × 税率：亏损那年税是负数，等于国家当年退税，而以后盈利时又照全额交税。
现在：亏损那年不交税也不退税，亏掉的钱记下来，以后盈利时先抵再交税。

- 美国：2017 年以后的亏损可一直往后结转，每年最多抵当年应税利润的 80%（IRS Form 172 说明，26 U.S.C. §172）。
- 中国：往后结转 5 年；高新技术企业、科技型中小企业 10 年（财税〔2018〕76 号）；没有 80% 的上限。

逐年关系：可用余额 A、当年利润 E、计税利润 B
    B = max(0, E) − max(0, min(A, 上限 × E))；  下一年的 A = min(A + B − E, 还没过期的亏损合计)
"""
from __future__ import annotations

import numpy as np

OPENING, CAP, YEARS = "期初可抵扣亏损", "亏损抵扣上限（占当年利润）", "亏损结转年数（99=不过期）"
VERSION = 3                    # 从这个算法版本起按上面的规则算税


class Pool:
    """一条利润路径的亏损余额。数可以是标量，也可以是蒙特卡洛的数组。"""

    def __init__(self, gen: dict, on: bool):
        self.on = on
        self.open, self.cap, self.years = (float(gen.get(OPENING, 0)), float(gen.get(CAP, 1)), float(gen.get(YEARS, 99)))
        self.left, self.lost = self.open, []

    def tax(self, profit, rate):
        """按年依次调用。返回当年所得税。"""
        if not self.on:
            return profit * rate
        t = len(self.lost) + 1
        alive = (self.open if t <= self.years else 0.0) + sum(x for k, x in enumerate(self.lost, 1) if t - k <= self.years)
        have = np.minimum(self.left, alive)
        base = np.maximum(0, profit) - np.maximum(0, np.minimum(have, self.cap * profit))
        self.left = have + base - profit
        self.lost.append(np.maximum(0, -profit))
        return base * rate


def cells(t: int, profit, have, base, ref: dict) -> tuple[str, str]:
    """第 t 年「年初可抵扣亏损」「计税利润」两格的公式（不带等号）。

    `profit(k)`、`have(k)`、`base(k)`：第 k 年各格的引用；`ref`：三个参数格的引用，键同 OPENING / CAP / YEARS。"""
    if t == 1:
        a = ref[OPENING]
    else:
        alive = "+".join([f"IF({t}<={ref[YEARS]},{ref[OPENING]},0)"]
                         + [f"IF({t - k}<={ref[YEARS]},MAX(0,-{profit(k)}),0)" for k in range(1, t)])
        a = f"MIN({have(t - 1)}+{base(t - 1)}-{profit(t - 1)},{alive})"
    return a, f"MAX(0,{profit(t)})-MAX(0,MIN({have(t)},{ref[CAP]}*{profit(t)}))"


def params(us: bool, rate: float, opening: tuple = (0.0, "")) -> list[tuple]:
    """假设页「自动校准假设」里的三行：(名称, 值, 格式种类, 说明)。"""
    amount, note = opening
    if us:
        return [(OPENING, amount, "num", note or "以前年度没用完的亏损，盈利时先抵再交税。公司现在盈利时填 0：判断的税率里已经含了它"),
                (CAP, 0.80, "pct", "美国税法：2017 年以后的亏损，每年最多抵当年应税利润的 80%"),
                (YEARS, 99, "int", "美国税法：2017 年以后的亏损一直可以往后抵")]
    ten = rate <= 0.155
    return [(OPENING, amount, "num", "以前年度没用完的亏损（年报「未确认递延所得税资产的可抵扣亏损」）。取不到自动数据，默认 0，偏保守"),
            (CAP, 1.0, "pct", "中国没有比例上限"),
            (YEARS, 10 if ten else 5, "int",
             "高新技术企业、科技型中小企业 10 年（财税〔2018〕76 号），实际税率不超过 15% 的按它填；其他公司 5 年"
             if ten else "一般企业 5 年；高新技术企业、科技型中小企业 10 年（财税〔2018〕76 号），是的话改成 10")]


_DTA = ("DeferredTaxAssetsOperatingLossCarryforwards", "DeferredTaxAssetsTaxLossCarryforwards")


def opening_us(gaap: dict, last: str, profit: float, rate: float) -> tuple[float, str]:
    """美股期初可抵扣亏损（百万美元）。只在公司上年经营亏损时取：盈利公司判断的有效税率已含抵扣，再加就重复了。"""
    if profit >= 0:
        return 0.0, ""
    for tag in ("OperatingLossCarryforwards", *_DTA):
        v = [x["val"] for x in gaap.get(tag, {}).get("units", {}).get("USD", []) if x["end"] == last and x["val"] > 0]
        if v:
            n = max(v) / 1e6 / (1 if tag == "OperatingLossCarryforwards" else rate)
            how = "申报值" if tag == "OperatingLossCarryforwards" else f"由相应的递延所得税资产 ÷ {rate:.0%} 推算"
            return round(n, 1), f"以前年度没用完的亏损，{how}（{last}）；控股权变更等限制没有考虑"
    return 0.0, "公司上年亏损，但年报没有申报结转亏损的合计数，默认 0，偏保守"
