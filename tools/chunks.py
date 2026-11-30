"""과거 재계산을 Actions 작업 여러 개로 나눌 때 쓰는 영업일 구간 목록. 사용법: python tools/chunks.py 시작일 종료일 작업수"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from els_daily import model  # noqa: E402

s, e, n = sys.argv[1], sys.argv[2], int(sys.argv[3])
cal = model.krx_calendar()
d, days = model.qd(s), []
while d <= model.qd(e):
    if cal.isBusinessDay(d):
        days.append(model.iso(d))
    d += 1
k = -(-len(days) // n)
print(json.dumps([{"start": days[i], "end": days[min(i + k, len(days)) - 1]} for i in range(0, len(days), k)]))
