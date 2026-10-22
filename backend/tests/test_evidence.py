"""Measurement evidence: every source that produced a value is kept; the value the
existing precedence selected is marked `chosen`; strong sources that disagree are
surfaced (the checker's cross-source rule and the reviewer both read this)."""

from __future__ import annotations

from planlint.link.evidence import EvidenceLog, disagreements
from planlint.models import MeasurementEvidence, Parameter

CW, OH, AREA, SLOPE = Parameter.CLEAR_WIDTH, Parameter.OPENING_HEIGHT, Parameter.AREA, Parameter.SLOPE


def test_finalize_marks_the_value_precedence_kept():
    log = EvidenceLog()
    log.add(CW, 36.0, "label", 0.95, annotation_id="ann-1")
    log.add(CW, 36.0, "wall-gap", 0.95)
    log.add(CW, 34.0, "dimension-grid", 0.95, annotation_id="ann-2")
    out = log.finalize({CW: 34.0})  # the grid outranked the label in spatial
    assert [(e.source, e.value, e.chosen) for e in out] == [
        ("label", 36.0, False), ("wall-gap", 36.0, False), ("dimension-grid", 34.0, True),
    ]
    assert out[2].annotation_id == "ann-2"


def test_equal_value_from_a_lower_source_is_not_chosen():
    log = EvidenceLog()
    log.add(CW, 36.0, "segment", 0.6)
    log.add(CW, 36.0, "label", 0.95)
    assert {e.source: e.chosen for e in log.finalize({CW: 36.0})} == {"segment": False, "label": True}


def test_repeated_readings_collapse():
    log = EvidenceLog()
    log.add(CW, 36.0, "label", 0.95, annotation_id="a")
    log.add(CW, 36.0, "label", 0.95, annotation_id="a")
    assert len(log.finalize({CW: 36.0})) == 1


def test_evidence_for_an_unmeasured_parameter_stays_unchosen():
    log = EvidenceLog()
    log.add(OH, 84.0, "schedule", 0.95, definition_id="def-1")
    assert [(e.parameter, e.chosen) for e in log.finalize({CW: 36.0})] == [(OH, False)]


def test_a_rival_slope_is_never_taken_for_the_chosen_reading():
    # 1:12 (0.083) and 1:10 (0.1) sit closer than a length's rounding slack. Marking the
    # better-ranked 1:10 chosen would hide it from the checker's cross-check.
    log = EvidenceLog()
    log.add(SLOPE, 1 / 12, "slope-label", 0.9)
    log.add(SLOPE, 0.1, "elevation", 0.9)
    assert {e.source: e.chosen for e in log.finalize({SLOPE: round(1 / 12, 3)})} == {
        "slope-label": True, "elevation": False,
    }


def test_a_measurement_rounded_by_ingestion_still_finds_its_evidence():
    # spatial keeps widths to 0.1 in and areas to 0.01 m²; evidence keeps 3 decimals
    log = EvidenceLog()
    log.add(CW, 35.95, "wall-gap", 0.95)
    log.add(AREA, 12.344, "dimension-grid", 0.9)
    assert all(e.chosen for e in log.finalize({CW: round(35.95, 1), AREA: round(12.344, 2)}))


def _ev(param, value, source, confidence=0.95, chosen=False, grounded=True):
    return MeasurementEvidence(parameter=param, value=value, source=source,
                               confidence=confidence, chosen=chosen, grounded=grounded)


def test_disagreements_flag_strong_conflicts_only():
    assert disagreements([
        _ev(CW, 36.0, "schedule", chosen=True),
        _ev(CW, 30.0, "dimension-grid"),
    ]) == [CW]
    assert disagreements([
        _ev(CW, 36.0, "schedule", chosen=True),
        _ev(CW, 30.0, "segment", confidence=0.6),  # a weak heuristic is not a conflict
        _ev(CW, 30.0, "label", grounded=False),  # nor is an ungrounded reading
        _ev(AREA, 12.0, "printed-area", 0.9, chosen=True),
        _ev(AREA, 12.2, "dimension-grid", 0.9),  # within tolerance
    ]) == []


def test_label_evidence_resolves_to_its_annotation():
    # measured before the page's annotations exist; tied to them at finalize
    from planlint.ingest.vector_geometry import TextLabel

    label = TextLabel(text='36"', bbox=(1.0, 2.0, 3.0, 4.0))
    log = EvidenceLog()
    log.add(CW, 36.0, "label", 0.95, label=label)
    log.add(CW, 36.0, "wall-gap", 0.95)
    out = log.finalize({CW: 36.0}, annotation_for=lambda lbl: "ann-7" if lbl == label else None)
    assert [(e.source, e.annotation_id, e.chosen) for e in out] == [
        ("label", "ann-7", True), ("wall-gap", None, False),
    ]
