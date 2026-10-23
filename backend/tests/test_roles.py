"""Deterministic roles: what each piece of printed text IS. One synthetic run list per
rule cluster — no PDF needed. The ordering matters (first match wins), so several
tests pin a text that two rules could claim to the rule that must win."""

from __future__ import annotations

import pytest

from planlint.ingest.sheet_type import SheetType
from planlint.link.roles import RoleContext, build_annotations
from planlint.link.text_layer import TextRun
from planlint.models import AnnotationRole as R

W, H = 612.0, 792.0
ROOM = (100.0, 100.0, 300.0, 250.0)  # a space on the sheet, in PDF points


def run(text, x, y, size=8.0, block=0, line=0):
    return TextRun(text=text, bbox=(x, y, x + 0.5 * size * len(text), y + 1.2 * size),
                   font_size=size, block=block, line=line)


def boxed(text, x0, y0, x1, y1, size=9.42, block=0):
    return TextRun(text=text, bbox=(x0, y0, x1, y1), font_size=size, block=block, line=0)


def ctx(**kw):
    base = dict(page_width=W, page_height=H,
                registry={"A1.1": "PLAN", "A8.1": "DETAILS", "A1.7": "DETAIL PLANS", "A2.5": "INTERIOR ELEVATIONS",
                          "A4.0": "TYPICAL DETAILS"})
    base.update(kw)
    return RoleContext(**base)


def classify(runs, **kw):
    return build_annotations(runs, ctx(**kw), sheet_id="sheet-1", page_number=0)


def roles(anns):
    return {a.text: a.role for a in anns}


def test_title_block_number_and_scale():
    anns = classify(
        [run("A1.1", 520, 740, size=14, block=1), run("SCALE: 1/4\" = 1'-0\"", 60, 60, block=2)],
        sheet_number="A1.1",
    )
    assert roles(anns) == {"A1.1": R.SHEET_NUMBER, "SCALE: 1/4\" = 1'-0\"": R.SCALE}
    assert next(a for a in anns if a.role is R.SHEET_NUMBER).key == "A1.1"


def test_inline_and_stacked_callouts_get_keys():
    inline = run("3/A8.1", 400, 300, block=1)
    number = run("2", 202, 400, block=2)  # bubble top half…
    sheet = run("A8.1", 196, 411, block=3)  # …directly over its sheet number
    anns = classify([inline, number, sheet])
    callouts = sorted((a.key, a.refs) for a in anns if a.role is R.CALLOUT)
    assert callouts == [("2/A8.1", ["A8.1"]), ("3/A8.1", ["A8.1"])]
    assert len(anns) == 2  # the stacked pair is ONE annotation
    stacked = next(a for a in anns if a.key == "2/A8.1")
    assert stacked.bbox == (196, 400, sheet.bbox[2], sheet.bbox[3])


def test_stacked_pair_needs_a_registry_sheet():
    anns = classify([run("2", 202, 400, block=1), run("Z9.9", 196, 411, block=2)])
    assert R.CALLOUT not in {a.role for a in anns}


def test_tags_resolve_against_indexes():
    anns = classify(
        [run("D3", 50, 50, block=1), run("X-40", 50, 80, block=2),
         run("3", 50, 110, block=3), run("7", 50, 140, block=4)],
        opening_marks=frozenset({"D3"}), spec_codes=frozenset({"X40"}),
        keynote_keys=frozenset({"3"}),
    )
    got = {a.text: (a.role, a.key) for a in anns}
    assert got == {
        "D3": (R.OPENING_TAG, "D3"),
        "X-40": (R.SPEC_TAG, "X40"),
        "3": (R.KEYNOTE_TAG, "3"),
        "7": (R.OTHER, None),
    }


def test_tag_with_its_size_keeps_both_reads():
    # The offline sample labels a door 'D1 36"': it is the tag AND a dimension.
    ann = classify([run('D1 36"', 50, 50)])[0]
    assert (ann.role, ann.key, ann.value, ann.unit) == (R.OPENING_TAG, "D1", 36.0, "in")


