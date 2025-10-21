# vyžaduje: pip install playwright
# a pak jednou spustit: python3 -m playwright install

from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout
import time, random, json, csv, os, datetime

# ---------- CONFIG ----------
BASE_URL = "https://www.nextrealityjankubesapartneri.cz/nabidka-nemovitosti?paginator-set=pa%3A1%3Bipp%3A193"

max_offers = 10                # 0 = bez limitu (všechny)
max_runtime_seconds = 60 * 10  # maximální běh (10 minut)
delay_between_details = 0.8    # pauza mezi detaily (s jitter)
BATCH_SIZE = 3                 # kolik detailů zpracovat paralelně

user_agent = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36"
proxy = None  # např. "http://user:pass@proxy:port"

SAVE_DIR = "/Users/katzithebeast/Desktop/python"
os.makedirs(SAVE_DIR, exist_ok=True)
# -----------------------------

def jitt(s: float) -> float:
    return s + random.uniform(0, s * 0.5)

def polite_sleep(s: float):
    time.sleep(jitt(s))

def pair_lines_to_dict(lines):
    d, buf = {}, []
    for s in lines or []:
        s = (s or "").strip()
        if not s:
            continue
        if s.lower() in {"zobrazit více", "stáhnout pdf"}:
            continue
        buf.append(s)
        if len(buf) == 2:
            k, v = buf
            if k and v and len(k) < 80:
                d[k] = v
            buf = []
    return d

def extract_section_pairs_by_heading(page, heading_text: str):
    try:
        loc = page.locator(
            'xpath=//*[self::h2 or self::h3 or self::h4][contains(normalize-space(.), "{}")]'
            .format(heading_text)
        ).first
        if loc.count() == 0:
            return {}
        h = loc.element_handle()
        if not h:
            return {}
        lines = page.evaluate("""
        (heading) => {
          const isHeading = el => el && /^H[2-4]$/.test(el.tagName);
          let el = heading.nextElementSibling;
          const out = [];
          while (el && !isHeading(el)) {
            const t = (el.innerText || "").trim();
            if (t) {
              for (const line of t.split('\\n')) {
                const s = (line || "").trim();
                if (s) out.push(s);
              }
            }
            el = el.nextElementSibling;
          }
          return out;
        }
        """, h)
        return pair_lines_to_dict(lines)
    except Exception:
        return {}

def extract_description(page):
    try:
        tab = page.locator('text="Více o této nemovitosti"').first
        if tab.count() > 0:
            tab.click()
            polite_sleep(0.2)
    except Exception:
        pass

    try:
        loc = page.locator(
            'xpath=//*[self::h2 or self::h3][contains(normalize-space(.),"Více o této nemovitosti")]/following-sibling::*[not(self::h2 or self::h3)][1]'
        )
        if loc.count() > 0:
            text = loc.inner_text().strip()
            if len(text) > 60 and "Zaregistrujte se a dostávejte privátní nabídky" not in text:
                return text
    except Exception:
        pass

    try:
        for p in page.locator("p").all_inner_texts():
            s = (p or "").strip()
            if len(s) > 80 and "Zaregistrujte se a dostávejte privátní nabídky" not in s:
                return s
    except Exception:
        pass
    return ""

def extract_price(page):
    try:
        if page.locator(".price").count() > 0:
            return page.locator(".price").first.inner_text().strip()
    except Exception:
        pass
    try:
        el = page.locator(
            'xpath=(//*[contains(normalize-space(text()),"Kč") or contains(normalize-space(text()),"EUR") or contains(normalize-space(text()),"€")])[1]'
        )
        if el.count() > 0:
            return el.inner_text().strip()
    except Exception:
        pass
    return ""

def extract_map_url(page):
    try:
        nav = page.locator('a:has-text("Navigovat k nemovitosti")')
        if nav.count() > 0:
            href = nav.first.get_attribute("href") or ""
            if href:
                return href
    except Exception:
        pass
    try:
        map_a = page.locator('a:has-text("Zobrazit na mapě")')
        if map_a.count() > 0:
            href = map_a.first.get_attribute("href") or ""
            return href
    except Exception:
        pass
    return ""

def dedup(seq):
    out, seen = [], set()
    for u in seq:
        if u not in seen:
            out.append(u)
            seen.add(u)
    return out

