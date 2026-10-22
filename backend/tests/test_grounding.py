"""Deterministic checks behind every agent's output validator: an agent may cite only
what it opened, may not claim a verdict the checker didn't reach, and may not state a
magnitude that nothing it opened contains."""

from __future__ import annotations

from planlint.agents.grounding import (
    allowed_claims,
    quantities,
    ungrounded_numbers,
    unseen,
    verdict_claims,
)
from planlint.models import VerdictType as V


def test_unseen_lists_citations_never_opened():
    assert unseen(["a", "b", "a"], {"a"}) == ["b"]
    assert unseen([], {"a"}) == []


def test_verdict_claims_read_negation():
    assert verdict_claims("D4 does not comply with 404.2.3") == {V.VIOLATES}
    assert verdict_claims("D2 doesn't meet the 32 in minimum") == {V.VIOLATES}
    assert verdict_claims("The opening is non-compliant") == {V.VIOLATES}
    assert verdict_claims("D1 complies with 404.2.3") == {V.COMPLIES_WITH}
    assert verdict_claims("It was held for review because sources disagree") == {V.NEEDS_REVIEW}
    assert verdict_claims("Each door is checked for compliance with 404") == set()


def test_allowed_claims_include_what_the_checker_said():
    review = {"verdict": "NEEDS_REVIEW",
              "reason": "Sources disagree on clear width: schedule 36 in (complies) vs label 30 in (violates)"}
    assert allowed_claims([review]) == {V.NEEDS_REVIEW, V.COMPLIES_WITH, V.VIOLATES}
    fail = {"verdict": "VIOLATES", "reason": "clear_width is 30 inches, code requires 32 inches minimum"}
    assert allowed_claims([fail]) == {V.VIOLATES}


def test_quantities_read_drawing_notations():
    kinds = [(q.kind, round(q.value, 3)) for q in quantities("2'-6\" door, 36\", 32 inches, 815 mm")]
    assert kinds == [("length", 30.0), ("length", 36.0), ("length", 32.0), ("length", round(815 / 25.4, 3))]
    assert [(q.kind, round(q.value, 4)) for q in quantities("1:12 or 8.3% over 11.5 m²")] == [
        ("slope", 0.0833), ("slope", 0.083), ("area", 11.5)
    ]
    assert quantities("clause 404.2.3 for door D4 on sheet A1.1, 2 doors") == []


def test_numbers_ground_across_notations():
    assert ungrounded_numbers('It is 2\'-6" wide.', ["clear width 30 in"]) == []
    assert ungrounded_numbers("It needs 815 mm.", ["32 inches (815 mm) minimum"]) == []
    assert ungrounded_numbers("The ramp runs at 1:12.", ["slope 8.3%"]) == []
    assert ungrounded_numbers('It is 34" wide.', ["30 in", "36 in"]) == ['34"']
    assert ungrounded_numbers("See 404.2.3 for door D4.", []) == []


def test_sizes_and_scales_read_as_printed():
    assert [q.value for q in quantities("SIZE: 3'-0\"x7'-0\"")] == [36.0, 84.0]
    assert [q.value for q in quantities("SCALE: 1/4\" = 1'-0\"")] == [12.0]
    assert quantities("there are 2 in the corridor; D4's frame") == []
