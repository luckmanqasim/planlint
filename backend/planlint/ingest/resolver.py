"""Transitive reference resolver: follow callout chains across the set and harvest
each detail they reach.

An asset's plan callout (`1/A3.2`) points at a detail whose region itself references
further details ("PLAN 3/A1.7, ELEVATION 6/A4.1, SECTION 5/A4.0"), where the actual
dimension may live. That chain is a property of the drawing set, not of any one asset,
so it is resolved ONCE per document: a bounded BFS over unique (sheet, number) detail
nodes from every seed — each localized by the VLM, then scanned (deterministically)
for the nested callouts its region prints. Each asset then walks that graph in memory
to find the details it reaches and at what depth. Capping unique nodes, not
per-asset visits, means thirty doors sharing one jamb detail all reach it.

Harvest is layered by grounding strength: the deterministic region harvest (the
dimension grid inside the detail — value ≈ line length × scale) first, and the VLM
spatial reader (its cited text verified inside the region) only for what geometry
could not ground. Every harvested value becomes evidence; a value *fills* an asset
only where it has no measurement yet. Reads are cached per (detail, asset type), so a
shared detail is read once. Real-mode only.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

import pymupdf

from planlint.ingest import vector_geometry as geometry
from planlint.ingest.details import detect_details, region_notes
from planlint.ingest.harvest import harvest_measurements
from planlint.ingest.references import detect_text_references
from planlint.ingest.region_reader import read_region
from planlint.ingest.vlm import RENDER_ZOOM
from planlint.models import (
    AssetType,
    Detail,
    DetailLink,
    MeasurementEvidence,
    Parameter,
    PhysicalAsset,
)

MAX_DETAILS = 24  # unique detail nodes resolved per document (VLM cost guard)
MAX_DEPTH = 4     # hops from a plan callout

# Evidence confidence by how the value was grounded inside the detail.
_CONFIDENCE = {"detail-grid": 0.9, "detail-vlm": 0.85}

_Key = tuple[str, str]  # (sheet_number, detail number)


@dataclass
class ChainResult:
    """What the chain contributes: the unique detail nodes, each asset's hops to
    them, the measurements to fill (only where the asset has none), and every
    harvested value as evidence."""

    details: list[Detail] = field(default_factory=list)
    links: list[DetailLink] = field(default_factory=list)
    fills: dict[str, dict[Parameter, float]] = field(default_factory=dict)
    evidence: dict[str, list[MeasurementEvidence]] = field(default_factory=dict)


def _name(key: _Key) -> str:
    return f"{key[1]}/{key[0]}"


def _sheet_snapshot(page) -> tuple[list, bytes]:
    """The sync share of reading one sheet — its text labels and a render — bundled
    into one thread hop."""
    _primitives, labels = geometry.extract_primitives(page)
    png = page.get_pixmap(matrix=pymupdf.Matrix(RENDER_ZOOM, RENDER_ZOOM)).tobytes("png")
    return labels, png


async def resolve_reference_chain(
    doc,
    model,
    page_of_number: dict[str, int],
    registry: dict[str, str],
    seeds: list[tuple[PhysicalAsset, str, str, str]],  # (asset, sheet, detail_num, kind)
    harvest_params: dict[AssetType, set[Parameter]],
    *,
    known: dict[_Key, Detail] | None = None,
    follows: Callable[[Detail, Detail], bool] | None = None,
    max_details: int = MAX_DETAILS,
    max_depth: int = MAX_DEPTH,
) -> ChainResult:
    """Resolve the document's detail graph from `seeds`, then derive each seeded
    asset's reach, fills and evidence. Views already found from their title bars
    (`known`, by (sheet, number)) are used as they are; only the rest are located by
    vision. A callout from one known view to another is followed only where `follows`
    says the second draws part of the first (`link.applies.draws_part_of`), so a chain
    never climbs back to the whole-building drawings every element shares. Nothing is
    guessed — a value must survive the region harvest's geometry check or
    `read_region`'s in-region text check."""
    known = known or {}
    result = ChainResult()
    sheet_cache: dict[str, tuple[list, list]] = {}  # sheet → (vlm details, labels)

    async def sheet_context(sheet_number: str) -> tuple[list, list]:
        if sheet_number not in sheet_cache:
            page = doc[page_of_number[sheet_number]]
            labels, png = await asyncio.to_thread(_sheet_snapshot, page)
            try:
                vdetails = await detect_details(png, model)
            except Exception:  # a sheet the VLM can't read contributes nothing
                vdetails = []
            sheet_cache[sheet_number] = (vdetails, labels)
        return sheet_cache[sheet_number]

    # 1. The detail graph, once per document.
    nodes: dict[_Key, Detail] = {}
    children: dict[_Key, list[_Key]] = {}
    dead: set[_Key] = set()  # not on a known sheet, or not localized there
    queue: deque[tuple[_Key, str, int, _Key | None]] = deque()
    for _asset, sheet, number, kind in seeds:
        queue.append(((sheet, number.strip()), kind, 0, None))
    while queue and len(nodes) < max_details:
        key, kind, depth, parent = queue.popleft()
        if key in nodes or key in dead:
            continue
        sheet, number = key
        if sheet not in page_of_number:
            dead.add(key)
            continue
        if key in known:  # its title bar already placed it — no vision call
            nodes[key] = known[key]
            region = nodes[key].bbox
        else:
            vdetails, labels = await sheet_context(sheet)
            located = next((c for c in vdetails if c.number.strip() == number), None)
            if located is None:
                dead.add(key)
                continue
            region = tuple(located.box)
            nodes[key] = Detail(
                sheet_number=sheet,
                number=number,
                title=located.title,
                bbox=region,
                kind=kind,
                notes=region_notes(labels, region),
                parent_sheet=parent[0] if parent else None,
                parent_number=parent[1] if parent else None,
            )
        nested = await asyncio.to_thread(
            detect_text_references, doc[page_of_number[sheet]], registry, region
        )
        kids = children.setdefault(key, [])
        for ref in nested:
            child = (ref.target_sheet_number, ref.detail_num.strip())
            if child == key or child in kids:
                continue
            if follows is not None and child in known and not follows(nodes[key], known[child]):
                continue
            kids.append(child)
            if depth + 1 <= max_depth:
                queue.append((child, ref.kind, depth + 1, key))
    result.details = list(nodes.values())

    # 2. Each asset's reach into that graph, and what it harvests there.
    reads: dict[tuple[_Key, AssetType], list[tuple[Parameter, float, str]]] = {}

    async def harvest(key: _Key, asset_type: AssetType, want: set[Parameter]):
        cache_key = (key, asset_type)
        if cache_key not in reads:
            page = doc[page_of_number[key[0]]]
            region = nodes[key].bbox
            readings: list[tuple[Parameter, float, str]] = []
            try:
                grid = await asyncio.to_thread(harvest_measurements, page, want, region)
            except Exception:
                grid = {}
            readings += [(p, v, "detail-grid") for p, v in grid.items()]
            missing = want - set(grid)
            if missing:
                try:
                    cited = await read_region(page, region, missing, model)
                except Exception:  # no grounded reading → the asset stays as it is
                    cited = {}
                readings += [(p, v, "detail-vlm") for p, v in cited.items() if p in missing]
            reads[cache_key] = readings
        return reads[cache_key]

    starts: dict[str, tuple[PhysicalAsset, list[tuple[_Key, str]]]] = {}
    for asset, sheet, number, kind in seeds:
        starts.setdefault(asset.id, (asset, []))[1].append(((sheet, number.strip()), kind))

    for asset_id, (asset, origins) in starts.items():
        reach: dict[_Key, tuple[int, str, _Key | None]] = {}  # BFS order = shallowest first
        walk = deque((key, 0, kind, None) for key, kind in origins)
        while walk:
            key, depth, kind, came_from = walk.popleft()
            if key not in nodes or key in reach or depth > max_depth:
                continue
            reach[key] = (depth, kind, came_from)
            for child in children.get(key, ()):
                if child in nodes:
                    walk.append((child, depth + 1, nodes[child].kind, key))

        want = harvest_params.get(asset.type, set())
        fills: dict[Parameter, float] = {}
        evidence: list[MeasurementEvidence] = []
        for key, (depth, kind, came_from) in reach.items():
            detail = nodes[key]
            result.links.append(
                DetailLink(
                    asset_id=asset_id, sheet_number=key[0], number=key[1], depth=depth, kind=kind,
                    rationale=f"{_name(came_from)} calls out {_name(key)}" if came_from
                    else f"a reference beside it names {_name(key)}",
                    parent=_name(came_from) if came_from else None,
                )
            )
            if not want:
                continue
            for param, value, source in await harvest(key, asset.type, want):
                evidence.append(
                    MeasurementEvidence(
                        parameter=param, value=value, source=source,
                        confidence=_CONFIDENCE[source], detail_id=detail.id,
                    )
                )
                detail.measurements.setdefault(param, value)
                if param not in asset.measurements and param not in fills:
                    fills[param] = value
        if fills:
            result.fills[asset_id] = fills
        if evidence:
            result.evidence[asset_id] = evidence
    return result
