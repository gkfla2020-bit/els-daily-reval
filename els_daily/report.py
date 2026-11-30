"""실행 기록(history) → 날짜별 엑셀 파일, latest.json, 웹 화면(docs/index.html)."""
from __future__ import annotations

import html
import json
import shutil
from pathlib import Path

from openpyxl import Workbook
from openpyxl.formatting.rule import CellIsRule, FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from . import model

DOCS = model.ROOT / "docs"
REPO_URL = "https://github.com/gkfla2020-bit/els-daily-reval"

ASSUMPTIONS = [
    ("상품", "증권사들이 2026년 공모한 ELS 가운데 기초자산(국내외 지수·주식 1~3개)을 시세로 받을 수 있는 상품 전부(DART에서 찾은 목록, tools/find_products.py). 조건(평가일·상환 조건·상환금액·낙인)은 DART 일괄신고추가서류 원문 그대로이고, 최초기준가격은 결정일 실제 종가다. '상품' 시트에 공시 주소가 있다."),
    ("모형", "위험중립 기하 브라운 운동, 하루 1단계(연 252단계), 경로 20,000개(antithetic 10,000쌍). 경로 생성과 난수는 ELS 헤지 프로젝트(quantlib-st-portfolio, notebooks/els.py)와 같고, 지급 구조만 공시 조건을 그대로 넣을 수 있게 넓혔다(els_daily/engine.py)."),
    ("낙인", "기초자산이 매일 종가로 낙인 수준 아래로 내려간 적이 있으면 낙인 발생. 상태는 날짜별 기록에 이어 붙인다. 낙인이 없는 상품은 만기 조건 미달이면 곧바로 손실 구간이다."),
    ("달력", "한국거래소가 발표한 휴장일(2026~2028)로 영업일을 센다. 최초기준가격 결정일 후 지난 영업일 수로 평가 시점을 정한다."),
    ("변동성", "[가정] VKOSPI(30일 내재변동성)를 만기 전체·모든 행사가에 그대로 쓴다. 실무에서는 만기별·행사가별 변동성 곡면을 쓴다."),
    ("금리·배당", "[근사] 국고채 3년(한국은행 ECOS, 반기 복리)을 연속 복리로 바꿔 모든 만기의 할인에 쓴다(발행사 조달 금리·신용위험 미반영). 코스피200 배당은 한국거래소 공시 배당수익률, 해외 지수 배당은 S&P500 1.3%·니케이225 1.8%·유로스톡스50 3.0%·HSCEI 3.5%, 개별 주식 0% [가정]."),
    ("해외 기초자산", "[가정] 종가는 Yahoo Finance(무료 공식 시계열 대신). 변동성은 최근 60영업일 실현변동성(코스피200만 VKOSPI). 성장 금리는 그 통화의 단기금리(SOFR·€STR·TONA·HIBOR 1일물, 각 중앙은행·통화당국 공시)로 쓴다. 평가일 값은 그 날짜(현지) 이하의 마지막 종가."),
    ("퀀토·상관", "원화로 지급하므로 해외 자산 드리프트에서 ρ(자산, 원화환율) × σ_자산 × σ_환율을 뺀다(최근 120일 상관, 60일 환율 변동성). 기초자산 간 상관은 같은 현지 날짜 종가의 최근 120개 로그수익률로 추정한다. 거래 시간이 달라 상관이 낮게 잡히는 경향이 있다 [가정]. 쌍별 추정이라 행렬이 양의 준정부호가 아니면 고윳값을 고친다."),
    ("실행 시각", "해외 종가가 모두 나온 다음 날 아침(07:30 KST)에 전 영업일을 평가한다. 평가일이 한국거래소 휴장일인 상품 평가일은 다음 영업일에 판정한다 [단순화]."),
    ("결제 시점", "[단순화] 상환금액은 평가일에 받는다고 보고 할인한다(실제 지급은 평가일 2영업일 뒤)."),
    ("변동 분해", "어제 입력에서 시작해 기초자산(낙인 상태 포함) → 변동성 → 금리·배당 → 시간 순서로 하나씩 오늘 값으로 바꿔 다시 평가한다. 순서를 바꾸면 교차 효과가 다른 칸으로 옮겨 간다."),
    ("공통 난수", "모든 재평가에 같은 난수를 쓰고, 난수 열을 '최초기준가격 결정일 후 몇 번째 영업일'에 맞춰 정렬한다. 그래서 어제와 오늘 값의 차이는 MC 잡음이 아니라 입력 변화의 효과다. '공통 난수' 시트에 다른 난수를 썼을 때의 차이를 같이 보인다."),
    ("설명 안 된 부분", "(오늘 값 − 전일 기록 값) − 네 효과의 합. 같은 코드·같은 난수면 0이어야 하므로, 0이 아니면 입력 수정·코드 변경·상품 변경을 의심한다."),
    ("기록 구분", "2026-06-12 ~ 2026-11-27은 과거 종가로 날짜마다 다시 계산한 기록('과거 데이터 재계산'), 그 뒤는 GitHub Actions가 매일 장 마감 뒤 실행한 기록이다. 실행 로그 시트에 날짜마다 구분이 있다."),
    ("데이터", "원자료 시계열은 저장소에 넣지 않는다. 평가에 쓴 값과 출처·받은 시각만 남긴다. 투자 권유나 발행사 공정가액이 아니다."),
]

GREEN, ORANGE, RED, GRAY, HEAD = "E6F4EA", "FFF1D6", "FDE2E1", "F3F4F6", "0A2540"


def _f(x, nd=2, sign=False):
    if x is None:
        return "–"
    return f"{x:+,.{nd}f}" if sign else f"{x:,.{nd}f}"


# ── 표 데이터(엑셀·웹 공통) ─────────────────────────────────────────────────────
_SPECS: dict = {}


def SPECS() -> dict:
    if not _SPECS:
        _SPECS.update({x["id"]: x for x in json.loads((model.STATE / "products.json").read_text(encoding="utf-8"))["products"]})
    return _SPECS


KEEP_XLSX = 20          # 날짜별 엑셀은 최근 20영업일만 둔다(기록 JSON은 전부 남김)


def fill(pid: str, r: dict) -> dict:
    """지난 기록(slim)에 빠진 표시용 값을 상품 조건에서 채운다."""
    if "short" in r and "terms" in r:
        return r
    s = SPECS().get(pid, {})
    b = "-".join(f"{x * 100:.0f}" for x in (s.get("strikes", []) + [s.get("final_strike", 0)]))
    return {**r, "short": r.get("short") or s.get("short", pid), "assets": r.get("assets") or s.get("assets", ["KOSPI200"]),
            "initial_date": r.get("initial_date") or s.get("initial_date"),
            "terms": r.get("terms") or f"{' · '.join(s.get('assets', []))} | {s.get('kind', '')} · 상환 조건 {b} · 연 {s.get('annual', '')}"}


