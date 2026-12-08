"""命令行入口：未接住的异常打印回溯后进程要能退出（2026-12-08 格力阶段三）。

新浪日线抛异常 → 异常一路冒到解释器顶层 → 回溯链让 akshare 函数里的 MiniRacer(V8) 活到解释器收尾，
析构时 join 自己的线程，而收尾阶段线程已不能运行 → 进程挂了 40 多分钟（最小脚本可复现）。"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SCRIPT = r'''
import ir_agent.__main__ as M
from py_mini_racer import MiniRacer

def boom(argv=None):
    ctx = MiniRacer(); ctx.eval("1+1")          # akshare 取新浪日线时同样建一个
    raise RuntimeError("新浪日线 SSLEOF")

M.main = boom
raise SystemExit(M._entry())
'''


def test_异常冒到入口_打印回溯后以1退出_不挂住():
    p = subprocess.run([sys.executable, "-c", SCRIPT], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert p.returncode == 1
    assert "Traceback" in p.stderr and "新浪日线 SSLEOF" in p.stderr


def test_正常返回码原样透传(monkeypatch):
    import ir_agent.__main__ as M
    monkeypatch.setattr(M, "main", lambda argv=None: 2)
    assert M._entry([]) == 2
