"""同一输入重跑、结论不同时列出差异（第二批第 6 项）：每步的输入记录、两版比较、每股差额拆分。两个仓库同一份测试。"""
from __future__ import annotations

import copy
import json
import os
from datetime import date
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

import test_spread as TS
from ir_agent import assume, compare as CP, cost_log, full, run_inputs as RI
from ir_agent.clients.claude_cli import make_client
from ir_agent.ledger import Fact, FactLedger, Method

AS_OF = date(2026, 10, 26)
MOAT = "护城河: 无形资产 | {w} | 「品牌」\n五力: 现有竞争强度 | 中 | 中性 | 依据\n"
MACRO = "政策取向: 中性 | 依据\n行业周期: {c} | 同步 | 依据\n"


@pytest.fixture(scope="module")
def cal():
    return TS._cal()


def _dir(tmp, name, cal, *, a=None, width="宽", cyc="扩张", as_of=AS_OF, code=TS.CODE, mtime=None, tweak=None):
    d = tmp / name; d.mkdir()
    a = a or TS._assumptions(cal)
    (d / "assumptions.json").write_text(json.dumps(assume.to_json(a, code=code), ensure_ascii=False), encoding="utf-8")
    (d / "strategy.md").write_text(MOAT.format(w=width), encoding="utf-8")
    (d / "macro_view.md").write_text(MACRO.format(c=cyc), encoding="utf-8")
    (d / "state.json").write_text(json.dumps({"code": code, "as_of": str(as_of)}), encoding="utf-8")
    c = assume.apply_to(copy.deepcopy(cal), a)
    if tweak:
        tweak(c)
    wb = d / f"{code}_X_DCF_20261026.xlsx"
    TS.B_.build(c, str(wb))
    if mtime:
        os.utime(wb, (mtime, mtime))
    return d


def _step(**kw):
    return {"ts": "t", "commit": "c1", "dirty": False, "code_sha": "s1", "models": {"default": "sonnet"}, "as_of": "2026-10-26",
            "facts": {"n": 3, "sha": "f"}, "docs": [{"id": "d1", "sha": "x"}], "prompts": {}, "human_edits": 0, **kw}


def _rec(d, **steps):
    (d / RI.FILE).write_text(json.dumps({"schema": 1, "steps": steps}), encoding="utf-8")


STEPS = ("analyse", "brief", "assume", "value")


def _all(d, **kw):
    """四步都有记录。"""
    _rec(d, **{k: _step(**kw) for k in STEPS})


def test_自己比自己_没有差异(tmp_path, cal):
    d = _dir(tmp_path, "a", cal)
    r = CP.compare(d, d)
    assert r["conclusions"] == [] and r["per_share"]["diff"] == 0 and r["per_share"]["groups"] == [] and r["material"] is False
    assert "没有差异" in CP.text(r)


def test_只改一个因子_差额全在那一组_合计等于总差额(tmp_path, cal):
    a = _dir(tmp_path, "a", cal)
    x = TS._assumptions(cal)
    for r in x.rows:
        if "结构" in r.factor_key or r.driver == "gm":
            r.base += D("0.3")
    b = _dir(tmp_path, "b", cal, a=x)
    ps = CP.compare(a, b)["per_share"]
    assert [g["group"] for g in ps["groups"]] == ["毛利率"] and ps["diff"] > 0
    assert ps["groups"][0]["amount"] == pytest.approx(ps["diff"], abs=1e-3)


def test_几组一起改_合计仍等于总差额_与顺序无关(tmp_path, cal):
    x = TS._assumptions(cal)
    for r in x.rows + x.opex_rows + x.steady_rows:
        r.base = r.base * D("1.02")
    a, b = _dir(tmp_path, "a", cal), _dir(tmp_path, "b", cal, a=x)
    p, q = CP.compare(a, b)["per_share"], CP.compare(b, a)["per_share"]
    assert sum(g["amount"] for g in p["groups"]) == pytest.approx(p["diff"], abs=2e-3)
    assert {g["group"] for g in p["groups"]} >= {"增速", "毛利率", "费用率", "稳态与终值"}
    back = {g["group"]: g["amount"] for g in q["groups"]}
    assert all(back[g["group"]] == pytest.approx(-g["amount"], abs=2e-3) for g in p["groups"])


