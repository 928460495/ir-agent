"""折现率输入的注入与告警（spec 2026-12-22-discount-rate-inputs）：估值用的利率 = 账本里那条；用了常量，终端、
研报、签名前清单都标 ⚠；A 股 ERP 碰到上下限用 ℹ。"""
from __future__ import annotations

import re
from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace

import pytest

import test_final_review as F
from ir_agent import dcf, full, research
from ir_agent import rate_inputs as RI
from ir_agent.ledger import Fact, FactLedger, Method

AS = date(2026, 12, 21)


def it(name="无风险利率", value=0.0498, status="live", why="", source="FRED DGS10"):
    return dict(name=name, value=value, date="2026-12-18", source=source, status=status, why=why)


CONST = it(value=0.0425, status="constant", why="FRED：没取到；财政部：没取到", source="写死的常量")
ERP = it("股权风险溢价", 0.04, "clamped", "推算为 2.50%，低于下限 4%，按下限取", "上证综指滚动市盈率 25.00 倍")
GEO = it("地区风险溢价", 0.0397, "degraded", why="分地域收入取不到")
SAY = "折现率用了常量：无风险利率 4.25%（FRED：没取到；财政部：没取到），不是分析时点的市场值，估值不能直接采用"


def _ledger(key="rate.ust_10y", *rows):
    led = FactLedger()
    for period, seen, v in rows:
        led.put(Fact(key=key, value=D(v), unit="ratio", period=period, as_of=date.fromisoformat(seen), source_id="t",
                     method=Method.REPORTED))
    return led


def test_文字():
    assert RI.alerts([it(), ERP, it(status="backup")]) == []
    assert RI.alerts([CONST]) == [SAY]
    g, = RI.alerts([GEO])
    assert g.startswith("折现率退回默认口径：") and "纯美国 ERP 3.97%" in g and "分地域收入取不到" in g
    assert RI.infos([it(), CONST, ERP]) == ["折现率说明：股权风险溢价 4.00%（上证综指滚动市盈率 25.00 倍）：推算为 2.50%，低于下限 4%，按下限取"]


def test_地区溢价用了备用或有保留时说明_没有就不说():
    g = it("地区加权后的风险溢价", 0.0487, "backup", "SEC 年报里没有地区拆分", "FMP FY2025")
    assert RI.infos([g]) == ["折现率说明：地区加权后的风险溢价 4.87%（FMP FY2025）：SEC 年报里没有地区拆分"]
    assert RI.infos([dict(g, status="live", why="")]) == []


def test_国别溢价表里没有的国家标警告():
    g = dict(it("地区加权后的风险溢价", 0.045), warn="国别溢价表里没有 RUSSIA，按非美国加权")
    assert RI.alerts([g]) == ["折现率口径提醒：国别溢价表里没有 RUSSIA，按非美国加权"] and RI.infos([g]) == []


def test_横幅_告警在前_没有就是空串():
    b = RI.banner(RI.alerts([CONST]), RI.infos([ERP]))
    assert b.index("⚠") < b.index("ℹ") and SAY in b and b.endswith("\n\n")
    assert RI.banner([], []) == ""


def test_提示词那句不带阿拉伯数字():
    p = RI.prompt_line([CONST])
    assert not re.search(r"\d", p) and "无风险利率" in p and "不能直接采用" in p
    g = RI.prompt_line([GEO])
    assert not re.search(r"\d", g) and "国别风险未计入" in g and "不能直接采用" not in g      # 其余输入都是真值，不能说整份估值不可用
    both = RI.prompt_line([CONST, GEO])
    assert "不能直接采用" in both and "国别风险未计入" in both
    assert RI.prompt_line([it(), ERP]) == ""


def test_与账本不一致():
    assert RI.mismatch([it(value=0.0425)], 0.0499).startswith("折现率与账本不一致：")
    assert RI.mismatch([it(value=0.0498)], 0.0499) == "" == RI.mismatch([it()], None) == RI.mismatch([], 0.05)


