"""실제 공시 조건을 그대로 넣을 수 있게 넓힌 스텝다운 ELS 몬테카를로 엔진(기초자산 1~3개, worst-of).

els.py(ELS 헤지 프로젝트 원본)와의 관계:
- 경로 생성(상관 GBM, 하루 1단계, antithetic)과 난수는 els.py와 같다. 기초자산 2개면 els.py와 같은 식으로 상관을 만든다.
- 지급 구조만 넓혔다: 평가일마다 상환 조건과 상환 금액을 공시 그대로 넣고, 낙인이 없는 상품도 다룬다.
- tests/가 '원본과 같은 조건'일 때 els.price와 값이 정확히 같은지 확인한다.

속도를 위한 경로 통계 캐시(PathStats):
- 경로는 S_i(t) = S_i(0) × G_i(t)이고 G는 시장(금리·배당·변동성·상관)과 난수에만 달려 있다.
- 지급액은 평가일의 worst = min_i S_i(t_k), 낙인 판정 min_t min_i S_i(t) = min_i S_i(0)·min_t G_i(t), 만기 worst만 본다.
- 그래서 G_i의 평가일 값·경로 최솟값·만기 값만 기초자산별로 저장하면, 기초자산 수준만 바꾼 재평가(delta·gamma·cross gamma, 기초자산 효과)는
  경로를 다시 만들지 않고 곧바로 계산된다. 양수 곱셈은 부동소수 반올림에서도 순서를 지키므로 값은 전체 경로로 계산한 것과 비트 단위로 같다.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np

from . import els


@dataclass(frozen=True)
class Terms:
    """경로 계산에 필요한 조건. 수준은 모두 '최초 기준가 대비 비율'(1.0 = 100%), 금액은 원금 100 기준."""
    obs_steps: tuple           # 각 평가일이 최초기준가격 결정일 후 몇 번째 영업일인지. 마지막 = 만기평가일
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
    rho: float = 0.0           # 두 기초자산 상관(기초자산이 2개일 때)
    quanto: tuple = ()         # 기초자산별 퀀토 조정 ρ(자산, 원화환율) × σ_자산 × σ_환율 (vega 계산 때 σ_자산에 비례해 같이 움직임)
    corr: tuple = ()           # 기초자산이 3개 이상일 때 상관행렬(튜플의 튜플)
    rf: tuple = ()             # 기초자산별 성장 금리(해외 자산은 그 통화의 단기금리). 비어 있으면 r

    @property
    def n(self) -> int:
        return len(self.vol)

    def adj(self) -> tuple:
        """드리프트에서 빼는 값 = 퀀토 조정 + (원화 금리 − 그 통화 금리). 성장률 = r − q − adj = rf − q − 퀀토."""
        qa = self.quanto or (0.0,) * self.n
        if not self.rf:
            return tuple(qa)
        return tuple(a + (self.r - f) for a, f in zip(qa, self.rf))

    def as_els(self) -> els.Market:
        return els.Market(r=self.r, q=tuple(self.q), vol=tuple(self.vol), rho=self.rho, quanto=self.adj())


def normals(n_pairs: int, n_steps: int, seed: int) -> np.ndarray:
    """els.normals와 같은 난수(마지막 축 2개). 기초자산이 1개인 상품은 첫 번째 축만 쓴다."""
    return els.normals(n_pairs, n_steps, seed)


def _shocks(m: Mkt, z: np.ndarray) -> list:
    """기초자산별 상관된 정규충격. 2개는 els.py와 같은 식, 3개 이상은 촐레스키 분해."""
    if m.n == 1:
        return [z[..., 0]]
    if m.n == 2:
        return [z[..., 0], m.rho * z[..., 0] + np.sqrt(1 - m.rho ** 2) * z[..., 1]]
    L = np.linalg.cholesky(np.array(m.corr, dtype=np.float64))
    return [sum(L[i, j] * z[..., j] for j in range(i + 1)) for i in range(m.n)]


def _drift(m: Mkt, i: int) -> float:
    """연 드리프트(위험중립, 원화 지급). 해외 자산은 rf − q − 퀀토, 국내는 r − q − 퀀토(els.py와 같은 식)."""
    if m.rf:
        qa = m.quanto[i] if m.quanto else 0.0
        return m.rf[i] - m.q[i] - qa
    return m.r - m.q[i] - (m.quanto[i] if m.quanto else 0.0)


def _growth(m: Mkt, e: np.ndarray, i: int, dt: float) -> np.ndarray:
    """G_i(t) = exp(누적 로그수익률). els.simulate와 같은 식(perf0 = 1)."""
    drift = (_drift(m, i) - 0.5 * m.vol[i] ** 2) * dt
    return 1.0 * np.exp(np.cumsum(drift + m.vol[i] * np.sqrt(dt) * e, axis=1))


def simulate(perf0, m: Mkt, z: np.ndarray, dt: float) -> np.ndarray:
    """현재 비율 perf0에서 시작한 경로 (n_paths, n_steps, n). 점검(해석해 대조·상관)에 쓴다."""
    if m.n == 2 and not m.rf:
        return els.simulate(perf0, m.as_els(), z, dt)
    es = _shocks(m, z)
    out = np.empty(z.shape[:2] + (m.n,), dtype=np.float64)
    for i, e in enumerate(es):
        out[..., i] = perf0[i] * _growth(m, e, i, dt)[...]
    return out


@dataclass
class PathStats:
    obs: dict                  # 평가 step → (n_paths, n) G 값
    gmin: np.ndarray           # (n_paths, n) 남은 기간 G의 최솟값
    gfin: np.ndarray           # (n_paths, n) 만기 G


def _asset_key(m: Mkt, i: int) -> tuple:
    """기초자산 i의 G_i를 결정하는 값: 드리프트, 변동성, 상관(충격을 만드는 행렬)."""
    shock = (m.rho,) if m.n == 2 else (m.corr if m.n >= 3 else ())
    return (i, m.n, _drift(m, i), m.vol[i], shock)


def _shock(m: Mkt, z: np.ndarray, i: int) -> np.ndarray:
    """기초자산 i의 충격만 만든다(_shocks와 같은 식)."""
    if m.n == 1 or i == 0 and m.n == 2:
        return z[..., 0]
    if m.n == 2:
        return m.rho * z[..., 0] + np.sqrt(1 - m.rho ** 2) * z[..., 1]
    L = np.linalg.cholesky(np.array(m.corr, dtype=np.float64))
    return sum(L[i, j] * z[..., j] for j in range(i + 1))


def _asset_stats(t: Terms, m: Mkt, i: int, elapsed: int, z: np.ndarray) -> tuple:
    """G_i의 평가일 값·최솟값·만기 값. exp는 단조 증가라 min_t exp(c_t) = exp(min_t c_t):
    누적합(로그)에서 필요한 열만 exp를 취해, 전체 경로를 만든 것과 같은 값을 적은 계산으로 얻는다."""
    dt = 1 / t.steps_per_year
    rem = t.n_steps - elapsed
    e = _shock(m, z[:, :rem, :], i)
    drift = (_drift(m, i) - 0.5 * m.vol[i] ** 2) * dt
    c = np.cumsum(drift + m.vol[i] * np.sqrt(dt) * e, axis=1)
    obs = {s: np.exp(c[:, s - elapsed - 1]) for s in t.obs_steps if s > elapsed}
    return obs, np.exp(c.min(axis=1)), np.exp(c[:, -1])


def _assemble(parts: list) -> PathStats:
    obs = {s: np.stack([p[0][s] for p in parts], axis=1) for s in parts[0][0]}
    return PathStats(obs, np.stack([p[1] for p in parts], axis=1), np.stack([p[2] for p in parts], axis=1))


def path_stats(t: Terms, m: Mkt, elapsed: int, z: np.ndarray) -> PathStats:
    """z는 이미 elapsed만큼 잘린 난수."""
    return _assemble([_asset_stats(t, m, i, elapsed, z) for i in range(m.n)])


def pv_from_stats(t: Terms, r: float, st: PathStats, perf0, elapsed: int, ki_hit: bool):
    """경로별 현재가치와 결과(k: k번째 평가일 상환, 99: 만기 낙인 없음, 100: 만기 손실)."""
    dt = 1 / t.steps_per_year
    p = np.asarray(perf0, dtype=np.float64)
    n = st.gfin.shape[0]
    pv = np.zeros(n)
    outcome = np.full(n, -1)
    alive = np.ones(n, dtype=bool)
    for k, (s, b, a) in enumerate(zip(t.obs_steps, t.barriers, t.amounts)):
        if s <= elapsed:
            continue
        w = (st.obs[s] * p).min(axis=1)
        hit = alive & (w >= b - 1e-12)
        pv[hit] = a * np.exp(-r * (s - elapsed) * dt)
        outcome[hit] = k
        alive &= ~hit
    T = (t.n_steps - elapsed) * dt
    if t.ki is None:
        ki = np.ones(n, dtype=bool)                 # 낙인이 없는 상품: 마지막 조건 미달이면 곧바로 손실 구간
    else:
        ki = ki_hit | ((st.gmin * p).min(axis=1) < t.ki - 1e-12)
    free = alive & ~ki
    loss = alive & ki
    pv[free] = t.maturity_ki_free * np.exp(-r * T)
    outcome[free] = 99
    fin = (st.gfin * p).min(axis=1)
    pv[loss] = t.notional * fin[loss] * np.exp(-r * T)
    outcome[loss] = 100
    return pv, outcome, fin


def _summ(pv: np.ndarray) -> tuple[float, float]:
    half = len(pv) // 2
    pair = 0.5 * (pv[:half] + pv[half:])
    return float(pv.mean()), float(pair.std(ddof=1) / np.sqrt(half))


def price(t: Terms, m: Mkt, perf0, elapsed: int, ki_hit: bool, z: np.ndarray) -> tuple[float, float]:
    """z는 이미 elapsed만큼 잘린 난수."""
    return _summ(pv_from_stats(t, m.r, path_stats(t, m, elapsed, z), perf0, elapsed, ki_hit)[0])


class Pricer:
    """상품 하나를 여러 번 재평가할 때 경로 통계를 기초자산 단위로 한 번만 만든다. z_abs는 결정일 기준 전체 난수.
    예: vega_i는 기초자산 i의 경로만 다시 만들고, 해외 자산 상품의 원화 rho는 할인만 바뀌어 경로를 다시 만들지 않는다."""

    def __init__(self, t: Terms, z_abs: np.ndarray):
        self.t, self.z, self.cache, self.sims = t, z_abs, {}, 0

    def stats(self, m: Mkt, elapsed: int) -> PathStats:
        parts = []
        for i in range(m.n):
            key = (_asset_key(m, i), elapsed)
            if key not in self.cache:
                self.cache[key] = _asset_stats(self.t, m, i, elapsed, self.z[:, elapsed:, :])
                self.sims += 1
            parts.append(self.cache[key])
        return _assemble(parts)

    def price(self, m: Mkt, perf0, elapsed: int, ki_hit: bool) -> tuple[float, float]:
        return _summ(pv_from_stats(self.t, m.r, self.stats(m, elapsed), perf0, elapsed, ki_hit)[0])


def _quanto_for(m: Mkt, vol) -> tuple:
    """퀀토 조정은 변동성에 비례하므로 vega를 구할 때 같이 움직인다."""
    if not m.quanto:
        return ()
    return tuple((qa / v0 * v1) if v0 else 0.0 for qa, v0, v1 in zip(m.quanto, m.vol, vol))


def greeks(pr: Pricer, m: Mkt, perf0, elapsed: int, ki_hit: bool, h: float = 0.01, h_gamma: float = 0.05) -> dict:
    """공통 난수 그릭스(els.greeks와 같은 정의). delta ±1%, gamma ±5%, cross gamma ±5%, vega 1%p, rho 1bp, theta 하루 뒤 재평가."""
    P = lambda p=tuple(perf0), mm=m, e=elapsed: pr.price(mm, p, e, ki_hit)[0]  # noqa: E731
    v0 = P()
    n = m.n

    def bump(**kw):
        p = list(perf0)
        for i, x in kw.items():
            p[int(i[1:])] *= 1 + x
        return P(tuple(p))
    out = {"value": v0, "delta": [], "gamma": [], "vega": [], "cross": {}}
    for i in range(n):
        up, dn = bump(**{f"a{i}": h}), bump(**{f"a{i}": -h})
        out["delta"].append((up - dn) / (2 * perf0[i] * h))
        gu, gd = bump(**{f"a{i}": h_gamma}), bump(**{f"a{i}": -h_gamma})
        out["gamma"].append((gu - 2 * v0 + gd) / (perf0[i] * h_gamma) ** 2)
        vol = list(m.vol)
        vol[i] += 0.01
        out["vega"].append(P(mm=replace(m, vol=tuple(vol), quanto=_quanto_for(m, vol))) - v0)
    for i in range(n):
        for j in range(i + 1, n):
            g1, g2 = perf0[i] * h_gamma, perf0[j] * h_gamma
            pp = bump(**{f"a{i}": h_gamma, f"a{j}": h_gamma})
            pm = bump(**{f"a{i}": h_gamma, f"a{j}": -h_gamma})
            mp = bump(**{f"a{i}": -h_gamma, f"a{j}": h_gamma})
            mm_ = bump(**{f"a{i}": -h_gamma, f"a{j}": -h_gamma})
            out["cross"][f"{i}{j}"] = (pp - pm - mp + mm_) / (4 * g1 * g2)
    out["rho"] = P(mm=replace(m, r=m.r + 1e-4)) - v0   # 원화 금리 1bp(해외 자산의 성장 금리는 그대로)
    out["theta"] = (P(e=elapsed + 1) - v0) if elapsed + 1 < pr.t.n_steps else 0.0
    return out
