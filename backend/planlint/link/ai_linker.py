"""AI link proposals: a tool-using agent connects what the rules couldn't, behind a
deterministic gate.

Rules place most drawing text — tags, callouts, leaders, containment. What's left is
prose an engineer connects by reading the sheet: "TEMPERED GLAZING", "1 HR RATED
ASSEMBLY", "PROVIDE BLOCKING FOR GRAB BARS". The agent gets only the notes to place;
it looks around each one with tools, the way a reviewer's eye would — the elements
near it, the elements and schedule rows it names, where its leader line ends, the
text beside it — and proposes links with a one-line reason.

A proposal is accepted only when the target came back from one of those tools and
the validator finds the corroboration a person would cite: the note sits near the
element, it names it (a whole token shared with its label or key), or a drawn leader
joins them. Anything else is bounced back with ModelRetry and, if still ungrounded,
dropped with its chunk. Accepted links are method=ai at lower confidence and carry
the id of the agent run that proposed them, whose trajectory shows what the agent
looked at. They feed search, the context panel and clause retrieval — never a
measurement, never a verdict. The model may also re-label text the rules left as
`other`, but never into a role the rules own (a dimension, a tag).
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field
from pydantic_ai import Agent, ModelRetry, RunContext
from pydantic_ai.usage import UsageLimits

from planlint.agents.runner import AgentFailed, run_agent
from planlint.agents.toolkit import Recorder
from planlint.ingest.schedule import _normalize_mark as normalize_mark
from planlint.ingest.vector_geometry import _box_distance, _contains, _inflate, Primitive
from planlint.link.box_index import BoxIndex
from planlint.link.linkers import dedupe_links, leader_tips
from planlint.models import (
    AgentRun,
    Annotation,
    AnnotationRole as R,
    BBox,
    Definition,
    Link,
    LinkKind as K,
    LinkMethod as M,
    PhysicalAsset,
)

AI_LINK_RADIUS_PT = 150.0  # a note this close to an element can be about it
AI_LINK_CONFIDENCE = 0.7
MAX_ANNOTATIONS_PER_CALL = 40
MAX_DEFINITIONS_PER_CALL = 60
LINK_LIMITS = UsageLimits(request_limit=12, tool_calls_limit=24)
_LEADER_REACH_PT = 24.0  # a leader ending this close to an element points at it
_NEAR_DEFAULT_PT, _NEAR_MIN_PT, _NEAR_MAX_PT = 120.0, 10.0, 200.0
_TEXT_NEAR_PT = 80.0
_MAX_RESULTS = 12

_CANDIDATE_ROLES = frozenset({R.NOTE, R.OTHER, R.LEGEND})
_REASSIGNABLE = frozenset({R.NOTE, R.LEGEND, R.REVISION, R.TITLE_BLOCK, R.TITLE, R.SCHEDULE})
RULE_ONLY_ROLES = frozenset(r for r in R if r not in _REASSIGNABLE and r is not R.OTHER)
_TOKEN = re.compile(r"[A-Z0-9][A-Z0-9.\-]*")
_STOPWORDS = frozenset(
    "THE AND FOR PER ALL WITH AT OF TO IN ON BY SEE TYP NOTE NOTES DOOR DOORS ROOM".split()
)

_INSTRUCTIONS = f"""\
You read the text printed on ONE architectural drawing sheet and connect each text
item to the drawn elements and definitions it is about, as an engineer reading the
sheet would.

You get the text items to place (id, role, box in PDF points with the origin top-left,
text). Look around each one with the tools before you link it:
- elements_near: the drawn elements close to it, nearest first;
- elements_named: elements whose label or mark the text names;
- leader_targets: the elements a leader line drawn from it ends on;
- definitions_named: schedule rows, keynotes and specs whose mark or key it names;
- text_near: the text printed around it (context only, not link targets).

For each text item you can place, return links:
- kind ANNOTATES: the text describes that element (a glazing note beside a window, a
  fire-rating note on a door). The target must be an element id.
- kind MENTIONS: the text names that element or definition explicitly (its label,
  mark or key appears in the text).
- rationale: one short sentence an engineer would accept ("glazing note beside W1").
Link only elements and definitions your tools returned, and only what the drawing
supports: the text sits on or near the element, names it, or a leader line joins
them. Omit anything you would have to guess. A text item may link to several
elements, or to none.

