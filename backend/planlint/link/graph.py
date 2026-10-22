"""DocumentLinks: one document's link graph, accumulated page by page during spatial
ingestion and persisted in one pass once every node it joins exists.

Spatial ingestion hands each processed page over as `PageArtifacts` — its text layer,
its assets (with their finalized measurement evidence) and its vector geometry. The
page-local linkers run there and then. What spans the document waits: general notes
apply to every element of their types across all sheets (`finish`), callouts link to
the details the resolver localized (`add_details`), and the AI linker reads what the
rules left unlinked (`ai_link`), keeping each of its runs as provenance. `persist`
writes annotations and definitions (with embeddings on the prose, for search), the
AI linker's runs, and then every link, deduplicated.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from planlint.ingest.sheet_type import SheetType
from planlint.ingest.vector_geometry import Primitive, TextLabel
from planlint.link.ai_linker import propose_links
from planlint.link.definitions import DefinitionIndex
from planlint.link.linkers import (
    CONFIDENCE,
    dedupe_links,
    link,
    link_details,
    link_general_notes,
    link_identity,
    link_leaders,
    link_mentions,
    link_references,
    link_tags,
    link_topology,
)
from planlint.models import (
    AgentRun,
    Annotation,
    AnnotationRole as R,
    Detail,
    Link,
    LinkKind as K,
    LinkMethod as M,
    PhysicalAsset,
    SheetReference,
)

# Roles worth a vector (prose a person would search for by meaning). Bare tags,
# dimensions and schedule cells are found by keyword; their rows are embedded as
# definitions instead.
_EMBED_ROLES = frozenset({R.NOTE, R.TITLE, R.ROOM_NAME, R.LEGEND, R.CODE_CITATION, R.REVISION})
_SPEC_KINDS = frozenset({"fixture", "finish", "material"})  # persisted by save_specs
# How a measurement's source text grounds it — the MEASURES link's method.
_MEASURE_METHOD = {
    "dimension-grid": M.DIMENSION_LINE,
    "label": M.PROXIMITY,
    "printed-area": M.CONTAINMENT,
    "slope-label": M.PROXIMITY,
}


@dataclass
class PageArtifacts:
    """One processed page as the link graph needs it."""

    sheet_id: str
    page_number: int
    sheet_type: SheetType
    annotations: list[Annotation]
    assets: list[PhysicalAsset] = field(default_factory=list)
    primitives: list[Primitive] = field(default_factory=list)


def annotation_lookup(annotations: Sequence[Annotation]) -> Callable[[TextLabel], str | None]:
    """A resolver from a geometry label (the text that measured an asset) to the
    annotation it became: the same text at the same place, else the merged note
    that contains it."""
    by_text: dict[str, list[Annotation]] = {}
    for ann in annotations:
        by_text.setdefault(ann.text.strip(), []).append(ann)

    def find(label: TextLabel) -> str | None:
        text = label.text.strip()
        for ann in by_text.get(text, []):
            if all(abs(a - b) <= 0.5 for a, b in zip(ann.bbox, label.bbox)):
                return ann.id
        lx0, ly0, lx1, ly1 = label.bbox
        for ann in annotations:
            ax0, ay0, ax1, ay1 = ann.bbox
            if text and text in ann.text and ax0 - 0.5 <= lx0 and ay0 - 0.5 <= ly0 \
                    and lx1 <= ax1 + 0.5 and ly1 <= ay1 + 0.5:
                return ann.id
        return None

    return find


class DocumentLinks:
    """The link graph of one floor-plan document, built during its ingestion."""

    def __init__(
        self,
        document_id: str,
        sheet_ids_by_number: Mapping[str, str],
        definitions: DefinitionIndex,
        spec_ids: Mapping[str, str],
        *,
        project_id: str = "",
    ):
        self.document_id = document_id
        self.project_id = project_id
        self.sheet_ids_by_number = dict(sheet_ids_by_number)
        self.definitions = definitions
        self.spec_ids = dict(spec_ids)
        self.pages: list[PageArtifacts] = []
        self.links: list[Link] = []
        self.agent_runs: list[AgentRun] = []  # the AI linker's trajectories

    def add_page(self, page: PageArtifacts) -> None:
        """Run the page-local linkers. Tags, references and mentions link on any
        sheet (a tag on an elevation still keys its schedule row); geometry-bound
        linking needs the page's assets."""
        self.pages.append(page)
        anns, assets = page.annotations, page.assets
        self.links += link_tags(anns, assets, self.definitions, self.spec_ids)
        self.links += link_references(anns, assets, self.sheet_ids_by_number)
        self.links += link_mentions(anns, assets, self.definitions)
        if assets:
            self.links += link_identity(anns, assets)
            self.links += link_leaders(anns, page.primitives, assets)
            self.links += link_topology(assets)
            self.links += self._evidence_links(page)

    def _evidence_links(self, page: PageArtifacts) -> list[Link]:
        """MEASURES from the text that carried a measurement, and DEFINED_BY from
        the schedule row a width was joined from (the VLM may have read the mark
        without a tag annotation beside it)."""
        by_id = {a.id: a for a in page.annotations}
        out: list[Link] = []
        for asset in page.assets:
            for e in asset.evidence:
                if e.annotation_id in by_id:
                    out.append(
                        link(by_id[e.annotation_id], asset, K.MEASURES,
                             _MEASURE_METHOD.get(e.source, M.PROXIMITY),
                             f"{e.source}: {e.parameter.value.replace('_', ' ')} {e.value:g}")
                    )
                if e.source == "schedule" and e.definition_id:
                    out.append(
                        Link(source_id=asset.id, source_label="PhysicalAsset",
                             target_id=e.definition_id, target_label="Definition",
                             kind=K.DEFINED_BY, method=M.KEY_MATCH,
                             confidence=CONFIDENCE[M.KEY_MATCH], rationale="joined by its mark")
                    )
        return out

    def callout_references(self, sheet_id: str) -> list[SheetReference]:
        """Asset-bound references from text callouts on a sheet — the deterministic
        twin of the VLM's reference markers, so chain resolution works from text."""
        callouts = {
            a.id: a for p in self.pages if p.sheet_id == sheet_id
            for a in p.annotations if a.role is R.CALLOUT and a.key and "/" in a.key
        }
        out: list[SheetReference] = []
        for lk in self.links:
            if lk.kind is K.ANNOTATES and lk.source_id in callouts and lk.target_label == "PhysicalAsset":
                ann = callouts[lk.source_id]
                number, sheet_number = ann.key.split("/", 1)
                out.append(
                    SheetReference(kind="detail", detail_num=number, target_sheet_number=sheet_number,
                                   bbox=ann.bbox, source_asset_id=lk.target_id, confidence=0.9)
                )
        return out

    def add_details(self, details: Sequence[Detail]) -> None:
        keys = {f"{d.number}/{d.sheet_number}": d.id for d in details}
        for page in self.pages:
            self.links += link_details(page.annotations, keys)

    def finish(self) -> None:
        """Document-wide linking once every page is in: general notes govern every
        element of their types, on every sheet."""
        assets = [a for p in self.pages for a in p.assets]
        self.links += link_general_notes(self.definitions.of_kind("general_note"), assets)
        self.links = dedupe_links(self.links)

    async def ai_link(self, model) -> int:
        """AI proposals for each plan sheet's prose the rules left unlinked; role
        refinements are applied to the annotations. Returns links added."""
        linked = {lk.source_id for lk in self.links if lk.source_label == "Annotation"}
        added = 0
        for page in self.pages:
            if not page.assets:
                continue
            links, roles, runs = await propose_links(
                page.annotations, page.assets, self.definitions.all(), page.primitives, model,
                linked=linked, project_id=self.project_id, sheet_id=page.sheet_id,
            )
            self.agent_runs += runs
            if roles:
                page.annotations = [
                    a.model_copy(update={"role": roles[a.id], "role_source": "ai"}) if a.id in roles else a
                    for a in page.annotations
                ]
            self.links += links
            added += len(links)
        self.links = dedupe_links(self.links)
        return added

    async def persist(self, repo, embedder=None) -> dict[str, int]:
        """Write the text layer, the definitions and the links — links last, once
        every node they join exists. Embedding runs off the event loop."""
        annotations = 0
        for page in self.pages:
            if not page.annotations:
                continue
            vectors = None
            prose = [i for i, a in enumerate(page.annotations) if a.role in _EMBED_ROLES]
            if embedder is not None and prose:
                embedded = await asyncio.to_thread(embedder.embed, [page.annotations[i].text for i in prose])
                vectors = [None] * len(page.annotations)
                for i, vector in zip(prose, embedded):
                    vectors[i] = vector
            await repo.save_annotations(page.sheet_id, page.annotations, vectors)
            annotations += len(page.annotations)
        definitions = [d for d in self.definitions.all() if d.kind not in _SPEC_KINDS]
        if definitions:
            vectors = (
                await asyncio.to_thread(embedder.embed, [f"{d.title}: {d.text}" for d in definitions])
                if embedder is not None
                else None
            )
            await repo.save_definitions(self.document_id, definitions, vectors)
        for run in self.agent_runs:  # before the links that name them
            await repo.save_agent_run(run)
        links = dedupe_links(self.links)
        if links:
            await repo.save_links(links)
        return {"annotations": annotations, "definitions": len(definitions), "links": len(links),
                "agent_runs": len(self.agent_runs)}
