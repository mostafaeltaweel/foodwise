export const API_URL: string =
  (import.meta.env.VITE_API_URL as string | undefined)?.replace(/\/$/, "") ??
  "http://localhost:8000";

export interface RecipeCitation {
  slug: string;
  title_ar: string;
  source_url: string;
}

export interface Recommendation {
  slug: string;
  title_ar: string;
  title_en: string;
  reason_ar: string;
  source_url: string;
  missing_ingredient_slugs: string[];
  has_unverified_units: boolean;
}

export interface CopilotAnswer {
  answer_ar: string;
  generation_mode: string;
  model_used: string | null;
  needs_clarification: boolean;
  recommendations: Recommendation[];
  safety_notices_ar: string[];
  excluded_counts_by_state: Record<string, number>;
  citations: RecipeCitation[];
}

export interface RecipeHit {
  slug: string;
  title_ar: string;
  title_en: string;
  image_url: string | null;
  cuisine: string | null;
  citation: RecipeCitation;
}

export interface RecipeSearchResult {
  recipes: RecipeHit[];
  safety_notices_ar: string[];
  excluded_counts_by_state: Record<string, number>;
  active_allergens: string[];
}

export interface BarcodeResult {
  barcode: string;
  source: "catalog" | "open_food_facts" | "not_found";
  notice: string | null;
  is_estimated: boolean;
  product: { name_ar: string; name_en: string; brand: string | null; image_url: string | null } | null;
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

async function request<T>(path: string, init: RequestInit = {}, token?: string | null): Promise<T> {
  const headers: Record<string, string> = { "Content-Type": "application/json", Accept: "application/json" };
  if (token) headers.Authorization = `Bearer ${token}`;
  const res = await fetch(`${API_URL}${path}`, { ...init, headers: { ...headers, ...(init.headers as object) } });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {
      /* ignore */
    }
    throw new ApiError(res.status, detail);
  }
  return (await res.json()) as T;
}

export const api = {
  health: () => request<{ status: string; database: string }>("/health"),
  copilot: (query_text: string, household_id: string | null, token: string | null) =>
    request<CopilotAnswer>("/api/v1/copilot/ask", { method: "POST", body: JSON.stringify({ query_text, household_id }) }, token),
  searchRecipes: (query_text: string, household_id: string | null, token: string | null) =>
    request<RecipeSearchResult>(
      "/api/v1/recipes/search",
      { method: "POST", body: JSON.stringify({ query_text, household_id, top_k: 8 }) },
      token,
    ),
  barcode: (ean: string) => request<BarcodeResult>(`/api/v1/products/barcode/${encodeURIComponent(ean)}`),
  households: (token: string) => request<{ id: string; name: string }[]>("/api/v1/households", {}, token),
};
