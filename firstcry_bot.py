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

# ===================== CONFIGURATION =====================
# Leave these 3 lines untouched — GitHub Secrets fills them in automatically
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
SEND_TEST_ALERT = os.getenv("SEND_TEST_ALERT", "false").lower() == "true"

# 1. Your 6-digit Indian pincode
PINCODE = "110066"

# 2. Specific product URLs to watch for restocks / price drops
PRODUCT_URLS = [ 
                # "https://www.firstcry.com/hot-wheels/product-slug/12345678/product-detail",
]

# 3. Search or category URLs to watch for fresh stock drops
CATEGORY_URLS = ["https://www.firstcry.com/hotwheels/5/0/113?sort=bestseller&q=as_hot%20wheels&asid=33241"]

# 4. Deal Filters (leave INCLUDE_KEYWORDS empty [] to alert on everything)
INCLUDE_KEYWORDS = [ "ferrari","porsche","mercedes","nissan","Lamborghini","aston","audi","formula", "hot wheels"] 
MATCH_ALL_KEYWORDS = False  # False = match ANY keyword, True = match ALL keywords

# Words to ignore in firstcry_bot.py titles
EXCLUDE_KEYWORDS = [
    # "t-shirt",
    # "shorts",
] 

# Maximum selling price in INR (set to None for no price limit)
MAX_PRICE_INR: Optional[float] = 1800.0
ALERT_IF_PRICE_UNKNOWN = False

STATE_FILE = Path("firstcry_state.json")
# =========================================================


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
        resp = requests.post(url, json=payload, timeout=15)
        resp.raise_for_status()
    except requests.RequestException as exc:
        print(f"[ERROR] Telegram send failed: {exc}")


def parse_inr_amount(text: Optional[str]) -> Optional[float]:
    if not text:
        return None
    cleaned = text.replace("\xa0", " ").strip()
    currency_match = re.search(
        r"(?:₹|Rs\.?|INR)\s*([\d,]+(?:\.\d{1,2})?)", cleaned, re.IGNORECASE
    )
    if currency_match:
        return float(currency_match.group(1).replace(",", ""))

    num_match = re.search(r"\b(\d{1,3}(?:,\d{2,3})+|\d{2,6})(?:\.\d{1,2})?\b", cleaned)
    if num_match:
        val = float(num_match.group(0).replace(",", ""))
        if 1 <= val <= 500000:
            return val
    return None


def format_inr(price: Optional[float]) -> str:
    if price is None:
        return "Price unavailable"
    return f"₹{price:,.0f}" if price.is_integer() else f"₹{price:,.2f}"


def matches_filters(title: str, price: Optional[float]) -> tuple[bool, str]:
    lower_title = title.lower()

    for bad_kw in EXCLUDE_KEYWORDS:
        if bad_kw.strip() and bad_kw.lower() in lower_title:
            return False, f"excluded keyword '{bad_kw}'"

    active_includes = [kw.strip() for kw in INCLUDE_KEYWORDS if kw.strip()]
    if active_includes:
        hits = [kw for kw in active_includes if kw.lower() in lower_title]
        if MATCH_ALL_KEYWORDS and len(hits) < len(active_includes):
            return False, "did not match all required keywords"
        if not MATCH_ALL_KEYWORDS and not hits:
            return False, "no include keyword matched"

    if MAX_PRICE_INR is not None:
        if price is None:
            if not ALERT_IF_PRICE_UNKNOWN:
                return False, "price could not be parsed"
        elif price > MAX_PRICE_INR:
            return False, f"{format_inr(price)} exceeds cap {format_inr(MAX_PRICE_INR)}"

    return True, "matched"


def apply_pincode(page, pincode: str) -> None:
    if not pincode:
        return
    try:
        pin_input = page.locator(
            'input[placeholder*="Pincode" i], input[id*="pin" i], input[name*="pin" i]'
        ).first
        if pin_input.is_visible(timeout=2500):
            pin_input.fill(pincode)
            check_btn = page.locator(
                'button:has-text("Check"), span:has-text("Check"), a:has-text("Check")'
            ).first
            if check_btn.is_visible(timeout=1500):
                check_btn.click()
                page.wait_for_timeout(2000)
    except Exception:
        pass


def extract_json_ld_details(page) -> tuple[Optional[bool], Optional[float]]:
    in_stock: Optional[bool] = None
    price: Optional[float] = None

    scripts = page.locator('script[type="application/ld+json"]').all_inner_texts()
    for raw in scripts:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue

        nodes = data if isinstance(data, list) else [data]
        expanded = []
        for node in nodes:
            if isinstance(node, dict) and isinstance(node.get("@graph"), list):
                expanded.extend(node["@graph"])
            else:
                expanded.append(node)

        for node in expanded:
            if not isinstance(node, dict):
                continue
            offers = node.get("offers")
            if not offers:
                continue
            offer_list = offers if isinstance(offers, list) else [offers]
            for offer in offer_list:
                if not isinstance(offer, dict):
                    continue
                avail = str(offer.get("availability", ""))
                if "OutOfStock" in avail:
                    in_stock = False
                elif "InStock" in avail and in_stock is None:
                    in_stock = True

                raw_price = offer.get("price") or offer.get("lowPrice")
                if raw_price is not None and price is None:
                    try:
                        price = float(str(raw_price).replace(",", ""))
                    except ValueError:
                        pass

    return in_stock, price


