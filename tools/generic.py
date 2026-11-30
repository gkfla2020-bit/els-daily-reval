"""삼성증권 밖의 증권사 공시(일괄신고추가서류, 주가연계증권)에서 스텝다운 ELS 조건을 읽는다.

대부분의 증권사는 'Ⅱ. 증권의 주요 권리내용 > 2. 권리의 내용'에 같은 틀을 쓴다.
- 최초기준가격평가일, 자동조기상환 발생조건(차수별 행사가격), 자동조기상환평가일 및 상환금액 표, 만기상환금액 결정조건, 만기평가일
- 종목명·기초자산은 바로 앞 'Ⅰ. 1. 공모개요'의 '종목명 … 기초자산 … 모집총액'에서 읽는다.

엔진이 다룰 수 없는 구조는 읽다가 멈추고(예외) 이유를 남긴다: 월수익·쿠폰 지급, 리자드(①-1 조건), 낙인 뒤 원금 보장 구간,
만기 기준가격이 여러 날 평균, 기초자산마다 다른 행사가격, 개수가 맞지 않는 표.
"""
from __future__ import annotations

import re

NUM = r"(\d+(?:\.\d+)?)"
PCT = r"[\[【]?\s*(?:각각의\s*|각\s*)?최초기준\s*가격(?:의|\s*[×x*])\s*[\[【]?\s*" + r"(\d+(?:\.\d+)?)" + r"\s*%\s*[\]】]?"
DATE = r"(\d{4})\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일"


class Unsupported(Exception):
    """엔진이 다루지 않는 상품 구조."""


def _d(m) -> str:
    y, mo, d = (int(x) for x in m)
    return f"{y:04d}-{mo:02d}-{d:02d}"


def overview(t: str) -> dict:
    """공모개요: 종목명, 기초자산(공시 이름 목록)."""
    m = re.search(r"종목명\s+(.+?)\s+(?:\d\)\s*)?기초자산\s+(.+?)\s+(?:\d\)\s*)?모\s*집\s*총\s*액", t)
    if not m:
        raise Unsupported("공모개요에서 종목명·기초자산을 찾지 못함")
    name = re.sub(r"\s+", " ", m.group(1)).strip()
    from els_daily.assets import split_names
    raw = split_names(re.sub(r"\s+", " ", m.group(2)))
    no = re.search(r"제?\s*\[?(\d{2,6})\]?\s*(?:회|호)", name)
    return {"name": name, "raw_assets": raw, "series": no.group(1) if no else None}


def _amount(s: str) -> float:
    """'액면금액 × 107.350%', '원금 * 103.40%', '액면금액×[109.340%]', '액면가액 x (100% + 3.75%)' → 원금 100 기준."""
    m = re.search(r"(?:액면금액|액면가액|원금|투자원금)\s*[×xX*]\s*\[?\(?\s*100(?:\.0+)?%\s*\+\s*" + NUM + r"%", s)
    if m:
        return round(100 + float(m.group(1)), 4)
    m = re.search(r"(?:액면금액|액면가액|원금|투자원금)\s*[×xX*]\s*\[?\s*" + NUM + r"\s*%", s)
    if m:
        return round(float(m.group(1)), 4)
    raise Unsupported("상환금액 형식을 읽지 못함")


