"""Definitions: what the tags on a drawing MEAN, read from where the set prints it.

A door tag `D3` on a plan resolves to its door-schedule row — size, type, frame,
fire rating, hardware set, remarks — and a room number to its room-finish row. Every
column is kept as printed (the engineer's lookup is rarely just the width), keyed by
the row's mark or number so a plan tag joins to it exactly. Fixture, finish and
material schedules are left to `ingest/specs.py`, which already keys them by code.

Schedules come two ways, as in `ingest/schedule.py`: ruled tables PyMuPDF recovers,
and line-art drawn as positioned text. The positioned path anchors on each
"… SCHEDULE" title, takes the line under it as the header, and assigns every data
word to the header column whose range contains it. A table's horizontal extent ends
halfway to a neighbouring title, so side-by-side schedules keep their own columns.

Numbered GENERAL/SHEET NOTES and KEYNOTES become keyed definitions too, read by the
same section reader the role classifier uses (`link/roles.py`), so a note's
annotation and its definition can never disagree about where it starts and ends. A
general note's scope is parsed strictly ("ALL DOORS …", "STAIRS SHALL …"): a note
that names no type applies to nothing, rather than to everything.
"""

from __future__ import annotations

import bisect
import re
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass

from planlint.ingest.schedule import _group_lines, _normalize_mark as normalize_mark
from planlint.link.citations import parse_citations
from planlint.link.roles import find_sections, norm_text, section_items
from planlint.link.text_layer import TextRun
from planlint.models import AnnotationRole, AssetType, BBox, Definition

_KEY_HEADER = re.compile(r"^(?:MARK|NO\.?|NUMBER|TAG|ID|ROOM\s*NO\.?|DOOR\s*NO\.?)$")
_CELL_GAP_PT = 12.0  # header words closer than this are one multi-word label
_HEADER_REACH_PT = 40.0  # the header sits this close under its title
_ROW_GAP_PT = 30.0  # a vertical gap larger than this ends a table
_TITLE_FOR = {"door": "DOOR", "window": "WINDOW", "room": "ROOM"}


@dataclass(frozen=True)
class _Title:
    kind: str | None  # door | window | room | mixed | None (not ours)
    x0: float
    y0: float
    x1: float
    y1: float


def _title_kind(upper: str) -> str | None:
    if "HARDWARE" in upper:
        return None  # keyed by hardware set, not by an opening mark
    door, window = "DOOR" in upper, "WINDOW" in upper
    if door and window:
        return "mixed"
    if door:
        return "door"
    if window:
        return "window"
    if "ROOM" in upper:
        return "room"
    return None  # fixture / finish / material / equipment — specs own those


def _schedule_titles(words: Sequence) -> list[_Title]:
    """Each '… SCHEDULE' title: the SCHEDULE word plus the words just left of it on
    the same baseline ('ROOM FINISH SCHEDULE')."""
    titles: list[_Title] = []
    for w in words:
        if w[4].strip(":").upper() != "SCHEDULE":
            continue
        parts = [w]
        while len(parts) < 5:
            left = [
                o for o in words
                if abs(o[1] - parts[0][1]) <= 2.0 and 0 <= parts[0][0] - o[2] <= _CELL_GAP_PT
            ]
            if not left:
                break
            parts.insert(0, max(left, key=lambda o: o[2]))
        upper = " ".join(p[4] for p in parts).upper()
        titles.append(
            _Title(
                kind=_title_kind(upper),
                x0=parts[0][0], y0=min(p[1] for p in parts),
                x1=parts[-1][2], y1=max(p[3] for p in parts),
            )
        )
    return titles


def _header_cells(line: Sequence) -> list[tuple[float, float, str]]:
    cells: list[list] = []
    for w in line:
        if cells and w[0] - cells[-1][-1][2] <= _CELL_GAP_PT:
            cells[-1].append(w)
        else:
            cells.append([w])
    return [(c[0][0], c[-1][2], " ".join(w[4] for w in c).upper()) for c in cells]


def _row_kind(table_kind: str, key: str) -> str | None:
    if table_kind != "mixed":
        return table_kind
    if key.startswith("D"):
        return "door"
    if key.startswith("W"):
        return "window"
    return None