roles: for text items whose role is "other", you may give a better role, one of:
{", ".join(sorted(r.value for r in _REASSIGNABLE))}. Leave every other item's role alone.
"""


class ProposedLink(BaseModel):
    annotation_id: str
    target_id: str
    kind: Literal["ANNOTATES", "MENTIONS"]
    rationale: str = Field(default="", max_length=200)


class RoleProposal(BaseModel):
    annotation_id: str
    role: R


class LinkProposals(BaseModel):
    links: list[ProposedLink] = Field(default_factory=list)
    roles: list[RoleProposal] = Field(default_factory=list)


def _tokens(text: str) -> set[str]:
    out = set()
    for token in _TOKEN.findall(text.upper()):
        mark = normalize_mark(token)
        if mark and len(mark) >= 2 and mark not in _STOPWORDS:
            out.add(mark)
    return out


def _grounded(
    ann: Annotation, target: PhysicalAsset | Definition, tips: Sequence[tuple[float, float]]
) -> bool:
    words = _tokens(ann.text)
    if isinstance(target, Definition):
        return bool(_tokens(target.key) & words)  # a definition elsewhere: only if named
    if _box_distance(ann.bbox, target.bbox) <= AI_LINK_RADIUS_PT:
        return True
    reach = _inflate(target.bbox, _LEADER_REACH_PT)
    if any(_contains(reach, tip) for tip in tips):
        return True
    return bool(_tokens(target.label) & words)


@dataclass
class LinkerDeps:
    """One chunk's view of its sheet: the text to place, the page's text and
    elements (spatially indexed), the definitions the chunk may name, where each
    note's leaders end — and the recorder, whose `seen` gates every proposal."""

    project_id: str
    sheet_id: str
    chunk: dict[str, Annotation]
    page_text: BoxIndex[Annotation]
    assets: dict[str, PhysicalAsset]
    elements: BoxIndex[PhysicalAsset]
    definitions: dict[str, Definition]
    tips: dict[str, list[tuple[float, float]]]
    recorder: Recorder = field(default_factory=Recorder)


def _element(asset: PhysicalAsset, distance: float | None = None) -> dict:
    out = {"id": asset.id, "type": asset.type.value, "label": asset.label or ""}
    if distance is not None:
        out["distance_pt"] = round(distance)
    return out


def _unknown(ctx: RunContext[LinkerDeps], tool: str, annotation_id: str) -> dict:
    ctx.deps.recorder.record(ctx.tool_call_id, tool, {"annotation_id": annotation_id}, "unknown text id")
    return {"error": "unknown text id — use an id from the text items"}


async def elements_near(ctx: RunContext[LinkerDeps], annotation_id: str, radius_pt: float = _NEAR_DEFAULT_PT) -> dict:
    """The drawn elements within `radius_pt` points (10–200) of a text item, nearest first."""
    deps = ctx.deps
    ann = deps.chunk.get(annotation_id)
    if ann is None:
        return _unknown(ctx, "elements_near", annotation_id)
    radius = max(_NEAR_MIN_PT, min(radius_pt, _NEAR_MAX_PT))
    found = [_element(a, d) for d, a in deps.elements.near(ann.bbox, radius)[:_MAX_RESULTS]]
    deps.recorder.record(
        ctx.tool_call_id, "elements_near", {"annotation_id": annotation_id, "radius_pt": radius},
        f"{len(found)} element(s) within {radius:.0f} pt of “{ann.text[:40]}”", seen=[e["id"] for e in found],
    )
    return {"elements": found}


async def elements_named(ctx: RunContext[LinkerDeps], annotation_id: str) -> dict:
    """Elements whose label or mark appears as a whole word in a text item."""
    deps = ctx.deps
    ann = deps.chunk.get(annotation_id)
    if ann is None:
        return _unknown(ctx, "elements_named", annotation_id)
    words = _tokens(ann.text)
    found = [_element(a) for a in deps.assets.values() if a.label and _tokens(a.label) & words][:_MAX_RESULTS]
    deps.recorder.record(
        ctx.tool_call_id, "elements_named", {"annotation_id": annotation_id},
        f"{len(found)} element(s) named in “{ann.text[:40]}”", seen=[e["id"] for e in found],
    )
    return {"elements": found}


