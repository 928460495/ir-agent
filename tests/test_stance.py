# -*- coding: utf-8 -*-
"""多空辩论 —— 两个子 agent 采集对立证据，裁决出带数值区间的平衡点。

**为什么不复用 debate.py。** 那边批判的是**已成稿的正文**（逻辑错误/无据断言/
反面证据被忽略），抓不住「这批证据被单向挑选过」。多空双方各自采证，才可能
暴露证据选择本身的偏向。debate.py 仍服务第二阶段的成稿辩论，不动。
"""
from datetime import date
from decimal import Decimal as D

import pytest

from ir_agent.stance import (
    Balance,
    Evidence,
    StanceFailed,
    StanceResult,
    parse_balance,
    parse_evidence,
)


class TestParseEvidence:
    def test_管道分隔四字段(self):
        raw = "多方｜覆铜板销量｜AI 服务器需求放量支撑出货｜[[revenue.yoy@2025FY]]"
        evs = parse_evidence(raw)
        assert len(evs) == 1
        e = evs[0]
        assert e.side == "多方" and e.subject == "覆铜板销量"
        assert "AI 服务器" in e.claim
        assert e.bases and e.bases[0].ref == "[[revenue.yoy@2025FY]]"

    def test_两侧混在一起也能分开(self):
        raw = ("多方｜销量｜需求放量｜[[revenue.yoy@2025FY]]\n"
               "空方｜销量｜周期下行｜[[industry.revenue_yoy@2025FY]]")
        evs = parse_evidence(raw)
        assert [e.side for e in evs] == ["多方", "空方"]

    def test_侧别写错直接报错(self):
        """只有「多方」「空方」两个合法值 —— 认不出来的侧别不能静默丢掉。"""
        with pytest.raises(StanceFailed, match="侧别"):
            parse_evidence("中立｜销量｜看法｜[[revenue.yoy@2025FY]]")

    def test_写不成依据的证据保留并标注而不是整场作废(self):
        """**替换掉第一版的 `test_缺依据的那条报错并指名`。** spec 定的是「依据
        核验不阻断，核验不过的逐条标注」；第一版的这条测试与之相反，实现照着
        测试走，生益科技试跑时 25 条证据里 1 条依据写法不对，辩论② 整场作废。
        """
        evs = parse_evidence("多方｜销量｜需求放量｜\n"
                             "空方｜销量｜周期下行｜[[revenue.yoy@2025FY]]")
        assert len(evs) == 2
        assert evs[0].bases == [] and "缺少可核验的依据" in evs[0].unverified
        assert evs[1].unverified == ""

    def test_字段数不对报错(self):
        with pytest.raises(StanceFailed, match="四段"):
            parse_evidence("多方｜销量｜需求放量")

    def test_一条都没有报错(self):
        with pytest.raises(StanceFailed, match="一条"):
            parse_evidence("（无可用证据）")


class TestParseBalance:
    def test_带数值的三元组(self):
        b = parse_balance("平衡｜覆铜板销量｜-0.02｜0.08｜0.18｜中性取份额小幅提升")
        assert len(b) == 1
        assert b[0].subject == "覆铜板销量"
        assert (b[0].bear, b[0].mid, b[0].bull) == (D("-0.02"), D("0.08"), D("0.18"))
        assert "份额" in b[0].note

    def test_辩论一的纯文字形态用破折号占位(self):
        """辩论① 在预研之前，还没有因子，只能给文字结论。"""
        b = parse_balance("平衡｜需求侧｜—｜—｜—｜量增价稳")
        assert b[0].bear is None and b[0].mid is None and b[0].bull is None
        assert b[0].note == "量增价稳"

    def test_百分号写法也接受(self):
        b = parse_balance("平衡｜销量｜-2%｜8%｜18%｜理由")
        assert b[0].mid == D("0.08")

    def test_数值写不出来就报错而不是当成文字(self):
        """「约 8%」这种模糊写法不能静默变成 None —— 那会让区间校验失效。"""
        with pytest.raises(StanceFailed, match="约 8%"):
            parse_balance("平衡｜销量｜-2%｜约 8%｜18%｜理由")

    def test_三个值要么全给要么全不给(self):
        with pytest.raises(StanceFailed, match="三档"):
            parse_balance("平衡｜销量｜-2%｜—｜18%｜理由")


class TestStanceResult:
    def _evs(self):
        return parse_evidence(
            "多方｜销量｜需求放量｜[[revenue.yoy@2025FY]]\n"
            "空方｜销量｜周期下行｜[[industry.revenue_yoy@2025FY]]")

    def test_摘要分两侧列出并统计(self):
        r = StanceResult(round_="B", evidence=self._evs(),
                         balances=parse_balance("平衡｜销量｜-2%｜8%｜18%｜理由"))
        s = r.summary()
        assert "多方 1 条" in s and "空方 1 条" in s and "销量" in s

    def test_人工补写要在摘要里留痕(self):
        r = StanceResult(round_="B", evidence=self._evs(), balances=[], manual="xhl")
        assert "人工补写" in r.summary() and "xhl" in r.summary()

    def test_json往返(self):
        r = StanceResult(round_="B", evidence=self._evs(),
                         balances=parse_balance("平衡｜销量｜-2%｜8%｜18%｜理由"))
        back = StanceResult.from_json(r.to_json())
        assert back.round_ == "B"
        assert [e.claim for e in back.evidence] == [e.claim for e in r.evidence]
        assert back.balances[0].mid == D("0.08")


