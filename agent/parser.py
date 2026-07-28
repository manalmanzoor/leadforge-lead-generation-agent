"""[1] Intent parsing: natural-language prompt -> {category, location}.

Deliberately regex/keyword based rather than LLM based. The prompts this agent
takes are short and formulaic ("coffee shops in America"), so a split on the
last " in " is honest, dependency-free and instantly explainable. Swapping this
for an LLM call is listed as future work in the README, not faked here.
"""

import re

# Words people put in front of the thing they actually want, e.g.
# "find me dentists in Berlin" -> we only care about "dentists".
_LEAD_IN = re.compile(
    r"^\s*(?:please\s+)?"
    r"(?:find|get|fetch|search(?:\s+for)?|look\s+up|give|show|list|scrape|collect)"
    r"(?:\s+me)?(?:\s+(?:a|an|some|all|the))?\s+",
    re.IGNORECASE,
)

# Trailing noise like "... in Berlin please" or "... in Berlin."
_TRAILING = re.compile(r"[\s.,!?]+(?:please|thanks|thank\s+you)?[\s.,!?]*$", re.IGNORECASE)

_SPLIT_ON = " in "


def parse_prompt(prompt: str) -> dict:
    """Extract the business category and target location from a prompt.

    "coffee shops in America"          -> {"category": "coffee shops", "location": "America"}
    "find me dentists in Berlin"       -> {"category": "dentists", "location": "Berlin"}
    "law firms in Austin, Texas"       -> {"category": "law firms", "location": "Austin, Texas"}
    "plumbers"                         -> {"category": "plumbers", "location": ""}

    Never raises: a prompt with no " in " is treated as an all-category prompt
    with an empty location, and the caller decides what to do with that.
    """
    text = (prompt or "").strip()
    if not text:
        return {"category": "", "location": ""}

    text = _LEAD_IN.sub("", text)
    text = _TRAILING.sub("", text)

    # A location-only prompt ("in Berlin") has no leading space before "in",
    # so the split below would miss it and call the whole thing a category.
    leading_in = re.match(r"^in\s+(.*)$", text, re.IGNORECASE)
    if leading_in:
        return {"category": "", "location": _clean(leading_in.group(1))}

    # Split on the LAST " in " so "bed in breakfast places in Rome" keeps the
    # location as "Rome" rather than "breakfast places in Rome".
    lowered = text.lower()
    idx = lowered.rfind(_SPLIT_ON)

    if idx == -1:
        return {"category": _clean(text), "location": ""}

    category = _clean(text[:idx])
    location = _clean(text[idx + len(_SPLIT_ON):])

    # "in" was the first word of a location-only prompt ("in Berlin") - keep the
    # location, leave the category blank rather than inventing one.
    if not category:
        return {"category": "", "location": location}

    return {"category": category, "location": location}


def build_query(category: str, location: str) -> str:
    """The exact string typed into the map search box."""
    category = (category or "").strip()
    location = (location or "").strip()
    if category and location:
        return f"{category} in {location}"
    return category or location


def topic_slug(category: str, location: str) -> str:
    """Filename-safe topic used for leads_<topic>.xlsx."""
    raw = f"{category}_{location}".strip("_") or "leads"
    slug = re.sub(r"[^a-z0-9]+", "_", raw.lower()).strip("_")
    return slug[:60] or "leads"


def _clean(value: str) -> str:
    return re.sub(r"\s+", " ", _strip_invisibles(value)).strip(" ,.-")


def _strip_invisibles(value: str) -> str:
    """Remove BOMs and zero-width characters.

    Piping a prompt in from a shell can prepend a UTF-8 BOM (U+FEFF), and
    copy-pasting from a webpage can carry zero-width joiners. Either one ends
    up inside the search string and quietly wrecks the query.
    """
    return re.sub(r"[\ufeff\u200b-\u200d\u2060]", "", value or "")
