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
from planlint.ingest.vlm import VlmEntity, VlmPage, VlmReference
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


def _keynoted_plan(tmp_path: Path) -> Path:
    """One plan sheet whose keynotes sit under an office heading the built-ins don't read."""
    doc = pymupdf.open()
    plan = doc.new_page(width=612, height=792)
    plan.insert_text((200, 60), "FIRST FLOOR PLAN", fontsize=16)
    plan.insert_text((60, 760), 'SCALE: 1/4" = 1\'-0"', fontsize=9)
    plan.insert_text((520, 750), "A1.1", fontsize=14)
    plan.insert_text((420, 100), "SHEET KEYNOTES", fontsize=10)
    plan.insert_text((420, 116), "1  PROVIDE BLOCKING FOR GRAB BARS", fontsize=7)
    plan.insert_text((420, 128), "2  SEALANT AT ALL PENETRATIONS", fontsize=7)
    path = tmp_path / "keynoted.pdf"
    doc.save(str(path))
    doc.close()
    return path


def _titled_view(page, number, title, x, y, right):
    """A view's title bar as drawing sets print it: number in a bubble, title, rule, scale."""
    page.draw_circle((x + 4, y - 4), 10)
    page.insert_text((x, y), number, fontsize=12.5)
    page.insert_text((x + 22, y - 9), title, fontsize=12.5)
    page.draw_line((x - 6, y - 6), (right, y - 6))
    page.insert_text((x + 22, y + 6), 'SCALE: 1-1/2" =1\'-0"', fontsize=9)


def _set_with_titled_details(tmp_path: Path) -> Path:
    """A plan (A1.1) pointing at two titled views on a detail sheet (A5.1)."""
    doc = pymupdf.open()
    plan = doc.new_page(width=612, height=792)
    plan.insert_text((200, 60), "FIRST FLOOR PLAN", fontsize=16)
    plan.insert_text((520, 750), "A1.1", fontsize=14)
    plan.insert_text((100, 300), "STAIR: SEE 2/A5.1", fontsize=8)
    plan.insert_text((300, 300), "1", fontsize=8)  # a stacked bubble: 1 over A5.1
    plan.insert_text((296, 310), "A5.1", fontsize=8)
    details = doc.new_page(width=612, height=792)
    details.insert_text((520, 750), "A5.1", fontsize=14)
    for x0, y0, x1, y1 in ((20, 18, 590, 18), (20, 700, 590, 700), (20, 18, 20, 700), (590, 18, 590, 700)):
        details.draw_line((x0, y0), (x1, y1))  # the drawing frame
    details.insert_text((60, 200), "TYPICAL EXTERIOR WALL NOTE", fontsize=8)
    _titled_view(details, "1", "TYPICAL EXTERIOR WALL", 40, 330, 280)
    details.insert_text((340, 200), "2X12 STRINGER", fontsize=8)
    details.insert_text((340, 240), "SEE 1/A5.1", fontsize=8)  # a view pointing at its neighbour
    _titled_view(details, "2", "STAIR SECTION DETAIL", 320, 330, 580)
    path = tmp_path / "titled.pdf"
    doc.save(str(path))
    doc.close()
    return path


async def test_spatial_learns_conventions_in_real_mode(tmp_path, fake_repo, monkeypatch):
    import json

    monkeypatch.setattr(spatial.settings, "planlint_offline_sample", False)
    monkeypatch.setattr(spatial.settings, "planlint_ai_linking", False)
    monkeypatch.setattr(spatial.settings, "planlint_agents", True)
    path = _keynoted_plan(tmp_path)

    async def no_entities(png, model):
        return VlmPage(entities=[])

    def learner(messages, info):
        assert "Short text printed on the plans" in str(messages[0].parts[-1].content)
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"note_headings": ["SHEET KEYNOTES"]})])

    monkeypatch.setattr(spatial, "detect_page", no_entities)
    await spatial.ingest_floorplan(path, _document(fake_repo, path), fake_repo, model="vision",
                                   link_model=FunctionModel(learner))

    stored = json.loads(fake_repo.documents["doc-1"]["conventions"])
    assert stored["note_headings"] == ["SHEET KEYNOTES"]
    run = fake_repo.agent_runs[fake_repo.documents["doc-1"]["conventions_run"]]
    assert (run["agent"], run["subject"]) == ("conventions", "doc-1")
    keynotes = sorted(d["key"] for d in fake_repo.definitions.values() if d["kind"] == "keynote")
    assert keynotes == ["1", "2"]
    heading = next(a for a in fake_repo.annotations.values() if a["text"] == "SHEET KEYNOTES")
    assert heading["role"] == "note"


_EARLIER = {"opening_tag": None, "room_number": None, "note_headings": ["SHEET KEYNOTES"]}


