"""Deterministic roles: what each piece of printed text IS to an engineer reading the
sheet — the classification every linker keys off.

Rules run in a fixed order and the first match wins. Shape-defined roles come first
(the sheet's own number, a scale, a callout, a grid bubble, a tag that resolves
against a parsed schedule/spec/keynote index); then measures (dimension, area, slope,
level); then context (a drawing title, a line under a NOTES heading); prose and
position last. A schedule sheet short-circuits after the shape roles: its cells are
the definitions themselves, not tags on a drawing.

A drawing set's learned conventions (`agents/conventions.py`) — its own tag and
room-number formats, its note headings — slot in right after the built-in rule they
extend; a set the built-ins read is classified exactly as before.

Lines merge where the drawing means one thing: a callout bubble drafted as a number
over a sheet number becomes one callout; a numbered note and its continuation lines
become one note; prose lines in one drafted block become one note. Every annotation
carries the structured reads its text supports — a dimension's inches, a tag's
normalized key, the clauses and sheets it mentions — and never more than the text says.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from planlint.ingest.schedule import _normalize_mark as normalize_mark
from planlint.ingest.sheet_type import SheetType, reads_as_title
from planlint.ingest.specs import normalize_code
from planlint.ingest.vector_geometry import (
    parse_dimension_label,
    parse_scale,
    parse_slope_label,
)
from planlint.link.citations import parse_citations, parse_sheet_mentions, parse_view_refs
from planlint.link.text_layer import TextRun
from planlint.models import Annotation, AnnotationRole, BBox

if TYPE_CHECKING:
    from planlint.agents.conventions import Conventions

R = AnnotationRole

# A printed area annotation: a number followed by an area unit.
AREA_ANNOT = re.compile(
    r"(\d+(?:\.\d+)?)\s*(m²|m2|sqm|sq\.?\s*m|sq\.?\s*ft|ft²|ft2|SF)\b", re.IGNORECASE
)
_SHEET = r"[A-Z]{1,2}\d{1,2}\.\d{1,2}|[A-Z]{1,2}-\d{2,3}"
_INLINE_CALLOUT = re.compile(rf"^(\d{{1,3}})/({_SHEET})$")
_SHEET_ONLY = re.compile(rf"^(?:{_SHEET})$")
_STACK_NUMBER = re.compile(r"^\d{1,3}$")
_OPENING_TAG = re.compile(r"^[DW]-?\d{1,3}[A-Z]?$")
_TAG_WITH_SIZE = re.compile(r"^([DW]-?\d{1,3}[A-Z]?)\s+(.+)$", re.IGNORECASE)
_ROOM_NUMBER = re.compile(r"^\d{3,4}[A-Z]?$")
_KEYNOTE = re.compile(r"^\d{1,2}[A-Z]?$")
_LEVEL = re.compile(
    r"(?<![A-Z])(?:T\.\s?O\.|B\.\s?O\.|F\.F\.(?:E\.|L\.)?|FFE|FFL|EL\.|ELEV\.?|LEVEL)(?![A-Z])",
    re.IGNORECASE,
)
_FT_IN = re.compile(r"(\d+)\s*'\s*-?\s*(\d+(?:\.\d+)?)?")
# A scale statement read whole: the word SCALE as a label (bare or with its value),
# a graphic scale, or a not-to-scale mark. Prose that only mentions scaling ("DO NOT
# SCALE DRAWINGS") is an instruction, not a scale.
_SCALE_VALUE = (
    r"(?:[\d\s/\"'′″=:.\-]+|N\.?\s?T\.?\s?S\.?|NOT TO SCALE|AS (?:NOTED|SHOWN|INDICATED)"
    r"|NONE|VARIES|FULL(?: SIZE)?)"
)
_SCALE_STATEMENT = re.compile(
    rf"^(?:(?:GRAPHIC|BAR) )?SCALE(?:\s*:?\s*{_SCALE_VALUE})?:?$|^(?:N\.?\s?T\.?\s?S\.?|NOT TO SCALE)$"
)
_NUMBERED = re.compile(r"^\d{1,2}[.)]?\s+\S")
_ROOM_NAME = re.compile(r"^[A-Z][A-Z.&'/\- ]{1,40}$")
# Words that make a line read as an instruction or sentence rather than a label.
_FUNCTION_WORDS = frozenset(
    "A AN THE OF TO IN ON AT BY FOR WITH AND OR PER ALL SHALL BE IS ARE PROVIDE "
    "SEE VERIFY NOT NO FROM AS THAT WHERE EACH TYP TYPICAL".split()
)
_HEADINGS: tuple[tuple[re.Pattern, AnnotationRole], ...] = (
    (re.compile(r"^(?:GENERAL |SHEET |PLAN |CONSTRUCTION )?NOTES:?$"), R.NOTE),
    (re.compile(r"^(?:KEY ?NOTES|KEYED NOTES):?$"), R.NOTE),
    (re.compile(r"^(?:(?:SYMBOLS? )?LEGEND|ABBREVIATIONS|SYMBOLS):?$"), R.LEGEND),
    (re.compile(r"^(?:REVISIONS?|REVISION (?:SCHEDULE|HISTORY)):?$"), R.REVISION),
)
_STACK_GAP_PT = 14.0  # a callout bubble's number sits this close above its sheet number
_MAX_LEARNED_TAG = 12  # learned tag formats apply to short text only
# An elevation marker prints its sheet in the middle and a view number on each side it
# looks toward — within a few text heights, square to the sheet number.
_MARKER_REACH = 3.6  # text heights from the sheet number's centre
_MARKER_SQUARE = 0.35  # how far off its axis a side number may sit, in text heights
_OCR_CONFIDENCE = 0.8


@dataclass(frozen=True)
class RoleContext:
    """What the classifier knows about the page beyond its text: its size and type,
    its own sheet number and titles, the drawing set's registry, the keys parsed from
    the set's schedules/specs/keynote legends, the spaces and views drawn on it, and which runs
    the grid detector found to be grid bubbles and which bare figures sit on their
    dimension lines."""

    page_width: float
    page_height: float
    sheet_type: SheetType = SheetType.OTHER
    sheet_number: str | None = None
    titles: frozenset[str] = frozenset()  # normalized (upper, single-spaced)
    registry: Mapping[str, str] = field(default_factory=dict)
    opening_marks: frozenset[str] = frozenset()
    spec_codes: frozenset[str] = frozenset()
    keynote_keys: frozenset[str] = frozenset()
    spaces: tuple[BBox, ...] = ()
    views: tuple[BBox, ...] = ()  # the numbered drawings on the sheet (`link.views`)
    grid_runs: Mapping[int, str] = field(default_factory=dict)  # run index → grid key
    # run index → inches: bare metric figures bound to their dimension line
    dimension_runs: Mapping[int, float] = field(default_factory=dict)
    conventions: Conventions | None = None  # this set's learned tag formats and headings


@dataclass(frozen=True)
class Section:
    """A NOTES / KEYNOTES / LEGEND / REVISIONS block: its heading run, the role its
    lines take, and the member runs below the heading, in reading order."""

    heading: int
    role: AnnotationRole
    members: tuple[int, ...]


@dataclass(frozen=True)
class SectionItem:
    """One item of a section — a numbered note with its continuation lines, or a
    paragraph — as the text it reads and the runs it was assembled from."""

    text: str
    bbox: BBox
    indices: tuple[int, ...]
    number: str | None  # the item's leading number, when numbered


def norm_text(text: str) -> str:
    return " ".join(text.upper().split())


def _union(boxes: Sequence[BBox]) -> BBox:
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


def _height(box: BBox) -> float:
    return max(box[3] - box[1], 1.0)


def _centre(box: BBox) -> tuple[float, float]:
    return ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)


def _inside_any(box: BBox, spaces: Sequence[BBox]) -> bool:
    cx, cy = _centre(box)
    return any(s[0] <= cx <= s[2] and s[1] <= cy <= s[3] for s in spaces)


def _in_title_block(box: BBox, ctx: RoleContext) -> bool:
    # the same quadrant sheet_type.sheet_number_from_titleblock reads — less the drawings
    # themselves: a note low and right in a section is still the section's
    return box[0] >= 0.6 * ctx.page_width and box[1] >= 0.6 * ctx.page_height and not _inside_any(box, ctx.views)


def _heading_role(text: str, extra: Collection[str] = ()) -> AnnotationRole | None:
    normalized = norm_text(text)
    for pattern, role in _HEADINGS:
        if pattern.match(normalized):
            return role
    if normalized.rstrip(":").strip() in extra:  # a learned note heading
        return R.NOTE
    return None


def find_sections(
    runs: Sequence[TextRun],
    page_width: float,
    exclude: Collection[int] = (),
    extra_headings: Collection[str] = (),
) -> list[Section]:
    """Note/legend/revision blocks: each heading claims the runs below it in its
    column, until the next heading in that column or a vertical gap of three line
    heights. A run belongs to at most one section. `extra_headings` are a set's
    learned note headings (normalized)."""
    headings = [
        (i, role)
        for i, r in enumerate(runs)
        if i not in exclude and (role := _heading_role(r.text, extra_headings)) is not None
    ]
    heading_ids = {i for i, _ in headings}
    taken: set[int] = set(heading_ids) | set(exclude)
    sections: list[Section] = []
    for h, role in sorted(headings, key=lambda hr: (runs[hr[0]].bbox[1], runs[hr[0]].bbox[0])):
        hb = runs[h].bbox
        left = hb[0] - 12.0
        right = hb[0] + 0.4 * page_width
        for other in heading_ids - {h}:  # a heading beside this one bounds the column
            ob = runs[other].bbox
            if ob[0] > hb[0] and abs(ob[1] - hb[1]) <= 2 * _height(hb):
                right = min(right, ob[0] - 6.0)
        stop = min(
            (
                runs[o].bbox[1]
                for o in heading_ids - {h}
                if runs[o].bbox[1] > hb[1] and left <= runs[o].bbox[0] <= right
            ),
            default=float("inf"),
        )
        below = sorted(
            (
                i
                for i, r in enumerate(runs)
                if i not in taken
                and r.bbox[1] >= hb[3] - 1.0
                and r.bbox[1] < stop
                and left <= r.bbox[0] <= right
            ),
            key=lambda i: (runs[i].bbox[1], runs[i].bbox[0]),
        )
        members: list[int] = []
        bottom = hb[3]
        for i in below:
            box = runs[i].bbox
            if box[1] - bottom > 3.0 * _height(box):
                break
            members.append(i)
            bottom = max(bottom, box[3])
        taken.update(members)
        sections.append(Section(heading=h, role=role, members=tuple(members)))
    return sections


def _baseline_lines(runs: Sequence[TextRun], indices: Sequence[int]) -> list[tuple[str, BBox, tuple[int, ...]]]:
    """Member runs grouped into visual lines (a keynote's number and its text are
    separate runs on one baseline), each line's runs left → right."""
    lines: list[list[int]] = []
    for i in sorted(indices, key=lambda i: (_centre(runs[i].bbox)[1], runs[i].bbox[0])):
        cy = _centre(runs[i].bbox)[1]
        if lines:
            last = lines[-1]
            last_cy = _centre(runs[last[0]].bbox)[1]
            if abs(cy - last_cy) <= 0.4 * _height(runs[i].bbox):
                last.append(i)
                continue
        lines.append([i])
    out = []
    for line in lines:
        line.sort(key=lambda i: runs[i].bbox[0])
        out.append(
            (
                " ".join(runs[i].text.strip() for i in line),
                _union([runs[i].bbox for i in line]),
                tuple(line),
            )
        )
    return out


