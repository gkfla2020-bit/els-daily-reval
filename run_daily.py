"""ELS 일일 재평가: 국내·해외 기초자산 종가를 받아 실제 공시 ELS를 다시 평가하고, 전일 대비 변동을 입력별로 나눈다.

결과: state/history/<날짜>.json(날짜별 기록), docs/runs/<날짜>/ 엑셀, docs/index.html(웹 화면), docs/latest.json.

사용법
  python run_daily.py --workers 4              # 매일 실행: 오늘(KST) 이전의 가장 최근 한국거래소 영업일을 평가
                                               #   (해외 종가가 모두 나온 다음 날 아침에 돌리므로 미국·유럽 종가도 그날 값)
  python run_daily.py --backfill 2026-06-12 2026-11-27 --workers 8
                                               # 과거 종가로 날짜마다 다시 계산('과거 데이터 재계산'으로 기록)
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from dataclasses import asdict
from datetime import date, timedelta

import numpy as np
import QuantLib as ql

from els_daily import assets, data, engine, model, report
from els_daily.model import Inputs

HIST_DIR = model.STATE / "history"
OLD_HISTORY = model.STATE / "history.json"
G: dict = {}
WORKERS = 1


# ── 기록(날짜별 파일) ─────────────────────────────────────────────────────────────
def load_history() -> list[dict]:
    if HIST_DIR.exists():
        return [json.loads(f.read_text(encoding="utf-8")) for f in sorted(HIST_DIR.glob("*.json"))]
    return json.loads(OLD_HISTORY.read_text(encoding="utf-8")) if OLD_HISTORY.exists() else []


def _round(o, nd=6):
    if isinstance(o, float):
        return round(o, nd)
    if isinstance(o, dict):
        return {k: _round(v, nd) for k, v in o.items()}
    if isinstance(o, list):
        return [_round(v, nd) for v in o]
    return o


DERIVED = ("greeks_raw", "terms", "initial_date", "short", "assets", "sims")   # products.json에서 다시 만들 수 있는 값


def slim(r: dict) -> dict:
    """지난 날짜 기록은 상품 조건에서 다시 만들 수 있는 값과 그릭스 세부를 빼고 남긴다(상품 수천 개 × 날짜)."""
    out = {k: v for k, v in r.items() if k not in DERIVED}
    if "greeks" in out:
        out["greeks"] = {k: v for k, v in out["greeks"].items() if k != "by_asset"}
    if "predict" in out:
        out["predict"] = {"total": out["predict"]["total"]}
    return out


def slim_entry(x: dict, keep_full: bool) -> dict:
    return x if keep_full else {**x, "products": {k: slim(r) for k, r in x.get("products", {}).items()}}


def save_history(h: list[dict], only: set | None = None) -> None:
    """날짜마다 파일 하나(state/history/YYYY-MM-DD.json). 전일 그릭스 원값(greeks_raw)은 마지막 기록에만 남긴다."""
    HIST_DIR.mkdir(parents=True, exist_ok=True)
    h = sorted(h, key=lambda x: x["date"])
    last = max((x["date"] for x in h if x["status"] == "완료"), default=None)
    keep = {x["date"] for x in h}
    for f in HIST_DIR.glob("*.json"):
        if f.stem not in keep:
            f.unlink()
    for x in h:
        if only is not None and x["date"] not in only and x["date"] != last:
            continue
        if x["date"] != last:
            x = {**x, "products": {k: slim(r) for k, r in x.get("products", {}).items()}}
        (HIST_DIR / f"{x['date']}.json").write_text(json.dumps(_round(x), ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    if OLD_HISTORY.exists():
        OLD_HISTORY.unlink()


# ── 입력 ────────────────────────────────────────────────────────────────────────
def asset_meta(products: list[model.Product]) -> dict:
    out = {}
    for p in products:
        for raw, nm in zip(p.spec.get("raw_assets") or p.assets, p.assets):
            if nm not in out:
                out[nm] = assets.resolve(raw) or assets.resolve(nm)
    return out


def needed_pairs(products: list[model.Product]) -> set:
    return {model.pair(a, b) for p in products for i, a in enumerate(p.assets) for b in p.assets[i + 1:]}


def inputs_on(mh: data.MarketHistory, d: str) -> Inputs | None:
    k, v = mh.k200.get(d), mh.vk.get(d)
    _, r = mh.ktb_asof(d)
    if not k or not v or r is None:
        return None
    ext = {}
    for nm, a in mh.ext_meta.items():
        if nm == "KOSPI200":
            continue
        px = mh.px.get(nm)
        if not px:
            return None
        ad, spot = assets.asof(px, d)
        rets = list(assets.log_returns(px, d, assets.VOL_WINDOW).values())
        if spot is None or len(rets) < 30:
            return None
        e = {"spot": spot, "asof": ad, "vol": assets.stdev(rets) * math.sqrt(252) * 100, "div": a["div"], "ccy": a["ccy"]}
        if a["ccy"] != "KRW":
            fx = mh.fx.get(a["ccy"])
            rd, rv = assets.asof(mh.rates.get(a["ccy"], {}), d)
            if not fx or rv is None:
                return None
            fr = list(assets.log_returns(fx, d, assets.VOL_WINDOW).values())
            e.update(rf=rv, rf_asof=rd, vol_fx=assets.stdev(fr) * math.sqrt(252) * 100,
                     rho_fx=assets.corr_joint(px, fx, d, assets.CORR_WINDOW) or 0.0)
        ext[nm] = e
    corr = {}
    k_series = {dd: row["close"] for dd, row in mh.k200.items()}
    for pr in sorted(mh.pairs):
        a, b = pr.split("|")
        sa = k_series if a == "KOSPI200" else mh.px.get(a, {})
        sb = k_series if b == "KOSPI200" else mh.px.get(b, {})
        c = assets.corr_joint(sa, sb, d, assets.CORR_WINDOW)
        if c is None:
            return None
        corr[pr] = c
    return Inputs(k200=k["close"], vkospi=v["close"], div=k["div"], ktb3y=r, ext=ext, corr=corr)


def replay_state(p: model.Product, mh: data.MarketHistory, cal: ql.Calendar, upto: str) -> dict:
    """나중에 추가된 상품: 최초기준가격 결정일 다음 날부터 upto까지 실제 종가로 낙인·조기상환 상태를 다시 따라간다."""
    st = {"ki_hit": False, "worst_min": 1.0, "worst_min_day": p.initial_date, "redeemed": None, "replayed_to": upto}
    d = cal.advance(model.qd(p.initial_date), 1, ql.Days)
    while d <= model.qd(upto) and not st["redeemed"]:
        ds = model.iso(d)
        sp = []
        for nm in p.assets:
            v = mh.k200.get(ds, {}).get("close") if nm == "KOSPI200" else assets.asof(mh.px.get(nm, {}), ds)[1]
            sp.append(v)
        if all(v is not None for v in sp):
            w = min(v / i0 for v, i0 in zip(sp, p.initial))
            if w < st["worst_min"]:
                st["worst_min"], st["worst_min_day"] = w, ds
            st["ki_hit"] = st["ki_hit"] or (p.ki is not None and w < p.ki - 1e-12)
            if ds in p.obs_dates:
                k = p.obs_dates.index(ds)
                if w >= p.terms.barriers[k] - 1e-12:
                    st["redeemed"] = {"date": ds, "k": k, "amount": p.terms.amounts[k]}
        d += 1
    return st


def inputs_from(d: dict) -> Inputs:
    return Inputs(**d)


def compact_greeks(g: dict, p: model.Product, x: Inputs) -> dict:
    pf = model.perf(p, x)
    dl = [g["delta"][i] * pf[i] * 0.01 for i in range(p.n)]
    return {"delta_pct": sum(dl), "gamma": sum(g["gamma"]), "vega": sum(g["vega"]), "rho": g["rho"], "theta": g["theta"],
            "by_asset": {nm: {"delta_pct": dl[i], "vega": g["vega"][i]} for i, nm in enumerate(p.assets)}}


# ── 상품 하나 평가(병렬 단위) ─────────────────────────────────────────────────────
def _eval(job) -> dict:
    p, pp, row, st0, st1, x0p, x1, e0, e1, started_today, day = job
    z = G["z3"] if p.n >= 3 else G["z"]
    pr = engine.Pricer(p.terms, z)
    worst = row["worst"]
    recorded_prev = pp["value"] if pp and pp.get("value") is not None else None
    if day in p.obs_dates and worst >= p.terms.barriers[p.obs_dates.index(day)] - 1e-12:
        k = p.obs_dates.index(day)
        amt = p.terms.amounts[k]
        v0 = model.value(pr, p, x0p, e0, st0["ki_hit"])[0]
        st1["redeemed"] = {"date": day, "k": k, "amount": amt}
        att = dict(prev=v0, prev_se=0.0, today=amt, today_se=0.0, underlying=amt - v0, vol=0.0, rate=0.0, time=0.0)
        row["status"] = f"{k + 1}차 조기상환"
    else:
        att = model.attribution(pr, p, x0p, e0, st0["ki_hit"], x1, e1, st1["ki_hit"])
        row["status"] = "평가"
    prev_shown = recorded_prev if recorded_prev is not None else att["prev"]
    eff = att["underlying"] + att["vol"] + att["rate"] + att["time"]
    row.update(value=att["today"], se=att["today_se"], prev_value=prev_shown, prev_recalc=att["prev"], change=att["today"] - prev_shown,
               underlying=att["underlying"], vol=att["vol"], rate=att["rate"], time=att["time"],
               unexplained=(att["today"] - prev_shown) - eff, started_today=started_today)
    if row["status"] == "평가":
        g1 = model.greeks(pr, p, x1, e1, st1["ki_hit"])
        g0 = pp["greeks_raw"] if pp and pp.get("greeks_raw") else model.greeks(pr, p, x0p, e0, st0["ki_hit"])
        row["greeks"] = compact_greeks(g1, p, x1)
        row["greeks_raw"] = {k: g1[k] for k in ("delta", "gamma", "vega", "rho", "theta", "cross", "value")}
        row["predict"] = model.greek_predict(g0, p, x0p, x1, e1 - e0)
        pr_alt = engine.Pricer(p.terms, G["z_alt3"] if p.n >= 3 else G["z_alt"])
        v_alt = model.value(pr_alt, p, x1, e1, st1["ki_hit"])[0]
        row["crn"] = {"same": att["today"] - att["prev"], "indep": v_alt - att["prev"], "noise": v_alt - att["today"]}
    row["sims"] = pr.sims
    return row


def revalue(day: str, mh: data.MarketHistory, prev: dict | None, cal: ql.Calendar, products: list[model.Product],
            where: str, backfill: bool, run_url: str = "") -> dict:
    t0 = time.time()
    qday = model.qd(day)
    prev_date = prev["date"] if prev else model.iso(cal.advance(qday, -1, ql.Days))
    k_row, v_row = mh.k200.get(day), mh.vk.get(day)
    r_asof, r_val = mh.ktb_asof(day)
    if mh.cross_mode == "yahoo":
        cv, cd, cerr = data.yahoo_ks200_on(day)
        cross = {"value": cv, "asof": cd, "source": "Yahoo Finance (^KS200)", "error": cerr}
    else:
        cv = mh.naver.get(day)
        cross = {"value": cv, "asof": day if cv else None, "source": "네이버 금융 차트(KPI200)", "error": "" if cv else "값 없음"}
    quotes = {
        "코스피200 종가": {"value": k_row and k_row["close"], "asof": day if k_row else None, "source": "한국거래소 지수 사이트",
                       "url": data.KRX_IDX_DATA_PAGE, "fetched_at": mh.fetched_at, "note": "개별지수 '데이터' 화면 일별 종가 · " + mh.krx_via, "error": mh.errors.get("코스피200", "")},
        "코스피200 배당수익률": {"value": k_row and k_row["div"], "asof": day if k_row else None, "source": "한국거래소 지수 사이트",
                         "url": data.KRX_IDX_DATA_PAGE, "fetched_at": mh.fetched_at, "note": "같은 화면의 배당수익률(%)", "error": ""},
        "VKOSPI 종가": {"value": v_row and v_row["close"], "asof": day if v_row else None, "source": "한국거래소 지수 사이트",
                      "url": data.KRX_IDX_DATA_PAGE, "fetched_at": mh.fetched_at, "note": "코스피 200 변동성지수 일별 종가", "error": mh.errors.get("VKOSPI", "")},
        "국고채 3년": {"value": r_val, "asof": r_asof, "source": "한국은행 ECOS (817Y002 / 010200000)", "url": mh.ecos_url,
                   "fetched_at": mh.fetched_at, "note": "시장금리(일별), 연 %, 반기 복리", "error": mh.errors.get("국고채 3년", "")},
        "코스피200 (교차 확인)": {**cross, "url": "", "fetched_at": mh.fetched_at, "note": "KRX 값과 비교만 하고 평가에는 쓰지 않음"},
    }
    entry = {"date": day, "run_at": data.stamp(), "where": where, "backfill": backfill, "run_url": run_url,
             "prev_date": prev_date, "quotes": quotes, "source_errors": {k: v for k, v in mh.errors.items() if v}}
    x1 = inputs_on(mh, day)
    if x1 is None:
        miss = [k for k in ("코스피200 종가", "VKOSPI 종가", "국고채 3년") if quotes[k]["value"] is None] or ["해외 기초자산·환율·금리 중 일부"]
        entry.update(status="수집 실패", missing=miss, products={}, checks=[], pass_count=0, seconds=round(time.time() - t0, 1))
        return entry
    if prev and prev.get("inputs") and set(prev["inputs"].get("ext", {})) >= set(x1.ext) and set(prev["inputs"].get("corr", {})) >= set(x1.corr):
        x0, prev_from = inputs_from(prev["inputs"]), "전일 실행 기록"
    else:
        x0, prev_from = inputs_on(mh, prev_date), "같은 출처의 전일 값으로 구성"
    entry.update(inputs=asdict(x1), prev_inputs=asdict(x0), prev_from=prev_from)

    res, jobs = {}, []
    for p in products:
        if p.initial_date >= day:
            continue
        pp = (prev or {}).get("products", {}).get(p.id)
        started_today = pp is None
        p_prev_date = prev_date if pp else max(prev_date, p.initial_date)
        if pp:
            st0 = pp["state"]
        elif p_prev_date > p.initial_date:                  # 결정일보다 늦게 목록에 들어온 상품
            st0 = replay_state(p, mh, cal, p_prev_date)
        else:
            st0 = {"ki_hit": False, "worst_min": 1.0, "worst_min_day": p.initial_date, "redeemed": None}
        x0p = x0 if pp or p_prev_date == prev_date else inputs_on(mh, p_prev_date)
        e0, e1 = model.bdays(cal, p.initial_date, p_prev_date), model.bdays(cal, p.initial_date, day)
        pf = model.perf(p, x1)
        w = min(pf)
        st1 = {"ki_hit": st0["ki_hit"] or (p.ki is not None and w < p.ki - 1e-12), "worst_min": min(st0["worst_min"], w),
               "worst_min_day": day if w < st0["worst_min"] else st0["worst_min_day"], "redeemed": st0["redeemed"]}
        if st0["redeemed"]:                                 # 상환된 상품은 상태를 더 바꾸지 않는다
            st1 = {k: v for k, v in st0.items() if k != "replayed_to"}
        nxt = [(d, b) for d, b in zip(p.obs_dates, p.terms.barriers) if d > day]
        row = {"state": st1, "perf": list(pf), "worst": w, "elapsed": e1, "terms": p.describe(), "initial_date": p.initial_date,
               "short": p.short, "assets": list(p.assets),
               "next_obs": {"date": nxt[0][0], "barrier": nxt[0][1], "bdays": model.bdays(cal, qday, model.qd(nxt[0][0]))} if nxt else None}
        if st0["redeemed"]:
            row.update(status="상환 완료", value=None, flags=[f"{st0['redeemed']['k'] + 1}차 상환 완료({st0['redeemed']['date']})"])
            res[p.id] = row
            continue
        jobs.append((p, pp, row, st0, st1, x0p, x1, e0, e1, started_today, day))
    if WORKERS > 1 and len(jobs) > 1:
        import multiprocessing as mp
        with mp.get_context("fork").Pool(WORKERS) as pool:
            done = pool.map(_eval, jobs, chunksize=1)
    else:
        done = [_eval(j) for j in jobs]
    for j, row in zip(jobs, done):
        p, st1, w = j[0], row["state"], row["worst"]
        flags = []
        if row["status"].endswith("조기상환"):
            flags.append(row["status"])
        if st1["ki_hit"]:
            flags.append("낙인 발생")
        elif p.ki is not None and w - p.ki < model.NEAR_KI:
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
    entry["checks"] = checks(entry, mh, x0, x1, products, cal)
    entry["pass_count"] = sum(c["pass"] for c in entry["checks"])
    entry["status"] = "완료"
    entry["seconds"] = round(time.time() - t0, 1)
    entry["sims"] = sum(r.get("sims", 0) for r in entry["products"].values())
    return entry


# ── 점검 9개 ────────────────────────────────────────────────────────────────────
def checks(e: dict, mh: data.MarketHistory, x0: Inputs, x1: Inputs, products, cal) -> list[dict]:
    C = []
    q = e["quotes"]
    day = e["date"]

    def chk(no, item, crit, val, ok, origin):
        C.append({"no": no, "item": item, "criterion": crit, "value": val, "pass": bool(ok), "origin": origin})

    n_in = 4 + len(x1.ext) + len(x1.corr)
    chk(1, "입력 수집", "코스피200·VKOSPI·국고3년과 해외 기초자산 종가·변동성·환율·통화 금리, 상관을 모두 받음",
        f"{n_in}/{n_in}" + (f" (대체: {', '.join(k for k, v in e['source_errors'].items())})" if e.get("source_errors") else ""), True, "새로 추가")
    prev_bd = model.iso(cal.advance(model.qd(day), -1, ql.Days))
    lim = model.iso(model.qd(day) - 5)
    stale = [f"{k} {v['asof']}" for k, v in x1.ext.items() if v["asof"] < lim]
    stale += [f"{k} 금리 {v['rf_asof']}" for k, v in x1.ext.items() if v.get("rf_asof") and v["rf_asof"] < model.iso(model.qd(day) - 10)]
    chk(2, "기준일", "KRX 값 = 평가일, 국고3년 ≥ 전 영업일, 해외 종가 ≥ 평가일 − 5일(현지 휴장), 해외 금리 ≥ 평가일 − 10일",
        f"KRX {q['코스피200 종가']['asof']} / 국고3년 {q['국고채 3년']['asof']} / 해외 {len(x1.ext) - len(stale)}/{len(x1.ext)}" + (f" (늦음: {', '.join(stale)})" if stale else ""),
        q["코스피200 종가"]["asof"] == day and q["VKOSPI 종가"]["asof"] == day and q["국고채 3년"]["asof"] >= prev_bd and not stale, "새로 추가")
    vols = [x1.vkospi] + [v["vol"] for v in x1.ext.values()]
    rng_ok = (x1.k200 > 0 and all(5 <= v <= 150 for v in vols) and 0 <= x1.div <= 10 and 0 <= x1.ktb3y <= 15
              and all(-1 <= c <= 1 for c in x1.corr.values()) and all(-1 <= v.get("rf", 0) <= 15 for v in x1.ext.values()))
    chk(3, "값 범위", "지수·주가 > 0, 변동성 5~150, 배당 0~10%, 금리 −1~15%, 상관 −1~1",
        f"변동성 {min(vols):.1f}~{max(vols):.1f}, 국고3년 {x1.ktb3y:.3f}%, 상관 {min(x1.corr.values(), default=0):.2f}~{max(x1.corr.values(), default=0):.2f}",
        rng_ok, "새로 추가")
    moves = {"코스피200": x1.k200 / x0.k200 - 1, **{k: x1.ext[k]["spot"] / x0.ext[k]["spot"] - 1 for k in x1.ext if k in x0.ext}}
    lim_of = lambda k: 0.20 if (mh.ext_meta.get(k) or {}).get("kind") == "stock" else 0.10  # noqa: E731
    big = {k: v for k, v in moves.items() if abs(v) > lim_of(k)}
    dv, dr = x1.vkospi - x0.vkospi, (x1.ktb3y - x0.ktb3y) * 100
    chk(4, "하루 변동 한도(이상치)", "|지수| ≤ 10%, |개별 주식| ≤ 20%, |VKOSPI| ≤ 20pt, |국고3년| ≤ 30bp (넘으면 사람이 확인)",
        f"코스피200 {moves['코스피200']:+.2%} · 지수 최대 |변동| {max(abs(v) for k, v in moves.items() if lim_of(k) == 0.10):.2%}"
        f" · 주식 최대 {max([abs(v) for k, v in moves.items() if lim_of(k) == 0.20] or [0]):.2%} / {dv:+.2f}pt / {dr:+.1f}bp"
        + (f" (넘음: {', '.join(f'{k} {v:+.1%}' for k, v in big.items())})" if big else ""),
        not big and abs(dv) <= 20 and abs(dr) <= 30, "새로 추가")
    cv = q["코스피200 (교차 확인)"]["value"]
    diff = abs(cv / x1.k200 - 1) if cv else None
    chk(5, "두 출처 교차 확인", f"KRX 코스피200과 {q['코스피200 (교차 확인)']['source']} 차이 ≤ 0.05%",
        f"KRX {x1.k200:,.2f} / 비교 {cv:,.2f} ({diff:.4%})" if cv else "비교 값 없음", cv is not None and diff <= 0.0005, "새로 추가")
    # 6. 경로 생성기: 코스피200 ATM 콜 = QuantLib 해석해, 기초자산 3개 상품의 생성 상관 = 목표 상관
    m = x1.market()
    z = G["z"]
    n = min(z.shape[1], 756)
    T = n / 252
    paths = engine.simulate((1.0,), m, z[:, :n, :], 1 / 252)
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
    ok6 = abs(pay.mean() - opt.NPV()) <= 3 * se
    txt6 = f"콜 {pay.mean():.4f} vs {opt.NPV():.4f} (±{3 * se:.4f})"
    p3 = next((p for p in products if p.n >= 3 and p.id in e["products"] and e["products"][p.id].get("value") is not None), None)
    if p3 is not None:
        m3 = x1.market(p3)
        sim = engine.simulate((1.0,) * 3, m3, G["z3"][:4000, :252, :], 1 / 252)
        lr = np.diff(np.log(sim), axis=1).reshape(-1, 3)
        emp = np.corrcoef(lr.T)
        err = float(np.max(np.abs(emp - np.array(m3.corr))))
        ok6 = ok6 and err <= 0.02
        txt6 += f" / {p3.short} 생성 상관 최대 오차 {err:.4f} (≤ 0.02)"
    chk(6, "경로 생성기 = QuantLib 해석해 · 목표 상관", f"{T:.2f}년 ATM 콜 |MC − 해석해| ≤ 표준오차 × 3, 3자산 경로 상관 오차 ≤ 0.02",
        txt6, ok6, "ELS 헤지 프로젝트 7절")
    bad = []
    for p in products:
        r = e["products"].get(p.id)
        if not r:
            continue
        st = r["state"]
        if p.ki is not None and st["ki_hit"] != (st["worst_min"] < p.ki - 1e-12):
            bad.append(f"{p.short} 낙인")
        if st["redeemed"] and st["redeemed"]["date"] == day and r["worst"] < p.terms.barriers[st["redeemed"]["k"]] - 1e-12:
            bad.append(f"{p.short} 상환")
        if r.get("elapsed") != model.bdays(cal, p.initial_date, day):
            bad.append(f"{p.short} 경과일")
    chk(7, "상품 상태 일관성", "낙인 여부 = (발행 후 최저 < 낙인 수준), 조기상환 판정 = 그날 worst ≥ 상환 조건, 경과 영업일 일치",
        "모두 일치" if not bad else ", ".join(bad[:8]), not bad, "새로 추가")
    live = [(p, e["products"][p.id]) for p in products if p.id in e["products"] and e["products"][p.id].get("value") is not None
            and e["products"][p.id]["status"] == "평가"]
    over = [p.short for p, r in live if not (0 < r["value"] <= p.cap()) or r["se"] > 0.5]
    chk(8, "가격 범위 · MC 표준오차", "0 < 가치 ≤ 최대 상환금액, 표준오차 ≤ 0.5",
        (f"가치 {min(r['value'] for _, r in live):.2f}~{max(r['value'] for _, r in live):.2f}, 표준오차 최대 {max(r['se'] for _, r in live):.3f}"
         + (f" (넘음: {', '.join(over[:6])})" if over else "")) if live else "평가 상품 없음", not over, "ELS 헤지 프로젝트 7절(범위) + 표준오차 추가")
    rs = [r for _, r in live]
    sum_err = max((abs((r["value"] - r["prev_recalc"]) - (r["underlying"] + r["vol"] + r["rate"] + r["time"])) for r in rs), default=0.0)
    rep_err = max((abs(r["prev_recalc"] - r["prev_value"]) for r in rs if not r.get("started_today")), default=0.0)
    chk(9, "변동 분해 합 · 재현성", "분해 합 = 실제 변동(오차 < 1e-9), 전일 입력 재계산 = 전일 기록(차이 < 0.005)",
        f"분해 오차 {sum_err:.1e}, 재현 차이 {rep_err:.4f}", sum_err < 1e-9 and rep_err < 0.005, "새로 추가")
    return C


def setup():
    cal = model.krx_calendar()
    products = model.load_products(cal)
    n_max = model.STEPS
    z = model.normals(n_max, model.SEED)
    z_alt = model.normals(n_max, model.SEED_ALT)
    G["z"], G["z_alt"] = z, z_alt
    if any(p.n >= 3 for p in products):
        third = model.normals(n_max, model.SEED_3RD)[..., :1]
        G["z3"] = np.concatenate([z, third], axis=2)
        G["z_alt3"] = np.concatenate([z_alt, model.normals(n_max, model.SEED_3RD + 1)[..., :1]], axis=2)
    return cal, products


def market_history(products, start: date, end: date, cross: str) -> data.MarketHistory:
    mh = data.MarketHistory(start, end, cross=cross)
    mh.load_foreign(asset_meta(products))
    mh.pairs = needed_pairs(products)
    return mh


def show(e: dict, brief: bool = False) -> None:
    print(f"{e['date']} {e['status']}: 점검 {e.get('pass_count', 0)}/9, 상품 {len(e.get('products', {}))}, 경로 통계 {e.get('sims', 0)}회, {e.get('seconds')}초", flush=True)
    if brief:
        for c in e.get("checks", []):
            if not c["pass"]:
                print(f"   실패 {c['no']} {c['item']}: {c['value']}", flush=True)
        return
    for r in list(e.get("products", {}).values())[:6]:
        if r.get("value") is not None:
            print(f"  {r['short']} {r['value']:.2f} ({r['change']:+.2f} = 기초 {r['underlying']:+.2f} 변동성 {r['vol']:+.2f} 금리 {r['rate']:+.2f} "
                  f"시간 {r['time']:+.2f} 잔여 {r['unexplained']:+.3f}) {','.join(r['flags'])}")


def main() -> int:
    global WORKERS
    ap = argparse.ArgumentParser()
    ap.add_argument("--backfill", nargs=2, metavar=("START", "END"))
    ap.add_argument("--chunk", action="store_true", help="--backfill 구간만 계산해 state/history/에 그 날짜 파일만 쓴다(Actions 병렬용, 화면은 안 만듦)")
    ap.add_argument("--workers", type=int, default=1, help="상품별 병렬 실행 프로세스 수")
    ap.add_argument("--where", default="GitHub Actions" if os.environ.get("GITHUB_ACTIONS") else "로컬")
    a = ap.parse_args()
    WORKERS = a.workers
    cal, products = setup()
    history = load_history()
    if a.backfill:
        s, t = date.fromisoformat(a.backfill[0]), date.fromisoformat(a.backfill[1])
        mh = market_history(products, s - timedelta(days=200), t, "naver")
        print("수집 오류:", mh.errors) if mh.errors else None
        days, d = [], model.qd(s)
        while d <= model.qd(t):
            if cal.isBusinessDay(d):
                days.append(model.iso(d))
            d += 1
        history = [] if a.chunk else [h for h in history if h["date"] < days[0]]
        for day in days:
            prev = next((h for h in reversed(history) if h["date"] < day and h["status"] == "완료"), None)
            e = revalue(day, mh, prev, cal, products, "과거 데이터 재계산", True)
            history.append(e)
            show(e, brief=True)
            if prev:                                     # 메모리: 전일 그릭스 원값은 다음 날만 필요
                for r in prev.get("products", {}).values():
                    r.pop("greeks_raw", None)
        if a.chunk:
            HIST_DIR.mkdir(parents=True, exist_ok=True)
            for x in history:
                (HIST_DIR / f"{x['date']}.json").write_text(json.dumps(_round(slim_entry(x, x is history[-1])), ensure_ascii=False,
                                                                   separators=(",", ":")), encoding="utf-8")
            return 0
        save_history(history)
        report.write_all(history, cal, rewrite_all=True)
        return 0
    now = data.now_kst()
    d = cal.adjust(model.qd(now.date()) - 1, ql.Preceding)   # 오늘 이전의 가장 최근 영업일: 해외 종가까지 모두 나온 날
    target = model.iso(d)
    last_done = max((h["date"] for h in history if h["status"] == "완료"), default=None)
    # 마지막 완료 기록 다음 영업일부터 target까지 빠진 날을 모두 채운다(수집 실패로 비었던 날 포함)
    todo, q = [], model.qd(last_done) + 1 if last_done else d
    while q <= d:
        if cal.isBusinessDay(q):
            todo.append(model.iso(q))
        q += 1
    if not todo:
        print(f"{target}: 이미 기록이 있음, 건너뜀")
        return 0
    run_url = ""
    if os.environ.get("GITHUB_RUN_ID"):
        run_url = f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    end = date.fromisoformat(target)
    mh = market_history(products, date.fromisoformat(todo[0]) - timedelta(days=260), end, "naver")   # 날짜로 값을 찾는 출처
    code = 0
    for day in todo:
        history = [h for h in history if h["date"] != day]
        prev = next((h for h in reversed(history) if h["date"] < day and h["status"] == "완료"), None)
        e = revalue(day, mh, prev, cal, products, a.where, False, run_url)
        history.append(e)
        history.sort(key=lambda x: x["date"])
        save_history(history, only={day} | ({prev["date"]} if prev else set()))
        show(e)
        if e["status"] != "완료":
            code = 2
            break                                         # 그 뒤 날짜는 전일 기록이 없으니 다음 실행에서
    report.write_all(history, cal)
    return code

if __name__ == "__main__":
    sys.exit(main())
