"""The agents' read-only, project-scoped tools: what each returns, what it records
(the nodes the agent has now seen, the text it can ground numbers in, the verdicts it
may speak to) — and that a node from another project reads as absent."""

from __future__ import annotations

from planlint.agents.toolkit import SetTools
from planlint.models import VerdictType as V
from tests.agent_fixtures import PROJECT, seed_linked_project
from tests.conftest import FakeEmbedder, FakeRepository


async def _tools() -> SetTools:
    repo = FakeRepository()
    await seed_linked_project(repo)
    return SetTools(repo=repo, project_id=PROJECT, embedder=FakeEmbedder())


async def test_open_asset_reports_evidence_verdicts_and_links():
    tools = await _tools()
    opened = await tools.open_asset("asset-d2", call_id="c1")

    assert opened["label"] == "D2"
    assert [(e["source"], e["value"], e["chosen"]) for e in opened["evidence"]] == [
        ("schedule", "36 in", True), ("dimension-grid", "30 in", False),
    ]
    assert [(v["verdict"], v["clause"]) for v in opened["verdicts"]] == [("NEEDS_REVIEW", "404.2.3")]
    assert opened["disagreements"] == ["clear_width"]
    assert {lk["id"] for lk in opened["links"]} == {"ann-note", "ann-dim", "def-d2"}

    recorder = tools.recorder
    assert {"asset-d2", "ann-note", "ann-dim", "def-d2", "reg-1"} <= recorder.seen
    assert any("30 in" in text for text in recorder.corpus)
    assert recorder.verdicts["asset-d2"] == {V.NEEDS_REVIEW, V.COMPLIES_WITH, V.VIOLATES}
    assert recorder.calls["c1"].tool == "open_asset"


async def test_tools_refuse_nodes_from_another_project():
    tools = await _tools()
    assert await tools.open_asset("asset-x", call_id="c1") == {"error": "not in this project"}
    assert await tools.open_text("nope", call_id="c2") == {"error": "not in this project"}
    assert tools.recorder.seen == set()
    assert tools.recorder.calls["c1"].summary == "not in this project"


async def test_open_text_clause_and_definition():
    tools = await _tools()
    text = await tools.open_text("ann-dim", call_id="c1")
    assert (text["text"], text["role"], text["value"]) == ("2'-6\"", "dimension", "30 in")
    clause = await tools.open_clause("reg-1", call_id="c2")
    assert clause["clause_id"] == "404.2.3" and "815 mm" in clause["text"]
    row = await tools.open_definition("def-d2", call_id="c3")
    assert row["fields"]["SIZE"] == "3'-0\"x7'-0\""
    assert {"ann-dim", "reg-1", "def-d2", "asset-d2"} <= tools.recorder.seen


async def test_search_set_records_hits():
    tools = await _tools()
    found = await tools.search_set("panic hardware", call_id="c1")
    assert "ann-note" in [hit["id"] for hit in found["hits"]]
    assert "ann-note" in tools.recorder.seen
    assert tools.recorder.calls["c1"].tool == "search_set"


def test_verdict_measure_follows_the_required_unit():
    from planlint.agents.toolkit import verdict_measure

    assert verdict_measure(30.0, ">= 32 in") == "30 in"
    assert verdict_measure(5.5, ">= 6.5 m²") == "5.5 m²"
    assert verdict_measure(None, "<= 1:12") is None
