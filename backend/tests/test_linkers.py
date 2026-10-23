"""Deterministic linkers: each link needs the geometric or textual evidence an
engineer would accept — containment, a drawn leader, a tag within reach of an element
of ITS kind, an exact key, a sheet that exists, a type a note names. Annotations and
assets are built directly so each test exercises one linker's rule."""

from __future__ import annotations

import random
import time

from planlint.ingest.vector_geometry import Primitive
from planlint.link.definitions import DefinitionIndex
from planlint.link.linkers import (
    dedupe_links,
    link_details,
    link_general_notes,
    link_identity,
    link_leaders,
    link_mentions,
    link_references,
    link_tags,
    link_topology,
)
from planlint.models import Annotation, AnnotationRole as R, AssetType as T, Definition, Link
from planlint.models import LinkKind as K, LinkMethod as M, PhysicalAsset


def ann(text, box, role, key=None, sheet="sheet-1"):
    return Annotation(sheet_id=sheet, page_number=0, text=text, bbox=box, role=role, key=key)


def asset(kind, label, box):
    return PhysicalAsset(type=kind, label=label, bbox=box)


def edges(links):
    return {(lk.source_id, lk.target_id, lk.kind) for lk in links}


def test_identity_links_room_name_and_number_by_containment():
    room = asset(T.ROOM, "OFFICE", (100, 100, 300, 250))
    name = ann("OFFICE", (180, 170, 210, 180), R.ROOM_NAME)
    number = ann("101", (185, 182, 197, 191), R.ROOM_NUMBER, key="101")
    far = ann("OFFICE", (400, 400, 430, 410), R.ROOM_NAME)
    links = link_identity([name, number, far], [room])
    assert {(lk.source_id, lk.target_id, lk.kind, lk.method) for lk in links} == {
        (name.id, room.id, K.ANNOTATES, M.CONTAINMENT),
        (number.id, room.id, K.ANNOTATES, M.CONTAINMENT),
    }


def test_identity_links_an_assets_own_label_beside_it():
    door = asset(T.DOOR, 'D1 36"', (306, 234, 360, 236))
    label = ann('D1 36"', (310, 226, 330, 234), R.OPENING_TAG, key="D1")
    (link,) = link_identity([label], [door])
    assert (link.source_id, link.target_id, link.kind) == (label.id, door.id, K.ANNOTATES)


def test_a_label_names_its_own_room_not_a_same_named_neighbour():
    # Two BEDROOMs share a wall; each label sits inside its own room, within reach of both.
    west = asset(T.ROOM, "BEDROOM", (100, 100, 200, 200))
    east = asset(T.ROOM, "BEDROOM", (200, 100, 300, 200))
    west_label = ann("BEDROOM", (170, 145, 195, 155), R.ROOM_NAME)
    east_label = ann("BEDROOM", (205, 145, 230, 155), R.ROOM_NAME)
    links = link_identity([west_label, east_label], [west, east])
    assert {(lk.source_id, lk.target_id) for lk in links} == {
        (west_label.id, west.id), (east_label.id, east.id),
    }


def test_a_label_beside_two_same_labelled_openings_names_the_nearer():
    near = asset(T.DOOR, "D1", (100, 100, 136, 104))
    far = asset(T.DOOR, "D1", (150, 100, 186, 104))
    label = ann("D1", (110, 108, 122, 116), R.OPENING_TAG, key="D1")
    links = link_identity([label], [near, far])
    assert [(lk.target_id, lk.method) for lk in links] == [(near.id, M.PROXIMITY)]


def _said(text, role, sheet, callouts, refs=(), key=None, box=(10, 10, 60, 20)):
    return Annotation(sheet_id=sheet, page_number=0, text=text, bbox=box, role=role, key=key,
                      callouts=list(callouts), refs=list(refs))


def test_a_reference_lands_on_the_view_it_names():
    sheets = {"A4.0": "sheet-40", "A3.1": "sheet-31", "A4.1": "sheet-41", "A1.2": "sheet-12"}
    views = {"3/A4.0": "detail-3a40", "1/A3.1": "detail-1a31", "4/A4.1": "detail-4a41"}
    note = _said("THICK WALL: SEE 3/A4.0", R.NOTE, "sheet-12", ["3/A4.0"], refs=["A4.0"])
    bubble = _said("1/A3.1", R.CALLOUT, "sheet-12", ["1/A3.1"], key="1/A3.1")
    same_sheet = _said("4/A4.1", R.CALLOUT, "sheet-41", ["4/A4.1"], key="4/A4.1")  # its own sheet's view
    unknown_view = _said("SEE 9/A4.0", R.NOTE, "sheet-12", ["9/A4.0"], refs=["A4.0"])
    links = link_references([note, bubble, same_sheet, unknown_view], [], sheets, views)
    assert edges(links) == {
        (note.id, "detail-3a40", K.REFERS_TO),  # the view, not also its sheet
        (bubble.id, "detail-1a31", K.REFERS_TO),
        (same_sheet.id, "detail-4a41", K.REFERS_TO),
        (unknown_view.id, "sheet-40", K.REFERS_TO),  # no such view: the sheet it named
    }


