"""HTTP surface. Thin: every route delegates to the repository or pipeline."""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse

from planlint.config import settings
from planlint.ingest.vector_geometry import parse_scale
from planlint.link.evidence import disagreements
from planlint.models import MeasurementEvidence, RunEvent
from planlint.verify.pipeline import run_full

router = APIRouter()

logger = logging.getLogger(__name__)

# project_id becomes a directory name under the data dir; reject anything
# that couldn't have been produced by our own id generator.
_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")


def _validate_project_id(project_id: str) -> None:
    if not _PROJECT_ID_RE.fullmatch(project_id):
        raise HTTPException(404, "unknown project")


def _repo(request: Request):
    return request.app.state.repo


class CreateProject(BaseModel):
    name: str


class ScaleUpdate(BaseModel):
    scale_text: str  # e.g. '1/4" = 1\'-0"' or '1:50'


@router.get("/projects")
async def list_projects(request: Request):
    """List all projects with their document counts."""
    return await _repo(request).list_projects()


@router.post("/projects", status_code=201)
async def create_project(body: CreateProject, request: Request):
    """Create an empty project and return its id."""
    project_id = f"proj-{uuid.uuid4().hex[:10]}"
    await _repo(request).create_project(project_id, body.name)
    return {"id": project_id, "name": body.name}


# variant → (bundled drawing, project name)
_SAMPLES = {
    "door-audit": ("sample_floorplan.pdf", "Sample: ADA door clearance audit"),
    "drawing-set": ("sample_drawing_set.pdf", "Sample: linked drawing set"),
}


@router.post("/projects/sample", status_code=201)
async def create_sample_project(request: Request, variant: str = "door-audit"):
    """Bundled sample + the ADA Standards excerpt: `door-audit` (one vector plan) or
    `drawing-set` (a multi-sheet set that exercises the link graph offline)."""
    if variant not in _SAMPLES:
        raise HTTPException(422, f"variant must be one of: {', '.join(_SAMPLES)}")
    plan_name, project_name = _SAMPLES[variant]
    samples = Path(settings.planlint_samples_dir)
    plan = samples / plan_name
    code = samples / "ada_excerpt.pdf"
    if not plan.exists() or not code.exists():
        raise HTTPException(500, "Sample PDFs missing — run the generators in samples/")
    repo = _repo(request)
    project_id = f"proj-{uuid.uuid4().hex[:10]}"
    await repo.create_project(project_id, project_name)
    for source, kind in ((plan, "floorplan"), (code, "codebook")):
        document_id = f"doc-{uuid.uuid4().hex[:10]}"
        destination = Path(settings.planlint_data_dir) / project_id / source.name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(source, destination)
        await repo.create_document(document_id, project_id, kind, source.name, str(destination))
    return {"id": project_id}


@router.delete("/projects/{project_id}", status_code=204)
async def delete_project(project_id: str, request: Request):
    """Delete a project: cascade the graph, evict its runs, remove its files."""
    _validate_project_id(project_id)
    paths = await _repo(request).delete_project(project_id)
    if paths is None:
        raise HTTPException(404, "unknown project")
    request.app.state.runs.drop_project(project_id)
    for path in paths:
        if path:
            Path(path).unlink(missing_ok=True)
    shutil.rmtree(Path(settings.planlint_data_dir) / project_id, ignore_errors=True)


@router.delete("/documents/{document_id}", status_code=204)
async def delete_document(document_id: str, request: Request):
    """Delete one document (cascading its graph descendants) and its file."""
    info = await _repo(request).delete_document(document_id)
    if info is None:
        raise HTTPException(404, "document not found")
    if info.get("path"):
        Path(info["path"]).unlink(missing_ok=True)


@router.post("/projects/{project_id}/documents", status_code=201)
async def upload_document(project_id: str, kind: str, file: UploadFile, request: Request):
    """Store an uploaded floorplan/codebook PDF and register it in the graph."""
    _validate_project_id(project_id)
    if kind not in ("floorplan", "codebook"):
        raise HTTPException(422, "kind must be floorplan or codebook")
    filename = Path(file.filename or "upload.pdf").name
    if not filename.lower().endswith(".pdf"):
        raise HTTPException(422, "only PDF files are supported")
    if await _repo(request).get_project(project_id) is None:
        raise HTTPException(404, "unknown project")
    document_id = f"doc-{uuid.uuid4().hex[:10]}"
    data_dir = Path(settings.planlint_data_dir).resolve()
    destination = (data_dir / project_id / f"{document_id}-{filename}").resolve()
    if not destination.is_relative_to(data_dir):
        raise HTTPException(400, "invalid path")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("wb") as handle:
        shutil.copyfileobj(file.file, handle)
    try:
        await _repo(request).create_document(
            document_id, project_id, kind, filename, str(destination)
        )
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    return {"id": document_id, "kind": kind, "filename": filename}


@router.post("/projects/{project_id}/verify", status_code=202)
async def start_verification(project_id: str, request: Request):
    """Kick off a verification run in the background; returns its run_id."""
    _validate_project_id(project_id)
    if await _repo(request).get_project(project_id) is None:
        raise HTTPException(404, "unknown project")
    app = request.app
    run_id = f"run-{uuid.uuid4().hex[:10]}"
    manager = app.state.runs
    manager.create(run_id, project_id)

    async def emit(event: RunEvent) -> None:
        await manager.emit(run_id, event)

    async def job() -> None:
        try:
            await run_full(
                project_id,
                app.state.repo,
                app.state.embedder,
                settings.planlint_vision_model,
                settings.planlint_text_model,
                run_id=run_id,
                emit=emit,
            )
        except Exception:  # run_full already emitted the error event
            logger.exception("verification run %s failed", run_id)

    run = manager.get(run_id)
    run.task = asyncio.create_task(job())
    return {"run_id": run_id}


