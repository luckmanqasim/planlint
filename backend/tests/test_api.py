"""API tests over the ASGI app with the in-memory repository injected."""

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from planlint.api.main import create_app
from planlint.models import CheckResult, Constraint, PhysicalAsset, RegulationClause  # noqa: F401
from tests.conftest import FakeEmbedder, FakeRepository


class ApiFakeRepository(FakeRepository):
    """Extends the pipeline fake with the project/document/results methods
    the routes need."""

    def __init__(self):
        super().__init__()
        self.projects: dict[str, dict] = {}

    async def create_project(self, project_id: str, name: str) -> None:
        self.projects[project_id] = {"id": project_id, "name": name}

    async def list_projects(self):
        return [{**p, "document_count": 0} for p in self.projects.values()]

    async def create_document(self, document_id, project_id, kind, filename, path) -> None:
        self.documents[document_id] = {
            "id": document_id, "project_id": project_id, "kind": kind,
            "filename": filename, "path": path, "ingested": True,  # skip real ingestion
        }

    async def get_document(self, document_id):
        return self.documents.get(document_id)

    async def get_project(self, project_id):
        return self.projects.get(project_id)

    async def delete_project(self, project_id):
        if project_id not in self.projects:
            return None
        del self.projects[project_id]
        owned = [d_id for d_id, d in self.documents.items() if d["project_id"] == project_id]
        return [self.documents.pop(d_id)["path"] for d_id in owned]

    async def delete_document(self, document_id):
        document = self.documents.pop(document_id, None)
        if document is None:
            return None
        return {
            "path": document["path"],
            "kind": document["kind"],
            "project_id": document["project_id"],
        }

    async def results_payload(self, project_id, run_id=None):
        if project_id not in self.projects:
            return {}
        return {
            "project": self.projects[project_id],
            "documents": [d for d in self.documents.values() if d["project_id"] == project_id],
            "sheets": [],
            "clauses": [],
        }

    async def reset_document_ingestion(self, document_id) -> None:
        self.documents[document_id]["ingested"] = False
        self.sheets = {s: row for s, row in self.sheets.items() if row["document_id"] != document_id}

    async def set_document_manual_scale(self, document_id, scale_text) -> None:
        await self.reset_document_ingestion(document_id)
        self.documents[document_id]["manual_scale_text"] = scale_text


@pytest.fixture
async def client(tmp_path, monkeypatch):
    from planlint.config import settings

    monkeypatch.setattr(settings, "planlint_data_dir", tmp_path)
    monkeypatch.setattr(settings, "planlint_offline_sample", True)
    app = create_app(repo=ApiFakeRepository(), embedder=FakeEmbedder())
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        async with app.router.lifespan_context(app):
            yield http, app


async def test_create_and_list_projects(client):
    http, _ = client
    created = await http.post("/projects", json={"name": "Tower A"})
    assert created.status_code == 201
    listed = await http.get("/projects")
    assert listed.json()[0]["name"] == "Tower A"


