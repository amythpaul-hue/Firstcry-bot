import html
import json
import os
import random
import re
import sys
import time
from pathlib import Path
from typing import Optional
from urllib.parse import urljoin

import requests
from playwright.sync_api import sync_playwright

# ==================== CONFIGURATION ====================
# Leave these 3 lines untouched - GitHub Secrets fills them in automatically
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
SEND_TEST_ALERT = os.getenv("SEND_TEST_ALERT", "false").lower() == "true"

# 1. Your 6-digit Indian pincode
PINCODE = "110066"

# 2. Specific product URLs to watch for restocks / price drops
PRODUCT_URLS = ["https://www.firstcry.com/hot-wheels/hot-wheels-premium-2025-scuderia-ferrari-hp-16-1-64-scale-formula-1-die-cast-model-car/24961454/product-detail?ref2=fccor_cu_hot_wheels_pdp",
                "https://www.firstcry.com/hot-wheels/hot-wheels-premium-car-culture-2-pack-featuring-plymouth-duster-funny-car-and-the-65-mrecury-comet-cyclone-die-cast-free-wheel-models-black/25079680/product-detail",
                "https://www.firstcry.com/hot-wheels/hot-wheels-car-culture-team-transport-97-porsche-911-gt3-r992-with-fleet-flyer-transport-truck-in-light-green/24854850/product-detail",
                "https://www.firstcry.com/hot-wheels/hot-wheels-bmw-m3-wagon-die-cast-free-wheel-toy-car-blue-and-gold/24514773/product-detail",
                "https://www.firstcry.com/hot-wheels/hot-wheels-premium-oracle-red-bull-racing-formula-1-team-die-cast-car-multicolor/22592486/product-detail",
]

# 3. Search or category URLs to watch for fresh stock drops
CATEGORY_URLS = [
    "https://www.firstcry.com/hotwheels/5/0/113?sort=bestseller&q=as_hot%20wheels&asid=33241",
]

# 4. Deal Filters (leave INCLUDE_KEYWORDS empty [] to alert on everything)
INCLUDE_KEYWORDS = [
    "ferrari",
    "porsche",
    "mercedes",
    "nissan",
    "lamborghini",
    "aston",
    "audi",
    "formula",
]
MATCH_ALL_KEYWORDS = False  # False = match ANY keyword, True = match ALL keywords

# Words to ignore in FirstCry titles
EXCLUDE_KEYWORDS = [
    # "t-shirt",
    # "shorts",
]

# Maximum selling price in INR (set to None for no price limit)
MAX_PRICE_INR: Optional[float] = 1800.0
ALERT_IF_PRICE_UNKNOWN = False

STATE_FILE = Path("firstcry_state.json")


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("products", {})
                data.setdefault("categories", {})
                return data
        except json.JSONDecodeError:
            pass
    return {"products": {}, "categories": {}}


