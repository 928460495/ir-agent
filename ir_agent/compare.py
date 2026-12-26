"""两版研究结果比较（第二批第 6 项）：输入差异、结论差异、每股差额来自哪一组假设。不用 AI，不自动重跑。

    python -m ir_agent.compare [--json] 目录A 目录B

每股差额的拆分：把 A 工作簿的输入逐组换成 B 的，用独立复算脚本逐步重算；换的顺序会影响各组份额，
所以正反各做一遍取平均。每一遍的各步之和都等于总差额，平均后仍然相等。
"""
from __future__ import annotations

import copy
import json
import re
import sys
from datetime import date
from pathlib import Path

from ir_agent import run_inputs as RI

FILE, MD = "compare.json", "compare.md"
MATERIAL = 0.05                                 # 每股差到这个比例（或护城河、行业周期不同）就要写进「不确定性」
GROUPS = ("增速", "毛利率", "费用率", "资本开支与税率", "稳态与终值", "折现率与净负债", "首年锚定、历史数据与其他")
_OPEX = ("rd", "sga", "oth", "sell", "admin")
_DEBT = re.compile(r"现金|货币资金|交易性金融|短期投资|债务|债券|借款|到期非流动负债|有息负债|租赁负债|少数股东权益|夹层")
_TERMINAL = ("终值 ROIC", "终值所得税率", "永续增长率")
CASES = "（悲观/中性/乐观"
_LABEL = {"commit": "代码", "models": "模型", "as_of": "分析时点", "facts": "账本数据", "docs": "资料", "human_edits": "人工改动",
          "prompts": "第一个提示词"}
_STEP = {"analyse": "资料与定性", "brief": "预研与简报", "assume": "判断项", "value": "估值与研报"}


# ── 读一版结论 ───────────────────────────────────────────────────

def _lines(p: Path, key: str) -> list[list[str]]:
    from ir_agent.lineparse import keyed
    try:
        return [[x.strip() for x in m.group(1).split("|")] for m in keyed(key).finditer(p.read_text(encoding="utf-8"))]
    except OSError:
        return []


def workbook(d: Path) -> Path | None:
    got = sorted((p for p in d.glob("*_DCF_*.xlsx") if not p.name.startswith("~$")), key=lambda p: p.stat().st_mtime)
    return got[-1] if got else None


def _json(p: Path) -> dict:
    try:
        x = json.loads(p.read_text(encoding="utf-8"))
        return x if isinstance(x, dict) else {}
    except (OSError, ValueError):
        return {}


def conclusions(d: Path) -> dict[str, str]:
    """一版的结论：名称 → 一句话。只列能逐项对上的。"""
    out: dict[str, str] = {}
    if (m := _lines(d / "strategy.md", "护城河")):
        out["护城河"] = "；".join(sorted(f"{x[0]}（{x[1]}）" for x in m if len(x) > 1))
    if (c := _lines(d / "macro_view.md", "行业周期")):
        out["行业周期"] = c[0][0]
    a = _json(d / "assumptions.json")
    model = a.get("model") or {}
    name = {f.get("key"): f.get("short") or f.get("label") for f in model.get("factors") or []}
    if name:
        out["因子"] = "、".join(sorted(str(x) for x in name.values()))
    for k, lbl in (("revenue", "营收公式"), ("gross_margin", "毛利率公式")):
        if (f := (model.get("formulas") or {}).get(k)):
            out[lbl] = str(f)
    vals: dict[str, list] = {}
    for r in [*(a.get("rows") or []), *(a.get("opex_rows") or []), *(a.get("steady_rows") or [])]:
        drv = str(r.get("driver") or "")
        n = name.get(r.get("factor_key")) or {"growth": "营收增速", "gm": "毛利率"}.get(drv) or drv.split(":", 1)[-1]
        vals.setdefault(n, []).append((int(r.get("year") or 0), "/".join(f"{float(r.get(k) or 0):g}" for k in ("bear", "base", "bull"))))
    for n, v in vals.items():
        years = "，逐年" if v[0][0] else ""
        out[f"{n}{CASES}{years}）"] = "；".join(x for _, x in sorted(v))
    return out


def _differ(x: dict, y: dict) -> list[dict]:
    """逐项不同的结论。只有一版才有的因子不逐个列取值：「因子」一行已经写明两版各用哪些；费用率、稳态另列一行名字。"""
    def alone(p, q):
        own = set(p.get("因子", "").split("、"))
        return "、".join(n for k in p if CASES in k and k not in q and (n := k.split(CASES)[0]) not in own
                        and not n.startswith(("营收增速", "毛利率"))) or "没有"
    one = (alone(x, y), alone(y, x))
    extra = [{"what": "只有一版才有的判断项", "a": one[0], "b": one[1]}] if set(one) != {"没有"} else []
    return extra + [{"what": k, "a": x.get(k, "没有这一项"), "b": y.get(k, "没有这一项")} for k in {**x, **y}
            if x.get(k) != y.get(k) and (CASES not in k or (k in x and k in y))]


