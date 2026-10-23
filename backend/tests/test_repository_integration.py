"""Integration tests against a live Neo4j (docker compose up -d neo4j).

Run with: uv run pytest -m integration
Skipped automatically when Neo4j is unreachable."""

import uuid

import pytest
from neo4j import AsyncGraphDatabase

from planlint.config import settings
from planlint.graph.repository import GraphRepository
from planlint.models import (
    AssetType,
    CheckResult,
    Detail,
    DetailLink,
    Parameter,
    PhysicalAsset,
    RegulationClause,
    VerdictType,
)
from tests.conftest import FakeEmbedder

pytestmark = pytest.mark.integration


@pytest.fixture
async def repo():
    driver = AsyncGraphDatabase.driver(
        settings.neo4j_uri, auth=(settings.neo4j_user, settings.neo4j_password)
    )
    try:
        await driver.verify_connectivity()
    except Exception:
        await driver.close()
        pytest.skip("Neo4j not reachable — start it with: docker compose up -d neo4j")
    repository = GraphRepository(driver)
    await repository.init_schema()
    yield repository
    await driver.close()


@pytest.fixture
def project_id() -> str:
    return f"proj-test-{uuid.uuid4().hex[:8]}"


async def seed_project(repo: GraphRepository, project_id: str) -> dict:
    await repo.create_project(project_id, "integration test")
    doc_plan = f"doc-{uuid.uuid4().hex[:8]}"
    doc_code = f"doc-{uuid.uuid4().hex[:8]}"
    await repo.create_document(doc_plan, project_id, "floorplan", "plan.pdf", "/tmp/plan.pdf")
    await repo.create_document(doc_code, project_id, "codebook", "ada.pdf", "/tmp/ada.pdf")

    parent = RegulationClause(clause_id="404", title="Doors", text="404 Doors")
    child = RegulationClause(
        clause_id="404.2.3",
        title="Clear Width",
        text="404.2.3 Clear Width. Door openings shall provide a clear width of "
        "32 inches (815 mm) minimum.",
        parent_clause_id="404",
    )
    embedder = FakeEmbedder()
    await repo.upsert_clauses(
        doc_code, [parent, child], embedder.embed([parent.text, child.text])
    )

    sheet_id = f"sheet-{uuid.uuid4().hex[:8]}"
    await repo.create_sheet(sheet_id, doc_plan, 0, 612, 792, '1/4" = 1\'-0"', 48 / 72)
    asset = PhysicalAsset(
        type=AssetType.DOOR,
        label="D2",
        bbox=(10, 10, 50, 20),
        source="vector-snapped",
        measurements={Parameter.CLEAR_WIDTH: 30.0},
    )
    await repo.upsert_assets(sheet_id, [asset])
    return {
        "asset": asset,
        "child": child,
        "embedder": embedder,
        "doc_plan": doc_plan,
        "doc_code": doc_code,
    }


async def test_schema_init_is_idempotent(repo):
    await repo.init_schema()
    await repo.init_schema()


async def test_clause_roundtrip_and_vector_search(repo, project_id):
    seeded = await seed_project(repo, project_id)
    embedder = seeded["embedder"]
    hits = await repo.vector_search(
        project_id, embedder.embed_one("door clear width requirement")
    )
    assert hits, "vector search returned nothing"
    assert hits[0]["clause"]["clause_id"] == "404.2.3"

    ancestors = await repo.ancestors(seeded["child"].id)
    assert [a["clause_id"] for a in ancestors] == ["404"]


async def test_verdict_merge_is_idempotent(repo, project_id):
    seeded = await seed_project(repo, project_id)
    result = CheckResult(
        verdict=VerdictType.VIOLATES,
        measured=30.0,
        required=">= 32 in",
        reason="clear_width is 30 inches, code requires 32 inches minimum",
    )
    for _ in range(3):  # same run -> exactly one edge
        await repo.write_verdict(seeded["asset"].id, seeded["child"].id, "run-A", result)
    await repo.write_verdict(seeded["asset"].id, seeded["child"].id, "run-B", result)

    rows = await repo._run(
        "MATCH (:PhysicalAsset {id: $aid})-[v:VIOLATES]->(:Regulation {id: $rid}) "
        "RETURN v.run_id AS run_id ORDER BY run_id",
        aid=seeded["asset"].id,
        rid=seeded["child"].id,
    )
    assert [row["run_id"] for row in rows] == ["run-A", "run-B"]


