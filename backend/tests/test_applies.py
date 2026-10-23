"""What a view applies to: each reference on a plan reaches the elements it marks — a
section cut the elements it crosses, an elevation the face it looks at, an outlined
callout what its outline encloses, a note the element it points at or sits in — and
from there the finer views that view calls out. Coordinates are the American Farmhouse
1st floor plan's (A1.2), in PDF points."""

from __future__ import annotations

import pymupdf

from planlint.ingest.vector_geometry import extract_primitives
from planlint.link.applies import (
    ViewHop, bind_page, dashed_outlines, follow_views, title_namer, title_names, typical_hops,
)
from planlint.models import Annotation, AnnotationRole as R, AssetType as T, Detail, Link
from planlint.models import LinkKind as K, LinkMethod as M, PhysicalAsset

SHEET = "sheet-12"
LIVING = PhysicalAsset(id="living", type=T.ROOM, label="LIVING ROOM", bbox=(312, 206, 521, 481))
KITCHEN = PhysicalAsset(id="kitchen", type=T.ROOM, label="KITCHEN", bbox=(721, 206, 876, 339))
DINING = PhysicalAsset(id="dining", type=T.ROOM, label="DINING", bbox=(720, 339, 876, 481))
WC = PhysicalAsset(id="wc", type=T.ROOM, label="WC", bbox=(666, 206, 715, 307))
FRONT_PORCH = PhysicalAsset(id="front-porch", type=T.ROOM, label="FRONT PORCH", bbox=(348, 491, 846, 606))
BACK_PORCH = PhysicalAsset(id="back-porch", type=T.ROOM, label="BACK PORCH", bbox=(605, 139, 657, 196))
STAIR = PhysicalAsset(id="stair", type=T.STAIR, label="", bbox=(528, 206, 605, 390))
DOOR_A = PhysicalAsset(id="door-a", type=T.DOOR, label="A", bbox=(566, 486, 622, 489))
DOOR_B = PhysicalAsset(id="door-b", type=T.DOOR, label="B", bbox=(603, 196, 657, 199))  # the back door
WIN_SOUTH = PhysicalAsset(id="win-south", type=T.WINDOW, label="1", bbox=(741, 486, 788, 489))
WIN_NORTH = PhysicalAsset(id="win-north", type=T.WINDOW, label="2", bbox=(404, 199, 442, 202))
WIN_EAST = PhysicalAsset(id="win-east", type=T.WINDOW, label="1", bbox=(875, 321, 878, 366))
PLAN = [LIVING, KITCHEN, DINING, WC, FRONT_PORCH, BACK_PORCH, STAIR, DOOR_A, DOOR_B, WIN_SOUTH, WIN_NORTH, WIN_EAST]


def view(key, kind, scale='SCALE: 1/4" =1\'-0"', bbox=(0, 0, 100, 100)):
    number, sheet = key.split("/")
    return Detail(id=f"detail-{number}-{sheet}", sheet_number=sheet, number=number, kind=kind, scale=scale,
                  bbox=bbox, title=key)


VIEWS = {v_key: view(v_key, kind) for v_key, kind in (
    ("1/A3.1", "section"), ("1/A2.0", "elevation"), ("1/A1.7", "plan"), ("3/A1.7", "plan"), ("4/A1.7", "plan"))}


def bubble(key, box):
    return Annotation(sheet_id=SHEET, page_number=5, text=key, bbox=box, role=R.CALLOUT, key=key, callouts=[key])


def said(text, box, keys, role=R.NOTE):
    return Annotation(sheet_id=SHEET, page_number=5, text=text, bbox=box, role=role, callouts=list(keys))


def reached(hops):
    return {(h.asset_id, h.key) for h in hops}


def test_a_section_cut_reaches_what_it_crosses():
    top, bottom = bubble("1/A3.1", (396, 52, 415, 75)), bubble("1/A3.1", (396, 695, 415, 717))
    hops = bind_page([top, bottom], PLAN, [], [], VIEWS)
    assert reached(hops) == {(a, "1/A3.1") for a in ("living", "front-porch", "win-north")}
    assert all("cuts through" in h.rationale for h in hops)