def test_text_that_points_at_a_view_keeps_which_view():
    anns = classify(
        [run("THICK WALL: SEE 3/A4.0", 40, 100, block=1),
         run("SEE 3/A1.7", 40, 200, block=2),
         run("PLAN: 3/A1.7, SECTION: 5/A4.0", 40, 300, block=3),
         run("3/A8.1", 300, 400, block=4),
         run("SEE 9/Z9.9 AND 1/4\" GAP", 40, 500, block=5)]  # no such sheet; a fraction is not a view
    )
    got = {a.text: (a.role, a.callouts) for a in anns}
    assert got["THICK WALL: SEE 3/A4.0"][1] == ["3/A4.0"]
    assert got["SEE 3/A1.7"][1] == ["3/A1.7"]
    assert got["PLAN: 3/A1.7, SECTION: 5/A4.0"][1] == ["3/A1.7", "5/A4.0"]
    assert got["3/A8.1"] == (R.CALLOUT, ["3/A8.1"])
    assert got['SEE 9/Z9.9 AND 1/4" GAP'][1] == []


def test_numbers_around_an_elevation_marker_each_name_a_view():
    # A1.7's kitchen marker: the sheet A2.5 in the diamond, views 1, 2 and 3 on three sides.
    marker = boxed("A2.5", 520.5, 216.3, 539.8, 225.7)
    anns = classify(
        [marker, boxed("1", 527, 183, 533, 195, block=1), boxed("3", 498, 214, 504, 227, block=2),
         boxed("2", 556, 214, 562, 227, block=3)]
    )
    callouts = sorted((a.key, a.callouts) for a in anns if a.role is R.CALLOUT)
    assert callouts == [("1/A2.5", ["1/A2.5"]), ("2/A2.5", ["2/A2.5"]), ("3/A2.5", ["3/A2.5"])]


def test_room_number_only_inside_space():
    inside = classify([run("101", 180, 180)], spaces=(ROOM,))[0]
    outside = classify([run("101", 400, 400)], spaces=(ROOM,))[0]
    assert (inside.role, inside.key) == (R.ROOM_NUMBER, "101")
    assert outside.role is not R.ROOM_NUMBER


def test_a_bare_figure_on_a_dimension_line_is_a_dimension_not_a_room_number():
    anns = classify([run("3600", 150, 150, block=1), run("101", 180, 200, block=2)],
                    spaces=(ROOM,), dimension_runs={0: 141.73})
    got = {a.text: (a.role, a.value, a.unit) for a in anns}
    assert got == {"3600": (R.DIMENSION, 141.73, "in"), "101": (R.ROOM_NUMBER, None, None)}


def test_the_text_layer_reads_metric_dimensions_off_their_lines():
    from planlint.ingest.spatial import _text_layer
    from planlint.ingest.vector_geometry import Primitive

    scale = 100 / 72  # 1:100
    line = Primitive(p0=(110.0, 140.0), p1=(110.0 + 3600 / 25.4 / scale, 140.0))
    runs = [run("3600", 150, 128, block=1), run("101", 180, 200, block=2)]
    anns, _grid = _text_layer(runs, [line], ctx(spaces=(ROOM,)), "sheet-1", 0, scale)
    assert roles(anns) == {"3600": R.DIMENSION, "101": R.ROOM_NUMBER}


def test_room_name_inside_space():
    ann = classify([run("TOILET", 150, 150)], spaces=(ROOM,))[0]
    assert ann.role is R.ROOM_NAME


@pytest.mark.parametrize(
    ("text", "role", "value", "unit"),
    [
        ("3'-0\"", R.DIMENSION, 36.0, "in"),
        ("12.5 m²", R.AREA, 12.5, "m2"),
        ("450 SF", R.AREA, 450.0, "ft2"),
        ("1:12", R.SLOPE, pytest.approx(0.0833, abs=1e-3), "ratio"),
        ("T.O. SLAB EL. 100'-0\"", R.LEVEL, 1200.0, "in"),
    ],
)
def test_measure_roles_carry_values(text, role, value, unit):
    ann = classify([run(text, 40, 400)])[0]
    assert (ann.role, ann.value, ann.unit) == (role, value, unit)


