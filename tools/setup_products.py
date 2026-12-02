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


def underlyings(t: str) -> list[str]:
    """첫 문단 '[A], [B]의 종가를 기준으로'에서 공시 기초자산 이름."""
    h = re.search(r"상환이나 지급이 발생한 적 없고 (.+?)의 종가를 기준으로", t[:2000])
    return re.findall(r"\[([^\]]+)\]", h.group(1)) if h else []


def parse(t: str) -> dict:
    obs_block = t.split("중간기준가격 결정일(예정)")[1].split("※")[0]
    ki = re.search(r"최초기준가격의 (\d+(?:\.\d+)?)% 미만으로 내려간 적이 없는 경우 -> 액면가액 x \(100% \+ (\d+(?:\.\d+)?)%\)", t)
    fin = re.search(r"최종기준가격(?:이|\s|모두)*최초기준가격의 (\d+(?:\.\d+)?)%보다 크거나 같게 되는 경우 -> 액면가액 x \(100% \+ (\d+(?:\.\d+)?)%\)", t)
    strike_block = t.split("5) 중간기준가격 결정일 행사가격")[1].split("6) 자동조기상환조건")[0]
    strikes = []
    for seg in re.split(r"\d+차 중간기준가격 결정일 행사가격:", strike_block)[1:]:
        ps = {float(x) for x in re.findall(r"\[최초기준가격 x (\d+(?:\.\d+)?)%\]", seg)}
        assert len(ps) == 1, "기초자산마다 행사가격이 다름"
        strikes.append(ps.pop() / 100)
    p = dict(
        raw_assets=underlyings(t),
        initial_date=_d(re.search(r"최초기준가격 결정일 \(예정\) \[([^\]]+)\]", t).group(1)),
        obs_dates=[_d(x) for x in re.findall(r"\d+차: (\d{4}년 \d\d월 \d\d일)", obs_block)],
        strikes=strikes,
        amounts=[round(100 + float(x), 4) for x in re.findall(
            r"자동조기상환 이행의무가 발생합니다\. 이 때 상환금액은 \[액면가액 x \(100% \+ (\d+(?:\.\d+)?)%\)\]", t)],
        final_date=_d(re.search(r"최종기준가격\(결정일: (\d{4}년 \d\d월 \d\d일)\)", t).group(1)),
        final_strike=float(fin.group(1)) / 100, final_amount=round(100 + float(fin.group(2)), 4),
        ki=float(ki.group(1)) / 100 if ki else None,
        ki_free_amount=round(100 + float(ki.group(2)), 4) if ki else None,
        annual=re.search(r"\(연 (\d+(?:\.\d+)?)% 수준\)", t).group(1) + "%",
    )
    assert p["raw_assets"], "기초자산을 찾지 못함"
    assert len(p["obs_dates"]) == len(p["strikes"]) == len(p["amounts"]), "평가일·행사가격·상환금액 개수가 다름"
    return p


def kind(p: dict) -> str:
    """만기와 조기상환 평가 간격(첫 평가일까지 개월 수)을 날짜에서 계산."""
    a = date.fromisoformat(p["initial_date"])
    b = date.fromisoformat(p["obs_dates"][0])
    f = date.fromisoformat(p["final_date"])
    months = round((b.year - a.year) * 12 + b.month - a.month + (b.day - a.day) / 30)
    yrs = round(((f.year - a.year) * 12 + f.month - a.month) / 12, 1)
    return f"{yrs:g}년 만기 · {months}개월마다 조기상환 평가, " + (f"낙인 {p['ki']:.0%}" if p["ki"] else "낙인 없음")


def build_entry(p: dict, res: list, k200: dict, px_cache: dict, no: str, issuer: str, pid: str, short: str) -> dict | None:
    """읽은 조건 + 기초자산 → products.json 한 줄. 최초기준가격 결정일 종가가 없으면 None."""
    from els_daily import assets as A
    init = []
    for a in res:
        if a["name"] == "KOSPI200":
            init.append(k200.get(p["initial_date"]))
            continue
        if a["yahoo"] not in px_cache:
            try:
                px_cache[a["yahoo"]] = A.yahoo_history(a["yahoo"])
            except Exception:
                px_cache[a["yahoo"]] = {}
        init.append(px_cache[a["yahoo"]].get(p["initial_date"]))
    if any(v is None for v in init):
        return None
    names = [a["name"] for a in res]
    return {"id": pid, "short": short, "no": no, "issuer": issuer, "assets": names, "underlying": " · ".join(names), "initial": init,
            "initial_source": "최초기준가격 결정일 종가(코스피200: 한국거래소 지수 사이트, 그 밖: Yahoo Finance)",
            "kind": kind(p), **p}


