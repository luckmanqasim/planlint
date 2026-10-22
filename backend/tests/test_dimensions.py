"""Dimension-grid tests: binding a dimension text to its dimension line, the
value↔span×scale validation seam, and span attribution. Pure geometry — no LLM,
no DB. Coordinates are synthetic PDF points; scale is real-inches per point."""

from __future__ import annotations

import pytest

from planlint.ingest.dimensions import (
    Dimension,
    bind_metric_dimensions,
    build_dimension_grid,
    measure_span,
)
from planlint.ingest.vector_geometry import Primitive, TextLabel


def _text(s: str, cx: float, cy: float) -> TextLabel:
    return TextLabel(text=s, bbox=(cx - 6, cy - 4, cx + 6, cy + 4))


# A horizontal dimension line spanning 148 pt, with its text centred above it.
H_LINE = Primitive(p0=(100.0, 50.0), p1=(248.0, 50.0))


def test_binds_dimension_to_its_line():
    grid = build_dimension_grid([H_LINE], [_text('12\'-4"', 174, 40)], scale=1.0)
    assert grid == [Dimension(axis="h", lo=100.0, hi=248.0, offset=50.0, value_in=148.0)]


def test_value_span_mismatch_is_dropped():
    # '36"' sitting on a 148-pt line does not match its length — not a dimension
    # for that line (a mis-placed note or sub-chain fragment), so it is dropped.
    grid = build_dimension_grid([H_LINE], [_text('36"', 174, 40)], scale=1.0)
    assert grid == []


def test_structural_note_is_never_bound():
    # parse_dimension_label rejects the note, so it cannot enter the grid even
    # when it sits right on a line of the "right" length.
    grid = build_dimension_grid([H_LINE], [_text('2X12 JOISTS @ 148" OC', 174, 40)], scale=1.0)
    assert grid == []


def test_measure_span_matches_asset_extent():
    grid = build_dimension_grid([H_LINE], [_text('12\'-4"', 174, 40)], scale=1.0)
    # A room whose x-extent equals the dim span (slightly inset — snap jitter).
    assert measure_span(grid, "h", 105.0, 244.0) == 148.0
    # No dimension brackets a different extent, or the wrong axis.
    assert measure_span(grid, "h", 300.0, 400.0) is None
    assert measure_span(grid, "v", 100.0, 248.0) is None


def test_vertical_dimension():
    v_line = Primitive(p0=(50.0, 100.0), p1=(50.0, 220.0))  # span 120 pt
    grid = build_dimension_grid([v_line], [_text('10\'-0"', 40, 160)], scale=1.0)
    assert grid == [Dimension(axis="v", lo=100.0, hi=220.0, offset=50.0, value_in=120.0)]
    assert measure_span(grid, "v", 100.0, 220.0) == 120.0


def test_best_span_returns_the_dimension_with_its_label():
    from planlint.ingest.dimensions import best_span

    label = _text('12\'-4"', 174, 40)
    grid = build_dimension_grid([H_LINE], [label], scale=1.0)
    best = best_span(grid, "h", 105.0, 244.0)
    assert best is not None and (best.value_in, best.label) == (148.0, label)
    assert best_span(grid, "h", 300.0, 400.0) is None


# Metric drafting prints millimetres with no unit; a bare figure is a dimension only
# when the line it sits on is that long at the sheet's scale.
METRIC = 100 / 72  # 1:100, real inches per PDF point


def test_a_bare_millimetre_figure_binds_to_its_dimension_line():
    line = Primitive(p0=(100.0, 50.0), p1=(100.0 + 3600 / 25.4 / METRIC, 50.0))  # 3600 mm long
    labels = [TextLabel("3600", (140, 36, 160, 44)), TextLabel("101", (300, 300, 312, 308))]
    assert bind_metric_dimensions(labels, [line], METRIC) == {0: pytest.approx(141.73, abs=0.01)}


def test_a_bare_figure_its_line_does_not_measure_stays_unbound():
    line = Primitive(p0=(100.0, 50.0), p1=(160.0, 50.0))  # 2117 mm at 1:100
    assert bind_metric_dimensions([TextLabel("3600", (120, 36, 140, 44))], [line], METRIC) == {}


def test_a_stroke_shorter_than_the_figure_is_not_its_dimension_line():
    # A room number over a short stroke whose length happens to match it in mm.
    scale = 48 / 72  # 1/4" = 1'-0"
    stroke = Primitive(p0=(203.0, 210.0), p1=(203.0 + 120 / 25.4 / scale, 210.0))
    assert bind_metric_dimensions([TextLabel("120", (198, 200, 214, 208))], [stroke], scale) == {}
