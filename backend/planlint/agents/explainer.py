"""The explainer: why an asset got its verdicts, and what to check on the drawing.

An agent opens the asset through the toolkit — its readings and which one the
checker used, the verdicts with their reasons, the text, schedule row and clause
around it — and writes a short explanation in which every point cites the nodes it
rests on. The output validator bounces anything a reviewer could be misled by: a
citation to a node the agent never opened, a verdict the checker didn't reach, a
figure that appears in nothing the agent read. The checker's verdicts are never
restated differently, let alone changed.

`explain_offline` writes the same shape from the same tools with no model — the
verdict reasons, the readings behind each measurement, and a check for every
disagreement — so the feature works in the no-key demo and when an agent fails.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field

from pydantic_ai import Agent, ModelRetry, RunContext, capture_run_messages
from pydantic_ai.usage import UsageLimits

from planlint.agents.grounding import (
    allowed_claims,
    ungrounded_numbers,
    unseen,
    verdict_claims,
)
from planlint.agents.toolkit import SET_TOOLS, Recorder, SetTools
from planlint.agents.trajectory import build_run, now, offline_run
from planlint.models import AgentRun, Cited, Explanation, VerdictType

EXPLAIN_LIMITS = UsageLimits(request_limit=8, tool_calls_limit=16)
_MAX_TEXT = 280

_INSTRUCTIONS = """\
You explain to an engineer reviewing a drawing set why one element got the verdicts
PlanLint's checker gave it, and what to check on the drawing.

- Open the element first (open_asset). Open whatever else helps: the text that
  measured it (open_text), its schedule row (open_definition), the clause (open_clause).
- The checker's verdicts are final. Never state a different verdict and never judge
  compliance yourself; explain the verdicts it reached and the reasons it gave.
- Every point and check cites the ids of nodes you opened that support it.
- Use only numbers you read in what you opened.
- summary: one or two plain sentences. points: why, one to four. checks: what to look
  at on the drawing, up to three. Write like a senior reviewer's margin note.
"""

_VERDICT_WORDS = {
    VerdictType.COMPLIES_WITH: "complies",
    VerdictType.VIOLATES: "violates",
    VerdictType.NEEDS_REVIEW: "needs review",
}
_SEVERITY = {"VIOLATES": 0, "NEEDS_REVIEW": 1, "COMPLIES_WITH": 2}
_SOURCE_WORDS = {
    "schedule": "schedule", "dimension-grid": "dimension line", "label": "label beside it",
    "wall-gap": "wall opening", "raster-gap": "scanned opening", "segment": "longest line (an estimate)",
    "detail-grid": "detail dimension", "detail-vlm": "detail reading", "elevation": "elevation",
    "printed-area": "printed area", "raster-fill": "scanned room fill", "slope-label": "slope label",
}
_PARAMETER_WORDS = {"area_m2": "floor area"}


class AgentFailed(Exception):
    """An agent run that ended without an answer; `run` keeps its trajectory."""

    def __init__(self, run: AgentRun, error: BaseException):
        super().__init__(str(error))
        self.run = run


@dataclass
class ExplainDeps(SetTools):
    """The toolkit plus what the validator checks against: the asset being
    explained and the verdicts its text may speak to."""

    asset_id: str = ""
    allowed: set[VerdictType] = field(default_factory=set)


def model_label(model) -> str:
    if isinstance(model, str):
        return model
    return getattr(model, "model_name", None) or type(model).__name__


def _words(kinds: Collection[VerdictType]) -> str:
    return ", ".join(sorted(_VERDICT_WORDS[k] for k in kinds)) or "none"


def explanation_problems(
    explanation: Explanation, recorder: Recorder, asset_id: str, allowed: Collection[VerdictType]
) -> list[str]:
    """Why an explanation can't be shown yet, as instructions the model can act on."""
    problems: list[str] = []
    if asset_id not in recorder.seen:
        problems.append(
            "Open the element first: call open_asset with its id, then explain from what it returns."
        )
    cites = [cite for item in (*explanation.points, *explanation.checks) for cite in item.cites]
    if missing := unseen(cites, recorder.seen):
        problems.append(
            f"You cited ids you never opened: {', '.join(missing)}. Cite only ids your tools returned."
        )
    text = " ".join(
        [explanation.summary, *(p.text for p in explanation.points), *(c.text for c in explanation.checks)]
    )
    if extra := verdict_claims(text) - set(allowed):
        problems.append(
            f"The checker's verdicts here are: {_words(allowed)}; your text also claims: {_words(extra)}. "
            "Never state a verdict the checker didn't reach."
        )
    if figures := ungrounded_numbers(text, recorder.corpus):
        problems.append(
            f"These figures appear in nothing you opened: {', '.join(figures)}. Use only numbers you read."
        )
    return problems


def build_explainer(model) -> Agent[ExplainDeps, Explanation]:
    agent = Agent(
        model,
        output_type=Explanation,
        deps_type=ExplainDeps,
        tools=SET_TOOLS,
        instructions=_INSTRUCTIONS,
        model_settings={"temperature": 0.0},
        retries=2,
    )

    @agent.output_validator
    async def grounded(ctx: RunContext[ExplainDeps], output: Explanation) -> Explanation:
        problems = explanation_problems(output, ctx.deps.recorder, ctx.deps.asset_id, ctx.deps.allowed)
        if problems:
            raise ModelRetry("Correct these and answer again:\n" + "\n".join(f"- {p}" for p in problems))
        return output

    return agent


