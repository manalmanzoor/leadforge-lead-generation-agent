"""[6] Excel export - styled, sorted, and ready to hand to a salesperson.

openpyxl over csv because the point of the Quality column is that you can see
it at a glance: bold header, frozen top row, colour-filled quality cells and
clickable website links. The file should look designed, not dumped.
"""

from __future__ import annotations

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .parser import topic_slug
from .scorer import score_lead, sort_key

HEADERS = ["Business Name", "Email", "Phone Number", "Website", "Location", "Quality"]
COLUMN_WIDTHS = [34, 32, 18, 40, 40, 10]

HEADER_FILL = PatternFill(fill_type="solid", fgColor="1F4E79")
HEADER_FONT = Font(bold=True, color="FFFFFF", size=11)

QUALITY_FILLS = {
    "High": PatternFill(fill_type="solid", fgColor="C6EFCE"),    # green
    "Medium": PatternFill(fill_type="solid", fgColor="FFEB9C"),  # amber
    "Low": PatternFill(fill_type="solid", fgColor="D9D9D9"),     # grey
}
QUALITY_FONTS = {
    "High": Font(color="006100", bold=True),
    "Medium": Font(color="9C6500"),
    "Low": Font(color="666666"),
}

LINK_FONT = Font(color="0563C1", underline="single")


def export_to_excel(leads: list, topic: str) -> str:
    """Write leads to leads_<topic>.xlsx, best leads first. Returns the filename.

    An empty lead list still produces a valid workbook with just the header
    row - an honest empty result, never invented filler rows.
    """
    filename = f"leads_{topic_slug(topic, '')}.xlsx"

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Leads"

    sheet.append(HEADERS)
    for cell in sheet[1]:
        cell.font = HEADER_FONT
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(horizontal="center", vertical="center")
    sheet.row_dimensions[1].height = 22

    for lead in sorted(leads, key=sort_key):
        quality = lead.get("quality") or score_lead(lead)
        sheet.append(
            [
                _text(lead.get("name")),
                _text(lead.get("email")),
                _text(lead.get("phone")),
                _text(lead.get("website")),
                # Prefer the specific street address; fall back to the
                # searched location so the column is never needlessly blank.
                _text(lead.get("address")) or _text(lead.get("location")),
                quality,
            ]
        )

        row = sheet.max_row
        _style_quality(sheet.cell(row=row, column=6), quality)
        _style_link(sheet.cell(row=row, column=4))
        _style_link(sheet.cell(row=row, column=2), mailto=True)

    for index, width in enumerate(COLUMN_WIDTHS, start=1):
        sheet.column_dimensions[get_column_letter(index)].width = width

    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = f"A1:F{max(sheet.max_row, 1)}"

    workbook.save(filename)
    return filename


def _style_quality(cell, quality: str) -> None:
    cell.fill = QUALITY_FILLS.get(quality, QUALITY_FILLS["Low"])
    cell.font = QUALITY_FONTS.get(quality, QUALITY_FONTS["Low"])
    cell.alignment = Alignment(horizontal="center")


def _style_link(cell, mailto: bool = False) -> None:
    """Make websites and emails clickable, but never break on odd values."""
    value = str(cell.value or "").strip()
    if not value:
        return
    try:
        cell.hyperlink = f"mailto:{value}" if mailto else value
        cell.font = LINK_FONT
    except Exception:
        pass  # a malformed URL is not worth losing the row over


def _text(value) -> str:
    """Missing data becomes an empty cell, never the string 'None'."""
    return "" if value is None else str(value).strip()