def section_items(runs: Sequence[TextRun], section: Section) -> list[SectionItem]:
    """A section's items: a numbered line starts an item and the lines under it
    (aligned, closely spaced) continue it; unnumbered lines continue the previous
    item when in the same drafted block, else start a paragraph item."""
    items: list[tuple[list[str], list[BBox], list[int], str | None, int]] = []
    for text, box, idxs in _baseline_lines(runs, section.members):
        numbered = _NUMBERED.match(text)
        if items and not numbered:
            texts, boxes, members, number, block = items[-1]
            prev = boxes[-1]
            aligned = box[0] >= boxes[0][0] - 6.0 and box[0] <= boxes[0][0] + 40.0
            close = box[1] - prev[3] <= 1.6 * _height(box)
            same_block = runs[idxs[0]].block == block
            if aligned and close and (number is not None or same_block):
                texts.append(text)
                boxes.append(box)
                members.extend(idxs)
                continue
        number = re.match(r"^(\d{1,2})", text).group(1) if numbered else None
        items.append(([text], [box], list(idxs), number, runs[idxs[0]].block))
    return [
        SectionItem(text=" ".join(texts), bbox=_union(boxes), indices=tuple(members), number=number)
        for texts, boxes, members, number, _block in items
    ]


def _stacked_callouts(runs: Sequence[TextRun], ctx: RoleContext, exclude: Collection[int]):
    """Callout bubbles drafted as two text objects: a 1–3 digit number centred
    directly above a sheet number that exists in the set."""
    out = []
    used: set[int] = set(exclude)
    for s, sheet_run in enumerate(runs):
        compact = sheet_run.text.strip().upper().replace(" ", "")
        if s in used or not _SHEET_ONLY.match(compact) or compact not in ctx.registry:
            continue
        if compact == (ctx.sheet_number or "").upper() and _in_title_block(sheet_run.bbox, ctx):
            continue  # the sheet's own title-block number, not a callout
        sx, _ = _centre(sheet_run.bbox)
        best: tuple[float, int] | None = None
        for n, num_run in enumerate(runs):
            if n in used or n == s or not _STACK_NUMBER.match(num_run.text.strip()):
                continue
            nx, _ = _centre(num_run.bbox)
            gap = sheet_run.bbox[1] - num_run.bbox[3]
            half_width = max(sheet_run.bbox[2] - sheet_run.bbox[0], num_run.bbox[2] - num_run.bbox[0]) / 2
            if -2.0 <= gap <= _STACK_GAP_PT and abs(nx - sx) <= half_width + 4.0:
                if best is None or gap < best[0]:
                    best = (gap, n)
        if best is not None:
            n = best[1]
            used.update((n, s))
            out.append((n, s, f"{runs[n].text.strip()}/{compact}", compact))
    return out