# ⚡ NOVÁ FUNKCE: získá všechny URL detailů (kromě "Prodáno")
def get_all_offer_urls(page):
    offers = []
    cards = page.locator('a:has-text("Detail nemovitosti")')
    total = cards.count()
    print(f"Nalezeno {total} karet – filtruji podle 'Prodáno'...")

    for i in range(total):
        card = cards.nth(i)
        parent = card.locator("xpath=ancestor::div[contains(@class,'offer-item')]")

        # 🧠 Oprava: kontrolujeme zvlášť text i .status
        has_status = parent.locator(".status").count() > 0
        has_sold_text = parent.locator('text=/prodáno/i').count() > 0
        if has_status or has_sold_text:
            continue

        href = card.get_attribute("href")
        if href:
            full = href if href.startswith("http") else "https://www.nextrealityjankubesapartneri.cz" + href
            offers.append(full)

    offers = dedup(offers)
    print(f"➡️  Po filtraci zůstává {len(offers)} aktivních nabídek.")
    return offers


def process_detail(context, detail_url):
    dp = context.new_page()
    for attempt in range(2):  # Retry mechanismus (2 pokusy)
        try:
            dp.goto(detail_url, timeout=55_000)
            dp.locator("h1").wait_for(state="visible", timeout=15_000)
            break
        except PWTimeout:
            print(f"⏳ Timeout ({attempt+1}/2) na detailu: {detail_url}")
            if attempt == 1:
                dp.close()
                return None
            polite_sleep(2)

    try:
        title = dp.locator("h1").inner_text().strip()
    except Exception:
        title = ""
    price = extract_price(dp)
    description = extract_description(dp)

    location = extract_section_pairs_by_heading(dp, "Lokalita")
    info      = extract_section_pairs_by_heading(dp, "Informace o nemovitosti")
    tech      = extract_section_pairs_by_heading(dp, "Technické informace")
    more      = extract_section_pairs_by_heading(dp, "Další informace")

    parameters = {}
    for block in (info, tech, more):
        parameters.update(block)

    map_url = extract_map_url(dp)

    dp.close()
    return {
        "title": title,
        "url": detail_url,
        "price": price,
        "description": description,
        "parameters": parameters,
        "location": location,
        "map_url": map_url
    }

def run():
    start_ts = time.perf_counter()
    timestamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")

    with sync_playwright() as p:
        browser_args = {}
        if proxy:
            browser_args["proxy"] = {"server": proxy}
        browser = p.chromium.launch(headless=True, **browser_args)
        context = browser.new_context(user_agent=user_agent, viewport={"width":1280, "height":800})
        page = context.new_page()

        # --- Načtení celé stránky s všemi nabídkami
        page.goto(BASE_URL, timeout=60_000)
        detail_urls = get_all_offer_urls(page)

        if max_offers and len(detail_urls) > max_offers:
            detail_urls = detail_urls[:max_offers]

        print("Celkem detailů ke zpracování:", len(detail_urls))

        results = []
        for i in range(0, len(detail_urls), BATCH_SIZE):
            batch = detail_urls[i:i+BATCH_SIZE]
            batch_results = []
            for url in batch:
                result = process_detail(context, url)
                if result:
                    results.append(result)
                    print(f"[{len(results)}/{len(detail_urls)}] ✅ {result['title']}")
                polite_sleep(delay_between_details)

            if max_runtime_seconds and (time.perf_counter() - start_ts) > max_runtime_seconds:
                print("⏰ Max runtime překročen – končím.")
                break

        # --- Uložení
        json_path = os.path.join(SAVE_DIR, f"nextreality_active_{timestamp}.json")
        csv_path  = os.path.join(SAVE_DIR, f"nextreality_active_{timestamp}.csv")

        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False, indent=2)

        with open(csv_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=["title", "url", "price", "description", "map_url"])
            writer.writeheader()
            for r in results:
                writer.writerow({
                    "title": r.get("title",""),
                    "url": r.get("url",""),
                    "price": r.get("price",""),
                    "description": (r.get("description","")[:300]).replace("\n"," "),
                    "map_url": r.get("map_url","")
                })

        browser.close()
        print(f"\nHotovo ✅. Záznamů: {len(results)} → {json_path} a {csv_path}")

if __name__ == "__main__":
    run()
