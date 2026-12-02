"""시장데이터 수집. 공식 출처를 먼저 쓰고, 받은 주소·시각·기준일을 같이 남긴다.

- 코스피200 종가·배당수익률, VKOSPI 종가: 한국거래소 지수 사이트(index.krx.co.kr) 개별지수 '데이터' 화면(일별)
- 국고채 3년: 한국은행 ECOS Open API(공개 sample 키, 한 번에 10행)
- 교차 확인: 매일 실행은 Yahoo Finance ^KS200, 과거 재계산은 네이버 금융 차트(KPI200)
"""
from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

KST = timezone(timedelta(hours=9))
UA = {"User-Agent": "Mozilla/5.0 (els-daily-reval; personal study)"}

KRX_IDX_DATA_PAGE = "https://index.krx.co.kr/contents/MKD/03/0304/03040101/MKD03040101T2.jsp"
KRX_HOLIDAY_PAGE = "https://open.krx.co.kr/contents/MKD/01/0110/01100305/MKD01100305.jsp"
ECOS_URL = "https://ecos.bok.or.kr/api/StatisticSearch/sample/json/kr/{a}/{b}/817Y002/D/{start}/{end}/010200000"
YAHOO_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range={rng}&interval=1d"
NAVER_URL = "https://fchart.stock.naver.com/sise.nhn?symbol=KPI200&timeframe=day&count={n}&requestType=0"

# KRX 개별지수 코드(지수 사이트 화면의 ind_tp_cd, idx_ind_cd, idx_cd)
KRX_INDEX = {"k200": ("1", "028", "1028", "코스피 200"), "vkospi": ("1", "300", "1300", "코스피 200 변동성지수")}


def now_kst() -> datetime:
    return datetime.now(KST)


def stamp() -> str:
    return now_kst().strftime("%Y-%m-%d %H:%M:%S KST")


def _get(url: str, data: bytes | None = None, headers: dict | None = None, tries: int = 3) -> bytes:
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers={**UA, **(headers or {})})
            with urllib.request.urlopen(req, timeout=40) as r:
                return r.read()
        except Exception as e:  # 일시 오류는 잠깐 쉬고 다시
            last = e
            time.sleep(3 * (i + 1))
    raise RuntimeError(f"{url} 받기 실패: {last}")


def _num(s: str) -> float:
    return float(str(s).replace(",", ""))


def krx_index_history(key: str, start: date, end: date) -> list[dict]:
    """한국거래소 지수 사이트 개별지수 '데이터' 화면의 일별 시세. [{date, close, div}] (오래된 날짜부터)."""
    tp, ind, cd, _ = KRX_INDEX[key]
    bld = "/IDX/03/0304/03040101/mkd03040101T2_02"
    otp = _get("https://index.krx.co.kr/contents/COM/GenerateOTP.jspx?" + urllib.parse.urlencode({"bld": bld, "name": "form"}),
               headers={"Referer": KRX_IDX_DATA_PAGE}).decode()
    params = {"ind_tp_cd": tp, "idx_ind_cd": ind, "idx_cd": cd, "add_data_yn": "", "fromdate": start.strftime("%Y%m%d"),
              "todate": end.strftime("%Y%m%d"), "chartType": "line", "chartStandard": "srate",
              "pagePath": "/contents/MKD/03/0304/03040101/MKD03040101T2.jsp", "code": otp}
    body = _get("https://index.krx.co.kr/contents/IDX/99/IDX99000001.jspx", data=urllib.parse.urlencode(params).encode(),
                headers={"Referer": KRX_IDX_DATA_PAGE})
    rows = json.loads(body)["output"]
    out = [{"date": r["trd_dd"].replace("/", "-"), "close": _num(r["clsprc_idx"]), "div": _num(r.get("div_yd", "0") or 0)} for r in rows]
    return sorted(out, key=lambda r: r["date"])


def ecos_ktb3y_history(start: date, end: date) -> list[tuple[str, float]]:
    """국고채 3년 일별(연 %). 공개 sample 키는 한 번에 10행이라 나눠 받는다."""
    s, e = start.strftime("%Y%m%d"), end.strftime("%Y%m%d")
    total = int(json.loads(_get(ECOS_URL.format(a=1, b=1, start=s, end=e), tries=6))["StatisticSearch"]["list_total_count"])
    rows = []
    for a in range(1, total + 1, 10):
        rows += json.loads(_get(ECOS_URL.format(a=a, b=min(a + 9, total), start=s, end=e), tries=6))["StatisticSearch"]["row"]
    f = lambda x: f"{x[:4]}-{x[4:6]}-{x[6:]}"  # noqa: E731
    return sorted((f(r["TIME"]), float(r["DATA_VALUE"])) for r in rows)


