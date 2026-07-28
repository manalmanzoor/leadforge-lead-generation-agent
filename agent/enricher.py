"""[4] ★ Email enrichment - the step that makes these leads usable.

Maps do not publish email addresses. Bing gives us a website URL and nothing
more, so this module follows that URL, hunts down the contact/about page, and
extracts an address. This is the difference between a business directory and a
list a salesperson can actually work.

No browser here on purpose: contact pages are ordinary static HTML, so
requests + BeautifulSoup is an order of magnitude faster than booting Chromium
for each site. Playwright earns its keep on the JS-heavy map; it would be dead
weight here.

Everything fails soft. A dead domain, an expired certificate, a 403, a site
that hangs - all return "" so one bad website can never end the run.
"""

from __future__ import annotations

import re
import time
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

REQUEST_TIMEOUT = 12
CRAWL_DELAY = 0.6  # be polite - never hammer a small business's server
MAX_PAGES = 3      # homepage + at most two contact-ish pages

# Ranked: the earlier the keyword, the more likely the page lists an email.
CONTACT_KEYWORDS = ("contact", "about", "impressum", "reach-us", "get-in-touch")

# Image sprites and asset hashes are the classic regex false positives -
# "logo@2x.png" matches the email pattern perfectly.
_ASSET_SUFFIXES = (
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico",
    ".css", ".js", ".woff", ".woff2", ".ttf", ".mp4", ".pdf",
)

# Addresses that belong to tooling/CDNs/placeholders, not to the business.
_JUNK_DOMAINS = (
    "example.com", "example.org", "domain.com", "yourdomain.com",
    "email.com", "sentry.io", "sentry-cdn.com", "wixpress.com",
    "squarespace.com", "godaddy.com", "wordpress.org", "w3.org",
    "schema.org", "googlemail.com.png", "cloudflare.com", "jquery.com",
)

_JUNK_LOCALS = ("example", "your-email", "youremail", "email@", "user@", "name@")

# Plenty of small businesses genuinely use a free mailbox
# (bennucoffee@gmail.com), so an off-domain address is only trustworthy when it
# sits on one of these. An off-domain address on some *other* company's domain
# is almost always the web designer or booking platform who built the site -
# a real email, but for the wrong business. Better to leave the cell blank.
_FREEMAIL_DOMAINS = {
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.uk", "hotmail.com",
    "hotmail.co.uk", "outlook.com", "live.com", "msn.com", "aol.com",
    "icloud.com", "me.com", "mac.com", "protonmail.com", "proton.me",
    "gmx.com", "gmx.de", "mail.com", "zoho.com", "yandex.com", "btinternet.com",
}

# Prose runs words together across punctuation ("...facebook page@dr.bengregory"),
# which matches the email regex perfectly. Requiring a real TLD kills those:
# any 2-letter ccTLD (.uk, .pk, .de) plus the gTLDs a business actually uses.
_VALID_TLDS = {
    "com", "net", "org", "edu", "gov", "mil", "int", "info", "biz", "name",
    "io", "ai", "app", "dev", "xyz", "online", "site", "shop", "store", "tech",
    "agency", "digital", "studio", "design", "media", "news", "blog", "email",
    "cafe", "coffee", "bar", "restaurant", "clinic", "dental", "health", "care",
    "law", "legal", "group", "team", "company", "business", "services",
    "life", "live", "world", "today", "center", "centre", "club", "eu", "asia",
}


def enrich_email(website_url: str) -> str:
    """Follow a business website and return the first credible email, or "".

    Strategy, cheapest and most reliable first:
        1. mailto: links on the homepage   - unambiguous, it IS an email
        2. emails in the homepage markup
        3. repeat both on the contact/about page
    An email on the business's own domain wins over a generic one (a Gmail
    address in a footer is usually the webmaster, not the business).
    """
    url = _normalise(website_url)
    if not url:
        return ""

    site_domain = _registrable_domain(url)
    fallback = ""  # credible but off-domain; used only if nothing better shows up

    # Fetch the homepage once and reuse it for both scanning and link discovery.
    homepage_html = _fetch(url)
    if not homepage_html:
        return ""

    for email in _emails_from_html(homepage_html):
        if _on_domain(email, site_domain):
            return email  # best possible match - stop immediately
        if not fallback and _is_usable_offdomain(email):
            fallback = email

    # Homepages often only link to the email; the contact page usually prints it.
    for link in _contact_links(homepage_html, url)[: MAX_PAGES - 1]:
        html = _fetch(link)
        if not html:
            continue
        for email in _emails_from_html(html):
            if _on_domain(email, site_domain):
                return email
            if not fallback and _is_usable_offdomain(email):
                fallback = email

    return fallback


