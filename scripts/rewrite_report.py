"""只重写研报：数据、估值、材料全部固定，只有写法和模型在变。用来比较新旧两种写法。

    # 旧产物目录没有写作输入：复制一份，重新建模并存下写作输入（要联网取数，不调模型）
    python scripts/rewrite_report.py freeze out/KO-1223-2 试跑/KO-固定 --approved-by 姓名

    # 用固定的输入写一份研报（调用模型，花额度，所以必须加 --paid）；新旧写法各写一份
    python scripts/rewrite_report.py write 试跑/KO-固定 试跑/KO-旧写法 --flow single --paid
    python scripts/rewrite_report.py write 试跑/KO-固定 试跑/KO-新写法 --flow chapters --paid

    # 给两份成稿打分（调用模型，花额度）：不告诉模型哪份新哪份旧，两种先后顺序各打一次
    python scripts/rewrite_report.py score 试跑/KO-旧写法 试跑/KO-新写法 --out 试跑/KO-打分.json --paid

前两条命令都先把目录整份复制到新位置，原来的产物目录一个字不动；新位置已经有东西就拒绝。
`write` 中途断了（例如额度用完），原命令加 `--resume` 接着写。写完另存一份 `试跑记录.json`：
代码版本、模型、花费、用时、字数，和材料有没有变过。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ir_agent import charts, compose, full, models, write_inputs      # noqa: E402
from ir_agent.analyst import AnalystRefused                   # noqa: E402
from ir_agent.audit import audit                              # noqa: E402

RECORD = "试跑记录.json"


def copy_dir(src: Path, dst: Path) -> None:
    """整份复制，去掉上一份研报和它的检查点：留着会被当成这一次的结果。"""
    if not (src / "state.json").exists():
        raise SystemExit(f"{src} 不是产物目录（没有 state.json）")
    if dst.resolve().is_relative_to(src.resolve()):
        raise SystemExit("新目录不能放在原目录里面")
    if dst.exists() and any(dst.iterdir()):
        raise SystemExit(f"{dst} 已经有文件，请换一个新目录")
    shutil.copytree(src, dst, dirs_exist_ok=True)
    for name in write_inputs.OUTPUTS - {write_inputs.FILE}:
        (dst / name).unlink(missing_ok=True)
    (dst / RECORD).unlink(missing_ok=True)


def _no_model(*_a, **_k):
    raise RuntimeError("存写作输入这一步不该调用模型")


def freeze(src: Path, dst: Path, approved_by: str, snapshots: str) -> Path:
    from ir_agent.pipeline import run
    copy_dir(src, dst)
    st = json.loads((dst / "state.json").read_text(encoding="utf-8"))
    m = re.fullmatch(r"(\d{4})(.+)", str(st.get("period") or ""))
    if not (m and st.get("code") and st.get("as_of")):
        raise SystemExit(f"{src}/state.json 里没有写清公司、报告期或分析时点")
    as_of = date.fromisoformat(st["as_of"])
    r = run(st["code"], year=int(m[1]), as_of=as_of, snapshot_dir=snapshots, period_suffix=m[2])
    real, full.make_client = full.make_client, _no_model
    try:
        o = full.run_valuation(st["code"], r, as_of, dst, approved_by, snapshot_dir=snapshots, freeze_only=True)
    finally:
        full.make_client = real
    for x in o.skipped:
        print(f"  · {x}")
    p = dst / write_inputs.FILE
    if not p.exists():
        raise SystemExit("估值没有算出来，写作输入没有存下，原因见上面的说明")
    return p


def _commit() -> str:
    def git(*a: str) -> str:
        return subprocess.run(["git", "-C", str(ROOT), *a], capture_output=True, text=True).stdout.strip()
    return git("rev-parse", "--short", "HEAD") + ("（有未提交的改动）" if git("status", "--porcelain", "-uno") else "")


def chars(text: str) -> int:
    """汉字数。各份研报统一用这个口径比较篇幅。"""
    return len(re.findall(r"[\u4e00-\u9fff]", text))


def write(src: Path, dst: Path, model=None, *, resume: bool = False) -> dict:
    if resume:
        if not (dst / write_inputs.FILE).exists():
            raise SystemExit(f"{dst} 没有可以接着写的内容")
    else:
        write_inputs.load(src)                               # 先确认读得出，再复制
        copy_dir(src, dst)
    r = write_inputs.load(dst)
    t = r.texts
    changed = write_inputs.changed_files(dst, r.files)
    if changed:
        print("⚠ 存下写作输入之后，这些材料变过：" + "、".join(changed), file=sys.stderr)
    notes: list[str] = []
    t0 = time.monotonic()
    body, cost, err, debate_md, dnote = full._write_full_report(       # noqa: SLF001
        r.code, r, t.brief, model, SimpleNamespace(summary=lambda: t.valuation), dst,
        caveat=t.caveat, relval_summary=t.relval, ck_notes=notes, appendix=t.appendix)
    rec = {"code": r.code, "period": r.period, "as_of": r.as_of.isoformat(), "from": str(src),
           "finished": datetime.now().isoformat(timespec="seconds"), "commit": _commit(),
           "model": {k: models.resolve(model, k) for k in models.DEFAULTS},
           "flow": compose.flow(), "resumed": resume, "cost_usd": round(cost, 4), "seconds": round(time.monotonic() - t0),
           "changed_files": changed, "error": err, "notes": [*notes, *([dnote] if dnote else [])]}
    if debate_md:
        (dst / full.DEBATE_REPORT).write_text(debate_md, encoding="utf-8")
    if body:
        # 与 `run_valuation` 写 report.md 的那几行同一拼法：首尾由代码写，不进审计
        body, chart_notes = charts.place(dst, body, r.ledger, r.period, r.as_of)
        rec["notes"] += chart_notes
        r.audit = audit(body, r.ledger, r.store, as_of=r.as_of)
        (dst / full.REPORT).write_text(t.head + full._debate_banner(debate_md, dnote) + r.audit.with_sources()  # noqa: SLF001
                                       + t.appendix, encoding="utf-8")
        rec |= {"chars": chars(r.audit.rendered), "bare_numbers": r.audit.bare_numbers,
                "unrendered": r.audit.unrendered, "missing_snapshots": len(r.audit.missing_snapshots)}
    (dst / RECORD).write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    return rec


def score(a: Path, b: Path, out: Path, model=None) -> dict:
    """a、b 是产物目录或 .md 文件。模型与终审相同，用 `--model-for final_report=…` 换。"""
    from ir_agent import score as SC
    if out.exists():
        raise SystemExit(f"{out} 已经有了，请换一个文件名")
    texts = []
    for p in (a, b):
        f = p / full.REPORT if p.is_dir() else p
        if not f.exists():
            raise SystemExit(f"没有 {f}")
        texts.append(f.read_text(encoding="utf-8"))
    name = models.resolve(model, "final_report")
    if name == models.OFF:
        raise SystemExit("打分要用模型，final_report 不能写 none")
    client = full.make_client(model=name)
    rec = {"files": {"a": str(a), "b": str(b)}, "model": name, "chars": {k: chars(SC.body_of(t)) for k, t in zip("ab", texts)},
           **SC.compare(*texts, client)}
    rec["cost_usd"] = round(client.total_cost_usd, 4)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    return rec


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="固定数据与估值，只重写研报")
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("freeze", help="重新建模并存下写作输入（不调模型）")
    w = sub.add_parser("write", help="用存下的输入写研报（调用模型）")
    s = sub.add_parser("score", help="给两份成稿打分（调用模型）")
    s.add_argument("a", type=Path)
    s.add_argument("b", type=Path)
    s.add_argument("--out", type=Path, required=True, help="结果写到哪个 json")
    for x in (f, w):
        x.add_argument("src", type=Path)
        x.add_argument("dst", type=Path)
    f.add_argument("--approved-by", required=True, help="判断项的批准人")
    f.add_argument("--snapshots", default="snapshots")
    for x in (w, s):
        x.add_argument("--paid", action="store_true", help="确认这次会调用模型、花额度")
        x.add_argument("--model", default=None)
        x.add_argument("--model-for", metavar="角色=模型", action="append", default=None)
    w.add_argument("--resume", action="store_true", help="接着写上次没写完的 dst")
    w.add_argument("--flow", choices=(compose.SINGLE, compose.CHAPTERS), default=None,
                   help=f"single 一次写完，chapters 分章写；不给时看环境变量 {compose.ENV}")
    a = p.parse_args(argv)
    try:
        if a.cmd == "freeze":
            print(f"已存下：{freeze(a.src, a.dst, a.approved_by, a.snapshots)}")
            return 0
        if not a.paid:
            print("这一步会调用模型、花额度。确认后加上 --paid 再运行。", file=sys.stderr)
            return 2
        choice = models.parse(a.model, a.model_for, None)
        if a.cmd == "score":
            rec = score(a.a, a.b, a.out, choice)
            for k in "ab":
                print(f"{rec['files'][k]}：{rec[k]['total']:g} 分（满分 20），{rec['chars'][k]} 字")
            print(("两次先后顺序结论一致" if rec["stable"] else "两次先后顺序结论不一致，差距在误差之内") + f"，{rec['cost_usd']} 美元")
            return 0
        if a.flow:
            os.environ[compose.ENV] = a.flow
        rec = write(a.src, a.dst, choice, resume=a.resume)
    except (write_inputs.InputsError, AnalystRefused) as e:
        print(str(e), file=sys.stderr)
        return 2
    if rec["error"]:
        print(f"没有写成：{rec['error']}", file=sys.stderr)
        return 1
    print(f"已写好：{a.dst / full.REPORT}（{rec['chars']} 字，{rec['cost_usd']} 美元，{rec['seconds']} 秒）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
