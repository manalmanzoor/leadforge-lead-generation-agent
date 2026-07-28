"""Offline test suite for the lead generation agent.

    python tests/test_agent.py

No pytest, and no network: every test here runs against fixed inputs, so the
suite is deterministic and takes under a second. That matters because the two
stages that *do* touch the network - the Bing Maps scrape and the website crawl
- depend on live third-party pages, and a test that fails when someone else
redesigns their homepage is a test that gets ignored.

Those two stages are covered in the ways that can be pinned down:
    scraper  - the pure parsing helpers that turn a card into a lead
    enricher - the credibility filter and the HTML extraction, against saved
               markup, plus the fail-soft paths (empty / None / dead domain)

The live end-to-end run is a manual check, documented in the README.
"""

from __future__ import annotations

import os
import sys
import tempfile

# Run from anywhere: put the project root on the path before importing agent.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import openpyxl

from agent.enricher import (
    _contact_links,
    _emails_from_html,
    _is_credible,
    _is_usable_offdomain,
    _normalise,
    _on_domain,
    enrich_email,
)
from agent.exporter import export_to_excel
from agent.parser import build_query, parse_prompt, topic_slug
from agent.scorer import score_lead, score_leads, sort_key
from agent.scraper import _clean, _clean_website, _parse_card_text

_failures: list = []
_passed = 0


def check(label: str, got, want) -> None:
    global _passed
    if got != want:
        _failures.append(f"{label}\n        got  {got!r}\n        want {want!r}")
        print(f"  FAIL  {label}  (got {got!r}, want {want!r})")
    else:
        _passed += 1
        print(f"  ok    {label}")


def section(title: str) -> None:
    print(f"\n--- {title} " + "-" * max(0, 58 - len(title)))


# ---------------------------------------------------------------------------
# [1] parser
# ---------------------------------------------------------------------------

def test_parser() -> None:
    section("parser: prompt -> category + location")

    # The first case is the exact example from the requirements.
    cases = [
        ("coffee shops in America", ("coffee shops", "America")),
        ("find me dentists in Berlin", ("dentists", "Berlin")),
        ("law firms in Austin, Texas", ("law firms", "Austin, Texas")),
        ("scrape gyms in New York please", ("gyms", "New York")),
        ("Please find some bakeries in Chicago.", ("bakeries", "Chicago")),
        ("show me all law firms in Austin", ("law firms", "Austin")),
        ("plumbers", ("plumbers", "")),
        ("in Berlin", ("", "Berlin")),
        # Split on the LAST " in " so an " in " inside the category survives.
        ("bed in breakfast places in Rome", ("bed in breakfast places", "Rome")),
        # A shell pipe can prepend a UTF-8 BOM; it must not reach the query.
        ("﻿coffee shops in Seattle", ("coffee shops", "Seattle")),
        ("", ("", "")),
        ("    ", ("", "")),
    ]
    for prompt, want in cases:
        parsed = parse_prompt(prompt)
        check(f"parse {prompt!r}", (parsed["category"], parsed["location"]), want)

    check("parse None never raises", parse_prompt(None), {"category": "", "location": ""})

    check("query: both parts", build_query("cafes", "Rome"), "cafes in Rome")
    check("query: category only", build_query("cafes", ""), "cafes")
    check("query: location only", build_query("", "Rome"), "Rome")
    check("query: nothing", build_query("", ""), "")

    check("slug: spaces", topic_slug("coffee shops", ""), "coffee_shops")
    check("slug: punctuation", topic_slug("law firms!!", "Austin, TX"), "law_firms_austin_tx")
    check("slug: empty falls back", topic_slug("", ""), "leads")
    check("slug: length capped", len(topic_slug("x" * 200, "")) <= 60, True)


# ---------------------------------------------------------------------------
# [2][3] scraper - the pure helpers
# ---------------------------------------------------------------------------