def rights(t: str) -> dict:
    body = t.split("2. 권리의 내용", 1)[1] if "2. 권리의 내용" in t else t
    head = t[:3000]
    if re.search(r"월\s*수익|월수익|쿠폰\s*지급|매월", head):
        raise Unsupported("월수익·쿠폰 지급형")
    if re.search(r"①\s*-\s*1|리자드|Lizard", head, re.I):
        raise Unsupported("리자드(중간 낙인 조건 추가 상환)")
    if "하락한 적이 있더라도" in t or "있더라도" in body.split("만기평가일", 1)[0][-2000:]:
        raise Unsupported("낙인 뒤 원금 보장 구간이 있는 구조")
    if re.search(r"평균", body.split("라. 기타", 1)[0]) and re.search(r"만기평가일\s*:\s*[^:]*?일\s*,\s*\d{4}", body):
        raise Unsupported("만기 기준가격이 여러 날 평균")
    m = re.search(r"최초기준가격\s*(?:평가일|결정일)\s*(?:\(?\s*예정\s*\)?)?\s*[:：]?\s*\[?\s*" + DATE, body)
    if not m:
        raise Unsupported("최초기준가격평가일을 찾지 못함")
    initial_date = _d(m.groups())
    cond = body.split("자동조기상환 발생조건", 1)
    if len(cond) < 2:
        raise Unsupported("자동조기상환 발생조건 표를 찾지 못함")
    cond_block = re.split(r"자동조기상환평가가격\s*:|자동조기상환평가일 및 상환금액", cond[1], maxsplit=1)[0]
    strikes = []
    for seg in re.split(r"(?<![\d.])(\d{1,2})\s*차(?!\s*자동조기상환평가일에)", cond_block)[2::2]:
        ps = {float(x) for x in re.findall(PCT, seg)}
        if not ps:
            continue
        if len(ps) > 1:
            raise Unsupported("기초자산마다 행사가격이 다름")
        strikes.append(ps.pop() / 100)
    tab = body.split("자동조기상환평가일 및 상환금액", 1)
    if len(tab) < 2:
        raise Unsupported("자동조기상환평가일 표를 찾지 못함")
    tab_block = re.split(r"자동조기상환일\s*:|자동조기상환 발생에 따라", tab[1], maxsplit=1)[0]
    rows = re.findall(r"(\d{1,2})\s*차\s+" + DATE + r"\s+(.+?)(?=\s\d{1,2}\s*차\s+\d{4}\s*년|$)", tab_block)
    obs_dates = [_d(r[1:4]) for r in rows]
    amounts = [_amount(r[4]) for r in rows]
    mat = body.split("만기상환금액 결정조건", 1)
    if len(mat) < 2:
        raise Unsupported("만기상환금액 결정조건을 찾지 못함")
    mb = mat[1]
    fin = re.search(r"만기평가가격이\s*(?:모두\s*)?(?:각\s*)?(?:각각의\s*)?" + PCT + r"\s*(?:이상|보다\s*크거나\s*같은?)(?:인)?\s*경우\s*(?:=>|->)?\s*(.+?)(?=\s(?:\(\d\)|[②③④⑤]|위\s))", mb)
    if not fin:
        raise Unsupported("만기 상환 조건을 읽지 못함")
    final_strike, final_amount = float(fin.group(1)) / 100, _amount(fin.group(2))
    ki = re.search(PCT + r"\s*(?:미만으로|보다\s*작게)\s*(?:하락한|된)\s*(?:적이\s*없(?:는|었던)|기초자산이\s*없는)\s*경우\s*(?:\([^)]*\))?\s*(?:=>|->)?\s*(.+?)(?=\s(?:\(\d\)|[③④⑤]|위\s))", mb)
    if ki:
        ki_level, ki_free = float(ki.group(1)) / 100, _amount(ki.group(2))
    elif re.search(r"하락한\s*(?:적|기초자산)|미만으로\s*하락|낙인|Knock", mb[:2500], re.I):
        raise Unsupported("낙인 조건을 읽지 못함")
    else:
        ki_level, ki_free = None, None
    fd = re.search(r"만기평가일\s*:\s*\[?\s*" + DATE + r"\s*\]?\s*(?:,|및)?\s*(\d{4}\s*년)?", body)
    if not fd:
        raise Unsupported("만기평가일을 찾지 못함")
    if fd.group(4):
        raise Unsupported("만기평가일이 여러 날(평균)")
    final_date = _d(fd.groups()[:3])
    ann = re.search(r"\(\s*연\s*" + NUM + r"\s*%", t)
    p = dict(initial_date=initial_date, obs_dates=obs_dates, strikes=strikes, amounts=amounts, final_date=final_date,
             final_strike=final_strike, final_amount=final_amount, ki=ki_level, ki_free_amount=ki_free,
             annual=(ann.group(1) + "%") if ann else "–")
    _validate(p)
    return p


def _validate(p: dict) -> None:
    n = len(p["obs_dates"])
    if n == 0 or n != len(p["strikes"]) or n != len(p["amounts"]):
        raise Unsupported(f"평가일 {n}·행사가격 {len(p['strikes'])}·상환금액 {len(p['amounts'])} 개수가 다름")
    ds = [p["initial_date"]] + p["obs_dates"] + [p["final_date"]]
    if ds != sorted(ds) or len(set(ds)) != len(ds):
        raise Unsupported("날짜 순서가 맞지 않음")
    am = p["amounts"] + [p["final_amount"]]
    if any(b < a for a, b in zip(am, am[1:])) or am[0] < 100:
        raise Unsupported("상환금액이 차수마다 늘지 않음(다른 구조)")
    st = p["strikes"] + [p["final_strike"]]
    if not all(0 < x <= 1.2 for x in st) or any(b > a + 1e-9 for a, b in zip(st, st[1:])):
        raise Unsupported("행사가격이 차수마다 낮아지지 않음(다른 구조)")
    if p["ki"] is not None and not (0 < p["ki"] < p["final_strike"]):
        raise Unsupported("낙인 수준이 만기 조건보다 높음")
    if p["ki"] is not None and abs(p["ki_free_amount"] - p["final_amount"]) > 1e-9:
        raise Unsupported("낙인 없을 때 만기 상환금액이 만기 조건 금액과 다름")
