"""Views: every numbered drawing on a sheet — a plan, a section, an elevation, a detail —
found from its title bar and given the area it occupies on the sheet.

A callout `3/A4.0` names view 3 on sheet A4.0, so linking it needs the views themselves.
Drawing sets title each view the same way: the view's number in a bubble, the title beside
it, a rule under the title and (usually) the scale under the rule. That bar sits at the
foot of the view, so a view occupies the area above its bar — up to the bar of the view
above it in the same column, or the sheet's drawing frame — and spans the bar's rule.
Read from the text layer and the drawn lines alone: deterministic, free, and exact where
the vision model's boxes are approximate (`ingest/details.py` stays the fallback for a
sheet whose views carry no title bar).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from planlint.link.text_layer import TextRun
from planlint.models import BBox

# (y, x0, x1): a horizontal line on the sheet
Rule = tuple[float, float, float]

_NUMBER = re.compile(r"^\d{1,2}[A-Z]?$")
_SCALE = re.compile(r"^SCALE\b", re.IGNORECASE)
_BUBBLE_GAP_PT = 30.0  # the number glyph sits this close to the left of its title
_TITLE_ABOVE_PT = 14.0  # the title sits on the line just above the scale line
_ALIGN_PT = 6.0  # title and scale line start at the same x
_LEFT_MARGIN_PT = 20.0  # the view's drawing may start a little left of its bubble
_COLUMN_OVERLAP = 0.3  # bars sharing this much width stack in one column
_MIN_RULE_PT = 60.0
_KINDS = (("SECTION", "section"), ("ELEVATION", "elevation"), ("PLAN", "plan"), ("SCHEDULE", "schedule"))


@dataclass(frozen=True)
class View:
    """One numbered view: its number, title and printed scale, what kind of drawing it
    is, the area it occupies and its title bar."""

    number: str
    title: str
    scale: str
    kind: str  # plan | section | elevation | schedule | detail
    region: BBox
    bar: BBox


def view_kind(title: str) -> str:
    upper = title.upper()
    return next((kind for word, kind in _KINDS if re.search(rf"\b{word}S?\b", upper)), "detail")


def _centre_y(box: BBox) -> float:
    return (box[1] + box[3]) / 2


def _rule_under(rules: Sequence[Rule], y_lo: float, y_hi: float, x_start: float) -> float | None:
    """The right end of the longest rule running under a title from its bubble."""
    ends = [x1 for y, x0, x1 in rules if y_lo <= y <= y_hi and x0 <= x_start and x1 - x0 >= _MIN_RULE_PT]
    return max(ends, default=None)


def _scale_bars(runs: Sequence[TextRun], rules: Sequence[Rule]) -> list[dict]:
    """Title bars anchored on a SCALE line: the number to its left, the title above."""
    bars = []
    for scale in runs:
        if not _SCALE.match(scale.text.strip()):
            continue
        sx0, sy0, sx1, sy1 = scale.bbox
        numbers = [
            r for r in runs
            if _NUMBER.match(r.text.strip()) and r.bbox[2] <= sx0 + 2 and sx0 - r.bbox[2] <= _BUBBLE_GAP_PT
            and sy0 - 22 <= _centre_y(r.bbox) <= sy1 + 4
        ]
        if not numbers:
            continue
        number = min(numbers, key=lambda r: sx0 - r.bbox[2])
        titles = sorted(
            (r for r in runs if r is not scale and abs(r.bbox[0] - sx0) <= _ALIGN_PT
             and r.bbox[3] <= sy0 + 2 and sy0 - r.bbox[3] <= _TITLE_ABOVE_PT),
            key=lambda r: sy0 - r.bbox[3],
        )
        title = titles[0] if titles else None
        right = _rule_under(rules, sy0 - 8, sy1, sx0 + 4)
        if right is None:
            right = max(sx1, title.bbox[2] if title else sx1)
        top = min([number.bbox[1]] + ([title.bbox[1]] if title else []))
        bars.append({"number": number, "title": title, "scale": scale.text.strip(),
                     "x0": number.bbox[0], "x1": right, "top": top, "bottom": sy1})
    return bars


def _ruled_bars(runs: Sequence[TextRun], rules: Sequence[Rule], taken: set[int]) -> list[dict]:
    """Title bars with no SCALE line under them: a number, the title beside it on the
    same line, and a rule under both reaching past the title."""
    bars = []
    for number in runs:
        if id(number) in taken or not _NUMBER.match(number.text.strip()):
            continue
        nx0, ny0, nx1, ny1 = number.bbox
        beside = [
            r for r in runs
            if r is not number and 0 <= r.bbox[0] - nx1 <= _BUBBLE_GAP_PT
            and abs(_centre_y(r.bbox) - _centre_y(number.bbox)) <= 0.5 * (ny1 - ny0)
            and sum(c.isalpha() for c in r.text) >= 3 and (r.font_size or 0) >= 0.8 * (number.font_size or 0)
        ]
        if not beside:
            continue
        title = min(beside, key=lambda r: r.bbox[0])
        right = _rule_under(rules, title.bbox[3] - 2, title.bbox[3] + 8, nx1)
        if right is None or right < title.bbox[2]:
            continue
        scale = next((r.text.strip() for r in runs if r is not title and title.bbox[2] <= r.bbox[0] <= right
                      and abs(_centre_y(r.bbox) - _centre_y(title.bbox)) <= 6 and "=" in r.text), "")
        bars.append({"number": number, "title": title, "scale": scale,
                     "x0": nx0, "x1": right, "top": min(ny0, title.bbox[1]), "bottom": max(ny1, title.bbox[3] + 8)})
    return bars


def find_views(runs: Sequence[TextRun], rules: Sequence[Rule], frame: BBox) -> list[View]:
    """Every titled view among `runs`, its area bounded by the bars above it in its
    column and by `frame` (the sheet's drawing border)."""
    bars = _scale_bars(runs, rules)
    taken = {id(b["number"]) for b in bars}
    bars += _ruled_bars(runs, rules, taken)
    views = []
    for bar in bars:
        width = bar["x1"] - bar["x0"]
        above = [
            other["bottom"] for other in bars
            if other is not bar and other["bottom"] <= bar["top"]
            and min(other["x1"], bar["x1"]) - max(other["x0"], bar["x0"]) > _COLUMN_OVERLAP * width
        ]
        top = max(above) + 2 if above else frame[1] + 2
        region = (  # stacked views leave a point between them: text belongs to one view
            max(frame[0] + 2, bar["x0"] - _LEFT_MARGIN_PT),
            top,
            min(frame[2] - 2, bar["x1"] + 4),
            bar["bottom"] + 1,
        )
        title = bar["title"].text.strip() if bar["title"] is not None else ""
        views.append(View(
            number=bar["number"].text.strip(), title=title, scale=bar["scale"], kind=view_kind(title),
            region=region, bar=(bar["x0"], bar["top"], bar["x1"], bar["bottom"]),
        ))
    return views


def _page_lines(page) -> tuple[list[Rule], BBox]:
    """The sheet's horizontal rules and its drawing frame (the border lines that run
    most of the page's width and height; the page itself when there are none)."""
    width, height = page.rect.width, page.rect.height
    rules: list[Rule] = []
    across: list[float] = []
    down: list[float] = []
    for drawing in page.get_drawings():
        for item in drawing["items"]:
            if item[0] == "l":
                (x0, y0), (x1, y1) = (item[1].x, item[1].y), (item[2].x, item[2].y)
            elif item[0] == "re":
                rect = item[1]
                for (x0, y0, x1, y1) in ((rect.x0, rect.y0, rect.x1, rect.y0), (rect.x0, rect.y1, rect.x1, rect.y1),
                                         (rect.x0, rect.y0, rect.x0, rect.y1), (rect.x1, rect.y0, rect.x1, rect.y1)):
                    if abs(y1 - y0) < 0.5 and abs(x1 - x0) >= _MIN_RULE_PT:
                        rules.append((y0, min(x0, x1), max(x0, x1)))
                        if abs(x1 - x0) > 0.5 * width:
                            across.append(y0)
                    elif abs(x1 - x0) < 0.5 and abs(y1 - y0) > 0.5 * height:
                        down.append(x0)
                continue
            else:
                continue
            if abs(y1 - y0) < 0.5 and abs(x1 - x0) >= _MIN_RULE_PT:
                rules.append(((y0 + y1) / 2, min(x0, x1), max(x0, x1)))
                if abs(x1 - x0) > 0.5 * width:
                    across.append((y0 + y1) / 2)
            elif abs(x1 - x0) < 0.5 and abs(y1 - y0) > 0.5 * height:
                down.append((x0 + x1) / 2)
    frame = (
        min(down, default=0.0), min(across, default=0.0),
        max(down, default=width), max(across, default=height),
    )
    return rules, frame


def views_on_page(page, runs: Sequence[TextRun]) -> list[View]:
    """The views on one PDF page (sync — PyMuPDF; call off the event loop)."""
    rules, frame = _page_lines(page)
    return find_views(runs, rules, frame)
