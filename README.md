# PlanLint

**A compliance linter for building drawings — that refuses to guess.** PlanLint
reads floor-plan PDFs to find the physical objects, reads codebook PDFs to find
the legal constraints, and verifies one against the other — writing every verdict
as a deterministic, auditable edge in a Neo4j graph:

```
(:PhysicalAsset {id: "D2", type: "door"})
    -[:VIOLATES {measured: 30, required: ">= 32 in",
                 reason: "clear_width is 30 inches, code requires 32 inches minimum"}]->
(:Regulation {clause: "ADA 404.2.3"})
```

![PlanLint demo — click a violation and the failing clause appears beside it](docs/images/demo.gif)

A dual-pane viewer renders the plan with green / red / amber overlays; click a red
box and the exact failing clause scrolls into view beside it.

---

## The one commitment: no LLM ever decides compliance

This is the reason to use PlanLint over a "just ask GPT if this plan is compliant"
prototype.

> **LLMs extract *structure only*. A pure-Python checker is the sole verdict
> authority. Every magnitude is grounded in geometry or printed text before it can
> enter a verdict.**

- The vision model **classifies** entities and reads printed tags — never a *measurement*.
- Every number that reaches a verdict is **grounded**: snapped vector geometry, a
  validated dimension line, or a schedule table — never the model's imagination.
- `verify/checker.py` — plain Python — is the only place a verdict is decided.

So every verdict is a graph edge carrying the measured value, the required value,
the clause, and the run id: queryable, diffable across revisions, traceable to a
pixel. A confident wrong answer is the worst failure mode for code review — PlanLint
is built so it structurally cannot produce one.

---

## What it is — and is not

**It is** an AEC (architecture / engineering / construction) compliance *linter*: it
checks measurable facts on a plan against measurable code requirements and shows its
work — flagging what it can prove, leaving the rest for a human.

**It is not** a substitute for a licensed professional's judgment or an authority's
approval, and it does not certify a building as compliant. A `COMPLIES_WITH` edge
means *one measurable clause checked out for one measured asset* — nothing more.

---

## Honesty is the feature

Stronger at refusing to lie than at measuring everything — the right trade for
compliance: a missed check a human can catch beats a fabricated "pass" a human trusts.

**✅ Works well**
- Deterministic, reproducible verdicts — each a queryable graph edge with provenance.
- Openings joined to their door/window **schedule** size by plan callout.
- Openings grounded in real CAD geometry (snapped wall gaps, validated dimension lines).
- **Cross-sheet linking** — every numbered view in the set is found from its title
  bar; a callout or note (`1/A3.1`, `SEE 3/A1.7`) lands on that exact view, and the
  view applies to the elements it is drawn for: a section to everything its cut
  crosses, an elevation to the openings in the face it shows, an enlarged plan to
  what its dashed outline encloses, a typical detail to every element its title fits —
  then on into the finer views those call out. Dimensions are harvested back onto the
  element.
- **Every printed word linked** — tags to their schedule rows, notes to the elements
  they govern, dimensions to what they measure, callouts to their details, code
  citations to the clause — each link saying how it was established.
- **Sources that disagree are caught** — when the schedule says 3'-0" but the plan is
  dimensioned 2'-6", the door goes to review instead of passing on whichever won.
- Says "I don't know" correctly — missing scale or a qualitative clause → `NEEDS_REVIEW`.

**🟠 Returns NEEDS_REVIEW by design**
- Rooms dimensioned as *chained* strings (`6'-6" + 5'-6" …`) — chained-sum isn't supported yet (top of the roadmap).
- Anything with no detected drawing scale.
- Qualitative clauses ("adequate", "as required by the AHJ").

**⚠️ Known limits**
- Schedule sizes are nominal, not true clear width (a 36" leaf ≈ 34" clear).
- Raster / scanned plans are the weakest path (OpenCV masks + OCR, no dimension grid).
- VLM classification miscounts / misclassifies — a stronger vision model helps.
- Feet-only callouts (`9'`, no inch mark) aren't parsed yet.
- Generalization is unproven — validated on one real multi-sheet set plus synthetic fixtures.

