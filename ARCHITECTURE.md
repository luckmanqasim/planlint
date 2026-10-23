# PlanLint — Architecture & Codebase Reference

A module-by-module tour of how PlanLint works, written to let you reason about
any part of the system without re-reading it from scratch. It is the companion to
the [`README.md`](README.md) (which sells the design); this document explains the
machinery.

**Contents**
1. [System at a glance](#1-system-at-a-glance)
2. [End-to-end lifecycle](#2-end-to-end-lifecycle)
3. [Repository layout](#3-repository-layout)
4. [Domain models — the contract](#4-domain-models--the-contract)
5. [Backend: API layer](#5-backend-api-layer)
6. [Backend: the graph](#6-backend-the-graph)
7. [Backend: spatial ingestion](#7-backend-spatial-ingestion)
8. [Backend: the link graph](#8-backend-the-link-graph)
9. [Backend: semantic ingestion](#9-backend-semantic-ingestion)
10. [Backend: verification](#10-backend-verification)
11. [Backend: review agents](#11-backend-review-agents)
12. [The deterministic seam in detail](#12-the-deterministic-seam-in-detail)
13. [Frontend](#13-frontend)
14. [Testing architecture](#14-testing-architecture)
15. [Configuration & runtime](#15-configuration--runtime)
16. [Where to extend](#16-where-to-extend)

---

## 1. System at a glance

Two inputs, one graph, one verdict authority.

```
 floor plan PDF ─► spatial ingestion ─► (:PhysicalAsset)  ┐
                   (ingest/spatial.py + geometry/schedule) │
                                                           ├─► Code Hunter ─► Rule Extractor ─► Checker ─► verdict edges
 codebook PDF  ─► semantic ingestion ─► (:Regulation)     ┘   (verify/*)                        (pure Python)
                   (ingest/semantic.py / llm_parser.py)
                                        │
                            Neo4j graph (graph/repository.py) ◄──────── FastAPI (api/*) ◄──── Next.js UI (frontend/)
```

The **backend** (`backend/planlint/`) is a FastAPI app that ingests PDFs into a
Neo4j graph and runs a verification pipeline. The **frontend** (`frontend/`) is a
Next.js dual-pane reviewer. Everything crosses boundaries as Pydantic models
(`models.py`) and is persisted only through one repository class
(`graph/repository.py`). The load-bearing rule is in every module's design: **the
vision/text models extract structure; the pure-Python checker
(`verify/checker.py`) is the only thing that decides compliance.**

Around that spine sits the **link graph** (§8): every line of printed text on every
sheet is stored and connected — to the element it labels or measures, the schedule
row or note that defines its tag, the sheet or detail it points to, the code clause
it cites — each link typed and carrying how it was established. It is what the
reviewer navigates, what steers clause retrieval, and where every measurement's
evidence lives.

On top of the link graph sit the **review agents** (§11): tool-using readers that
explain an asset's verdicts, answer questions about the set, place the notes the
rules can't, and learn an office's tag conventions. Their tools are read-only and
project-scoped, their output must cite what they opened and may not claim a verdict
the checker didn't reach, and every run is kept as a trajectory a reviewer can audit.

---

## 2. End-to-end lifecycle

A single verification run, traced through the code:

1. **Create/seed a project.** `POST /projects` or `POST /projects/sample?variant=`
   (`api/routes.py`) copies a bundled drawing (`door-audit` → `sample_floorplan.pdf`,
   `drawing-set` → the four-sheet `sample_drawing_set.pdf`) + `ada_excerpt.pdf` into
   the data dir and registers two `Document` rows.
2. **Upload documents** (`POST /projects/{id}/documents?kind=floorplan|codebook`)
   — the PDF is stored under `data/{project}/` and a `Document` node is created.
   Files are never ingested on upload; ingestion is lazy, at verification time.
3. **Start a run** (`POST /projects/{id}/verify`) — creates a `run_id`, registers
   it with the `RunManager` (`api/runs.py`), and launches `run_full`
   (`verify/pipeline.py`) as a background `asyncio` task. Returns immediately.
4. **`run_full`** → `ingest_pending_documents` → for each un-ingested document:
   - **codebook** → `resolve_parser_mode` picks LLM / Docling / simple; the parser
     yields `RegulationClause`s; `embedder.embed` produces vectors;
     `repo.upsert_clauses` writes the clause tree + embeddings into Neo4j.
   - **floorplan** → `ingest_floorplan` (`ingest/spatial.py`) writes `Sheet` +
     `PhysicalAsset` nodes, then the document's link graph: every text line as an
     `Annotation`, the schedule rows and notes as `Definition`s, and the link edges
     between them and the assets (§8).
5. **`run_verification`** first links every clause id the drawings cite to the
   codebook (`repo.link_citations`), then iterates every asset. For each: `hunt`
   (Code Hunter) retrieves governing clauses — the ones the drawing cites for this
   asset first, then retrieval steered by its linked context → `_constraints_for` extracts/loads typed
   `Constraint`s (**graph is the cache**) → `check` (the checker) produces a
   `CheckResult` → `repo.write_verdict` MERGEs a verdict edge. Per-asset
   `try/except` isolation: one bad asset never kills the run.
6. **Progress streams** the whole time: every `RunEvent` is fanned out over SSE
   (`GET /runs/{run_id}/events`); the frontend's `useVerificationRun` consumes it.
7. **Results** (`GET /projects/{id}/results`) returns sheets, assets, clauses, and
   verdict edges for the latest (or a named) run; the UI renders the two panes.

---

## 3. Repository layout

```
backend/planlint/
  api/            HTTP surface + run/SSE management
    main.py       create_app() factory; lifespan wires Neo4j + embedder
    routes.py     every endpoint (thin; delegates to repo/pipeline)
    runs.py       RunManager: in-memory run state + SSE fan-out
  graph/
    repository.py GraphRepository — every Cypher statement in the system
  ingest/         PDF → graph nodes
    spatial.py        floor plan → Sheet + PhysicalAsset (orchestrator)
    sheet_type.py     classify each sheet by its title block
    vector_geometry.py deterministic geometry from PyMuPDF (snap, scale, gaps, dims)
    dimensions.py     dimension-grid: printed dims grounded on their dimension lines
    schedule.py       door/window schedule → mark→size index
    raster_geometry.py OpenCV wall-mask analysis for scanned pages
    elevation.py      vertical dimensions (stair riser/tread) from elevations/sections
    vlm.py            vision agent: classifies entities on a rendered page
    ocr.py            shared RapidOCR engine (scans)
    semantic.py       codebook → RegulationClause list (parser-mode dispatch)
    clause_tree.py    parsed content → RegulationClause hierarchy
    llm_parser.py     LLM-first per-page codebook transcription (text-layer verified)
    embeddings.py     local fastembed (bge-small, 384-dim)
  link/           the link graph: every printed word connected (§8)
    text_layer.py     every line of text on a page, with font size and block
    roles.py          what each line IS (room name, tag, dimension, note, …)
    citations.py      code clause ids and sheet numbers named in text
    grid.py           the column grid and grid references ('B-C/1-2')
    definitions.py    schedule rows, keynotes and general notes → Definition
    linkers.py        deterministic linkers (containment, leaders, keys, topology…)
    evidence.py       every candidate measurement, the chosen one marked
    ai_linker.py      model-proposed links for the long tail, validator-gated
    box_index.py      uniform-grid spatial index the linkers query
    graph.py          DocumentLinks: accumulate a document's links, persist once
  agents/         review agents over the link graph (§11)
    toolkit.py        read-only, project-scoped tools; records what an agent opened
    grounding.py      the checks every agent output must pass (cites, verdicts, numbers)
    trajectory.py     an agent run as an auditable AgentRun
    runner.py         run an agent under limits; a failed run keeps its trajectory
    explainer.py      why an asset got its verdicts (+ offline composer)
    ask.py            questions about the set, answered with citations (+ offline)
    conventions.py    learn a set's tag formats as rules, behind a deterministic gate
  verify/         the pipeline and the verdict authority
    pipeline.py       run_full / ingest_pending_documents / run_verification
    code_hunter.py    retrieve governing clauses (vector search + ancestry)
    rule_extractor.py LLM → typed Constraint (validated) — the ONE interpretive LLM
    offline_extractor.py deterministic constraint extraction for offline sample mode
    checker.py        pure Python — the ONLY component that decides compliance
  config.py       environment-driven settings
  models.py       domain models (the only shapes LLMs emit / the graph stores)

frontend/src/
  app/            Next.js routes (home, project workspace)
  components/     the two-pane reviewer, inspectors, connections, explain, command palette
  lib/            HTTP client, types, verdict/asset/link/agent presentation, jumps, URL state
```

---

## 4. Domain models — the contract

`models.py` is the single source of truth for every shape that crosses a boundary
— an LLM response, an API payload, a graph write. A malformed model response is a
retry, never a corrupt graph.

**Enums**

| Enum | Values | Role |
|---|---|---|
| `AssetType` | door, fire_exit, ramp, corridor, stair, window, room, other | kind of physical object |
| `Parameter` | area_m2, clear_width, opening_height, threshold_height, maneuvering_clearance, slope, riser_height, tread_depth, landing_length | the measurable quantity a constraint governs (also the asset measurement key) |
| `Operator` | min, max, range, boolean, qualitative | how a constraint bounds the measurement |
| `VerdictType` | COMPLIES_WITH, VIOLATES, NEEDS_REVIEW | the checker's ruling |

**Models**

- **`PhysicalAsset`** — `type`, `label`, `bbox` (PDF points, top-left origin),
  `confidence`, `source` (`vector-snapped` / `raster-snapped` / `vlm-only` /
  `schedule` / `detail-referenced`), `measurements: dict[Parameter, float]`. This is
  what spatial ingestion produces and what the checker consumes.
- **`SheetReference`** — a grounded plan callout: `kind` (section/detail/elevation),
  `detail_num`, `target_sheet_number`, `bbox`, `source_asset_id`, `confidence`.
- **`Detail`** — one numbered view on a sheet (a plan, section, elevation, schedule
  or detail): `sheet_number`, `number`, `title`, `scale`, `bbox` (the area it
  occupies), `kind`, `measurements`, `notes`.
- **`DetailLink`** — an element's hop to a view: `depth` (0 = a reference on its own
  plan applies it), `kind`, `method`, `rationale`, `via` (the reference it came from)
  and `parent` (the view it was reached through).
- **`Spec`** — a fixture/finish/material spec: `code`, `category`, `description`.
- **`RegulationClause`** — `clause_id` ("404.2.3"), `title`, `hierarchy_path`
  ("Chapter 4 › 404 Doors › 404.2 Manual Doors"), `text`, `page`, `bbox`,
  `parent_clause_id`. The unit of the codebook tree.
- **`Constraint`** — `applies_to` (AssetType), `parameter`, `operator`, `value`,
  `value_high` (for range), `unit`, `summary`. The machine-checkable rule
  extracted from a clause; cached as a graph node.
- **`CheckResult`** — `verdict`, `measured` (inches, canonical), `required`
  (human string), `reason`. The checker's output; becomes the verdict edge's
  properties.
- **`RunEvent`** — `stage`, `message`, `progress`, `level`, `asset_id`. One SSE
  progress update.
- **`Annotation`** — one line of printed text on a sheet: `text`, `bbox`, `role`
  (`AnnotationRole`: title, sheet_number, title_block, scale, dimension, area, slope,
  level, room_name, room_number, opening_tag, spec_tag, keynote_tag, callout,
  grid_label, code_citation, note, schedule, legend, revision, other), the structured
  reads parsed from it (`key`, `value`, `unit`, `citations`, `refs`), `source`
  (text-layer / ocr) and `role_source` (rule / ai).
- **`Definition`** — what a tag means, read from where the set prints it: a schedule
  row (`door` / `window` / `room`, with its columns in `fields`), a `keynote`, or a
  numbered `general_note` (with `applies_to`, its scope). Specs are stored with the
  same label so a spec code resolves like any other tag.
- **`Link`** — one typed, directed edge: `kind` (`LinkKind`: ANNOTATES, MEASURES,
  KEYED_TO, DEFINED_BY, APPLIES_TO, REFERS_TO, CITES, CONNECTS, WITHIN, MENTIONS),
  `method` (`LinkMethod`: containment, leader, proximity, key-match, dimension-line,
  scope, geometry, registry, ai), `confidence`, `rationale`.
- **`MeasurementEvidence`** — one candidate value for one asset parameter: `value`,
  `source`, `confidence`, `grounded`, `chosen`, and the node it came from
  (`annotation_id` / `definition_id` / `detail_id`). Stored on the asset.
- **`AgentRun`** — an agent's trajectory: `agent` (explainer / ask / linker /
  conventions), `subject`, `model` (or `offline`), `status` (ok / failed / offline),
  `steps` (`AgentStep`: a tool call with what it found and the node ids it returned,
  a correction a validator forced, the answer), `output`, request and token counts,
  and — for an offline run standing in for an agent run that failed — its
  `fallback_reason`. AI links carry the `agent_run_id` that proposed them.
- **`Explanation`** (`summary`, `points`, `checks`; every `Cited` point carries at
  least one citation) and **`Answer`** (`sentences`, each an `AnswerSentence` with its
  own `cites`, and `found`) — agent output.
- **`RunSummary`** — `run_id`, `counts` (per verdict), `errors`.

Canonical units: lengths compare in **inches**, areas in **square metres**
(`area_m2`), slope as a **grade fraction** (rise/run).

---

## 5. Backend: API layer

### `api/main.py` — the factory
`create_app(repo, embedder)` builds the FastAPI app and stashes `repo`,
`embedder`, and a `RunManager` on `app.state`. In production the `lifespan` wires
the real Neo4j `AsyncDriver` and a fastembed embedder and calls
`repo.init_schema()`; tests pass a `FakeRepository`/`FakeEmbedder` instead. This
factory is the primary test seam.

### `api/routes.py` — the HTTP surface
Thin handlers; each delegates to the repository or the pipeline. Project ids are
regex-validated (they become directory names) and upload paths are confined to the
data dir.

| Method & path | Purpose |
|---|---|
| `GET /projects` | list projects + document counts |
| `POST /projects` | create empty project |
| `POST /projects/sample?variant=` | seed a bundled sample: `door-audit` (one plan) or `drawing-set` (four linked sheets) |
| `DELETE /projects/{id}` | cascade-delete graph, evict runs, remove files |
| `POST /projects/{id}/documents?kind=` | upload a floorplan/codebook PDF |
| `DELETE /documents/{id}` | delete one document (cascades) |
| `POST /projects/{id}/verify` | start a background run → `run_id` |
| `GET /runs/{run_id}/events` | **SSE** stream of `RunEvent`s (history + live) |
| `GET /projects/{id}/results?run_id=` | sheets/assets/clauses/verdicts for a run |
| `GET /documents/{id}/pdf` | serve original PDF for the viewer |
| `PATCH /documents/{id}/scale` | set a manual drawing scale (overrides detection) |
| `POST /documents/{id}/reingest` | re-read a floor plan on the next run — for a drawing ingested before its text layer existed (codebooks are refused) |
| `GET /sheets/{id}/annotations` | the sheet's text layer, each annotation with its links in and out |
| `GET /assets/{id}/context` | an asset's evidence (resolved to source nodes), links, detail chain, sheet references, cited clauses, and the parameters whose strong sources disagree |
| `GET /annotations/{id}` | one annotation with its resolved links |
| `GET /details/{id}` | one drawing view: the elements it applies to (each hop's depth, method, reason and source), the references that name it, the views it calls out and is called out from, and the notes printed inside it |
| `GET /projects/{id}/search?q=&limit=` | hybrid keyword + semantic search over assets, text, definitions, sheets and clauses (`q` ≤ 500 characters; the full-text side reads its first 32 distinct words) |
| `POST /assets/{id}/explain?refresh=` | why an asset got its verdicts, every point cited (node refs); cached per verification run |
| `POST /projects/{id}/ask` | a question about the set (≤ 500 chars), answered sentence by sentence, each with its citations (node refs) |
| `GET /agent-runs/{id}` | one agent run's trajectory: steps, model, usage |

### `api/runs.py` — `RunManager`
Holds in-memory run state with a cap + TTL eviction. Each run buffers its
`RunEvent` history and a set of live subscribers. `subscribe(run_id)` **replays
the full history first**, then yields live events — so a client that connects late
(or reconnects) still sees the whole run. `drop_project` evicts a deleted
project's runs. Purely in-memory: run *events* are ephemeral; run *verdicts* live
in the graph.

---

## 6. Backend: the graph

### `graph/repository.py` — `GraphRepository`
**Every Cypher statement in the system lives here**, all parameterized. Nothing
else in the codebase talks to Neo4j.

**Schema** (`init_schema` creates constraints + the native vector index):

```
(:Project)-[:HAS_DOCUMENT]->(:Document)-[:HAS_SHEET]->(:Sheet)-[:CONTAINS]->(:PhysicalAsset)
(:Document)-[:HAS_CLAUSE]->(:Regulation)-[:PARENT_OF]->(:Regulation)   // clause hierarchy
(:Regulation)-[:DEFINES]->(:Constraint)                                // cached extraction
(:PhysicalAsset)-[:COMPLIES_WITH|VIOLATES|NEEDS_REVIEW {run_id, measured, required, reason}]->(:Regulation)
(:PhysicalAsset)-[:REFERENCES {kind, detail_num}]->(:Sheet)            // plan callout → target sheet
(:Sheet)-[:HAS_DETAIL]->(:Detail)<-[:DETAILED_BY {kind, depth, method, rationale, via, parent}]-(:PhysicalAsset)
(:Detail)-[:SEE_ALSO]->(:Detail)                                       // a view → the views it calls out
(:Document)-[:HAS_SPEC]->(:Spec)<-[:SPECIFIED_BY]-(:PhysicalAsset)     // fixture/finish specs
(:Sheet)-[:HAS_ANNOTATION]->(:Annotation)                              // every printed text line
(:Document)-[:HAS_DEFINITION]->(:Definition)                           // schedule rows, keynotes, notes
(a)-[:ANNOTATES|MEASURES|KEYED_TO|DEFINED_BY|APPLIES_TO|REFERS_TO|
     CITES|CONNECTS|WITHIN|MENTIONS {method, confidence, rationale, agent_run_id}]->(b) // the link graph (§8)
(:Project)-[:HAS_AGENT_RUN]->(:AgentRun)                               // agent trajectories (§11)
(:PhysicalAsset)-[:EXPLAINED_BY {verification_run}]->(:AgentRun)       // the explanation cache
```

Vector indexes cover clause, definition and annotation embeddings (annotations are
embedded only where they carry words worth searching: notes, titles, room names,
legends, citations, revisions); a
full-text index (`planlint_text`) covers text, keys, labels, titles, sheet numbers
and clause ids across five labels.

**Method groups**
- Projects/documents: `create_project`, `get_project`, `delete_project`,
  `list_projects`, `create_document`, `get_documents`, `delete_document`,
  `reset_document_ingestion` (clears a floor plan's sheets, assets, text layer and
  definitions so the next run re-ingests it cleanly), `set_document_manual_scale`
  (a reset plus the scale), `mark_ingested`.
- Sheets/assets: `create_sheet` (stores `sheet_number`/`title`), `set_sheet_scale`,
  `get_sheet`, `upsert_assets`, `update_asset_measurements` (detail-harvest enrich),
  `get_assets`.
- Cross-sheet: `save_references` (asset→sheet), `save_details` (every view, each
  element's hops into them, and the `SEE_ALSO` calls between views), `save_specs`
  (asset→fixture/finish spec). `results_payload` returns all three per asset
  alongside verdicts; `detail_context` reads one view with everything around it.
  `Detail`/`Spec` are in `init_schema` + delete cascades.
- Clauses: `upsert_clauses` (writes the tree + embeddings), `get_clauses`,
  `vector_search` (native vector index over clause embeddings), `ancestors`
  (walk `PARENT_OF` up).
- Constraints (**the cache**): `get_constraints`, `save_constraints`,
  `mark_constraints_extracted`, `constraints_extracted`.
- Verdicts/results: `write_verdict`, `latest_run_id`, `results_payload` (each
  asset also carries `grid_ref`, `link_count` and its `evidence`; annotations stay
  out of the results payload).
- Link graph: `save_annotations`, `save_definitions`, `save_links` (MERGE per
  kind × source label × target label, each from a closed set), `link_citations`
  (`CITES` by exact clause id), and the readers `get_sheet_annotations`,
  `annotation_context`, `asset_context`, `asset_search_context`, `clauses_by_ids`.
- Search: `search` fuses the full-text index with project-scoped vector similarity
  by reciprocal-rank fusion (`fuse_ranked`, k = 60).
- Agents: `node_projects` (how tools refuse another project's ids), `nodes_by_ids`
  (citations as node refs), `asset_verdicts` (the latest run's, per asset),
  `definition_context`, `save_agent_run` / `get_agent_run`, `link_explanation` /
  `cached_explanation`, `set_document_conventions`.
- Deletes run per label in batched transactions (`CALL (n) { DETACH DELETE n } IN
  TRANSACTIONS`), so a project with tens of thousands of annotations deletes without
  one giant cartesian match.

**Vector ranking is project-scoped and exact.** `vector_search` and `search` rank
only the project's own nodes by `vector.similarity.cosine` rather than taking a
global approximate top-k and filtering it — another project's identical clauses would
otherwise crowd this project's out of the candidate list.

**Two design properties to keep:**
- **Idempotent runs.** `write_verdict` MERGEs on `(asset, regulation, run_id)`, so
  re-running is safe and prior runs remain as queryable audit history.
- **The graph is the cache.** `constraints_extracted` + `get_constraints` mean a
  re-verification against an unchanged codebook re-runs **zero** LLM extractions —
  the expensive step happens once per clause, ever.

---

## 7. Backend: spatial ingestion

Turns a (possibly multi-sheet) floor-plan PDF into `PhysicalAsset` nodes. This is
the largest and most heuristic subsystem — and where the honest limitations live.

### `ingest/spatial.py` — the orchestrator
`ingest_floorplan(pdf, document, repo, model, emit)`:
1. **Document-level pass first**: classify every page once (`_classify_sheet` →
   `sheet_type.py`, with the VLM/OCR fallback below for no-text pages), then
   build one **schedule index** (`schedule.parse_schedule_index`) merged across all
   schedule sheets, so an opening's callout can be joined to its size regardless of
   which sheet the schedule is on.
2. **Per page** (`process_page`, isolated in try/except): route by sheet type —
   floor plans/`OTHER` run the plan detector, `SCHEDULE` sheets feed only the
   mark→size index (no standalone assets — a schedule row has no location on a
   plan), elevations/sections run the vertical-dimension detector, and skip-types
   (foundation, roof, RCP/electrical, detail, cover) are recorded but not linted.
3. **Per detected entity** (vector path): snap the box to geometry, then resolve
   its measurements by a strict **precedence** (see §12), attach `source` +
   `confidence`, and keep the asset only if it carries something checkable. Plan
   reference callouts and fixture/finish codes are detected here and bound to the
   nearest asset.
4. **Cross-sheet pass** (after every sheet exists): ground each reference against
   the sheet registry, then for each localize the specific detail it names and
   harvest that detail's region back onto the asset (see the cross-sheet modules
   below). Persist references, details, and specs.

Key helpers here: `_resolve_mark` / `_resolve_callout` (join an opening to a
schedule mark — VLM read, else nearest matching callout label, kind-restricted +
proximity-bound), `_extent_axis`, `_printed_area_present` (ground a room's area
against the text layer), `_analyze_page` (PyMuPDF primitives/labels + render).

### `ingest/sheet_type.py`
**Title-driven** classification. Reads the largest title-tier text lines (a drawing
title is typeset larger than the callouts that mention other sheets) and maps them
to a `SheetType`. A schedule or RCP/electrical title wins over a plain majority vote
(so `…ELECTRICAL PLAN` routes to skip, not the plan detector; `ELEC` is recognized).
A **flattened or scanned page has no text layer**, so classification falls back — in
`spatial._classify_sheet` — to the **vision model** when one is available (fast, no
OCR dependency, reads the whole layout via `vlm.classify_sheet_page`), else **OCR**
offline (`title_lines_from_ocr`), else `OTHER`. This is what stops the plan detector
from running on an elevation, RCP or detail sheet.

### `ingest/vector_geometry.py`
Pure math over PyMuPDF primitives — no LLM. The deterministic backbone:
- `extract_primitives` → line segments + text labels; `parse_scale` (real
  inches-per-point from `1/4" = 1'-0"` etc.).
- `parse_dimension_label` — reads a CAD dimension, and **rejects numbers embedded
  in structural/material notes** (`2X12 JOISTS @ 16" OC`).
- `snap_box` / `snap_room_box` — snap a VLM box to the real primitives. A room's
  edges move to the bounding wall runs, judged by **coverage of the room's extent**
  (a doorway at the room's centre no longer defeats the snap) and refined onto the
  room-facing **inner** face via the corners where perpendicular walls meet;
  text-terminated segments are excluded so boxes hug walls, not annotation.
- `build_wall_runs` + `classify_opening_vector` — grade a claimed opening against
  the wall geometry, tri-state: `snapped` (real flanked gap), `refuted`
  (hatching/fill occupies it → dropped), `unknown` (keep for review). The snapped
  gap must be corroborated (comparable to the VLM box, and plausible in real
  inches given the scale) so a door can't swallow a whole wall; box thickness comes
  from the paired wall faces, and a box that landed beside the opening is
  repositioned onto a single unambiguous nearby gap.
- `measure_asset` — a nearby dimension label, else the longest interior segment ×
  scale (openings only). `parse_slope_label` — ramp grade. `find_scale_text` — the
  sheet's scale: the first line that names SCALE *and* parses as one, so a "DO NOT
  SCALE DRAWINGS" note never hides it.

### `ingest/dimensions.py`
The **dimension grid**. `build_dimension_grid` binds each dimension text to the
axis-aligned dimension line it sits on, and keeps it **only when `value ≈ span ×
scale`** — the geometry-grounds-the-number seam. `measure_span` then attributes a
dimension to the asset whose extent its span brackets (a room's outside dimension
line lands on the room). Axis-aligned single-span only; chained sums are the
deferred follow-up. `bind_metric_dimensions` binds bare millimetre figures ("3600" —
metric drafting prints no unit) the same way, the line also running past the figure,
so the text layer reads them as dimensions rather than room numbers; measurement
itself still keys off unit-bearing text.

### `ingest/schedule.py`
`parse_schedule_index(page)` builds a **mark→`OpeningSpec`** index from a schedule
— covering both a **ruled table** PyMuPDF recovers (`_index_rows`, testable without
table detection) and one drawn as **positioned text** (real CAD schedules are
line-art `find_tables` can't recover): the text scan tracks the current
`DOOR SCHEDULE` / `WINDOW SCHEDULE` section, and for each row reads the size
(`parse_size` → `W×H`) and the mark just left of it. The index is the schedule's
only output — it is joined to a real plan opening by callout, never emitted as a
standalone (locationless) asset.

### `ingest/raster_geometry.py`
For scanned pages: OpenCV wall-mask analysis (the wall-opening kernel is capped,
`_MAX_OPEN_PX`, so a thin interior partition isn't erased with the noise). A room box
is **reconciled per edge** (`reconcile_room_box`): the flood-filled interior and the
VLM box are combined edge by edge, keeping whichever a wall backs in the mask (fill
where it stopped at a wall, VLM where the fill floated in open space through a
doorway), and the fill supplies the interior area. Opening widths are snapped against
pixels, and printed vs. computed area is cross-checked (`area_agreement`,
`fill_area_to_m2`). The weakest path — no dimension grid, no schedule text.

### `ingest/elevation.py`
`detect_elevation_page` reads the **vertical** dimensions a plan can't show (stair
riser/tread). The model cites only dimensions printed on the sheet; each is
verified against the page text layer and parsed to inches — never estimated.

### `ingest/vlm.py`
The vision agent (Pydantic AI, temperature 0, `retries=2`, box output-validator).
`VlmEntity` carries `entity_type`, `name`, `floor_area_m2`, `mark` (the schedule
callout), `box`. `detect_page` classifies entities on a rendered page;
`detect_from_labels` is the offline stand-in that reads CAD text labels.
**The VLM never returns a measurement** — only classification, a name, a printed
area, and a callout mark.

### `ingest/ocr.py`
One process-wide RapidOCR engine, reused by both scanned floor-plan labels and the
codebook LLM parser's scan-verification. Degrades to empty results when RapidOCR
(shipped with the `docling` extra) is unavailable.

### Cross-sheet linking (`sheet_index`, `references`, `details`, `harvest`, `specs`)
Read the set as a connected whole rather than one page in isolation:
- `ingest/sheet_index.py` — `parse_sheet_index` reads the cover's `number → title`
  list; the registry is built primarily from each page's own title-block number
  (`sheet_type.resolve_sheet_number`), with the cover index as a supplement.
- `ingest/references.py` — `ground_reference` accepts a plan callout (`1/A3.0`) only
  when its target is corroborated by the text layer and/or the sheet registry;
  `nearest_asset` binds it to the plan asset it sits on.
- `link/views.py` — `views_on_page` finds every numbered view on a sheet from its
  title bar (the number in its bubble, the title beside it, the rule under it, the
  scale below), deterministically: the view occupies the area above its bar, up to
  the bar above it in the same column or the drawing frame. Every view becomes a
  `Detail` node before any page is linked, so references land on the exact view.
- `ingest/details.py` — `detect_details` (VLM, mirrors `elevation.py`) boxes a
  numbered detail on a referenced sheet whose views carry no title bar; its number is
  grounded against the callout.
- `ingest/resolver.py` — `resolve_reference_chain` follows each element's references
  into views and the views those call out (title-bar views used as found, the rest
  located by vision), harvesting grounded dimensions; between known views it follows
  only finer parts (`link.applies.draws_part_of`). Seeds are the references that
  point at one element — never a section, elevation, outline or typical binding, and
  never an AI placement.
- `ingest/harvest.py` — `harvest_measurements` reads dimensions **scoped to a
  detail's region** (via the dimension grid), so a multi-detail sheet isn't
  ambiguous; the value is attributed to the referring asset (`detail-referenced`
  provenance) only when unambiguous — else the asset stays `NEEDS_REVIEW`.
- `ingest/specs.py` — `parse_spec_index` + `detect_spec_codes` join fixture/finish
  codes (`X-40`, `F-60`) printed on a plan to their schedule entry, grounded against
  the parsed index.

---

## 8. Backend: the link graph

An engineer reading a drawing set never reads a door in isolation: its tag keys a
schedule row, a general note scopes "all doors", a leader ties a note to it, a
dimension line measures it, a callout sends you to the detail that draws it, and a
note cites the code section that governs it. The link graph stores all of that.
**Every line of printed text on every sheet becomes an `Annotation`, and every link
between text, elements, definitions, sheets, details and clauses is a typed edge
carrying the method that established it, a confidence and a one-line rationale.**

The graph feeds three consumers, none of which is allowed to turn a link into a
verdict:
- **the reviewer** — the canvas text layer, the Connections panel, search and jumps;
- **clause retrieval** — clauses the drawing cites for an asset are retrieved first,
  and the asset's linked context steers the rest (§10, `code_hunter`);
- **the checker** — every candidate value for a measurement is kept as evidence,
  and strong sources that disagree send the asset to review (§12).

### Nodes and edges

| Edge | From → to | Meaning |
|---|---|---|
| `ANNOTATES` | Annotation → PhysicalAsset | text that labels or describes the element |
| `MEASURES` | Annotation → PhysicalAsset | a dimension/area/slope that grounds one of its measurements |
| `KEYED_TO` | Annotation → Definition | a tag → the schedule row, keynote or spec it keys |
| `DEFINED_BY` | PhysicalAsset → Definition | the element's own definition, via its tag |
| `APPLIES_TO` | Definition / Annotation → PhysicalAsset | a general note or keynote → the elements it governs; a reference → the elements its view applies to |
| `REFERS_TO` | Annotation → Sheet / Detail | a callout or note → the exact view it names ('3/A4.0', on any sheet including its own), else the sheet |
| `CITES` | Annotation / Definition → Regulation | a clause id printed in the text (exact match) |
| `CONNECTS` | PhysicalAsset → PhysicalAsset | an opening → a space it opens into |
| `WITHIN` | PhysicalAsset → PhysicalAsset, Annotation → Detail | an element → the space that contains it; text → the view it is printed in |
| `MENTIONS` | Annotation → PhysicalAsset / Definition | text that names an element or definition outright |

Both `LinkKind` and the node labels a link may join are closed sets, so they are the
only values ever interpolated into Cypher.

### How it is built (`link/*`, wired in `ingest/spatial.py`)

Per page, during spatial ingestion (`DocumentLinks.add_page` receives a
`PageArtifacts`: text runs, assets with finalized evidence, primitives):
1. **Text runs** (`text_layer.extract_text_runs`) — every line with its font size
   and block; offline and scanned pages fall back to labels/OCR (`runs_from_labels`).
2. **Roles** (`roles.build_annotations`) — what each line is, from the sheet type,
   font tier, the schedule/spec/keynote vocabularies, the grid and the spaces it
   sits in. Values are parsed only from the text itself (`key`, `value`, `unit`,
   `citations`, `refs`); a role the rules can't decide stays `other`. The sheet's own
   titles are titles before any measure rule ("LEVEL 2 FLOOR PLAN" names a drawing,
   not a datum); `scale` needs a scale statement (a ratio, SCALE with its value, a
   graphic scale, NTS), so "DO NOT SCALE DRAWINGS" is a note; a bare figure bound to
   its dimension line is a dimension before the room-number rule can claim it.
3. **Grid** (`grid.detect_grid`) — grid bubbles and their lines; each asset gets a
   `grid_ref` (`B-C/1-2`).
4. **Definitions** (`definitions.parse_schedule_definitions`,
   `parse_note_definitions`) — schedule rows keyed by their first column (tables
   bounded by neighbouring titles), keynotes and numbered general notes with their
   scope (`note_scope`: "ALL DOORS" → doors).
5. **Linkers** (`link/linkers.py`, run by `add_page`) — containment and proximity
   (`link_identity`: a label printed inside its element names only that element,
   never a same-named neighbour; one beside it names the nearest), tag keys (`link_tags`), drawn leaders traced to the element
   they touch (`leader_tips`, `link_leaders`), callouts and sheet mentions against
   the sheet registry (`link_references`, `link_mentions`), plan topology — which
   spaces an opening joins and which space holds an element (`link_topology`).

Per document, once every node exists (`DocumentLinks.finish` / `persist`): general
notes apply to every element of their scope across all sheets; references link to the
views the cross-sheet resolver located by vision (`add_details`); the AI linker reads
what the rules left unlinked (`ai_link`); every element's reach into the set's views
is walked (`view_hops`, below); prose annotations and definitions are embedded for
search; everything is persisted and deduplicated (`dedupe_links` keeps the most
confident link per source, target and kind).

### Views: from a reference to the part (`link/views.py`, `link/applies.py`)

A callout names *which* view; where it is drawn says *what for*. Each plan page binds
its references to the elements they mark (`bind_page`, run by `add_page`):
- a **section** is its bubble drawn at both ends of the cut line → every element the
  line crosses ("section 1/A3.1 cuts through it");
- an **exterior elevation**'s marker faces one side of the building → the openings in
  that face (in a wall parallel to it, in the building's outer band on that side,
  with no room beyond them) and what stands between the face and the marker; an
  **interior elevation**'s marker → the room it stands in;
- a bubble on a **dashed outline** → what the outline encloses (`dashed_outlines`
  rebuilds outlines from the separate short strokes CAD exports draw a dashed line
  with, pruning lines with a loose end);
- any other reference — a lone bubble, a "SEE 3/A1.7" note → the element its leader
  ends on or its text names, else the one it is written in, else the nearest.

Each binding becomes an `APPLIES_TO` link from the reference to the element, and a
bubble placed by its geometry loses its "beside it" link (and seeds no harvest). A
view no reference names is a **typical detail** (`typical_hops`): it applies to every
element its title fits — "WINDOW DETAIL @ HEAD & SILL" to every window, "EXTERIOR
DOOR DETAIL" to every door in a face of the building — like a general note's scope.
References the rules could not place are bound where the AI linker put them, as
context only. `follow_views` then walks into the views each reached view calls out
(`view_calls`: the references printed inside it): only finer, partial views (a finer
scale, or the same scale on a sheet of several views — never back up to a coarser
drawing or across to a sheet-filling one), at most three hops. From a view many
elements share (a section, an elevation, an outline, a typical detail) a called-out
view reaches an element only when its title names it (`title_namer`: its kind's
words or its room's whole name; EXTERIOR/INTERIOR by the building face; a named kind
of space must be beside it on a shared edge), and not when another element's own
reference already claims it, unless it is typical. Every hop is saved as
`DETAILED_BY {depth, method, rationale, via, parent}`.

### Method → confidence

| `method` | confidence | established by |
|---|---|---|
| `key-match`, `dimension-line` | 0.95 | the same mark/key printed in both places; a dimension bound to its line |
| `containment`, `leader`, `registry` | 0.90 | printed inside the element; a drawn leader; the sheet index |
| `geometry` | 0.85 | plan topology (wall gaps, containment of elements in spaces); a view's cut, face or outline |
| `proximity`, `scope` | 0.80 | printed beside it; a general note's stated scope, a typical detail's title |
| `ai` | 0.70 | proposed by the text model and accepted by the validator |
| mentions | 0.70 | text that names an element outright |

### The AI linker (`link/ai_linker.py`, real mode only)

Rules place most text. What is left is prose an engineer connects by reading the
sheet ("TEMPERED GLAZING", "PROVIDE BLOCKING FOR GRAB BARS"). Per plan sheet, in
chunks of notes, a tool-using agent gets only the notes to place and looks around
each one: `elements_near`, `elements_named`, `leader_targets`, `definitions_named`,
`text_near`. It proposes `ANNOTATES` / `MENTIONS` links (and may re-label text the
rules left as `other`, never into a role the rules own). The output validator
accepts a proposal only when the target came back from one of those tools *and* the
drawing corroborates it the way a person would cite — the note sits near the
element, names it (a whole token shared with its label or key), or a drawn leader
joins them — and bounces the rest with `ModelRetry`. Accepted links are `method=ai`
at 0.7, shown dashed with their rationale and the agent run that proposed them, and
feed search, the Connections panel and retrieval — **never a measurement, never a
verdict**. Each chunk's run (failed ones too) is persisted with the link graph.
`PLANLINT_AI_LINKING=0` turns it off.

### Search (`repository.search`)

A full-text query (each word escaped, plain words prefix-matched, the whole phrase
boosted) and a project-scoped vector query over annotation, definition and clause
embeddings, fused by reciprocal rank (k = 60). An exact mark ("D3") and a paraphrase
("fire rated doors") both land; each hit says whether it matched by keyword, by
meaning, or both.

### Invariants
- A link never carries a number into the checker: measurements come only from the
  grounded precedence (§12), and `MeasurementEvidence` records where each came from.
- A citation links only to a clause with exactly that id in the project's codebooks;
  a citation to a code that isn't loaded links to nothing, and the reviewer is told.
- Re-ingesting a document (after a manual scale) first clears its sheets, assets
  (with their verdict edges), annotations, details and definitions, so the link graph
  is rebuilt clean rather than duplicated.

---

## 9. Backend: semantic ingestion

Turns a codebook PDF into a `RegulationClause` hierarchy.

### `ingest/semantic.py`
`resolve_parser_mode(configured, vision_model)` picks the parser: **`auto` is
LLM-first** when a vision key is present (one-time cost, the graph caches clauses),
else Docling if installed, else the simple regex parser. `parse_codebook_isolated`
runs Docling in short-lived, serialized worker subprocesses (its parse backend
commits ~2 GB/page, so conversion is chunked and isolated).

### `ingest/llm_parser.py`
The LLM-first path. A **per-page router**: clean single-column, table-free pages
are parsed straight from the text layer (no VLM call); the rest are VLM-transcribed
to markdown and **verified against the PDF's own text layer** (or OCR for scans) —
a coarse token-recall floor **and** an exact dimension cross-check (a flipped
`32"→36"` is bounced), retried, then on failure the page falls back to its text
layer and is flagged. One bad page never aborts the parse. Returns
`(clauses, unverified_count, failed_pages)`.

### `ingest/clause_tree.py`
`build_clause_tree_from_structure` derives hierarchy purely from clause-id dotted
prefixes (`404.2.3` → parent `404.2`), with a heading-depth fallback for
unnumbered/outline headings. `StructuredItem` is the neutral shape all parser
paths feed into. TOC/index/running-head furniture is dropped.

### `ingest/embeddings.py`
Local `fastembed` ONNX **bge-small** (384-dim). No API key, no cost, deterministic
— the same embedder used at ingest (clause vectors) and query (Code Hunter).

---

## 10. Backend: verification

### `verify/pipeline.py`
- `run_full` — the API entry point: ingest anything pending, then verify, emitting
  a `done`/`error` event.
- `ingest_pending_documents` — lazy ingestion; offloads sync CPU-bound work
  (PDF parse, embed) via `asyncio.to_thread` so the event loop (and the run's own
  SSE stream) stays live.
- `run_verification` — the loop: for each asset, `hunt` → `_constraints_for` →
  `check` → `write_verdict`. **Per-asset `try/except`**: an error records a
  `NEEDS_REVIEW` fallback verdict and continues. A constraint governing this
  asset's type but not verdictable writes an explicit `NEEDS_REVIEW`; one governing
  a *different* type writes no edge (a door-width rule never tags a window). The
  fallback `NEEDS_REVIEW` fires only when the retrieved clauses yield no
  machine-checkable constraint at all — never a silent gap.
- `_constraints_for` — the cache gate: `constraints_extracted?` → return cached,
  else extract (real or offline stand-in) → `save_constraints` + `mark_constraints_extracted`.

### `verify/code_hunter.py`
`hunt(asset, project_id, repo, embedder, k, context)` — deterministic retrieval.
Clauses the drawing explicitly cites for the asset (`CITES` from its text, notes and
schedule row, via `asset_search_context`) come first at score 1.0; then the asset's
type, measurements and linked context (the spaces it serves, its schedule row, the
notes that govern it — never its own label or a dimension) are embedded as the query
for project-scoped `vector_search`. Each hit is expanded with its **full ancestral
chain** (`ancestors`) so the extractor sees a clause in the context of its
Chapter/Section. No LLM here.

### `verify/rule_extractor.py`
`extract_constraints(clause, ancestors, text_model)` — **the one place an LLM
interprets legal text**. Pydantic AI turns clause prose into typed `Constraint`s,
guarded by **output validators** that bounce implausible values back via
`ModelRetry` (e.g. a slope outside a plausible range) before anything enters the
graph.

### `verify/offline_extractor.py`
`offline_extract(clause)` — deterministic regex extraction used when
`PLANLINT_OFFLINE_SAMPLE=1`, so the sample verifies fully offline.

### `verify/checker.py` — the verdict authority
**Pure Python, the only component that decides compliance.** No LLM performs
arithmetic or renders judgment here.
- `to_inches` / `to_square_metres` — normalize a constraint's value to canonical
  units before comparison.
- `check(asset, constraint)` — dispatches by parameter (`_check_area`,
  `_check_slope`, and the generic length path) and by operator (min/max/range).
  Returns `COMPLIES_WITH` / `VIOLATES` with `measured` + `required`, or
  `NEEDS_REVIEW` (`_review`) when the asset lacks the measurement, the scale was
  never found, or the clause is qualitative. Returns `None` when the constraint
  doesn't apply to this asset at all (no edge written).

---

## 11. Backend: review agents

The link graph turns a drawing set into something an agent can navigate: open an
element, follow its links, read the clause it cites. The review agents do the
open-ended reading a reviewer does — while everything that must be reproducible
stays deterministic. **No agent writes a verdict, a measurement, evidence or a
constraint, and no agent may even *claim* a verdict the checker didn't reach.**

### Toolkit (`agents/toolkit.py`)

`SetTools` is an agent run's deps: the repository, the project, the embedder and a
`Recorder`. Every tool is read-only and project-scoped — a node's project is checked
(`node_projects`) before it is opened, so an id a model guessed, or one from another
project, reads as "not in this project".

| tool | returns |
|---|---|
| `search_set(query, limit)` | hybrid search hits (id, kind, title, snippet, how matched) |
| `open_asset(asset_id)` | measurements, every reading behind them (which one the checker used), the checker's latest verdicts with reasons, disagreements, links, details, references, cited clauses |
| `open_text(annotation_id)` | the text, its role and parsed value, its links |
| `open_clause(regulation_id)` | clause id, title, hierarchy, text, ancestors |
| `open_definition(definition_id)` | a schedule row's fields, a note's text and scope, its links |
| `open_view(detail_id)` | a drawing view (section, elevation, detail): the elements it applies to and why, the callouts naming it, the views it calls out, the notes printed inside it |

The recorder logs each call by tool-call id (tool, arguments, a one-line summary,
the node ids returned) and accumulates what the agent has *seen* (citations must come
from it), the text it *read* (numbers must appear in it), and per asset the verdicts
it may speak to.

### Grounding (`agents/grounding.py`)

Every agent's output validator runs the same deterministic checks, and bounces the
output with the reasons (`ModelRetry`):
- **cite only what you opened** (`unseen`);
- **claim no verdict the checker didn't reach** (`verdict_claims`, negation-aware:
  "does not comply" is a violation claim). The allowed set is the stored verdicts plus
  any the checker discussed in its own reasons (`allowed_claims`) — a cross-source
  review names both sides' outcomes, and an explanation may echo them. It is held
  per element: an answer's sentence may state only what the checker reached for every
  element that sentence cites or names, so one opened element's verdict is never
  pinned on another;
- **state no magnitude nothing you opened contains** (`ungrounded_numbers`), in any
  notation: feet-inches, inches, mm, m, m², ft², ratios and percentages are converted
  before comparison (2'-6" is 30 in; 815 mm is 32 in); bare numbers — clause ids,
  tags, counts — are never treated as magnitudes.

### Runs (`agents/runner.py`, `agents/trajectory.py`)

`run_agent` runs an agent at temperature 0 under its usage limits and captures its
messages even when it fails; `build_run` turns the recorder's calls (in the order
the model asked) and the run's retry prompts into an `AgentRun`. A failure raises
`AgentFailed` carrying the partial trajectory, so callers store it and answer
another way; its reason is read from the provider's HTTP status (never its text) and
its `kind` says whether the provider failed or the run itself went wrong (output
that kept failing its checks, a limit, an unexpected error). A provider failure
pauses that model (`ModelBreaker`): 30 s, doubling with each consecutive failure up
to 15 min; the first call after a pause is a probe and a completed run lifts it.
While paused, `run_agent` raises `AgentPaused` without calling the model and no run
is stored. `offline_run` records a deterministic composer's reads the same way.

### Explainer (`agents/explainer.py`)

Opens the asset first (enforced), then whatever helps; writes a summary, up to six
cited points and up to three checks for the drawing. Cached per (asset, latest
verification run) as an `EXPLAINED_BY` edge to the run. An offline explanation
written for want of a model (offline mode, agents off, the model paused) is rewritten
once the model can be tried; one written because the explainer's own run failed
keeps that reason (`fallback_reason`) and stands until explained again, so a failing
model is not re-run on every request. `explain_offline` composes the same shape with
no model — the checker's reasons, the readings behind each measurement, a check for
every disagreement ("Confirm D4's clear width: the schedule says 36 in, the label
beside it says 30 in") — and holds itself to the same grounding rules.

### Ask (`agents/ask.py`)

A single-turn question: the agent searches, opens what the hits point to, and answers
in one to four sentences, each citing what it rests on. A compliance claim must be
backed by a verdict on an element the agent opened — the element that sentence cites
or names (a name several opened elements share holds if one of them reached it) — so
"does D2 comply?" is answered by reporting the checker, a verdict about no opened
element is bounced, and two elements' different verdicts take two sentences.
`found=false` ("the drawings don't say") is accepted as honest. Offline, the
answer is the closest search matches — said as matches — after the question's
punctuation and question words are dropped. Every ask is stored as a run.

### Convention learner (`agents/conventions.py`)

Once per floor plan (real mode), after definitions are parsed and before roles are
classified, an agent reads a bounded sample of the set's text — schedule keys, the
headings it prints, up to 300 short text runs from the plans — and proposes the
office's door/window tag and room-number formats as regular expressions, and its
note headings. It emits rules, never classifications. `validate_conventions` keeps
only what the same sample bears out: ≤ 60 characters, compiling, no nested
quantifiers, backreferences or lookarounds, not matching empty text; examples copied
from the drawing; at least three matches but no more than 40% of the text; nothing
that reads as a dimension, scale, slope, sheet number or grid key; a tag pattern
fitting at least one schedule key; a heading that is a whole line and names notes.
The gate's reasons go back to the model while it has retries; the final answer is
filtered, not bounced. Every floor-plan ingestion records on the `Document` the
conventions it used, with the learner's run (cleared when nothing was learned, the
learner failed or was off). Accepted conventions slot into `link/roles.py` right
after the built-in rule they extend (so a set the built-ins read is classified as
before), and learned headings re-read the notes.

### Limits and settings

Explain and ask: 8 requests, 16 tool calls per run; a linker chunk: 12 and 24; the
convention learner: 4 requests. `PLANLINT_AGENTS` (default on) gates explain, ask and
the convention learner in real mode; `PLANLINT_AGENT_MODEL` picks their model (empty:
the text model). Offline mode, or agents off, answers with the deterministic composers.

---

## 12. The deterministic seam in detail

This is the part to protect. Two things make a PlanLint verdict trustworthy:
**(a)** every measurement is grounded before it can be checked, and **(b)** the
checker — not a model — compares.

### Opening clear-width precedence (highest → lowest)
1. **Schedule join** (`source="schedule"`) — the opening's callout mark → schedule
   size. A printed spec keyed by the plan tag.
2. **Dimension grid** — a printed dimension validated `value ≈ span × scale`.
3. **Nearby dimension label** — a clean CAD dimension within range (notes rejected).
4. **Wall-gap width** — the snapped flanked gap × scale.
5. **Longest interior segment × scale** — last-resort geometry (openings only).
6. **Nothing matched** → no measurement → the checker returns `NEEDS_REVIEW`.

### Room area
Grid width×depth, **or** a genuinely printed area verified against the text layer
(`_printed_area_present`), **or** raster-fill-confirmed. The VLM's bare
`floor_area_m2` is **dropped** when the sheet prints no matching area (residential
plans print none) — a hallucinated area never enters the graph. A room **never**
takes a clear width from the longest-segment heuristic (that's opening-only).

### Provenance → confidence
| `source` | confidence | meaning |
|---|---|---|
| `schedule` | 0.95 | joined to a printed schedule size |
| `vector-snapped` | 0.95 | box snapped to real CAD geometry |
| `detail-referenced` | 0.90 | dimension harvested from the referenced detail/section |
| `raster-snapped` | 0.80 | box snapped to pixel wall-mask |
| `vlm-only` | 0.60 | model box, unconfirmed by geometry |

### Measurement evidence and the cross-source rule
The precedence picks one value, but the values it passed over are evidence too.
`link/evidence.py` records **every candidate** for every parameter
(`MeasurementEvidence`: value, source, confidence, grounded, the node it came from)
and marks the chosen one (matched within the step its value was rounded to, so a
rival 1:10 slope never passes for the chosen 1:12). The checker then refuses a clean verdict when the drawing
disagrees with itself: if any **grounded** rival with confidence **≥ 0.85**
(`CROSS_CHECK_MIN_CONFIDENCE`) would flip the verdict, the result is `NEEDS_REVIEW`
("Sources disagree on clear width: schedule 36 in (complies) vs label 30 in
(violates) — resolve the drawing before relying on this check"). Rivals that agree
on the verdict, or heuristic sources (segment length, 0.6), never block it. The
sample drawing set's door D4 exercises this: scheduled at 3'-0", drawn and
dimensioned at 2'-6".

### Grounding validations (the "earn the right to be checked" gates)
- Dimension text trusted only if it matches its line length × scale.
- Transcribed codebook dimensions cross-checked against the page text layer.
- Structural-note numbers (`… @ 16" OC`) never read as widths.
- Opening claims *refuted* when hatching/fill occupies the gap.

---

## 13. Frontend

Next.js App Router; Tailwind theme tokens (dark-only); optimistic mutations
reconciled on failure; effect cleanup mandatory.

**Routes**
- `app/page.tsx` — home: create/load projects, manage the list, seed either sample.
- `app/project/[id]/page.tsx` — the workspace: uploads, run controls, and the
  two-pane review layout. Owns the selection (an asset or a piece of text, never
  both), the one jump rule every link follows (`lib/navigate.ts`), and the URL state
  (`?sheet=&asset=&ann=`, restored on load).

**Components**
- `PlanViewer.tsx` — **left pane**: renders a sheet's PDF page (pdf.js) and
  overlays asset boxes colored by worst verdict; selecting one spotlights it (the
  rest dim, the selection glows) and centers it in view. A three-state text layer
  (off / linked / all) outlines the sheet's text in role colors; clicking text selects
  it. The selection draws leader-style connectors to everything it links to on the
  sheet (dashed for AI links). A jump zooms until the target is readable, centres it
  and pulses it once.
- `CodePane.tsx` — **right pane**: the codebook clause tree annotated with
  verdicts. Selecting an asset spotlights its governing clauses (the rest fade),
  and each clause lists every asset it governs as clickable chips — the reverse of
  the inspector's cross-reference.
- `AssetInspector.tsx` — the selected asset's detail card (what it is, how it was
  measured, its governing clauses), a distinct accent card pinned atop the right pane.
- `ConnectionsPanel.tsx` — under the inspector: where each number came from (the
  value used and every rival, with a banner when strong sources disagree), the
  schedule row that defines the asset, the notes that govern it, its text, spaces,
  detail chain, references and cited clauses, then AI suggestions with their reasons.
  `LinkRow.tsx` renders one link (and grouped lists of them).
- `AnnotationInspector.tsx` — the selected text: its role, what it reads as, how it
  was read, and everything it links to; cited clauses no codebook answers are listed.
- `DetailInspector.tsx` — a drawing view opened by a jump, over the selection it came
  from: the elements it applies to and why, the references that name it, the views
  it calls out and is called out from, and the notes printed inside it.
- `SheetTextIndex.tsx` — the Text tab: the sheet's text grouped by role, filterable,
  windowed (`@tanstack/react-virtual`: only the rows in view render); a line selected
  elsewhere scrolls into view, and a failed load offers "Try again" (`lib/textTab.ts`).
- `CommandPalette.tsx` — Ctrl/Cmd+K search over the whole set (debounced, abortable,
  grouped, keyboard-driven); Enter jumps. Input that reads as a question (or Tab)
  switches to Ask: the ask agent's answer above the results, each sentence with chips
  for what it cites (`CiteChips.tsx`), and its citations first in the list.
- `ExplanationCard.tsx` — "Explain these verdicts" for the selected asset: summary,
  cited reasons and checks (chips jump), a credit line (model and lookups, or written
  without AI) and the steps on demand. Runs only when asked.
- `AgentSteps.tsx` — one agent run's steps, fetched on demand; also opened from an
  AI-suggested link ("How the AI found this").
- `AssetIndex.tsx` — browse every asset on the sheet, grouped worst-verdict-first.
- `CanvasLegend.tsx` — the overlay key that is also a verdict filter.
- `CodebookModal.tsx` — renders one codebook PDF page ("view in codebook"), with
  the clause boxed when it carries a bbox (Docling parse only; the LLM/simple parser
  transcribes to markdown and keeps no coordinates, so the modal just shows the page).
- `RunProgress.tsx` — live run feedback (latest message + progress bar + full log).
- `Toasts.tsx` — transient success notices (errors are persistent, elsewhere).
- `ConfirmDialog.tsx` — minimal accessible confirm modal.

**lib**
- `api.ts` — the single HTTP client; every backend call lives here.
- `types.ts` — mirrors the `GET /projects/{id}/results` payload (keep in sync with
  the backend).
- `assets.ts` — single source of truth for how an asset presents (label, type
  code, the one measurement worth showing, `sourceQuality`).
- `verdicts.ts` — single source of truth for verdict glyph/word/color.
- `links.ts` — single source of truth for how the link graph presents: role and
  node-kind labels, link phrases read from the selected side, method labels, color
  families (theme tokens `--color-link`, `--color-measure`, accent, ink-dim), the
  Connections grouping, evidence grouping.
- `connections.ts` — connectors for the current sheet, text links grouped by phrase,
  an element's drawings as a tree (`drawingTree`), text grouped by role, parsed
  values formatted in their unit.
- `navigate.ts` — `planJump`: where a jump to any node lands (sheet, selection,
  focus box, or the clause pane).
- `overlay.ts` — text-layer filtering, hit-testing, connector endpoints, jump zoom.
- `palette.ts` / `deeplink.ts` — palette ordering and keyboard stepping (the answer's
  citations first in Ask mode); URL state.
- `agents.ts` — when palette input is a question, step labels, the credit line.
- `useVerificationRun.ts` — owns a run's lifecycle: start → SSE events →
  done/error; drives `RunProgress` and triggers a results refetch.

---

## 14. Testing architecture

**No test hits an LLM or a live database by default.**
- Agent tests use Pydantic AI `TestModel`/`FunctionModel` — zero API calls. Review
  agents are scripted through multi-step tool use, and every validator is tested by
  scripted bad output that must be bounced, then corrected or dropped.
- Graph tests use a `FakeRepository` (injected via `create_app`); a `FakeEmbedder`
  stands in for fastembed.
- Only `-m integration` needs Neo4j (`docker compose up -d neo4j`);
  `-m docling` exercises the real Docling parser (slow).
- Geometry/schedule/dimension logic is tested against **synthetic PDFs and
  primitives** built inline with PyMuPDF — deterministic, offline.
- Snapshots (`inline_snapshot`, pinned non-interactive) assert the **structured
  verdict set**, never LLM prose — a diff means behavior changed, not sampling
  noise. Update intentionally with `--inline-snapshot=fix`.

**`PLANLINT_OFFLINE_SAMPLE=1`** runs the whole bundled sample offline: a deterministic
label reader parses the CAD labels, a regex extractor reads clauses. This is the
demo/E2E mode and the CI determinism guarantee.

---

## 15. Configuration & runtime

`config.py` centralizes every knob (`settings`): model strings, Neo4j connection,
data/samples dirs, parser mode, `planlint_offline_sample`, Docling chunk size, and the
agent switches (`planlint_ai_linking`, `planlint_agents`, `planlint_agent_model`).

**Runtime discipline**
- **Event loop stays responsive.** All sync CPU-bound work (PDF parse, embed,
  per-page geometry, raster analysis, OCR) is offloaded via `asyncio.to_thread`;
  the already-async Pydantic AI agent calls stay as-is. Keep new blocking library
  calls off the loop.
- **Per-page / per-asset isolation** everywhere: ingestion and verification both
  wrap each unit in try/except so one bad input degrades to a warning + a recorded
  empty/`NEEDS_REVIEW`, never an aborted run.
- **Docker**: `docker compose up --build` runs `api` + `web` + `neo4j` (compose
  project `planlint`). Neo4j Browser at `:7474`, API at `:8000`, UI at `:3000`.
- **Data**: uploaded PDFs live under `data/{project_id}/`; the graph holds
  everything else. Deleting a project cascades the graph and removes the files.

---

## 16. Where to extend

- **A new asset type** → add to `AssetType`, teach the VLM prompt (`vlm.py`) to
  classify it, add any measurement to `Parameter`, and (if geometric) a grounding
  path in `spatial.py`. The checker generalizes over `Parameter`/`Operator`, so
  min/max/range checks need no checker change.
- **A new measurable parameter** → add to `Parameter`, produce it in spatial
  ingestion with a real provenance, and (if it needs special comparison, like area
  or slope) a `_check_*` branch in `checker.py`.
- **A new grounding source for a measurement** → add it to the precedence chain in
  `spatial.py` (§12) with an explicit `source`/confidence; never let a model number
  bypass grounding.
- **A new codebook format** → most likely a new parser path feeding the one
  `build_clause_tree_from_structure`; wire it through `resolve_parser_mode`.
- **A new kind of link** → a linker in `link/linkers.py` (or a document-level pass
  in `link/graph.py`) that emits `Link`s with an honest `LinkMethod`; a new
  relationship needs a `LinkKind` member (the closed set Cypher may interpolate) and a
  phrase in the frontend's `lib/links.ts`.
- **A new agent** → build it on `SetTools` (or its own deps with a `Recorder`), run
  it through `run_agent`, and give its output validator the `grounding.py` checks;
  add a deterministic composer for offline mode. If it proposes rules, gate them
  against the drawing's own data before anything uses them.
- **A new API capability** → a thin handler in `routes.py` + a repository method in
  `repository.py` (all Cypher stays there). Keep boundaries as `models.py` types.

**The one rule when extending:** structure extraction and verdict decision stay
separate. A model may propose *what* something is; only `checker.py` may decide
*whether it complies*, and only over a value that geometry or printed text has
grounded.
