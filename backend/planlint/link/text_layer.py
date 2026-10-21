"""Text runs: the raw material of the link graph — every line of printed text on a
page, with the font size and block grouping that role classification keys off.

Line-level, from the same PyMuPDF text dict `vector_geometry.extract_primitives`
reads, and joined identically, so an annotation can be matched back to the exact
label that measured an asset. A page with no text layer (a scan) gets its runs from
OCR instead, via `runs_from_labels`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from planlint.ingest.vector_geometry import TextLabel
from planlint.models import BBox


@dataclass(frozen=True)
class TextRun:
    """One line of printed text. `block`/`line` are PyMuPDF's grouping (a drafted
    multi-line note usually shares a block); `font_size` is the line's largest span."""

    text: str
    bbox: BBox
    font_size: float
    block: int
    line: int
    source: str = "text-layer"


def extract_text_runs(page) -> list[TextRun]:
    """Every non-blank text line on a vector/text-layer page. Sync (PyMuPDF)."""
    runs: list[TextRun] = []
    for block_index, block in enumerate(page.get_text("dict")["blocks"]):
        for line_index, line in enumerate(block.get("lines", [])):
            spans = line["spans"]
            text = "".join(span["text"] for span in spans).strip()
            if not text:
                continue
            x0, y0, x1, y1 = line["bbox"]
            runs.append(
                TextRun(
                    text=text,
                    bbox=(x0, y0, x1, y1),
                    font_size=round(max(span["size"] for span in spans), 2),
                    block=block.get("number", block_index),
                    line=line_index,
                )
            )
    return runs


def runs_from_labels(labels: Sequence[TextLabel], source: str = "ocr") -> list[TextRun]:
    """OCR'd labels as runs. OCR has no font metrics, so the box height stands in
    for the font size, and no grouping, so each label is its own block."""
    return [
        TextRun(
            text=label.text,
            bbox=label.bbox,
            font_size=round(label.bbox[3] - label.bbox[1], 2),
            block=index,
            line=0,
            source=source,
        )
        for index, label in enumerate(labels)
    ]
