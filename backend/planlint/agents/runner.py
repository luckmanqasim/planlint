"""Running an agent so that every run — answered or failed — leaves a trajectory.

`run_agent` runs one agent under its usage limits, captures its messages even when it
fails, and returns the output with its `AgentRun`; a failure raises `AgentFailed`
carrying the partial trajectory, so the caller can store it for audit and answer
another way (the deterministic composers). A failure is stated in clean words
(`failure_reason`): a provider's own error text can echo a masked API key, an org
or a request id, so it goes to the server log, never into the stored run or a notice.

A provider that fails — a rejected key, a missing model, rate limiting, an outage —
pauses its model (`ModelBreaker`): while paused, `run_agent` raises `AgentPaused`
without calling it, so a failing provider is tried once per cool-down, not on every
request. Output that kept failing its checks says nothing about the provider and
never pauses it.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic_ai import Agent, UnexpectedModelBehavior, UsageLimitExceeded, capture_run_messages
from pydantic_ai.exceptions import ModelAPIError
from pydantic_ai.usage import UsageLimits

from planlint.agents.toolkit import SetTools
from planlint.agents.trajectory import build_run, now
from planlint.models import AgentRun


logger = logging.getLogger(__name__)


FailureKind = Literal["provider", "run"]


class AgentFailed(Exception):
    """An agent run that ended without an answer; `run` keeps its trajectory, the
    message is the clean reason, and `kind` says whether the provider failed to serve
    it ("provider" — worth trying again later) or the run itself went wrong ("run":
    output that kept failing its checks, a limit, an unexpected error)."""

    def __init__(self, run: AgentRun | None, reason: str, kind: FailureKind = "provider"):
        super().__init__(reason)
        self.run = run
        self.kind = kind


class AgentPaused(AgentFailed):
    """The model wasn't called — it is paused after a provider failure (the message is
    that failure's reason). There is no run: nothing was sent."""

    def __init__(self, reason: str, retry_in: float):
        super().__init__(None, reason, "provider")
        self.retry_in = retry_in


def failure_reason(error: BaseException) -> str:
    """Why an agent run failed, in words safe to store and show. An HTTP status, when
    the error carries one, decides; the provider's text is read only when it doesn't."""
    if isinstance(error, UsageLimitExceeded):
        return "it ran past its usage limit"
    if isinstance(error, UnexpectedModelBehavior):
        return "its output kept failing the grounding checks"
    status = getattr(error, "status_code", None)
    if isinstance(status, int):
        if status in (401, 403):
            return "the API key was rejected"
        if status == 429:
            return "the model provider is rate-limiting requests"
        if status == 404:
            return "the configured model was not found"
        if status >= 500:
            return "the model provider is unavailable"
        return f"the model call failed (HTTP {status})"  # the request itself was refused
    text = str(error)
    if any(code in text for code in ("401", "403", "UNAUTHENTICATED", "PERMISSION_DENIED")):
        return "the API key was rejected"
    if "429" in text or "RESOURCE_EXHAUSTED" in text:
        return "the model provider is rate-limiting requests"
    if "404" in text or "NOT_FOUND" in text:
        return "the configured model was not found"
    if isinstance(error, ModelAPIError) or isinstance(error, (ConnectionError, TimeoutError)):
        return "the model provider could not be reached"
    return f"the model call failed ({type(error).__name__})"


_PROVIDER_REASONS = frozenset({
    "the API key was rejected",
    "the model provider is rate-limiting requests",
    "the configured model was not found",
    "the model provider is unavailable",
    "the model provider could not be reached",
})


def failure_kind(error: BaseException) -> FailureKind:
    """A failure the provider owns — the reasons above — or one of the run itself,
    which retrying the same request is unlikely to cure."""
    return "provider" if failure_reason(error) in _PROVIDER_REASONS else "run"


@dataclass
class _Pause:
    failures: int
    until: float
    reason: str


class ModelBreaker:
    """Pauses a model after a provider failure: 30 s after one, doubling with each
    consecutive failure up to 15 min. Once the pause is over the next call is let
    through as a probe; a run that completes lifts the pause."""

    BASE_S = 30.0
    MAX_S = 900.0

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._pauses: dict[str, _Pause] = {}

    def paused(self, model: str) -> tuple[str, float] | None:
        """The failure a model is paused after and the seconds left, or None."""
        pause = self._pauses.get(model)
        if pause is None:
            return None
        left = pause.until - self._clock()
        return (pause.reason, left) if left > 0 else None

    def failed(self, model: str, reason: str) -> None:
        pause = self._pauses.get(model)
        failures = pause.failures + 1 if pause is not None else 1
        hold = min(self.MAX_S, self.BASE_S * 2 ** (failures - 1))
        self._pauses[model] = _Pause(failures, self._clock() + hold, reason)

    def succeeded(self, model: str) -> None:
        self._pauses.pop(model, None)

    def reset(self) -> None:
        self._pauses.clear()


BREAKER = ModelBreaker()  # process-wide: a provider's health is the same for every request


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
    breaker: ModelBreaker = BREAKER,
) -> tuple[Any, AgentRun]:
    label = model_label(model)
    if (pause := breaker.paused(label)) is not None:
        raise AgentPaused(*pause)
    started = now()
    with capture_run_messages() as messages:
        try:
            result = await agent.run(prompt, deps=deps, usage_limits=limits)
        except Exception as error:
            logger.warning("%s agent run on %r failed: %s", name, subject[:80], error)
            reason, kind = failure_reason(error), failure_kind(error)
            if kind == "provider":
                breaker.failed(label, reason)
            elif isinstance(error, (UsageLimitExceeded, UnexpectedModelBehavior)):
                breaker.succeeded(label)  # the provider answered; its answers fell short
            failed = build_run(
                project_id=deps.project_id, agent=name, subject=subject, model_name=label,
                recorder=deps.recorder, messages=messages, output={"error": reason},
                started_at=started, status="failed",
            )
            raise AgentFailed(failed, reason, kind) from error
    breaker.succeeded(label)
    usage = result.usage() if callable(result.usage) else result.usage
    run = build_run(
        project_id=deps.project_id, agent=name, subject=subject, model_name=label,
        recorder=deps.recorder, messages=result.all_messages(),
        output=result.output.model_dump(mode="json"), usage=usage, started_at=started,
    )
    return result.output, run