def test_scale_role_is_for_scale_statements_not_any_mention_of_scale():
    anns = classify(
        [run("SCALE: AS NOTED", 40, 60, block=1),
         run("NOT TO SCALE", 40, 80, block=2),
         run("GRAPHIC SCALE", 40, 100, block=3),
         run("SCALE 1\" = 20'", 40, 120, block=4),
         run("DO NOT SCALE DRAWINGS", 40, 300, block=5)]
    )
    got = roles(anns)
    assert {text: got[text] for text in ("SCALE: AS NOTED", "NOT TO SCALE", "GRAPHIC SCALE",
                                         "SCALE 1\" = 20'")} == dict.fromkeys(
        ("SCALE: AS NOTED", "NOT TO SCALE", "GRAPHIC SCALE", "SCALE 1\" = 20'"), R.SCALE)
    assert got["DO NOT SCALE DRAWINGS"] is R.NOTE  # an instruction, read as a note


def test_a_drawing_title_naming_a_level_is_a_title_not_a_datum():
    anns = classify(
        [run("LEVEL 2 FLOOR PLAN", 40, 700, size=12, block=1),  # this sheet's own title
         run("LEVEL 3 FLOOR PLAN", 240, 700, size=12, block=2),  # another view on the sheet
         run("LEVEL 2", 40, 300, block=3),  # a datum label on its line
         run("SEE LEVEL 2 PLAN FOR CONTINUATION", 40, 400, block=4)],
        titles=frozenset({"LEVEL 2 FLOOR PLAN"}),
    )
    got = roles(anns)
    assert got["LEVEL 2 FLOOR PLAN"] is R.TITLE
    assert got["LEVEL 3 FLOOR PLAN"] is R.TITLE
    assert got["LEVEL 2"] is R.LEVEL
    assert got["SEE LEVEL 2 PLAN FOR CONTINUATION"] is R.NOTE


def test_citation_short_vs_note_with_citations():
    short, long = classify(
        [run("ADA 404.2.3", 40, 100, block=1),
         run("PROVIDE 18 IN CLEAR AT PULL SIDE PER ADA 404.2.4", 40, 200, block=2)]
    )
    assert (short.role, short.citations) == (R.CODE_CITATION, ["404.2.3"])
    assert (long.role, long.citations) == (R.NOTE, ["404.2.4"])


def test_general_notes_merge_numbered_items():
    anns = classify(
        [
            run("GENERAL NOTES", 40, 100, size=10, block=1),
            run("1. ALL DOORS SHALL PROVIDE", 40, 116, block=2),
            run('32" MIN CLEAR WIDTH PER ADA 404.2.3.', 52, 126, block=3),
            run("2. VERIFY ALL DIMENSIONS IN FIELD.", 40, 140, block=4),
        ]
    )
    notes = [a for a in anns if a.role is R.NOTE]
    assert [a.text for a in notes] == [
        "GENERAL NOTES",
        '1. ALL DOORS SHALL PROVIDE 32" MIN CLEAR WIDTH PER ADA 404.2.3.',
        "2. VERIFY ALL DIMENSIONS IN FIELD.",
    ]
    assert notes[1].citations == ["404.2.3"]


def test_prose_lines_in_one_block_merge():
    anns = classify(
        [run('PROVIDE 18" MIN CLEAR AT', 300, 500, block=5, line=0),
         run("PULL SIDE OF DOOR.", 300, 510, block=5, line=1),
         run("VERIFY IN FIELD WITH OWNER.", 300, 600, block=6)]
    )
    assert [a.text for a in anns] == [
        'PROVIDE 18" MIN CLEAR AT PULL SIDE OF DOOR.',
        "VERIFY IN FIELD WITH OWNER.",
    ]


