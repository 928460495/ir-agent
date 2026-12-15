"""后续阶段沿用产物目录的分析时点（2026-12-03，NVDA-1202 实跑发现）。

阶段① 12-02 跑、阶段② 跨过零点没写 --as-of，就按 12-03 重取行情、重写 state.json —— 只有 --views
从 state.json 继承时点。--brief / --assume / --value 与 --views 同一规矩：没给就沿用目录的，给了对不上就拒绝。"""
from __future__ import annotations

import json
from datetime import date

import pytest

from ir_agent import __main__ as cli


class _FixedDate(date):
    """固定「今天」（审查 2026-12-14 3.20）：被测代码与断言用同一天，跨零点跑不再偶发失败。"""
    @classmethod
    def today(cls):
        return cls(2026, 12, 15)

STAGES = [("--brief", "--verified-by"), ("--assume", "--reviewed-by"), ("--value", "--approved-by")]


def _state(d, as_of="2026-12-02"):
    (d / "state.json").write_text(json.dumps({"code": "NVDA", "period": "2026FY", "as_of": as_of, "md": {}, "pr": {}}),
                                  encoding="utf-8")


def _stop_at_run(monkeypatch):
    seen: dict = {}

    def fake_run(code, year, as_of, **k):
        seen["as_of"] = as_of
        raise RuntimeError("测试在此停")
    monkeypatch.setattr(cli, "run", fake_run)
    return seen


@pytest.mark.parametrize("flag,sig", STAGES)
def test_后续阶段没给时点就沿用产物目录的(tmp_path, monkeypatch, flag, sig):
    _state(tmp_path)
    seen = _stop_at_run(monkeypatch)
    cli.main(["NVDA", "--year", "2026", flag, str(tmp_path), sig, "xl"])
    assert seen["as_of"] == date(2026, 12, 2)


@pytest.mark.parametrize("flag,sig", STAGES)
def test_后续阶段时点与产物目录不符时拒绝且不开跑(tmp_path, monkeypatch, capsys, flag, sig):
    _state(tmp_path)
    seen = _stop_at_run(monkeypatch)
    assert cli.main(["NVDA", "--year", "2026", flag, str(tmp_path), sig, "xl", "--as-of", "2026-12-03"]) == 2
    err = capsys.readouterr().err
    assert "分析时点" in err and "2026-12-02" in err and "新目录" in err and "as_of" not in seen


@pytest.mark.parametrize("flag,sig", STAGES)
def test_后续阶段代码与产物目录不符时拒绝(tmp_path, monkeypatch, capsys, flag, sig):
    _state(tmp_path)
    seen = _stop_at_run(monkeypatch)
    assert cli.main(["AAPL", "--year", "2026", flag, str(tmp_path), sig, "xl"]) == 2
    assert "代码" in capsys.readouterr().err and "as_of" not in seen


def test_没有状态文件时不拦_照旧取今天(tmp_path, monkeypatch):
    seen = _stop_at_run(monkeypatch)
    monkeypatch.setattr(cli, "date", _FixedDate)
    cli.main(["NVDA", "--year", "2026", "--brief", str(tmp_path), "--verified-by", "xl"])
    assert seen["as_of"] == _FixedDate.today()


# ── 2026-12-14（ADBE-1213 原地重跑）：--analyse 在已有产物目录里重跑，同一规矩 ─────────────

def test_原地重跑第一阶段没给时点就沿用产物目录的(tmp_path, monkeypatch):
    _state(tmp_path)
    seen = _stop_at_run(monkeypatch)
    cli.main(["NVDA", "--year", "2026", "--analyse", str(tmp_path)])
    assert seen["as_of"] == date(2026, 12, 2)


def test_原地重跑第一阶段时点不符时拒绝且不开跑(tmp_path, monkeypatch, capsys):
    _state(tmp_path)
    seen = _stop_at_run(monkeypatch)
    assert cli.main(["NVDA", "--year", "2026", "--analyse", str(tmp_path), "--as-of", "2026-12-03"]) == 2
    err = capsys.readouterr().err
    assert "分析时点" in err and "新目录" in err and "as_of" not in seen


def test_新目录跑第一阶段照旧取今天(tmp_path, monkeypatch):
    seen = _stop_at_run(monkeypatch)
    monkeypatch.setattr(cli, "date", _FixedDate)
    cli.main(["NVDA", "--year", "2026", "--analyse", str(tmp_path / "新目录")])
    assert seen["as_of"] == _FixedDate.today()