def test_结论差异_护城河_周期_三档(tmp_path, cal):
    x = TS._assumptions(cal); x.steady_rows[0].bear -= D("0.01")
    a, b = _dir(tmp_path, "a", cal), _dir(tmp_path, "b", cal, a=x, width="窄", cyc="放缓")
    r = CP.compare(a, b)
    got = {c["what"]: (c["a"], c["b"]) for c in r["conclusions"]}
    assert got["护城河"] == ("无形资产（宽）", "无形资产（窄）") and got["行业周期"] == ("扩张", "放缓")
    assert any(k.startswith("稳态毛利率") for k in got)
    assert r["material"] is True                             # 护城河、周期不同就要进「不确定性」，不看每股差多少


@pytest.mark.parametrize("b,same,words", [
    ({}, True, "模型随机差异"),
    ({"commit": "c2", "code_sha": "s2"}, False, "不能断言"),
    ({"commit": "c2"}, True, "模型随机差异"),                 # 提交号变了、代码内容没变（只改了文档）：不算输入差异
    ({"docs": [{"id": "d1", "sha": "y"}, {"id": "d2", "sha": "z"}]}, False, "资料"),
    ({"models": {"default": "opus"}}, False, "模型"),
    ({"human_edits": 2}, False, "人工改动"),
])
def test_输入相同才写模型随机差异_输入有别只列不断言(tmp_path, cal, b, same, words):
    x, y = _dir(tmp_path, "a", cal), _dir(tmp_path, "b", cal, width="窄")
    _all(x); _all(y); _rec(y, **{**{k: _step() for k in STEPS}, "analyse": _step(**b)})
    r = CP.compare(x, y)
    assert r["inputs"]["same"] is same and words in r["verdict"]
    assert ("模型随机差异" in r["verdict"]) is same


def test_旧存档_当时没有记录_不判断原因(tmp_path, cal):
    x, y = _dir(tmp_path, "a", cal), _dir(tmp_path, "b", cal, width="窄")
    _rec(y, analyse=_step())
    r = CP.compare(x, y)
    assert r["inputs"]["same"] is None and "当时没有记录" in r["verdict"] and "随机差异" not in r["verdict"]
    _rec(x, analyse=_step())
    _rec(y, analyse=_step(), value=_step())                  # 只有一步有记录：也不能说输入相同
    assert CP.compare(x, y)["inputs"]["same"] is None


def test_第一个提示词不同_不能说输入相同(tmp_path, cal):
    x, y = _dir(tmp_path, "a", cal), _dir(tmp_path, "b", cal, width="窄")
    _all(x, prompts={"analyse": "1"}); _all(y, prompts={"analyse": "2"})
    r = CP.compare(x, y)
    assert r["inputs"]["same"] is False and "第一个提示词" in r["verdict"]


def test_两版都缺同一步_也算没有记录(tmp_path, cal):
    x, y = _dir(tmp_path, "a", cal), _dir(tmp_path, "b", cal, width="窄")
    _rec(x, value=_step()); _rec(y, value=_step())
    r = CP.compare(x, y)
    assert r["inputs"]["same"] is None and "资料与定性" in r["verdict"] and "当时没有记录" in r["verdict"]


def test_没跑完的一步不算有记录(tmp_path, cal):
    x, y = _dir(tmp_path, "a", cal), _dir(tmp_path, "b", cal, width="窄")
    _all(x); _all(y, finished=False)
    assert CP.compare(x, y)["inputs"]["same"] is None


