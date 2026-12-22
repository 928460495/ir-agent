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


def mk(cli, **kw):
    return C.make_client(runner=cli, share=True, sleeper=lambda s: None, **kw)


# ── 剪与还原 ──
def _restore(tail, blocks):
    tail = tail.removeprefix(shared.GO)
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


# ── 接入：审核循环 ──
def _loop(client, judge=None, code=lambda d, v: [], reg=True, **kw):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).parent))
    from ir_agent import review_loop as RL
    st = RL.Stage(name="测试", prompt=f"撰写规则\n{M1}\n只有撰写者看的一行\n\n**目录**\n{M2}\n请写稿。",
                  read=lambda raw: SimpleNamespace(read_notes=[]), facts=lambda v: [], checklist=lambda v: [("论点", "甲")],
                  code_issues=code, rules="审核规则。", kinds=("论点",), materials=f"审核说明\n{M1}", catalog=M2, shared=(M1, M2) if reg else ())
    return RL.run(client, judge or client, st, **kw)


def _roles(*script):
    """按提示词认角色作答：含「审核规则」的是审核者，其余是撰写者。"""
    from judge_stub import Judge
    j, w = Judge(*script, sentences={"论点": (1,)}), iter(["甲稿。乙句。"] + ["改 S1: 甲改稿。"] * 5)
    return lambda p: j(p) if "必须逐条作答的条目" in p else next(w)


def test_审核循环_撰写审核补丁都从同一材料会话分叉():
    cli = CLI(_roles({"论点": "致命"}, {})); c = mk(cli)
    res = _loop(c)
    assert len(res.rounds) == 2 and "甲改稿" in res.draft
    assert [x.parent for x in cli.calls] == [None] + ["sid-0"] * 4
    assert "只有撰写者看的一行" not in cli.calls[0].prompt              # 审核者看不到的不进材料会话
    assert "只有撰写者看的一行" in cli.calls[1].prompt and all(M1 not in x.prompt for x in cli.calls[1:])


def test_审核循环_各角色收到的内容与不共享时逐字相同():
    a, b = CLI(_roles({"论点": "致命"}, {})), CLI(_roles({"论点": "致命"}, {}))
    _loop(C.make_client(runner=a)); _loop(mk(b))
    from ir_agent import review_loop as RL                            # noqa: F401
    opening = b.calls[0].prompt
    blocks = [x.split("\n\n==== 材料 ")[0] for x in opening.split(" ====\n")[1:]]
    assert [_restore(x.prompt, blocks) for x in b.calls[1:]] == [x.prompt for x in a.calls]


def test_审核循环_撰写者联网时只有审核者共享():
    from judge_stub import Judge
    web, cli = iter(["甲稿。乙句。", "改 S1: 甲改稿。"]), CLI(Judge({"论点": "致命"}, {}, sentences={"论点": (1,)}))
    seen = []
    _loop(lambda p: seen.append(p) or next(web), judge=mk(cli))
    assert len(seen) == 2 and all(M1 in p for p in seen)
    assert [x.parent for x in cli.calls] == [None, "sid-0", "sid-0"]


def test_审核循环_升级时看不到全部材料的角色整份发送():
    """亲改不带材料、第二审核者不带目录：给它们多看内容就不是「内容不变」了。"""
    cli = CLI(_roles({"论点": "致命"})); c = mk(cli)
    try:
        _loop(c)
    except Exception:                                                  # noqa: BLE001 —— 只看怎么发的
        pass
    full = [x for x in cli.calls[1:] if x.parent is None]
    assert full and all(M1 not in x.prompt or M2 not in x.prompt for x in full)
    assert not [x for x in cli.calls[1:] if x.parent not in (None, "sid-0")]


def test_审核循环_已经包好的不再另开():
    cli = CLI(_roles({})); c = mk(cli)
    _loop(shared.wrap(c, [M1, M2]))
    assert sum(x.parent is None for x in cli.calls) == 1


def test_审核循环_没登记资料的一律不共享():
    """终审 I1：自动比对会把任务指令也算进去；只共享登记过的资料。"""
    cli = CLI(_roles({}))
    _loop(mk(cli), reg=False)
    assert all(M1 in x.prompt and x.parent is None for x in cli.calls) and len(cli.calls) == 2


