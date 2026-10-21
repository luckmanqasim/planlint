"""General spatial dimension reader: read the printed dimensions of one detail.

Given a crop of a single detail region and the parameters an asset needs, the VLM
cites each dimension VERBATIM — including one drawn spatially between geometry (a
tread dimension between two stair lines) that OCR/text-grid can't attribute. It
stays honest by the same seam as ingest/elevation.py, scoped tighter: a cited value
is accepted only when it is printed INSIDE THAT DETAIL'S REGION (the words whose
centre lies in it — a number printed in a neighbouring detail on the same sheet
proves nothing about this one) AND parses into the parameter's plausible range. The
model supplies the spatial association; the region's text proves the number is
printed there. It never estimates.
"""

from __future__ import annotations

import asyncio

import pymupdf
from pydantic import BaseModel, Field
from pydantic_ai import Agent, BinaryContent, ModelRetry, RunContext

from planlint.ingest.elevation import _normalize, parse_inches
from planlint.ingest.vlm import RENDER_ZOOM
from planlint.models import BBox, Parameter

# Parameter → (human label the VLM is asked for, plausible real-inch range). Ranges
# are wide (misread-only), so a non-compliant value is still read and later flagged.
_PARAM_INFO: dict[Parameter, tuple[str, tuple[float, float]]] = {
    Parameter.RISER_HEIGHT: ("riser height", (2.0, 14.0)),
    Parameter.TREAD_DEPTH: ("tread depth", (5.0, 24.0)),
    Parameter.CLEAR_WIDTH: ("clear width", (8.0, 60.0)),
    Parameter.OPENING_HEIGHT: ("opening height", (48.0, 144.0)),
    Parameter.THRESHOLD_HEIGHT: ("threshold height", (0.0, 6.0)),
    Parameter.LANDING_LENGTH: ("landing length", (24.0, 240.0)),
    Parameter.MANEUVERING_CLEARANCE: ("maneuvering clearance", (6.0, 96.0)),
}


class RegionDims(BaseModel):
    # param label (exactly as asked) → dimension printed in the detail, verbatim
    measurements: dict[str, str] = Field(default_factory=dict)


def region_text(page, region: BBox) -> str:
    """The words printed inside one detail's region — the only text a dimension
    cited for that detail may be grounded against. Sync (PyMuPDF); offload it."""
    x0, y0, x1, y1 = region
    return " ".join(
        w[4]
        for w in page.get_text("words")
        if x0 <= (w[0] + w[2]) / 2 <= x1 and y0 <= (w[1] + w[3]) / 2 <= y1
    )


def _render_region(page, region: BBox) -> bytes:
    return page.get_pixmap(
        matrix=pymupdf.Matrix(RENDER_ZOOM, RENDER_ZOOM), clip=pymupdf.Rect(region)
    ).tobytes("png")


def build_region_agent(model, wanted_labels: list[str], label_to_param: dict) -> Agent:
    """Region agent; deps carry the region's own printed text so the validator can
    reject any cited dimension this detail does not actually print."""
    listing = ", ".join(wanted_labels)
    instructions = (
        "You are shown a crop of ONE architectural detail (a section, elevation, or "
        "plan detail). Read ONLY the printed dimensions for these quantities, using "
        "the drawing's spatial layout to decide which number labels which quantity: "
        f"{listing}.\n"
        "Return a mapping from the quantity name (exactly as listed) to the dimension "
        "printed for it, copied VERBATIM (e.g. '7 1/4\"', \"2'-8\\\"\"). Omit any "
        "quantity whose dimension is not printed in this detail. Never estimate or "
        "compute a value."
    )
    agent = Agent(
        model,
        output_type=RegionDims,
        deps_type=str,
        instructions=instructions,
        model_settings={"temperature": 0.0},
        retries=2,
    )

    @agent.output_validator
    async def verify(ctx: RunContext[str], output: RegionDims) -> RegionDims:
        layer = _normalize(ctx.deps)
        problems: list[str] = []
        for name, text in output.measurements.items():
            param = label_to_param.get(name)
            if param is None:
                continue  # a quantity we didn't ask for — ignored, not an error
            if _normalize(text) and _normalize(text) not in layer:
                problems.append(
                    f"{name}={text!r} is not printed in this detail — cite only "
                    "dimensions drawn inside it"
                )
                continue
            value = parse_inches(text)
            lo, hi = _PARAM_INFO[param][1]
            if value is None or not (lo <= value <= hi):
                problems.append(f"{name}={text!r} is not a plausible {name}")
        if problems:
            raise ModelRetry("Correct these dimensions:\n" + "\n".join(problems))
        return output

    return agent


async def read_region(
    page, region: BBox, want: set[Parameter], model
) -> dict[Parameter, float]:
    """Grounded measurements read from a single detail's region. A value is returned
    only when the VLM cited it, it is printed inside the region, and it parses into
    the parameter's plausible range — otherwise omitted (→ NEEDS_REVIEW), never
    guessed."""
    wanted = [(_PARAM_INFO[p][0], p) for p in want if p in _PARAM_INFO]
    if not wanted:
        return {}
    label_to_param = {label: param for label, param in wanted}
    text = await asyncio.to_thread(region_text, page, region)
    png = await asyncio.to_thread(_render_region, page, region)
    agent = build_region_agent(model, [label for label, _ in wanted], label_to_param)
    result = await agent.run(
        [
            "Read the printed dimensions in this detail.",
            BinaryContent(data=png, media_type="image/png"),
        ],
        deps=text,
    )
    out: dict[Parameter, float] = {}
    for name, cited in result.output.measurements.items():
        param = label_to_param.get(name)
        if param is None:
            continue
        value = parse_inches(cited)
        lo, hi = _PARAM_INFO[param][1]
        if value is not None and lo <= value <= hi:
            out[param] = round(value, 2)
    return out