def ecos_url(start: date, end: date) -> str:
    return ECOS_URL.format(a=1, b=10, start=start.strftime("%Y%m%d"), end=end.strftime("%Y%m%d"))


def yahoo_ks200() -> tuple[float | None, str | None, str]:
    """(값, 기준일, 오류). 매일 실행 때 KRX 종가와 비교만 한다."""
    try:
        meta = json.loads(_get(YAHOO_URL.format(sym="%5EKS200", rng="5d")))["chart"]["result"][0]["meta"]
        return float(meta["regularMarketPrice"]), datetime.fromtimestamp(meta["regularMarketTime"], KST).date().isoformat(), ""
    except Exception as e:
        return None, None, str(e)


def yahoo_series_raw(sym: str, rng: str = "2y") -> tuple[list[tuple[str, float]], dict]:
    """[(거래소 현지 날짜, 종가)], meta."""
    j = json.loads(_get(YAHOO_URL.format(sym=urllib.parse.quote(sym), rng=rng)))["chart"]["result"][0]
    tz = timezone(timedelta(seconds=j["meta"].get("gmtoffset", 0)))
    closes = j["indicators"]["quote"][0].get("close") or []
    rows = [(datetime.fromtimestamp(t, tz).date().isoformat(), float(c)) for t, c in zip(j.get("timestamp", []), closes) if c is not None]
    return rows, j["meta"]


def yahoo_ks200_on(day: str) -> tuple[float | None, str | None, str]:
    """매일 실행 교차 확인: 평가일 코스피200 종가(Yahoo ^KS200 마지막 값). 기준일이 다르면 값 없음."""
    v, d, err = yahoo_ks200()
    if v is not None and d != day:
        return None, d, f"Yahoo 마지막 값 기준일 {d} ≠ 평가일 {day}"
    return v, d, err


def naver_k200_history(n: int = 400) -> dict[str, float]:
    """과거 재계산 때 교차 확인용 코스피200 종가."""
    body = _get(NAVER_URL.format(n=n)).decode("euc-kr", "ignore")
    rows = re.findall(r'data="(\d{8})\|[^|]*\|[^|]*\|[^|]*\|([\d.]+)\|', body)
    return {f"{d[:4]}-{d[4:6]}-{d[6:]}": float(c) for d, c in rows}


def krx_holidays(year: int) -> list[str]:
    """한국거래소 정보데이터시스템 '휴장일' 목록(YYYY-MM-DD)."""
    bld = "MKD/01/0110/01100305/mkd01100305_01"
    otp = _get("https://open.krx.co.kr/contents/COM/GenerateOTP.jspx?" +
               urllib.parse.urlencode({"bld": bld, "name": "form"}), headers={"Referer": KRX_HOLIDAY_PAGE})
    params = {"search_bas_yy": str(year), "gridTp": "KRX", "pagePath": "/contents/MKD/01/0110/01100305/MKD01100305.jsp"}
    body = _get("https://open.krx.co.kr/contents/OPN/99/OPN99000001.jspx",
                data=urllib.parse.urlencode({**params, "code": otp.decode()}).encode(), headers={"Referer": KRX_HOLIDAY_PAGE})
    return [r["calnd_dd"] for r in json.loads(body)["block1"]]


KRX_CACHE = Path(__file__).resolve().parents[1] / "state" / "krx_cache.json"


def load_krx_cache() -> dict | None:
    return json.loads(KRX_CACHE.read_text(encoding="utf-8")) if KRX_CACHE.exists() else None


def save_krx_cache(start: date, end: date) -> dict:
    """한국거래소 지수 사이트에서 코스피200 종가·배당수익률과 VKOSPI를 받아 state/krx_cache.json에 합친다(국내 PC에서 실행)."""
    k = {r["date"]: r for r in krx_index_history("k200", start, end)}
    v = {r["date"]: r for r in krx_index_history("vkospi", start, end)}
    old = load_krx_cache() or {"days": {}}
    days = {**old["days"], **{d: {"k200": k[d]["close"], "div": k[d]["div"], "vkospi": v[d]["close"]} for d in k if d in v}}
    out = {"source": "한국거래소 지수 사이트(index.krx.co.kr) 개별지수 데이터 화면", "url": KRX_IDX_DATA_PAGE,
           "fetched_at": stamp(), "days": dict(sorted(days.items())[-400:])}
    KRX_CACHE.write_text(json.dumps(out, ensure_ascii=False, indent=0), encoding="utf-8")
    return out