async def test_delete_project_cascades(repo, project_id):
    seeded = await seed_project(repo, project_id)
    await repo.write_verdict(
        seeded["asset"].id,
        seeded["child"].id,
        "run-A",
        CheckResult(verdict=VerdictType.VIOLATES, measured=30.0, required=">= 32 in", reason="r"),
    )

    paths = await repo.delete_project(project_id)
    assert sorted(paths) == ["/tmp/ada.pdf", "/tmp/plan.pdf"]

    orphans = await repo._run(
        "MATCH (n {project_id: $pid}) RETURN count(n) AS c", pid=project_id
    )
    assert orphans[0]["c"] == 0
    remaining = await repo._run(
        "MATCH (p:Project {id: $pid}) RETURN count(p) AS c", pid=project_id
    )
    assert remaining[0]["c"] == 0
    assert await repo.delete_project(project_id) is None


async def test_delete_codebook_document_removes_clauses_and_verdict_edges(repo, project_id):
    seeded = await seed_project(repo, project_id)
    await repo.write_verdict(
        seeded["asset"].id,
        seeded["child"].id,
        "run-A",
        CheckResult(verdict=VerdictType.VIOLATES, measured=30.0, required=">= 32 in", reason="r"),
    )

    info = await repo.delete_document(seeded["doc_code"])
    assert info == {"path": "/tmp/ada.pdf", "kind": "codebook", "project_id": project_id}

    regulations = await repo._run(
        "MATCH (r:Regulation {project_id: $pid}) RETURN count(r) AS c", pid=project_id
    )
    assert regulations[0]["c"] == 0
    # The floorplan asset survives, but its verdict edges are gone with the clauses.
    verdicts = await repo._run(
        "MATCH (a:PhysicalAsset {id: $aid}) OPTIONAL MATCH (a)-[v]->() "
        "RETURN count(a) AS assets, count(v) AS verdicts",
        aid=seeded["asset"].id,
    )
    assert verdicts[0] == {"assets": 1, "verdicts": 0}
    payload = await repo.results_payload(project_id)
    assert payload["clauses"] == []
    assert payload["sheets"][0]["assets"][0]["verdicts"] == []
    assert await repo.delete_document(seeded["doc_code"]) is None


async def _plan_sheet(repo: GraphRepository, doc_plan: str, number: str) -> str:
    rows = await repo._run(
        "MATCH (:Document {id: $d})-[:HAS_SHEET]->(s:Sheet) "
        "SET s.sheet_number = $n RETURN s.id AS id",
        d=doc_plan,
        n=number,
    )
    return rows[0]["id"]


async def test_detail_links_carry_depth_and_chain(repo, project_id):
    seeded = await seed_project(repo, project_id)
    await _plan_sheet(repo, seeded["doc_plan"], "A8.1")
    parent = Detail(sheet_number="A8.1", number="1", bbox=(0, 0, 10, 10))
    child = Detail(
        sheet_number="A8.1", number="2", bbox=(20, 0, 30, 10),
        parent_sheet="A8.1", parent_number="1",
    )
    aid = seeded["asset"].id
    await repo.save_details(
        seeded["doc_plan"],
        [parent, child],
        [
            DetailLink(asset_id=aid, sheet_number="A8.1", number="1", depth=0, kind="section"),
            DetailLink(asset_id=aid, sheet_number="A8.1", number="2", depth=1, kind="detail"),
        ],
    )
    payload = await repo.results_payload(project_id)
    details = payload["sheets"][0]["assets"][0]["details"]
    assert sorted((d["number"], d["depth"], d["kind"]) for d in details) == [
        ("1", 0, "section"), ("2", 1, "detail"),
    ]
    chain = await repo._run(
        "MATCH (:Detail {id: $p})-[:SEE_ALSO]->(c:Detail) RETURN c.number AS n", p=parent.id
    )
    assert [r["n"] for r in chain] == ["2"]


