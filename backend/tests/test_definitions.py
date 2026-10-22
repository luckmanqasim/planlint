"""Definitions: what a tag on a plan resolves to. Schedule rows keep EVERY column
(the fire rating and hardware set an engineer looks up, not just the width), keyed by
mark or room number; numbered notes and keynote legends become keyed definitions with
their citations and (for general notes) a strictly-parsed scope."""

from __future__ import annotations

import pymupdf
import pytest

from planlint.link.definitions import (
    DefinitionIndex,
    note_scope,
    parse_note_definitions,
    parse_schedule_definitions,
    rows_to_definitions,
)
from planlint.link.text_layer import TextRun
from planlint.models import AssetType, Definition

DOOR_COLS = [
    ("MARK", 40), ("SIZE", 90), ("TYPE", 190), ("FRAME", 240),
    ("FIRE RATING", 300), ("HARDWARE", 390), ("REMARKS", 470),
]


def _schedule(page, title, cols, rows, *, x=0.0, y0=60.0):
    page.insert_text((x + 40, y0), title, fontsize=12)
    for label, cx in cols:
        page.insert_text((x + cx, y0 + 24), label, fontsize=8)
    for r, row in enumerate(rows):
        for (_label, cx), cell in zip(cols, row):
            if cell:
                page.insert_text((x + cx, y0 + 44 + r * 18), cell, fontsize=8)


def _page():
    doc = pymupdf.open()
    return doc, doc.new_page(width=792, height=612)


def _by_key(defs):
    return {d.key: d for d in defs}


def test_door_schedule_rows_keep_every_column():
    doc, page = _page()
    _schedule(page, "DOOR SCHEDULE", DOOR_COLS, [
        ["D1", "3'-0\"x7'-0\"", "A", "HM", "-", "HW-1", ""],
        ["D3", "3'-0\"x7'-0\"", "B", "HM", "20 MIN", "HW-2", "CLOSER"],
    ])
    defs = _by_key(parse_schedule_definitions(page, page_number=2, sheet_id="sheet-s"))
    doc.close()
    d3 = defs["D3"]
    assert (d3.kind, d3.title, d3.sheet_id, d3.page_number) == ("door", "DOOR D3", "sheet-s", 2)
    assert d3.fields == {
        "MARK": "D3", "SIZE": "3'-0\"x7'-0\"", "TYPE": "B", "FRAME": "HM",
        "FIRE RATING": "20 MIN", "HARDWARE": "HW-2", "REMARKS": "CLOSER",
    }
    assert "REMARKS" not in defs["D1"].fields  # an empty cell is not a field
    assert "FIRE RATING: 20 MIN" in d3.text


def test_room_finish_schedule_keyed_by_number():
    cols = [("NO.", 40), ("ROOM NAME", 80), ("FLOOR", 170), ("BASE", 230),
            ("WALLS", 290), ("CEILING", 350), ("CLG HT", 420)]
    doc, page = _page()
    _schedule(page, "ROOM FINISH SCHEDULE", cols, [
        ["101", "OFFICE", "CPT-1", "RB-1", "PT-1", "ACT-1", "9'-0\""],
        ["104", "TOILET", "CT-1", "CT-B", "CT-W", "GWB", "8'-0\""],
    ])
    defs = _by_key(parse_schedule_definitions(page, page_number=2, sheet_id="sheet-s"))
    doc.close()
    assert set(defs) == {"101", "104"}
    assert (defs["104"].kind, defs["101"].title) == ("room", "ROOM 101")
    assert defs["104"].fields["CLG HT"] == "8'-0\""
    assert defs["104"].fields["ROOM NAME"] == "TOILET"


def test_fixture_and_hardware_schedules_are_not_opening_definitions():
    doc, page = _page()
    _schedule(page, "PLUMBING FIXTURE SCHEDULE", [("MARK", 40), ("DESCRIPTION", 100)],
              [["X-40", "LAVATORY"]])
    _schedule(page, "DOOR HARDWARE SCHEDULE", [("SET", 40), ("ITEMS", 100)],
              [["HW-1", "LEVER, CLOSER"]], y0=300)
    assert parse_schedule_definitions(page, page_number=0, sheet_id="s") == []
    doc.close()


def test_side_by_side_schedules_keep_their_own_columns():
    doc, page = _page()
    _schedule(page, "DOOR SCHEDULE", [("MARK", 0), ("SIZE", 50)],
              [["D1", "3'-0\"x7'-0\""]], x=0)
    _schedule(page, "WINDOW SCHEDULE", [("MARK", 0), ("SIZE", 50), ("GLAZING", 130)],
              [["W1", "3'-0\"x5'-0\"", "TEMPERED"]], x=300)
    defs = _by_key(parse_schedule_definitions(page, page_number=0, sheet_id="s"))
    doc.close()
    assert defs["D1"].fields == {"MARK": "D1", "SIZE": "3'-0\"x7'-0\""}
    assert (defs["W1"].kind, defs["W1"].fields["GLAZING"]) == ("window", "TEMPERED")


def test_row_bbox_spans_its_cells():
    doc, page = _page()
    _schedule(page, "DOOR SCHEDULE", DOOR_COLS,
              [["D3", "3'-0\"x7'-0\"", "B", "HM", "20 MIN", "HW-2", "CLOSER"]])
    (d3,) = parse_schedule_definitions(page, page_number=0, sheet_id="s")
    doc.close()
    x0, y0, x1, y1 = d3.bbox
    assert x0 <= 40 and x1 > 470 and y0 < 104 < y1


