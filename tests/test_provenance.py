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


# ── 资料编号〔D:…〕〔年报·…〕（spec 2026-12-06 出处编号）──────────────

from ir_agent.sources.external import Corpus, Document, Tier  # noqa: E402


def _doc(doc_id, title, text, pub=date(2026, 5, 4), publisher="电器杂志", tier=Tier.MEDIA):
    return Document(doc_id=doc_id, url=f"https://x.com/{doc_id}", title=title,
                    publisher=publisher, tier=tier, published=pub, retrieved=AS_OF, text=text)


G = _doc("ow_0e344a608a8b", "空调行业竞争格局", "格力空调市占率保持行业第一，渠道改革持续推进")
H = _doc("ann_7b21c9d0aa11", "2025年年度报告摘要", "公司营业收入同比增长", publisher="格力电器",
         tier=Tier.COMPANY, pub=date(2026, 4, 30))
LATE = _doc("ow_99aa11bb22cc", "下半年展望", "下半年需求回暖", pub=date(2027, 1, 1))
SECS = {"核心竞争力分析": "公司坚持自主创新，掌握核心科技",
        "所处行业情况（管理层自述）": "家电行业进入存量竞争阶段",
        "未来发展的讨论与分析": "公司将继续推进多元化"}


def _corpus(*docs):
    c = Corpus(as_of=AS_OF)
    c.docs.extend(docs)          # 直接放入：晚于研究时点的文档用来测时点核对
    return c


def test_编号精确命中_逐字可核():
    r = P.resolve("「格力空调市占率保持行业第一」〔D:0e344a〕", _corpus(G, H), as_of=AS_OF)
    assert r.docs == [G] and r.verbatim and r.problems == []


def test_编号不存在_给最接近():
    r = P.resolve("「格力空调市占率保持行业第一」〔D:ffffff〕", _corpus(G, H), as_of=AS_OF)
    assert r.docs == [] and len(r.problems) == 1
    assert r.problems[0].startswith("出处不存在：〔D:ffffff〕（最接近：〔D:")


def test_编号文档晚于研究时点():
    r = P.resolve("「下半年需求回暖」〔D:99aa11〕", _corpus(G, LATE), as_of=AS_OF)
    assert r.problems and r.problems[0].startswith("出处晚于研究时点：")


def test_括号与冒号宽松():
    for s in ("「格力空调市占率保持行业第一」[D:0e344a]",
              "「格力空调市占率保持行业第一」【D：0e344a】",
              "「格力空调市占率保持行业第一」（D:0e344a）",
              "「格力空调市占率保持行业第一」(D：0e344a)",
              "「格力空调市占率保持行业第一」——〔D:0e344a〕"):
        r = P.resolve(s, _corpus(G, H), as_of=AS_OF)
        assert r.docs == [G] and r.verbatim and r.problems == [], s


def test_多抄少抄一位_唯一前缀命中():
    for s in ("〔D:0e344a6〕", "〔D:0e344〕"):
        r = P.resolve(f"「格力空调市占率保持行业第一」{s}", _corpus(G, H), as_of=AS_OF)
        assert r.docs == [G] and r.problems == [], s
    r = P.resolve("「格力空调市占率保持行业第一」〔D:0e34〕", _corpus(G, H), as_of=AS_OF)
    assert r.docs == [] and r.problems[0].startswith("出处不存在：〔D:0e34〕")
    # 前缀不唯一：两篇都以 0e344 开头 → 不存在
    G2 = _doc("ow_0e344b000000", "另一篇", "别的内容")
    r = P.resolve("「格力空调市占率保持行业第一」〔D:0e344〕", _corpus(G, G2), as_of=AS_OF)
    assert r.docs == [] and r.problems[0].startswith("出处不存在：")