async def test_a_view_shows_what_it_applies_to_and_what_it_holds(repo, project_id):
    from planlint.models import Annotation, AnnotationRole, Link, LinkKind, LinkMethod

    seeded = await seed_project(repo, project_id)
    sheet_id = await _plan_sheet(repo, seeded["doc_plan"], "A3.1")
    section = Detail(sheet_number="A3.1", number="1", title="TRANSVERSE SECTION", kind="section",
                     scale='SCALE: 1/4" =1\'-0"', bbox=(0, 0, 500, 500))
    eave = Detail(sheet_number="A3.1", number="4", title="ROOF EAVE SECTION", kind="section", bbox=(510, 0, 900, 500))
    bubble = Annotation(sheet_id=sheet_id, page_number=0, text="1/A3.1", bbox=(600, 600, 620, 620),
                        role=AnnotationRole.CALLOUT, key="1/A3.1", callouts=["1/A3.1"])
    note = Annotation(sheet_id=sheet_id, page_number=0, text="2X10 RAFTERS", bbox=(100, 100, 200, 110),
                      role=AnnotationRole.NOTE)
    await repo.save_annotations(sheet_id, [bubble, note], None)
    aid = seeded["asset"].id
    await repo.save_details(
        seeded["doc_plan"], [section, eave],
        [DetailLink(asset_id=aid, sheet_number="A3.1", number="1", kind="section", method="geometry",
                    rationale="section 1/A3.1 cuts through it", via=bubble.id)],
        [(section, eave)],
    )
    await repo.save_links([
        Link(source_id=bubble.id, source_label="Annotation", target_id=section.id, target_label="Detail",
             kind=LinkKind.REFERS_TO, method=LinkMethod.REGISTRY, confidence=0.9, rationale="callout 1/A3.1"),
        Link(source_id=note.id, source_label="Annotation", target_id=section.id, target_label="Detail",
             kind=LinkKind.WITHIN, method=LinkMethod.CONTAINMENT, confidence=0.9, rationale="printed in view 1/A3.1"),
    ])

    view = await repo.detail_context(section.id)
    assert (view["detail"]["title"], view["detail"]["scale"], view["detail"]["sheet_id"]) == (
        "TRANSVERSE SECTION", 'SCALE: 1/4" =1\'-0"', sheet_id)
    assert [(e["node"]["id"], e["method"], e["rationale"], e["via"]) for e in view["elements"]] == [
        (aid, "geometry", "section 1/A3.1 cuts through it", bubble.id)]
    assert [r["node"]["id"] for r in view["references"]] == [bubble.id]
    assert [n["id"] for n in view["calls"]] == [eave.id]
    assert ([n["id"] for n in view["notes"]], view["text_count"]) == ([note.id], 1)
    assert (await repo.detail_context(eave.id))["called_from"][0]["subtitle"] == "section"
    assert await repo.detail_context("detail-nope") is None
    hop = (await repo.asset_context(aid))["details"][0]
    assert (hop["method"], hop["rationale"], hop["via"], hop["parent"]) == (
        "geometry", "section 1/A3.1 cuts through it", bubble.id, None)
    shown = (await repo.results_payload(project_id))["sheets"][0]["assets"][0]["details"][0]
    assert (shown["method"], shown["rationale"]) == ("geometry", "section 1/A3.1 cuts through it")


async def test_manual_scale_reingest_leaves_no_orphans(repo, project_id):
    seeded = await seed_project(repo, project_id)
    await _plan_sheet(repo, seeded["doc_plan"], "A8.1")
    await repo.save_details(
        seeded["doc_plan"],
        [Detail(sheet_number="A8.1", number="2", bbox=(0, 0, 10, 10))],
        [DetailLink(asset_id=seeded["asset"].id, sheet_number="A8.1", number="2", depth=0, kind="detail")],
    )
    await repo.set_document_manual_scale(seeded["doc_plan"], '1/4" = 1\'-0"')
    rows = await repo._run(
        "MATCH (n:Detail {document_id: $d}) RETURN count(n) AS c", d=seeded["doc_plan"]
    )
    assert rows[0]["c"] == 0


async def test_results_payload_shape(repo, project_id):
    seeded = await seed_project(repo, project_id)
    await repo.write_verdict(
        seeded["asset"].id,
        seeded["child"].id,
        "run-A",
        CheckResult(verdict=VerdictType.VIOLATES, measured=30.0, required=">= 32 in", reason="r"),
    )
    payload = await repo.results_payload(project_id)
    assert payload["project"]["id"] == project_id
    assert len(payload["documents"]) == 2
    assert len(payload["sheets"]) == 1
    sheet = payload["sheets"][0]
    assert sheet["scale_in_per_point"] == pytest.approx(48 / 72)
    asset = sheet["assets"][0]
    assert asset["measurements"] == {"clear_width": 30.0}
    assert asset["verdicts"][0]["verdict"] == "VIOLATES"
    assert asset["verdicts"][0]["clause_id"] == "404.2.3"
    assert {c["clause_id"] for c in payload["clauses"]} == {"404", "404.2.3"}


