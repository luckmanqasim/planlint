"""End-to-end verification loop against the in-memory repository, with a
FunctionModel extractor. Snapshots assert the structured verdict set —
never LLM prose."""

from inline_snapshot import snapshot
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from planlint.models import (
    AssetType,
    Parameter,
    PhysicalAsset,
    RegulationClause,
)
from planlint.verify.pipeline import run_verification

CLAUSE_404 = RegulationClause(
    id="reg-404",
    clause_id="404",
    title="Doors, Doorways, and Gates",
    text="404 Doors, Doorways, and Gates",
)
CLAUSE_WIDTH = RegulationClause(
    id="reg-40423",
    clause_id="404.2.3",
    title="Clear Width",
    text=(
        "404.2.3 Clear Width. Door openings shall provide a clear width of "
        "32 inches (815 mm) minimum."
    ),
    parent_clause_id="404",
)
CLAUSE_FORCE = RegulationClause(
    id="reg-40429",
    clause_id="404.2.9",
    title="Door and Gate Opening Force",
    text=(
        "404.2.9 Door and Gate Opening Force. Fire doors shall have a minimum "
        "opening force allowable by the appropriate administrative authority."
    ),
    parent_clause_id="404",
)

DOOR_OK = PhysicalAsset(
    id="asset-d1", type=AssetType.DOOR, label="D1", bbox=(0, 0, 40, 10),
    source="vector-snapped", measurements={Parameter.CLEAR_WIDTH: 36.0},
)
DOOR_BAD = PhysicalAsset(
    id="asset-d2", type=AssetType.DOOR, label="D2", bbox=(100, 0, 140, 10),
    source="vector-snapped", measurements={Parameter.CLEAR_WIDTH: 30.0},
)


def extractor_model(fail_on: str | None = None) -> FunctionModel:
    """Scripted extractor: answers based on which clause is in the prompt."""

    def model_fn(messages, info):
        prompt = str(messages)
        if fail_on and fail_on in prompt:
            raise RuntimeError(f"simulated extractor failure on {fail_on}")
        if "404.2.3" in prompt and "Clear Width" in prompt:
            args = {
                "constraints": [
                    {
                        "applies_to": "door",
                        "parameter": "clear_width",
                        "operator": "min",
                        "value": 32.0,
                        "unit": "in",
                        "extraction_confidence": 1.0,
                        "summary": "Doors need at least 32 inches of clear width.",
                    }
                ]
            }
        elif "404.2.9" in prompt:
            args = {
                "constraints": [
                    {
                        "applies_to": "door",
                        "parameter": None,
                        "operator": "qualitative",
                        "value": None,
                        "unit": None,
                        "extraction_confidence": 0.9,
                        "summary": "Opening force set by the administrative authority.",
                    }
                ]
            }
        else:
            args = {"constraints": []}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])

    return FunctionModel(model_fn)


async def seed(fake_repo, fake_embedder):
    fake_repo.documents["doc-plan"] = {
        "id": "doc-plan", "project_id": "proj-1", "kind": "floorplan",
        "filename": "plan.pdf", "path": "plan.pdf", "ingested": True,
    }
    fake_repo.documents["doc-code"] = {
        "id": "doc-code", "project_id": "proj-1", "kind": "codebook",
        "filename": "ada.pdf", "path": "ada.pdf", "ingested": True,
    }
    clauses = [CLAUSE_404, CLAUSE_WIDTH, CLAUSE_FORCE]
    embeddings = fake_embedder.embed([c.text for c in clauses])
    await fake_repo.upsert_clauses("doc-code", clauses, embeddings)
    await fake_repo.create_sheet("sheet-1", "doc-plan", 0, 612, 792, 'SCALE: 1/4" = 1\'-0"', 48 / 72)
    await fake_repo.upsert_assets("sheet-1", [DOOR_OK, DOOR_BAD])


def verdict_set(fake_repo) -> list[tuple]:
    labels = {"asset-d1": "D1", "asset-d2": "D2"}
    clause_ids = {cid: c["clause_id"] for cid, c in fake_repo.clauses.items()}
    return sorted(
        (
            labels[v["asset_id"]],
            clause_ids[v["regulation_id"]],
            v["verdict"],
            v["measured"],
            v["required"],
        )
        for v in fake_repo.verdicts
    )


