# Lead Generation Agent

A Python agent that turns a plain-English prompt into a spreadsheet of sales leads.

Give it `"dentists in Manchester"` and it drives **Bing Maps** with **Playwright**,
collects the businesses it finds, then — the part that matters — **follows each
business's website and crawls it for a contact email**, which maps never publish.
Every lead is scored **High / Medium / Low** on how reachable it is, and the results
are written to a styled Excel file with the best leads at the top.

```
$ python main.py "dentists in Manchester" -n 12

Searching Bing Maps for: dentists in Manchester
Found 12 businesses. Crawling their websites for emails...
  11 of 12 publish a website to crawl.

  [ 1/12] The Vallance Dental Centre             reception@vallancedentalcentre.com
  [ 2/12] Manchester Dental Practice             info@manchesterdentalpractice.co.uk
  [ 3/12] Metal Free Dentist                     info@metalfreedentist.co.uk
  [ 4/12] Bupa Dental Care Manchester            -
  ...

====================================================
 LEAD GENERATION SUMMARY
====================================================
 Search query      : dentists in Manchester
 Leads collected   : 12
 Emails enriched   : 6/12
 Phone numbers     : 12/12
 Quality           : 6 High / 5 Medium / 1 Low
 Saved to          : leads_dentists.xlsx
====================================================
```

---

## Install

Requires **Python 3.10+** (Playwright needs it).

```bash
python -m venv venv
venv\Scripts\activate          # Windows
# source venv/bin/activate     # macOS / Linux

pip install -r requirements.txt
```

### Configure the browser (required — don't skip)

Playwright needs its own Chromium build. Installing the pip package is not enough:

```bash
playwright install chromium
```

This downloads ~150MB on first run. Without it every search fails to launch a browser.

## Run

```bash
python main.py "coffee shops in Seattle"
python main.py "law firms in Austin, Texas" -n 25
python main.py                       # no argument → prompts you interactively
```

| Flag | Meaning |
|---|---|
| `-n`, `--max-results` | Maximum leads to collect (default 20) |
| `--show-browser` | Run Chromium visibly so you can watch it drive the map |

`--show-browser` is for demos and for debugging a selector that has stopped
matching — you see the real browser open Bing Maps, the results panel populate and
the scroll pull in more listings. It runs slower than the default headless mode
(~49s vs ~25s for four leads) because actions are deliberately paced to stay
legible. Don't close the window mid-run.

### Web UI

There is also a browser front-end over the same pipeline:

```bash
streamlit run app.py          # then open http://localhost:8501
```

Type a prompt — or click one of the example chips — watch the live progress panel,
read the results table, download the spreadsheet. It imports the same `agent/`
modules the CLI does; it is a presentation layer, not a second implementation.
Give the page a few seconds to finish loading before typing.

Two details in the UI are deliberate rather than decorative:

- **The scrape phase shows a travelling wave, not a percentage.** From outside
  `search_leads` there is no way to know how far along it is, so a bar creeping
  toward an invented number would claim knowledge the page doesn't have. The
  enrichment phase is a loop the page owns, so that one gets a real bar.
- **The quality meter uses stronger colours than the spreadsheet's pale fills.**
  Those fills are mixed to sit behind black text in Excel; side by side in a meter,
  green against amber is below the threshold most people can reliably separate. The
  *pills* still use the spreadsheet colours verbatim, and always spell the tier out,
  so colour is never the only thing carrying the meaning.

The CLI is the deliverable and needs none of this; `streamlit` is the only
dependency in `requirements.txt` that exists solely for the UI.

### Where the file lands

The workbook is written to **the directory you run the command from**, named
`leads_<topic>.xlsx` — so `"dentists in Manchester"` produces `leads_dentists.xlsx`.
The filename is printed in the summary block at the end of every run.

Columns: **Business Name · Email · Phone Number · Website · Location · Quality**

Rows are sorted best-first, the header is frozen, emails and websites are clickable,
and the Quality cell is colour-coded green / amber / grey.

---

## Screenshots

<!-- Drop your images into docs/screenshots/ using these exact filenames and they
     will appear here automatically. Delete any row you don't have a shot for. -->

**Web UI — before a search**

<img width="632" height="266" alt="image" src="https://github.com/user-attachments/assets/9d71621d-918b-4708-b0bb-fed850888d52" />

**Web UI — search running**

<img width="614" height="275" alt="image" src="https://github.com/user-attachments/assets/bd2306a6-45a4-4088-9f34-029245ae45d5" />

**Web UI — results**

