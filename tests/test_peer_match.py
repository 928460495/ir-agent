"""可比公司按主营业务归类（第三批第 5 项）：AI 归类、代码核对、按业务关系再按市值选取。不调模型、不联网。"""
from __future__ import annotations

from decimal import Decimal as D

import pytest

from ir_agent import peer_match as PM
from ir_agent.comparables import Sized


def _c(code, name, cap, biz):
    return PM.Candidate(Sized(code, name, D(cap)), biz)


ME = _c("600183", "生益科技", 100, "覆铜板业务 66%、线路板业务 33%")
PEERS = [_c("002636", "金安国纪", 10, "覆铜板（含半固化片） 92%、PCB 2%"), _c("002552", "宝鼎科技", 9, "覆铜板 66%、铜箔 16%"),
         _c("688519", "南亚新材", 20, "覆铜板 80%"), _c("603186", "华正新材", 8, "覆铜板 75%"),
         _c("002463", "沪电股份", 95, "印制电路板 96%"), _c("002384", "东山精密", 105, "电子电路产品 64%"),
         _c("300476", "胜宏科技", 110, "印制电路板 90%"), _c("002916", "深南电路", 98, "印制电路板 60%")]
ALL = [ME, *PEERS]
RAW = "\n".join([
    "归类: 002636 | 同业务 | 「覆铜板（含半固化片）」 | 收入几乎都是覆铜板", "归类: 002552 | 同业务 | 「覆铜板」 | 主业是覆铜板",
    "归类: 688519 | 同业务 | 「覆铜板」 | 主业是覆铜板", "- **归类**：603186 | 同业务 | 「覆铜板」 | 主业是覆铜板",
    "归类: 002463 | 上下游 | 「印制电路板」 | 买覆铜板做电路板", "归类: 002384 | 上下游 | 「电子电路产品」 | 下游",
    "归类: 300476 | 部分重叠 | 「印制电路板」 | 与线路板业务重叠", "归类: 002916 | 上下游 | 「印制电路板」 | 下游"])


def _choose(raw=RAW, peers=PEERS, me=ME, n=6):
    m = PM.check(raw, me, peers)
    return PM.choose(me.sized, [x.sized for x in [me, *peers]], m, n)


class TestCheck:
    def test_逐家归类与依据(self):
        m = PM.check(RAW, ME, PEERS)
        assert m.ok and m.cls["002636"] == ("同业务", "收入几乎都是覆铜板") and m.cls["603186"][0] == "同业务" and not m.notes

    def test_编造产品名_那一家作废(self):
        m = PM.check(RAW.replace("归类: 688519 | 同业务 | 「覆铜板」", "归类: 688519 | 同业务 | 「高速铜缆」"), ME, PEERS)
        assert "688519" not in m.cls and any("南亚新材" in x and "高速铜缆" in x for x in m.notes) and m.ok

    @pytest.mark.parametrize("bad", ["归类: 688519 | 同业务 | 覆铜板 | x", "归类: 688519 | 竞争对手 | 「覆铜板」 | x", "归类: 688519 | 同业务", ""])
    def test_没写引号_类别不对_缺字段_漏了_都算没归类(self, bad):
        raw = "\n".join(bad if "688519" in x else x for x in RAW.splitlines())
        m = PM.check(raw, ME, PEERS)
        assert "688519" not in m.cls and any("南亚新材" in x for x in m.notes)

    def test_同一家写两行且不一致_作废(self):
        m = PM.check(RAW + "\n归类: 002636 | 上下游 | 「PCB」 | x", ME, PEERS)
        assert "002636" not in m.cls

    def test_一半以上没归类_整份不用(self):
        m = PM.check("\n".join(RAW.splitlines()[:3]), ME, PEERS)
        assert not m.ok


class TestChoose:
    def test_生益_先同业务再部分重叠_上下游不进(self):
        chosen, how, note = _choose()
        assert {s.code for s in chosen} == {"002636", "002552", "688519", "603186", "300476"}
        assert how["300476"] == "部分重叠" and how["002636"] == "同业务" and "补" not in note

    def test_同业务多于六家_取市值最近的六家(self):
        me = _c("A", "甲", 50, "酒 90%")
        ps = [_c(f"P{i}", f"P{i}", 10 * i, "酒 9%") for i in range(1, 12)]
        raw = "\n".join(f"归类: P{i} | 同业务 | 「酒」 | x" for i in range(1, 12))
        chosen, _, _ = _choose(raw, ps, me)
        assert len(chosen) == 6 and {"P4", "P5", "P6"} <= {s.code for s in chosen} and "P11" not in {s.code for s in chosen}

    def test_不足四家_按市值补足并逐家标出(self):
        raw = RAW.replace("归类: 002552 | 同业务", "归类: 002552 | 其他").replace("300476 | 部分重叠", "300476 | 其他")
        chosen, how, note = _choose(raw)
        assert len(chosen) == 6 and note == "同业务的公司只有 3 家，另外 3 家按市值补足：" + "、".join(
            s.name for s in chosen if how[s.code] == PM.FILLED)
        assert sum(h == PM.FILLED for h in how.values()) == 3
        assert {"002552", "300476"} <= {c for c, h in how.items() if h == PM.FILLED}, "先补「其他」，再补上下游"

    def test_归类不成功_给旧规则的结果和说明(self):
        chosen, how, note = _choose("乱写")
        from ir_agent.comparables import nearest
        assert chosen == nearest([x.sized for x in ALL], "600183")[0] and how == {} and note == PM.FAILED

    def test_标的没有市值_同业务里取大的(self):
        m = PM.check(RAW, ME, PEERS)
        chosen, how, _ = PM.choose(Sized("600183", "生益科技", D(0)), [x.sized for x in PEERS], m, 6)
        assert chosen and all(how[s.code] in ("同业务", "部分重叠") for s in chosen)


