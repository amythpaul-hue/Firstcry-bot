"""FirstCry restock-only alerts: nine exact Hot Wheels listings."""
import html
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

TELEGRAM_BOT_TOKEN = os.getenv('TELEGRAM_BOT_TOKEN', '').strip()
TELEGRAM_CHAT_ID = os.getenv('TELEGRAM_CHAT_ID', '').strip()
SEND_TEST_ALERT = os.getenv('SEND_TEST_ALERT', 'false').lower() == 'true'
DRY_RUN = os.getenv('DRY_RUN', 'false').lower() == 'true'
PINCODE = '110066'
PRODUCTS = {
    '25045161': {
        'name': 'Black Nissan Skyline GT-R (BNR34) — HW J-Imports 199/250',
        'url': 'https://www.firstcry.com/hot-wheels/hot-wheels-nissan-skyline-gt-rbnr34-die-cast-car-from-hw-j-importss-series-199-250-black/25045161/product-detail',
        'tokens': ('hotwheels', 'nissanskyline', 'bnr34', 'black'),
    },
    '25045656': {
        'name': 'Cyan Porsche 911 GT3 RS — HW Fan Driven 4/250',
        'url': 'https://www.firstcry.com/hot-wheels/hot-wheels-porsche-911-gt3-rs-die-cast-model-cyan/25045656/product-detail',
        'tokens': ('hotwheels', 'porsche911', 'gt3rs', 'cyan'),
    },
}
PRODUCTS.update({
    '23075648': {
        'name': 'Black Ferrari SF90 Stradale — 41/250',
        'url': 'https://www.firstcry.com/hot-wheels/hot-wheels-ferrari-sf90-stradale-41-250-die-cast-toy-car-black/23075648/product-detail',
        'tokens': ('hotwheels', 'ferrarisf90stradale', 'black'),
    },
    '24776061': {
        'name': 'Black Nissan Skyline HT 2000GT-X — 244/250',
        'url': 'https://www.firstcry.com/hot-wheels/hot-wheels-nissan-skyline-ht-2000gt-x-244-250-toy-car-black/24776061/product-detail',
        'tokens': ('hotwheels', 'nissanskylineht2000gtx', 'black'),
    },
    '25052440': {
        'name': 'Red Ferrari 308 GTS — Ferrari Series 33/250',
        'url': 'https://www.firstcry.com/hot-wheels/hot-wheels-ferrari-308-gts-die-cast-carferrari-series-33-250-red/25052440/product-detail',
        'tokens': ('hotwheels', 'ferrari308gts', 'red'),
    },
    '25052763': {
        'name': 'Black Ford GT40 — Mid Engines 21/250',
        'url': 'https://www.firstcry.com/hot-wheels/hot-wheels-ford-gt40-die-cast-car-mid-engines-series-21-250-black/25052763/product-detail',
        'tokens': ('hotwheels', 'fordgt40', 'black'),
    },
    '25053204': {
        'name': 'Black BMW M4 GT3 — HW Starting Grid 73/250',
        'url': 'https://www.firstcry.com/hot-wheels/hot-wheels-bmw-m4-gt3-die-cast-car-hw-starting-grid-73-250-black/25053204/product-detail',
        'tokens': ('hotwheels', 'bmwm4gt3', 'black'),
    },
    '25079675': {
        'name': 'White McLaren Premium Car Culture 2-Pack',
        'url': 'https://www.firstcry.com/hot-wheels/hot-wheels-premium-car-culture-mclaren-2-pack-die-cast-free-wheel-models-white/25079675/product-detail',
        'tokens': ('hotwheels', 'mclaren', '2pack', 'white'),
    },
    '25079681': {
        'name': 'Premium Car Culture Cyberpunk 2077 2-Pack Porsche 930 and Quadra Turbo-R V-Tech',
        'url': 'https://www.firstcry.com/hot-wheels/hot-wheels-premium-car-culture-cyberpunk-2077-2-pack-die-cast-models-of-the-porsche-930-and-quadra-turbo-r-v-tech-die-cast-free-wheel-models-golden/25079681/product-detail',
        'tokens': ('hotwheels', 'cyberpunk2077', '2pack', 'porsche930', 'quadra', 'golden'),
    },
})
# No category feeds, price-change alerts, alternate colours, or other listings.
STATE_FILE = Path('firstcry_state.json')
STATE_KEY = 'two_target_restocks_v1'
IN, OUT, UNKNOWN = 'in', 'out', 'unknown'


def normal(text):
    return re.sub(r'[^a-z0-9]', '', (text or '').lower())


def url_matches(url, product_id):
    u = urlsplit(url)
    return u.scheme == 'https' and u.hostname in ('firstcry.com', 'www.firstcry.com') and bool(re.search(r'/' + re.escape(product_id) + r'/product-detail/?$', u.path))


def title_matches(title, product_id):
    return all(v in normal(title) for v in PRODUCTS[product_id]['tokens'])


