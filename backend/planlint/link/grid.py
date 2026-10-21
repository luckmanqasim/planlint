"""Column grid: the coordinate system engineers locate things by ('the door at B/2').

A grid line is a long axis-aligned line — usually dashed — with a short label
(`A`, `B.1`, `3`) in a bubble at its end. Detection is deterministic: a label-shaped
run counts only when collinear segments through its centre cover a real fraction of
the page and reach within a bubble's distance of it. A section cut is also a long
labelled line, so a grid must be a *family*: at least two parallel lines labelled the
same way (letters, or numbers). `grid_ref` then names the lines that bracket an
element.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from statistics import median
from typing import Literal

from planlint.ingest.vector_geometry import _AXIS_TOL_PT, Primitive
from planlint.link.text_layer import TextRun
from planlint.models import BBox

_GRID_LABEL = re.compile(r"^(?:[A-Z]{1,2}(?:\.\d)?|\d{1,2}(?:\.\d)?)$")
_ALIGN_PT = 3.0  # the line passes this close to the bubble's centre
_REACH_PT = 40.0  # and starts this close to the bubble
_MIN_SPAN_FRAC = 0.25  # and covers at least this fraction of the page along its axis
_ON_LINE_PT = 4.0  # an element centred this close to a line sits on it


@dataclass(frozen=True)
class GridLine:
    """One grid line: its label, its axis ('v' = a vertical line at x = offset,
    'h' = a horizontal line at y = offset), and the run index of its bubble label."""

    key: str
    axis: Literal["v", "h"]
    offset: float
    run_index: int


def _coverage(spans: list[tuple[float, float]]) -> float:
    total, end = 0.0, float("-inf")
    for lo, hi in sorted(spans):
        if hi <= end:
            continue
        total += hi - max(lo, end)
        end = hi
    return total


def _reach(label_lo: float, label_hi: float, spans: list[tuple[float, float]]) -> float:
    """Distance along the axis from the label to the nearest part of the line."""
    best = float("inf")
    for lo, hi in spans:
        if hi < label_lo:
            best = min(best, label_lo - hi)
        elif lo > label_hi:
            best = min(best, lo - label_hi)
        else:
            return 0.0
    return best


def detect_grid(
    runs: Sequence[TextRun],
    primitives: Sequence[Primitive],
    page_width: float,
    page_height: float,
) -> list[GridLine]:
    """The sheet's grid lines (empty when the sheet has no grid)."""
    verticals: list[tuple[float, float, float]] = []  # (x, y_lo, y_hi)
    horizontals: list[tuple[float, float, float]] = []  # (y, x_lo, x_hi)
    for p in primitives:
        if p.is_curve:
            continue
        (x0, y0), (x1, y1) = p.p0, p.p1
        if abs(x1 - x0) <= _AXIS_TOL_PT and abs(y1 - y0) > _AXIS_TOL_PT:
            verticals.append(((x0 + x1) / 2, min(y0, y1), max(y0, y1)))
        elif abs(y1 - y0) <= _AXIS_TOL_PT and abs(x1 - x0) > _AXIS_TOL_PT:
            horizontals.append(((y0 + y1) / 2, min(x0, x1), max(x0, x1)))

    candidates: list[GridLine] = []
    for index, run in enumerate(runs):
        key = run.text.strip().upper()
        if not _GRID_LABEL.match(key):
            continue
        x0, y0, x1, y1 = run.bbox
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        for axis, segments, centre, span_frac, lo, hi in (
            ("v", verticals, cx, page_height, y0, y1),
            ("h", horizontals, cy, page_width, x0, x1),
        ):
            through = [(a, b) for offset, a, b in segments if abs(offset - centre) <= _ALIGN_PT]
            if (
                through
                and _coverage(through) >= _MIN_SPAN_FRAC * span_frac
                and _reach(lo, hi, through) <= _REACH_PT
            ):
                offsets = [o for o, _a, _b in segments if abs(o - centre) <= _ALIGN_PT]
                candidates.append(GridLine(key, axis, median(offsets), index))  # type: ignore[arg-type]
                break

    # A grid is a family: two or more parallel lines labelled the same way.
    families: dict[tuple[str, bool], list[GridLine]] = {}
    for line in candidates:
        families.setdefault((line.axis, line.key[0].isdigit()), []).append(line)
    return [line for family in families.values() if len(family) >= 2 for line in family]


def _bracket(position: float, lines: list[GridLine]) -> str | None:
    on = [g for g in lines if abs(g.offset - position) <= _ON_LINE_PT]
    if on:
        return on[0].key
    before = [g for g in lines if g.offset < position]
    after = [g for g in lines if g.offset > position]
    if not before or not after:
        return None  # outside the grid
    return f"{max(before, key=lambda g: g.offset).key}-{min(after, key=lambda g: g.offset).key}"


def grid_ref(bbox: BBox, lines: Sequence[GridLine]) -> str | None:
    """The grid location of an element's centre ('B-C/1-2', 'B/1-2'), letters
    first, or None when the sheet has no grid on both axes or it lies outside it."""
    cx, cy = (bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2
    vertical = [g for g in lines if g.axis == "v"]
    horizontal = [g for g in lines if g.axis == "h"]
    if not vertical or not horizontal:
        return None
    v_part, h_part = _bracket(cx, vertical), _bracket(cy, horizontal)
    if v_part is None or h_part is None:
        return None
    if vertical[0].key[0].isdigit() and not horizontal[0].key[0].isdigit():
        return f"{h_part}/{v_part}"
    return f"{v_part}/{h_part}"