def test_年报章节编号_含全角括号与前缀():
    r = P.resolve("「家电行业进入存量竞争阶段」〔年报·所处行业情况（管理层自述）〕",
                  _corpus(G), as_of=AS_OF, sections=SECS)
    assert r.problems == [] and r.verbatim and len(r.docs) == 1
    assert r.docs[0].text == SECS["所处行业情况（管理层自述）"]
    r = P.resolve("「家电行业进入存量竞争阶段」〔年报·所处行业情况〕",
                  _corpus(G), as_of=AS_OF, sections=SECS)
    assert r.problems == [] and r.verbatim
    r = P.resolve("「公司坚持自主创新」【年报·核心竞争力分析】", _corpus(G), as_of=AS_OF, sections=SECS)
    assert r.problems == [] and r.verbatim
    r = P.resolve("「公司坚持自主创新」〔年报·核心竞争力〕", _corpus(G), as_of=AS_OF, sections=SECS)
    assert r.problems == [] and r.verbatim                    # 少写一截：唯一前缀
    r = P.resolve("「公司坚持自主创新」〔年报·竞争优势〕", _corpus(G), as_of=AS_OF, sections=SECS)
    assert r.docs == [] and r.problems[0].startswith("出处不存在：〔年报·竞争优势〕")
    # us：10-K 章节
    r = P.resolve("「公司坚持自主创新」〔10-K·核心竞争力分析〕", _corpus(G), as_of=AS_OF,
                  sections=SECS, annual_tag="10-K")
    assert r.problems == [] and r.verbatim


def test_年报整份编号():
    r = P.resolve("「全年收入增长」〔年报〕", _corpus(G), annual="全年收入增长 12%", as_of=AS_OF)
    assert r.problems == [] and r.verbatim and r.docs[0].text == "全年收入增长 12%"
    r = P.resolve("「全年收入增长」〔10-K〕", _corpus(G), annual="全年收入增长 12%", as_of=AS_OF,
                  annual_tag="10-K")
    assert r.problems == [] and r.verbatim


def test_格力实跑原句_旧写法仍判不存在但提示编号():
    s = "「公司坚持自主创新，掌握核心科技」——年报·核心竞争力分析"
    r = P.resolve(s, _corpus(G, H), annual="", as_of=AS_OF)
    assert r.docs == [] and len(r.problems) == 1
    p = r.problems[0]
    assert p.startswith("出处不存在：年报·核心竞争力分析——出处须写资料编号（如〔D:")
    ex = p.split("（如", 1)[1].split("）", 1)[0]
    assert ex in {f"〔{k}〕" for k in _corpus(G, H).ref_ids()}      # 示例是本库真实编号
    # 有章节表时给出可照抄的章节编号
    r = P.resolve(s, _corpus(G, H), annual="", as_of=AS_OF, sections=SECS)
    assert r.problems[0].startswith("出处不存在：") and "出处须写资料编号" in r.problems[0]
    assert "最接近：〔年报·核心竞争力分析〕" in r.problems[0]
    # 旧写法写错标题：最接近给编号而不是标题
    r = P.resolve("「随便」——电器杂志《空调行业竞争格局分析》", _corpus(G, H), as_of=AS_OF)
    assert "出处须写资料编号" in r.problems[0] and "最接近：〔D:0e344a〕" in r.problems[0]


def test_一句里编号与旧写法并存():
    s = "「格力空调市占率保持行业第一」〔D:0e344a〕；「全年收入增长」——年报"
    r = P.resolve(s, _corpus(G, H), annual="全年收入增长 12%", as_of=AS_OF)
    assert r.problems == [] and r.verbatim and len(r.docs) == 2 and r.docs[0] is G
    s = "「格力空调市占率保持行业第一」〔D:ffffff〕；「随便」——《不存在的东西》"
    r = P.resolve(s, _corpus(G, H), as_of=AS_OF)
    assert len(r.problems) == 2 and all(p.startswith("出处不存在：") for p in r.problems)
    assert not r.verbatim


def test_转述后跟多个编号():
    r = P.resolve("渠道改革推进、营收增长，转述〔D:0e344a〕〔D:7b21c9〕", _corpus(G, H), as_of=AS_OF)
    assert r.docs == [G, H] and not r.verbatim and r.problems == []


def test_render_ids():
    t = P.render_ids("份额第一〔D:0e344a〕；创新〔年报·核心竞争力分析〕；〔D:ffffff〕；〔年报〕",
                     _corpus(G, H), sections_pages={"核心竞争力分析": 11})
    assert t == ("份额第一电器杂志《空调行业竞争格局》（2026-05-04）；"
                 "创新年报·核心竞争力分析（原文第 11 页）；〔D:ffffff〕；年报")
    assert P.render_ids("〔10-K·核心竞争力分析〕", _corpus(G), sections_pages={"核心竞争力分析": 0},
                        annual_tag="10-K") == "10-K·核心竞争力分析"



