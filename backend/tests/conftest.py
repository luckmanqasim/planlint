"""Shared fakes: an in-memory GraphRepository twin and a deterministic
embedder, so the whole verification loop runs in CI with zero API calls
and no database."""

from __future__ import annotations

import hashlib
import json
import math

import pytest
from pydantic_ai import models

from planlint.graph.repository import VIEW_NOTE_ROLES, fuse_ranked, node_ref, view_context
from planlint.models import CheckResult, Constraint, PhysicalAsset, RegulationClause

models.ALLOW_MODEL_REQUESTS = False  # no test may ever hit a real LLM


class FakeEmbedder:
    """Deterministic bag-of-words embeddings (384-dim, unit norm): cosine
    similarity approximates token overlap, so retrieval ranking is
    *meaningful* in tests — 'door clear width' really lands near the
    door-width clause."""

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self.embed_one(t) for t in texts]

    def embed_one(self, text: str) -> list[float]:
        values = [0.0] * 384
        for token in text.lower().split():
            token = token.strip(".,;:()\"'")
            if not token:
                continue
            digest = hashlib.sha256(token.encode()).digest()
            values[int.from_bytes(digest[:4], "big") % 384] += 1.0
        norm = math.sqrt(sum(v * v for v in values)) or 1.0
        return [v / norm for v in values]


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