class TestCheckInterval:
    """**这是这套设计里唯一能确定性保证的东西：裁决者不能自己造数。**

    平衡值必须落在两侧划出的区间内 —— 否则「平衡点」就是第三个独立观点，
    对两侧不可问责。
    """

    def test_平衡值在区间内通过(self):
        from ir_agent.stance import check_interval
        assert check_interval(parse_balance("平衡｜销量｜-2%｜8%｜18%｜理由")) == []

    def test_平衡值高于多方被拦(self):
        from ir_agent.stance import check_interval
        probs = check_interval(parse_balance("平衡｜销量｜-2%｜25%｜18%｜理由"))
        assert probs and "销量" in probs[0] and "区间" in probs[0]

    def test_平衡值低于空方被拦(self):
        from ir_agent.stance import check_interval
        probs = check_interval(parse_balance("平衡｜销量｜-2%｜-5%｜18%｜理由"))
        assert probs

    def test_空方值高于多方也通过_方向由审核者判(self):
        """贵州茅台 2026-10-17：「拖累」类因子，裁决者按拖累幅度写，空方（拖累大）
        数值更大 —— 代码默认「越大越利好」，判「两侧倒挂、搞反了」，辩论② 连挂三次
        作废。因子往哪个方向算悲观，代码判断不了（与判断项环节删掉逐因子三档方向
        闸门同理）；只留与方向无关的约束：平衡值落在两侧之间。"""
        from ir_agent.stance import check_interval
        assert check_interval(parse_balance(
            "平衡｜系列酒占比上升对毛利率的拖累｜0.50pp｜0.10pp｜-0.30pp｜理由\n"
            "平衡｜材料成本上升对毛利率的拖累｜2.50pp｜2.00pp｜1.00pp｜理由")) == []

    def test_空方值高于多方时_平衡值越界照样拦(self):
        from ir_agent.stance import check_interval
        probs = check_interval(parse_balance("平衡｜拖累｜2.50pp｜3.00pp｜1.00pp｜理由"))
        assert probs and "之外" in probs[0] and "倒挂" not in probs[0]

    def test_边界值算通过(self):
        """平衡点取在端点上是合法的结论（一侧完全说服了裁决者）。"""
        from ir_agent.stance import check_interval
        assert check_interval(parse_balance("平衡｜销量｜-2%｜18%｜18%｜理由")) == []

    def test_纯文字的平衡点不校验区间(self):
        """辩论① 没有数值，这条检查对它无从适用。"""
        from ir_agent.stance import check_interval
        assert check_interval(parse_balance("平衡｜需求侧｜—｜—｜—｜量增价稳")) == []

    def test_问题列表逐项指名(self):
        from ir_agent.stance import check_interval
        probs = check_interval(parse_balance(
            "平衡｜销量｜-2%｜25%｜18%｜理由\n平衡｜售价｜0%｜5%｜10%｜理由"))
        assert len(probs) == 1 and "销量" in probs[0]


class TestAnnotateNotBlock:
    """**核验但不阻断。** 实测三场辩论被契约杀掉（占位符缺失、裸数字、
    分位数后多写一个单位），每次损失一整场。而「核验 + 标注」是这个项目
    已在用的模式 —— 判断项那边写着「N 行依据未能逐字核验（已标注，未阻断，
    需人工复核）」。它不降低成功率，又保留检出能力。

    不阻断的代价是真实的：若某条证据是编的，人要到门②才看到标注。所以标注
    必须进产物、进摘要，而不是只写日志。
    """

    def _led(self):
        from ir_agent.ledger import Fact, FactLedger, Method
        l = FactLedger()
        l.put(Fact(key="revenue.yoy", value=D("-0.0121"), unit="ratio",
                   currency=None, period="2025FY", as_of=date(2026, 4, 20),
                   source_id="calc_x", method=Method.COMPUTED))
        return l

    def test_账本里有的依据不标注(self):
        from ir_agent.stance import annotate
        evs = parse_evidence("多方｜销量｜需求放量｜[[revenue.yoy@2025FY]]")
        got = annotate(evs, ledger=self._led(), body="", as_of=date(2026, 6, 1))
        assert got[0].unverified == ""

    def test_账本里没有的依据被标注但保留(self):
        from ir_agent.stance import annotate
        evs = parse_evidence("多方｜销量｜需求放量｜[[fabricated.key@2025FY]]")
        got = annotate(evs, ledger=self._led(), body="", as_of=date(2026, 6, 1))
        assert len(got) == 1, "核验不过的证据不能被丢掉"
        assert got[0].unverified and "账本" in got[0].unverified
        assert got[0].claim == "需求放量", "原内容必须原样保留"

    def test_正文引文核验走同一套规范化(self):
        """`basis.norm` 剥引号、折叠破折号 —— 茅台那次 `\"十五五` vs
        `“十五五”` 就是在这里判死的。"""
        from ir_agent.stance import annotate
        evs = parse_evidence("空方｜政策｜十五五提法｜「\"十五五」")
        got = annotate(evs, ledger=self._led(),
                       body="中央提出“十五五”时期的新质生产力方向。",
                       as_of=date(2026, 6, 1))
        assert got[0].unverified == ""

    def test_摘要把标注数报出来(self):
        from ir_agent.stance import annotate
        evs = parse_evidence(
            "多方｜销量｜需求放量｜[[fabricated.key@2025FY]]\n"
            "空方｜销量｜周期下行｜[[revenue.yoy@2025FY]]")
        got = annotate(evs, ledger=self._led(), body="", as_of=date(2026, 6, 1))
        s = StanceResult(round_="B", evidence=got).summary()
        assert "1 条证据代码核验不过" in s and "未阻断" in s


class TestRunStance:
    BULL = "多方｜销量｜需求放量｜[[revenue.yoy@2025FY]]"
    BEAR = "空方｜销量｜周期下行｜[[revenue.yoy@2025FY]]"
    BAL = "平衡｜销量｜-2%｜8%｜18%｜中性取份额小幅提升"
    BAD_BAL = "平衡｜销量｜-2%｜25%｜18%｜越界的平衡值"

    def _client(self, *rs):
        seen = []

        def c(p):
            seen.append(p)
            return rs[min(len(seen) - 1, len(rs) - 1)]
        c.seen = seen
        return c

    def _cat(self):
        from ir_agent.analyst import FactCatalog
        from ir_agent.ledger import Fact, FactLedger, Method
        l = FactLedger()
        l.put(Fact(key="revenue.yoy", value=D("-0.0121"), unit="ratio",
                   currency=None, period="2025FY", as_of=date(2026, 4, 20),
                   source_id="calc_x", method=Method.COMPUTED))
        return FactCatalog.from_ledger(l, "2025FY", as_of=date(2026, 6, 1)), l

    def test_三次调用各司其职(self):
        from ir_agent.stance import run_stance
        cat, led = self._cat()
        c = self._client(self.BULL, self.BEAR, self.BAL)
        r = run_stance(c, round_="B", subjects=["销量"], context="（证据）",
                       catalog=cat, ledger=led, as_of=date(2026, 6, 1))
        assert len(c.seen) == 3, "多方、空方、裁决各一次"
        assert "多方" in c.seen[0] and "空方" in c.seen[1]
        assert len(r.evidence) == 2 and len(r.balances) == 1

    def test_裁决者拿到两侧的材料(self):
        """**裁决者必须看到两侧，否则它不是在裁决。**"""
        from ir_agent.stance import run_stance
        cat, led = self._cat()
        c = self._client(self.BULL, self.BEAR, self.BAL)
        run_stance(c, round_="B", subjects=["销量"], context="（证据）",
                   catalog=cat, ledger=led, as_of=date(2026, 6, 1))
        assert "需求放量" in c.seen[2] and "周期下行" in c.seen[2]

    def test_越界的平衡值被驳回重写(self):
        from ir_agent.stance import run_stance
        cat, led = self._cat()
        c = self._client(self.BULL, self.BEAR, self.BAD_BAL, self.BAL)
        r = run_stance(c, round_="B", subjects=["销量"], context="（证据）",
                       catalog=cat, ledger=led, as_of=date(2026, 6, 1))
        assert len(c.seen) == 4, "裁决被驳回一次后重写"
        assert "区间" in c.seen[3], "驳回信息要说清为什么"
        assert r.balances[0].mid == D("0.08")

    def test_反复越界则抛错并带最后一稿(self):
        from ir_agent.stance import StanceFailed, run_stance
        cat, led = self._cat()
        c = self._client(self.BULL, self.BEAR, self.BAD_BAL)
        with pytest.raises(StanceFailed) as e:
            run_stance(c, round_="B", subjects=["销量"], context="（证据）",
                       catalog=cat, ledger=led, as_of=date(2026, 6, 1),
                       max_attempts=2)
        assert "25" in e.value.raw, "最后一稿要带出来给人工补写做底本"

    def test_核验不过的依据不影响流程(self):
        """annotate 不阻断 —— 这条钉住编排层没有把它变成阻断。"""
        from ir_agent.stance import run_stance
        cat, led = self._cat()
        bad = "多方｜销量｜需求放量｜[[fabricated.key@2025FY]]"
        c = self._client(bad, self.BEAR, self.BAL)
        r = run_stance(c, round_="B", subjects=["销量"], context="（证据）",
                       catalog=cat, ledger=led, as_of=date(2026, 6, 1))
        assert len(r.unverified) == 1 and r.balances