# ── 每股 ─────────────────────────────────────────────────────────

def _engine(code: str):
    from ir_agent import dcf
    return dcf._load_for(code)[3] if hasattr(dcf, "_load_for") else dcf._load(dcf.DEFAULT_DIR)[3]


def _inputs(V, path: Path) -> dict:
    """中性档的输入（工作簿停在别的情景也按中性读）。"""
    from openpyxl import load_workbook
    wb = load_workbook(path)
    for ws in wb.worksheets[:3]:
        for row in ws.iter_rows(max_col=2):
            if str(row[0].value or "").startswith("选择情景"):
                row[1].value = 2
    return V.read_inputs(str(path), wb=wb)


def _ps(V, inp: dict) -> float:
    return float(V.recompute(copy.deepcopy(inp))[1]["ps"])


def _group(path: tuple, cn: bool) -> str:
    k, sub = path[0], path[1] if len(path) > 1 else ""
    if k == "judged" and sub in _OPEX:
        return "费用率"
    if k == "judged" and sub in ("capex", "tax") and not cn:
        return "资本开支与税率"
    if (k == "judged" and (sub == "growth" or (cn and sub == "capex"))) or k == "dg":      # A 股资本开支由增速反推
        return "增速"
    if (k == "judged" and sub == "gm") or k == "dm":
        return "毛利率"
    if k == "steady" or (k == "dcf" and str(sub).startswith(_TERMINAL)):
        return "稳态与终值"
    if (k == "dcf" and not re.search("研发|非无形", str(sub))) or (k == "o" and _DEBT.search(str(sub))):
        return "折现率与净负债"
    return GROUPS[-1]


_NEST = ("judged", "dcf", "o", "steady", "gen")
_DERIVED = ("growth", "gm", "rd", "sga", "oth", "sell", "admin", "capex", "sbc", "tax")         # 展开后的路径，重算时现算


def _mix(a: dict, b: dict, take: set, cn: bool) -> dict:
    out = {}
    for k in {**a, **b}:
        if k in _DERIVED:
            continue
        if k in _NEST:
            x, y = a.get(k) or {}, b.get(k) or {}
            out[k] = {}
            for s in {**x, **y}:
                src = y if _group((k, s), cn) in take else x
                if s in src:
                    out[k][s] = src[s]
        else:
            src = b if _group((k,), cn) in take else a
            if k in src:
                out[k] = src[k]
    return out


def attribute(V, a: dict, b: dict) -> list[dict]:
    """[{group, amount}]，合计等于 b − a；没有影响的组不列。"""
    cn = "sell" in a["judged"]
    amt = dict.fromkeys(GROUPS, 0.0)
    for order in (GROUPS, GROUPS[::-1]):
        take: set = set()
        prev = _ps(V, _mix(a, b, take, cn))
        for g in order:
            take.add(g)
            cur = _ps(V, _mix(a, b, take, cn))
            amt[g] += (cur - prev) / 2
            prev = cur
    return [{"group": g, "amount": round(v, 4)} for g, v in amt.items() if abs(v) >= 5e-5]


def _paths(inp: dict) -> dict:
    """公式合成之后的中性值：两版因子不同时，只有这一层能直接对上。"""
    j = inp["judged"]
    return {f"合成后的{n}（中性，逐年）": "、".join(f"{float(v):.1%}" for v in j[k][:int(inp["nj"])])
            for k, n in (("growth", "营收增速"), ("gm", "毛利率"))}


def per_share(a: Path, b: Path, code: str) -> tuple[dict, list[dict]]:
    """（每股差额与拆分，两版合成后的增速与毛利率）。"""
    from ir_agent.market import money_unit
    out = {"a": None, "b": None, "diff": None, "pct": None, "unit": money_unit(code), "groups": [], "note": ""}
    inp = {}
    try:
        V = _engine(code)
        for k, d in (("a", a), ("b", b)):
            if (w := workbook(d)) is None:
                raise ValueError(f"「{d.name}」没有估值工作簿")
            inp[k] = _inputs(V, w)
            out[k] = round(_ps(V, inp[k]), 4)
    except Exception as e:                                  # noqa: BLE001 —— 旧格式、坏文件：写明，不报错
        out["note"] = f"有一版的工作簿读不了，没有拆分（{e.__class__.__name__}: {str(e)[:80]}）"
        return out, [{}, {}]
    paths = [_paths(inp["a"]), _paths(inp["b"])]
    out["diff"] = round(out["b"] - out["a"], 4)
    out["pct"] = round(out["diff"] / abs(out["a"]), 4) if out["a"] else None
    if [inp["a"][k] for k in ("hdr", "nj")] != [inp["b"][k] for k in ("hdr", "nj")]:
        out["note"] = "两版的预测年份不同，每股差额没有拆分"
        return out, paths
    try:
        out["groups"] = attribute(V, inp["a"], inp["b"])
    except Exception as e:                                  # noqa: BLE001
        out["note"] = f"两版的模型结构不同，每股差额没有拆分（{e.__class__.__name__}）"
        return out, paths
    if abs(sum(g["amount"] for g in out["groups"]) - out["diff"]) > 1e-3 * max(1.0, abs(out["a"])):
        out["groups"], out["note"] = [], "拆分的合计与总差额对不上，没有列出"
    return out, paths


