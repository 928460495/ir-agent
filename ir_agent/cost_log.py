"""逐次模型用量记录（`out/<run>/cost_log.jsonl`，一次调用一行）与汇总。

2026-12-20 token 评估：此前只记每阶段总花费，四份评估报告的占比全是估算，「提示词顺序能不能
命中缓存」这类问题无从回答。这里只记录、不改任何模型行为。

`python -m ir_agent.cost_log out/<run>` 打印按阶段、按角色（提示词首行）的汇总。
"""
from __future__ import annotations

import json
import sys
import threading
from collections import defaultdict
from pathlib import Path

FILE = "cost_log.jsonl"
_LOCK = threading.Lock()               # 几个 agent 同时跑时，一行一行写，不交错
_TOK = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")


def append(path: Path, rec: dict) -> None:
    """追加一行。写不进去只打一行 stderr —— 记账失败不能拖垮一次已付费的调用。"""
    try:
        with _LOCK, open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError as e:
        print(f"用量记录写不进去（{e.__class__.__name__}: {str(e)[:80]}）", file=sys.stderr)


def _rows(path: Path) -> list[dict]:
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for x in lines:
        try:
            r = json.loads(x)
        except ValueError:
            continue
        if isinstance(r, dict):
            out.append(r)
    return out


def _sum(rows: list[dict]) -> dict:
    t = {k: sum(int(r.get(k) or 0) for r in rows) for k in _TOK}
    t["cost_usd"] = sum(float(r.get("cost_usd") or 0) for r in rows)
    t["calls"] = len(rows)
    t["failed"] = sum(1 for r in rows if not r.get("ok"))
    return t


def _hit(t: dict) -> str:
    whole = t["input_tokens"] + t["cache_creation_input_tokens"] + t["cache_read_input_tokens"]
    return f"{100 * t['cache_read_input_tokens'] / whole:.1f}%" if whole else "—"


def _line(t: dict) -> str:
    return (f"输入 {t['input_tokens']}、缓存写 {t['cache_creation_input_tokens']}、"
            f"缓存读 {t['cache_read_input_tokens']}、输出 {t['output_tokens']}；缓存命中 {_hit(t)}")


def _models(rows: list[dict]) -> str:
    """按模型分列次数与花费（2026-12-21 起不同角色可用不同模型）。"""
    by: dict = defaultdict(list)
    for r in rows:
        by[r.get("model") or "（未记）"].append(r)
    return "模型：" + "、".join(f"{m} {len(rs)} 次 ${_sum(rs)['cost_usd']:.2f}" for m, rs in by.items())


def stage_line(path: Path, stage: str | None = None, since: str = "") -> str:
    """token 分项一行；没有记录给空串。`stage` 给了只算该阶段；`since`（ISO 时间）只算这之后的记录 ——
    同一目录反复重跑时日志一直追加，产物清单只该报本次运行。"""
    rows = [r for r in _rows(path) if (stage is None or r.get("stage") == stage)
            and str(r.get("ts") or "") >= since]
    n = {m: sum(r.get("mode") == m for r in rows) for m in ("open", "fork")}
    share = f"；材料会话 {n['open']} 个、分叉 {n['fork']} 次" if n["open"] or n["fork"] else ""
    return f"token：{_line(_sum(rows))}；{_models(rows)}{share}" if rows else ""


def summarize(path: Path) -> str:
    rows = _rows(path)
    if not rows:
        return f"{path}：没有用量记录"
    out = [f"# 用量汇总：{path}", "", f"合计 {len(rows)} 次，${_sum(rows)['cost_usd']:.2f}；{_line(_sum(rows))}",
           _models(rows), ""]
    by_stage: dict = defaultdict(list)
    for r in rows:
        by_stage[r.get("stage") or "（未标）"].append(r)
    for st, rs in by_stage.items():
        t = _sum(rs)
        out.append(f"## {st}：{t['calls']} 次（失败 {t['failed']}），${t['cost_usd']:.2f}；{_line(t)}")
        by_head: dict = defaultdict(list)
        for r in rs:
            by_head[r.get("head") or "（空）"].append(r)
        for h, hs in sorted(by_head.items(), key=lambda kv: -_sum(kv[1])["cost_usd"]):
            th = _sum(hs)
            out.append(f"- {h[:40]}：{th['calls']} 次，${th['cost_usd']:.2f}，命中 {_hit(th)}")
        out.append("")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("用法：python -m ir_agent.cost_log out/<run>", file=sys.stderr)
        return 2
    p = Path(args[0])
    print(summarize(p / FILE if p.is_dir() else p))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