def _is_usable_offdomain(email: str) -> bool:
    """An off-domain address is only the business's own if it's free mail."""
    return email.split("@", 1)[-1] in _FREEMAIL_DOMAINS


def _contact_links(html: str, base_url: str) -> list:
    """Find links most likely to lead to a contact page, best first."""
    try:
        soup = BeautifulSoup(html, "html.parser")
    except Exception:
        return []

    scored = []
    for anchor in soup.select("a[href]"):
        href = anchor.get("href") or ""
        if not href or href.startswith(("mailto:", "tel:", "#", "javascript:")):
            continue

        haystack = f"{href} {anchor.get_text(' ', strip=True)}".lower()
        for rank, keyword in enumerate(CONTACT_KEYWORDS):
            if keyword in haystack:
                try:
                    absolute = urljoin(base_url, href)
                except Exception:
                    break
                # Never wander off to a different domain (social links etc).
                if _registrable_domain(absolute) == _registrable_domain(base_url):
                    scored.append((rank, absolute))
                break

    scored.sort(key=lambda pair: pair[0])

    ordered, seen = [], set()
    for _, link in scored:
        if link not in seen:
            seen.add(link)
            ordered.append(link)
    return ordered


def _emails_from_html(html: str) -> list:
    """Extract credible emails: mailto: links first, then page markup."""
    found, seen = [], set()

    def add(candidate: str) -> None:
        email = candidate.strip().strip(".,;:()<>[]'\"").lower()
        if email and email not in seen and _is_credible(email):
            seen.add(email)
            found.append(email)

    try:
        soup = BeautifulSoup(html, "html.parser")
    except Exception:
        soup = None

    # 1. mailto: hrefs - the strongest signal available.
    if soup is not None:
        for anchor in soup.select('a[href^="mailto:"]'):
            href = anchor.get("href") or ""
            address = href[7:].split("?")[0]
            for match in EMAIL_RE.finditer(address):
                add(match.group(0))

    # 2. Visible text - avoids matching asset URLs buried in <script>/<style>.
    if soup is not None:
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        for match in EMAIL_RE.finditer(soup.get_text(" ", strip=True)):
            add(match.group(0))

    # 3. Raw markup as a last resort - catches emails held in attributes.
    if not found:
        for match in EMAIL_RE.finditer(html):
            add(match.group(0))

    return found


def _is_credible(email: str) -> bool:
    """Filter the regex's well-known false positives."""
    if email.count("@") != 1:
        return False

    local, domain = email.split("@", 1)
    if len(local) < 2 or "." not in domain or len(domain) < 4:
        return False

    # "logo@2x.png", "sprite@3x.jpg" - assets, not people.
    if email.endswith(_ASSET_SUFFIXES):
        return False
    if re.fullmatch(r"\d+x", local) or re.fullmatch(r"\d+x", domain.split(".")[0]):
        return False

    if any(junk in domain for junk in _JUNK_DOMAINS):
        return False
    if any(email.startswith(junk) for junk in _JUNK_LOCALS):
        return False

    # Long hex strings are cache-busting hashes, not mailboxes.
    if re.fullmatch(r"[0-9a-f]{16,}", local):
        return False

    tld = domain.rsplit(".", 1)[-1]
    if not re.fullmatch(r"[a-z]{2,}", tld):
        return False
    return len(tld) == 2 or tld in _VALID_TLDS


def _fetch(url: str) -> str:
    """GET a page, returning "" on any failure whatsoever."""
    time.sleep(CRAWL_DELAY)
    try:
        response = requests.get(
            url, headers=HEADERS, timeout=REQUEST_TIMEOUT, allow_redirects=True
        )
        if response.status_code != 200:
            return ""
        if "html" not in response.headers.get("Content-Type", "").lower():
            return ""
        return response.text or ""
    except Exception:
        # Dead domain, TLS error, timeout, redirect loop - all simply mean
        # "no email available from this site".
        return ""


def _normalise(website_url) -> str:
    url = str(website_url or "").strip()
    if not url:
        return ""
    if not url.startswith(("http://", "https://")):
        url = f"http://{url}"
    try:
        return url if urlparse(url).netloc else ""
    except Exception:
        return ""


def _registrable_domain(url: str) -> str:
    """Host without the www. prefix - good enough to compare same-site links."""
    try:
        host = urlparse(url).netloc.lower().split(":")[0]
    except Exception:
        return ""
    return host[4:] if host.startswith("www.") else host


def _on_domain(email: str, site_domain: str) -> bool:
    """True if the email lives on the business's own domain."""
    if not site_domain:
        return False
    email_domain = email.split("@", 1)[-1]
    root = ".".join(site_domain.split(".")[-2:])
    return bool(root) and email_domain.endswith(root)
