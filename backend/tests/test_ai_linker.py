"""AI link proposals behind a deterministic gate. FunctionModel-scripted: the model
proposes, the validator accepts only what proximity, a shared token or a drawn leader
corroborates — anything else is bounced (ModelRetry) and, if never fixed, dropped.
Accepted links are method=ai and never more than context."""

from __future__ import annotations

from pydantic_ai import models
from pydantic_ai.messages import ModelResponse, RetryPromptPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from planlint.link.ai_linker import AI_LINK_CONFIDENCE, propose_links
from planlint.models import Annotation, AnnotationRole as R, AssetType as T, Definition
from planlint.models import LinkKind as K, LinkMethod as M, PhysicalAsset

models.ALLOW_MODEL_REQUESTS = False

WINDOW = PhysicalAsset(id="asset-w1", type=T.WINDOW, label="W1", bbox=(300, 200, 330, 206))
DOOR = PhysicalAsset(id="asset-d3", type=T.DOOR, label="D3", bbox=(900, 900, 910, 936))
NEAR = Annotation(id="ann-near", page_number=0, text="TEMPERED GLAZING", bbox=(300, 230, 380, 239), role=R.NOTE)
FAR = Annotation(id="ann-far", page_number=0, text="HARDWARE PER D3 SCHEDULE", bbox=(40, 40, 160, 49), role=R.NOTE)
ODD = Annotation(id="ann-odd", page_number=0, text="ISSUED FOR PERMIT", bbox=(40, 700, 120, 709), role=R.OTHER)


def structured(info: AgentInfo, args: dict) -> ModelResponse:
    return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])


def proposal(annotation_id, target_id, kind="ANNOTATES", rationale="it says so"):
    return {"annotation_id": annotation_id, "target_id": target_id, "kind": kind, "rationale": rationale}


def retries_seen(messages) -> list[str]:
    return [str(p.content) for m in messages for p in m.parts if isinstance(p, RetryPromptPart)]


async def _propose(model_fn, annotations=(NEAR, FAR, ODD), definitions=()):
    return await propose_links(list(annotations), [WINDOW, DOOR], list(definitions), [], FunctionModel(model_fn))


async def test_grounded_proposals_become_ai_links():
    def model_fn(messages, info):
        return structured(info, {"links": [proposal("ann-near", "asset-w1", rationale="glazing note beside W1")]})

    links, roles = await _propose(model_fn)
    assert [(lk.source_id, lk.target_id, lk.kind, lk.method, lk.confidence, lk.rationale) for lk in links] == [
        ("ann-near", "asset-w1", K.ANNOTATES, M.AI, AI_LINK_CONFIDENCE, "glazing note beside W1")
    ]
    assert roles == {}


async def test_token_shared_proposal_accepted_even_when_far():
    def model_fn(messages, info):
        return structured(info, {"links": [proposal("ann-far", "asset-d3", kind="MENTIONS")]})

    links, _roles = await _propose(model_fn)
    assert [(lk.source_id, lk.target_id, lk.kind) for lk in links] == [("ann-far", "asset-d3", K.MENTIONS)]


async def test_definition_mention_needs_its_key_in_the_text():
    row = Definition(id="def-d3", kind="door", key="D3", title="DOOR D3")
    calls = []

    def model_fn(messages, info):
        calls.append(messages)
        if len(calls) == 1:  # the glazing note names no D3 → ungrounded
            return structured(info, {"links": [proposal("ann-near", "def-d3", kind="MENTIONS")]})
        return structured(info, {"links": [proposal("ann-far", "def-d3", kind="MENTIONS")]})

    links, _roles = await _propose(model_fn, definitions=[row])
    assert [(lk.source_id, lk.target_id, lk.target_label) for lk in links] == [("ann-far", "def-d3", "Definition")]


async def test_ungrounded_proposal_is_bounced_then_dropped():
    calls = []

    def model_fn(messages, info):
        calls.append(messages)
        if len(calls) == 1:  # far from the door and naming nothing it has
            return structured(info, {"links": [proposal("ann-near", "asset-d3")]})
        assert any("ann-near" in r and "asset-d3" in r for r in retries_seen(messages))
        return structured(info, {"links": []})

    links, _roles = await _propose(model_fn)
    assert len(calls) == 2
    assert links == []


async def test_unknown_ids_and_wrong_kinds_are_bounced():
    calls = []

    def model_fn(messages, info):
        calls.append(messages)
        if len(calls) == 1:
            return structured(info, {"links": [
                proposal("ann-near", "asset-nope"),
                proposal("ann-ghost", "asset-w1"),
                proposal("ann-near", "def-missing", kind="MENTIONS"),
            ]})
        return structured(info, {"links": [proposal("ann-near", "asset-w1")]})

    links, _roles = await _propose(model_fn)
    assert len(calls) == 2
    assert [(lk.source_id, lk.target_id) for lk in links] == [("ann-near", "asset-w1")]


async def test_role_refinement_cannot_assign_structural_roles():
    calls = []

    def model_fn(messages, info):
        calls.append(messages)
        if len(calls) == 1:
            return structured(info, {"roles": [{"annotation_id": "ann-odd", "role": "dimension"}]})
        return structured(info, {"roles": [{"annotation_id": "ann-odd", "role": "title_block"}]})

    _links, roles = await _propose(model_fn)
    assert len(calls) == 2
    assert roles == {"ann-odd": R.TITLE_BLOCK}


async def test_only_unclassified_text_can_be_reclassified():
    calls = []

    def model_fn(messages, info):
        calls.append(messages)
        if len(calls) == 1:  # ann-near is already a rule-classified note
            return structured(info, {"roles": [{"annotation_id": "ann-near", "role": "legend"}]})
        return structured(info, {"roles": []})

    _links, roles = await _propose(model_fn)
    assert roles == {}


async def test_linked_annotations_are_not_offered_again():
    seen_prompts = []

    def model_fn(messages, info):
        seen_prompts.append(str(messages[0].parts))
        return structured(info, {"links": []})

    await propose_links([NEAR, FAR], [WINDOW, DOOR], [], [], FunctionModel(model_fn), linked={"ann-near"})
    assert "ann-far" in seen_prompts[0] and "ann-near" not in seen_prompts[0]


async def test_nothing_to_place_makes_no_call():
    def model_fn(messages, info):
        raise AssertionError("no unlinked prose → no model call")

    assert await propose_links([], [WINDOW], [], [], FunctionModel(model_fn)) == ([], {})


async def test_model_failure_is_isolated():
    def model_fn(messages, info):
        raise RuntimeError("provider down")

    assert await _propose(model_fn) == ([], {})