async def test_golden_verdict_set(fake_repo, fake_embedder):
    await seed(fake_repo, fake_embedder)
    summary = await run_verification(
        "proj-1", fake_repo, fake_embedder, extractor_model(), run_id="run-1"
    )
    assert summary.errors == []
    assert verdict_set(fake_repo) == snapshot(
        [
            ("D1", "404.2.3", "COMPLIES_WITH", 36.0, ">= 32 in"),
            ("D1", "404.2.9", "NEEDS_REVIEW", None, None),
            ("D2", "404.2.3", "VIOLATES", 30.0, ">= 32 in"),
            ("D2", "404.2.9", "NEEDS_REVIEW", None, None),
        ]
    )
    assert summary.counts == {"COMPLIES_WITH": 1, "VIOLATES": 1, "NEEDS_REVIEW": 2}


async def test_constraint_cache_prevents_reextraction(fake_repo, fake_embedder):
    """Second run re-uses cached constraints — the graph is the cache."""
    await seed(fake_repo, fake_embedder)
    await run_verification("proj-1", fake_repo, fake_embedder, extractor_model(), run_id="run-1")
    constraint_count = sum(len(v) for v in fake_repo.constraints.values())

    def exploding_fn(messages, info):
        raise AssertionError("extractor must not be called again — constraints are cached")

    await run_verification(
        "proj-1", fake_repo, fake_embedder, FunctionModel(exploding_fn), run_id="run-2"
    )
    assert sum(len(v) for v in fake_repo.constraints.values()) == constraint_count
    assert any(v["run_id"] == "run-2" for v in fake_repo.verdicts)


async def test_extractor_error_isolates_per_asset(fake_repo, fake_embedder):
    """A clause whose extraction blows up doesn't kill the run; assets still
    get verdicts from the other clauses, and the error is recorded."""
    await seed(fake_repo, fake_embedder)
    summary = await run_verification(
        "proj-1", fake_repo, fake_embedder, extractor_model(fail_on="404.2.9"), run_id="run-1"
    )
    assert len(summary.errors) >= 1
    assert "simulated extractor failure" in summary.errors[0]
    # The run completed and other clauses still produced verdicts.
    verdicts = {(v["asset_id"], v["verdict"]) for v in fake_repo.verdicts}
    assert ("asset-d2", "NEEDS_REVIEW") in verdicts  # error fallback edge exists


# --------------------------------------------- the link graph steers retrieval
#
# FakeEmbedder is bag-of-words, so ranking here is hand-checkable: a door's plain
# query ("door clear width building code requirement") shares three words with the
# width clause and one with the grab-bar clause.

from pathlib import Path  # noqa: E402

from planlint.config import settings  # noqa: E402
from planlint.models import Annotation, AnnotationRole, Link, LinkKind, LinkMethod  # noqa: E402
from planlint.verify.code_hunter import hunt  # noqa: E402
from planlint.verify.pipeline import ingest_pending_documents  # noqa: E402

SAMPLES = Path(__file__).resolve().parents[2] / "samples"
WIDTH = RegulationClause(id="reg-w", clause_id="404.2.3", title="Clear Width", text="404.2.3 door clear width")
GRAB = RegulationClause(id="reg-g", clause_id="604.5", title="Grab Bars", text="604.5 door grab bars toilet")


async def _two_clauses(fake_repo, fake_embedder):
    fake_repo.documents["doc-plan"] = {"id": "doc-plan", "project_id": "proj-1", "kind": "floorplan",
                                       "filename": "plan.pdf", "path": "plan.pdf", "ingested": True}
    fake_repo.documents["doc-code"] = {"id": "doc-code", "project_id": "proj-1", "kind": "codebook",
                                       "filename": "ada.pdf", "path": "ada.pdf", "ingested": True}
    await fake_repo.upsert_clauses("doc-code", [WIDTH, GRAB], fake_embedder.embed([WIDTH.text, GRAB.text]))
    await fake_repo.create_sheet("sheet-1", "doc-plan", 0, 612, 792, None, None)
    await fake_repo.upsert_assets("sheet-1", [DOOR_OK])