class FakeRepository:
    """In-memory twin of GraphRepository (the subset the pipeline uses)."""

    def __init__(self):
        self.documents: dict[str, dict] = {}
        self.sheets: dict[str, dict] = {}
        self.assets: dict[str, dict] = {}  # id -> row dict (incl. sheet_id)
        self.clauses: dict[str, dict] = {}  # id -> clause dict (+embedding, +project_id)
        self.parents: dict[str, str] = {}  # child clause node id -> parent node id
        self.constraints: dict[str, list[Constraint]] = {}
        self.extracted: set[str] = set()
        self.verdicts: list[dict] = []
        self.references: list[dict] = []
        self.spec_links: list[dict] = []
        self.details: list[dict] = []
        self.detail_links: list[dict] = []
        self.see_also: list[tuple[str, str]] = []  # (view id, the view id it calls out)
        # link graph
        self.annotations: dict[str, dict] = {}
        self.definitions: dict[str, dict] = {}
        self.specs: dict[str, dict] = {}  # spec id -> row (specs are definitions too)
        self.links: dict[tuple[str, str, str], dict] = {}  # (source, target, kind) -> link
        self.agent_runs: dict[str, dict] = {}
        self.explained: list[dict] = []  # {asset_id, agent_run_id, verification_run}

    # -- documents
    async def get_documents(self, project_id: str) -> list[dict]:
        return [d for d in self.documents.values() if d["project_id"] == project_id]

    async def mark_ingested(self, document_id: str, pdf_type: str | None = None) -> None:
        self.documents[document_id]["ingested"] = True

    async def set_document_conventions(self, document_id, conventions, agent_run_id) -> None:
        document = self.documents[document_id]
        for key, value in (("conventions", json.dumps(conventions) if conventions is not None else None),
                           ("conventions_run", agent_run_id)):
            if value is None:
                document.pop(key, None)  # Neo4j drops a property set to null
            else:
                document[key] = value

    # -- sheets / assets
    async def create_sheet(self, sheet_id, document_id, page_number, width, height,
                           scale_text, scale_in_per_point, sheet_number=None, title=None) -> None:
        self.sheets[sheet_id] = {
            "id": sheet_id, "document_id": document_id, "page_number": page_number,
            "width": width, "height": height, "scale_text": scale_text,
            "scale_in_per_point": scale_in_per_point,
            "sheet_number": sheet_number, "title": title,
        }

    async def get_sheet(self, sheet_id):
        return self.sheets.get(sheet_id)

    async def save_references(self, document_id, references) -> None:
        by_number = {
            s["sheet_number"]: s["id"]
            for s in self.sheets.values()
            if s.get("document_id") == document_id and s.get("sheet_number")
        }
        for r in references:
            if not r.source_asset_id:
                continue
            target_id = by_number.get(r.target_sheet_number)
            src_sheet = self.assets.get(r.source_asset_id, {}).get("sheet_id")
            if target_id is None or target_id == src_sheet:
                continue
            self.references.append(
                {
                    "source_asset_id": r.source_asset_id,
                    "target_sheet_id": target_id,
                    "target_sheet_number": r.target_sheet_number,
                    "kind": r.kind,
                    "detail_num": r.detail_num,
                    "confidence": r.confidence,
                }
            )

    async def upsert_assets(self, sheet_id: str, assets: list[PhysicalAsset]) -> None:
        for asset in assets:
            row = asset.model_dump(mode="json")
            row["measurements"] = {k.value: v for k, v in asset.measurements.items()}
            row["sheet_id"] = sheet_id
            self.assets[asset.id] = row

    async def save_details(self, document_id, details, links, see_also=()) -> None:
        for dt in details:
            self.details.append(
                {
                    "id": dt.id, "sheet_number": dt.sheet_number, "number": dt.number,
                    "title": dt.title, "scale": dt.scale, "bbox": list(dt.bbox), "kind": dt.kind,
                    "measurements": {getattr(k, "value", k): v for k, v in dt.measurements.items()},
                    "notes": dt.notes,
                    "parent_sheet": dt.parent_sheet, "parent_number": dt.parent_number,
                }
            )
        self.detail_links.extend(lk.model_dump() for lk in links)
        self.see_also.extend((p.id, c.id) for p, c in see_also)

    async def save_specs(self, document_id, spec_index, links) -> None:
        project_id = self.documents.get(document_id, {}).get("project_id")
        for spec in spec_index.values():
            self.specs[spec.id] = {
                "id": spec.id, "code": spec.code, "kind": spec.category, "key": spec.code,
                "title": spec.code, "text": spec.description, "sheet_id": spec.sheet_id,
                "page_number": spec.page_number, "bbox": list(spec.bbox) if spec.bbox else None,
                "document_id": document_id, "project_id": project_id,
            }
        for asset_id, code in sorted(set(links)):
            spec = spec_index.get(code)
            if spec is None:
                continue
            self.spec_links.append(
                {"asset_id": asset_id, "code": code,
                 "category": spec.category, "description": spec.description}
            )

    async def update_asset_measurements(self, asset_id, measurements, source, confidence,
                                        evidence=None) -> None:
        row = self.assets.get(asset_id)
        if row is None:
            return
        row["measurements"] = {getattr(k, "value", k): v for k, v in measurements.items()}
        row["source"] = source
        row["confidence"] = confidence
        if evidence is not None:
            row["evidence"] = [e.model_dump(mode="json") for e in evidence]

    async def get_assets(self, project_id: str) -> list[dict]:
        return list(self.assets.values())

    async def delete_document(self, document_id):
        """Cascade like the real repository: the document's sheets, assets, link
        graph and clauses go, and (DETACH) every link touching them."""
        document = self.documents.pop(document_id, None)
        if document is None:
            return None
        sheets = {s for s, row in self.sheets.items() if row["document_id"] == document_id}
        gone = set(sheets)
        gone |= {a for a, row in self.assets.items() if row["sheet_id"] in sheets}
        gone |= {a for a, row in self.annotations.items() if row["document_id"] == document_id}
        gone |= {d for d, row in self.definitions.items() if row["document_id"] == document_id}
        gone |= {s for s, row in self.specs.items() if row["document_id"] == document_id}
        gone |= {c for c, row in self.clauses.items() if row["document_id"] == document_id}
        for store in (self.sheets, self.assets, self.annotations, self.definitions, self.specs, self.clauses):
            for node_id in gone & set(store):
                del store[node_id]
        self.links = {k: v for k, v in self.links.items() if k[0] not in gone and k[1] not in gone}
        self.verdicts = [v for v in self.verdicts if v["asset_id"] not in gone and v["regulation_id"] not in gone]
        return {"path": document["path"], "kind": document["kind"], "project_id": document["project_id"]}

    # -- link graph
    async def save_annotations(self, sheet_id, annotations, embeddings=None) -> None:
        vectors = list(embeddings) if embeddings is not None else [None] * len(annotations)
        document_id = self.sheets[sheet_id]["document_id"]
        project_id = self.documents.get(document_id, {}).get("project_id")
        for ann, vector in zip(annotations, vectors):
            row = ann.model_dump(mode="json")
            row.update(sheet_id=sheet_id, document_id=document_id, project_id=project_id,
                       embedding=vector)
            self.annotations[ann.id] = row

    async def save_definitions(self, document_id, definitions, embeddings=None) -> None:
        vectors = list(embeddings) if embeddings is not None else [None] * len(definitions)
        project_id = self.documents.get(document_id, {}).get("project_id")
        for definition, vector in zip(definitions, vectors):
            row = definition.model_dump(mode="json")
            row.update(document_id=document_id, project_id=project_id, embedding=vector)
            self.definitions[definition.id] = row

    async def save_links(self, links) -> None:
        for lk in links:
            self.links[(lk.source_id, lk.target_id, lk.kind.value)] = lk.model_dump(mode="json")

    async def link_citations(self, project_id) -> int:
        by_clause = {
            c["clause_id"]: node_id for node_id, c in self.clauses.items()
            if c["project_id"] == project_id
        }
        linked = 0
        for store, label in ((self.annotations, "Annotation"), (self.definitions, "Definition")):
            for row in store.values():
                if row.get("project_id") != project_id:
                    continue
                for clause_id in row.get("citations") or []:
                    regulation = by_clause.get(clause_id)
                    if regulation is None:
                        continue
                    self.links[(row["id"], regulation, "CITES")] = {
                        "source_id": row["id"], "source_label": label, "target_id": regulation,
                        "target_label": "Regulation", "kind": "CITES", "method": "key-match",
                        "confidence": 0.95, "rationale": f"cites {clause_id}",
                    }
                    linked += 1
        return linked

    def _raw(self, node_id: str) -> dict | None:
        """A stored node as the repository's `_node` projection (for `node_ref`)."""
        if node_id in self.annotations:
            r = self.annotations[node_id]
            return {**{k: r.get(k) for k in ("id", "text", "role", "key", "page_number", "bbox",
                                              "document_id", "sheet_id")}, "labels": ["Annotation"]}
        if node_id in self.assets:
            r = self.assets[node_id]
            return {"id": r["id"], "label": r["label"], "type": r["type"], "bbox": r["bbox"],
                    "sheet_id": r["sheet_id"], "labels": ["PhysicalAsset"]}
        if node_id in self.definitions or node_id in self.specs:
            spec = node_id in self.specs
            r = self.specs[node_id] if spec else self.definitions[node_id]
            return {**{k: r.get(k) for k in ("id", "title", "text", "kind", "key", "sheet_id",
                                              "page_number", "bbox", "document_id")},
                    "fields": json.dumps(r.get("fields") or {}),
                    "labels": ["Spec", "Definition"] if spec else ["Definition"]}
        if node_id in self.sheets:
            r = self.sheets[node_id]
            return {"id": r["id"], "title": r.get("title"), "sheet_number": r.get("sheet_number"),
                    "page_number": r.get("page_number"), "document_id": r.get("document_id"),
                    "labels": ["Sheet"]}
        for d in self.details:
            if d.get("id") == node_id:
                sheet = next((s for s, row in self.sheets.items()
                              if row.get("sheet_number") == d["sheet_number"]), None)
                return {"id": d["id"], "title": d.get("title"), "number": d["number"],
                        "sheet_number": d["sheet_number"], "bbox": d["bbox"], "sheet_id": sheet,
                        "kind": d.get("kind"), "labels": ["Detail"]}
        if node_id in self.clauses:
            r = self.clauses[node_id]
            return {"id": r["id"], "title": r.get("title"), "clause_id": r["clause_id"],
                    "text": r.get("text"), "page": r.get("page"), "bbox": r.get("bbox"),
                    "document_id": r.get("document_id"), "labels": ["Regulation"]}
        return None

    def _links_of(self, node_id: str) -> list[dict]:
        out = []
        for (source, target, kind), lk in self.links.items():
            for direction, other in (("out", target), ("in", source)):
                if (source if direction == "out" else target) != node_id:
                    continue
                raw = self._raw(other)
                if raw is not None:
                    out.append({"kind": kind, "direction": direction, "method": lk["method"],
                                "confidence": lk["confidence"], "rationale": lk["rationale"],
                                "agent_run_id": lk.get("agent_run_id"), "node": node_ref(raw)})
        return out

    @staticmethod
    def _annotation_view(row: dict) -> dict:
        keys = ("id", "sheet_id", "page_number", "text", "bbox", "role", "font_size", "source",
                "role_source", "confidence", "key", "value", "unit", "citations", "refs")
        return {k: row.get(k) for k in keys}

    async def get_sheet_annotations(self, sheet_id) -> list[dict]:
        rows = sorted(
            (r for r in self.annotations.values() if r["sheet_id"] == sheet_id),
            key=lambda r: (r["bbox"][1], r["bbox"][0]),
        )
        return [{**self._annotation_view(r), "links": self._links_of(r["id"])} for r in rows]

    async def annotation_context(self, annotation_id) -> dict | None:
        row = self.annotations.get(annotation_id)
        if row is None:
            return None
        sheet = self.sheets.get(row["sheet_id"], {})
        return {
            "annotation": {**self._annotation_view(row), "sheet_number": sheet.get("sheet_number"),
                           "document_id": sheet.get("document_id")},
            "links": self._links_of(annotation_id),
        }

    async def detail_context(self, detail_id) -> dict | None:
        detail = next((d for d in self.details if d["id"] == detail_id), None)
        if detail is None:
            return None
        raw = self._raw(detail_id)
        key = (detail["sheet_number"], detail["number"])
        by_key = {(d["sheet_number"], d["number"]): d["id"] for d in self.details}
        within = [s for (s, t, k) in self.links if t == detail_id and k == "WITHIN" and s in self.annotations]
        return view_context({
            "detail": {k: detail.get(k) for k in ("id", "number", "sheet_number", "title", "scale", "kind", "bbox",
                                                   "measurements")},
            "sheet_id": raw["sheet_id"],
            "document_id": self.sheets.get(raw["sheet_id"] or "", {}).get("document_id"),
            "elements": [{"depth": lk["depth"], "method": lk["method"], "rationale": lk["rationale"],
                          "via": lk["via"], "node": self._raw(lk["asset_id"])}
                         for lk in self.detail_links
                         if (lk["sheet_number"], lk["number"]) == key and lk["asset_id"] in self.assets],
            "references": [{"rationale": lk["rationale"], "node": self._raw(s)}
                           for (s, t, k), lk in self.links.items()
                           if t == detail_id and k == "REFERS_TO" and s in self.annotations],
            "calls": [self._raw(c) for p, c in self.see_also if p == detail_id]
            + [self._raw(d["id"]) for d in self.details
               if (d.get("parent_sheet"), d.get("parent_number")) == key and d["id"] != detail_id],
            "called_from": [self._raw(p) for p, c in self.see_also if c == detail_id]
            + [self._raw(by_key[(detail["parent_sheet"], detail["parent_number"])])
               for _ in [0] if (detail.get("parent_sheet"), detail.get("parent_number")) in by_key],
            "text_count": len(within),
            "notes": [self._raw(s) for s in within if self.annotations[s]["role"] in VIEW_NOTE_ROLES],
        })

    async def asset_context(self, asset_id) -> dict | None:
        row = self.assets.get(asset_id)
        if row is None:
            return None
        sheet = self.sheets.get(row["sheet_id"], {})
        asset = {k: row.get(k) for k in ("id", "type", "label", "bbox", "confidence", "source",
                                          "measurements", "grid_ref")}
        asset.update(sheet_id=row["sheet_id"], sheet_number=sheet.get("sheet_number"),
                     document_id=sheet.get("document_id"))
        evidence = row.get("evidence") or []
        refs = {}
        for e in evidence:
            nid = e.get("annotation_id") or e.get("definition_id") or e.get("detail_id")
            if nid and (raw := self._raw(nid)) is not None:
                refs[nid] = node_ref(raw)
        details = []
        for lk in self.detail_links:
            if lk["asset_id"] != asset_id:
                continue
            detail = next((d for d in self.details if d["sheet_number"] == lk["sheet_number"]
                           and d["number"] == lk["number"]), None)
            if detail is not None:
                details.append({"kind": lk["kind"], "depth": lk["depth"], "method": lk["method"],
                                "rationale": lk["rationale"], "via": lk["via"], "parent": lk["parent"],
                                "node": node_ref(self._raw(detail["id"]))})
        sources = [s for (s, t, k) in self.links if t == asset_id and k in ("ANNOTATES", "MENTIONS", "APPLIES_TO")]
        sources += [t for (s, t, k) in self.links if s == asset_id and k == "DEFINED_BY"]
        citations, seen = [], set()
        for via in sources:
            for (s, t, k) in self.links:
                if s == via and k == "CITES" and t not in seen and (raw := self._raw(t)):
                    seen.add(t)
                    citations.append({"via": via, "node": node_ref(raw)})
        return {
            "asset": asset,
            "evidence": [{**e, "node": refs.get(e.get("annotation_id") or e.get("definition_id")
                                                or e.get("detail_id") or "")} for e in evidence],
            "links": self._links_of(asset_id),
            "details": details,
            "references": [
                {"kind": r["kind"], "detail_num": r["detail_num"], "confidence": r["confidence"],
                 "node": node_ref(self._raw(r["target_sheet_id"]))}
                for r in self.references if r["source_asset_id"] == asset_id
            ],
            "citations": citations,
        }

    async def asset_search_context(self, asset_id) -> dict:
        def texts(pairs):
            return [t for t in pairs if t]

        out_to = {(t, k) for (s, t, k) in self.links if s == asset_id}
        in_from = {(s, k) for (s, t, k) in self.links if t == asset_id}
        spaces = texts(self.assets[t]["label"] for t, k in out_to if k in ("CONNECTS", "WITHIN") and t in self.assets)
        rows = texts(self.definitions[t]["text"] for t, k in out_to if k == "DEFINED_BY" and t in self.definitions)
        notes = texts(self.definitions[s]["text"] for s, k in in_from if k == "APPLIES_TO" and s in self.definitions)
        prose = texts(self.annotations[s]["text"] for s, k in in_from if k == "ANNOTATES"
                      and s in self.annotations and self.annotations[s]["role"] in ("note", "code_citation"))
        terms: list[str] = []
        for text in spaces + rows + notes + prose:
            if text.strip() and text.strip() not in terms:
                terms.append(text.strip()[:120])
        sources = [s for s, k in in_from if k in ("ANNOTATES", "MENTIONS", "APPLIES_TO")]
        sources += [t for t, k in out_to if k == "DEFINED_BY"]
        cited = sorted({t for (s, t, k) in self.links if k == "CITES" and s in sources})
        return {"terms": terms, "regulation_ids": cited}

    async def asset_verdicts(self, asset_id, run_id=None) -> list[dict]:
        rows = [v for v in self.verdicts if v["asset_id"] == asset_id]
        if run_id is None and rows:
            run_id = rows[-1]["run_id"]  # written last = latest
        return sorted(
            ({"verdict": v["verdict"], "run_id": v["run_id"], "measured": v["measured"],
              "required": v["required"], "reason": v["reason"], "regulation_id": v["regulation_id"],
              "clause_id": self.clauses.get(v["regulation_id"], {}).get("clause_id")}
             for v in rows if v["run_id"] == run_id),
            key=lambda v: v["clause_id"] or "",
        )

    def _row_of(self, node_id: str) -> dict | None:
        for store in (self.annotations, self.assets, self.definitions, self.specs, self.sheets, self.clauses):
            if node_id in store:
                return store[node_id]
        detail = next((d for d in self.details if d.get("id") == node_id), None)
        if detail is not None:
            sheet = next((s for s, r in self.sheets.items() if r.get("sheet_number") == detail["sheet_number"]), None)
            return {**detail, "sheet_id": sheet}
        return None

    async def node_projects(self, ids) -> dict[str, str]:
        out = {}
        for node_id in dict.fromkeys(ids):
            row = self._row_of(node_id)
            project = self._project_of(row) if row is not None else None
            if project:
                out[node_id] = project
        return out

    async def nodes_by_ids(self, ids) -> list[dict]:
        return [node_ref(raw) for i in dict.fromkeys(ids) if (raw := self._raw(i)) is not None]

    async def definition_context(self, definition_id) -> dict | None:
        row = self.definitions.get(definition_id) or self.specs.get(definition_id)
        if row is None:
            return None
        keys = ("id", "kind", "key", "title", "text", "applies_to", "citations", "sheet_id", "document_id")
        definition = {k: row.get(k) for k in keys}
        definition["fields"] = row.get("fields") or {}
        return {"definition": definition, "links": self._links_of(definition_id)}

    async def save_agent_run(self, run) -> None:
        self.agent_runs[run.id] = run.model_dump(mode="json")

    async def get_agent_run(self, run_id) -> dict | None:
        return self.agent_runs.get(run_id)

    async def link_explanation(self, asset_id, agent_run_id, verification_run) -> None:
        self.explained.append({"asset_id": asset_id, "agent_run_id": agent_run_id,
                               "verification_run": verification_run or ""})

    async def cached_explanation(self, asset_id, verification_run) -> dict | None:
        hits = [e for e in self.explained
                if e["asset_id"] == asset_id and e["verification_run"] == (verification_run or "")]
        return self.agent_runs.get(hits[-1]["agent_run_id"]) if hits else None

    async def clauses_by_ids(self, ids) -> list[dict]:
        return sorted(
            ({k: v for k, v in self.clauses[i].items() if k != "embedding"} for i in ids if i in self.clauses),
            key=lambda c: c["clause_id"],
        )

    def _project_of(self, row: dict) -> str | None:
        """A node's project, as the real graph stores it (assets get theirs from
        the sheet they sit on)."""
        if row.get("project_id"):
            return row["project_id"]
        document_id = row.get("document_id") or self.sheets.get(row.get("sheet_id"), {}).get("document_id")
        return self.documents.get(document_id, {}).get("project_id")

    async def search(self, project_id, q, embedding, limit=20) -> list[dict]:
        words = [w.lower() for w in q.split() if w]
        candidates: list[dict] = []
        for store in (self.annotations, self.definitions, self.specs, self.assets, self.sheets, self.clauses):
            for node_id, row in store.items():
                if self._project_of(row) == project_id and (raw := self._raw(node_id)) is not None:
                    candidates.append({"raw": raw, "row": row})
        def haystack(c):
            r = c["row"]
            return " ".join(str(r.get(k) or "") for k in ("text", "key", "label", "title", "sheet_number", "clause_id")).lower()
        keyword = [{"node": c["raw"]} for c in candidates if words and all(w in haystack(c) for w in words)]
        ranked = [("keyword", keyword)]
        if embedding is not None:
            scored = sorted(
                ((_cosine(embedding, c["row"]["embedding"]), c) for c in candidates if c["row"].get("embedding")),
                key=lambda pair: pair[0], reverse=True,
            )
            ranked.append(("semantic", [{"node": c["raw"]} for _s, c in scored[:limit]]))
        return fuse_ranked(ranked, q, limit)

    # -- clauses
    async def upsert_clauses(self, document_id, clauses: list[RegulationClause],
                             embeddings: list[list[float]]) -> None:
        project_id = self.documents[document_id]["project_id"]
        by_clause_id = {}
        for clause, embedding in zip(clauses, embeddings):
            entry = clause.model_dump(mode="json")
            entry["document_id"] = document_id
            entry["project_id"] = project_id
            entry["embedding"] = embedding
            self.clauses[clause.id] = entry
            by_clause_id[clause.clause_id] = clause.id
        for clause in clauses:
            if clause.parent_clause_id and clause.parent_clause_id in by_clause_id:
                self.parents[by_clause_id[clause.clause_id]] = by_clause_id[
                    clause.parent_clause_id
                ]

    async def vector_search(self, project_id, embedding, k=None) -> list[dict]:
        k = k or 8
        scored = [
            ({key: value for key, value in clause.items() if key != "embedding"},
             _cosine(embedding, clause["embedding"]))
            for clause in self.clauses.values()
            if clause["project_id"] == project_id
        ]
        scored.sort(key=lambda pair: pair[1], reverse=True)
        return [{"clause": clause, "score": score} for clause, score in scored[:k]]

    async def ancestors(self, regulation_id: str) -> list[dict]:
        chain = []
        current = self.parents.get(regulation_id)
        while current is not None:
            chain.insert(0, {k: v for k, v in self.clauses[current].items() if k != "embedding"})
            current = self.parents.get(current)
        return chain

    # -- constraints
    async def get_constraints(self, regulation_id: str) -> list[Constraint]:
        return self.constraints.get(regulation_id, [])

    async def save_constraints(self, constraints: list[Constraint]) -> None:
        for constraint in constraints:
            self.constraints.setdefault(constraint.regulation_id, []).append(constraint)

    async def mark_constraints_extracted(self, regulation_id: str) -> None:
        self.extracted.add(regulation_id)

    async def constraints_extracted(self, regulation_id: str) -> bool:
        return regulation_id in self.extracted

    # -- verdicts
    async def latest_run_id(self, project_id: str) -> str | None:
        for v in reversed(self.verdicts):
            row = self.assets.get(v["asset_id"])
            if row is not None and self._project_of(row) == project_id:
                return v["run_id"]
        return None

    async def write_verdict(self, asset_id, regulation_id, run_id, result: CheckResult) -> None:
        self.verdicts.append(
            {
                "asset_id": asset_id,
                "regulation_id": regulation_id,
                "run_id": run_id,
                "verdict": result.verdict.value,
                "measured": result.measured,
                "required": result.required,
                "reason": result.reason,
            }
        )


@pytest.fixture(autouse=True)
def _models_unpaused():
    """The model breaker is process-wide; no test inherits another's pause."""
    from planlint.agents.runner import BREAKER

    BREAKER.reset()
    yield
    BREAKER.reset()


@pytest.fixture
def fake_repo() -> FakeRepository:
    return FakeRepository()


@pytest.fixture
def fake_embedder() -> FakeEmbedder:
    return FakeEmbedder()
