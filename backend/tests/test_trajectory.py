"""An agent run as a trajectory a reviewer can audit: each tool call with what it
found, each correction a validator forced, then the answer — in the order they
happened — plus the model and what the run cost."""

from __future__ import annotations

from pydantic import BaseModel
from pydantic_ai import Agent, ModelRetry, models
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from planlint.agents.toolkit import SET_TOOLS, Recorder, SetTools
from planlint.agents.trajectory import build_run, offline_run
from tests.agent_fixtures import PROJECT, seed_linked_project
from tests.conftest import FakeRepository

models.ALLOW_MODEL_REQUESTS = False


class Note(BaseModel):
    text: str


async def test_trajectory_orders_tools_retries_and_answer():
    repo = FakeRepository()
    await seed_linked_project(repo)
    calls = []

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls.append(1)
        if len(calls) == 1:
            return ModelResponse(parts=[ToolCallPart("open_asset", {"asset_id": "asset-d2"})])
        text = "too short" if len(calls) == 2 else "D2 was held for review."
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"text": text})])

    agent = Agent(FunctionModel(model_fn), output_type=Note, deps_type=SetTools, tools=SET_TOOLS)

    @agent.output_validator
    async def longer(output: Note) -> Note:
        if output.text == "too short":
            raise ModelRetry("Write a full sentence.")
        return output

    deps = SetTools(repo=repo, project_id=PROJECT)
    result = await agent.run("Explain asset-d2.", deps=deps)
    run = build_run(
        project_id=PROJECT, agent="explainer", subject="asset-d2", model_name="function",
        recorder=deps.recorder, messages=result.all_messages(), output=result.output.model_dump(),
        usage=result.usage() if callable(result.usage) else result.usage, started_at="2026-10-21T00:00:00Z",
    )

    assert [step.kind for step in run.steps] == ["tool", "retry", "answer"]
    assert run.steps[0].tool == "open_asset" and run.steps[0].summary.startswith("door D2")
    assert "asset-d2" in run.steps[0].seen
    assert run.steps[1].summary == "Write a full sentence."
    assert run.steps[2].summary == "D2 was held for review."
    assert run.output == {"text": "D2 was held for review."}
    assert run.requests == 3 and run.status == "ok" and run.finished_at


def test_offline_run_lists_what_the_composer_read():
    recorder = Recorder()
    recorder.record("c1", "open_asset", {"asset_id": "asset-d2"}, "door D2", seen=["asset-d2"])
    run = offline_run(project_id=PROJECT, agent="explainer", subject="asset-d2", recorder=recorder,
                      output={"summary": "D2 was held for review."}, started_at="t0")
    assert (run.model, run.status) == ("offline", "offline")
    assert [step.kind for step in run.steps] == ["tool", "answer"]
