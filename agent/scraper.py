"""[2][3] Browser automation: drive Bing Maps and extract business listings.

Why Playwright: the results panel is rendered by JavaScript after the map
settles, so the scraper needs auto-waiting rather than fixed sleeps.

Why Bing Maps: Google Maps actively fights automation and mutates its DOM;
Bing is markedly more stable to drive. It also hands us a gift - every result
card carries a `data-entity` attribute holding a JSON blob of the business
record (title, address, phone, website). Reading that JSON is far more durable
than scraping rendered text, because Bing's visible CSS classes are hashed
module names (`listingItem_fPE1q`) that rotate between deployments.

Extraction is therefore layered:
    1. parse the `data-entity` JSON               (primary - structured, exact)
    2. fall back to parsing the card's innerText  (if the JSON ever disappears)
Every field is individually guarded: a missing phone or website yields "",
never an exception.
"""

from __future__ import annotations

import json
import re
import time
from urllib.parse import quote, urlparse

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

# A real desktop UA - Bing serves a stripped-down page to obvious bots.
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)

# Durable anchors only. `[role='listitem']` is an accessibility contract, and
# `b_maglistcard` / `data-entity` are data attributes - none of them are the
# hashed CSS-module classes that change between Bing deployments.
LISTING_SELECTOR = "[role='listitem']"
ENTITY_SELECTOR = "[data-entity]"

# Pacing when the browser is visible. Applies to every Playwright call,
# including the polling counts, so keep it small - enough to make the scrolling
# legible in a demo without tripling the runtime.
VISIBLE_SLOW_MO = 100

SEARCH_ATTEMPTS = 3        # retries when Bing's geocode misses (see search_leads)
MIN_CREDIBLE_RESULTS = 2   # a panel with fewer real listings than this is a miss

# Result-loading budget. Bing streams cards in unpredictably, so _load_more_results
# waits on a clock rather than a fixed number of scrolls.
INITIAL_SETTLE = 3500  # ms: let the first batch finish rendering before scrolling
LOAD_BUDGET = 30.0     # seconds: hard cap on trying to load more results
QUIET_PERIOD = 5.0     # seconds with no new cards before we call it the end

# Note: Bing decides how many results a query deserves. Some searches return a
# ~24-card scrollable panel, others return a 5-card summary that never grows no
# matter how long you wait. The agent reports what Bing served - it does not
# pad the list to reach max_results.

_PHONE_RE = re.compile(r"(?:\+?\d[\d\s().-]{7,}\d)")
_RATING_RE = re.compile(r"^\d(?:\.\d)?/5\b|\(\d+(?:\.\d+)?K? reviews?\)", re.IGNORECASE)
_HOURS_RE = re.compile(r"\b(open|closed|opens|closes|24 hours)\b", re.IGNORECASE)


