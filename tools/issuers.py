"""삼성증권 밖의 증권사 ELS를 DART에서 찾아 상품 목록에 더한다(GitHub Actions에서 증권사별로 나눠 병렬 실행).

  python tools/issuers.py list [시작일 종료일]   # 공시 목록 → state/dart_filings.json {접수번호: 증권사}
  python tools/issuers.py parse 증권사            # 아직 안 읽은 그 증권사 서류만 읽어 .out/<증권사>.json
  python tools/issuers.py merge                    # .out/*.json → state/products.json 등에 합침(최초기준가격도 여기서)

조건 읽기는 tools/generic.py. 엔진이 다룰 수 없는 구조(월수익·리자드·평균 만기 등)는 이유와 함께 제외 목록에 남긴다.
나중에 들어온 상품의 지난 낙인·조기상환 상태는 매일 실행(run_daily.py)이 실제 종가로 다시 따라가서 채운다.
"""
from __future__ import annotations

import json
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from els_daily import assets as A, data  # noqa: E402
from tools import generic as G  # noqa: E402
from tools.dart_sample import filings, nodes, section_url  # noqa: E402
from tools.setup_products import _txt, build_entry, fetch  # noqa: E402

STATE = ROOT / "state"
OUT = ROOT / ".out"
FILINGS = STATE / "dart_filings.json"
PARSED = STATE / "parsed_filings.json"
PENDING = STATE / "pending_products.json"
SKIPPED = STATE / "skipped_products.json"
PRODUCTS = STATE / "products.json"
SHORT = {"NH투자증권": "NH", "신한투자증권": "신한", "한국투자증권": "한투", "미래에셋증권": "미래", "케이비증권": "KB", "키움증권": "키움",
         "메리츠증권": "메리츠", "하나증권": "하나", "한화투자증권": "한화", "교보증권": "교보", "유안타증권": "유안타",
         "아이비케이투자증권": "IBK", "현대차증권": "현대차", "신영증권": "신영", "BNK투자증권": "BNK", "유진증권": "유진",
         "DB증권": "DB", "SK증권": "SK", "대신증권": "대신", "삼성증권": "삼성"}


def _load(p: Path, default):
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def _save(p: Path, obj) -> None:
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def cmd_list(start: str | None, end: str | None) -> None:
    today = data.now_kst().date()
    s = date.fromisoformat(start) if start else today - timedelta(days=45)
    e = date.fromisoformat(end) if end else today
    known = _load(FILINGS, {})
    for rcp, iss in filings(s, e):
        known[rcp] = iss
    _save(FILINGS, dict(sorted(known.items())))
    parsed = set(_load(PARSED, []))
    todo = sorted({iss for rcp, iss in known.items() if iss != "삼성증권" and rcp not in parsed})
    print(f"공시 {len(known)}건, 읽을 증권사 {len(todo)}곳")
    print("ISSUERS=" + json.dumps(todo, ensure_ascii=False))


def cmd_parse(issuer: str) -> None:
    known, parsed = _load(FILINGS, {}), set(_load(PARSED, []))
    rcps = [r for r, i in known.items() if i == issuer and r not in parsed]
    out = {"issuer": issuer, "products": [], "skipped": {}, "filings": []}
    for rcp in rcps:
        try:
            ns = nodes(rcp)
        except Exception as ex:
            print(rcp, "목차를 받지 못함:", ex, flush=True)
            continue
        ov = [n for n in ns if "공모개요" in n["text"]]
        rt = [n for n in ns if "증권의 주요 권리내용" in n["text"]]
        ok = True
        for k, (o, r) in enumerate(zip(ov, rt)):
            key = f"{issuer} {rcp}-{k + 1}"
            try:
                a = G.overview(_txt(fetch(section_url(rcp, o))))
                key = f"{issuer} {a['series'] or rcp + '-' + str(k + 1)}회"
                res = [A.resolve(x) for x in a["raw_assets"]]
                if not res or not all(res) or len(res) > 3:
                    raise G.Unsupported("시세를 받을 수 없는 기초자산·4개 이상: " + ", ".join(a["raw_assets"]))
                p = G.rights(_txt(fetch(section_url(rcp, r))))
                out["products"].append({**p, **a, "rcp": rcp, "k": k, "key": key, "res": res,
                                        "dart_url": f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={rcp}", "dart_section": section_url(rcp, r)})
            except G.Unsupported as ex:
                out["skipped"][key] = str(ex)
            except Exception as ex:                       # 받기 실패: 이 서류는 다음에 다시
                print(rcp, "받기 실패:", ex, flush=True)
                ok = False
                break
        if ok:
            out["filings"].append(rcp)
        print(f"{rcp} 상품 누적 {len(out['products'])}, 제외 {len(out['skipped'])}", flush=True)
    OUT.mkdir(exist_ok=True)
    _save(OUT / f"{issuer}.json", out)


def cmd_merge() -> None:
    prods = _load(PRODUCTS, {"products": []})
    have = {p["id"] for p in prods["products"]}
    skipped, parsed, pending = _load(SKIPPED, {}), set(_load(PARSED, [])), _load(PENDING, [])
    k200 = {r["date"]: r["close"] for r in data.krx_index_history("k200", date(2026, 5, 1), data.now_kst().date())}
    px: dict = {}
    cand = list(pending)
    for f in sorted(OUT.glob("*.json")):
        o = json.loads(f.read_text(encoding="utf-8"))
        cand += o["products"]
        skipped.update(o["skipped"])
        parsed |= set(o["filings"])
    added, still = 0, []
    for c in cand:
        iss = c["key"].split(" ")[0]
        series = c.get("series") or f"{c['rcp']}-{c['k'] + 1}"
        pid = f"{iss} ELS {series}회"
        if pid in have:
            pid = f"{pid}({c['rcp']})"
            if pid in have:
                continue
        p = {k: c[k] for k in ("initial_date", "obs_dates", "strikes", "amounts", "final_date", "final_strike", "final_amount",
                                "ki", "ki_free_amount", "annual", "raw_assets", "dart_url", "dart_section")}
        p["name"] = c["name"]
        e = build_entry(p, c["res"], k200, px, series, iss, pid, f"{SHORT.get(iss, iss)} {series}회")
        if e is None:
            still.append(c)                              # 최초기준가격 결정일이 아직 안 옴: 다음에 다시
            continue
        prods["products"].append(e)
        have.add(pid)
        added += 1
    prods["products"].sort(key=lambda x: (x["initial_date"], x["issuer"], x["id"]))
    _save(PRODUCTS, prods)
    _save(SKIPPED, dict(sorted(skipped.items())))
    _save(PARSED, sorted(parsed))
    _save(PENDING, still)
    print(f"새 상품 {added}종, 결정일 대기 {len(still)}종, 전체 {len(prods['products'])}종, 제외 누적 {len(skipped)}")


if __name__ == "__main__":
    c = sys.argv[1]
    if c == "list":
        cmd_list(*(sys.argv[2:4] + [None, None])[:2])
    elif c == "parse":
        cmd_parse(sys.argv[2])
    elif c == "merge":
        cmd_merge()
