"""签字前逐条落实审核意见（第二批第 7 项）：改掉，或写明理由判定意见不成立。不调模型、不联网。"""
from __future__ import annotations

import datetime
import json
import re
from types import SimpleNamespace

import pytest

from ir_agent import assume, escalation as E, full, rulings as R
from ir_agent.methodology_review import Verdict
from tests.test_qual_stage import FINAL, _Reached, _call, _disputed_view

DAY = datetime.date(2026, 10, 17)
MOD = "战略分析"


def _read(out):
    return json.loads((out / R.FILE).read_text(encoding="utf-8"))


def _rule(out, i=0, **kw):
    d = _read(out)
    d["items"][i].update(kw)
    (out / R.FILE).write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")


def _view():
    v = _disputed_view()
    v.disputes[0].finding, v.disputes[0].nature, v.disputes[0].suggest = "原文是「开工率 82%」，不是停摆", "事实", "改成 82%"
    return v


def _brief(tmp_path):
    return full.run_brief("600176", None, DAY, tmp_path, "xhl")


@pytest.fixture
def out(tmp_path, monkeypatch):
    _call(tmp_path, _view)
    monkeypatch.setattr(full, "_sign_sources", lambda *a, **k: (_ for _ in ()).throw(_Reached()))
    return tmp_path


def _drop_mark(out, text=None):
    p = out / "strategy.md"
    s = E.MARKER_RE.sub("", p.read_text(encoding="utf-8"))
    p.write_text(text or s, encoding="utf-8")


class TestQualGate:
    def test_停下时写出待裁决文件(self, out):
        x = _read(out)["items"][0]
        assert (x["module"], x["anchor"], x["item"], x["nature"]) == (MOD, "买方议价", "[五力] 买方议价", "事实")
        assert "82%" in x["finding"] and x["sentences"] == ["乙结论存疑。"] and x["decision"] == x["reason"] == ""
        assert x["can_overrule"] is True

    def test_没处理_拒签_给出意见原句和两条出路(self, out):
        with pytest.raises(SystemExit) as e:
            _brief(out)
        msg = str(e.value)
        for s in ("仍有待人工裁决的条目，处理后再签名：", "原文是「开工率 82%」", "乙结论存疑", "strategy.md", R.FILE, R.OVERRULE, "重跑 --analyse"):
            assert s in msg

    def test_删了标记却没改也没写理由_拒签(self, out):
        _drop_mark(out)
        with pytest.raises(SystemExit, match="原句还在"):
            _brief(out)

    def test_改掉并删标记_放行并记录(self, out):
        _drop_mark(out, "甲结论成立。乙结论已改。丙结论成立。")
        with pytest.raises(_Reached):
            _brief(out)
        x = _read(out)["items"][0]
        assert (x["outcome"], x["by"]) == ("已改", "xhl") and x["at"]

    def test_写明理由判定不成立_代码自己删标记_放行并记录(self, out):
        _rule(out, decision=R.OVERRULE, reason="审核者引的是去年口径，今年年报第 12 页写的就是停摆")
        with pytest.raises(_Reached):
            _brief(out)
        assert (out / "strategy.md").read_text(encoding="utf-8") == FINAL
        x = _read(out)["items"][0]
        assert (x["outcome"], x["by"]) == (R.OVERRULE, "xhl")
        assert any("去年口径" in s and "xhl" in s for s in R.lines(out))

    def test_只写不成立没写理由_拒签(self, out):
        _rule(out, decision=R.OVERRULE, reason="  ")
        with pytest.raises(SystemExit, match="没写理由"):
            _brief(out)

    def test_重跑analyse读回_写了理由的不再算争议(self, out):
        _rule(out, decision=R.OVERRULE, reason="口径不同，见年报第 12 页")
        _, st, calls = _call(out, _view)
        assert calls == [] and st["state"] == full.HUMAN_SIGNED

    def test_重跑analyse读回_删了标记没落实的仍列出(self, out):
        _drop_mark(out)
        _, st, _ = _call(out, _view)
        assert st["state"] == full.DISPUTED and "原句还在" in "".join(st["dispute_lines"])

    def test_旧档案没有裁决文件_照旧放行(self, out):
        (out / R.FILE).unlink()
        _drop_mark(out)
        with pytest.raises(_Reached):
            _brief(out)

    def test_裁决文件写坏_说清楚(self, out):
        (out / R.FILE).write_text("{坏", encoding="utf-8")
        with pytest.raises(SystemExit, match="读不回"):
            _brief(out)

    def test_重新生成模块_旧裁决作废_别的模块不动(self, out):
        R.record(out, "产业链", [E.Dispute("环节", "上游", (1,), anchor="上游")], "丁。")
        (out / "strategy.md").unlink()
        _call(out, _view)
        assert [x["module"] for x in _read(out)["items"]] == ["产业链", MOD]