def test_opening_tag_links_nearest_matching_opening_and_its_row():
    door = asset(T.DOOR, "", (300, 200, 310, 236))
    window = asset(T.WINDOW, "", (312, 200, 322, 236))  # nearer to the tag, wrong kind
    tag = ann("D3", (314, 240, 326, 249), R.OPENING_TAG, key="D3")
    row = Definition(kind="door", key="D3", sheet_id="sheet-s")
    links = link_tags([tag], [door, window], DefinitionIndex([row]), {})
    assert edges(links) == {
        (tag.id, row.id, K.KEYED_TO),
        (tag.id, door.id, K.ANNOTATES),
        (door.id, row.id, K.DEFINED_BY),
    }


def test_far_tag_keys_its_row_but_annotates_nothing():
    door = asset(T.DOOR, "", (300, 200, 310, 236))
    tag = ann("D3", (500, 500, 512, 509), R.OPENING_TAG, key="D3")
    row = Definition(kind="door", key="D3", sheet_id="sheet-s")
    assert edges(link_tags([tag], [door], DefinitionIndex([row]), {})) == {(tag.id, row.id, K.KEYED_TO)}


def test_room_number_defines_room_by_finish_row():
    room = asset(T.ROOM, "TOILET", (100, 100, 300, 250))
    number = ann("104", (185, 182, 197, 191), R.ROOM_NUMBER, key="104")
    row = Definition(kind="room", key="104", sheet_id="sheet-s")
    assert edges(link_tags([number], [room], DefinitionIndex([row]), {})) == {
        (number.id, row.id, K.KEYED_TO),
        (number.id, room.id, K.ANNOTATES),
        (room.id, row.id, K.DEFINED_BY),
    }


def test_spec_tag_keys_its_spec():
    room = asset(T.ROOM, "TOILET", (100, 100, 300, 250))
    tag = ann("X-40", (150, 150, 170, 159), R.SPEC_TAG, key="X40")
    links = link_tags([tag], [room], DefinitionIndex(), {"X40": "spec-1"})
    assert edges(links) == {(tag.id, "spec-1", K.KEYED_TO), (tag.id, room.id, K.ANNOTATES)}
    assert next(lk for lk in links if lk.kind is K.KEYED_TO).target_label == "Definition"


def test_keynote_prefers_same_sheet_legend_and_applies_to_nearest_asset():
    stair = asset(T.STAIR, "", (100, 100, 160, 200))
    tag = ann("3", (165, 150, 171, 159), R.KEYNOTE_TAG, key="3", sheet="sheet-1")
    elsewhere = Definition(kind="keynote", key="3", sheet_id="sheet-0")
    here = Definition(kind="keynote", key="3", sheet_id="sheet-1")
    links = link_tags([tag], [stair], DefinitionIndex([elsewhere, here]), {})
    assert edges(links) == {
        (tag.id, here.id, K.KEYED_TO),
        (tag.id, stair.id, K.ANNOTATES),
        (here.id, stair.id, K.APPLIES_TO),
    }


def test_leader_line_links_note_to_far_element():
    door = asset(T.DOOR, "", (300, 200, 310, 236))
    note = ann("TEMPERED GLAZING IN DOOR", (500, 500, 600, 510), R.NOTE)
    leader = [
        Primitive(p0=(498.0, 505.0), p1=(400.0, 400.0)),  # starts at the note…
        Primitive(p0=(400.0, 400.0), p1=(305.0, 230.0)),  # …bends, ends in the door
    ]
    links = link_leaders([note], leader, [door])
    assert [(lk.source_id, lk.target_id, lk.kind, lk.method) for lk in links] == [
        (note.id, door.id, K.ANNOTATES, M.LEADER)
    ]


def test_dimension_text_is_never_leader_linked():
    door = asset(T.DOOR, "", (300, 200, 310, 236))
    dim = ann('30"', (500, 500, 512, 509), R.DIMENSION)
    line = [Primitive(p0=(505.0, 505.0), p1=(305.0, 230.0))]
    assert link_leaders([dim], line, [door]) == []


def test_callout_refers_to_registry_sheet_and_annotates_nearby_asset():
    stair = asset(T.STAIR, "", (100, 100, 160, 200))
    callout = ann("1/A8.1", (165, 120, 190, 129), R.CALLOUT, key="1/A8.1")
    links = link_references([callout], [stair], {"A8.1": "sheet-8", "A1.1": "sheet-1"})
    assert edges(links) == {(callout.id, "sheet-8", K.REFERS_TO), (callout.id, stair.id, K.ANNOTATES)}
    assert next(lk for lk in links if lk.kind is K.REFERS_TO).target_label == "Sheet"


def test_unregistered_callout_target_links_nothing():
    stair = asset(T.STAIR, "", (100, 100, 160, 200))
    callout = ann("1/A9.9", (165, 120, 190, 129), R.CALLOUT, key="1/A9.9")
    assert link_references([callout], [stair], {"A8.1": "sheet-8"}) == []


