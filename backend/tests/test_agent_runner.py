"""A failed agent run keeps its trajectory, but its stated reason is a clean one: raw
provider errors (which can echo a masked API key, org or request ids) stay in the
server log, never in the stored run or the reviewer's notice."""

from __future__ import annotations

import pytest
from pydantic import BaseModel
from pydantic_ai import Agent, models
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.usage import UsageLimits

from planlint.agents.runner import AgentFailed, failure_reason, run_agent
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