<img width="638" height="277" alt="image" src="https://github.com/user-attachments/assets/b11dcc9d-3398-41e0-9810-27819c39bd7c" />

**CLI**

<img width="632" height="278" alt="image" src="https://github.com/user-attachments/assets/f9d0dc1e-a3d2-4437-b016-721b6402b1b7" />
<img width="635" height="284" alt="image" src="https://github.com/user-attachments/assets/a2d2ed25-0c1c-4a1b-8d3f-c060ba60fa5b" />


**The exported spreadsheet**

<img width="635" height="182" alt="image" src="https://github.com/user-attachments/assets/d8f93a44-e3e0-4fdf-9e14-d63501c8344b" />

---

## How it works

```
prompt ─▶ [1] parse intent    → {category, location}
         [2] browser search   → Playwright drives Bing Maps
         [3] extract listings → name, phone, website, address
         [4] ENRICH  ★        → visit each website, crawl /contact, regex an email
         [5] score quality    → High / Medium / Low
         [6] export           → styled leads_<topic>.xlsx, best leads first
         [7] summary          → query, counts, filename
```

One file per stage, in [agent/](agent/): `parser.py`, `scraper.py`, `enricher.py`,
`scorer.py`, `exporter.py`. Each does one job and can be tested on its own.

### ★ Email enrichment — the interesting part

Bing and Google Maps give you a phone number and a website, but almost never an
email. That missing field is the difference between a business directory and a list
a salesperson can actually work, so the agent goes and gets it:

1. Fetch the business homepage.
2. Read any `mailto:` links — the strongest possible signal, since a `mailto:`
   *is* an email rather than something that merely looks like one.
3. Scan the visible text, with `<script>`/`<style>` stripped so asset URLs can't match.
4. If nothing yet, find and fetch the best `contact` / `about` page and repeat.
5. Prefer an address on the business's own domain — a Gmail address in a footer is
   usually the webmaster, not the business.

The naive version of this — running the email regex over raw HTML — produces
garbage. `logo@2x.png` matches the pattern perfectly, and so does prose like
"follow our facebook page@dr.bengregory". Extracted addresses are therefore filtered
against known asset extensions, placeholder domains (`example.com`, `wixpress.com`),
cache-busting hex hashes, and a real-TLD check.

**Hit rate is around 50%** on live sites. That is the honest number: plenty of small
businesses only expose a contact *form*, and no crawler can invent an address that
isn't published.

### Lead scoring

| Quality | Meaning |
|---|---|
| **High** | email **and** phone **and** website — reachable three ways |
| **Medium** | any two of the three |
| **Low** | one or none |

---

## Why these tools

**Playwright over Selenium.** The Bing Maps results panel is rendered by JavaScript
after the map settles. Playwright auto-waits for elements to appear instead of
requiring hand-tuned `sleep()` calls, which makes the scraper markedly less flaky.

**Bing Maps over Google Maps.** Google actively fights automation and reshuffles its
DOM often, so Google-based scrapers break constantly. Bing is far more stable to
drive — and it turned out to hand over structured data (below), which Google does not.

**requests + BeautifulSoup for the enrichment crawl, not Playwright.** Contact pages
are ordinary static HTML. Booting a browser for each one would be an order of
magnitude slower for no benefit. The browser earns its keep on the JS-heavy map; it
would be dead weight on a contact page.

**openpyxl over csv.** The whole point of the Quality column is seeing it at a
glance, which needs colour fills, a frozen header and clickable links.

### The detail worth knowing

Bing renders each result card with a `data-entity` attribute containing a JSON record
of the business:

```json
{"entity": {"title": "Onda Origins Cafe & Roastery",
            "address": "5600 Rainier Ave S, Seattle, WA 98118",
            "phone": "(206) 313-9765",
            "website": "https://ondaorigins.com/..."}}
```

Reading that JSON is much more durable than scraping rendered text, because Bing's
visible CSS classes are hashed module names (`listingItem_fPE1q`) that rotate between
deployments. The scraper parses the JSON first and falls back to parsing the card's
text only if the attribute ever disappears — so a Bing redesign degrades the agent
instead of breaking it.

---

## Design decisions and limits

**Missing data is left blank, never faked.** If a business publishes no phone, the
cell is empty. If a search returns nothing, the agent says so and writes no file
rather than inventing placeholder rows — a lead sheet with fake businesses in it is
worse than no lead sheet.

**Bing decides how many results a query gets.** Some searches return a scrollable
panel of ~24 businesses; others return a 5-card summary that never grows no matter
how long you wait. `-n` is an upper bound, not a guarantee, and the agent will not
pad the list to reach it.