def test_人改的内容不同_不算输入相同(tmp_path, cal):
    x, y = _dir(tmp_path, "a", cal), _dir(tmp_path, "b", cal, width="窄")
    _all(x); _all(y)
    for d, sha in ((x, "1"), (y, "2")):
        j = json.loads((d / RI.FILE).read_text()); j["edited"] = {"drivers.md": sha}
        (d / RI.FILE).write_text(json.dumps(j))
    r = CP.compare(x, y)
    assert r["inputs"]["same"] is False and "人工改动" in r["verdict"] and "drivers.md" in json.dumps(r, ensure_ascii=False)


@pytest.mark.parametrize("bad", [None, "x", {"docs": 3}, {"docs": [1]}, {"models": "x"}, {"facts": 3}, {"prompts": []}])
def test_输入记录坏了_当作没有记录(tmp_path, cal, bad):
    x, y = _dir(tmp_path, "a", cal), _dir(tmp_path, "b", cal, width="窄")
    _all(x); _all(y)
    j = json.loads((y / RI.FILE).read_text()); j["steps"]["brief"] = {**_step(), **bad} if isinstance(bad, dict) else bad
    (y / RI.FILE).write_text(json.dumps(j))
    assert CP.compare(x, y)["inputs"]["same"] is None


def test_每股没比到_不说没有差异(tmp_path, cal):
    x, y = _dir(tmp_path, "a", cal), _dir(tmp_path, "b", cal)
    next(x.glob("*_DCF_*.xlsx")).write_bytes(b"x")
    v = CP.compare(x, y)["verdict"]
    assert "没有差异" in v and "每股价值没有比到" in v


def test_工作簿开着时的锁文件不算工作簿(tmp_path, cal):
    x = _dir(tmp_path, "a", cal, mtime=1000)
    (x / f"~${CP.workbook(x).name}").write_bytes(b"x")
    assert not CP.workbook(x).name.startswith("~$")


def test_比较出错时不留下过期的比较(tmp_path, cal, monkeypatch):
    _dir(tmp_path, "a", cal, mtime=1000); b = _dir(tmp_path, "b", cal, mtime=2000)
    CP.auto(b, TS.CODE, AS_OF)
    assert (b / CP.FILE).exists() and (b / CP.MD).exists()
    monkeypatch.setattr(CP, "compare", lambda *a: 1 / 0)
    assert full._compare_previous(b, TS.CODE, AS_OF, []) is None
    assert not (b / CP.FILE).exists() and not (b / CP.MD).exists()


@pytest.mark.parametrize("path,want", [
    (("o", "其他流动负债"), 6), (("o", "其他非流动负债"), 6), (("o", "应付票据及应付账款"), 6),
    (("o", "长期债务"), 5), (("o", "短期借款"), 5), (("o", "货币资金"), 5), (("o", "一年内到期非流动负债"), 5), (("o", "少数股东权益"), 5),
    (("dcf", "无风险利率 Rf"), 5), (("dcf", "债务权重 D/(D+E)"), 5), (("dcf", "非经营资产（加回）"), 5),
    (("dcf", "终值 ROIC 处理（1=沿用末年 2=收敛至 WACC+溢价）"), 4), (("dcf", "终值 ROIC 收敛溢价（模式2 用）"), 4), (("dcf", "永续增长率 g"), 4),
    (("dcf", "终值所得税率 t_term"), 4), (("dcf", "研发资本化开关"), 6), (("dcf", "研发摊销年限（年）"), 6), (("dcf", "期初研发资本"), 6),
    (("judged", "rd"), 2), (("judged", "capex"), 3), (("judged", "tax"), 3), (("steady", "gm"), 4), (("judged", "gm"), 1), (("judged", "growth"), 0)])
def test_每股差额的归组(path, want):
    assert CP._group(path, False) == CP.GROUPS[want]


