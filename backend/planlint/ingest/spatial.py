"""Spatial ingestion: floor plan PDF → Sheet + PhysicalAsset nodes, and the
document's link graph.

Hybrid strategy per page:
- vector PDFs: deterministic geometry from PyMuPDF; the VLM only classifies,
  its boxes are snapped to the underlying vector primitives.
- raster PDFs: pure VLM detection, flagged `vlm-only` with lower confidence.

Every page — plan, schedule, elevation, detail, cover — also gets its text layer:
each printed line classified (`link/roles.py`) and linked to what it is about
(`link/graph.py`). Each measurement keeps the evidence behind it, so the precedence
below is explained, not just applied.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Awaitable, Callable

import pymupdf

from planlint.agents.conventions import Conventions, convention_sample, learn_conventions
from planlint.agents.runner import AgentFailed, AgentPaused
from planlint.config import settings
from planlint.ingest import dimensions
from planlint.ingest import raster_geometry
from planlint.ingest import vector_geometry as geometry
from planlint.ingest.elevation import detect_elevation_page
from planlint.ingest.ocr import ocr_boxes
from planlint.ingest.references import ground_reference, nearest_asset
from planlint.ingest.resolver import resolve_reference_chain
from planlint.ingest.schedule import (
    OpeningSpec,
    _normalize_mark as normalize_mark,
    parse_schedule_index,
)
from planlint.ingest.sheet_index import parse_sheet_index
from planlint.ingest.specs import detect_spec_codes, parse_spec_index
from planlint.ingest.sheet_type import (
    SheetType,
    classify_sheet,
    classify_titles,
    resolve_sheet_number,
    title_lines,
    title_lines_from_ocr,
)
from planlint.ingest.vector_geometry import classify_opening_vector
from planlint.ingest.vlm import (
    RENDER_ZOOM,
    VlmEntity,
    VlmPage,
    classify_sheet_page,
    detect_page,
    detect_from_labels,
)
from planlint.link.definitions import (
    DefinitionIndex,
    parse_note_definitions,
    parse_schedule_definitions,
)
from planlint.link.evidence import EvidenceLog
from planlint.link.applies import ViewHop, draws_part_of
from planlint.link.graph import DocumentLinks, PageArtifacts, annotation_lookup
from planlint.link.grid import GridLine, detect_grid, grid_ref
from planlint.link.roles import AREA_ANNOT as _AREA_ANNOT, RoleContext, build_annotations, norm_text
from planlint.link.text_layer import TextRun, extract_text_runs, runs_from_labels
from planlint.link.views import views_on_page
from planlint.models import (
    Annotation,
    AssetType,
    BBox,
    Definition,
    Detail,
    DetailLink,
    LinkMethod,
    Parameter,
    PhysicalAsset,
    RunEvent,
    SheetReference,
    Spec,
)

EmitFn = Callable[[RunEvent], Awaitable[None]]


def _view_target(key: str, views: dict[str, Detail]) -> tuple[str, str, str]:
    """(sheet, number, kind) of the view a reference names ('3/A1.7')."""
    number, sheet = key.split("/", 1)
    return sheet, number, views[key].kind if key in views else "detail"


def _detail_link(hop: ViewHop, views: dict[str, Detail]) -> DetailLink:
    sheet, number, kind = _view_target(hop.key, views)
    return DetailLink(asset_id=hop.asset_id, sheet_number=sheet, number=number, depth=hop.depth, kind=kind,
                      method=LinkMethod(hop.method).value, rationale=hop.rationale, via=hop.via, parent=hop.parent)

_OPENING_TYPES = (AssetType.DOOR, AssetType.FIRE_EXIT, AssetType.WINDOW)
# Bindings that tie a view to one element by what points at it — these may seed the
# detail harvest. A cut, a face or an outline spans many elements (a section's floor
# heights are not a window's), and an AI placement never reaches a measurement.
_SEED_METHODS = frozenset({LinkMethod.LEADER, LinkMethod.KEY_MATCH, LinkMethod.CONTAINMENT, LinkMethod.PROXIMITY})
_SPACE_TYPES = (AssetType.ROOM, AssetType.CORRIDOR)

# Checkable parameters worth harvesting from a referenced detail/section sheet, by
# asset type — dimensions a plan view often doesn't print itself (a stair's riser/
# tread live on the section it points to). Slope is grid-unharvestable, so ramps
# are absent here.
_HARVEST_PARAMS: dict[AssetType, set[Parameter]] = {
    AssetType.STAIR: {Parameter.RISER_HEIGHT, Parameter.TREAD_DEPTH},
    AssetType.DOOR: {Parameter.CLEAR_WIDTH, Parameter.OPENING_HEIGHT},
    AssetType.FIRE_EXIT: {Parameter.CLEAR_WIDTH, Parameter.OPENING_HEIGHT},
    AssetType.WINDOW: {Parameter.CLEAR_WIDTH, Parameter.OPENING_HEIGHT},
}
_SQIN_TO_M2 = 0.00064516  # 1 in² in m² — for width×depth areas off the dim grid

# Evidence confidence by source. Printed values (a schedule, a dimension line, a
# label beside the element) are strong rivals for the checker's cross-source rule;
# geometry readings (a wall gap — often the rough opening, not the clear width — a
# raster fill, the longest segment) are recorded and shown but sit below its floor.
_EVIDENCE_CONFIDENCE = {
    "schedule": 0.95,
    "dimension-grid": 0.95,
    "label": 0.85,
    "printed-area": 0.9,
    "slope-label": 0.9,
    "elevation": 0.85,
    "wall-gap": 0.8,
    "raster-gap": 0.8,
    "raster-fill": 0.8,
    "segment": 0.6,
}


def _extent_axis(box: BBox) -> tuple[str, float, float]:
    """An opening's clear width runs along its longer side: that axis and span."""
    x0, y0, x1, y1 = box
    return ("h", x0, x1) if (x1 - x0) >= (y1 - y0) else ("v", y0, y1)


# How close (PDF points) a callout mark must sit to an opening box to be its tag.
_CALLOUT_RADIUS_PT = 24.0


def _resolve_callout(
    box: BBox, kind: AssetType, labels: Sequence, index: dict[str, OpeningSpec]
) -> str | None:
    """The opening's schedule mark from the drawing: the nearest label within
    _CALLOUT_RADIUS_PT whose normalized text is an index key of the matching kind.
    Kind-restriction (a door accepts only door marks) plus proximity separate a
    window's callout from a perimeter section marker that shares its glyph."""
    best: str | None = None
    best_d = _CALLOUT_RADIUS_PT + 1.0
    for lbl in labels:
        mark = normalize_mark(lbl.text)
        if mark is None or mark not in index or index[mark].kind is not kind:
            continue
        d = geometry._box_distance(box, lbl.bbox)
        if d <= _CALLOUT_RADIUS_PT and d < best_d:
            best, best_d = mark, d
    return best