def rows_to_definitions(
    kind: str,
    header: Sequence[str],
    rows: Sequence[Sequence[str]],
    *,
    page_number: int,
    sheet_id: str,
    bboxes: Sequence[BBox | None] | None = None,
) -> list[Definition]:
    """Definitions from one table's header and data rows (cells as strings). A row
    without a key cell is skipped; empty cells are not kept as fields."""
    labels = [(h or "").strip().upper() for h in header]
    key_col = next((i for i, h in enumerate(labels) if _KEY_HEADER.match(h)), 0)
    out: list[Definition] = []
    for r, row in enumerate(rows):
        cells = [(c or "").strip() for c in row]
        if key_col >= len(cells) or not cells[key_col]:
            continue
        key = normalize_mark(cells[key_col])
        row_kind = _row_kind(kind, key or "")
        if not key or row_kind is None:
            continue
        fields = {labels[i]: v for i, v in enumerate(cells) if i < len(labels) and labels[i] and v}
        out.append(
            Definition(
                kind=row_kind,  # type: ignore[arg-type]  # door | window | room
                key=key,
                title=f"{_TITLE_FOR[row_kind]} {key}",
                text="; ".join(f"{h}: {v}" for h, v in fields.items()),
                fields=fields,
                sheet_id=sheet_id,
                page_number=page_number,
                bbox=bboxes[r] if bboxes and r < len(bboxes) else None,
            )
        )
    return out


def _ruled_definitions(page, titles: list[_Title], page_number: int, sheet_id: str) -> list[Definition]:
    out: list[Definition] = []
    for table in page.find_tables().tables:
        rows = table.extract()
        if len(rows) < 2:
            continue
        tx0, ty0, tx1, _ty1 = table.bbox
        above = [
            t for t in titles
            if 0 <= ty0 - t.y1 <= 60.0 and t.x0 < tx1 and t.x1 > tx0
        ]
        kind = min(above, key=lambda t: ty0 - t.y1).kind if above else None
        if kind is None:
            continue
        bboxes = [getattr(row, "bbox", None) for row in getattr(table, "rows", [])][1:]
        out += rows_to_definitions(
            kind, rows[0], rows[1:], page_number=page_number, sheet_id=sheet_id,
            bboxes=[tuple(b) if b else None for b in bboxes],
        )
    return out


def _positioned_definitions(words, titles: list[_Title], page_number: int, sheet_id: str, page_width: float) -> list[Definition]:
    out: list[Definition] = []
    for title in titles:
        if title.kind is None:
            continue
        # A title is often centred over its table, so the table can extend past the
        # title on both sides; it ends halfway to the neighbouring title on its row.
        row = [t for t in titles if t is not title and abs(t.y0 - title.y0) <= 20.0]
        left = max(((t.x1 + title.x0) / 2 for t in row if t.x1 <= title.x0), default=0.0)
        right = min(((title.x1 + t.x0) / 2 for t in row if t.x0 >= title.x1), default=page_width)
        stop = min(
            (t.y0 for t in titles if t.y0 > title.y1 and left <= t.x0 < right),
            default=float("inf"),
        )
        region = [w for w in words if w[1] >= title.y1 - 1.0 and w[1] < stop and left <= w[0] < right]
        lines = _group_lines(region)
        if not lines or lines[0][0][1] - title.y1 > _HEADER_REACH_PT:
            continue
        cells = _header_cells(lines[0])
        centres = [(x0 + x1) / 2 for x0, x1, _ in cells]
        bounds = [(a + b) / 2 for a, b in zip(centres, centres[1:])]
        rows: list[list[str]] = []
        boxes: list[BBox] = []
        previous_y = lines[0][0][1]
        for line in lines[1:]:
            y = line[0][1]
            if y - previous_y > _ROW_GAP_PT:
                break
            previous_y = y
            row = [""] * len(cells)
            for w in line:
                col = bisect.bisect_right(bounds, (w[0] + w[2]) / 2)
                row[col] = f"{row[col]} {w[4]}".strip()
            rows.append(row)
            boxes.append(
                (min(w[0] for w in line), min(w[1] for w in line),
                 max(w[2] for w in line), max(w[3] for w in line))
            )
        out += rows_to_definitions(
            title.kind, [label for _x0, _x1, label in cells], rows,
            page_number=page_number, sheet_id=sheet_id, bboxes=boxes,
        )
    return out


