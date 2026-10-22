"""The offline label reader (PLANLINT_OFFLINE_SAMPLE): a deterministic stand-in for
the VLM that reads CAD text. Room tags (a name over a 3–4 digit number) become rooms
whose extent is ray-cast to the walls around the tag; bare door/window marks become
openings at the tag, for the vector opening classifier to seat in the wall gap."""

from __future__ import annotations

from planlint.ingest.vector_geometry import Primitive, TextLabel
from planlint.ingest.vlm import detect_from_labels
from planlint.models import AssetType

# A 300 x 200 room; its south wall has a door gap at x 160–214, leaving a short
# (60 pt) wall piece between the corner and the door.
WALLS = [
    Primitive(p0=(100.0, 100.0), p1=(400.0, 100.0)),
    Primitive(p0=(100.0, 300.0), p1=(160.0, 300.0)),
    Primitive(p0=(214.0, 300.0), p1=(400.0, 300.0)),
    Primitive(p0=(100.0, 100.0), p1=(100.0, 300.0)),
    Primitive(p0=(400.0, 100.0), p1=(400.0, 300.0)),
]


def lbl(text, x, y, w=30.0, h=9.0):
    return TextLabel(text=text, bbox=(x, y, x + w, y + h))


def test_room_tag_becomes_a_room_bounded_by_its_walls():
    page = detect_from_labels([lbl("OFFICE", 240, 190), lbl("101", 248, 201, w=14)], WALLS)
    (room,) = page.entities
    assert (room.entity_type, room.name, room.box) == (AssetType.ROOM, "OFFICE", (100.0, 100.0, 400.0, 300.0))


def test_short_wall_piece_beside_a_door_still_bounds_the_room():
    # the downward ray at x≈130 lands on the 60 pt piece [100, 160] of the south wall
    page = detect_from_labels([lbl("OFFICE", 115, 190), lbl("101", 123, 201, w=14)], WALLS)
    assert [e.box for e in page.entities] == [(100.0, 100.0, 400.0, 300.0)]


def test_a_door_leaf_does_not_stop_a_ray():
    leaf = Primitive(p0=(150.0, 180.0), p1=(150.0, 234.0))  # 54 pt, free-standing
    page = detect_from_labels([lbl("OFFICE", 240, 190), lbl("101", 248, 201, w=14)], WALLS + [leaf])
    assert [e.box for e in page.entities] == [(100.0, 100.0, 400.0, 300.0)]


def test_corridor_tag_becomes_a_corridor():
    page = detect_from_labels([lbl("CORRIDOR", 240, 190, w=40), lbl("102", 252, 201, w=14)], WALLS)
    assert [(e.entity_type, e.name) for e in page.entities] == [(AssetType.CORRIDOR, "CORRIDOR")]


def test_room_tag_whose_ray_escapes_through_a_gap_is_dropped():
    # centred over the door gap: the downward ray leaves the room unbounded
    page = detect_from_labels([lbl("OFFICE", 172, 190), lbl("101", 180, 201, w=14)], WALLS)
    assert page.entities == []


def test_a_name_without_a_number_is_not_a_room():
    # the door-audit sample labels 'OFFICE A' and 'CORRIDOR' with no number
    assert detect_from_labels([lbl("OFFICE A", 240, 190)], WALLS).entities == []


def test_bare_marks_become_openings_at_the_tag():
    page = detect_from_labels([lbl("D3", 180, 290, w=10), lbl("W1", 300, 90, w=10)], WALLS)
    assert {(e.entity_type, e.name, e.mark) for e in page.entities} == {
        (AssetType.DOOR, "D3", "D3"), (AssetType.WINDOW, "W1", "W1"),
    }
    door = next(e for e in page.entities if e.name == "D3")
    assert door.box == (165.0, 274.5, 205.0, 314.5)  # a door-sized box around the tag


def test_the_scale_is_the_printed_statement_not_a_note_about_scaling():
    page = detect_from_labels(
        [lbl("SCALE: 1/4\" = 1'-0\"", 20, 20, w=80), lbl("DO NOT SCALE DRAWINGS", 20, 700, w=90)], WALLS
    )
    assert page.scale_text == "SCALE: 1/4\" = 1'-0\""
