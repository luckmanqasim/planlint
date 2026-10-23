"""GraphRepository: every Cypher statement in the system lives here.

All writes are parameterized; relationship types and node labels are interpolated
only from closed sets — the VerdictType and LinkKind enums and the NodeLabel set —
never from user input.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Sequence
from typing import Any, get_args

from neo4j import AsyncDriver

from planlint.config import settings
from planlint.models import (
    AgentRun,
    Annotation,
    CheckResult,
    Constraint,
    Definition,
    Detail,
    DetailLink,
    Link,
    LinkKind,
    MeasurementEvidence,
    NodeLabel,
    PhysicalAsset,
    RegulationClause,
    SheetReference,
    Spec,
    VerdictType,
)

_NODE_LABELS: frozenset[str] = frozenset(get_args(NodeLabel))
_LINK_KINDS: list[str] = [kind.value for kind in LinkKind]
# How a node is presented when it is the other end of a link (a NodeRef).
_REF_LABEL_ORDER = ("Annotation", "PhysicalAsset", "Definition", "Detail", "Sheet", "Regulation")
_BATCH = 1000  # rows per UNWIND write
# What a reviewer reads among the text printed inside a view (dimensions and tags are counted).
VIEW_NOTE_ROLES = ["note", "title", "code_citation", "legend", "other"]
_VIEW_NOTES = 60
_WORDY = re.compile(r"[A-Za-z]")
_RRF_K = 60  # reciprocal-rank-fusion constant (search)
# The labels an agent tool may open by id, one OPTIONAL MATCH each (every label has
# a unique id constraint, so each matches at most one node).
_ID_LOOKUP = (
    "OPTIONAL MATCH (n1:Annotation {id: nid}) OPTIONAL MATCH (n2:PhysicalAsset {id: nid}) "
    "OPTIONAL MATCH (n3:Definition {id: nid}) OPTIONAL MATCH (n4:Detail {id: nid}) "
    "OPTIONAL MATCH (n5:Sheet {id: nid}) OPTIONAL MATCH (n6:Regulation {id: nid}) "
    "WITH nid, coalesce(n1, n2, n3, n4, n5, n6) AS n WHERE n IS NOT NULL "
)
_LUCENE_SPECIAL = re.compile(r'([+\-!(){}\[\]^"~*?:\\/]|&&|\|\|)')


def _node(var: str) -> str:
    """A node's display fields (never its embedding), plus the sheet it sits on and
    its labels — enough for the UI to name it and jump to it."""
    return (
        f"{var} {{.id, .title, .label, .text, .type, .role, .key, .kind, .clause_id, "
        f".sheet_number, .number, .page_number, .page, .bbox, .document_id, .fields, "
        f"sheet_id: coalesce({var}.sheet_id, head([(sx:Sheet)-->({var}) | sx.id])), "
        f"labels: labels({var})}}"
    )


def _link_rows(var: str) -> str:
    """Every link edge into and out of `var`, each with its far end as a node."""
    edge = (
        "kind: type(r), method: r.method, confidence: r.confidence, rationale: r.rationale, "
        "agent_run_id: r.agent_run_id"
    )
    return (
        f"[({var})-[r]->(t) WHERE type(r) IN $kinds | {{{edge}, direction: 'out', node: {_node('t')}}}] + "
        f"[(t)-[r]->({var}) WHERE type(r) IN $kinds | {{{edge}, direction: 'in', node: {_node('t')}}}]"
    )


def node_ref(raw: dict) -> dict:
    """A graph node's projection (`_node`) as the NodeRef shape the API returns."""
    labels = raw.get("labels") or []
    label = next((lbl for lbl in _REF_LABEL_ORDER if lbl in labels), labels[0] if labels else "")
    number, sheet_number = raw.get("number"), raw.get("sheet_number")
    if label == "Annotation":
        title, subtitle = raw.get("text") or "", raw.get("role") or "text"
    elif label == "PhysicalAsset":
        kind = (raw.get("type") or "element").replace("_", " ")
        title, subtitle = raw.get("label") or kind, kind
    elif label == "Definition":
        title = raw.get("title") or f"{raw.get('kind') or ''} {raw.get('key') or ''}".strip()
        subtitle = raw.get("kind") or "definition"
    elif label == "Detail":
        title = f"{number}/{sheet_number}" + (f" {raw['title']}" if raw.get("title") else "")
        subtitle = raw.get("kind") or "detail"
    elif label == "Sheet":
        title = " — ".join(x for x in (sheet_number, raw.get("title")) if x) or "sheet"
        subtitle = "sheet"
    else:  # Regulation
        title = f"{raw.get('clause_id') or ''} {raw.get('title') or ''}".strip()
        subtitle = "clause"
    fields = raw.get("fields")
    return {
        "label": label,
        "id": raw.get("id"),
        "title": title,
        "subtitle": subtitle,
        "text": raw.get("text") if label in ("Definition", "Regulation") else None,
        "role": raw.get("role"),
        "kind": raw.get("kind"),
        "type": raw.get("type"),
        "key": f"{number}/{sheet_number}" if label == "Detail" else raw.get("key"),  # a view by its callout
        "fields": json.loads(fields) if isinstance(fields, str) else (fields or None),
        "sheet_id": raw.get("id") if label == "Sheet" else raw.get("sheet_id"),
        "page_number": raw.get("page") if label == "Regulation" else raw.get("page_number"),
        "bbox": raw.get("bbox"),
        "document_id": raw.get("document_id"),
    }


def _links(rows: list[dict]) -> list[dict]:
    return [{**row, "node": node_ref(row["node"])} for row in rows]


def _agent_run(raw: dict) -> dict:
    return {
        **raw,
        "steps": json.loads(raw.get("steps") or "[]"),
        "output": json.loads(raw.get("output") or "{}"),
    }


def _batches(rows: Sequence[dict], size: int = _BATCH) -> Iterator[list[dict]]:
    for start in range(0, len(rows), size):
        yield list(rows[start:start + size])


# Distinct words a search sends to the full-text index. Lucene refuses a query of
# more than 1024 clauses, and no search needs more than a sentence's worth of words.
MAX_SEARCH_TERMS = 32


def _lucene(query: str) -> str:
    """A safe full-text query: each word escaped, plain words prefix-matched, plus
    the phrase as typed boosted so an exact phrase ranks first — bounded however long
    the input (the first MAX_SEARCH_TERMS distinct words, and as many typed words)."""
    typed = query.split()
    words: dict[str, str] = {}  # distinct words, first spelling and order kept
    for word in typed:
        if len(words) == MAX_SEARCH_TERMS:
            break
        words.setdefault(word.casefold(), word)
    parts = []
    for word in words.values():
        escaped = _LUCENE_SPECIAL.sub(r"\\\1", word)
        parts.append(f"{escaped}*" if word.isalnum() else escaped)
    phrase = typed[:MAX_SEARCH_TERMS]
    if len(phrase) > 1:
        parts.insert(0, f'"{_LUCENE_SPECIAL.sub(r"\\\1", " ".join(phrase))}"^3')
    return " ".join(parts)