async def _cite_on_door(fake_repo, clause_id: str) -> Annotation:
    note = Annotation(sheet_id="sheet-1", page_number=0, text=f"GRAB BARS PER ADA {clause_id}",
                      bbox=(0, 0, 10, 10), role=AnnotationRole.CODE_CITATION, citations=[clause_id])
    await fake_repo.save_annotations("sheet-1", [note])
    await fake_repo.save_links([Link(source_id=note.id, source_label="Annotation", target_id=DOOR_OK.id,
                                     target_label="PhysicalAsset", kind=LinkKind.ANNOTATES,
                                     method=LinkMethod.LEADER)])
    return note


async def test_context_terms_shape_query(fake_repo, fake_embedder):
    await _two_clauses(fake_repo, fake_embedder)
    plain = await hunt(DOOR_OK, "proj-1", fake_repo, fake_embedder, k=1)
    steered = await hunt(
        DOOR_OK, "proj-1", fake_repo, fake_embedder, k=1,
        context={"terms": ["TOILET 104", "PROVIDE GRAB BARS PER ADA 604.5"], "regulation_ids": []},
    )
    assert plain[0]["clause"]["clause_id"] == "404.2.3"
    assert steered[0]["clause"]["clause_id"] == "604.5"  # the door serves a toilet room


async def test_cited_clause_joins_governing_set(fake_repo, fake_embedder):
    await _two_clauses(fake_repo, fake_embedder)
    await _cite_on_door(fake_repo, "604.5")
    assert await fake_repo.link_citations("proj-1") == 1
    context = await fake_repo.asset_search_context(DOOR_OK.id)
    hits = await hunt(DOOR_OK, "proj-1", fake_repo, fake_embedder, k=1,
                      context={"terms": [], "regulation_ids": context["regulation_ids"]})
    assert [(h["clause"]["clause_id"], h["cited"]) for h in hits] == [("604.5", True), ("404.2.3", False)]
    assert hits[0]["score"] == 1.0


async def test_run_verification_retrieves_what_the_drawing_cites(fake_repo, fake_embedder, monkeypatch):
    # retrieval alone (top 1) would only ever hand the door its width clause
    monkeypatch.setattr(settings, "retrieval_top_k", 1)
    await _two_clauses(fake_repo, fake_embedder)
    await _cite_on_door(fake_repo, "604.5")
    await fake_repo.link_citations("proj-1")
    prompts: list[str] = []

    def model_fn(messages, info):
        prompts.append(str(messages))
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"constraints": []})])

    await run_verification("proj-1", fake_repo, fake_embedder, FunctionModel(model_fn), run_id="run-1")
    assert any("604.5" in p for p in prompts)


async def test_citations_link_when_codebook_arrives_later(fake_repo, fake_embedder, monkeypatch):
    monkeypatch.setattr(settings, "planlint_offline_sample", True)
    monkeypatch.setattr(settings, "planlint_semantic_parser", "simple")
    fake_repo.documents["doc-plan"] = {"id": "doc-plan", "project_id": "proj-1", "kind": "floorplan",
                                       "filename": "plan.pdf", "path": "plan.pdf", "ingested": True}
    await fake_repo.create_sheet("sheet-1", "doc-plan", 0, 612, 792, None, None)
    await fake_repo.upsert_assets("sheet-1", [DOOR_OK])
    note = await _cite_on_door(fake_repo, "404.2.3")

    def cites():
        return [(s, fake_repo.clauses[t]["clause_id"]) for (s, t, k) in fake_repo.links if k == "CITES"]

    await ingest_pending_documents("proj-1", fake_repo, fake_embedder, vision_model=None)
    assert cites() == []  # no codebook yet — nothing to cite

    code = SAMPLES / "ada_excerpt.pdf"
    fake_repo.documents["doc-code"] = {"id": "doc-code", "project_id": "proj-1", "kind": "codebook",
                                       "filename": code.name, "path": str(code), "ingested": False}
    await ingest_pending_documents("proj-1", fake_repo, fake_embedder, vision_model=None)
    assert cites() == [(note.id, "404.2.3")]

    await fake_repo.delete_document("doc-code")
    assert cites() == []
