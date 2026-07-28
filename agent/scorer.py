"""[5] Lead quality scoring.

A lead is only worth a salesperson's time if they can actually reach the
business, so the score is simply how many of the three contact channels we
managed to fill in. Keeping the rule to "count the channels" makes the column
trivially defensible: High means reachable three different ways.
"""

from __future__ import annotations

# Best first - the exporter sorts on this order.
QUALITY_ORDER = ["High", "Medium", "Low"]

CONTACT_FIELDS = ("email", "phone", "website")


def score_lead(lead: dict) -> str:
    """High if email + phone + website, Medium if any two, Low otherwise."""
    filled = sum(1 for field in CONTACT_FIELDS if str(lead.get(field) or "").strip())
    if filled == 3:
        return "High"
    if filled == 2:
        return "Medium"
    return "Low"


def score_leads(leads: list) -> list:
    """Attach a 'quality' key to every lead in place and return the list."""
    for lead in leads:
        lead["quality"] = score_lead(lead)
    return leads


def sort_key(lead: dict):
    """Sort best-first, then alphabetically so repeated runs are stable."""
    quality = lead.get("quality") or score_lead(lead)
    rank = QUALITY_ORDER.index(quality) if quality in QUALITY_ORDER else len(QUALITY_ORDER)
    return (rank, str(lead.get("name") or "").lower())