class TestUnreadGate:
    BAD = "行业周期: 高位震荡 | 同步 | 依据"

    def _setup(self, out, text, rules=2):
        (out / "macro_view.md").write_text(text, encoding="utf-8")
        (out / "macro_view_loop.json").write_text(json.dumps({"rules": rules, "rounds": []}), encoding="utf-8")

    def test_人改完仍读不进_停下点名那一行(self, tmp_path, monkeypatch):
        monkeypatch.setattr(full, "_sign_sources", lambda *a, **k: pytest.fail("不得签名"))
        self._setup(tmp_path, "正文。\n" + self.BAD)
        with pytest.raises(SystemExit) as e:
            _brief(tmp_path)
        for s in ("macro_view.md", "第 2 行", "高位震荡", "复苏|扩张|放缓|收缩"):
            assert s in str(e.value)

    @pytest.mark.parametrize("text,rules", [("行业周期: 扩张 | 同步 | 依据", 2), (BAD, None)])
    def test_改好了或旧档案_放行(self, tmp_path, monkeypatch, text, rules):
        monkeypatch.setattr(full, "_sign_sources", lambda *a, **k: (_ for _ in ()).throw(_Reached()))
        self._setup(tmp_path, text, rules)
        with pytest.raises(_Reached):
            _brief(tmp_path)

    def test_公告是否在清单里_签字时没有语料库_不查(self, tmp_path, monkeypatch):
        monkeypatch.setattr(full, "_sign_sources", lambda *a, **k: (_ for _ in ()).throw(_Reached()))
        (tmp_path / "strategy.md").write_text("公告: 回购计划 | 采用 | 减少股本", encoding="utf-8")
        (tmp_path / "strategy_loop.json").write_text('{"rules": 2}', encoding="utf-8")
        with pytest.raises(_Reached):
            _brief(tmp_path)

    def test_读不进的行不能靠写理由放行(self, tmp_path):
        d = E.Dispute("代码", "S1 没读进来", (1,), anchor="S1没读进来", finding="第 1 行没读进来", unread=True)
        R.record(tmp_path, MOD, [d], self.BAD)
        _rule(tmp_path, decision=R.OVERRULE, reason="我认为没问题")
        got = R.open_items(tmp_path, MOD, lambda x: R.text_changed(x, self.BAD))
        assert len(got) == 1 and "不能靠写理由放行" in got[0]["why_open"]


class TestFactors:
    MARK = "【待人工裁决：争议记录_因子联网结论.md#份额】"

    def _setup(self, out):
        (out / full.FACTORS_JSON).write_text(json.dumps({"factors": {"f": {"note": "", "conclusions": [
            {"claim": "份额 30%" + self.MARK}]}}}, ensure_ascii=False), encoding="utf-8")
        R.record(out, "因子联网结论", [E.Dispute("结论", "份额", (), anchor="份额", finding="原文写 20%")], texts={"份额": ["份额 30%"]})

    def test_写明理由_删标记放行(self, tmp_path):
        self._setup(tmp_path)
        assert full._factor_gate(tmp_path)
        _rule(tmp_path, decision=R.OVERRULE, reason="原文 20% 是上一年")
        assert full._factor_gate(tmp_path) == "" and "待人工裁决" not in (tmp_path / full.FACTORS_JSON).read_text(encoding="utf-8")

    def test_只删标记_仍拒签(self, tmp_path):
        self._setup(tmp_path)
        p = tmp_path / full.FACTORS_JSON
        p.write_text(p.read_text(encoding="utf-8").replace(self.MARK, ""), encoding="utf-8")
        assert "原句还在" in full._factor_gate(tmp_path)
        p.write_text(p.read_text(encoding="utf-8").replace("30%", "20%"), encoding="utf-8")
        assert full._factor_gate(tmp_path) == ""