async def leader_targets(ctx: RunContext[LinkerDeps], annotation_id: str) -> dict:
    """The elements a leader line drawn from a text item ends on."""
    deps = ctx.deps
    ann = deps.chunk.get(annotation_id)
    if ann is None:
        return _unknown(ctx, "leader_targets", annotation_id)
    hit: dict[str, PhysicalAsset] = {}
    for tip in deps.tips.get(annotation_id, []):
        for asset in deps.assets.values():
            if _contains(_inflate(asset.bbox, _LEADER_REACH_PT), tip):
                hit[asset.id] = asset
    found = [_element(a) for a in hit.values()][:_MAX_RESULTS]
    deps.recorder.record(
        ctx.tool_call_id, "leader_targets", {"annotation_id": annotation_id},
        f"{len(found)} element(s) at the end of a leader from “{ann.text[:40]}”", seen=[e["id"] for e in found],
    )
    return {"elements": found}


async def definitions_named(ctx: RunContext[LinkerDeps], annotation_id: str) -> dict:
    """Schedule rows, keynotes and specs whose mark or key appears in a text item."""
    deps = ctx.deps
    ann = deps.chunk.get(annotation_id)
    if ann is None:
        return _unknown(ctx, "definitions_named", annotation_id)
    words = _tokens(ann.text)
    found = [
        {"id": d.id, "kind": d.kind, "key": d.key, "title": d.title}
        for d in deps.definitions.values()
        if _tokens(d.key) & words
    ][:_MAX_RESULTS]
    deps.recorder.record(
        ctx.tool_call_id, "definitions_named", {"annotation_id": annotation_id},
        f"{len(found)} definition(s) named in “{ann.text[:40]}”", seen=[d["id"] for d in found],
    )
    return {"definitions": found}


async def text_near(ctx: RunContext[LinkerDeps], annotation_id: str) -> dict:
    """Other text printed near a text item — context for reading it, not link targets."""
    deps = ctx.deps
    ann = deps.chunk.get(annotation_id)
    if ann is None:
        return _unknown(ctx, "text_near", annotation_id)
    found = [
        {"id": other.id, "role": other.role.value, "text": other.text[:120]}
        for _d, other in deps.page_text.near(ann.bbox, _TEXT_NEAR_PT)
        if other.id != annotation_id
    ][:_MAX_RESULTS]
    deps.recorder.record(
        ctx.tool_call_id, "text_near", {"annotation_id": annotation_id},
        f"{len(found)} line(s) of text near “{ann.text[:40]}”",
    )
    return {"text": found}


LINKER_TOOLS = [elements_near, elements_named, leader_targets, definitions_named, text_near]


def build_link_agent(model) -> Agent[LinkerDeps, LinkProposals]:
    """A link-proposal agent whose validator reads the chunk's ids, geometry and what
    its tools returned from the run's deps, so an unknown id, a mis-kinded link, an
    unseen target or an ungrounded proposal is bounced back."""
    agent = Agent(
        model,
        output_type=LinkProposals,
        deps_type=LinkerDeps,
        tools=LINKER_TOOLS,
        instructions=_INSTRUCTIONS,
        model_settings={"temperature": 0.0},
        retries=2,
    )

    @agent.output_validator
    async def validate(ctx: RunContext[LinkerDeps], output: LinkProposals) -> LinkProposals:
        deps = ctx.deps
        problems: list[str] = []
        for i, proposal in enumerate(output.links):
            where = f"links[{i}] ({proposal.annotation_id} → {proposal.target_id})"
            ann = deps.chunk.get(proposal.annotation_id)
            target = deps.assets.get(proposal.target_id) or deps.definitions.get(proposal.target_id)
            if ann is None:
                problems.append(f"{where}: unknown text id — use an id from the text items")
            elif target is None:
                problems.append(f"{where}: unknown target id — use an element or definition id")
            elif proposal.kind == "ANNOTATES" and proposal.target_id not in deps.assets:
                problems.append(f"{where}: ANNOTATES must target an element, not a definition")
            elif proposal.target_id not in deps.recorder.seen:
                problems.append(
                    f"{where}: you haven't looked at this target — call elements_near, elements_named, "
                    "leader_targets or definitions_named for the text first, and link only what they return"
                )
            elif not _grounded(ann, target, deps.tips.get(ann.id, [])):
                problems.append(
                    f"{where}: nothing on the drawing supports this — the text is far from "
                    "it, names nothing it carries, and no leader joins them; omit it"
                )
        for i, proposal in enumerate(output.roles):
            ann = deps.chunk.get(proposal.annotation_id)
            if ann is None:
                problems.append(f"roles[{i}]: unknown text id {proposal.annotation_id}")
            elif ann.role is not R.OTHER:
                problems.append(
                    f"roles[{i}]: {proposal.annotation_id} is already '{ann.role.value}'; "
                    "only 'other' text may be reclassified"
                )
            elif proposal.role not in _REASSIGNABLE:
                problems.append(
                    f"roles[{i}]: '{proposal.role.value}' is decided by drawing rules; choose "
                    f"from {', '.join(sorted(r.value for r in _REASSIGNABLE))}"
                )
        if problems:
            raise ModelRetry("Correct or omit these:\n" + "\n".join(problems))
        return output

    return agent


