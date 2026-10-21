"""Golden end-to-end over the bundled multi-sheet drawing set, fully offline
(PLANLINT_OFFLINE_SAMPLE): the link graph an engineer would draw by hand — tags to
schedule rows, rooms to their finish rows, general notes to every door, doors to the
rooms they connect, grid locations, citations to the codebook — and the drawing
conflict at D4 sent to review rather than silently passed."""

from pathlib import Path

import pytest

from planlint.config import settings
from planlint.verify.pipeline import ingest_pending_documents, run_verification

SAMPLES = Path(__file__).resolve().parents[2] / "samples"


@pytest.fixture(autouse=True)
def offline_sample(monkeypatch):
    monkeypatch.setattr(settings, "planlint_offline_sample", True)
    monkeypatch.setattr(settings, "planlint_semantic_parser", "simple")


def _linked(repo, source: str, kind: str) -> set[str]:
    return {t for (s, t, k) in repo.links if s == source and k == kind}


async def test_drawing_set_end_to_end(fake_repo, fake_embedder):
    plan = SAMPLES / "sample_drawing_set.pdf"
    code = SAMPLES / "ada_excerpt.pdf"
    assert plan.exists() and code.exists(), "run the generators in samples/ first"
    for doc_id, kind, path in (("doc-set", "floorplan", plan), ("doc-code", "codebook", code)):
        fake_repo.documents[doc_id] = {"id": doc_id, "project_id": "proj-1", "kind": kind,
                                       "filename": path.name, "path": str(path), "ingested": False}

    await ingest_pending_documents("proj-1", fake_repo, fake_embedder, vision_model=None)

    assets = list(fake_repo.assets.values())
    spaces = {a["label"]: a for a in assets if a["type"] in ("room", "corridor")}
    doors = {a["label"]: a for a in assets if a["type"] == "door"}
    assert {"OFFICE", "CORRIDOR", "CONFERENCE", "TOILET"} <= set(spaces)
    assert {"D1", "D2", "D3", "D4"} <= set(doors)

    roles = {a["role"] for a in fake_repo.annotations.values()}
    assert {"grid_label", "callout", "opening_tag", "room_number", "note", "code_citation"} <= roles

    d3_rows = [fake_repo.definitions[t] for t in _linked(fake_repo, doors["D3"]["id"], "DEFINED_BY")]
    assert [row["fields"]["FIRE RATING"] for row in d3_rows] == ["20 MIN"]
    toilet_rows = _linked(fake_repo, spaces["TOILET"]["id"], "DEFINED_BY")
    assert [fake_repo.definitions[t]["key"] for t in toilet_rows] == ["104"]

    note_1 = next(d for d in fake_repo.definitions.values()
                  if d["kind"] == "general_note" and d["key"] == "1")
    assert _linked(fake_repo, note_1["id"], "APPLIES_TO") >= {doors[m]["id"] for m in ("D1", "D2", "D3", "D4")}

    assert _linked(fake_repo, doors["D2"]["id"], "CONNECTS") == {spaces["OFFICE"]["id"], spaces["CORRIDOR"]["id"]}
    assert doors["D1"]["grid_ref"] == "B-C/2"

    cited = {fake_repo.clauses[t]["clause_id"] for (s, t, k) in fake_repo.links if k == "CITES"}
    assert "404.2.3" in cited

    summary = await run_verification("proj-1", fake_repo, fake_embedder, text_model=None, run_id="run-1")
    assert summary.errors == []
    clause_id = {node: c["clause_id"] for node, c in fake_repo.clauses.items()}
    width = {
        fake_repo.assets[v["asset_id"]]["label"]: v
        for v in fake_repo.verdicts
        if clause_id[v["regulation_id"]] == "404.2.3"
    }
    assert (width["D1"]["verdict"], width["D2"]["verdict"]) == ("COMPLIES_WITH", "COMPLIES_WITH")
    assert width["D4"]["verdict"] == "NEEDS_REVIEW"
    assert "Sources disagree" in width["D4"]["reason"]
