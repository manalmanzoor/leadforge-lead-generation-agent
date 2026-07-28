"""Lead generation agent - CLI entry point.

    python main.py "coffee shops in Seattle"
    python main.py                 # prompts interactively

Pipeline: parse -> scrape -> enrich -> score -> export -> summary.
"""

from __future__ import annotations

import argparse
import sys

from agent.enricher import enrich_email
from agent.exporter import export_to_excel
from agent.parser import build_query, parse_prompt
from agent.scorer import score_lead
from agent.scraper import search_leads

DEFAULT_MAX_RESULTS = 20


def _make_stdout_unbreakable() -> None:
    """Never let an unprintable business name end a run.

    Windows gives a redirected stdout the locale encoding (cp1252), not UTF-8.
    Business names routinely contain characters that codec cannot represent -
    an en-dash, a Japanese cafe name - and printing one raises
    UnicodeEncodeError. That happens in the progress loop, *after* the minutes
    of scraping and before the export, so a single accented name would throw
    away the entire run's work.

    errors="replace" keeps the console's own encoding (so accented Latin names
    still render properly) and degrades anything unrepresentable to "?" instead
    of raising.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, OSError, ValueError):
            pass  # already-wrapped or exotic stream - not worth failing over


def run(
    prompt: str,
    max_results: int = DEFAULT_MAX_RESULTS,
    show_browser: bool = False,
) -> int:
    """Run the full pipeline. Returns the number of leads saved."""
    parsed = parse_prompt(prompt)
    category, location = parsed["category"], parsed["location"]
    query = build_query(category, location)

    if not query:
        print("Could not read a business type from that prompt.")
        print('Try something like: "coffee shops in Seattle"')
        return 0

    print(f"\nSearching Bing Maps for: {query}")
    if not location:
        print("  note: no location found in the prompt - results may be broad.")
    if show_browser:
        print("  opening a visible browser window - don't close it mid-run.")

    leads = search_leads(
        category, location, max_results=max_results, headless=not show_browser
    )

    if not leads:
        # Report the empty result honestly rather than inventing placeholder
        # rows - a lead file with fake businesses in it is worse than no file.
        print("\nNo businesses found for that search.")
        if location:
            # Bing geocodes the location from the prompt, and an ambiguous city
            # name ("Portland") makes it fall back to the machine's own area.
            # Adding a state or country resolves it.
            print(f'Bing could not pin down "{location}". Try adding a state or country,')
            print(f'  e.g. "{category} in {location}, Oregon" instead of "{category} in {location}".')
        else:
            print("Try adding a location, e.g. \"coffee shops in Seattle\".")
        return 0

    print(f"Found {len(leads)} businesses. Crawling their websites for emails...")

    with_site = sum(1 for lead in leads if lead.get("website"))
    print(f"  {with_site} of {len(leads)} publish a website to crawl.\n")

    for index, lead in enumerate(leads, start=1):
        lead["email"] = enrich_email(lead.get("website", ""))
        lead["quality"] = score_lead(lead)

        marker = lead["email"] or "-"
        print(f"  [{index:>2}/{len(leads)}] {lead['name'][:36]:38} {marker}")

    filename = export_to_excel(leads, category or query)
    _print_summary(query, leads, filename)
    return len(leads)


def _print_summary(query: str, leads: list, filename: str) -> None:
    counts = {"High": 0, "Medium": 0, "Low": 0}
    for lead in leads:
        counts[lead.get("quality", "Low")] = counts.get(lead.get("quality", "Low"), 0) + 1

    emails = sum(1 for lead in leads if lead.get("email"))
    phones = sum(1 for lead in leads if lead.get("phone"))

    print("\n" + "=" * 52)
    print(" LEAD GENERATION SUMMARY")
    print("=" * 52)
    print(f" Search query      : {query}")
    print(f" Leads collected   : {len(leads)}")
    print(f" Emails enriched   : {emails}/{len(leads)}")
    print(f" Phone numbers     : {phones}/{len(leads)}")
    print(f" Quality           : {counts['High']} High / "
          f"{counts['Medium']} Medium / {counts['Low']} Low")
    print(f" Saved to          : {filename}")
    print("=" * 52 + "\n")


def main() -> None:
    _make_stdout_unbreakable()

    parser = argparse.ArgumentParser(
        description="Find businesses from a natural-language prompt and export scored leads to Excel."
    )
    parser.add_argument("prompt", nargs="*", help='e.g. "coffee shops in Seattle"')
    parser.add_argument(
        "-n", "--max-results", type=int, default=DEFAULT_MAX_RESULTS,
        help=f"maximum leads to collect (default {DEFAULT_MAX_RESULTS})",
    )
    parser.add_argument(
        "--show-browser", action="store_true",
        help="run Chromium visibly so you can watch it drive the map",
    )
    args = parser.parse_args()

    prompt = " ".join(args.prompt).strip()
    if not prompt:
        try:
            prompt = input("Enter a lead prompt (e.g. 'coffee shops in Seattle'): ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return

    if not prompt:
        print('Please provide a prompt, e.g. "coffee shops in Seattle".')
        sys.exit(1)

    try:
        run(
            prompt,
            max_results=max(1, args.max_results),
            show_browser=args.show_browser,
        )
    except KeyboardInterrupt:
        print("\nInterrupted - nothing was saved.")
        sys.exit(130)


if __name__ == "__main__":
    main()
