// How the review agents present: when palette input reads as a question (and goes to
// the ask agent rather than search), what each step of an agent's run did, and the
// credit line under an explanation or an answer.

import type { AgentStep, NodeRef } from "./types";

const QUESTION_START =
  /^(what|which|where|who|why|how|is|are|does|do|did|can|could|should|would|will|list|show)\b/i;

/** A question for the ask agent: ends with "?", or opens like a question and runs
 * to at least three words ("which doors are fire rated"). */
export function isQuestion(input: string): boolean {
  const text = input.trim();
  if (text.length < 3) return false;
  return text.endsWith("?") || (QUESTION_START.test(text) && text.split(/\s+/).length >= 3);
}

const TOOL_VERB: Record<string, string> = {
  search_set: "Searched",
  open_asset: "Opened",
  open_text: "Read text",
  open_clause: "Read clause",
  open_definition: "Opened schedule row",
  open_view: "Opened drawing",
  elements_near: "Looked around",
  elements_named: "Looked up names",
  leader_targets: "Followed a leader",
  definitions_named: "Looked up definitions",
  text_near: "Read nearby text",
};

/** One step of an agent run, in words. */
export function stepLabel(step: AgentStep): string {
  if (step.kind === "retry") return `Corrected: ${step.summary}`;
  if (step.kind === "answer") return "Answered";
  const verb = TOOL_VERB[step.tool] ?? step.tool.replace(/_/g, " ");
  return step.summary ? `${verb}: ${step.summary}` : verb;
}

/** Who wrote it: the model and how many lookups it made, or the offline composer. */
export function runCredit(run: { model: string; lookups: number; offline: boolean }): string {
  if (run.offline) return "Written without AI, from the drawing's own record";
  return `From ${run.lookups} ${run.lookups === 1 ? "lookup" : "lookups"} by ${run.model}`;
}

/** An explanation's citations minus the asset it explains — the reader is on it. */
export function otherCites(cites: NodeRef[], assetId: string): NodeRef[] {
  return cites.filter((node) => node.id !== assetId);
}
