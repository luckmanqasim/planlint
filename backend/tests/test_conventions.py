"""The convention learner: an agent proposes how a drawing set drafts its tags (as
patterns) and its note headings; a deterministic gate keeps only what the set's own
text bears out — examples copied from the sample, enough matches, nothing that reads
as a dimension, a scale, a sheet number or a grid key, no catastrophic regex shapes."""

from __future__ import annotations

from pydantic_ai import models
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from planlint.agents.conventions import (
    ConventionProposal,
    Conventions,
    PatternProposal,
    convention_sample,
    learn_conventions,
    validate_conventions,
)
from planlint.ingest.sheet_type import SheetType
from planlint.link.text_layer import TextRun

models.ALLOW_MODEL_REQUESTS = False

PLAN_TEXT = ["101A", "102A", "103B", "OFFICE", "B12", "B14", "B15", "3'-0\"", "A1.1",
             "1/4\" = 1'-0\"", "A", "1", "TEMPERED GLAZING", "SHEET KEYNOTES", "1:12"]


def _runs(texts):
    return [TextRun(text=t, bbox=(0, i * 10, 40, i * 10 + 8), font_size=7, block=i, line=0)
            for i, t in enumerate(texts)]


def _sample():
    return convention_sample([_runs(PLAN_TEXT)], [SheetType.FLOOR_PLAN], marks=["101A", "102A"], room_keys=[])


def pattern(regex, *examples):
    return PatternProposal(pattern=regex, examples=list(examples))


def test_convention_sample_collects_short_runs_and_controls():
    sample = _sample()
    assert sample.runs[:2] == ("101A", "102A")  # schedule keys lead
    assert "OFFICE" in sample.runs and "SHEET KEYNOTES" in sample.lines
    assert {"3'-0\"", "A1.1", "A", "1", "1:12"} <= set(sample.negatives)


def test_gate_accepts_a_pattern_the_drawing_bears_out():
    conventions, rejected = validate_conventions(
        ConventionProposal(opening_tag=pattern(r"^\d{3}[A-Z]$", "101A", "102A"),
                           room_number=pattern(r"B\d{2}", "B12", "B14")),
        _sample(),
    )
    assert rejected == []
    assert conventions.opening_tag.fullmatch("103B") and not conventions.opening_tag.fullmatch("1030B")
    assert conventions.room_number.fullmatch("B15")  # anchored even when proposed unanchored


def test_gate_rejects_broad_and_redos_patterns():
    sample = _sample()
    for regex in (r"^.*$", r"^[A-Z0-9.]+$", r"^(\d+)+[A-Z]$", r"^(\d)\1\d[A-Z]$", r"^(?=\d)\d{3}[A-Z]$",
                  r"^[0-9'\-\"]+$"):
        conventions, rejected = validate_conventions(
            ConventionProposal(opening_tag=PatternProposal.model_construct(pattern=regex, examples=["101A", "102A"])),
            sample,
        )
        assert conventions.opening_tag is None, regex
        assert rejected and "opening_tag" in rejected[0], regex
    long = PatternProposal.model_construct(pattern="^" + "A?" * 40 + r"\d{3}[A-Z]$", examples=["101A", "102A"])
    assert validate_conventions(ConventionProposal(opening_tag=long), sample)[0].opening_tag is None


def test_gate_requires_examples_from_the_sample_and_enough_matches():
    sample = _sample()
    invented = ConventionProposal(opening_tag=pattern(r"^\d{3}[A-Z]$", "999Z", "998Z"))
    assert validate_conventions(invented, sample)[0].opening_tag is None
    scarce = ConventionProposal(opening_tag=pattern(r"^10[12]A$", "101A", "102A"))  # 2 matches, needs 3
    assert validate_conventions(scarce, sample)[0].opening_tag is None


def test_headings_must_be_whole_lines_that_name_notes():
    conventions, rejected = validate_conventions(
        ConventionProposal(note_headings=["Sheet keynotes:", "CODE NOTES", "TEMPERED GLAZING"]),
        _sample(),
    )
    assert conventions.note_headings == frozenset({"SHEET KEYNOTES"})
    assert len(rejected) == 2


def test_conventions_round_trip_json():
    conventions, _ = validate_conventions(
        ConventionProposal(opening_tag=pattern(r"^\d{3}[A-Z]$", "101A", "102A"), note_headings=["SHEET KEYNOTES"]),
        _sample(),
    )
    again = Conventions.from_json(conventions.to_json())
    assert again.to_json() == conventions.to_json()
    assert again.opening_tag.fullmatch("101A") and again.note_headings == frozenset({"SHEET KEYNOTES"})
    assert Conventions.from_json(None).empty


async def test_learner_retries_with_rejections_then_keeps_what_passes():
    calls = []
    proposals = [
        {"opening_tag": {"pattern": "^.*$", "examples": ["101A", "102A"]}},
        {"opening_tag": {"pattern": r"^\d{3}[A-Z]$", "examples": ["101A", "102A"]},
         "room_number": {"pattern": r"^\d+$", "examples": ["1", "101"]}},
    ]

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls.append(1)
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, proposals[min(len(calls) - 1, 1)])])

    conventions, run = await learn_conventions(_sample(), FunctionModel(model_fn), project_id="proj-1",
                                               document_id="doc-1")
    assert conventions.opening_tag is not None and conventions.room_number is None
    assert len(calls) == 3  # bounced twice with the gate's reasons, then the passing part kept
    assert run.agent == "conventions" and run.subject == "doc-1"
    assert run.output["accepted"]["opening_tag"] == r"^\d{3}[A-Z]$"
    assert any("room_number" in reason for reason in run.output["rejected"])
    assert sum(step.kind == "retry" for step in run.steps) == 2


def test_tag_patterns_must_fit_the_schedule_keys():
    room_like = ConventionProposal(opening_tag=pattern(r"^B\d{2}$", "B12", "B14"))
    rejected = validate_conventions(room_like, _sample())[1]  # the schedule marks are 101A, 102A
    assert rejected and "schedule" in rejected[0]
    unscheduled = convention_sample([_runs(PLAN_TEXT)], [SheetType.FLOOR_PLAN])
    assert validate_conventions(room_like, unscheduled)[0].opening_tag is not None  # nothing to check against
