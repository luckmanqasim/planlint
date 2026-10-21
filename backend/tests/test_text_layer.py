"""Text runs: every line of printed text on a page, with the font size and block
grouping the role classifier keys off; OCR labels adapt into the same shape."""

from __future__ import annotations

import pymupdf

from planlint.ingest.vector_geometry import TextLabel
from planlint.link.text_layer import extract_text_runs, runs_from_labels


def test_runs_carry_font_size_position_and_source():
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.insert_text((72, 100), "FIRST FLOOR PLAN", fontsize=14)
    page.insert_text((72, 300), "D3", fontsize=8)
    runs = extract_text_runs(page)
    doc.close()
    by_text = {r.text: r for r in runs}
    assert set(by_text) == {"FIRST FLOOR PLAN", "D3"}
    assert abs(by_text["FIRST FLOOR PLAN"].font_size - 14) < 0.5
    assert abs(by_text["D3"].font_size - 8) < 0.5
    assert by_text["D3"].bbox[1] > by_text["FIRST FLOOR PLAN"].bbox[3]
    assert {r.source for r in runs} == {"text-layer"}


def test_text_matches_the_label_reader_exactly():
    # Annotations are joined back to the geometry labels that measured an asset by
    # (text, bbox) — the two readers must agree byte-for-byte.
    from planlint.ingest.vector_geometry import extract_primitives

    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.insert_text((100, 200), 'D1 36"', fontsize=7)
    page.insert_text((100, 400), "  PROVIDE GRAB BARS  ", fontsize=9)
    _prims, labels = extract_primitives(page)
    runs = extract_text_runs(page)
    doc.close()
    assert [(r.text, r.bbox) for r in runs] == [(lbl.text, lbl.bbox) for lbl in labels]


def test_blank_page_has_no_runs():
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    assert extract_text_runs(page) == []
    doc.close()


def test_ocr_labels_become_runs_sized_by_box_height():
    labels = [
        TextLabel(text="OFFICE", bbox=(10, 20, 60, 32)),
        TextLabel(text="101", bbox=(20, 34, 40, 44)),
    ]
    runs = runs_from_labels(labels)
    assert [(r.text, r.font_size, r.source, r.block) for r in runs] == [
        ("OFFICE", 12.0, "ocr", 0),
        ("101", 10.0, "ocr", 1),
    ]
