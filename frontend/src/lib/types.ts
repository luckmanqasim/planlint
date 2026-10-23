// Mirrors the backend results payload (GET /projects/{id}/results).

export type Verdict = "COMPLIES_WITH" | "VIOLATES" | "NEEDS_REVIEW";

export interface VerdictEdge {
  verdict: Verdict;
  run_id: string;
  measured: number | null;
  required: string | null;
  reason: string;
  regulation_id: string;
  clause_id: string;
  clause_page: number;
  clause_bbox: number[] | null;
  clause_document_id: string;
}

export interface SheetRef {
  kind: "section" | "detail" | "elevation";
  detail_num: string;
  target_sheet_number: string | null;
  target_sheet_id: string;
  confidence?: number;
}

export interface Spec {
  code: string;
  category: string;
  description: string;
}

export interface DetailRef {
  sheet_number: string;
  number: string;
  title: string;
  bbox: number[];
  kind: string;
  measurements: Record<string, number>;
  notes: string[];
  depth: number;
  method?: LinkMethod | null;
  rationale?: string;
  parent?: string | null;
  target_sheet_id: string | null;
}

export interface Asset {
  id: string;
  type: string;
  label: string;
  bbox: [number, number, number, number];
  confidence: number;
  source: "vector-snapped" | "raster-snapped" | "vlm-only" | "schedule" | "detail-referenced";
  measurements: Record<string, number>;
  verdicts: VerdictEdge[];
  references: SheetRef[];
  specs: Spec[];
  details: DetailRef[];
  grid_ref?: string | null;
  link_count?: number;
  evidence?: Evidence[];
}

// ---- link graph (GET /sheets/{id}/annotations, /assets/{id}/context, …) ----

export type AnnotationRole =
  | "title" | "sheet_number" | "title_block" | "scale" | "dimension" | "area" | "slope"
  | "level" | "room_name" | "room_number" | "opening_tag" | "spec_tag" | "keynote_tag"
  | "callout" | "grid_label" | "code_citation" | "note" | "schedule" | "legend"
  | "revision" | "other";

export type LinkKind =
  | "ANNOTATES" | "MEASURES" | "KEYED_TO" | "DEFINED_BY" | "APPLIES_TO"
  | "REFERS_TO" | "CITES" | "CONNECTS" | "WITHIN" | "MENTIONS";

export type LinkMethod =
  | "containment" | "leader" | "proximity" | "key-match" | "dimension-line"
  | "scope" | "geometry" | "registry" | "ai";

export type NodeLabel =
  | "Annotation" | "PhysicalAsset" | "Definition" | "Detail" | "Sheet" | "Regulation";

/** The far end of a link, with enough to name it and jump to it. */
export interface NodeRef {
  label: NodeLabel;
  id: string;
  title: string;
  subtitle: string;
  text: string | null;
  role: string | null;
  kind: string | null;
  type: string | null;
  key: string | null;
  fields: Record<string, string> | null;
  sheet_id: string | null;
  page_number: number | null;
  bbox: number[] | null;
  document_id: string | null;
}

export interface LinkEdge {
  kind: LinkKind;
  direction: "in" | "out";
  method: LinkMethod;
  confidence: number;
  rationale: string;
  node: NodeRef;
  /** The agent run that proposed it (AI links only). */
  agent_run_id?: string | null;
}

export interface Annotation {
  id: string;
  sheet_id: string;
  page_number: number;
  text: string;
  bbox: [number, number, number, number];
  role: AnnotationRole;
  font_size: number | null;
  source: "text-layer" | "ocr";
  role_source: "rule" | "ai";
  confidence: number;
  key: string | null;
  value: number | null;
  unit: string | null;
  citations: string[];
  refs: string[];
  links: LinkEdge[];
}

export interface Evidence {
  parameter: string;
  value: number;
  source: string;
  confidence: number;
  grounded: boolean;
  chosen: boolean;
  annotation_id: string | null;
  definition_id: string | null;
  detail_id: string | null;
  node?: NodeRef | null;
}

