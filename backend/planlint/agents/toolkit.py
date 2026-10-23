"""The agents' toolkit: read-only, project-scoped views of the drawing set.

`SetTools` is an agent run's deps. Each tool returns a compact view of one part of
the graph — an asset with its evidence, verdicts and links, a piece of drawing text,
a clause, a definition, a drawing view (a section, a detail) with what it applies to,
search hits — and records the call: which nodes the agent
has now seen (citations must come from these), the text it read (any magnitude the
agent states must appear in it), and, per asset, the verdicts it may speak to.

A node is opened only after its project is checked: an id a model guessed, or one
carried over from another project, reads as "not in this project" — never as data.
Tools never write.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from pydantic_ai import RunContext

from planlint.agents.grounding import allowed_claims
from planlint.link.evidence import disagreements
from planlint.models import MeasurementEvidence, Parameter, VerdictType

NOT_IN_PROJECT = {"error": "not in this project"}
_MAX_LINKS = 40
_MAX_CLAUSE_TEXT = 1500
_MAX_TEXT = 200


@dataclass
class ToolCall:
    tool: str
    args: dict[str, Any]
    summary: str
    seen: list[str]


@dataclass
class Recorder:
    """Everything an agent run looked at, keyed by tool call id in call order."""

    calls: dict[str, ToolCall] = field(default_factory=dict)
    seen: set[str] = field(default_factory=set)
    corpus: list[str] = field(default_factory=list)
    verdicts: dict[str, set[VerdictType]] = field(default_factory=dict)
    labels: dict[str, str] = field(default_factory=dict)  # opened asset id → its label

    def record(self, call_id: str | None, tool: str, args: Mapping[str, Any], summary: str,
               seen: Iterable[str] = (), texts: Iterable[str | None] = ()) -> None:
        ids = list(dict.fromkeys(i for i in seen if i))
        self.calls[call_id or f"call-{len(self.calls) + 1}"] = ToolCall(tool, dict(args), summary, ids)
        self.seen.update(ids)
        self.corpus.extend(text for text in texts if text)


def measure_text(parameter: str, value: float | None) -> str | None:
    """A measurement in words a reader (and the number grounding) understands."""
    if value is None:
        return None
    if parameter == Parameter.AREA.value:
        return f"{value:g} m²"
    if parameter == Parameter.SLOPE.value:
        return f"{value * 100:.1f}%"
    return f"{value:g} in"


def verdict_measure(measured: float | None, required: str | None) -> str | None:
    """A verdict's measured value with its unit, which the checker states only in
    `required` (inches for lengths, m² for areas; a slope verdict carries none)."""
    if measured is None:
        return None
    return f"{measured:g} m²" if required and "m²" in required else f"{measured:g} in"


def _reading(value: float | None, unit: str | None) -> str | None:
    if value is None:
        return None
    if unit == "in":
        return f"{value:g} in"
    if unit in ("m2", "ft2"):
        return f"{value:g} {'m²' if unit == 'm2' else 'ft²'}"
    if unit == "ratio":
        return f"{value * 100:.1f}%"
    return f"{value:g}"


def _link_view(link: Mapping[str, Any]) -> dict[str, Any]:
    node = link["node"]
    return {
        "kind": link["kind"], "direction": link["direction"], "method": link["method"],
        "id": node["id"], "label": node["label"], "title": (node.get("title") or "")[:120],
    }


@dataclass
class SetTools:
    """An agent run's deps: the graph, the project it may read, and the recorder."""

    repo: Any
    project_id: str
    embedder: Any = None
    recorder: Recorder = field(default_factory=Recorder)

    async def _in_project(self, node_id: str) -> bool:
        projects = await self.repo.node_projects([node_id])
        return projects.get(node_id) == self.project_id

    async def _refuse(self, call_id: str | None, tool: str, args: dict[str, Any]) -> dict[str, str]:
        self.recorder.record(call_id, tool, args, NOT_IN_PROJECT["error"])
        return dict(NOT_IN_PROJECT)

    async def search_set(self, query: str, limit: int = 8, *, call_id: str | None = None) -> dict:
        limit = max(1, min(limit, 12))
        embedding = (
            await asyncio.to_thread(self.embedder.embed_one, query) if self.embedder is not None else None
        )
        hits = await self.repo.search(self.project_id, query, embedding, limit)
        view = [
            {"id": h["id"], "label": h["label"], "kind": h.get("subtitle") or h["label"],
             "title": (h.get("title") or "")[:120], "snippet": (h.get("snippet") or "")[:200],
             "via": h.get("via", [])}
            for h in hits
        ]
        self.recorder.record(
            call_id, "search_set", {"query": query, "limit": limit},
            f"{len(view)} match(es) for “{query}”",
            seen=[h["id"] for h in view], texts=[t for h in view for t in (h["title"], h["snippet"])],
        )
        return {"hits": view}

    async def open_asset(self, asset_id: str, *, call_id: str | None = None) -> dict:
        args = {"asset_id": asset_id}
        if not await self._in_project(asset_id):
            return await self._refuse(call_id, "open_asset", args)
        context = await self.repo.asset_context(asset_id)
        if context is None:
            return await self._refuse(call_id, "open_asset", args)
        verdicts = await self.repo.asset_verdicts(asset_id)
        asset = context["asset"]
        evidence = [
            {
                "parameter": e["parameter"], "value": measure_text(e["parameter"], e["value"]),
                "source": e["source"], "chosen": e.get("chosen", False),
                "grounded": e.get("grounded", True), "confidence": e.get("confidence"),
                "from": ({"id": e["node"]["id"], "title": e["node"].get("title")} if e.get("node") else None),
            }
            for e in context["evidence"]
        ]
        conflicts = disagreements(
            [MeasurementEvidence.model_validate({k: v for k, v in e.items() if k != "node"})
             for e in context["evidence"]]
        )
        verdict_view = [
            {"verdict": v["verdict"], "clause": v["clause_id"], "regulation_id": v["regulation_id"],
             "measured": verdict_measure(v.get("measured"), v.get("required")),
             "required": v.get("required"), "reason": v.get("reason")}
            for v in verdicts
        ]
        links = [_link_view(lk) for lk in context["links"][:_MAX_LINKS]]
        details = [{"id": d["node"]["id"], "title": d["node"].get("title"), "kind": d["kind"],
                    "depth": d["depth"], "why": d.get("rationale") or ""} for d in context["details"]]
        references = [{"id": r["node"]["id"], "title": r["node"].get("title"), "kind": r["kind"],
                       "detail_num": r.get("detail_num")} for r in context["references"]]
        citations = [{"id": c["node"]["id"], "title": c["node"].get("title")} for c in context["citations"]]
        measurements = {k: measure_text(k, v) for k, v in (asset.get("measurements") or {}).items()}
        view = {
            "id": asset["id"], "type": asset["type"], "label": asset.get("label") or "",
            "sheet": asset.get("sheet_number"), "grid": asset.get("grid_ref"),
            "measurements": measurements, "evidence": evidence, "verdicts": verdict_view,
            "disagreements": [p.value for p in conflicts], "links": links, "details": details,
            "references": references, "citations": citations,
        }
        self.recorder.verdicts[asset_id] = allowed_claims(verdicts)
        self.recorder.labels[asset_id] = asset.get("label") or ""
        label = asset.get("label") or asset["type"]
        self.recorder.record(
            call_id, "open_asset", args,
            f"{asset['type']} {label}: {len(evidence)} reading(s), {len(verdict_view)} verdict(s), "
            f"{len(links)} link(s)",
            seen=[asset_id]
            + [e["from"]["id"] for e in evidence if e["from"]]
            + [lk["id"] for lk in links] + [d["id"] for d in details]
            + [r["id"] for r in references] + [c["id"] for c in citations]
            + [v["regulation_id"] for v in verdict_view],
            texts=[label, *measurements.values()]
            + [t for e in evidence for t in (e["value"], (e["from"] or {}).get("title"))]
            + [t for v in verdict_view for t in (v["measured"], v["required"], v["reason"])]
            + [lk["title"] for lk in links] + [d["why"] for d in details],
        )
        return view

    async def open_view(self, detail_id: str, *, call_id: str | None = None) -> dict:
        args = {"detail_id": detail_id}
        if not await self._in_project(detail_id):
            return await self._refuse(call_id, "open_view", args)
        context = await self.repo.detail_context(detail_id)
        if context is None:
            return await self._refuse(call_id, "open_view", args)
        detail = context["detail"]

        def views(nodes) -> list[dict]:
            return [{"id": n["id"], "title": (n.get("title") or "")[:120], "kind": n.get("subtitle")} for n in nodes]

        applies = [
            {"id": e["node"]["id"], "title": (e["node"].get("title") or "")[:120],
             "kind": e["node"].get("subtitle"), "depth": e["depth"], "why": e.get("rationale") or ""}
            for e in context["elements"][:_MAX_LINKS]
        ]
        named_by = [{"id": r["node"]["id"], "text": (r["node"].get("title") or "")[:120]}
                    for r in context["references"][:_MAX_LINKS]]
        notes = [{"id": n["id"], "text": (n.get("title") or "")[:_MAX_TEXT]} for n in context["notes"][:_MAX_LINKS]]
        view = {
            "id": detail["id"], "view": f"{detail['number']}/{detail['sheet_number']}",
            "title": detail.get("title") or "", "kind": detail.get("kind"), "sheet": detail["sheet_number"],
            "scale": detail.get("scale") or None, "applies_to": applies, "named_by": named_by,
            "calls": views(context["calls"]), "called_from": views(context["called_from"]),
            "notes": notes, "text_count": context["text_count"],
        }
        self.recorder.record(
            call_id, "open_view", args,
            f"{view['view']} {view['title']}: applies to {len(applies)} element(s), {len(notes)} note(s)".strip(),
            seen=[detail["id"], *(a["id"] for a in applies), *(r["id"] for r in named_by),
                  *(v["id"] for v in view["calls"] + view["called_from"]), *(n["id"] for n in notes)],
            texts=[view["title"], view["scale"], *(a["title"] for a in applies), *(a["why"] for a in applies),
                   *(n["text"] for n in notes), *(v["title"] for v in view["calls"] + view["called_from"])],
        )
        return view

    async def open_text(self, annotation_id: str, *, call_id: str | None = None) -> dict:
        args = {"annotation_id": annotation_id}
        if not await self._in_project(annotation_id):
            return await self._refuse(call_id, "open_text", args)
        context = await self.repo.annotation_context(annotation_id)
        if context is None:
            return await self._refuse(call_id, "open_text", args)
        ann = context["annotation"]
        links = [_link_view(lk) for lk in context["links"][:_MAX_LINKS]]
        value = _reading(ann.get("value"), ann.get("unit"))
        view = {
            "id": ann["id"], "text": ann["text"], "role": ann["role"], "sheet": ann.get("sheet_number"),
            "value": value, "key": ann.get("key"), "citations": ann.get("citations") or [], "links": links,
        }
        self.recorder.record(
            call_id, "open_text", args, f"{ann['role']} “{ann['text'][:60]}”: {len(links)} link(s)",
            seen=[ann["id"], *(lk["id"] for lk in links)],
            texts=[ann["text"], value, *(lk["title"] for lk in links)],
        )
        return view

    async def open_clause(self, regulation_id: str, *, call_id: str | None = None) -> dict:
        args = {"regulation_id": regulation_id}
        if not await self._in_project(regulation_id):
            return await self._refuse(call_id, "open_clause", args)
        found = await self.repo.clauses_by_ids([regulation_id])
        if not found:
            return await self._refuse(call_id, "open_clause", args)
        clause = found[0]
        ancestors = await self.repo.ancestors(regulation_id)
        text = (clause.get("text") or "")[:_MAX_CLAUSE_TEXT]
        view = {
            "id": clause["id"], "clause_id": clause["clause_id"], "title": clause.get("title") or "",
            "hierarchy": clause.get("hierarchy_path") or "", "text": text,
            "ancestors": [{"id": a["id"], "clause_id": a["clause_id"], "title": a.get("title") or ""}
                          for a in ancestors],
        }
        self.recorder.record(
            call_id, "open_clause", args, f"clause {clause['clause_id']} {view['title']}".strip(),
            seen=[clause["id"], *(a["id"] for a in view["ancestors"])],
            texts=[text, view["title"], *(a["title"] for a in view["ancestors"])],
        )
        return view

    async def open_definition(self, definition_id: str, *, call_id: str | None = None) -> dict:
        args = {"definition_id": definition_id}
        if not await self._in_project(definition_id):
            return await self._refuse(call_id, "open_definition", args)
        context = await self.repo.definition_context(definition_id)
        if context is None:
            return await self._refuse(call_id, "open_definition", args)
        definition = context["definition"]
        links = [_link_view(lk) for lk in context["links"][:_MAX_LINKS]]
        fields = definition.get("fields") or {}
        view = {
            "id": definition["id"], "kind": definition.get("kind"), "key": definition.get("key"),
            "title": definition.get("title") or "", "text": definition.get("text") or "",
            "fields": fields, "applies_to": definition.get("applies_to") or [], "links": links,
        }
        self.recorder.record(
            call_id, "open_definition", args, f"{view['title'] or definition_id}: {len(links)} link(s)",
            seen=[definition["id"], *(lk["id"] for lk in links)],
            texts=[view["title"], view["text"], *fields.values(), *(lk["title"] for lk in links)],
        )
        return view


