"""Excel（.xlsx）历史表转成逐行可读、可核对的文字（2026-12-28）。

美国 Census、运输统计局、医疗保险中心等机构的多年数据多半只有 Excel。只给「行业多年数据」这个主题用
（`openweb.fetch(..., sheets=True)`），别的主题照旧只收网页和 PDF。

每个数字前面都写上它那一列的表头，这样单独摘出一行，也看得出是哪一年、哪一项：
`Beverages：2022 101.5，2023 104.2。`后面几步按句号、分号切句，所以一行只算一句，行名和表头里也不留会被切开的标点。
数字按表里显示的单位写；隐藏的表不读。旧格式 .xls 读不了。
"""
from __future__ import annotations

import io
import re
import zipfile
from datetime import date, datetime

MAX_BYTES, UNZIPPED = 10 * 1024 * 1024, 120 * 1024 * 1024
SHEETS, SCAN, ROWS, COLS = 20, 20_000, 300, 60      # 表数；每张表最多扫多少行、留最后多少行数据；列数
TEXT, SHEET, LINE = 200_000, 80_000, 480            # 全文、每张表、每行的字数
HEAD, LABEL = 12, 60                                # 表头最多几行；每个表头的字数
_NONE = re.compile(r"\W*|\W*(?:[A-Z]|N[./]?A\.?|n[./]?a\.?)\W*")      # 「—」「N/A」「(D)」「U」：没有数
_SPACE = re.compile(r"\s+")


def _number(v, fmt: str) -> str:
    """按表里显示的样子写：百分比、按千或百万显示的单位、小数位数。没有设格式的照原值。"""
    part = re.sub(r'"[^"]*"|\\.|\[[^\]]*\]', "", (fmt or "").split(";")[0])
    places = len(m[1]) if (m := re.search(r"\.([0#?]+)", part)) else 0 if re.search(r"[0#?]", part) and not re.search(r"[Ee/]", part) else None
    if "%" in part:
        return f"{v * 100:.{places}f}%"
    if m := re.search(r"[0#?](,+)(?![0#?,])", part):             # 「#,##0,」：表里按千、百万显示
        v = v / 1000 ** len(m[1])
    return f"{v:.{places}f}" if places is not None else f"{v:.0f}" if v == int(v) else f"{v:.10g}"


def _show(c) -> str:
    v = c.value
    if v is None or isinstance(v, bool):
        return ""
    if isinstance(v, datetime):
        return v.date().isoformat() if not (v.hour or v.minute) else v.isoformat(" ")
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, (int, float)):
        return _number(v, c.number_format) if v == v and abs(v) != float("inf") else ""
    s = _SPACE.sub(" ", str(v)).strip()
    return "" if s.startswith("#") and s.rstrip("!?").isupper() else s      # #N/A、#REF! 这类错误值


def _name(s: str) -> str:
    return re.sub(r"([.;!?])\s+", r"\1", re.sub(r"[。；！？]", "，", s))


def _is_year(s: str) -> bool:
    return bool(re.fullmatch(r"(?:1[89]|20)\d\d", s))


def _is_number(s: str) -> bool:
    return bool(re.fullmatch(r"-?\d[\d.]*(?:e[+-]?\d+)?%?", s))


def _is_data(cells: list[str], in_data: bool) -> bool:
    """有数的行。「项目 | 2015 | 2016」这样一排年份是表头；「2015 | 101.5」第一格是年份、后面有数的是数据。"""
    first = next((i for i, x in enumerate(cells) if x), None)
    rest = [x for x in cells[first + 1:] if x] if first is not None else []
    if not rest:
        return False
    if all(map(_is_year, rest)):
        steps = [int(b) - int(a) for a, b in zip(rest, rest[1:])]
        return not (all(0 < x <= 10 for x in steps) or all(-10 <= x < 0 for x in steps)) if steps else in_data
    return any(map(_is_number, rest)) or (in_data and all(_NONE.fullmatch(x) for x in rest))


def _labels(head: list[tuple[int, list[str]]], merged: dict[tuple[int, int], int]) -> list[str]:
    """几行表头并成每列一个名字。合并格只在第一格有字，按文件里写明的合并范围补到右边各列，不靠猜。"""
    rows = []
    for n, cells in head:
        full = [cells[merged.get((n, i), i)] for i in range(len(cells))]
        if len(set(filter(None, full[1:]))) and (sum(map(bool, cells)) > 1 or not full[0]):      # 其余是标题、单位说明，另外单独成行
            rows.append(full)
    out = []
    for i in range(max(map(len, rows), default=0)):
        names = [r[i] for r in rows if i < len(r) and r[i] and len(r[i]) <= LABEL * 3 and not _NONE.fullmatch(r[i])]
        out.append(" ".join(_name(x)[:LABEL] for x in dict.fromkeys(names[-3:])))
    return out