def test_note_mentioning_another_sheet_refers_to_it_but_not_its_own():
    note = Annotation(sheet_id="sheet-1", page_number=0, text="SEE A5.1 AND A1.1",
                      bbox=(0, 0, 50, 9), role=R.NOTE, refs=["A5.1", "A1.1"])
    links = link_references([note], [], {"A5.1": "sheet-5", "A1.1": "sheet-1"})
    assert edges(links) == {(note.id, "sheet-5", K.REFERS_TO)}


def test_mention_requires_exact_token():
    d1 = asset(T.DOOR, "D1", (0, 0, 10, 10))
    d10 = asset(T.DOOR, "D10", (20, 0, 30, 10))
    office = asset(T.ROOM, "OFFICE 2", (100, 100, 200, 200))
    note = ann("HARDWARE AT D1 BY OWNER; MATCH OFFICE 2.", (300, 300, 400, 309), R.NOTE)
    links = link_mentions([note], [d1, d10, office], DefinitionIndex())
    assert edges(links) == {(note.id, d1.id, K.MENTIONS), (note.id, office.id, K.MENTIONS)}


def test_general_note_scope_applies_to_all_doors():
    gn = Definition(kind="general_note", key="1", applies_to=[T.DOOR, T.FIRE_EXIT])
    door_a, door_b = asset(T.DOOR, "D1", (0, 0, 1, 1)), asset(T.DOOR, "D2", (2, 0, 3, 1))
    exit_door, window = asset(T.FIRE_EXIT, "", (4, 0, 5, 1)), asset(T.WINDOW, "", (6, 0, 7, 1))
    links = link_general_notes([gn], [door_a, door_b, exit_door, window])
    assert edges(links) == {
        (gn.id, door_a.id, K.APPLIES_TO), (gn.id, door_b.id, K.APPLIES_TO),
        (gn.id, exit_door.id, K.APPLIES_TO),
    }


def test_topology_door_connects_two_rooms_and_stair_within_corridor():
    room_a = asset(T.ROOM, "OFFICE", (0, 0, 100, 100))
    room_b = asset(T.ROOM, "CONFERENCE", (110, 0, 200, 100))  # a 10 pt wall between
    corridor = asset(T.CORRIDOR, "CORRIDOR", (0, 110, 200, 200))
    door = asset(T.DOOR, "D2", (100, 40, 110, 70))  # in the wall between A and B
    stair = asset(T.STAIR, "", (50, 130, 90, 180))
    window = asset(T.WINDOW, "W1", (200, 40, 210, 60))  # exterior wall of B
    links = link_topology([room_a, room_b, corridor, door, stair, window])
    assert edges(links) == {
        (door.id, room_a.id, K.CONNECTS), (door.id, room_b.id, K.CONNECTS),
        (window.id, room_b.id, K.CONNECTS),
        (stair.id, corridor.id, K.WITHIN),
    }


def test_callout_links_to_its_resolved_detail():
    callout = ann("1/A8.1", (165, 120, 190, 129), R.CALLOUT, key="1/A8.1")
    other = ann("2/A8.1", (165, 140, 190, 149), R.CALLOUT, key="2/A8.1")
    links = link_details([callout, other], {"1/A8.1": "detail-1"})
    assert [(lk.source_id, lk.target_id, lk.target_label) for lk in links] == [
        (callout.id, "detail-1", "Detail")
    ]


def test_dedupe_keeps_strongest():
    weak = Link(source_id="a", source_label="Annotation", target_id="b", target_label="PhysicalAsset",
                kind=K.ANNOTATES, method=M.PROXIMITY, confidence=0.8)
    strong = weak.model_copy(update={"method": M.LEADER, "confidence": 0.9})
    other = weak.model_copy(update={"kind": K.MENTIONS, "confidence": 0.7})
    assert dedupe_links([weak, strong, other]) == [strong, other]


def test_linkers_handle_dense_sheet():
    rng = random.Random(3)
    assets = [asset(T.DOOR if i % 3 else T.ROOM, f"D{i}", (x := rng.uniform(0, 3000), y := rng.uniform(0, 2000), x + 30, y + 30)) for i in range(300)]
    roles = [R.NOTE, R.OPENING_TAG, R.DIMENSION, R.OTHER, R.CALLOUT, R.KEYNOTE_TAG]
    anns = [
        ann(f"D{i % 300}", (x := rng.uniform(0, 3000), y := rng.uniform(0, 2000), x + 20, y + 8),
            roles[i % len(roles)], key=f"D{i % 300}")
        for i in range(3000)
    ]
    segments = [
        Primitive(p0=(x := rng.uniform(0, 3000), y := rng.uniform(0, 2000)), p1=(x + rng.uniform(-80, 80), y + rng.uniform(-80, 80)))
        for _ in range(5000)
    ]
    index = DefinitionIndex([Definition(kind="door", key=f"D{i}") for i in range(300)])
    start = time.perf_counter()
    link_identity(anns, assets)
    link_tags(anns, assets, index, {})
    link_leaders(anns, segments, assets)
    link_references(anns, assets, {"A8.1": "sheet-8"})
    link_mentions(anns, assets, index)
    link_topology(assets)
    assert time.perf_counter() - start < 10.0