class TestTemplate:
    def test_模板按主题列出待填行(self):
        """人工补写的底本。**代码给模板，而不是让人猜格式** —— 格式猜错
        的失败模式是「填完还是读不回」。"""
        from ir_agent.stance import template_json
        t = template_json("B", ["销量", "售价"])
        assert t["round"] == "B"
        subjects = {x["subject"] for x in t["balances"]}
        assert subjects == {"销量", "售价"}
        assert all(x["mid"] is None for x in t["balances"])
        assert t["manual"] == ""


class TestLoadManual:
    """**取消自动降级之后，人工补写是唯一的兜底。** 不存在「跳过」——
    每份研报的多空输入要么来自模型、要么来自人，不会「没有」。
    """

    def _write(self, tmp_path, d):
        import json
        p = tmp_path / "stance_b.json"
        p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        return p

    def test_读回人填的平衡点并记下署名(self, tmp_path):
        from ir_agent.stance import load_manual, template_json
        t = template_json("B", ["销量"])
        t["balances"][0].update(bear="-0.02", mid="0.08", bull="0.18",
                                note="人工判断")
        p = self._write(tmp_path, t)
        r = load_manual(p, round_="B", by="xhl")
        assert r.manual == "xhl" and r.balances[0].mid == D("0.08")
        assert "人工补写" in r.summary() and "xhl" in r.summary()

    def test_人填的平衡点同样要过区间校验(self):
        """**人也会填错。** 区间校验对人和模型一视同仁 —— 它守的是
        「平衡点对两侧可问责」，与谁填的无关。"""
        from ir_agent.stance import StanceFailed, load_manual, template_json
        import json, pathlib, tempfile
        t = template_json("B", ["销量"])
        t["balances"][0].update(bear="-0.02", mid="0.25", bull="0.18", note="越界")
        d = pathlib.Path(tempfile.mkdtemp())
        (d / "stance_b.json").write_text(json.dumps(t, ensure_ascii=False),
                                         encoding="utf-8")
        with pytest.raises(StanceFailed, match="区间"):
            load_manual(d / "stance_b.json", round_="B", by="xhl")

    def test_模板没填就报错(self, tmp_path):
        """未填的模板读回去会得到一组全 None 的平衡点 —— 那等于没有输入，
        而「没有」这条路已经被取消了。"""
        from ir_agent.stance import StanceFailed, load_manual, template_json
        p = self._write(tmp_path, template_json("B", ["销量"]))
        with pytest.raises(StanceFailed, match="还没填"):
            load_manual(p, round_="B", by="xhl")

    def test_署名缺失就报错(self, tmp_path):
        from ir_agent.stance import StanceFailed, load_manual, template_json
        t = template_json("B", ["销量"])
        t["balances"][0].update(bear="-0.02", mid="0.08", bull="0.18", note="x")
        p = self._write(tmp_path, t)
        with pytest.raises(StanceFailed, match="署名"):
            load_manual(p, round_="B", by="")



# ══ 生益科技 2026-10-13 试跑暴露的问题（第二次调用）══════════════

from ir_agent.sources.external import Corpus, Document, Tier  # noqa: E402


def _doc(title, text, tier=Tier.COMPANY, publisher="生益科技"):
    return Document(doc_id=title[:8], url=f"http://x/{len(title)}.PDF",
                    title=title, publisher=publisher, tier=tier,
                    published=date(2026, 4, 25), retrieved=date(2026, 10, 13),
                    text=text)


class TestRealFailure:
    """**这份夹具就是让辩论② 作废的那一份模型输出**（25 条证据）。"""

    TITLE = "生益科技关于投资建设高性能覆铜板项目的公告"

    def _raw(self):
        import pathlib
        return (pathlib.Path(__file__).parent / "fixtures" /
                "stance_b_failed_raw_600183.md").read_text(encoding="utf-8")

    def test_真实失败稿现在能解析完且一条不丢(self):
        cp = Corpus(as_of=date(2026, 10, 13))
        cp.docs.append(_doc(self.TITLE, "拟投资建设高性能覆铜板项目。"))
        evs = parse_evidence(self._raw(), corpus=cp, dropped=[])
        assert len(evs) == 25, len(evs)

    def test_文档标题式引用认得出来并指向那篇文档(self):
        """那条依据是「发布者《标题》（日期，分级）」—— **正是我们在提示词里
        展示文档的格式**。模型读过那篇文档，只是没给原文。"""
        cp = Corpus(as_of=date(2026, 10, 13))
        doc = _doc(self.TITLE, "拟投资建设高性能覆铜板项目。")
        cp.docs.append(doc)
        evs = parse_evidence(self._raw(), corpus=cp, dropped=[])
        e = next(x for x in evs if not x.bases and x.side == "空方")
        # 改写（spec 5.7 / U12）：转述一篇存在的文档不再因「没给逐字原文」而标注
        assert e.unverified == "" and e.source == doc.cite()

    def test_标题对不上语料库时如实说出处不存在(self):
        # 改写（spec 5.7）：标题对不上语料库 = 「出处不存在：」，不再笼统说缺依据
        evs = parse_evidence(self._raw(), corpus=Corpus(as_of=date(2026, 10, 13)),
                             dropped=[])
        e = next(x for x in evs if not x.bases and x.side == "空方")
        assert "出处不存在：" in e.unverified


