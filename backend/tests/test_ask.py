"""Ask the set: an agent answers a question about the drawing set from what it looks
up, cites what it opened, and may speak to compliance only through verdicts the
checker reached on elements it opened. "The drawings don't say" is an honest answer."""

from __future__ import annotations

from pydantic_ai import models
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from planlint.agents.ask import ask_offline, ask_set
from tests.agent_fixtures import PROJECT, seed_linked_project
from tests.conftest import FakeEmbedder, FakeRepository

models.ALLOW_MODEL_REQUESTS = False


def scripted(*responses):
    """A model that plays `responses` in order: ("tool", name, args) or ("answer", args)."""
    calls = []

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        step = responses[min(len(calls), len(responses) - 1)]
        calls.append(step)
        if step[0] == "tool":
            return ModelResponse(parts=[ToolCallPart(step[1], step[2])])
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, step[1])])

    return FunctionModel(model_fn)


async def _repo() -> FakeRepository:
    repo = FakeRepository()
    await seed_linked_project(repo)
    return repo


async def test_answers_with_citations():
    repo = await _repo()
    model = scripted(
        ("tool", "search_set", {"query": "panic hardware"}),
        ("tool", "open_text", {"annotation_id": "ann-note"}),
        ("answer", {"answer": "The exit door D2 needs panic hardware, per the note beside it.",
                    "cites": ["ann-note", "asset-d2"]}),
    )
    answer, run = await ask_set("Which door needs panic hardware?", repo=repo, project_id=PROJECT,
                                embedder=FakeEmbedder(), model=model)
    assert answer.found and answer.cites == ["ann-note", "asset-d2"]
    assert [step.kind for step in run.steps] == ["tool", "tool", "answer"]
    assert (run.agent, run.subject) == ("ask", "Which door needs panic hardware?")


async def test_compliance_claim_needs_an_opened_verdict():
    repo = await _repo()
    model = scripted(
        ("tool", "search_set", {"query": "D2"}),
        ("answer", {"answer": "D2 violates 404.2.3.", "cites": ["asset-d2"]}),
        ("tool", "open_asset", {"asset_id": "asset-d2"}),
        ("answer", {"answer": "The checker held D2 for review: its schedule and its dimension line disagree.",
                    "cites": ["asset-d2"]}),
    )
    answer, run = await ask_set("Does D2 comply?", repo=repo, project_id=PROJECT,
                                embedder=FakeEmbedder(), model=model)
    assert answer.answer.startswith("The checker held D2 for review")
    assert any(step.kind == "retry" and "open_asset" in step.summary for step in run.steps)


async def test_not_found_is_an_honest_answer():
    repo = await _repo()
    model = scripted(
        ("tool", "search_set", {"query": "elevator"}),
        ("answer", {"answer": "The drawings don't show an elevator.", "cites": [], "found": False}),
    )
    answer, _run = await ask_set("Where is the elevator?", repo=repo, project_id=PROJECT,
                                 embedder=FakeEmbedder(), model=model)
    assert answer.found is False and answer.cites == []


async def test_a_found_answer_must_cite():
    repo = await _repo()
    model = scripted(
        ("tool", "search_set", {"query": "panic hardware"}),
        ("answer", {"answer": "Door D2.", "cites": []}),
        ("answer", {"answer": "Door D2, per the note beside it.", "cites": ["ann-note"]}),
    )
    answer, run = await ask_set("Which door needs panic hardware?", repo=repo, project_id=PROJECT,
                                embedder=FakeEmbedder(), model=model)
    assert answer.cites == ["ann-note"]
    assert any(step.kind == "retry" for step in run.steps)


async def test_offline_answer_lists_closest_matches():
    repo = await _repo()
    answer, run = await ask_offline("panic hardware", repo=repo, project_id=PROJECT, embedder=FakeEmbedder())
    assert answer.found and "ann-note" in answer.cites
    assert "closest matches" in answer.answer
    assert (run.status, run.agent) == ("offline", "ask")


def test_offline_search_drops_question_words():
    from planlint.agents.ask import search_terms

    assert search_terms("Which doors need panic hardware?") == "doors need panic hardware"
    assert search_terms("What is D4?") == "D4"
    assert search_terms("?") == "?"