export interface AssetContext {
  asset: Omit<Asset, "verdicts" | "references" | "specs" | "details"> & {
    sheet_id: string;
    sheet_number: string | null;
    document_id: string | null;
  };
  evidence: Evidence[];
  links: LinkEdge[];
  details: (ViewHop & { kind: string })[];
  references: { kind: string; detail_num: string; confidence: number; node: NodeRef }[];
  citations: { via: string; node: NodeRef }[];
  disagreements: string[];
}

/** An element reaching a view: `depth` hops from its plan, how (`method`, and the
 * reason in words) and the reference it came from. */
export interface ViewHop {
  depth: number;
  method: LinkMethod | null;
  rationale: string;
  via: string | null;
  /** The view ('N/SHEET') this one was reached through; null for the plan's own references. */
  parent?: string | null;
  node: NodeRef;
}

/** One drawing view (a section, an elevation, a detail…) and everything around it. */
export interface ViewContext {
  detail: {
    id: string;
    number: string;
    sheet_number: string;
    title: string;
    scale: string | null;
    kind: string;
    bbox: number[];
    measurements: Record<string, number>;
    sheet_id: string;
    document_id: string | null;
  };
  elements: ViewHop[];
  references: { rationale: string | null; node: NodeRef }[];
  calls: NodeRef[];
  called_from: NodeRef[];
  text_count: number;
  notes: NodeRef[];
}

export interface AnnotationContext {
  annotation: Omit<Annotation, "links"> & { sheet_number: string | null; document_id: string | null };
  links: LinkEdge[];
}

export interface SearchHit extends NodeRef {
  snippet: string;
  score: number;
  via: ("keyword" | "semantic")[];
}

// ---- review agents (POST /assets/{id}/explain, /projects/{id}/ask, GET /agent-runs/{id}) ----

/** A sentence an agent wrote, with the nodes it rests on. */
export interface CitedPoint {
  text: string;
  cites: NodeRef[];
}

interface AgentCredit {
  agent_run_id: string;
  model: string;
  lookups: number;
  offline: boolean;
  /** Set when the agent failed and the offline composer answered instead. */
  degraded: string | null;
}

export interface ExplainResult extends AgentCredit {
  explanation: { summary: string; points: CitedPoint[]; checks: CitedPoint[] };
  cached: boolean;
}

export interface AskResult extends AgentCredit {
  answer: string; // the sentences, joined
  sentences: CitedPoint[]; // each sentence with the nodes it rests on
  found: boolean;
  cites: NodeRef[]; // every node the answer cites, in order
}

export interface AgentStep {
  kind: "tool" | "retry" | "answer";
  tool: string;
  args: Record<string, unknown>;
  summary: string;
  seen: string[];
}

export interface AgentRun {
  id: string;
  project_id: string;
  agent: "explainer" | "ask" | "linker" | "conventions";
  subject: string;
  model: string;
  status: "ok" | "failed" | "offline";
  steps: AgentStep[];
  output: Record<string, unknown>;
  requests: number;
  input_tokens: number;
  output_tokens: number;
  started_at: string;
  finished_at: string;
}

export interface Sheet {
  id: string;
  document_id: string;
  page_number: number;
  width: number;
  height: number;
  scale_text: string | null;
  scale_in_per_point: number | null;
  sheet_number: string | null;
  title: string | null;
  assets: Asset[];
}

export interface Clause {
  id: string;
  clause_id: string;
  title: string;
  hierarchy_path: string;
  text: string;
  page: number;
  bbox: number[] | null;
  document_id: string;
}

export interface Doc {
  id: string;
  kind: "floorplan" | "codebook";
  filename: string;
  pdf_type: string | null;
  ingested: boolean;
}

export interface Results {
  project: { id: string; name: string };
  documents: Doc[];
  sheets: Sheet[];
  clauses: Clause[];
}

export interface RunEvent {
  stage: string;
  message: string;
  progress: number | null;
  level: "info" | "warning" | "error";
  asset_id: string | null;
}

export interface ProjectSummary {
  id: string;
  name: string;
  created_at?: string;
  document_count: number;
}
