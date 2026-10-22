"""Running an agent so that every run — answered or failed — leaves a trajectory.

`run_agent` runs one agent under its usage limits, captures its messages even when it
fails, and returns the output with its `AgentRun`; a failure raises `AgentFailed`
carrying the partial trajectory, so the caller can store it for audit and answer
another way (the deterministic composers).
"""

from __future__ import annotations

from typing import Any

from pydantic_ai import Agent, capture_run_messages
from pydantic_ai.usage import UsageLimits

from planlint.agents.toolkit import SetTools
from planlint.agents.trajectory import build_run, now
from planlint.models import AgentRun


class AgentFailed(Exception):
    """An agent run that ended without an answer; `run` keeps its trajectory."""

    def __init__(self, run: AgentRun, error: BaseException):
        super().__init__(str(error))
        self.run = run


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
            failed = build_run(
                project_id=deps.project_id, agent=name, subject=subject, model_name=model_label(model),
                recorder=deps.recorder, messages=messages, output={"error": str(error)[:300]},
                started_at=started, status="failed",
            )
            raise AgentFailed(failed, error) from error
    usage = result.usage() if callable(result.usage) else result.usage
    run = build_run(
        project_id=deps.project_id, agent=name, subject=subject, model_name=model_label(model),
        recorder=deps.recorder, messages=result.all_messages(),
        output=result.output.model_dump(mode="json"), usage=usage, started_at=started,
    )
    return result.output, run