PERMANENT = ("공시에서 조건을 읽지 못함", "시세를 받을 수 없는 기초자산·4개 이상")


def main(nos: list[str]) -> None:
    STATE.mkdir(exist_ok=True)
    idx = STATE / "dart_index.json"
    if idx.exists():
        RCP.update({k: v for k, v in json.loads(idx.read_text(encoding="utf-8")).items() if not k.startswith("_")})
    # 이미 만든 상품과 '구조가 달라 못 넣는' 상품은 다시 읽지 않는다(매일 자동 실행이 새 상품만 보도록)
    prod_f, skip_f = STATE / "products.json", STATE / "skipped_products.json"
    old = json.loads(prod_f.read_text(encoding="utf-8"))["products"] if prod_f.exists() and not nos else []
    old_skip = json.loads(skip_f.read_text(encoding="utf-8")) if skip_f.exists() and not nos else {}
    if old_skip and not all(isinstance(v, str) for v in old_skip.values()):      # 예전 형식 {이유: [번호(...)]}
        old_skip = {re.match(r"\d+", x).group(0): k for k, v in old_skip.items() for x in v}
    keep_skip = {n: r for n, r in old_skip.items() if r in PERMANENT}
    have = {x["no"] for x in old}
    nos = nos or sorted(n for n in RCP if n not in have and n not in keep_skip)
    print(f"기존 상품 {len(old)}종, 다시 안 읽는 제외 {len(keep_skip)}종, 이번에 읽을 상품 {len(nos)}종")
    hf = STATE / "krx_holidays.json"
    hol = json.loads(hf.read_text(encoding="utf-8")) if hf.exists() else {}
    for y in (2026, 2027, 2028):
        if str(y) not in hol:
            try:
                hol[str(y)] = data.krx_holidays(y)
            except Exception as ex:                       # 해외 IP 차단 등: 있는 휴장일 파일을 그대로 쓴다
                print(f"{y}년 휴장일을 받지 못해 기존 파일 사용: {ex}")
    hf.write_text(json.dumps(hol, ensure_ascii=False, indent=1), encoding="utf-8")
    k200 = data.k200_closes(date(2026, 5, 1), date.today())
    found = {}
    for rcp in sorted(set(RCP[n] for n in nos if n in RCP)):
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
    from els_daily import assets as A
    px_cache: dict[str, dict] = {}
    out, skipped = [], {}
    for n in nos:
        if n not in found:
            skipped.setdefault("공시에서 조건을 읽지 못함", []).append(n)
            continue
        p = found[n]
        res = [A.resolve(r) for r in p["raw_assets"]]
        if not all(res) or len(res) > 3:
            skipped.setdefault("시세를 받을 수 없는 기초자산·4개 이상", []).append(f"{n}({', '.join(p['raw_assets'])})")
            continue
        e = build_entry(p, res, k200, px_cache, n, "삼성증권", f"삼성증권 ELS {n}회", f"삼성 {n}회")
        if e is None:
            skipped.setdefault("최초기준가격 결정일 종가가 없음(아직 안 옴·현지 휴장)", []).append(f"{n}({p['initial_date']})")
            continue
        out.append(e)
    out = sorted(old + out, key=lambda x: (x["initial_date"], int(x["no"])))
    skip = {**keep_skip, **{re.match(r"\d+", x).group(0): k for k, v in skipped.items() for x in v}}
    print(f"상품 {len(out)}종(새로 {len(out) - len(old)}종)")
    for k, v in skipped.items():
        print(f"제외 {len(v)}종 - {k}: {', '.join(v[:12])}{' …' if len(v) > 12 else ''}")
    skip_f.write_text(json.dumps(dict(sorted(skip.items())), ensure_ascii=False, indent=1), encoding="utf-8")
    prod_f.write_text(json.dumps({"note": "조건은 DART 공시 원문 그대로, 최초기준가격은 결정일 실제 종가",
                                  "products": out}, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1:])