def tables(e: dict, history: list[dict]) -> dict[str, dict]:
    P = {i: fill(i, r) for i, r in e.get("products", {}).items()}
    specs = {s["id"]: s for s in json.loads((model.STATE / "products.json").read_text(encoding="utf-8"))["products"]}
    T = {}
    T["결과"] = dict(
        cols=["종목", "오늘 값", "전일 값", "변동", "기초자산 효과", "변동성 효과", "금리·배당 효과", "시간 효과", "설명 안 된 부분", "MC 표준오차", "점검"],
        num=[1, 2, 3, 4, 5, 6, 7, 8, 9], sign=[3, 4, 5, 6, 7, 8],
        rows=[[r["short"], r.get("value"), r.get("prev_value"), r.get("change"), r.get("underlying"), r.get("vol"), r.get("rate"),
               r.get("time"), r.get("unexplained"), r.get("se"), " · ".join(r.get("flags", [r.get("status", "")]))]
              for i, r in P.items()],
        note="원금 100 기준 평가값. 변동 = 기초자산 + 변동성 + 금리·배당 + 시간 효과 + 설명 안 된 부분")
    qs = e.get("quotes", {})
    pv = e.get("prev_inputs", {})
    keymap = {"코스피200 종가": "k200", "코스피200 배당수익률": "div", "VKOSPI 종가": "vkospi", "국고채 3년": "ktb3y"}
    inp = []
    for k, v in qs.items():
        p0 = pv.get(keymap.get(k, ""))
        inp.append([k, v.get("value"), v.get("asof"), p0, e.get("prev_date") if p0 is not None else "", v.get("source"),
                    v.get("fetched_at"), v.get("error") or v.get("note"), v.get("url")])
    if e.get("inputs"):
        x, x0 = model.Inputs(**e["inputs"]), model.Inputs(**e["prev_inputs"])
        inp.append(["원화 할인 금리(연속 복리, %)", x.r_cont() * 100, e["date"], x0.r_cont() * 100, e["prev_date"], "국고채 3년에서 계산", "", "반기 복리 → 연속 복리", ""])
    if e.get("inputs"):
        ext1, ext0 = e["inputs"].get("ext", {}), (e.get("prev_inputs") or {}).get("ext", {})
        for nm, a in ext1.items():
            note = f"변동성(60일) {a['vol']:.1f}% · 배당 {a['div']:.1%}"
            if a["ccy"] != "KRW":
                note += f" · {a['ccy']} 금리 {a['rf']:.3f}% ({a.get('rf_asof')}) · ρ(자산, 환율) {a['rho_fx']:+.2f} · 환율 변동성 {a['vol_fx']:.1f}%"
            inp.append([f"{nm} 종가", a["spot"], a["asof"], ext0.get(nm, {}).get("spot"), ext0.get(nm, {}).get("asof", ""), "Yahoo Finance",
                        "", note, ""])
    T["입력"] = dict(cols=["항목", "오늘 값", "기준일", "평가에 쓴 전일 값", "전일 기준일", "출처", "받은 시각", "비고", "주소"],
                    num=[1, 3], sign=[], rows=inp, note=f"전일 값: {e.get('prev_from', '')}")
    prow = []
    for i, r in P.items():
        s = specs[i]
        st = r["state"]
        nx = r.get("next_obs")
        init = s["initial"] if isinstance(s["initial"], list) else [s["initial"]]
        names = s.get("assets") or ["KOSPI200"]
        prow.append([r["short"], s["issuer"], s["initial_date"], " / ".join(f"{a} {v:,.2f}" for a, v in zip(names, init)), r["terms"], ("없음" if s["ki"] is None else f"{s['ki']:.0%}"),
                     " / ".join(f"{d}({b:.0%}·{a:.2f})" for d, b, a in zip(s["obs_dates"] + [s["final_date"]], s["strikes"] + [s["final_strike"]], s["amounts"] + [s["final_amount"]])),
                     r.get("worst", min(r["perf"]) if isinstance(r["perf"], list) else r["perf"]) * 100, st["worst_min"] * 100, "예" if st["ki_hit"] else "아니오",
                     (f"{st['redeemed']['date']} {st['redeemed']['k'] + 1}차 상환({st['redeemed']['amount']:.2f})" if st["redeemed"] else
                      (f"{nx['date']} ({nx['bdays']}영업일 뒤, 조건 {nx['barrier']:.0%})" if nx else "–")),
                     r["elapsed"], s["dart_url"]])
    T["상품"] = dict(cols=["종목", "발행사", "최초기준가격 결정일", "최초기준가격", "구조", "낙인", "평가일(상환 조건·상환금액)",
                         "worst 수준(최초 대비 %)", "발행 후 최저 %", "낙인 발생", "다음 평가일 / 상환", "경과 영업일", "공시(DART)"],
                    num=[7, 8], sign=[], rows=prow, note="조건은 DART 일괄신고추가서류 원문, 최초기준가격은 결정일 실제 종가(코스피200: 한국거래소, 해외·주식: Yahoo Finance)")
    grow = []
    for i, r in P.items():
        g, pr = r.get("greeks"), r.get("predict")
        if not g:
            continue
        actual = r["value"] - r["prev_recalc"]
        det = " · ".join(f"{k} {v['delta_pct']:+.2f}" for k, v in g.get("by_asset", {}).items())
        grow.append([r["short"], g["delta_pct"], g["gamma"], g["vega"], g["rho"], g["theta"], pr["total"], actual, actual - pr["total"], det])
    T["그릭스"] = dict(cols=["종목", "delta 합 (기초자산 1%당)", "gamma", "vega (1%p당)", "rho (1bp당)", "theta (1영업일)",
                          "전일 그릭스로 예측한 변동", "실제 변동(전체 재평가)", "예측과 차이", "기초자산별 delta(1%당)"],
                     num=list(range(1, 9)), sign=[6, 7, 8], rows=grow,
                     note="원금 100 기준. gamma는 '최초 대비 비율' 단위(±5%로 계산). 예측 = 전일 그릭스 테일러 근사, 실제 = 전체 재평가.")
    crow = [[r["short"], r["crn"]["same"], r["crn"]["indep"], r["crn"]["noise"], r.get("se")] for i, r in P.items() if r.get("crn")]
    T["공통 난수"] = dict(cols=["종목", "같은 난수로 계산한 변동", "오늘만 다른 난수로 계산한 변동", "차이(= MC 잡음)", "MC 표준오차"],
                       num=[1, 2, 3, 4], sign=[1, 2, 3], rows=crow,
                       note="어제와 오늘을 다른 난수로 평가하면 변동에 표준오차 크기의 잡음이 섞인다. 같은 난수를 쓰면 이 잡음이 빠진다.")
    T["점검"] = dict(cols=["번호", "항목", "기준", "실제 값", "결과", "출처"], num=[], sign=[],
                   rows=[[c["no"], c["item"], c["criterion"], c["value"], "통과" if c["pass"] else "실패", c["origin"]] for c in e.get("checks", [])])
    ids = [s["id"] for s in specs.values()] if len(specs) <= 30 else []
    shorts = {s["id"]: s["short"] for s in specs.values()}
    lrows = []
    for h in reversed(history):
        lrows.append([h["date"], h["where"], h["status"], f"{h.get('pass_count', 0)}/9" if h.get("checks") else "–",
                      ", ".join(c["item"] for c in h.get("checks", []) if not c["pass"]) or "–", h["run_at"], h.get("seconds"),
                      sum(1 for r in h.get("products", {}).values() if r.get("value") is not None)]
                     + [h.get("products", {}).get(i, {}).get("value") for i in ids] + [h.get("run_url", "")])
    T["실행 로그"] = dict(cols=["평가일", "실행 구분", "상태", "점검", "실패 항목", "실행 시각", "소요(초)", "평가 상품 수"] + [shorts[i] for i in ids] + ["실행 기록"],
                      num=[6] + list(range(8, 8 + len(ids))), sign=[], rows=lrows)
    by = {}
    for i, r in P.items():
        iss = specs.get(i, {}).get("issuer", "삼성증권")
        b = by.setdefault(iss, {"n": 0, "live": 0, "red": 0, "ki": 0, "v": [], "c": []})
        b["n"] += 1
        if r["state"].get("redeemed"):
            b["red"] += 1
        elif r.get("value") is not None:
            b["live"] += 1
            b["v"].append(r["value"])
            b["c"].append(r.get("change") or 0.0)
            b["ki"] += 1 if r["state"].get("ki_hit") else 0
    T["발행사별"] = dict(cols=["발행사", "상품 수", "평가 중", "조기상환", "낙인 발생", "평균 평가값", "평균 변동"], num=[5, 6], sign=[6],
                     rows=[[k, b["n"], b["live"], b["red"], b["ki"], (sum(b["v"]) / len(b["v"])) if b["v"] else None,
                            (sum(b["c"]) / len(b["c"])) if b["c"] else None] for k, b in sorted(by.items(), key=lambda kv: -kv[1]["n"])],
                     note="원금 100 기준. 평균은 평가 중인 상품만.")
    T["가정"] = dict(cols=["항목", "내용"], num=[], sign=[], rows=[list(a) for a in ASSUMPTIONS])
    c1, c0 = (e.get("inputs") or {}).get("corr", {}), (e.get("prev_inputs") or {}).get("corr", {})
    T["상관"] = dict(cols=["기초자산 쌍", "오늘 상관", "전일 상관", "변화", "쓰는 상품 수"], num=[1, 2, 3], sign=[3],
                    rows=[[k.replace("|", " · "), v, c0.get(k), (v - c0[k]) if k in c0 else None,
                           sum(1 for r in P.values() if set(k.split("|")) <= set(r.get("assets", [])))] for k, v in sorted(c1.items())],
                    note="같은 현지 날짜 종가의 최근 120개 로그수익률 상관. 기초자산이 2~3개인 상품의 경로 생성에 쓴다.")
    return T


