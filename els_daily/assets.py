"""기초자산 목록과 해외 시장데이터.

- 공시에 적힌 기초자산 이름(예: [S&P500], [NVIDIA(NVDA UW)], [삼성전자])을 내부 이름과 시세 출처로 바꾼다.
- 해외 지수·주식·환율 종가: Yahoo Finance(무료 공식 시계열이 없어 대신 씀, 가정 시트에 적음)
- 해외 단기금리: 미국 SOFR(뉴욕연준), 유로 €STR(ECB), 홍콩 HIBOR 1일물(HKMA), 일본 TONA(일본은행)
"""
from __future__ import annotations

import json
import math
import re
import urllib.parse
from datetime import date, datetime, timedelta, timezone

from . import data

# 지수: 공시 이름 → (내부 이름, Yahoo 기호, 통화, 배당수익률 가정)
INDEX = {
    "KOSPI200": ("KOSPI200", None, "KRW", None),          # KRX 종가·배당, VKOSPI
    "S&P500": ("S&P500", "^GSPC", "USD", 0.013),
    "NKY225": ("NKY225", "^N225", "JPY", 0.018),
    "NIKKEI225": ("NKY225", "^N225", "JPY", 0.018),
    "EUROSTOXX50": ("EUROSTOXX50", "^STOXX50E", "EUR", 0.030),
    "HSCEI": ("HSCEI", "^HSCE", "HKD", 0.035),
}
# 국내 주식: 공시 이름 → (내부 이름, Yahoo 기호)
KR_STOCK = {
    "삼성전자": ("삼성전자", "005930.KS"), "삼성전자 보통주": ("삼성전자", "005930.KS"),
    "SK하이닉스": ("SK하이닉스", "000660.KS"), "에스케이하이닉스": ("SK하이닉스", "000660.KS"),
    "에스케이하이닉스보통주": ("SK하이닉스", "000660.KS"), "SK하이닉스 보통주": ("SK하이닉스", "000660.KS"),
    "현대차": ("현대차", "005380.KS"), "현대자동차": ("현대차", "005380.KS"), "현대자동차보통주": ("현대차", "005380.KS"),
    "현대자동차 보통주": ("현대차", "005380.KS"),
    "HD현대중공업": ("HD현대중공업", "329180.KS"), "에이치디현대중공업": ("HD현대중공업", "329180.KS"),
    "에이치디현대중공업보통주": ("HD현대중공업", "329180.KS"),
}
# 미국 주식: 회사 이름(소문자 일부) → 기호
US_NAME = {"micron": "MU", "tesla": "TSLA", "테슬라": "TSLA", "palantir": "PLTR", "팔란티어": "PLTR", "advanced micro": "AMD",
           "broadcom": "AVGO", "브로드컴": "AVGO", "nvidia": "NVDA", "엔비디아": "NVDA", "intel": "INTC", "인텔": "INTC",
           "alphabet": "GOOGL", "apple": "AAPL", "애플": "AAPL", "microsoft": "MSFT", "마이크로소프트": "MSFT", "amazon": "AMZN",
           "아마존": "AMZN", "meta platforms": "META", "netflix": "NFLX", "coinbase": "COIN", "마이크론": "MU"}
KR_EXTRA = {"LG에너지솔루션": ("LG에너지솔루션", "373220.KS"), "엘지에너지솔루션": ("LG에너지솔루션", "373220.KS"),
            "기아": ("기아", "000270.KS"), "NAVER": ("NAVER", "035420.KS"), "네이버": ("NAVER", "035420.KS"),
            "삼성바이오로직스": ("삼성바이오로직스", "207940.KS"), "한화에어로스페이스": ("한화에어로스페이스", "012450.KS"),
            "POSCO홀딩스": ("POSCO홀딩스", "005490.KS"), "포스코홀딩스": ("POSCO홀딩스", "005490.KS"), "셀트리온": ("셀트리온", "068270.KS"),
            "카카오": ("카카오", "035720.KS"), "삼성SDI": ("삼성SDI", "006400.KS"), "LG화학": ("LG화학", "051910.KS")}