@pytest.mark.parametrize("line,mark", [(SAY, "⚠"), ("折现率退回默认口径：x", "⚠"), ("折现率与账本不一致：x", "⚠"), ("折现率说明：x", "ℹ")])
def test_终端标记(line, mark):
    m = research._mark(line)
    assert mark in m and "未生成" not in m


def test_账本取时点可见的最新一条_过旧不用():
    led = _ledger("rate.ust_10y", ("2026-12-17", "2026-12-18", "0.0499"), ("2026-12-18", "2026-12-22", "0.0498"))
    assert dcf.ledger_rate(led, "rate.ust_10y", AS, "FRED") == dict(value=0.0499, date="2026-12-17", source="FRED")
    assert dcf.ledger_rate(led, "rate.ust_10y", date(2027, 2, 1), "FRED") is None
    assert dcf.ledger_rate(FactLedger(), "rate.ust_10y", AS, "FRED") is None and dcf.ledger_rate(None, "x", AS, "") is None


def _cn(monkeypatch, ledger):
    from ir_agent import dcf_data
    seen = {}

    class C:
        @staticmethod
        def calibrate(code, years, **kw):
            seen.update(kw)
            return {}
    monkeypatch.setattr(dcf_data, "to_frames", lambda *a: {})
    monkeypatch.setattr(dcf_data, "coverage", lambda s: {})
    dcf._calibrate(SimpleNamespace(validate_code=lambda c: c, DataError=ValueError), C, "600519", AS, ledger, 5)
    return seen


def test_A股校准拿到账本利率_没有就让引擎自己取(monkeypatch):
    k = _cn(monkeypatch, _ledger("rate.cgb_10y", ("2026-12-21", "2026-12-21", "0.01515")))
    assert k["rf"]["value"] == 0.01515 and k["rf"]["date"] == "2026-12-21"
    assert "rf" not in _cn(monkeypatch, FactLedger())


# ── 三处 ──
def _assume_md(monkeypatch, tmp_path, items):
    _, notes, _ = F._full(monkeypatch, tmp_path, meta={"rate_inputs": items})
    return (tmp_path / "assumptions.md").read_text(encoding="utf-8"), notes


def test_签名前清单最上面与assume清单(monkeypatch, tmp_path):
    md, notes = _assume_md(monkeypatch, tmp_path, [CONST, ERP])
    assert md.startswith("> ⚠ **" + SAY) and SAY in notes
    assert any(n.startswith("折现率说明：股权风险溢价 4.00%") for n in notes) and "ℹ" in md[:600]


def test_取到真值时清单没有告警(monkeypatch, tmp_path):
    md, notes = _assume_md(monkeypatch, tmp_path, [it()])
    assert "折现率" not in md[:300] and not any(n.startswith("折现率") for n in notes)


def test_旧校准没有记录不崩(monkeypatch, tmp_path):
    from ir_agent.dcf import rate_alerts
    assert rate_alerts({"meta": {}}, None, AS, True) == ([], []) == rate_alerts({}, None, AS, False)
    assert dcf.DcfResult.__dataclass_fields__["rate_alerts"].default_factory() == []


def test_研报开头_value清单_撰写提示都带(monkeypatch, tmp_path):
    import test_assume_stage as A
    seen = {}
    al, info = RI.alerts([CONST]), RI.infos([ERP])
    md = A._value_with_debate(tmp_path, monkeypatch, debate_md="# 成稿辩论", dnote="", seen=seen,
                              extra=dict(rate_alerts=al, rate_infos=info, rate_prompt=RI.prompt_line([CONST]), warnings=al + ["另一条"]))
    head = md.split("## 投资要点")[0]
    assert head.startswith("> ⚠ **" + SAY) and "ℹ" in head and "4.00%" in head
    assert SAY in seen["skipped"] and info[0] in seen["skipped"] and "估值健全性：另一条" in seen["skipped"]
    assert "估值健全性：" + SAY not in seen["skipped"]
    assert "固定常量" in seen["caveat"]