def test_keynote_legend_number_and_text_on_one_baseline_form_one_item():
    anns = classify(
        [run("KEYNOTES", 40, 100, size=10, block=1),
         run("3", 40, 116, block=2),
         run("PROVIDE GRAB BARS PER ADA 604.5", 56, 116, block=3)],
        keynote_keys=frozenset({"3"}),
    )
    assert [(a.role, a.text) for a in anns] == [
        (R.NOTE, "KEYNOTES"),
        (R.NOTE, "3 PROVIDE GRAB BARS PER ADA 604.5"),
    ]


def test_schedule_sheet_text_is_schedule():
    anns = classify(
        [run("DOOR SCHEDULE", 40, 40, size=12, block=1), run("D3", 40, 80, block=2),
         run("HM", 120, 80, block=3)],
        sheet_type=SheetType.SCHEDULE, titles=frozenset({"DOOR SCHEDULE"}),
        opening_marks=frozenset({"D3"}),
    )
    assert roles(anns) == {"DOOR SCHEDULE": R.TITLE, "D3": R.SCHEDULE, "HM": R.SCHEDULE}


def test_tag_lookalikes_stay_unlinked_roles():
    anns = classify(
        [run("HARDWARE AT D1 BY OWNER", 40, 100, block=1),
         run("101", 500, 700, block=2),
         run("1:50", 40, 300, block=3)],
        opening_marks=frozenset({"D1"}),
    )
    got = roles(anns)
    assert got["HARDWARE AT D1 BY OWNER"] is R.NOTE
    assert got["101"] is R.TITLE_BLOCK  # a number in the title block, no space around it
    assert got["1:50"] is not R.SCALE


def test_every_annotation_carries_sheet_and_page():
    anns = build_annotations([run("NOTE TEXT HERE", 40, 40)], ctx(), sheet_id="sheet-9", page_number=4)
    assert (anns[0].sheet_id, anns[0].page_number) == ("sheet-9", 4)


def test_learned_tag_pattern_extends_the_builtins():
    from planlint.agents.conventions import Conventions

    runs = [run("101A", 400, 400, block=1), run("D4", 450, 400, block=2), run("B12", 150, 150, block=3)]
    plain = roles(classify(runs, spaces=(ROOM,)))
    assert plain["101A"] is not R.OPENING_TAG and plain["D4"] is R.OPENING_TAG
    assert plain["B12"] is not R.ROOM_NUMBER

    learned = Conventions(opening_tag_source=r"^\d{3}[A-Z]$", room_number_source=r"^B\d{2}$")
    anns = classify(runs, spaces=(ROOM,), conventions=learned)
    got = {a.text: (a.role, a.key) for a in anns}
    assert got["101A"] == (R.OPENING_TAG, "101A")
    assert got["D4"] == (R.OPENING_TAG, "D4")  # the built-ins read exactly as before
    assert got["B12"] == (R.ROOM_NUMBER, "B12")  # inside the room


def test_learned_heading_opens_a_note_section():
    from planlint.agents.conventions import Conventions

    runs = [run("SHEET KEYNOTES", 40, 100, size=10, block=1), run("1 PROVIDE BLOCKING", 40, 116, block=2)]
    assert roles(classify(runs))["SHEET KEYNOTES"] is not R.NOTE
    learned = Conventions(note_headings=frozenset({"SHEET KEYNOTES"}))
    assert roles(classify(runs, conventions=learned)) == {
        "SHEET KEYNOTES": R.NOTE, "1 PROVIDE BLOCKING": R.NOTE,
    }


def test_text_inside_a_drawing_view_is_never_title_block_text():
    # A section's stair note, printed low and right on the sheet — where the title block
    # quadrant is — but inside the section's own view.
    section = (40.0, 20.0, 590.0, 700.0)
    anns = classify([run("PLAN: 3/A1.7", 440, 560, block=1), run("2012", 440, 760, block=2)],
                    views=(section,))
    assert roles(anns) == {"PLAN: 3/A1.7": R.OTHER, "2012": R.TITLE_BLOCK}
