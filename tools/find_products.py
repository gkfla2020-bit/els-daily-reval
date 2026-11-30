"""DART에서 삼성증권이 공모한 ELS를 모두 찾아 state/dart_index.json(상품 번호 → 접수번호)에 저장한다.

순서: 공시서류검색(발행공시, 기간별) → '일괄신고추가서류(파생결합증권-주가연계증권)' 중 삼성증권만 →
각 서류의 'Ⅱ. 증권의 주요 권리내용'마다 상품 번호를 모은다(기초자산 판별은 setup_products.py).

사용법: python tools/find_products.py 2026-06-01 2026-11-25
       python tools/find_products.py              # 최근 45일(매일 자동 실행)
"""
from __future__ import annotations

import html
import http.cookiejar
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.setup_products import DART, _txt, fetch, sections, underlyings  # noqa: E402
from els_daily import data  # noqa: E402

OUT = ROOT / "state" / "dart_index.json"


def filings(start: date, end: date) -> list[str]:
    cj = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    op.open(urllib.request.Request(f"{DART}/dsab007/main.do", headers=data.UA)).read()
    out, a = [], start
    while a <= end:
        b = min(a + timedelta(days=13), end)
        for page in range(1, 20):
            form = urllib.parse.urlencode({"publicType": "C003", "startDate": a.strftime("%Y%m%d"), "endDate": b.strftime("%Y%m%d"),
                                           "maxResults": 100, "currentPage": page, "sort": "date", "series": "desc"}).encode()
            s = op.open(urllib.request.Request(f"{DART}/dsab007/detailSearch.ax", data=form,
                                               headers={**data.UA, "Referer": f"{DART}/dsab007/main.do"})).read().decode()
            rows = re.findall(r"<tr>(.*?)</tr>", s, re.S)
            n = 0
            for tr in rows:
                m = re.search(r"rcpNo=(\d+)", tr)
                if not m:
                    continue
                n += 1
                t = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", tr)))
                if "삼성증권" in t and "일괄신고추가서류(파생결합증권-주가연계증권)" in t and "정정" not in t:
                    out.append(m.group(1))
            time.sleep(0.6)
            if n < 100:
                break
        a = b + timedelta(days=1)
    return sorted(set(out))


def _get_slow(url: str) -> str:
    """DART가 요청이 몰리면 연결을 끊는다. 길게 쉬었다가 다시 받는다."""
    for i in range(6):
        try:
            return data._get(url, tries=1).decode("utf-8", "ignore")
        except Exception:
            time.sleep(15 * (i + 1))
    raise RuntimeError(f"받기 실패: {url}")


def main(start: str, end: str) -> None:
    idx = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    scanned = set(idx.pop("_scanned", []))
    rcps = filings(date.fromisoformat(start), date.fromisoformat(end))
    print(f"삼성증권 주가연계증권 일괄신고추가서류 {len(rcps)}건 (이미 본 서류 {len(scanned & set(rcps))}건)", flush=True)
    for rcp in rcps:
        if rcp in scanned:
            continue
        for sec in sections(rcp):
            url = (f"{DART}/report/viewer.do?rcpNo={rcp}&dcmNo={sec['dcm']}&eleId={sec['ele']}&offset={sec['off']}"
                   f"&length={sec['ln']}&dtd=dart4.xsd")
            t = _txt(fetch(url))
            m = re.search(r"수익률(?:그래프|조견표)_(\d+)", t)
            if m and underlyings(t):
                idx[m.group(1)] = rcp
        scanned.add(rcp)
        OUT.write_text(json.dumps({**dict(sorted(idx.items())), "_scanned": sorted(scanned)}, ensure_ascii=False, indent=1), encoding="utf-8")
        print(rcp, "→ 누적", len(idx), flush=True)
    print(f"상품 {len(idx)}개 → {OUT.relative_to(ROOT)}")

if __name__ == "__main__":
    if len(sys.argv) >= 3:
        main(sys.argv[1], sys.argv[2])
    else:
        today = data.now_kst().date()
        main((today - timedelta(days=45)).isoformat(), today.isoformat())