def test_run把告警交出来(monkeypatch):
    al, info = dcf.rate_alerts({"meta": {"rate_inputs": [it(value=0.0425), ERP]}},
                               _ledger("rate.ust_10y", ("2026-12-17", "2026-12-18", "0.0499")), AS, True)
    assert len(al) == 1 and al[0].startswith("折现率与账本不一致：") and "4.25%" in al[0] and "4.99%" in al[0]
    assert len(info) == 1


# ── 代码审查 2026-12-22 的修复 ──
def test_判断项有争议停下时_清单与争议记录顶部都有告警(monkeypatch, tmp_path):
    """这条路不产出 assumptions.md，人改底稿后直接签名：不在这里说，签名前就看不到。"""
    fin = F.Fin({F.IND: "致命"}, sentences={F.IND: (5,)})
    _, notes, err = F._full(monkeypatch, tmp_path, fin, "opus", F.T._Filler(F.T._draft(), f"改 S5: {F.NEW5}"), F._stuck(),
                            meta={"rate_inputs": [CONST]})
    assert "争议记录" in err and not (tmp_path / "assumptions.md").exists() and SAY in notes
    for f in ("争议记录_DCF判断项.md", full.ASSUMPTIONS_ROUNDS_MD):
        assert (tmp_path / f).read_text(encoding="utf-8").startswith("> ⚠ **" + SAY), f


def test_账本利率过旧被弃用时_仍与正文引用的那条比对():
    led = _ledger("rate.ust_10y", ("2026-12-04", "2026-12-07", "0.0430"))
    assert dcf.ledger_rate(led, "rate.ust_10y", AS, "") is None                     # 过旧：不注入
    al, _ = dcf.rate_alerts({"meta": {"rate_inputs": [it(value=0.0498, status="backup")]}}, led, AS, True)
    assert len(al) == 1 and "4.98%" in al[0] and "4.30%" in al[0]


def test_有横幅时核验人签名行照样写上(monkeypatch, tmp_path):
    import json
    _assume_md(monkeypatch, tmp_path, [ERP])
    (tmp_path / full.STATE).write_text(json.dumps({"verified_by": "甲", "reviewed_by": "乙"}), encoding="utf-8")
    p = tmp_path / "assumptions.md"
    full._sign_header(p, tmp_path); full._sign_header(p, tmp_path)
    t = p.read_text(encoding="utf-8")
    assert t.count("资料来源经 甲 核验") == 1 and "简报结论经 乙 审阅" in t and "折现率说明" in t


def test_阶段三的旧横幅不进研报材料包(tmp_path):
    from ir_agent import materials
    (tmp_path / "assumptions.md").write_text(
        "> 资料来源经 甲 核验\n\n" + RI.banner(RI.alerts([CONST]), RI.infos([ERP])) + "DCF 判断项正文", encoding="utf-8")
    pack, _ = materials.build_pack(tmp_path, FactLedger(), AS, stage="report")
    assert "DCF 判断项正文" in pack and "折现率用了常量" not in pack and "折现率说明" not in pack


def test_给撰写者的估值摘要不带告警数字():
    r = dcf.DcfResult.__new__(dcf.DcfResult)
    al = RI.alerts([CONST])
    assert dcf.prompt_warnings(al + ["终值占比偏高"], al) == ["终值占比偏高"]


def test_回看时只有国别溢价表是最新版_地区收入已按时点取():
    from ir_agent.dcf import _asof_note
    n, = _asof_note(date(2026, 1, 5), {"asof": "2026-01-05", "rate_inputs": [it("股权风险溢价", 0.04, source="Damodaran")]})
    assert "国别风险溢价表" in n and "分地域收入" not in n


def test_没取到地区溢价时不断言公司有海外收入():
    assert "若有海外收入" in RI.alerts([GEO])[0] and "若公司有海外收入" in RI.prompt_line([GEO])