class TestDroppedLines:
    def test_格式错误的行在编排里跳过并说出来(self):
        dropped: list[str] = []
        evs = parse_evidence("多方｜销量｜需求放量｜[[revenue.yoy@2025FY]]\n"
                             "多方｜销量｜少一段\n"
                             "中立｜销量｜看法｜[[revenue.yoy@2025FY]]",
                             dropped=dropped)
        assert len(evs) == 1 and len(dropped) == 2
        r = StanceResult(round_="B", evidence=evs, dropped=dropped)
        assert "2 行因格式错误被跳过" in r.summary()
        back = StanceResult.from_json(r.to_json())
        assert back.dropped == dropped

    def test_直接调用时格式错误仍然抛(self):
        """不给 `dropped` 时照旧抛 —— 让格式错误在单元测试里可见。"""
        with pytest.raises(StanceFailed, match="四段"):
            parse_evidence("多方｜销量｜少一段")


class TestAnnotateSurface:
    """**引文对着什么核验。** 第一版对着空串（辩论没有正文），所有引文都被
    判「与凭空捏造无异」。"""

    def _led(self):
        from ir_agent.ledger import FactLedger
        return FactLedger()

    def _evidence(self):
        from ir_agent.attribution import Evidence as Ev
        cp = Corpus(as_of=date(2026, 10, 13))
        cp.docs.append(_doc("覆铜板（CCL）价格上调！PCB概念震荡拉升",
                            "建滔积层板宣布覆铜板价格上调10%。", tier=Tier.MEDIA,
                            publisher="财联社"))
        return Ev(annual="公司2025年营业收入同比增长39.45%。", corpus=cp)

    def test_引文出自语料库算核验通过并记下出处(self):
        from ir_agent.stance import annotate
        evs = parse_evidence("多方｜价格｜涨价｜「建滔积层板宣布覆铜板价格上调10%」")
        got = annotate(evs, ledger=self._led(), as_of=date(2026, 10, 13),
                       evidence=self._evidence())
        assert got[0].unverified == ""
        assert "财联社" in got[0].source, "核验通过也要记下出处，门② 要能点开"

    def test_引文出自年报算核验通过(self):
        from ir_agent.stance import annotate
        evs = parse_evidence("多方｜需求｜放量｜「营业收入同比增长39.45%」")
        got = annotate(evs, ledger=self._led(), as_of=date(2026, 10, 13),
                       evidence=self._evidence())
        assert got[0].unverified == "" and got[0].source == "年报原文"

    def test_引的是本系统结论单独标出而不说捏造(self):
        """试跑辩论① 的 10 条标注里 8 条引的是「周期定位：衰退」这类本系统
        的分析结论。那是循环论证，不是证据 —— 但也不是捏造。"""
        from ir_agent.stance import annotate
        evs = parse_evidence("空方｜需求｜衰退期｜「周期定位：衰退」")
        got = annotate(evs, ledger=self._led(), as_of=date(2026, 10, 13),
                       evidence=self._evidence(),
                       context="【商业周期】周期定位：衰退（匹配 0.83）")
        assert "本系统的分析结论" in got[0].unverified
        assert "循环论证" in got[0].unverified
        assert "捏造" not in got[0].unverified

    def test_哪里都找不到才说找不到(self):
        from ir_agent.stance import annotate
        evs = parse_evidence("空方｜需求｜疲软｜「下游需求全面崩塌」")
        got = annotate(evs, ledger=self._led(), as_of=date(2026, 10, 13),
                       evidence=self._evidence(), context="无关的分析结论")
        assert "都找不到" in got[0].unverified

    def test_解析时已标注的不被覆盖(self):
        from ir_agent.stance import annotate
        evs = parse_evidence("多方｜销量｜放量｜\n空方｜销量｜下行｜[[x.y@2025FY]]")
        got = annotate(evs, ledger=self._led(), as_of=date(2026, 10, 13))
        assert "缺少可核验的依据" in got[0].unverified


class TestStancePromptHasCorpus:
    def _cat(self):
        from ir_agent.analyst import FactCatalog
        from ir_agent.attribution import Evidence as Ev
        from ir_agent.ledger import Fact, FactLedger, Method
        led = FactLedger()
        led.put(Fact(key="revenue.yoy", value=D("0.39"), unit="ratio",
                     currency=None, period="2025FY", as_of=date(2026, 4, 20),
                     source_id="x", method=Method.COMPUTED))
        cat = FactCatalog.from_ledger(led, "2025FY", as_of=date(2026, 10, 13))
        cp = Corpus(as_of=date(2026, 10, 13))
        cp.docs.append(_doc("生益科技关于投资建设高性能覆铜板项目的公告",
                            "公司拟投资 18 亿元建设高性能覆铜板项目。"))
        cat.evidence = Ev(corpus=cp)
        return cat, led, cp

    def test_辩手提示词里有语料库原文(self):
        """spec：「双方拿到同一份证据（事实清单 + 语料库 + 定性结论）」。
        第一版只给了事实与本系统的定性摘要，辩手只能引我们自己的结论。"""
        from ir_agent.stance import run_stance
        cat, led, cp = self._cat()
        seen = []

        def c(p):
            seen.append(p)
            return ["多方｜产能｜扩产｜「公司拟投资 18 亿元建设高性能覆铜板项目」",
                    "空方｜产能｜过剩｜[[revenue.yoy@2025FY]]",
                    "平衡｜产能｜0.02｜0.08｜0.15｜理由"][len(seen) - 1]
        r = run_stance(c, round_="B", subjects=["产能"], context="（定性结论）",
                       catalog=cat, ledger=led, as_of=date(2026, 10, 13), corpus=cp)
        for p in seen[:2]:
            assert "公司拟投资 18 亿元建设高性能覆铜板项目" in p, "辩手没看到原文"
            assert "它们不是证据" in p
        bull = next(e for e in r.evidence if e.side == "多方")
        assert bull.unverified == "" and "投资建设" in bull.source

    def test_一方没有可用证据时失败(self):
        from ir_agent.stance import run_stance
        cat, led, cp = self._cat()
        replies = iter(["多方｜产能｜扩产｜[[revenue.yoy@2025FY]]",
                        "（空方什么也没给）"])
        with pytest.raises(StanceFailed, match="空方一条可用证据都没有"):
            run_stance(lambda p: next(replies), round_="B", subjects=["产能"],
                       context="", catalog=cat, ledger=led,
                       as_of=date(2026, 10, 13), corpus=cp)


