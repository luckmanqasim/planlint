"""Agent runs as trajectories: what an agent looked at, what the validators made it
correct, and what it answered — in the order it happened — with its model and cost.

Tool steps come from the toolkit's recorder (each with the one-line summary of what
the tool found and the node ids it returned), matched to the run's messages by tool
call id so the order is the order the model asked. Corrections come from the run's
retry prompts. The answer closes the trajectory.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from pydantic_ai.messages import ModelMessage, ModelResponse, RetryPromptPart, ToolCallPart

from planlint.agents.toolkit import Recorder
from planlint.models import AgentRun, AgentStep

_NOTE_CHARS = 240


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _retry_note(part: RetryPromptPart) -> str:
    content = part.content
    if isinstance(content, str):
        text = content
    else:  # argument-validation errors arrive as a list of error dicts
        text = "; ".join(str(err.get("msg", err)) for err in content)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return " ".join(lines)[:_NOTE_CHARS]


def _answer_summary(output: Mapping[str, Any]) -> str:
    for key in ("summary", "answer", "text"):
        if isinstance(output.get(key), str) and output[key]:
            return output[key][:_NOTE_CHARS]
    if isinstance(output.get("sentences"), list):  # an answer given sentence by sentence
        return " ".join(str(s.get("text", "")) for s in output["sentences"])[:_NOTE_CHARS]
    return json.dumps(output)[:_NOTE_CHARS]


def _tool_step(call) -> AgentStep:
    return AgentStep(kind="tool", tool=call.tool, args=call.args, summary=call.summary, seen=call.seen)


def build_run(
    *,
    project_id: str,
    agent: str,
    subject: str,
    model_name: str,
    recorder: Recorder,
    messages: Sequence[ModelMessage],
    output: Mapping[str, Any],
    usage: Any = None,
    started_at: str,
    status: str = "ok",
) -> AgentRun:
    steps: list[AgentStep] = []
    used: set[str] = set()
    for message in messages:
        if isinstance(message, ModelResponse):
            model_name = message.model_name or model_name
        for part in message.parts:
            if isinstance(part, ToolCallPart) and part.tool_call_id in recorder.calls:
                used.add(part.tool_call_id)
                steps.append(_tool_step(recorder.calls[part.tool_call_id]))
            elif isinstance(part, RetryPromptPart):
                steps.append(AgentStep(kind="retry", tool=part.tool_name or "", summary=_retry_note(part)))
    # Calls the messages don't account for (recorded without a call id) still count.
    steps += [_tool_step(call) for key, call in recorder.calls.items() if key not in used]
    steps.append(AgentStep(kind="answer", summary=_answer_summary(output)))
    return AgentRun(
        project_id=project_id,
        agent=agent,
        subject=subject[:500],
        model=model_name,
        status=status,
        steps=steps,
        output=dict(output),
        requests=getattr(usage, "requests", 0) or 0,
        input_tokens=getattr(usage, "input_tokens", 0) or 0,
        output_tokens=getattr(usage, "output_tokens", 0) or 0,
        started_at=started_at,
        finished_at=now(),
    )


def offline_run(
    *,
    project_id: str,
    agent: str,
    subject: str,
    recorder: Recorder,
    output: Mapping[str, Any],
    started_at: str,
) -> AgentRun:
    """A deterministic composer's run: what it read, then what it wrote."""
    steps = [_tool_step(call) for call in recorder.calls.values()]
    steps.append(AgentStep(kind="answer", summary=_answer_summary(output)))
    return AgentRun(
        project_id=project_id, agent=agent, subject=subject[:500], model="offline",
        status="offline", steps=steps, output=dict(output), started_at=started_at, finished_at=now(),
    )
