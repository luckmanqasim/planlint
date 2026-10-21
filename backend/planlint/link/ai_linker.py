"""AI link proposals: a text model connects what the rules couldn't, behind a
deterministic gate.

Rules place most drawing text — tags, callouts, leaders, containment. What's left is
prose an engineer connects by reading the sheet: "TEMPERED GLAZING", "1 HR RATED
ASSEMBLY", "PROVIDE BLOCKING FOR GRAB BARS". A text model reads those notes beside
the sheet's elements (ids, types, labels, positions) and the definitions they may
name, and proposes links with a one-line reason.

A proposal is accepted only when the validator finds the corroboration a person
would cite: the note sits near the element, it names it (a whole token shared with
its label or key), or a drawn leader joins them. Anything else is bounced back with
ModelRetry and, if still ungrounded, dropped with its chunk. Accepted links are
method=ai at lower confidence. They feed search, the context panel and clause
retrieval — never a measurement, never a verdict. The model may also re-label text
the rules left as `other`, but never into a role the rules own (a dimension, a tag).
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from typing import Literal

from pydantic import BaseModel, Field
from pydantic_ai import Agent, ModelRetry

from planlint.ingest.schedule import _normalize_mark as normalize_mark
from planlint.ingest.vector_geometry import _box_distance, _contains, _inflate, Primitive
from planlint.link.linkers import dedupe_links, leader_tips
from planlint.models import (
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
MAX_ANNOTATIONS_PER_CALL = 80
MAX_DEFINITIONS_PER_CALL = 60
_LEADER_REACH_PT = 24.0  # a leader ending this close to an element points at it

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

You get the sheet's elements (id, type, label, box in PDF points, origin top-left),
the definitions the text may refer to (schedule rows, keynotes), and the text items
to place (id, role, box, text).

For each text item you can place, return links:
- kind ANNOTATES: the text describes that element (a glazing note beside a window, a
  fire-rating note on a door). The target must be an element id.
- kind MENTIONS: the text names that element or definition explicitly (its label,
  mark or key appears in the text).
- rationale: one short sentence an engineer would accept ("glazing note beside W1").
Only link what the drawing supports: the text sits on or near the element, names it,
or a leader line joins them. Omit anything you would have to guess. A text item may
link to several elements, or to none.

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


def build_link_agent(
    model,
    annotations: dict[str, Annotation],
    assets: dict[str, PhysicalAsset],
    definitions: dict[str, Definition],
    tips: dict[str, list[tuple[float, float]]],
) -> Agent:
    """A link-proposal agent whose validator knows this chunk's ids and geometry, so
    an unknown id, a mis-kinded link or an ungrounded proposal is bounced back."""
    agent = Agent(
        model,
        output_type=LinkProposals,
        instructions=_INSTRUCTIONS,
        model_settings={"temperature": 0.0},
        retries=2,
    )

    @agent.output_validator
    async def validate(output: LinkProposals) -> LinkProposals:
        problems: list[str] = []
        for i, proposal in enumerate(output.links):
            where = f"links[{i}] ({proposal.annotation_id} → {proposal.target_id})"
            ann = annotations.get(proposal.annotation_id)
            target = assets.get(proposal.target_id) or definitions.get(proposal.target_id)
            if ann is None:
                problems.append(f"{where}: unknown text id — use an id from the text items")
            elif target is None:
                problems.append(f"{where}: unknown target id — use an element or definition id")
            elif proposal.kind == "ANNOTATES" and proposal.target_id not in assets:
                problems.append(f"{where}: ANNOTATES must target an element, not a definition")
            elif not _grounded(ann, target, tips.get(ann.id, [])):
                problems.append(
                    f"{where}: nothing on the drawing supports this — the text is far from "
                    "it, names nothing it carries, and no leader joins them; omit it"
                )
        for i, proposal in enumerate(output.roles):
            ann = annotations.get(proposal.annotation_id)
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


def _prompt(chunk: Sequence[Annotation], assets: Sequence[PhysicalAsset], definitions: Sequence[Definition]) -> str:
    lines = ["Elements on this sheet (id | type | label | box):"]
    lines += [f"{a.id} | {a.type.value} | {a.label or '-'} | {_box(a.bbox)}" for a in assets]
    if definitions:
        lines += ["", "Definitions (id | kind | key | title):"]
        lines += [f"{d.id} | {d.kind} | {d.key} | {d.title}" for d in definitions]
    lines += ["", "Text to place (id | role | box | text):"]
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
) -> tuple[list[Link], dict[str, R]]:
    """AI-proposed links (and role refinements) for one sheet's prose that the
    rules left unlinked (`linked` holds annotation ids already linked). Chunked; a
    chunk the model can't ground or that errors is skipped, never fatal."""
    candidates = [a for a in annotations if a.role in _CANDIDATE_ROLES and a.id not in linked]
    if not candidates or model is None:
        return [], {}
    tips = leader_tips(candidates, primitives)
    asset_map = {a.id: a for a in assets}
    links: list[Link] = []
    roles: dict[str, R] = {}
    for start in range(0, len(candidates), MAX_ANNOTATIONS_PER_CALL):
        chunk = candidates[start:start + MAX_ANNOTATIONS_PER_CALL]
        words = set().union(*(_tokens(a.text) for a in chunk))
        relevant = [d for d in definitions if _tokens(d.key) & words][:MAX_DEFINITIONS_PER_CALL]
        definition_map = {d.id: d for d in relevant}
        agent = build_link_agent(model, {a.id: a for a in chunk}, asset_map, definition_map, tips)
        try:
            result = await agent.run(_prompt(chunk, assets, relevant))
        except Exception:  # an ungroundable or failed chunk stays unlinked; the rest proceed
            continue
        for proposal in result.output.links:
            links.append(
                Link(
                    source_id=proposal.annotation_id, source_label="Annotation",
                    target_id=proposal.target_id,
                    target_label="PhysicalAsset" if proposal.target_id in asset_map else "Definition",
                    kind=K(proposal.kind), method=M.AI, confidence=AI_LINK_CONFIDENCE,
                    rationale=proposal.rationale.strip(),
                )
            )
        for proposal in result.output.roles:
            roles[proposal.annotation_id] = proposal.role
    return dedupe_links(links), roles
