"""DocumentLinks: one document's link graph, accumulated page by page during spatial
ingestion and persisted in one pass once every node it joins exists."""

from __future__ import annotations

from pydantic_ai import models
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from planlint.ingest.sheet_type import SheetType
from planlint.ingest.vector_geometry import TextLabel
from planlint.link.definitions import DefinitionIndex
from planlint.link.graph import DocumentLinks, PageArtifacts, annotation_lookup
from planlint.models import Annotation, AnnotationRole as R, AssetType as T, Definition, Detail
from planlint.models import LinkKind as K, MeasurementEvidence, Parameter, PhysicalAsset

models.ALLOW_MODEL_REQUESTS = False
CW = Parameter.CLEAR_WIDTH


def ann(text, box, role, key=None, sheet="sheet-1"):
    return Annotation(sheet_id=sheet, page_number=0, text=text, bbox=box, role=role, key=key)


def edges(links):
    return {(lk.source_id, lk.target_id, lk.kind) for lk in links}


def page(annotations, assets=(), sheet="sheet-1", primitives=()):
    return PageArtifacts(sheet_id=sheet, page_number=0, sheet_type=SheetType.FLOOR_PLAN,
                         annotations=list(annotations), assets=list(assets), primitives=list(primitives))


def test_add_page_links_tags_and_derives_measures_from_evidence():
    tag = ann("D1", (312, 200, 324, 209), R.OPENING_TAG, key="D1")
    row = Definition(kind="door", key="D1", title="DOOR D1")
    door = PhysicalAsset(type=T.DOOR, label="D1", bbox=(306, 180, 310, 234))
    door.evidence = [
        MeasurementEvidence(parameter=CW, value=36.0, source="label", confidence=0.95,
                            chosen=True, annotation_id=tag.id),
        MeasurementEvidence(parameter=CW, value=36.0, source="schedule", confidence=0.95,
                            definition_id=row.id),
    ]
    graph = DocumentLinks("doc-1", {}, DefinitionIndex([row]), {})
    graph.add_page(page([tag], [door]))
    graph.finish()
    assert {
        (tag.id, door.id, K.ANNOTATES), (tag.id, door.id, K.MEASURES),
        (tag.id, row.id, K.KEYED_TO), (door.id, row.id, K.DEFINED_BY),
    } <= edges(graph.links)


def test_annotation_lookup_matches_the_label_that_measured():
    tag = ann('D1 36"', (310.0, 226.0, 330.0, 234.0), R.OPENING_TAG)
    note = ann('PROVIDE 18" MIN CLEAR AT PULL SIDE OF DOOR.', (300, 500, 420, 520), R.NOTE)
    find = annotation_lookup([tag, note])
    assert find(TextLabel('D1 36"', (310.2, 226.0, 330.0, 234.1))) == tag.id
    assert find(TextLabel("PULL SIDE OF DOOR.", (300, 510, 380, 520))) == note.id  # one line of a merged note
    assert find(TextLabel('D9 36"', (310.0, 226.0, 330.0, 234.0))) is None


def test_callout_references_bind_assets():
    stair = PhysicalAsset(type=T.STAIR, label="", bbox=(100, 100, 160, 200))
    callout = ann("1/A8.1", (165, 120, 190, 129), R.CALLOUT, key="1/A8.1")
    graph = DocumentLinks("doc-1", {"A8.1": "sheet-8"}, DefinitionIndex(), {})
    graph.add_page(page([callout], [stair]))
    (ref,) = graph.callout_references("sheet-1")
    assert (ref.target_sheet_number, ref.detail_num, ref.source_asset_id) == ("A8.1", "1", stair.id)


def test_general_notes_apply_across_pages():
    note = Definition(kind="general_note", key="1", applies_to=[T.DOOR, T.FIRE_EXIT])
    door_a = PhysicalAsset(type=T.DOOR, label="D1", bbox=(0, 0, 1, 1))
    door_b = PhysicalAsset(type=T.DOOR, label="D2", bbox=(0, 0, 1, 1))
    graph = DocumentLinks("doc-1", {}, DefinitionIndex([note]), {})
    graph.add_page(page([], [door_a], sheet="sheet-1"))
    graph.add_page(page([], [door_b], sheet="sheet-2"))
    graph.finish()
    assert {(note.id, door_a.id, K.APPLIES_TO), (note.id, door_b.id, K.APPLIES_TO)} <= edges(graph.links)


def test_callouts_link_to_resolved_details():
    callout = ann("1/A8.1", (165, 120, 190, 129), R.CALLOUT, key="1/A8.1")
    detail = Detail(sheet_number="A8.1", number="1", bbox=(0, 0, 100, 100))
    graph = DocumentLinks("doc-1", {"A8.1": "sheet-8"}, DefinitionIndex(), {})
    graph.add_page(page([callout]))
    graph.add_details([detail])
    assert (callout.id, detail.id, K.REFERS_TO) in edges(graph.links)


