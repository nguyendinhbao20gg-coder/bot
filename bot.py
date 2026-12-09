from collections import deque
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import threading
import time
from playwright.sync_api import Page, sync_playwright

ZALO_URL = "https://chat.zalo.me/"

SAMESITE_MAP = {
    "no_restriction": "None",
    "lax": "Lax",
    "strict": "Strict",
}

MENU_TEXT = (
    "📋 MENU LỆNH\n"
    "• ,menu — Xem danh sách lệnh\n"
    "• ,ping — Kiểm tra bot đang chạy 24/24"
)


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"OK")

    def log_message(self, format, *args):
        return


def start_health_server() -> None:
    port = int(os.environ.get("PORT", "10000"))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    print(f"[+] Health server chạy tại cổng {port}")


def normalize_cookies(raw_cookies: list[dict]) -> list[dict]:
    cleaned = []
    for c in raw_cookies:
        item = {
            "name": c["name"],
            "value": str(c["value"]),
            "domain": c["domain"],
            "path": c.get("path") or "/",
            "httpOnly": bool(c.get("httpOnly", False)),
            "secure": bool(c.get("secure", False)),
        }
        if isinstance(c.get("expirationDate"), (int, float)):
            item["expires"] = float(c["expirationDate"])

        raw_ss = c.get("sameSite")
        if isinstance(raw_ss, str):
            mapped = SAMESITE_MAP.get(raw_ss.lower())
            if mapped:
                item["sameSite"] = mapped
        cleaned.append(item)
    return cleaned


def find_chat_input(page: Page):
    selectors = [
        '#richInput[contenteditable="true"]',
        'div[id*="richInput"][contenteditable="true"]',
        'div[contenteditable="true"][data-translate-placeholder]',
        'div[contenteditable="true"]',
        'textarea',
    ]
    for sel in selectors:
        loc = page.locator(sel).last
        if loc.count() > 0 and loc.is_visible():
            return loc
    return None


def send_one_message(page: Page, text: str) -> bool:
    box = find_chat_input(page)
    if not box:
        return False

    box.click()
    page.keyboard.press("Control+A")
    page.keyboard.press("Backspace")
    lines = text.split("\n")
    for idx, line in enumerate(lines):
        if line:
            page.keyboard.insert_text(line)
        if idx < len(lines) - 1:
            page.keyboard.down("Shift")
            page.keyboard.press("Enter")
            page.keyboard.up("Shift")
    page.wait_for_timeout(120)
    page.keyboard.press("Enter")
    return True


def get_outgoing_messages(page: Page) -> list[tuple[str, str]]:
    """Quét tin nhắn do chính bạn gửi ra trên khung chat đang hiển thị."""
    return page.evaluate(
        """
        () => {
            const results = [];
            const viewportMid = window.innerWidth * 0.62;
            const candidates = document.querySelectorAll(
                "[data-id], .chat-item, .card--text, [class*='message-item']"
            );

            candidates.forEach((el, idx) => {
                const rect = el.getBoundingClientRect();
                if (!rect || rect.width === 0 || rect.height === 0) return;

                const cls = (el.className || "").toString();
                const isRightSide = rect.left > viewportMid || /\\bme\\b|outgoing|sender/i.test(cls);
                if (!isRightSide) return;

                const textNode = el.querySelector(".text, [data-component='text'], span") || el;
                const text = (textNode.innerText || "").trim();
                if (!text) return;

                const msgId = el.getAttribute("data-id") || `${Math.round(rect.top)}_${idx}_${text.slice(0, 30)}`;
                results.push([msgId, text]);
            });

            return results;
        }
        """
    )


def handle_command(page: Page, raw_text: str) -> None:
    cmd = raw_text.strip()
    if cmd == ",menu":
        if send_one_message(page, MENU_TEXT):
            print("[+] Đã gửi ,menu")
    elif cmd == ",ping":
        if send_one_message(page, "pong! Zalo bot đang chạy."):
            print("[+] Đã phản hồi ,ping")


def main():
    raw_json = os.environ.get("ZALO_COOKIES_JSON", "").strip()
    if not raw_json:
        raise RuntimeError("Thiếu biến môi trường ZALO_COOKIES_JSON")

    cookies = normalize_cookies(json.loads(raw_json))
    start_health_server()

    seen_ids: set[str] = set()
    recent_queue: deque[str] = deque(maxlen=500)
    initialized = False

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=[
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-blink-features=AutomationControlled",
            ],
        )
        context = browser.new_context(
            viewport={"width": 1280, "height": 800},
            locale="vi-VN",
        )
        context.add_cookies(cookies)

        page = context.new_page()
        page.goto(ZALO_URL, wait_until="domcontentloaded")
        page.wait_for_timeout(6000)

        has_chat_list = (
            page.locator("#conversationList, [id*='conversation'], [class*='conv-item']").count() > 0
        )
        if not has_chat_list or "id.zalo.me" in page.url:
            print("[!] Chưa vào được danh sách chat Zalo. Kiểm tra lại ZALO_COOKIES_JSON.")
        else:
            print(f"[+] Đã sẵn sàng tại: {page.url}")

        while True:
            try:
                if "id.zalo.me" in page.url:
                    print("[!] Phiên đăng nhập bị thoát, cần cập nhật ZALO_COOKIES_JSON.")
                    time.sleep(30)
                    continue

                msgs = get_outgoing_messages(page)
                if not initialized:
                    for msg_id, _ in msgs:
                        if msg_id not in seen_ids:
                            seen_ids.add(msg_id)
                            recent_queue.append(msg_id)
                    initialized = True
                else:
                    for msg_id, text in msgs:
                        if msg_id in seen_ids:
                            continue
                        if len(recent_queue) == recent_queue.maxlen:
                            oldest = recent_queue.popleft()
                            seen_ids.discard(oldest)
                        seen_ids.add(msg_id)
                        recent_queue.append(msg_id)

                        if text.strip().startswith(","):
                            handle_command(page, text)
            except Exception as exc:
                print(f"[!] Lỗi vòng lặp: {exc}")

            time.sleep(1.2)


if __name__ == "__main__":
    main()
