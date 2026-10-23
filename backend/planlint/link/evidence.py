"""Measurement evidence: keep every candidate value, not just the winner.

Spatial ingestion resolves each asset parameter by a strict precedence (schedule >
dimension grid > label > wall gap > …, see ARCHITECTURE §12). That precedence is
unchanged — but the values it passed over are evidence too. Recording all of them,
each tied to the printed text, schedule row or detail it came from, lets a reviewer
see exactly why a door is 36″, and lets the checker refuse a clean verdict when two
strong, grounded sources disagree about the answer (`checker._cross_check`).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping

from planlint.ingest.vector_geometry import TextLabel
from planlint.models import MeasurementEvidence, Parameter

# The measurement precedence, highest first — which source a tie goes to.
SOURCE_RANK: tuple[str, ...] = (
    "schedule", "dimension-grid", "label", "wall-gap", "raster-gap", "segment",
    "detail-grid", "detail-vlm", "elevation", "printed-area", "raster-fill", "slope-label",
)
_RANK = {source: i for i, source in enumerate(SOURCE_RANK)}
# How far a kept measurement may sit from the evidence it came from: half the step
# spatial ingestion rounds it to (lengths 0.1 in, areas 0.01 m², slopes 0.001). Any
# wider and a rival slope (1:10 beside 1:12) reads as the chosen one — and the
# checker's cross-check never sees the disagreement.
_MATCH_TOL: dict[Parameter, float] = {Parameter.AREA: 0.005, Parameter.SLOPE: 0.0005}
_LENGTH_MATCH_TOL = 0.05
STRONG_CONFIDENCE = 0.85  # below this a source is a heuristic, not a rival

# Values closer than this (or 3%, whichever is larger) agree.
_AGREE_FLOOR: dict[Parameter, float] = {Parameter.AREA: 0.25, Parameter.SLOPE: 0.005}


class EvidenceLog:
    """Collects one asset's candidate values while its measurements are resolved.

    Measurement happens before the page's annotations exist, so a value read from
    a printed label is recorded against that label and tied to its annotation when
    the log is finalized (`annotation_for`)."""

    def __init__(self) -> None:
        self._items: list[MeasurementEvidence] = []
        self._labels: list[TextLabel | None] = []

    def add(
        self,
        parameter: Parameter,
        value: float,
        source: str,
        confidence: float,
        *,
        grounded: bool = True,
        annotation_id: str | None = None,
        definition_id: str | None = None,
        detail_id: str | None = None,
        label: TextLabel | None = None,
    ) -> None:
        self._items.append(
            MeasurementEvidence(
                parameter=parameter, value=round(value, 3), source=source,
                confidence=confidence, grounded=grounded, annotation_id=annotation_id,
                definition_id=definition_id, detail_id=detail_id,
            )
        )
        self._labels.append(label)

    def extend(self, items: Iterable[MeasurementEvidence]) -> None:
        for item in items:
            self._items.append(item)
            self._labels.append(None)

    def finalize(
        self,
        measurements: Mapping[Parameter, float],
        annotation_for: Callable[[TextLabel], str | None] | None = None,
    ) -> list[MeasurementEvidence]:
        """The collected evidence, duplicates collapsed, label-read values tied to
        their annotation, and `chosen` on the best-ranked item whose value is the
        one the precedence kept."""
        resolved: list[MeasurementEvidence] = []
        for item, label in zip(self._items, self._labels):
            if label is not None and item.annotation_id is None and annotation_for is not None:
                item = item.model_copy(update={"annotation_id": annotation_for(label)})
            resolved.append(item)
        unique: dict[tuple, MeasurementEvidence] = {}
        for item in resolved:
            key = (item.parameter, item.source, item.value, item.annotation_id,
                   item.definition_id, item.detail_id)
            unique.setdefault(key, item.model_copy(update={"chosen": False}))
        out = list(unique.values())
        for parameter, measured in measurements.items():
            matching = [
                i for i, e in enumerate(out)
                if e.parameter == parameter and _is_measured(parameter, e.value, measured)
            ]
            if matching:
                best = min(matching, key=lambda i: _RANK.get(out[i].source, len(SOURCE_RANK)))
                out[best] = out[best].model_copy(update={"chosen": True})
        return out


def _is_measured(parameter: Parameter, value: float, measured: float) -> bool:
    return abs(value - measured) <= _MATCH_TOL.get(parameter, _LENGTH_MATCH_TOL) + 1e-9


def _agree(parameter: Parameter, a: float, b: float) -> bool:
    return abs(a - b) <= max(_AGREE_FLOOR.get(parameter, 1.0), 0.03 * max(abs(a), abs(b)))


def disagreements(
    evidence: Iterable[MeasurementEvidence], floor: float = STRONG_CONFIDENCE
) -> list[Parameter]:
    """Parameters where two strong, grounded sources printed different values —
    worth a reviewer's eye even when both happen to pass the same check."""
    strong: dict[Parameter, list[float]] = {}
    for e in evidence:
        if e.grounded and e.confidence >= floor:
            strong.setdefault(e.parameter, []).append(e.value)
    return [
        parameter for parameter, values in strong.items()
        if any(not _agree(parameter, a, b) for a in values for b in values)
    ]