async def test_upload_document_stores_file(client, tmp_path):
    http, app = client
    project = (await http.post("/projects", json={"name": "P"})).json()
    response = await http.post(
        f"/projects/{project['id']}/documents",
        params={"kind": "codebook"},
        files={"file": ("ada.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    assert response.status_code == 201
    document = await app.state.repo.get_document(response.json()["id"])
    assert document is not None
    with open(document["path"], "rb") as fh:
        assert fh.read().startswith(b"%PDF")


async def test_upload_rejects_bad_kind(client):
    http, _ = client
    project = (await http.post("/projects", json={"name": "P"})).json()
    response = await http.post(
        f"/projects/{project['id']}/documents",
        params={"kind": "blueprint"},
        files={"file": ("x.pdf", b"%PDF", "application/pdf")},
    )
    assert response.status_code == 422


async def test_verify_streams_events_to_done(client):
    http, app = client
    project = (await http.post("/projects", json={"name": "P"})).json()
    started = await http.post(f"/projects/{project['id']}/verify")
    assert started.status_code == 202
    run_id = started.json()["run_id"]

    # Let the background job finish (no documents -> immediate done).
    run = app.state.runs.get(run_id)
    await asyncio.wait_for(run.task, timeout=10)

    events = []
    async with http.stream("GET", f"/runs/{run_id}/events") as response:
        assert response.status_code == 200
        async for line in response.aiter_lines():
            if line.startswith("data:"):
                events.append(json.loads(line.removeprefix("data:").strip()))
    assert events[-1]["stage"] == "done"


async def test_results_unknown_project_404(client):
    http, _ = client
    assert (await http.get("/projects/nope/results")).status_code == 404


async def test_verify_unknown_project_404(client):
    http, _ = client
    assert (await http.post("/projects/proj-missing/verify")).status_code == 404


async def test_upload_unknown_project_404_leaves_no_file(client, tmp_path):
    http, _ = client
    response = await http.post(
        "/projects/proj-missing/documents",
        params={"kind": "codebook"},
        files={"file": ("x.pdf", b"%PDF", "application/pdf")},
    )
    assert response.status_code == 404
    assert list(tmp_path.rglob("*")) == []  # nothing written to the data dir


async def test_delete_project_removes_graph_and_files(client):
    http, app = client
    project = (await http.post("/projects", json={"name": "P"})).json()
    upload = await http.post(
        f"/projects/{project['id']}/documents",
        params={"kind": "floorplan"},
        files={"file": ("plan.pdf", b"%PDF-1.4", "application/pdf")},
    )
    path = Path((await app.state.repo.get_document(upload.json()["id"]))["path"])
    assert path.exists()

    response = await http.delete(f"/projects/{project['id']}")
    assert response.status_code == 204
    assert not path.exists()
    assert (await http.get(f"/projects/{project['id']}/results")).status_code == 404


async def test_delete_project_unknown_404(client):
    http, _ = client
    assert (await http.delete("/projects/proj-doesnotexist")).status_code == 404


async def test_delete_project_bad_id_404(client, tmp_path):
    http, _ = client
    # ids with path separators or spaces must be rejected before touching disk
    assert (await http.delete("/projects/..%2F..%2Fpwn")).status_code == 404
    assert (await http.delete("/projects/a b")).status_code == 404
    assert list(tmp_path.rglob("*")) == []


async def test_delete_document_removes_file(client):
    http, app = client
    project = (await http.post("/projects", json={"name": "P"})).json()
    upload = await http.post(
        f"/projects/{project['id']}/documents",
        params={"kind": "codebook"},
        files={"file": ("code.pdf", b"%PDF-1.4", "application/pdf")},
    )
    document_id = upload.json()["id"]
    path = Path((await app.state.repo.get_document(document_id))["path"])
    assert path.exists()

    assert (await http.delete(f"/documents/{document_id}")).status_code == 204
    assert not path.exists()
    assert await app.state.repo.get_document(document_id) is None
    assert (await http.delete(f"/documents/{document_id}")).status_code == 404


async def test_delete_project_evicts_its_runs(client):
    http, app = client
    project = (await http.post("/projects", json={"name": "P"})).json()
    run_id = (await http.post(f"/projects/{project['id']}/verify")).json()["run_id"]
    await asyncio.wait_for(app.state.runs.get(run_id).task, timeout=10)

    assert (await http.delete(f"/projects/{project['id']}")).status_code == 204
    assert app.state.runs.get(run_id) is None


async def test_scale_patch_validates(client):
    http, app = client
    project = (await http.post("/projects", json={"name": "P"})).json()
    upload = await http.post(
        f"/projects/{project['id']}/documents",
        params={"kind": "floorplan"},
        files={"file": ("plan.pdf", b"%PDF-1.4", "application/pdf")},
    )
    document_id = upload.json()["id"]

    bad = await http.patch(f"/documents/{document_id}/scale", json={"scale_text": "banana"})
    assert bad.status_code == 422

    good = await http.patch(
        f"/documents/{document_id}/scale", json={"scale_text": '1/4" = 1\'-0"'}
    )
    assert good.status_code == 200
    document = await app.state.repo.get_document(document_id)
    assert document["manual_scale_text"] == '1/4" = 1\'-0"'
    assert document["ingested"] is False


async def _upload(http, kind: str) -> tuple[str, str]:
    project = (await http.post("/projects", json={"name": "P"})).json()
    upload = await http.post(
        f"/projects/{project['id']}/documents",
        params={"kind": kind},
        files={"file": (f"{kind}.pdf", b"%PDF-1.4", "application/pdf")},
    )
    return project["id"], upload.json()["id"]


async def test_reingest_queues_a_floor_plan_for_the_next_run(client):
    """A drawing ingested before the link graph existed has no text layer; asking to
    re-read it resets its ingestion so the next verification run rebuilds it."""
    http, app = client
    _project_id, document_id = await _upload(http, "floorplan")
    assert (await app.state.repo.get_document(document_id))["ingested"] is True

    response = await http.post(f"/documents/{document_id}/reingest")

    assert response.status_code == 200
    assert (await app.state.repo.get_document(document_id))["ingested"] is False


async def test_reingest_refuses_a_codebook(client):
    """Re-reading a codebook would drop its clauses and cached constraints — not
    what a missing drawing text layer calls for."""
    http, app = client
    _project_id, document_id = await _upload(http, "codebook")

    response = await http.post(f"/documents/{document_id}/reingest")

    assert response.status_code == 422
    assert (await app.state.repo.get_document(document_id))["ingested"] is True


async def test_reingest_unknown_document(client):
    http, _ = client
    assert (await http.post("/documents/doc-missing/reingest")).status_code == 404


# ------------------------------------------------------------- link graph API


async def _linked_project(app) -> dict:
    """A plan sheet with a door, its tag, a glazing note and its schedule row — the
    door's schedule width (36) disagreeing with a printed dimension (30)."""
    from planlint.models import (
        Annotation, AnnotationRole, AssetType, Definition, Link, LinkKind, LinkMethod,
        MeasurementEvidence, Parameter,
    )

    repo = app.state.repo
    await repo.create_project("proj-l", "Linked")
    repo.documents["doc-plan"] = {"id": "doc-plan", "project_id": "proj-l", "kind": "floorplan",
                                  "filename": "plan.pdf", "path": "plan.pdf", "ingested": True}
    await repo.create_sheet("sheet-1", "doc-plan", 0, 612, 792, None, None, sheet_number="A1.1")
    tag = Annotation(sheet_id="sheet-1", page_number=0, text="D3", bbox=(12, 22, 20, 30),
                     role=AnnotationRole.OPENING_TAG, key="D3")
    note = Annotation(sheet_id="sheet-1", page_number=0, text="TEMPERED GLAZING IN LITE",
                      bbox=(60, 60, 160, 69), role=AnnotationRole.NOTE)
    width = Parameter.CLEAR_WIDTH
    door = PhysicalAsset(
        id="asset-d3", type=AssetType.DOOR, label="D3", bbox=(10, 10, 50, 20),
        measurements={width: 36.0},
        evidence=[
            MeasurementEvidence(parameter=width, value=36.0, source="schedule", confidence=0.95,
                                chosen=True, definition_id="def-d3"),
            MeasurementEvidence(parameter=width, value=30.0, source="dimension-grid",
                                confidence=0.95, annotation_id=tag.id),
        ],
    )
    await repo.upsert_assets("sheet-1", [door])
    await repo.save_annotations("sheet-1", [tag, note], [None, FakeEmbedder().embed_one(note.text)])
    row = Definition(id="def-d3", kind="door", key="D3", title="DOOR D3",
                     fields={"FIRE RATING": "20 MIN"}, text="FIRE RATING: 20 MIN", sheet_id="sheet-1")
    await repo.save_definitions("doc-plan", [row])
    await repo.save_links([
        Link(source_id=tag.id, source_label="Annotation", target_id=door.id,
             target_label="PhysicalAsset", kind=LinkKind.ANNOTATES, method=LinkMethod.PROXIMITY,
             confidence=0.8, rationale="tag D3 beside it"),
        Link(source_id=door.id, source_label="PhysicalAsset", target_id=row.id,
             target_label="Definition", kind=LinkKind.DEFINED_BY, method=LinkMethod.KEY_MATCH,
             confidence=0.95, rationale="tagged D3"),
    ])
    return {"tag": tag, "note": note, "door": door, "row": row}


async def test_sheet_annotations_endpoint(client):
    http, app = client
    graph = await _linked_project(app)
    response = await http.get("/sheets/sheet-1/annotations")
    assert response.status_code == 200
    by_text = {a["text"]: a for a in response.json()}
    assert set(by_text) == {"D3", "TEMPERED GLAZING IN LITE"}
    assert [(lk["kind"], lk["direction"], lk["node"]["id"]) for lk in by_text["D3"]["links"]] == [
        ("ANNOTATES", "out", graph["door"].id)
    ]
    assert (await http.get("/sheets/sheet-nope/annotations")).status_code == 404


async def test_asset_context_endpoint(client):
    http, app = client
    graph = await _linked_project(app)
    response = await http.get(f"/assets/{graph['door'].id}/context")
    assert response.status_code == 200
    context = response.json()
    defined = next(lk for lk in context["links"] if lk["kind"] == "DEFINED_BY")
    assert (defined["node"]["title"], defined["node"]["fields"]) == ("DOOR D3", {"FIRE RATING": "20 MIN"})
    sources = {e["source"]: e["node"]["label"] for e in context["evidence"]}
    assert sources == {"schedule": "Definition", "dimension-grid": "Annotation"}
    assert context["disagreements"] == ["clear_width"]
    assert (await http.get("/assets/asset-nope/context")).status_code == 404


async def test_annotation_endpoint(client):
    http, app = client
    graph = await _linked_project(app)
    response = await http.get(f"/annotations/{graph['tag'].id}")
    assert response.status_code == 200
    body = response.json()
    assert (body["annotation"]["text"], body["annotation"]["sheet_number"]) == ("D3", "A1.1")
    assert [lk["node"]["id"] for lk in body["links"]] == [graph["door"].id]
    assert (await http.get("/annotations/ann-nope")).status_code == 404


async def test_view_endpoint_shows_what_a_view_holds_and_what_it_applies_to(client):
    from planlint.models import Annotation, AnnotationRole, Detail, DetailLink, Link, LinkKind, LinkMethod

    http, app = client
    graph = await _linked_project(app)
    repo = app.state.repo
    await repo.create_sheet("sheet-31", "doc-plan", 1, 1224, 792, None, None, sheet_number="A3.1")
    await repo.create_sheet("sheet-42", "doc-plan", 2, 1224, 792, None, None, sheet_number="A4.2")
    section = Detail(sheet_number="A3.1", number="1", title="TRANSVERSE SECTION", scale='SCALE: 1/4" =1\'-0"',
                     kind="section", bbox=(40, 20, 1100, 700))
    eave = Detail(sheet_number="A4.2", number="4", title="ROOF EAVE SECTION", kind="section", bbox=(40, 20, 500, 400))
    bubble = Annotation(sheet_id="sheet-1", page_number=0, text="1/A3.1", bbox=(300, 40, 320, 60),
                        role=AnnotationRole.CALLOUT, key="1/A3.1", callouts=["1/A3.1"])
    inside = Annotation(sheet_id="sheet-31", page_number=1, text="2X10 RAFTERS @ 16\" O.C.", bbox=(400, 100, 520, 109),
                        role=AnnotationRole.NOTE)
    pitch = Annotation(sheet_id="sheet-31", page_number=1, text="12", bbox=(300, 90, 306, 98),
                       role=AnnotationRole.OTHER)  # a roof-pitch figure: counted, not listed as a note
    await repo.save_annotations("sheet-1", [bubble], None)
    await repo.save_annotations("sheet-31", [inside, pitch], None)
    hop = DetailLink(asset_id=graph["door"].id, sheet_number="A3.1", number="1", kind="section", method="geometry",
                     rationale="section 1/A3.1 cuts through it", via=bubble.id)
    await repo.save_details("doc-plan", [section, eave], [hop], [(section, eave)])
    await repo.save_links([
        Link(source_id=bubble.id, source_label="Annotation", target_id=section.id, target_label="Detail",
             kind=LinkKind.REFERS_TO, method=LinkMethod.REGISTRY, confidence=0.9, rationale="callout 1/A3.1"),
        Link(source_id=inside.id, source_label="Annotation", target_id=section.id, target_label="Detail",
             kind=LinkKind.WITHIN, method=LinkMethod.CONTAINMENT, confidence=0.9, rationale="printed in view 1/A3.1"),
        Link(source_id=pitch.id, source_label="Annotation", target_id=section.id, target_label="Detail",
             kind=LinkKind.WITHIN, method=LinkMethod.CONTAINMENT, confidence=0.9, rationale="printed in view 1/A3.1"),
    ])

    response = await http.get(f"/details/{section.id}")
    assert response.status_code == 200
    body = response.json()
    assert {k: body["detail"][k] for k in ("number", "sheet_number", "title", "kind", "sheet_id")} == {
        "number": "1", "sheet_number": "A3.1", "title": "TRANSVERSE SECTION", "kind": "section",
        "sheet_id": "sheet-31"}
    assert [(e["node"]["id"], e["depth"], e["method"], e["rationale"], e["via"]) for e in body["elements"]] == [
        (graph["door"].id, 0, "geometry", "section 1/A3.1 cuts through it", bubble.id)]
    assert [(r["node"]["id"], r["rationale"]) for r in body["references"]] == [(bubble.id, "callout 1/A3.1")]
    assert [(n["id"], n["key"]) for n in body["calls"]] == [(eave.id, "4/A4.2")] and body["called_from"] == []
    assert ([n["id"] for n in body["notes"]], body["text_count"]) == ([inside.id], 2)
    assert body["references"][0]["node"]["subtitle"] == "callout"
    assert (await http.get(f"/details/{eave.id}")).json()["called_from"][0]["subtitle"] == "section"
    assert (await http.get("/details/detail-nope")).status_code == 404


async def test_search_rejects_blank_query_and_returns_hits(client):
    http, app = client
    graph = await _linked_project(app)
    for blank in ("", "   "):
        assert (await http.get("/projects/proj-l/search", params={"q": blank})).status_code == 422
    hits = (await http.get("/projects/proj-l/search", params={"q": "tempered glazing"})).json()
    assert (hits[0]["id"], hits[0]["label"], "keyword" in hits[0]["via"]) == (graph["note"].id, "Annotation", True)
    by_mark = (await http.get("/projects/proj-l/search", params={"q": "d3", "limit": 500})).json()
    assert {h["id"] for h in by_mark} >= {graph["door"].id, graph["tag"].id, graph["row"].id}
    assert (await http.get("/projects/proj-nope/search", params={"q": "x"})).status_code == 404


async def test_search_rejects_an_overlong_query(client):
    http, app = client
    await _linked_project(app)
    response = await http.get("/projects/proj-l/search", params={"q": "glazing " * 100})
    assert response.status_code == 422
    assert "500" in response.json()["detail"]


async def test_sample_variants(client):
    http, app = client

    def files_of(project_id):
        return sorted(d["filename"] for d in app.state.repo.documents.values() if d["project_id"] == project_id)

    door_audit = (await http.post("/projects/sample")).json()["id"]
    assert files_of(door_audit) == ["ada_excerpt.pdf", "sample_floorplan.pdf"]
    linked = await http.post("/projects/sample", params={"variant": "drawing-set"})
    assert linked.status_code == 201
    assert files_of(linked.json()["id"]) == ["ada_excerpt.pdf", "sample_drawing_set.pdf"]
    assert (await http.post("/projects/sample", params={"variant": "nope"})).status_code == 422


# ------------------------------------------------------------------- agents


async def _agent_client(tmp_path, monkeypatch, model):
    """A client whose agents run on `model` (a scripted FunctionModel)."""
    from planlint.config import settings

    monkeypatch.setattr(settings, "planlint_data_dir", tmp_path)
    app = create_app(repo=ApiFakeRepository(), embedder=FakeEmbedder(), agent_model=model)
    return app


async def _seed_agents(app):
    from tests.agent_fixtures import PROJECT, seed_linked_project

    await app.state.repo.create_project(PROJECT, "Agents")
    await seed_linked_project(app.state.repo)


async def test_explain_offline_then_cached(client):
    http, app = client
    await _seed_agents(app)

    first = (await http.post("/assets/asset-d2/explain")).json()
    assert (first["offline"], first["cached"], first["degraded"]) == (True, False, None)
    assert "held for review" in first["explanation"]["summary"]
    cites = first["explanation"]["checks"][0]["cites"]
    assert {c["id"] for c in cites} >= {"def-d2", "ann-dim"} and all("label" in c for c in cites)

    second = (await http.post("/assets/asset-d2/explain")).json()
    assert second["cached"] is True and second["agent_run_id"] == first["agent_run_id"]


async def test_explain_unknown_or_non_asset_is_404(client):
    http, app = client
    await _seed_agents(app)
    assert (await http.post("/assets/nope/explain")).status_code == 404
    assert (await http.post("/assets/ann-note/explain")).status_code == 404


async def test_explain_with_an_injected_agent(tmp_path, monkeypatch):
    from pydantic_ai.messages import ModelResponse, ToolCallPart
    from pydantic_ai.models.function import FunctionModel

    calls = []

    def model_fn(messages, info):
        calls.append(1)
        if len(calls) == 1:
            return ModelResponse(parts=[ToolCallPart("open_asset", {"asset_id": "asset-d2"})])
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {
            "summary": "D2 was held for review: the schedule says 36 in, the dimension line 30 in.",
            "points": [{"text": "The dimension line reads 2'-6\".", "cites": ["ann-dim"]}],
        })])

    app = await _agent_client(tmp_path, monkeypatch, FunctionModel(model_fn))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        async with app.router.lifespan_context(app):
            await _seed_agents(app)
            body = (await http.post("/assets/asset-d2/explain")).json()
            assert (body["offline"], body["cached"], body["lookups"]) == (False, False, 1)
            assert body["explanation"]["points"][0]["cites"][0]["id"] == "ann-dim"

            run = (await http.get(f"/agent-runs/{body['agent_run_id']}")).json()
            assert [step["kind"] for step in run["steps"]] == ["tool", "answer"]
            assert (await http.get("/agent-runs/agentrun-missing")).status_code == 404


