"""What agents need from the graph, on the in-memory twin: where a node belongs (so
tools can refuse other projects), NodeRefs for citations, an asset's latest verdicts,
a definition's context, and the agent-run store with its per-run explanation cache."""

from __future__ import annotations

from planlint.models import (
    AgentRun,
    AgentStep,
    Annotation,
    AnnotationRole,
    AssetType,
    CheckResult,
    Definition,
    Link,
    LinkKind,
    LinkMethod,
    PhysicalAsset,
    RegulationClause,
    VerdictType,
)
from tests.conftest import FakeEmbedder, FakeRepository


async def _seed(repo: FakeRepository) -> dict:
    repo.documents["doc-plan"] = {"id": "doc-plan", "project_id": "proj-1", "kind": "floorplan", "ingested": True}
    repo.documents["doc-code"] = {"id": "doc-code", "project_id": "proj-1", "kind": "codebook", "ingested": True}
    await repo.create_sheet("sheet-1", "doc-plan", 0, 612, 792, None, None, sheet_number="A1.1")
    door = PhysicalAsset(id="asset-d2", type=AssetType.DOOR, label="D2", bbox=(10, 10, 50, 20))
    await repo.upsert_assets("sheet-1", [door])
    note = Annotation(id="ann-note", page_number=0, text="HARDWARE PER D2", bbox=(60, 10, 140, 18),
                      role=AnnotationRole.NOTE)
    await repo.save_annotations("sheet-1", [note])
    row = Definition(id="def-d2", kind="door", key="D2", title="DOOR D2", text="SIZE: 2'-6\"x7'-0\"",
                     fields={"SIZE": "2'-6\"x7'-0\""}, sheet_id="sheet-1")
    await repo.save_definitions("doc-plan", [row])
    await repo.save_links([
        Link(source_id="asset-d2", source_label="PhysicalAsset", target_id="def-d2",
             target_label="Definition", kind=LinkKind.DEFINED_BY, method=LinkMethod.KEY_MATCH),
        Link(source_id="ann-note", source_label="Annotation", target_id="asset-d2",
             target_label="PhysicalAsset", kind=LinkKind.ANNOTATES, method=LinkMethod.AI,
             confidence=0.7, agent_run_id="agentrun-1"),
    ])
    clause = RegulationClause(id="reg-1", clause_id="404.2.3", title="Clear Width", text="32 inches minimum")
    await repo.upsert_clauses("doc-code", [clause], FakeEmbedder().embed([clause.text]))
    return {"door": door, "note": note, "row": row, "clause": clause}


async def test_node_projects_and_refs():
    repo = FakeRepository()
    await _seed(repo)
    assert await repo.node_projects(["asset-d2", "ann-note", "reg-1", "nope"]) == {
        "asset-d2": "proj-1", "ann-note": "proj-1", "reg-1": "proj-1",
    }
    refs = await repo.nodes_by_ids(["ann-note", "nope", "asset-d2"])
    assert [(r["label"], r["id"]) for r in refs] == [("Annotation", "ann-note"), ("PhysicalAsset", "asset-d2")]


async def test_asset_verdicts_default_to_the_latest_run():
    repo = FakeRepository()
    await _seed(repo)
    fail = CheckResult(verdict=VerdictType.VIOLATES, measured=30.0, required=">= 32 in", reason="30 < 32")
    passing = CheckResult(verdict=VerdictType.COMPLIES_WITH, measured=36.0, required=">= 32 in", reason="ok")
    await repo.write_verdict("asset-d2", "reg-1", "run-A", fail)
    await repo.write_verdict("asset-d2", "reg-1", "run-B", passing)
    latest = await repo.asset_verdicts("asset-d2")
    assert [(v["verdict"], v["clause_id"], v["run_id"]) for v in latest] == [("COMPLIES_WITH", "404.2.3", "run-B")]
    older = await repo.asset_verdicts("asset-d2", "run-A")
    assert [(v["verdict"], v["measured"], v["required"]) for v in older] == [("VIOLATES", 30.0, ">= 32 in")]


async def test_definition_context_carries_fields_and_links():
    repo = FakeRepository()
    await _seed(repo)
    context = await repo.definition_context("def-d2")
    assert context["definition"]["fields"] == {"SIZE": "2'-6\"x7'-0\""}
    assert [(lk["kind"], lk["direction"], lk["node"]["id"]) for lk in context["links"]] == [
        ("DEFINED_BY", "in", "asset-d2")
    ]
    assert await repo.definition_context("nope") is None


async def test_links_carry_their_agent_run():
    repo = FakeRepository()
    await _seed(repo)
    context = await repo.asset_context("asset-d2")
    ai = next(lk for lk in context["links"] if lk["method"] == "ai")
    assert ai["agent_run_id"] == "agentrun-1"


async def test_agent_run_round_trip():
    repo = FakeRepository()
    run = AgentRun(project_id="proj-1", agent="explainer", subject="asset-d2", model="m",
                   steps=[AgentStep(kind="tool", tool="open_asset", summary="door D2", seen=["asset-d2"])],
                   output={"summary": "D2 is too narrow."})
    await repo.save_agent_run(run)
    stored = await repo.get_agent_run(run.id)
    assert stored["steps"][0]["tool"] == "open_asset"
    assert stored["output"] == {"summary": "D2 is too narrow."}
    assert await repo.get_agent_run("agentrun-missing") is None


async def test_explanation_cache_is_per_verification_run():
    repo = FakeRepository()
    await _seed(repo)
    run = AgentRun(project_id="proj-1", agent="explainer", subject="asset-d2", model="m")
    await repo.save_agent_run(run)
    await repo.link_explanation("asset-d2", run.id, "run-A")
    assert (await repo.cached_explanation("asset-d2", "run-A"))["id"] == run.id
    assert await repo.cached_explanation("asset-d2", "run-B") is None
