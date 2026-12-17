import json
import os
import sys
import requests
from playwright.sync_api import sync_playwright

# 환경변수에서 민감 정보 및 검색 URL 불러오기
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
ENCAR_API_URL = os.environ.get("ENCAR_API_URL", "").strip()
STATE_FILE = "state.json"


def send_telegram(message: str):
    """텔레그램으로 메시지 전송 (4000자 초과 시 자동 분할)"""
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    chunks = [message[i:i + 4000] for i in range(0, len(message), 4000)]
    for chunk in chunks:
        resp = requests.post(
            url,
            data={
                "chat_id": TELEGRAM_CHAT_ID,
                "text": chunk,
                "disable_web_page_preview": True,
            },
            timeout=15,
        )
        resp.raise_for_status()


def fetch_encar_listings():
    """실제 크롬 브라우저(Playwright)로 엔카 쿠키를 먼저 받은 뒤 API 조회"""
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
            ],
        )
        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            locale="ko-KR",
            timezone_id="Asia/Seoul",
            viewport={"width": 1920, "height": 1080},
        )
        page = context.new_page()
        page.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
        )

        try:
            # 1) 엔카 메인 페이지에 먼저 접속해 정상 브라우저 쿠키 확보
            page.goto("https://www.encar.com/", wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(3000)

            # 2) 확보된 쿠키와 크롬 환경 그대로 검색 API 주소 호출
            response = page.goto(
                ENCAR_API_URL,
                referer="https://www.encar.com/",
                wait_until="domcontentloaded",
                timeout=30000,
            )
            if response is None:
                raise RuntimeError("엔카 API 응답이 비어 있습니다.")

            status = response.status
            if status != 200:
                raise RuntimeError(f"HTTP_{status}")

            try:
                data = response.json()
            except Exception:
                body_text = page.inner_text("body")
                data = json.loads(body_text)
        finally:
            browser.close()

    if "SearchResults" not in data:
        raise ValueError("응답 JSON에 SearchResults 키가 없습니다. API URL을 다시 확인하세요.")

    listings = {}
    for car in data.get("SearchResults", []):
        car_id = str(car.get("Id", "")).strip()
        if not car_id:
            continue

        raw_price = car.get("Price", 0)
        try:
            price = int(float(raw_price))
        except (TypeError, ValueError):
            price = 0

        raw_mileage = car.get("Mileage", 0)
        try:
            mileage = int(float(raw_mileage))
        except (TypeError, ValueError):
            mileage = 0

        form_year = str(car.get("FormYear") or "").strip()
        year_month = str(int(car["Year"])) if isinstance(car.get("Year"), (int, float)) else str(car.get("Year", ""))
        year_display = f"{form_year}년형({year_month})" if form_year and year_month else (form_year or year_month or "연식미상")

        title_parts = [
            str(car.get("Manufacturer", "")).strip(),
            str(car.get("Model", "")).strip(),
            str(car.get("Badge", "")).strip(),
            str(car.get("BadgeDetail", "")).strip(),
        ]
        title = " ".join(p for p in title_parts if p) or f"매물 {car_id}"

        listings[car_id] = {
            "title": title,
            "price": price,
            "year": year_display,
            "mileage": mileage,
            "url": f"https://fem.encar.com/cars/detail/{car_id}",
        }

    total_count = data.get("Count", len(listings))
    return listings, total_count


def format_car(car: dict) -> str:
    price_str = f"{car['price']:,}만원" if car["price"] > 0 else "가격문의/별도"
    return (
        f"• {car['title']}\n"
        f"  연식: {car['year']} | 주행: {car['mileage']:,}km | 가격: {price_str}\n"
        f"  링크: {car['url']}"
    )


def main():
    if not (TELEGRAM_TOKEN and TELEGRAM_CHAT_ID and ENCAR_API_URL):
        print("오류: TELEGRAM_TOKEN, TELEGRAM_CHAT_ID, ENCAR_API_URL 환경변수를 모두 설정해야 합니다.")
        sys.exit(1)

    try:
        current, total_count = fetch_encar_listings()
    except RuntimeError as e:
        err_str = str(e)
        if err_str.startswith("HTTP_"):
            status = err_str.replace("HTTP_", "")
            print(f"엔카 조회 HTTP 오류 (상태코드: {status})")
            send_telegram(
                f"⚠️ [엔카 알리미 오류]\n"
                f"실제 브라우저(Playwright)로 접속했으나 차단되었습니다 (HTTP {status}).\n"
                f"해외 서버 IP 자체 차단 가능성이 높으므로 내 PC 로컬 실행 전환이 필요합니다."
            )
            sys.exit(1)
        print(f"엔카 조회 런타임 오류: {e}")
        sys.exit(1)
    except Exception as e:
        print(f"엔카 조회 중 예외 발생: {e}")
        sys.exit(1)

    if not os.path.exists(STATE_FILE):
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(current, f, ensure_ascii=False, indent=2)
        warn_msg = ""
        if total_count > len(current):
            warn_msg = f"\n⚠️ 주의: 전체 매물은 {total_count}대인데 현재 {len(current)}대만 수집되었습니다. API URL의 개수 파라미터를 늘려주세요."
        send_telegram(f"✅ [엔카 모니터링 시작]\n초기 매물 {len(current)}대를 기준선으로 저장했습니다.{warn_msg}")
        return

    with open(STATE_FILE, "r", encoding="utf-8") as f:
        previous = json.load(f)

    if len(previous) >= 3 and len(current) == 0 and total_count != 0:
        print("일시적 빈 응답 감지: 기존 state.json을 보호합니다.")
        return

    new_ids = set(current.keys()) - set(previous.keys())
    removed_ids = set(previous.keys()) - set(current.keys())
    common_ids = set(current.keys()) & set(previous.keys())

    price_changes = []
    for cid in common_ids:
        old_p = previous[cid]["price"]
        new_p = current[cid]["price"]
        if old_p != new_p:
            price_changes.append((cid, old_p, new_p))

    messages = []

    if new_ids:
        lines = ["🆕 [신규 매물 등록]"]
        for cid in sorted(new_ids):
            lines.append(format_car(current[cid]))
        messages.append("\n".join(lines))

    if price_changes:
        lines = ["💰 [매물 가격 변동]"]
        for cid, old_p, new_p in price_changes:
            diff = new_p - old_p
            direction = f"🔺+{diff:,}만원" if diff > 0 else f"🔻{diff:,}만원"
            car = current[cid]
            lines.append(
                f"• {car['title']}\n"
                f"  가격: {old_p:,}만원 → {new_p:,}만원 ({direction})\n"
                f"  연식: {car['year']} | 주행: {car['mileage']:,}km\n"
                f"  링크: {car['url']}"
            )
        messages.append("\n".join(lines))

    if removed_ids:
        lines = ["❌ [판매완료 또는 삭제]"]
        for cid in sorted(removed_ids):
            lines.append(format_car(previous[cid]))
        messages.append("\n".join(lines))

    if messages:
        send_telegram("\n\n".join(messages))
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(current, f, ensure_ascii=False, indent=2)
        print(f"변동 감지 완료: 신규 {len(new_ids)}, 가격변동 {len(price_changes)}, 삭제/판매 {len(removed_ids)}")
    else:
        print("변동 사항 없음")


if __name__ == "__main__":
    main()
