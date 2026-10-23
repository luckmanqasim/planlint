"""Domain models. These are the only shapes LLMs are allowed to emit and the
only shapes written to the graph — a malformed model response is a retry,
never a corrupt graph."""

from __future__ import annotations

import uuid
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


def _new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


class AssetType(str, Enum):
    """Kind of physical object detected on a drawing."""

    DOOR = "door"
    FIRE_EXIT = "fire_exit"
    RAMP = "ramp"
    CORRIDOR = "corridor"
    STAIR = "stair"
    WINDOW = "window"
    ROOM = "room"
    OTHER = "other"


class Parameter(str, Enum):
    """A measurable quantity a constraint can govern (asset measurement key)."""

    AREA = "area_m2"  # floor area; canonical unit is square metres
    CLEAR_WIDTH = "clear_width"
    OPENING_HEIGHT = "opening_height"
    THRESHOLD_HEIGHT = "threshold_height"
    MANEUVERING_CLEARANCE = "maneuvering_clearance"
    SLOPE = "slope"
    RISER_HEIGHT = "riser_height"
    TREAD_DEPTH = "tread_depth"
    LANDING_LENGTH = "landing_length"


class Operator(str, Enum):
    """How a constraint's value bounds the measurement (min/max/range/…)."""

    MIN = "min"
    MAX = "max"
    RANGE = "range"
    BOOLEAN = "boolean"
    QUALITATIVE = "qualitative"


class VerdictType(str, Enum):
    """The checker's ruling for one asset against one regulation."""

    COMPLIES_WITH = "COMPLIES_WITH"
    VIOLATES = "VIOLATES"
    NEEDS_REVIEW = "NEEDS_REVIEW"


# (x0, y0, x1, y1) in PDF points, origin top-left of the page.
BBox = tuple[float, float, float, float]


class MeasurementEvidence(BaseModel):
    """One candidate value for one asset parameter, and exactly where it came from.

    Every source that produced a value is kept — not just the winner — so a reviewer
    can see why a door is 36″, and the checker can refuse a clean verdict when two
    strong, grounded sources disagree. `chosen` marks the value the measurement
    precedence selected; precedence itself is unchanged."""

    parameter: Parameter
    value: float
    # schedule | dimension-grid | label | wall-gap | raster-gap | segment |
    # detail-grid | detail-vlm | elevation | printed-area | raster-fill | slope-label
    source: str
    confidence: float
    grounded: bool = True  # printed text verified / geometry validated
    chosen: bool = False
    annotation_id: str | None = None  # the printed text that carried the value
    definition_id: str | None = None  # the schedule row it was joined from
    detail_id: str | None = None  # the detail it was harvested from


class PhysicalAsset(BaseModel):
    """A physical object found on a sheet, with its measured parameters."""

    id: str = Field(default_factory=lambda: _new_id("asset"))
    type: AssetType
    label: str = ""
    bbox: BBox
    confidence: float = 1.0
    source: Literal[
        "vector-snapped", "raster-snapped", "vlm-only", "schedule", "detail-referenced"
    ] = "vlm-only"
    measurements: dict[Parameter, float] = Field(default_factory=dict)
    evidence: list[MeasurementEvidence] = Field(default_factory=list)
    grid_ref: str | None = None  # column-grid location, e.g. 'B-C/1-2'


class SheetReference(BaseModel):
    """A cross-sheet reference marker on a drawing — a section (`1/A3.0`), detail
    (`3/A1.7`), or elevation callout linking a plan location to another sheet.

    The VLM classifies the marker and reads its target; the target is grounded
    against the page text layer and the sheet registry before it reaches the graph,
    so a hallucinated or mistyped sheet id never becomes a link.
    """

    id: str = Field(default_factory=lambda: _new_id("ref"))
    kind: Literal["section", "detail", "elevation"]
    detail_num: str = ""  # the 'N' in 'N/SHEET' (a detail/view number on the target)
    target_sheet_number: str  # e.g. "A3.0"
    bbox: BBox
    source_asset_id: str | None = None  # the nearest plan asset, when one is close
    confidence: float = 1.0


