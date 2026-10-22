"""The convention learner: how this drawing set drafts its tags, learned once per
floor-plan document — as configuration the deterministic classifier then applies.

Offices draft differently: door tags numbered by room (101A), room numbers with a
letter (B12), keynotes under "SHEET KEYNOTES". The role classifier's built-in
patterns read the common forms; for the rest, an agent reads a bounded sample of the
set's own text and proposes patterns and headings. It never classifies a single
piece of text — it emits rules, and a deterministic gate (`validate_conventions`)
tests each against the same sample before anything is used:

- a pattern is short (≤ 60 characters), compiles, and has none of the shapes that
  make regular expressions catastrophic (nested quantifiers, backreferences,
  lookarounds) or degenerate (matching empty text);
- its examples were copied from the drawing, and it matches at least three pieces of
  its text but not so much of it that it isn't a format;
- it matches nothing that reads as a dimension, a scale, a slope, a sheet number or
  a grid key — and, where the set has schedules, a tag pattern fits at least one of
  their keys (a door-tag format that fits no door mark is a guess);
- a note heading is a whole line on the drawings and says NOTE.

Accepted conventions extend the built-in patterns (`link/roles.py`); they never
replace them, so a set the built-ins already read is classified as before.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache

from pydantic import BaseModel, Field
from pydantic_ai import Agent, ModelRetry, RunContext
from pydantic_ai.usage import UsageLimits

from planlint.agents.runner import run_agent
from planlint.agents.toolkit import Recorder
from planlint.ingest.sheet_type import SHEET_NUMBER, SheetType
from planlint.ingest.vector_geometry import parse_dimension_label, parse_scale, parse_slope_label
from planlint.link.text_layer import TextRun
from planlint.models import AgentRun

CONVENTION_LIMITS = UsageLimits(request_limit=4)
MAX_PATTERN = 60
MIN_MATCHES = 3
MAX_SHARE = 0.4  # a "format" matching more of the text than this isn't one
SAMPLE_RUNS = 300
_MAX_RUN_CHARS = 24
_MAX_LINE_CHARS = 60

_NESTED = re.compile(r"\((?:[^()\\]|\\.)*[*+}](?:[^()\\]|\\.)*\)\s*[*+{]")
_LOOKAROUND = re.compile(r"\(\?<?[=!]")
_BACKREF = re.compile(r"\\[1-9]|\(\?P=")
_GRID_KEY = re.compile(r"[A-Z]|\d{1,2}")

_INSTRUCTIONS = """\
You learn how one architectural office drafts its tags, from text printed in one
drawing set. Standard patterns already read door/window tags like D4, W-12 or D101A
(a D or W, digits, an optional letter), room numbers of three or four digits, and
the headings GENERAL NOTES, SHEET NOTES, KEYNOTES and KEY NOTES.

Propose only what this sample shows that the standard patterns would miss:
- opening_tag: a regular expression (Python syntax, matched against the whole text,
  uppercase, spaces removed) for door/window tags printed on the plans, e.g. 101A;
- room_number: the same for room numbers printed inside rooms, e.g. B12;
- note_headings: headings that start numbered note lists, exactly as printed,
  e.g. SHEET KEYNOTES.