def classify(product_id, observed):
    """Never identify stock on a different product, generic shell or conflict."""
    if not url_matches(observed.get('url', ''), product_id):
        return UNKNOWN
    if not title_matches(observed.get('name', ''), product_id):
        return UNKNOWN
    av = (observed.get('availability') or '').lower().rsplit('/', 1)[-1]
    schema_in = av in {'instock', 'limitedavailability'}
    schema_out = av in {'outofstock', 'soldout', 'discontinued', 'preorder', 'backorder'}
    positive = bool(observed.get('buy')) or schema_in
    negative = (bool(observed.get('out')) or schema_out) and not (product_id == '25045161' and schema_in)  # Skyline stock-only alerts
    if positive == negative:
        return UNKNOWN
    return IN if positive else OUT


def read_state(path=STATE_FILE):
    state = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    if not isinstance(state, dict) or not isinstance(state.get(STATE_KEY, {}), dict):
        raise ValueError('Invalid state file; restore the existing backup')
    state.setdefault(STATE_KEY, {})
    return state


def write_state(state, path=STATE_FILE):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    tmp.replace(path)


def send_telegram(message):
    if DRY_RUN:
        print('[DRY RUN] Would send:', message)
        return True
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print('[ERROR] Telegram credentials are missing')
        return False
    import requests
    try:
        resp = requests.post(f'https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage',
            json={'chat_id': TELEGRAM_CHAT_ID, 'text': message, 'parse_mode': 'HTML',
                  'disable_web_page_preview': True}, timeout=15)
        if resp.ok and resp.json().get('ok') is True:
            return True
        print(f'[ERROR] Telegram rejected alert (HTTP {resp.status_code})')
    except Exception as exc:
        # Exception text may contain the bot token; do not log it.
        print(f'[ERROR] Telegram request failed: {type(exc).__name__}')
    return False


def observe(records, product_id, stock, price=None, send=None):
    """In-stock now or a confirmed restock alerts once; unknown preserves state."""
    if product_id not in PRODUCTS:
        raise ValueError('Product is not on the nine-item allowlist')
    if stock not in {IN, OUT, UNKNOWN}:
        raise ValueError('Invalid stock status')
    if stock == UNKNOWN:
        print(f'[WARN] {product_id}: stock unconfirmed; state preserved')
        return False
    prev = records.get(product_id, {})
    if stock == OUT:
        records[product_id] = {'stock': OUT, 'notified': False}
        print(f'[INFO] {product_id}: out of stock')
        return True
    if prev.get('stock') == IN and prev.get('notified'):
        print(f'[INFO] {product_id}: in stock, already alerted')
        return True
    target = PRODUCTS[product_id]
    label = 'RESTOCK ALERT' if prev.get('stock') == OUT or prev.get('pending_restock') else 'IN STOCK ALERT'
    message = (f'🚨 <b>{label} — FirstCry</b>\n{html.escape(target["name"])}\n'
               f'Price: {html.escape(str(price)) if price else "Not confirmed"}\n'
               f'Stock alert only; delivery to PIN {html.escape(PINCODE)} may be unavailable.\n'
               f'<a href="{html.escape(target["url"], quote=True)}">Open product on FirstCry</a>')
    delivered = (send or send_telegram)(message)
    records[product_id] = {'stock': IN, 'notified': delivered,
                           'pending_restock': not delivered and label == 'RESTOCK ALERT'}
    print(f'[{"ALERT" if delivered else "ERROR"}] {product_id}: {"sent" if delivered else "pending retry"}')
    return delivered


# Read structured Product offers or visible controls near the matching product
# heading, not the generic cart/shortlist controls elsewhere on FirstCry.
DETAIL_JS = r'''(tokens) => {
 const norm = s => (s||'').toLowerCase().replace(/[^a-z0-9]/g,'');
 const match = s => tokens.every(t=>norm(s).includes(t));
 const visible = e => !!e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden';
 const text = e => (e.innerText || e.value || e.getAttribute('aria-label') || '').trim();
 let product = null;
 function visit(x) { if (!x || typeof x !== 'object') return;
  if ((x['@type']==='Product' || (Array.isArray(x['@type']) && x['@type'].includes('Product'))) && match(x.name)) product=x;
  if(!product) for(const v of Object.values(x)) visit(v);
 }
 for(const s of document.querySelectorAll('script[type="application/ld+json"]')) {try{visit(JSON.parse(s.textContent));}catch{} if(product)break;}
 const heading=[...document.querySelectorAll('h1,h2,[itemprop="name"],.prod-name,.product-name,[class*="prodname"]')].find(e=>visible(e)&&match(text(e)));
 const offers=product && product.offers;
 const offer=Array.isArray(offers)?(offers.length===1?offers[0]:null):offers;
 let buy=false,out=false,price=offer&&offer.price!=null?'₹'+offer.price:null;
 if(heading) {
  let area=heading.parentElement;
  for(let depth=0; area && area!==document.body && depth<6; depth++,area=area.parentElement){
   const actions=[...area.querySelectorAll('button,a,[role="button"],input[type="button"],div,span')].filter(e=>visible(e)&&(!e.children.length||e.matches('button,a,[role="button"],input[type="button"]')));
   const outActions=actions.filter(e=>/^(out of stock|sold out|currently unavailable|notify me|not in stock)$/i.test(text(e)));
   const buyActions=actions.filter(e=>/^(add to cart|add to bag|buy now)$/i.test(text(e))&&!e.disabled&&e.getAttribute('aria-disabled')!=='true'&&!/disabled/i.test(e.className||''));
   if(outActions.length||buyActions.length){out=!!outActions.length;buy=!!buyActions.length;
    if(!price){const pr=area.querySelector('[itemprop="price"],.prod-price,.th-price,[class*="sell-price"],[class*="final-price"]'); if(pr)price=pr.innerText||pr.getAttribute('content');}
    break;
   }
  }
 }
 return {url:location.href,name:(heading&&text(heading))||(product&&product.name)||'',availability:offer&&offer.availability,buy,out,price};
}'''


