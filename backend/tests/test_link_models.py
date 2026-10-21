"""Link-graph models: the closed sets that are interpolated into Cypher must stay
safe identifiers, and the shapes that round-trip through the graph must revalidate."""

from __future__ import annotations

import re
import typing

import pytest
from pydantic import ValidationError

from planlint.models import (
    Annotation,
    AnnotationRole,
    Link,
    LinkKind,
    LinkMethod,
    NodeLabel,
    Parameter,
    PhysicalAsset,
)


def test_link_kinds_are_safe_cypher_identifiers():
    # Relationship types and node labels can't be Cypher parameters, so the
    # repository interpolates them — only these closed sets may ever reach a query.
    assert all(re.fullmatch(r"[A-Z_]+", kind.value) for kind in LinkKind)
    assert all(re.fullmatch(r"[A-Za-z]+", label) for label in typing.get_args(NodeLabel))


def test_link_rejects_a_label_outside_the_closed_set():
    with pytest.raises(ValidationError):
        Link(
            source_id="ann-1", source_label="Sheet) DETACH DELETE (n",
            target_id="asset-1", target_label="PhysicalAsset",
            kind=LinkKind.ANNOTATES, method=LinkMethod.PROXIMITY,
        )


def test_annotation_defaults_to_an_unclassified_rule_read():
    ann = Annotation(page_number=0, text="HELLO", bbox=(0, 0, 1, 1))
    assert ann.role is AnnotationRole.OTHER
    assert ann.role_source == "rule"
    assert ann.id.startswith("ann-")


def test_asset_row_with_evidence_revalidates():
    # run_verification rebuilds assets from graph rows (evidence decoded from JSON).
    asset = PhysicalAsset.model_validate(
        {
            "type": "door", "label": "D4", "bbox": [0, 0, 10, 10],
            "measurements": {"clear_width": 36.0},
            "evidence": [
                {"parameter": "clear_width", "value": 36.0, "source": "schedule",
                 "confidence": 0.95, "chosen": True, "definition_id": "def-1"},
                {"parameter": "clear_width", "value": 30.0, "source": "dimension-grid",
                 "confidence": 0.95, "annotation_id": "ann-9"},
            ],
            "grid_ref": "B-C/1-2",
        }
    )
    assert [(e.parameter, e.value, e.chosen) for e in asset.evidence] == [
        (Parameter.CLEAR_WIDTH, 36.0, True),
        (Parameter.CLEAR_WIDTH, 30.0, False),
    ]
    assert asset.grid_ref == "B-C/1-2"