def test_只有一版才有的费用率与稳态_写出来(tmp_path, cal):
    old = TS._assumptions(cal); old.opex_rows, old.steady_rows = [], []
    a, b = _dir(tmp_path, "a", cal), _dir(tmp_path, "b", cal)
    j = json.loads((a / "assumptions.json").read_text()); j["opex_rows"], j["steady_rows"] = [], []
    (a / "assumptions.json").write_text(json.dumps(j))
    got = {c["what"]: c for c in CP.compare(a, b)["conclusions"]}
    x = got["只有一版才有的判断项"]
    assert x["a"] == "没有" and all(n in x["b"] for n in TS.OPEX) and "稳态毛利率" in x["b"]


def test_工作簿读不了_写明没有拆分_不报错(tmp_path, cal):
    x, y = _dir(tmp_path, "a", cal), _dir(tmp_path, "b", cal, width="窄")
    next(x.glob("*_DCF_*.xlsx")).write_bytes(b"x")
    r = CP.compare(x, y)
    assert r["per_share"]["diff"] is None and "没有拆分" in r["per_share"]["note"] and r["material"] is True
    assert "没有拆分" in CP.text(r)


def test_上一版_同公司同时点里最近的_没有就不显示(tmp_path, cal):
    b = _dir(tmp_path, "b", cal, mtime=3000)
    assert CP.auto(b, TS.CODE, AS_OF) is None and not (b / CP.FILE).exists()
    _dir(tmp_path, "other_day", cal, as_of=date(2026, 10, 25), mtime=2900)
    _dir(tmp_path, "later", cal, mtime=4000)
    _dir(tmp_path, "a0", cal, mtime=1000)
    _dir(tmp_path, "a1", cal, width="窄", mtime=2000)
    r = CP.auto(b, TS.CODE, AS_OF)
    assert r["a"] == "a1" and r["b"] == "b"                  # 只写目录名，不写本机路径
    saved = (b / CP.FILE).read_text(encoding="utf-8")
    assert json.loads(saved)["material"] is True and str(tmp_path) not in saved


def test_没有上一版时删掉上次留下的比较(tmp_path, cal):
    b = _dir(tmp_path, "b", cal)
    (b / CP.FILE).write_text("{}", encoding="utf-8")
    assert CP.auto(b, TS.CODE, AS_OF) is None and not (b / CP.FILE).exists()


def test_进研报_差得多才要求写不确定性_提示词不带数字(tmp_path, cal):
    import re
    x, y = _dir(tmp_path, "a", cal), _dir(tmp_path, "b", cal, width="窄")
    line, md = CP.for_report(CP.compare(x, y))
    assert "不确定性" in line and "不取平均" in line and not re.search(r"\d", line)
    assert "护城河" in md and "与上一版比较" in md
    line, md = CP.for_report(CP.compare(x, x))
    assert line == "" and "没有差异" in md
    assert CP.for_report(None) == ("", "")