# ── Fix round 1 ─────────────────────────────────────────────

def test_须写编号的示例取本库真实编号():
    """I1：示例不能是写死的 0e344a —— 本库没有那篇时撰写者照抄会再判不存在。"""
    r = P.resolve("「公司坚持自主创新」——年报·核心竞争力分析", _corpus(H), as_of=AS_OF)
    assert "（如〔D:7b21c9〕）" in r.problems[0] and "0e344a" not in r.problems[0]
    # 最接近优先作示例
    r = P.resolve("「随便」——电器杂志《空调行业竞争格局分析》", _corpus(H, G), as_of=AS_OF)
    assert "（如〔D:0e344a〕），最接近：〔D:0e344a〕" in r.problems[0]
    # 只有章节表：示例取章节编号
    r = P.resolve("「随便」——《不存在》", C(A), as_of=AS_OF, sections=SECS)
    assert "（如〔年报·核心竞争力分析〕）" in r.problems[0]


def test_括号里的中文与普通缩写不当编号():
    """I2：D 编号本体只认 ASCII、D 必须大写、URL 里的 (D:x) 不算。"""
    for t in ("「毛利率提升（D：同比口径）」", "「营收增长（d:不含汇兑影响）」",
              "「情景 D：悲观（D:下行情景）」", "「〔D：管理层口径〕」", "「【D:附注】」",
              "营收增长（d:0e344a）"):
        assert not P.ID_RE.search(t), t
        r = P.resolve(t, _corpus(G, H), as_of=AS_OF)
        assert r.problems == [], t
    # URL 里的 (D:x) 不是编号（该 URL 本身对不上语料库，由旧写法照报，与编号无关）
    t = "详见 https://x.com/a(D:x) 的说明"
    assert not P.ID_RE.search(t)
    assert not any(q.startswith("出处不存在：(D:x)") for q in P.resolve(t, _corpus(G, H), as_of=AS_OF).problems)
    # ASCII 本体仍是编号：Segment [D:Other] 照编号核，不存在即报（不给不相干的最接近）
    r = P.resolve("Segment [D:Other] grew", _corpus(G, H), as_of=AS_OF)
    assert r.problems == ["出处不存在：[D:Other]"]
    # 美股非十六进制 doc_id 仍可用
    T = _doc("defeatbeta_TSLA_2025Q1", "Q1 call", "deliveries rose")
    E = _doc("sec8k_0001318605-25-000012", "8-K", "board approved")
    c = _corpus(T, E)
    r = P.resolve(f"「deliveries rose」〔{c.ref_of(T)}〕；「board approved」〔{c.ref_of(E)}〕", c, as_of=AS_OF)
    assert r.docs == [T, E] and r.verbatim and r.problems == []


def test_编号不存在_最接近取含引文的文档():
    """I3：最接近优先给逐字含该引文的文档；没有引文时只在公共前缀 ≥3 时按相似给，否则不给。"""
    r = P.resolve("「公司营业收入同比增长」〔D:ffffff〕", _corpus(G, H), as_of=AS_OF)
    assert r.problems == ["出处不存在：〔D:ffffff〕（最接近：〔D:7b21c9〕）"]
    r = P.resolve("营收增长〔D:ffffff〕", _corpus(G, H), as_of=AS_OF)
    assert r.problems == ["出处不存在：〔D:ffffff〕"]
    r = P.resolve("营收增长〔D:0e3ff0〕", _corpus(G, H), as_of=AS_OF)
    assert r.problems == ["出处不存在：〔D:0e3ff0〕（最接近：〔D:0e344a〕）"]


def test_编号在标题后或引文前_仍归该引文():
    """I4：「…」——出版方《标题》〔D:…〕、据〔D:…〕，「…」 —— 编号归引文，只解析一次、逐字可核。"""
    for s in ("「格力空调市占率保持行业第一」——电器杂志《空调行业竞争格局》〔D:0e344a〕",
              "据〔D:0e344a〕，「格力空调市占率保持行业第一」",
              "〔D:0e344a〕：「格力空调市占率保持行业第一」"):
        r = P.resolve(s, _corpus(G, H), as_of=AS_OF)
        assert r.docs == [G] and r.verbatim and r.problems == [], s
    # 引文后自带编号时，前面的编号不抢它
    r = P.resolve("〔D:7b21c9〕，「格力空调市占率保持行业第一」〔D:0e344a〕", _corpus(G, H), as_of=AS_OF)
    assert r.docs == [H, G] and r.problems == [] and not r.verbatim