def search_leads(
    category: str,
    location: str,
    max_results: int = 20,
    headless: bool = True,
) -> list:
    """Search Bing Maps for "<category> in <location>" and return raw leads.

    Returns a list of dicts with keys: name, phone, website, address, location.
    Any field Bing does not publish comes back as "" - never None, never a
    crash. Returns [] if the search genuinely found nothing; the caller is
    responsible for reporting that honestly rather than inventing rows.

    Set headless=False to watch Chromium drive the map - useful for demos and
    for debugging a selector that has stopped matching.
    """
    query = " in ".join(part for part in (category.strip(), location.strip()) if part)
    if not query:
        return []

    leads: list = []
    playwright = browser = None

    try:
        playwright = sync_playwright().start()
        # slow_mo only when visible: it makes the scrolling watchable instead of
        # a blur, and costs nothing in the normal headless path.
        browser = playwright.chromium.launch(
            headless=headless,
            slow_mo=0 if headless else VISIBLE_SLOW_MO,
        )
        url = f"https://www.bing.com/maps?q={quote(query)}"

        # Bing geocodes the location from the query text, and it does not always
        # succeed: sometimes it ignores "in Portland" and centres the map on the
        # client's own IP instead, leaving a panel with no real listings on it.
        # That miss is transient, so retry rather than reporting a false empty.
        for attempt in range(1, SEARCH_ATTEMPTS + 1):
            context = browser.new_context(
                user_agent=USER_AGENT,
                viewport={"width": 1440, "height": 950},
                locale="en-US",
            )
            try:
                page = context.new_page()
                page.goto(url, wait_until="domcontentloaded", timeout=60000)

                # Auto-wait for the panel instead of guessing a sleep length.
                try:
                    page.wait_for_selector(LISTING_SELECTOR, timeout=30000)
                except PlaywrightTimeoutError:
                    continue

                _load_more_results(page, max_results)
                leads = _extract_listings(page, location, max_results)
            finally:
                try:
                    context.close()
                except Exception:
                    pass

            # A healthy search returns a panel of businesses. One or none means
            # the geocode almost certainly missed - try again with a fresh page.
            if len(leads) >= MIN_CREDIBLE_RESULTS or attempt == SEARCH_ATTEMPTS:
                break
            print(f"  [scraper] sparse results, retrying ({attempt}/{SEARCH_ATTEMPTS - 1})...")

    except Exception as exc:  # one bad run must never take the process down
        print(f"  [scraper] search failed: {type(exc).__name__}: {exc}")
    finally:
        # Always tear the browser down, even on an exception mid-scrape.
        for closer in (browser, playwright):
            try:
                if closer is browser and browser is not None:
                    browser.close()
                elif closer is playwright and playwright is not None:
                    playwright.stop()
            except Exception:
                pass

    return leads


def _load_more_results(page, max_results: int) -> None:
    """Scroll the results panel until enough cards load or it stops growing.

    `wait_for_selector` returns on the *first* card, but Bing streams the rest
    of the batch in over the following seconds, and how long that takes varies
    run to run. Counting a fixed number of times is therefore racy - an early
    snapshot sees 5 of 24 and wrongly concludes the list has ended.

    So this waits on a clock, not on iterations: keep scrolling until we have
    enough cards, or until the count has genuinely stopped changing for
    QUIET_PERIOD seconds, or until the overall budget runs out.

    Order matters: scrolling *before* the first batch has finished rendering
    disrupts it and leaves the panel stuck at a handful of cards, so the
    initial settle below is load-bearing, not a superstition.
    """
    page.wait_for_timeout(INITIAL_SETTLE)

    deadline = time.monotonic() + LOAD_BUDGET
    last_change = time.monotonic()
    previous = -1

    while time.monotonic() < deadline:
        count = page.locator(LISTING_SELECTOR).count()
        if count >= max_results:
            return

        if count != previous:
            previous = count
            last_change = time.monotonic()
        elif time.monotonic() - last_change >= QUIET_PERIOD:
            return  # no new cards for a while - this really is the end

        # Scroll the panel that actually owns the listings, rather than the
        # window - the map itself swallows wheel events and zooms instead.
        try:
            page.evaluate(
                """(selector) => {
                    const items = document.querySelectorAll(selector);
                    const last = items[items.length - 1];
                    if (!last) return;
                    last.scrollIntoView({ block: 'end' });
                    let node = last.parentElement;
                    while (node) {
                        if (node.scrollHeight > node.clientHeight + 40) {
                            node.scrollTop = node.scrollHeight;
                            return;
                        }
                        node = node.parentElement;
                    }
                }""",
                LISTING_SELECTOR,
            )
        except Exception:
            return

        page.wait_for_timeout(1000)  # be polite; let the next batch render