def save_state(state: dict) -> None:
    normalized = {
        "products": dict(sorted(state.get("products", {}).items())),
        "categories": {
            url: sorted(set(ids))
            for url, ids in sorted(state.get("categories", {}).items())
        },
    }
    STATE_FILE.write_text(
        json.dumps(normalized, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def send_telegram(message: str) -> None:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("[WARN] Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID. Message:\n", message)
        return

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message,
        "parse_mode": "HTML",
        "disable_web_page_preview": False,
    }
    try:
        resp = requests.post(url, json=payload, timeout=20)
        if not resp.ok:
            print(f"[ERROR] Telegram API error {resp.status_code}: {resp.text}")
    except Exception as exc:
        print(f"[ERROR] Failed sending Telegram alert: {exc}")


def format_inr(price: Optional[float]) -> str:
    if price is None:
        return "Price unavailable"
    if price.is_integer():
        return f"₹{int(price):,}"
    return f"₹{price:,.2f}"


def matches_filters(title: str, price: Optional[float]) -> tuple[bool, str]:
    title_lower = title.lower()

    for bad_kw in EXCLUDE_KEYWORDS:
        if bad_kw.strip() and bad_kw.strip().lower() in title_lower:
            return False, f"excluded keyword '{bad_kw}'"

    active_includes = [kw.strip().lower() for kw in INCLUDE_KEYWORDS if kw.strip()]
    if active_includes:
        if MATCH_ALL_KEYWORDS:
            if not all(kw in title_lower for kw in active_includes):
                return False, "did not match all include keywords"
        else:
            if not any(kw in title_lower for kw in active_includes):
                return False, "no include keyword matched"

    if price is None:
        if ALERT_IF_PRICE_UNKNOWN:
            return True, "matched (price unknown)"
        return False, "price could not be parsed"

    if MAX_PRICE_INR is not None and price > MAX_PRICE_INR:
        return False, f"exceeds cap {format_inr(MAX_PRICE_INR)}"

    return True, "matched"


def apply_pincode(page, pincode: str) -> bool:
    if not pincode:
        return False
    try:
        pin_trigger = page.locator(
            "#pincodetext, .pincode-text, [id*='pincode'], [class*='pincode']"
        ).first
        if pin_trigger.count() > 0:
            pin_trigger.click(timeout=3000)
            page.wait_for_timeout(800)

        pin_input = page.locator(
            "input[placeholder*='Pincode' i], input[id*='pincode' i], input[name*='pincode' i]"
        ).first
        if pin_input.count() > 0:
            pin_input.fill(pincode, timeout=3000)
            apply_btn = page.locator(
                "button:has-text('Apply'), a:has-text('Apply'), input[value*='Apply' i]"
            ).first
            if apply_btn.count() > 0:
                apply_btn.click(timeout=3000)
            else:
                pin_input.press("Enter")
            page.wait_for_timeout(1500)
            return True
    except Exception:
        pass
    return False


def check_product_stock(page, url: str) -> tuple[str, bool, Optional[float]]:
    page.goto(url, wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(2500)

    title = page.evaluate(
        """() => {
            const h1 = document.querySelector('h1');
            if (h1 && h1.innerText.trim()) return h1.innerText.trim();
            return document.title.split('|')[0].trim();
        }"""
    )

    body_text = page.evaluate("() => document.body ? document.body.innerText : ''")
    body_lower = body_text.lower()

    has_add_to_cart = page.evaluate(
        """() => {
            const btns = Array.from(document.querySelectorAll('button, a, div, span'));
            return btns.some(el => {
                const txt = (el.innerText || '').trim().toLowerCase();
                return txt === 'add to cart' || txt === 'buy now';
            });
        }"""
    )

    out_flags = ("out of stock", "sold out", "currently unavailable", "notify me")
    is_out = any(flag in body_lower for flag in out_flags)
    in_stock = bool(has_add_to_cart) and not is_out

    price_text = page.evaluate(
        """() => {
            const selectors = [
                '.prod-price', '.th-price', '[class*="sell-price"]',
                '[class*="final-price"]', '[id*="prod_price"]', '[class*="price"]'
            ];
            for (const sel of selectors) {
                const el = document.querySelector(sel);
                if (el && el.innerText && /(?:₹|rs\\.?)/i.test(el.innerText)) {
                    return el.innerText;
                }
            }
            return '';
        }"""
    )
    search_pool = price_text if price_text else body_text
    price_match = re.search(r"(?:₹|rs\.?)\s*([0-9,]+(?:\.[0-9]+)?)", search_pool, re.I)
    price = float(price_match.group(1).replace(",", "")) if price_match else None

    return title or url, in_stock, price


def run_cycle(state: dict) -> None:
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1366, "height": 768},
            locale="en-IN",
        )
        page = context.new_page()
        pincode_applied = False

        for url in PRODUCT_URLS:
            try:
                title, in_stock, price = check_product_stock(page, url)
                if not pincode_applied and PINCODE:
                    if apply_pincode(page, PINCODE):
                        pincode_applied = True
                        title, in_stock, price = check_product_stock(page, url)

                prev = state["products"].get(url, {})
                if isinstance(prev, bool):
                    prev = {"notified": prev}

                is_deal, reason = matches_filters(title, price)
                should_notify = in_stock and is_deal
                was_notified = prev.get("notified", False)

                if should_notify and not was_notified:
                    safe_title = html.escape(title)
                    msg = (
                        f"<b>Deal &amp; Restock Alert (FirstCry)</b>\n"
                        f"<b>Item:</b> {safe_title}\n"
                        f"<b>Price:</b> {format_inr(price)}\n"
                        f"<b>Pincode:</b> {PINCODE}\n"
                        f"<a href=\"{url}\">Buy on FirstCry</a>"
                    )
                    send_telegram(msg)
                    print(f"[ALERT] Deal matched: {title} ({format_inr(price)})")
                    state["products"][url] = {"notified": True, "last_price": price}
                else:
                    if not in_stock:
                        print(f"[INFO] OUT OF STOCK: {title}")
                        state["products"][url] = {"notified": False, "last_price": price}
                    elif not is_deal:
                        print(f"[SKIP] {title} ({format_inr(price)}) - {reason}")
                        state["products"][url] = {"notified": False, "last_price": price}
                    else:
                        print(f"[INFO] Already alerted: {title} ({format_inr(price)})")
                time.sleep(random.uniform(1.5, 3.5))
            except Exception as exc:
                print(f"[ERROR] Failed product check ({url}): {exc}")

        for url in CATEGORY_URLS:
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=45000)
                page.wait_for_timeout(3000)

                if not pincode_applied and PINCODE:
                    if apply_pincode(page, PINCODE):
                        pincode_applied = True
                        page.wait_for_timeout(1500)

                for _ in range(3):
                    page.mouse.wheel(0, 1800)
                    page.wait_for_timeout(1000)

                raw_items = page.evaluate(
                    """() => {
                        const seen = new Set();
                        const results = [];
                        let links = Array.from(document.querySelectorAll('a[href*="/product-detail"]'));
                        if (links.length === 0) {
                            links = Array.from(document.querySelectorAll('.list_block a[href], .li_inner_block a[href]'));
                        }
                        for (const a of links) {
                            if (!a.href || !a.href.startsWith('http')) continue;
                            const cleanUrl = a.href.split('?')[0];
                            if (!cleanUrl || seen.has(cleanUrl)) continue;
                            const card = a.closest('.list_block, .li_inner_block, [class*="list_block"], [class*="prod"], li, div') || a.parentElement;
                            const img = card ? card.querySelector('img[alt]') : null;
                            const title = (a.getAttribute('title') || (img && img.alt) || a.innerText || '').trim();
                            if (!title || title.length < 4) continue;
                            seen.add(cleanUrl);
                            const cardText = card ? card.innerText : a.innerText;
                            results.push({ id: cleanUrl, url: cleanUrl, title: title, text: cardText || '' });
                        }
                        return results;
                    }"""
                )

                items = []
                for raw in raw_items:
                    full_url = urljoin(url, raw["url"])
                    text_lower = raw["text"].lower()
                    in_stock = not any(
                        flag in text_lower for flag in ("out of stock", "sold out", "notify me")
                    )
                    price_match = re.search(r"(?:₹|rs\.?)\s*([0-9,]+(?:\.[0-9]+)?)", text_lower)
                    price = float(price_match.group(1).replace(",", "")) if price_match else None
                    items.append(
                        {
                            "id": full_url,
                            "url": full_url,
                            "title": raw["title"],
                            "price": price,
                            "in_stock": in_stock,
                        }
                    )

                if not items:
                    print(f"[WARN] No products parsed on category page: {url}")
                    continue

                first_time = url not in state["categories"]
                known_ids = set(state["categories"].get(url, []))
                state["categories"][url] = [item["id"] for item in items]

                if first_time:
                    print(f"[INIT] Indexed {len(items)} existing items for category: {url}")
                else:
                    new_items = [item for item in items if item["id"] not in known_ids]
                    if not new_items:
                        print(f"[INFO] Checked {len(items)} items (0 new) for category: {url}")
                    for item in new_items:
                        is_deal, reason = matches_filters(item["title"], item["price"])
                        if item["in_stock"] and is_deal:
                            safe_title = html.escape(item["title"])
                            msg = (
                                f"<b>New Arrival Alert (FirstCry)</b>\n"
                                f"<b>Item:</b> {safe_title}\n"
                                f"<b>Price:</b> {format_inr(item['price'])}\n"
                                f"<b>Pincode:</b> {PINCODE}\n"
                                f"<a href=\"{item['url']}\">Buy on FirstCry</a>"
                            )
                            send_telegram(msg)
                            print(f"[ALERT] New arrival matched: {item['title']} ({format_inr(item['price'])})")
                        else:
                            print(f"[SKIP] {item['title']} ({format_inr(item['price'])}) - {reason}")

                time.sleep(random.uniform(1.5, 3.5))
            except Exception as exc:
                print(f"[ERROR] Failed category check ({url}): {exc}")

        browser.close()


def main() -> None:
    if SEND_TEST_ALERT:
        cap_label = format_inr(MAX_PRICE_INR) if MAX_PRICE_INR is not None else "No cap"
        kw_label = ", ".join(INCLUDE_KEYWORDS) if INCLUDE_KEYWORDS else "All items"
        send_telegram(
            f"<b>FirstCry Bot Test Successful</b>\n"
            f"<b>Keywords:</b> {html.escape(kw_label)}\n"
            f"<b>Max Price:</b> {cap_label}"
        )

    if not PRODUCT_URLS and not CATEGORY_URLS:
        print("No URLs configured in PRODUCT_URLS or CATEGORY_URLS. Exiting.")
        sys.exit(0)

    state = load_state()
    run_cycle(state)
    save_state(state)
    print("Single check cycle completed.")


if __name__ == "__main__":
    main()