def k200_closes(start: date, end: date) -> dict[str, float]:
    """최초기준가격용 코스피200 종가: KRX 직접 → 국내 PC가 올린 KRX 값 → 네이버 금융 차트(같은 KRX 종가)."""
    try:
        return {r["date"]: r["close"] for r in krx_index_history("k200", start, end)}
    except Exception:
        out = {d: v["k200"] for d, v in (load_krx_cache() or {"days": {}})["days"].items()}
        try:
            out = {**naver_k200_history(), **out}
        except Exception:
            pass
        return out


class MarketHistory:
    """평가에 필요한 일별 시계열을 한 번에 받아 두고 날짜로 꺼낸다(원자료는 저장소에 남기지 않는다)."""

    def __init__(self, start: date, end: date, cross: str = "yahoo"):
        self.fetched_at = stamp()
        self.errors: dict[str, str] = {}
        self.k200, self.vk, self.ktb = {}, {}, []
        self.krx_via = "직접 조회"
        try:
            self.k200 = {r["date"]: r for r in krx_index_history("k200", start, end)}
        except Exception as e:
            self.errors["코스피200"] = str(e)
        try:
            self.vk = {r["date"]: r for r in krx_index_history("vkospi", start, end)}
        except Exception as e:
            self.errors["VKOSPI"] = str(e)
        if "코스피200" in self.errors or "VKOSPI" in self.errors:
            # 한국거래소 지수 사이트는 해외 IP(GitHub 서버)를 막는다(403). 국내 PC가 받아 올린 KRX 값(state/krx_cache.json)을 쓴다.
            cache = load_krx_cache()
            if cache:
                for d, v in cache["days"].items():
                    if start.isoformat() <= d <= end.isoformat():
                        self.k200.setdefault(d, {"date": d, "close": v["k200"], "div": v["div"]})
                        self.vk.setdefault(d, {"date": d, "close": v["vkospi"], "div": 0.0})
                self.krx_via = f"국내 PC가 받아 올린 KRX 값(받은 시각 {cache['fetched_at']})"
                for k in ("코스피200", "VKOSPI"):
                    if k in self.errors:
                        self.errors[k] = "해외 IP 차단(403) → " + self.krx_via
        try:
            self.ktb = ecos_ktb3y_history(start - timedelta(days=20), end)
        except Exception as e:
            self.errors["국고채 3년"] = str(e)
        self.ecos_url = ecos_url(start - timedelta(days=20), end)
        self.cross_mode = cross
        self.ext_meta, self.px, self.fx, self.rates = {}, {}, {}, {}
        self.naver: dict[str, float] = {}
        if cross == "naver":
            try:
                self.naver = naver_k200_history()
            except Exception as e:
                self.errors["교차 확인(네이버)"] = str(e)

    def load_foreign(self, names: dict) -> None:
        """names = {내부 이름: {yahoo, ccy, div}}. 해외·주식 종가, 환율, 통화별 단기금리를 받아 둔다."""
        from . import assets
        self.ext_meta = names
        self.px: dict[str, dict] = {}
        self.fx: dict[str, dict] = {}
        self.rates: dict[str, dict] = {}
        for nm, a in names.items():
            if nm == "KOSPI200":
                continue
            try:
                self.px[nm] = assets.yahoo_history(a["yahoo"])
            except Exception as e:
                self.errors[nm] = str(e)
        for ccy in sorted({a["ccy"] for a in names.values()} - {"KRW"}):
            try:
                self.fx[ccy] = assets.yahoo_history(assets.FX[ccy])
            except Exception as e:
                self.errors[f"환율 {ccy}"] = str(e)
            src = assets.RATE_SRC[ccy]
            try:
                self.rates[ccy] = src[2]() if src[2] else assets.tona_history(date(2026, 1, 1))
            except Exception as e:
                self.errors[f"금리 {ccy}"] = str(e)
        # 일본은행 API는 자주 멈춘다: 받지 못하면 마지막으로 받아 둔 값(state/rates_cache.json)을 쓰고 점검 표에 표시
        cache = Path(__file__).resolve().parents[1] / "state" / "rates_cache.json"
        old = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else {}
        for ccy in self.fx:
            if self.rates.get(ccy):
                old[ccy] = dict(sorted(self.rates[ccy].items())[-400:])
            elif old.get(ccy):
                self.rates[ccy] = old[ccy]
                self.errors.setdefault(f"금리 {ccy}", "")
                self.errors[f"금리 {ccy}"] = (self.errors[f"금리 {ccy}"] + " → 마지막으로 받은 값 사용").strip()
        cache.write_text(json.dumps(old, ensure_ascii=False, indent=0), encoding="utf-8")

    def ktb_asof(self, d: str) -> tuple[str | None, float | None]:
        ok = [r for r in self.ktb if r[0] <= d]
        return ok[-1] if ok else (None, None)