def _resolve_mark(
    vlm_mark: str | None, box: BBox, kind: AssetType, labels: Sequence,
    index: dict[str, OpeningSpec],
) -> str | None:
    """An opening's schedule mark: the VLM's read (validated against the index and
    kind) first, else the nearest matching callout label on the drawing."""
    if vlm_mark:
        mark = normalize_mark(vlm_mark)
        if mark and mark in index and index[mark].kind is kind:
            return mark
    return _resolve_callout(box, kind, labels, index)


_SQFT_TO_M2 = 0.09290304


def _printed_area_label(
    value_m2: float, labels: Sequence[geometry.TextLabel]
) -> geometry.TextLabel | None:
    """The label that actually prints an area matching `value_m2` (within 10%), or
    None. Grounds the VLM's `floor_area_m2`: residential plans print no areas, so an
    unmatched value is a model guess and must never become a measurement."""
    for label in labels:
        for num, unit in _AREA_ANNOT.findall(label.text):
            area = float(num)
            if "ft" in unit.lower() or unit.upper() == "SF":
                area *= _SQFT_TO_M2
            if abs(area - value_m2) <= 0.1 * max(value_m2, 1.0):
                return label
    return None


def _printed_area_present(value_m2: float, labels: Sequence[geometry.TextLabel]) -> bool:
    return _printed_area_label(value_m2, labels) is not None


# Sheet types with no linted geometry: recorded, but not detected. OTHER is
# deliberately absent — an untitled drawing (a bare floor-plan PDF with no title
# block) falls through to the plan-view detector rather than being skipped.
# ELEVATION/SECTION are absent too: they route to the vertical-dimension
# detector (stair riser/tread), not the skip path.
_SKIP_SHEET_TYPES = frozenset(
    {
        SheetType.FOUNDATION,
        SheetType.ROOF,
        SheetType.SITE,
        SheetType.RCP_ELECTRICAL,
        SheetType.DETAIL,
        SheetType.COVER_NOTES,
    }
)

_ELEVATION_TYPES = frozenset({SheetType.ELEVATION, SheetType.SECTION})


async def _noop_emit(_: RunEvent) -> None:
    return None


def _ocr_classify(png: bytes) -> SheetType:
    """Classify a no-text page from OCR of its render — the offline fallback.
    OTHER when OCR is unavailable or finds no title. Sync/CPU-bound."""
    lines: list[tuple[float, str]] = []
    for quad, text in ocr_boxes(png):
        ys = [float(p[1]) for p in quad]
        lines.append((max(ys) - min(ys), text))
    if not lines:
        return SheetType.OTHER
    return classify_titles(title_lines_from_ocr(lines), " ".join(t for _, t in lines).upper())


async def _classify_sheet(page, model) -> SheetType:
    """A page's sheet type. The deterministic title-driven classifier reads the text
    layer first; a page with no text layer (a flattened or scanned PDF) would else
    classify as OTHER and route every page to the plan detector — so it falls back to
    the vision model when one is available (fast, no OCR dependency, robust on scans),
    and to OCR only offline. Mirrors the semantic parser's LLM-first `auto` policy."""
    base = classify_sheet(page)
    if base is not SheetType.OTHER or page.get_text().strip():
        return base  # decided from the text layer (or a real text layer exists)
    png = await asyncio.to_thread(
        lambda: page.get_pixmap(matrix=pymupdf.Matrix(RENDER_ZOOM, RENDER_ZOOM)).tobytes("png")
    )
    if model is not None and not settings.planlint_offline_sample:
        try:
            return await classify_sheet_page(png, model)
        except Exception:  # no vision key / call failed → OCR fallback
            pass
    return await asyncio.to_thread(_ocr_classify, png)


def _analyze_page(page) -> tuple[str, list, list, bytes | None]:
    """The sync CPU-bound share of one page — geometry extraction and (when a
    real VLM will be called) rasterization — bundled into a single thread hop
    so the event loop stays responsive during ingestion."""
    page_type = geometry.detect_pdf_type(page)
    primitives, labels = geometry.extract_primitives(page)
    png: bytes | None = None
    if not settings.planlint_offline_sample:
        png = page.get_pixmap(matrix=pymupdf.Matrix(RENDER_ZOOM, RENDER_ZOOM)).tobytes("png")
    return page_type, primitives, labels, png


def _ocr_labels(png: bytes) -> list[geometry.TextLabel]:
    """Text printed on a scanned page, via the shared RapidOCR engine. Feeds the
    same label-based measurement path the vector pipeline uses; dimension strings
    the parser can't read are simply ignored downstream."""
    labels: list[geometry.TextLabel] = []
    for quad, text in ocr_boxes(png):
        xs = [float(p[0]) for p in quad]
        ys = [float(p[1]) for p in quad]
        labels.append(
            geometry.TextLabel(
                text=text,
                bbox=(
                    min(xs) / RENDER_ZOOM,
                    min(ys) / RENDER_ZOOM,
                    max(xs) / RENDER_ZOOM,
                    max(ys) / RENDER_ZOOM,
                ),
            )
        )
    return labels


def _snap_raster_entities(
    analysis: raster_geometry.RasterAnalysis | None,
    entities: list[VlmEntity],
) -> dict[int, tuple]:
    """Deterministically refine VLM boxes against the scan's wall mask.

    Openings are judged first; their (snapped or claimed) boxes plug the wall
    barrier so room flood-fills cannot escape through them. Returns
    {entity_index: (bbox, width_pt | None, fill_area_pt2 | None)} for every
    entity the pixels could confirm. Sync and CPU-bound — call via to_thread.

    A space's box is reconciled edge by edge between the VLM box and the flood-fill
    box (`reconcile_room_box`): a fill edge that a wall backs is trusted (it found
    the true wall), one floating in open space is a leak and the VLM edge is kept.
    The flood fill also contributes its interior area for cross-checking a printed
    floor area."""
    if analysis is None:
        return {}
    results: dict[int, tuple] = {}
    plugs: list = []
    for index, entity in enumerate(entities):
        if entity.entity_type not in _OPENING_TYPES:
            continue
        outcome = raster_geometry.classify_opening(analysis, entity.box)
        if outcome.kind == "snapped":
            results[index] = (outcome.bbox, outcome.width_pt, None)
            plugs.append(outcome.bbox)
        else:
            # "blocked" is informational only: dense window symbols and wall
            # piers are indistinguishable here, so the claim stands as-is.
            plugs.append(entity.box)
    space_centers = {
        index: (
            (entity.box[0] + entity.box[2]) / 2.0,
            (entity.box[1] + entity.box[3]) / 2.0,
        )
        for index, entity in enumerate(entities)
        if entity.entity_type in _SPACE_TYPES
    }
    for index, entity in enumerate(entities):
        if entity.entity_type not in _SPACE_TYPES:
            continue
        others = [c for i, c in space_centers.items() if i != index]
        snapped = raster_geometry.snap_room(
            analysis, entity.box, plugs=plugs, exclude_points_pt=others
        )
        if snapped is not None:
            # Reconcile the VLM box with the fill box per edge; take the fill area.
            box = raster_geometry.reconcile_room_box(analysis, entity.box, snapped[0])
            results[index] = (box, None, snapped[1])
    return results


