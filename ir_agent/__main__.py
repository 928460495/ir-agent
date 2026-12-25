"""命令行入口: python -m ir_agent 600519 --year 2025"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

from ir_agent.pipeline import run, unresolved_disagreements


def build_parser() -> argparse.ArgumentParser:
    """单独成函数，好让测试拿真实解析器去校验「指引里的命令能不能跑」。

    此前那条规则靠比对字符串（「命令里含 --review」）来守，于是删掉
    --review 之后测试照样通过，而打给用户的命令已经跑不动了。
    """
    p = argparse.ArgumentParser(
        prog="ir_agent", description="V0 投研流水线：事实账本 + 三表勾稽 + 可溯源成稿")
    p.add_argument("code", help="股票代码，如 600519")
    p.add_argument("--year", type=int, required=True, help="报告年度")
    p.add_argument("--period", default="FY", choices=["FY", "H1", "Q1-Q3", "Q1"])
    p.add_argument("--as-of", default=None, help="分析时点 YYYY-MM-DD，默认今天")
    p.add_argument("--snapshots", default="snapshots", help="快照目录")
    p.add_argument("--show-draft", action="store_true", help="打印占位符草稿")
    p.add_argument("--write", action="store_true",
                   help="用 claude -p 撰写正文（无需 API key，走现有登录）")
    p.add_argument("--debate", action="store_true",
                   help="正文写完后进行多空辩论（需配合 --write）")
    p.add_argument("--model", default=None, help="指定模型，如 claude-opus-5、gpt-6.2-sol、gemini-3.8-flash、deepseek-flash")
    p.add_argument("--model-for", metavar="角色=模型", action="append", default=None,
                   help="只给某个角色换模型，可重复：collect（联网采集）、judgment（阶段③ 判断项）、patch（研报改稿）、"
                        "final_judgment（判断项终审）、final_report（研报终审）、default（其余）；优先于 --model。"
                        "终审可写 none 关闭；--model 不影响终审")
    p.add_argument("--share-materials", action=argparse.BooleanOptionalAction, default=None,
                   help="同组各角色的材料放进一个会话、按缓存价读回（内容不变，只是材料移到前面）")
    p.add_argument("--html", metavar="PATH", default=None,
                   help="生成可交互 HTML 看板")
    p.add_argument("--xlsx", metavar="PATH", default=None,
                   help="导出 Excel 工作簿到指定路径")
    # 第一阶段拆成三次调用、三道人工门（spec 2026-10-12）。每家公司
    # 4 次命令、3 个签名：--analyse → --brief → --assume → --value。
    p.add_argument("--analyse", metavar="DIR", default=None,
                   help="第一阶段之一：定量采集 → 语料库入库 → 定性分析 → "
                        "门① 资料来源清单（sources.md）")
    p.add_argument("--brief", metavar="DIR", default=None,
                   help="第一阶段之二：多空辩论① → 方法论预研 → 因子采集 → "
                        "多空辩论② → 撰写简报（需 --verified-by）")
    p.add_argument("--assume", metavar="DIR", default=None,
                   help="第一阶段之三：AI 填 DCF 判断项 + 四道检查"
                        "（需 --reviewed-by）")
    p.add_argument("--value", metavar="DIR", default=None,
                   help="第二阶段：读回已核实的判断项 → 三表 DCF 建模 → 完整研报")
    p.add_argument("--views", metavar="DIR", default=None,
                   help="不调模型，重新生成该目录的阅读版与看板（不需要签名）")
    p.add_argument("--verified-by", default=None,
                   help="资料来源核验人署名（--brief 必需）")
    p.add_argument("--reviewed-by", default=None,
                   help="简报结论审阅人署名（--assume 必需）")
    p.add_argument("--approved-by", default=None,
                   help="判断项核实人署名（--value 必需）")
    p.add_argument("--accept-manual", action="store_true",
                   help="读回人工补写的 stance_*.json，跳过该环节的模型调用"
                        "（只对 --brief 有意义）")
    p.add_argument("--refresh-factors", action="store_true",
                   help="只配 --brief：忽略因子联网检查点，全部因子重新联网采集")
    p.add_argument("--refresh-stance", action="store_true",
                   help="重抽多空辩论，覆盖已有的 stance_a/b.json"
                        "（默认沿用已有产物，与 drivers.md 同一规矩）")
    p.add_argument("--strict", action="store_true",
                   help="本期两源分歧、跨源勾稽不一致、或存在抓取故障时判为失败")
    return p


def _check_args(a) -> str:
    """参数自洽性检查。**必须排在取数之前。**

    此前 `--approved-by` 的校验排在 `run()` 之后，于是忘了署名的人要等整轮
    取数（几千条事实、三表勾稽、每家同业各一次接口）跑完，才被告知「你没
    署名」。参数错误是在读任何数据之前就能判定的；顺带这也让签名那条单元
    测试不必连网。

    `--assume --accept-manual` **报错而不是静默忽略**：两轮辩论都在 `--brief`
    里，`--assume` 没有可读回的 stance_*.json。静默忽略一个用户显式给出的
    开关，会让人以为自己的补写生效了。
    """
    for flag, sig, why in (
            ("brief", "verified_by", "资料来源要有人核验过才谈得上可用"),
            ("assume", "reviewed_by", "简报结论要有人审阅过才谈得上可据以建模"),
            ("value", "approved_by", "假设要有人负责才谈得上「已核实」")):
        if getattr(a, flag) and not getattr(a, sig):
            return (f"--{flag} 需同时给出 --{sig.replace('_', '-')} <署名> "
                    f"—— {why}。")
    if a.views and not (Path(a.views) / "state.json").exists():
        return f"--views {a.views}：目录里没有 state.json，不是本程序的产物目录。"
    if a.assume and a.accept_manual:
        return ("--accept-manual 只对 --brief 有意义 —— 两轮多空辩论都在那一次"
                "调用里，--assume 没有可读回的 stance_*.json。")
    if a.share_materials is not None and not (a.analyse or a.brief or a.assume or a.value):
        return "--share-materials 只对 --analyse / --brief / --assume / --value 有意义。"
    if a.model_for:
        from ir_agent import models
        if not (a.analyse or a.brief or a.assume or a.value):
            return "--model-for 只对 --analyse / --brief / --assume / --value 有意义。"
        try:
            models.parse(a.model, a.model_for)
        except ValueError as e:
            return f"--model-for：{e}"
    if a.refresh_factors and not a.brief:
        return "--refresh-factors 只对 --brief 有意义。"
    if a.refresh_stance and not a.brief:
        return "--refresh-stance 只对 --brief 有意义。"
    if a.analyse or a.brief or a.assume or a.value or a.write:
        from ir_agent import models
        from ir_agent.clients.llm import missing_keys
        if keys := missing_keys(models.parse(a.model, a.model_for)):
            return f"选了别家模型，但没有设置 {'、'.join(keys)}。请在自己的电脑上设置这些环境变量后重试。"
    return ""


def _models(a):
    from ir_agent import models
    return models.parse(a.model, a.model_for, a.share_materials)


def _with_tokens(run, out_dir):
    """跑一个阶段，把**本次**的 token 分项（`cost_log.stage_line`，按开跑时间过滤）交给产物清单。"""
    from datetime import datetime
    from pathlib import Path
    from ir_agent import cost_log
    since = datetime.now().isoformat(timespec="seconds")
    o = run()
    o.cost_tokens = cost_log.stage_line(Path(out_dir) / cost_log.FILE, since=since)
    return o


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    if (err := _check_args(a)):
        print(err, file=sys.stderr)
        return 2

    # 产物目录属于哪家公司、哪一期、哪个时点，以它自己的 state.json 为准：对不上会拿别家的数盖掉它，
    # 或用分析时点之后才披露的数去配旧稿（前视）。后续阶段（--brief / --assume / --value）同一规矩
    # （2026-12-03，NVDA-1202：阶段② 跨过零点没写 --as-of，按次日重取行情、改写了 state.json）——
    # 没给时点就沿用目录的；给了对不上就拒绝，要换时点另开新目录从 --analyse 重跑。
    # --analyse 在已有产物目录里原地重跑同一规矩（2026-12-14，ADBE-1213：不写 --as-of 会按当天重取行情，
    # 与已通过的宏观、产业链稿不在同一时点）；新目录没有 state.json，照旧取今天。
    for flag in ("views", "analyse", "brief", "assume", "value"):
        d = getattr(a, flag)
        if not d or (flag != "views" and not (Path(d) / "state.json").exists()):
            continue
        try:
            st = json.loads((Path(d) / "state.json").read_text(encoding="utf-8"))
            if not isinstance(st, dict):
                raise ValueError("不是一个对象")
        except ValueError as e:
            print(f"--{flag} {d}：state.json 读不了（{str(e)[:80]}）。", file=sys.stderr)
            return 2
        for what, mine, theirs in (("代码", a.code, st.get("code")), ("报告期", f"{a.year}{a.period}", st.get("period")),
                                   ("分析时点", a.as_of, st.get("as_of"))):
            if mine and theirs and str(mine).upper() != str(theirs).upper():
                hint = "；要换分析时点，请另开新目录从 --analyse 重跑" if what == "分析时点" else ""
                print(f"--{flag} {d}：{what}不符，目录是 {theirs}，命令给的是 {mine}{hint}。", file=sys.stderr)
                return 2
        a.as_of = a.as_of or st.get("as_of")

    as_of = date.fromisoformat(a.as_of) if a.as_of else date.today()

    try:
        r = run(a.code, year=a.year, as_of=as_of,
                snapshot_dir=a.snapshots, period_suffix=a.period)
    except Exception as e:                      # noqa: BLE001
        print(f"运行失败: {e.__class__.__name__}: {e}", file=sys.stderr)
        return 2

    if a.views:
        from ir_agent.full import run_views
        notes: list[str] = []
        for f in run_views(a.code, r, as_of, a.views, snapshot_dir=a.snapshots, notes=notes):
            print(f"  ✓ {f}")
        for n in notes:
            print(f"  · {n}")
        return 0

    if a.analyse:
        from ir_agent.full import report, run_analyse
        print(r.summary())
        report(_with_tokens(lambda: run_analyse(a.code, r, as_of, a.analyse, model=_models(a),
                                                snapshot_dir=a.snapshots), a.analyse),
               out_dir=a.analyse, year=a.year)
        return 0

    # 签名校验已在 `_check_args` 里做过（取数之前），各分支不再重复。
    # 函数层（run_brief / run_assume / run_valuation）各自还有一道 SystemExit，
    # 给直接调 API、不经 CLI 的人。
    if a.brief:
        from ir_agent.full import report, run_brief
        print(r.summary())
        report(_with_tokens(lambda: run_brief(a.code, r, as_of, a.brief, a.verified_by,
                                              model=_models(a), snapshot_dir=a.snapshots,
                                              accept_manual=a.accept_manual,
                                              refresh_stance=a.refresh_stance,
                                              refresh_factors=a.refresh_factors), a.brief),
               out_dir=a.brief, year=a.year)
        return 0

    if a.assume:
        from ir_agent.full import report, run_assume
        print(r.summary())
        report(_with_tokens(lambda: run_assume(a.code, r, as_of, a.assume, a.reviewed_by,
                                               model=_models(a), snapshot_dir=a.snapshots), a.assume),
               out_dir=a.assume, year=a.year)
        return 0

    if a.value:
        from ir_agent.full import report, run_valuation
        print(r.summary())
        report(_with_tokens(lambda: run_valuation(a.code, r, as_of, a.value, a.approved_by,
                                                  model=_models(a), snapshot_dir=a.snapshots), a.value),
               out_dir=a.value, year=a.year)
        return 0

    print(r.summary())
    if a.show_draft:
        print("\n──── 草稿（占位符） ────")
        print(r.draft)
    print("\n──── 成稿 ────")
    print(r.audit.rendered)
    print("──── 脚注 ────")
    for n in r.audit.footnotes:
        print(n.text())

    if a.write:
        from ir_agent.analyst import AnalystRefused, FactCatalog, write_body
        from ir_agent.clients.claude_cli import ClaudeCliError
        from ir_agent.clients.llm import make_client
        from ir_agent.audit import audit

        spot = next((f.period for f in (r.quotes.facts if r.quotes else [])
                     if f.key == "market_cap"), None)
        cat = FactCatalog.from_ledger(r.ledger, period=r.period, as_of=r.as_of,
                                      extra_periods=(spot,) if spot else ())
        client = make_client(model=a.model)
        print(f"\n正在撰写正文（{len(cat.entries)} 条可引用事实）…", file=sys.stderr)
        try:
            body, attempts = write_body(cat, client, code=a.code, period=r.period)
        except (AnalystRefused, ClaudeCliError) as e:
            print(f"\n撰写失败：{e}", file=sys.stderr)
            return 2
        written = audit(body, r.ledger, r.store, as_of=r.as_of)
        print(f"撰写完成：{attempts} 次尝试 · "
              f"${client.total_cost_usd:.4f} · {client.calls} 次调用", file=sys.stderr)
        print("\n──── 分析师正文 ────")
        print(written.rendered)
        print("──── 脚注 ────")
        for n in written.footnotes:
            print(n.text())
        print()
        print(written.summary())

        if a.debate:
            from ir_agent.debate import DebateRefused, run_debate
            print("\n正在进行多空辩论…", file=sys.stderr)
            try:
                d = run_debate(cat, draft=body, client=client)
                print(f"辩论完成：累计 ${client.total_cost_usd:.4f} · "
                      f"{client.calls} 次调用", file=sys.stderr)
                print("\n──── 多空辩论 ────")
                print(d.summary())

                if d.upheld_count:
                    from ir_agent.revision import RevisionFailed, revise_in_loop
                    print("\n正在按裁决修订正文…", file=sys.stderr)
                    try:
                        body2, _disputes, _rounds, rnotes = revise_in_loop(
                            cat, body, d.challenges, client)
                        for line in rnotes:
                            print(line, file=sys.stderr)
                        changed = body2 != body
                        if changed:
                            final = audit(body2, r.ledger, r.store, as_of=r.as_of)
                            print(f"修订完成：累计 ${client.total_cost_usd:.4f} · "
                                  f"{client.calls} 次调用", file=sys.stderr)
                            print("\n──── 修订后正文 ────")
                            print(final.rendered)
                            print()
                            print(final.summary())
                    except RevisionFailed as e:
                        print(f"\n修订失败：{e}", file=sys.stderr)
            except DebateRefused as e:
                print(f"\n辩论中止：{e}", file=sys.stderr)

    if a.html:
        from ir_agent.dashboard import build_dashboard
        out = build_dashboard(r, path=a.html)
        print(f"已生成看板: {out}")

    if a.xlsx:
        from ir_agent.xlsx import build_workbook
        out = build_workbook(r.ledger, code=a.code, period=r.period,
                             as_of=r.as_of, path=a.xlsx, verdicts=r.verdicts)
        print(f"\n已导出 Excel: {out}")

    # 验收门槛: 勾稽无失败 且 可溯源率 100%
    passed = r.reconcile.ok and r.audit.traceability == 1.0
    if a.strict:
        if r.financials is not None:
            open_ds = unresolved_disagreements(
                r.financials.disagreements_in(r.period), r.verdicts)
            if open_ds:
                keys = "、".join(sorted({d.key for d in open_ds}))
                print(f"\n本期存在未裁定的两源分歧: {keys}", file=sys.stderr)
                passed = False
        if r.cross is not None and not r.cross.ok:
            print("\n跨源勾稽有源未通过，疑似字段映射错位。", file=sys.stderr)
            passed = False
        if r.skips.has_defects:
            print("\n存在抓取故障（非数据缺失）。", file=sys.stderr); passed = False
    return 0 if passed else 1


def _entry(argv: list[str] | None = None) -> int:
    """命令行入口。未接住的异常在 except 里打印回溯后丢掉，再 `gc.collect()`，返回 1。

    不能让异常冒到解释器顶层：回溯链会让 akshare 函数里的 MiniRacer(V8) 活到解释器收尾，析构时 join
    自己的线程，而收尾阶段线程已不能运行 —— 进程挂住不退出（2026-12-08 格力阶段三：新浪日线 SSLEOF
    之后挂了 40 多分钟）。在这里接住，帧与 MiniRacer 在解释器还活着时就析构。"""
    import gc
    import traceback
    try:
        return main(argv)
    except Exception:                                       # noqa: BLE001
        traceback.print_exc()
    gc.collect()
    return 1


if __name__ == "__main__":
    raise SystemExit(_entry())
