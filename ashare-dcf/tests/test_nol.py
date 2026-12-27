"""亏损年份不退税，亏损往后抵。"""
import numpy as np
import pytest

import nol

GEN = {nol.OPENING: 10.0, nol.CAP: 0.8, nol.YEARS: 99}


def run(profits, gen, rate=.25):
    p = nol.Pool(gen, True)
    return [float(p.tax(x, rate)) for x in profits]


def test_亏损不退税_以后先抵_每年最多八成():
    # 期初 10，第 1 年亏 100 → 可抵 110；第 2 年赚 50 抵 40；第 3 年赚 100 抵 70（剩下的全部）；第 4 年照常
    assert run([-100, 50, 100, 100], GEN) == pytest.approx([0, 10 * .25, 30 * .25, 25])


def test_五年过期():
    g = {nol.OPENING: 0, nol.CAP: 1, nol.YEARS: 5}
    assert run([-100, 0, 0, 0, 0, 0, 50], g)[-1] == 12.5          # 第 1 年的亏损到第 7 年已过期
    assert run([-100, 0, 0, 0, 0, 50], g)[-1] == 0                 # 第 6 年还能抵
    assert run([-100, -30, 0, 0, 0, 0, 50], g)[-1] == 5            # 第 2 年亏的 30 还在


def test_旧版本照旧算与数组写法一致():
    p = nol.Pool(GEN, False)
    assert p.tax(-100, .25) == -25
    a = nol.Pool(GEN, True)
    xs = np.array([[-100, 50, 100], [20, -5, 30]], dtype=float)
    got = np.array([a.tax(xs[:, k], .25) for k in range(3)]).T
    assert got == pytest.approx(np.array([run(x, GEN) for x in xs]))


def test_公式与程序一致():
    """把公式文本当 Python 算一遍，和 Pool 对照。"""
    names = {"MAX": max, "MIN": min, "IF": lambda c, a, b: a if c else b}
    for gen in (GEN, {nol.OPENING: 40, nol.CAP: 1, nol.YEARS: 2}):
        profits = [-30, 20, -10, 15, 60, 8]
        env = {f"e{i}": x for i, x in enumerate(profits, 1)}
        ref = {k: str(v) for k, v in gen.items()}
        out = []
        for t in range(1, 7):
            a, b = nol.cells(t, lambda k: f"e{k}", lambda k: f"a{k}", lambda k: f"b{k}", ref)
            env[f"a{t}"] = eval(a, names, env); env[f"b{t}"] = eval(b, names, env)
            out.append(env[f"b{t}"] * .25)
        assert out == pytest.approx(run(profits, gen))


def test_期初亏损只在上年亏损时取():
    fact = lambda v: {"units": {"USD": [{"end": "2025-12-31", "val": v}]}}
    g = {"DeferredTaxAssetsOperatingLossCarryforwards": fact(250e6)}
    assert nol.opening_us(g, "2025-12-31", 5.0, .25) == (0.0, "")
    assert nol.opening_us(g, "2025-12-31", -5.0, .25)[0] == 1000
    assert nol.opening_us(g | {"OperatingLossCarryforwards": fact(900e6)}, "2025-12-31", -5.0, .25)[0] == 900
    assert nol.opening_us({}, "2025-12-31", -5.0, .25)[0] == 0