Judge it on the *discipline* — the extraction↔verdict seam, the grounding, the honest
`NEEDS_REVIEW` — not a raw accuracy number. The accuracy will climb; the discipline is
the design.

---

## Architecture

A staged pipeline (`verify/pipeline.py`), each page and asset isolated so one bad
input never aborts a run:

```
 floor plan PDF ──► spatial ingestion ──► (:PhysicalAsset) ─┐
   PyMuPDF vector geometry + OpenCV raster masks,           │   4-stage verification
   VLM classifies, geometry/schedules measure               ├─► Code Hunter    (vector search + clause ancestry)
                                                             │   Rule Extractor (LLM → typed Constraint, validated)
 codebook PDF ───► semantic ingestion ───► (:Regulation) ───┘   Checker        (pure Python — the sole verdict)
   LLM-first transcription / Docling, clause                    Compiler       (Cypher MERGE, idempotent per run)
   hierarchy preserved, embeddings in Neo4j
```

Spatial ingestion turns a multi-sheet set into grounded `PhysicalAsset` nodes and a
**link graph** over every line of printed text — each tag, note, dimension, callout
and code citation connected to what it is about; semantic ingestion turns a
codebook into a `Regulation` clause tree; the pure-Python checker compares the two.
Extracted constraints are cached as graph nodes — **the graph is the cache** — so
re-verifying an unchanged codebook re-runs zero extractions.

### The link graph, in the reviewer

- **Text layer** — show the drawing's own text over the plan (linked text or all of
  it), click any line to see what it is and what it connects to.
- **Connections** — select a door and see where its width came from (the schedule
  row, the dimension line, the label, the wall gap — and which one the checker used),
  the notes that govern it, the spaces it joins, the drawings that show it (each with
  why: the section that cuts it, the elevation it faces, the detail a view calls
  out), and the code clauses the drawings cite for it. Lines on the plan run from the
  door to each piece of text, like a drafter's leaders.
- **Views** — open any section, elevation or detail to see the elements it applies
  to, the callouts that name it, the views it leads to, and the notes inside it.
- **Search the whole set** — Ctrl/Cmd+K finds a tag, a room, a note or a clause by
  its words or by what you mean, and jumps straight to it on the right sheet.
- **Shareable views** — the URL holds the sheet and selection, so a link reopens
  exactly what you were looking at.
- **AI fills the long tail, under a gate** — in real mode a text model proposes links
  for notes the rules couldn't place; a validator keeps only those the drawing
  corroborates, and they are shown dashed with the model's reason. They never touch
  a measurement or a verdict.

### Agents that read, never rule

- **Explain these verdicts** — select an element and get a short explanation of why
  it got its verdicts and what to check on the drawing, every sentence with links to
  the schedule row, dimension or clause it rests on.