class TestAssumptions:
    ROW = "假设: 提价 | 第1年 | 1 | 3 | 5 | 理由 | 依据"

    def _json(self, base="3"):
        from tests.test_assume_review import MODEL, _draft
        a = assume.parse(_draft().replace("| 1 | 3.5 | 5.47 |", f"| 1 | {base} | 5 |"), 2, decomps=MODEL)
        a.model = MODEL
        return json.dumps(assume.to_json(a, code="600183", approved_by="", approved_at=""), ensure_ascii=False)

    def _setup(self, out, now):
        (out / full.ASSUMPTIONS_FAILED_JSON).write_text(self._json(), encoding="utf-8")
        (out / full.ASSUMPTIONS_JSON).write_text(self._json(now), encoding="utf-8")
        R.record(out, "DCF判断项", [E.Dispute("取值", "提价", (1,), anchor="提价", finding="原文 5.47 个百分点", nature="事实")], self.ROW)

    def test_原样存成正式稿_没写理由_第四步停下(self, tmp_path):
        self._setup(tmp_path, "3")
        got = full._assume_gate(tmp_path)
        assert "提价" in got and "5.47" in got and full.ASSUMPTIONS_JSON in got

    def test_改了那一格_放行(self, tmp_path):
        self._setup(tmp_path, "4")
        assert full._assume_gate(tmp_path) == ""

    def test_写了理由_放行(self, tmp_path):
        self._setup(tmp_path, "3")
        _rule(tmp_path, decision=R.OVERRULE, reason="5.47 是单季数")
        assert full._assume_gate(tmp_path) == ""

    def test_旧档案_放行(self, tmp_path):
        assert full._assume_gate(tmp_path) == ""


@pytest.mark.parametrize("reason,ok", [(123, True), (["单季数"], True), (None, False), ("  ", False)])
def test_裁决写法不规整_不报程序错误_尾部空格不影响(tmp_path, reason, ok):
    t = TestAssumptions(); t._setup(tmp_path, "3")
    _rule(tmp_path, decision=R.OVERRULE + " ", reason=reason)
    got = full._assume_gate(tmp_path)
    assert (got == "") is ok and "没有写明理由" not in got
    assert len(R.lines(tmp_path)) == int(ok)


class TestGapReasons:
    """「与公司已公布事项的差距没有说明」：理由写在 assumptions.json 的 gap_reasons 里就算处理，不要求再写一次。"""

    def _setup(self, out, reasons, ids=("D1", "D3"), base="3"):
        from ir_agent import disclosed as DI
        t = TestAssumptions()
        rows = [{"id": i, "metric": "营收增速", "period": "2026全年", "low": 0.1, "high": 0.1, "assumed": 0.3, "gap": 0.2,
                 "status": DI.GAP, "need_reason": True, "reason": ""} for i in ids]
        d = json.loads(t._json())
        d["disclosed"] = {"schema": 1, "status": "ok", "items": [], "rows": rows}; d["gap_reasons"] = {}
        (out / full.ASSUMPTIONS_FAILED_JSON).write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        now = {**json.loads(t._json(base)), "disclosed": d["disclosed"], "gap_reasons": reasons}
        (out / full.ASSUMPTIONS_JSON).write_text(json.dumps(now), encoding="utf-8")      # 网站：普通 JSON 写法
        R.record(out, "DCF判断项", [E.Dispute("代码", DI.GAP_ITEM, (), anchor="g", finding="D1（…）…；D3（…）…")], t.ROW)

    def test_都写了理由_放行_裁决文件记为已处理(self, tmp_path):
        self._setup(tmp_path, {"D1": "基数影响", "D3": "剥离未计入"})
        assert full._assume_gate(tmp_path) == ""
        R.stamp(tmp_path, "DCF判断项", "某人")
        x, = json.loads((tmp_path / R.FILE).read_text(encoding="utf-8"))["items"]
        assert x["outcome"] == R.EDITED and x["by"] == "某人"

    @pytest.mark.parametrize("reasons", [{}, {"D1": "基数影响"}, {"D1": "基数影响", "D3": "  "}, None])
    def test_没写全_停下_说清写在哪里写哪几条(self, tmp_path, reasons):
        self._setup(tmp_path, reasons)
        got = full._assume_gate(tmp_path)
        assert "gap_reasons" in got and "D3" in got.split("怎么处理")[1]
        assert ("D1" in got.split("怎么处理")[1]) is not bool(reasons)

    def test_别的意见不因为写了差异理由就算处理(self, tmp_path):
        self._setup(tmp_path, {"D1": "a", "D3": "b"})
        t = TestAssumptions()
        R.record(tmp_path, "DCF判断项", [E.Dispute("取值", "提价", (1,), anchor="提价", finding="原文 5.47")], t.ROW)
        assert "提价" in full._assume_gate(tmp_path)