def _marker_callouts(runs: Sequence[TextRun], ctx: RoleContext, exclude: Collection[int]):
    """View numbers around an elevation marker — the sheet number in the middle, a
    number on each side the marker looks toward (an interior elevation marker names up
    to four views) — as (number run, 'N/SHEET'). A lone number belongs to a stacked
    bubble, never to this."""
    out = []
    for s, sheet_run in enumerate(runs):
        compact = sheet_run.text.strip().upper().replace(" ", "")
        if not _SHEET_ONLY.match(compact) or compact not in ctx.registry:
            continue
        if compact == (ctx.sheet_number or "").upper() and _in_title_block(sheet_run.bbox, ctx):
            continue
        sx, sy = _centre(sheet_run.bbox)
        height = _height(sheet_run.bbox)
        sides = []
        for n, num_run in enumerate(runs):
            if n in exclude or n == s or not _STACK_NUMBER.match(num_run.text.strip()):
                continue
            dx, dy = (a - b for a, b in zip(_centre(num_run.bbox), (sx, sy)))
            square = min(abs(dx), abs(dy)) <= _MARKER_SQUARE * height
            if square and 0.5 * height <= max(abs(dx), abs(dy)) <= _MARKER_REACH * height:
                sides.append(n)
        if len(sides) >= 2:
            out += [(n, f"{runs[n].text.strip()}/{compact}") for n in sides]
    return out


