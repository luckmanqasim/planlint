"""The agentic AI linker: a model looks around the sheet with tools (elements near a
note, elements and definitions it names, where its leader ends, the text beside it)
and proposes links behind a deterministic gate — the target must have come back from
a tool, and proximity, a shared token or a drawn leader must corroborate it; anything
else is bounced (ModelRetry) and, if never fixed, dropped. Accepted links are method=ai,
never more than context, and point to the agent run that proposed them."""

from __future__ import annotations

from pydantic_ai import models
from pydantic_ai.messages import ModelResponse, RetryPromptPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from planlint.ingest.vector_geometry import Primitive
from planlint.link.ai_linker import AI_LINK_CONFIDENCE, propose_links
from planlint.models import Annotation, AnnotationRole as R, AssetType as T, Definition
from planlint.models import LinkKind as K, LinkMethod as M, PhysicalAsset

models.ALLOW_MODEL_REQUESTS = False

WINDOW = PhysicalAsset(id="asset-w1", type=T.WINDOW, label="W1", bbox=(300, 200, 330, 206))
DOOR = PhysicalAsset(id="asset-d3", type=T.DOOR, label="D3", bbox=(900, 900, 910, 936))
NEAR = Annotation(id="ann-near", page_number=0, text="TEMPERED GLAZING", bbox=(300, 230, 380, 239), role=R.NOTE)
FAR = Annotation(id="ann-far", page_number=0, text="HARDWARE PER D3 SCHEDULE", bbox=(40, 40, 160, 49), role=R.NOTE)
ODD = Annotation(id="ann-odd", page_number=0, text="ISSUED FOR PERMIT", bbox=(40, 700, 120, 709), role=R.OTHER)


def tool(name: str, **args) -> tuple:
    return ("tool", name, args)


def answer(links=(), roles=()) -> tuple:
    return ("answer", {"links": list(links), "roles": list(roles)})


def scripted(*steps):
    """A model that plays `steps` in order (the last one repeats)."""
    calls = []

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        step = steps[min(len(calls), len(steps) - 1)]
        calls.append(messages)
        if step[0] == "tool":
            return ModelResponse(parts=[ToolCallPart(step[1], step[2])])
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, step[1])])

    return FunctionModel(model_fn), calls


def proposal(annotation_id, target_id, kind="ANNOTATES", rationale="it says so"):
    return {"annotation_id": annotation_id, "target_id": target_id, "kind": kind, "rationale": rationale}


def retries_seen(messages) -> list[str]:
    return [str(p.content) for m in messages for p in m.parts if isinstance(p, RetryPromptPart)]


async def _propose(model, annotations=(NEAR, FAR, ODD), definitions=(), primitives=()):
    return await propose_links(list(annotations), [WINDOW, DOOR], list(definitions), list(primitives), model,
                               project_id="proj-1", sheet_id="sheet-1")


async def test_grounded_proposals_become_ai_links():
    model, _calls = scripted(
        tool("elements_near", annotation_id="ann-near"),
        answer([proposal("ann-near", "asset-w1", rationale="glazing note beside W1")]),
    )
    links, roles, runs = await _propose(model)
    assert [(lk.source_id, lk.target_id, lk.kind, lk.method, lk.confidence, lk.rationale) for lk in links] == [
        ("ann-near", "asset-w1", K.ANNOTATES, M.AI, AI_LINK_CONFIDENCE, "glazing note beside W1")
    ]
    assert roles == {}
    assert [(run.agent, run.subject, run.status) for run in runs] == [("linker", "sheet-1", "ok")]
    assert links[0].agent_run_id == runs[0].id
    assert [step.tool for step in runs[0].steps if step.kind == "tool"] == ["elements_near"]


async def test_a_paused_model_is_not_called_and_leaves_no_run():
    from planlint.agents.runner import BREAKER, model_label

    model, calls = scripted(answer([proposal("ann-near", "asset-w1")]))
    BREAKER.failed(model_label(model), "the API key was rejected")
    assert await _propose(model) == ([], {}, [])
    assert calls == []


async def test_target_must_be_seen_through_a_tool():
    model, calls = scripted(
        answer([proposal("ann-near", "asset-w1")]),  # beside it, but never looked at
        tool("elements_near", annotation_id="ann-near"),
        answer([proposal("ann-near", "asset-w1")]),
    )
    links, _roles, _runs = await _propose(model)
    assert [(lk.source_id, lk.target_id) for lk in links] == [("ann-near", "asset-w1")]
    assert any("elements_near" in r for r in retries_seen(calls[1]))