def extract_product_page_price(page) -> Optional[float]:
    raw = page.evaluate(
        """() => {
            const selectors = [
                '#prod_price',
                '.prod-price',
                'span.r1',
                '[data-price]',
                '[class*="prod-price"]',
                '[class*="selling-price"]'
            ];
            for (const sel of selectors) {
                for (const el of document.querySelectorAll(sel)) {
                    const cls = (el.className || '').toString().toLowerCase();
                    const txt = (el.innerText || el.getAttribute('data-price') || '').trim();
                    if (!txt) continue;
                    if (cls.includes('mrp') || cls.includes('club') || cls.includes('strike')) continue;
                    if (el.closest('del, s, [class*="club" i], [class*="mrp" i]')) continue;
                    return txt;
                }
            }
            return null;
        }"""
    )
    return parse_inr_amount(raw)


def check_product_stock(page, url: str) -> tuple[str, bool, Optional[float]]:
    page.goto(url, wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(3000)
    apply_pincode(page, PINCODE)

    title_el = page.locator("h1").first
    title = title_el.inner_text().strip() if title_el.count() else page.title().strip()

    ld_stock, ld_price = extract_json_ld_details(page)
    price = ld_price if ld_price is not None else extract_product_page_price(page)

    body_upper = page.locator("body").inner_text().upper()
    out_signals = (
        "OUT OF STOCK",
        "NOTIFY ME",
        "CURRENTLY UNAVAILABLE",
        "SOLD OUT",
        "NOT DELIVERABLE",
    )

    if any(signal in body_upper for signal in out_signals):
        return title, False, price

    if ld_stock is not None:
        return title, ld_stock, price

    add_to_cart = page.locator("text=/ADD TO CART|BUY NOW/i").first
    return title, add_to_cart.is_visible(timeout=2000), price


def extract_product_id(href: str) -> str:
    match = re.search(r"/(\d+)/product-detail", href)
    return match.group(1) if match else href


def check_category_listings(page, url: str) -> dict[str, dict]:
    page.goto(url, wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(3500)
    page.mouse.wheel(0, 1800)
    page.wait_for_timeout(1500)

    raw_items = page.evaluate(
        """() => {
            const results = [];
            const links = document.querySelectorAll('a[href*="product-detail"]');
            for (const link of links) {
                const href = link.getAttribute('href');
                if (!href) continue;

                const card = link.closest('.list_block, [class*="list_block"], [class*="product-card"], li')
                    || link.parentElement?.parentElement;

                const imgAlt = link.querySelector('img')?.getAttribute('alt') || '';
                const titleEl = card?.querySelector('[class*="li_txt1"], [class*="title"], h2, h3');
                const title = (
                    link.getAttribute('title')
                    || titleEl?.innerText
                    || link.innerText
                    || imgAlt
                ).trim();

                let priceText = null;
                if (card) {
                    const priceNode = card.querySelector(
                        '.r1, [class*="rupee"] .r1, [class*="price"] .r1, [data-price]'
                    );
                    if (priceNode && !priceNode.closest('del, s, [class*="club" i], [class*="mrp" i]')) {
                        priceText = (priceNode.innerText || priceNode.getAttribute('data-price') || '').trim();
                    }
                    if (!priceText) {
                        const clone = card.cloneNode(true);
                        clone.querySelectorAll(
                            'del, s, [class*="mrp" i], [class*="club" i], [class*="off" i], [class*="save" i]'
                        ).forEach(n => n.remove());
                        priceText = clone.innerText;
                    }
                }

                results.push({ href, title, priceText });
            }
            return results;
        }"""
    )

    found: dict[str, dict] = {}
    for entry in raw_items:
        full_url = urljoin("https://www.firstcry.com", entry["href"].split("?")[0])
        prod_id = extract_product_id(full_url)
        title = " ".join((entry.get("title") or "").split())[:140]
        price = parse_inr_amount(entry.get("priceText"))

        if prod_id in found:
            if not found[prod_id]["title"] or found[prod_id]["title"].startswith("Product "):
                if title:
                    found[prod_id]["title"] = title
            if found[prod_id]["price"] is None and price is not None:
                found[prod_id]["price"] = price
            continue

        found[prod_id] = {
            "title": title or f"Product {prod_id}",
            "url": full_url,
            "price": price,
        }

    return found
  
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

        for url in PRODUCT_URLS:
            try:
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
                page.mouse.wheel(0, 1800)
                page.wait_for_timeout(1500)

                raw_items = page.evaluate(
                    """() => {
                        const seen = new Set();
                        const results = [];
                        const links = document.querySelectorAll('a[href*="/product-detail"]');
                        for (const a of links) {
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
                    text_lower = raw["text"].lower()
                    in_stock = not any(
                        flag in text_lower for flag in ("out of stock", "sold out", "notify me")
                    )
                    price_match = re.search(r"(?:₹|rs\.?)\s*([0-9,]+(?:\.[0-9]+)?)", text_lower)
                    price = float(price_match.group(1).replace(",", "")) if price_match else None
                    items.append(
                        {
                            "id": raw["id"],
                            "url": raw["url"],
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