def test_分叉的提示词先说材料已给全_现在做事():
    cli = CLI(); shared.wrap(mk(cli), [M1])(f"{M1}\n请写稿")
    assert cli.calls[1].prompt.startswith(shared.GO) and "现在执行" in shared.GO


# ── 登记的只有资料，任务指令与输出格式留在各角色自己的提示词里（终审 I1）──
class _Got(Exception):
    pass


def _stage_of(monkeypatch, call):
    from ir_agent import review_loop as RL
    box = {}

    def run(w, j, st, **kw):
        box["st"] = st
        raise _Got
    monkeypatch.setattr(RL, "run", run)
    with pytest.raises(_Got):
        call()
    st = box["st"]
    judge = f"{st.rules}\n{st.materials}\n\n{st.catalog}"
    bl = [b for b in st.shared if b]                                   # 空段由 wrap 滤掉
    return st, shared.cut(st.prompt, bl), shared.cut(judge, bl)


def test_判断项_填写者仍看得到任务与格式(monkeypatch):
    from datetime import date
    from ir_agent import assume_review as AR
    from ir_agent.ledger import FactLedger
    st, w, j = _stage_of(monkeypatch, lambda: AR.fill_and_review(
        None, None, judg={}, labels=["2026E", "2027E"], context=M2, ledger=FactLedger(), body=M1, as_of=date(2026, 1, 1)))
    assert st.shared == (M1, M2) and w is not None and j is not None
    assert "落到 DCF 模型的判断项上" in w and "**硬性要求**" in w and "假设:" in w
    assert M1 not in w and M2 not in w and M1 not in j


def test_战略_撰写者仍看得到公告回应要求(monkeypatch):
    from datetime import date
    from ir_agent import strategy as ST
    from ir_agent.ledger import FactLedger
    from ir_agent.sources.external import Corpus, Document, Tier
    c = Corpus(as_of=date(2026, 1, 1))
    docs = [Document(doc_id="a", url="u", title="8-K 重大协议", publisher="X", tier=Tier.COMPANY, published=date(2025, 12, 1),
                     retrieved=date(2026, 1, 1), text="公告原文若干。" * 200)]
    monkeypatch.setattr(ST, "material_events", lambda corpus, n=0: docs)
    monkeypatch.setattr(ST, "for_prompt", lambda *a, **k: M1)
    monkeypatch.setattr(ST, "annual_text", lambda s: "")
    st, w, j = _stage_of(monkeypatch, lambda: ST.assess(None, FactLedger(), "2025FY", date(2026, 1, 1), None, judge=None,
                                                       catalog=M2, corpus=c))
    assert "公告: <标题>" in w and "每一条都要有一行" in w and "公告原文若干" not in w
    assert M1 not in w and M2 not in w and M1 not in j and "公告原文若干" not in j


@pytest.mark.parametrize("mod, fn", [("macro_view", "assess"), ("value_chain", "analyse")])
def test_宏观与产业链_任务留在提示词里(monkeypatch, mod, fn):
    import importlib
    from datetime import date
    from ir_agent.ledger import FactLedger
    m = importlib.import_module(f"ir_agent.{mod}")
    monkeypatch.setattr(m, "for_prompt", lambda *a, **k: M1)
    args = (None, None, FactLedger(), date(2026, 1, 1)) if mod == "macro_view" else (None, None, FactLedger(), "2025FY", date(2026, 1, 1))
    st, w, j = _stage_of(monkeypatch, lambda: getattr(m, fn)(*args, judge=None, catalog=M2))
    assert w and j and M1 not in w and M2 not in w and M1 not in j
    assert len(w) > 500                                                # 任务与格式说明都还在


def test_方法论_只共享资料段(monkeypatch):
    from ir_agent import methodology_review as MR
    p = f"请分解营收\n【可用事实】\n{M1}\n【定性结论】\n{M2}\n输出格式：公式: 营收 = …"
    st, w, j = _stage_of(monkeypatch, lambda: MR.propose_and_review(
        None, None, industry="半导体", code="NVDA", prompt=p, materials=p, themes=[], shared=(M1, "", M2)))
    assert "公式: 营收" in w and "请分解营收" in j and M1 not in j


