"""Column grid: grid bubbles plus the long (often dashed) axis lines through them give
every element the location an engineer says out loud — 'the door at B/1-2'."""

from __future__ import annotations

import pymupdf

from planlint.ingest.vector_geometry import extract_primitives
from planlint.link.grid import detect_grid, grid_ref
from planlint.link.text_layer import extract_text_runs


def _dashed_v(page, x, y0, y1):
    for y in range(int(y0), int(y1), 20):
        page.draw_line((x, y), (x, y + 12))


def _dashed_h(page, y, x0, x1):
    for x in range(int(x0), int(x1), 20):
        page.draw_line((x, y), (x + 12, y))


def _gridded_page():
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    for label, x in (("A", 100), ("B", 250), ("C", 400)):
        page.insert_text((x - 3, 62), label, fontsize=10)  # bubble above the line
        _dashed_v(page, x, 80, 700)
    for label, y in (("1", 150), ("2", 450)):
        page.insert_text((44, y + 3), label, fontsize=10)  # bubble left of the line
        _dashed_h(page, y, 70, 560)
    return doc, page


def _detect(doc, page):
    primitives, _labels = extract_primitives(page)
    lines = detect_grid(extract_text_runs(page), primitives, page.rect.width, page.rect.height)
    doc.close()
    return lines


def test_detects_dashed_grid_lines():
    lines = _detect(*_gridded_page())
    assert sorted((g.key, g.axis, round(g.offset)) for g in lines) == [
        ("1", "h", 150), ("2", "h", 450),
        ("A", "v", 100), ("B", "v", 250), ("C", "v", 400),
    ]


def test_grid_ref_between_and_on_lines():
    lines = _detect(*_gridded_page())
    assert grid_ref((150, 250, 200, 300), lines) == "A-B/1-2"
    assert grid_ref((240, 280, 260, 300), lines) == "B/1-2"  # centred on line B
    assert grid_ref((20, 250, 40, 260), lines) is None  # outside the grid


def test_number_axis_reads_after_the_letter_axis():
    # numbers across the top, letters down the side: still 'letter/number'
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    for label, x in (("1", 100), ("2", 300)):
        page.insert_text((x - 3, 62), label, fontsize=10)
        _dashed_v(page, x, 80, 700)
    for label, y in (("A", 150), ("B", 450)):
        page.insert_text((44, y + 3), label, fontsize=10)
        _dashed_h(page, y, 70, 560)
    lines = _detect(doc, page)
    assert grid_ref((150, 250, 200, 300), lines) == "A-B/1-2"


def test_short_line_under_a_label_is_not_grid():
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    for label, x in (("A", 100), ("B", 250)):
        page.insert_text((x - 3, 62), label, fontsize=10)
        page.draw_line((x, 80), (x, 110))  # a 30 pt tick, not a grid line
    assert _detect(doc, page) == []


def test_a_lone_labelled_line_is_a_section_cut_not_a_grid():
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.insert_text((97, 62), "A", fontsize=10)
    _dashed_v(page, 100, 80, 700)
    assert _detect(doc, page) == []


def test_no_grid_gives_no_reference():
    assert grid_ref((0, 0, 10, 10), []) is None
