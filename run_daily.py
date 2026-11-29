"""ELS 일일 재평가: 장 마감 뒤 시장데이터를 받아 실제 공시 ELS를 다시 평가하고, 전일 대비 변동을 입력별로 나눈다.

결과: state/history.json(날짜별 기록), docs/runs/<날짜>/ 엑셀, docs/index.html(웹 화면), docs/latest.json.

사용법
  python run_daily.py                          # 매일 실행: 종가가 나온 가장 최근 영업일을 평가(이미 기록이 있으면 건너뜀)
  python run_daily.py --backfill 2026-06-12 2026-11-27
                                               # 과거 종가로 날짜마다 다시 계산('과거 데이터 재계산'으로 기록)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import asdict
from datetime import date, timedelta

import numpy as np
import QuantLib as ql

from els_daily import data, model, report
from els_daily.model import Inputs

HISTORY = model.STATE / "history.json"
SPECS = {s["id"]: s for s in json.loads((model.STATE / "products.json").read_text(encoding="utf-8"))["products"]}


def load_history() -> list[dict]:
    return json.loads(HISTORY.read_text(encoding="utf-8")) if HISTORY.exists() else []


def _round(o, nd=6):
    if isinstance(o, float):
        return round(o, nd)
    if isinstance(o, dict):
        return {k: _round(v, nd) for k, v in o.items()}
    if isinstance(o, list):
        return [_round(v, nd) for v in o]
    return o


def save_history(h: list[dict]) -> None:
    """전일 그릭스 원값(greeks_raw)은 다음 날 예측에만 쓰므로 마지막 기록에만 남긴다. 숫자는 소수 6자리(원금 100 기준 1e-6)."""
    h = sorted(h, key=lambda x: x["date"])
    last = max((x["date"] for x in h if x["status"] == "완료"), default=None)
    out = []
    for x in h:
        if x["date"] != last:
            x = {**x, "products": {k: {kk: vv for kk, vv in r.items() if kk != "greeks_raw"} for k, r in x.get("products", {}).items()}}
        out.append(x)
    HISTORY.write_text(json.dumps(_round(out), ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def inputs_on(mh: data.MarketHistory, d: str) -> Inputs | None:
    k, v = mh.k200.get(d), mh.vk.get(d)
    _, r = mh.ktb_asof(d)
    if not k or not v or r is None:
        return None
    return Inputs(k200=k["close"], vkospi=v["close"], div=k["div"], ktb3y=r)


def compact_greeks(g: dict, p: model.Product, x: Inputs) -> dict:
    pf = model.perf(p, x)[0]
    return {"delta": g["delta"][0], "gamma": g["gamma"][0], "vega": g["vega"][0], "rho": g["rho"], "theta": g["theta"],
            "delta_pct": g["delta"][0] * pf * 0.01}


G: dict = {}
WORKERS = 1


def _eval(job) -> dict:
    """상품 하나의 재평가·분해·그릭스(병렬 실행 단위). 난수는 fork로 물려받은 G에서 읽는다."""
    p, pp, row, st0, st1, x0p, x1, e0, e1, started_today, day = job
    z, z_alt = G["z"], G["z_alt"]
    pf = row["perf"]
    recorded_prev = pp["value"] if pp and pp.get("value") is not None else None
    if day in p.obs_dates and pf >= p.terms.barriers[p.obs_dates.index(day)] - 1e-12:
        k = p.obs_dates.index(day)
        amt = p.terms.amounts[k]
        v0 = model.value(p, x0p, e0, st0["ki_hit"], z)[0]
        st1["redeemed"] = {"date": day, "k": k, "amount": amt}
        att = dict(prev=v0, prev_se=0.0, today=amt, today_se=0.0, underlying=amt - v0, vol=0.0, rate=0.0, time=0.0)
        row["status"] = f"{k + 1}차 조기상환"
    else:
        att = model.attribution(p, x0p, e0, st0["ki_hit"], x1, e1, st1["ki_hit"], z)
        row["status"] = "평가"
    prev_shown = recorded_prev if recorded_prev is not None else att["prev"]
    eff = att["underlying"] + att["vol"] + att["rate"] + att["time"]
    row.update(value=att["today"], se=att["today_se"], prev_value=prev_shown, prev_recalc=att["prev"], change=att["today"] - prev_shown,
               underlying=att["underlying"], vol=att["vol"], rate=att["rate"], time=att["time"],
               unexplained=(att["today"] - prev_shown) - eff, started_today=started_today)
    if row["status"] == "평가":
        g1 = model.greeks(p, x1, e1, st1["ki_hit"], z)
        g0 = pp["greeks_raw"] if pp and pp.get("greeks_raw") else model.greeks(p, x0p, e0, st0["ki_hit"], z)
        row["greeks"] = compact_greeks(g1, p, x1)
        row["greeks_raw"] = {"delta": list(g1["delta"]), "gamma": list(g1["gamma"]), "vega": list(g1["vega"]),
                             "rho": g1["rho"], "theta": g1["theta"], "cross": g1["cross"], "value": g1["value"]}
        row["predict"] = model.greek_predict(g0, p, x0p, x1, e1 - e0)
        v_alt = model.value(p, x1, e1, st1["ki_hit"], z_alt)[0]
        row["crn"] = {"same": att["today"] - att["prev"], "indep": v_alt - att["prev"], "noise": v_alt - att["today"]}
    return row


def revalue(day: str, mh: data.MarketHistory, prev: dict | None, cal: ql.Calendar, products: list[model.Product],
            z: np.ndarray, z_alt: np.ndarray, where: str, backfill: bool, run_url: str = "") -> dict:
    t0 = time.time()
    qday = model.qd(day)
    prev_date = prev["date"] if prev else model.iso(cal.advance(qday, -1, ql.Days))
    k_row, v_row = mh.k200.get(day), mh.vk.get(day)
    r_asof, r_val = mh.ktb_asof(day)
    if mh.cross_mode == "yahoo":
        cv, cd, cerr = data.yahoo_ks200()
        cross = {"value": cv, "asof": cd, "source": "Yahoo Finance (^KS200)", "error": cerr}
    else:
        cv = mh.naver.get(day)
        cross = {"value": cv, "asof": day if cv else None, "source": "네이버 금융 차트(KPI200)", "error": "" if cv else "값 없음"}
    quotes = {
        "코스피200 종가": {"value": k_row and k_row["close"], "asof": day if k_row else None, "source": "한국거래소 지수 사이트",
                       "url": data.KRX_IDX_DATA_PAGE, "fetched_at": mh.fetched_at, "note": "개별지수 '데이터' 화면 일별 종가", "error": mh.errors.get("코스피200", "")},
        "코스피200 배당수익률": {"value": k_row and k_row["div"], "asof": day if k_row else None, "source": "한국거래소 지수 사이트",
                         "url": data.KRX_IDX_DATA_PAGE, "fetched_at": mh.fetched_at, "note": "같은 화면의 배당수익률(%)", "error": ""},
        "VKOSPI 종가": {"value": v_row and v_row["close"], "asof": day if v_row else None, "source": "한국거래소 지수 사이트",
                      "url": data.KRX_IDX_DATA_PAGE, "fetched_at": mh.fetched_at, "note": "코스피 200 변동성지수 일별 종가", "error": mh.errors.get("VKOSPI", "")},
        "국고채 3년": {"value": r_val, "asof": r_asof, "source": "한국은행 ECOS (817Y002 / 010200000)", "url": mh.ecos_url,
                   "fetched_at": mh.fetched_at, "note": "시장금리(일별), 연 %, 반기 복리", "error": mh.errors.get("국고채 3년", "")},
        "코스피200 (교차 확인)": {**cross, "url": "", "fetched_at": data.stamp() if mh.cross_mode == "yahoo" else mh.fetched_at,
                            "note": "KRX 값과 비교만 하고 평가에는 쓰지 않음"},
    }
    entry = {"date": day, "run_at": data.stamp(), "where": where, "backfill": backfill, "run_url": run_url,
             "prev_date": prev_date, "quotes": quotes}
    x1 = inputs_on(mh, day)
    missing = [k for k in ("코스피200 종가", "VKOSPI 종가", "국고채 3년") if quotes[k]["value"] is None]
    if x1 is None or missing:
        entry.update(status="수집 실패", missing=missing, products={}, checks=[], pass_count=0, seconds=round(time.time() - t0, 1))
        return entry
    if prev and prev.get("inputs"):
        x0, prev_from = Inputs(**prev["inputs"]), "전일 실행 기록"
    else:
        x0, prev_from = inputs_on(mh, prev_date), "첫 기록이라 같은 출처의 전일 값으로 구성"
    entry.update(inputs=asdict(x1), prev_inputs=asdict(x0), prev_from=prev_from)

    res, jobs = {}, []
    for p in products:
        if p.initial_date >= day:
            continue
        pp = (prev or {}).get("products", {}).get(p.id)
        started_today = pp is None
        st0 = pp["state"] if pp else {"ki_hit": False, "worst_min": 1.0, "worst_min_day": p.initial_date, "redeemed": None}
        p_prev_date = prev_date if pp else max(prev_date, p.initial_date)
        x0p = x0 if pp or p_prev_date == prev_date else inputs_on(mh, p_prev_date)
        e0, e1 = model.bdays(cal, p.initial_date, p_prev_date), model.bdays(cal, p.initial_date, day)
        pf = model.perf(p, x1)[0]
        st1 = {"ki_hit": st0["ki_hit"] or (p.ki is not None and pf < p.ki - 1e-12), "worst_min": min(st0["worst_min"], pf),
               "worst_min_day": day if pf < st0["worst_min"] else st0["worst_min_day"], "redeemed": st0["redeemed"]}
        nxt = [(d, b) for d, b in zip(p.obs_dates, p.terms.barriers) if d > day]
        row = {"state": st1, "perf": pf, "elapsed": e1, "terms": p.describe(), "initial_date": p.initial_date, "short": p.short,
               "next_obs": {"date": nxt[0][0], "barrier": nxt[0][1], "bdays": model.bdays(cal, qday, model.qd(nxt[0][0]))} if nxt else None}
        if st0["redeemed"]:
            row.update(status="상환 완료", value=None, flags=[f"{st0['redeemed']['k'] + 1}차 상환 완료({st0['redeemed']['date']})"])
            res[p.id] = row
            continue
        jobs.append((p, pp, row, st0, st1, x0p, e0, e1, started_today))
    G["z"], G["z_alt"] = z, z_alt
    if WORKERS > 1 and len(jobs) > 1:
        import multiprocessing as mp
        with mp.get_context("fork").Pool(WORKERS) as pool:
            done = pool.map(_eval, [(j[0], j[1], j[2], j[3], j[4], j[5], x1, j[6], j[7], j[8], day) for j in jobs])
    else:
        done = [_eval((j[0], j[1], j[2], j[3], j[4], j[5], x1, j[6], j[7], j[8], day)) for j in jobs]
    for (p, *_), row in zip(jobs, done):
        st1, pf = row["state"], row["perf"]
        flags = []
        if row["status"].endswith("조기상환"):
            flags.append(row["status"])
        if st1["ki_hit"]:
            flags.append("낙인 발생")
        elif p.ki is not None and pf - p.ki < model.NEAR_KI:
            flags.append("낙인 근접")
        if row["next_obs"] and row["next_obs"]["bdays"] <= 5 and row["status"] == "평가":
            flags.append("평가일 임박")
        if abs(row["unexplained"]) > 0.005:
            flags.append("재현 차이")
        if row.get("se", 0) > 0.5:
            flags.append("잡음 큼")
        row["flags"] = flags or ["통과"]
        res[p.id] = row
    entry["products"] = {p.id: res[p.id] for p in products if p.id in res}
    entry["checks"] = checks(entry, mh, x0, x1, prev, products, z, cal)
    entry["pass_count"] = sum(c["pass"] for c in entry["checks"])
    entry["status"] = "완료"
    entry["seconds"] = round(time.time() - t0, 1)
    return entry


def checks(e: dict, mh: data.MarketHistory, x0: Inputs, x1: Inputs, prev: dict | None, products, z, cal) -> list[dict]:
    C = []
    q = e["quotes"]
    day = e["date"]

    def chk(no, item, crit, val, ok, origin):
        C.append({"no": no, "item": item, "criterion": crit, "value": val, "pass": bool(ok), "origin": origin})

    chk(1, "입력 수집", "코스피200 종가·배당수익률, VKOSPI, 국고채 3년을 모두 받음", "4/4", True, "새로 추가")
    prev_bd = model.iso(cal.advance(model.qd(day), -1, ql.Days))
    chk(2, "기준일", "KRX 값 기준일 = 평가일, 국고3년 기준일 ≥ 전 영업일",
        f"KRX {q['코스피200 종가']['asof']} / 국고3년 {q['국고채 3년']['asof']}",
        q["코스피200 종가"]["asof"] == day and q["VKOSPI 종가"]["asof"] == day and q["국고채 3년"]["asof"] >= prev_bd, "새로 추가")
    chk(3, "값 범위", "코스피200 > 0, VKOSPI 5~150, 배당 0~10%, 국고3년 0~15%",
        f"VKOSPI {x1.vkospi:.2f}, 배당 {x1.div:.2f}%, 국고3년 {x1.ktb3y:.3f}%",
        x1.k200 > 0 and 5 <= x1.vkospi <= 150 and 0 <= x1.div <= 10 and 0 <= x1.ktb3y <= 15, "새로 추가")
    dk, dv, dr, dd = x1.k200 / x0.k200 - 1, x1.vkospi - x0.vkospi, (x1.ktb3y - x0.ktb3y) * 100, x1.div - x0.div
    chk(4, "하루 변동 한도(이상치)", "|코스피200| ≤ 10%, |VKOSPI| ≤ 20pt, |국고3년| ≤ 30bp, |배당| ≤ 0.5%p (넘으면 사람이 확인)",
        f"{dk:+.2%} / {dv:+.2f}pt / {dr:+.1f}bp / {dd:+.2f}%p", abs(dk) <= 0.10 and abs(dv) <= 20 and abs(dr) <= 30 and abs(dd) <= 0.5, "새로 추가")
    cv = q["코스피200 (교차 확인)"]["value"]
    diff = abs(cv / x1.k200 - 1) if cv else None
    chk(5, "두 출처 교차 확인", f"KRX 코스피200과 {q['코스피200 (교차 확인)']['source']} 차이 ≤ 0.05%",
        f"KRX {x1.k200:,.2f} / 비교 {cv:,.2f} ({diff:.4%})" if cv else "비교 값 없음", cv is not None and diff <= 0.0005, "새로 추가")
    m = x1.market()
    n = z.shape[1]
    T = n / 252
    paths = model.engine.simulate((1.0,), m, z, 1 / 252)
    pay = np.maximum(paths[:, -1, 0] - 1.0, 0.0) * np.exp(-m.r * T)
    half = len(pay) // 2
    se = (0.5 * (pay[:half] + pay[half:])).std(ddof=1) / np.sqrt(half)
    qt = model.qd(day)
    proc = ql.BlackScholesMertonProcess(
        ql.QuoteHandle(ql.SimpleQuote(1.0)),
        ql.YieldTermStructureHandle(ql.FlatForward(qt, m.q[0], ql.Actual365Fixed(), ql.Continuous)),
        ql.YieldTermStructureHandle(ql.FlatForward(qt, m.r, ql.Actual365Fixed(), ql.Continuous)),
        ql.BlackVolTermStructureHandle(ql.BlackConstantVol(qt, ql.NullCalendar(), m.vol[0], ql.Actual365Fixed())))
    opt = ql.EuropeanOption(ql.PlainVanillaPayoff(ql.Option.Call, 1.0), ql.EuropeanExercise(qt + ql.Period(int(round(T * 365)), ql.Days)))
    opt.setPricingEngine(ql.AnalyticEuropeanEngine(proc))
    chk(6, "경로 생성기 = QuantLib 해석해", f"오늘 시장값으로 {T:.2f}년 ATM 콜, |MC − 해석해| ≤ 표준오차 × 3",
        f"{pay.mean():.4f} vs {opt.NPV():.4f} (±{3 * se:.4f})", abs(pay.mean() - opt.NPV()) <= 3 * se, "ELS 헤지 프로젝트 7절")
    bad = []
    for p in products:
        r = e["products"].get(p.id)
        if not r:
            continue
        st = r["state"]
        if p.ki is not None and st["ki_hit"] != (st["worst_min"] < p.ki - 1e-12):
            bad.append(f"{p.short} 낙인")
        if st["redeemed"]:
            d = st["redeemed"]["date"]
            k = st["redeemed"]["k"]
            c = mh.k200.get(d, {}).get("close")
            if c is not None and c / p.initial < p.terms.barriers[k] - 1e-12:
                bad.append(f"{p.short} 상환")
        if r.get("elapsed") != model.bdays(cal, p.initial_date, day):
            bad.append(f"{p.short} 경과일")
    chk(7, "상품 상태 일관성", "낙인 여부 = (발행 후 최저 < 낙인 수준), 조기상환 판정 = 그날 종가 ≥ 상환 조건, 경과 영업일 일치",
        "모두 일치" if not bad else ", ".join(bad), not bad, "새로 추가")
    live = [r for r in e["products"].values() if r.get("value") is not None and r["status"] == "평가"]
    caps = {p.id: p.cap() for p in products}
    ok8 = all(0 < r["value"] <= caps[i] and r["se"] <= 0.5 for i, r in e["products"].items() if r.get("value") is not None and r["status"] == "평가")
    chk(8, "가격 범위 · MC 표준오차", "0 < 가치 ≤ 최대 상환금액, 표준오차 ≤ 0.5",
        f"가치 {min(r['value'] for r in live):.2f}~{max(r['value'] for r in live):.2f}, 표준오차 최대 {max(r['se'] for r in live):.3f}" if live else "평가 상품 없음",
        ok8, "ELS 헤지 프로젝트 7절(범위) + 표준오차 추가")
    sum_err = max((abs((r["value"] - r["prev_recalc"]) - (r["underlying"] + r["vol"] + r["rate"] + r["time"])) for r in live), default=0.0)
    rep = [abs(r["prev_recalc"] - r["prev_value"]) for r in live if not r.get("started_today")]
    rep_err = max(rep, default=0.0)
    chk(9, "변동 분해 합 · 재현성", "분해 합 = 실제 변동(오차 < 1e-9), 전일 입력 재계산 = 전일 기록(차이 < 0.005)",
        f"분해 오차 {sum_err:.1e}, 재현 차이 {rep_err:.4f}" + ("" if prev else " (첫 기록)"), sum_err < 1e-9 and rep_err < 0.005, "새로 추가")
    return C


def setup():
    cal = model.krx_calendar()
    products = model.load_products(cal)
    n_max = max(p.terms.n_steps for p in products)
    return cal, products, model.normals(n_max, model.SEED), model.normals(n_max, model.SEED_ALT)


def show(e: dict) -> None:
    print(f"{e['date']} {e['status']}: 점검 {e.get('pass_count', 0)}/9, {e.get('seconds')}초")
    for i, r in e.get("products", {}).items():
        if r.get("value") is None:
            print(f"  {r['short']} {r['status']}")
        else:
            print(f"  {r['short']} {r['value']:.2f} ({r['change']:+.2f} = 기초 {r['underlying']:+.2f} 변동성 {r['vol']:+.2f} 금리·배당 {r['rate']:+.2f} "
                  f"시간 {r['time']:+.2f} 잔여 {r['unexplained']:+.3f}) {','.join(r['flags'])}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--backfill", nargs=2, metavar=("START", "END"))
    ap.add_argument("--workers", type=int, default=1, help="상품별 병렬 실행 프로세스 수")
    ap.add_argument("--where", default="GitHub Actions" if os.environ.get("GITHUB_ACTIONS") else "로컬")
    a = ap.parse_args()
    global WORKERS
    WORKERS = a.workers
    cal, products, z, z_alt = setup()
    history = load_history()
    if a.backfill:
        s, t = date.fromisoformat(a.backfill[0]), date.fromisoformat(a.backfill[1])
        mh = data.MarketHistory(s - timedelta(days=40), t, cross="naver")
        if mh.errors:
            print("수집 오류:", mh.errors)
        days = []
        d = model.qd(s)
        while d <= model.qd(t):
            if cal.isBusinessDay(d):
                days.append(model.iso(d))
            d += 1
        history = [h for h in history if h["date"] < days[0]]
        for day in days:
            prev = next((h for h in reversed(history) if h["date"] < day and h["status"] == "완료"), None)
            e = revalue(day, mh, prev, cal, products, z, z_alt, "과거 데이터 재계산", True)
            history.append(e)
            show(e)
        save_history(history)
        report.write_all(history, cal, rewrite_all=True)
        return 0
    now = data.now_kst()
    # 평가 대상 = 종가가 나온 가장 최근 한국거래소 영업일. 예약 실행이 늦어져 자정을 넘겨도 그날을 놓치지 않는다
    d = model.qd(now.date())
    if not cal.isBusinessDay(d) or (now.hour, now.minute) < (15, 45):
        d = cal.advance(d, -1, ql.Days) if cal.isBusinessDay(d) else cal.adjust(d, ql.Preceding)
    today = model.iso(d)
    done = next((h for h in history if h["date"] == today and h["status"] == "완료"), None)
    if done:
        print(f"{today}: 이미 기록이 있음({done['where']}, {done['run_at']}), 건너뜀")
        return 0
    run_url = ""
    if os.environ.get("GITHUB_RUN_ID"):
        run_url = f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    end = date.fromisoformat(today)
    mh = data.MarketHistory(end - timedelta(days=40), end, cross="yahoo")
    history = [h for h in history if h["date"] != today]
    prev = next((h for h in reversed(history) if h["date"] < today and h["status"] == "완료"), None)
    e = revalue(today, mh, prev, cal, products, z, z_alt, a.where, False, run_url)
    history.append(e)
    save_history(history)
    report.write_all(history, cal)
    show(e)
    return 0 if e["status"] == "완료" else 2


if __name__ == "__main__":
    sys.exit(main())