class TestCandidates:
    def test_市值最近的二十家_加上产品名相近的远处公司(self):
        far = _c("002636", "金安国纪", 1, "覆铜板 92%")
        ps = [_c(f"P{i}", f"P{i}", 99 - i, "印制电路板 90%") for i in range(1, 31)] + [far]
        got = PM.shortlist(ME, ps)
        assert got[20] == far and len(got) <= 30, "产品名重合最多的排在名单外公司的最前"

    def test_没有主营数据的不送去归类(self):
        assert PM.shortlist(ME, [_c("X", "X", 100, "")]) == []

    def test_提示词_列出每家主营_不带市值(self):
        p = PM.prompt(ME, PEERS)
        assert "002636 金安国纪：覆铜板（含半固化片） 92%" in p and "生益科技" in p and all(c in p for c in PM.CLASSES)


class TestCache:
    def _client(self, raw=RAW, boom=False):
        calls = []

        def ask(prompt):
            calls.append(prompt)
            if boom:
                raise RuntimeError("额度用完")
            return raw
        return ask, calls

    def test_同一年报再跑不再调用(self, tmp_path):
        ask, calls = self._client()
        a = PM.classify(lambda: (ME, PEERS), ask, tmp_path / "c.json", report="年报1")
        b = PM.classify(lambda: (ME, PEERS), ask, tmp_path / "c.json", report="年报1")
        assert a.cls == b.cls and len(calls) == 1
        PM.classify(lambda: (ME, PEERS), ask, tmp_path / "c.json", report="年报2")
        assert len(calls) == 2

    def test_后面各步没有模型_读存下的_新出现的公司不归类(self, tmp_path):
        ask, _ = self._client()
        PM.classify(lambda: (ME, PEERS), ask, tmp_path / "c.json", report="r")
        m = PM.classify(None, None, tmp_path / "c.json", report="r")
        assert m.ok and "NEW" not in m.cls and len(m.cls) == 8

    def test_调用失败_不抛_不落盘_下次再试(self, tmp_path):
        ask, _ = self._client(boom=True)
        m = PM.classify(lambda: (ME, PEERS), ask, tmp_path / "c.json", report="r")
        assert not m.ok and not (tmp_path / "c.json").exists()

    def test_没归成不落盘_重跑第一步再问(self, tmp_path):
        ask, calls = self._client("乱写")
        assert not PM.classify(lambda: (ME, PEERS), ask, tmp_path / "c.json", report="r").ok
        assert not PM.classify(lambda: (ME, PEERS), ask, tmp_path / "c.json", report="r").ok and len(calls) == 2

    def test_旧存档_没有模型也没有存档_返回空(self, tmp_path):
        assert PM.classify(lambda: (ME, PEERS), None, tmp_path / "c.json", report="r") is None

    def test_存档写坏_当没有(self, tmp_path):
        (tmp_path / "c.json").write_text("{坏", encoding="utf-8")
        assert PM.classify(lambda: (ME, PEERS), None, tmp_path / "c.json", report="r") is None

# ── 接线 ──
from types import SimpleNamespace

from ir_agent import comparables, full, relval
from ir_agent.sources import em_mainop


def _r(tmp_path, ask=None):
    r = SimpleNamespace(store=SimpleNamespace(root=tmp_path), annual_url="年报1", period="2025FY", peer_file=tmp_path / "out" / PM.FILE)
    if ask:
        r.ask_peers = ask
    return r


def _select(r, monkeypatch, biz=None):
    sized = [x.sized for x in ALL]
    monkeypatch.setattr(comparables, "fetch_caps", lambda codes, session=None: (sized, []))
    monkeypatch.setattr(em_mainop, "products", lambda codes, year: {x.sized.code: x.business for x in ALL} if biz is None else biz)
    peers = SimpleNamespace(target="600183", target_name="生益科技", codes=[x.sized.code for x in PEERS], members=PEERS)
    return comparables.select(peers, match=lambda s: full._match_peers("600183", r, lambda: full._cn_candidates(peers, r, s)))


