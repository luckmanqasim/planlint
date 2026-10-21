"""A uniform-grid spatial index over boxes.

Linking asks "what is near this text?" and "what contains this point?" once per
annotation, leader endpoint and asset. On a real sheet that is thousands of runs
against thousands of segments and hundreds of assets; bucketing boxes into fixed
cells keeps each query to the handful of boxes around it instead of all-pairs.
Results are exact — the grid only prunes candidates, distances are computed as usual.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from math import floor

from planlint.ingest.vector_geometry import _box_distance
from planlint.models import BBox


class BoxIndex[T]:
    """Boxes (with a payload each) bucketed into `cell`-point grid cells."""

    def __init__(self, items: Iterable[tuple[BBox, T]], cell: float = 64.0):
        self._cell = cell
        self._items: list[tuple[BBox, T]] = list(items)
        self._grid: dict[tuple[int, int], list[int]] = {}
        for position, (box, _item) in enumerate(self._items):
            for key in self._cells(box):
                self._grid.setdefault(key, []).append(position)

    def _cells(self, box: BBox) -> Iterator[tuple[int, int]]:
        c = self._cell
        for gx in range(floor(box[0] / c), floor(box[2] / c) + 1):
            for gy in range(floor(box[1] / c), floor(box[3] / c) + 1):
                yield gx, gy

    def _candidates(self, box: BBox) -> Iterator[int]:
        seen: set[int] = set()
        for key in self._cells(box):
            for position in self._grid.get(key, ()):
                if position not in seen:
                    seen.add(position)
                    yield position

    def near(self, bbox: BBox, radius: float) -> list[tuple[float, T]]:
        """Every item within `radius` points of `bbox` (0 when overlapping), as
        (distance, item), nearest first."""
        search = (bbox[0] - radius, bbox[1] - radius, bbox[2] + radius, bbox[3] + radius)
        found: list[tuple[float, T]] = []
        for position in self._candidates(search):
            box, item = self._items[position]
            distance = _box_distance(bbox, box)
            if distance <= radius:
                found.append((distance, item))
        found.sort(key=lambda pair: pair[0])
        return found

    def containing(self, point: tuple[float, float]) -> list[T]:
        """Every item whose box contains `point` (edges inclusive)."""
        x, y = point
        out: list[T] = []
        for position in self._candidates((x, y, x, y)):
            box, item = self._items[position]
            if box[0] <= x <= box[2] and box[1] <= y <= box[3]:
                out.append(item)
        return out
