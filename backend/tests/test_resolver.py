"""Transitive resolver: the detail graph is resolved once per document — unique
(sheet, number) nodes — then each asset's reachable details, fills and evidence are
derived from it. detect_details / read_region are stubbed (VLM); nested-callout
discovery and the deterministic region harvest run for real on synthetic PDFs."""

from __future__ import annotations

import pymupdf

from planlint.ingest import resolver
from planlint.ingest.details import VlmDetail
from planlint.ingest.resolver import resolve_reference_chain
from planlint.link.applies import draws_part_of
from planlint.models import AssetType, Detail, Parameter, PhysicalAsset


def _whole_page(*numbers: str):
    async def fake_detect_details(png, model):
        return [VlmDetail(number=n, title="", box=(0, 0, 612, 792)) for n in numbers]

    return fake_detect_details


async def test_resolver_follows_nested_chain(monkeypatch):
    doc = pymupdf.open()
    a32 = doc.new_page(width=612, height=792)  # index 0 = A3.2 (section)
    a32.insert_text((150, 300), "SECTION: 6/A4.1", fontsize=8)  # nested callout
    a41 = doc.new_page(width=612, height=792)  # index 1 = A4.1 (detail)
    a41.insert_text((150, 300), 'TREAD 7 1/2"', fontsize=8)

    async def fake_read_region(page, region, want, model):
        return {Parameter.TREAD_DEPTH: 7.5} if "TREAD" in page.get_text().upper() else {}

    monkeypatch.setattr(resolver, "detect_details", _whole_page("1", "6"))
    monkeypatch.setattr(resolver, "read_region", fake_read_region)

    stair = PhysicalAsset(type=AssetType.STAIR, label="S1", bbox=(0, 0, 10, 10))
    result = await resolve_reference_chain(
        doc, "model", {"A3.2": 0, "A4.1": 1}, {"A3.2": "SECTION", "A4.1": "DETAILS"},
        seeds=[(stair, "A3.2", "1", "section")],
        harvest_params={AssetType.STAIR: {Parameter.RISER_HEIGHT, Parameter.TREAD_DEPTH}},
    )
    doc.close()

    assert sorted((d.sheet_number, d.number) for d in result.details) == [
        ("A3.2", "1"), ("A4.1", "6"),
    ]
    assert sorted((lk.asset_id, lk.sheet_number, lk.number, lk.depth) for lk in result.links) == [
        (stair.id, "A3.2", "1", 0), (stair.id, "A4.1", "6", 1),
    ]
    # the tread two hops down reached the stair
    assert result.fills[stair.id] == {Parameter.TREAD_DEPTH: 7.5}
    a41_detail = next(d for d in result.details if d.sheet_number == "A4.1")
    assert (a41_detail.parent_sheet, a41_detail.parent_number) == ("A3.2", "1")
    assert [(e.parameter, e.value, e.source, e.detail_id) for e in result.evidence[stair.id]] == [
        (Parameter.TREAD_DEPTH, 7.5, "detail-vlm", a41_detail.id),
    ]


async def test_resolver_dedups_and_caps(monkeypatch):
    doc = pymupdf.open()
    # A self-referential loop: A1.7 detail 1's region points back to 1/A1.7.
    p = doc.new_page(width=612, height=792)
    p.insert_text((150, 300), "SEE 1/A1.7", fontsize=8)

    async def fake_read_region(page, region, want, model):
        return {}

    monkeypatch.setattr(resolver, "detect_details", _whole_page("1"))
    monkeypatch.setattr(resolver, "read_region", fake_read_region)

    stair = PhysicalAsset(type=AssetType.STAIR, label="S1", bbox=(0, 0, 10, 10))
    result = await resolve_reference_chain(
        doc, "model", {"A1.7": 0}, {"A1.7": "DETAIL"},
        seeds=[(stair, "A1.7", "1", "detail")],
        harvest_params={AssetType.STAIR: {Parameter.TREAD_DEPTH}},
    )
    doc.close()
    # the loop is visited once, not infinitely
    assert len(result.details) == 1
    assert [(lk.number, lk.depth) for lk in result.links] == [("1", 0)]


async def test_shared_detail_reaches_every_asset_past_the_old_cap(monkeypatch):
    # 13 doors all pointing at the same jamb detail: the old per-asset cap (12
    # visits) starved the 13th. One detail node; one region read; every door filled.
    doc = pymupdf.open()
    doc.new_page(width=612, height=792)  # A8.1
    reads: list[set] = []

    async def fake_read_region(page, region, want, model):
        reads.append(set(want))
        return {Parameter.CLEAR_WIDTH: 34.0}

    monkeypatch.setattr(resolver, "detect_details", _whole_page("2"))
    monkeypatch.setattr(resolver, "read_region", fake_read_region)

    doors = [PhysicalAsset(type=AssetType.DOOR, label=f"D{i}", bbox=(0, 0, 10, 10)) for i in range(13)]
    result = await resolve_reference_chain(
        doc, "model", {"A8.1": 0}, {"A8.1": "DETAILS"},
        seeds=[(d, "A8.1", "2", "detail") for d in doors],
        harvest_params={AssetType.DOOR: {Parameter.CLEAR_WIDTH}},
    )
    doc.close()
    assert len(result.details) == 1
    assert len(result.links) == 13
    assert all(result.fills[d.id] == {Parameter.CLEAR_WIDTH: 34.0} for d in doors)
    assert reads == [{Parameter.CLEAR_WIDTH}]


