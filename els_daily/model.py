"""공시 조건 → 엔진 입력, 시장 입력 → 엔진 Mkt, 재평가·변동 분해·그릭스.

공통 난수 정렬: 난수 배열 Z의 열 j는 '최초기준가격 결정일 후 j+1번째 영업일'의 충격이다. 평가일에 이미 e영업일이 지났으면
Z[:, e:]를 넘긴다. 그래서 어제(e)와 오늘(e+1) 평가는 내일 이후 같은 날짜에 같은 충격을 쓰고, 두 값의 차이에는 MC 잡음이 거의 남지 않는다.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
import QuantLib as ql

from . import engine

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / "state"

SEED = 20261110            # ELS 헤지 프로젝트 노트북과 같은 시드
SEED_ALT = 20261111        # '다른 난수였다면' 비교용
N_PAIRS = 10000            # antithetic 10,000쌍 = 경로 20,000개 (표준오차 ≤ 0.5 기준을 맞추려고 10,000에서 늘림)
NEAR_KI = 0.10             # 기초자산이 낙인보다 10%p 안쪽이면 '낙인 근접'


# ── 달력 ────────────────────────────────────────────────────────────────────────
def krx_calendar() -> ql.Calendar:
    """한국거래소가 발표한 휴장일(state/krx_holidays.json)을 쓰고, 발표 전인 해는 QuantLib SouthKorea(KRX) 휴일로 채운다."""
    hol = json.loads((STATE / "krx_holidays.json").read_text(encoding="utf-8"))
    cal = ql.BespokeCalendar("KRX(발표 휴장일)")
    cal.addWeekend(ql.Saturday)
    cal.addWeekend(ql.Sunday)
    for days in hol.values():
        for s in days:
            cal.addHoliday(qd(s))
    qk = ql.SouthKorea(ql.SouthKorea.KRX)
    for y in range(2026, 2031):
        if str(y) in hol:
            continue
        d = ql.Date(1, 1, y)
        while d.year() == y:
            if d.weekday() not in (ql.Saturday, ql.Sunday) and not qk.isBusinessDay(d):
                cal.addHoliday(d)
            d += 1
    return cal


def qd(s) -> ql.Date:
    if hasattr(s, "year") and not isinstance(s, str):
        return ql.Date(s.day, s.month, s.year)
    y, m, d = map(int, s.split("-"))
    return ql.Date(d, m, y)


def iso(d: ql.Date) -> str:
    return f"{d.year():04d}-{d.month():02d}-{d.dayOfMonth():02d}"


def bdays(cal: ql.Calendar, a, b) -> int:
    """a 다음 영업일부터 b까지(포함) 영업일 수."""
    return cal.businessDaysBetween(qd(a) if isinstance(a, str) else a, qd(b) if isinstance(b, str) else b, False, True)


# ── 상품 ────────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Product:
    id: str
    short: str
    initial_date: str
    initial: float
    obs_dates: tuple           # 중간 평가일 + 만기평가일
    terms: engine.Terms
    spec: dict

    @staticmethod
    def build(spec: dict, cal: ql.Calendar) -> "Product":
        dates = tuple(spec["obs_dates"]) + (spec["final_date"],)
        steps = tuple(bdays(cal, spec["initial_date"], d) for d in dates)
        t = engine.Terms(obs_steps=steps, barriers=tuple(spec["strikes"]) + (spec["final_strike"],),
                         amounts=tuple(spec["amounts"]) + (spec["final_amount"],), ki=spec["ki"],
                         maturity_ki_free=spec["ki_free_amount"] or spec["final_amount"])
        return Product(spec["id"], spec["short"], spec["initial_date"], spec["initial"], dates, t, spec)

    @property
    def ki(self):
        return self.terms.ki

    def describe(self) -> str:
        s = self.spec
        b = "-".join(f"{x * 100:.0f}" for x in self.terms.barriers)
        return f"{s['kind']} · 상환 조건 {b} · 연 {s['annual']}"

    def cap(self) -> float:
        return max(self.terms.amounts)


def load_products(cal: ql.Calendar) -> list[Product]:
    specs = json.loads((STATE / "products.json").read_text(encoding="utf-8"))["products"]
    return [Product.build(s, cal) for s in specs]


# ── 시장 입력 ───────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Inputs:
    k200: float        # 코스피200 종가
    vkospi: float      # VKOSPI(%)
    div: float         # 코스피200 배당수익률(%)
    ktb3y: float       # 국고채 3년(%, 반기 복리)

    def r_cont(self) -> float:
        return ql.InterestRate(self.ktb3y / 100, ql.Actual365Fixed(), ql.Compounded, ql.Semiannual).equivalentRate(
            ql.Continuous, ql.Annual, 3.0).rate()

    def market(self) -> engine.Mkt:
        return engine.Mkt(r=self.r_cont(), q=(self.div / 100,), vol=(self.vkospi / 100,))


def perf(p: Product, x: Inputs) -> tuple:
    return (x.k200 / p.initial,)


def normals(n_steps: int, seed: int = SEED) -> np.ndarray:
    return engine.normals(N_PAIRS, n_steps, seed)


def value(p: Product, x: Inputs, elapsed: int, ki_hit: bool, z: np.ndarray, perf0=None) -> tuple[float, float]:
    perf0 = perf(p, x) if perf0 is None else perf0
    return engine.price(p.terms, x.market(), perf0, elapsed, ki_hit, z[:, elapsed:, :])


def greeks(p: Product, x: Inputs, elapsed: int, ki_hit: bool, z: np.ndarray) -> dict:
    return engine.greeks(p.terms, x.market(), perf(p, x), elapsed, ki_hit, z)


def greek_predict(g: dict, p: Product, x0: Inputs, x1: Inputs, days: int) -> dict:
    """전일 그릭스로 예측한 오늘 변동(테일러 근사)."""
    dp = perf(p, x1)[0] - perf(p, x0)[0]
    m0, m1 = x0.market(), x1.market()
    parts = {"delta": g["delta"][0] * dp, "gamma": 0.5 * g["gamma"][0] * dp ** 2,
             "vega": g["vega"][0] * (m1.vol[0] - m0.vol[0]) / 0.01, "rho": g["rho"] * (m1.r - m0.r) / 1e-4,
             "theta": g["theta"] * days}
    parts["total"] = sum(parts.values())
    return parts


def attribution(p: Product, x0: Inputs, e0: int, ki0: bool, x1: Inputs, e1: int, ki1: bool, z: np.ndarray) -> dict:
    """입력을 하나씩 오늘 값으로 바꿔 가며 다시 평가(같은 난수). 순서: 기초자산(+낙인 상태) → 변동성 → 금리·배당 → 시간."""
    v0, se0 = value(p, x0, e0, ki0, z)
    xa = replace(x0, k200=x1.k200)
    va = value(p, xa, e0, ki1, z)[0]
    xb = replace(xa, vkospi=x1.vkospi)
    vb = value(p, xb, e0, ki1, z)[0]
    xc = replace(xb, ktb3y=x1.ktb3y, div=x1.div)
    vc = value(p, xc, e0, ki1, z)[0]
    v1, se1 = value(p, x1, e1, ki1, z)
    return dict(prev=v0, prev_se=se0, today=v1, today_se=se1, underlying=va - v0, vol=vb - va, rate=vc - vb, time=v1 - vc)
