"""BoxIndex: a uniform-grid spatial index, so linking stays near-linear on dense
sheets (thousands of text lines × thousands of segments) instead of all-pairs."""

from __future__ import annotations

import random

from planlint.ingest.vector_geometry import _box_distance
from planlint.link.box_index import BoxIndex


def _random_boxes(rng, n):
    boxes = []
    for i in range(n):
        x, y = rng.uniform(0, 2000), rng.uniform(0, 1400)
        boxes.append(((x, y, x + rng.uniform(1, 120), y + rng.uniform(1, 80)), i))
    return boxes


def test_box_index_matches_brute_force():
    rng = random.Random(7)
    boxes = _random_boxes(rng, 500)
    index = BoxIndex(boxes, cell=64.0)
    for _ in range(50):
        x, y = rng.uniform(0, 2000), rng.uniform(0, 1400)
        query = (x, y, x + rng.uniform(0, 30), y + rng.uniform(0, 30))
        radius = rng.uniform(0, 150)
        want = sorted(
            (round(_box_distance(query, b), 6), i)
            for b, i in boxes
            if _box_distance(query, b) <= radius
        )
        got = sorted((round(d, 6), i) for d, i in index.near(query, radius))
        assert got == want


def test_near_is_sorted_nearest_first():
    index = BoxIndex([((100, 0, 110, 10), "far"), ((12, 0, 20, 10), "near"), ((0, 0, 10, 10), "on")])
    assert [item for _d, item in index.near((0, 0, 10, 10), 200)] == ["on", "near", "far"]


def test_containing_point():
    index = BoxIndex([((0, 0, 10, 10), "a"), ((5, 5, 20, 20), "b"), ((30, 30, 40, 40), "c")])
    assert sorted(index.containing((7, 7))) == ["a", "b"]
    assert index.containing((25, 25)) == []