def test_scraper_helpers() -> None:
    section("scraper: card text parsing")

    card = (
        "Onda Origins Cafe & Roastery\n"
        "4.5/5 (71 reviews)\n"
        "Cafe\n"
        "5600 Rainier Ave S, Seattle\n"
        "Closed - Opens 7 AM - +1 206-313-9765\n"
    )
    parsed = _parse_card_text(card)
    check("card name", parsed["name"], "Onda Origins Cafe & Roastery")
    check("card address", parsed["address"], "5600 Rainier Ave S, Seattle")
    check("card phone", parsed["phone"], "+1 206-313-9765")

    # "(401 reviews)" matches the phone regex; the rating guard must reject it.
    review_card = "Some Bakery\n4.2/5 (401 reviews)\n12 Main St, Chicago\n"
    parsed = _parse_card_text(review_card)
    check("review count not a phone", parsed["phone"], "")
    check("address still found", parsed["address"], "12 Main St, Chicago")

    check("empty card", _parse_card_text(""), {"name": "", "address": "", "phone": ""})
    check("None card", _parse_card_text(None), {"name": "", "address": "", "phone": ""})

    section("scraper: field cleaning")
    check("clean collapses whitespace", _clean("  Jo's   Coffee \n"), "Jo's Coffee")
    check("clean None -> blank", _clean(None), "")
    check("clean 0 -> blank", _clean(0), "")

    check("website scheme added", _clean_website("joscoffee.com"), "http://joscoffee.com")
    check("website kept", _clean_website("https://joscoffee.com/x"), "https://joscoffee.com/x")
    check("bing redirect dropped", _clean_website("https://www.bing.com/maps?q=x"), "")
    check("microsoft stub dropped", _clean_website("http://microsoft.com/x"), "")
    check("website blank", _clean_website(""), "")
    check("website None", _clean_website(None), "")


# ---------------------------------------------------------------------------
# [4] enricher
# ---------------------------------------------------------------------------

def test_enricher_filter() -> None:
    section("enricher: credibility filter")

    for email in (
        "info@joscoffee.com",
        "hello@shop.co.uk",          # 2-letter ccTLD
        "reception@dental.clinic",    # long gTLD a business really uses
        "a.b+tag@firm.io",
    ):
        check(f"accepts {email}", _is_credible(email), True)

    for email, why in (
        ("logo@2x.png", "image sprite"),
        ("sprite@3x.jpg", "image sprite"),
        ("page@dr.bengregory", "prose run together, no real TLD"),
        ("x@example.com", "placeholder domain"),
        ("a@wixpress.com", "site-builder infrastructure"),
        ("test@yourdomain.com", "template placeholder"),
        ("deadbeefdeadbeef1234@site.com", "cache-busting hex hash"),
        ("info@site.zzzzq", "not a real TLD"),
        ("a@joscoffee.com", "1-char local part"),
        ("a@b", "no dot in domain"),
        ("your-email@site.com", "template placeholder"),
        ("two@at@signs.com", "malformed"),
    ):
        check(f"rejects {email} ({why})", _is_credible(email), False)

    check("gmail is usable off-domain", _is_usable_offdomain("bennu@gmail.com"), True)
    # A real address, but it belongs to the web designer, not the business.
    check("other company's domain is not", _is_usable_offdomain("hi@webagency.com"), False)


def test_enricher_extraction() -> None:
    section("enricher: HTML extraction")

    page = """<html><head>
        <style>.logo{background:url(logo@2x.png)}</style>
        <script>var dsn="tracking@sentry.io";</script></head><body>
        <a href="mailto:hello@joscoffee.com?subject=hi">Email us</a>
        <p>Or the owner directly: owner@joscoffee.com</p>
        <a href="/contact-us">Contact</a>
        <a href="/about">About</a>
        <a href="https://facebook.com/joscoffee/about">Facebook</a>
        <a href="tel:+15124699003">Call</a>
        </body></html>"""

    emails = _emails_from_html(page)
    # mailto: IS an email rather than something that looks like one, so it wins.
    check("mailto ranked first", emails[0], "hello@joscoffee.com")
    check("mailto query string stripped", "hello@joscoffee.com" in emails, True)
    check("visible-text email found", "owner@joscoffee.com" in emails, True)
    check("asset in <style> excluded", "logo@2x.png" in emails, False)
    check("dsn in <script> excluded", "tracking@sentry.io" in emails, False)

    # Raw-markup pass only fires when nothing else matched.
    check("attribute fallback", _emails_from_html('<div data-mail="info@bakery.com"></div>'),
          ["info@bakery.com"])
    check("no emails on page", _emails_from_html("<p>call us instead</p>"), [])
    check("malformed markup safe", isinstance(_emails_from_html("<<<>>>"), list), True)

    links = _contact_links(page, "https://joscoffee.com/")
    check("contact ranked above about",
          links, ["https://joscoffee.com/contact-us", "https://joscoffee.com/about"])
    check("offsite link not followed", any("facebook" in link for link in links), False)
    check("tel: link not followed", any("tel:" in link for link in links), False)
    check("no links", _contact_links("<p>hi</p>", "https://x.com"), [])

    section("enricher: domain logic")
    check("same domain", _on_domain("a@joscoffee.com", "www.joscoffee.com"), True)
    check("subdomain of site", _on_domain("a@mail.joscoffee.com", "joscoffee.com"), True)
    check("different domain", _on_domain("a@gmail.com", "joscoffee.com"), False)
    check("unknown site domain", _on_domain("a@gmail.com", ""), False)
    check("normalise adds scheme", _normalise("joscoffee.com"), "http://joscoffee.com")
    check("normalise keeps https", _normalise("https://x.com"), "https://x.com")
    check("normalise blank", _normalise(""), "")
    check("normalise None", _normalise(None), "")