async def test_explain_degrades_to_offline_when_the_agent_fails(tmp_path, monkeypatch):
    from pydantic_ai.models.function import FunctionModel

    def broken(messages, info):
        raise RuntimeError("provider unavailable")

    app = await _agent_client(tmp_path, monkeypatch, FunctionModel(broken))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        async with app.router.lifespan_context(app):
            await _seed_agents(app)
            response = await http.post("/assets/asset-d2/explain")
            assert response.status_code == 200
            body = response.json()
            assert body["offline"] is True and "the model call failed" in body["degraded"]
            assert "provider unavailable" not in body["degraded"]  # raw provider text stays in the log
            assert any(run["status"] == "failed" for run in app.state.repo.agent_runs.values())


async def test_a_failing_model_is_tried_once_per_pause_not_on_every_explain(tmp_path, monkeypatch):
    from pydantic_ai.exceptions import ModelHTTPError
    from pydantic_ai.models.function import FunctionModel

    calls = []

    def down(messages, info):
        calls.append(1)
        raise ModelHTTPError(503, "m")

    app = await _agent_client(tmp_path, monkeypatch, FunctionModel(down))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        async with app.router.lifespan_context(app):
            await _seed_agents(app)
            first = (await http.post("/assets/asset-d2/explain")).json()
            assert first["offline"] is True and "unavailable" in first["degraded"]
            again = (await http.post("/assets/asset-d2/explain")).json()
            assert again["offline"] is True and "paused" in again["degraded"]
            asked = (await http.post("/projects/proj-1/ask", json={"question": "panic hardware?"})).json()
            assert asked["offline"] is True and "paused" in asked["degraded"]
            assert len(calls) == 1  # the provider was tried once
            runs = app.state.repo.agent_runs.values()
            assert sum(run["status"] == "failed" for run in runs) == 1