Give each pattern two to eight examples copied exactly from the sample. Leave a field
empty (null) when the sample doesn't show such a convention. Keep patterns simple.
"""


class PatternProposal(BaseModel):
    pattern: str = Field(max_length=MAX_PATTERN)
    examples: list[str] = Field(min_length=2, max_length=8)


class ConventionProposal(BaseModel):
    opening_tag: PatternProposal | None = None
    room_number: PatternProposal | None = None
    note_headings: list[str] = Field(default_factory=list, max_length=6)


@lru_cache(maxsize=64)
def _compile(source: str) -> re.Pattern:
    return re.compile(f"(?:{source[1:-1]})")  # sources are stored as ^body$; matched with fullmatch


@dataclass(frozen=True)
class Conventions:
    """Accepted conventions, stored as anchored pattern sources (`^body$`) and
    normalized headings; the compiled patterns are always used with fullmatch."""

    opening_tag_source: str | None = None
    room_number_source: str | None = None
    note_headings: frozenset[str] = frozenset()

    @property
    def opening_tag(self) -> re.Pattern | None:
        return _compile(self.opening_tag_source) if self.opening_tag_source else None

    @property
    def room_number(self) -> re.Pattern | None:
        return _compile(self.room_number_source) if self.room_number_source else None

    @property
    def empty(self) -> bool:
        return not (self.opening_tag_source or self.room_number_source or self.note_headings)

    def to_json(self) -> dict:
        return {
            "opening_tag": self.opening_tag_source,
            "room_number": self.room_number_source,
            "note_headings": sorted(self.note_headings),
        }

    @classmethod
    def from_json(cls, data: Mapping | None) -> Conventions:
        if not data:
            return cls()
        return cls(
            opening_tag_source=data.get("opening_tag") or None,
            room_number_source=data.get("room_number") or None,
            note_headings=frozenset(data.get("note_headings") or ()),
        )


@dataclass(frozen=True)
class ConventionSample:
    """What the learner sees and the gate tests against: short distinct text runs
    (schedule keys first), every line as printed (normalized), and the runs that
    read as dimensions, scales, slopes, sheet numbers or grid keys."""

    runs: tuple[str, ...]
    lines: frozenset[str]
    negatives: tuple[str, ...]
    marks: frozenset[str] = frozenset()  # door/window schedule keys
    room_keys: frozenset[str] = frozenset()  # room schedule keys


def _compact(text: str) -> str:
    return text.upper().replace(" ", "")


def _line(text: str) -> str:
    return " ".join(text.upper().split()).rstrip(":").strip()


def _is_control(text: str) -> bool:
    compact = _compact(text)
    return (
        parse_dimension_label(text) is not None
        or parse_scale(text) is not None
        or parse_slope_label(text) is not None
        or SHEET_NUMBER.fullmatch(compact) is not None
        or _GRID_KEY.fullmatch(compact) is not None
    )


def convention_sample(
    runs_by_page: Sequence[Sequence[TextRun]],
    sheet_types: Sequence[SheetType],
    *,
    marks: Iterable[str] = (),
    room_keys: Iterable[str] = (),
) -> ConventionSample:
    """The bounded sample of a document's text the learner reads. Schedule pages
    are left out — their cells are sizes and remarks; their keys come in as marks."""
    marks, room_keys = list(marks), list(room_keys)
    runs: list[str] = []
    seen: set[str] = set()

    def add(text: str) -> None:
        stripped = text.strip()
        key = _compact(stripped)
        if stripped and len(stripped) <= _MAX_RUN_CHARS and key not in seen:
            seen.add(key)
            runs.append(stripped)

    for key in (*marks, *room_keys):
        add(key)
    for page_runs, sheet_type in zip(runs_by_page, sheet_types):
        if sheet_type is SheetType.SCHEDULE:
            continue
        for run in page_runs:
            add(run.text)
    runs = runs[:SAMPLE_RUNS]
    lines = frozenset(
        _line(run.text) for page_runs in runs_by_page for run in page_runs
        if run.text.strip() and len(run.text.strip()) <= _MAX_LINE_CHARS
    )
    return ConventionSample(
        runs=tuple(runs), lines=lines, negatives=tuple(r for r in runs if _is_control(r)),
        marks=frozenset(_compact(m) for m in marks), room_keys=frozenset(_compact(k) for k in room_keys),
    )


def _check_pattern(
    name: str, proposal: PatternProposal, sample: ConventionSample, keys: frozenset[str]
) -> tuple[str | None, str | None]:
    raw = proposal.pattern.strip()
    if not raw or len(raw) > MAX_PATTERN:
        return None, f"{name}: a pattern must be 1–{MAX_PATTERN} characters"
    if _BACKREF.search(raw):
        return None, f"{name}: backreferences aren't allowed"
    if _LOOKAROUND.search(raw):
        return None, f"{name}: lookarounds aren't allowed"
    if _NESTED.search(raw):
        return None, f"{name}: nested quantifiers (like (\\d+)+) aren't allowed"
    body = raw.removeprefix("^").removesuffix("$")
    source = f"^{body}$"
    try:
        compiled = _compile(source)
    except re.error as error:
        return None, f"{name}: the pattern doesn't compile ({error})"
    if compiled.fullmatch(""):
        return None, f"{name}: the pattern matches empty text"
    texts = {_compact(run) for run in sample.runs}
    missing = [ex for ex in proposal.examples if _compact(ex) not in texts]
    if missing:
        return None, f"{name}: these examples aren't in the drawing text: {', '.join(missing)}"
    if not all(compiled.fullmatch(_compact(ex)) for ex in proposal.examples):
        return None, f"{name}: the pattern doesn't match its own examples"
    matches = [t for t in texts if compiled.fullmatch(t)]
    if len(matches) < MIN_MATCHES:
        return None, f"{name}: matches only {len(matches)} piece(s) of the drawing text; needs {MIN_MATCHES}"
    if len(matches) > MAX_SHARE * len(texts):
        return None, f"{name}: matches too much of the drawing text to be a tag format"
    if keys and not any(compiled.fullmatch(key) for key in keys):
        return None, f"{name}: fits none of the set's schedule keys ({', '.join(sorted(keys)[:4])})"
    hits = [n for n in sample.negatives if compiled.fullmatch(_compact(n))]
    if hits:
        return None, (
            f"{name}: also matches {', '.join(hits[:3])}, which read as dimensions, scales, sheet "
            "numbers or grid keys"
        )
    return source, None


def validate_conventions(
    proposal: ConventionProposal, sample: ConventionSample
) -> tuple[Conventions, list[str]]:
    """The parts of a proposal the drawing text bears out, and why the rest isn't."""
    rejected: list[str] = []
    sources: dict[str, str | None] = {"opening_tag": None, "room_number": None}
    keys = {"opening_tag": sample.marks, "room_number": sample.room_keys}
    for name in sources:
        pattern = getattr(proposal, name)
        if pattern is not None:
            sources[name], reason = _check_pattern(name, pattern, sample, keys[name])
            if reason:
                rejected.append(reason)
    headings: set[str] = set()
    for heading in proposal.note_headings:
        line = _line(heading)
        if not 3 <= len(line) <= 40:
            rejected.append(f"note_headings: “{heading}” is not a heading")
        elif "NOTE" not in line:
            rejected.append(f"note_headings: “{heading}” doesn't name notes")
        elif line not in sample.lines:
            rejected.append(f"note_headings: “{heading}” isn't a line on the drawings")
        else:
            headings.add(line)
    return Conventions(sources["opening_tag"], sources["room_number"], frozenset(headings)), rejected