class GraphRepository:
    """The sole gateway to Neo4j — one method per graph operation, all
    parameterized. Swappable with `FakeRepository` in tests via `create_app`."""

    def __init__(self, driver: AsyncDriver, database: str = "neo4j"):
        self._driver = driver
        self._db = database

    async def _run(self, query: str, **params: Any) -> list[dict]:
        async with self._driver.session(database=self._db) as session:
            result = await session.run(query, **params)
            return [record.data() async for record in result]

    # ------------------------------------------------------------- schema

    async def init_schema(self) -> None:
        for label in (
            "Project", "Document", "Sheet", "PhysicalAsset", "Regulation", "Constraint",
            "Spec", "Detail", "Annotation", "Definition", "AgentRun",
        ):
            await self._run(
                f"CREATE CONSTRAINT {label.lower()}_id IF NOT EXISTS "
                f"FOR (n:{label}) REQUIRE n.id IS UNIQUE"
            )
        for index, label in (
            ("regulation_embedding", "Regulation"),
            ("annotation_embedding", "Annotation"),
            ("definition_embedding", "Definition"),
        ):
            await self._run(
                f"CREATE VECTOR INDEX {index} IF NOT EXISTS "
                f"FOR (n:{label}) ON (n.embedding) "
                "OPTIONS {indexConfig: {`vector.dimensions`: $dims, "
                "`vector.similarity_function`: 'cosine'}}",
                dims=settings.embed_dimensions,
            )
        # Lookups the link graph makes by project/document, and citation matching.
        for name, label, props in (
            ("annotation_project", "Annotation", "n.project_id"),
            ("annotation_document", "Annotation", "n.document_id"),
            ("definition_project", "Definition", "n.project_id"),
            ("definition_document", "Definition", "n.document_id"),
            ("regulation_clause", "Regulation", "n.project_id, n.clause_id"),
        ):
            await self._run(f"CREATE INDEX {name} IF NOT EXISTS FOR (n:{label}) ON ({props})")
        await self._run(
            "CREATE FULLTEXT INDEX planlint_text IF NOT EXISTS "
            "FOR (n:Annotation|Definition|PhysicalAsset|Sheet|Regulation) "
            "ON EACH [n.text, n.key, n.label, n.title, n.sheet_number, n.clause_id]"
        )

    # ------------------------------------------------------------ projects

    async def create_project(self, project_id: str, name: str) -> None:
        await self._run(
            "CREATE (p:Project {id: $id, name: $name, created_at: datetime()})",
            id=project_id,
            name=name,
        )

    async def get_project(self, project_id: str) -> dict | None:
        rows = await self._run(
            "MATCH (p:Project {id: $id}) RETURN p {.id, .name} AS p", id=project_id
        )
        return rows[0]["p"] if rows else None

    async def _delete_owned(self, labels: Sequence[str], key: str, value: str) -> None:
        """DETACH DELETE every node of `labels` owned by a project/document (`key` is
        project_id or document_id), in batched transactions so a large text layer
        can't blow up one transaction."""
        for label in labels:
            await self._run(
                f"MATCH (n:{label} {{{key}: $value}}) "
                "CALL (n) { DETACH DELETE n } IN TRANSACTIONS OF 5000 ROWS",
                value=value,
            )

    async def delete_project(self, project_id: str) -> list[str] | None:
        """Delete a project and everything under it: documents, sheets, assets, the
        link graph (annotations, definitions, details, specs), regulations,
        constraints, and (via DETACH) every verdict and link edge. Returns the
        document file paths so the caller can clean up disk, or None if the project
        doesn't exist."""
        rows = await self._run(
            "MATCH (p:Project {id: $pid}) OPTIONAL MATCH (p)-[:HAS_DOCUMENT]->(d:Document) "
            "RETURN p.id AS id, [x IN collect(d) | x.path] AS paths",
            pid=project_id,
        )
        if not rows:
            return None
        await self._run(
            "MATCH (:Project {id: $pid})-[:HAS_DOCUMENT]->(:Document)-[:HAS_CLAUSE]->"
            "(:Regulation)-[:DEFINES]->(c:Constraint) DETACH DELETE c",
            pid=project_id,
        )
        await self._delete_owned(
            ("Annotation", "Definition", "Spec", "Detail", "PhysicalAsset", "Sheet",
             "Regulation", "Document", "AgentRun"),
            "project_id", project_id,
        )
        await self._run("MATCH (p:Project {id: $pid}) DETACH DELETE p", pid=project_id)
        return rows[0]["paths"]

    async def list_projects(self) -> list[dict]:
        return await self._run(
            "MATCH (p:Project) "
            "OPTIONAL MATCH (p)-[:HAS_DOCUMENT]->(d:Document) "
            "RETURN p.id AS id, p.name AS name, toString(p.created_at) AS created_at, "
            "count(d) AS document_count ORDER BY created_at DESC"
        )

    # ----------------------------------------------------------- documents

    async def create_document(
        self, document_id: str, project_id: str, kind: str, filename: str, path: str
    ) -> None:
        await self._run(
            "MATCH (p:Project {id: $project_id}) "
            "CREATE (p)-[:HAS_DOCUMENT]->(:Document {id: $id, kind: $kind, filename: $filename, "
            "path: $path, pdf_type: null, ingested: false, project_id: $project_id})",
            project_id=project_id,
            id=document_id,
            kind=kind,
            filename=filename,
            path=path,
        )

    async def get_document(self, document_id: str) -> dict | None:
        rows = await self._run(
            "MATCH (d:Document {id: $id}) RETURN d { .* } AS doc", id=document_id
        )
        return rows[0]["doc"] if rows else None

    async def get_documents(self, project_id: str) -> list[dict]:
        return [
            row["doc"]
            for row in await self._run(
                "MATCH (:Project {id: $pid})-[:HAS_DOCUMENT]->(d:Document) "
                "RETURN d { .* } AS doc ORDER BY d.filename",
                pid=project_id,
            )
        ]

    async def delete_document(self, document_id: str) -> dict | None:
        """Delete one document and its subtree. A floorplan owns sheets, assets and
        its link graph; a codebook owns regulations/constraints. DETACH DELETE also
        removes verdict and link edges touching the deleted nodes, so surviving
        assets simply lose verdicts (and citation links) against a deleted codebook
        — no orphan edges are possible. Returns {path, kind, project_id} for disk
        cleanup, or None if the document doesn't exist."""
        rows = await self._run(
            "MATCH (d:Document {id: $id}) "
            "RETURN d.path AS path, d.kind AS kind, d.project_id AS project_id",
            id=document_id,
        )
        if not rows:
            return None
        await self._run(
            "MATCH (:Document {id: $id})-[:HAS_CLAUSE]->(:Regulation)-[:DEFINES]->(c:Constraint) "
            "DETACH DELETE c",
            id=document_id,
        )
        await self._run(
            "MATCH (:Document {id: $id})-[:HAS_SHEET]->(:Sheet)-[:CONTAINS]->(a:PhysicalAsset) "
            "DETACH DELETE a",
            id=document_id,
        )
        await self._delete_owned(
            ("Annotation", "Definition", "Spec", "Detail", "Regulation"), "document_id", document_id
        )
        await self._run(
            "MATCH (:Document {id: $id})-[:HAS_SHEET]->(s:Sheet) DETACH DELETE s", id=document_id
        )
        await self._run("MATCH (d:Document {id: $id}) DETACH DELETE d", id=document_id)
        return rows[0]

    async def reset_document_ingestion(self, document_id: str) -> None:
        """Force a floor plan to be ingested again on the next run: its sheets, assets
        (with all verdict edges), details, annotations and parsed definitions are
        removed first, so the re-ingest starts clean instead of orphaning or
        duplicating them. Specs survive — they are re-MERGEd by code."""
        await self._run(
            "MATCH (:Document {id: $id})-[:HAS_SHEET]->(:Sheet)-[:CONTAINS]->(a:PhysicalAsset) "
            "DETACH DELETE a",
            id=document_id,
        )
        await self._delete_owned(("Annotation", "Detail"), "document_id", document_id)
        await self._run(
            "MATCH (n:Definition {document_id: $id}) WHERE NOT n:Spec DETACH DELETE n",
            id=document_id,
        )
        await self._run(
            "MATCH (:Document {id: $id})-[:HAS_SHEET]->(s:Sheet) DETACH DELETE s", id=document_id
        )
        await self._run("MATCH (d:Document {id: $id}) SET d.ingested = false", id=document_id)

    async def set_document_manual_scale(self, document_id: str, scale_text: str) -> None:
        """Store a user-entered scale and force a clean re-ingestion with it."""
        await self.reset_document_ingestion(document_id)
        await self._run(
            "MATCH (d:Document {id: $id}) SET d.manual_scale_text = $scale_text",
            id=document_id,
            scale_text=scale_text,
        )

    async def set_document_conventions(
        self, document_id: str, conventions: dict | None, agent_run_id: str | None
    ) -> None:
        """Record the drafting conventions a floor plan's latest ingestion used, and the
        learner run behind them; None clears them (nothing learned, or no learner)."""
        await self._run(
            "MATCH (d:Document {id: $id}) SET d.conventions = $conventions, d.conventions_run = $rid",
            id=document_id,
            conventions=json.dumps(conventions) if conventions is not None else None,
            rid=agent_run_id,
        )

    async def mark_ingested(self, document_id: str, pdf_type: str | None = None) -> None:
        await self._run(
            "MATCH (d:Document {id: $id}) SET d.ingested = true, "
            "d.pdf_type = coalesce($pdf_type, d.pdf_type)",
            id=document_id,
            pdf_type=pdf_type,
        )

    # -------------------------------------------------------------- sheets

    async def create_sheet(
        self,
        sheet_id: str,
        document_id: str,
        page_number: int,
        width: float,
        height: float,
        scale_text: str | None,
        scale_in_per_point: float | None,
        sheet_number: str | None = None,
        title: str | None = None,
    ) -> None:
        await self._run(
            "MATCH (d:Document {id: $document_id}) "
            "MERGE (d)-[:HAS_SHEET]->(s:Sheet {id: $id}) "
            "SET s.page_number = $page_number, s.width = $width, s.height = $height, "
            "s.scale_text = $scale_text, s.scale_in_per_point = $scale_in_per_point, "
            "s.sheet_number = $sheet_number, s.title = $title, "
            "s.project_id = d.project_id, s.document_id = d.id",
            document_id=document_id,
            id=sheet_id,
            page_number=page_number,
            width=width,
            height=height,
            scale_text=scale_text,
            scale_in_per_point=scale_in_per_point,
            sheet_number=sheet_number,
            title=title,
        )

    async def set_sheet_scale(
        self, sheet_id: str, scale_text: str, scale_in_per_point: float
    ) -> None:
        await self._run(
            "MATCH (s:Sheet {id: $id}) "
            "SET s.scale_text = $scale_text, s.scale_in_per_point = $scale_in_per_point",
            id=sheet_id,
            scale_text=scale_text,
            scale_in_per_point=scale_in_per_point,
        )

    async def get_sheet(self, sheet_id: str) -> dict | None:
        rows = await self._run("MATCH (s:Sheet {id: $id}) RETURN s { .* } AS s", id=sheet_id)
        return rows[0]["s"] if rows else None

    # -------------------------------------------------------------- assets

    async def upsert_assets(self, sheet_id: str, assets: list[PhysicalAsset]) -> None:
        await self._run(
            "MATCH (s:Sheet {id: $sheet_id}) "
            "UNWIND $assets AS a "
            "MERGE (s)-[:CONTAINS]->(n:PhysicalAsset {id: a.id}) "
            "SET n.type = a.type, n.label = a.label, n.bbox = a.bbox, "
            "n.confidence = a.confidence, n.source = a.source, "
            "n.measurements = a.measurements, n.evidence = a.evidence, "
            "n.grid_ref = a.grid_ref, n.sheet_id = s.id, n.project_id = s.project_id",
            sheet_id=sheet_id,
            assets=[
                {
                    "id": asset.id,
                    "type": asset.type.value,
                    "label": asset.label,
                    "bbox": list(asset.bbox),
                    "confidence": asset.confidence,
                    "source": asset.source,
                    "measurements": json.dumps(
                        {k.value: v for k, v in asset.measurements.items()}
                    ),
                    "evidence": json.dumps([e.model_dump(mode="json") for e in asset.evidence]),
                    "grid_ref": asset.grid_ref,
                }
                for asset in assets
            ],
        )

    async def update_asset_measurements(
        self,
        asset_id: str,
        measurements: dict,
        source: str,
        confidence: float,
        evidence: list[MeasurementEvidence] | None = None,
    ) -> None:
        """Overwrite an asset's measurements/provenance with a merged set (the
        caller merges locally, then writes the whole map) — used when a dimension
        harvested from a referenced detail/section sheet enriches the asset. The
        evidence list is replaced only when one is given."""
        await self._run(
            "MATCH (a:PhysicalAsset {id: $id}) "
            "SET a.measurements = $m, a.source = $source, a.confidence = $confidence, "
            "a.evidence = coalesce($evidence, a.evidence)",
            id=asset_id,
            m=json.dumps(
                {getattr(k, "value", k): v for k, v in measurements.items()}
            ),
            source=source,
            confidence=confidence,
            evidence=(
                json.dumps([e.model_dump(mode="json") for e in evidence])
                if evidence is not None
                else None
            ),
        )

    async def get_assets(self, project_id: str) -> list[dict]:
        rows = await self._run(
            "MATCH (s:Sheet {project_id: $pid})-[:CONTAINS]->(a:PhysicalAsset) "
            "RETURN a { .* } AS asset, s.id AS sheet_id",
            pid=project_id,
        )
        out = []
        for row in rows:
            asset = row["asset"]
            asset["measurements"] = json.loads(asset.get("measurements") or "{}")
            asset["evidence"] = json.loads(asset.get("evidence") or "[]")
            asset["sheet_id"] = row["sheet_id"]
            out.append(asset)
        return out

    async def save_details(
        self,
        document_id: str,
        details: list[Detail],
        links: list[DetailLink],
        see_also: Sequence[tuple[Detail, Detail]] = (),
    ) -> None:
        """Create the document's `Detail` nodes — one per (sheet, number), with the
        content harvested from their region — then each asset's `DETAILED_BY` hop
        (its depth, how it was made and the reference it came from) and the `SEE_ALSO`
        edges from a view to the views it calls out (`see_also`, and the resolver's
        parent links). MERGEd on (document, sheet_number, number) so re-runs are
        idempotent; the lookups go through this document's sheets, so a stale node can
        never be matched."""
        await self._run(
            "MATCH (d:Document {id: $document_id}) "
            "UNWIND $details AS dt "
            "MATCH (d)-[:HAS_SHEET]->(s:Sheet {sheet_number: dt.sheet_number}) "
            "MERGE (s)-[:HAS_DETAIL]->(n:Detail {document_id: $document_id, "
            "sheet_number: dt.sheet_number, number: dt.number}) "
            "SET n.id = dt.id, n.title = dt.title, n.scale = dt.scale, n.bbox = dt.bbox, n.kind = dt.kind, "
            "n.measurements = dt.measurements, n.notes = dt.notes, "
            "n.sheet_id = s.id, n.project_id = d.project_id",
            document_id=document_id,
            details=[
                {
                    "id": dt.id,
                    "sheet_number": dt.sheet_number,
                    "number": dt.number,
                    "title": dt.title,
                    "scale": dt.scale,
                    "bbox": list(dt.bbox),
                    "kind": dt.kind,
                    "measurements": json.dumps(
                        {k.value: v for k, v in dt.measurements.items()}
                    ),
                    "notes": dt.notes,
                }
                for dt in details
            ],
        )
        await self._run(
            "UNWIND $links AS lk "
            "MATCH (a:PhysicalAsset {id: lk.asset_id}) "
            "MATCH (:Document {id: $document_id})-[:HAS_SHEET]->(:Sheet)-[:HAS_DETAIL]->"
            "(n:Detail {sheet_number: lk.sheet_number, number: lk.number}) "
            "MERGE (a)-[r:DETAILED_BY]->(n) SET r.kind = lk.kind, r.depth = lk.depth, "
            "r.method = lk.method, r.rationale = lk.rationale, r.via = lk.via, r.parent = lk.parent",
            document_id=document_id,
            links=[lk.model_dump() for lk in links],
        )
        # Chain edges: parent detail → the detail its region references.
        await self._run(
            "UNWIND $chain AS lk "
            "MATCH (:Document {id: $document_id})-[:HAS_SHEET]->(:Sheet)-[:HAS_DETAIL]->"
            "(p:Detail {sheet_number: lk.psheet, number: lk.pnum}) "
            "MATCH (:Document {id: $document_id})-[:HAS_SHEET]->(:Sheet)-[:HAS_DETAIL]->"
            "(c:Detail {sheet_number: lk.csheet, number: lk.cnum}) "
            "MERGE (p)-[:SEE_ALSO]->(c)",
            document_id=document_id,
            chain=[
                {
                    "psheet": dt.parent_sheet, "pnum": dt.parent_number,
                    "csheet": dt.sheet_number, "cnum": dt.number,
                }
                for dt in details
                if dt.parent_sheet and dt.parent_number
            ] + [
                {
                    "psheet": parent.sheet_number, "pnum": parent.number,
                    "csheet": child.sheet_number, "cnum": child.number,
                }
                for parent, child in see_also
            ],
        )

    # ---------------------------------------------------------- references

    async def save_references(
        self, document_id: str, references: list[SheetReference]
    ) -> None:
        """Link each grounded, asset-bound reference to its target sheet (matched
        by sheet_number within the document). A reference whose target sheet isn't
        in the document, or which points at the asset's own sheet, is skipped. The
        edge is a plain relationship, so DETACH DELETE of either end removes it."""
        await self._run(
            "UNWIND $refs AS ref "
            "MATCH (a:PhysicalAsset {id: ref.source_asset_id}) "
            "MATCH (:Document {id: $document_id})-[:HAS_SHEET]->"
            "(target:Sheet {sheet_number: ref.target}) "
            "MATCH (src:Sheet)-[:CONTAINS]->(a) WHERE target <> src "
            "MERGE (a)-[r:REFERENCES {detail_num: ref.detail_num, "
            "target_sheet: ref.target}]->(target) "
            "SET r.kind = ref.kind, r.confidence = ref.confidence",
            document_id=document_id,
            refs=[
                {
                    "source_asset_id": r.source_asset_id,
                    "target": r.target_sheet_number,
                    "detail_num": r.detail_num,
                    "kind": r.kind,
                    "confidence": r.confidence,
                }
                for r in references
                if r.source_asset_id
            ],
        )

    async def save_specs(
        self,
        document_id: str,
        spec_index: dict[str, Spec],
        links: list[tuple[str, str]],
    ) -> None:
        """Create every fixture/finish `Spec` node in the index — also labelled
        `:Definition`, so a spec tag resolves like any other tag — and the
        `SPECIFIED_BY` edges from the assets that carry a code. Specs are MERGEd on
        (document, code) so re-runs are idempotent; the edge is plain, so DETACH
        DELETE of either end cleans it up."""
        await self._run(
            "MATCH (d:Document {id: $document_id}) "
            "UNWIND $specs AS s "
            "MERGE (d)-[:HAS_SPEC]->(sp:Spec {document_id: $document_id, code: s.code}) "
            "SET sp:Definition, sp.id = s.id, sp.category = s.category, "
            "sp.description = s.description, sp.kind = s.category, sp.key = s.code, "
            "sp.title = s.code, sp.text = s.description, sp.sheet_id = s.sheet_id, "
            "sp.page_number = s.page_number, sp.bbox = s.bbox, sp.project_id = d.project_id",
            document_id=document_id,
            specs=[
                {
                    "id": s.id, "code": s.code, "category": s.category,
                    "description": s.description, "sheet_id": s.sheet_id,
                    "page_number": s.page_number,
                    "bbox": list(s.bbox) if s.bbox else None,
                }
                for s in spec_index.values()
            ],
        )
        await self._run(
            "UNWIND $pairs AS p "
            "MATCH (a:PhysicalAsset {id: p.asset_id}) "
            "MATCH (:Document {id: $document_id})-[:HAS_SPEC]->"
            "(sp:Spec {document_id: $document_id, code: p.code}) "
            "MERGE (a)-[:SPECIFIED_BY]->(sp)",
            document_id=document_id,
            pairs=[{"asset_id": a, "code": c} for a, c in sorted(set(links))],
        )

    # ---------------------------------------------------------- link graph

    async def save_annotations(
        self,
        sheet_id: str,
        annotations: list[Annotation],
        embeddings: Sequence[list[float] | None] | None = None,
    ) -> None:
        """Write a sheet's text layer — every annotation, owned by the sheet — with
        an embedding on the prose ones (`None` leaves a row unembedded)."""
        vectors = list(embeddings) if embeddings is not None else [None] * len(annotations)
        rows = [
            {
                **ann.model_dump(mode="json", exclude={"sheet_id"}),
                "bbox": list(ann.bbox),
                "embedding": vector,
            }
            for ann, vector in zip(annotations, vectors)
        ]
        for batch in _batches(rows):
            await self._run(
                "MATCH (d:Document)-[:HAS_SHEET]->(s:Sheet {id: $sheet_id}) "
                "UNWIND $rows AS r "
                "MERGE (s)-[:HAS_ANNOTATION]->(a:Annotation {id: r.id}) "
                "SET a.text = r.text, a.bbox = r.bbox, a.role = r.role, "
                "a.font_size = r.font_size, a.source = r.source, a.role_source = r.role_source, "
                "a.confidence = r.confidence, a.key = r.key, a.value = r.value, a.unit = r.unit, "
                "a.citations = r.citations, a.refs = r.refs, a.callouts = r.callouts, "
                "a.page_number = r.page_number, "
                "a.sheet_id = s.id, a.document_id = d.id, a.project_id = s.project_id "
                "WITH a, r WHERE r.embedding IS NOT NULL "
                "CALL db.create.setNodeVectorProperty(a, 'embedding', r.embedding)",
                sheet_id=sheet_id,
                rows=batch,
            )

    async def save_definitions(
        self,
        document_id: str,
        definitions: list[Definition],
        embeddings: Sequence[list[float] | None] | None = None,
    ) -> None:
        """Write a document's definitions (schedule rows, keynotes, general notes)."""
        vectors = list(embeddings) if embeddings is not None else [None] * len(definitions)
        rows = [
            {
                "id": d.id, "kind": d.kind, "key": d.key, "title": d.title, "text": d.text,
                "fields": json.dumps(d.fields), "applies_to": [t.value for t in d.applies_to],
                "citations": d.citations, "sheet_id": d.sheet_id, "page_number": d.page_number,
                "bbox": list(d.bbox) if d.bbox else None, "embedding": vector,
            }
            for d, vector in zip(definitions, vectors)
        ]
        for batch in _batches(rows):
            await self._run(
                "MATCH (d:Document {id: $document_id}) "
                "UNWIND $rows AS r "
                "MERGE (d)-[:HAS_DEFINITION]->(n:Definition {id: r.id}) "
                "SET n.kind = r.kind, n.key = r.key, n.title = r.title, n.text = r.text, "
                "n.fields = r.fields, n.applies_to = r.applies_to, n.citations = r.citations, "
                "n.sheet_id = r.sheet_id, n.page_number = r.page_number, n.bbox = r.bbox, "
                "n.document_id = d.id, n.project_id = d.project_id "
                "WITH n, r WHERE r.embedding IS NOT NULL "
                "CALL db.create.setNodeVectorProperty(n, 'embedding', r.embedding)",
                document_id=document_id,
                rows=batch,
            )

    async def save_links(self, links: list[Link]) -> None:
        """MERGE link edges, one statement per (kind, source label, target label) —
        all three interpolated only from the closed LinkKind / NodeLabel sets."""
        groups: dict[tuple[str, str, str], list[dict]] = {}
        for lk in links:
            if lk.source_label not in _NODE_LABELS or lk.target_label not in _NODE_LABELS:
                raise ValueError(f"unknown node label in {lk!r}")
            groups.setdefault((LinkKind(lk.kind).value, lk.source_label, lk.target_label), []).append(
                {
                    "source_id": lk.source_id, "target_id": lk.target_id,
                    "method": lk.method.value, "confidence": lk.confidence,
                    "rationale": lk.rationale, "agent_run_id": lk.agent_run_id,
                }
            )
        for (kind, source_label, target_label), rows in groups.items():
            for batch in _batches(rows):
                await self._run(
                    f"UNWIND $links AS l "
                    f"MATCH (s:{source_label} {{id: l.source_id}}) "
                    f"MATCH (t:{target_label} {{id: l.target_id}}) "
                    f"MERGE (s)-[r:{kind}]->(t) "
                    "SET r.method = l.method, r.confidence = l.confidence, r.rationale = l.rationale, "
                    "r.agent_run_id = l.agent_run_id",
                    links=batch,
                )

    async def link_citations(self, project_id: str) -> int:
        """MERGE `CITES` from every annotation/definition that cites a clause id to
        the project's regulation with exactly that clause id. Idempotent; re-run
        each verification so a codebook added after the plan still gets linked."""
        total = 0
        for label in ("Annotation", "Definition"):
            rows = await self._run(
                f"MATCH (n:{label} {{project_id: $pid}}) WHERE size(coalesce(n.citations, [])) > 0 "
                "UNWIND n.citations AS cid "
                "MATCH (r:Regulation {project_id: $pid, clause_id: cid}) "
                "MERGE (n)-[c:CITES]->(r) "
                "SET c.method = 'key-match', c.confidence = 0.95, c.rationale = 'cites ' + cid "
                "RETURN count(c) AS linked",
                pid=project_id,
            )
            total += rows[0]["linked"] if rows else 0
        return total

    async def get_sheet_annotations(self, sheet_id: str) -> list[dict]:
        """A sheet's text layer, each annotation with its links in and out."""
        rows = await self._run(
            "MATCH (:Sheet {id: $sheet_id})-[:HAS_ANNOTATION]->(a:Annotation) "
            "RETURN a {.id, .sheet_id, .page_number, .text, .bbox, .role, .font_size, .source, "
            ".role_source, .confidence, .key, .value, .unit, .citations, .refs} AS annotation, "
            f"{_link_rows('a')} AS links "
            "ORDER BY a.bbox[1], a.bbox[0]",
            sheet_id=sheet_id,
            kinds=_LINK_KINDS,
        )
        return [{**row["annotation"], "links": _links(row["links"])} for row in rows]

    async def annotation_context(self, annotation_id: str) -> dict | None:
        rows = await self._run(
            "MATCH (s:Sheet)-[:HAS_ANNOTATION]->(a:Annotation {id: $id}) "
            "RETURN a {.id, .sheet_id, .page_number, .text, .bbox, .role, .font_size, .source, "
            ".role_source, .confidence, .key, .value, .unit, .citations, .refs} AS annotation, "
            "s.sheet_number AS sheet_number, s.document_id AS document_id, "
            f"{_link_rows('a')} AS links",
            id=annotation_id,
            kinds=_LINK_KINDS,
        )
        if not rows:
            return None
        row = rows[0]
        return {
            "annotation": {**row["annotation"], "sheet_number": row["sheet_number"],
                           "document_id": row["document_id"]},
            "links": _links(row["links"]),
        }

    async def detail_context(self, detail_id: str) -> dict | None:
        """One view and everything around it: the elements it applies to (each hop's
        depth, method, reason and the reference it came from), the references that name
        it, the views it calls out and is called out from, and what is printed inside it
        (its notes, and a count of all its text)."""
        rows = await self._run(
            "MATCH (s:Sheet)-[:HAS_DETAIL]->(dt:Detail {id: $id}) "
            "RETURN dt {.id, .number, .sheet_number, .title, .scale, .kind, .bbox, .measurements} AS detail, "
            "s.id AS sheet_id, s.document_id AS document_id, "
            "[(a:PhysicalAsset)-[r:DETAILED_BY]->(dt) | {depth: coalesce(r.depth, 0), method: r.method, "
            f"rationale: coalesce(r.rationale, ''), via: r.via, node: {_node('a')}}}] AS elements, "
            f"[(x:Annotation)-[r:REFERS_TO]->(dt) | {{rationale: r.rationale, node: {_node('x')}}}] AS references, "
            f"[(dt)-[:SEE_ALSO]->(c:Detail) | {_node('c')}] AS calls, "
            f"[(p:Detail)-[:SEE_ALSO]->(dt) | {_node('p')}] AS called_from, "
            "size([(x:Annotation)-[:WITHIN]->(dt) | x]) AS text_count, "
            f"[(x:Annotation)-[:WITHIN]->(dt) WHERE x.role IN $roles | {_node('x')}] AS notes",
            id=detail_id,
            roles=VIEW_NOTE_ROLES,
        )
        if not rows:
            return None
        return view_context(rows[0])

    async def asset_context(self, asset_id: str) -> dict | None:
        """Everything connected to one asset: its measurement evidence (each tied
        to the node it came from), every link in and out, its detail chain and
        sheet references, and the code clauses cited by the text and notes about it."""
        rows = await self._run(
            "MATCH (s:Sheet)-[:CONTAINS]->(a:PhysicalAsset {id: $id}) "
            "RETURN a {.id, .type, .label, .bbox, .confidence, .source, .measurements, "
            ".evidence, .grid_ref} AS asset, s.id AS sheet_id, s.sheet_number AS sheet_number, "
            "s.document_id AS document_id, "
            f"{_link_rows('a')} AS links, "
            "[(a)-[r:DETAILED_BY]->(dt:Detail) | {kind: r.kind, depth: coalesce(r.depth, 0), "
            "method: r.method, rationale: coalesce(r.rationale, ''), via: r.via, parent: r.parent, "
            f"node: {_node('dt')}}}] AS details, "
            "[(a)-[r:REFERENCES]->(t:Sheet) | {kind: r.kind, detail_num: r.detail_num, "
            f"confidence: r.confidence, node: {_node('t')}}}] AS references, "
            "reduce(acc = [], hop IN "
            "[(x)-[:ANNOTATES|MENTIONS|APPLIES_TO]->(a) | "
            f"[(x)-[:CITES]->(reg:Regulation) | {{via: x.id, node: {_node('reg')}}}]] + "
            "[(a)-[:DEFINED_BY]->(x) | "
            f"[(x)-[:CITES]->(reg:Regulation) | {{via: x.id, node: {_node('reg')}}}]] "
            "| acc + hop) AS citations",
            id=asset_id,
            kinds=_LINK_KINDS,
        )
        if not rows:
            return None
        row = rows[0]
        asset = row["asset"]
        asset["measurements"] = json.loads(asset.get("measurements") or "{}")
        evidence = json.loads(asset.pop("evidence", None) or "[]")
        asset.update(sheet_id=row["sheet_id"], sheet_number=row["sheet_number"],
                     document_id=row["document_id"])
        sources = {
            nid
            for e in evidence
            for nid in (e.get("annotation_id"), e.get("definition_id"), e.get("detail_id"))
            if nid
        }
        nodes: dict[str, dict] = {}
        if sources:
            for found in await self._run(
                "UNWIND $ids AS nid "
                "OPTIONAL MATCH (n1:Annotation {id: nid}) "
                "OPTIONAL MATCH (n2:Definition {id: nid}) "
                "OPTIONAL MATCH (n3:Detail {id: nid}) "
                "WITH coalesce(n1, n2, n3) AS n WHERE n IS NOT NULL "
                f"RETURN {_node('n')} AS node",
                ids=sorted(sources),
            ):
                nodes[found["node"]["id"]] = node_ref(found["node"])
        seen: set[str] = set()
        citations = []
        for hop in row["citations"]:
            ref = node_ref(hop["node"])
            if ref["id"] not in seen:
                seen.add(ref["id"])
                citations.append({"via": hop["via"], "node": ref})
        return {
            "asset": asset,
            "evidence": [
                {
                    **e,
                    "node": nodes.get(e.get("annotation_id") or e.get("definition_id")
                                      or e.get("detail_id") or ""),
                }
                for e in evidence
            ],
            "links": _links(row["links"]),
            "details": [{**d, "node": node_ref(d["node"])} for d in row["details"]],
            "references": [{**r, "node": node_ref(r["node"])} for r in row["references"]],
            "citations": citations,
        }

    async def asset_search_context(self, asset_id: str) -> dict:
        """What the link graph says about an asset, for clause retrieval: the spaces
        it serves, its schedule row, the notes that govern it, the prose that
        describes it — never its own label or a dimension — and the regulations
        the drawing explicitly cites for it."""
        rows = await self._run(
            "MATCH (a:PhysicalAsset {id: $id}) "
            "RETURN [(a)-[:CONNECTS|WITHIN]->(sp:PhysicalAsset) | sp.label] AS spaces, "
            "[(a)-[:DEFINED_BY]->(d:Definition) | d.text] AS definitions, "
            "[(d:Definition)-[:APPLIES_TO]->(a) | d.text] AS notes, "
            "[(n:Annotation)-[:ANNOTATES]->(a) WHERE n.role IN ['note', 'code_citation'] "
            "| n.text] AS prose, "
            "reduce(acc = [], hop IN "
            "[(x)-[:ANNOTATES|MENTIONS|APPLIES_TO]->(a) | [(x)-[:CITES]->(r:Regulation) | r.id]] + "
            "[(a)-[:DEFINED_BY]->(x) | [(x)-[:CITES]->(r:Regulation) | r.id]] "
            "| acc + hop) AS cited",
            id=asset_id,
        )
        if not rows:
            return {"terms": [], "regulation_ids": []}
        row = rows[0]
        terms: list[str] = []
        for text in row["spaces"] + row["definitions"] + row["notes"] + row["prose"]:
            text = (text or "").strip()
            if text and text not in terms:
                terms.append(text[:120])
        return {"terms": terms, "regulation_ids": sorted(set(row["cited"]))}

    async def asset_verdicts(self, asset_id: str, run_id: str | None = None) -> list[dict]:
        """The checker's verdicts for one asset, each with its clause — one run's,
        the latest by default."""
        rows = await self._run(
            "MATCH (a:PhysicalAsset {id: $id})-[v]->(r:Regulation) "
            "WHERE v.run_id IS NOT NULL AND ($run_id IS NULL OR v.run_id = $run_id) "
            "RETURN type(v) AS verdict, v.run_id AS run_id, v.checked_at AS checked_at, "
            "v.measured AS measured, v.required AS required, v.reason AS reason, "
            "r.id AS regulation_id, r.clause_id AS clause_id ORDER BY r.clause_id",
            id=asset_id,
            run_id=run_id,
        )
        if run_id is None and rows:
            latest = max(rows, key=lambda row: row["checked_at"])["run_id"]
            rows = [row for row in rows if row["run_id"] == latest]
        return [{k: v for k, v in row.items() if k != "checked_at"} for row in rows]

    async def node_projects(self, ids: list[str]) -> dict[str, str]:
        """The project each node belongs to — how agent tools refuse a node from
        another project (an id a model guessed or carried over)."""
        if not ids:
            return {}
        rows = await self._run(
            f"UNWIND $ids AS nid {_ID_LOOKUP}RETURN nid AS id, n.project_id AS project_id",
            ids=list(dict.fromkeys(ids)),
        )
        return {row["id"]: row["project_id"] for row in rows if row["project_id"]}

    async def nodes_by_ids(self, ids: list[str]) -> list[dict]:
        """NodeRefs for `ids` in the given order — unknown ids dropped — so agent
        citations render as rows that jump."""
        if not ids:
            return []
        rows = await self._run(
            f"UNWIND $ids AS nid {_ID_LOOKUP}RETURN nid AS id, {_node('n')} AS node",
            ids=list(dict.fromkeys(ids)),
        )
        by_id = {row["id"]: node_ref(row["node"]) for row in rows}
        return [by_id[i] for i in dict.fromkeys(ids) if i in by_id]

    async def definition_context(self, definition_id: str) -> dict | None:
        """A schedule row, keynote, note or spec with every link in and out."""
        rows = await self._run(
            "MATCH (n:Definition {id: $id}) "
            "RETURN n {.id, .kind, .key, .title, .text, .fields, .applies_to, .citations, "
            ".sheet_id, .document_id} AS definition, "
            f"{_link_rows('n')} AS links",
            id=definition_id,
            kinds=_LINK_KINDS,
        )
        if not rows:
            return None
        definition = rows[0]["definition"]
        fields = definition.get("fields")
        definition["fields"] = json.loads(fields) if isinstance(fields, str) else (fields or {})
        return {"definition": definition, "links": _links(rows[0]["links"])}

    # ----------------------------------------------------------- agent runs

    async def save_agent_run(self, run: AgentRun) -> None:
        """Store an agent's trajectory under its project (steps and output as JSON)."""
        await self._run(
            "MATCH (p:Project {id: $pid}) "
            "MERGE (p)-[:HAS_AGENT_RUN]->(r:AgentRun {id: $id}) "
            "SET r.project_id = $pid, r.agent = $agent, r.subject = $subject, "
            "r.model = $model, r.status = $status, r.steps = $steps, r.output = $output, "
            "r.requests = $requests, r.input_tokens = $input_tokens, "
            "r.output_tokens = $output_tokens, r.started_at = $started_at, "
            "r.finished_at = $finished_at, r.fallback_reason = $fallback_reason",
            pid=run.project_id,
            id=run.id,
            agent=run.agent,
            subject=run.subject,
            model=run.model,
            status=run.status,
            steps=json.dumps([step.model_dump(mode="json") for step in run.steps]),
            output=json.dumps(run.output),
            requests=run.requests,
            input_tokens=run.input_tokens,
            output_tokens=run.output_tokens,
            started_at=run.started_at,
            finished_at=run.finished_at,
            fallback_reason=run.fallback_reason,
        )

    async def get_agent_run(self, run_id: str) -> dict | None:
        rows = await self._run("MATCH (r:AgentRun {id: $id}) RETURN r { .* } AS run", id=run_id)
        return _agent_run(rows[0]["run"]) if rows else None

    async def link_explanation(
        self, asset_id: str, agent_run_id: str, verification_run: str | None
    ) -> None:
        """Cache an explanation run against the verification run it explained."""
        await self._run(
            "MATCH (a:PhysicalAsset {id: $aid}), (r:AgentRun {id: $rid}) "
            "MERGE (a)-[:EXPLAINED_BY {verification_run: $vr}]->(r)",
            aid=asset_id,
            rid=agent_run_id,
            vr=verification_run or "",
        )

    async def cached_explanation(self, asset_id: str, verification_run: str | None) -> dict | None:
        """The latest explanation run cached for this asset and verification run."""
        rows = await self._run(
            "MATCH (:PhysicalAsset {id: $aid})-[:EXPLAINED_BY {verification_run: $vr}]->(r:AgentRun) "
            "RETURN r { .* } AS run ORDER BY r.finished_at DESC LIMIT 1",
            aid=asset_id,
            vr=verification_run or "",
        )
        return _agent_run(rows[0]["run"]) if rows else None

    async def clauses_by_ids(self, ids: list[str]) -> list[dict]:
        if not ids:
            return []
        return [
            row["clause"]
            for row in await self._run(
                "MATCH (r:Regulation) WHERE r.id IN $ids "
                "RETURN r {.id, .clause_id, .title, .hierarchy_path, .text, .page, .bbox, "
                ".document_id} AS clause ORDER BY r.clause_id",
                ids=ids,
            )
        ]

    async def search(
        self, project_id: str, q: str, embedding: list[float] | None, limit: int = 20
    ) -> list[dict]:
        """Hybrid search over the whole set — assets, text, definitions, sheets and
        clauses — fusing the full-text index with vector similarity by reciprocal
        rank, so an exact mark ('D3') and a paraphrase ('fire rated doors') both land."""
        ranked: list[tuple[str, list[dict]]] = []
        query = _lucene(q)
        if query:
            ranked.append(
                (
                    "keyword",
                    await self._run(
                        "CALL db.index.fulltext.queryNodes('planlint_text', $lucene) "
                        "YIELD node, score WHERE node.project_id = $pid "
                        f"RETURN {_node('node')} AS node, score LIMIT $k",
                        lucene=query, pid=project_id, k=limit * 3,
                    ),
                )
            )
        if embedding is not None:
            # Exact similarity within the project, for the same reason as
            # vector_search: a global top-k filtered afterwards can be all elsewhere.
            for label in ("Annotation", "Definition", "Regulation"):
                ranked.append(
                    (
                        "semantic",
                        await self._run(
                            f"MATCH (node:{label} {{project_id: $pid}}) "
                            "WHERE node.embedding IS NOT NULL "
                            "WITH node, vector.similarity.cosine(node.embedding, $embedding) AS score "
                            "ORDER BY score DESC LIMIT $k "
                            f"RETURN {_node('node')} AS node, score",
                            embedding=embedding, pid=project_id, k=limit,
                        ),
                    )
                )
        return fuse_ranked(ranked, q, limit)

    # ------------------------------------------------------------- clauses

    async def upsert_clauses(
        self,
        document_id: str,
        clauses: list[RegulationClause],
        embeddings: list[list[float]],
    ) -> None:
        assert len(clauses) == len(embeddings)
        await self._run(
            "MATCH (d:Document {id: $document_id}) "
            "UNWIND $clauses AS c "
            "MERGE (d)-[:HAS_CLAUSE]->(r:Regulation {id: c.id}) "
            "SET r.clause_id = c.clause_id, r.title = c.title, "
            "r.hierarchy_path = c.hierarchy_path, r.text = c.text, r.page = c.page, "
            "r.bbox = c.bbox, r.document_id = $document_id, r.project_id = d.project_id "
            "WITH r, c CALL db.create.setNodeVectorProperty(r, 'embedding', c.embedding) "
            "RETURN count(r)",
            document_id=document_id,
            clauses=[
                {
                    "id": clause.id,
                    "clause_id": clause.clause_id,
                    "title": clause.title,
                    "hierarchy_path": clause.hierarchy_path,
                    "text": clause.text,
                    "page": clause.page,
                    "bbox": list(clause.bbox) if clause.bbox else None,
                    "embedding": embedding,
                }
                for clause, embedding in zip(clauses, embeddings)
            ],
        )
        # Second pass: PARENT_OF edges via (document_id, clause_id) lookups.
        await self._run(
            "UNWIND $links AS link "
            "MATCH (parent:Regulation {document_id: $document_id, clause_id: link.parent}) "
            "MATCH (child:Regulation {document_id: $document_id, clause_id: link.child}) "
            "MERGE (parent)-[:PARENT_OF]->(child)",
            document_id=document_id,
            links=[
                {"parent": clause.parent_clause_id, "child": clause.clause_id}
                for clause in clauses
                if clause.parent_clause_id
            ],
        )

    async def get_clauses(self, project_id: str) -> list[dict]:
        return [
            row["clause"]
            for row in await self._run(
                "MATCH (r:Regulation {project_id: $pid}) "
                "RETURN r {.id, .clause_id, .title, .hierarchy_path, .text, .page, .bbox, "
                ".document_id} AS clause ORDER BY r.clause_id",
                pid=project_id,
            )
        ]

    async def vector_search(
        self, project_id: str, embedding: list[float], k: int | None = None
    ) -> list[dict]:
        k = k or settings.retrieval_top_k
        # Ranked exactly, within the project. A global nearest-neighbour query
        # filtered afterwards lets other projects' clauses — the same codebook
        # uploaded elsewhere has identical embeddings — crowd this project's own
        # clauses out of the top k entirely, leaving its assets with no verdicts.
        rows = await self._run(
            "MATCH (node:Regulation {project_id: $pid}) WHERE node.embedding IS NOT NULL "
            "WITH node, vector.similarity.cosine(node.embedding, $embedding) AS score "
            "ORDER BY score DESC LIMIT $k "
            "RETURN node {.id, .clause_id, .title, .hierarchy_path, .text, .page, .bbox, "
            ".document_id} AS clause, score",
            embedding=embedding,
            pid=project_id,
            k=k,
        )
        return rows  # [{clause: {...}, score: float}]

    async def ancestors(self, regulation_id: str) -> list[dict]:
        """Full ancestral chain, root first (Chapter → Section → …)."""
        return [
            row["clause"]
            for row in await self._run(
                "MATCH path = (a:Regulation)-[:PARENT_OF*1..6]->(m:Regulation {id: $id}) "
                "RETURN a {.id, .clause_id, .title, .text} AS clause, length(path) AS depth "
                "ORDER BY depth DESC",
                id=regulation_id,
            )
        ]

    # ---------------------------------------------------------- constraints

    async def get_constraints(self, regulation_id: str) -> list[Constraint]:
        rows = await self._run(
            "MATCH (:Regulation {id: $id})-[:DEFINES]->(c:Constraint) RETURN c { .* } AS c",
            id=regulation_id,
        )
        return [Constraint.model_validate(row["c"]) for row in rows]

    async def save_constraints(self, constraints: list[Constraint]) -> None:
        await self._run(
            "UNWIND $constraints AS c "
            "MATCH (r:Regulation {id: c.regulation_id}) "
            "MERGE (r)-[:DEFINES]->(n:Constraint {id: c.id}) "
            "SET n += c",
            constraints=[
                {
                    **constraint.model_dump(mode="json"),
                }
                for constraint in constraints
            ],
        )

    async def mark_constraints_extracted(self, regulation_id: str) -> None:
        await self._run(
            "MATCH (r:Regulation {id: $id}) SET r.constraints_extracted = true", id=regulation_id
        )

    async def constraints_extracted(self, regulation_id: str) -> bool:
        rows = await self._run(
            "MATCH (r:Regulation {id: $id}) RETURN coalesce(r.constraints_extracted, false) AS x",
            id=regulation_id,
        )
        return bool(rows and rows[0]["x"])

    # ------------------------------------------------------------- verdicts

    async def write_verdict(
        self, asset_id: str, regulation_id: str, run_id: str, result: CheckResult
    ) -> None:
        rel = VerdictType(result.verdict).value  # closed enum -> safe to interpolate
        await self._run(
            f"MATCH (a:PhysicalAsset {{id: $asset_id}}), (r:Regulation {{id: $regulation_id}}) "
            f"MERGE (a)-[v:{rel} {{run_id: $run_id}}]->(r) "
            f"SET v.checked_at = datetime(), v.measured = $measured, "
            f"v.required = $required, v.reason = $reason",
            asset_id=asset_id,
            regulation_id=regulation_id,
            run_id=run_id,
            measured=result.measured,
            required=result.required,
            reason=result.reason,
        )

    # -------------------------------------------------------------- results

    async def latest_run_id(self, project_id: str) -> str | None:
        rows = await self._run(
            "MATCH (a:PhysicalAsset {project_id: $pid})-[v]->(:Regulation) "
            "WHERE v.run_id IS NOT NULL "
            "RETURN v.run_id AS run_id, max(v.checked_at) AS latest "
            "ORDER BY latest DESC LIMIT 1",
            pid=project_id,
        )
        return rows[0]["run_id"] if rows else None

    async def results_payload(self, project_id: str, run_id: str | None = None) -> dict:
        """Everything the dual-pane UI needs, in one shape. Defaults to the
        most recent run's verdicts (prior runs stay in the graph as audit
        history, reachable by passing an explicit run_id). The text layer is NOT
        here — it loads per sheet — only each asset's link count."""
        projects = await self._run(
            "MATCH (p:Project {id: $pid}) RETURN p {.id, .name} AS p", pid=project_id
        )
        if not projects:
            return {}
        if run_id is None:
            run_id = await self.latest_run_id(project_id)
        documents = await self.get_documents(project_id)

        sheet_rows = await self._run(
            "MATCH (d:Document {project_id: $pid})-[:HAS_SHEET]->(s:Sheet) "
            "RETURN d.id AS document_id, s { .* } AS sheet ORDER BY s.page_number",
            pid=project_id,
        )
        verdict_filter = "WHERE $run_id IS NULL OR v.run_id = $run_id"
        asset_rows = await self._run(
            "MATCH (s:Sheet {project_id: $pid})-[:CONTAINS]->(a:PhysicalAsset) "
            "OPTIONAL MATCH (a)-[v]->(r:Regulation) "
            f"{verdict_filter} "
            "WITH s, a, collect(CASE WHEN v IS NULL THEN null ELSE {"
            "verdict: type(v), run_id: v.run_id, measured: v.measured, "
            "required: v.required, reason: v.reason, regulation_id: r.id, "
            "clause_id: r.clause_id, clause_page: r.page, clause_bbox: r.bbox, "
            "clause_document_id: r.document_id} END) AS verdicts "
            "RETURN s.id AS sheet_id, a { .* } AS asset, "
            "[x IN verdicts WHERE x IS NOT NULL] AS verdicts, "
            "[(a)-[ref:REFERENCES]->(t:Sheet) | {kind: ref.kind, "
            "detail_num: ref.detail_num, target_sheet_number: t.sheet_number, "
            "target_sheet_id: t.id, confidence: ref.confidence}] AS references, "
            "[(a)-[:SPECIFIED_BY]->(sp:Spec) | {code: sp.code, "
            "category: sp.category, description: sp.description}] AS specs, "
            "[(a)-[r:DETAILED_BY]->(dt:Detail) | {sheet_number: dt.sheet_number, "
            "number: dt.number, title: dt.title, bbox: dt.bbox, "
            "kind: coalesce(r.kind, dt.kind), measurements: dt.measurements, "
            "notes: dt.notes, depth: coalesce(r.depth, 0), method: r.method, "
            "rationale: coalesce(r.rationale, ''), via: r.via, parent: r.parent, "
            "target_sheet_id: head([(sx:Sheet)-[:HAS_DETAIL]->(dt) | sx.id])}] AS details, "
            "size([(a)-[l]-() WHERE type(l) IN $kinds | l]) AS link_count",
            pid=project_id,
            run_id=run_id,
            kinds=_LINK_KINDS,
        )
        assets_by_sheet: dict[str, list[dict]] = {}
        for row in asset_rows:
            asset = row["asset"]
            asset["measurements"] = json.loads(asset.get("measurements") or "{}")
            asset["evidence"] = json.loads(asset.get("evidence") or "[]")
            asset.pop("embedding", None)
            asset["verdicts"] = row["verdicts"]
            asset["references"] = row["references"]
            asset["specs"] = row["specs"]
            details = row["details"]
            for dt in details:
                dt["measurements"] = json.loads(dt.get("measurements") or "{}")
            asset["details"] = details
            asset["link_count"] = row["link_count"]
            assets_by_sheet.setdefault(row["sheet_id"], []).append(asset)

        sheets = []
        for row in sheet_rows:
            sheet = row["sheet"]
            sheet["document_id"] = row["document_id"]
            sheet["assets"] = assets_by_sheet.get(sheet["id"], [])
            sheets.append(sheet)

        return {
            "project": projects[0]["p"],
            "documents": documents,
            "sheets": sheets,
            "clauses": await self.get_clauses(project_id),
        }