class Spec(BaseModel):
    """A fixture / finish / material specification from a schedule, keyed by its
    code (`X-40` → 'Jotul F3 stove', `F-60` → 'Hardwood Floor'). Shared: many assets
    can reference the same spec, so the link — not the node — carries the asset."""

    id: str = Field(default_factory=lambda: _new_id("spec"))
    code: str  # normalized, e.g. 'X40', 'F60'
    category: str = ""  # 'fixture' | 'finish' | 'material'
    description: str = ""
    # where the schedule row is printed, so a tag can jump to its definition
    sheet_id: str = ""
    page_number: int | None = None
    bbox: BBox | None = None


class Detail(BaseModel):
    """A specific numbered detail/view on a sheet (detail 3 on A1.7), located by the
    VLM and grounded against the callout that references it. Carries the content read
    from *inside its region* — the dimensions and notes drawn there. One node per
    (sheet, number) per document: many assets can reference the same detail, so the
    per-asset hop count lives on the `DetailLink`, not here."""

    id: str = Field(default_factory=lambda: _new_id("detail"))
    sheet_number: str  # the sheet the detail lives on, e.g. 'A1.7'
    number: str  # the detail's own number, e.g. '3'
    title: str = ""
    scale: str = ""  # as printed under its title ('SCALE: 1-1/2" =1'-0"')
    bbox: BBox  # the detail's region on the target sheet (PDF points)
    kind: str = "detail"  # plan | section | elevation | schedule | detail
    measurements: dict[Parameter, float] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)
    # the detail whose region first referenced this one (by sheet+number, the node's key)
    parent_sheet: str | None = None
    parent_number: str | None = None


class DetailLink(BaseModel):
    """An asset's hop to a view it reaches: depth 0 is a view a reference on its plan
    applies to it (a section cutting through it, a callout on it, the outline it sits
    in), depth 1 a view that view calls out — with how the hop was made and the
    reference it came from."""

    asset_id: str
    sheet_number: str
    number: str
    depth: int = 0
    kind: str = "detail"
    method: str = "proximity"  # a LinkMethod value
    rationale: str = ""
    via: str | None = None  # the annotation the hop came from
    parent: str | None = None  # the view ('N/SHEET') this one was reached through


# ---------------------------------------------------------------- link graph
#
# Every piece of printed text becomes an Annotation; everything a tag means (a
# schedule row, a keynote, a general note) becomes a Definition; every relationship
# between them, the physical assets, sheets, details and code clauses is a Link with
# the method that established it and how sure we are. The link graph is context and
# provenance — only grounded measurements and the checker ever decide compliance.


class AnnotationRole(str, Enum):
    """What a piece of printed drawing text is, to an engineer reading the sheet."""

    TITLE = "title"  # a drawing/view title ('FIRST FLOOR PLAN')
    SHEET_NUMBER = "sheet_number"  # the title-block sheet number itself
    TITLE_BLOCK = "title_block"  # project / firm / date / issue text in the title block
    SCALE = "scale"
    DIMENSION = "dimension"
    AREA = "area"
    SLOPE = "slope"
    LEVEL = "level"  # an elevation datum ('T.O. SLAB EL. 100\'-0"')
    ROOM_NAME = "room_name"
    ROOM_NUMBER = "room_number"
    OPENING_TAG = "opening_tag"  # a door/window mark keyed to a schedule ('D3')
    SPEC_TAG = "spec_tag"  # a fixture/finish/material code ('X-40')
    KEYNOTE_TAG = "keynote_tag"  # a numbered keynote symbol on the drawing
    CALLOUT = "callout"  # a reference to a detail/section/elevation ('3/A8.1')
    GRID_LABEL = "grid_label"  # a column-grid bubble ('C', '4')
    CODE_CITATION = "code_citation"  # a short code reference ('ADA 404.2.3')
    NOTE = "note"  # general / sheet / keynote-legend prose
    SCHEDULE = "schedule"  # text inside a schedule table
    LEGEND = "legend"  # symbol / abbreviation legend entries
    REVISION = "revision"
    OTHER = "other"


