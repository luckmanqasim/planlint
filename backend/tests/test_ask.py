"""Ask the set: an agent answers a question about the drawing set from what it looks
up, sentence by sentence, each citing what it rests on. It may speak to compliance
only through verdicts the checker reached — and each sentence's verdict words must
hold for the very elements that sentence cites or names, never borrowed from another
element it opened. "The drawings don't say" is an honest answer."""

from __future__ import annotations

from pydantic_ai import models
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from planlint.agents.ask import ask_offline, ask_set
from planlint.models import AssetType, CheckResult, Parameter, PhysicalAsset, VerdictType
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


def said(*sentences, found=True):
    """An answer as the model gives it: one (text, cites) pair per sentence."""
    return {"sentences": [{"text": text, "cites": list(cites)} for text, cites in sentences], "found": found}


async def _repo() -> FakeRepository:
    repo = FakeRepository()
    await seed_linked_project(repo)
    return repo


async def _two_checked_doors(repo: FakeRepository) -> None:
    """D5 violates 404.2.3; D6 complies with it."""
    for asset_id, label, width, verdict, reason in (
        ("asset-d5", "D5", 30.0, VerdictType.VIOLATES, "clear_width is 30 inches, code requires 32 inches minimum"),
        ("asset-d6", "D6", 36.0, VerdictType.COMPLIES_WITH, "clear_width is 36 inches; code requires 32 inches minimum"),
    ):
        door = PhysicalAsset(id=asset_id, type=AssetType.DOOR, label=label, bbox=(300, 100, 330, 106),
                             measurements={Parameter.CLEAR_WIDTH: width})
        await repo.upsert_assets("sheet-1", [door])
        await repo.write_verdict(asset_id, "reg-1", "run-1", CheckResult(
            verdict=verdict, measured=width, required=">= 32 in", reason=reason))


OPEN_BOTH = (("tool", "open_asset", {"asset_id": "asset-d5"}), ("tool", "open_asset", {"asset_id": "asset-d6"}))
CORRECT = said(("D5 violates 404.2.3 at 30 in.", ["asset-d5"]), ("D6 complies.", ["asset-d6"]))


async def _ask(repo, question, model):
    return await ask_set(question, repo=repo, project_id=PROJECT, embedder=FakeEmbedder(), model=model)


async def test_answers_with_citations():
    repo = await _repo()
    model = scripted(
        ("tool", "search_set", {"query": "panic hardware"}),
        ("tool", "open_text", {"annotation_id": "ann-note"}),
        ("answer", said(("The exit door D2 needs panic hardware, per the note beside it.",
                         ["ann-note", "asset-d2"]))),
    )
    answer, run = await _ask(repo, "Which door needs panic hardware?", model)
    assert answer.found and answer.cites == ["ann-note", "asset-d2"]
    assert answer.text == "The exit door D2 needs panic hardware, per the note beside it."
    assert [step.kind for step in run.steps] == ["tool", "tool", "answer"]
    assert (run.agent, run.subject) == ("ask", "Which door needs panic hardware?")
    assert run.steps[-1].summary == answer.text


async def test_compliance_claim_needs_an_opened_verdict():
    repo = await _repo()
    model = scripted(
        ("tool", "search_set", {"query": "D2"}),
        ("answer", said(("D2 violates 404.2.3.", ["asset-d2"]))),
        ("tool", "open_asset", {"asset_id": "asset-d2"}),
        ("answer", said(("The checker held D2 for review: its schedule and its dimension line disagree.",
                         ["asset-d2"]))),
    )
    answer, run = await _ask(repo, "Does D2 comply?", model)
    assert answer.text.startswith("The checker held D2 for review")
    assert any(step.kind == "retry" and "open_asset" in step.summary for step in run.steps)


async def test_a_verdict_is_checked_against_the_element_its_sentence_cites():
    # Both doors are open. D6 complies, so "D6 violates" is bounced even though a
    # violation (D5's) is among what the agent saw.
    repo = await _repo()
    await _two_checked_doors(repo)
    model = scripted(*OPEN_BOTH, ("answer", said(("D6 violates 404.2.3.", ["asset-d6"]))), ("answer", CORRECT))
    answer, run = await _ask(repo, "Which doors fail 404.2.3?", model)
    assert [s.text for s in answer.sentences] == ["D5 violates 404.2.3 at 30 in.", "D6 complies."]
    retry = next(step for step in run.steps if step.kind == "retry")
    assert "D6" in retry.summary and "violates" in retry.summary


async def test_a_sentence_is_held_to_the_verdicts_of_the_element_it_names():
    # Citing D5 doesn't lend D5's violation to the D6 the sentence talks about.
    repo = await _repo()
    await _two_checked_doors(repo)
    model = scripted(*OPEN_BOTH, ("answer", said(("D6 violates 404.2.3.", ["asset-d5"]))), ("answer", CORRECT))
    _answer, run = await _ask(repo, "Does D6 comply?", model)
    assert any(step.kind == "retry" and "D6" in step.summary for step in run.steps)


async def test_one_sentence_cannot_carry_two_elements_different_verdicts():
    repo = await _repo()
    await _two_checked_doors(repo)
    model = scripted(
        *OPEN_BOTH,
        ("answer", said(("D5 violates 404.2.3 while D6 complies.", ["asset-d5", "asset-d6"]))),
        ("answer", CORRECT),
    )
    answer, run = await _ask(repo, "Which doors fail 404.2.3?", model)
    assert len(answer.sentences) == 2
    assert any(step.kind == "retry" and "own sentence" in step.summary for step in run.steps)


async def test_a_verdict_must_say_which_element_it_is_about():
    repo = await _repo()
    await _two_checked_doors(repo)
    model = scripted(
        *OPEN_BOTH,
        ("answer", said(("One door violates 404.2.3.", ["reg-1"]))),
        ("answer", said(("D5 violates 404.2.3.", ["asset-d5"]))),
    )
    answer, run = await _ask(repo, "Does any door fail 404.2.3?", model)
    assert answer.text == "D5 violates 404.2.3."
    assert any(step.kind == "retry" and "without citing or naming" in step.summary for step in run.steps)


async def test_not_found_is_an_honest_answer():
    repo = await _repo()
    model = scripted(
        ("tool", "search_set", {"query": "elevator"}),
        ("answer", said(("The drawings don't show an elevator.", []), found=False)),
    )
    answer, _run = await _ask(repo, "Where is the elevator?", model)
    assert answer.found is False and answer.cites == []


async def test_a_found_answer_must_cite():
    repo = await _repo()
    model = scripted(
        ("tool", "search_set", {"query": "panic hardware"}),
        ("answer", said(("Door D2.", []))),
        ("answer", said(("Door D2, per the note beside it.", ["ann-note"]))),
    )
    answer, run = await _ask(repo, "Which door needs panic hardware?", model)
    assert answer.cites == ["ann-note"]
    assert any(step.kind == "retry" for step in run.steps)


async def test_offline_answer_lists_closest_matches():
    repo = await _repo()
    answer, run = await ask_offline("panic hardware", repo=repo, project_id=PROJECT, embedder=FakeEmbedder())
    assert answer.found and "ann-note" in answer.cites
    assert "closest matches" in answer.text
    assert (run.status, run.agent) == ("offline", "ask")


def test_offline_search_drops_question_words():
    from planlint.agents.ask import search_terms

    assert search_terms("Which doors need panic hardware?") == "doors need panic hardware"
    assert search_terms("What is D4?") == "D4"
    assert search_terms("?") == "?"