async def test_persist_embeds_prose_only(fake_repo, fake_embedder):
    fake_repo.documents["doc-1"] = {"id": "doc-1", "project_id": "proj-1"}
    await fake_repo.create_sheet("sheet-1", "doc-1", 0, 612, 792, None, None)
    note = ann("TEMPERED GLAZING", (10, 10, 90, 19), R.NOTE)
    dim = ann('30"', (100, 10, 112, 19), R.DIMENSION)
    general = Definition(kind="general_note", key="1", title="GENERAL NOTE 1", text="ALL DOORS 32 IN MIN")
    graph = DocumentLinks("doc-1", {}, DefinitionIndex([general]), {})
    graph.add_page(page([note, dim]))
    graph.finish()
    counts = await graph.persist(fake_repo, fake_embedder)
    assert counts["annotations"] == 2 and counts["definitions"] == 1
    assert fake_repo.annotations[note.id]["embedding"] is not None
    assert fake_repo.annotations[dim.id]["embedding"] is None  # a bare dimension isn't prose
    assert fake_repo.definitions[general.id]["embedding"] is not None


async def test_ai_link_adds_grounded_links_applies_roles_and_never_touches_evidence():
    door = PhysicalAsset(id="asset-d1", type=T.DOOR, label="D1", bbox=(300, 200, 310, 236))
    door.evidence = [MeasurementEvidence(parameter=CW, value=36.0, source="label",
                                         confidence=0.95, chosen=True)]
    note = Annotation(id="ann-note", sheet_id="sheet-1", page_number=0, text="TEMPERED GLAZING",
                      bbox=(320, 240, 400, 249), role=R.NOTE)
    odd = Annotation(id="ann-odd", sheet_id="sheet-1", page_number=0, text="ISSUED FOR PERMIT",
                     bbox=(40, 700, 120, 709), role=R.OTHER)

    calls = []

    def model_fn(messages, info):
        calls.append(1)
        if len(calls) == 1:  # look around the note first
            return ModelResponse(parts=[ToolCallPart("elements_near", {"annotation_id": "ann-note"})])
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {
            "links": [{"annotation_id": "ann-note", "target_id": "asset-d1", "kind": "ANNOTATES",
                       "rationale": "glazing note beside D1"}],
            "roles": [{"annotation_id": "ann-odd", "role": "title_block"}],
        })])

    graph = DocumentLinks("doc-1", {}, DefinitionIndex(), {}, project_id="proj-1")
    graph.add_page(page([note, odd], [door]))
    graph.finish()
    before = [e.model_copy() for e in door.evidence]
    assert await graph.ai_link(FunctionModel(model_fn)) == 1
    ai = [lk for lk in graph.links if lk.method.value == "ai"]
    assert [(lk.source_id, lk.target_id) for lk in ai] == [("ann-note", "asset-d1")]
    relabelled = next(a for a in graph.pages[0].annotations if a.id == "ann-odd")
    assert (relabelled.role, relabelled.role_source) == (R.TITLE_BLOCK, "ai")
    assert door.evidence == before
    assert [(run.agent, run.subject, run.project_id) for run in graph.agent_runs] == [
        ("linker", "sheet-1", "proj-1")
    ]
    assert ai[0].agent_run_id == graph.agent_runs[0].id


async def test_persist_saves_linker_runs_before_their_links(fake_repo, fake_embedder):
    door = PhysicalAsset(id="asset-d1", type=T.DOOR, label="D1", bbox=(300, 200, 310, 236))
    note = Annotation(id="ann-note", sheet_id="sheet-1", page_number=0, text="TEMPERED GLAZING",
                      bbox=(320, 240, 400, 249), role=R.NOTE)
    calls = []

    def model_fn(messages, info):
        calls.append(1)
        if len(calls) == 1:
            return ModelResponse(parts=[ToolCallPart("elements_near", {"annotation_id": "ann-note"})])
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {
            "links": [{"annotation_id": "ann-note", "target_id": "asset-d1", "kind": "ANNOTATES",
                       "rationale": "glazing note beside D1"}],
        })])

    fake_repo.documents["doc-1"] = {"id": "doc-1", "project_id": "proj-1", "kind": "floorplan"}
    await fake_repo.create_sheet("sheet-1", "doc-1", 0, 612, 792, None, None)
    await fake_repo.upsert_assets("sheet-1", [door])
    graph = DocumentLinks("doc-1", {}, DefinitionIndex(), {}, project_id="proj-1")
    graph.add_page(page([note], [door]))
    graph.finish()
    await graph.ai_link(FunctionModel(model_fn))
    counts = await graph.persist(fake_repo, fake_embedder)

    run_id = graph.agent_runs[0].id
    assert fake_repo.agent_runs[run_id]["agent"] == "linker"
    stored = fake_repo.links[("ann-note", "asset-d1", "ANNOTATES")]
    assert stored["agent_run_id"] == run_id
    assert counts["agent_runs"] == 1
