"""Ask the set: a single-turn question about the drawing set, answered with citations.

The agent searches the set and opens what the hits point to; it answers sentence by
sentence, each sentence citing the nodes it rests on. It may cite only nodes it
opened, state only figures it read, and speak to compliance only through verdicts the
checker reached ("does D2 comply?" is answered by opening D2 and reporting the
checker, never by the model's own judgment) — and a sentence's verdict words must
hold for every element that sentence cites or names, so one element's verdict is
never pinned on another the agent also opened. An answer with `found=False` — "the
drawings don't say" — is accepted as honest.

`ask_offline` is the no-model answer: the closest search matches, said plainly as
matches rather than as an answer.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from pydantic_ai import Agent, ModelRetry, RunContext
from pydantic_ai.usage import UsageLimits

from planlint.agents.grounding import ungrounded_numbers, unseen, verdict_claims
from planlint.agents.runner import run_agent
from planlint.agents.toolkit import SET_TOOLS, Recorder, SetTools
from planlint.agents.trajectory import now, offline_run
from planlint.models import AgentRun, Answer, AnswerSentence, VerdictType

ASK_LIMITS = UsageLimits(request_limit=8, tool_calls_limit=16)
MAX_QUESTION = 500
_MAX_SENTENCE = 300

_INSTRUCTIONS = """\
You answer an engineer's question about one drawing set: its elements, the text
printed on its sheets, its schedules and notes, and the code clauses loaded with it.

- Look things up: search_set first, then open what the hits point to — an element's
  sections and details with open_view.
- Answer only from what you opened, and cite the ids that support the answer.
- Compliance is the checker's call, not yours: open the element (open_asset) and
  report the checker's verdicts and reasons. Never judge compliance yourself.
- Give each element's verdict a sentence of its own that names the element and
  cites it.
- Use only numbers you read. If the drawings don't say, set found to false and say
  what you looked for.

Answer in one to four plain sentences, each with the ids it rests on as its cites.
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


def _names(text: str, label: str) -> bool:
    """Whether `text` names an element by its label, as a whole token ('D6', never the
    D6 of D61). A label too short or too plain to name anything ('A') never does."""
    label = label.strip()
    if len(label) < 2 or not (any(c.isdigit() for c in label) or len(label) >= 4):
        return False
    return re.search(rf"(?<![A-Za-z0-9]){re.escape(label)}(?![A-Za-z0-9])", text, re.IGNORECASE) is not None


def _verdict_problems(answer: Answer, recorder: Recorder) -> list[str]:
    """Each sentence's verdict words, checked against the elements it cites or names:
    a cited element must have reached every verdict the sentence states; a named one
    too, or at least one of the opened elements sharing its label (a name alone can't
    say which). A verdict about no opened element is bounced."""
    problems: list[str] = []
    for number, sentence in enumerate(answer.sentences, 1):
        claims = verdict_claims(sentence.text)
        if not claims:
            continue
        words = ", ".join(sorted(_VERDICT_WORDS[k] for k in claims))
        cited = [c for c in dict.fromkeys(sentence.cites) if c in recorder.verdicts]
        named = {label.casefold(): label for label in recorder.labels.values() if _names(sentence.text, label)}
        if not cited and not named:
            problems.append(
                f"Sentence {number} states a verdict ({words}) without citing or naming an element you "
                "opened. Open the element with open_asset, then name and cite it in that sentence."
            )
            continue
        wrong = [recorder.labels.get(c) or c for c in cited if claims - recorder.verdicts[c]]
        for key, label in named.items():
            sharing = [a for a, other in recorder.labels.items() if other.casefold() == key]
            if not any(claims <= recorder.verdicts[a] for a in sharing):
                wrong.append(label)
        if wrong := list(dict.fromkeys(wrong)):
            problems.append(
                f"Sentence {number} says {words}, which the checker didn't reach for "
                f"{', '.join(wrong)}. A sentence's verdict words must hold for every element it cites "
                "or names: give each element's verdict its own sentence, as open_asset reported it."
            )
    return problems


def answer_problems(answer: Answer, recorder: Recorder) -> list[str]:
    """Why an answer can't be shown yet, as instructions the model can act on."""
    problems: list[str] = []
    if missing := unseen(answer.cites, recorder.seen):
        problems.append(
            f"You cited ids you never opened: {', '.join(missing)}. Cite only ids your tools returned."
        )
    if answer.found and not answer.cites:
        problems.append("Cite the ids that support the answer, or set found to false.")
    problems += _verdict_problems(answer, recorder)
    if figures := ungrounded_numbers(answer.text, recorder.corpus):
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
        text = text[: _MAX_SENTENCE - 1] + "…" if len(text) > _MAX_SENTENCE else text
        answer = Answer(sentences=[AnswerSentence(text=text, cites=[h["id"] for h in hits])])
    else:
        answer = Answer(sentences=[AnswerSentence(text=f"Nothing in this drawing set matches “{question[:200]}”.")],
                        found=False)
    run = offline_run(project_id=project_id, agent="ask", subject=question, recorder=tools.recorder,
                      output=answer.model_dump(mode="json"), started_at=started)
    return answer, run
