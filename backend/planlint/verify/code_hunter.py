"""Code Hunter: deterministic retrieval of the clauses that may govern an
asset. Vector search over Regulation embeddings, each hit expanded with its
full ancestral chain (Chapter → Section → sub-clause).

The link graph steers it two ways, still without any LLM. The asset's linked
context — the spaces it serves, its schedule row, the notes that govern it, the
prose that describes it — joins the query, so a door into a toilet room retrieves
toilet-room clauses. And any clause the drawing itself cites for the asset ("GRAB
BARS PER ADA 604.5") is put first in the governing set: the drafter has said which
clause governs. Which constraints *apply* is still decided by the checker.
"""

from __future__ import annotations

import asyncio

from planlint.config import settings
from planlint.models import PhysicalAsset

_MAX_CONTEXT_TERMS = 12


def _query_text(asset: PhysicalAsset, terms: list[str] | None = None) -> str:
    parts = [asset.type.value.replace("_", " ")]
    parts += [parameter.value.replace("_", " ") for parameter in asset.measurements]
    parts += (terms or [])[:_MAX_CONTEXT_TERMS]
    parts.append("building code requirement")
    return " ".join(parts)


async def hunt(
    asset: PhysicalAsset,
    project_id: str,
    repo,
    embedder,
    k: int | None = None,
    context: dict | None = None,
) -> list[dict]:
    """Returns [{clause, score, cited, ancestors}]: clauses the drawing cites for
    this asset first (score 1.0), then retrieval by relevance. `context` is the
    repository's `asset_search_context` ({terms, regulation_ids})."""
    context = context or {}
    # ONNX inference is sync CPU-bound; keep it off the event loop.
    embedding = await asyncio.to_thread(
        embedder.embed_one, _query_text(asset, list(context.get("terms", [])))
    )
    hits = await repo.vector_search(project_id, embedding, k or settings.retrieval_top_k)
    cited_ids = list(context.get("regulation_ids", []))
    cited = await repo.clauses_by_ids(cited_ids) if cited_ids else []
    ranked = [(clause, 1.0, True) for clause in cited]
    seen = {clause["id"] for clause in cited}
    ranked += [(hit["clause"], hit["score"], False) for hit in hits if hit["clause"]["id"] not in seen]
    return [
        {
            "clause": clause,
            "score": score,
            "cited": is_cited,
            "ancestors": await repo.ancestors(clause["id"]),
        }
        for clause, score, is_cited in ranked
    ]
