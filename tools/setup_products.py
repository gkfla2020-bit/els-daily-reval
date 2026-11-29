"""한 번만 돌리는 준비 단계: 실제 공시된 ELS 조건을 DART에서 읽어 state/products.json에 저장한다.

- 상품 조건: 금융감독원 전자공시(DART) '일괄신고추가서류(파생결합증권-주가연계증권)'의 'Ⅱ. 증권의 주요 권리내용'
  (최초기준가격 결정일, 중간기준가격 결정일·행사가격·상환금액, 만기 조건, 낙인 수준)
- 최초기준가격: 최초기준가격 결정일의 코스피200 종가(한국거래소 지수 사이트)
- 한국거래소 휴장일(2026~2028)도 같이 저장한다.

사용법: python tools/setup_products.py              # state/dart_index.json의 상품 전부(tools/find_products.py로 만든 목록)
       python tools/setup_products.py 31048 31105   # 일부만
"""
from __future__ import annotations

import html
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from els_daily import data  # noqa: E402

STATE = ROOT / "state"
DART = "https://dart.fss.or.kr"
# 상품 번호 → 공시 접수번호(삼성증권 일괄신고추가서류). DART 공시서류검색(2026-06~08, 주가연계증권)에서 찾은 것
RCP = {"31048": "20260602000134", "31105": "20260617000265", "31109": "20260617000265",
       "31144": "20260624000250", "31279": "20260722000411"}


CACHE = ROOT / ".cache" / "dart"


def fetch(url: str) -> str:
    """DART 원문을 받아 .cache/dart/에 저장(저장소에는 올리지 않음). DART가 요청이 몰리면 연결을 끊어서 길게 쉬었다가 다시 받는다."""
    import hashlib
    CACHE.mkdir(parents=True, exist_ok=True)
    f = CACHE / (hashlib.sha1(url.encode()).hexdigest() + ".html")
    if f.exists():
        return f.read_text(encoding="utf-8")
    for i in range(6):
        try:
            body = data._get(url, tries=1).decode("utf-8", "ignore")
            f.write_text(body, encoding="utf-8")
            return body
        except Exception:
            time.sleep(20 * (i + 1))
    raise RuntimeError(f"DART 받기 실패: {url}")


def _txt(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s)))


def _d(s: str) -> str:
    y, m, d = re.findall(r"\d+", s)[:3]
    return f"{int(y):04d}-{int(m):02d}-{int(d):02d}"


def sections(rcp: str) -> list[dict]:
    s = fetch(f"{DART}/dsaf001/main.do?rcpNo={rcp}")
    pat = (r"node\d\['text'\] = \"Ⅱ\. 증권의 주요 권리내용\";.*?node\d\['dcmNo'\] = \"(\d+)\";.*?node\d\['eleId'\] = \"(\d+)\";"
           r".*?node\d\['offset'\] = \"(\d+)\";.*?node\d\['length'\] = \"(\d+)\";")
    return [dict(zip(("dcm", "ele", "off", "ln"), m.groups())) for m in re.finditer(pat, s, re.S)]


