"""逐次用量记录与工具开关（2026-12-20 token 评估：现在只记每阶段总花费，没有逐次 usage；
不联网的调用没真正关掉工具 —— `--allowedTools` 只管授权，`--tools ""` 才是禁用）。"""
from __future__ import annotations

import json
from pathlib import Path

from ir_agent import cost_log
from ir_agent.clients import claude_cli as C


def _resp(text="好", cost=0.1, err=False, usage=True):
    d = {"result": text, "total_cost_usd": cost, "is_error": err}
    if usage:
        d["usage"] = {"input_tokens": 10, "cache_creation_input_tokens": 200,
                      "cache_read_input_tokens": 3000, "output_tokens": 40}
    return json.dumps(d)


def _client(outs, rec=None, **kw):
    it = iter(outs)

    def run(cmd, prompt, timeout):
        if rec is not None:
            rec.append(cmd)
        return next(it)
    return C.make_client(runner=run, sleeper=lambda s: None, **kw)


def _rows(p: Path):
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def test_成功调用写一行且字段齐(tmp_path):
    log = tmp_path / "cost_log.jsonl"
    c = _client([_resp()], log=log, stage="brief")
    assert c("你是审核者。\n第二行") == "好"
    (r,) = _rows(log)
    assert set(r) >= {"ts", "stage", "model", "tools", "prompt_chars", "head", "seconds", "input_tokens",
                      "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens",
                      "cost_usd", "ok", "error"}
    assert r["stage"] == "brief" and r["head"] == "你是审核者。" and r["tools"] == "none"
    assert r["cache_read_input_tokens"] == 3000 and r["ok"] is True and r["cost_usd"] == 0.1


def test_head只取首行前60字(tmp_path):
    log = tmp_path / "l.jsonl"
    _client([_resp()], log=log)("甲" * 100 + "\n乙")
    assert _rows(log)[0]["head"] == "甲" * 60


def test_出错响应也记用量(tmp_path):
    log = tmp_path / "l.jsonl"
    c = _client([_resp(text="boom", err=True)], log=log, retries=0)
    try:
        c("提示")
    except C.ClaudeCliError:
        pass
    (r,) = _rows(log)
    assert r["ok"] is False and r["error"] == "ClaudeCliError" and r["output_tokens"] == 40


def test_传输重试每次各记一行(tmp_path):
    log = tmp_path / "l.jsonl"
    c = _client([_resp(text="overloaded", err=True), _resp(text="overloaded", err=True), _resp()], log=log)
    assert c("提示") == "好"
    rows = _rows(log)
    assert [r["ok"] for r in rows] == [False, False, True]


def test_不传log不写文件(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _client([_resp()])("提示")
    assert list(tmp_path.iterdir()) == []


def test_日志写不进去调用照常返回(tmp_path):
    log = tmp_path / "不存在的目录" / "l.jsonl"
    assert _client([_resp()], log=log)("提示") == "好"


def test_不联网调用关掉全部工具():
    rec: list = []
    _client([_resp()], rec=rec)("提示")
    cmd = rec[0]
    i = cmd.index("--tools")
    assert cmd[i + 1] == "" and cmd[i + 2].startswith("--")
    assert "--allowedTools" not in cmd and "提示" not in cmd


def test_联网调用只开两个工具():
    rec: list = []
    _client([_resp()], rec=rec, tools=["WebSearch", "WebFetch"])("提示")
    cmd = rec[0]
    assert cmd[cmd.index("--tools") + 1] == "WebSearch,WebFetch"
    assert cmd[cmd.index("--allowedTools") + 1] == "WebSearch,WebFetch"


def test_联网调用日志记工具名(tmp_path):
    log = tmp_path / "l.jsonl"
    _client([_resp()], log=log, tools=["WebSearch", "WebFetch"])("提示")
    assert _rows(log)[0]["tools"] == "WebSearch,WebFetch"


def test_汇总按阶段与角色_命中率(tmp_path):
    log = tmp_path / "cost_log.jsonl"
    c = _client([_resp(), _resp(), _resp()], log=log, stage="brief")
    c("审核者\nx"); c("审核者\ny"); c("撰写者\nz")
    s = cost_log.summarize(log)
    assert "brief" in s and "审核者" in s and "撰写者" in s
    # 命中率 = 缓存读 /(输入 + 缓存写 + 缓存读) = 3000/3210
    assert "93.5%" in s
    line = cost_log.stage_line(log, "brief")
    assert "缓存读 9000" in line and "输出 120" in line
    assert cost_log.stage_line(log, "value") == ""
    assert cost_log.stage_line(tmp_path / "没有.jsonl", "brief") == ""
