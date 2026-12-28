"""按角色选模型（2026-12-21）：联网采集 / 判断项 / 其余。默认都是 sonnet —— 开关先落地，
试跑达标再改默认表。换了模型的检查点不得复用。"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from ir_agent import cost_log, full, models  # noqa: E402

BASE = ["NVDA", "--year", "2026"]


@pytest.mark.real_finals
def test_默认表():
    assert models.DEFAULTS == {"collect": "sonnet", "judgment": "sonnet", "patch": "haiku", "disclosed": "haiku", "peers": "haiku", "read": "sonnet",
                               "default": "sonnet", "final_judgment": "opus", "final_report": "opus"}
    assert models.resolve(None, "patch") == "haiku" and models.resolve(None, "final_report") == "opus"


@pytest.mark.real_finals
@pytest.mark.parametrize("m", ["sonnet", "haiku"])
def test_总模型不降级终审_点名才换(m):
    for c in (m, models.parse(m, ["collect=haiku"])):
        assert models.resolve(c, "final_judgment") == models.resolve(c, "final_report") == "opus"
        assert models.resolve(c, "patch") == m
    c = models.parse(m, ["final_report=sonnet"])
    assert models.resolve(c, "final_report") == "sonnet" and models.resolve(c, "final_judgment") == "opus"


@pytest.mark.real_finals
def test_none关闭单道终审():
    c = models.parse(None, ["final_judgment=none"])
    assert not models.enabled(c, "final_judgment") and models.enabled(c, "final_report")
    assert models.resolve(c, "final_judgment") == models.OFF == "none"


@pytest.mark.parametrize("role", ["collect", "judgment", "patch", "default"])
def test_none只对终审有效(role):
    with pytest.raises(ValueError, match="final_judgment、final_report"):
        models.parse(None, [f"{role}=none"])


def test_weak_只认haiku():
    assert models.weak(models.parse(None, ["collect=claude-haiku-5-5"]), "collect")
    assert models.weak("Haiku", "collect") and not models.weak(None, "collect")
    assert not models.weak(models.parse(None, ["collect=opus"]), "collect")


def test_测试里终审默认关闭():
    assert not models.enabled(None, "final_judgment") and not models.enabled(None, "final_report")


def test_优先级_角色覆盖大于总覆盖大于默认():
    c = models.parse("opus", ["collect=haiku"])
    assert models.resolve(c, "collect") == "haiku"
    assert models.resolve(c, "judgment") == models.resolve(c, "default") == "opus"
    c = models.parse(None, ["judgment=opus"])
    assert models.resolve(c, "judgment") == "opus" and models.resolve(c, "collect") == "sonnet"
    assert models.resolve("claude-x", "collect") == "claude-x"          # 直接调函数、传字符串的旧用法
    assert models.parse(None, []) is None and models.parse("opus", None) == "opus"


@pytest.mark.parametrize("bad", ["collect", "collect=", "=haiku", "审核=haiku"])
def test_写错当场报错(bad):
    with pytest.raises(ValueError, match="collect"):
        models.parse(None, [bad])


def test_未知角色不静默落到默认():
    with pytest.raises(KeyError):
        models.resolve(None, "colect")


def test_命令行_写错在取数之前报错_需配合运行阶段():
    from ir_agent import __main__ as M
    a = M.build_parser().parse_args([*BASE, "--analyse", "out/x", "--model-for", "collect=haiku", "--model-for", "judgment=opus"])
    assert M._check_args(a) == "" and a.model_for == ["collect=haiku", "judgment=opus"]
    a = M.build_parser().parse_args([*BASE, "--analyse", "out/x", "--model-for", "collet=haiku"])
    assert "--model-for" in M._check_args(a)
    a = M.build_parser().parse_args([*BASE, "--write", "--model-for", "collect=haiku"])
    assert "--model-for" in M._check_args(a)


def test_client_for按角色解析模型(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(full, "make_client", lambda **kw: seen.append(kw["model"]) or (lambda p: ""))
    c = models.parse(None, ["collect=haiku"])
    full._client_for(tmp_path, "x", role="collect", model=c)
    full._client_for(tmp_path, "x", model=c)
    assert seen == ["haiku", "sonnet"]


def test_各阶段客户端的角色():
    """按语法树查每个 `_client_for` 调用自己的 role：采集归 collect，判断项归 judgment，预研是分析、归默认。"""
    import ast
    import inspect
    got = {}
    for n in ast.walk(ast.parse(inspect.getsource(full))):
        # 补采与终审的阶段名、角色由各自的包装函数传入，另测
        if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "_client_for" and isinstance(n.args[1], ast.Constant):
            kw = {k.arg: k.value for k in n.keywords}
            role = kw["role"].value if "role" in kw else "default"
            got[n.args[1].value] = (role, "tools" in kw)
    assert got == {"analyse": ("default", False), "analyse-web": ("collect", True), "analyse-read": ("read", False), "brief": ("default", False),
                   "brief-method": ("default", True), "brief-web": ("collect", True),
                   "assume": ("judgment", False), "disclosed": ("disclosed", False), "peers": ("peers", False), "value": ("default", False), "value-patch": ("patch", False)}


def test_阶段二_预研用默认模型_因子采集用采集模型_花费都计入(tmp_path, monkeypatch):
    import test_full_context as T
    seq = T._offline(monkeypatch, full)
    got = T._stub_brief(monkeypatch, full, seq)
    made = {}

    def mk(**kw):
        c = lambda p: ""                                    # noqa: E731
        c.model, c.tools, c.total_cost_usd = kw["model"], kw.get("tools") or [], 1.0
        made[kw["stage"]] = c
        return c
    monkeypatch.setattr(full, "make_client", mk)
    o = full.run_brief("600183", T._PhaseR(), date(2026, 10, 12), tmp_path, "xhl",
                       model=models.parse(None, ["collect=haiku"]))
    assert got["预研.client"].model == "sonnet" and got["预研.client"].tools
    assert got["因子采集.client"].model == "haiku"
    assert set(made) == {"brief", "brief-method", "brief-web", "brief-web-refill"} and o.cost_usd == 4


def test_换模型后两个检查点都不复用(monkeypatch, tmp_path):
    import test_stage4_ckpt as K
    calls = K._Calls(); K._wire(monkeypatch, calls)
    r = SimpleNamespace(ledger=K.FactLedger(), period="2026FY", as_of=K.AS_OF)

    def go(model):
        return full._write_full_report("NVDA", r, "简报", model, SimpleNamespace(summary=lambda: "DCF"), out=tmp_path)
    go(None); go("sonnet")
    assert calls.write == 1                                 # 默认就是 sonnet：同一个模型
    go(models.parse(None, ["collect=haiku"]))
    assert calls.write == 1                                 # 与撰写无关的角色换了不影响
    go("opus")
    assert calls.write == 2


def test_因子检查点的上下文用采集角色的模型():
    import inspect
    src = inspect.getsource(full.run_brief)
    assert 'judge_model=models.resolve(model, "default")' in src        # 检查点里也存着审核者的结论（终审）
    assert 'model=models.resolve(model, "collect")' in src and 'model or ""' not in inspect.getsource(full)


def test_用量按模型分列(tmp_path):
    log = tmp_path / "cost_log.jsonl"
    for m, c in (("sonnet", 1.0), ("haiku", 0.1), ("haiku", 0.2)):
        cost_log.append(log, {"ts": "2026-12-21T10:00:00", "stage": "brief", "model": m, "head": "甲",
                              "output_tokens": 1, "cost_usd": c, "ok": True})
    line = cost_log.stage_line(log)
    assert "模型：sonnet 1 次 $1.00、haiku 2 次 $0.30" in line
    assert "模型：sonnet 1 次 $1.00、haiku 2 次 $0.30" in cost_log.summarize(log)


def test_只有haiku采集才建补采客户端(monkeypatch, tmp_path):
    made = []
    monkeypatch.setattr(full, "make_client", lambda **kw: made.append(kw) or SimpleNamespace(total_cost_usd=0.0))
    assert full._refill_client(tmp_path, "brief-web", None) is None
    assert full._refill_client(tmp_path, "brief-web", models.parse(None, ["collect=opus"])) is None and made == []
    for c in (models.parse(None, ["collect=haiku"]), models.parse("haiku", [])):      # --model haiku 时补采也得是强模型
        assert full._refill_client(tmp_path, "brief-web", c) is not None
        assert made[-1]["model"] == "sonnet" and made[-1]["stage"] == "brief-web-refill"
        assert made[-1]["tools"] == ["WebSearch", "WebFetch"]


def test_因子采集拿到补采客户端_花费计入(tmp_path, monkeypatch):
    import test_full_context as T
    seq = T._offline(monkeypatch, full)
    T._stub_brief(monkeypatch, full, seq)
    seen = {}
    monkeypatch.setattr(full, "make_client", lambda **kw: SimpleNamespace(total_cost_usd=1.0, stage=kw["stage"]))
    monkeypatch.setattr(full, "_collect_factors", lambda *a, **k: seen.update(k) or {})
    o = full.run_brief("600183", T._PhaseR(), date(2026, 10, 12), tmp_path, "xhl",
                       model=models.parse(None, ["collect=haiku"]))
    assert seen["fallback"].stage == "brief-web-refill" and o.cost_usd == 4


@pytest.mark.parametrize("line", ["因子采集：1 项 Haiku 漏采、已由 Sonnet 补采：甲", "宏观跟踪指标：1 项 Haiku 漏采、已由 Sonnet 补采：甲"])
def test_补采说明不渲染成未生成(line):
    from ir_agent import research
    assert "未生成" not in research._mark(line)