def view_context(row: dict) -> dict:
    """A `detail_context` row as the API returns it: nodes as NodeRefs, elements by
    depth, references and notes in reading order."""

    def at(node: dict) -> tuple[float, float]:
        box = node.get("bbox") or [0.0, 0.0]
        return (box[1], box[0])

    def reads(node: dict) -> bool:
        # unclassified text names a material or a part ('COLLAR TIE'); a bare figure
        # or a fragment ('12', "7'", 'MIN') is only counted
        return node.get("role") != "other" or len(_WORDY.findall(node.get("text") or "")) >= 4

    detail = {**row["detail"], "sheet_id": row["sheet_id"], "document_id": row["document_id"]}
    measurements = detail.get("measurements")
    detail["measurements"] = json.loads(measurements) if isinstance(measurements, str) else (measurements or {})
    elements = [{**e, "node": node_ref(e["node"])} for e in row["elements"]]
    return {
        "detail": detail,
        "elements": sorted(elements, key=lambda e: (e["depth"], e["node"]["title"])),
        "references": [{**r, "node": node_ref(r["node"])}
                       for r in sorted(row["references"], key=lambda r: (r["node"].get("sheet_id") or "", at(r["node"])))],
        "calls": [node_ref(n) for n in row["calls"]],
        "called_from": [node_ref(n) for n in row["called_from"]],
        "text_count": row["text_count"],
        "notes": [node_ref(n) for n in sorted(filter(reads, row["notes"]), key=at)[:_VIEW_NOTES]],
    }


