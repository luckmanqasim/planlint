"""The shapes agent runs and their outputs take: a run is an auditable trajectory,
and every sentence an agent writes carries at least one citation."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from planlint.models import AgentRun, AgentStep, Cited, Explanation, Link, LinkKind, LinkMethod


def test_agent_run_defaults():
    run = AgentRun(project_id="proj-1", agent="explainer", subject="asset-1", model="m")
    assert run.id.startswith("agentrun-")
    assert run.status == "ok"
    assert run.steps == [] and run.output == {}
    assert AgentStep(kind="tool", tool="open_asset").seen == []


def test_cited_needs_a_citation():
    with pytest.raises(ValidationError):
        Cited(text="The schedule says 36 in.", cites=[])
    explanation = Explanation(summary="D4 is held for review.",
                              points=[Cited(text="Two sources disagree.", cites=["asset-1"])])
    assert explanation.checks == []


def test_link_carries_its_agent_run():
    link = Link(source_id="a", source_label="Annotation", target_id="b",
                target_label="PhysicalAsset", kind=LinkKind.ANNOTATES, method=LinkMethod.AI)
    assert link.agent_run_id is None
