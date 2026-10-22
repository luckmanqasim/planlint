"""Ask the set: a single-turn question about the drawing set, answered with citations.

The agent searches the set and opens what the hits point to; its answer must cite
nodes it opened, state only figures it read, and speak to compliance only through
verdicts the checker reached on elements it opened ("does D2 comply?" is answered by
opening D2 and reporting the checker, never by the model's own judgment). An answer
with `found=False` — "the drawings don't say" — is accepted as honest.

`ask_offline` is the no-model answer: the closest search matches, said plainly as
matches rather than as an answer.
"""

from __future__ import annotations

from dataclasses import dataclass

from pydantic_ai import Agent, ModelRetry, RunContext
from pydantic_ai.usage import UsageLimits

from planlint.agents.grounding import ungrounded_numbers, unseen, verdict_claims
from planlint.agents.runner import run_agent
from planlint.agents.toolkit import SET_TOOLS, Recorder, SetTools
from planlint.agents.trajectory import now, offline_run
from planlint.models import AgentRun, Answer, VerdictType

ASK_LIMITS = UsageLimits(request_limit=8, tool_calls_limit=16)
MAX_QUESTION = 500
_MAX_ANSWER = 900

_INSTRUCTIONS = """\
You answer an engineer's question about one drawing set: its elements, the text
printed on its sheets, its schedules and notes, and the code clauses loaded with it.

- Look things up: search_set first, then open what the hits point to.
- Answer only from what you opened, and cite the ids that support the answer.
- Compliance is the checker's call, not yours: open the element (open_asset) and
  report the checker's verdicts and reasons. Never judge compliance yourself.
- Use only numbers you read. If the drawings don't say, set found to false and say
  what you looked for.

Answer in two to four plain sentences.
"""

# Words that make a question a question, not a search: dropped before searching.
_QUESTION_WORDS = frozenset(
    "what which where who whom whose when why how is are was were does do did can could "
    "should would will the a an of on in for to there any all this that these those".split()
)

_VERDICT_WORDS = {
    VerdictType.COMPLIES_WITH: "complies",
    VerdictType.VIOLATES: "violates",
    VerdictType.NEEDS_REVIEW: "needs review",
}


def search_terms(question: str) -> str:
    """A question as a search: its punctuation and question words dropped (kept
    as-is when nothing would remain)."""
    words = [w.strip("?!.,;:") for w in question.split()]
    kept = [w for w in words if w and w.lower() not in _QUESTION_WORDS]
    return " ".join(kept) or question


@dataclass
class AskDeps(SetTools):
    question: str = ""


def answer_problems(answer: Answer, recorder: Recorder) -> list[str]:
    """Why an answer can't be shown yet, as instructions the model can act on."""
    problems: list[str] = []
    if missing := unseen(answer.cites, recorder.seen):
        problems.append(
            f"You cited ids you never opened: {', '.join(missing)}. Cite only ids your tools returned."
        )
    if answer.found and not answer.cites:
        problems.append("Cite the ids that support the answer, or set found to false.")
    allowed = set().union(*recorder.verdicts.values()) if recorder.verdicts else set()
    if extra := verdict_claims(answer.answer) - allowed:
        words = ", ".join(sorted(_VERDICT_WORDS[k] for k in extra))
        problems.append(
            f"Your answer claims a verdict ({words}) no element you opened has. Compliance is the "
            "checker's call: open the element with open_asset and report its verdicts."
        )
    if figures := ungrounded_numbers(answer.answer, recorder.corpus):
        problems.append(
            f"These figures appear in nothing you opened: {', '.join(figures)}. Use only numbers you read."
        )
    return problems


def build_asker(model) -> Agent[AskDeps, Answer]:
    agent = Agent(
        model,
        output_type=Answer,
        deps_type=AskDeps,
        tools=SET_TOOLS,
        instructions=_INSTRUCTIONS,
        model_settings={"temperature": 0.0},
        retries=2,
    )

    @agent.output_validator
    async def grounded(ctx: RunContext[AskDeps], output: Answer) -> Answer:
        problems = answer_problems(output, ctx.deps.recorder)
        if problems:
            raise ModelRetry("Correct these and answer again:\n" + "\n".join(f"- {p}" for p in problems))
        return output

    return agent


async def ask_set(question: str, *, repo, project_id: str, embedder, model) -> tuple[Answer, AgentRun]:
    """Answer one question with the ask agent. Raises AgentFailed (with the failed
    run's trajectory) when it can't produce a grounded answer."""
    deps = AskDeps(repo=repo, project_id=project_id, embedder=embedder, question=question)
    return await run_agent(
        build_asker(model), question, deps, name="ask", subject=question, model=model, limits=ASK_LIMITS,
    )


async def ask_offline(question: str, *, repo, project_id: str, embedder) -> tuple[Answer, AgentRun]:
    """Without a model the set can be searched, not read: the closest matches."""
    started = now()
    tools = SetTools(repo=repo, project_id=project_id, embedder=embedder)
    hits = (await tools.search_set(search_terms(question), 6, call_id="offline-search"))["hits"][:5]
    if hits:
        names = "; ".join(h["title"] or h["kind"] for h in hits)
        text = f"Without AI this is a search, not an answer — the closest matches are: {names}."
        answer = Answer(answer=text[: _MAX_ANSWER - 1] + "…" if len(text) > _MAX_ANSWER else text,
                        cites=[h["id"] for h in hits], found=True)
    else:
        answer = Answer(answer=f"Nothing in this drawing set matches “{question[:200]}”.", found=False)
    run = offline_run(project_id=project_id, agent="ask", subject=question, recorder=tools.recorder,
                      output=answer.model_dump(mode="json"), started_at=started)
    return answer, run