def test_ruled_rows_become_definitions_with_kind_per_mark():
    # The ruled-table path (PyMuPDF find_tables) hands rows over as strings.
    header = ["MARK", "SIZE", "TYPE"]
    rows = [["D1", "36\"x84\"", "A"], ["W1", "36\"x60\"", "FIXED"], ["", "", ""]]
    defs = rows_to_definitions("mixed", header, rows, page_number=1, sheet_id="s")
    assert [(d.kind, d.key, d.fields["TYPE"]) for d in defs] == [
        ("door", "D1", "A"), ("window", "W1", "FIXED"),
    ]


# ------------------------------------------------------------ note definitions


def run(text, x, y, size=8.0, block=0):
    return TextRun(text=text, bbox=(x, y, x + 0.5 * size * len(text), y + 1.2 * size),
                   font_size=size, block=block, line=0)


def test_general_notes_numbered_with_continuations():
    runs = [
        run("GENERAL NOTES", 40, 100, size=10, block=1),
        run("1. ALL DOORS SHALL PROVIDE", 40, 116, block=2),
        run('32" MIN CLEAR WIDTH PER ADA 404.2.3.', 52, 126, block=3),
        run("2. VERIFY ALL DIMENSIONS IN FIELD.", 40, 140, block=4),
    ]
    defs = parse_note_definitions(runs, page_number=0, sheet_id="sheet-c", page_width=612)
    assert [(d.kind, d.key, d.title) for d in defs] == [
        ("general_note", "1", "GENERAL NOTE 1"),
        ("general_note", "2", "GENERAL NOTE 2"),
    ]
    first = defs[0]
    assert first.text == 'ALL DOORS SHALL PROVIDE 32" MIN CLEAR WIDTH PER ADA 404.2.3.'
    assert first.citations == ["404.2.3"]
    assert first.applies_to == [AssetType.DOOR, AssetType.FIRE_EXIT]
    assert defs[1].applies_to == []
    assert (first.sheet_id, first.bbox[0]) == ("sheet-c", 40)


def test_keynote_legend():
    runs = [
        run("KEYNOTES", 40, 100, size=10, block=1),
        run("3", 40, 116, block=2),
        run("PROVIDE GRAB BARS PER ADA 604.5", 56, 116, block=3),
    ]
    (keynote,) = parse_note_definitions(runs, page_number=1, sheet_id="sheet-p", page_width=612)
    assert (keynote.kind, keynote.key, keynote.title) == ("keynote", "3", "KEYNOTE 3")
    assert (keynote.text, keynote.citations) == ("PROVIDE GRAB BARS PER ADA 604.5", ["604.5"])
    assert keynote.applies_to == []  # a keynote governs what it's tagged on, not a type


def test_unnumbered_and_legend_text_defines_nothing():
    runs = [
        run("NOTES", 40, 100, size=10, block=1),
        run("COORDINATE WITH MEP DRAWINGS.", 40, 116, block=2),
        run("LEGEND", 300, 100, size=10, block=3),
        run("1 EXISTING WALL TO REMAIN", 300, 116, block=4),
    ]
    assert parse_note_definitions(runs, page_number=0, sheet_id="s", page_width=612) == []


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ('ALL DOORS SHALL PROVIDE 32" MIN CLEAR WIDTH', [AssetType.DOOR, AssetType.FIRE_EXIT]),
        ("STAIRS SHALL HAVE HANDRAILS BOTH SIDES", [AssetType.STAIR]),
        ("ALL RAMPS AND CORRIDORS SHALL BE ACCESSIBLE", [AssetType.RAMP, AssetType.CORRIDOR]),
        ("ALL WINDOWS IN BEDROOMS SHALL MEET EGRESS", [AssetType.WINDOW]),
        ("VERIFY ALL DIMENSIONS IN FIELD", []),
        ("DOOR HARDWARE BY OWNER", []),
    ],
)
def test_note_scope_is_strict(text, want):
    assert note_scope(text) == want


def test_definition_index_prefers_same_sheet():
    on_a = Definition(kind="keynote", key="3", text="ON A1.1", sheet_id="sheet-a")
    on_b = Definition(kind="keynote", key="3", text="ON A2.1", sheet_id="sheet-b")
    door = Definition(kind="door", key="D3", sheet_id="sheet-s")
    index = DefinitionIndex([on_a, on_b, door])
    assert index.get("keynote", "3", sheet_id="sheet-b") is on_b
    assert index.get("keynote", "3", sheet_id="sheet-z") is on_a  # else the first printed
    assert index.get("door", "D3") is door
    assert index.get("door", "D9") is None
    assert index.keys("keynote") == frozenset({"3"})
    assert index.of_kind("door", "window") == [door]


def test_learned_heading_defines_its_keynotes():
    runs = [
        run("SHEET KEYNOTES", 40, 100, size=10, block=1),
        run("3", 40, 116, block=2),
        run("PROVIDE BLOCKING FOR GRAB BARS", 56, 116, block=3),
    ]
    assert parse_note_definitions(runs, page_number=0, sheet_id="s", page_width=612) == []
    (keynote,) = parse_note_definitions(runs, page_number=0, sheet_id="s", page_width=612,
                                        extra_headings=frozenset({"SHEET KEYNOTES"}))
    assert (keynote.kind, keynote.key, keynote.text) == ("keynote", "3", "PROVIDE BLOCKING FOR GRAB BARS")