async def test_deterministic_harvest_runs_before_vlm_reader(monkeypatch):
    # The detail prints a 30" dimension on a line whose length validates it at the
    # sheet's scale: geometry grounds it, so the VLM is asked only for what geometry
    # could not ground — and its contrary 99" for clear width is never consulted.
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)  # A8.1
    page.insert_text((60, 60), 'SCALE: 1/4" = 1\'-0"', fontsize=9)  # 1 real in = 1.5 pt
    page.draw_line((120, 300), (120 + 30 * 1.5, 300))
    page.insert_text((125, 294), '30"', fontsize=8)
    asked: list[set] = []

    async def fake_detect_details(png, model):
        return [VlmDetail(number="2", title="DOOR JAMB", box=(100, 250, 300, 400))]

    async def fake_read_region(page, region, want, model):
        asked.append(set(want))
        return {Parameter.CLEAR_WIDTH: 99.0, Parameter.OPENING_HEIGHT: 80.0}

    monkeypatch.setattr(resolver, "detect_details", fake_detect_details)
    monkeypatch.setattr(resolver, "read_region", fake_read_region)

    door = PhysicalAsset(type=AssetType.DOOR, label="D1", bbox=(0, 0, 10, 10))
    result = await resolve_reference_chain(
        doc, "model", {"A8.1": 0}, {"A8.1": "DETAILS"},
        seeds=[(door, "A8.1", "2", "detail")],
        harvest_params={AssetType.DOOR: {Parameter.CLEAR_WIDTH, Parameter.OPENING_HEIGHT}},
    )
    doc.close()
    assert result.fills[door.id] == {Parameter.CLEAR_WIDTH: 30.0, Parameter.OPENING_HEIGHT: 80.0}
    assert asked == [{Parameter.OPENING_HEIGHT}]
    assert sorted((e.parameter.value, e.value, e.source) for e in result.evidence[door.id]) == [
        ("clear_width", 30.0, "detail-grid"),
        ("opening_height", 80.0, "detail-vlm"),
    ]


async def test_existing_measurement_is_not_overwritten_by_a_fill(monkeypatch):
    doc = pymupdf.open()
    doc.new_page(width=612, height=792)

    async def fake_read_region(page, region, want, model):
        return {Parameter.CLEAR_WIDTH: 34.0}

    monkeypatch.setattr(resolver, "detect_details", _whole_page("2"))
    monkeypatch.setattr(resolver, "read_region", fake_read_region)

    door = PhysicalAsset(
        type=AssetType.DOOR, label="D1", bbox=(0, 0, 10, 10),
        measurements={Parameter.CLEAR_WIDTH: 36.0},
    )
    result = await resolve_reference_chain(
        doc, "model", {"A8.1": 0}, {"A8.1": "DETAILS"},
        seeds=[(door, "A8.1", "2", "detail")],
        harvest_params={AssetType.DOOR: {Parameter.CLEAR_WIDTH}},
    )
    doc.close()
    assert result.fills.get(door.id, {}) == {}
    # the detail's reading is still kept as (rival) evidence for the cross-check
    assert [(e.value, e.source) for e in result.evidence[door.id]] == [(34.0, "detail-vlm")]


async def test_a_known_view_chain_reaches_finer_parts_never_back_up(monkeypatch):
    doc = pymupdf.open()
    a17 = doc.new_page(width=1224, height=792)  # index 0 = A1.7: stair plan (left), stair section (right)
    a17.insert_text((100, 300), "SECTION: 1/A3.1", fontsize=8)  # the whole-building section
    a17.insert_text((100, 340), "DETAIL: 5/A1.7", fontsize=8)  # the stair's own section, finer
    a31 = doc.new_page(width=1224, height=792)  # index 1 = A3.1
    a31.insert_text((100, 300), 'RISER 7 3/4"', fontsize=8)

    async def no_vision(*args, **kwargs):
        raise AssertionError("known views need no vision call")

    monkeypatch.setattr(resolver, "detect_details", no_vision)
    monkeypatch.setattr(resolver, "read_region", no_vision)
    plan = Detail(sheet_number="A1.7", number="3", kind="plan", scale='SCALE: 1/2" =1\'-0"', bbox=(0, 0, 600, 792))
    section = Detail(sheet_number="A1.7", number="5", kind="section", scale='SCALE: 1-1/2" =1\'-0"',
                     bbox=(610, 0, 1224, 792))
    building = Detail(sheet_number="A3.1", number="1", kind="section", scale='SCALE: 1/4" =1\'-0"',
                      bbox=(0, 0, 1224, 792))
    known = {(d.sheet_number, d.number): d for d in (plan, section, building)}
    per_sheet = {"A1.7": 2, "A3.1": 1}
    door = PhysicalAsset(type=AssetType.DOOR, label="D1", bbox=(0, 0, 10, 10))  # nothing it harvests here
    result = await resolve_reference_chain(
        doc, "model", {"A1.7": 0, "A3.1": 1}, {"A1.7": "DETAILS", "A3.1": "SECTIONS"},
        seeds=[(door, "A1.7", "3", "plan")], harvest_params={}, known=known,
        follows=lambda parent, child: draws_part_of(parent, child, per_sheet),
    )
    doc.close()
    assert sorted((lk.sheet_number, lk.number, lk.depth, lk.rationale, lk.parent) for lk in result.links) == [
        ("A1.7", "3", 0, "a reference beside it names 3/A1.7", None),
        ("A1.7", "5", 1, "3/A1.7 calls out 5/A1.7", "3/A1.7"),
    ]
