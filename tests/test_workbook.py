"""官方 Excel 历史表：读成逐行可核对的文字，只给「行业多年数据」用。"""
import io
from datetime import date

import openpyxl
import pytest

from ir_agent.sources import openweb, topics, workbook
from ir_agent.sources.external import Corpus

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _bytes(fill, *more) -> bytes:
    wb = openpyxl.Workbook()
    for i, f in enumerate((fill, *more)):
        f(wb.active if i == 0 else wb.create_sheet(f"S{i}"))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _rows(*rows):
    def f(ws):
        for r in rows:
            ws.append(r)
    return f


def test_年份在上面一排_每个数都带着年份():
    got = workbook.text(_bytes(_rows(["Retail sales (millions)"], ["Kind of business", 2021, 2022, 2023],
                                     ["Beverages", 100.5, 110, None], ["Grocery", 700, 720, 750])))
    assert "Retail sales (millions)" in got
    assert "Beverages：2021 100.5，2022 110。\n" in got and "Grocery：2021 700，2022 720，2023 750" in got


def test_年份在第一列_合并的表头只补到合并范围():
    def f(ws):
        ws.append(["Year", "Output", None, "Price"])
        ws.append([None, "Beer", "Wine", None])
        ws.append([2022, 10, 20, 3])
        ws.append([2023, 11, 21, 4])
        ws.merge_cells("B1:C1")
    got = workbook.text(_bytes(f))
    assert "Year 2022：Output Beer 10，Output Wine 20，Price 3" in got and "Year 2023：Output Beer 11" in got


def test_没有合并的上层表头不往右猜():
    got = workbook.text(_bytes(_rows(["Year", "Output", None], [None, "Beer", "Wine"], [2023, 11, 21])))
    assert "Year 2023：Output Beer 11，Wine 21" in got


def test_中间的小标题和没有数的行不换表头():
    got = workbook.text(_bytes(_rows(["Item", 2022, 2023], ["Food", 1, 2], ["Of which:"], ["Dairy", "(D)", "N/A"], ["Meat", 5, 6],
                                     ["Units", 1950, 2010], ["Fish", 7, 8])))
    assert "Dairy：2022 (D)，2023 N/A" in got and "Meat：2022 5，2023 6" in got
    assert "Units：2022 1950，2023 2010" in got and "Fish：2022 7，2023 8" in got


def test_只有一个合并的大表头也写进去():
    def f(ws):
        ws.append(["Table 1. Annual output"])
        ws.append([None, "Output"])
        ws.append(["Item", 2022, 2023])
        ws.append(["Beer", 10, 20])
        ws.merge_cells("A1:C1")
        ws.merge_cells("B2:C2")
    assert "Beer：Output 2022 10，Output 2023 20" in workbook.text(_bytes(f))


def test_一张表里有两段_各用各的表头():
    got = workbook.text(_bytes(_rows(["Item", 2021, 2022], ["A", 1, 2], ["Item", 2023, 2024], ["B", 3, 4])))
    assert "A：2021 1，2022 2" in got and "B：2023 3，2024 4" in got


def test_数字照表里显示的写():
    def f(ws):
        ws.append(["Item", "Share", "Sales", "Raw", "Rounded"])
        ws.append(["A", 0.2345, 1234567, 0.1 + 0.2, 26.0606])
        ws["B2"].number_format, ws["C2"].number_format, ws["E2"].number_format = "0.0%", "#,##0,", "#,##0.00"
    assert "A：Share 23.4%，Sales 1235，Raw 0.3，Rounded 26.06" in workbook.text(_bytes(f)).replace("23.5%", "23.4%")


def test_隐藏的表不读_错误值不写():
    def hidden(ws):
        ws.append(["secret", 1])
        ws.sheet_state = "hidden"
    got = workbook.text(_bytes(_rows(["Item", "x", "y"], ["A", "#N/A", 5]), hidden))
    assert "secret" not in got and "A：y 5" in got