# ── 输入 ─────────────────────────────────────────────────────────

def _docs(x: list, y: list) -> str:
    a, b = {d["id"]: d["sha"] for d in x}, {d["id"]: d["sha"] for d in y}
    return (f"只在前一版 {len(a.keys() - b.keys())} 份、只在后一版 {len(b.keys() - a.keys())} 份、"
            f"内容变了 {sum(a[k] != b[k] for k in a.keys() & b.keys())} 份")


def inputs(a: Path, b: Path) -> dict:
    """{same: True|False|None, diffs, missing}。None = 有一版（或某一步）当时没有记录，不能说相同。"""
    x, y = ({k: v for k, v in RI.read(d).items() if RI.usable(v)} for d in (a, b))
    diffs = []
    for s in [k for k in _STEP if k in x and k in y]:
        p, q = x[s], y[s]

        def add(key, m, n):
            diffs.append({"step": _STEP[s], "what": _LABEL[key], "a": m, "b": n})
        if p.get("code_sha") != q.get("code_sha"):
            def ver(r):
                return (r.get("commit") or "没有提交号")[:7] + ("（有未提交的改动）" if r.get("dirty") else "")
            add("commit", ver(p), ver(q))
        if p.get("models") != q.get("models"):
            ks = [k for k in {**(p.get("models") or {}), **(q.get("models") or {})}
                  if (p.get("models") or {}).get(k) != (q.get("models") or {}).get(k)]
            add("models", *("、".join(f"{k}={(r.get('models') or {}).get(k)}" for k in ks) for r in (p, q)))
        for k in ("as_of", "human_edits"):
            if p.get(k) != q.get(k):
                add(k, str(p.get(k)), str(q.get(k)))
        if p.get("facts") != q.get("facts"):
            add("facts", *(f"{(r.get('facts') or {}).get('n', 0)} 条" for r in (p, q)))
        if p.get("docs") != q.get("docs"):
            add("docs", f"{len(p.get('docs') or [])} 份", f"{len(q.get('docs') or [])} 份；" + _docs(p.get("docs") or [], q.get("docs") or []))
        if s == "analyse":          # 只比最前面那个：后面的提示词带着模型前面写的话，本来就会不同
            m, n = (r.get("prompts") or {} for r in (p, q))
            k = next(iter(m), None)
            if k in n and m[k] != n[k]:
                add("prompts", m[k][:7], n[k][:7])
    m, n = RI.edited(a), RI.edited(b)
    if x and y and m != n:
        def names(e):
            return "、".join(sorted(e)) or "没有"
        diffs.append({"step": "人改过的文件", "what": _LABEL["human_edits"], "a": names(m), "b": names(n) + ("（改的内容不同）" if set(m) == set(n) else "")})
    missing = [_STEP[s] for s in _STEP if not (s in x and s in y)]       # 两版都缺的步骤也说不准
    if not x or not y:
        missing = ["前一版" if not x else "", "后一版" if not y else ""]
        missing = [m for m in missing if m]
    return {"same": False if diffs else (None if missing or not x else True), "diffs": diffs, "missing": missing}


# ── 合起来 ───────────────────────────────────────────────────────

def _verdict(inp: dict, changed: bool, compared: bool = True) -> str:
    if not changed:
        return "两版结论没有差异。" if compared else "能比的几项没有差异；每股价值没有比到。"
    if inp["diffs"]:
        what = "、".join(dict.fromkeys(d["what"] for d in inp["diffs"]))
        tail = f"（{'、'.join(inp['missing'])}当时没有记录）" if inp["missing"] else ""
        return f"两版的输入有别：{what}{tail}。不能断言这就是结论不同的原因。"
    if inp["same"] is None:
        return f"{'、'.join(inp['missing'])}当时没有记录输入，不能判断原因。"
    return "记录到的输入全部相同，结论仍不同：属于模型随机差异。"