async def test_a_reingest_that_learns_nothing_drops_the_earlier_conventions(tmp_path, fake_repo, monkeypatch):
    monkeypatch.setattr(spatial.settings, "planlint_offline_sample", False)
    monkeypatch.setattr(spatial.settings, "planlint_ai_linking", False)
    monkeypatch.setattr(spatial.settings, "planlint_agents", True)
    path = _keynoted_plan(tmp_path)
    document = _document(fake_repo, path)
    await fake_repo.set_document_conventions("doc-1", _EARLIER, "agentrun-earlier")

    async def no_entities(png, model):
        return VlmPage(entities=[])

    def learns_nothing(messages, info):
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {})])

    monkeypatch.setattr(spatial, "detect_page", no_entities)
    await spatial.ingest_floorplan(path, document, fake_repo, model="vision",
                                   link_model=FunctionModel(learns_nothing))
    stored = fake_repo.documents["doc-1"]
    assert "conventions" not in stored  # the drawing was read with the built-in patterns only
    run = fake_repo.agent_runs[stored["conventions_run"]]  # …and this run is why
    assert (run["agent"], run["status"]) == ("conventions", "ok")


async def test_a_reingest_with_agents_off_drops_the_earlier_conventions(tmp_path, fake_repo, monkeypatch):
    monkeypatch.setattr(spatial.settings, "planlint_offline_sample", False)
    monkeypatch.setattr(spatial.settings, "planlint_ai_linking", False)
    monkeypatch.setattr(spatial.settings, "planlint_agents", False)
    path = _keynoted_plan(tmp_path)
    document = _document(fake_repo, path)
    await fake_repo.set_document_conventions("doc-1", _EARLIER, "agentrun-earlier")

    async def no_entities(png, model):
        return VlmPage(entities=[])

    monkeypatch.setattr(spatial, "detect_page", no_entities)
    await spatial.ingest_floorplan(path, document, fake_repo, model="vision", link_model="unused")
    assert not {"conventions", "conventions_run"} & set(fake_repo.documents["doc-1"])


async def test_a_paused_model_skips_convention_learning(tmp_path, fake_repo, monkeypatch):
    from planlint.agents.runner import BREAKER, model_label

    monkeypatch.setattr(spatial.settings, "planlint_offline_sample", False)
    monkeypatch.setattr(spatial.settings, "planlint_ai_linking", False)
    monkeypatch.setattr(spatial.settings, "planlint_agents", True)
    path = _keynoted_plan(tmp_path)

    async def no_entities(png, model):
        return VlmPage(entities=[])

    def never(messages, info):
        raise AssertionError("a paused model is not called")

    learner = FunctionModel(never)
    BREAKER.failed(model_label(learner), "the API key was rejected")
    monkeypatch.setattr(spatial, "detect_page", no_entities)
    await spatial.ingest_floorplan(path, _document(fake_repo, path), fake_repo, model="vision",
                                   link_model=learner)
    assert fake_repo.documents["doc-1"]["ingested"] is True
    assert not {"conventions", "conventions_run"} & set(fake_repo.documents["doc-1"])
    assert not fake_repo.agent_runs


async def test_offline_ingest_never_learns_conventions(tmp_path, fake_repo, monkeypatch):
    monkeypatch.setattr(spatial.settings, "planlint_offline_sample", True)
    path = _keynoted_plan(tmp_path)

    def never(messages, info):
        raise AssertionError("offline mode makes no model call")

    await spatial.ingest_floorplan(path, _document(fake_repo, path), fake_repo, model=None,
                                   link_model=FunctionModel(never))
    assert "conventions" not in fake_repo.documents["doc-1"]
    assert not any(r["agent"] == "conventions" for r in fake_repo.agent_runs.values())


async def test_every_titled_view_is_a_node_and_references_land_on_it(tmp_path, fake_repo, monkeypatch):
    monkeypatch.setattr(spatial.settings, "planlint_offline_sample", True)
    path = _set_with_titled_details(tmp_path)
    await spatial.ingest_floorplan(path, _document(fake_repo, path), fake_repo, model=None)

    views = {f"{d['number']}/{d['sheet_number']}": d for d in fake_repo.details}
    assert {key: (d["title"], d["kind"]) for key, d in views.items()} == {
        "1/A5.1": ("TYPICAL EXTERIOR WALL", "detail"), "2/A5.1": ("STAIR SECTION DETAIL", "section"),
    }
    plan_text = _text(fake_repo, _sheet(fake_repo, "A1.1"))
    detail_text = _text(fake_repo, _sheet(fake_repo, "A5.1"))
    one, two = views["1/A5.1"]["id"], views["2/A5.1"]["id"]
    assert {
        (plan_text["STAIR: SEE 2/A5.1"]["id"], two, "REFERS_TO"),
        (plan_text["1/A5.1"]["id"], one, "REFERS_TO"),
        (detail_text["2X12 STRINGER"]["id"], two, "WITHIN"),
        (detail_text["TYPICAL EXTERIOR WALL NOTE"]["id"], one, "WITHIN"),
        (detail_text["SEE 1/A5.1"]["id"], one, "REFERS_TO"),  # same sheet, still the view
    } <= set(fake_repo.links)