def parse(t: str) -> dict:
    obs_block = t.split("중간기준가격 결정일(예정)")[1].split("※")[0]
    ki = re.search(r"최초기준가격의 (\d+(?:\.\d+)?)% 미만으로 내려간 적이 없는 경우 -> 액면가액 x \(100% \+ (\d+(?:\.\d+)?)%\)", t)
    fin = re.search(r"최종기준가격(?:이|\s)*최초기준가격의 (\d+(?:\.\d+)?)%보다 크거나 같게 되는 경우 -> 액면가액 x \(100% \+ (\d+(?:\.\d+)?)%\)", t)
    p = dict(
        initial_date=_d(re.search(r"최초기준가격 결정일 \(예정\) \[([^\]]+)\]", t).group(1)),
        obs_dates=[_d(x) for x in re.findall(r"\d+차: (\d{4}년 \d\d월 \d\d일)", obs_block)],
        strikes=[float(x) / 100 for x in re.findall(r"\d+차 중간기준가격 결정일 행사가격: \[KOSPI200\] : \[최초기준가격 x (\d+(?:\.\d+)?)%\]", t)],
        amounts=[round(100 + float(x), 4) for x in re.findall(
            r"자동조기상환 이행의무가 발생합니다\. 이 때 상환금액은 \[액면가액 x \(100% \+ (\d+(?:\.\d+)?)%\)\]", t)],
        final_date=_d(re.search(r"최종기준가격\(결정일: (\d{4}년 \d\d월 \d\d일)\)", t).group(1)),
        final_strike=float(fin.group(1)) / 100, final_amount=round(100 + float(fin.group(2)), 4),
        ki=float(ki.group(1)) / 100 if ki else None,
        ki_free_amount=round(100 + float(ki.group(2)), 4) if ki else None,
        annual=re.search(r"\(연 (\d+(?:\.\d+)?)% 수준\)", t).group(1) + "%",
    )
    assert len(p["obs_dates"]) == len(p["strikes"]) == len(p["amounts"]), "평가일·행사가격·상환금액 개수가 다름"
    return p


def main(nos: list[str]) -> None:
    STATE.mkdir(exist_ok=True)
    idx = STATE / "dart_index.json"
    if idx.exists():
        RCP.update({k: v for k, v in json.loads(idx.read_text(encoding="utf-8")).items() if not k.startswith("_")})
    nos = nos or sorted(RCP)
    hol = {str(y): data.krx_holidays(y) for y in (2026, 2027, 2028)}
    (STATE / "krx_holidays.json").write_text(json.dumps(hol, ensure_ascii=False, indent=1), encoding="utf-8")
    k200 = {r["date"]: r["close"] for r in data.krx_index_history("k200", date(2026, 5, 1), date.today())}
    found = {}
    for rcp in sorted(set(RCP[n] for n in nos)):
        for sec in sections(rcp):
            if len(found) and all(n in found for n in nos):
                break
            url = (f"{DART}/report/viewer.do?rcpNo={rcp}&dcmNo={sec['dcm']}&eleId={sec['ele']}&offset={sec['off']}"
                   f"&length={sec['ln']}&dtd=dart4.xsd")
            t = _txt(fetch(url))
            m = re.search(r"수익률(?:그래프|조견표)_(\d+)", t)
            if m and m.group(1) in nos:
                try:
                    found[m.group(1)] = {**parse(t), "dart_url": f"{DART}/dsaf001/main.do?rcpNo={rcp}", "dart_section": url}
                except Exception as ex:
                    print(m.group(1), "조건 읽기 실패:", ex)
    out = []
    for n in nos:
        if n not in found:
            print(n, "공시에서 조건을 읽지 못해 제외")
            continue
        p = found[n]
        if p["initial_date"] not in k200:
            print(n, p["initial_date"], "최초기준가격 결정일 종가가 아직 없어 제외")
            continue
        k0 = k200[p["initial_date"]]
        n_obs = len(p["obs_dates"])
        months = round(36 / (n_obs + 1))
        out.append({"id": f"삼성증권 ELS {n}회", "short": f"삼성 {n}회", "no": n, "issuer": "삼성증권", "underlying": "코스피200",
                    "initial": k0, "initial_source": "최초기준가격 결정일 코스피200 종가(한국거래소 지수 사이트)",
                    "kind": f"{months}개월마다 조기상환 평가, " + (f"낙인 {p['ki']:.0%}" if p["ki"] else "낙인 없음"),
                    **p})
        print(n, p["initial_date"], k0, n_obs, p["strikes"][0], p["amounts"][0], p["final_strike"], p["final_amount"], p["ki"], p["annual"])
    (STATE / "products.json").write_text(json.dumps({"note": "조건은 DART 공시 원문 그대로, 최초기준가격은 결정일 실제 종가",
                                                     "products": out}, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1:])