class Annotation(BaseModel):
    """One piece of printed text on a sheet — the unit the link graph connects. The
    structured reads (`key`, `value`, `citations`, `refs`) are parsed from `text`
    and never go beyond what it says."""

    id: str = Field(default_factory=lambda: _new_id("ann"))
    sheet_id: str = ""
    page_number: int
    text: str
    bbox: BBox
    role: AnnotationRole = AnnotationRole.OTHER
    font_size: float | None = None
    source: Literal["text-layer", "ocr"] = "text-layer"
    role_source: Literal["rule", "ai"] = "rule"
    confidence: float = 1.0
    key: str | None = None  # normalized join key: mark, code, number, 'N/SHEET', grid label
    value: float | None = None  # a parsed magnitude (dimension, area, slope)
    unit: str | None = None  # 'in' | 'm2' | 'ratio'
    citations: list[str] = Field(default_factory=list)  # code clause ids it cites
    refs: list[str] = Field(default_factory=list)  # sheet numbers it mentions
    callouts: list[str] = Field(default_factory=list)  # views it points at, 'N/SHEET' ('3/A4.0')


DefinitionKind = Literal[
    "door", "window", "room", "keynote", "general_note", "fixture", "finish", "material"
]


class Definition(BaseModel):
    """A keyed definition printed somewhere in the set that tags elsewhere resolve
    to: a schedule row (door D3, room 101), a keynote (3), or a numbered general note.
    Everything a tag on a plan *means* lives in one of these."""

    id: str = Field(default_factory=lambda: _new_id("def"))
    kind: DefinitionKind
    key: str  # normalized join key ('D3', '101', '3')
    title: str = ""  # 'DOOR D3', 'KEYNOTE 3', 'GENERAL NOTE 1'
    text: str = ""  # the full printed text (a row's cells joined, a note's body)
    fields: dict[str, str] = Field(default_factory=dict)  # schedule column → cell
    applies_to: list[AssetType] = Field(default_factory=list)  # a general note's scope
    citations: list[str] = Field(default_factory=list)
    sheet_id: str = ""
    page_number: int = 0
    bbox: BBox | None = None


class LinkKind(str, Enum):
    """The closed set of link relationship types (safe to interpolate into Cypher)."""

    ANNOTATES = "ANNOTATES"  # text → the asset it labels or describes
    MEASURES = "MEASURES"  # dimension/area/slope text → the asset it grounds
    KEYED_TO = "KEYED_TO"  # a tag → the definition it keys
    DEFINED_BY = "DEFINED_BY"  # an asset → its own definition (via its tag)
    APPLIES_TO = "APPLIES_TO"  # a general note / keynote → the assets it governs
    REFERS_TO = "REFERS_TO"  # a callout / sheet mention → a sheet or detail
    CITES = "CITES"  # text / a definition → the code clause it cites
    CONNECTS = "CONNECTS"  # an opening → a space it opens into
    WITHIN = "WITHIN"  # an asset → the space containing it
    MENTIONS = "MENTIONS"  # text → an asset or definition it names explicitly


class LinkMethod(str, Enum):
    """How a link was established — shown to the reviewer beside every link."""

    CONTAINMENT = "containment"
    LEADER = "leader"
    PROXIMITY = "proximity"
    KEY_MATCH = "key-match"
    DIMENSION_LINE = "dimension-line"
    SCOPE = "scope"
    GEOMETRY = "geometry"
    REGISTRY = "registry"
    AI = "ai"


# The node labels a link may join (also interpolated into Cypher — closed set).
NodeLabel = Literal["Annotation", "PhysicalAsset", "Definition", "Sheet", "Detail", "Regulation"]


class Link(BaseModel):
    """One typed, directed edge of the link graph, with its provenance."""

    source_id: str
    source_label: NodeLabel
    target_id: str
    target_label: NodeLabel
    kind: LinkKind
    method: LinkMethod
    confidence: float = 1.0
    rationale: str = ""  # why, in a sentence (AI links carry the model's stated reason)
    agent_run_id: str | None = None  # the agent run that proposed it (AI links only)