# ------------------------------------------------- the tools as agents see them


async def search_set(ctx: RunContext[SetTools], query: str, limit: int = 8) -> dict:
    """Search the whole drawing set — elements, drawing text, schedule rows and notes,
    sheets and code clauses — by words or by meaning. Returns hits with their ids."""
    return await ctx.deps.search_set(query, limit, call_id=ctx.tool_call_id)


async def open_asset(ctx: RunContext[SetTools], asset_id: str) -> dict:
    """Open one element (door, room, stair…): its measurements and every reading
    behind them (which one the checker used), the checker's verdicts with their
    reasons, and everything linked to it (text, schedule row, notes, spaces, details,
    cited clauses)."""
    return await ctx.deps.open_asset(asset_id, call_id=ctx.tool_call_id)


async def open_view(ctx: RunContext[SetTools], detail_id: str) -> dict:
    """Open one drawing view — a section, elevation, enlarged plan or detail — by its
    node id (an element's `details` lists the views that show it): what it is and its
    scale, the elements it applies to and why, the callouts that name it, the views it
    calls out and is called out from, and the notes printed inside it."""
    return await ctx.deps.open_view(detail_id, call_id=ctx.tool_call_id)


async def open_text(ctx: RunContext[SetTools], annotation_id: str) -> dict:
    """Open one piece of drawing text: what it says, its role, the value it reads as,
    and what it links to."""
    return await ctx.deps.open_text(annotation_id, call_id=ctx.tool_call_id)


async def open_clause(ctx: RunContext[SetTools], regulation_id: str) -> dict:
    """Open one code clause by its node id: its text and the sections above it."""
    return await ctx.deps.open_clause(regulation_id, call_id=ctx.tool_call_id)


async def open_definition(ctx: RunContext[SetTools], definition_id: str) -> dict:
    """Open one schedule row, keynote, general note or spec: every column/field and
    what it is linked to."""
    return await ctx.deps.open_definition(definition_id, call_id=ctx.tool_call_id)


SET_TOOLS = [search_set, open_asset, open_text, open_clause, open_definition, open_view]