- **Ask the set** — type a question into Ctrl/Cmd+K ("which doors need panic
  hardware?") and get an answer whose every sentence links to what it rests on;
  compliance questions are answered by reporting the checker, never by the model's own
  judgment, and a sentence may state only the verdict its own element reached.
- **Learned drafting conventions** — once per drawing set, an agent proposes how the
  office drafts its tags (door tags numbered by room, lettered room numbers, its own
  note headings); a deterministic gate keeps only patterns the set's own text bears
  out.
- **Every run is auditable** — each explanation, answer, AI link and learned
  convention points to an agent run whose steps (what it looked up, what it found,
  what the validators made it correct) you can open. An agent may not cite what it
  didn't open, state a number it didn't read, or claim a verdict the checker didn't
  reach. Without an API key, explain and ask still work from deterministic composers,
  labelled as written without AI; a provider that fails (a rejected key, rate
  limiting, an outage) is paused and retried after a cool-down, not on every click.

**Full module-by-module tour — grounding rules, provenance tiers, the graph schema →
[`ARCHITECTURE.md`](ARCHITECTURE.md).**

---

## Quickstart (5 minutes)

```bash
git clone https://github.com/luckmanqasim/planlint.git && cd planlint
cp .env.example .env        # add your OPENAI_API_KEY (or Google / Anthropic — see .env)
docker compose up --build
```

Open http://localhost:3000, click **Load sample plan**, then **Run verification**.
(**Load sample drawing set** seeds a four-sheet linked set — cover, plan, schedules,
details — whose door D4 is scheduled at 3'-0" but drawn at 2'-6".)

The bundled sample is a vector floor plan with three interior doors and a fire exit,
checked against the bundled code excerpt (public-domain 2010 ADA text plus a short
illustrative egress clause):

- **D1 — 36"** → `COMPLIES_WITH` ADA 404.2.3 (32" minimum)
- **D2 — 30"** → **`VIOLATES`** ADA 404.2.3 (30 < 32)
- **D3 — 32"** → `COMPLIES_WITH` (exact boundary case)

Click the red **D2** box and its failing clause scrolls into view beside the plan.

![D2 selected, violating clause shown](docs/images/d2-selected.png)

### No API key? Run it fully offline

```bash
# in .env
PLANLINT_OFFLINE_SAMPLE=1
```

This replaces every LLM call with deterministic stand-ins (a label reader parses the
CAD text, a regex extractor reads the clause), so the bundled sample runs end-to-end
with **zero API cost and no network** — ideal for a first look or CI. Demo/dev mode
only; never use it on real projects.

---

## Bring your own codebook

NFPA and ICC / IBC codebooks are **copyrighted and are not bundled.** Upload any
codebook PDF you are licensed to use — the ingestion pipeline is codebook-agnostic.
The 2010 ADA Standards ship as the working sample precisely because they are a
**US-government work in the public domain** (the sample adds one short *illustrative*
egress clause, in our own wording, so a window check can be demonstrated — ADA does
not size windows).

For real codebooks (multi-column layouts, nested tables) without a vision API key,
install the Docling parser backend:

```bash
cd backend && uv sync --extra docling
```

---

## Configuration

| Env var | Default (`.env.example`) | Purpose |
|---|---|---|
| `PLANLINT_VISION_MODEL` | `openai:gpt-5.6-sol` | VLM for entity classification (any Pydantic AI model string) |
| `PLANLINT_TEXT_MODEL` | `openai:gpt-5.6-sol` | Constraint extraction model |
| `PLANLINT_SEMANTIC_PARSER` | `auto` | `auto` \| `docling` \| `simple` \| `llm` |
| `NEO4J_URI` / `NEO4J_USER` / `NEO4J_PASSWORD` | `127.0.0.1:7687` / `neo4j` / … | Graph database |
| `PLANLINT_OFFLINE_SAMPLE` | `0` | Deterministic offline mode (demo/dev only) |
| `PLANLINT_AI_LINKING` | `1` | Let the text model propose validator-gated links for notes the rules couldn't place (real mode only) |
| `PLANLINT_AGENTS` | `1` | Review agents: explain, ask, and learning a set's tag conventions (real mode; offline, deterministic composers answer) |
| `PLANLINT_AGENT_MODEL` | *(empty)* | Model for the review agents; empty uses `PLANLINT_TEXT_MODEL` |

Detection quality is bounded by the vision model: a stronger vision model reads
hatched wall piers and garage doors more reliably than a lightweight one. Embeddings
are local (fastembed ONNX, 384-dim bge-small) — no API cost, works offline.

---

## Contributing

Building from source, running the test suite, or contributing changes? See
[`CONTRIBUTING.md`](CONTRIBUTING.md) for dev setup and the project's test discipline,
and [`ARCHITECTURE.md`](ARCHITECTURE.md) for a module-by-module tour of the codebase.

---

## License

Apache-2.0 (see [`LICENSE`](LICENSE)). The bundled code excerpt is verbatim 2010 ADA
Standards text (a US-government work in the public domain); the one short egress
clause is original illustrative content under this repo's Apache-2.0 — not copied from
any copyrighted code. Real NFPA / ICC codebooks are copyrighted and are deliberately
not included — bring your own licensed copy.
