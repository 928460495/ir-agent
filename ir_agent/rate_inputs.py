"""折现率输入 → 告警文字（spec 2026-12-22-discount-rate-inputs）。

引擎（us-dcf / ashare-dcf）交出 `meta["rate_inputs"]`：每个输入一条 `{name, value, date, source, status, why}`。
这里是**唯一**把它变成文字的地方：终端、研报开头、签名前清单三处用同一句。
起因：NVDA-1221 的无风险利率静默用了写死的 4.25%（实际 4.98%），每股高估约 8%，而只有工作簿备注写了一句。

分两类：取数失败用了常量 / 退回粗口径 → 告警（⚠）；换了备用来源、A 股 ERP 碰到上下限 → 普通说明（ℹ）。
"""
from __future__ import annotations

RF = "无风险利率"
GEO = "地区加权后的风险溢价"      # 引擎 us_calibrate._rate_inputs 用同一个名字；换了来源或有保留时说一句
TOLERANCE = 0.0005              # 估值与账本的无风险利率相差超过 5 个基点就告警


def alerts(items: list[dict]) -> list[str]:
    out = []
    for x in items or []:
        if x["status"] == "constant":
            out.append(f"折现率用了常量：{x['name']} {x['value']:.2%}（{x['why']}），不是分析时点的市场值，估值不能直接采用")
        elif x["status"] == "degraded":
            out.append(f"折现率退回默认口径：{x['name']}没取到（{x['why']}），按纯美国 ERP {x['value']:.2%} 计，"
                       "若有海外收入，其国别风险未计入")
        if x.get("warn"):
            out.append(f"折现率口径提醒：{x['warn']}")
    return out


def infos(items: list[dict]) -> list[str]:
    return [f"折现率说明：{x['name']} {x['value']:.2%}（{x['source']}）：{x['why']}"
            for x in items or [] if x["why"] and (x["status"] == "clamped" or x["name"] == GEO)]


def mismatch(items: list[dict], ledger_value: float | None) -> str:
    """估值用的无风险利率与账本（研报正文引用的那条）对不上时的一句话；对得上或无从比较给空串。"""
    rf = next((x for x in items or [] if x["name"] == RF), None)
    if rf is None or ledger_value is None or abs(rf["value"] - ledger_value) <= TOLERANCE:
        return ""
    return f"折现率与账本不一致：{RF}估值用 {rf['value']:.2%}，账本（研报正文引用的）是 {ledger_value:.2%}，请核对"


def banner(alert_lines: list[str], info_lines: list[str]) -> str:
    """签名前清单与研报最上面的一段（代码写的，不经模型）。"""
    out = [f"> ⚠ **{x}。**" for x in alert_lines] + [f"> ℹ {x}。" for x in info_lines]
    return "\n>\n".join(out) + "\n\n" if out else ""


def prompt_line(items: list[dict]) -> str:
    """给撰写者的要求。**不带阿拉伯数字**：进提示词的数字会被当成裸数字驳回。"""
    bad = [x["name"] for x in items or [] if x["status"] == "constant"]
    out = []
    if bad:
        out.append(f"**注意：折现率的{'、'.join(bad)}没有取到市场值，用的是固定常量。** "
                   "估值一节必须写明这一点，并说明估值结果待核对、不能直接采用。")
    if any(x["status"] == "degraded" for x in items or []):
        out.append("**地区风险溢价没有取到，折现率按纯美国股权风险溢价计。** 若公司有海外收入，估值一节须写明其国别风险未计入。")
    return "\n".join(out)


def strip_banner(text: str) -> str:
    """去掉 `banner` 写的那几行。阶段三的清单会作为材料交给阶段四的撰写者，而两次取数的结果可能不同 ——
    本次用没用常量由 `prompt_line` 说，不能让旧告警混进来。"""
    return "".join(x for x in text.splitlines(keepends=True) if not x.startswith(("> ⚠ **折现率", "> ℹ 折现率")))
