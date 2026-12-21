"""材料复用缓存（2026-12-21）：同组各角色从一个只放材料的会话分叉，材料按缓存价读回。
内容一字不少、角色互相看不到、出错退回整份发送、账目减去母会话。默认关闭。"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from ir_agent import cost_log, models, shared
from ir_agent.clients import claude_cli as C

M1 = "\n".join(f"材料甲第{i}行：营收与毛利率的历史数据若干。" for i in range(60))
M2 = "\n".join(f"目录乙第{i}行：[[revenue@{i}]] 营业收入。" for i in range(60))


class CLI:
    """假命令行：记每次调用；会话花费按累计值报。"""
    def __init__(self, answer=lambda p: "答"):
        self.calls, self.sessions, self.answer = [], {}, answer
        self.fail: dict[int, str] = {}                  # 第几次调用（从 0 起）报什么错

    def __call__(self, cmd, prompt, timeout):
        i = len(self.calls)
        parent = cmd[cmd.index("--resume") + 1] if "--resume" in cmd else None
        self.calls.append(SimpleNamespace(cmd=cmd, prompt=prompt, parent=parent, fork="--fork-session" in cmd))
        if i in self.fail:
            e = self.fail[i]
            return e if e.startswith("No conversation") else json.dumps(
                {"is_error": True, "result": e, "total_cost_usd": self.sessions.get(parent, 0) + 0.01, "usage": {}})
        if parent is not None and parent not in self.sessions:
            return f"No conversation found with session ID: {parent}"
        total = self.sessions.get(parent, 0.0) + 0.10
        sid = f"sid-{i}"
        self.sessions[sid] = total
        return json.dumps({"result": "好" if "先只回答「好」" in prompt else self.answer(prompt), "total_cost_usd": total,
                           "session_id": sid, "usage": {"input_tokens": 1, "output_tokens": 1}})


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    import os
    for k in list(os.environ):
        if "PROMPT_CACH" in k:
            monkeypatch.delenv(k)
    monkeypatch.setattr(shared, "MIN_TOTAL", 1000)
    monkeypatch.setattr(shared, "MIN_BLOCK", 100)


def mk(cli, **kw):
    return C.make_client(runner=cli, share=True, sleeper=lambda s: None, **kw)


# ── 剪与还原 ──
def _restore(tail, blocks):
    for i, b in enumerate(blocks, 1):
        tail = tail.replace(shared.marker(i), b)
    return tail


def test_剪掉材料_占位换回原文等于原提示词():
    p = f"规则\n{M1}\n中间\n{M2}\n稿子"
    t = shared.cut(p, [M1, M2])
    assert M1 not in t and M2 not in t and t.startswith("规则\n") and t.endswith("\n稿子")
    assert _restore(t, [M1, M2]) == p


@pytest.mark.parametrize("p, blocks", [
    (f"{M1}\n{M1}", [M1]), ("没有材料", [M1]), (f"{M1}\n稿子", [M1, M2]),
    (f"{M1}\n稿子", [M1, M1[:500]]), (f"{M1}\n{shared.marker(1)}", [M1]), (f"{M1}\n稿子", [])])
def test_剪不干净就不剪(p, blocks):
    assert shared.cut(p, blocks) is None


def test_公共段是逐字相同的整行连续段():
    a = f"撰写规则\n{M1}\n只有撰写者有\n{M2}\n尾"
    b = f"审核规则\n{M1}\n只有审核者有\n{M2}"
    assert shared.common(a, b) == [M1, M2]
    assert shared.common("甲\n乙", "丙\n丁") == []


# ── 分叉 ──
def test_两个角色共用一个材料会话_各自分叉():
    cli = CLI(); c = mk(cli); w, j = shared.wrap(c, [M1, M2]), shared.wrap(c, [M1, M2])
    assert w(f"写\n{M1}\n{M2}") == "答" and j(f"审\n{M1}\n{M2}\n稿") == "答" and j(f"再审\n{M1}\n{M2}") == "答"
    opens = [x for x in cli.calls if x.parent is None]
    assert len(opens) == 1 and M1 in opens[0].prompt and M2 in opens[0].prompt
    forks = cli.calls[1:]
    assert all(x.fork and x.parent == "sid-0" for x in forks)          # 都从材料会话分叉，不接彼此的对话
    assert all(M1 not in x.prompt for x in forks)
    assert "写" not in opens[0].prompt and "写" not in forks[1].prompt


def test_不同材料各开各的_没有调用就不开():
    cli = CLI(); c = mk(cli)
    shared.wrap(c, [M1]); assert cli.calls == []
    shared.wrap(c, [M1])(f"甲\n{M1}"); shared.wrap(c, [M2])(f"乙\n{M2}")
    assert [x.parent for x in cli.calls] == [None, "sid-0", None, "sid-2"]


def test_材料太少不开会话(monkeypatch):
    monkeypatch.setattr(shared, "MIN_TOTAL", 10 ** 6)
    cli = CLI(); c = mk(cli)
    shared.wrap(c, [M1])(f"甲\n{M1}")
    assert [x.prompt for x in cli.calls] == [f"甲\n{M1}"]


def test_花费减去母会话_总额等于各次之和(tmp_path):
    log = tmp_path / "cost_log.jsonl"
    cli = CLI(); c = mk(cli, log=log, stage="value"); s = shared.wrap(c, [M1])
    s(f"你是撰写者\n{M1}"); s(f"{M1}\n\n你是裁决者\n稿")
    assert c.total_cost_usd == pytest.approx(0.30) and s.total_cost_usd == c.total_cost_usd and c.calls == 3
    r = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    assert [x["mode"] for x in r] == ["open", "fork", "fork"] and {x["base"] for x in r} == {"sid-0"}
    assert [round(x["cost_usd"], 2) for x in r] == [0.1, 0.1, 0.1] and round(r[1]["cost_raw"], 2) == 0.2
    assert [x["head"] for x in r[1:]] == ["你是撰写者", "你是裁决者"]       # 材料在最前时也认得出角色
    assert "材料会话 1 个、分叉 2 次" in cost_log.stage_line(log)


# ── 出错 ──
def test_分叉时会话失效_整份发送_本组不再尝试(capsys):
    cli = CLI(); cli.fail[1] = "No conversation found with session ID: sid-0"
    c = mk(cli); s = shared.wrap(c, [M1])
    assert s(f"甲\n{M1}") == "答" and s(f"乙\n{M1}") == "答"
    assert [x.prompt for x in cli.calls[2:]] == [f"甲\n{M1}", f"乙\n{M1}"] and "整份发送" in capsys.readouterr().err


def test_开会话没给编号_整份发送():
    cli = CLI(); real = cli.__call__
    def run(cmd, p, t):
        d = json.loads(real(cmd, p, t)); d.pop("session_id"); return json.dumps(d)
    c = C.make_client(runner=run, share=True)
    assert shared.wrap(c, [M1])(f"甲\n{M1}") == "答" and cli.calls[-1].prompt == f"甲\n{M1}"


@pytest.mark.parametrize("at", [0, 1])
@pytest.mark.parametrize("msg, exc", [("You've hit your 5-hour limit", C.ClaudeCliError), ("please authenticate", C.NotAuthenticated)])
def test_额度用尽或登录过期_原样抛出不重发(at, msg, exc):
    cli = CLI(); cli.fail[at] = msg
    with pytest.raises(exc):
        shared.wrap(mk(cli), [M1])(f"甲\n{M1}")
    assert len(cli.calls) == at + 1


def test_分叉传输故障按原规则重试_失败那次也减母会话(tmp_path):
    log = tmp_path / "l.jsonl"
    cli = CLI(); cli.fail[1] = "overloaded"
    c = mk(cli, log=log)
    assert shared.wrap(c, [M1])(f"甲\n{M1}") == "答"
    assert [x.parent for x in cli.calls] == [None, "sid-0", "sid-0"] and c.transient_retries == 1
    r = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    assert r[1]["ok"] is False and r[1]["cost_usd"] == pytest.approx(0.01)


# ── 开关 ──
def test_默认关闭_提示词与命令逐字不变():
    a, b = CLI(), CLI()
    C.make_client(runner=a)(f"甲\n{M1}")
    c = C.make_client(runner=b)
    s = shared.wrap(c, [M1])
    assert s is c
    s(f"甲\n{M1}")
    assert (a.calls[0].cmd, a.calls[0].prompt) == (b.calls[0].cmd, b.calls[0].prompt) and len(b.calls) == 1


def test_联网客户端与替身不共享():
    assert not getattr(C.make_client(runner=CLI(), share=True, tools=["WebSearch"]), "share", False)
    f = lambda p: "x"                                              # noqa: E731
    assert shared.wrap(f, [M1]) is f


@pytest.mark.parametrize("k, v, on", [("DISABLE_PROMPT_CACHING", "1", False), ("DISABLE_PROMPT_CACHING_SONNET", "1", False),
                                      ("DISABLE_PROMPT_CACHING", "0", True), ("CLAUDE_CODE_PROMPT_CACHE_TTL", "1h", True)])
def test_用户关了缓存就不共享(monkeypatch, k, v, on):
    monkeypatch.setenv(k, v)
    assert C.make_client(runner=CLI(), share=True).share is on


def test_开会话与分叉用五分钟缓存_整份发送照旧关缓存(monkeypatch):
    seen = []
    cli = CLI()

    def run(cmd, input, env, **kw):                                # noqa: A002
        seen.append({k for k in env if "PROMPT_CACH" in k})
        return SimpleNamespace(stdout=cli(cmd, input, 0), stderr="")
    monkeypatch.setattr(C.subprocess, "run", run)
    c = C.make_client(share=True)
    shared.wrap(c, [M1])(f"甲\n{M1}"); c("短问题")
    assert seen == [{"FORCE_PROMPT_CACHING_5M"}, {"FORCE_PROMPT_CACHING_5M"}, {"DISABLE_PROMPT_CACHING"}]


def test_命令行开关随模型选择传到客户端(monkeypatch, tmp_path):
    from ir_agent import __main__ as M
    from ir_agent import full
    seen = []
    monkeypatch.setattr(full, "make_client", lambda **kw: seen.append(kw.get("share", False)) or (lambda p: ""))
    base = ["NVDA", "--year", "2026", "--value", "out/x", "--approved-by", "a"]
    for extra in ([], ["--share-materials"], ["--no-share-materials"], ["--share-materials", "--model", "opus"]):
        a = M.build_parser().parse_args(base + extra)
        assert M._check_args(a) == ""
        full._client_for(tmp_path, "value", model=M._models(a))
    assert seen == [models.SHARE_DEFAULT, True, False, True] and models.SHARE_DEFAULT is False
    assert models.resolve(models.parse("opus", None, share=True), "default") == "opus"
    a = M.build_parser().parse_args(["NVDA", "--year", "2026", "--write", "--share-materials"])
    assert "--share-materials" in M._check_args(a)
