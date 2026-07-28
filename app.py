"""Streamlit UI for the lead generation agent.

This is a *wrapper*, not a second implementation. Every stage still comes from
the agent package - parser, scraper, enricher, scorer, exporter - exactly as the
CLI uses them. The only thing this file adds is presentation and progress.

It deliberately does not call main.run(): that function is the CLI's
presentation layer (it prints to stdout and cannot report progress to a UI).

    streamlit run app.py
"""

from __future__ import annotations

import html
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import streamlit as st

from agent.enricher import enrich_email
from agent.exporter import export_to_excel
from agent.parser import build_query, parse_prompt
from agent.scorer import QUALITY_ORDER, score_lead, sort_key
from agent.scraper import search_leads

APP_NAME = "LeadForge"
TAGLINE = "Turn a sentence into a sales pipeline."

HELP_MAX_LEADS = (
    "An upper bound, not a promise. Bing decides how many results a query "
    "actually returns, and the agent never pads the list to reach this number."
)

# (icon, query). The icon is only decoration - the query is what gets searched,
# and these three are the ones the README documents as reliable for a demo.
EXAMPLE_QUERIES = [
    ("☕", "coffee shops in Austin, Texas"),
    ("\U0001F9B7", "dentists in Manchester"),
    ("\U0001F9C1", "bakeries in Chicago"),
]

# Two sets of quality colours, because they do two different jobs.
#
# The pills reuse the spreadsheet's own fills verbatim (agent/exporter.py) so the
# page and the exported file are visibly the same product. Those fills are pale
# by design - fine behind a word, since the tier is always spelled out.
#
# The meter is a different job: its segments sit side by side and get compared,
# so they need colours that are actually separable. The pale fills are not -
# green against amber measures ΔE 8.6 to normal vision, below the readable floor.
# These stronger steps measure ΔE 20.8 normal / 9.1 protan instead. Grey stays
# deliberately neutral: "Low" is the absence of contact routes, not a hue.
QUALITY_STYLES = {
    "High": {"bg": "#C6EFCE", "fg": "#046C3B"},
    "Medium": {"bg": "#FFEB9C", "fg": "#8A5B00"},
    "Low": {"bg": "#E4E7EC", "fg": "#5B6472"},
}
QUALITY_METER = {"High": "#1BAF7A", "Medium": "#EDA100", "Low": "#8A8A8A"}

# Inline SVG rather than an icon font: no external request, and it inherits
# currentColor so one glyph works in every tint below.
ICONS = {
    "search": (
        '<circle cx="11" cy="11" r="7"/><path d="M20 20l-4.3-4.3"/>'
    ),
    "people": (
        '<path d="M16 19v-1a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v1"/>'
        '<circle cx="9" cy="7" r="4"/><path d="M22 19v-1a4 4 0 0 0-3-3.9"/>'
        '<path d="M16 3.1a4 4 0 0 1 0 7.8"/>'
    ),
    "target": (
        '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/>'
        '<circle cx="12" cy="12" r="1.5"/>'
    ),
    "shield": (
        '<path d="M12 3l7 3v6c0 4.5-3 7.8-7 9-4-1.2-7-4.5-7-9V6z"/>'
        '<path d="M9 12.5l2 2 4-4.5"/>'
    ),
    "rocket": (
        '<path d="M12 3c3.5 1.5 6 5 6 9l-3 3H9l-3-3c0-4 2.5-7.5 6-9z"/>'
        '<circle cx="12" cy="10" r="1.6"/><path d="M9 15l-2 5 5-2 5 2-2-5"/>'
    ),
    "chart": (
        '<path d="M4 20h16"/><path d="M7 20v-6"/><path d="M12 20V7"/>'
        '<path d="M17 20v-9"/>'
    ),
    "bolt": '<path d="M13 2L5 13h5l-1 9 8-11h-5l1-9z"/>',
    # A concave four-point star reads as a sparkle at small sizes; a convex one
    # collapses into a plus sign by about 14px.
    "sparkle": (
        '<path d="M12 4C12.7 9 15 11.3 20 12c-5 .7-7.3 3-8 8'
        '-.7-5-3-7.3-8-8 5-.7 7.3-3 8-8z"/>'
    ),
    "help": (
        '<circle cx="12" cy="12" r="9"/>'
        '<path d="M9.5 9.2a2.6 2.6 0 0 1 5 .9c0 1.7-2.5 2.1-2.5 2.6"/>'
        '<path d="M12 16.6h.01"/>'
    ),
}

# The four cards below the fold. Every claim here has to be one the agent
# actually delivers - see the note in render_features().
FEATURES = [
    ("target", "#2563EB", "#EFF4FF", "Prompt Targeting",
     "Reads the business type and location out of your sentence"),
    ("shield", "#0E9F6E", "#E9F8F1", "Scored Leads",
     "Ranked High / Medium / Low by how many ways you can reach them"),
    ("rocket", "#7C4DEE", "#F3EFFE", "Email Enrichment",
     "Crawls each business site for the address maps never publish"),
    ("chart", "#E08600", "#FEF4E4", "Sales Ready",
     "Download a styled spreadsheet and start your outreach"),
]