# ------------------------------------------------------------- link graph


async def _seed_links(repo: GraphRepository, seeded: dict) -> dict:
    from planlint.models import Annotation, AnnotationRole, Definition, Link, LinkKind, LinkMethod

    sheet_id = await _plan_sheet(repo, seeded["doc_plan"], "A1.1")
    asset = seeded["asset"]
    tag = Annotation(sheet_id=sheet_id, page_number=0, text="D2", bbox=(12, 22, 20, 30),
                     role=AnnotationRole.OPENING_TAG, key="D2")
    note = Annotation(sheet_id=sheet_id, page_number=0, text="TEMPERED GLAZING PER ADA 404.2.3",
                      bbox=(60, 60, 160, 69), role=AnnotationRole.NOTE, citations=["404.2.3"])
    row = Definition(kind="door", key="D2", title="DOOR D2", text="SIZE: 2'-6\"x7'-0\"",
                     fields={"SIZE": "2'-6\"x7'-0\""}, sheet_id=sheet_id)
    embedder = seeded["embedder"]
    await repo.save_annotations(sheet_id, [tag, note], [None, embedder.embed_one(note.text)])
    await repo.save_definitions(seeded["doc_plan"], [row], [embedder.embed_one(row.text)])
    await repo.save_links([
        Link(source_id=tag.id, source_label="Annotation", target_id=asset.id,
             target_label="PhysicalAsset", kind=LinkKind.ANNOTATES, method=LinkMethod.PROXIMITY,
             confidence=0.8, rationale="tag D2 beside it"),
        Link(source_id=tag.id, source_label="Annotation", target_id=row.id,
             target_label="Definition", kind=LinkKind.KEYED_TO, method=LinkMethod.KEY_MATCH,
             confidence=0.95),
        Link(source_id=asset.id, source_label="PhysicalAsset", target_id=row.id,
             target_label="Definition", kind=LinkKind.DEFINED_BY, method=LinkMethod.KEY_MATCH,
             confidence=0.95),
        Link(source_id=note.id, source_label="Annotation", target_id=asset.id,
             target_label="PhysicalAsset", kind=LinkKind.ANNOTATES, method=LinkMethod.LEADER,
             confidence=0.9),
    ])
    return {"sheet_id": sheet_id, "tag": tag, "note": note, "row": row}


async def test_link_graph_round_trip(repo, project_id):
    seeded = await seed_project(repo, project_id)
    graph = await _seed_links(repo, seeded)

    annotations = {a["id"]: a for a in await repo.get_sheet_annotations(graph["sheet_id"])}
    assert set(annotations) == {graph["tag"].id, graph["note"].id}
    tag_links = {(lk["kind"], lk["direction"], lk["node"]["label"]) for lk in annotations[graph["tag"].id]["links"]}
    assert tag_links == {("ANNOTATES", "out", "PhysicalAsset"), ("KEYED_TO", "out", "Definition")}

    context = await repo.asset_context(seeded["asset"].id)
    assert context["asset"]["sheet_id"] == graph["sheet_id"]
    got = {(lk["kind"], lk["direction"], lk["node"]["id"]) for lk in context["links"]}
    assert got == {
        ("ANNOTATES", "in", graph["tag"].id),
        ("ANNOTATES", "in", graph["note"].id),
        ("DEFINED_BY", "out", graph["row"].id),
    }
    row = next(lk["node"] for lk in context["links"] if lk["kind"] == "DEFINED_BY")
    assert (row["title"], row["fields"]) == ("DOOR D2", {"SIZE": "2'-6\"x7'-0\""})

    assert await repo.link_citations(project_id) == 1
    context = await repo.asset_context(seeded["asset"].id)
    assert [c["node"]["title"] for c in context["citations"]] == ["404.2.3 Clear Width"]
    search_context = await repo.asset_search_context(seeded["asset"].id)
    assert search_context["regulation_ids"] == [seeded["child"].id]
    assert "TEMPERED GLAZING PER ADA 404.2.3" in search_context["terms"]


async def test_link_citations_is_idempotent(repo, project_id):
    seeded = await seed_project(repo, project_id)
    graph = await _seed_links(repo, seeded)
    await repo.link_citations(project_id)
    await repo.link_citations(project_id)
    rows = await repo._run(
        "MATCH (:Annotation {id: $id})-[c:CITES]->(:Regulation) RETURN count(c) AS c",
        id=graph["note"].id,
    )
    assert rows[0]["c"] == 1