def test_第一步归类_后面各步没有模型也得到同一份名单(tmp_path, monkeypatch):
    a = _select(_r(tmp_path, lambda p: RAW), monkeypatch)
    r = _r(tmp_path)
    b = _select(r, monkeypatch)
    assert a.codes == b.codes and "002636" in a.codes and "002384" not in a.codes and r.peer_match.ok
    s = a.summary()
    assert PM.RULE_NOTE in s and "同业务：收入几乎都是覆铜板" in s
    assert "金安国纪（同业务）" in a.for_prompt() and not any(ch.isdigit() for ch in a.for_prompt())
    assert {"code": "002636", "name": "金安国纪", "relation": "同业务", "why": "收入几乎都是覆铜板"} in a.rows()


def test_没归过类的旧存档_名单与说明和以前一样(tmp_path, monkeypatch):
    sel = _select(_r(tmp_path), monkeypatch)
    assert sel.chosen == comparables.nearest([x.sized for x in ALL], "600183")[0] and sel.how == {}
    assert "自 8 家同业中按市值就近选取" in sel.summary() and PM.RULE_NOTE not in sel.summary()


def test_归类失败_照旧并写明(tmp_path, monkeypatch):
    def boom(p):
        raise RuntimeError("额度")
    sel = _select(_r(tmp_path, boom), monkeypatch)
    assert sel.codes == [s.code for s in comparables.nearest([x.sized for x in ALL], "600183")[0]] and PM.FAILED in sel.summary()


def test_人改过的归类照用(tmp_path, monkeypatch):
    import json
    _select(_r(tmp_path, lambda p: RAW), monkeypatch)
    f = tmp_path / "out" / PM.FILE
    d = json.loads(f.read_text(encoding="utf-8"))
    next(x for x in d["rows"] if x["code"] == "002463")["class"] = "同业务"
    f.write_text(json.dumps(d), encoding="utf-8")
    assert "002463" in _select(_r(tmp_path), monkeypatch).codes


def test_东财主营构成_一次多家_剔除平衡行与小项():
    seen = []

    def row(c, y, t, n, v):
        return {"SECUCODE": c, "REPORT_DATE": f"{y}-12-31 00:00:00", "MAINOP_TYPE": t, "ITEM_NAME": n, "MBI_RATIO": v}

    def get(params):
        seen.append(params)
        return {"success": True, "result": {"data": [
            row("600183.SH", 2025, "2", "覆铜板业务", .661), row("600183.SH", 2025, "2", "分部间抵销", -.03),
            row("600183.SH", 2025, "2", "其他(补充)", .05), row("600183.SH", 2025, "2", "其他业务", .03), row("600183.SH", 2025, "2", "其他系列酒", .13), row("600183.SH", 2024, "2", "旧的", .9),
            row("002636.SZ", 2024, "1", "电子", .97), row("002636.SZ", 2024, "1", "杂项", .001)]}}
    got = em_mainop.products(["600183", "002636", "603186"], 2025, get)
    assert got == {"600183": "覆铜板业务 66%、其他系列酒 13%", "002636": "电子 97%"} and len(seen) == 1 and '"603186.SH"' in seen[0]["filter"]


def _obs(code, path=("电子", "元件", "印制电路板"), growth=0.1):
    return relval.PeerObs(code=code, name=code, market_cap=D(100), net_profit=D(10), np_basis="TTM", equity_parent=D(50),
                          total_equity=D(50), debt=D(0), cash=D(0), ebitda=D(20), roe=D("0.2"), growth=D(str(growth)),
                          growth_basis="3y", path=path, roe3y=D("0.2"))


def test_相对估值用同一份归类_上下游不进_不够四家才补():
    t = _obs("600183")
    ps = [_obs(f"60000{i}", growth=0.1 + i / 100) for i in range(1, 9)]
    rel = {"600001": "上下游", "600005": "同业务", "600006": "同业务", "600007": "部分重叠", "600008": "同业务"}
    got, rows, note = relval.select_by_drivers("pe", ps, t, rel=rel)
    assert [p.code for p in got][:3] == ["600005", "600006", "600008"] and {p.code for p in got} == {"600005", "600006", "600007", "600008"}
    assert "最远用到部分重叠" in note and relval.near_count("pe", ps, t, rel) == 4
    got, _, note = relval.select_by_drivers("pe", ps, t, rel={"600001": "上下游", "600005": "同业务"})
    assert got[0].code == "600005" and "600001" not in {p.code for p in got} and "同行业补足" in note
    assert relval.select_by_drivers("pe", ps, t)[0][0].code == "600001"         # 没归过类：照旧


def test_状态文件给网站的字段(tmp_path):
    import json
    from datetime import date
    r = SimpleNamespace(period="2025FY", comps_pick=[{"code": "A", "name": "甲", "relation": "同业务", "why": "x"}])
    full._save_state(tmp_path, "600183", r, date(2026, 10, 1), {}, {})
    f = tmp_path / full.STATE
    assert json.loads(f.read_text(encoding="utf-8"))["comps_pick"][0]["relation"] == "同业务"
    r.comps_pick = []
    full._save_state(tmp_path, "600183", r, date(2026, 10, 1), {}, {})
    assert "comps_pick" not in json.loads(f.read_text(encoding="utf-8"))