def parse_schedule_definitions(page, *, page_number: int, sheet_id: str) -> list[Definition]:
    """Every door / window / room-finish schedule row on a page, every column kept.
    Ruled-table rows take precedence over the positioned-text reading of the same
    rows. Sync (PyMuPDF); offload it."""
    words = page.get_text("words")
    titles = _schedule_titles(words)
    if not any(t.kind for t in titles):
        return []
    out: list[Definition] = []
    seen: set[tuple[str, str]] = set()
    for definition in _ruled_definitions(page, titles, page_number, sheet_id) + _positioned_definitions(
        words, titles, page_number, sheet_id, page.rect.width
    ):
        if (definition.kind, definition.key) not in seen:
            seen.add((definition.kind, definition.key))
            out.append(definition)
    return out


# ------------------------------------------------------------ note definitions

_ITEM_NUMBER = re.compile(r"^\d{1,2}[.)]?\s+")
_SCOPE_TYPES: dict[str, tuple[AssetType, ...]] = {
    "DOORS": (AssetType.DOOR, AssetType.FIRE_EXIT),
    "WINDOWS": (AssetType.WINDOW,),
    "STAIRS": (AssetType.STAIR,),
    "STAIRWAYS": (AssetType.STAIR,),
    "RAMPS": (AssetType.RAMP,),
    "ROOMS": (AssetType.ROOM,),
    "CORRIDORS": (AssetType.CORRIDOR,),
    "EXITS": (AssetType.FIRE_EXIT,),
}
_SCOPE_ALL = re.compile(r"\bALL\s+(DOORS|WINDOWS|STAIRS|STAIRWAYS|RAMPS|ROOMS|CORRIDORS|EXITS)\b")
_SCOPE_SHALL = re.compile(r"\b(DOORS|WINDOWS|STAIRS|STAIRWAYS|RAMPS|CORRIDORS)\s+SHALL\b")


def note_scope(text: str) -> list[AssetType]:
    """The asset types a general note explicitly governs, in order of mention —
    empty unless the note says "ALL <TYPE>" or "<TYPE> SHALL"."""
    upper = text.upper()
    hits = sorted(
        (match.start(1), match.group(1))
        for pattern in (_SCOPE_ALL, _SCOPE_SHALL)
        for match in pattern.finditer(upper)
    )
    out: list[AssetType] = []
    for _position, word in hits:
        for asset_type in _SCOPE_TYPES[word]:
            if asset_type not in out:
                out.append(asset_type)
    return out


def parse_note_definitions(
    runs: Sequence[TextRun],
    *,
    page_number: int,
    sheet_id: str,
    page_width: float,
    extra_headings: Collection[str] = (),
) -> list[Definition]:
    """Numbered general/sheet notes and keynotes on one page — under the standard
    headings and a set's learned ones (`extra_headings`). An unnumbered line can't
    be keyed by a tag, and legend/revision blocks define no tag targets."""
    out: list[Definition] = []
    for section in find_sections(runs, page_width, extra_headings=extra_headings):
        if section.role is not AnnotationRole.NOTE:
            continue
        keynotes = "KEY" in norm_text(runs[section.heading].text)
        kind = "keynote" if keynotes else "general_note"
        label = "KEYNOTE" if keynotes else "GENERAL NOTE"
        for item in section_items(runs, section):
            if item.number is None:
                continue
            body = _ITEM_NUMBER.sub("", item.text, count=1).strip()
            out.append(
                Definition(
                    kind=kind,
                    key=item.number,
                    title=f"{label} {item.number}",
                    text=body,
                    citations=parse_citations(body),
                    applies_to=[] if keynotes else note_scope(body),
                    sheet_id=sheet_id,
                    page_number=page_number,
                    bbox=item.bbox,
                )
            )
    return out


class DefinitionIndex:
    """The document's definitions, looked up the way a tag resolves: by (kind, key),
    preferring one printed on the tag's own sheet (keynote legends are per-sheet),
    else the first printed anywhere in the set."""

    def __init__(self, definitions: Iterable[Definition] = ()):
        self._all: list[Definition] = list(definitions)
        self._by_key: dict[tuple[str, str], list[Definition]] = {}
        for definition in self._all:
            self._by_key.setdefault((definition.kind, definition.key), []).append(definition)

    def get(self, kind: str, key: str, sheet_id: str | None = None) -> Definition | None:
        found = self._by_key.get((kind, key), [])
        if sheet_id is not None:
            same = [d for d in found if d.sheet_id == sheet_id]
            if same:
                return same[0]
        return found[0] if found else None

    def keys(self, kind: str) -> frozenset[str]:
        return frozenset(key for (k, key) in self._by_key if k == kind)

    def of_kind(self, *kinds: str) -> list[Definition]:
        return [d for d in self._all if d.kind in kinds]

    def all(self) -> list[Definition]:
        return list(self._all)