async def test_an_explanation_the_agent_could_not_ground_stands_until_explained_again(tmp_path, monkeypatch):
    from pydantic_ai.messages import ModelResponse, ToolCallPart
    from pydantic_ai.models.function import FunctionModel

    calls = []

    def ungrounded(messages, info):  # never opens the asset, so every answer is bounced
        calls.append(1)
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"summary": "D2 is fine."})])

    app = await _agent_client(tmp_path, monkeypatch, FunctionModel(ungrounded))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        async with app.router.lifespan_context(app):
            await _seed_agents(app)
            first = (await http.post("/assets/asset-d2/explain")).json()
            assert first["offline"] is True and "grounding checks" in first["degraded"]
            tried = len(calls)
            second = (await http.post("/assets/asset-d2/explain")).json()
            assert (second["cached"], second["agent_run_id"]) == (True, first["agent_run_id"])
            assert "grounding checks" in second["degraded"] and len(calls) == tried
            retried = (await http.post("/assets/asset-d2/explain", params={"refresh": "true"})).json()
            assert retried["cached"] is False and len(calls) > tried


async def test_ask_validates_question_and_project(client):
    http, app = client
    await _seed_agents(app)
    assert (await http.post("/projects/proj-1/ask", json={"question": "  "})).status_code == 422
    assert (await http.post("/projects/proj-1/ask", json={"question": "x" * 501})).status_code == 422
    assert (await http.post("/projects/proj-nope/ask", json={"question": "doors?"})).status_code == 404


async def test_ask_offline(client):
    http, app = client
    await _seed_agents(app)
    body = (await http.post("/projects/proj-1/ask", json={"question": "panic hardware?"})).json()
    assert body["offline"] is True and body["found"] is True
    assert "ann-note" in [c["id"] for c in body["cites"]]
    (sentence,) = body["sentences"]  # each sentence with the nodes it rests on, resolved
    assert sentence["text"] == body["answer"] and "ann-note" in [c["id"] for c in sentence["cites"]]
    assert app.state.repo.agent_runs[body["agent_run_id"]]["agent"] == "ask"
