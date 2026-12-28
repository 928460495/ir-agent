"""多个 agent 同时跑：上限、存档续跑、出错处理、记账不漏。"""
import json
import threading
import time

import pytest

from ir_agent import parallel as P, shared
from ir_agent.clients.claude_cli import ClaudeCliError, ClaudeCliTimeout, make_client


def _job(name, work=None, fp="1"):
    return P.Job(name, fp, work or (lambda: name.upper()))


def test_同时进行的不超过上限_结果按给入顺序():
    now, peak, lock = [0], [0], threading.Lock()

    def work(i):
        with lock:
            now[0] += 1
            peak[0] = max(peak[0], now[0])
        time.sleep(0.01 * (10 - i))
        with lock:
            now[0] -= 1
        return i
    out = P.run([_job(str(i), lambda i=i: work(i)) for i in range(10)], limit=99)
    assert list(out.results.values()) == list(range(10)) and out.complete
    assert 1 < peak[0] <= P.LIMIT


def test_重跑只补没做完的_指纹变了的重做(tmp_path):
    path, calls = tmp_path / "c.json", []

    def work(n, bad=False):
        calls.append(n)
        if bad:
            raise ClaudeCliTimeout("超时")
        return {"正文": n}
    first = P.run([_job("a", lambda: work("a")), _job("b", lambda: work("b", True)), _job("c", lambda: work("c"))],
                  store=P.Store(path))
    assert set(first.results) == {"a", "c"} and "b" in first.note() and not first.complete
    with pytest.raises(ClaudeCliTimeout):
        first.raise_first()
    calls.clear()
    again = P.run([_job("a", lambda: work("a")), _job("b", lambda: work("b")), _job("c", lambda: work("c"), fp="2")],
                  store=P.Store(path))
    assert sorted(calls) == ["b", "c"] and again.reused == ["a"] and list(again.results) == ["a", "b", "c"]


def test_额度用完就不再开始新的_已在跑的存下(tmp_path):
    started = []
    gate = threading.Event()

    def quota():
        raise ClaudeCliError("usage limit reached")

    def slow():
        gate.wait(5)
        return "ok"

    def late():
        started.append(1)
    threading.Timer(0.1, gate.set).start()
    out = P.run([_job("q", quota), _job("s", slow), *[_job(f"l{i}", late) for i in range(5)]],
                store=P.Store(tmp_path / "c.json"), limit=2)
    assert out.results == {"s": "ok"} and out.not_started == [f"l{i}" for i in range(5)] and not started
    assert list(json.loads((tmp_path / "c.json").read_text())) == ["s"]


def test_超时只算这一件_别的照常开始():
    def boom():
        raise ClaudeCliTimeout("x")
    out = P.run([_job("t", boom), _job("a"), _job("b")], limit=1)
    assert out.results == {"a": "A", "b": "B"} and list(out.failed) == ["t"]


def test_存档坏了当作没有(tmp_path):
    (tmp_path / "c.json").write_text("{坏")
    assert P.run([_job("a")], store=P.Store(tmp_path / "c.json")).results == {"a": "A"}


def test_重名要报错():
    with pytest.raises(ValueError):
        P.run([_job("a"), _job("a")])


def _raw(cost, sid="s1"):
    return json.dumps({"result": "好", "is_error": False, "total_cost_usd": cost, "session_id": sid})


def test_共用一个客户端时花费与次数不漏记(tmp_path):
    def runner(cmd, prompt, timeout):
        time.sleep(0.001)
        return _raw(0.5)
    c = make_client(runner=runner, log=tmp_path / "log.jsonl")
    P.run([_job(str(i), lambda: c("问")) for i in range(40)]).raise_first()
    assert c.calls == 40 and c.total_cost_usd == pytest.approx(20.0)
    assert len([json.loads(x) for x in (tmp_path / "log.jsonl").read_text().splitlines()]) == 40


def test_几章同时要用同一份材料时只开一次会话():
    opened, block = [], "材料" * shared.MIN_TOTAL

    def runner(cmd, prompt, timeout):
        if "--resume" not in cmd:
            opened.append(1)
            time.sleep(0.05)
        return _raw(0.1)
    c = shared.wrap(make_client(runner=runner, share=True), [block])
    P.run([_job(str(i), lambda i=i: c(f"第 {i} 章\n{block}")) for i in range(4)]).raise_first()
    assert len(opened) == 1