def test_判断项重做又停下_旧的正式稿改名备份_不能拿来签字(tmp_path):
    t = TestAssumptions()
    (tmp_path / full.ASSUMPTIONS_JSON).write_text(t._json("4"), encoding="utf-8")
    e = SimpleNamespace(rounds=[], last=None, last_draft="", draft_kind="", loop=None, disputed=False, disputes=[], final=None)
    full._stop_for_assume_review(tmp_path, {}, e, code="600183")
    assert not (tmp_path / full.ASSUMPTIONS_JSON).exists()
    assert (tmp_path / "assumptions.prev.json").read_text(encoding="utf-8") == t._json("4")


class TestDrivers:
    """drivers.md：争议稿原样存回要写理由；改了那一行就放行。"""

    def _setup(self, out, now=lambda s: s):
        from ir_agent import methodology as M
        from tests.test_methodology_review import CHANGE
        m = M.parse(CHANGE)
        (out / full.DRIVERS_DISPUTED_MD).write_text(M.to_markdown(m), encoding="utf-8")
        (out / full.DRIVERS_MD).write_text(M.to_markdown(M.parse(now(CHANGE))), encoding="utf-8")
        line = next(x for x in CHANGE.splitlines() if x.startswith("因子: 提价"))
        R.record(out, "驱动因子分解", [E.Dispute("因子", "提价", (1,), anchor="提价", finding="口径不对", nature="看法")], line)

    def test_原样存回_停下(self, tmp_path):
        self._setup(tmp_path)
        assert "提价" in full._drivers_gate(tmp_path)

    def test_只改了别的行_仍停下(self, tmp_path):
        self._setup(tmp_path, lambda s: s.replace("Prismark | Prismark", "Prismark 年报 | Prismark"))
        assert full._drivers_gate(tmp_path)

    def test_改了那一行_放行(self, tmp_path):
        self._setup(tmp_path, lambda s: s.replace("提价对毛利率的累计贡献", "提价对毛利率的当年贡献"))
        assert full._drivers_gate(tmp_path) == ""


def test_裁决进门二待核清单(tmp_path):
    R.record(tmp_path, MOD, [E.Dispute("五力", "甲", (1,), anchor="甲", finding="f")], "乙。")
    _rule(tmp_path, decision=R.OVERRULE, reason="理由一")
    full._write_review(tmp_path, None, None)
    text = (tmp_path / full.REVIEW_MD).read_text(encoding="utf-8")
    assert "理由一" in text and "不成立" in text