@router.get("/runs/{run_id}/events")
async def run_events(run_id: str, request: Request):
    """Stream a run's progress events as Server-Sent Events (history + live)."""
    manager = request.app.state.runs
    if manager.get(run_id) is None:
        raise HTTPException(404, "unknown run")

    async def stream():
        async for event in manager.subscribe(run_id):
            yield {"event": "progress", "data": event.model_dump_json()}

    return EventSourceResponse(stream())


@router.get("/projects/{project_id}/results")
async def project_results(project_id: str, request: Request, run_id: str | None = None):
    """Return sheets, assets, clauses, and verdict edges for a run (latest by default)."""
    payload = await _repo(request).results_payload(project_id, run_id)
    if not payload:
        raise HTTPException(404, "unknown project")
    return payload


@router.get("/sheets/{sheet_id}/annotations")
async def sheet_annotations(sheet_id: str, request: Request):
    """A sheet's text layer: every annotation, with its links in and out."""
    repo = _repo(request)
    if await repo.get_sheet(sheet_id) is None:
        raise HTTPException(404, "sheet not found")
    return await repo.get_sheet_annotations(sheet_id)


@router.get("/assets/{asset_id}/context")
async def asset_context(asset_id: str, request: Request):
    """Everything connected to one asset: its measurement evidence (with the
    parameters whose strong sources disagree), links, detail chain and citations."""
    context = await _repo(request).asset_context(asset_id)
    if context is None:
        raise HTTPException(404, "asset not found")
    evidence = [
        MeasurementEvidence.model_validate({k: v for k, v in e.items() if k != "node"})
        for e in context["evidence"]
    ]
    context["disagreements"] = [parameter.value for parameter in disagreements(evidence)]
    return context


@router.get("/details/{detail_id}")
async def view_detail(detail_id: str, request: Request):
    """One drawing view: the elements it applies to, the references that name it, the
    views it calls out, and what is printed inside it."""
    context = await _repo(request).detail_context(detail_id)
    if context is None:
        raise HTTPException(404, "view not found")
    return context


@router.get("/annotations/{annotation_id}")
async def annotation_detail(annotation_id: str, request: Request):
    """One piece of drawing text with everything it links to and from."""
    context = await _repo(request).annotation_context(annotation_id)
    if context is None:
        raise HTTPException(404, "annotation not found")
    return context


MAX_SEARCH_QUERY = 500  # characters; the palette's input stops at the same length


@router.get("/projects/{project_id}/search")
async def search_project(project_id: str, request: Request, q: str = "", limit: int = 20):
    """Hybrid keyword + semantic search across a project's drawings and codebooks."""
    _validate_project_id(project_id)
    query = q.strip()
    if not query:
        raise HTTPException(422, "q must not be blank")
    if len(query) > MAX_SEARCH_QUERY:
        raise HTTPException(422, f"q must be at most {MAX_SEARCH_QUERY} characters")
    repo = _repo(request)
    if await repo.get_project(project_id) is None:
        raise HTTPException(404, "unknown project")
    embedder = request.app.state.embedder
    # ONNX inference is sync CPU-bound; keep it off the event loop.
    embedding = await asyncio.to_thread(embedder.embed_one, query) if embedder is not None else None
    return await repo.search(project_id, query, embedding, max(1, min(limit, 50)))


@router.get("/documents/{document_id}/pdf")
async def document_pdf(document_id: str, request: Request):
    """Serve a document's original PDF (for the viewer)."""
    document = await _repo(request).get_document(document_id)
    if document is None or not Path(document["path"]).exists():
        raise HTTPException(404, "document not found")
    return FileResponse(document["path"], media_type="application/pdf")


@router.post("/documents/{document_id}/reingest")
async def reingest_document(document_id: str, request: Request):
    """Re-read a floor plan on the next verification run — for a drawing ingested
    before PlanLint read its text, so its text layer and links get built."""
    repo = _repo(request)
    document = await repo.get_document(document_id)
    if document is None:
        raise HTTPException(404, "document not found")
    if document.get("kind") != "floorplan":
        # A codebook re-read would drop its clauses and their cached constraints.
        raise HTTPException(422, "only floor plans can be re-read")
    await repo.reset_document_ingestion(document_id)
    return {"status": "re-run verification to re-read the drawing"}


@router.patch("/documents/{document_id}/scale")
async def set_document_scale(document_id: str, body: ScaleUpdate, request: Request):
    """Set a manual drawing scale to override failed auto-detection."""
    if parse_scale(body.scale_text) is None:
        raise HTTPException(422, "unparseable scale — use forms like '1/4\" = 1'-0\"' or '1:50'")
    repo = _repo(request)
    if await repo.get_document(document_id) is None:
        raise HTTPException(404, "document not found")
    await repo.set_document_manual_scale(document_id, body.scale_text)
    return {"status": "scale set — re-run verification to re-ingest"}