def _icon(name: str, size: int = 18, stroke: float = 1.7, fill: bool = False) -> str:
    """Wrap one of the ICONS paths in an <svg> at the requested size."""
    paint = 'fill="currentColor" stroke="none"' if fill else (
        f'fill="none" stroke="currentColor" stroke-width="{stroke}" '
        'stroke-linecap="round" stroke-linejoin="round"'
    )
    return (
        f'<svg viewBox="0 0 24 24" width="{size}" height="{size}" {paint} '
        f'aria-hidden="true">{ICONS[name]}</svg>'
    )


# --------------------------------------------------------------------------
# Pipeline
# --------------------------------------------------------------------------

def run_pipeline(prompt: str, max_results: int, panel) -> dict:
    """parse -> scrape -> enrich -> score -> export, reporting progress as it goes.

    `panel` is a st.empty() the caller has already placed on the page, so the
    progress card appears where the layout wants it rather than wherever this
    function happened to be called from.
    """
    parsed = parse_prompt(prompt)
    category, location = parsed["category"], parsed["location"]
    query = build_query(category, location)

    result = {
        "query": query,
        "category": category,
        "location": location,
        "leads": [],
        "filename": "",
        "data": b"",
    }

    if not query:
        result["error"] = "Could not read a business type from that prompt."
        return result

    started = time.time()

    # --- phase 1: scrape -----------------------------------------------------
    # Two reasons this runs on a worker thread rather than inline:
    #
    #   1. Playwright's sync API refuses to run in a thread that owns a live
    #      asyncio event loop, which Streamlit's script runner can have. Left
    #      unguarded it fails *silently* - search_leads catches the error and
    #      returns zero leads, so the UI would report "no businesses found" for
    #      what is really a crash. A plain worker thread has no loop of its own.
    #   2. It frees this thread to keep repainting the progress panel. The
    #      scrape is opaque from out here, so the panel shows a travelling wave
    #      plus a live elapsed clock - without the clock a 60-second wait reads
    #      as a hung page.
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(search_leads, category, location, max_results)
        while not future.done():
            _render_run_panel(
                panel,
                phase="Searching Bing Maps",
                note=f"Driving a real browser for “{query}” "
                     "— usually 30-60 seconds.",
                elapsed=time.time() - started,
                indeterminate=True,
            )
            time.sleep(0.35)
        leads = future.result()

    if not leads:
        panel.empty()
        result["leads"] = []
        return result

    # --- phase 2: enrich -----------------------------------------------------
    # A loop we own, so this bar reports real progress rather than a guess.
    found = 0
    for index, lead in enumerate(leads, start=1):
        website = lead.get("website", "")
        _render_run_panel(
            panel,
            phase="Crawling websites for emails",
            note=_pretty_domain(website) or "no website to crawl",
            elapsed=time.time() - started,
            fraction=(index - 1) / len(leads),
            counter=f"{index}/{len(leads)} · {found} found",
        )

        lead["email"] = enrich_email(website)
        lead["quality"] = score_lead(lead)
        if lead["email"]:
            found += 1

    # --- phase 3: export -----------------------------------------------------
    filename = export_to_excel(leads, category or query)
    path = Path(filename)
    result["filename"] = filename
    result["data"] = path.read_bytes() if path.exists() else b""

    _render_run_panel(
        panel,
        phase=f"Done — {len(leads)} leads, {found} with an email",
        note=f"Spreadsheet ready: {filename}",
        elapsed=time.time() - started,
        fraction=1.0,
        done=True,
    )

    result["leads"] = leads
    return result


def _render_run_panel(placeholder, phase: str, note: str, elapsed: float,
                      fraction: float = 0.0, counter: str = "",
                      indeterminate: bool = False, done: bool = False) -> None:
    """Re-render the live progress card in place.

    Streamlit's own st.status renders collapsed default chrome that hides the
    detail and clashes with the rest of the page, so the panel is hand-built.

    The scrape phase gets a travelling wave rather than a percentage, because
    out here we genuinely do not know how far along it is - a bar creeping
    toward a made-up number would be a lie about progress we cannot measure.
    """
    minutes, seconds = divmod(int(elapsed), 60)
    clock = f"{minutes}m {seconds:02d}s" if minutes else f"{seconds}s"

    if done:
        mark = f'<span class="lf-run-mark lf-run-mark-done">{_icon("sparkle", 18, fill=True)}</span>'
    else:
        mark = '<span class="lf-run-mark"><span class="lf-radar"></span></span>'

    if indeterminate:
        # Two offset sine paths sliding past each other - the same shape as the
        # mockup, and honest about being a heartbeat rather than a measurement.
        visual = (
            '<div class="lf-wave"><svg viewBox="0 0 240 40" preserveAspectRatio="none">'
            '<path d="M0 20 Q 30 2 60 20 T 120 20 T 180 20 T 240 20"/>'
            '<path d="M0 20 Q 30 2 60 20 T 120 20 T 180 20 T 240 20"/>'
            "</svg></div>"
        )
    else:
        visual = (
            '<div class="lf-run-track">'
            f'<div class="lf-run-fill" style="width:{fraction * 100:.1f}%"></div>'
            "</div>"
        )

    # Assembled flat, with no newlines at all. An indented template here is a
    # trap: when `counter` is empty the placeholder leaves a whitespace-only
    # line, markdown reads that as the end of the raw-HTML block, and every
    # element after it - the clock included - silently stops rendering.
    counter_html = (
        f'<div class="lf-run-counter">{html.escape(counter)}</div>' if counter else ""
    )
    placeholder.markdown(
        f'<div class="lf-run{" lf-run-done" if done else ""}">'
        f"{mark}"
        f'<div class="lf-run-body">'
        f'<div class="lf-run-phase">{html.escape(phase)}</div>'
        f'<div class="lf-run-note">{html.escape(note)}</div>'
        f"</div>"
        f'<div class="lf-run-visual">{visual}{counter_html}</div>'
        f'<div class="lf-run-clock">{clock}</div>'
        f"</div>",
        unsafe_allow_html=True,
    )


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------