# ── 엑셀 ───────────────────────────────────────────────────────────────────────
def write_xlsx(e: dict, history: list[dict], path: Path) -> None:
    T = tables(e, history)
    wb = Workbook()
    wb.remove(wb.active)
    thin = Side(style="thin", color="D0D7DE")
    order = ["결과", "발행사별", "입력", "상품", "그릭스", "공통 난수", "점검", "실행 로그", "가정", "상관"]
    for name in order:
        t = T[name]
        ws = wb.create_sheet(name)
        ws["A1"] = f"ELS 일일 재평가 — {name}"
        ws["A1"].font = Font(bold=True, size=13, color=HEAD)
        ws["A2"] = (f"평가일 {e['date']} · 실행 {e['run_at']} ({e['where']}) · 점검 {e.get('pass_count', 0)}/9 · "
                    + (t.get("note") or "단위: 원금 100 기준"))
        ws["A2"].font = Font(size=9, color="6B7280")
        hr = 4
        for j, c in enumerate(t["cols"], 1):
            cell = ws.cell(hr, j, c)
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor=HEAD)
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        for i, row in enumerate(t["rows"], hr + 1):
            for j, v in enumerate(row, 1):
                cell = ws.cell(i, j, v)
                cell.border = Border(top=thin, bottom=thin, left=thin, right=thin)
                if (j - 1) in t["num"] and isinstance(v, (int, float)):
                    cell.number_format = "+#,##0.00;-#,##0.00;0.00" if (j - 1) in t["sign"] else "#,##0.00"
                    if name in ("그릭스", "공통 난수") or (name == "결과" and j - 1 == 9):
                        cell.number_format = ("+0.0000;-0.0000;0.0000" if (j - 1) in t["sign"] else "0.0000")
                if isinstance(v, str) and v.startswith("http"):
                    cell.hyperlink = v
                    cell.font = Font(color="2563EB", underline="single")
        last = hr + max(len(t["rows"]), 1)
        ws.freeze_panes = ws.cell(hr + 1, 2)
        for j, c in enumerate(t["cols"], 1):
            width = max([len(str(c))] + [len(f"{r[j - 1]:,.2f}" if isinstance(r[j - 1], float) else str(r[j - 1] or "")) for r in t["rows"]])
            ws.column_dimensions[get_column_letter(j)].width = min(max(10, width * 1.3 + 2), 70 if name == "가정" else 42)
        ws.row_dimensions[hr].height = 32
        rng = lambda col: f"{col}{hr + 1}:{col}{last}"  # noqa: E731
        if name == "결과":
            for col in "DEFGHI":
                ws.conditional_formatting.add(rng(col), CellIsRule(operator="lessThan", formula=["0"], font=Font(color="C62828")))
                ws.conditional_formatting.add(rng(col), CellIsRule(operator="greaterThan", formula=["0"], font=Font(color="1B7F3B")))
            ws.conditional_formatting.add(rng("D"), FormulaRule(formula=[f"ABS(D{hr + 1})>=1"], fill=PatternFill("solid", fgColor="FFF7C2")))
            ws.conditional_formatting.add(rng("I"), FormulaRule(formula=[f"ABS(I{hr + 1})>0.005"], fill=PatternFill("solid", fgColor=RED)))
            ws.conditional_formatting.add(rng("J"), CellIsRule(operator="greaterThan", formula=["0.5"], fill=PatternFill("solid", fgColor=RED)))
            K = rng("K")
            ws.conditional_formatting.add(K, FormulaRule(formula=[f'ISNUMBER(SEARCH("낙인 발생",K{hr + 1}))'], fill=PatternFill("solid", fgColor=RED)))
            ws.conditional_formatting.add(K, FormulaRule(formula=[f'ISNUMBER(SEARCH("근접",K{hr + 1}))'], fill=PatternFill("solid", fgColor=ORANGE)))
            ws.conditional_formatting.add(K, FormulaRule(formula=[f'K{hr + 1}="통과"'], fill=PatternFill("solid", fgColor=GREEN)))
        if name == "점검":
            ws.conditional_formatting.add(rng("E"), CellIsRule(operator="equal", formula=['"통과"'], fill=PatternFill("solid", fgColor=GREEN)))
            ws.conditional_formatting.add(rng("E"), CellIsRule(operator="equal", formula=['"실패"'], fill=PatternFill("solid", fgColor=RED)))
        if name == "상품":
            ws.conditional_formatting.add(rng("K"), CellIsRule(operator="equal", formula=['"예"'], fill=PatternFill("solid", fgColor=RED)))
        if name == "입력":
            ws.conditional_formatting.add(f"A{hr + 1}:I{last}", FormulaRule(formula=[f'ISBLANK($B{hr + 1})'], fill=PatternFill("solid", fgColor=RED)))
        if name == "가정":
            for i in range(hr + 1, last + 1):
                ws.cell(i, 2).alignment = Alignment(wrap_text=True, vertical="top")
                ws.cell(i, 1).alignment = Alignment(vertical="top")
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


# ── 웹 화면 ─────────────────────────────────────────────────────────────────────
def _cell(v, j, t) -> str:
    cls = []
    if isinstance(v, (int, float)) and not isinstance(v, bool) and j in t["num"]:
        nd = 4 if t.get("_nd4") and j in t["_nd4"] else 2
        if round(v, nd) == 0:
            v = 0.0                                   # -0.00 대신 0.00
        s = _f(v, nd, j in t["sign"])
        cls.append("n")
        if j in t["sign"]:
            cls.append("neg" if v < -1e-12 else "pos" if v > 1e-12 else "")
    elif v is None:
        s = "–"
    else:
        s = str(v)
    if isinstance(v, str) and v.startswith("http"):
        return f'<td><a href="{html.escape(v)}" target="_blank" rel="noopener">열기</a></td>'
    if isinstance(v, str):
        if v == "통과":
            cls.append("ok")
        elif v == "실패" or "낙인 발생" in v or v == "예":
            cls.append("bad")
        elif "근접" in v or "임박" in v or "재현 차이" in v:
            cls.append("warn")
    return f'<td class="{" ".join(c for c in cls if c)}">{html.escape(s)}</td>'