def _text_layer(
    runs: Sequence[TextRun],
    primitives: Sequence,
    ctx: RoleContext,
    sheet_id: str,
    page_number: int,
    scale: float | None = None,
) -> tuple[list[Annotation], list[GridLine]]:
    """One page's annotations and column grid; with the sheet's scale, bare metric
    figures on their dimension lines read as dimensions. Sync and CPU-bound
    (thousands of lines on a real sheet) — call via to_thread."""
    grid = (
        detect_grid(runs, primitives, ctx.page_width, ctx.page_height) if primitives else []
    )
    if grid:
        ctx = RoleContext(**{**ctx.__dict__, "grid_runs": {g.run_index: g.key for g in grid}})
    if primitives and scale:
        labels = [geometry.TextLabel(text=r.text, bbox=r.bbox) for r in runs]
        bound = dimensions.bind_metric_dimensions(labels, list(primitives), scale)
        if bound:
            ctx = RoleContext(**{**ctx.__dict__, "dimension_runs": bound})
    return build_annotations(runs, ctx, sheet_id=sheet_id, page_number=page_number), grid


async def _learn_conventions(
    document: dict,
    repo,
    model,
    emit: EmitFn,
    doc,
    runs_by_page: Sequence[Sequence[TextRun]],
    sheet_types: Sequence[SheetType],
    sheet_ids: Sequence[str],
    definitions: list[Definition],
    schedule_marks: Sequence[str],
) -> tuple[Conventions | None, list[Definition], str | None]:
    """Learn how this set drafts its tags (real mode) and, when it prints its notes
    under its own headings, re-read the notes with them. Returns what was learned
    (None for nothing), the definitions and the learner's run id; the run is kept
    either way, and a failure leaves the built-in patterns to it."""
    index = DefinitionIndex(definitions)
    marks = sorted(set(schedule_marks) | index.keys("door") | index.keys("window"))
    room_keys = sorted(index.keys("room"))
    sample = convention_sample(runs_by_page, sheet_types, marks=marks, room_keys=room_keys)
    try:
        conventions, run = await learn_conventions(
            sample, model, project_id=document.get("project_id", ""), document_id=document["id"],
            marks=marks, room_keys=room_keys,
        )
    except AgentPaused as paused:
        await emit(RunEvent(stage="ingest:spatial", level="warning",
                            message=f"Convention learning skipped: AI is paused ({paused})"))
        return None, definitions, None
    except AgentFailed as failure:
        await repo.save_agent_run(failure.run)
        await emit(RunEvent(stage="ingest:spatial", message=f"Convention learning skipped ({failure})",
                            level="warning"))
        return None, definitions, failure.run.id
    await repo.save_agent_run(run)
    if conventions.empty:
        return None, definitions, run.id
    learned = [
        f"{label} {source}"
        for label, source in (("door/window tags", conventions.opening_tag_source),
                              ("room numbers", conventions.room_number_source))
        if source
    ] + [f"note heading “{h}”" for h in sorted(conventions.note_headings)]
    await emit(RunEvent(stage="ingest:spatial",
                        message=f"Learned this set's drafting conventions: {'; '.join(learned)}"))
    if conventions.note_headings:
        definitions = [d for d in definitions if d.kind not in ("keynote", "general_note")]
        for i, runs in enumerate(runs_by_page):
            try:
                definitions += await asyncio.to_thread(
                    parse_note_definitions, runs, page_number=i, sheet_id=sheet_ids[i],
                    page_width=doc[i].rect.width, extra_headings=conventions.note_headings,
                )
            except Exception:  # a page whose notes can't be read defines nothing
                pass
    return conventions, definitions, run.id