def test_an_elevation_reaches_the_face_it_looks_at():
    south = bubble("1/A2.0", (686, 695, 705, 717))
    north = bubble("1/A2.2", (686, 52, 705, 75))
    hops = bind_page([south, north], PLAN, [], [], VIEWS | {"1/A2.2": view("1/A2.2", "elevation")})
    # no room is detected in the hall between the front and back doors: each door is still
    # only in its own face
    assert reached(hops) == {(a, "1/A2.0") for a in ("door-a", "win-south", "front-porch")} | {
        (a, "1/A2.2") for a in ("door-b", "win-north", "back-porch")}


def test_an_outlined_callout_reaches_what_its_outline_encloses():
    kitchen_detail = bubble("1/A1.7", (820, 136, 839, 158))
    hops = bind_page([kitchen_detail], PLAN, [], [(655, 177, 908, 381)], VIEWS)
    assert reached(hops) == {(a, "1/A1.7") for a in ("kitchen", "wc", "win-east")}


def test_a_note_reaches_the_element_it_points_at_sits_in_or_sits_beside():
    inside = said("SEE 3/A1.7", (531, 221, 580, 231), ["3/A1.7"], role=R.OTHER)  # written in the stair
    beside = said("PLAN: SEE 4/A1.7", (200, 283, 279, 292), ["4/A1.7"])  # 33 pt from the living room
    led = said("CHIMNEY DETAIL: SEE 4/A1.7", (100, 100, 200, 110), ["4/A1.7"])  # its leader ends on the kitchen
    leader = Link(source_id=led.id, source_label="Annotation", target_id="kitchen", target_label="PhysicalAsset",
                  kind=K.ANNOTATES, method=M.LEADER, confidence=0.9)
    hops = bind_page([inside, beside, led], PLAN, [leader], [], VIEWS)
    assert reached(hops) == {("stair", "3/A1.7"), ("living", "4/A1.7"), ("kitchen", "4/A1.7")}
    assert {h.asset_id: h.method for h in hops} == {"stair": "containment", "living": "proximity", "kitchen": "leader"}
    assert next(h for h in hops if h.asset_id == "stair").via == inside.id


def test_a_view_passes_on_the_finer_views_it_calls_out():
    section = view("1/A3.1", "section", 'SCALE: 1/4" =1\'-0"')
    eave = view("4/A4.2", "section", 'SCALE: 1-1/2" =1\'-0"')
    eave_sheet_mate = view("2/A4.2", "section", 'SCALE: 1-1/2" =1\'-0"')
    longitudinal = view("1/A3.0", "section", 'SCALE: 1/4" =1\'-0"')  # the only view on its sheet
    kitchen_plan = view("1/A1.7", "plan", 'SCALE: 1/2" =1\'-0"')
    kitchen_plan_mate = view("3/A1.7", "plan", 'SCALE: 1/2" =1\'-0"')
    kitchen_wall = view("1/A2.5", "elevation", 'SCALE: 1/2" =1\'-0"')
    kitchen_wall_mate = view("2/A2.5", "elevation", 'SCALE: 1/2" =1\'-0"')
    views = {f"{v.number}/{v.sheet_number}": v for v in (section, eave, eave_sheet_mate, longitudinal, kitchen_plan,
                                                         kitchen_plan_mate, kitchen_wall, kitchen_wall_mate)}
    calls = {"1/A3.1": ["4/A4.2", "1/A3.0"], "1/A1.7": ["1/A2.5"], "4/A4.2": ["1/A3.1"]}  # what each view prints
    start = [ViewHop("living", "1/A3.1", 0, "containment", "'SEE 1/A3.1' is written in it", "ann-1"),
             ViewHop("kitchen", "1/A1.7", 0, "leader", "its leader ends on it", "ann-2")]
    hops = follow_views(start, views, calls)
    assert {(h.asset_id, h.key, h.depth) for h in hops} == {
        ("living", "1/A3.1", 0), ("living", "4/A4.2", 1),  # a finer detail of the section
        ("kitchen", "1/A1.7", 0), ("kitchen", "1/A2.5", 1),  # the kitchen's wall, same scale, a partial view
    }  # never the whole-building section, never back up to the coarser view
    assert {(h.key, h.parent) for h in hops if h.depth == 1} == {("4/A4.2", "1/A3.1"), ("1/A2.5", "1/A1.7")}


