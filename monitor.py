import json
import os
import sys
import requests
from playwright.sync_api import sync_playwright

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
ENCAR_API_URL = os.environ.get("ENCAR_API_URL", "").strip()
STATE_FILE = "state.json"


def send_telegram(message: str):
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
            # 1) 엔카 메인 페이지 접속 및 쿠키 확보
            main_resp = page.goto(
                "https://www.encar.com/",
                wait_until="domcontentloaded",
                timeout=30000,
            )
            print(f"엔카 메인 응답코드: {main_resp.status if main_resp else 'None'}")
            page.wait_for_timeout(3000)

            # 2) 엔카 페이지 내부에서 실제 사이트처럼 fetch로 JSON API 호출
            result = page.evaluate(
                """async (url) => {
                    let lastErr = '';
                    for (const cred of ['include', 'omit']) {
                        try {
                            const resp = await fetch(url, {
                                method: 'GET',
                                credentials: cred,
                                headers: { 'Accept': 'application/json, text/plain, */*' }
                            });
                            const text = await resp.text();
                            return { status: resp.status, fullText: text };
                        } catch (err) {
                            lastErr = String(err);
                        }
                    }
                    return { status: -1, error: lastErr };
                }""",
                ENCAR_API_URL,
            )

            # 브라우저 fetch가 CORS 등으로 막히면 쿠키 공유 context.request로 재시도
            if result.get("status") == -1:
                print(f"fetch 재시도({result.get('error')}) -> context.request 사용")
                api_resp = context.request.get(
                    ENCAR_API_URL,
                    headers={
                        "Accept": "application/json, text/plain, */*",
                        "Referer": "https://www.encar.com/",
                        "Origin": "https://www.encar.com",
                    },
                    timeout=30000,
                )
                status = api_resp.status
                full_text = api_resp.text()
            else:
                status = result["status"]
                full_text = result.get("fullText", "")

            if status != 200:
                print(f"API 응답코드: {status}")
                print(f"응답 본문 앞부분: {full_text[:300]}")
                raise RuntimeError(f"HTTP_{status}")

            data = json.loads(full_text)
        finally:
            browser.close()

    if "SearchResults" not in data:
        raise ValueError("응답 JSON에 SearchResults 키가 없습니다. API URL을 확인하세요.")

    listings = {}
    for car in data.get("SearchResults", []):
        car_id = str(car.get("Id", "")).strip()
        if not car_id:
            continue

        try:
            price = int(float(car.get("Price", 0)))
        except (TypeError, ValueError):
            price = 0

        try:
            mileage = int(float(car.get("Mileage", 0)))
        except (TypeError, ValueError):
            mileage = 0

        form_year = str(car.get("FormYear") or "").strip()
        year_month = (
            str(int(car["Year"]))
            if isinstance(car.get("Year"), (int, float))
            else str(car.get("Year", ""))
        )
        year_display = (
            f"{form_year}년형({year_month})"
            if form_year and year_month
            else (form_year or year_month or "연식미상")
        )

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
        print("오류: 환경변수가 누락되었습니다.")
        sys.exit(1)

    try:
        current, total_count = fetch_encar_listings()
    except RuntimeError as e:
        err_str = str(e)
        if err_str.startswith("HTTP_"):
            status = err_str.replace("HTTP_", "")
            send_telegram(
                f"⚠️ [엔카 알리미 오류]\n"
                f"API 응답 실패 (HTTP {status}).\n"
                f"GitHub Actions 로그에서 '엔카 메인 응답코드'와 '응답 본문 앞부분'을 확인하세요."
            )
            sys.exit(1)
        print(f"런타임 오류: {e}")
        sys.exit(1)
    except Exception as e:
        print(f"예외 발생: {e}")
        sys.exit(1)

    if not os.path.exists(STATE_FILE):
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(current, f, ensure_ascii=False, indent=2)
        warn_msg = ""
        if total_count > len(current):
            warn_msg = f"\n⚠️ 전체 매물은 {total_count}대인데 {len(current)}대만 수집되었습니다."
        send_telegram(f"✅ [엔카 모니터링 시작]\n초기 매물 {len(current)}대를 기준선으로 저장했습니다.{warn_msg}")
        return

    with open(STATE_FILE, "r", encoding="utf-8") as f:
        previous = json.load(f)

    if len(previous) >= 3 and len(current) == 0 and total_count != 0:
        print("일시적 빈 응답 감지: 기존 state.json 보호")
        return

    new_ids = set(current.keys()) - set(previous.keys())
    removed_ids = set(previous.keys()) - set(current.keys())
    common_ids = set(current.keys()) & set(previous.keys())

    price_changes = [
        (cid, previous[cid]["price"], current[cid]["price"])
        for cid in common_ids
        if previous[cid]["price"] != current[cid]["price"]
    ]

    messages = []
    if new_ids:
        lines = ["🆕 [신규 매물 등록]"] + [format_car(current[cid]) for cid in sorted(new_ids)]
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
        lines = ["❌ [판매완료 또는 삭제]"] + [format_car(previous[cid]) for cid in sorted(removed_ids)]
        messages.append("\n".join(lines))

    if messages:
        send_telegram("\n\n".join(messages))
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(current, f, ensure_ascii=False, indent=2)
        print(f"변동 감지: 신규 {len(new_ids)}, 가격변동 {len(price_changes)}, 삭제/판매 {len(removed_ids)}")
    else:
        print("변동 사항 없음")


if __name__ == "__main__":
    main()
