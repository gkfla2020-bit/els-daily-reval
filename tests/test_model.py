"""빠른 단위 점검: 새 엔진 = 원본 엔진, 경로 통계 캐시 = 전체 경로, 변동 분해 합, 공통 난수 정렬, 공시 조건 읽기, 3자산 상관, 달력."""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from els_daily import assets, els, engine, model  # noqa: E402

CAL = model.krx_calendar()
PRODUCTS = model.load_products(CAL)
P = next(p for p in PRODUCTS if p.spec["no"] == "31105")       # 삼성증권 31105회(코스피200 단일)
X0 = model.Inputs(k200=900.0, vkospi=40.0, div=1.2, ktb3y=3.0)
X1 = model.Inputs(k200=920.0, vkospi=42.0, div=1.25, ktb3y=3.05)
N_MAX = max(p.terms.n_steps for p in PRODUCTS)


def z_small(seed=1, k=2):
    z = engine.normals(500, N_MAX, seed)
    return z if k == 2 else np.concatenate([z, engine.normals(500, N_MAX, seed + 50)[..., :1]], axis=2)


def _orig():
    prod = els.StepDown()
    t = engine.Terms(obs_steps=tuple(prod.obs_steps), barriers=prod.barriers,
                     amounts=tuple(100 * (1 + 0.07 * (k + 1) / 2) for k in range(6)), ki=0.5, maturity_ki_free=121.0)
    return prod, t


def test_engine_matches_original_els_py():
    prod, t = _orig()
    mk = els.Market(r=0.035, q=(0.015, 0.035), vol=(0.3, 0.25), rho=0.6, quanto=(0.0, 0.006))
    m = engine.Mkt(r=0.035, q=(0.015, 0.035), vol=(0.3, 0.25), rho=0.6, quanto=(0.0, 0.006))
    z = els.normals(500, prod.n_steps)
    for perf, e, ki in [((1, 1), 0, False), ((0.8, 0.6), 200, False), ((0.7, 0.55), 300, True)]:
        assert els.price(prod, mk, perf, e, ki, z) == engine.price(t, m, perf, e, ki, z)


def test_path_stats_cache_equals_full_paths():
    """3자산: 캐시(평가일 값·최솟값·만기 값)로 계산한 가치 = 전체 경로로 직접 계산한 가치(비트 단위)."""
    _, t = _orig()
    z = np.concatenate([engine.normals(500, t.n_steps, 3), engine.normals(500, t.n_steps, 53)[..., :1]], axis=2)
    m = engine.Mkt(r=0.03, q=(0.01, 0.02, 0.03), vol=(0.3, 0.2, 0.25), corr=((1, .5, .4), (.5, 1, .6), (.4, .6, 1)),
                   quanto=(0.0, 0.004, 0.005), rf=(0.03, 0.04, 0.01))
    perf0 = (0.9, 0.95, 1.05)
    paths = engine.simulate(perf0, m, z, 1 / 252)
    worst = paths.min(axis=2)
    pv = np.zeros(len(worst))
    alive = np.ones(len(worst), dtype=bool)
    for s, b, a in zip(t.obs_steps, t.barriers, t.amounts):
        hit = alive & (worst[:, s - 1] >= b - 1e-12)
        pv[hit] = a * np.exp(-m.r * s / 252)
        alive &= ~hit
    ki = worst.min(axis=1) < t.ki - 1e-12
    T = t.n_steps / 252
    pv[alive & ~ki] = t.maturity_ki_free * np.exp(-m.r * T)
    pv[alive & ki] = 100 * worst[alive & ki, -1] * np.exp(-m.r * T)
    assert engine.price(t, m, perf0, 0, False, z)[0] == float(pv.mean())


def test_three_asset_correlation():
    m = engine.Mkt(r=0.03, q=(0, 0, 0), vol=(0.2, 0.2, 0.2), corr=((1, .5, .3), (.5, 1, .7), (.3, .7, 1)))
    lr = np.diff(np.log(engine.simulate((1, 1, 1), m, z_small(5, 3)[:, :252, :], 1 / 252)), axis=1).reshape(-1, 3)
    assert np.max(np.abs(np.corrcoef(lr.T) - np.array(m.corr))) < 0.02


def test_dart_terms_loaded():
    s = P.spec
    assert s["no"] == "31105" and s["initial_date"] == "2026-06-25" and s["ki"] == 0.2
    assert P.terms.barriers[0] == 0.95 and P.terms.amounts[0] == 103.75 and P.terms.amounts[-1] == 145.0
    assert len(P.obs_dates) == 12 and P.obs_dates[-1] == "2029-06-25"
    assert all(CAL.isBusinessDay(model.qd(d)) for p in PRODUCTS for d in p.obs_dates)


def test_asset_names_resolve():
    assert assets.resolve("S&P500")["yahoo"] == "^GSPC" and assets.resolve("NVIDIA(NVDA UW)")["yahoo"] == "NVDA"
    assert assets.resolve("에스케이하이닉스보통주")["name"] == "SK하이닉스" and assets.resolve("모르는 자산") is None


def test_calendar_uses_krx_holidays():
    assert not CAL.isBusinessDay(model.qd("2026-06-03"))   # 지방선거일(거래소 발표 휴장일)


def test_attribution_sums_to_total_change():
    pr = engine.Pricer(P.terms, z_small())
    a = model.attribution(pr, P, X0, 100, False, X1, 101, False)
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
        pz, pz2 = engine.Pricer(P.terms, z_small(s)), engine.Pricer(P.terms, z_small(100 + s))
        v0 = model.value(pz, P, X0, 100, False)[0]
        same.append(model.value(pz, P, X1, 101, False)[0] - v0)
        indep.append(model.value(pz2, P, X1, 101, False)[0] - v0)
    assert np.std(same) < 0.5 * np.std(indep)


def test_replay_matches_recorded_states():
    """나중에 추가된 상품의 상태 복원(replay_state) = 날짜별로 이어 붙인 기록의 낙인·조기상환."""
    import run_daily as rd
    h = [x for x in rd.load_history() if x["status"] == "완료"]
    if len(h) < 30:
        return
    last = h[-1]
    mh = rd.data.MarketHistory.__new__(rd.data.MarketHistory)
    mh.k200 = {x["date"]: {"close": x["inputs"]["k200"]} for x in h}
    mh.px = {}
    for x in h:
        for nm, a in x["inputs"].get("ext", {}).items():
            mh.px.setdefault(nm, {})[a["asof"]] = a["spot"]
    for p in PRODUCTS[:60]:
        r = last["products"].get(p.id)
        if not r or p.initial_date < h[0]["date"]:
            continue
        st = rd.replay_state(p, mh, CAL, last["date"])
        assert st["ki_hit"] == r["state"]["ki_hit"]
        assert (st["redeemed"] or {}).get("date") == (r["state"]["redeemed"] or {}).get("date")