def _commit() -> str:
    import os
    import subprocess
    sha = os.environ.get("GITHUB_SHA", "")
    if not sha:
        try:
            sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=model.ROOT, capture_output=True, text=True).stdout.strip()
        except Exception:
            sha = ""
    return sha[:7]


def _versions() -> str:
    import numpy
    import openpyxl
    import platform
    import QuantLib
    return f"Python {platform.python_version()} · QuantLib {QuantLib.__version__} · NumPy {numpy.__version__} · openpyxl {openpyxl.__version__}"


def metrics(history: list[dict]) -> dict:
    """전체 기록에서 계산한 검증 지표(모두 실제 기록에서 나온 값)."""
    import numpy as np
    H = [h for h in history if h["status"] == "완료"]
    res, noise, chg, pred, act = [], [], [], [], []
    for h in H:
        for r in h["products"].values():
            if r.get("value") is None or r["status"] != "평가":
                continue
            res.append(abs(r["unexplained"]))
            if r.get("crn"):
                noise.append(abs(r["crn"]["noise"]))
                chg.append(abs(r["crn"]["same"]))
            if r.get("predict"):
                pred.append(r["predict"]["total"])
                act.append(r["value"] - r["prev_recalc"])
    pred, act = np.array(pred), np.array(act)
    r2 = float(1 - ((act - pred) ** 2).sum() / ((act - act.mean()) ** 2).sum()) if len(act) > 2 else float("nan")
    n_chk = sum(len(h["checks"]) for h in H)
    n_pass = sum(h["pass_count"] for h in H)
    fails = {}
    for h in H:
        for c in h["checks"]:
            if not c["pass"]:
                fails.setdefault(c["item"], []).append(h["date"])
    tests = sum(t.read_text(encoding="utf-8").count("\ndef test_") for t in (model.ROOT / "tests").glob("test_*.py"))
    return dict(days=len(H), rows=len(res), resid_max=max(res, default=0.0), r2=r2,
                mae=float(np.mean(np.abs(act - pred))) if len(act) else float("nan"),
                noise=float(np.mean(noise)) if noise else float("nan"), chg=float(np.mean(chg)) if chg else float("nan"),
                n_chk=n_chk, n_pass=n_pass, fails=fails, sec=float(H[-1]["seconds"]) if H else 0.0, n_prod=len(H[-1]["products"]) if H else 0, tests=tests,
                pairs=list(zip(pred.tolist(), act.tolist())))