def test_pp后缀照数字本身读():
    """贵州茅台 2026-10-17：裁决者把 pp 因子的平衡点正确地写成「0.5pp」，代码只认
    裸数与 %，报「请写成 0.08 或 8%」，连挂三次、辩论② 作废。这句报错也正是生益
    科技把「5.47 个百分点」写成 0.0547 的源头 —— 下游判断项被平衡点牵着走。
    pp 写的就是百分点数字本身：0.5pp 读作 0.5，与判断项 pp 因子的读法一致。"""
    b = parse_balance("平衡｜批价拉动｜0.2pp｜0.5pp｜1 pp｜理由")[0]
    assert (b.bear, b.mid, b.bull) == (D("0.2"), D("0.5"), D("1"))


def test_读不出来的报错不把pp往小数上引():
    with pytest.raises(StanceFailed) as e:
        parse_balance("平衡｜批价拉动｜0.2pp｜约0.5pp｜1pp｜理由")
    msg = str(e.value)
    assert "pp" in msg and "0.5pp" in msg, "报错要给 pp 的正确写法"


class TestStanceNumberRules:
    """Task 15（spec 5.7 / U1–U4 / R1）：多空证据与平衡点按数字规则核对，不新增模型审核者。"""

    AS_OF = date(2026, 10, 13)

    def _cp(self):
        cp = Corpus(as_of=self.AS_OF)
        cp.docs.append(_doc("覆铜板（CCL）价格上调公告",
                            "建滔积层板宣布覆铜板价格上调10%。"))
        return cp

    def _ev(self, cp):
        from ir_agent.attribution import Evidence as Ev
        return Ev(annual="", corpus=cp)

    def _ann(self, raw, cp=None):
        from ir_agent.ledger import FactLedger
        from ir_agent.stance import annotate
        cp = cp or self._cp()
        evs = parse_evidence(raw, corpus=cp)
        return annotate(evs, ledger=FactLedger(), as_of=self.AS_OF, corpus=cp,
                        evidence=self._ev(cp))

    def test_证据数字找不到_写入unverified(self):
        got = self._ann("多方｜价格｜涨价 15%｜「建滔积层板宣布覆铜板价格上调10%」")
        assert "15" in got[0].unverified and "数字" in got[0].unverified

    def test_证据数字找得到不标注(self):
        got = self._ann("多方｜价格｜涨价 10%｜「建滔积层板宣布覆铜板价格上调10%」")
        assert got[0].unverified == ""

    def test_中文数字与阿拉伯数字互认(self):
        got = self._ann("多方｜价格｜涨价十个百分点｜「建滔积层板宣布覆铜板价格上调10%」")
        assert got[0].unverified == ""

    def test_转述存在且不晚于研究时点的出处不算未核验(self):
        got = self._ann("多方｜价格｜建滔宣布涨价｜「建滔提价」——《覆铜板（CCL）价格上调公告》")
        assert got[0].unverified == ""
        assert "覆铜板" in got[0].source and got[0].verbatim is False

    def test_只给标题的转述也不算未核验(self):
        got = self._ann("多方｜价格｜建滔宣布涨价｜覆铜板价格上调公告《覆铜板（CCL）价格上调公告》")
        assert got[0].unverified == "" and "覆铜板" in got[0].source

    def test_逐字可核在摘要里标出且JSON往返不丢(self):
        got = self._ann("多方｜价格｜涨价 10%｜「建滔积层板宣布覆铜板价格上调10%」")
        assert got[0].verbatim is True
        r = StanceResult(round_="B", evidence=got)
        assert "逐字可核" in r.summary()
        back = StanceResult.from_json(r.to_json())
        assert back.evidence[0].verbatim is True
        assert back.evidence[0].source == got[0].source

    def test_转述不标逐字可核(self):
        got = self._ann("多方｜价格｜建滔宣布涨价｜「建滔提价」——《覆铜板（CCL）价格上调公告》")
        assert "逐字可核" not in StanceResult(round_="B", evidence=got).summary()

    def test_出处晚于研究时点_标注(self):
        cp = Corpus(as_of=date(2026, 12, 1))
        late = _doc("覆铜板后续公告", "建滔积层板宣布覆铜板价格上调10%。")
        object.__setattr__(late, "published", date(2026, 11, 20))
        cp.docs.append(late)
        got = self._ann("多方｜价格｜涨价｜「建滔积层板宣布覆铜板价格上调10%」", cp)
        assert "出处晚于研究时点：" in got[0].unverified

    def test_标题式引用晚于研究时点_标注(self):
        cp = Corpus(as_of=date(2026, 12, 1))
        late = _doc("覆铜板后续公告", "建滔积层板宣布覆铜板价格上调10%。")
        object.__setattr__(late, "published", date(2026, 11, 20))
        cp.docs.append(late)
        got = self._ann("多方｜价格｜涨价｜覆铜板后续公告《覆铜板后续公告》", cp)
        assert "出处晚于研究时点：" in got[0].unverified

    def test_出处不存在_标注(self):
        got = self._ann("多方｜价格｜涨价｜「建滔提价」——《根本没有这篇文档》")
        assert "出处不存在：" in got[0].unverified

    # ---- 平衡点 note 的数字 ----
    BULL = "多方｜销量｜需求放量｜[[revenue.yoy@2025FY]]"
    BEAR = "空方｜销量｜周期下行｜[[revenue.yoy@2025FY]]"
    BAL_OK = "平衡｜销量｜-2%｜8%｜18%｜中性取份额小幅提升"
    BAL_BADNUM = "平衡｜销量｜-2%｜8%｜18%｜公司披露产能 ⟨9999 万吨⟩，故取中性"

    def _setup(self):
        from ir_agent.analyst import FactCatalog
        from ir_agent.ledger import Fact, FactLedger, Method
        l = FactLedger()
        l.put(Fact(key="revenue.yoy", value=D("-0.0121"), unit="ratio",
                   currency=None, period="2025FY", as_of=date(2026, 4, 20),
                   source_id="calc_x", method=Method.COMPUTED))
        return FactCatalog.from_ledger(l, "2025FY", as_of=date(2026, 6, 1)), l

    def _client(self, *rs):
        seen = []

        def c(p):
            seen.append(p)
            return rs[min(len(seen) - 1, len(rs) - 1)]
        c.seen = seen
        return c

    def test_平衡点数字找不到_记疑点不重写(self):
        """2026-12-13 审核分工重整：理由里核不上的数字只记疑点（门② + 判断项审核者），不再驳回。"""
        from ir_agent.stance import run_stance
        cat, led = self._setup()
        c = self._client(self.BULL, self.BEAR, self.BAL_BADNUM, self.BAL_OK)
        r = run_stance(c, round_="B", subjects=["销量"], context="", catalog=cat,
                       ledger=led, as_of=date(2026, 6, 1))
        assert len(c.seen) == 3, "数字问题不再驳回重写"
        assert any("9999" in d for d in r.doubts)

    def test_平衡点引用自己的三档数值不算找不到(self):
        from ir_agent.stance import run_stance
        cat, led = self._setup()
        ok = "平衡｜销量｜-2%｜8%｜18%｜取 ⟨8%⟩：介于 ⟨-2%⟩ 与 ⟨18%⟩ 之间"
        c = self._client(self.BULL, self.BEAR, ok)
        # 修复一轮：×100 的百分数写法只给比例类单位，所以要给单位
        run_stance(c, round_="B", subjects=["销量"], context="", catalog=cat,
                   ledger=led, as_of=date(2026, 6, 1), units={"销量": "变化率"})
        assert len(c.seen) == 3

    def test_平衡点三次仍越界_StanceFailed(self):
        from ir_agent.stance import run_stance
        cat, led = self._setup()
        bad = "平衡｜销量｜-2%｜30%｜18%｜公司披露产能 ⟨9999 万吨⟩，故取中性"
        c = self._client(self.BULL, self.BEAR, bad)
        with pytest.raises(StanceFailed) as e:
            run_stance(c, round_="B", subjects=["销量"], context="", catalog=cat,
                       ledger=led, as_of=date(2026, 6, 1))
        assert len(c.seen) == 2 + 3, "max_attempts=3 不变"
        assert "9999" in e.value.raw

    def test_提示词不再要求逐字(self):
        from ir_agent import stance
        for t in (stance._RULES_COMMON, stance._BULL, stance._BEAR):
            assert "逐字照抄" not in t and "逐字引文" not in t


