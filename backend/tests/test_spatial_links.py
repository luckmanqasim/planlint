"""Spatial ingestion builds the link graph: every page gets a text layer, each
measured value keeps evidence tied to the printed text that carried it, and the
links reach the graph — while AI links stay context, never evidence."""

from __future__ import annotations

import re
from pathlib import Path

import pymupdf
from pydantic_ai import models
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from planlint.ingest import resolver, spatial
from planlint.ingest.vlm import VlmEntity, VlmPage
from planlint.models import AssetType

models.ALLOW_MODEL_REQUESTS = False


def _drawing_set(tmp_path: Path) -> Path:
    """A plan (A1.1) and a detail sheet (A8.1), drawn at 1/4" = 1'-0" (1.5 pt/in)."""
    doc = pymupdf.open()
    plan = doc.new_page(width=612, height=792)
    plan.insert_text((200, 60), "FIRST FLOOR PLAN", fontsize=16)
    plan.insert_text((60, 760), 'SCALE: 1/4" = 1\'-0"', fontsize=9)
    plan.insert_text((520, 750), "A1.1", fontsize=14)
    plan.draw_line((306, 72), (306, 180))  # an interior wall with a 36" gap…
    plan.draw_line((306, 234), (306, 500))
    plan.draw_line((306, 234), (360, 234))  # …and the door leaf + swing chord
    plan.draw_line((360, 234), (306, 180))
    plan.insert_text((310, 230), 'D1 36"', fontsize=7)
    plan.insert_text((330, 260), "1/A8.1", fontsize=7)  # detail callout beside the door
    plan.insert_text((420, 400), "PANIC HARDWARE REQUIRED AT THIS DOOR", fontsize=7)
    plan.draw_line((418, 398), (340, 300))  # its leader, bending onto the door
    plan.draw_line((340, 300), (308, 210))
    plan.insert_text((200, 300), "TEMPERED GLAZING IN LITE", fontsize=7)  # no leader
    details = doc.new_page(width=612, height=792)
    details.insert_text((240, 60), "DETAILS", fontsize=16)
    details.insert_text((520, 750), "A8.1", fontsize=14)
    details.insert_text((60, 400), "1  DOOR JAMB", fontsize=10)
    path = tmp_path / "set.pdf"
    doc.save(str(path))
    doc.close()
    return path


def _document(fake_repo, path: Path) -> dict:
    row = {"id": "doc-1", "project_id": "proj-1", "kind": "floorplan",
           "filename": path.name, "path": str(path), "ingested": False}
    fake_repo.documents["doc-1"] = row
    return row


def _sheet(fake_repo, number: str) -> str:
    return next(sid for sid, s in fake_repo.sheets.items() if s["sheet_number"] == number)


def _text(fake_repo, sheet_id: str) -> dict[str, dict]:
    return {a["text"]: a for a in fake_repo.annotations.values() if a["sheet_id"] == sheet_id}


async def test_plan_page_produces_annotations_links_and_evidence(tmp_path, fake_repo, monkeypatch):
    monkeypatch.setattr(spatial.settings, "planlint_offline_sample", True)
    path = _drawing_set(tmp_path)
    await spatial.ingest_floorplan(path, _document(fake_repo, path), fake_repo, model=None)

    plan_sheet, detail_sheet = _sheet(fake_repo, "A1.1"), _sheet(fake_repo, "A8.1")
    text = _text(fake_repo, plan_sheet)
    assert (text['D1 36"']["role"], text["1/A8.1"]["role"]) == ("opening_tag", "callout")

    door = next(a for a in fake_repo.assets.values() if a["type"] == "door")
    assert {(e["source"], e["value"], e["chosen"]) for e in door["evidence"]} == {
        ("label", 36.0, True), ("wall-gap", 36.0, False),
    }
    label = next(e for e in door["evidence"] if e["source"] == "label")
    assert label["annotation_id"] == text['D1 36"']["id"]

    tag, note, callout = (text[t]["id"] for t in ('D1 36"', "PANIC HARDWARE REQUIRED AT THIS DOOR", "1/A8.1"))
    assert {
        (tag, door["id"], "ANNOTATES"),
        (tag, door["id"], "MEASURES"),
        (note, door["id"], "ANNOTATES"),  # through its bent leader
        (callout, detail_sheet, "REFERS_TO"),
    } <= set(fake_repo.links)


async def test_every_page_type_gets_a_text_layer(tmp_path, fake_repo, monkeypatch):
    monkeypatch.setattr(spatial.settings, "planlint_offline_sample", True)
    path = _drawing_set(tmp_path)
    await spatial.ingest_floorplan(path, _document(fake_repo, path), fake_repo, model=None)
    detail_text = _text(fake_repo, _sheet(fake_repo, "A8.1"))  # a DETAIL sheet: not linted
    assert detail_text["A8.1"]["role"] == "sheet_number"
    assert detail_text["DETAILS"]["role"] == "title"


async def test_ai_links_never_become_evidence(tmp_path, fake_repo, monkeypatch):
    monkeypatch.setattr(spatial.settings, "planlint_offline_sample", False)
    monkeypatch.setattr(spatial.settings, "planlint_ai_linking", True)
    path = _drawing_set(tmp_path)

    async def fake_detect_page(png, model):
        return VlmPage(entities=[VlmEntity(entity_type=AssetType.DOOR, name="D1", box=(310, 224, 331, 232))])

    async def no_details(png, model):
        return []

    def propose(messages, info):
        # First look around the glazing note, then link it to the door the tool found.
        prompt = str(messages[0].parts[-1].content)
        glazing = re.search(r"^(ann-\w+) \| \w+ \| .* \| TEMPERED GLAZING", prompt, re.M).group(1)
        returns = [p for m in messages for p in m.parts if getattr(p, "part_kind", "") == "tool-return"]
        if not returns:
            return ModelResponse(parts=[ToolCallPart(
                "elements_near", {"annotation_id": glazing, "radius_pt": 200})])
        door = next(e["id"] for e in returns[-1].content["elements"] if e["type"] == "door")
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {
            "links": [{"annotation_id": glazing, "target_id": door, "kind": "ANNOTATES",
                       "rationale": "glazing note beside D1"}],
        })])

    monkeypatch.setattr(spatial, "detect_page", fake_detect_page)
    monkeypatch.setattr(resolver, "detect_details", no_details)
    await spatial.ingest_floorplan(path, _document(fake_repo, path), fake_repo, model="vision",
                                   link_model=FunctionModel(propose))

    ai = [lk for lk in fake_repo.links.values() if lk["method"] == "ai"]
    door = next(a for a in fake_repo.assets.values() if a["type"] == "door")
    assert [(lk["target_id"], lk["rationale"]) for lk in ai] == [(door["id"], "glazing note beside D1")]
    assert {e["source"] for e in door["evidence"]} == {"label", "wall-gap"}