def _lines(cells: list[str], labels: list[str]) -> list[str]:
    first = next(i for i, x in enumerate(cells) if x)
    own = labels[first] if first < len(labels) else ""
    name = f"{own} {cells[first]}".strip() if _is_year(cells[first]) or _is_number(cells[first]) else cells[first]
    name, out, line = _name(name), [], ""
    for i in range(first + 1, len(cells)):
        if not cells[i]:
            continue
        item = f"{labels[i]} {_name(cells[i])}".strip() if i < len(labels) else _name(cells[i])
        if line and len(line) + len(item) > LINE:
            out.append(line + "。")
            line = ""
        line = f"{line}，{item}" if line else f"{name}：{item}"
    return out + ([line + "。"] if line else [])


def _merged(xml: str) -> dict[tuple[int, int], int]:
    """横向合并的格：{(第几行, 第几列): 有字的那一列}，都从 0 数。"""
    from openpyxl.utils.cell import range_boundaries

    out = {}
    for ref in re.findall(r'<(?:\w+:)?mergeCell\s[^>]*?ref="([A-Z]+\d+:[A-Z]+\d+)"', xml):
        left, top, right, _ = range_boundaries(ref)
        out |= {(top - 1, c): left - 1 for c in range(left, min(right, COLS))}
    return out


def _cut(rows: list[tuple[str, list[str]]]) -> list[str]:
    """太长时留开头的标题、单位和离现在最近的数据；从新到旧排的表，最近的在上面。"""
    years = [int(m[0]) for name, _ in rows if (m := re.search(r"(?<!\d)(?:1[89]|20)\d\d(?!\d)", name))]
    newest_first = len(years) > 1 and years[0] > years[-1]
    size = [sum(len(x) + 1 for x in xs) for _, xs in rows]
    if len(rows) <= ROWS + HEAD and sum(size) <= SHEET:
        return [x for _, xs in rows for x in xs]
    rest = list(range(HEAD, len(rows)))
    keep, room = set(), SHEET - sum(size[:HEAD])
    for k in rest if newest_first else reversed(rest):
        if len(keep) >= ROWS or size[k] > room:
            break
        keep.add(k)
        room -= size[k]
    note = f"（有 {len(rest) - len(keep)} 行较早的没有列出）"
    body = [x for k in sorted(keep) for x in rows[k][1]]
    top = [x for _, xs in rows[:HEAD] for x in xs]
    return [*top, *body, note] if newest_first else [*top, note, *body]


def _sheet(ws, merged: dict[tuple[int, int], int]) -> list[str]:
    head: list[tuple[int, list[str]]] = []
    labels: list[str] = []
    out: list[tuple[str, list[str]]] = []                        # (这一行是哪一年或哪一项, 写出来的几行)
    in_data = False
    for n, row in enumerate(ws.iter_rows(max_col=COLS)):
        if n >= SCAN:
            break
        cells = [_show(c) for c in row]
        if not any(cells):
            continue
        if _is_data(cells, in_data):
            if not in_data and any(sum(map(bool, h)) > 1 for _, h in head):      # 又出现一段新表头
                labels = _labels(head, merged)
            head, in_data = [], True
            out.append((next(filter(None, cells)), _lines(cells, labels)))
        else:
            in_data = in_data and sum(map(bool, cells)) == 1     # 单独一格的小标题不算换表头
            head = [*head, (n, cells)][-HEAD:]
            out.append(("", [" ".join(filter(None, cells))[:LINE * 2]]))
    return _cut(out)


def text(raw: bytes) -> str:
    """整个文件的文字。打不开时原样抛出，由 `fetch` 转成抓取失败。"""
    import openpyxl

    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        if sum(x.file_size for x in z.infolist()) > UNZIPPED:
            raise ValueError("解压后太大")
        xml = {n: z.read(n).decode("utf-8", "replace") for n in z.namelist() if n.startswith("xl/worksheets/") and n.endswith(".xml")}
    wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    try:
        parts, size = [], 0
        for ws in [s for s in wb.worksheets if s.sheet_state == "visible"][:SHEETS]:
            ws.reset_dimensions()                                # 有的文件写错了范围，只读得到一格
            lines = _sheet(ws, _merged(xml.get(ws._worksheet_path.lstrip("/"), "")))      # noqa: SLF001
            for x in ([f"【工作表：{ws.title}】", *lines] if lines else ()):
                if size + len(x) > TEXT:
                    return "\n".join([*parts, "（后面还有，太长没有列出）"])
                parts.append(x)
                size += len(x) + 1
        return "\n".join(parts)
    finally:
        wb.close()