**Be specific about the location.** Bing geocodes the location out of the prompt, and
an ambiguous city name makes it silently fall back to *the machine's own location*.
`"coffee shops in Portland"` run from outside the US returns nothing useful, while
`"coffee shops in Portland, Oregon"` works perfectly. The agent detects this case —
a panel with almost no listings — retries, and then reports an honest empty result
with a suggestion, rather than handing back businesses from the wrong continent.

This is also why the scraper does **not** use Bing's `where1=` parameter, which looks
like the obvious way to pass a location: it happily returns a full panel of *local*
businesses while appearing to have searched the requested city. Confidently
wrong-location leads are worse than no leads.

**It fails soft, everywhere.** Dead domains, expired certificates, timeouts, 403s and
malformed listings are all caught and turned into empty fields. One bad website
cannot end a run.

**It's polite.** A real User-Agent, a delay between requests, capped page fetches per
site, and hard timeouts. It collects only public business-listing data.

**Intent parsing is regex, not an LLM.** The prompts are short and formulaic
(`"<category> in <location>"`), so splitting on the last `" in "` is honest and has
no dependencies. An LLM parser would handle messier phrasing — that's future work
below, not something being claimed here.

**Runtime is a few minutes.** Roughly 20-30s for the map plus ~10s per website
crawled, run sequentially to stay polite. Crawling concurrently would be the obvious
speedup.

### Future work

- LLM-based intent parsing for messier prompts ("find me somewhere to get coffee near downtown Austin")
- Concurrent enrichment with a per-domain rate limit
- Contact-form detection, so "has a form but no email" is distinguishable from "no contact route"
- Deduplicating chains that list each branch separately

---

## Tests

```bash
python tests/test_agent.py
```

109 checks, no pytest, no network, under a second. It covers prompt parsing, the
card/text parsers, the email credibility filter and HTML extraction, the scoring
rules, the styled export read back cell by cell, and the fail-soft paths
(empty / `None` / dead domain).

The two stages that talk to the internet are deliberately **not** asserted against
live pages — a test that breaks when a bakery redesigns its homepage is a test
everyone learns to ignore. Their pure logic is covered above; the live run is the
manual check:

```bash
python main.py "coffee shops in Austin, Texas" -n 6
```

---

## Deployment

**This is a CLI tool, and that's the deliverable.** Run it locally as documented above.

`app.py` is a working Streamlit front-end over the same pipeline (see
[Web UI](#web-ui)). To host it, deploy the container to **Railway, Render or
Fly.io**.

**Not Vercel.** Vercel is built for short-lived serverless frontend functions; this
agent drives a real headless browser for minutes at a time. Chromium alone is ~300MB,
which is awkward-to-impossible inside serverless size limits, and function timeouts
measured in seconds would kill a run mid-scrape. Long-lived containers are the right
shape for browser automation.

---

## Project layout

```
lead-gen-agent/
├── README.md
├── requirements.txt
├── .gitignore            # excludes venv/, __pycache__/, generated .xlsx
├── main.py               # CLI entry point: runs the pipeline, prints the summary
├── app.py                # optional Streamlit UI over the same pipeline
├── .streamlit/
│   └── config.toml       # theme for the web UI
├── agent/
│   ├── parser.py         # [1] prompt → {category, location}
│   ├── scraper.py        # [2][3] Playwright → Bing Maps → raw leads
│   ├── enricher.py       # [4] ★ crawl the website for an email
│   ├── scorer.py         # [5] High / Medium / Low
│   └── exporter.py       # [6] styled leads_<topic>.xlsx
├── tests/
│   └── test_agent.py     # offline suite: python tests/test_agent.py
└── docs/
    └── screenshots/      # images used by the Screenshots section above
```

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Executable doesn't exist at ...chrome.exe` | Run `playwright install chromium` |
| `No businesses found for that search` | Usually an ambiguous city. Add a state/country: `"Portland, Oregon"`, not `"Portland"` |
| Results are from your own city, not the one you asked for | Same cause — qualify the location as above |
| Fewer leads than `-n` | Bing served fewer results for that query — see above |
| Few emails found | Normal: many small businesses publish only a contact form |

---

## 👩‍💻 Author

**Manal Manzoor**  
Software Engineering Student  
COMSATS University Islamabad, Wah Campus

GitHub: [@manalmanzoor](https://github.com/manalmanzoor)

⭐ If you found this project interesting, consider giving it a star!