@dataclass
class _ConventionDeps:
    project_id: str
    sample: ConventionSample
    recorder: Recorder = field(default_factory=Recorder)


def _prompt(sample: ConventionSample, marks: Sequence[str], room_keys: Sequence[str]) -> str:
    headings = sorted(
        line for line in sample.lines if len(line) <= 40 and any(w in line for w in ("NOTE", "KEY", "LEGEND"))
    )
    return "\n".join([
        f"Door/window schedule marks: {', '.join(marks) or '-'}",
        f"Room numbers from schedules: {', '.join(room_keys) or '-'}",
        f"Headings seen on the drawings: {', '.join(headings[:30]) or '-'}",
        f"Short text printed on the plans: {' | '.join(sample.runs)}",
    ])


async def learn_conventions(
    sample: ConventionSample,
    model,
    *,
    project_id: str,
    document_id: str,
    marks: Sequence[str] = (),
    room_keys: Sequence[str] = (),
) -> tuple[Conventions, AgentRun]:
    """Ask the learner, then keep what the gate accepts. The gate's reasons go back
    to the model while it has retries left; the final answer is filtered, not
    bounced, so a partly right proposal still yields its right part. Raises
    AgentFailed when the model fails outright."""
    agent = Agent(
        model,
        output_type=ConventionProposal,
        deps_type=_ConventionDeps,
        instructions=_INSTRUCTIONS,
        model_settings={"temperature": 0.0},
        retries=2,
    )

    @agent.output_validator
    async def gate(ctx: RunContext[_ConventionDeps], output: ConventionProposal) -> ConventionProposal:
        _accepted, rejected = validate_conventions(output, ctx.deps.sample)
        if rejected and ctx.retry < ctx.max_retries:
            raise ModelRetry(
                "The drawing text doesn't bear these out — fix or drop them:\n"
                + "\n".join(f"- {reason}" for reason in rejected)
            )
        return output

    deps = _ConventionDeps(project_id=project_id, sample=sample)
    proposal, run = await run_agent(
        agent, _prompt(sample, list(marks), list(room_keys)), deps,
        name="conventions", subject=document_id, model=model, limits=CONVENTION_LIMITS,
    )
    conventions, rejected = validate_conventions(proposal, sample)
    run.output = {**run.output, "accepted": conventions.to_json(), "rejected": rejected}
    return conventions, run