FX = {"USD": "KRW=X", "JPY": "JPYKRW=X", "EUR": "EURKRW=X", "HKD": "HKDKRW=X"}
VOL_WINDOW, CORR_WINDOW = 60, 120


def resolve(raw: str) -> dict | None:
    """공시 이름 하나 → {name, yahoo, ccy, div, kind}. 모르는 이름이면 None."""
    s = re.sub(r"\s+", " ", raw.strip())
    key = re.sub(r"\s+", "", s).upper().replace("지수", "").replace("INDEX", "")
    for k, (name, yh, ccy, div) in INDEX.items():
        if key == k.upper():
            return {"name": name, "yahoo": yh, "ccy": ccy, "div": div, "kind": "index"}
    if key in ("EUROSTOXX", "ESTX50", "SX5E"):
        return resolve("EUROSTOXX50")
    m = re.search(r"\(\s*(?:Bloomberg\s*Ticker\s*:\s*)?([A-Z][A-Z.]{0,5})(?:\s+U[WNQSA])?\s*\)", s)
    if m and m.group(1) not in ("ELS", "KRX"):
        t = m.group(1).replace(".", "-")
        return {"name": t, "yahoo": t, "ccy": "USD", "div": 0.0, "kind": "stock"}
    low = s.lower()
    for k, t in US_NAME.items():
        if k in low:
            return {"name": t, "yahoo": t, "ccy": "USD", "div": 0.0, "kind": "stock"}
    if re.fullmatch(r"[A-Z]{2,5}", s.strip()):
        return {"name": s.strip(), "yahoo": s.strip(), "ccy": "USD", "div": 0.0, "kind": "stock"}
    k2 = re.sub(r"\s*(보통주|우선주)$", "", s).replace(" ", "")
    for k, (name, yh) in {**KR_STOCK, **KR_EXTRA}.items():
        if k2 == re.sub(r"(보통주)$", "", k.replace(" ", "")):
            return {"name": name, "yahoo": yh, "ccy": "KRW", "div": 0.0, "kind": "stock"}
    return None


def split_names(raw: str) -> list[str]:
    """공모개요의 기초자산 칸 → 이름 목록. '/', ',', '및', 줄바꿈으로 나누고, 그래도 안 풀리면 공백으로 나눠 본다."""
    parts = [x.strip() for x in re.split(r"\s*/\s*|\s*,\s*(?!Inc|INC|Ltd)|\s+및\s+|\s*·\s*", raw) if x.strip()]
    out = []
    for x in parts:
        multi = re.findall(r"[^()]+?\(\s*[A-Z]{1,5}(?:\s+U[WNQSA])?\s*\)", x)
        if len(multi) > 1:
            out += [y.strip() for y in multi]
            continue
        kr = re.findall(r"\S+\s*보통주", x)
        if kr and all(resolve(k) for k in kr) and (len(kr) > 1 or resolve(x.replace(kr[0], "").strip() or "-")):
            rest = x
            for k in kr:
                rest = rest.replace(k, " ")
            out += [k.strip() for k in kr] + [y for y in rest.split() if y.strip()]
            continue
        if resolve(x) or " " not in x:
            out.append(x)
            continue
        toks = x.split(" ")
        if all(resolve(t) for t in toks):
            out += toks
            continue
        m = re.findall(r"[^()]+\([A-Z]{1,5}\)", x)
        out += [y.strip() for y in m] if m else [x]
    return out


def yahoo_history(sym: str, rng: str = "2y") -> dict[str, float]:
    """{거래소 현지 날짜: 종가}."""
    rows, _ = data.yahoo_series_raw(sym, rng)
    return dict(rows)


# ── 해외 단기금리(연 %, 일별) ────────────────────────────────────────────────────
def sofr_history(n: int = 400) -> dict[str, float]:
    j = json.loads(data._get(f"https://markets.newyorkfed.org/api/rates/secured/sofr/last/{n}.json"))
    return {r["effectiveDate"]: float(r["percentRate"]) for r in j["refRates"]}