class TestIndependentCheck:
    """独立检查补的：对不上号就退回「整份变没变」会漏放；读不进去的判断项不能成死路。"""

    def _set(self, out, sentence, edit=None):
        from tests.test_assume_stage import LABELS, _full_rows
        a = assume.parse(_full_rows() + "\n基期: 甲 | 1 | x", len(LABELS))
        a.labels = LABELS
        d = assume.to_json(a, code="600584", approved_by="", approved_at="")
        (out / full.ASSUMPTIONS_FAILED_JSON).write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        for block, i, k, v in edit or []:
            d[block][i][k] = v
        (out / full.ASSUMPTIONS_JSON).write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        R.record(out, "DCF判断项", [E.Dispute("取值", "x", (1,), anchor="x", finding="f")], sentence)

    @pytest.mark.parametrize("sentence,block,i", [
        ("- **假设**: **销售费用率** | 第1年 | 9% | 8% | 7% | 无数据（估计），参照同业", "opex_rows", 0),
        ("假设: 稳态毛利率 | 稳态 | 14% | 15% | 16% | 无数据（估计），参照同业", "steady_rows", 0),
        ("假设: 营收增速 | 第1年 | -2% | 3% | 8% | 无数据（估计），参照行业", "rows", 0)])
    def test_每类行都对得上_改别的行不算_改这一行才算(self, tmp_path, sentence, block, i):
        other = "steady_rows" if block != "steady_rows" else "opex_rows"
        self._set(tmp_path, sentence, [(other, 1, "note", "改了别处")])
        assert full._assume_gate(tmp_path)
        self._set(tmp_path, sentence, [(block, i, "note", "改了这一行")])
        assert full._assume_gate(tmp_path) == ""

    def test_判断项读不进去的行_可以补进去_也可以写理由不要它(self, tmp_path):
        self._set(tmp_path, "假设: 新业务 | 第1年 | 1% | 2% | 3% | x")
        d = E.Dispute("代码", "S1 没读进来", (1,), anchor="S1没读进来", finding="第 1 行没读进来", unread=True)
        R.record(tmp_path, "DCF判断项", [d], "假设: 新业务 | 第1年 | 1% | 2% | 3% | x", unread_ok=True)
        msg = full._assume_gate(tmp_path)
        assert "补进 assumptions.json" in msg and "不需要" in msg
        _rule(tmp_path, decision=R.OVERRULE, reason="这项不单列")
        assert full._assume_gate(tmp_path) == ""

    def test_停下时判断项的读不进去条目_允许写理由(self, tmp_path):
        class Stop(Exception):
            disputes = [E.Dispute("代码", "S1 没读进来", (1,), anchor="a", unread=True)]
        full._record_assume_rulings(tmp_path, Stop(), "假设: 坏行")
        assert _read(tmp_path)["items"][0]["can_overrule"] is True

    def test_终审没落实的句号按终审时的稿取原句(self, tmp_path):
        from types import SimpleNamespace as NS

        from ir_agent import final_review as FR
        rec = FR.Record(FR.ASSUME, "m")
        rec.verdicts, rec.unresolved, rec.draft = [Verdict("取值", "乙", "致命", "错", sentences=(2,))], [0], "甲。乙。"
        e = Exception()
        e.final, e.loop = rec, NS(draft="甲。新增。乙。")
        full._record_assume_rulings(tmp_path, e, "甲。新增。乙。")
        assert _read(tmp_path)["items"][0]["sentences"] == ["乙。"]

    def test_公告不在清单里_沿用时也不当作读不进去(self, tmp_path):
        (tmp_path / "strategy_loop.json").write_text('{"rules": 2}', encoding="utf-8")
        got = full._unread_lines(tmp_path, "strategy", "公告: 甲 | 采用 | 乙",
                                 lambda line: ["公告「甲」不在须回应的清单里，没读进来"])
        assert got == []

    def test_清单渲染_不印成未生成(self):
        from ir_agent.research import _mark
        for s in ("审核裁决：[五力] 甲（战略分析）：已改", "单位提示：「甲」不起作用"):
            assert "未生成" not in _mark(s)

class TestSameAnchor:
    """锚点只含条目名、不含类别：同一条目的两条意见会共用一个标记。"""

    def _two(self, out):
        ds = [E.Dispute("取值", "提价", (1,), anchor="提价", finding="甲"), E.Dispute("依据", "提价", (1,), anchor="提价", finding="乙")]
        (out / "strategy.md").write_text(E.mark("原句。", ds, MOD), encoding="utf-8")
        R.record(out, MOD, ds, "原句。")

    def test_每条有自己的id(self, tmp_path):
        self._two(tmp_path)
        assert [x["id"] for x in _read(tmp_path)["items"]] == ["战略分析-1", "战略分析-2"]

    def test_只写了一条理由_标记留着_另一条仍拦(self, tmp_path):
        self._two(tmp_path)
        _rule(tmp_path, 0, decision=R.OVERRULE, reason="理由")
        got = full._gate1_open(tmp_path)
        assert "[依据] 提价" in got and "[取值] 提价" not in got
        assert "待人工裁决" in (tmp_path / "strategy.md").read_text(encoding="utf-8")
        _rule(tmp_path, 1, decision=R.OVERRULE, reason="理由")
        assert full._gate1_open(tmp_path) == "" and (tmp_path / "strategy.md").read_text(encoding="utf-8") == "原句。"
