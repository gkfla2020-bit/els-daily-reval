"""공시 조건 → 엔진 입력, 시장 입력 → 엔진 Mkt, 재평가·변동 분해·그릭스.

공통 난수 정렬: 난수 배열 Z의 열 j는 '최초기준가격 결정일 후 j+1번째 영업일'의 충격이다. 평가일에 이미 e영업일이 지났으면
Z[:, e:]를 넘긴다. 그래서 어제(e)와 오늘(e+1) 평가는 내일 이후 같은 날짜에 같은 충격을 쓰고, 두 값의 차이에는 MC 잡음이 거의 남지 않는다.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np
import QuantLib as ql

from . import engine

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / "state"

SEED = 20261110            # ELS 헤지 프로젝트 노트북과 같은 시드
SEED_ALT = 20261111        # '다른 난수였다면' 비교용
SEED_3RD = 20261112        # 기초자산 3개 상품의 세 번째 축
N_PAIRS = 10000            # antithetic 10,000쌍 = 경로 20,000개 (표준오차 ≤ 0.5 기준을 맞추려고 10,000에서 늘림)
STEPS = 1008              # 난수 배열 길이(4년 = 1,008영업일)를 고정: 상품이 늘거나 줄어도 같은 날짜에 같은 충격(재현성)
NEAR_KI = 0.10             # 가장 많이 빠진 기초자산이 낙인보다 10%p 안쪽이면 '낙인 근접'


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
    assets: tuple              # 내부 기초자산 이름
    initial: tuple             # 기초자산별 최초기준가격
    obs_dates: tuple           # 중간 평가일 + 만기평가일
    terms: engine.Terms
    spec: dict

    @staticmethod
    def build(spec: dict, cal: ql.Calendar) -> "Product":
        # 평가일이 한국거래소 휴장일이면(해외 기초자산만 있는 상품) 다음 영업일에 판정한다 [단순화]
        dates = tuple(iso(cal.adjust(qd(d), ql.Following)) for d in list(spec["obs_dates"]) + [spec["final_date"]])
        steps = tuple(bdays(cal, spec["initial_date"], d) for d in dates)
        t = engine.Terms(obs_steps=steps, barriers=tuple(spec["strikes"]) + (spec["final_strike"],),
                         amounts=tuple(spec["amounts"]) + (spec["final_amount"],), ki=spec["ki"],
                         maturity_ki_free=spec["ki_free_amount"] or spec["final_amount"])
        assets = tuple(spec.get("assets") or ["KOSPI200"])
        init = spec["initial"] if isinstance(spec["initial"], list) else [spec["initial"]]
        return Product(spec["id"], spec["short"], spec["initial_date"], assets, tuple(init), dates, t, spec)

    @property
    def ki(self):
        return self.terms.ki

    @property
    def n(self) -> int:
        return len(self.assets)

    def describe(self) -> str:
        s = self.spec
        b = "-".join(f"{x * 100:.0f}" for x in self.terms.barriers)
        return f"{' · '.join(self.assets)} | {s['kind']} · 상환 조건 {b} · 연 {s['annual']}"

    def cap(self) -> float:
        return max(self.terms.amounts)


def load_products(cal: ql.Calendar) -> list[Product]:
    specs = json.loads((STATE / "products.json").read_text(encoding="utf-8"))["products"]
    ps = [Product.build(s, cal) for s in specs]
    long = [p.id for p in ps if p.terms.n_steps > STEPS]
    if long:
        print(f"만기가 {STEPS}영업일을 넘어 제외: {', '.join(long)}")
    return [p for p in ps if p.terms.n_steps <= STEPS]


# ── 시장 입력 ───────────────────────────────────────────────────────────────────
SPOT_KEYS, VOL_KEYS = ("spot",), ("vol",)


@dataclass(frozen=True)
class Inputs:
    k200: float        # 코스피200 종가
    vkospi: float      # VKOSPI(%)
    div: float         # 코스피200 배당수익률(%)
    ktb3y: float       # 국고채 3년(%, 반기 복리)
    ext: dict = field(default_factory=dict)    # 다른 기초자산: {이름: {spot, vol(%), div(소수), rf(%), rho_fx, vol_fx(%), ccy, asof}}
    corr: dict = field(default_factory=dict)   # {"A|B": 상관} (이름 정렬)

    def r_cont(self) -> float:
        return ql.InterestRate(self.ktb3y / 100, ql.Actual365Fixed(), ql.Compounded, ql.Semiannual).equivalentRate(
            ql.Continuous, ql.Annual, 3.0).rate()

    def market(self, p: "Product | None" = None) -> engine.Mkt:
        names = p.assets if p is not None else ("KOSPI200",)
        r = self.r_cont()
        if names == ("KOSPI200",):                       # 코스피200 단일: 예전과 같은 입력(값이 비트 단위로 같게)
            return engine.Mkt(r=r, q=(self.div / 100,), vol=(self.vkospi / 100,))
        q, vol, qa, rf = [], [], [], []
        for nm in names:
            if nm == "KOSPI200":
                q.append(self.div / 100); vol.append(self.vkospi / 100); qa.append(0.0); rf.append(r)  # noqa: E702
                continue
            a = self.ext[nm]
            v = a["vol"] / 100
            q.append(a["div"]); vol.append(v)  # noqa: E702
            if a["ccy"] == "KRW":
                qa.append(0.0); rf.append(r)  # noqa: E702
            else:
                qa.append(a["rho_fx"] * v * a["vol_fx"] / 100)
                rf.append(math.log(1 + a["rf"] / 100))
        C = corr_matrix(names, self.corr)
        if len(names) == 2:
            return engine.Mkt(r=r, q=tuple(q), vol=tuple(vol), rho=C[0][1], quanto=tuple(qa), rf=tuple(rf))
        return engine.Mkt(r=r, q=tuple(q), vol=tuple(vol), corr=C, quanto=tuple(qa), rf=tuple(rf))

    def spot(self, nm: str) -> float:
        return self.k200 if nm == "KOSPI200" else self.ext[nm]["spot"]


def pair(a: str, b: str) -> str:
    return "|".join(sorted((a, b)))


def corr_matrix(names, corr: dict) -> tuple:
    """상관행렬. 쌍마다 따로 추정해 양의 준정부호가 아닐 수 있어, 고윳값을 1e-6 아래로 내리지 않게 고친다."""
    n = len(names)
    C = np.eye(n)
    for i in range(n):
        for j in range(i + 1, n):
            C[i, j] = C[j, i] = corr[pair(names[i], names[j])]
    w, V = np.linalg.eigh(C)
    if w.min() < 1e-6:
        C = V @ np.diag(np.maximum(w, 1e-6)) @ V.T
        d = np.sqrt(np.diag(C))
        C = C / np.outer(d, d)
    return tuple(tuple(float(x) for x in row) for row in C)


def perf(p: Product, x: Inputs) -> tuple:
    return tuple(x.spot(nm) / i0 for nm, i0 in zip(p.assets, p.initial))


def normals(n_steps: int, seed: int = SEED) -> np.ndarray:
    return engine.normals(N_PAIRS, n_steps, seed)


def with_spots(x0: Inputs, x1: Inputs) -> Inputs:
    return replace(x0, k200=x1.k200, ext={k: {**v, "spot": x1.ext[k]["spot"]} for k, v in x0.ext.items() if k in x1.ext})


def with_vols(x0: Inputs, x1: Inputs) -> Inputs:
    return replace(x0, vkospi=x1.vkospi, ext={k: {**v, "vol": x1.ext[k]["vol"]} for k, v in x0.ext.items() if k in x1.ext})


def value(pr: engine.Pricer, p: Product, x: Inputs, elapsed: int, ki_hit: bool, perf0=None) -> tuple[float, float]:
    return pr.price(x.market(p), perf(p, x) if perf0 is None else perf0, elapsed, ki_hit)


def greeks(pr: engine.Pricer, p: Product, x: Inputs, elapsed: int, ki_hit: bool) -> dict:
    return engine.greeks(pr, x.market(p), perf(p, x), elapsed, ki_hit)


def greek_predict(g: dict, p: Product, x0: Inputs, x1: Inputs, days: int) -> dict:
    """전일 그릭스로 예측한 오늘 변동(테일러 2차 근사: delta, gamma, cross gamma, vega, rho, theta)."""
    p0, p1 = perf(p, x0), perf(p, x1)
    dp = [b - a for a, b in zip(p0, p1)]
    m0, m1 = x0.market(p), x1.market(p)
    cross = g.get("cross") or {}
    if not isinstance(cross, dict):
        cross = {"01": cross} if len(dp) == 2 else {}
    parts = {"delta": sum(g["delta"][i] * dp[i] for i in range(len(dp))),
             "gamma": sum(0.5 * g["gamma"][i] * dp[i] ** 2 for i in range(len(dp)))
             + sum(v * dp[int(k[0])] * dp[int(k[1])] for k, v in cross.items()),
             "vega": sum(g["vega"][i] * (m1.vol[i] - m0.vol[i]) / 0.01 for i in range(len(dp))),
             "rho": g["rho"] * (m1.r - m0.r) / 1e-4, "theta": g["theta"] * days}
    parts["total"] = sum(parts.values())
    return parts


def attribution(pr: engine.Pricer, p: Product, x0: Inputs, e0: int, ki0: bool, x1: Inputs, e1: int, ki1: bool) -> dict:
    """입력을 하나씩 오늘 값으로 바꿔 가며 다시 평가(같은 난수).
    순서: 기초자산(+낙인 상태) → 변동성 → 금리·배당·상관·퀀토 → 시간."""
    v0, se0 = value(pr, p, x0, e0, ki0)
    xa = with_spots(x0, x1)
    va = value(pr, p, xa, e0, ki1)[0]
    xb = with_vols(xa, x1)
    vb = value(pr, p, xb, e0, ki1)[0]
    xc = replace(x1, k200=xb.k200, vkospi=xb.vkospi,
                 ext={k: {**x1.ext[k], "spot": xb.ext[k]["spot"], "vol": xb.ext[k]["vol"]} for k in x1.ext if k in xb.ext})
    vc = value(pr, p, xc, e0, ki1)[0]
    v1, se1 = value(pr, p, x1, e1, ki1)
    return dict(prev=v0, prev_se=se0, today=v1, today_se=se1, underlying=va - v0, vol=vb - va, rate=vc - vb, time=v1 - vc)