class TestFixRound1:
    """Task 15 修复一轮：占位符依据的数字、无「——出处」的转述、行自身数值、as_of 之后的文档、
    裁决提示词的数字规则、标题近似匹配。"""

    AS_OF = date(2026, 10, 13)

    def _cp(self):
        cp = Corpus(as_of=self.AS_OF)
        cp.docs.append(_doc("覆铜板（CCL）价格上调公告", "建滔积层板宣布覆铜板价格上调10%。"))
        return cp

    def _ann(self, raw, cp=None, ledger=None, as_of=None):
        from ir_agent.attribution import Evidence as Ev
        from ir_agent.ledger import FactLedger
        from ir_agent.stance import annotate
        cp = cp or self._cp()
        evs = parse_evidence(raw, corpus=cp)
        return annotate(evs, ledger=ledger or FactLedger(), as_of=as_of or self.AS_OF,
                        corpus=cp, evidence=Ev(annual="", corpus=cp))

    def _led(self):
        from ir_agent.ledger import Fact, FactLedger, Method
        l = FactLedger()
        l.put(Fact(key="revenue.yoy", value=D("-0.0121"), unit="ratio", currency=None,
                   period="2025FY", as_of=date(2026, 4, 20), source_id="calc_x",
                   method=Method.COMPUTED))
        return l

    # 1 占位符依据的渲染值是数字来源
    def test_占位符依据的字面数字等于账本渲染值_不标注(self):
        got = self._ann("空方｜销量｜营收同比下滑 1.21%｜[[revenue.yoy@2025FY]]", ledger=self._led())
        assert got[0].unverified == ""

    def test_占位符依据_字面数字对不上仍标注(self):
        got = self._ann("空方｜销量｜营收同比下滑 9.99%｜[[revenue.yoy@2025FY]]", ledger=self._led())
        assert "9.99" in got[0].unverified

    # 2 无「——出处」的转述
    def test_括号标题式转述解析到文档(self):
        got = self._ann("多方｜价格｜建滔提价一成｜「建滔提价一成」（《覆铜板（CCL）价格上调公告》）")
        assert got[0].unverified == "" and "覆铜板" in got[0].source and got[0].verbatim is False

    def test_引文后另写标题的转述解析到文档(self):
        got = self._ann("多方｜价格｜建滔提价一成｜《覆铜板（CCL）价格上调公告》「建滔提价一成」")
        assert got[0].unverified == "" and "覆铜板" in got[0].source

    def test_没有任何出处的转述仍给原提示_不谎称出处存在(self):
        got = self._ann("多方｜价格｜建滔提价一成｜「建滔提价一成」")
        assert "出处不存在：" in got[0].unverified and got[0].source == ""

    def test_辩手规则要求写成引文加出处(self):
        from ir_agent import stance
        assert "`「原文」〔编号〕`" in stance._RULES_COMMON

    # 3 readable 在 test_readable_gates.py

    # (b) 行自身数值：×100 只对比例类单位
    def _setup(self):
        from ir_agent.analyst import FactCatalog
        cat, led = TestStanceNumberRules()._setup()
        return cat, led

    def _run(self, note, units):
        """→ 平衡点理由的数字疑点（2026-12-13：只记疑点，不再驳回）；没有返回 None。"""
        from ir_agent.stance import run_stance
        cat, led = self._setup()
        t = TestStanceNumberRules()
        c = t._client(t.BULL, t.BEAR, f"平衡｜销量｜1｜1.4｜2｜{note}")
        r = run_stance(c, round_="B", subjects=["销量"], context="", catalog=cat,
                       ledger=led, as_of=date(2026, 6, 1), units=units)
        return [d for d in r.doubts if "的理由里" in d] or None

    def test_pp单位的行数值1点4_写140记疑点(self):
        assert self._run("取 ⟨140 个百分点⟩", {"销量": "pp"}) is not None

    def test_pp单位的行数值1点4_写1点4通过(self):
        assert self._run("取 ⟨1.4 个百分点⟩", {"销量": "pp"}) is None

    def test_变化率单位_8个百分号写法通过(self):
        from ir_agent.stance import run_stance
        cat, led = self._setup()
        t = TestStanceNumberRules()
        c = t._client(t.BULL, t.BEAR, "平衡｜销量｜-2%｜8%｜18%｜取 ⟨8%⟩")
        run_stance(c, round_="B", subjects=["销量"], context="", catalog=cat, ledger=led,
                   as_of=date(2026, 6, 1), units={"销量": "变化率"})
        assert len(c.seen) == 3

    # (c) as_of 之后的文档不是数字来源
    def test_平衡点数字只在晚于as_of的文档里_记疑点(self):
        from ir_agent.stance import run_stance
        cat, led = self._setup()
        cp = Corpus(as_of=date(2026, 12, 1))
        late = _doc("后续公告", "公司披露产能 9999 万吨。")
        object.__setattr__(late, "published", date(2026, 11, 20))
        cp.docs.append(late)
        t = TestStanceNumberRules()
        c = t._client(t.BULL, t.BEAR, t.BAL_BADNUM)
        r = run_stance(c, round_="B", subjects=["销量"], context="", catalog=cat, ledger=led,
                       as_of=date(2026, 6, 1), corpus=cp)
        assert any("9999" in d for d in r.doubts)

    def test_平衡点数字在as_of之前的文档里_通过(self):
        from ir_agent.stance import run_stance
        cat, led = self._setup()
        cp = Corpus(as_of=date(2026, 12, 1))
        cp.docs.append(_doc("早先公告", "公司披露产能 9999 万吨。"))
        t = TestStanceNumberRules()
        c = t._client(t.BULL, t.BEAR, t.BAL_BADNUM)
        run_stance(c, round_="B", subjects=["销量"], context="", catalog=cat, ledger=led,
                   as_of=date(2026, 6, 1), corpus=cp)
        assert len(c.seen) == 3

    # (e) 裁决提示词带数字规则
    def test_两个裁决提示词都带数字规则(self):
        from ir_agent import stance
        from ir_agent import review_prompts as RP
        for t in (stance._JUDGE_A, stance._JUDGE_B):
            assert RP.NUMBER_RULES.strip() in t
            assert "逐字照抄" not in t and "逐字引文" not in t

    # (f) 标题近似匹配
    def test_标题少了标点仍解析到文档(self):
        evs = parse_evidence("多方｜价格｜涨价｜公告《覆铜板CCL价格上调公告》", corpus=self._cp())
        assert evs[0].unverified == "" and "覆铜板" in evs[0].source

    def test_标题漏了一段_给最接近提示(self):
        evs = parse_evidence("多方｜价格｜涨价｜公告《覆铜板价格上调公告》", corpus=self._cp())
        assert "最接近" in evs[0].unverified and "（CCL）" in evs[0].unverified

    def test_标题近似但对不上_给最接近提示(self):
        evs = parse_evidence("多方｜价格｜涨价｜公告《覆铜板（CCL）价格上调公吿》", corpus=self._cp())
        assert "出处不存在：" in evs[0].unverified and "最接近" in evs[0].unverified