# ── Fix round 2 ─────────────────────────────────────────────

def test_后面分句的编号不抢带旧写法出处的引文():
    """「…」——出处，另一分句〔D:…〕：编号只认紧跟引文的一个出处短语；分句里的旧写法出处照常核，
    编造的标题/URL 仍判出处不存在。"""
    for s in ("「瞎编的话」——电器杂志《不存在的刊》，营收增长〔D:7b21c9〕",
              "「格力空调市占率保持行业第一」——https://bad.com/z，说明渠道改革〔D:7b21c9〕"):
        r = P.resolve(s, _corpus(G, H), as_of=AS_OF)
        assert any(p.startswith("出处不存在：") for p in r.problems), s
        assert H in r.docs and not r.verbatim, s
    # 标题编造、但引文逐字在 G 里：旧写法本来就退回逐字反查、认作 G（Task 2 之前 328a944 同样
    # 无问题）。要点是旧写法出处重新被解析 —— G 进 docs，而不是被编号剪掉只剩 H。
    r = P.resolve("「格力空调市占率保持行业第一」——电器杂志《不存在的刊》，同时营收增长〔D:7b21c9〕",
                  _corpus(G, H), as_of=AS_OF)
    assert H in r.docs and G in r.docs and not r.verbatim


# ── 终审 I2：畸形编号不再静默放过 ─────────────────────────────

QG = "「格力空调市占率保持行业第一」"


def test_一个括号里多个编号_逐个核对():
    for s in ("转述〔D:0e344a、D:7b21c9〕", "转述〔D:0e344a；D:7b21c9〕", "转述〔D:0e344a, D:7b21c9〕"):
        r = P.resolve(s, _corpus(G, H), as_of=AS_OF)
        assert r.docs == [G, H] and r.problems == [], s
    r = P.resolve("转述〔D:0e344a、D:ffffff〕", _corpus(G, H), as_of=AS_OF)
    assert r.docs == [G] and len(r.problems) == 1
    assert r.problems[0].startswith("出处不存在：") and "D:ffffff" in r.problems[0]


def test_编号后带注记_编号照核_注记忽略():
    for s in ("〔D:0e344a，第3页〕", "〔D:0e344a 国信转述〕", "〔D:0e344a；电器杂志转述〕"):
        r = P.resolve(QG + s, _corpus(G, H), as_of=AS_OF)
        assert r.docs == [G] and r.verbatim and r.problems == [], s
    # 编造的编号带注记：不能静默放过
    r = P.resolve("「编造的引文」〔D:ffffff，第3页〕", _corpus(G, H), as_of=AS_OF)
    assert r.docs == [] and r.problems and r.problems[0].startswith("出处不存在：")
    # 格力实跑审核者写法
    r = P.resolve("「编造的引文」〔D:AP20261101，国信转述产业在线〕", _corpus(G, H), as_of=AS_OF)
    assert r.problems and r.problems[0].startswith("出处不存在：")


def test_章节分隔符宽松_方括号章节():
    q = "「公司坚持自主创新」"
    for s in ("〔年报：核心竞争力分析〕", "〔年报:核心竞争力分析〕", "〔年报-核心竞争力分析〕",
              "【年报：核心竞争力分析】", "[年报·核心竞争力分析]", "〔年报·核心竞争力分析，第3页〕"):
        r = P.resolve(q + s, _corpus(G), as_of=AS_OF, sections=SECS)
        assert r.problems == [] and r.verbatim and len(r.docs) == 1, s
    for s in ("〔10-K-核心竞争力分析〕", "〔10-K：核心竞争力分析〕", "[10-K·核心竞争力分析]"):
        r = P.resolve(q + s, _corpus(G), as_of=AS_OF, sections=SECS, annual_tag="10-K")
        assert r.problems == [] and r.verbatim, s
    r = P.resolve(q + "〔年报：竞争优势〕", _corpus(G), as_of=AS_OF, sections=SECS)
    assert r.docs == [] and r.problems[0].startswith("出处不存在：")