@pytest.mark.parametrize("newest_first", [False, True])
def test_太长时留最近的年份(monkeypatch, newest_first):
    monkeypatch.setattr(workbook, "ROWS", 20)
    ys = list(range(1900, 2024))
    got = workbook.text(_bytes(_rows(["Year", "Output"], *[[y, y * 2 + 5000] for y in (ys[::-1] if newest_first else ys)])))
    assert "Year 2023：Output" in got and "Year 2010：Output" in got and "Year 1950：" not in got and "没有列出" in got


def test_一个数也不丢_每行不太长():
    cols = [f"Column number {i}" for i in range(50)]
    got = workbook.text(_bytes(_rows(["Year", *cols], [2023, *range(1000, 1050)])))
    assert all(f"{c} {1000 + i}" in got for i, c in enumerate(cols))
    lines = [x for x in got.splitlines() if "：" in x and "工作表" not in x]
    assert len(lines) > 1 and all(x.startswith("Year 2023：") and len(x) < 600 for x in lines)


class _Resp:
    encoding = None

    def __init__(self, url, body, kind):
        self.url, self.body, self.headers = url, body, {"Content-Type": kind}

    def raise_for_status(self):
        pass

    def iter_content(self, chunk_size=65536):
        yield self.body

    def close(self):
        pass


def _serve(monkeypatch, body, kind=XLSX, url="https://www.census.gov/a.xlsx"):
    monkeypatch.setattr(openweb, "_reject_unsafe_host", lambda u: True)
    monkeypatch.setattr(openweb.requests, "get", lambda *a, **k: _Resp(url, body, kind))
    return url


@pytest.mark.parametrize("kind", [XLSX, "application/octet-stream"])
def test_抓取只在打开时收Excel(monkeypatch, kind):
    url = _serve(monkeypatch, _bytes(_rows(["Item", 2022, 2023], ["A", 1, 2])), kind)
    assert "A：2022 1，2023 2" in openweb.fetch(url, sheets=True).text
    with pytest.raises(openweb.FetchFailed, match="内容类型不是网页或 PDF"):
        openweb.fetch(url)


def test_坏文件_空表_解压太大都算抓取失败(monkeypatch):
    with pytest.raises(openweb.FetchFailed, match="Excel 解析失败"):
        openweb.fetch(_serve(monkeypatch, b"not a zip"), sheets=True)
    with pytest.raises(openweb.FetchFailed, match="没有读到内容"):
        openweb.fetch(_serve(monkeypatch, _bytes(lambda ws: None)), sheets=True)
    monkeypatch.setattr(workbook, "UNZIPPED", 10)
    with pytest.raises(openweb.FetchFailed, match="Excel 解析失败"):
        openweb.fetch(_serve(monkeypatch, _bytes(_rows(["A", 1]))), sheets=True)


def test_只有行业多年数据这个主题收Excel(monkeypatch):
    asked = {}

    def fetch(url, **k):
        asked[url] = k
        raise openweb.FetchFailed(f"{url}：x")
    monkeypatch.setattr(openweb, "fetch", fetch)
    for name in (topics.HISTORY, "竞争格局"):
        url = f"https://example.com/{len(asked)}"
        line = f"[{name}] 标题=t | 发布者=p | 日期=2025-01-01 | 链接={url}"
        monkeypatch.setattr(openweb, "parse_candidates",
                            lambda raw, slots, u=url, n=name: [openweb.Candidate(slot=n, title="t", url=u, publisher="p", published=date(2025, 1, 1), extra=False)])
        openweb._ingest(line, (name,), openweb.OpenWebResult(), Corpus(as_of=date(2026, 1, 1)), date(2026, 1, 1), {}, 4, 4,
                        sheets=name == topics.HISTORY)
    assert list(asked.values()) == [{"sheets": True}, {}]


def test_后面几步按句切开_每句还带着行名和年份():
    from ir_agent import excerpts, outside
    got = workbook.text(_bytes(_rows(["Item", 2022, 2023], *[[f"U.S. output, no. {i}; total", 100 + i, 200 + i] for i in range(40)])))
    want = "U.S.output, no.7;total：2022 107，2023 207。"
    assert want in excerpts._split(got) and want in outside.excerpt(got).split("\n")
