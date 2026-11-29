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
    total = int(json.loads(_get(ECOS_URL.format(a=1, b=1, start=s, end=e)))["StatisticSearch"]["list_total_count"])
    rows = []
    for a in range(1, total + 1, 10):
        rows += json.loads(_get(ECOS_URL.format(a=a, b=min(a + 9, total), start=s, end=e)))["StatisticSearch"]["row"]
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


class MarketHistory:
    """평가에 필요한 일별 시계열을 한 번에 받아 두고 날짜로 꺼낸다(원자료는 저장소에 남기지 않는다)."""

    def __init__(self, start: date, end: date, cross: str = "yahoo"):
        self.fetched_at = stamp()
        self.errors: dict[str, str] = {}
        self.k200, self.vk, self.ktb = {}, {}, []
        try:
            self.k200 = {r["date"]: r for r in krx_index_history("k200", start, end)}
        except Exception as e:
            self.errors["코스피200"] = str(e)
        try:
            self.vk = {r["date"]: r for r in krx_index_history("vkospi", start, end)}
        except Exception as e:
            self.errors["VKOSPI"] = str(e)
        try:
            self.ktb = ecos_ktb3y_history(start - timedelta(days=20), end)
        except Exception as e:
            self.errors["국고채 3년"] = str(e)
        self.ecos_url = ecos_url(start - timedelta(days=20), end)
        self.cross_mode = cross
        self.naver: dict[str, float] = {}
        if cross == "naver":
            try:
                self.naver = naver_k200_history()
            except Exception as e:
                self.errors["교차 확인(네이버)"] = str(e)

    def ktb_asof(self, d: str) -> tuple[str | None, float | None]:
        ok = [r for r in self.ktb if r[0] <= d]
        return ok[-1] if ok else (None, None)