def test_小写d编号_按D解析():
    """裁定：〔〕里的小写 d: 按 D: 解析（编号本体仍精确）；（d:…）等其他括号仍不是编号。"""
    r = P.resolve(QG + "〔d:0e344a〕", _corpus(G, H), as_of=AS_OF)
    assert r.docs == [G] and r.verbatim and r.problems == []
    r = P.resolve(QG + "〔d:ffffff〕", _corpus(G, H), as_of=AS_OF)
    assert r.problems and r.problems[0].startswith("出处不存在：")


def test_括号里D冒号开头却解析不出编号_判出处不存在并提示编号():
    for s in ("〔D：国信证券〕", "〔D:〕", "〔d：产业在线〕"):
        r = P.resolve(QG + s, _corpus(G, H), as_of=AS_OF)
        assert any(p.startswith(f"出处不存在：{s}——出处须写资料编号（如〔D:") for p in r.problems), (s, r.problems)
    # 引文里的〔D：…〕是原文，不是出处（既有钉子）
    r = P.resolve("「〔D：管理层口径〕」", _corpus(G, H), as_of=AS_OF)
    assert r.problems == []


def test_render_畸形编号_逐个渲染_保留注记():
    c = _corpus(G, H)
    g = "电器杂志《空调行业竞争格局》（2026-05-04）"
    h = "格力电器《2025年年度报告摘要》（2026-04-30）"
    assert P.render_ids("转述〔D:0e344a、D:7b21c9〕", c) == f"转述{g}、{h}"
    assert P.render_ids("〔D:0e344a，第3页〕", c) == f"{g}，第3页"
    assert P.render_ids("〔d:0e344a〕", c) == g
    pages = {"核心竞争力分析": 11}
    for s in ("[年报·核心竞争力分析]", "〔年报：核心竞争力分析〕", "【年报-核心竞争力分析】"):
        assert P.render_ids(s, c, sections_pages=pages) == "年报·核心竞争力分析（原文第 11 页）", s
    # 认不出的照旧原样保留
    assert P.render_ids("〔D:ffffff，第3页〕", c) == "〔D:ffffff，第3页〕"
    assert P.render_ids_prose(QG + "〔D:0e344a，第3页〕", c) == f"{QG}——{g}，第3页"


# ── 终审 I4：编号不再掩盖同一转述里的旧写法出处 ──────────────────

def test_转述编号后跟编造标题_仍判出处不存在():
    for s in ("转述〔D:0e344a〕、电器杂志《不存在的刊物》", "转述〔D:0e344a〕《不存在的刊物》"):
        r = P.resolve(s, _corpus(G, H), as_of=AS_OF)
        assert G in r.docs and any(p.startswith("出处不存在：") for p in r.problems), s
    # 标题真实：不报问题、同一篇不重复记
    r = P.resolve("转述〔D:0e344a〕电器杂志《空调行业竞争格局》", _corpus(G, H), as_of=AS_OF)
    assert r.docs == [G] and r.problems == []


def test_引文带标签仍逐字可核():
    """引号里多写了 ⟨⟩ 标签：逐字查找前先去掉，不因标签判成非逐字（spec 2026-12-07）。"""
    g = _doc("ow_0e344a608a8b", "空调行业竞争格局", "格力空调毛利率29.9%，市占率保持行业第一")
    r = P.resolve("「毛利率⟨29.9%⟩」〔D:0e344a〕", _corpus(g), as_of=AS_OF)
    assert r.problems == [] and r.verbatim
    r = P.resolve("「毛利率〈29.9%〉」〔D:0e344a〕", _corpus(g), as_of=AS_OF)
    assert r.verbatim


def test_规范化去数字标签_终审I6():
    from ir_agent.sources.external import norm
    assert norm("名义产能约120万吨，同比增长⟨35%⟩") == norm("名义产能约120万吨，同比增长35%")
    assert norm("同比增长<35%>") == norm("同比增长35%")


def test_中文doc_id文档_编号命中_逐字可核():
    """格力阶段② 实跑：〔D:f_内销…_91〕 被切成 D:f_ 判不存在（最接近却是它自己）。"""
    F = _doc("web_f_内销板块同口径出货量同比增速_不含价格与结构_91", "空调内销出货", "11月家用空调内销出货同比下降")
    c = _corpus(G, F)
    r = P.resolve(f"「11月家用空调内销出货同比下降」〔{c.ref_of(F)}〕", c, as_of=AS_OF)
    assert r.docs == [F] and r.verbatim and r.problems == []