def test_dashed_outlines_are_rebuilt_from_their_dashes():
    doc = pymupdf.open()
    page = doc.new_page(width=1224, height=792)

    def dashes(x0, y0, x1, y1):
        horizontal = y0 == y1
        length = (x1 - x0) if horizontal else (y1 - y0)
        at = 0.0
        while at < length:
            end = min(at + 9.0, length)
            if horizontal:
                page.draw_line((x0 + at, y0), (x0 + end, y0))
            else:
                page.draw_line((x0, y0 + at), (x0, y0 + end))
            at += 13.5

    for edge in ((655, 177, 908, 177), (655, 381, 908, 381), (655, 177, 655, 381), (908, 177, 908, 381)):
        dashes(*edge)
    dashes(405, 75, 405, 695)  # a lone dashed line — a section cut — encloses nothing
    page.draw_line((300, 300), (500, 300))  # solid lines are not outlines
    outlines = dashed_outlines(extract_primitives(page)[0])
    doc.close()
    assert len(outlines) == 1
    x0, y0, x1, y1 = outlines[0]
    assert abs(x0 - 655) <= 2 and abs(y0 - 177) <= 2 and abs(x1 - 908) <= 10 and abs(y1 - 381) <= 10


def test_a_view_shared_by_many_elements_passes_on_only_the_views_titled_for_each():
    def titled(key, title, scale):
        number, sheet = key.split("/")
        return Detail(sheet_number=sheet, number=number, title=title, scale=scale, kind="detail", bbox=(0, 0, 9, 9))

    views = {v.number + "/" + v.sheet_number: v for v in (
        titled("1/A3.2", "TRANSVERSE SECTION THROUGH CENTRAL HALL", 'SCALE: 1/4" =1\'-0"'),
        titled("2/A4.1", "SHED ROOF & BRACKET @ BACK PORCH", 'SCALE: 3/4" =1\'-0"'),
        titled("1/A4.1", "CHIMNEY & ROOF DETAIL", 'SCALE: 3/4" =1\'-0"'),
        titled("3/A4.3", "EXTERIOR DOOR HEAD & SILL", 'SCALE: 1-1/2" =1\'-0"'),
        titled("1/A4.3", "TYPICAL WINDOW HEAD", 'SCALE: 1-1/2" =1\'-0"'),
    )}
    calls = {"1/A3.2": ["2/A4.1", "1/A4.1"], "2/A4.1": ["3/A4.3"]}
    assets = {a.id: a for a in (DOOR_A, BACK_PORCH, FRONT_PORCH)}
    start = [ViewHop(a, "1/A3.2", 0, "geometry", "section 1/A3.2 cuts through it", "ann-cut") for a in assets]
    hops = follow_views(start, views, calls, names=lambda aid, v: title_names(assets[aid], v.title))
    assert {(h.asset_id, h.key, h.depth) for h in hops} == {
        ("door-a", "1/A3.2", 0), ("door-a", "3/A4.3", 2),  # its head & sill, by way of the porch roof
        ("back-porch", "1/A3.2", 0), ("back-porch", "2/A4.1", 1),
        ("front-porch", "1/A3.2", 0),  # the back porch's roof is not the front porch's
    }
    head = next(h for h in hops if h.key == "3/A4.3")
    assert head.rationale == "1/A3.2 → 2/A4.1 → 3/A4.3, titled 'EXTERIOR DOOR HEAD & SILL'"
    assert head.parent == "1/A3.2"  # hangs under the view the door reaches, not the porch roof it passed


def test_a_title_names_an_element_by_its_kind_or_its_whole_name():
    wc = PhysicalAsset(type=T.ROOM, label="WC", bbox=(0, 0, 1, 1))
    assert title_names(wc, "WATER CLOSET ELEVATION") and title_names(wc, "WC ELEVATION")
    assert title_names(LIVING, "TRANSVERSE SECTION @ LIVING ROOM & MAIN BEDROOM")
    assert title_names(STAIR, "WINDER STAIRS - PLAN DETAIL")
    assert not title_names(FRONT_PORCH, "SHED ROOF & BRACKET @ BACK PORCH")
    assert not title_names(KITCHEN, "WATER CLOSET ELEVATION")
    assert not title_names(DOOR_A, "TYPICAL WINDOW HEAD")