def _classify(
    run: TextRun, index: int, ctx: RoleContext
) -> tuple[AnnotationRole, str | None, float | None, str | None]:
    """(role, key, value, unit) for one run outside any section — the role order."""
    text = run.text.strip()
    upper = text.upper()
    compact = upper.replace(" ", "")
    short = len(compact) <= 6

    if ctx.sheet_number and compact == ctx.sheet_number.upper() and _in_title_block(run.bbox, ctx):
        return R.SHEET_NUMBER, compact, None, None
    if _is_scale(text):
        return R.SCALE, None, None, None
    callout = _INLINE_CALLOUT.match(compact)
    if callout:
        return R.CALLOUT, f"{callout.group(1)}/{callout.group(2)}", None, None
    if index in ctx.grid_runs:
        return R.GRID_LABEL, ctx.grid_runs[index], None, None
    if index in ctx.dimension_runs:  # '3600' on its dimension line, not a room number
        return R.DIMENSION, None, ctx.dimension_runs[index], "in"
    if ctx.sheet_type is SheetType.SCHEDULE:
        return (R.TITLE if norm_text(text) in ctx.titles else R.SCHEDULE), None, None, None

    tagged = _TAG_WITH_SIZE.match(text)
    if tagged and (size := parse_dimension_label(tagged.group(2))) is not None:
        return R.OPENING_TAG, normalize_mark(tagged.group(1)), float(size), "in"
    mark = normalize_mark(text) if short else None
    if mark and (mark in ctx.opening_marks or _OPENING_TAG.match(compact)):
        return R.OPENING_TAG, mark, None, None
    learned = ctx.conventions
    if (learned is not None and learned.opening_tag is not None
            and len(compact) <= _MAX_LEARNED_TAG and learned.opening_tag.fullmatch(compact)):
        return R.OPENING_TAG, normalize_mark(compact) or compact, None, None
    code = normalize_code(text) if short else None
    if code and code in ctx.spec_codes:
        return R.SPEC_TAG, code, None, None
    if _ROOM_NUMBER.match(compact) and _inside_any(run.bbox, ctx.spaces):
        return R.ROOM_NUMBER, compact, None, None
    if (learned is not None and learned.room_number is not None and len(compact) <= _MAX_LEARNED_TAG
            and learned.room_number.fullmatch(compact) and _inside_any(run.bbox, ctx.spaces)):
        return R.ROOM_NUMBER, compact, None, None
    if _KEYNOTE.match(compact) and compact in ctx.keynote_keys:
        return R.KEYNOTE_TAG, compact, None, None

    if norm_text(text) in ctx.titles:  # the sheet's own drawing title, whatever it names
        return R.TITLE, None, None, None
    if len(text) <= 14 and (inches := parse_dimension_label(text)) is not None:
        return R.DIMENSION, None, float(inches), "in"
    area = AREA_ANNOT.search(text) if len(text) <= 24 else None
    if area:
        unit = "ft2" if ("ft" in area.group(2).lower() or area.group(2).upper() == "SF") else "m2"
        return R.AREA, None, float(area.group(1)), unit
    if len(text) <= 16 and (grade := parse_slope_label(text)) is not None:
        return R.SLOPE, None, grade, "ratio"
    if _LEVEL.search(text) and any(c.isdigit() for c in text):
        ft_in = _FT_IN.search(text)
        if ft_in is not None:
            return R.LEVEL, None, int(ft_in.group(1)) * 12 + float(ft_in.group(2) or 0), "in"
        if _is_prose(text):
            return R.NOTE, None, None, None
        if reads_as_title(text):  # 'LEVEL 2 FLOOR PLAN' names a drawing, not a datum
            return R.TITLE, None, None, None
        return R.LEVEL, None, None, None

    if parse_citations(text) and len(text) <= 40 and len(text.split()) <= 6:
        return R.CODE_CITATION, None, None, None
    if _is_prose(text):
        return R.NOTE, None, None, None
    if _is_room_name(text) and _inside_any(run.bbox, ctx.spaces):
        return R.ROOM_NAME, None, None, None
    if _in_title_block(run.bbox, ctx):
        return R.TITLE_BLOCK, None, None, None
    return R.OTHER, None, None, None


