// The workspace selection as URL state — which sheet, element, piece of text and
// drawing view are open — so a shared link reopens exactly what its sender was
// looking at.
// Unrelated query parameters are preserved; empty values are dropped.

export interface DeepLink {
  sheet?: string;
  asset?: string;
  ann?: string;
  view?: string;
}

const KEYS = ["sheet", "asset", "ann", "view"] as const;

export function parseDeepLink(search: string): DeepLink {
  const params = new URLSearchParams(search);
  const read = (key: (typeof KEYS)[number]) => params.get(key) || undefined;
  return { sheet: read("sheet"), asset: read("asset"), ann: read("ann"), view: read("view") };
}

/** The query string ("?…", or "" when empty) for `state`, keeping any other
 * parameters already in `current`. */
export function buildDeepLink(current: string, state: DeepLink): string {
  const params = new URLSearchParams(current);
  for (const key of KEYS) {
    const value = state[key];
    if (value) params.set(key, value);
    else params.delete(key);
  }
  const query = params.toString();
  return query ? `?${query}` : "";
}