def _extract_listings(page, location: str, max_results: int) -> list:
    """Pull structured records out of the result cards."""
    try:
        cards = page.locator(LISTING_SELECTOR).all()
    except Exception:
        return []

    leads: list = []
    seen: set = set()

    for card in cards:
        if len(leads) >= max_results:
            break

        lead = _lead_from_card(card, location)
        if not lead or not lead["name"]:
            continue

        # Bing repeats a business across panel sections; de-dupe on name+address.
        key = (lead["name"].lower(), lead["address"].lower())
        if key in seen:
            continue
        seen.add(key)

        leads.append(lead)

    return leads


def _lead_from_card(card, location: str) -> dict:
    """Primary path: the data-entity JSON. Fallback: the card's visible text."""
    lead = {"name": "", "phone": "", "website": "", "address": "", "location": location}

    # --- primary: structured JSON attached to the card -----------------------
    try:
        node = card.locator(ENTITY_SELECTOR).first
        if node.count():
            entity = json.loads(node.get_attribute("data-entity") or "{}").get("entity", {})

            # Not every role=listitem is a business. On degenerate queries Bing
            # renders UI cards ("Directions") in the same panel, and those would
            # otherwise be exported as leads. Real listings are tagged Business.
            entry_name = _clean(entity.get("entryName"))
            card_type = _clean(node.get_attribute("data-type"))
            if (entry_name or card_type) and "business" not in f"{entry_name}{card_type}".lower():
                return lead  # name stays "" so the caller skips it

            lead["name"] = _clean(entity.get("title"))
            lead["address"] = _clean(entity.get("address"))
            lead["phone"] = _clean(entity.get("phone"))
            lead["website"] = _clean_website(entity.get("website"))
    except Exception:
        pass  # fall through to the text parser below

    # --- fallback: parse whatever the card renders ---------------------------
    # Only used to fill gaps, and only when the card actually looks like a
    # business listing. Bing puts plain UI cards ("Directions") in this same
    # panel with no entity data; without this guard they become leads.
    if not lead["name"] or not lead["address"]:
        try:
            text = card.inner_text(timeout=2000)
            parsed = _parse_card_text(text)
            if lead["name"] or parsed["address"] or parsed["phone"]:
                for field in ("name", "address", "phone"):
                    if not lead[field]:
                        lead[field] = parsed[field]
        except Exception:
            pass

    # `data-n` is the plainest name Bing exposes - last resort for the name.
    if not lead["name"]:
        try:
            lead["name"] = _clean(card.locator("[data-n]").first.get_attribute("data-n"))
        except Exception:
            pass

    return lead


def _parse_card_text(text: str) -> dict:
    """Recover name / address / phone from a card's rendered text.

    Cards look like:
        Onda Origins Cafe & Roastery
        4.5/5 (71 reviews)
        Cafe
        5600 Rainier Ave S, Seattle
        Closed - Opens 7 AM - +1 206-313-9765
    """
    parsed = {"name": "", "address": "", "phone": ""}
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    if not lines:
        return parsed

    parsed["name"] = lines[0]

    for line in lines[1:]:
        if not parsed["phone"]:
            match = _PHONE_RE.search(line)
            # Guard against review counts ("(401 reviews)") matching as phones.
            if match and not _RATING_RE.search(line):
                digits = re.sub(r"\D", "", match.group(0))
                if 9 <= len(digits) <= 15:
                    parsed["phone"] = match.group(0).strip()

        if not parsed["address"]:
            if _RATING_RE.search(line) or _HOURS_RE.search(line):
                continue
            # An address line reliably carries a comma and a street number.
            if "," in line and re.search(r"\d", line):
                parsed["address"] = line

    return parsed


def _clean(value) -> str:
    """Everything missing becomes "" - the checklist's blank-not-crash rule."""
    if not value:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def _clean_website(value) -> str:
    """Keep only real http(s) URLs; drop Bing's internal redirect stubs."""
    url = _clean(value)
    if not url:
        return ""
    if not url.startswith(("http://", "https://")):
        url = f"http://{url}"
    try:
        host = urlparse(url).netloc.lower()
    except Exception:
        return ""
    if not host or "bing.com" in host or "microsoft.com" in host:
        return ""
    return url