async def ingest_floorplan(
    pdf_path: Path,
    document: dict,
    repo,
    model,
    emit: EmitFn = _noop_emit,
    *,
    embedder=None,
    link_model=None,
) -> str | None:
    """Ingest every page of a floor plan, and build the document's link graph.
    Returns the detected pdf_type.

    `document` is the graph row; a `manual_scale_text` property (set via the
    scale-entry API when detection fails) overrides anything on the drawing.
    `embedder` embeds the prose of the text layer for search (None: keyword only);
    `link_model` is the text model the AI linker proposes links with (real mode).
    """
    document_id = document["id"]
    manual_scale_text = document.get("manual_scale_text")
    pdf_type: str | None = None
    doc = await asyncio.to_thread(pymupdf.open, pdf_path)
    try:
        total = len(doc)

        # Document-level pass first: classify every page once, then build one
        # schedule index (mark → opening size) from all schedule sheets, so a
        # plan opening's callout can be joined to its printed size no matter
        # which sheet the schedule lives on.
        sheet_types: list[SheetType] = []
        for i in range(total):
            try:
                sheet_types.append(await _classify_sheet(doc[i], model))
            except Exception:  # a page we can't classify still gets processed
                sheet_types.append(SheetType.OTHER)
        schedule_index: dict[str, OpeningSpec] = {}
        for i, st in enumerate(sheet_types):
            if st is SheetType.SCHEDULE:
                try:
                    idx = await asyncio.to_thread(parse_schedule_index, doc[i])
                except Exception:
                    idx = {}
                for mark, spec in idx.items():
                    schedule_index.setdefault(mark, spec)
        if schedule_index:
            await emit(
                RunEvent(
                    stage="ingest:spatial",
                    message=f"Schedule index: {len(schedule_index)} opening mark(s) "
                    "for callout matching",
                )
            )

        # Fixture/finish/material specs (X-40, F-60) from the same schedule sheets,
        # keyed by code — joined to the assets those codes sit on (a room's finish,
        # a fixture in it). Context enrichment, not a verdict.
        spec_index: dict[str, Spec] = {}
        for i, st in enumerate(sheet_types):
            if st is SheetType.SCHEDULE:
                try:
                    sx = await asyncio.to_thread(parse_spec_index, doc[i])
                except Exception:
                    sx = {}
                for code, spec in sx.items():
                    spec_index.setdefault(code, spec)
        if spec_index:
            await emit(
                RunEvent(
                    stage="ingest:spatial",
                    message=f"Spec index: {len(spec_index)} fixture/finish code(s)",
                )
            )
        collected_specs: list[tuple[str, str]] = []  # (asset_id, spec code)

        # Sheet registry {sheet_number → title}: gives each sheet its number and lets
        # reference callouts ('1/A3.0') resolve their target. Built from the PAGES
        # themselves — each page's own title-block number is ground truth, and far
        # more reliable than parsing the cover index, which a real cover mixes with a
        # symbols legend (X-11 FIXTURE, SECTION MARKER…). The cover index is merged
        # only as a supplement for a sheet no page self-identified.
        sheet_registry: dict[str, str] = {}
        titles_by_page: list[list[str]] = []
        for i in range(total):
            titles = await asyncio.to_thread(title_lines, doc[i])
            titles_by_page.append(titles)
            number = await asyncio.to_thread(resolve_sheet_number, doc[i], titles, {})
            if number:
                sheet_registry.setdefault(number, titles[0] if titles else "")
        for i, st in enumerate(sheet_types):
            if st is SheetType.COVER_NOTES:
                try:
                    reg = await asyncio.to_thread(parse_sheet_index, doc[i])
                except Exception:
                    reg = {}
                for number, title in reg.items():
                    sheet_registry.setdefault(number, title)
        if sheet_registry:
            await emit(
                RunEvent(
                    stage="ingest:spatial",
                    message=f"Sheet index: {len(sheet_registry)} sheet(s) for "
                    "reference cross-linking",
                )
            )
        # Every page's id and final number up front, so its text and the
        # definitions printed on it carry the sheet they live on from the start.
        sheet_ids = [f"sheet-{uuid.uuid4().hex[:10]}" for _ in range(total)]
        numbers_by_page: list[str | None] = []
        for i in range(total):
            numbers_by_page.append(
                await asyncio.to_thread(resolve_sheet_number, doc[i], titles_by_page[i], sheet_registry)
            )
        page_of_number: dict[str, int] = {}  # sheet_number → page index
        for i, number in enumerate(numbers_by_page):
            if number:
                page_of_number.setdefault(number, i)
        sheet_ids_by_number = {number: sheet_ids[i] for number, i in page_of_number.items()}

        # The text layer, and what its tags mean: schedule rows (every column),
        # keynote legends and numbered general notes, wherever they're printed.
        runs_by_page: list[list[TextRun]] = []
        definitions: list[Definition] = []
        view_details: list[Detail] = []  # every numbered view, from its title bar
        for i, st in enumerate(sheet_types):
            try:
                runs = await asyncio.to_thread(extract_text_runs, doc[i])
            except Exception:
                runs = []
            runs_by_page.append(runs)
            if numbers_by_page[i]:
                try:
                    views = await asyncio.to_thread(views_on_page, doc[i], runs)
                except Exception:  # a page whose title bars can't be read names no views
                    views = []
                seen_numbers: set[str] = set()
                for v in views:
                    if v.number in seen_numbers:
                        continue
                    seen_numbers.add(v.number)
                    view_details.append(Detail(sheet_number=numbers_by_page[i], number=v.number, title=v.title,
                                               scale=v.scale, bbox=v.region, kind=v.kind))
            try:
                if st is SheetType.SCHEDULE:
                    definitions += await asyncio.to_thread(
                        parse_schedule_definitions, doc[i], page_number=i, sheet_id=sheet_ids[i]
                    )
                definitions += await asyncio.to_thread(
                    parse_note_definitions, runs, page_number=i, sheet_id=sheet_ids[i],
                    page_width=doc[i].rect.width,
                )
            except Exception:  # a page whose tables/notes can't be read defines nothing
                pass
        conventions: Conventions | None = None
        conventions_run: str | None = None
        if link_model is not None and settings.planlint_agents and not settings.planlint_offline_sample:
            conventions, definitions, conventions_run = await _learn_conventions(
                document, repo, link_model, emit, doc, runs_by_page, sheet_types, sheet_ids,
                definitions, list(schedule_index),
            )
        # Always recorded, so the document never keeps conventions an earlier read
        # learned but this one didn't use (cleared when nothing was learned).
        await repo.set_document_conventions(
            document_id, conventions.to_json() if conventions is not None else None, conventions_run
        )
        definition_index = DefinitionIndex(definitions)
        for spec in spec_index.values():
            if spec.page_number is not None and 0 <= spec.page_number < total:
                spec.sheet_id = sheet_ids[spec.page_number]
        doc_links = DocumentLinks(
            document_id, sheet_ids_by_number, definition_index,
            {code: spec.id for code, spec in spec_index.items()},
            views=view_details,
            project_id=document.get("project_id", ""),
        )
        known_views = {(d.sheet_number, d.number): d for d in view_details}
        if view_details:
            await emit(
                RunEvent(
                    stage="ingest:spatial",
                    message=f"Views: {len(view_details)} numbered view(s) found from their title bars",
                )
            )
        opening_marks = (
            frozenset(schedule_index) | definition_index.keys("door") | definition_index.keys("window")
        )
        if definitions:
            await emit(
                RunEvent(
                    stage="ingest:spatial",
                    message=f"Definitions: {len(definitions)} schedule row(s), keynote(s) "
                    "and general note(s)",
                )
            )

        # Cross-sheet references (asset → target sheet), collected across pages and
        # persisted after every sheet exists (a target may be a later page). The
        # maps below let the harvest pass re-open a target sheet and enrich the
        # referring asset with a dimension drawn there.
        collected_references: list[SheetReference] = []
        reference_keys: set[tuple[str, str, str]] = set()
        asset_by_id: dict[str, PhysicalAsset] = {}  # assets that carry a reference

        def add_reference(sref: SheetReference, host: PhysicalAsset) -> None:
            key = (host.id, sref.target_sheet_number, sref.detail_num)
            if key in reference_keys:
                return
            reference_keys.add(key)
            asset_by_id[host.id] = host
            collected_references.append(sref.model_copy(update={"source_asset_id": host.id}))

        def role_context(page_index: int, page, assets: Sequence[PhysicalAsset]) -> RoleContext:
            return RoleContext(
                page_width=page.rect.width,
                page_height=page.rect.height,
                sheet_type=sheet_types[page_index],
                sheet_number=numbers_by_page[page_index],
                titles=frozenset(norm_text(t) for t in titles_by_page[page_index]),
                registry=sheet_registry,
                opening_marks=opening_marks,
                spec_codes=frozenset(spec_index),
                keynote_keys=definition_index.keys("keynote"),
                spaces=tuple(a.bbox for a in assets if a.type in _SPACE_TYPES),
                conventions=conventions,
                views=tuple(d.bbox for d in view_details if d.sheet_number == numbers_by_page[page_index]),
            )

        async def text_layer(page_index: int, page, assets, primitives, runs=None, scale=None):
            return await asyncio.to_thread(
                _text_layer,
                runs_by_page[page_index] if runs is None else runs,
                primitives,
                role_context(page_index, page, assets),
                sheet_ids[page_index],
                page_index,
                scale,
            )

        async def record_sheet(page_index, page, assets, scale_text, scale) -> None:
            titles = titles_by_page[page_index]
            await repo.create_sheet(
                sheet_id=sheet_ids[page_index],
                document_id=document_id,
                page_number=page_index,
                width=page.rect.width,
                height=page.rect.height,
                scale_text=scale_text,
                scale_in_per_point=scale,
                sheet_number=numbers_by_page[page_index],
                title=titles[0] if titles else None,
            )
            await repo.upsert_assets(sheet_ids[page_index], assets)

        async def link_page(page_index, page, assets, primitives, annotations) -> None:
            await asyncio.to_thread(
                doc_links.add_page,
                PageArtifacts(
                    sheet_id=sheet_ids[page_index],
                    page_number=page_index,
                    sheet_type=sheet_types[page_index],
                    annotations=annotations,
                    assets=list(assets),
                    primitives=list(primitives),
                ),
            )

        async def process_page(page_index: int) -> str:
            page = doc[page_index]
            # Route by sheet type (precomputed above): a construction set is
            # mostly non-plan-view sheets, and running the plan-view detector on
            # an elevation or section produces garbage boxes.
            sheet_type = sheet_types[page_index]

            if sheet_type is SheetType.SCHEDULE:
                # A schedule feeds the document-level mark→size index (built
                # above), not standalone assets: a schedule row has no location on
                # a plan — its size is joined to the real plan opening by callout.
                page_type = await asyncio.to_thread(geometry.detect_pdf_type, page)
                await record_sheet(page_index, page, [], None, None)
                annotations, _grid = await text_layer(page_index, page, [], [])
                await link_page(page_index, page, [], [], annotations)
                await emit(
                    RunEvent(
                        stage="ingest:spatial",
                        message=f"Page {page_index + 1}/{total}: schedule — "
                        "indexed for callout matching",
                        progress=(page_index + 1) / total,
                    )
                )
                return page_type

            if sheet_type in _ELEVATION_TYPES:
                # Vertical dimensions (stair riser/tread) live here, not on plans.
                page_type, prims, _labels, png = await asyncio.to_thread(_analyze_page, page)
                assets: list[PhysicalAsset] = []
                if not settings.planlint_offline_sample and png is not None:
                    text_layer_text = await asyncio.to_thread(page.get_text)
                    assets = await detect_elevation_page(png, text_layer_text, model)
                for stair in assets:
                    log = EvidenceLog()
                    for param, value in stair.measurements.items():
                        log.add(param, value, "elevation", _EVIDENCE_CONFIDENCE["elevation"])
                    stair.evidence = log.finalize(stair.measurements)
                annotations, grid = await text_layer(page_index, page, assets, prims)
                for stair in assets:
                    stair.grid_ref = grid_ref(stair.bbox, grid)
                await record_sheet(page_index, page, assets, None, None)
                await link_page(page_index, page, assets, prims, annotations)
                await emit(
                    RunEvent(
                        stage="ingest:spatial",
                        message=f"Page {page_index + 1}/{total}: {sheet_type.value} — "
                        f"{len(assets)} stair dimension(s)",
                        progress=(page_index + 1) / total,
                    )
                )
                return page_type

            if sheet_type in _SKIP_SHEET_TYPES:
                page_type = await asyncio.to_thread(geometry.detect_pdf_type, page)
                await record_sheet(page_index, page, [], None, None)
                annotations, _grid = await text_layer(page_index, page, [], [])
                await link_page(page_index, page, [], [], annotations)
                await emit(
                    RunEvent(
                        stage="ingest:spatial",
                        message=f"Page {page_index + 1}/{total}: {sheet_type.value} "
                        "— not linted",
                        progress=(page_index + 1) / total,
                    )
                )
                return page_type

            # FLOOR_PLAN or OTHER (untitled): run the plan-view detector.
            page_type, primitives, labels, png = await asyncio.to_thread(_analyze_page, page)

            if settings.planlint_offline_sample:
                vlm_page: VlmPage = detect_from_labels(labels, primitives)
            else:
                vlm_page = await detect_page(png, model)

            # Scale priority: manual override > deterministic text scan > VLM.
            scale_text = (
                manual_scale_text
                or geometry.find_scale_text(label.text for label in labels)
                or vlm_page.scale_text
            )
            scale = geometry.parse_scale(scale_text or "")
            if scale is None:
                await emit(
                    RunEvent(
                        stage="ingest:spatial",
                        message=f"Page {page_index + 1}: drawing scale not detected — "
                        "dimensional checks will need review",
                        level="warning",
                    )
                )

            # Raster pages get the OpenCV treatment: wall mask + OCR text in
            # one thread hop, then per-entity snapping in another.
            raster = None
            raster_snaps: dict[int, tuple] = {}
            ocr_text: list[geometry.TextLabel] = []
            if page_type == "raster" and png is not None:
                raster = await asyncio.to_thread(
                    raster_geometry.analyze_page_image, png, RENDER_ZOOM
                )
                ocr_text = await asyncio.to_thread(_ocr_labels, png)
                labels = labels + ocr_text
                raster_snaps = await asyncio.to_thread(
                    _snap_raster_entities, raster, vlm_page.entities
                )

            # The dimension grid: printed dimensions bound to their dimension
            # lines and validated against length × scale. Vector-only (raster
            # needs OCR + pixel lines) and needs a scale to validate.
            dimension_grid = (
                dimensions.build_dimension_grid(primitives, labels, scale)
                if page_type == "vector" and scale is not None
                else []
            )

            # Vector snapping/measuring is cheap relative to parsing and
            # rasterizing; not worth a thread hop per entity.
            assets: list[PhysicalAsset] = []
            logs: list[EvidenceLog] = []
            for index, entity in enumerate(vlm_page.entities):
                opening_width_pt: float | None = None
                fill_area_pt2: float | None = None
                opening_result = None
                if page_type == "vector":
                    # Rooms snap to their bounding walls; openings are judged
                    # against wall-run gaps (refuted claims are dropped outright).
                    # Using the opening snap on a room unions interior clutter
                    # and mangles its box.
                    if entity.entity_type in _SPACE_TYPES:
                        bbox, snapped = geometry.snap_room_box(entity.box, primitives, labels)
                        source = "vector-snapped" if snapped else "vlm-only"
                        confidence = 0.95 if snapped else 0.6
                    elif entity.entity_type in _OPENING_TYPES:
                        opening_result = classify_opening_vector(
                            entity.box, primitives, labels, scale
                        )
                        if opening_result.kind == "refuted":
                            continue  # not a real opening (solid wall / chimney)
                        if opening_result.kind == "snapped":
                            bbox, source, confidence = opening_result.bbox, "vector-snapped", 0.95
                        else:  # unknown — keep the VLM box for review
                            bbox, source, confidence = entity.box, "vlm-only", 0.6
                    else:
                        bbox, snapped = geometry.snap_box(entity.box, primitives, labels)
                        source = "vector-snapped" if snapped else "vlm-only"
                        confidence = 0.95 if snapped else 0.6
                elif index in raster_snaps:
                    bbox, opening_width_pt, fill_area_pt2 = raster_snaps[index]
                    if entity.entity_type in _SPACE_TYPES:
                        # A space's box is reconciled VLM/fill (see
                        # _snap_raster_entities): raster-grounded only if a wall
                        # backed at least one edge (else it's the untouched VLM box).
                        if bbox == entity.box:
                            source, confidence = "vlm-only", 0.6
                        else:
                            source, confidence = "raster-snapped", 0.8
                    else:
                        source, confidence = "raster-snapped", 0.8
                else:
                    bbox, source, confidence = entity.box, "vlm-only", 0.6
                measurements: dict[Parameter, float] = {}
                log = EvidenceLog()

                # Highest-precedence opening width: the door/window schedule size,
                # joined by the opening's callout mark (VLM-read, else the nearest
                # matching callout label on the drawing). A printed spec keyed by
                # the plan tag beats every measured/geometric width. The schedule
                # figure is the nominal opening size, recorded as the clear width.
                from_schedule = False
                if schedule_index and entity.entity_type in _OPENING_TYPES:
                    kind = (
                        AssetType.WINDOW
                        if entity.entity_type is AssetType.WINDOW
                        else AssetType.DOOR
                    )
                    mark = _resolve_mark(entity.mark, bbox, kind, labels, schedule_index)
                    if mark is not None:
                        row = definition_index.get(kind.value, mark)
                        opening = schedule_index[mark]
                        measurements[Parameter.CLEAR_WIDTH] = round(opening.width_in, 1)
                        log.add(Parameter.CLEAR_WIDTH, opening.width_in, "schedule",
                                _EVIDENCE_CONFIDENCE["schedule"],
                                definition_id=row.id if row else None)
                        if opening.height_in is not None:
                            # The schedule's second size figure is the opening height.
                            measurements[Parameter.OPENING_HEIGHT] = round(opening.height_in, 1)
                            log.add(Parameter.OPENING_HEIGHT, opening.height_in, "schedule",
                                    _EVIDENCE_CONFIDENCE["schedule"],
                                    definition_id=row.id if row else None)
                        confidence = max(confidence, 0.95)
                        source = "schedule"
                        from_schedule = True

                # measure_asset yields a clear width — meaningful for an opening,
                # never for a room/corridor: its longest-segment fallback would
                # hand a space the longest random line inside it (a wall, a
                # fixture), not a real width. Skip it for spaces, and for an
                # opening already resolved from the schedule.
                nearby = (
                    geometry.nearest_dimension_label(bbox, labels)
                    if entity.entity_type not in _SPACE_TYPES
                    else None
                )
                if nearby is not None:
                    # recorded even when the schedule won: a rival printed value
                    log.add(Parameter.CLEAR_WIDTH, nearby[1], "label",
                            _EVIDENCE_CONFIDENCE["label"], label=nearby[0])
                measured = (
                    None
                    if entity.entity_type in _SPACE_TYPES or from_schedule
                    else geometry.measure_asset(bbox, primitives, labels, scale)
                )
                label_clear_width = False
                if measured is not None:
                    measurements, from_label = measured
                    if not from_label:
                        confidence = min(confidence, 0.6)  # geometry heuristic
                        log.add(Parameter.CLEAR_WIDTH, measurements[Parameter.CLEAR_WIDTH],
                                "segment", _EVIDENCE_CONFIDENCE["segment"])
                    label_clear_width = from_label and Parameter.CLEAR_WIDTH in measurements

                # Next-best width: a printed dimension bound to a real dimension
                # line (validated value ≈ span × scale) outranks a bare nearby
                # label, the wall-gap, and longest-segment geometry.
                grid_clear_width: float | None = None
                if dimension_grid and entity.entity_type in _OPENING_TYPES:
                    axis, lo, hi = _extent_axis(bbox)
                    spanning = dimensions.best_span(dimension_grid, axis, lo, hi)
                    if spanning is not None:
                        log.add(Parameter.CLEAR_WIDTH, spanning.value_in, "dimension-grid",
                                _EVIDENCE_CONFIDENCE["dimension-grid"], label=spanning.label)
                        if not from_schedule:
                            grid_clear_width = spanning.value_in
                            measurements[Parameter.CLEAR_WIDTH] = round(grid_clear_width, 1)
                            confidence = max(confidence, 0.95)
                printed_clear_width = (
                    from_schedule or label_clear_width or grid_clear_width is not None
                )
                if (
                    opening_result is not None
                    and opening_result.kind == "snapped"
                    and scale is not None
                ):
                    gap_width = opening_result.width_pt * scale
                    log.add(Parameter.CLEAR_WIDTH, gap_width, "wall-gap",
                            _EVIDENCE_CONFIDENCE["wall-gap"])
                    if not printed_clear_width:  # a printed dimension wins over the gap
                        measurements[Parameter.CLEAR_WIDTH] = round(gap_width, 1)
                if opening_width_pt is not None and scale is not None:
                    # Pixel-measured wall-gap width × drawing scale.
                    log.add(Parameter.CLEAR_WIDTH, opening_width_pt * scale, "raster-gap",
                            _EVIDENCE_CONFIDENCE["raster-gap"])
                    if Parameter.CLEAR_WIDTH not in measurements:
                        measurements[Parameter.CLEAR_WIDTH] = round(opening_width_pt * scale, 1)
                # A room's area from the two bounding dimension lines (width ×
                # depth) is deterministic — it outranks the VLM-read printed
                # number, which it instead cross-checks.
                grid_area_m2: float | None = None
                width_dim = None
                if dimension_grid and entity.entity_type in _SPACE_TYPES:
                    x0, y0, x1, y1 = bbox
                    width_dim = dimensions.best_span(dimension_grid, "h", x0, x1)
                    depth_dim = dimensions.best_span(dimension_grid, "v", y0, y1)
                    if width_dim is not None and depth_dim is not None:
                        grid_area_m2 = round(width_dim.value_in * depth_dim.value_in * _SQIN_TO_M2, 2)
                printed_area = (
                    _printed_area_label(entity.floor_area_m2, labels)
                    if entity.floor_area_m2 is not None and entity.floor_area_m2 > 0
                    else None
                )
                if printed_area is not None:
                    log.add(Parameter.AREA, entity.floor_area_m2, "printed-area",
                            _EVIDENCE_CONFIDENCE["printed-area"], label=printed_area)
                if grid_area_m2 is not None:
                    measurements[Parameter.AREA] = grid_area_m2
                    log.add(Parameter.AREA, grid_area_m2, "dimension-grid",
                            _EVIDENCE_CONFIDENCE["dimension-grid"],
                            label=width_dim.label if width_dim else None)
                    confidence = max(confidence, 0.9)
                    if entity.floor_area_m2 is not None and entity.floor_area_m2 > 0:
                        # Two independent sources: the dimensioned width×depth and
                        # the printed number. Agreement earns confidence;
                        # disagreement demands review.
                        if raster_geometry.area_agreement(entity.floor_area_m2, grid_area_m2):
                            confidence = max(confidence, 0.95)
                        else:
                            confidence = min(confidence, 0.5)
                            await emit(
                                RunEvent(
                                    stage="ingest:spatial",
                                    message=f"{entity.name or 'room'}: printed area "
                                    f"{entity.floor_area_m2:g} m² disagrees with the "
                                    f"dimensioned {grid_area_m2:g} m² — check the "
                                    "drawing scale",
                                    level="warning",
                                )
                            )
                elif entity.floor_area_m2 is not None and entity.floor_area_m2 > 0:
                    # The VLM's floor_area_m2 is trusted only when the sheet
                    # actually prints a matching area (verified against the text
                    # layer) or the raster fill confirms it. A residential plan
                    # prints no areas, so an ungrounded number here is a model
                    # guess — dropped (→ NEEDS_REVIEW), never invented into the graph.
                    grounded = printed_area is not None
                    if fill_area_pt2 is not None and scale is not None:
                        # A second, geometric source: the flood-filled interior ×
                        # scale². Agreement grounds and earns confidence;
                        # disagreement demands review.
                        computed_m2 = raster_geometry.fill_area_to_m2(fill_area_pt2, scale)
                        log.add(Parameter.AREA, computed_m2, "raster-fill",
                                _EVIDENCE_CONFIDENCE["raster-fill"])
                        if raster_geometry.area_agreement(entity.floor_area_m2, computed_m2):
                            grounded = True
                            confidence = max(confidence, 0.9)
                        else:
                            confidence = min(confidence, 0.5)
                            await emit(
                                RunEvent(
                                    stage="ingest:spatial",
                                    message=f"{entity.name or 'room'}: printed area "
                                    f"{entity.floor_area_m2:g} m² disagrees with the "
                                    f"measured {computed_m2:.1f} m² — check the "
                                    "drawing scale",
                                    level="warning",
                                )
                            )
                    if grounded:
                        measurements[Parameter.AREA] = entity.floor_area_m2
                if entity.entity_type == AssetType.RAMP and Parameter.SLOPE not in measurements:
                    # A ramp's checkable datum is its printed slope (1:12, 8.3%).
                    for label in labels:
                        if geometry._box_distance(bbox, label.bbox) <= geometry.LABEL_RADIUS_PT:
                            grade = geometry.parse_slope_label(label.text)
                            if grade is not None:
                                measurements[Parameter.SLOPE] = round(grade, 3)
                                log.add(Parameter.SLOPE, grade, "slope-label",
                                        _EVIDENCE_CONFIDENCE["slope-label"], label=label)
                                break

                # Every asset must carry something real: a name, a measurement,
                # or geometry it actually snapped to (source != vlm-only). A bare
                # VLM guess with none of those is noise, not an asset. Rooms are
                # stricter — a pair of wall-like lines lets snap_room_box
                # "confirm" a phantom — so a room needs a name or a printed area
                # regardless of whether it snapped.
                name = entity.name.strip()
                if entity.entity_type == AssetType.ROOM:
                    if not name and Parameter.AREA not in measurements:
                        continue
                elif source == "vlm-only" and not name and not measurements:
                    continue
                assets.append(
                    PhysicalAsset(
                        type=entity.entity_type,
                        label=entity.name,
                        bbox=bbox,
                        confidence=confidence,
                        source=source,
                        measurements=measurements,
                    )
                )
                logs.append(log)

            # The page's text layer (spaces known, so room numbers resolve), then
            # each measurement tied to the printed text that carried it.
            runs = runs_from_labels(ocr_text) if ocr_text and not runs_by_page[page_index] else None
            annotations, grid = await text_layer(page_index, page, assets, primitives, runs, scale)
            lookup = annotation_lookup(annotations)
            for asset, log in zip(assets, logs):
                asset.evidence = log.finalize(asset.measurements, lookup)
                asset.grid_ref = grid_ref(asset.bbox, grid)

            # Cross-sheet reference markers: the VLM classified them; ground each
            # target against the page text layer + sheet registry, then bind it to
            # the nearest plan asset (linking that asset to its detail/section sheet).
            vlm_refs: list[tuple[SheetReference, PhysicalAsset]] = []
            if vlm_page.references:
                text_upper = (await asyncio.to_thread(page.get_text)).upper()
                for vref in vlm_page.references:
                    sref = ground_reference(
                        vref.kind, vref.detail_num, vref.target_sheet,
                        tuple(vref.box), text_upper, sheet_registry,
                    )
                    if sref is None:
                        continue
                    host = nearest_asset(sref.bbox, assets)
                    if host is not None:
                        vlm_refs.append((sref, host))

            # Spec codes (X-40, F-60) printed on the plan → link the asset each sits
            # on to its fixture/finish spec (grounded: only codes present in the index).
            if spec_index and assets:
                for code, cbox in await asyncio.to_thread(detect_spec_codes, page, spec_index):
                    host = nearest_asset(cbox, assets)
                    if host is not None:
                        collected_specs.append((host.id, code))

            await record_sheet(page_index, page, assets, scale_text, scale)
            await link_page(page_index, page, assets, primitives, annotations)
            # A marker the text layer read is already bound by what it is — a cut's end,
            # an elevation's eye, an outlined callout, a note — so the nearest element
            # stands in only for the markers the text can't read.
            for sref, host in vlm_refs:
                key = f"{sref.detail_num}/{sref.target_sheet_number}"
                if not doc_links.bound(sheet_ids[page_index], key, sref.bbox):
                    add_reference(sref, host)
            # Text callouts ('1/A8.1', or a bubble drafted as 1 over A8.1) are the
            # deterministic twin of the VLM's markers — merged, so the chain below
            # is followed even where the VLM didn't read a bubble.
            by_id = {a.id: a for a in assets}
            for sref in doc_links.callout_references(sheet_ids[page_index]):
                host = by_id.get(sref.source_asset_id or "")
                if host is not None:
                    add_reference(sref, host)
            await emit(
                RunEvent(
                    stage="ingest:spatial",
                    message=f"Page {page_index + 1}/{total}: {len(assets)} assets "
                    f"({page_type} pdf)",
                    progress=(page_index + 1) / total,
                )
            )
            return page_type

        for page_index in range(total):
            try:
                page_type = await process_page(page_index)
                pdf_type = pdf_type or page_type
            except Exception as error:
                # One unreadable page (an elevation, a section, or any page the
                # VLM can't box even after retries) must not abort the whole
                # document — mirror the per-asset isolation in run_verification.
                # Record the page as an empty sheet so it stays queryable (its
                # printed text is still read), then move on.
                await emit(
                    RunEvent(
                        stage="ingest:spatial",
                        message=f"Page {page_index + 1}/{total}: detection failed "
                        f"— skipped, needs manual review ({error})",
                        level="warning",
                    )
                )
                await record_sheet(page_index, doc[page_index], [], None, None)
                try:
                    annotations, _grid = await text_layer(page_index, doc[page_index], [], [])
                    await link_page(page_index, doc[page_index], [], [], annotations)
                except Exception:
                    pass

        # Now that every sheet exists, wire each grounded reference to its target
        # sheet (resolved by sheet_number within this document).
        found_by_vision: list[Detail] = []
        chain_links: list[DetailLink] = []
        if collected_references:
            await repo.save_references(document_id, collected_references)
            await emit(
                RunEvent(
                    stage="ingest:spatial",
                    message=f"Linked {len(collected_references)} cross-sheet "
                    "reference(s) to assets",
                )
            )
        # Follow the reference chain: the document's detail graph is resolved once (each
        # view localized — by its title bar, else by vision — harvested, geometry first,
        # then the in-region VLM reader, and scanned for the callouts it prints), then
        # each asset walks it, so a deep dimension (a tread two hops away, drawn between
        # stair lines) reaches the asset. Seeds: the markers bound to an asset, and the
        # references a plan points at one element with (a note in the stair, a leader to
        # the door). Real-mode only (VLM).
        plan_assets = {a.id: a for pg in doc_links.pages for a in pg.assets}
        seeds = [
            (asset_by_id[sref.source_asset_id], sref.target_sheet_number, sref.detail_num, sref.kind)
            for sref in collected_references
            if sref.source_asset_id in asset_by_id
        ] + [
            (plan_assets[hop.asset_id], *_view_target(hop.key, doc_links.views))
            for hop in doc_links.hops
            if hop.method in _SEED_METHODS and hop.asset_id in plan_assets
        ]
        if seeds and not settings.planlint_offline_sample:
            views_per_sheet: dict[str, int] = {}
            for d in view_details:
                views_per_sheet[d.sheet_number] = views_per_sheet.get(d.sheet_number, 0) + 1
            chain = await resolve_reference_chain(
                doc, model, page_of_number, sheet_registry, seeds, _HARVEST_PARAMS, known=known_views,
                follows=lambda parent, child: draws_part_of(parent, child, views_per_sheet),
            )
            found_by_vision = [d for d in chain.details if (d.sheet_number, d.number) not in known_views]
            chain_links = chain.links
            for asset_id in set(chain.fills) | set(chain.evidence):
                asset = asset_by_id.get(asset_id) or plan_assets.get(asset_id)
                if asset is None:
                    continue
                fills = chain.fills.get(asset_id, {})
                asset.measurements.update(fills)
                log = EvidenceLog()
                log.extend(asset.evidence + chain.evidence.get(asset_id, []))
                asset.evidence = log.finalize(asset.measurements)
                if fills:
                    asset.source = "detail-referenced"
                    asset.confidence = max(asset.confidence, 0.9)
                await repo.update_asset_measurements(
                    asset.id, asset.measurements, asset.source, asset.confidence,
                    evidence=asset.evidence,
                )
        doc_links.add_details(found_by_vision)
        if found_by_vision:
            await emit(
                RunEvent(
                    stage="ingest:spatial",
                    message=f"Located {len(found_by_vision)} more view(s) by vision across "
                    "the reference chain",
                )
            )

        if spec_index:
            await repo.save_specs(document_id, spec_index, collected_specs)
            if collected_specs:
                await emit(
                    RunEvent(
                        stage="ingest:spatial",
                        message=f"Linked {len(set(collected_specs))} asset–spec pair(s)",
                    )
                )

        # The link graph: document-wide links, then what the rules left to the AI
        # linker (real mode), then everything persisted — links last.
        doc_links.finish()
        if (
            link_model is not None
            and settings.planlint_ai_linking
            and not settings.planlint_offline_sample
        ):
            try:
                added = await doc_links.ai_link(link_model)
                if added:
                    await emit(
                        RunEvent(
                            stage="ingest:spatial",
                            message=f"AI linker: {added} grounded link(s) proposed for notes "
                            "the rules couldn't place",
                        )
                    )
            except Exception as error:  # the rules' links stand on their own
                await emit(
                    RunEvent(
                        stage="ingest:spatial",
                        message=f"AI linking skipped ({error})",
                        level="warning",
                    )
                )
        # Every view becomes a node — the ones their title bars announced, and the ones
        # only vision located — with each element's hops into them: what each reference
        # on a plan applies to, the finer views those call out, and the harvest's chain.
        hops = doc_links.view_hops()
        detail_links = [_detail_link(hop, doc_links.views) for hop in hops if hop.key in doc_links.views]
        hopped = {(lk.asset_id, lk.sheet_number, lk.number) for lk in detail_links}
        detail_links += [lk for lk in chain_links if (lk.asset_id, lk.sheet_number, lk.number) not in hopped]
        all_details = view_details + found_by_vision
        if all_details:
            see_also = [
                (doc_links.views[parent], doc_links.views[child])
                for parent, called in doc_links.calls.items() if parent in doc_links.views
                for child in called if child in doc_links.views
            ]
            await repo.save_details(document_id, all_details, detail_links, see_also)
            if detail_links:
                await emit(
                    RunEvent(
                        stage="ingest:spatial",
                        message=f"Views applied: {len(detail_links)} element-view hop(s) across "
                        f"{len({lk.asset_id for lk in detail_links})} element(s)",
                    )
                )
        counts = await doc_links.persist(repo, embedder)
        await emit(
            RunEvent(
                stage="ingest:spatial",
                message=f"Link graph: {counts['annotations']} text item(s), "
                f"{counts['definitions']} definition(s), {counts['links']} link(s)",
            )
        )
    finally:
        doc.close()
    await repo.mark_ingested(document_id, pdf_type)
    return pdf_type