def estr_history(n: int = 400) -> dict[str, float]:
    body = data._get(f"https://data-api.ecb.europa.eu/service/data/EST/B.EU000A2X2A25.WT?lastNObservations={n}&format=csvdata").decode()
    lines = body.strip().splitlines()
    head = lines[0].split(",")
    i_d, i_v = head.index("TIME_PERIOD"), head.index("OBS_VALUE")
    out = {}
    for ln in lines[1:]:
        c = ln.split(",")
        try:
            out[c[i_d]] = float(c[i_v])
        except (ValueError, IndexError):
            pass
    return out


def hibor_history(n: int = 400) -> dict[str, float]:
    out, off = {}, 0
    while len(out) < n:
        u = ("https://api.hkma.gov.hk/public/market-data-and-statistics/daily-monetary-statistics/daily-figures-interbank-liquidity?"
             + urllib.parse.urlencode({"pagesize": 100, "offset": off}))
        recs = json.loads(data._get(u))["result"]["records"]
        if not recs:
            break
        for r in recs:
            if r.get("hibor_overnight") is not None:
                out[r["end_of_date"]] = float(r["hibor_overnight"])
        off += 100
    return out


def tona_history(start: date) -> dict[str, float]:
    u = ("https://www.stat-search.boj.or.jp/api/v1/getDataCode?format=json&lang=en&db=FM01&code=STRDCLUCON&startDate="
         + start.strftime("%Y%m"))
    j = json.loads(data._get(u))
    out = {}
    for s in j.get("RESULTSET", []):
        vals = s.get("VALUES", {})
        for d, v in zip(vals.get("SURVEY_DATES", []), vals.get("VALUES", [])):
            if v is not None:
                ds = str(d)
                out[f"{ds[:4]}-{ds[4:6]}-{ds[6:8]}"] = float(v)
    return out


RATE_SRC = {
    "USD": ("SOFR(뉴욕연준)", "https://markets.newyorkfed.org/api/rates/secured/sofr/last/400.json", sofr_history),
    "EUR": ("€STR(ECB)", "https://data-api.ecb.europa.eu/service/data/EST/B.EU000A2X2A25.WT", estr_history),
    "HKD": ("HIBOR 1일물(HKMA)", "https://api.hkma.gov.hk/public/market-data-and-statistics/daily-monetary-statistics/daily-figures-interbank-liquidity", hibor_history),
    "JPY": ("TONA 무담보 콜 1일물(일본은행)", "https://www.stat-search.boj.or.jp/api/v1/getDataCode?db=FM01&code=STRDCLUCON", None),
}


def asof(series: dict[str, float], d: str) -> tuple[str | None, float | None]:
    ks = [k for k in series if k <= d]
    if not ks:
        return None, None
    k = max(ks)
    return k, series[k]


def log_returns(series: dict[str, float], d: str, n: int) -> dict[str, float]:
    ks = sorted(k for k in series if k <= d)[-(n + 1):]
    return {b: math.log(series[b] / series[a]) for a, b in zip(ks, ks[1:]) if series[a] > 0 and series[b] > 0}


def stdev(x: list[float]) -> float:
    m = sum(x) / len(x)
    return math.sqrt(sum((v - m) ** 2 for v in x) / (len(x) - 1))


def corr_joint(a: dict[str, float], b: dict[str, float], d: str, n: int) -> float | None:
    """두 시계열의 같은 날짜 종가로 만든 로그수익률 상관(최근 n개)."""
    ks = sorted(set(a) & set(b))
    ks = [k for k in ks if k <= d][-(n + 1):]
    if len(ks) < 30:
        return None
    ra = [math.log(a[y] / a[x]) for x, y in zip(ks, ks[1:])]
    rb = [math.log(b[y] / b[x]) for x, y in zip(ks, ks[1:])]
    ma, mb = sum(ra) / len(ra), sum(rb) / len(rb)
    sa = math.sqrt(sum((v - ma) ** 2 for v in ra))
    sb = math.sqrt(sum((v - mb) ** 2 for v in rb))
    return sum((x - ma) * (y - mb) for x, y in zip(ra, rb)) / (sa * sb) if sa and sb else None


def now_stamp() -> str:
    return datetime.now(timezone(timedelta(hours=9))).strftime("%Y-%m-%d %H:%M:%S KST")