def render_header() -> None:
    """Wordmark on the left, what-this-is badge on the right."""
    st.markdown(
        f"""
        <div class="lf-header">
          <div class="lf-brand-group">
            <span class="lf-logo">
              <!-- A horseshoe magnet: outer arc, inner arc, and the two pole
                   faces capped flat, plus one sparkle. Drawn as strokes so it
                   stays legible at 26px on the gradient. -->
              <svg viewBox="0 0 24 24" width="27" height="27" aria-hidden="true"
                   fill="none" stroke="#fff" stroke-width="2.1"
                   stroke-linecap="round" stroke-linejoin="round">
                <path d="M6 6.5v5.5a6 6 0 0 0 12 0V6.5"/>
                <path d="M10.2 6.5v5.5a1.8 1.8 0 0 0 3.6 0V6.5"/>
                <path d="M6 6.5h4.2M13.8 6.5H18"/>
                <path d="M19.4 17.6l.5 1.5 1.5.5-1.5.5-.5 1.5-.5-1.5-1.5-.5
                         1.5-.5z" fill="#fff" stroke-width="1"/>
              </svg>
            </span>
            <div>
              <div class="lf-brand">Lead<span class="lf-brand-accent">Forge</span></div>
              <p class="lf-tagline">{TAGLINE}</p>
            </div>
          </div>
          <div class="lf-badge">
            <span class="lf-badge-icon">{_icon('bolt', 17, fill=True)}</span>
            <div>
              <div class="lf-badge-title">Browser-Driven Lead Discovery</div>
              <div class="lf-badge-sub">Real Chromium, real listings, no guessing</div>
            </div>
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_search_card() -> tuple:
    """The prompt box and the Find Leads button. Returns (prompt, clicked)."""
    with st.container(key="lf_search"):
        st.markdown(
            f"""<div class="lf-card-head">
                  <span class="lf-card-icon">{_icon('search', 18)}</span>
                  <span class="lf-card-label">What leads do you need?</span>
                </div>""",
            unsafe_allow_html=True,
        )

        left, right = st.columns([5, 1.35], vertical_alignment="bottom")
        with left:
            prompt = st.text_input(
                "Prompt", key="prompt_input", label_visibility="collapsed",
                placeholder="coffee shops in Austin, Texas",
            )
        with right:
            clicked = st.button("Find Leads", type="primary", use_container_width=True)

        st.markdown(
            f"""<div class="lf-hint">{_icon('sparkle', 14, fill=True)}
                  <span>Describe the business type and where to look. Qualify
                  ambiguous cities — <em>Portland, Oregon</em> rather than
                  <em>Portland</em>.</span>
                </div>""",
            unsafe_allow_html=True,
        )

    return prompt, clicked


def render_examples(scope: str, label: str = "Try an example") -> None:
    """A row of one-click example prompts.

    `scope` only namespaces the widget keys - Streamlit requires every button on
    the page to have a unique key, and this renders in two places (under the
    search box, and again in the empty state as a way out).

    Clicking one fills the box rather than searching immediately: a scrape takes
    minutes, so starting one on a stray click would be a poor trade.
    """
    st.markdown(f'<div class="lf-eyebrow">{html.escape(label)}</div>',
                unsafe_allow_html=True)

    # Highlight the chip that matches what is currently in the box, so the page
    # shows which example is loaded instead of leaving all three looking unused.
    current = str(st.session_state.get("prompt_input") or "").strip().lower()

    columns = st.columns([1] * len(EXAMPLE_QUERIES) + [0.55])
    for index, (icon, example) in enumerate(EXAMPLE_QUERIES):
        with columns[index]:
            st.button(
                f"{icon} {example}",
                key=f"example_{scope}_{index}",
                on_click=_use_example,
                args=(example,),
                use_container_width=True,
            )
        if example.lower() == current:
            # Streamlit stamps st-key-<key> on the widget's container, which is
            # the only per-widget hook it exposes - no wrapper div needed.
            st.markdown(
                f"<style>.st-key-example_{scope}_{index} button "
                "{ border-color:#2563EB !important; background:#EFF4FF !important;"
                "  color:#1D4ED8 !important; }</style>",
                unsafe_allow_html=True,
            )


def render_max_leads() -> int:
    """The 'Maximum leads' card. Returns the chosen upper bound."""
    with st.container(key="lf_slider"):
        # A real third column for the help icon rather than absolute positioning:
        # Streamlit's own vertical blocks are position:relative, so an absolutely
        # positioned child anchors to one of those instead of to this card.
        left, right, helper = st.columns([1, 2.5, 0.14], vertical_alignment="center")
        with left:
            # Read the live value so the big number matches the thumb. The
            # widget below owns the key, so this is last frame's value on the
            # first paint only - and that is the default it is about to render.
            value = int(st.session_state.get("max_leads", 10))
            st.markdown(
                f"""<div class="lf-card-head lf-slider-head">
                      <span class="lf-card-icon">{_icon('people', 18)}</span>
                      <div>
                        <div class="lf-slider-label">Maximum leads</div>
                        <div class="lf-slider-value">{value}</div>
                      </div>
                    </div>""",
                unsafe_allow_html=True,
            )
        with right:
            # No help= here: collapsing the label hides Streamlit's tooltip icon
            # along with it, so the text would be unreachable. The title on the
            # icon below carries it instead.
            max_results = st.slider(
                "Maximum leads", min_value=5, max_value=30, value=10, step=5,
                key="max_leads", label_visibility="collapsed",
            )
        with helper:
            st.markdown(
                f'<span class="lf-slider-help" title="{HELP_MAX_LEADS}">'
                f'{_icon("help", 17)}</span>',
                unsafe_allow_html=True,
            )
    return max_results


def render_features() -> None:
    """Four cards describing what the agent does.

    Every line here is deliberately something the pipeline actually does. The
    parser is regex over the prompt, not a model (agent/parser.py says so, and
    the README lists LLM parsing as future work), nothing is "verified", and a
    ten-lead run takes minutes rather than seconds - so none of those get
    claimed. A front-end that oversells the agent makes the honest empty state
    two screens down read as a bug.
    """
    cards = "".join(
        f"""<div class="lf-feature" style="--accent:{accent};--tint:{tint}">
              <span class="lf-feature-icon">{_icon(icon, 19)}</span>
              <div class="lf-feature-title">{html.escape(title)}</div>
              <div class="lf-feature-body">{html.escape(body)}</div>
            </div>"""
        for icon, accent, tint, title, body in FEATURES
    )
    st.markdown(f'<div class="lf-features">{cards}</div>', unsafe_allow_html=True)


def render_metrics(leads: list) -> None:
    total = len(leads)
    emails = sum(1 for lead in leads if lead.get("email"))
    phones = sum(1 for lead in leads if lead.get("phone"))
    high = sum(1 for lead in leads if lead.get("quality") == "High")
    pct = f"{round(emails / total * 100)}% enriched" if total else ""

    cards = [
        ("Leads found", total, "from the map search"),
        ("With email", emails, pct),
        ("With phone", phones, "direct dial"),
        ("High quality", high, "reachable 3 ways"),
    ]

    st.markdown(
        '<div class="lf-metrics">'
        + "".join(
            f"""<div class="lf-metric">
                  <div class="lf-metric-value">{value}</div>
                  <div class="lf-metric-label">{html.escape(label)}</div>
                  <div class="lf-metric-sub">{html.escape(sub)}</div>
                </div>"""
            for label, value, sub in cards
        )
        + "</div>",
        unsafe_allow_html=True,
    )


def render_quality_strip(leads: list) -> None:
    total = len(leads) or 1
    counts = {tier: sum(1 for l in leads if l.get("quality") == tier)
              for tier in QUALITY_ORDER}

    # A 2px surface gap between segments, so touching fills stay countable
    # rather than blending into one band.
    segments = "".join(
        f'<div class="lf-seg" style="width:{counts[tier] / total * 100:.4f}%;'
        f'background:{QUALITY_METER[tier]}"></div>'
        for tier in QUALITY_ORDER
        if counts[tier]
    )
    legend = "".join(
        f'<span class="lf-legend-item">'
        f'<span class="lf-dot" style="background:{QUALITY_METER[tier]}"></span>'
        f"<strong>{counts[tier]}</strong> {tier}</span>"
        for tier in QUALITY_ORDER
    )

    st.markdown(
        f'<div class="lf-quality"><div class="lf-bar">{segments}</div>'
        f'<div class="lf-legend">{legend}</div></div>',
        unsafe_allow_html=True,
    )


def render_table(leads: list) -> None:
    """Hand-rendered table - a raw dataframe dump would lose the links and pills."""
    rows = []
    # Same sort key the exporter uses, so the page and the spreadsheet agree.
    for lead in sorted(leads, key=sort_key):
        quality = lead.get("quality", "Low")
        style = QUALITY_STYLES.get(quality, QUALITY_STYLES["Low"])
        name = html.escape(lead.get("name") or "Unknown")
        address = html.escape(lead.get("address") or lead.get("location") or "")
        email = lead.get("email") or ""
        phone = lead.get("phone") or ""
        website = lead.get("website") or ""

        email_cell = (
            f'<a href="mailto:{html.escape(email)}">{html.escape(email)}</a>'
            if email else '<span class="lf-blank">&mdash;</span>'
        )
        phone_cell = html.escape(phone) if phone else '<span class="lf-blank">&mdash;</span>'
        site_cell = (
            f'<a href="{html.escape(website)}" target="_blank" rel="noopener">'
            f"{html.escape(_pretty_domain(website))}</a>"
            if website else '<span class="lf-blank">&mdash;</span>'
        )

        rows.append(
            f"""<tr>
              <td><div class="lf-name">{name}</div>
                  <div class="lf-addr">{address}</div></td>
              <td>{email_cell}</td>
              <td class="lf-nowrap">{phone_cell}</td>
              <td>{site_cell}</td>
              <td><span class="lf-pill" style="background:{style['bg']};color:{style['fg']}">
                  {quality}</span></td>
            </tr>"""
        )

    # The sort is not self-evident from the rows alone, and it is the reason the
    # table is useful - say so rather than leaving it to be inferred.
    st.markdown(
        f'<div class="lf-table-cap">{len(rows)} '
        f'{"lead" if len(rows) == 1 else "leads"} &middot; '
        "most reachable first</div>",
        unsafe_allow_html=True,
    )

    st.markdown(
        f"""<div class="lf-table-wrap"><table class="lf-table">
              <thead><tr>
                <th>Business</th><th>Email</th><th>Phone</th>
                <th>Website</th><th>Quality</th>
              </tr></thead>
              <tbody>{''.join(rows)}</tbody>
            </table></div>""",
        unsafe_allow_html=True,
    )


def render_empty_state(location: str) -> None:
    """Bing's geocode fallback is the usual cause - explain it and offer a way out."""
    reason = (
        f"Bing could not pin down <strong>{html.escape(location)}</strong> and fell back "
        "to your own location. Ambiguous city names do this — adding a state or "
        "country usually fixes it."
        if location else
        "The search returned no businesses. Adding a location makes the search far "
        "more reliable."
    )
    st.markdown(
        f"""<div class="lf-empty">
              <div class="lf-empty-mark">{_icon('search', 22)}</div>
              <div class="lf-empty-title">No businesses found</div>
              <p class="lf-empty-body">{reason}</p>
            </div>""",
        unsafe_allow_html=True,
    )
    render_examples("empty", label="Try one of these instead")


def _use_example(example: str) -> None:
    st.session_state["prompt_input"] = example
    st.session_state.pop("result", None)


def _pretty_domain(url: str) -> str:
    """Strip the scheme so links read as domains rather than URLs."""
    if not url:
        return ""
    cleaned = url.split("://", 1)[-1]
    if cleaned.startswith("www."):
        cleaned = cleaned[4:]
    return cleaned.rstrip("/")[:44]


# --------------------------------------------------------------------------
# App
# --------------------------------------------------------------------------

def main() -> None:
    st.set_page_config(page_title=f"{APP_NAME} - Lead Generation Agent",
                       page_icon="⚡", layout="wide")
    st.markdown(CSS, unsafe_allow_html=True)

    render_header()
    prompt, go = render_search_card()
    render_examples("card")
    max_results = render_max_leads()

    # --- run --------------------------------------------------------------
    # Both slots are staked out before the pipeline starts, in the order the
    # layout wants them. That matters because run_pipeline blocks this thread
    # for minutes: anything not already on the page stays off it until the
    # scrape returns, so the feature cards have to exist *before* the call, not
    # after it, or the page sits empty below the progress card for the whole run.
    panel = st.empty()
    features = st.empty()

    result = st.session_state.get("result")
    if not result:
        # Before the first run there is nothing to report, so the space goes to
        # explaining what the agent does instead of sitting empty.
        with features.container():
            render_features()

    if go and prompt.strip():
        # Results live in session_state so clicking Download - which reruns the
        # whole script - does not kick off another multi-minute scrape.
        result = run_pipeline(prompt.strip(), max_results, panel)
        st.session_state["result"] = result
        features.empty()  # the results below take the space from here on
    elif go:
        st.warning("Enter a prompt first, for example “coffee shops in "
                   "Austin, Texas”.")

    if not result:
        return

    if result.get("error"):
        st.error(result["error"])
        with features.container():
            render_features()
        return

    leads = result["leads"]
    st.markdown('<div class="lf-divider"></div>', unsafe_allow_html=True)

    if not leads:
        render_empty_state(result.get("location", ""))
        return

    # --- results ----------------------------------------------------------
    category = html.escape(result.get("category") or "")
    location = html.escape(result.get("location") or "")
    st.markdown(
        f"""<div class="lf-result-head">
              <div class="lf-eyebrow">Results</div>
              <div class="lf-query"><span class="lf-cat">{category}</span>"""
        + (f'<span class="lf-in">in</span><span class="lf-loc">{location}</span>'
           if location else "")
        + "</div></div>",
        unsafe_allow_html=True,
    )

    render_metrics(leads)
    render_quality_strip(leads)
    render_table(leads)

    if result.get("data"):
        st.download_button(
            f"Download {result['filename']}",
            data=result["data"],
            file_name=result["filename"],
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            type="primary",
        )
        st.caption(
            "The same file the CLI produces — styled headers, colour-coded "
            "quality column, sorted best-first."
        )


CSS = """
<style>
  /* ---- tokens --------------------------------------------------------- */
  :root {
    --ink:        #0F172A;
    --ink-2:      #475569;
    --ink-3:      #94A3B8;
    --line:       #E7ECF5;
    --line-soft:  #F1F4F9;
    --brand:      #2563EB;
    --brand-deep: #1D4ED8;
    --brand-tint: #EFF4FF;
    --grad:       linear-gradient(135deg, #2563EB 0%, #4F46E5 100%);
    --card:       #FFFFFF;
  }

  /* ---- page shell ----------------------------------------------------- */
  #MainMenu, footer, header[data-testid="stHeader"] { visibility: hidden; }

  /* The page is a soft lavender wash; the app itself is one white sheet
     floating on it, which is what gives the layout its edge. */
  [data-testid="stAppViewContainer"] {
    background:
      radial-gradient(1100px 620px at 8% -8%, #EEF2FE 0%, rgba(238,242,254,0) 60%),
      radial-gradient(900px 700px at 104% 108%, #E8EEFD 0%, rgba(232,238,253,0) 62%),
      #F7F8FC;
  }
  /* Two flat decorations, drawn in CSS so they cost no requests: a dotted
     grid at the top-left and a wide arc sweeping the bottom-right. */
  [data-testid="stAppViewContainer"]::before {
    content: ""; position: fixed; top: 26px; left: 22px;
    width: 190px; height: 150px; pointer-events: none; z-index: 0;
    background-image: radial-gradient(#C9D4EE 1.5px, transparent 1.6px);
    background-size: 17px 17px;
    -webkit-mask-image: linear-gradient(115deg, #000 12%, transparent 72%);
            mask-image: linear-gradient(115deg, #000 12%, transparent 72%);
  }
  [data-testid="stAppViewContainer"]::after {
    content: ""; position: fixed; right: -170px; bottom: -240px;
    width: 620px; height: 620px; border-radius: 50%;
    border: 1.5px solid #DCE5F8; pointer-events: none; z-index: 0;
  }

  .block-container {
    position: relative; z-index: 1;
    max-width: 1180px;
    background: var(--card);
    border: 1px solid #EDF1F8;
    border-radius: 26px;
    box-shadow: 0 24px 70px -28px rgba(23,43,99,.20),
                0 2px 6px rgba(23,43,99,.04);
    padding: 2.4rem 2.6rem 2.9rem !important;
    margin-top: 2.1rem; margin-bottom: 3rem;
  }
  html, body, [class*="css"] { color: var(--ink); }

  /* ---- header --------------------------------------------------------- */
  .lf-header { display: flex; align-items: flex-start;
               justify-content: space-between; gap: 1.5rem;
               flex-wrap: wrap; margin-bottom: 1.9rem; }
  .lf-brand-group { display: flex; align-items: center; gap: .95rem; }
  .lf-logo { width: 46px; height: 46px; border-radius: 14px; flex: none;
             background: var(--grad); display: flex; align-items: center;
             justify-content: center;
             box-shadow: 0 8px 18px -6px rgba(37,99,235,.55); }
  .lf-brand { font-size: 1.95rem; font-weight: 800; letter-spacing: -.035em;
              line-height: 1.05; color: var(--ink); }
  .lf-brand-accent { color: var(--brand); }
  .lf-tagline { color: var(--ink-2); margin: .18rem 0 0; font-size: .95rem; }

  .lf-badge { display: flex; align-items: center; gap: .7rem;
              background: linear-gradient(135deg, #F4F7FF, #EEF3FE);
              border: 1px solid #DDE6FA; border-radius: 14px;
              padding: .7rem .95rem; }
  .lf-badge-icon { width: 34px; height: 34px; border-radius: 10px; flex: none;
                   background: #E1EAFE; color: var(--brand-deep);
                   display: flex; align-items: center; justify-content: center; }
  .lf-badge-title { font-size: .88rem; font-weight: 700; color: var(--brand-deep); }
  .lf-badge-sub { font-size: .76rem; color: var(--ink-2); margin-top: .05rem; }

  /* ---- cards ---------------------------------------------------------- */
  /* st.container(key=...) stamps st-key-<key> on the block, which is the only
     per-container hook Streamlit exposes - no wrapper markup needed. */
  .st-key-lf_search, .st-key-lf_slider {
    background: #FCFDFF; border: 1px solid var(--line);
    border-radius: 18px; padding: 1.15rem 1.3rem 1.2rem;
    /* the help icon is absolutely positioned against this card */
    position: relative;
  }
  .st-key-lf_slider { margin-top: 1.15rem; padding: 1rem 1.3rem; }

  .lf-card-head { display: flex; align-items: center; gap: .7rem;
                  margin-bottom: .6rem; }
  .lf-card-icon { width: 36px; height: 36px; border-radius: 50%; flex: none;
                  background: var(--brand-tint); color: var(--brand);
                  display: flex; align-items: center; justify-content: center; }
  .lf-card-label { font-weight: 700; font-size: .95rem; }

  /* Line the input up under the label rather than under the icon. */
  .st-key-lf_search div[data-testid="stHorizontalBlock"] { padding-left: 2.8rem; }
  .st-key-lf_search .lf-hint { padding-left: 2.8rem; }

  .lf-hint { color: var(--ink-2); font-size: .82rem; margin-top: .7rem;
             display: flex; align-items: flex-start; gap: .45rem; }
  .lf-hint svg { color: var(--brand); flex: none; margin-top: .12rem; }

  .stTextInput input { border-radius: 11px !important;
       border: 1px solid #DCE3EE !important; background: #fff !important;
       padding: .72rem .9rem !important; font-size: .95rem !important; }
  .stTextInput input:focus { border-color: var(--brand) !important;
       box-shadow: 0 0 0 3px rgba(37,99,235,.14) !important; }

  /* ---- buttons -------------------------------------------------------- */
  button[kind="primary"] { border: none !important; border-radius: 11px !important;
       background: var(--grad) !important; color: #fff !important;
       font-weight: 650 !important; font-size: .92rem !important;
       padding: .72rem 1.1rem !important;
       box-shadow: 0 10px 20px -10px rgba(37,99,235,.7) !important; }
  button[kind="primary"]:hover { filter: brightness(1.06); }

  /* Suggestions, not actions: quiet the secondary buttons right down so they
     never compete with "Find Leads". */
  button[kind="secondary"] { border: 1px solid var(--line) !important;
       background: #fff !important; color: var(--ink-2) !important;
       border-radius: 13px !important; font-weight: 500 !important;
       font-size: .84rem !important; padding: .68rem .8rem !important;
       justify-content: flex-start !important; }
  button[kind="secondary"]:hover { border-color: #BFD1F7 !important;
       color: var(--brand-deep) !important; background: #FAFCFF !important; }
  /* Streamlit centres button labels; the chips read as a list, so left-align. */
  button[kind="secondary"] p { text-align: left !important; }

  .lf-eyebrow { text-transform: uppercase; letter-spacing: .09em;
                font-size: .7rem; color: var(--ink-3); font-weight: 700;
                margin: 1.3rem 0 .55rem; }

  /* ---- max-leads card ------------------------------------------------- */
  .lf-slider-head { margin-bottom: 0; }
  .lf-slider-label { font-size: .78rem; color: var(--ink-2); font-weight: 600; }
  .lf-slider-value { font-size: 1.5rem; font-weight: 800; letter-spacing: -.03em;
                     line-height: 1.1; }
  .st-key-lf_slider div[data-testid="stSlider"] { padding-top: .35rem; }
  /* The big number to the left already states the value - Streamlit's bubble
     over the thumb would just say it twice. */
  .st-key-lf_slider div[data-testid="stSliderThumbValue"] { display: none; }
  .st-key-lf_slider div[data-testid="stSliderTickBar"] { color: var(--ink-3); }
  .lf-slider-help { color: #C3CCDB; cursor: help; display: block;
                    line-height: 1; text-align: right; }
  .lf-slider-help:hover { color: var(--brand); }

  /* ---- feature cards -------------------------------------------------- */
  .lf-features { display: grid; grid-template-columns: repeat(4, 1fr);
                 gap: .85rem; margin-top: 1.6rem; }
  .lf-feature { background: #FCFDFF; border: 1px solid var(--line);
                border-radius: 16px; padding: 1.05rem 1.05rem 1.15rem; }
  .lf-feature-icon { width: 38px; height: 38px; border-radius: 11px;
                     background: var(--tint); color: var(--accent);
                     display: flex; align-items: center; justify-content: center;
                     margin-bottom: .7rem; }
  .lf-feature-title { font-weight: 700; font-size: .9rem; color: var(--accent); }
  .lf-feature-body { font-size: .79rem; color: var(--ink-2); margin-top: .22rem;
                     line-height: 1.5; }

  /* ---- live run panel ------------------------------------------------- */
  .lf-run { display: flex; align-items: center; gap: 1rem; margin-top: 1.5rem;
            background: linear-gradient(135deg, #F5F8FF, #EFF3FE);
            border: 1px solid #DFE7FA; border-radius: 18px;
            padding: 1.05rem 1.2rem; }
  .lf-run-done { background: linear-gradient(135deg, #F3FBF6, #EEF9F3);
                 border-color: #CDEBDB; }
  .lf-run-mark { width: 52px; height: 52px; border-radius: 50%; flex: none;
                 background: #fff; border: 1px solid #DFE7FA;
                 display: flex; align-items: center; justify-content: center; }
  .lf-run-mark-done { border-color: #CDEBDB; color: #0E9F6E; }
  .lf-radar { width: 11px; height: 11px; border-radius: 50%;
              background: var(--brand); position: relative; }
  .lf-radar::after { content: ""; position: absolute; inset: -9px;
                     border-radius: 50%; border: 2px solid var(--brand);
                     opacity: .55; animation: lf-ping 1.5s ease-out infinite; }
  @keyframes lf-ping { 0% { transform: scale(.6); opacity: .7; }
                       100% { transform: scale(1.35); opacity: 0; } }

  .lf-run-body { flex: 1 1 auto; min-width: 0; }
  .lf-run-phase { font-weight: 700; font-size: 1rem; }
  .lf-run-note { font-size: .82rem; color: var(--ink-2); margin-top: .18rem;
                 overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .lf-run-visual { width: 34%; flex: none; }
  .lf-run-counter { font-size: .74rem; color: var(--ink-2); margin-top: .3rem;
                    text-align: right; font-variant-numeric: tabular-nums; }
  .lf-run-clock { flex: none; background: #fff; border: 1px solid #E3EAF8;
                  border-radius: 11px; padding: .42rem .75rem;
                  font-size: .85rem; font-weight: 700; color: var(--brand-deep);
                  font-variant-numeric: tabular-nums; }
  .lf-run-done .lf-run-clock { border-color: #CDEBDB; color: #0B7A55; }

  /* A travelling wave, not a percentage: during the scrape we genuinely do not
     know how far along we are, and a creeping bar would imply we did. */
  .lf-wave { height: 40px; }
  .lf-wave svg { width: 100%; height: 100%; overflow: visible; }
  .lf-wave path { fill: none; stroke: var(--brand); stroke-width: 2;
                  stroke-linecap: round; }
  .lf-wave path:first-child { opacity: .9; animation: lf-drift 2.6s linear infinite; }
  .lf-wave path:last-child  { opacity: .28;
                              animation: lf-drift 2.6s linear infinite reverse; }
  @keyframes lf-drift { from { transform: translateX(-120px); }
                        to   { transform: translateX(0); } }

  .lf-run-track { height: 7px; border-radius: 99px; background: #E3EAF8;
                  overflow: hidden; }
  .lf-run-fill { height: 100%; border-radius: 99px; background: var(--grad);
                 transition: width .25s ease; }

  .lf-divider { height: 1px; background: var(--line); margin: 2rem 0 1.5rem; }

  /* ---- results header ------------------------------------------------- */
  .lf-query { display: flex; align-items: baseline; gap: .5rem; flex-wrap: wrap;
              font-size: 1.62rem; font-weight: 800; letter-spacing: -.03em; }
  .lf-in { color: var(--ink-3); font-weight: 400; font-size: 1.05rem; }
  .lf-loc { color: var(--brand); }

  /* ---- metrics -------------------------------------------------------- */
  .lf-metrics { display: grid; grid-template-columns: repeat(4, 1fr);
                gap: .85rem; margin: 1.2rem 0 1.1rem; }
  .lf-metric { background: #FCFDFF; border: 1px solid var(--line);
               border-radius: 16px; padding: 1.05rem 1.1rem; }
  .lf-metric-value { font-size: 2rem; font-weight: 800; letter-spacing: -.04em;
                     line-height: 1.05; }
  .lf-metric-label { font-size: .84rem; font-weight: 650; margin-top: .3rem; }
  .lf-metric-sub { font-size: .75rem; color: var(--ink-3); margin-top: .1rem; }

  /* ---- quality meter -------------------------------------------------- */
  .lf-quality { margin: .3rem 0 1.5rem; }
  .lf-bar { display: flex; gap: 2px; height: 9px; }
  .lf-seg { height: 100%; border-radius: 3px; }
  .lf-legend { display: flex; gap: 1.15rem; margin-top: .6rem; }
  .lf-legend-item { font-size: .8rem; color: var(--ink-2); display: flex;
                    align-items: center; gap: .38rem; }
  .lf-legend-item strong { color: var(--ink); font-weight: 700; }
  .lf-dot { width: 9px; height: 9px; border-radius: 50%; display: inline-block; }

  /* ---- table ---------------------------------------------------------- */
  .lf-table-cap { font-size: .78rem; color: var(--ink-3); font-weight: 600;
                  margin-bottom: .5rem; }
  .lf-table-wrap { border: 1px solid var(--line); border-radius: 16px;
                   overflow: hidden; background: #fff; margin-bottom: 1.4rem; }
  .lf-table { width: 100%; border-collapse: collapse; font-size: .88rem; }
  .lf-table thead th { text-align: left; background: #F8FAFD; color: var(--ink-3);
        font-size: .72rem; text-transform: uppercase; letter-spacing: .07em;
        padding: .75rem .95rem; border-bottom: 1px solid var(--line);
        font-weight: 700; }
  /* Streamlit's base CSS puts borders on every table cell - strip the vertical
     ones so the table reads as rows, not a grid. */
  .lf-table th, .lf-table td { border-left: none !important;
                               border-right: none !important; }
  .lf-table td { padding: .8rem .95rem; border-bottom: 1px solid var(--line-soft);
                 vertical-align: middle; }
  .lf-table tbody tr:last-child td { border-bottom: none; }
  .lf-table tbody tr:hover { background: #FAFCFF; }
  .lf-name { font-weight: 650; color: var(--ink); }
  .lf-addr { font-size: .77rem; color: var(--ink-3); margin-top: .12rem; }
  .lf-table a { color: var(--brand); text-decoration: none; }
  .lf-table a:hover { text-decoration: underline; }
  .lf-blank { color: #CBD3E0; }
  .lf-nowrap { white-space: nowrap; }
  .lf-pill { display: inline-block; padding: .22rem .62rem; border-radius: 99px;
             font-size: .74rem; font-weight: 700; }

  /* ---- empty state ---------------------------------------------------- */
  .lf-empty { background: #FCFDFF; border: 1px solid var(--line);
              border-radius: 18px; padding: 2.4rem 1.6rem; text-align: center; }
  .lf-empty-mark { width: 52px; height: 52px; border-radius: 50%;
                   background: var(--brand-tint); color: var(--brand);
                   display: flex; align-items: center; justify-content: center;
                   margin: 0 auto; }
  .lf-empty-title { font-weight: 700; font-size: 1.08rem; margin-top: .8rem; }
  .lf-empty-body { color: var(--ink-2); font-size: .88rem; max-width: 32rem;
                   margin: .5rem auto 0; line-height: 1.55; }

  /* ---- narrow screens -------------------------------------------------- */
  @media (max-width: 900px) {
    .block-container { padding: 1.5rem 1.2rem 2rem !important; border-radius: 18px; }
    .lf-features, .lf-metrics { grid-template-columns: repeat(2, 1fr); }
    .lf-run { flex-wrap: wrap; }
    .lf-run-visual { width: 100%; order: 3; }
    .st-key-lf_search div[data-testid="stHorizontalBlock"],
    .st-key-lf_search .lf-hint { padding-left: 0; }
  }
  @media (max-width: 560px) {
    .lf-features, .lf-metrics { grid-template-columns: 1fr; }
  }
</style>
"""


if __name__ == "__main__":
    main()
