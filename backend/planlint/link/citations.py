"""Code citations and sheet mentions in drawing text.

A drafter who writes "GRAB BARS PER ADA 604.5" has told us which clause governs that
element — the strongest retrieval signal there is. `parse_citations` reads those
clause ids deterministically; they are later matched EXACTLY against the project's
codebook clause ids (`repository.link_citations`), so a citation to a code that isn't
loaded links to nothing rather than to a near miss.

A clause id counts only when a code family or an explicit SECTION/§ marker introduces
it, and only in a section-number shape (dotted, or 3–4 digits) — so a bare number, a
lumber size, or an edition year ("IBC 2018") never becomes a link.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from planlint.ingest.sheet_type import SHEET_NUMBER

_FAMILY = (
    r"(?:ANSI\s*/\s*)?ICC\s*A117\.1(?:-\d{2,4})?"
    r"|ANSI\s*A117\.1(?:-\d{2,4})?"
    r"|NFPA\s*\d+(?:-\d{2,4})?"
    r"|ASCE\s*7(?:-\d{2})?"
    r"|IBC|IRC|IFC|IEBC|IECC|IPC|IMC|NEC|ADAAG|ADA|CBC|CFC|UBC|OSHA"
)
# A section number: dotted (404.2.3, 7.2.1) or a bare 3–4 digit section (404, 1010).
# A 19xx/20xx with no dot after it is an edition year, never a section.
_CLAUSE = r"(?!(?:19|20)\d{2}\b(?!\.))(?:\d{1,4}(?:\.\d+)+|\d{3,4})"
_MARKER = r"(?:SECTION|SEC\.?|§)"

_AFTER_FAMILY = re.compile(
    rf"(?<![A-Z])(?:{_FAMILY})(?![A-Z])(?:[\s-]+(?:19|20)\d{{2}}\b)?[\s,:-]*"
    rf"(?:{_MARKER}\s*)?(?P<clause>{_CLAUSE})(?![\d.]*\d)",
    re.IGNORECASE,
)
_AFTER_MARKER = re.compile(
    rf"(?:\b(?:SECTION|SEC\.)|§)\s*(?P<clause>{_CLAUSE})(?![\d.]*\d)", re.IGNORECASE
)


def parse_citations(text: str) -> list[str]:
    """The code clause ids `text` cites, in order of appearance, de-duplicated."""
    found: list[tuple[int, str]] = []
    for pattern in (_AFTER_FAMILY, _AFTER_MARKER):
        for match in pattern.finditer(text):
            found.append((match.start("clause"), match.group("clause").rstrip(".")))
    out: list[str] = []
    for _position, clause in sorted(found):
        if clause not in out:
            out.append(clause)
    return out


# A view reference: the view's number over (or before) its sheet — '3/A4.0', '5 / A-301'.
_VIEW_REF = re.compile(
    r"(?<![\d/.])(\d{1,3})\s*/\s*([A-Z]{1,2}\d{1,2}\.\d{1,2}|[A-Z]{1,2}-\d{2,3})(?![\w.])"
)


def parse_view_refs(text: str, registry: Mapping[str, str]) -> list[str]:
    """The views `text` points at ("SEE 3/A1.7", "PLAN: 3/A1.7, SECTION: 5/A4.0"), as
    'N/SHEET' keys, for sheets that exist in this drawing set."""
    out: list[str] = []
    for match in _VIEW_REF.finditer(text.upper()):
        key = f"{match.group(1)}/{match.group(2)}"
        if match.group(2) in registry and key not in out:
            out.append(key)
    return out


def parse_sheet_mentions(text: str, registry: Mapping[str, str]) -> list[str]:
    """Sheet numbers `text` mentions ("SEE A5.1") that exist in this drawing set."""
    out: list[str] = []
    for match in SHEET_NUMBER.finditer(text.upper()):
        number = match.group(1)
        if number in registry and number not in out:
            out.append(number)
    return out
