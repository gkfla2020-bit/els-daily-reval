"""국내 PC에서 돌리는 작은 작업: 한국거래소 지수 사이트에서 코스피200 종가·배당수익률과 VKOSPI를 받아
state/krx_cache.json만 커밋해 올린다. 한국거래소 사이트가 해외 IP(GitHub 서버)를 막아서, Actions는 이 값을 읽는다.

사용법: python tools/krx_push.py            (launchd가 하루 몇 번 실행, 바뀐 게 없으면 커밋 안 함)
"""
from __future__ import annotations

import subprocess
import sys
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from els_daily import data  # noqa: E402

REL = "state/krx_cache.json"


def git(*a: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(ROOT), *a], capture_output=True, text=True)


def main() -> int:
    today = data.now_kst().date()
    r = git("pull", "-q", "--rebase", "--autostash", "origin", "main")
    if r.returncode:
        print("pull 실패:", r.stderr.strip())
    old = data.load_krx_cache() or {"days": {}}
    out = data.save_krx_cache(today - timedelta(days=300), today)   # 상관(120일)·변동성 계산에 쓰이도록 길게
    new_days = sorted(set(out["days"]) - set(old["days"]))
    changed = any(old["days"].get(d) != v for d, v in out["days"].items())
    print(f"{data.stamp()} KRX 값 {len(out['days'])}일(새로 {', '.join(new_days) or '없음'})")
    if not changed:
        git("checkout", "--", REL)                       # 받은 시각만 바뀐 경우는 올리지 않는다
        return 0
    git("add", REL)
    git("commit", "-q", "-m", f"KRX 값 갱신(국내 PC, {today})", "--", REL)
    r = git("push", "-q", "origin", "main")
    if r.returncode:
        git("pull", "-q", "--rebase", "origin", "main")
        r = git("push", "-q", "origin", "main")
    print("push", "완료" if not r.returncode else "실패: " + r.stderr.strip())
    return r.returncode


if __name__ == "__main__":
    sys.exit(main())