class TestSourceIds:
    """出处编号（spec 2026-12-06 Task 4）：辩手照抄编号，annotate 按编号核对；美股教〔10-K〕。"""

    AS_OF = date(2026, 10, 13)
    SECS = {"可能面对的风险": "Demand for our products may decline sharply in a downturn."}

    def _cp(self):
        cp = Corpus(as_of=self.AS_OF)
        cp.docs.append(Document(doc_id="ann_7b21c9d0aa11", url="http://x/a.PDF", title="覆铜板（CCL）价格上调公告",
                                publisher="生益科技", tier=Tier.COMPANY, published=date(2026, 4, 25),
                                retrieved=self.AS_OF, text="建滔积层板宣布覆铜板价格上调10%。"))
        return cp

    def _ann(self, raw, **kw):
        from ir_agent.attribution import Evidence as Ev
        from ir_agent.ledger import FactLedger
        from ir_agent.stance import annotate
        cp = self._cp()
        evs = parse_evidence(raw, corpus=cp)
        return annotate(evs, ledger=FactLedger(), as_of=self.AS_OF, corpus=cp,
                        evidence=Ev(annual=kw.pop("annual", ""), corpus=cp), **kw)

    def test_多空证据用编号_标逐字可核(self):
        got = self._ann("多方｜价格｜涨价 10%｜「建滔积层板宣布覆铜板价格上调10%」〔D:7b21c9〕")
        assert got[0].unverified == "" and got[0].verbatim is True
        assert "覆铜板（CCL）价格上调公告" in got[0].source and "〔" not in got[0].source

    def test_编号引文非逐字_不算出处不存在(self):
        got = self._ann("多方｜价格｜建滔提价一成｜「建滔提价一成」〔D:7b21c9〕")
        assert got[0].unverified == "" and got[0].verbatim is False
        assert "覆铜板" in got[0].source

    def test_转述编号_解析到文档(self):
        got = self._ann("多方｜价格｜建滔提价一成｜转述〔D:7b21c9〕")
        assert got[0].unverified == "" and "覆铜板" in got[0].source and got[0].verbatim is False

    def test_编号不存在_标注出处不存在(self):
        got = self._ann("多方｜价格｜建滔提价｜「建滔提价」〔D:ffffff〕")
        assert got[0].unverified.startswith("出处不存在：〔D:ffffff〕")

    def test_美股10K章节编号_解析(self):
        got = self._ann("空方｜需求｜下行期需求可能大幅下滑｜"
                        "「Demand for our products may decline sharply」〔10-K·可能面对的风险〕",
                        sections=self.SECS, annual_tag="10-K")
        assert got[0].unverified == "" and got[0].verbatim is True

    def test_美股辩手提示词教10K不教年报(self):
        from ir_agent.stance import run_stance
        t = TestStanceNumberRules()
        cat, led = t._setup()
        c = t._client(t.BULL, t.BEAR, t.BAL_OK)
        run_stance(c, round_="B", subjects=["销量"], context="", catalog=cat, ledger=led,
                   as_of=date(2026, 6, 1), units={"销量": "变化率"}, annual_tag="10-K", sections=self.SECS)
        for p in c.seen[:2]:
            assert "〔10-K〕" in p and "〔年报〕" not in p
        c = t._client(t.BULL, t.BEAR, t.BAL_OK)
        run_stance(c, round_="B", subjects=["销量"], context="", catalog=cat, ledger=led,
                   as_of=date(2026, 6, 1), units={"销量": "变化率"})
        assert "〔年报〕" in c.seen[0] and "〔10-K〕" not in c.seen[0]

    # 终审 I4：有效编号不得清掉依据里其他部分的问题
    def test_坏占位符加有效编号_占位符问题仍标注(self):
        got = self._ann("多方｜价格｜建滔提价｜[[bad key]]〔D:7b21c9〕")
        assert "占位符不合法" in got[0].unverified

    def test_转述编号加编造标题_仍标出处不存在(self):
        got = self._ann("多方｜价格｜建滔提价｜转述〔D:7b21c9〕《不存在的刊物》")
        assert "出处不存在：" in got[0].unverified

    def test_坏占位符加有效编号_重复annotate不叠加(self):
        from ir_agent.attribution import Evidence as Ev
        from ir_agent.ledger import FactLedger
        from ir_agent.stance import annotate
        cp = self._cp()
        evs = parse_evidence("多方｜价格｜建滔提价｜[[bad key]]〔D:ffffff〕", corpus=cp)
        kw = dict(ledger=FactLedger(), as_of=self.AS_OF, corpus=cp, evidence=Ev(annual="", corpus=cp))
        once = annotate(evs, **kw)
        assert "占位符不合法" in once[0].unverified and "出处不存在：〔D:ffffff〕" in once[0].unverified
        assert annotate(once, **kw)[0].unverified == once[0].unverified