def test_a_kind_named_view_reaches_only_the_elements_its_title_fits():
    steps = PhysicalAsset(id="porch-steps", type=T.STAIR, label="", bbox=(540, 613, 648, 658))  # off the front porch

    def titled(key, title, scale='SCALE: 3/4" =1\'-0"'):
        number, sheet = key.split("/")
        return Detail(sheet_number=sheet, number=number, title=title, scale=scale, kind="detail", bbox=(0, 0, 9, 9))

    views = {v.number + "/" + v.sheet_number: v for v in (
        titled("1/A3.2", "TRANSVERSE SECTION THROUGH CENTRAL HALL", 'SCALE: 1/4" =1\'-0"'),
        titled("3/A1.7", "WINDER STAIRS - PLAN DETAIL", 'SCALE: 1/2" =1\'-0"'),
        titled("1/A1.7", "KITCHEN PLAN", 'SCALE: 1/2" =1\'-0"'),
        titled("3/A4.2", "PORCH STAIR SECTION"), titled("5/A4.0", "STAIR SECTION DETAIL"),
        titled("1/A4.0", "TYPICAL STAIR NOSING"), titled("2/A4.0", "STAIR LANDING"),
    )}
    calls = {"1/A3.2": ["3/A1.7", "3/A4.2", "5/A4.0", "1/A4.0"]}
    start = [ViewHop("stair", "3/A1.7", 0, "containment", "'SEE 3/A1.7' is written in it", "ann-see"),
             ViewHop("stair", "1/A3.2", 0, "geometry", "section 1/A3.2 cuts through it", "ann-cut"),
             ViewHop("porch-steps", "1/A3.2", 0, "geometry", "section 1/A3.2 cuts through it", "ann-cut")]
    names = title_namer([[STAIR, steps, FRONT_PORCH, BACK_PORCH, LIVING]])  # the stair meets the back porch at a corner
    hops = follow_views(start, views, calls, names)
    assert {(h.asset_id, h.key) for h in hops} == {
        ("stair", "3/A1.7"), ("stair", "1/A3.2"), ("stair", "5/A4.0"), ("stair", "1/A4.0"),
        # the porch's stair section, not the winders the stair's own note names (unless typical)
        ("porch-steps", "1/A3.2"), ("porch-steps", "3/A4.2"), ("porch-steps", "5/A4.0"), ("porch-steps", "1/A4.0"),
    }


def test_a_typical_detail_no_reference_names_applies_wherever_its_title_fits():
    inner = PhysicalAsset(id="door-in", type=T.DOOR, label="C", bbox=(516, 300, 526, 336))  # living room's east wall

    def titled(key, title):
        number, sheet = key.split("/")
        return Detail(sheet_number=sheet, number=number, title=title, kind="detail", bbox=(0, 0, 9, 9))

    views = {v.number + "/" + v.sheet_number: v for v in (
        titled("1/A4.3", "WINDOW DETAIL @ HEAD & SILL"), titled("4/A4.3", "EXTERIOR DOOR DETAIL @ JAMB"),
        titled("3/A4.3", "EXTERIOR DOOR HEAD & SILL"),  # called out from a section: its callouts place it
        titled("1/A4.0", "TYPICAL EXTERIOR WALL"),  # names no element
    )}
    plan = PLAN + [inner]
    hops = typical_hops(views, {"3/A4.3"}, [plan], title_namer([plan]))
    assert {(h.asset_id, h.key) for h in hops} == {
        ("win-south", "1/A4.3"), ("win-north", "1/A4.3"), ("win-east", "1/A4.3"),
        ("door-a", "4/A4.3"), ("door-b", "4/A4.3"),  # in a face of the building: exterior
    }
    assert {h.method for h in hops} == {"scope"} and all(h.via is None for h in hops)
    assert next(h for h in hops if h.asset_id == "door-a").rationale == \
        "typical: 'EXTERIOR DOOR DETAIL @ JAMB' is drawn for every exterior door"


def test_an_exterior_titled_view_names_only_the_openings_in_a_face_of_the_building():
    inner = PhysicalAsset(id="door-in", type=T.DOOR, label="C", bbox=(516, 300, 526, 336))
    plan = PLAN + [inner]
    names = title_namer([plan])
    head = Detail(sheet_number="A4.3", number="3", title="EXTERIOR DOOR HEAD & SILL", bbox=(0, 0, 9, 9))
    partition = Detail(sheet_number="A4.0", number="2", title="INTERIOR DOOR @ PARTITION", bbox=(0, 0, 9, 9))
    assert names("door-a", head) and names("door-b", head) and not names("door-in", head)
    assert names("door-in", partition) and not names("door-a", partition)
