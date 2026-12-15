"""ashare-dcf 测试的公共设置。"""
# 断网守卫复用仓库 tests/conftest.py 的同一份（审查 2026-12-14 3.19）：按路径加载，从哪个目录跑 pytest 都生效。
import importlib.util as _ilu
import pathlib as _pl
import sys as _sys

_p = _pl.Path(__file__).resolve().parents[2] / "tests" / "conftest.py"
_m = _sys.modules.get("_repo_net_guard")      # 已加载过就复用同一份（推迟次要 #16）
if _m is None:
    _spec = _ilu.spec_from_file_location("_repo_net_guard", _p)
    _m = _ilu.module_from_spec(_spec)
    _sys.modules["_repo_net_guard"] = _m
    _spec.loader.exec_module(_m)
_no_network = _m._no_network
NetworkBlocked = _m.NetworkBlocked


def pytest_configure(config):
    config.addinivalue_line("markers", "slow: 整表公式引擎重算，单条 >20 秒（用 -m \"not slow\" 跳过）")