class RegulationClause(BaseModel):
    """One clause of a codebook, positioned in its section hierarchy."""

    id: str = Field(default_factory=lambda: _new_id("reg"))
    clause_id: str  # e.g. "404.2.3"
    title: str = ""
    hierarchy_path: str = ""  # "Chapter 4 › 404 Doors … › 404.2 Manual Doors"
    text: str
    page: int = 0
    bbox: BBox | None = None
    parent_clause_id: str | None = None


class Constraint(BaseModel):
    """A machine-checkable rule extracted from a clause's prose."""

    id: str = Field(default_factory=lambda: _new_id("con"))
    regulation_id: str  # RegulationClause.id it was extracted from
    applies_to: AssetType
    parameter: Parameter | None = None  # None only when operator is qualitative/boolean
    operator: Operator
    value: float | None = None
    value_high: float | None = None  # upper bound when operator == range
    unit: str | None = None
    extraction_confidence: float = 1.0
    summary: str = ""  # human-readable restatement, used in verdict reasons


class CheckResult(BaseModel):
    """The checker's output: a verdict plus the numbers that justify it."""

    verdict: VerdictType
    measured: float | None = None  # inches (canonical)
    required: str | None = None  # human string, e.g. ">= 32 in"
    reason: str = ""


class RunEvent(BaseModel):
    """A single progress update streamed to SSE subscribers during a run."""

    stage: str  # "ingest:semantic" | "ingest:spatial" | "verify" | "done" | "error"
    message: str
    progress: float | None = None  # 0..1 within the stage
    level: Literal["info", "warning", "error"] = "info"
    asset_id: str | None = None


class RunSummary(BaseModel):
    """Final tally of a completed run: verdict counts and any errors."""

    run_id: str
    counts: dict[str, int] = Field(default_factory=dict)  # VerdictType value -> count
    errors: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------- agents


class AgentStep(BaseModel):
    """One step of an agent run: a tool call (what it looked at and found), a
    correction a validator forced, or the final answer."""

    kind: Literal["tool", "retry", "answer"]
    tool: str = ""
    args: dict[str, Any] = Field(default_factory=dict)
    summary: str = ""  # what the step found, in a line
    seen: list[str] = Field(default_factory=list)  # node ids the step returned


class AgentRun(BaseModel):
    """An agent's trajectory, kept as provenance: every tool call it made, every
    correction the validators forced, its output, the model and the cost. Agents
    read and explain; this record is how a reviewer audits what they read."""

    id: str = Field(default_factory=lambda: _new_id("agentrun"))
    project_id: str
    agent: Literal["explainer", "ask", "linker", "conventions"]
    subject: str  # the asset, question, sheet or document the run was about
    model: str  # model name, or "offline" for a deterministic composer
    status: Literal["ok", "failed", "offline"] = "ok"
    steps: list[AgentStep] = Field(default_factory=list)
    output: dict[str, Any] = Field(default_factory=dict)
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    started_at: str = ""
    finished_at: str = ""
    # An offline run written because an agent's own run failed: why, in clean words.
    fallback_reason: str = ""


class Cited(BaseModel):
    """A sentence an agent wrote, with the graph nodes it rests on."""

    text: str = Field(max_length=280)
    cites: list[str] = Field(min_length=1, max_length=6)


class Explanation(BaseModel):
    """Why an asset got its verdicts, and what to check on the drawing — every
    point cited. Advisory: the verdicts themselves are the checker's."""

    summary: str = Field(max_length=400)
    points: list[Cited] = Field(default_factory=list, max_length=6)
    checks: list[Cited] = Field(default_factory=list, max_length=5)


class AnswerSentence(BaseModel):
    """One sentence of an answer, with the graph nodes it rests on."""

    text: str = Field(max_length=300)
    cites: list[str] = Field(default_factory=list, max_length=6)


class Answer(BaseModel):
    """An answer to a question about the drawing set, sentence by sentence, each with
    its own citations; `found=False` is an honest "the drawings don't say"."""

    sentences: list[AnswerSentence] = Field(min_length=1, max_length=6)
    found: bool = True

    @property
    def text(self) -> str:
        return " ".join(sentence.text for sentence in self.sentences)

    @property
    def cites(self) -> list[str]:
        return list(dict.fromkeys(cite for sentence in self.sentences for cite in sentence.cites))