async def test_search_fuses_fulltext_and_vectors(repo, project_id):
    seeded = await seed_project(repo, project_id)
    graph = await _seed_links(repo, seeded)
    by_keyword = await repo.search(project_id, "tempered glazing", None)
    assert by_keyword[0]["id"] == graph["note"].id and by_keyword[0]["via"] == ["keyword"]
    hybrid = await repo.search(project_id, "door clear width", seeded["embedder"].embed_one("door clear width"))
    assert any(hit["label"] == "Regulation" for hit in hybrid)
    assert all(hit["id"] for hit in hybrid)


async def test_a_very_long_search_still_answers(repo, project_id):
    # one full-text clause per word used to exceed Lucene's clause limit and error
    seeded = await seed_project(repo, project_id)
    graph = await _seed_links(repo, seeded)
    query = "tempered glazing " + " ".join(f"word{i}" for i in range(1500))
    hits = await repo.search(project_id, query, None)
    assert hits and hits[0]["id"] == graph["note"].id


async def test_specs_are_definitions_and_all_index_specs_persist(repo, project_id):
    from planlint.models import Spec

    seeded = await seed_project(repo, project_id)
    index = {"F60": Spec(code="F60", category="finish", description="Hardwood Floor"),
             "X40": Spec(code="X40", category="fixture", description="Lavatory")}
    await repo.save_specs(seeded["doc_plan"], index, [(seeded["asset"].id, "F60")])
    rows = await repo._run(
        "MATCH (d:Definition:Spec {document_id: $d}) RETURN d.key AS key, d.kind AS kind ORDER BY key",
        d=seeded["doc_plan"],
    )
    assert [(r["key"], r["kind"]) for r in rows] == [("F60", "finish"), ("X40", "fixture")]


async def test_manual_scale_reingest_drops_the_link_graph(repo, project_id):
    seeded = await seed_project(repo, project_id)
    await _seed_links(repo, seeded)
    await repo.set_document_manual_scale(seeded["doc_plan"], '1/4" = 1\'-0"')
    rows = await repo._run(
        "MATCH (n) WHERE (n:Annotation OR n:Definition) AND n.document_id = $d RETURN count(n) AS c",
        d=seeded["doc_plan"],
    )
    assert rows[0]["c"] == 0


async def test_delete_project_cascades_the_link_graph(repo, project_id):
    seeded = await seed_project(repo, project_id)
    await _seed_links(repo, seeded)
    await repo.link_citations(project_id)
    await repo.delete_project(project_id)
    orphans = await repo._run("MATCH (n {project_id: $pid}) RETURN count(n) AS c", pid=project_id)
    assert orphans[0]["c"] == 0


async def _crowd_with_decoy_projects(repo: GraphRepository, query: str, n: int = 60) -> list[str]:
    """Other projects whose clauses and notes match `query` EXACTLY — strictly closer
    than anything the project under test has — so a global nearest-neighbour list
    is entirely theirs."""
    from planlint.models import Annotation, AnnotationRole

    embedder, ids = FakeEmbedder(), []
    for _ in range(n):
        pid = f"proj-test-decoy-{uuid.uuid4().hex[:8]}"
        doc = f"doc-{uuid.uuid4().hex[:8]}"
        await repo.create_project(pid, "decoy")
        await repo.create_document(doc, pid, "codebook", "decoy.pdf", "/tmp/decoy.pdf")
        clause = RegulationClause(clause_id="999.9", title="Decoy", text=query)
        await repo.upsert_clauses(doc, [clause], [embedder.embed_one(query)])
        plan = f"doc-{uuid.uuid4().hex[:8]}"
        await repo.create_document(plan, pid, "floorplan", "decoy-plan.pdf", "/tmp/decoy-plan.pdf")
        sheet = f"sheet-{uuid.uuid4().hex[:8]}"
        await repo.create_sheet(sheet, plan, 0, 612, 792, None, None)
        note = Annotation(sheet_id=sheet, page_number=0, text=query, bbox=(0, 0, 10, 10),
                          role=AnnotationRole.NOTE)
        await repo.save_annotations(sheet, [note], [embedder.embed_one(query)])
        ids.append(pid)
    return ids