def _plan_cut_by_a_section(tmp_path: Path) -> Path:
    """A plan (A1.2) that section 1/A3.1 cuts through — its bubble at both ends of the
    cut — and the section's own sheet."""
    doc = pymupdf.open()
    plan = doc.new_page(width=1224, height=792)
    plan.insert_text((500, 40), "1ST FLOOR PLAN", fontsize=16)
    plan.insert_text((1100, 760), "A1.2", fontsize=14)
    plan.insert_text((396, 70), "1/A3.1", fontsize=8)
    plan.insert_text((396, 712), "1/A3.1", fontsize=8)
    for x0, y0, x1, y1 in ((312, 206, 521, 206), (312, 481, 521, 481), (312, 206, 312, 481), (521, 206, 521, 481)):
        plan.draw_line((x0, y0), (x1, y1), width=4)  # the living room's walls
    for y in range(640, 691, 10):
        plan.draw_line((330, y), (390, y))  # the porch steps' treads
    section = doc.new_page(width=1224, height=792)
    section.insert_text((1100, 760), "A3.1", fontsize=14)
    for x0, y0, x1, y1 in ((20, 18, 1200, 18), (20, 740, 1200, 740), (20, 18, 20, 740), (1200, 18, 1200, 740)):
        section.draw_line((x0, y0), (x1, y1))
    _titled_view(section, "1", "BUILDING SECTION", 60, 700, 600)
    path = tmp_path / "cut.pdf"
    doc.save(str(path))
    doc.close()
    return path


async def test_a_section_applies_to_every_element_its_cut_crosses(tmp_path, fake_repo, monkeypatch):
    monkeypatch.setattr(spatial.settings, "planlint_offline_sample", True)
    entities = [VlmEntity(entity_type=AssetType.ROOM, name="LIVING ROOM", box=(312, 206, 521, 481)),
                VlmEntity(entity_type=AssetType.WINDOW, name="2", box=(404, 199, 442, 202)),
                VlmEntity(entity_type=AssetType.ROOM, name="KITCHEN", box=(721, 206, 876, 339))]
    monkeypatch.setattr(spatial, "detect_from_labels",
                        lambda labels, primitives=(): VlmPage(entities=entities) if any(
                            lb.text == "1ST FLOOR PLAN" for lb in labels) else VlmPage())
    path = _plan_cut_by_a_section(tmp_path)
    await spatial.ingest_floorplan(path, _document(fake_repo, path), fake_repo, model=None)

    by_label = {a["label"]: a["id"] for a in fake_repo.assets.values()}
    hops = {(lk["asset_id"], lk["number"], lk["sheet_number"], lk["depth"], lk["method"], lk["rationale"])
            for lk in fake_repo.detail_links}
    assert hops == {
        (by_label["LIVING ROOM"], "1", "A3.1", 0, "geometry", "section 1/A3.1 cuts through it"),
        (by_label["2"], "1", "A3.1", 0, "geometry", "section 1/A3.1 cuts through it"),
    }
    bubbles = [a["id"] for a in fake_repo.annotations.values() if a["text"] == "1/A3.1"]
    assert len(bubbles) == 2  # both ends of the cut apply it
    assert {(b, by_label["LIVING ROOM"], "APPLIES_TO") for b in bubbles} <= set(fake_repo.links)
    assert all(lk["via"] in bubbles for lk in fake_repo.detail_links)


async def test_a_section_marker_is_no_callout_for_the_element_beside_it(tmp_path, fake_repo, monkeypatch):
    # The vision model reads both bubbles as references; the one by the porch steps is the
    # cut's end, not a callout about the steps — so the steps never harvest the section.
    monkeypatch.setattr(spatial.settings, "planlint_offline_sample", True)
    entities = [VlmEntity(entity_type=AssetType.ROOM, name="LIVING ROOM", box=(312, 206, 521, 481)),
                VlmEntity(entity_type=AssetType.STAIR, name="", box=(330, 640, 390, 690))]
    references = [VlmReference(kind="section", detail_num="1", target_sheet="A3.1", box=(396, 62, 425, 72)),
                  VlmReference(kind="section", detail_num="1", target_sheet="A3.1", box=(396, 704, 425, 714))]
    monkeypatch.setattr(spatial, "detect_from_labels",
                        lambda labels, primitives=(): VlmPage(entities=entities, references=references) if any(
                            lb.text == "1ST FLOOR PLAN" for lb in labels) else VlmPage())
    path = _plan_cut_by_a_section(tmp_path)
    await spatial.ingest_floorplan(path, _document(fake_repo, path), fake_repo, model=None)

    stair = next(a["id"] for a in fake_repo.assets.values() if a["type"] == "stair")
    assert fake_repo.references == []
    assert not any(lk["asset_id"] == stair for lk in fake_repo.detail_links)