def test_enricher_fail_soft() -> None:
    """A business with no website must yield a blank cell, never an exception."""
    section("enricher: fails soft (requirement 7)")
    check("no website", enrich_email(""), "")
    check("None website", enrich_email(None), "")
    check("non-URL junk", enrich_email("not a url at all"), "")
    # .invalid is reserved by RFC 2606, so this resolves nowhere - offline safe.
    check("dead domain", enrich_email("http://nope.invalid"), "")


# ---------------------------------------------------------------------------
# [5] scorer
# ---------------------------------------------------------------------------

def test_scorer() -> None:
    section("scorer: High / Medium / Low")

    check("3 channels -> High",
          score_lead({"email": "a@b.com", "phone": "1", "website": "x"}), "High")
    check("2 channels -> Medium", score_lead({"email": "a@b.com", "phone": "1"}), "Medium")
    check("1 channel -> Low", score_lead({"phone": "1"}), "Low")
    check("0 channels -> Low", score_lead({}), "Low")
    check("whitespace is not a channel",
          score_lead({"email": "   ", "phone": "1", "website": "x"}), "Medium")
    check("None fields safe",
          score_lead({"email": None, "phone": None, "website": None}), "Low")

    scored = score_leads([{"email": "a@b.com", "phone": "1", "website": "x"}, {}])
    check("score_leads tags in place", [lead["quality"] for lead in scored], ["High", "Low"])

    # Ties break alphabetically so two runs of the same query produce the same file.
    rows = [{"name": "Zebra Co", "quality": "High"},
            {"name": "Acme", "quality": "Low"},
            {"name": "Beta", "quality": "High"}]
    check("best first, then alphabetical",
          [lead["name"] for lead in sorted(rows, key=sort_key)], ["Beta", "Zebra Co", "Acme"])
    check("unknown quality sorts last", sort_key({"name": "x", "quality": "Bogus"})[0], 3)
    check("unscored lead is scored on the fly",
          sort_key({"name": "x", "email": "a@b.com", "phone": "1", "website": "y"})[0], 0)


# ---------------------------------------------------------------------------
# [6] exporter
# ---------------------------------------------------------------------------

def test_exporter() -> None:
    section("exporter: styled xlsx")

    leads = [
        {"name": "Low Co", "email": "", "phone": "", "website": "",
         "address": "", "location": "Rome"},
        {"name": "High Co", "email": "a@high.com", "phone": "123", "website": "http://high.com",
         "address": "1 Via Roma, Rome", "location": "Rome"},
        # None rather than "" - the scraper never emits None, but the exporter
        # must not print the string "None" into a cell if anything ever does.
        {"name": "Mid Co", "email": None, "phone": "456", "website": "http://mid.com",
         "address": None, "location": "Rome"},
    ]

    original_cwd = os.getcwd()
    workdir = tempfile.mkdtemp(prefix="leadforge-test-")
    try:
        os.chdir(workdir)
        filename = export_to_excel(leads, "coffee shops")
        check("filename from topic", filename, "leads_coffee_shops.xlsx")

        sheet = openpyxl.load_workbook(os.path.join(workdir, filename))["Leads"]

        check("required columns", [cell.value for cell in sheet[1]],
              ["Business Name", "Email", "Phone Number", "Website", "Location", "Quality"])
        check("one row per lead", sheet.max_row, len(leads) + 1)
        check("sorted best first", [sheet.cell(r, 1).value for r in (2, 3, 4)],
              ["High Co", "Mid Co", "Low Co"])
        check("quality column", [sheet.cell(r, 6).value for r in (2, 3, 4)],
              ["High", "Medium", "Low"])

        # openpyxl writes "" as a genuinely empty cell, which reads back as None.
        # Either way the cell is blank - what matters is it is not "None".
        check("missing email is blank", sheet.cell(3, 2).value in (None, ""), True)
        check("missing phone is blank", sheet.cell(4, 3).value in (None, ""), True)
        check("address falls back to location", sheet.cell(3, 5).value, "Rome")

        check("email is a mailto link", sheet.cell(2, 2).hyperlink.target, "mailto:a@high.com")
        check("website is a link", sheet.cell(2, 4).hyperlink.target, "http://high.com")
        check("blank cell has no link", sheet.cell(4, 2).hyperlink, None)

        check("High is green", sheet.cell(2, 6).fill.fgColor.rgb, "00C6EFCE")
        check("Medium is amber", sheet.cell(3, 6).fill.fgColor.rgb, "00FFEB9C")
        check("Low is grey", sheet.cell(4, 6).fill.fgColor.rgb, "00D9D9D9")
        check("header row frozen", sheet.freeze_panes, "A2")
        check("filter covers the data", sheet.auto_filter.ref, "A1:F4")

        # An empty result must still be a valid workbook, never invented rows.
        empty = openpyxl.load_workbook(
            os.path.join(workdir, export_to_excel([], "nothing found")))["Leads"]
        check("empty run: header only", empty.max_row, 1)
    finally:
        os.chdir(original_cwd)


