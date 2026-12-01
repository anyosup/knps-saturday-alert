"""
국립공원 생태탐방원 토요일 생활관 빈방 알림 봇
- 10개 생태탐방원의 '월별 잔여현황' 페이지(로그인 불필요)를 확인
- 오늘부터 60일 안의 토요일 중, 이전 확인 때는 없던 빈방이 생기면 텔레그램으로 알림
  (취소로 나온 빈방 + 새 달 예약 오픈 모두 잡힘)

환경변수: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
옵션: --dry-run (알림·저장 없이 출력), --test (텔레그램 연결 테스트)
"""

import json
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup

CENTERS = {
    "북한산": "B971002",
    "지리산": "B014003",
    "소백산": "B123002",
    "계룡산": "B163001",
    "설악산": "B301002",
    "한려해상": "B024002",
    "무등산": "B231002",
    "가야산": "B133002",
    "내장산": "B331001",
    "변산반도": "B183001",
}
DAYS_AHEAD = 60
WEEKDAY = 5  # 토요일 (월=0)

BASE = "https://reservation.knps.or.kr"
MONTH_URL = BASE + "/eco/searchEcoMonthReservation.do"
STATE_FILE = Path(__file__).with_name("state.json")
KST = timezone(timedelta(hours=9))
WEEK_KO = "월화수목금토일"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "ko-KR,ko;q=0.9",
}

session = requests.Session()
session.headers.update(HEADERS)


def months_in_range(start: date, end: date) -> list[tuple[int, int]]:
    out, y, m = [], start.year, start.month
    while (y, m) <= (end.year, end.month):
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def fetch_month(dept_id: str, year: int, month: int) -> str:
    # month는 반드시 두 자리("01")여야 해당 월이 조회됨
    params = {"deptId": dept_id, "year": str(year), "month": f"{month:02d}", "ctgType": "01"}
    last_err = None
    for attempt in range(3):
        try:
            r = session.get(MONTH_URL, params=params, timeout=30)
            r.raise_for_status()
            return r.text
        except requests.RequestException as e:
            last_err = e
            time.sleep(3)
    raise RuntimeError(f"{dept_id} {year}-{month:02d} 조회 실패: {last_err}")


def parse_month(html: str) -> dict[str, int]:
    """{'2027-01-02': 잔여객실수} — 예약 가능한 날만 양수, 마감/미오픈은 0"""
    soup = BeautifulSoup(html, "html.parser")
    result = {}
    for cell in soup.select(".calendar-cell[data-usedt]"):
        use_dt = cell.get("data-usedt", "")
        sal = cell.get("data-prdsalstcd", "")   # N/R = 판매중, F 등 = 예약 미오픈/판매제한
        cal = cell.get("data-calyn", "")        # Y = 예약 가능일
        em = cell.find("em")
        try:
            remain = int(em.get_text(strip=True)) if em else 0
        except ValueError:
            remain = 0
        if sal not in ("N", "R") or cal != "Y":
            remain = 0
        result[use_dt] = remain
    return result


def check_all() -> tuple[dict[str, int], int]:
    today = datetime.now(KST).date()
    end = today + timedelta(days=DAYS_AHEAD)
    available: dict[str, int] = {}
    ok = 0
    for name, dept in CENTERS.items():
        for y, m in months_in_range(today, end):
            try:
                days = parse_month(fetch_month(dept, y, m))
                ok += 1
            except Exception as e:
                print("[경고]", name, e)
                continue
            for d_str, remain in days.items():
                d = date.fromisoformat(d_str)
                if d.weekday() == WEEKDAY and today <= d <= end and remain > 0:
                    available[f"{name}|{d_str}"] = remain
            time.sleep(0.5)
    return available, ok


def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {"available": {}, "initialized": False, "error_notified": False, "last_checked": None}


def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                          encoding="utf-8")


def send_telegram(text: str) -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        raise RuntimeError("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID 환경변수가 없습니다")
    r = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={"chat_id": chat_id, "text": text, "parse_mode": "HTML",
              "disable_web_page_preview": True},
        timeout=30,
    )
    if r.status_code != 200:
        raise RuntimeError(f"텔레그램 전송 실패: {r.status_code} {r.text}")


def format_list(items: dict[str, int]) -> str:
    lines = []
    for key in sorted(items, key=lambda k: (k.split("|")[1], k)):
        name, d_str = key.split("|")
        d = date.fromisoformat(d_str)
        url = f"{MONTH_URL}?deptId={CENTERS[name]}"
        lines.append(f'• <b>{name}</b> {d.month}/{d.day}({WEEK_KO[d.weekday()]}) '
                     f'생활관 {items[key]}실 — <a href="{url}">잔여현황</a>')
    return "\n".join(lines)


def main() -> int:
    if "--test" in sys.argv:
        send_telegram("✅ 생태탐방원 토요일 빈방 알림 봇 연결 테스트 성공!")
        print("테스트 메시지를 보냈습니다.")
        return 0
    dry_run = "--dry-run" in sys.argv

    available, ok = check_all()
    state = load_state()
    print(f"조회 성공 {ok}건, 현재 토요일 빈방 {len(available)}건")
    for k, v in sorted(available.items()):
        print(" -", k, v)

    if ok == 0:
        msg = "⚠️ 생태탐방원 예약 사이트 조회에 모두 실패했습니다. 사이트 점검이나 접속 차단일 수 있어요."
        print(msg)
        if not dry_run and not state.get("error_notified"):
            send_telegram(msg)
            state["error_notified"] = True
            save_state(state)
        return 1

    prev = state.get("available", {})
    # 새로 생긴 빈방 + 잔여 수가 늘어난 경우(추가 취소)
    new = {k: v for k, v in available.items() if v > prev.get(k, 0)}

    if dry_run:
        print("새 알림 대상:", new)
        return 0

    if not state.get("initialized"):
        body = format_list(available) if available else "지금은 빈방이 없습니다."
        send_telegram("🔔 생태탐방원 토요일 빈방 알림을 시작합니다. (10분 간격 확인)\n"
                      f"현재 {DAYS_AHEAD}일 안의 토요일 빈방:\n{body}")
        state["initialized"] = True
    elif new:
        send_telegram("🏕️ <b>생태탐방원 토요일 빈방 발생!</b>\n" + format_list(new) +
                      "\n\n※ 생활관은 프로그램(2명 이상) 함께 예약해야 이용 가능")

    if state.get("error_notified"):
        send_telegram("✅ 생태탐방원 예약 사이트 조회가 다시 정상입니다.")
        state["error_notified"] = False

    state["available"] = available
    state["last_checked"] = datetime.now(KST).strftime("%Y-%m-%d")  # 하루 1회 커밋 → 60일 비활성 중지 방지
    save_state(state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
