"""실제 공시 조건을 그대로 넣을 수 있게 넓힌 스텝다운 ELS 몬테카를로 엔진(기초자산 1개 또는 2개).

els.py(ELS 헤지 프로젝트 원본)와의 관계:
- 경로 생성(상관 GBM, 하루 1단계, antithetic)과 난수 생성은 els.py와 같다. 기초자산 2개면 els.normals·els.simulate를 그대로 쓴다.
- 지급 구조만 넓혔다: 평가일마다 상환 조건과 상환 금액을 공시 그대로 넣고, 낙인이 없는 상품(no-KI)도 다룬다.
- tests/test_engine.py가 '기초자산 2개 + 원본과 같은 조건'일 때 els.price와 값이 정확히 같은지 확인한다.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np

from . import els


@dataclass(frozen=True)
class Terms:
    """경로 계산에 필요한 조건. 수준은 모두 '최초 기준가 대비 비율'(1.0 = 100%), 금액은 원금 100 기준."""
    obs_steps: tuple           # 각 평가일이 발행(최초 기준가 결정일) 후 몇 번째 영업일인지. 마지막 = 만기평가일
    barriers: tuple            # 각 평가일 상환 조건(모든 기초자산이 이 수준 이상이면 상환)
    amounts: tuple             # 각 평가일 상환 금액
    ki: float | None           # 낙인 수준(None = 낙인 없음)
    maturity_ki_free: float    # 만기에 마지막 조건 미달이지만 낙인이 없었을 때 받는 금액
    notional: float = 100.0
    steps_per_year: int = 252

    @property
    def n_steps(self) -> int:
        return self.obs_steps[-1]


@dataclass(frozen=True)
class Mkt:
    r: float                   # 원화 할인 금리(연속 복리)
    q: tuple                   # 기초자산별 배당수익률
    vol: tuple                 # 기초자산별 변동성
    rho: float = 0.0           # 두 기초자산 상관(기초자산이 2개일 때만)
    quanto: tuple = ()         # 기초자산별 퀀토 조정 ρ(지수, 환율) × σ_지수 × σ_환율

    @property
    def n(self) -> int:
        return len(self.vol)

    def as_els(self) -> els.Market:
        return els.Market(r=self.r, q=tuple(self.q), vol=tuple(self.vol), rho=self.rho, quanto=tuple(self.quanto or (0.0,) * self.n))


def normals(n_pairs: int, n_steps: int, seed: int) -> np.ndarray:
    """els.normals와 같은 난수(마지막 축 2개). 기초자산이 1개인 상품은 첫 번째 축만 쓴다."""
    return els.normals(n_pairs, n_steps, seed)


def simulate(perf0, m: Mkt, z: np.ndarray, dt: float) -> np.ndarray:
    if m.n == 2:
        return els.simulate(perf0, m.as_els(), z, dt)
    e = z[..., 0]
    q = m.quanto[0] if m.quanto else 0.0
    drift = (m.r - m.q[0] - q - 0.5 * m.vol[0] ** 2) * dt
    return (perf0[0] * np.exp(np.cumsum(drift + m.vol[0] * np.sqrt(dt) * e, axis=1)))[..., None]


def pv_paths(t: Terms, m: Mkt, perf0, elapsed: int, ki_hit: bool, z: np.ndarray):
    """경로별 현재가치와 결과(k: k번째 평가일 상환, 99: 만기 낙인 없음, 100: 만기 손실). z는 이미 elapsed만큼 잘린 난수."""
    dt = 1 / t.steps_per_year
    rem = t.n_steps - elapsed
    paths = simulate(perf0, m, z[:, :rem, :], dt)
    worst = paths.min(axis=2)
    n = worst.shape[0]
    pv = np.zeros(n)
    outcome = np.full(n, -1)
    alive = np.ones(n, dtype=bool)
    for k, (s, b, a) in enumerate(zip(t.obs_steps, t.barriers, t.amounts)):
        if s <= elapsed:
            continue
        j = s - elapsed - 1
        hit = alive & (worst[:, j] >= b - 1e-12)
        pv[hit] = a * np.exp(-m.r * (s - elapsed) * dt)
        outcome[hit] = k
        alive &= ~hit
    T = rem * dt
    if t.ki is None:
        ki = np.ones(n, dtype=bool)                 # 낙인이 없는 상품: 마지막 조건 미달이면 곧바로 손실 구간
    else:
        ki = ki_hit | (worst.min(axis=1) < t.ki - 1e-12)
    free = alive & ~ki
    loss = alive & ki
    pv[free] = t.maturity_ki_free * np.exp(-m.r * T)
    outcome[free] = 99
    pv[loss] = t.notional * worst[loss, -1] * np.exp(-m.r * T)
    outcome[loss] = 100
    return pv, outcome, worst


def price(t: Terms, m: Mkt, perf0, elapsed: int, ki_hit: bool, z: np.ndarray) -> tuple[float, float]:
    pv, _, _ = pv_paths(t, m, perf0, elapsed, ki_hit, z)
    half = len(pv) // 2
    pair = 0.5 * (pv[:half] + pv[half:])
    return float(pv.mean()), float(pair.std(ddof=1) / np.sqrt(half))


def greeks(t: Terms, m: Mkt, perf0, elapsed: int, ki_hit: bool, z_abs: np.ndarray, h: float = 0.01, h_gamma: float = 0.05) -> dict:
    """els.greeks와 같은 정의(공통 난수, delta ±1%, gamma ±5%, vega 1%p, rho 1bp). theta는 날짜에 맞춰 정렬한 난수로 하루 뒤 재평가.
    z_abs는 발행일 기준 전체 난수."""
    z = z_abs[:, elapsed:, :]
    P = lambda p=tuple(perf0), mm=m: price(t, mm, p, elapsed, ki_hit, z)[0]  # noqa: E731
    v0 = P()
    n = m.n

    def bump(i, x):
        p = list(perf0)
        p[i] *= 1 + x
        return P(tuple(p))
    out = {"value": v0, "delta": [], "gamma": [], "vega": []}
    for i in range(n):
        up, dn = bump(i, h), bump(i, -h)
        out["delta"].append((up - dn) / (2 * perf0[i] * h))
        gu, gd = bump(i, h_gamma), bump(i, -h_gamma)
        out["gamma"].append((gu - 2 * v0 + gd) / (perf0[i] * h_gamma) ** 2)
        vol = list(m.vol)
        vol[i] += 0.01
        out["vega"].append(P(mm=replace(m, vol=tuple(vol), quanto=_quanto_for(m, vol))) - v0)
    if n == 2:
        g1, g2 = perf0[0] * h_gamma, perf0[1] * h_gamma

        def b2(a, b):
            return P((perf0[0] * (1 + a), perf0[1] * (1 + b)))
        out["cross"] = (b2(h_gamma, h_gamma) - b2(h_gamma, -h_gamma) - b2(-h_gamma, h_gamma) + b2(-h_gamma, -h_gamma)) / (4 * g1 * g2)
    else:
        out["cross"] = 0.0
    out["rho"] = P(mm=replace(m, r=m.r + 1e-4)) - v0
    out["theta"] = (price(t, m, tuple(perf0), elapsed + 1, ki_hit, z_abs[:, elapsed + 1:, :])[0] - v0) if elapsed + 1 < t.n_steps else 0.0
    return out


# 퀀토 조정은 변동성에 비례하므로 vega를 구할 때 같이 움직인다. 비율(ρ×σ_FX)은 Mkt.quanto / vol에서 되찾는다.
def _quanto_for(m: Mkt, vol) -> tuple:
    if not m.quanto:
        return ()
    return tuple((qa / v0 * v1) if v0 else 0.0 for qa, v0, v1 in zip(m.quanto, m.vol, vol))