# ── 终审 M2–M5 ──
@pytest.mark.parametrize("raw", ['{"result": "", "session_id": "s1", "total_cost_usd": 0.1}', "一段不是 JSON 的报错"])
def test_开会话回答空或不是JSON_不让整个阶段停下(raw):
    cli = CLI(); n = [0]

    def run(cmd, p, t):
        n[0] += 1
        return raw if n[0] == 1 else cli(cmd, p, t)
    assert shared.wrap(C.make_client(runner=run, share=True), [M1])(f"甲\n{M1}") == "答"


def test_会话失效以JSON报出来也认得():
    cli = CLI(); cli.fail[1] = "Error: No conversation found with session ID: sid-0"
    assert shared.wrap(mk(cli), [M1])(f"甲\n{M1}") == "答" and cli.calls[-1].parent is None


def test_累计花费的浮点误差不重复记母会话():
    assert C._own_cost(0.3, C.Base("s", 0.1 + 0.2)) == pytest.approx(0, abs=1e-9)
    assert C._own_cost(0.05, C.Base("s", 0.3)) == 0.05


def test_剪不出来时提示一次(capsys):
    cli = CLI(); s = shared.wrap(mk(cli), [M1])
    s("没有材料"); s("还是没有")
    assert capsys.readouterr().err.count("没有逐字含全部材料") == 1


# ── 接入：多空辩论①②、阶段④ ──
def test_多空辩论三方共用一个材料会话():
    from ir_agent import stance
    cat = SimpleNamespace(render_for_prompt=lambda: M2, evidence=None)
    cli = CLI(lambda p: "证据: 多方 | 需求 | 出货回升 | [[revenue@2026FY]]\n证据: 空方 | 需求 | 出货放缓 | [[revenue@2026FY]]")
    try:
        stance.run_stance(mk(cli), round_="A", subjects=["需求"], context=M1, catalog=cat, corpus=None, ledger=None,
                          body="", as_of=None)
    except Exception:                                                  # noqa: BLE001 —— 裁决答不出不影响本测试
        pass
    assert len(cli.calls) >= 3 and [x.parent for x in cli.calls[:3]] == [None, "sid-0", "sid-0"]
    assert all(x.parent == "sid-0" for x in cli.calls[1:]) and all(M1 not in x.prompt for x in cli.calls[1:])
    assert all("**本轮要覆盖的主题**\n需求" in x.prompt for x in cli.calls[1:]) and "本轮要覆盖" not in cli.calls[0].prompt


def _value(monkeypatch, tmp_path, cli):
    import test_stage4_ckpt as K
    from ir_agent import analyst, full, materials
    calls = K._Calls(); K._wire(monkeypatch, calls)
    seen = {}
    monkeypatch.setattr(full, "make_client", lambda **kw: mk(cli))
    monkeypatch.setattr(materials, "build_pack", lambda *a, **k: (M1, []))
    monkeypatch.setattr(analyst.FactCatalog, "from_ledger",
                        lambda *a, **k: SimpleNamespace(evidence=None, render_for_prompt=lambda: M2))
    for mod, name in ((analyst, "write_body"), (full, "run_debate"), (full, "revise_in_loop")):
        real = getattr(mod, name)

        def spy(*a, _real=real, _name=name, **k):
            c = next(x for x in [*a, *k.values()] if shared.is_shared(x) or getattr(x, "share", False))
            c(f"{_name}\n{M1}\n{M2}")
            return _real(*a, **k)
        monkeypatch.setattr(mod, name, spy)
    r = SimpleNamespace(ledger=K.FactLedger(), period="2026FY", as_of=K.AS_OF)
    return seen, lambda: full._write_full_report("NVDA", r, "简报", models.parse(None, None, share=True),
                                                 SimpleNamespace(summary=lambda: "DCF"), out=tmp_path)


def test_阶段四撰写辩论改稿共用一个材料会话_花费计在同一处(monkeypatch, tmp_path):
    from ir_agent import models
    monkeypatch.setitem(models.DEFAULTS, "patch", "sonnet")      # 改稿与其余同一个模型时才共用会话（默认是 haiku，各开各的）
    cli = CLI(); _, go = _value(monkeypatch, tmp_path, cli)
    res = go()
    assert [x.parent for x in cli.calls] == [None, "sid-0", "sid-0", "sid-0"]
    assert res[1] == pytest.approx(0.4)


def test_阶段四回写已完成的续跑不开会话(monkeypatch, tmp_path):
    cli = CLI(); _, go = _value(monkeypatch, tmp_path, cli)
    go(); n = len(cli.calls); go()
    assert len(cli.calls) == n