def compare(a, b) -> dict:
    """`a` 前一版，`b` 后一版。结果里只写目录名，不写本机路径。"""
    a, b = Path(a), Path(b)
    code = str(_json(b / "state.json").get("code") or _json(b / "assumptions.json").get("code") or "")
    x, y = conclusions(a), conclusions(b)
    ps, paths = per_share(a, b, code)
    con, inp = _differ({**x, **paths[0]}, {**y, **paths[1]}), inputs(a, b)
    changed = bool(con) or bool(ps["diff"])
    return {"schema": 1, "a": a.name, "b": b.name, "code": code, "inputs": inp, "conclusions": con, "per_share": ps,
            "verdict": _verdict(inp, changed, ps["diff"] is not None),
            "material": bool({"护城河", "行业周期"} & {c["what"] for c in con}) or abs(ps["pct"] or 0) >= MATERIAL}


def text(r: dict) -> str:
    ps, u = r["per_share"], r["per_share"]["unit"]
    out = [f"前一版：{r['a']}；后一版：{r['b']}", "", r["verdict"], ""]
    if ps["diff"] is not None:
        out.append(f"每股（中性）：{ps['a']:,.2f} → {ps['b']:,.2f} {u}（{ps['diff']:+,.2f}"
                   + (f"，{ps['pct']:+.1%}）" if ps["pct"] is not None else "）"))
    if ps["groups"]:
        out += ["", "| 差额来自 | 每股 |", "|---|---|", *(f"| {g['group']} | {g['amount']:+,.2f} |" for g in ps["groups"]),
                "", "把前一版的假设逐组换成后一版的，正反两种顺序各算一次取平均。"]
    if ps["note"]:
        out.append(ps["note"] + "。")
    if r["inputs"]["diffs"]:
        out += ["", "| 输入差异 | 步骤 | 前一版 | 后一版 |", "|---|---|---|---|",
                *(f"| {d['what']} | {d['step']} | {d['a']} | {d['b']} |" for d in r["inputs"]["diffs"])]
    if r["conclusions"]:
        def cell(s):
            return str(s).replace("|", "／").replace("\n", " ")
        out += ["", "| 结论差异 | 前一版 | 后一版 |", "|---|---|---|",
                *(f"| {cell(c['what'])} | {cell(c['a'])} | {cell(c['b'])} |" for c in r["conclusions"])]
    return "\n".join(out)


def previous(out: Path, code: str, as_of: date) -> Path | None:
    """同一父目录里同公司、同时点、比本版早完成估值的最近一版。"""
    mine = workbook(out)
    now = mine.stat().st_mtime if mine else float("inf")
    got = []
    for d in out.resolve().parent.iterdir():
        if not d.is_dir() or d == out.resolve() or (w := workbook(d)) is None:
            continue
        s = _json(d / "state.json")
        if str(s.get("code") or "").upper() == code.upper() and s.get("as_of") == str(as_of) and w.stat().st_mtime < now:
            got.append((w.stat().st_mtime, d))
    return max(got)[1] if got else None


def auto(out, code: str, as_of: date) -> dict | None:
    """有上一版就比较并写 `compare.json`、`compare.md`；没有就不显示。"""
    out = Path(out)
    for f in (FILE, MD):                                    # 先删：比较没做成时，不能留着过期的
        (out / f).unlink(missing_ok=True)
    if (p := previous(out, code, as_of)) is None:
        return None
    r = compare(p, out)
    (out / FILE).write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / MD).write_text("# 与上一版比较\n\n" + text(r) + "\n", encoding="utf-8")
    return r


def for_report(r: dict | None) -> tuple[str, str]:
    """（进提示词的一句话，附录）。提示词里不带数字：正文只能引用账本里的数。"""
    if not r:
        return "", ""
    line = ""
    if r["material"]:
        kinds = [c["what"] for c in r["conclusions"] if c["what"] in ("护城河", "行业周期")]
        if abs(r["per_share"]["pct"] or 0) >= MATERIAL:
            kinds.insert(0, "每股价值")
        line = (f"**同一公司、同一分析时点的上一版结论不同（{'、'.join(kinds)}）**：在「不确定性」里写明这一点，"
                "说明逐项差异见附录；不取平均，不说哪一版更对，也不要把输入差异写成原因。")
    return line, "\n\n---\n\n## 与上一版比较\n\n" + text(r) + "\n"


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if (as_json := "--json" in argv):                       # 给网站用：与 compare.json 同一结构
        argv.remove("--json")
    if len(argv) != 2 or not all(Path(x).is_dir() for x in argv):
        print("用法：python -m ir_agent.compare 目录A 目录B（两个都要是已有的结果目录）", file=sys.stderr)
        return 2
    r = compare(*argv)
    print(json.dumps(r, ensure_ascii=False) if as_json else text(r))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