def _is_scale(text: str) -> bool:
    upper = text.upper()
    if parse_scale(text) is not None and ("SCALE" in upper or "=" in text):
        return True
    return bool(_SCALE_STATEMENT.match(norm_text(text)))


def _is_prose(text: str) -> bool:
    words = text.upper().split()
    if _NUMBERED.match(text) and len(words) >= 2:
        return True
    return len(words) >= 3 and any(w.strip(".,;:") in _FUNCTION_WORDS for w in words)


def _is_room_name(text: str) -> bool:
    t = text.strip()
    return bool(_ROOM_NAME.match(t)) and sum(c.isalpha() for c in t) >= 3 and len(t.split()) <= 4


def build_annotations(
    runs: Sequence[TextRun], ctx: RoleContext, *, sheet_id: str, page_number: int
) -> list[Annotation]:
    """Every run on a page as Annotations, in reading order: stacked callouts and
    note sections assembled first, everything else classified line by line, then
    prose lines of one drafted block merged into a single note."""

    def make(text: str, box: BBox, role: AnnotationRole, run: TextRun,
             key: str | None = None, value: float | None = None, unit: str | None = None) -> Annotation:
        ocr = run.source == "ocr"
        return Annotation(
            sheet_id=sheet_id,
            page_number=page_number,
            text=text,
            bbox=box,
            role=role,
            font_size=run.font_size,
            source="ocr" if ocr else "text-layer",
            confidence=_OCR_CONFIDENCE if ocr else 1.0,
            key=key,
            value=value,
            unit=unit,
            citations=parse_citations(text),
            refs=[] if role is R.SHEET_NUMBER else parse_sheet_mentions(text, ctx.registry),
            callouts=[key] if role is R.CALLOUT and key and "/" in key else parse_view_refs(text, ctx.registry),
        )

    placed: list[tuple[int, Annotation, int]] = []  # (first run index, annotation, block)
    consumed: set[int] = set()

    for n, s, key, sheet in _stacked_callouts(runs, ctx, consumed):
        consumed.update((n, s))
        box = _union([runs[n].bbox, runs[s].bbox])
        placed.append((min(n, s), make(key, box, R.CALLOUT, runs[s], key=key), -1))
    for n, key in _marker_callouts(runs, ctx, consumed):
        consumed.add(n)
        placed.append((n, make(runs[n].text.strip(), runs[n].bbox, R.CALLOUT, runs[n], key=key), -1))

    headings = ctx.conventions.note_headings if ctx.conventions is not None else ()
    for section in find_sections(runs, ctx.page_width, exclude=consumed, extra_headings=headings):
        heading = runs[section.heading]
        consumed.add(section.heading)
        placed.append((section.heading, make(heading.text.strip(), heading.bbox, section.role, heading), -1))
        for item in section_items(runs, section):
            consumed.update(item.indices)
            first = runs[item.indices[0]]
            placed.append((item.indices[0], make(item.text, item.bbox, section.role, first), -1))

    for i, run in enumerate(runs):
        if i in consumed:
            continue
        role, key, value, unit = _classify(run, i, ctx)
        placed.append((i, make(run.text.strip(), run.bbox, role, run, key, value, unit), run.block))

    placed.sort(key=lambda p: p[0])
    merged: list[tuple[Annotation, int]] = []
    for _i, ann, block in placed:
        if merged and ann.role is R.NOTE and block >= 0:
            prev, prev_block = merged[-1]
            if (
                prev.role is R.NOTE
                and prev_block == block
                and 0 <= ann.bbox[1] - prev.bbox[3] <= 1.6 * _height(ann.bbox)
            ):
                text = f"{prev.text} {ann.text}"
                merged[-1] = (
                    prev.model_copy(
                        update={
                            "text": text,
                            "bbox": _union([prev.bbox, ann.bbox]),
                            "citations": parse_citations(text),
                            "refs": parse_sheet_mentions(text, ctx.registry),
                            "callouts": parse_view_refs(text, ctx.registry),
                        }
                    ),
                    block,
                )
                continue
        merged.append((ann, block))
    return [ann for ann, _block in merged]
