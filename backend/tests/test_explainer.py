"""The explainer: an agent that reads an asset through the toolkit and explains its
verdicts — and is bounced until every sentence cites what it opened, claims no verdict
the checker didn't reach, and states no number it didn't read. The offline composer
writes the same shape from the same tools, with no model."""

from __future__ import annotations

import pytest
from pydantic_ai import models
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from planlint.agents.explainer import AgentFailed, explain_asset, explain_offline, explanation_problems
from planlint.agents.toolkit import SetTools
from planlint.models import (
    AssetType,
    CheckResult,
    Explanation,
    Parameter,
    PhysicalAsset,
    VerdictType,
)
from tests.agent_fixtures import PROJECT, seed_linked_project
from tests.conftest import FakeRepository

models.ALLOW_MODEL_REQUESTS = False

GOOD = {
    "summary": "D2 was held for review: its schedule says 36 in but its dimension line says 30 in.",
    "points": [
        {"text": "The checker used the schedule's 36 in.", "cites": ["asset-d2", "def-d2"]},
        {"text": "The dimension line beside the door reads 2'-6\".", "cites": ["ann-dim"]},
    ],
    "checks": [{"text": "Confirm which width the drawing intends.", "cites": ["ann-dim", "def-d2"]}],
}


def open_then(outputs):
    """A model that opens asset-d2, then returns `outputs` one per request."""
    calls = []

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls.append(1)
        if len(calls) == 1:
            return ModelResponse(parts=[ToolCallPart("open_asset", {"asset_id": "asset-d2"})])
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, outputs[min(len(calls) - 2, len(outputs) - 1)])])

    return FunctionModel(model_fn)


async def _repo() -> FakeRepository:
    repo = FakeRepository()
    await seed_linked_project(repo)
    return repo


async def test_explains_from_opened_nodes():
    repo = await _repo()
    explanation, run = await explain_asset("asset-d2", repo=repo, project_id=PROJECT, embedder=None,
                                           model=open_then([GOOD]))
    assert explanation.summary.startswith("D2 was held for review")
    assert [step.kind for step in run.steps] == ["tool", "answer"]
    assert (run.agent, run.subject, run.status) == ("explainer", "asset-d2", "ok")


async def test_unopened_citation_is_bounced():
    repo = await _repo()
    guessed = {**GOOD, "points": [{"text": "The schedule row says so.", "cites": ["def-zzz"]}]}
    explanation, run = await explain_asset("asset-d2", repo=repo, project_id=PROJECT, embedder=None,
                                           model=open_then([guessed, GOOD]))
    assert explanation.points[0].cites == ["asset-d2", "def-d2"]
    retry = next(step for step in run.steps if step.kind == "retry")
    assert "def-zzz" in retry.summary


async def test_must_open_the_asset_first():
    repo = await _repo()
    calls = []

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls.append(1)
        if len(calls) == 2:
            return ModelResponse(parts=[ToolCallPart("open_asset", {"asset_id": "asset-d2"})])
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, GOOD)])

    _explanation, run = await explain_asset("asset-d2", repo=repo, project_id=PROJECT, embedder=None,
                                            model=FunctionModel(model_fn))
    assert [step.kind for step in run.steps] == ["retry", "tool", "answer"]
    assert "open_asset" in run.steps[0].summary


async def test_contradicting_verdict_is_bounced():
    repo = await _repo()
    door = PhysicalAsset(id="asset-d5", type=AssetType.DOOR, label="D5", bbox=(300, 100, 330, 106),
                         measurements={Parameter.CLEAR_WIDTH: 30.0})
    await repo.upsert_assets("sheet-1", [door])
    await repo.write_verdict("asset-d5", "reg-1", "run-1", CheckResult(
        verdict=VerdictType.VIOLATES, measured=30.0, required=">= 32 in",
        reason="clear_width is 30 inches, code requires 32 inches minimum"))
    calls = []

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls.append(1)
        if len(calls) == 1:
            return ModelResponse(parts=[ToolCallPart("open_asset", {"asset_id": "asset-d5"})])
        verb = "complies with" if len(calls) == 2 else "violates"
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {
            "summary": f"D5 {verb} 404.2.3 at 30 in.",
            "points": [{"text": "It measures 30 in against 32 in.", "cites": ["asset-d5"]}],
        })])

    explanation, run = await explain_asset("asset-d5", repo=repo, project_id=PROJECT, embedder=None,
                                           model=FunctionModel(model_fn))
    assert explanation.summary == "D5 violates 404.2.3 at 30 in."
    assert any(step.kind == "retry" and "checker" in step.summary for step in run.steps)


async def test_invented_number_is_bounced():
    repo = await _repo()
    invented = {**GOOD, "summary": "D2 is really 34 in wide."}
    explanation, run = await explain_asset("asset-d2", repo=repo, project_id=PROJECT, embedder=None,
                                           model=open_then([invented, GOOD]))
    assert "34 in" not in explanation.summary
    assert any(step.kind == "retry" and "34 in" in step.summary for step in run.steps)


async def test_a_failed_run_is_kept_for_audit():
    repo = await _repo()

    def broken(messages, info):
        raise RuntimeError("provider unavailable")

    with pytest.raises(AgentFailed) as failure:
        await explain_asset("asset-d2", repo=repo, project_id=PROJECT, embedder=None,
                            model=FunctionModel(broken))
    assert failure.value.run.status == "failed"
    assert failure.value.run.output["error"] == "the model call failed (RuntimeError)"


async def test_offline_composer_explains_a_disagreement():
    repo = await _repo()
    explanation, run = await explain_offline("asset-d2", repo=repo, project_id=PROJECT)
    assert "held for review" in explanation.summary
    check = explanation.checks[0]
    assert "36 in" in check.text and "30 in" in check.text
    assert {"def-d2", "ann-dim"} <= set(check.cites)
    assert (run.status, run.model) == ("offline", "offline")

    # The composer holds itself to the agents' own rules.
    tools = SetTools(repo=repo, project_id=PROJECT)
    await tools.open_asset("asset-d2")
    allowed = tools.recorder.verdicts["asset-d2"]
    assert explanation_problems(explanation, tools.recorder, "asset-d2", allowed) == []
    assert isinstance(explanation, Explanation)


async def test_an_explanation_cites_the_drawing_view_it_opened():
    with_view = {**GOOD, "checks": [
        {"text": "Check the jamb detail, which leaves a 5/8\" gap at the hinge side.", "cites": ["detail-jamb", "ann-gap"]},
    ]}
    calls = []

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls.append(1)
        if len(calls) == 1:
            return ModelResponse(parts=[ToolCallPart("open_asset", {"asset_id": "asset-d2"})])
        if len(calls) == 2:
            return ModelResponse(parts=[ToolCallPart("open_view", {"detail_id": "detail-jamb"})])
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, with_view)])

    repo = await _repo()
    explanation, run = await explain_asset("asset-d2", repo=repo, project_id=PROJECT, embedder=None,
                                           model=FunctionModel(model_fn))
    assert explanation.checks[0].cites == ["detail-jamb", "ann-gap"]
    assert [(step.kind, step.tool) for step in run.steps][:2] == [("tool", "open_asset"), ("tool", "open_view")]