async def explain_asset(asset_id: str, *, repo, project_id: str, embedder, model) -> tuple[Explanation, AgentRun]:
    """Run the explainer on one asset. Raises AgentFailed (with the failed run's
    trajectory) when the agent can't produce a grounded explanation."""
    started = now()
    verdicts = await repo.asset_verdicts(asset_id)
    deps = ExplainDeps(repo=repo, project_id=project_id, embedder=embedder,
                       asset_id=asset_id, allowed=allowed_claims(verdicts))
    agent = build_explainer(model)
    with capture_run_messages() as messages:
        try:
            result = await agent.run(f"Explain element {asset_id}.", deps=deps, usage_limits=EXPLAIN_LIMITS)
        except Exception as error:
            failed = build_run(
                project_id=project_id, agent="explainer", subject=asset_id, model_name=model_label(model),
                recorder=deps.recorder, messages=messages, output={"error": str(error)[:300]},
                started_at=started, status="failed",
            )
            raise AgentFailed(failed, error) from error
    usage = result.usage() if callable(result.usage) else result.usage
    run = build_run(
        project_id=project_id, agent="explainer", subject=asset_id, model_name=model_label(model),
        recorder=deps.recorder, messages=result.all_messages(),
        output=result.output.model_dump(mode="json"), usage=usage, started_at=started,
    )
    return result.output, run


# ------------------------------------------------------------ offline composer


def _clip(text: str) -> str:
    return text if len(text) <= _MAX_TEXT else text[: _MAX_TEXT - 1].rstrip() + "…"


def _source(entry: dict) -> str:
    return _SOURCE_WORDS.get(entry["source"], entry["source"])


def _parameter(parameter: str) -> str:
    return _PARAMETER_WORDS.get(parameter, parameter.replace("_", " "))


def _from(entry: dict) -> list[str]:
    return [entry["from"]["id"]] if entry.get("from") else []


async def explain_offline(asset_id: str, *, repo, project_id: str) -> tuple[Explanation, AgentRun]:
    """The explanation a careful reviewer would write from the asset's own record:
    the checker's reasons, the readings behind each measurement, and a check for
    every place the drawing disagrees with itself."""
    started = now()
    tools = SetTools(repo=repo, project_id=project_id)
    opened = await tools.open_asset(asset_id, call_id="offline-open-asset")
    if "error" in opened:
        raise LookupError(f"{asset_id} is not in project {project_id}")
    name = opened["label"] or opened["type"]
    verdicts = sorted(opened["verdicts"], key=lambda v: _SEVERITY.get(v["verdict"], 3))

    if not verdicts:
        summary = f"{name} has not been checked yet; run verification to check it."
    else:
        clauses: dict[str, list[str]] = {}
        for v in verdicts:
            clauses.setdefault(v["verdict"], []).append(v["clause"] or "a clause")
        parts = []
        if "VIOLATES" in clauses:
            parts.append(f"violates {', '.join(clauses['VIOLATES'])}")
        if "NEEDS_REVIEW" in clauses:
            parts.append(f"was held for review on {', '.join(clauses['NEEDS_REVIEW'])}")
        if "COMPLIES_WITH" in clauses:
            parts.append(f"complies with {', '.join(clauses['COMPLIES_WITH'])}")
        summary = f"{name} " + "; ".join(parts) + "."
    if opened["disagreements"]:
        words = " and ".join(_parameter(p) for p in opened["disagreements"])
        summary += f" Its sources disagree on its {words}."

    points = [
        Cited(text=_clip(f"{v['clause']}: {v['reason']}"), cites=[asset_id, v["regulation_id"]])
        for v in verdicts[:3]
        if v.get("reason")
    ]
    for entry in opened["evidence"]:
        if entry["chosen"] and len(points) < 6:
            points.append(Cited(
                text=_clip(f"The checker used the {_source(entry)} {_parameter(entry['parameter'])}: "
                           f"{entry['value']}."),
                cites=[asset_id, *_from(entry)],
            ))

    checks: list[Cited] = []
    for parameter in opened["disagreements"]:
        readings = [e for e in opened["evidence"] if e["parameter"] == parameter and e["grounded"]]
        chosen = next((e for e in readings if e["chosen"]), readings[0] if readings else None)
        rival = next((e for e in readings if chosen and e["value"] != chosen["value"]), None)
        if chosen and rival:
            checks.append(Cited(
                text=_clip(f"Confirm {name}'s {_parameter(parameter)}: the {_source(chosen)} says "
                           f"{chosen['value']}, the {_source(rival)} says {rival['value']}."),
                cites=[asset_id, *_from(chosen), *_from(rival)],
            ))
    for v in verdicts:
        if v["verdict"] == "NEEDS_REVIEW" and not (v.get("reason") or "").startswith("Sources disagree"):
            checks.append(Cited(
                text=_clip(f"Check {v['clause']} by hand: the checker could not decide it automatically."),
                cites=[asset_id, v["regulation_id"]],
            ))

    explanation = Explanation(summary=_clip(summary), points=points[:6], checks=checks[:3])
    run = offline_run(project_id=project_id, agent="explainer", subject=asset_id, recorder=tools.recorder,
                      output=explanation.model_dump(mode="json"), started_at=started)
    return explanation, run
