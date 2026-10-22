"""Running an agent so that every run — answered or failed — leaves a trajectory.

`run_agent` runs one agent under its usage limits, captures its messages even when it
fails, and returns the output with its `AgentRun`; a failure raises `AgentFailed`
carrying the partial trajectory, so the caller can store it for audit and answer
another way (the deterministic composers). A failure is stated in clean words
(`failure_reason`): a provider's own error text can echo a masked API key, an org
or a request id, so it goes to the server log, never into the stored run or a notice.
"""

from __future__ import annotations

import logging
from typing import Any

from pydantic_ai import Agent, UnexpectedModelBehavior, UsageLimitExceeded, capture_run_messages
from pydantic_ai.usage import UsageLimits

from planlint.agents.toolkit import SetTools
from planlint.agents.trajectory import build_run, now
from planlint.models import AgentRun


logger = logging.getLogger(__name__)


class AgentFailed(Exception):
    """An agent run that ended without an answer; `run` keeps its trajectory and
    the message is the clean reason."""

    def __init__(self, run: AgentRun, reason: str):
        super().__init__(reason)
        self.run = run


def failure_reason(error: BaseException) -> str:
    """Why an agent run failed, in words safe to store and show."""
    if isinstance(error, UsageLimitExceeded):
        return "it ran past its usage limit"
    if isinstance(error, UnexpectedModelBehavior):
        return "its output kept failing the grounding checks"
    text = str(error)
    if any(code in text for code in ("401", "403", "UNAUTHENTICATED", "PERMISSION_DENIED")):
        return "the API key was rejected"
    if "429" in text or "RESOURCE_EXHAUSTED" in text:
        return "the model provider is rate-limiting requests"
    if "404" in text or "NOT_FOUND" in text:
        return "the configured model was not found"
    return f"the model call failed ({type(error).__name__})"


def model_label(model) -> str:
    if isinstance(model, str):
        return model
    return getattr(model, "model_name", None) or type(model).__name__


async def run_agent(
    agent: Agent,
    prompt: str,
    deps: SetTools | Any,  # anything carrying `project_id` and a `recorder`
    *,
    name: str,
    subject: str,
    model: Any,
    limits: UsageLimits,
) -> tuple[Any, AgentRun]:
    started = now()
    with capture_run_messages() as messages:
        try:
            result = await agent.run(prompt, deps=deps, usage_limits=limits)
        except Exception as error:
            logger.warning("%s agent run on %r failed: %s", name, subject[:80], error)
            reason = failure_reason(error)
            failed = build_run(
                project_id=deps.project_id, agent=name, subject=subject, model_name=model_label(model),
                recorder=deps.recorder, messages=messages, output={"error": reason},
                started_at=started, status="failed",
            )
            raise AgentFailed(failed, reason) from error
    usage = result.usage() if callable(result.usage) else result.usage
    run = build_run(
        project_id=deps.project_id, agent=name, subject=subject, model_name=model_label(model),
        recorder=deps.recorder, messages=result.all_messages(),
        output=result.output.model_dump(mode="json"), usage=usage, started_at=started,
    )
    return result.output, run
