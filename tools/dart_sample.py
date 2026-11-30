"""개발용: 증권사별 공시 원문(공모개요·권리내용)을 .cache/dart/에 받아 둔다. DART가 이 PC 접속을 끊을 때 Actions에서 돌려 산출물로 받는다.

사용법: python tools/dart_sample.py 2026-06-01 2026-07-31 [서류 수/증권사]
"""
from __future__ import annotations

import http.cookiejar
import html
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

from tools.setup_products import DART, fetch  # noqa: E402
from els_daily import data  # noqa: E402


def filings(start: date, end: date) -> list[tuple[str, str]]:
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
            n = 0
            for tr in re.findall(r"<tr>(.*?)</tr>", s, re.S):
                m = re.search(r"rcpNo=(\d+)", tr)
                if not m:
                    continue
                n += 1
                t = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", tr)))
                if "일괄신고추가서류(파생결합증권-주가연계증권)" in t and "정정" not in t:
                    iss = re.search(r"\d+ \S (\S+)", t)
                    out.append((m.group(1), iss.group(1) if iss else "?"))
            time.sleep(0.6)
            if n < 100:
                break
        a = b + timedelta(days=1)
    return sorted(set(out))


def nodes(rcp: str) -> list[dict]:
    s = fetch(f"{DART}/dsaf001/main.do?rcpNo={rcp}")
    pat = (r"node\d\['text'\] = \"([^\"]*)\";.*?node\d\['dcmNo'\] = \"(\d+)\";.*?node\d\['eleId'\] = \"(\d+)\";"
           r".*?node\d\['offset'\] = \"(\d+)\";.*?node\d\['length'\] = \"(\d+)\";")
    return [dict(zip(("text", "dcm", "ele", "off", "ln"), m.groups())) for m in re.finditer(pat, s, re.S)]


def section_url(rcp: str, n: dict) -> str:
    return f"{DART}/report/viewer.do?rcpNo={rcp}&dcmNo={n['dcm']}&eleId={n['ele']}&offset={n['off']}&length={n['ln']}&dtd=dart4.xsd"


if __name__ == "__main__":
    s, e = date.fromisoformat(sys.argv[1]), date.fromisoformat(sys.argv[2])
    per = int(sys.argv[3]) if len(sys.argv) > 3 else 3
    fl = filings(s, e)
    (ROOT / ".cache").mkdir(exist_ok=True)
    (ROOT / ".cache" / "filings.json").write_text(json.dumps(fl, ensure_ascii=False), encoding="utf-8")
    seen: dict[str, int] = {}
    for rcp, iss in fl:
        if iss == "삼성증권" or seen.get(iss, 0) >= per:
            continue
        seen[iss] = seen.get(iss, 0) + 1
        for n in nodes(rcp):
            if "공모개요" in n["text"] or "증권의 주요 권리내용" in n["text"]:
                fetch(section_url(rcp, n))
        print(iss, rcp, flush=True)
