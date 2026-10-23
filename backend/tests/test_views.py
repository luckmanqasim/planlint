"""Views: every numbered drawing on a sheet — a plan, a section, a detail — found from its
title bar (the number in its bubble, the title beside it, the SCALE line under the title,
the rule between them) and given the area it occupies on the sheet. Synthetic runs and
rules shaped like the American Farmhouse set's sheets; no PDF needed."""

from __future__ import annotations

import pymupdf

from planlint.link.text_layer import TextRun
from planlint.link.views import find_views, views_on_page

FRAME = (46.0, 18.0, 1115.0, 774.0)


def run(text, x0, y0, x1, y1, size=9.42):
    return TextRun(text=text, bbox=(x0, y0, x1, y1), font_size=size, block=0, line=0)


def bar(number, title, bubble_x, scale_y, rule_x1):
    """A title bar as the farmhouse draws it: the number left of the title, the title
    just above the SCALE line, the rule under the title."""
    x = bubble_x + 22
    runs = [
        run(number, bubble_x, scale_y - 9, bubble_x + 7, scale_y + 4, size=12.56),
        run(title, x, scale_y - 19, x + 8 * len(title), scale_y - 6, size=12.56),
        run('SCALE: 1-1/2" =1\'-0"', x, scale_y, x + 87, scale_y + 9),
    ]
    rule = (scale_y - 3, bubble_x - 7, rule_x1)
    return runs, rule


def test_a_title_bar_names_its_view_and_bounds_its_area():
    runs, rule = bar("3", '"THICK" WALL @ TILE FLOOR', 64, 754, 292)
    (view,) = find_views(runs, [rule], FRAME)
    assert (view.number, view.title, view.scale, view.kind) == (
        "3", '"THICK" WALL @ TILE FLOOR', 'SCALE: 1-1/2" =1\'-0"', "detail")
    x0, y0, x1, y1 = view.region
    assert x0 <= 50 and y0 == FRAME[1] + 2 and 292 <= x1 <= 300 and 763 <= y1 <= 767


def test_views_stack_in_columns_and_sit_side_by_side():
    # A4.0: three details down the left column, one tall one in the middle, two on the right
    layout = [("1", "TYPICAL EXTERIOR WALL", 64, 256, 292), ("2", "TYPICAL INTERIOR WALL", 64, 504, 292),
              ("3", '"THICK" WALL @ TILE FLOOR', 64, 754, 292), ("4", "FOUNDATION DETAIL", 325, 755, 695),
              ("5", "STAIR SECTION DETAIL", 730, 258, 1100), ("6", "OPTIONAL PORCH RAILING", 730, 755, 1101)]
    runs, rules = [], []
    for spec in layout:
        r, rule = bar(*spec)
        runs += r
        rules.append(rule)
    regions = {v.number: v.region for v in find_views(runs, rules, FRAME)}
    assert set(regions) == {"1", "2", "3", "4", "5", "6"}
    assert regions["1"][1] < regions["1"][3] < regions["2"][1] < regions["2"][3] < regions["3"][1]
    assert regions["4"][1] == FRAME[1] + 2 and regions["4"][3] > 760  # nothing above it in its column
    assert regions["6"][1] > regions["5"][3]  # under 5, not up to the frame
    assert regions["1"][2] < regions["4"][0] and regions["4"][2] < regions["5"][0]


def test_kind_follows_the_title():
    kinds = {}
    for i, title in enumerate(["TRANSVERSE SECTION @ LIVING ROOM", "FRONT ELEVATION (SOUTH)",
                               "WINDER STAIRS - PLAN DETAIL", "FOUNDATION DETAIL"]):
        runs, rule = bar(str(i + 1), title, 64 + 300 * i, 754, 64 + 300 * i + 250)
        kinds.update({v.title: v.kind for v in find_views(runs, [rule], FRAME)})
    assert kinds == {"TRANSVERSE SECTION @ LIVING ROOM": "section", "FRONT ELEVATION (SOUTH)": "elevation",
                     "WINDER STAIRS - PLAN DETAIL": "plan", "FOUNDATION DETAIL": "detail"}


def test_a_stray_number_is_not_a_view():
    runs = [run("3", 300, 300, 307, 312, size=12.56), run("HARDWOOD FLOOR", 320, 300, 400, 309),
            run("SCALE", 600, 600, 630, 609)]  # a bare SCALE label with no number beside it
    assert find_views(runs, [], FRAME) == []


def test_a_title_bar_without_a_scale_line_is_still_a_view():
    # Many offices print the scale at the far end of the title line instead of under it.
    runs = [run("2", 100, 700, 107, 713, size=12.56),
            run("STAIR SECTION", 122, 700, 230, 713, size=12.56),
            run('1/2" = 1\'-0"', 420, 702, 470, 711)]
    (view,) = find_views(runs, [(716.0, 93.0, 480.0)], FRAME)
    assert (view.number, view.title, view.kind) == ("2", "STAIR SECTION", "section")
    assert view.region[2] >= 480 and view.region[3] >= 716


def test_views_are_read_off_a_real_page():
    doc = pymupdf.open()
    page = doc.new_page(width=1224, height=792)
    for x0, y0, x1, y1 in ((46, 18, 1115, 18), (46, 774, 1115, 774), (46, 18, 46, 774), (1115, 18, 1115, 774)):
        page.draw_line((x0, y0), (x1, y1))  # the drawing frame
    page.draw_circle((68, 752), 10)
    page.insert_text((64, 757), "1", fontsize=12.56)
    page.insert_text((86, 747), "TYPICAL EXTERIOR WALL", fontsize=12.56)
    page.draw_line((58, 751), (292, 751))
    page.insert_text((86, 763), 'SCALE: 1-1/2" =1\'-0"', fontsize=9.42)
    from planlint.link.text_layer import extract_text_runs

    (view,) = views_on_page(page, extract_text_runs(page))
    doc.close()
    assert (view.number, view.title) == ("1", "TYPICAL EXTERIOR WALL")
    assert view.region[1] <= 21 and view.region[2] >= 290