def test_比较失败只留说明_不拦研报(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("坏了")
    monkeypatch.setattr(CP, "auto", boom)
    skipped = []
    assert full._compare_previous(tmp_path, TS.CODE, AS_OF, skipped) is None
    assert "与上一版比较没有做成" in skipped[0]


def test_命令行(tmp_path, cal, capsys):
    x, y = _dir(tmp_path, "a", cal), _dir(tmp_path, "b", cal, width="窄")
    assert CP.main([str(x), str(y)]) == 0 and "护城河" in capsys.readouterr().out
    assert CP.main([str(x), str(tmp_path / "没有")]) == 2
    capsys.readouterr()
    assert CP.main(["--json", str(x), str(y)]) == 0 and json.loads(capsys.readouterr().out)["b"] == "b"


# ── 每一步的输入记录 ────────────────────────────────────────────────

def _r():
    led = FactLedger()
    led.put(Fact(key="revenue", value=D("1"), unit="元", period="2025FY", as_of=AS_OF, source_id="s_20261026_abc", method=Method.REPORTED))
    return NS(ledger=led, code=TS.CODE, corpus=None)


def test_记录_有提交号模型与资料哈希_没有提示词原文和本机路径(tmp_path):
    (tmp_path / "announce.json").write_text(json.dumps({"docs": [{"doc_id": "d1", "text": "公告全文甲"}]}), encoding="utf-8")
    cost_log.append(tmp_path / cost_log.FILE, {"ts": "2000-01-01T00:00:00", "stage": "analyse", "prompt_sha": "old"})

    @RI.recorded("analyse")
    def step(code, r, as_of, out_dir, model=None):
        log = tmp_path / cost_log.FILE
        make_client(log=log, stage="analyse", model="sonnet",
                    runner=lambda c, p, t: json.dumps({"result": "好", "total_cost_usd": 0}))("秘密提示词 sk-ant-123")
        return "结果"
    assert step(TS.CODE, _r(), AS_OF, tmp_path) == "结果"
    raw = (tmp_path / RI.FILE).read_text(encoding="utf-8")
    s = json.loads(raw)["steps"]["analyse"]
    assert s["code_sha"] and s["models"]["disclosed"] == "haiku" and s["facts"]["n"] == 1 and s["as_of"] == "2026-10-26"
    assert s["docs"][0]["id"] == "d1" and s["prompts"]["analyse"] not in ("old", "")
    assert not any(w in raw for w in ("秘密提示词", "sk-ant", "公告全文甲", "/Users/", str(tmp_path)))


def test_账本哈希只看内容_不看取数时间(tmp_path):
    a, b = _r(), _r()
    f = next(iter(b.ledger._facts.values()))
    f[0] = Fact(**{**{k: getattr(f[0], k) for k in ("key", "value", "unit", "period", "as_of", "method")}, "source_id": "s_20261027_zzz"})
    assert RI.facts_of(a.ledger) == RI.facts_of(b.ledger)
    f[0] = Fact(**{**{k: getattr(f[0], k) for k in ("key", "unit", "period", "as_of", "method", "source_id")}, "value": D("2")})
    assert RI.facts_of(a.ledger) != RI.facts_of(b.ledger)


def test_重跑一步只换那一步_记录失败不拦(tmp_path, monkeypatch):
    @RI.recorded("brief")
    def step(code, r, as_of, out_dir, model=None):
        return 1
    _rec(tmp_path, analyse=_step())
    assert step(TS.CODE, _r(), AS_OF, tmp_path) == 1
    assert set(json.loads((tmp_path / RI.FILE).read_text())["steps"]) == {"analyse", "brief"}
    monkeypatch.setattr(RI, "snapshot", lambda *a, **k: 1 / 0)
    assert step(TS.CODE, _r(), AS_OF, tmp_path) == 1


def _runner(step, do=None):
    @RI.recorded(step)
    def f(code, r, as_of, out_dir, model=None):
        return do(Path(out_dir)) if do else 1
    return f


def _steps(d):
    return json.loads((d / RI.FILE).read_text(encoding="utf-8"))


def test_签字被拦_不覆盖上一次成功的记录(tmp_path):
    def stop(out):
        raise SystemExit("还没署名")
    _rec(tmp_path, value=_step(code_sha="旧代码"))
    with pytest.raises(SystemExit):
        _runner("value", stop)(TS.CODE, _r(), AS_OF, tmp_path)
    assert _steps(tmp_path)["steps"]["value"]["code_sha"] == "旧代码"


def test_写出东西后才停_记为没跑完(tmp_path):
    def stop(out):
        (out / "report.md").write_text("半篇", encoding="utf-8")
        raise RuntimeError("断网")
    _rec(tmp_path, value=_step(code_sha="旧代码"))
    with pytest.raises(RuntimeError):
        _runner("value", stop)(TS.CODE, _r(), AS_OF, tmp_path)
    v = _steps(tmp_path)["steps"]["value"]
    assert v["code_sha"] != "旧代码" and v["finished"] is False
    _runner("value")(TS.CODE, _r(), AS_OF, tmp_path)
    assert "finished" not in _steps(tmp_path)["steps"]["value"]


def test_两步之间人改过的文件记下来_重新生成后清掉(tmp_path):
    write = lambda t: lambda out: (out / "drivers.md").write_text(t, encoding="utf-8")       # noqa: E731
    _runner("brief", write("甲"))(TS.CODE, _r(), AS_OF, tmp_path)
    assert RI.edited(tmp_path) == {}
    (tmp_path / "drivers.md").write_text("人改过", encoding="utf-8")
    _runner("brief")(TS.CODE, _r(), AS_OF, tmp_path)             # 重跑读回，没有重写
    assert set(RI.edited(tmp_path)) == {"drivers.md"}
    _runner("assume")(TS.CODE, _r(), AS_OF, tmp_path)
    assert set(RI.edited(tmp_path)) == {"drivers.md"}            # 一直记着
    _all_edit = write("乙")

    def regen(out):
        _all_edit(out)
        cost_log.append(out / cost_log.FILE, {"ts": "9999-01-01T00:00:00", "stage": "brief", "prompt_sha": "p"})
    _runner("brief", regen)(TS.CODE, _r(), AS_OF, tmp_path)      # 调了模型重新生成
    assert RI.edited(tmp_path) == {}


def test_只补差异理由也算人工改动_签名人不算(tmp_path):
    f = tmp_path / "assumptions.json"
    _runner("assume", lambda out: f.write_text(json.dumps({"rows": [], "gap_reasons": {}, "approved_by": ""})))(TS.CODE, _r(), AS_OF, tmp_path)
    f.write_text(json.dumps({"rows": [], "gap_reasons": {}, "approved_by": "张三", "approved_at": "2026"}, indent=2))
    _runner("value")(TS.CODE, _r(), AS_OF, tmp_path)
    assert RI.edited(tmp_path) == {}
    f.write_text(json.dumps({"rows": [], "gap_reasons": {"D1": "基数"}}))
    _runner("value")(TS.CODE, _r(), AS_OF, tmp_path)
    assert set(RI.edited(tmp_path)) == {"assumptions.json"} and "张三" not in (tmp_path / RI.FILE).read_text(encoding="utf-8")


def test_四步都记录_签名不变():
    import inspect
    for n in ("analyse", "brief", "assume", "valuation"):
        f = getattr(full, f"run_{n}")
        assert getattr(f, "recorded_as", "") and "out_dir" in inspect.signature(f).parameters


def test_人工改动只记个数不记姓名(tmp_path, cal):
    a = TS._assumptions(cal)
    j = assume.to_json(a, code=TS.CODE); j["approved_by"] = "张三"
    j["rows"][0]["proposed"] = {**{k: j["rows"][0][k] for k in ("bear", "bull")}, "base": "0.5"}
    (tmp_path / "assumptions.json").write_text(json.dumps(j), encoding="utf-8")
    assert RI.human_edits(tmp_path) == 1
    (tmp_path / "assumptions.json").write_text(json.dumps({**j, "days_adjust": "false"}), encoding="utf-8")
    assert RI.human_edits(tmp_path) == 1


def test_两版因子不同_不逐个列取值_改列合成后的增速(tmp_path, cal):
    a, b = _dir(tmp_path, "a", cal), _dir(tmp_path, "b", cal, a=TS._assumptions(cal, model=False))
    got = {c["what"]: c for c in CP.compare(a, b)["conclusions"]}
    assert any(k.startswith("合成后的营收增速") for k in got) and "因子" in got
    assert not any(k.startswith("量增") for k in got)
    x = TS._assumptions(cal)
    for r in x.opex_rows:
        r.base *= D("1.01")
    c = CP.compare(a, _dir(tmp_path, "c", cal, a=x))["conclusions"]
    assert len(c) == len(TS.OPEX | TS.CASH) and "；" in c[0]["b"]         # 一个科目一行，五年写在一格