# ---------------------------------------------------------------------------
# pipeline wiring
# ---------------------------------------------------------------------------

def test_stdout_survives_odd_names() -> None:
    """Regression: an unprintable business name used to kill the run.

    On Windows a redirected stdout gets the locale encoding (cp1252), and
    printing a name it cannot represent raised UnicodeEncodeError - in the
    progress loop, after the scrape and before the export, so the run's whole
    output was lost. main() now reconfigures the stream to replace instead.
    """
    section("cli: stdout cannot be broken by a business name")

    import io

    import main as cli

    cli._make_stdout_unbreakable()
    check("stdout replaces instead of raising", sys.stdout.errors, "replace")

    # A stream that genuinely cannot encode the name, driven the way main.py
    # drives it. cp1252 has no Japanese, so this is the real failure case.
    original = sys.stdout
    narrow = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="replace")
    try:
        sys.stdout = narrow
        lead = {"name": "カフェ 北京 Coffee", "email": "", "phone": "1", "website": ""}
        print(f"  [1/1] {lead['name'][:36]:38} -")   # the line that used to raise
        cli._print_summary("cafes in Tokyo", [lead], "leads_cafes.xlsx")
        outcome = "printed"
    except UnicodeEncodeError as exc:
        outcome = f"raised UnicodeEncodeError: {exc}"
    finally:
        sys.stdout = original
        narrow.close()
    check("unprintable name reaches the export", outcome, "printed")

    # A stream with no reconfigure() at all must not bring the helper down.
    original = sys.stdout
    try:
        sys.stdout = io.StringIO()
        cli._make_stdout_unbreakable()
        outcome = "tolerated"
    except Exception as exc:
        outcome = f"raised {type(exc).__name__}"
    finally:
        sys.stdout = original
    check("stream without reconfigure() tolerated", outcome, "tolerated")


def test_pipeline_contract() -> None:
    """The stages have to agree on the shape of a lead dict, end to end."""
    section("pipeline: stages fit together")

    parsed = parse_prompt("find me coffee shops in Austin, Texas")
    query = build_query(parsed["category"], parsed["location"])
    check("prompt -> query", query, "coffee shops in Austin, Texas")

    # What the scraper hands on, with the enricher's contribution filled in.
    lead = {"name": "Jo's Coffee", "phone": "(512) 469-9003",
            "website": "http://joscoffee.com", "address": "242 W 2nd St, Austin, TX",
            "location": "Austin, Texas", "email": "info@joscoffee.com"}
    lead["quality"] = score_lead(lead)
    check("complete lead scores High", lead["quality"], "High")

    original_cwd = os.getcwd()
    workdir = tempfile.mkdtemp(prefix="leadforge-test-")
    try:
        os.chdir(workdir)
        filename = export_to_excel([lead], parsed["category"])
        sheet = openpyxl.load_workbook(os.path.join(workdir, filename))["Leads"]
        check("exported row matches the lead",
              [sheet.cell(2, c).value for c in range(1, 7)],
              ["Jo's Coffee", "info@joscoffee.com", "(512) 469-9003",
               "http://joscoffee.com", "242 W 2nd St, Austin, TX", "High"])
    finally:
        os.chdir(original_cwd)


def main() -> int:
    print("=" * 66)
    print(" LEAD AGENT - OFFLINE TEST SUITE")
    print("=" * 66)

    for test in (
        test_parser,
        test_scraper_helpers,
        test_enricher_filter,
        test_enricher_extraction,
        test_enricher_fail_soft,
        test_scorer,
        test_exporter,
        test_stdout_survives_odd_names,
        test_pipeline_contract,
    ):
        test()

    print("\n" + "=" * 66)
    if _failures:
        print(f" {len(_failures)} FAILED, {_passed} passed")
        for failure in _failures:
            print(f"   x {failure}")
        print("=" * 66)
        return 1

    print(f" ALL {_passed} CHECKS PASSED")
    print("=" * 66)
    return 0


if __name__ == "__main__":
    sys.exit(main())