def _scatter(m: dict) -> str:
    """전일 그릭스 테일러 예측(가로) vs 전체 재평가 실제 변동(세로)."""
    pts = m["pairs"]
    n_all = len(pts)
    if n_all > 1500:                                   # 그림만 고르게 줄여 그린다(R²는 전체로 계산)
        pts = pts[:: n_all // 1500 + 1]
    if len(pts) < 3:
        return ""
    W, H, P = 420, 300, 40
    lim = max(max(abs(a), abs(b)) for a, b in pts)
    lim = (int(lim) + 1)
    X = lambda v: P + (W - 2 * P) * (v + lim) / (2 * lim)  # noqa: E731
    Y = lambda v: H - P - (H - 2 * P) * (v + lim) / (2 * lim)  # noqa: E731
    g = [f'<svg viewBox="0 0 {W} {H}" width="100%" style="max-width:{W}px" role="img" aria-label="그릭스 예측 대 실제 변동">',
         f'<rect x="{P}" y="{P}" width="{W - 2 * P}" height="{H - 2 * P}" fill="none" stroke="#d0d7de"/>',
         f'<line x1="{X(-lim)}" y1="{Y(-lim)}" x2="{X(lim)}" y2="{Y(lim)}" stroke="#9ca3af" stroke-dasharray="4 3"/>',
         f'<line x1="{X(0)}" y1="{P}" x2="{X(0)}" y2="{H - P}" stroke="#eef0f3"/><line x1="{P}" y1="{Y(0)}" x2="{W - P}" y2="{Y(0)}" stroke="#eef0f3"/>']
    for v in (-lim, 0, lim):
        g.append(f'<text x="{X(v)}" y="{H - P + 14}" font-size="10" text-anchor="middle" fill="#6b7280">{v:+d}</text>')
        g.append(f'<text x="{P - 6}" y="{Y(v) + 3}" font-size="10" text-anchor="end" fill="#6b7280">{v:+d}</text>')
    g += [f'<circle cx="{X(a):.1f}" cy="{Y(b):.1f}" r="2.2" fill="#2563eb" fill-opacity=".45"/>' for a, b in pts]
    g.append(f'<text x="{W / 2}" y="{H - 6}" font-size="11" text-anchor="middle" fill="#374151">전일 그릭스 예측 ΔV</text>')
    g.append(f'<text x="12" y="{H / 2}" font-size="11" text-anchor="middle" fill="#374151" transform="rotate(-90 12 {H / 2})">전체 재평가 ΔV</text>')
    g.append(f'<text x="{P + 8}" y="{P + 16}" font-size="11" fill="#0a2540">R² = {m["r2"]:.3f} · n = {n_all:,}</text></svg>')
    return "".join(g)


PIPELINE = [
    ("DART 공시", "tools/setup_products.py", "평가일·상환 조건·상환금액·낙인 파싱"),
    ("시장데이터", "data.py · assets.py", "KRX·ECOS, 해외 지수·주식·환율, SOFR·€STR·TONA·HIBOR"),
    ("입력 점검", "run_daily.py · 1~5", "수집·기준일·범위·이상치·교차 확인"),
    ("MC 엔진", "els_daily/engine.py", "GBM 20,000경로 · antithetic · 공통 난수"),
    ("변동 분해", "els_daily/model.py", "순차 재평가 + 그릭스 테일러 비교"),
    ("결과 점검", "run_daily.py · 6~9", "해석해 대조·상태 일관성·범위·재현성"),
    ("산출물", "els_daily/report.py", "xlsx(조건부 서식) · JSON · HTML"),
    ("배포", ".github/workflows/daily.yml", "Actions 다음 날 07:30 → GitHub Pages"),
]

SPEC = [
    ("과정", "위험중립 기하 브라운 운동 dS/S = (r − q)dt + σdW, 로그 정확 이산화"),
    ("시간 격자", "1영업일 = 1/252년, 한국거래소 발표 휴장일 달력(2026~2028)"),
    ("경로 수", "20,000 (antithetic 10,000쌍), seed 20261110"),
    ("분산 감소", "antithetic + 공통 난수(난수 열을 '결정일 후 n번째 영업일'에 고정)"),
    ("경로 의존", "낙인: 매일 종가 최솟값, 조기상환: 평가일 종가 ≥ 행사가격. 상태는 날짜 간 이어 붙임"),
    ("그릭스", "공통 난수 중앙 차분: delta ±1%, gamma ±5%, vega +1%p, rho +1bp, theta +1영업일"),
    ("변동 분해", "S → σ → (r, q) → t 순차 치환, 잔차 = 전일 기록과의 차이(재현성 점검)"),
    ("할인·배당", "국고3년(반기 복리 → 연속 복리), 배당: KRX 코스피200 공시·해외 지수 고정 가정"),
    ("다자산", "worst-of 1~3개, 촐레스키 상관, 해외 자산 성장률 = 통화 단기금리 − 배당 − 퀀토(ρσσ_FX)"),
    ("경로 통계 캐시", "G_i(t)의 평가일 값·경로 최솟값·만기 값만 저장 → 기초자산 수준만 바꾼 재평가는 경로 재생성 없이 계산(비트 단위 동일)"),
]


def _eng_sections(e: dict, history: list[dict], m: dict) -> str:
    pipe = "".join(f'<div class="stage"><div class="sn">{i + 1:02d}</div><b>{html.escape(a)}</b><code>{html.escape(b)}</code><span>{html.escape(c)}</span></div>'
                    for i, (a, b, c) in enumerate(PIPELINE))
    spec = "".join(f"<tr><th>{html.escape(a)}</th><td>{html.escape(b)}</td></tr>" for a, b in SPEC)
    fails = " · ".join(f"{k} {len(v)}회({', '.join(d[5:] for d in v)})" for k, v in m["fails"].items()) or "없음"
    ratio = m["noise"] / m["chg"] if m["chg"] else float("nan")
    tiles = [
        ("변동 분해 잔차 최대", f"{m['resid_max']:.1e}", f"{m['rows']}개 상품·일, 기준 < 0.005"),
        ("그릭스 예측 vs 재평가", f"R² {m['r2']:.3f}", f"평균 절대오차 {m['mae']:.2f} (원금 100 기준)"),
        ("공통 난수가 없앤 잡음", f"{ratio:.0%}", f"다른 난수면 평균 |잡음| {m['noise']:.2f} / 평균 |하루 변동| {m['chg']:.2f}"),
        ("점검 통과", f"{m['n_pass']:,}/{m['n_chk']:,}", f"실패: {fails}"),
        ("단위 테스트", f"{m['tests']}개", "엔진=원본 일치, 분해 합, 난수 정렬, 공시 조건, 달력"),
        ("실행 시간", f"{m['sec']:.1f}초", f"상품 {m['n_prod']}종 재평가 + 그릭스 + 점검 9개(최근 실행)"),
    ]
    tiles_h = "".join(f'<div class="tile"><span>{html.escape(a)}</span><b>{html.escape(b)}</b><small>{html.escape(c)}</small></div>' for a, b, c in tiles)
    return f"""
<section><h2><span class="h-no">§1</span> 파이프라인</h2><div class="pipe">{pipe}</div></section>
<section><h2><span class="h-no">§2</span> 검증 지표 <small>전체 기록 {m['days']}영업일 기준, 매 실행마다 다시 계산</small></h2>
<div class="eng2"><div class="tiles">{tiles_h}</div><div class="card sc"><p class="small" style="margin:0 0 4px">그릭스 테일러 예측과 전체 재평가 비교(상품·일 단위)</p>{_scatter(m)}</div></div></section>
<section><h2><span class="h-no">§3</span> 모형 사양</h2><div class="card" style="padding:0"><table class="spec">{spec}</table></div></section>
"""


def write_html(history: list[dict], runs: list[dict]) -> None:
    e = next(h for h in reversed(history) if h["status"] == "완료")
    T = tables(e, history)
    T["그릭스"]["_nd4"] = set(range(1, 9))
    T["공통 난수"]["_nd4"] = {1, 2, 3, 4}
    T["결과"]["_nd4"] = {9}
    tabs, panes = [], []
    for k, (name, t) in enumerate(T.items()):
        tabs.append(f'<button class="tab{" on" if k == 0 else ""}" data-t="p{k}">{html.escape(name)}</button>')
        head = "".join(f"<th>{html.escape(c)}</th>" for c in t["cols"])
        body = "".join("<tr>" + "".join(_cell(v, j, t) for j, v in enumerate(r)) + "</tr>" for r in t["rows"])
        note = f'<p class="note">{html.escape(t["note"])}</p>' if t.get("note") else ""
        panes.append(f'<div class="pane{" on" if k == 0 else ""}" id="p{k}">{note}<div class="grid"><table><thead><tr><th class="rn"></th>{head}</tr></thead>'
                     f'<tbody>{body.replace("<tr>", "<tr><td class=rn></td>")}</tbody></table></div></div>')
    archive = "".join(f'<tr><td>{r["date"]}</td><td>{html.escape(r["where"])}</td><td class="{"ok" if r["pass"] == 9 else "bad"}">{r["pass"]}/9</td>' +
                      (f'<td><a href="runs/{r["date"]}/{r["file"]}">엑셀</a></td>' if (DOCS / "runs" / r["date"] / r["file"]).exists() else '<td>기록(JSON)만</td>')+f'<td>{("<a href=" + chr(34) + r["url"] + chr(34) + " target=_blank rel=noopener>Actions 기록</a>") if r["url"] else "–"}</td></tr>'
                      for r in reversed(runs))
    fails = [c for c in e["checks"] if not c["pass"]]
    n_days = len(runs)
    first_day = runs[0]["date"]
    n_live = sum(1 for r in runs if not r["backfill"])
    bf = [r["date"] for r in runs if r["backfill"]]
    last_backfill = bf[-1] if bf else "–"
    chart = _chart(history)
    latest_file = f"runs/{e['date']}/{runs[-1]['file']}"
    m = metrics(history)
    eng = _eng_sections(e, history, m)
    cnt = counts(e)
    n_prod = cnt["total"]
    from collections import Counter
    ac = Counter(a for r in e["products"].values() for a in r.get("assets", ["KOSPI200"]))
    n_iss = len({SPECS().get(i, {}).get("issuer", "삼성증권") for i in e["products"]})
    asset_txt = " · ".join(f"{a} {c}" for a, c in ac.most_common(8)) + (f" 외 {len(ac) - 8}종" if len(ac) > 8 else "")
    ok_all = e["pass_count"] == 9
    sha = _commit()
    status = (f'<div class="status"><span class="dot {"g" if ok_all else "r"}"></span><b>{"PASS" if ok_all else "CHECK"} {e["pass_count"]}/9</b>'
              f'<span>평가일 {e["date"]}</span><span>실행 {html.escape(e["run_at"])}</span><span>{html.escape(e["where"])}</span>'
              f'<span>{e["seconds"]}s</span>' + (f'<span>commit <a href="{REPO_URL}/commit/{sha}" target="_blank" rel="noopener">{sha}</a></span>' if sha else "")
              + f'<span class="ver">{html.escape(_versions())}</span></div>')
    page = f"""<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="light">
<title>ELS 일일 재평가 시트 — 정하림</title>
<meta name="description" content="증권사 {n_iss}곳이 공모한 ELS {n_prod}종(국내외 지수·주식)을 매일 다시 평가하고, 전일 대비 변동을 기초자산·변동성·금리·시간 효과로 나누는 자동 평가 시트">
<style>
:root{{color-scheme:light;--bg:#f6f8fa;--fg:#0a2540;--mut:#6b7280;--line:#d0d7de;--head:#0a2540;--card:#fff;--acc:#2563eb}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--fg);font:14px/1.55 -apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo","Malgun Gothic",sans-serif}}
.wrap{{max-width:1180px;margin:0 auto;padding:28px 18px 60px}}a{{color:var(--acc)}}
h1{{font-size:1.55rem;margin:0 0 6px}}.sub{{color:var(--mut);margin:0 0 18px}}
.kpis{{display:flex;gap:10px;flex-wrap:wrap;margin:14px 0 18px}}.kpi{{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:10px 14px;min-width:150px}}
.kpi b{{display:block;font-size:1.25rem}}.kpi span{{color:var(--mut);font-size:.8rem}}
.btns a{{display:inline-block;margin:0 8px 8px 0;padding:8px 14px;border-radius:6px;border:1px solid var(--line);background:var(--card);text-decoration:none;color:var(--fg);font-weight:600}}
.btns a.pri{{background:#1d6f42;border-color:#1d6f42;color:#fff}}
.book{{background:var(--card);border:1px solid var(--line);border-radius:8px;overflow:hidden}}
.tabs{{display:flex;flex-wrap:wrap;border-top:1px solid var(--line);background:var(--bg)}}
.tab{{border:0;border-right:1px solid var(--line);background:transparent;color:var(--fg);padding:8px 16px;cursor:pointer;font:inherit}}
.tab.on{{background:var(--card);font-weight:700;box-shadow:inset 0 2px 0 #1d6f42}}
.pane{{display:none}}.pane.on{{display:block}}.note{{margin:0;padding:8px 12px;color:var(--mut);font-size:.82rem;border-bottom:1px solid var(--line)}}
.grid{{overflow:auto;max-height:560px}}table{{border-collapse:collapse;width:100%;font-size:.86rem}}
th,td{{border:1px solid var(--line);padding:5px 9px;white-space:nowrap;text-align:left}}
th{{position:sticky;top:0;background:var(--head);color:#fff;font-weight:600;z-index:1}}
td.n{{text-align:right;font-variant-numeric:tabular-nums}}td.neg{{color:#c62828}}td.pos{{color:#1b7f3b}}
td.ok{{background:#e6f4ea;color:#14532d}}td.bad{{background:#fde2e1;color:#7f1d1d}}td.warn{{background:#fff1d6;color:#7c4a03}}
.rn{{background:var(--bg);color:var(--mut);width:28px;padding:0;text-align:center}}
tbody{{counter-reset:r}}tbody tr{{counter-increment:r}}tbody td.rn::before{{content:counter(r)}}
#p7 td:nth-child(3){{white-space:normal;min-width:520px}}
section{{margin-top:28px}}h2{{font-size:1.1rem;margin:0 0 10px}}.card{{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:14px 18px}}
.card p{{margin:.4em 0}}.charts svg{{display:block}}.legend{{margin-left:10px}}.legend span{{margin-right:12px;white-space:nowrap}}.legend i{{display:inline-block;width:14px;height:3px;vertical-align:middle;margin-right:4px}}.small{{font-size:.82rem;color:var(--mut)}}.alert{{background:#fde2e1;color:#7f1d1d;border-radius:6px;padding:8px 12px;margin-bottom:12px}}
code{{background:var(--bg);padding:1px 5px;border-radius:4px}}
.status{{display:flex;flex-wrap:wrap;gap:6px 16px;align-items:center;font:12px/1.4 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;background:#0a2540;color:#cbd5e1;border-radius:8px;padding:9px 14px;margin:0 0 18px}}
.status b{{color:#fff}}.status a{{color:#93c5fd}}.status .ver{{margin-left:auto;color:#94a3b8}}.dot{{width:9px;height:9px;border-radius:50%;display:inline-block}}.dot.g{{background:#22c55e;box-shadow:0 0 0 3px rgba(34,197,94,.25)}}.dot.r{{background:#ef4444}}
.mono,.kpi b,td.n,.tile b,code,.stage .sn{{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}}
h2 small{{font-weight:400;color:var(--mut);font-size:.78rem;margin-left:8px}}.h-no{{font-family:ui-monospace,Menlo,monospace;color:#1d6f42;margin-right:6px}}
.pipe{{display:grid;grid-template-columns:repeat(4,1fr);gap:10px}}@media(max-width:800px){{.pipe{{grid-template-columns:repeat(2,1fr)}}}}
.stage{{position:relative;background:var(--card);border:1px solid var(--line);border-top:3px solid #1d6f42;border-radius:6px;padding:8px 10px;display:flex;flex-direction:column;gap:3px;font-size:.78rem}}
.stage b{{font-size:.86rem}}.stage code{{font-size:.68rem;color:#1d4ed8;background:#eff6ff;padding:1px 4px;border-radius:3px;align-self:flex-start;word-break:break-all}}.stage span{{color:var(--mut);line-height:1.35}}.stage .sn{{color:#9ca3af;font-size:.7rem}}.stage:not(:last-child)::after{{content:'→';position:absolute;right:-9px;top:42%;color:#9ca3af;font-size:.8rem;background:var(--bg);line-height:1}}
.arrow{{display:flex;align-items:center;padding:0 4px;color:#9ca3af}}
.eng2{{display:grid;grid-template-columns:1.3fr 1fr;gap:12px}}@media(max-width:900px){{.eng2{{grid-template-columns:1fr}}}}
.tiles{{display:grid;grid-template-columns:repeat(2,1fr);gap:10px}}.tile{{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:10px 12px;display:flex;flex-direction:column;gap:2px}}
.tile span{{font-size:.76rem;color:var(--mut)}}.tile b{{font-size:1.3rem}}.tile small{{font-size:.72rem;color:var(--mut);line-height:1.35}}
.sc{{display:flex;flex-direction:column;align-items:center}}
table.spec th{{position:static;background:var(--bg);color:var(--fg);width:150px;font-weight:600}}table.spec td{{white-space:normal}}
</style></head><body><div class="wrap">
<p class="small"><a href="/">← 블로그</a></p>
{status}
<h1>ELS 일일 재평가 시트</h1>
<p class="sub">증권사 {n_iss}곳이 2026년 공모한 <b>ELS {n_prod}종(DART 공시 조건 그대로, 기초자산 {asset_txt})</b>을 매일 다시 평가하고, 전일 대비 변동을 <b>기초자산·변동성·금리·시간 효과</b>로 나눕니다. GitHub Actions가 해외 종가가 모두 나온 다음 날 07:30(KST)에 실행하고 결과를 엑셀로 남깁니다.</p>
{"".join(f'<div class="alert">점검 실패: {html.escape(c["item"])} — {html.escape(str(c["value"]))}</div>' for c in fails)}
<div class="kpis">
<div class="kpi"><span>최신 평가일</span><b>{e['date']}</b></div>
<div class="kpi"><span>점검</span><b>{e['pass_count']}/9 통과</b></div>
<div class="kpi"><span>상품</span><b>{n_prod}종</b><span>평가 중 {cnt['live']} · 조기상환 {cnt['redeemed']} · 낙인 {cnt['ki']}</span></div>
<div class="kpi"><span>기록</span><b>{n_days}영업일</b><span>{first_day} 부터 · 매일 실행 {n_live}일</span></div>
<div class="kpi"><span>코스피200 · VKOSPI</span><b>{e['inputs']['k200']:,.2f} · {e['inputs']['vkospi']:.2f}</b></div>
<div class="kpi"><span>국고 3년 · 배당수익률</span><b>{e['inputs']['ktb3y']:.3f}% · {e['inputs']['div']:.2f}%</b></div>
</div>
<div class="btns"><a class="pri" href="{latest_file}">최신 엑셀 받기 (.xlsx)</a><a href="{REPO_URL}" target="_blank" rel="noopener">코드 보기 (GitHub)</a><a href="{REPO_URL}/actions" target="_blank" rel="noopener">매일 실행 기록 (Actions)</a></div>
<div class="book">{"".join(panes)}<div class="tabs">{"".join(tabs)}</div></div>
<p class="small">실행 {html.escape(e['run_at'])} · {html.escape(e['where'])} · 소요 {e['seconds']}초 · 단위: 원금 100 기준. 숫자는 모두 실제 실행 결과이고, 가정은 '가정' 시트에 적었습니다. 투자 권유가 아닙니다.</p>

{eng}
<section><h2><span class="h-no">§4</span> 계산 방법</h2><div class="card">
<p><b>0. 상품</b> DART 일괄신고추가서류에서 기초자산·평가일·상환 조건·상환금액·낙인 수준을 그대로 읽어 넣었습니다(상품 탭에 공시 주소). 최초기준가격은 결정일의 실제 종가입니다.</p>\n<p><b>1. 입력</b> 한국거래소에서 코스피200 종가·배당수익률과 VKOSPI, 한국은행 ECOS에서 국고채 3년, Yahoo Finance에서 해외 지수·주식·환율 종가, 각 중앙은행에서 SOFR·€STR·TONA·HIBOR를 받습니다. 변동성·환율 상관·기초자산 간 상관은 이 시계열로 계산합니다.</p>
<p><b>2. 재평가</b> 상관 기하 브라운 운동(worst-of, 기초자산 1~3개, 퀀토 조정) 몬테카를로(경로 20,000개, 하루 1단계)로 상품마다 오늘 가치를 다시 매깁니다. 낙인과 조기상환은 매일 종가로 확인해 다음 날로 이어 붙입니다.</p>
<p><b>3. 변동 분해</b> 어제 입력에서 시작해 기초자산 → 변동성 → 금리·배당 → 시간 순서로 하나씩 오늘 값으로 바꿔 다시 평가합니다. 바꿀 때마다 생긴 차이가 그 입력의 효과입니다.</p>
<p><b>4. 같은 난수</b> 모든 재평가에 같은 난수를 쓰고, 난수를 '최초기준가격 결정일 후 몇 번째 영업일'에 맞춰 정렬합니다. 그래서 차이가 MC 잡음이 아니라 진짜 효과가 됩니다. '공통 난수' 시트에서 오늘만 다른 난수를 쓰면 변동이 얼마나 흔들리는지 매일 확인합니다.</p>
<p><b>5. 점검 9개</b> 수집·기준일·값 범위·하루 변동 한도·두 출처 교차 확인(데이터), 경로 생성기 vs QuantLib 해석해·상품 상태 일관성(모형·상품), 가격 범위·표준오차, 분해 합·재현성(결과)을 통과/실패로 찍습니다.</p>\n<p><b>6. 기록</b> {first_day} ~ {last_backfill}은 과거 종가로 날짜마다 다시 계산한 기록이고, 그 뒤는 GitHub Actions가 매일 실행한 기록입니다. 실행 로그 탭과 아래 표에 구분이 있습니다.</p>
</div></section>

<section><h2><span class="h-no">§5</span> 날짜별 기록</h2><div class="charts">{chart}</div><div class="card grid" style="max-height:420px;padding:0"><table><thead><tr><th>평가일</th><th>실행 위치</th><th>점검</th><th>파일</th><th>실행 기록</th></tr></thead><tbody>{archive}</tbody></table></div></section>
</div>
<script>document.querySelectorAll('.tab').forEach(b=>b.onclick=()=>{{document.querySelectorAll('.tab,.pane').forEach(x=>x.classList.remove('on'));b.classList.add('on');document.getElementById(b.dataset.t).classList.add('on')}})</script>
</body></html>"""
    (DOCS / "index.html").write_text(page, encoding="utf-8")


def counts(e: dict) -> dict:
    P = e.get("products", {}).values()
    return {"total": len(P), "live": sum(1 for r in P if r.get("value") is not None and r["status"] == "평가"),
            "redeemed": sum(1 for r in P if r["state"].get("redeemed")),
            "ki": sum(1 for r in P if r["state"].get("ki_hit") and not r["state"].get("redeemed")),
            "near": sum(1 for r in P if "낙인 근접" in r.get("flags", []))}


def _chart(history: list[dict]) -> str:
    """상품별 평가값 추이(SVG). 상품이 많아 선은 가늘게, 색은 최신 상태(평가 중·조기상환·낙인)로 칠하고 평가 중 상품의 중앙값을 굵게 그린다."""
    import numpy as np
    hs = [h for h in history if h["status"] == "완료"]
    if len(hs) < 2:
        return ""
    last = hs[-1]["products"]
    ids = list(last)
    W, H, L, R, Tp, B = 1100, 320, 46, 20, 14, 28
    xs = {h["date"]: i for i, h in enumerate(hs)}
    vals = [r["value"] for h in hs for r in h["products"].values() if r.get("value") is not None]
    lo, hi = (min(vals) // 10) * 10, (max(vals) // 10 + 1) * 10
    X = lambda i: L + (W - L - R) * i / (len(hs) - 1)  # noqa: E731
    Y = lambda v: Tp + (H - Tp - B) * (hi - v) / (hi - lo)  # noqa: E731
    col = {"live": "#93c5fd", "red": "#cbd5e1", "ki": "#fca5a5"}
    parts = [f'<svg viewBox="0 0 {W} {H}" width="100%" role="img" aria-label="상품별 평가값 추이">']
    for v in range(int(lo), int(hi) + 1, 10):
        parts.append(f'<line x1="{L}" x2="{W - R}" y1="{Y(v):.1f}" y2="{Y(v):.1f}" stroke="#eef0f3"/><text x="{L - 6}" y="{Y(v) + 4:.1f}" font-size="11" text-anchor="end" fill="#6b7280">{v}</text>')
    step = max(1, len(hs) // 8)
    for i in range(0, len(hs), step):
        parts.append(f'<text x="{X(i):.1f}" y="{H - 8}" font-size="11" text-anchor="middle" fill="#6b7280">{hs[i]["date"][5:]}</text>')
    if len(ids) > 300:                                # 상품이 많으면 선 대신 10~90% 구간과 중앙값
        lo_pts, hi_pts = [], []
        for h in hs:
            v = [r["value"] for r in h["products"].values() if r.get("value") is not None and r["status"] == "평가"]
            if len(v) >= 5:
                q10, q90 = np.percentile(v, [10, 90])
                lo_pts.append((X(xs[h["date"]]), Y(float(q10))))
                hi_pts.append((X(xs[h["date"]]), Y(float(q90))))
        poly = " ".join(f"{x:.1f},{y:.1f}" for x, y in hi_pts + lo_pts[::-1])
        parts.append(f'<polygon points="{poly}" fill="#93c5fd" fill-opacity=".35" stroke="none"/>')
        ids_draw = []
    else:
        ids_draw = ids
    for pid in ids_draw:
        st = last[pid]["state"]
        c = col["red"] if st.get("redeemed") else col["ki"] if st.get("ki_hit") else col["live"]
        pts = [(X(xs[h["date"]]), Y(h["products"][pid]["value"])) for h in hs
               if pid in h["products"] and h["products"][pid].get("value") is not None]
        if len(pts) > 1:
            parts.append(f'<polyline fill="none" stroke="{c}" stroke-width="1" stroke-opacity=".8" points="{" ".join(f"{x:.1f},{y:.1f}" for x, y in pts)}"/>')
    med = []
    for h in hs:
        v = [r["value"] for r in h["products"].values() if r.get("value") is not None and r["status"] == "평가"]
        if v:
            med.append((X(xs[h["date"]]), Y(float(np.median(v)))))
    parts.append(f'<polyline fill="none" stroke="#0a2540" stroke-width="2.4" points="{" ".join(f"{x:.1f},{y:.1f}" for x, y in med)}"/>')
    live0 = next((h["date"] for h in hs if not h.get("backfill")), None)
    if live0:
        parts.append(f'<line x1="{X(xs[live0]):.1f}" x2="{X(xs[live0]):.1f}" y1="{Tp}" y2="{H - B}" stroke="#1d6f42" stroke-dasharray="4 3"/>'
                     f'<text x="{X(xs[live0]) + 4:.1f}" y="{Tp + 10}" font-size="11" fill="#1d6f42">매일 실행 시작</text>')
    parts.append("</svg>")
    legend = ('<span><i style="background:#0a2540"></i>평가 중 상품 중앙값</span>' + (
        '<span><i style="background:#93c5fd"></i>평가 중 상품 10~90% 구간</span>' if len(ids) > 300 else
        '<span><i style="background:#93c5fd"></i>평가 중</span><span><i style="background:#fca5a5"></i>낙인 발생</span>'
        '<span><i style="background:#cbd5e1"></i>조기상환 완료</span>'))
    return (f'<div class="card" style="margin-bottom:12px"><p class="small" style="margin:0 0 6px">상품 {len(ids)}종 평가값 추이(원금 100 기준) '
            f'<span class="legend">{legend}</span></p>' + "".join(parts) + "</div>")


def write_summary(history: list[dict], done: list[dict], e: dict, latest: dict) -> None:
    """블로그 첫 화면용 작은 요약(docs/summary.json): 숫자·발행사·기초자산·날짜별 분포·오늘 변동 큰 상품."""
    import numpy as np
    from collections import Counter
    series = []
    for h in done:
        v = [r["value"] for r in h["products"].values() if r.get("value") is not None and r["status"] == "평가"]
        if v:
            q10, q50, q90 = np.percentile(v, [10, 50, 90])
            series.append({"d": h["date"], "p10": round(float(q10), 2), "p50": round(float(q50), 2), "p90": round(float(q90), 2),
                           "n": len(h["products"]), "bf": bool(h.get("backfill"))})
    sp = SPECS()
    P = e["products"]
    iss = Counter(sp.get(i, {}).get("issuer", "?") for i in P)
    ast = Counter(a for i in P for a in sp.get(i, {}).get("assets", []))
    live = [(i, r) for i, r in P.items() if r.get("value") is not None and r.get("change") is not None and r["status"] == "평가"]
    top = sorted(live, key=lambda ir: -abs(ir[1]["change"]))[:6]
    near = sorted([(i, r) for i, r in live if "낙인 근접" in r.get("flags", [])], key=lambda ir: ir[1].get("worst", 1))[:5]
    row = lambda i, r: {"id": r.get("short") or sp.get(i, {}).get("short", i), "issuer": sp.get(i, {}).get("issuer", ""),  # noqa: E731
                        "assets": sp.get(i, {}).get("assets", []), "value": r["value"], "change": r["change"], "underlying": r["underlying"],
                        "vol": r["vol"], "rate": r["rate"], "time": r["time"], "worst": r.get("worst"), "ki": sp.get(i, {}).get("ki"),
                        "flags": r.get("flags", [])}
    out = {"date": e["date"], "run_at": e["run_at"], "pass_count": e["pass_count"], "days": latest["days"], "first_day": latest["first_day"],
           "live_days": latest["live_days"], "counts": latest["counts"], "metrics": latest.get("metrics", {}),
           "inputs": {k: e["inputs"][k] for k in ("k200", "vkospi", "ktb3y", "div")},
           "issuers": iss.most_common(), "assets": ast.most_common(12), "series": series,
           "top": [row(i, r) for i, r in top], "near_ki": [row(i, r) for i, r in near]}
    # 평가 시트 미리보기: 결과 시트 모양 그대로, 여러 상태가 보이게 섞어서 12줄
    soon = [(i, r) for i, r in live if "평가일 임박" in r.get("flags", []) and (i, r) not in top][:2]
    red = [(i, r) for i, r in P.items() if r["state"].get("redeemed")][-2:]
    pick, seen = [], set()
    for i, r in top[:5] + near[:3] + soon + red:
        if i not in seen:
            seen.add(i)
            pick.append((i, r))
    out["sheet"] = [{"id": r.get("short") or sp.get(i, {}).get("short", i), "issuer": sp.get(i, {}).get("issuer", ""),
                     "assets": sp.get(i, {}).get("assets", []), "value": r.get("value"), "prev": r.get("prev_value"),
                     "change": r.get("change"), "underlying": r.get("underlying"), "vol": r.get("vol"), "rate": r.get("rate"),
                     "time": r.get("time"), "unexplained": r.get("unexplained"), "se": r.get("se"),
                     "flags": r.get("flags", [r.get("status", "")])} for i, r in pick]
    (DOCS / "summary.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def write_all(history: list[dict], cal, rewrite_all: bool = False) -> None:
    DOCS.mkdir(exist_ok=True)
    (DOCS / ".nojekyll").write_text("")
    runs = []
    done = [h for h in history if h["status"] == "완료"]
    last = done[-1]["date"] if done else None
    keep = {h["date"] for h in done[-KEEP_XLSX:]}
    for h in history:
        if h["status"] != "완료":
            continue
        fname = f"ELS_재평가_{h['date'].replace('-', '')}.xlsx"
        d = DOCS / "runs" / h["date"]
        recent = h["date"] in keep
        if recent and (rewrite_all or not (d / fname).exists() or h["date"] == last):
            write_xlsx(h, [x for x in history if x["date"] <= h["date"]], d / fname)
        if not recent and d.exists():
            shutil.rmtree(d)
        runs.append({"date": h["date"], "where": h["where"], "pass": h["pass_count"], "file": fname, "url": h.get("run_url", ""),
                     "backfill": bool(h.get("backfill"))})
    if not runs:
        return
    e = done[-1]
    shutil.copyfile(DOCS / "runs" / e["date"] / runs[-1]["file"], DOCS / "latest.xlsx")
    latest = {"date": e["date"], "run_at": e["run_at"], "where": e["where"], "pass_count": e["pass_count"], "days": len(runs),
              "first_day": runs[0]["date"], "live_days": sum(1 for r in runs if not r["backfill"]),
              "inputs": e["inputs"], "latest_xlsx": f"runs/{e['date']}/{runs[-1]['file']}",
              "last_status": history[-1]["status"], "last_date": history[-1]["date"],
              "products": [{"id": r["short"], "value": r.get("value"), "prev": r.get("prev_value"), "change": r.get("change"),
                            "underlying": r.get("underlying"), "vol": r.get("vol"), "rate": r.get("rate"), "time": r.get("time"),
                            "unexplained": r.get("unexplained"), "flags": r.get("flags", [r.get("status")])} for r in e["products"].values()]}
    latest["counts"] = counts(e)
    mm = metrics(history)
    latest["metrics"] = {"r2": round(mm["r2"], 4), "resid_max": mm["resid_max"], "n_pass": mm["n_pass"], "n_chk": mm["n_chk"],
                         "crn_cut": round(mm["noise"] / mm["chg"], 3) if mm["chg"] else None, "tests": mm["tests"]}
    write_summary(history, done, e, latest)
    (DOCS / "latest.json").write_text(json.dumps(latest, ensure_ascii=False, indent=1), encoding="utf-8")
    write_html(history, runs)