async def test_named_element_accepted_even_when_far():
    model, _calls = scripted(
        tool("elements_named", annotation_id="ann-far"),
        answer([proposal("ann-far", "asset-d3", kind="MENTIONS")]),
    )
    links, _roles, _runs = await _propose(model)
    assert [(lk.source_id, lk.target_id, lk.kind) for lk in links] == [("ann-far", "asset-d3", K.MENTIONS)]


async def test_definition_mention_needs_its_key_in_the_text():
    row = Definition(id="def-d3", kind="door", key="D3", title="DOOR D3")
    model, _calls = scripted(
        tool("definitions_named", annotation_id="ann-near"),  # the glazing note names no D3
        answer([proposal("ann-near", "def-d3", kind="MENTIONS")]),
        tool("definitions_named", annotation_id="ann-far"),
        answer([proposal("ann-far", "def-d3", kind="MENTIONS")]),
    )
    links, _roles, _runs = await _propose(model, definitions=[row])
    assert [(lk.source_id, lk.target_id, lk.target_label) for lk in links] == [("ann-far", "def-d3", "Definition")]


async def test_leader_targets_report_where_a_leader_ends():
    leader = [Primitive(p0=(160.0, 45.0), p1=(905.0, 918.0))]  # from the note into the door
    model, _calls = scripted(
        tool("leader_targets", annotation_id="ann-far"),
        answer([proposal("ann-far", "asset-d3", rationale="a leader runs from the note to D3")]),
    )
    links, _roles, runs = await _propose(model, primitives=leader)
    assert [(lk.source_id, lk.target_id) for lk in links] == [("ann-far", "asset-d3")]
    assert "asset-d3" in runs[0].steps[0].seen


async def test_ungrounded_proposal_is_bounced_then_dropped():
    model, calls = scripted(
        tool("elements_near", annotation_id="ann-near", radius_pt=200),
        answer([proposal("ann-near", "asset-d3")]),  # far from the door, naming nothing it has
        answer([]),
    )
    links, _roles, _runs = await _propose(model)
    assert links == []
    assert any("ann-near" in r and "asset-d3" in r for r in retries_seen(calls[2]))


async def test_unknown_ids_and_wrong_kinds_are_bounced():
    model, calls = scripted(
        tool("elements_near", annotation_id="ann-near"),
        answer([proposal("ann-near", "asset-nope"), proposal("ann-ghost", "asset-w1"),
                proposal("ann-near", "def-missing", kind="MENTIONS")]),
        answer([proposal("ann-near", "asset-w1")]),
    )
    links, _roles, _runs = await _propose(model)
    assert [(lk.source_id, lk.target_id) for lk in links] == [("ann-near", "asset-w1")]
    assert len(calls) == 3


async def test_tools_answer_only_for_the_chunk():
    model, calls = scripted(
        tool("elements_near", annotation_id="ann-ghost"),
        answer([]),
    )
    await _propose(model)
    tool_returns = [str(p.content) for m in calls[1] for p in m.parts if getattr(p, "part_kind", "") == "tool-return"]
    assert any("unknown text id" in r for r in tool_returns)


async def test_role_refinement_cannot_assign_structural_roles():
    model, _calls = scripted(
        answer(roles=[{"annotation_id": "ann-odd", "role": "dimension"}]),
        answer(roles=[{"annotation_id": "ann-odd", "role": "title_block"}]),
    )
    _links, roles, _runs = await _propose(model)
    assert roles == {"ann-odd": R.TITLE_BLOCK}


async def test_only_unclassified_text_can_be_reclassified():
    model, _calls = scripted(
        answer(roles=[{"annotation_id": "ann-near", "role": "legend"}]),  # already a rule-classified note
        answer(),
    )
    _links, roles, _runs = await _propose(model)
    assert roles == {}


async def test_linked_annotations_are_not_offered_again():
    seen_prompts = []

    def model_fn(messages, info):
        seen_prompts.append(str(messages[0].parts))
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"links": []})])

    await propose_links([NEAR, FAR], [WINDOW, DOOR], [], [], FunctionModel(model_fn), linked={"ann-near"})
    assert "ann-far" in seen_prompts[0] and "ann-near" not in seen_prompts[0]


async def test_nothing_to_place_makes_no_call():
    def model_fn(messages, info):
        raise AssertionError("no unlinked prose → no model call")

    assert await propose_links([], [WINDOW], [], [], FunctionModel(model_fn)) == ([], {}, [])


async def test_model_failure_is_isolated_and_kept():
    def model_fn(messages, info):
        raise RuntimeError("provider down")

    links, roles, runs = await _propose(FunctionModel(model_fn))
    assert (links, roles) == ([], {})
    assert [run.status for run in runs] == ["failed"]
