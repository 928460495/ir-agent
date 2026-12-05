"""东财「主营构成」（RPT_F10_FN_MAINOP）：只取年报期、剔除「补充」行、维度映射（spec 2026-12-05 6.1 来源一）。"""
import json
from decimal import Decimal
from pathlib import Path

from ir_agent.sources import em_mainop
from ir_agent.sources.snapshot import SnapshotStore

FIX = Path(__file__).parent / "fixtures" / "em_mainop_600519.json"


def _rows():
    return json.loads(FIX.read_text(encoding="utf-8"))["result"]["data"]


def test_只取年报期并按维度分组():
    by_axis, _ = em_mainop.parse(_rows(), 2025)
    assert set(by_axis) == {"industry", "product", "geo"}
    assert [r.name for r in by_axis["industry"]] == ["酒类"]
    assert [r.name for r in by_axis["product"]] == ["茅台酒", "其他系列酒"]
    assert [r.name for r in by_axis["geo"]] == ["国内", "国外"]


def test_金额与毛利率():
    by_axis, _ = em_mainop.parse(_rows(), 2025)
    wine = by_axis["industry"][0]
    assert wine.rev == Decimal("168774585187.65")
    assert wine.cost == Decimal("14805900139.59")
    assert wine.gm == Decimal("0.912274")
    assert isinstance(wine.rev, Decimal)


def test_补充行剔除并记说明():
    by_axis, notes = em_mainop.parse(_rows(), 2025)
    assert all("补充" not in r.name for rows in by_axis.values() for r in rows)
    assert any("其他(补充)" in n for n in notes)


def test_没有该年报期_返回空():
    by_axis, _ = em_mainop.parse(_rows(), 2023)
    assert by_axis == {}


def test_只有补充行的维度不出现():
    rows = [r for r in _rows() if not (r["MAINOP_TYPE"] == "3" and "补充" not in r["ITEM_NAME"])]
    by_axis, _ = em_mainop.parse(rows, 2025)
    assert "geo" not in by_axis


class _Resp:
    def __init__(self, payload):
        self._p = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._p


def test_fetch_参数与快照(tmp_path, monkeypatch):
    seen = {}
    payload = json.loads(FIX.read_text(encoding="utf-8"))

    def fake_get(url, params=None, headers=None, timeout=None):
        seen.update(url=url, params=params)
        return _Resp(payload)

    monkeypatch.setattr(em_mainop.requests, "get", fake_get)
    store = SnapshotStore(tmp_path)
    rows, sid = em_mainop.fetch("600519", store)
    assert seen["url"] == em_mainop.API
    assert seen["params"]["reportName"] == "RPT_F10_FN_MAINOP"
    assert seen["params"]["filter"] == '(SECUCODE="600519.SH")'
    assert len(rows) == len(payload["result"]["data"])
    assert store.load(sid).payload == payload
    em_mainop.fetch("002920", store)
    assert seen["params"]["filter"] == '(SECUCODE="002920.SZ")'


def test_补充剂不是东财平衡行():
    # 终审：只剔除「其他(补充)」这类括号形式，正常分部名里的「补充」二字不剔
    rows = _rows()
    extra = dict(next(r for r in rows if r["MAINOP_TYPE"] == "2" and r["ITEM_NAME"] == "茅台酒"))
    extra["ITEM_NAME"] = "膳食营养补充剂"
    by_axis, notes = em_mainop.parse(rows + [extra], 2025)
    assert "膳食营养补充剂" in [r.name for r in by_axis["product"]]
    assert not any("补充剂" in n for n in notes)
    assert any("其他(补充)" in n for n in notes)
