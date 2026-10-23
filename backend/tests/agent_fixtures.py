"""A small linked project for agent tests, on the in-memory repository: door D2 whose
schedule row says 36 in while its dimension line says 30 in (so the checker held it
for review), the note and dimension text around it, its schedule row, the jamb detail
its callout names, the clause that governs it — and a second project whose door no
tool may open."""

from __future__ import annotations

from planlint.models import (
    Annotation,
    AnnotationRole,
    AssetType,
    CheckResult,
    Definition,
    Detail,
    DetailLink,
    Link,
    LinkKind,
    LinkMethod,
    MeasurementEvidence,
    Parameter,
    PhysicalAsset,
    RegulationClause,
    VerdictType,
)
from tests.conftest import FakeEmbedder, FakeRepository

PROJECT = "proj-1"
OTHER_PROJECT = "proj-2"
REVIEW_REASON = (
    "Sources disagree on clear width: schedule 36 in (complies) vs dimension-grid 30 in "
    "(violates) — resolve the drawing before relying on this check"
)


async def seed_linked_project(repo: FakeRepository) -> dict:
    for doc, project, kind in (("doc-plan", PROJECT, "floorplan"), ("doc-code", PROJECT, "codebook"),
                               ("doc-other", OTHER_PROJECT, "floorplan")):
        repo.documents[doc] = {"id": doc, "project_id": project, "kind": kind, "ingested": True,
                               "filename": f"{doc}.pdf", "path": f"/tmp/{doc}.pdf"}
    await repo.create_sheet("sheet-1", "doc-plan", 0, 612, 792, None, None, sheet_number="A1.1")
    await repo.create_sheet("sheet-x", "doc-other", 0, 612, 792, None, None, sheet_number="A1.1")
    await repo.create_sheet("sheet-5", "doc-plan", 1, 612, 792, None, None, sheet_number="A5.1")

    door = PhysicalAsset(
        id="asset-d2", type=AssetType.DOOR, label="D2", bbox=(100, 100, 130, 106),
        source="schedule", measurements={Parameter.CLEAR_WIDTH: 36.0},
        evidence=[
            MeasurementEvidence(parameter=Parameter.CLEAR_WIDTH, value=36.0, source="schedule",
                                confidence=0.95, chosen=True, definition_id="def-d2"),
            MeasurementEvidence(parameter=Parameter.CLEAR_WIDTH, value=30.0, source="dimension-grid",
                                confidence=0.95, annotation_id="ann-dim"),
        ],
    )
    other = PhysicalAsset(id="asset-x", type=AssetType.DOOR, label="D9", bbox=(10, 10, 40, 16))
    await repo.upsert_assets("sheet-1", [door])
    await repo.upsert_assets("sheet-x", [other])

    note = Annotation(id="ann-note", page_number=0, text="PANIC HARDWARE REQUIRED AT EXIT DOOR",
                      bbox=(140, 100, 260, 108), role=AnnotationRole.NOTE)
    dim = Annotation(id="ann-dim", page_number=0, text="2'-6\"", bbox=(105, 90, 125, 97),
                     role=AnnotationRole.DIMENSION, value=30.0, unit="in")
    await repo.save_annotations("sheet-1", [note, dim])
    row = Definition(id="def-d2", kind="door", key="D2", title="DOOR D2",
                     text="MARK: D2; SIZE: 3'-0\"x7'-0\"; REMARKS: EXIT",
                     fields={"MARK": "D2", "SIZE": "3'-0\"x7'-0\"", "REMARKS": "EXIT"}, sheet_id="sheet-1")
    await repo.save_definitions("doc-plan", [row])

    clause = RegulationClause(id="reg-1", clause_id="404.2.3", title="Clear Width",
                              text="404.2.3 Clear Width. Door openings shall provide a clear width "
                                   "of 32 inches (815 mm) minimum.")
    await repo.upsert_clauses("doc-code", [clause], FakeEmbedder().embed([clause.text]))

    await repo.save_links([
        Link(source_id="ann-note", source_label="Annotation", target_id="asset-d2",
             target_label="PhysicalAsset", kind=LinkKind.ANNOTATES, method=LinkMethod.LEADER, confidence=0.9),
        Link(source_id="ann-dim", source_label="Annotation", target_id="asset-d2",
             target_label="PhysicalAsset", kind=LinkKind.MEASURES, method=LinkMethod.DIMENSION_LINE,
             confidence=0.95),
        Link(source_id="asset-d2", source_label="PhysicalAsset", target_id="def-d2",
             target_label="Definition", kind=LinkKind.DEFINED_BY, method=LinkMethod.KEY_MATCH,
             confidence=0.95),
    ])
    jamb = Detail(id="detail-jamb", sheet_number="A5.1", number="3", title="DOOR JAMB", kind="detail",
                  scale="SCALE: 3\" =1'-0\"", bbox=(20, 20, 300, 300))
    gap = Annotation(id="ann-gap", page_number=1, text='5/8" GAP @ HINGE SIDE', bbox=(60, 80, 160, 88),
                     role=AnnotationRole.NOTE)
    await repo.save_annotations("sheet-5", [gap])
    await repo.save_details("doc-plan", [jamb], [
        DetailLink(asset_id="asset-d2", sheet_number="A5.1", number="3", method="containment",
                   rationale="callout 3/A5.1 is drawn on it"),
    ])
    await repo.save_links([
        Link(source_id="ann-gap", source_label="Annotation", target_id="detail-jamb", target_label="Detail",
             kind=LinkKind.WITHIN, method=LinkMethod.CONTAINMENT, confidence=0.9,
             rationale="printed in view 3/A5.1"),
    ])
    await repo.write_verdict(
        "asset-d2", "reg-1", "run-1",
        CheckResult(verdict=VerdictType.NEEDS_REVIEW, measured=36.0, required=">= 32 in",
                    reason=REVIEW_REASON),
    )
    return {"door": door, "note": note, "dim": dim, "row": row, "clause": clause}
