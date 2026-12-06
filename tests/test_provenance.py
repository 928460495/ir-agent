from datetime import date

from ir_agent import provenance as P


class D:
    def __init__(s, title, text, url="", pub=date(2026, 1, 5)):
        s.title, s.text, s.url, s.published, s.doc_id = title, text, url, pub, title


class C:
    def __init__(s, *d): s.docs = list(d)
    def find(s, q): return next((d for d in s.docs if q in d.text), None)


A = D("国信证券《建材月报》", "玻纤价格企稳回升，库存下降", "https://x.com/a")
B = D("晚到的文章", "后来的事", "https://x.com/b", pub=date(2027, 1, 1))
AS_OF = date(2026, 6, 30)


def test_按URL():
    r = P.resolve("「价格回升」——https://x.com/a", C(A), as_of=AS_OF)
    assert r.docs == [A] and r.problems == [] and not r.verbatim

def test_按标题模糊匹配():
    r = P.resolve("「玻纤价格企稳回升」——国信证券《建材月报》", C(A), as_of=AS_OF)
    assert r.docs == [A] and r.verbatim

def test_年报():
    r = P.resolve("「收入增长」——年报", C(A), annual="全年收入增长 12%", as_of=AS_OF)
    assert r.docs[0].text == "全年收入增长 12%"

def test_逐字反查():
    r = P.resolve("「库存下降」——某机构", C(A), as_of=AS_OF)
    assert r.docs == [A]

def test_出处不存在_附最接近标题():
    r = P.resolve("「随便」——国信证券《建材周报》", C(A), as_of=AS_OF)
    assert r.problems and r.problems[0].startswith("出处不存在：") and "建材月报" in r.problems[0]

def test_晚于研究时点():
    r = P.resolve("「后来的事」——https://x.com/b", C(B), as_of=AS_OF)
    assert r.problems[0].startswith("出处晚于研究时点：")

def test_只挂占位符_无出处无问题():
    r = P.resolve("毛利率 [[gross_margin@2025FY]]", C(A), as_of=AS_OF)
    assert r.docs == [] and r.problems == []

def test_多处引用合并():
    r = P.resolve("「库存下降」——https://x.com/a；「随便」——《不存在的东西》", C(A), as_of=AS_OF)
    assert r.docs == [A] and len(r.problems) == 1


def test_虚构标题含年报不得冒充本期年报():
    r = P.resolve("「随便」——某机构《虚构公司2025年报点评》", C(A), annual="全年收入", as_of=AS_OF)
    assert r.problems and r.problems[0].startswith("出处不存在：") and r.docs == []

def test_本期年报与10K裸词仍可用():
    for s in ("年报", "本期年报", "10-K", "公司年报"):
        r = P.resolve(f"「收入」——{s}", C(A), annual="全年收入增长", as_of=AS_OF)
        assert r.problems == [] and r.docs[0].title == "年报", s

def test_未知URL不退回逐字反查():
    r = P.resolve("「库存下降」——https://x.com/zzz", C(A), as_of=AS_OF)
    assert r.docs == [] and r.problems[0].startswith("出处不存在：") and "https://x.com/zzz" in r.problems[0]


def test_裸引文无出处_逐字反查找到():
    r = P.resolve("规模 | 「库存下降」", C(A), as_of=AS_OF)
    assert r.docs == [A] and r.verbatim and r.problems == []

def test_裸引文无出处_找不到_无文档也无问题():
    r = P.resolve("规模 | 「完全没有的话」", C(A), as_of=AS_OF)
    assert r.docs == [] and r.problems == [] and not r.verbatim

def test_转述按标题解析_不算逐字():
    r = P.resolve("规模 | 转述：综合 国信证券《建材月报》", C(A), as_of=AS_OF)
    assert r.docs == [A] and not r.verbatim and r.problems == []

def test_转述标题不存在_出处不存在附最接近():
    r = P.resolve("规模 | 转述：综合 国信证券《建材周报》", C(A), as_of=AS_OF)
    assert r.docs == [] and r.problems[0].startswith("出处不存在：") and "建材月报" in r.problems[0]

def test_转述的文章晚于研究时点():
    r = P.resolve("转述：综合 《晚到的文章》", C(B), as_of=AS_OF)
    assert r.problems and r.problems[0].startswith("出处晚于研究时点：")


def test_综合毛利率加书名号_不当转述():
    r = P.resolve("公司综合毛利率提升，《关于促进行业发展的指导意见》提出支持。", C(A), as_of=AS_OF)
    assert r.problems == []


def test_综合实力加书名号_不当转述():
    r = P.resolve("公司综合实力居行业前列，《行业白皮书》将其列为龙头。", C(A), as_of=AS_OF)
    assert r.problems == []


def test_综合自书名号_仍按转述解析():
    r = P.resolve("玻纤价格企稳，综合自《建材月报》。", C(A), as_of=AS_OF)
    assert r.docs == [A] and not r.verbatim and r.problems == []
    r = P.resolve("玻纤价格企稳，综合自《建材周报》。", C(A), as_of=AS_OF)
    assert r.problems and r.problems[0].startswith("出处不存在：")


def test_综合空格加机构书名号_仍按转述解析():
    r = P.resolve("规模 | 综合 国信证券《建材周报》", C(A), as_of=AS_OF)
    assert r.problems and r.problems[0].startswith("出处不存在：")


def test_综合冒号后非书名号紧邻_不当转述():
    """残留 M1：「综合：…，《X》」「综合 PE 估值…，《X》」不是转述声明。"""
    for t in ("综合：行业景气上行，《十四五规划》提出支持。",
              "- 综合：需求回暖，《行业白皮书》列为重点。",
              "综合 PE 估值较低，《行业白皮书》列为重点。",
              "综合来看，《十四五规划》提出支持。"):
        r = P.resolve(t, C(A), as_of=AS_OF)
        assert r.problems == [] and r.docs == [], t


def test_综合与转述各写法_仍按转述解析():
    for t in ("综合自《建材月报》", "转述：综合 国信证券《建材月报》",
              "综合 国信证券《建材月报》", "转述 参见《建材月报》"):
        r = P.resolve(t, C(A), as_of=AS_OF)
        assert r.docs == [A] and not r.verbatim and r.problems == [], t
    r = P.resolve("转述 《建材周报》", C(A), as_of=AS_OF)
    assert r.problems and r.problems[0].startswith("出处不存在：")
