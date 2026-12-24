"""方法文档说的要和代码对得上（第三批第 1 项）：指向的文件、函数都在，引用没有写反。"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOC = (ROOT / "docs" / "FINANCE-METHODOLOGY.md").read_text(encoding="utf-8")


def _files(name: str) -> list[Path]:
    return [p for p in ROOT.rglob(name.split("/")[-1]) if str(p).endswith("/" + name) and ".venv" not in p.parts]


def test_提到的代码文件都存在():
    lack = [x for x in sorted(set(re.findall(r"`([\w/\-]+\.py)", DOC))) if not _files(x)]
    assert lack == []


def test_不用行号指代码_行号会过时():
    assert re.findall(r"\.py:\d+", DOC) == []


def test_提到的函数都在那个文件里():
    pairs = re.findall(r"`([\w/\-]+\.py)` 的 `(\w+)", DOC)
    assert len(pairs) >= 8
    lack = [(f, n) for f, n in pairs
            if not any(re.search(rf"^(?:def|class) {n}\b|^{n}\b", p.read_text(encoding="utf-8"), re.M) for p in _files(f))]
    assert lack == []


def test_McGahan_Porter_没有写反():
    code = (ROOT / "ir_agent" / "industry_profile.py").read_text(encoding="utf-8")
    for text in (DOC, code):
        assert "高于公司特有" not in text and "重于公司特有" not in text and "行业的影响大于公司自身" not in text
        assert "19%" in text and "32%" in text


def test_抽样怎么截尾_照实写():
    row = next(x for x in DOC.splitlines() if x.startswith("| 拒绝重抽"))
    assert "永续增长率" in row and "资本开支" in row
