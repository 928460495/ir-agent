"""给两份成稿打分（2026-12-28）：同一套四项标准，不说哪份新哪份旧，两种先后顺序各打一次。

标准与分章写作里的深度检查相同（`compose.DIMS`）。只给正文：开头的提示、附录、数据来源表都去掉，
不让模型从格式猜出版本。篇幅不计分。
"""
from __future__ import annotations

import re

from ir_agent.compose import DIMS, _ask, _json, _text

NAMES = ("甲", "乙")
_TAILS = re.compile(r"^(?:---\n+)?## (?:数据来源|与上一版比较|⚠.*)$", re.M)
_CHART = re.compile(r"^[ \t]*\{\{图[:：]\s*[a-z_]+\s*(?:[|｜]([^}\n]*))?\}\}[ \t]*$", re.M)      # 只留图的标题，不露出标记
_MARK = re.compile(r"【待人工裁决：[^】]*】")

PROMPT = f"""你是研究总监。下面是两份关于同一家公司的研究报告，用的是同一批数据。请分别评价写得够不够深。

**四项各打 1 到 5 分**（3 分是合格，5 分是可以直接交给专业投资人）
{chr(10).join(f"- {k}：{v}" for k, v in DIMS.items())}

**打分的规矩**
- 两份各自按标准打分，可以同分。先后顺序没有含义。
- 篇幅长短不计分。短而讲透的给高分，长而重复的要扣分。
- 有依据的明确判断是优点，不要因为没有写另一面就扣分。
- 理由要指到具体的段落或判断，不说空话。
- errors 只写会让读者对公司或估值得出错误结论的问题，例如前后矛盾、因果不成立、口径混用；没有就给空列表。

只输出一个 JSON，两份各写一遍：
{{"甲": {{"scores": {{"complete": 3, "logic": 3, "assumption": 3, "cause": 3}}, "reasons": {{"complete": "…", "logic": "…",
 "assumption": "…", "cause": "…"}}, "errors": ["…"]}}, "乙": {{…}}}}
"""


def body_of(text: str) -> str:
    """成稿 → 只剩正文。"""
    m = _TAILS.search(text)
    text = text[:m.start()] if m else text
    lines = text.splitlines()
    while lines and (not lines[0].strip() or lines[0].startswith(">")):
        lines.pop(0)
    lines = _CHART.sub(lambda m: f"（图：{m.group(1) or '见图表'}）", "\n".join(lines)).split("\n")
    return re.sub(r"\n+---\s*$", "", _MARK.sub("", "\n".join(lines))).strip()


def check(raw: str) -> tuple[dict | None, list[str]]:
    d = _json(raw)
    if d is None:
        return None, ["读不出 JSON，只输出一个完整的 JSON"]
    out, bad = {}, []
    for n in NAMES:
        x = d.get(n) if isinstance(d.get(n), dict) else {}
        sc, why, err = (x.get(k) for k in ("scores", "reasons", "errors"))
        sc, why = sc if isinstance(sc, dict) else {}, why if isinstance(why, dict) else {}
        bad += [f"{n}.scores.{k} 要写 1 到 5 的整数" for k in DIMS if type(sc.get(k)) is not int or not 1 <= sc[k] <= 5]
        if not isinstance(err, list):
            bad.append(f"{n} 缺 errors，没有就写空列表")
            err = []
        out[n] = {"scores": {k: sc.get(k) for k in DIMS}, "reasons": {k: _text(why.get(k)) for k in DIMS},
                  "errors": [_text(e) for e in err if _text(e)]}
    return out, bad


def compare(a: str, b: str, client) -> dict:
    """两份成稿 → {"a": …, "b": …, "rounds": […]}；a、b 是两次的平均分，rounds 是每次的原始结果。"""
    a, b = body_of(a), body_of(b)
    if not a or not b:
        raise ValueError("有一份没有正文")
    rounds = []
    for first, second, order in ((a, b, ("a", "b")), (b, a, ("b", "a"))):
        got = _ask(client, f"{PROMPT}\n\n==== 报告甲 ====\n{first}\n\n==== 报告乙 ====\n{second}\n", check, "打分")
        rounds.append({"order": list(order), **{who: got[n] for n, who in zip(NAMES, order)}})
    out: dict = {"rounds": rounds}
    for who in ("a", "b"):
        sc = {k: sum(r[who]["scores"][k] for r in rounds) / 2 for k in DIMS}
        out[who] = {"scores": sc, "total": sum(sc.values())}
    # 换了先后顺序，谁好谁差就反过来：说明差距在误差之内
    gap = [sum(r["a"]["scores"].values()) - sum(r["b"]["scores"].values()) for r in rounds]
    out["stable"] = gap[0] * gap[1] > 0
    return out
