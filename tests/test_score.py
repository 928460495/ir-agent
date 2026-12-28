"""给两份成稿打分：不露出版本，两种顺序各一次，结果对回原来的文件。"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import rewrite_report as RR                                          # noqa: E402
from ir_agent import full, score as SC                               # noqa: E402
from ir_agent.analyst import AnalystRefused                          # noqa: E402
from ir_agent.compose import DIMS                                    # noqa: E402

OLD = "> ⚠ **本研报未经成稿多空辩论。** 原因\n\n## 旧稿\n\n旧的正文。【待人工裁决：争议记录_研报正文.md#第1项】\n\n---\n\n## 数据来源\n\n| 数值 |\n"
NEW = "## 新稿\n\n新的正文。\n\n---\n\n## ⚠ 估值假设依据核验\n\n附录\n"


def _one(n, errors=()):
    return {"scores": dict.fromkeys(DIMS, n), "reasons": dict.fromkeys(DIMS, "理由"), "errors": list(errors)}


class _Judge:
    """新稿总得 4 分，旧稿 3 分；`first` 给定时先出现的那份总得 4 分。"""

    def __init__(self, first=False):
        self.prompts, self.first, self.total_cost_usd = [], first, 0.0

    def __call__(self, p):
        self.prompts.append(p)
        self.total_cost_usd += 0.5
        new_first = p.index("新的正文") < p.index("旧的正文")
        a, b = (4, 3) if self.first or new_first else (3, 4)
        return json.dumps({"甲": _one(a), "乙": _one(b, ["口径混用"])}, ensure_ascii=False)


def test_只留正文():
    assert SC.body_of(OLD) == "## 旧稿\n\n旧的正文。" and SC.body_of(NEW) == "## 新稿\n\n新的正文。"


def test_两种顺序_结果对回文件():
    j = _Judge()
    got = SC.compare(OLD, NEW, j)
    assert (got["a"]["total"], got["b"]["total"], got["stable"]) == (12, 16, True)
    assert [r["order"] for r in got["rounds"]] == [["a", "b"], ["b", "a"]]
    assert len(j.prompts) == 2 and j.prompts[0] != j.prompts[1]
    for p in j.prompts:
        head = p.split("==== 报告甲")[0]
        assert "数据来源" not in p and "未经成稿" not in p and "待人工裁决" not in p and "附录" not in p
        assert not any(w in head for w in ("新版", "旧版", "新写法", "旧写法", "分章"))


def test_谁在前谁分高_算不稳定():
    got = SC.compare(OLD, NEW, _Judge(first=True))
    assert got["a"]["total"] == got["b"]["total"] and not got["stable"]


def test_格式不对就退回_一直不对就报错():
    with pytest.raises(AnalystRefused):
        SC.compare(OLD, NEW, lambda p: '{"甲": {}}')
    with pytest.raises(ValueError):
        SC.compare("", NEW, _Judge())


def test_命令(tmp_path, monkeypatch, capsys):
    d = tmp_path / "旧"
    d.mkdir()
    (d / "report.md").write_text(OLD, encoding="utf-8")
    (tmp_path / "新.md").write_text(NEW, encoding="utf-8")
    seen = SimpleNamespace(model=None)
    j = _Judge()
    monkeypatch.setattr(full, "make_client", lambda model=None, **_: setattr(seen, "model", model) or j)
    monkeypatch.setitem(RR.models.DEFAULTS, "final_report", "opus")    # 测试默认关掉终审
    out = tmp_path / "分" / "打分.json"
    args = ["score", str(d), str(tmp_path / "新.md"), "--out", str(out)]
    assert RR.main(args) == 2 and not j.prompts                      # 没加 --paid 不调用
    assert RR.main([*args, "--paid"]) == 0
    rec = json.loads(out.read_text(encoding="utf-8"))
    assert rec["cost_usd"] == 1.0 and rec["model"] == seen.model == "opus" and rec["b"]["total"] == 16
    assert "结论一致" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        RR.main([*args, "--paid"])


def test_图表只留标题():
    assert SC.body_of("## 甲\n\n{{图:margins|毛利率回升}}\n\n{{图:cash}}\n") == "## 甲\n\n（图：毛利率回升）\n\n（图：见图表）"
