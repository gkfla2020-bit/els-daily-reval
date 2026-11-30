"""빠른 단위 점검: 새 엔진 = 원본 엔진, 변동 분해 합, 공통 난수 정렬, 공시 조건 읽기, 달력."""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from els_daily import els, engine, model  # noqa: E402

CAL = model.krx_calendar()
PRODUCTS = model.load_products(CAL)
P = next(p for p in PRODUCTS if p.spec["no"] == "31105")       # 삼성증권 31105회
X0 = model.Inputs(k200=900.0, vkospi=40.0, div=1.2, ktb3y=3.0)
X1 = model.Inputs(k200=920.0, vkospi=42.0, div=1.25, ktb3y=3.05)


def z_small(seed=1):
    return engine.normals(500, max(p.terms.n_steps for p in PRODUCTS), seed)


def test_engine_matches_original_els_py():
    prod = els.StepDown()
    mk = els.Market(r=0.035, q=(0.015, 0.035), vol=(0.3, 0.25), rho=0.6, quanto=(0.0, 0.006))
    t = engine.Terms(obs_steps=tuple(prod.obs_steps), barriers=prod.barriers,
                     amounts=tuple(100 * (1 + 0.07 * (k + 1) / 2) for k in range(6)), ki=0.5, maturity_ki_free=121.0)
    m = engine.Mkt(r=0.035, q=(0.015, 0.035), vol=(0.3, 0.25), rho=0.6, quanto=(0.0, 0.006))
    z = els.normals(500, prod.n_steps)
    for perf, e, ki in [((1, 1), 0, False), ((0.8, 0.6), 200, False), ((0.7, 0.55), 300, True)]:
        assert els.price(prod, mk, perf, e, ki, z) == engine.price(t, m, perf, e, ki, z)


def test_dart_terms_loaded():
    s = P.spec
    assert s["no"] == "31105" and s["initial_date"] == "2026-06-25" and s["ki"] == 0.2
    assert P.terms.barriers[0] == 0.95 and P.terms.amounts[0] == 103.75 and P.terms.amounts[-1] == 145.0
    assert len(P.obs_dates) == 12 and P.obs_dates[-1] == "2029-06-25"
    assert all(CAL.isBusinessDay(model.qd(d)) for p in PRODUCTS for d in p.obs_dates)


def test_calendar_uses_krx_holidays():
    assert not CAL.isBusinessDay(model.qd("2026-06-03"))   # 지방선거일(거래소 발표 휴장일)


def test_attribution_sums_to_total_change():
    a = model.attribution(P, X0, 100, False, X1, 101, False, z_small())
    assert abs((a["today"] - a["prev"]) - (a["underlying"] + a["vol"] + a["rate"] + a["time"])) < 1e-12


def test_time_shift_reuses_shocks_by_date():
    """하루 지난 평가는 '내일 이후' 충격을 그대로 다시 쓴다: 오늘 경로 = 어제 경로를 하루 미룬 것."""
    z = z_small()
    m = X1.market()
    yday = engine.simulate((1.0,), m, z[:, 10:P.terms.n_steps, :], 1 / 252)
    today = engine.simulate((1.0,), m, z[:, 11:P.terms.n_steps, :], 1 / 252)
    np.testing.assert_allclose(today, yday[:, 1:, :] / yday[:, :1, :], rtol=1e-6)


def test_common_numbers_reduce_noise():
    same, indep = [], []
    for s in range(1, 9):
        z, z2 = z_small(s), z_small(100 + s)
        v0 = model.value(P, X0, 100, False, z)[0]
        same.append(model.value(P, X1, 101, False, z)[0] - v0)
        indep.append(model.value(P, X1, 101, False, z2)[0] - v0)
    assert np.std(same) < 0.5 * np.std(indep)