class SiteBlocked(RuntimeError): pass


def open_product(page, target):
    response = page.goto(target['url'], wait_until='domcontentloaded', timeout=25000)
    if response and response.status in (401,403,429):
        raise SiteBlocked(f'FirstCry HTTP {response.status}; stopping this run')
    if response and response.status >= 400:
        raise RuntimeError(f'FirstCry HTTP {response.status}')
    if any(t in page.title().lower() for t in ('access denied','captcha','verify you are human')):
        raise SiteBlocked('FirstCry access challenge; stopping this run')


def set_pin(page):
    if not PINCODE: return
    try:
        trigger = page.locator('#pincodetext, .pincode-text, [id*="pincode"], [class*="pincode"]').first
        if trigger.count() and trigger.is_visible(): trigger.click(timeout=2000)
        field = page.locator('input[placeholder*="Pincode" i]:visible,input[id*="pincode" i]:visible,input[name*="pincode" i]:visible').first
        if field.count():
            field.fill(PINCODE,timeout=2000)
            apply = page.locator('button:has-text("Apply"):visible,a:has-text("Apply"):visible,button:has-text("Check"):visible').first
            if apply.count(): apply.click(timeout=2000)
            else: field.press('Enter')
            page.wait_for_timeout(1500)
            print('[INFO] PIN submitted; delivery still requires confirmation')
            return
    except Exception: pass
    print('[WARN] Could not verify PIN; alert is not a delivery promise')



def unknown_reason(product_id, observed):
    # Report only public product evidence, not page HTML, cookies or tokens.
    if not url_matches(observed.get('url', ''), product_id):
        return 'Product URL did not match expected ID; may have redirected'
    name = observed.get('name', '')
    if not name:
        return 'Exact product heading/structured Product record not found'
    if not title_matches(name, product_id):
        return 'Product title did not match exact expected variant'
    av = (observed.get('availability') or '').lower().rsplit('/', 1)[-1]
    schema_in = av in {'instock', 'limitedavailability'}
    schema_out = av in {'outofstock', 'soldout', 'discontinued', 'preorder', 'backorder'}
    buy, out = bool(observed.get('buy')), bool(observed.get('out'))
    positive, negative = buy or schema_in, out or schema_out
    category = ('contradictory stock signals' if positive and negative
                else 'no recognized stock signal')
    schema = av if schema_in or schema_out else 'missing/unrecognized'
    return f'{category}; buy_control={buy}; out_control={out}; structured_availability={schema}'

def check_stock(page, product_id, initial=False):
    target = PRODUCTS[product_id]
    open_product(page,target)
    if initial: set_pin(page)
    observed = {}
    # Wait for actual product data; FirstCry can initially render a generic shell.
    for attempt in range(20):
        observed = page.evaluate(DETAIL_JS,list(target['tokens']))
        status = classify(product_id,observed)
        if status != UNKNOWN:
            return status, observed.get('price')
        if attempt < 19:
            page.wait_for_timeout(1000)
    print(f'[DIAGNOSTIC] {product_id}: {unknown_reason(product_id, observed)}')
    return UNKNOWN, None


def cycle(state):
    from playwright.sync_api import sync_playwright
    ok = True
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(locale='en-IN',viewport={'width':1366,'height':768})
        page = context.new_page()
        try:
            for index, product_id in enumerate(PRODUCTS):
                try:
                    stock, price = check_stock(page,product_id,initial=index==0)
                    if not observe(state[STATE_KEY],product_id,stock,price): ok=False
                except SiteBlocked as exc:
                    print(f'[ERROR] {exc}'); ok=False; break
                except Exception as exc:
                    print(f'[ERROR] {product_id}: {type(exc).__name__}: {exc}');ok=False
        finally:
            browser.close()
    return ok


def main():
    if SEND_TEST_ALERT:
        return 0 if send_telegram('✅ <b>FirstCry nine-listing tracker test</b>\nNine exact Hot Wheels listings') else 1
    if not DRY_RUN and not (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID):
        print('[ERROR] Configure GitHub Telegram secrets'); return 1
    state=read_state()
    try: ok=cycle(state)
    finally:
        if not DRY_RUN: write_state(state)
    return 0 if ok else 1


if __name__=='__main__': sys.exit(main())