async def test_agent_runs_and_explanations_round_trip(repo, project_id):
    from planlint.models import AgentRun, AgentStep

    seeded = await seed_project(repo, project_id)
    graph = await _seed_links(repo, seeded)
    asset_id, clause_id = seeded["asset"].id, seeded["child"].id
    fail = CheckResult(verdict=VerdictType.VIOLATES, measured=30.0, required=">= 32 in", reason="30 < 32")
    await repo.write_verdict(asset_id, clause_id, "run-A", fail)
    verdicts = await repo.asset_verdicts(asset_id)
    assert [(v["verdict"], v["clause_id"], v["run_id"]) for v in verdicts] == [("VIOLATES", "404.2.3", "run-A")]

    assert await repo.node_projects([asset_id, graph["note"].id, "nope"]) == {
        asset_id: project_id, graph["note"].id: project_id,
    }
    refs = await repo.nodes_by_ids([graph["note"].id, "nope", asset_id])
    assert [(r["label"], r["id"]) for r in refs] == [("Annotation", graph["note"].id), ("PhysicalAsset", asset_id)]
    definition = await repo.definition_context(graph["row"].id)
    assert definition["definition"]["fields"] == {"SIZE": "2'-6\"x7'-0\""}

    run = AgentRun(project_id=project_id, agent="explainer", subject=asset_id, model="m",
                   steps=[AgentStep(kind="tool", tool="open_asset", seen=[asset_id])],
                   output={"summary": "too narrow"})
    await repo.save_agent_run(run)
    assert (await repo.get_agent_run(run.id))["steps"][0]["seen"] == [asset_id]
    await repo.link_explanation(asset_id, run.id, "run-A")
    assert (await repo.cached_explanation(asset_id, "run-A"))["id"] == run.id
    assert await repo.cached_explanation(asset_id, "run-B") is None
    # An offline explanation standing in for a failed run keeps why, so it is served
    # as is rather than re-running the explainer on every request.
    fallback = AgentRun(project_id=project_id, agent="explainer", subject=asset_id, model="offline",
                        status="offline", output={"summary": "too narrow"},
                        fallback_reason="its output kept failing the grounding checks")
    await repo.save_agent_run(fallback)
    await repo.link_explanation(asset_id, fallback.id, "run-B")
    cached = await repo.cached_explanation(asset_id, "run-B")
    assert (cached["id"], cached["fallback_reason"]) == (fallback.id, "its output kept failing the grounding checks")

    from planlint.models import Link, LinkKind, LinkMethod
    await repo.save_links([Link(source_id=graph["note"].id, source_label="Annotation", target_id=asset_id,
                                target_label="PhysicalAsset", kind=LinkKind.MENTIONS, method=LinkMethod.AI,
                                confidence=0.7, rationale="names D2", agent_run_id=run.id)])
    context = await repo.asset_context(asset_id)
    ai = next(lk for lk in context["links"] if lk["method"] == "ai")
    assert ai["agent_run_id"] == run.id

    import json
    learned = {"opening_tag": r"^\d{3}[A-Z]$", "room_number": None, "note_headings": ["SHEET KEYNOTES"]}
    await repo.set_document_conventions(seeded["doc_plan"], learned, run.id)
    document = await repo.get_document(seeded["doc_plan"])
    assert json.loads(document["conventions"]) == learned and document["conventions_run"] == run.id
    await repo.set_document_conventions(seeded["doc_plan"], None, None)  # a re-read learned nothing
    document = await repo.get_document(seeded["doc_plan"])
    assert document.get("conventions") is None and document.get("conventions_run") is None

    await repo.delete_project(project_id)
    assert await repo.get_agent_run(run.id) is None


async def test_vector_search_is_scoped_before_ranking(repo, project_id):
    # The same codebook in many projects (or simply closer clauses elsewhere) must
    # never crowd a project's own clauses out of its retrieval: the project is
    # seeded first, then outnumbered by strictly closer decoys elsewhere.
    query = "door clear width requirement"
    seeded = await seed_project(repo, project_id)
    decoys = await _crowd_with_decoy_projects(repo, query, n=100)
    try:
        hits = await repo.vector_search(project_id, seeded["embedder"].embed_one(query))
        assert [h["clause"]["clause_id"] for h in hits][:1] == ["404.2.3"]
        found = await repo.search(project_id, "nothing-matches-this-keyword", seeded["embedder"].embed_one(query))
        assert found and all(h["id"] != "" for h in found)
        assert {h["label"] for h in found} >= {"Regulation"}
    finally:
        for pid in decoys:
            await repo.delete_project(pid)
