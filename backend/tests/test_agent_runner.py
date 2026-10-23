"""A failed agent run keeps its trajectory, but its stated reason is a clean one: raw
provider errors (which can echo a masked API key, org or request ids) stay in the
server log, never in the stored run or the reviewer's notice. A provider that fails
pauses its model — tried again once per cool-down, not on every request — while
output that kept failing its checks says nothing about the provider."""

from __future__ import annotations

import pytest
from pydantic import BaseModel
from pydantic_ai import Agent, models
from pydantic_ai.exceptions import ModelAPIError, ModelHTTPError
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.usage import UsageLimits

from planlint.agents.runner import (
    AgentFailed,
    AgentPaused,
    ModelBreaker,
    failure_kind,
    failure_reason,
    run_agent,
)
from planlint.agents.toolkit import SetTools
from tests.conftest import FakeRepository

models.ALLOW_MODEL_REQUESTS = False


class Note(BaseModel):
    text: str


@pytest.mark.parametrize(
    "error, reason",
    [
        (RuntimeError("401 Incorrect API key provided: sk-abc1****xyz9"), "the API key was rejected"),
        (RuntimeError("Error code: 429 - RESOURCE_EXHAUSTED"), "the model provider is rate-limiting requests"),
        (RuntimeError("404 NOT_FOUND model gpt-nope"), "the configured model was not found"),
        (RuntimeError("socket closed"), "the model call failed (RuntimeError)"),
    ],
)
def test_failure_reasons_never_echo_provider_text(error, reason):
    assert failure_reason(error) == reason


@pytest.mark.parametrize(
    "error, reason",
    [
        (ModelHTTPError(401, "m", {"error": "sk-abc1****xyz9"}), "the API key was rejected"),
        (ModelHTTPError(403, "m"), "the API key was rejected"),
        (ModelHTTPError(404, "m"), "the configured model was not found"),
        (ModelHTTPError(429, "m"), "the model provider is rate-limiting requests"),
        (ModelHTTPError(503, "m"), "the model provider is unavailable"),
        (ModelAPIError("m", "Connection error."), "the model provider could not be reached"),
    ],
)
def test_provider_errors_read_by_their_status(error, reason):
    assert failure_reason(error) == reason


@pytest.mark.parametrize(
    "error, reason, kind",
    [
        # a request the provider refused as malformed (too long, bad arguments) is this
        # run's problem: retrying it won't help, and the provider is fine
        (ModelHTTPError(400, "m", {"message": "max tokens 4096 exceeded"}), "the model call failed (HTTP 400)", "run"),
        # the status decides, whatever words the body happens to carry
        (ModelHTTPError(503, "m", {"error": {"status": "NOT_FOUND"}}), "the model provider is unavailable", "provider"),
    ],
)
def test_an_http_failure_is_read_by_its_status_first(error, reason, kind):
    assert (failure_reason(error), failure_kind(error)) == (reason, kind)


async def test_a_refused_request_never_pauses_the_model():
    def refused(messages, info):
        raise ModelHTTPError(400, "m", {"message": "context length exceeded"})

    breaker = ModelBreaker(clock=Clock())
    with pytest.raises(AgentFailed) as failure:
        await _runner(refused, breaker)()
    assert failure.value.kind == "run" and breaker.paused("m") is None


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _runner(model_fn, breaker):
    agent = Agent(FunctionModel(model_fn), output_type=Note)
    deps = SetTools(repo=FakeRepository(), project_id="proj-1")
    return lambda: run_agent(agent, "hi", deps, name="ask", subject="hi", model="m",
                             limits=UsageLimits(request_limit=4), breaker=breaker)


async def test_a_provider_failure_pauses_the_model_and_the_pause_lengthens():
    clock, calls = Clock(), []

    def down(messages, info):
        calls.append(1)
        raise ModelHTTPError(503, "m")

    run = _runner(down, ModelBreaker(clock=clock))
    with pytest.raises(AgentFailed) as first:
        await run()
    assert first.value.kind == "provider" and not isinstance(first.value, AgentPaused)
    with pytest.raises(AgentPaused) as paused:  # not tried: nothing sent, nothing to keep
        await run()
    assert (len(calls), paused.value.run, paused.value.retry_in) == (1, None, 30.0)
    assert str(paused.value) == "the model provider is unavailable"

    clock.now += 31  # one probe after the cool-down…
    with pytest.raises(AgentFailed):
        await run()
    with pytest.raises(AgentPaused) as longer:  # …and a longer pause when it fails again
        await run()
    assert (len(calls), longer.value.retry_in) == (2, 60.0)


async def test_a_run_that_completes_lifts_the_pause():
    clock, calls = Clock(), []

    def recovers(messages, info):
        calls.append(1)
        if len(calls) == 1:
            raise ModelHTTPError(429, "m")
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"text": "ok"})])

    breaker = ModelBreaker(clock=clock)
    run = _runner(recovers, breaker)
    with pytest.raises(AgentFailed):
        await run()
    clock.now += 31
    note, _run = await run()
    assert note.text == "ok" and breaker.paused("m") is None
    await run()  # straight through, no pause left
    assert len(calls) == 3


async def test_output_that_keeps_failing_its_checks_never_pauses_the_model():
    calls = []

    def rambling(messages, info):
        calls.append(1)
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"wrong": 1})])

    breaker = ModelBreaker(clock=Clock())
    run = _runner(rambling, breaker)
    with pytest.raises(AgentFailed) as failure:
        await run()
    assert failure.value.kind == "run" and breaker.paused("m") is None
    before = len(calls)
    with pytest.raises(AgentFailed) as again:
        await run()
    assert not isinstance(again.value, AgentPaused) and len(calls) > before


async def test_a_failed_run_states_the_clean_reason():
    def broken(messages, info):
        raise RuntimeError("401 Incorrect API key provided: sk-abc1****xyz9")

    deps = SetTools(repo=FakeRepository(), project_id="proj-1")
    with pytest.raises(AgentFailed) as failure:
        await run_agent(Agent(FunctionModel(broken), output_type=Note), "hi", deps,
                        name="ask", subject="hi", model="m", limits=UsageLimits(request_limit=2))
    assert str(failure.value) == "the API key was rejected"
    assert failure.value.run.output == {"error": "the API key was rejected"}
    assert "sk-" not in failure.value.run.model_dump_json()