def _box(box: BBox) -> str:
    return "(" + ", ".join(f"{v:.0f}" for v in box) + ")"


def _prompt(chunk: Sequence[Annotation]) -> str:
    lines = ["Text to place (id | role | box | text):"]
    lines += [f"{n.id} | {n.role.value} | {_box(n.bbox)} | {n.text}" for n in chunk]
    return "\n".join(lines)


async def propose_links(
    annotations: Sequence[Annotation],
    assets: Sequence[PhysicalAsset],
    definitions: Sequence[Definition],
    primitives: Sequence[Primitive],
    model,
    *,
    linked: Collection[str] = (),
    project_id: str = "",
    sheet_id: str = "",
) -> tuple[list[Link], dict[str, R], list[AgentRun]]:
    """AI-proposed links (and role refinements) for one sheet's prose that the rules
    left unlinked (`linked` holds annotation ids already linked), with each chunk's
    agent run. Chunked; a chunk the model can't ground or that errors is skipped —
    its failed run kept — never fatal."""
    candidates = [a for a in annotations if a.role in _CANDIDATE_ROLES and a.id not in linked]
    if not candidates or model is None:
        return [], {}, []
    tips = leader_tips(candidates, primitives)
    asset_map = {a.id: a for a in assets}
    elements = BoxIndex([(a.bbox, a) for a in assets])
    page_text = BoxIndex([(a.bbox, a) for a in annotations])
    links: list[Link] = []
    roles: dict[str, R] = {}
    runs: list[AgentRun] = []
    for start in range(0, len(candidates), MAX_ANNOTATIONS_PER_CALL):
        chunk = candidates[start:start + MAX_ANNOTATIONS_PER_CALL]
        words = set().union(*(_tokens(a.text) for a in chunk))
        relevant = [d for d in definitions if _tokens(d.key) & words][:MAX_DEFINITIONS_PER_CALL]
        deps = LinkerDeps(
            project_id=project_id, sheet_id=sheet_id, chunk={a.id: a for a in chunk},
            page_text=page_text, assets=asset_map, elements=elements,
            definitions={d.id: d for d in relevant}, tips={a.id: tips.get(a.id, []) for a in chunk},
        )
        try:
            output, run = await run_agent(
                build_link_agent(model), _prompt(chunk), deps,
                name="linker", subject=sheet_id or "sheet", model=model, limits=LINK_LIMITS,
            )
        except AgentFailed as failure:  # this chunk stays unlinked; the rest proceed
            if failure.run is not None:  # a paused model was never called: nothing to keep
                runs.append(failure.run)
            continue
        runs.append(run)
        for proposal in output.links:
            links.append(
                Link(
                    source_id=proposal.annotation_id, source_label="Annotation",
                    target_id=proposal.target_id,
                    target_label="PhysicalAsset" if proposal.target_id in asset_map else "Definition",
                    kind=K(proposal.kind), method=M.AI, confidence=AI_LINK_CONFIDENCE,
                    rationale=proposal.rationale.strip(), agent_run_id=run.id,
                )
            )
        for proposal in output.roles:
            roles[proposal.annotation_id] = proposal.role
    return dedupe_links(links), roles, runs