class TestDeclaredNumberFormat:
    """数字声明制：格式说明（用户 2026-12-07 追加）。"""

    def test_平衡点值栏带标签也读得出(self):
        a = parse_balance("平衡｜销量｜⟨-2%⟩｜⟨8%⟩｜⟨18%⟩｜理由")
        b = parse_balance("平衡｜销量｜-2%｜8%｜18%｜理由")
        assert [(x.bear, x.mid, x.bull) for x in a] == [(x.bear, x.mid, x.bull) for x in b]

    def test_裁决者提示词说明值栏不加标签(self):
        from ir_agent import stance as ST
        assert "三栏只写数值，不加 `⟨⟩`" in ST._JUDGE_B

    def test_采证格式有带标签的示例(self):
        from ir_agent import stance as ST
        assert "涨价 ⟨10%⟩｜「" in ST._RULES_COMMON


class TestDeclaredNumbersStance:
    """数字声明制（spec 2026-12-07；Task 4 裁决）：论点里声明过的数字找不到照旧写进 unverified；
    没声明的数字只在本条出处里也找不到时标一条「未核数字」，不算「数字找不到」。"""

    T = TestStanceNumberRules()

    def test_辩论论点未声明数字_标注未核不进数字找不到(self):
        got = self.T._ann("多方｜价格｜涨价 15%｜「建滔积层板宣布覆铜板价格上调10%」")
        assert "未核数字：15" in got[0].unverified and "数字找不到" not in got[0].unverified

    def test_辩论未声明数字在出处里找得到_不标注(self):
        got = self.T._ann("多方｜价格｜涨价 10%｜「建滔积层板宣布覆铜板价格上调10%」")
        assert got[0].unverified == ""

    def test_辩论声明数字找不到_照旧unverified(self):
        got = self.T._ann("多方｜价格｜涨价 ⟨15%⟩｜「建滔积层板宣布覆铜板价格上调10%」")
        assert "数字找不到" in got[0].unverified and "15" in got[0].unverified

    def test_平衡点理由未声明数字找不到_也记疑点_终审I3(self):
        """平衡点理由会进判断项的数字来源：理由里的数字按「格式即声明」全核；核不上的记疑点
        （2026-12-13：交门② 与判断项审核者，不再驳回重写）。"""
        from ir_agent.stance import run_stance
        t = self.T
        cat, led = t._setup()
        c = t._client(t.BULL, t.BEAR, "平衡｜销量｜-2%｜8%｜18%｜公司披露产能 9999 万吨", t.BAL_OK)
        r = run_stance(c, round_="B", subjects=["销量"], context="", catalog=cat,
                       ledger=led, as_of=date(2026, 6, 1))
        assert len(c.seen) == 3 and any("9999" in d for d in r.doubts)


# spec 2026-12-09 ②：论点里的算式可以写账本占位符

def test_论点算式写账本占位符_按账本值重算通过():
    from ir_agent.ledger import Fact, FactLedger, Method
    from ir_agent.stance import _num_problems

    led = FactLedger()
    for k, v in (("revenue", "200"), ("cost", "150")):
        led.put(Fact(key=k, value=D(v), unit="USD", period="2025FY", as_of=date(2026, 1, 1),
                     source_id="t", method=Method.REPORTED))
    claim = "毛利率 25%（算式：([[revenue@2025FY]] − [[cost@2025FY]]) ÷ [[revenue@2025FY]]）"
    assert _num_problems(claim, [], led, date(2026, 6, 1)) == []
    assert _num_problems(claim.replace("25%", "35%"), [], led, date(2026, 6, 1))


# ── 2026-12-13 审核分工重整：平衡点理由里核不上的数字记入疑点，不再驳回重写 ──────────

class TestBalanceDoubts1213:
    T = TestStanceNumberRules()

    def test_理由数字找不到_平衡点照常产出_记入疑点(self):
        from ir_agent.stance import run_stance
        t = self.T
        cat, led = t._setup()
        c = t._client(t.BULL, t.BEAR, t.BAL_BADNUM)
        r = run_stance(c, round_="B", subjects=["销量"], context="", catalog=cat,
                       ledger=led, as_of=date(2026, 6, 1))
        assert len(c.seen) == 3, "数字问题不再驳回重写"
        assert "9999" in r.balances[0].note
        assert any("销量" in d and "9999" in d for d in r.doubts), r.doubts

    def test_区间不合法仍驳回重写(self):
        from ir_agent.stance import run_stance
        t = self.T
        cat, led = t._setup()
        c = t._client(t.BULL, t.BEAR, "平衡｜销量｜-2%｜30%｜18%｜越界", t.BAL_OK)
        run_stance(c, round_="B", subjects=["销量"], context="", catalog=cat,
                   ledger=led, as_of=date(2026, 6, 1))
        assert len(c.seen) == 4 and "上一稿被驳回" in c.seen[3]

    def test_理由里的占位符算式按账本值重算(self):
        from ir_agent.stance import run_stance
        t = self.T
        cat, led = t._setup()
        ok = "平衡｜销量｜-2%｜8%｜18%｜去年增速 -1.21%（算式：[[revenue.yoy@2025FY]] × 100），中性取回升"
        r = run_stance(t._client(t.BULL, t.BEAR, ok), round_="B", subjects=["销量"], context="",
                       catalog=cat, ledger=led, as_of=date(2026, 6, 1))
        assert not [d for d in r.doubts if "算式" in d], r.doubts


def test_平衡值写坏不崩_3_15():
    from ir_agent.stance import StanceResult
    r = StanceResult.from_json({"round": "②", "evidence": [], "balances": [
        {"subject": "提价", "bear": "8%", "mid": "0.03", "bull": ""}]})
    b = r.balances[0]
    assert b.bear is None and b.mid == D("0.03") and b.bull is None
    assert any("8%" in x and "读不成数字" in x for x in r.doubts)


# ── 2026-12-15 终审 I2：读回疑点不被入口重算冲掉；NaN 也算读不成；端点置空下游不崩 ──
def test_平衡值写坏_读回疑点单独保留():
    from ir_agent.stance import StanceResult
    r = StanceResult.from_json({"round": "②", "evidence": [], "balances": [
        {"subject": "提价", "bear": "NaN", "mid": "0.03", "bull": "0.05"}]})
    assert r.balances[0].bear is None
    assert any("NaN" in x and "读不成数字" in x for x in r.read_doubts)


def test_沿用入口保留读回疑点():
    import inspect

    from ir_agent import full
    assert "res.read_doubts" in inspect.getsource(full._stance_round)


def test_端点置空时区间核对不崩():
    from ir_agent.stance import Balance, check_interval
    assert check_interval([Balance(subject="提价", bear=None, mid=D("0.03"), bull=D("0.05"), note="")]) == []
