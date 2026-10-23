"""DocumentLinks: one document's link graph, accumulated page by page during spatial
ingestion and persisted in one pass once every node it joins exists.

Spatial ingestion hands each processed page over as `PageArtifacts` — its text layer,
its assets (with their finalized measurement evidence) and its vector geometry. The
page-local linkers run there and then. What spans the document waits: general notes
apply to every element of their types across all sheets (`finish`), callouts link to
the details the resolver localized (`add_details`), the AI linker reads what the
rules left unlinked (`ai_link`), keeping each of its runs as provenance, and every
element's reach into the set's views is walked (`view_hops`). `persist` writes
annotations and definitions (with embeddings on the prose, for search), the AI
linker's runs, and then every link, deduplicated.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from planlint.ingest.sheet_type import SheetType
from planlint.ingest.vector_geometry import Primitive, TextLabel, _box_distance
from planlint.link.ai_linker import propose_links
from planlint.link.applies import (
    ViewHop,
    applies_links,
    bind_by_ai,
    bind_page,
    dashed_outlines,
    follow_views,
    title_namer,
    typical_hops,
    view_calls,
)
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
    link_within,
    view_keys,
)
from planlint.models import (
    AgentRun,
    Annotation,
    AnnotationRole as R,
    BBox,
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
_MARK_PT = 12.0  # a vision-read marker's box sits on (or beside) the text it reads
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
        views: Sequence[Detail] = (),
        project_id: str = "",
    ):
        self.document_id = document_id
        self.project_id = project_id
        self.sheet_ids_by_number = dict(sheet_ids_by_number)
        self.definitions = definitions
        self.spec_ids = dict(spec_ids)
        # every numbered view in the set, by the key a callout names it with ('3/A4.0')
        self.views: dict[str, Detail] = {f"{v.number}/{v.sheet_number}": v for v in views}
        self.pages: list[PageArtifacts] = []
        self.links: list[Link] = []
        self.agent_runs: list[AgentRun] = []  # the AI linker's trajectories
        self.hops: list[ViewHop] = []  # each plan reference bound to the elements it marks
        self.marks: dict[str, list[tuple[str, BBox]]] = defaultdict(list)  # sheet → (view key, box) bound
        self.calls: dict[str, list[str]] = {}  # view key → the view keys printed inside it

    def _views_on(self, sheet_id: str) -> list[Detail]:
        return [v for v in self.views.values() if self.sheet_ids_by_number.get(v.sheet_number) == sheet_id]

    def add_page(self, page: PageArtifacts) -> None:
        """Run the page-local linkers. Tags, references and mentions link on any
        sheet (a tag on an elevation still keys its schedule row); geometry-bound
        linking needs the page's assets."""
        self.pages.append(page)
        anns, assets = page.annotations, page.assets
        self.links += link_tags(anns, assets, self.definitions, self.spec_ids)
        self.links += link_references(anns, assets, self.sheet_ids_by_number,
                                      {key: view.id for key, view in self.views.items()})
        self.links += link_within(anns, self._views_on(page.sheet_id))
        self.links += link_mentions(anns, assets, self.definitions)
        if assets:
            self.links += link_identity(anns, assets)
            self.links += link_leaders(anns, page.primitives, assets)
            self.links += link_topology(assets)
            self.links += self._evidence_links(page)
            self._bind(page)

    def _bind(self, page: PageArtifacts) -> None:
        """What each reference on a plan applies to (`link/applies.py`): its hops, a link
        from the reference to each element it marks — and no 'on it' link left from a
        bubble its own geometry bound (a cut's end, an elevation's eye, an outlined
        callout): it is about the elements that geometry spans, not the one it is drawn
        beside, and it seeds no harvest."""
        hops = bind_page(page.annotations, page.assets, self.links, dashed_outlines(page.primitives), self.views)
        self.hops += hops
        marks: dict[str, set[str]] = defaultdict(set)
        for hop in hops:
            marks[hop.via].add(hop.asset_id)
        self.marks[page.sheet_id] += [(key, a.bbox) for a in page.annotations if a.id in marks for key in view_keys(a)]
        callouts = {a.id for a in page.annotations if a.role is R.CALLOUT}
        by_geometry = {hop.via for hop in hops if hop.method == M.GEOMETRY} & callouts
        self.links = [
            lk for lk in self.links
            if not (lk.source_id in callouts and lk.source_id in marks and lk.kind is K.ANNOTATES
                    and lk.method is M.PROXIMITY
                    and (lk.source_id in by_geometry or lk.target_id not in marks[lk.source_id]))
        ]
        said = {(lk.source_id, lk.target_id) for lk in self.links if lk.kind in (K.ANNOTATES, K.MENTIONS)}
        self.links += [lk for lk in applies_links(hops) if (lk.source_id, lk.target_id) not in said]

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
        """Views the resolver located by vision that no title bar announced: they join
        the set's views and the references naming them land on them."""
        found = {f"{d.number}/{d.sheet_number}": d for d in details}
        new = {key: d for key, d in found.items() if key not in self.views}
        self.views.update(new)
        keys = {key: d.id for key, d in new.items()}
        for page in self.pages:
            self.links += link_details(page.annotations, keys)
            self.links += link_within(page.annotations, [d for d in new.values()
                                                         if self.sheet_ids_by_number.get(d.sheet_number) == page.sheet_id])

    def finish(self) -> None:
        """Document-wide linking once every page is in: general notes govern every
        element of their types, on every sheet."""
        assets = [a for p in self.pages for a in p.assets]
        self.links += link_general_notes(self.definitions.of_kind("general_note"), assets)
        self.links = dedupe_links(self.links)

    async def ai_link(self, model) -> int:
        """AI proposals for each plan sheet's prose the rules left unlinked; role
        refinements are applied to the annotations. Returns links added."""
        # Text the rules already tied to an element or a schedule row; a link to a view or a
        # sheet says where the text points, not which element it is about.
        linked = {lk.source_id for lk in self.links
                  if lk.source_label == "Annotation" and lk.target_label in ("PhysicalAsset", "Definition")}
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

    def bound(self, sheet_id: str, key: str, box: BBox) -> bool:
        """Whether a reference to `key` printed at `box` on a sheet was bound to the
        elements it marks (a marker read by vision, matched to the text it sits on)."""
        return any(k == key and _box_distance(b, box) <= _MARK_PT for k, b in self.marks.get(sheet_id, ()))

    def view_hops(self) -> list[ViewHop]:
        """Every element's reach into the set's views: the references bound on each plan,
        the typical details no reference names (wherever their titles fit) and, breadth
        first, the finer views each view calls out — then, only for what the rules reached
        nothing through, the references the AI linker placed."""
        self.calls = {}
        for page in self.pages:
            for key, called in view_calls(page.annotations, self._views_on(page.sheet_id)).items():
                known = self.calls.setdefault(key, [])
                known += [k for k in called if k not in known]
        bound = {hop.via for hop in self.hops}
        by_ai = [hop for page in self.pages if page.assets
                 for hop in bind_by_ai(page.annotations, self.links, bound)]
        names = title_namer(page.assets for page in self.pages)
        referenced = {key for page in self.pages for a in page.annotations for key in view_keys(a)}
        typical = typical_hops(self.views, referenced, (page.assets for page in self.pages if page.assets), names)
        ruled = follow_views(self.hops + typical, self.views, self.calls, names)
        reached = {(hop.asset_id, hop.key) for hop in ruled}
        return ruled + [hop for hop in follow_views(by_ai, self.views, self.calls, names)
                        if (hop.asset_id, hop.key) not in reached]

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