def _snippet(text: str, q: str, width: int = 140) -> str:
    if len(text) <= width:
        return text
    words = [w.lower() for w in q.split() if w]
    lower = text.lower()
    at = min((lower.find(w) for w in words if lower.find(w) >= 0), default=0)
    start = max(0, at - width // 3)
    return ("…" if start else "") + text[start:start + width].strip() + "…"


def fuse_ranked(ranked: list[tuple[str, list[dict]]], q: str, limit: int) -> list[dict]:
    """Reciprocal-rank fusion of several ranked result lists into search hits. Each
    row is {node: <_node projection>, ...}; a node found by several lists sums its
    reciprocal ranks and keeps every way it was found (`via`)."""
    scores: dict[str, float] = {}
    nodes: dict[str, dict] = {}
    via: dict[str, set[str]] = {}
    for how, rows in ranked:
        for rank, row in enumerate(rows):
            node = row["node"]
            nid = node.get("id")
            if not nid:
                continue
            scores[nid] = scores.get(nid, 0.0) + 1.0 / (_RRF_K + rank + 1)
            nodes.setdefault(nid, node)
            via.setdefault(nid, set()).add(how)
    hits = []
    for nid in sorted(scores, key=lambda i: -scores[i])[:limit]:
        ref = node_ref(nodes[nid])
        hits.append(
            {
                **ref,
                "snippet": _snippet(nodes[nid].get("text") or ref["title"] or "", q),
                "score": round(scores[nid], 5),
                "via": sorted(via[nid]),
            }
        )
    return hits
