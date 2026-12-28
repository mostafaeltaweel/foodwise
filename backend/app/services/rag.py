"""Deterministic-first Hybrid RAG & Fail-Closed SQL Safety retrieval engine.

Enforces `AGENTS.md` §2 Principles 4, 8, 9 & §6:
- Vector search (`pgvector` HNSW) retrieves candidates only — never proves
  allergen safety, expiry validity, or budget math.
- Zero DB connection hold on external HTTP: `embed_query_text()` is called
  outside `rls_transaction(...)`; `retrieve_hybrid_recipes()` takes a
  pre-computed `query_embedding` (or injectable `embed_fn` for offline tests).
- Dual-level 5-state Fail-Closed allergen filtering in SQL
  (`public.fn_evaluate_recipe_allergen`) across the Household Safety Union Rule
  (`whole_household` vs `selected_members`). Any recipe not `SAFE_VERIFIED`
  for an active allergen is hard-excluded before returning to any caller or LLM.
- Honest Arabic safety notices (`UNKNOWN` never falsely claims allergen presence).
- Zero expired/unknown pantry suggestions (`v_user_inventory_status` filtered to
  `derived_expiry_status = 'valid' AND quantity > 0`).
- 100% citation grounding (`source_url` required non-empty in SQL) and pure
  Python `Decimal` scoring (zero `float` math).
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import math
import re
from typing import Any, Literal
from uuid import UUID

from google import genai
from google.genai import types

from app.config import Settings, get_settings
from app.schemas import AllergenCode, DietaryConstraintOut
from app.services.allergens import (
    AllergenDeclaration,
    AllergenSafetyState,
    RecipeIngredientRef,
    aggregate_safety_states,
    classify_allergen_pair,
    evaluate_recipe_for_allergens,
    extract_active_allergen_codes,
    format_allergen_notice_ar,
)
from app.services.households import TargetScope

DEFAULT_RRF_K = 60
DEFAULT_TOP_K = 5
MAX_TOP_K = 200
DEFAULT_CANDIDATE_POOL = 20
DEFAULT_NEAR_EXPIRY_DAYS = 3
SCORE_QUANT = Decimal("0.000001")
RATIO_QUANT = Decimal("0.0001")

RetrievalMode = Literal["hybrid", "vector_only", "fts_only", "pantry_only"]
MeasureStatus = Literal["verified", "taste_only", "unverified"]

_TOKEN_RE = re.compile(r"[a-z0-9]{2,}|[\u0621-\u064A]{2,}")
_STOPWORDS: frozenset[str] = frozenset(
    {
        "وصفة",
        "طريقة",
        "عمل",
        "أكلة",
        "اكلة",
        "اكل",
        "أكل",
        "عاوز",
        "عايز",
        "اريد",
        "أريد",
        "ممكن",
        "او",
        "أو",
        "في",
        "مع",
        "من",
        "على",
        "recipe",
        "recipes",
        "make",
        "cook",
        "with",
        "and",
        "or",
        "for",
        "the",
        "how",
        "to",
    }
)


class EmbeddingServiceError(RuntimeError):
    """Raised when query embedding generation fails or returns an invalid vector."""


@dataclass(frozen=True)
class RecipeCitation:
    """Mandatory provenance grounding attached to every retrieved recipe."""

    recipe_id: UUID
    slug: str
    title_ar: str
    title_en: str
    source: str
    source_url: str
    data_source_id: UUID | None
    license_status: str
    is_verified: bool


@dataclass(frozen=True)
class RecipeIngredientLine:
    """Single ingredient line for a retrieved recipe."""

    ingredient_id: UUID
    slug: str
    name_ar: str
    name_en: str
    quantity: Decimal
    unit: str
    canonical_qty: Decimal
    canonical_unit: str
    is_optional: bool
    display_note: str | None
    measure_status: MeasureStatus


@dataclass(frozen=True)
class RetrievedRecipe:
    """Allergen-safe, citation-grounded recipe candidate ranked deterministically."""

    recipe_id: UUID
    slug: str
    title_ar: str
    title_en: str
    cuisine: str | None
    servings: int
    prep_time_min: int | None
    cook_time_min: int | None
    instructions_ar: str | None
    instructions_en: str | None
    image_url: str | None
    tags: tuple[str, ...]
    citation: RecipeCitation
    rrf_score: Decimal
    vector_rank: int | None
    fts_rank: int | None
    cosine_distance: Decimal | None
    ingredients: tuple[RecipeIngredientLine, ...]
    matched_pantry_slugs: tuple[str, ...]
    near_expiry_matched_slugs: tuple[str, ...]
    missing_ingredient_slugs: tuple[str, ...]
    pantry_coverage_ratio: Decimal
    has_unverified_units: bool


@dataclass(frozen=True)
class ExcludedRecipeDiagnostic:
    """Audit record for a recipe hard-excluded by fail-closed allergen rules."""

    recipe_id: UUID
    slug: str
    title_ar: str
    title_en: str
    worst_state: AllergenSafetyState
    notices_ar: tuple[str, ...]


@dataclass(frozen=True)
class HybridRetrievalResult:
    """Output contract returned by `retrieve_hybrid_recipes()`."""

    query_text: str
    retrieval_mode: RetrievalMode
    active_allergens: tuple[AllergenCode, ...]
    recipes: tuple[RetrievedRecipe, ...]
    excluded_by_allergen: tuple[ExcludedRecipeDiagnostic, ...]
    excluded_counts_by_state: dict[str, int]
    safety_notices_ar: tuple[str, ...]


def _escape_like_pattern(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _require_decimal(value: Decimal | int, name: str) -> Decimal:
    if isinstance(value, bool) or isinstance(value, float):
        raise TypeError(f"{name} must be Decimal or int, never float or bool")
    return Decimal(value)


def _to_decimal_or_none(value: Any, quant: Decimal) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value.quantize(quant, rounding=ROUND_HALF_UP)
    return Decimal(str(value)).quantize(quant, rounding=ROUND_HALF_UP)


def format_vector_literal(
    embedding: Sequence[float],
    *,
    expected_dimensions: int = 768,
) -> str:
    """Validate and format a numeric vector as a PostgreSQL `pgvector` literal."""
    if expected_dimensions <= 0:
        raise ValueError("expected_dimensions must be > 0")
    if len(embedding) != expected_dimensions:
        raise ValueError(
            f"Expected embedding length {expected_dimensions}, got {len(embedding)}"
        )

    parts: list[str] = []
    for raw in embedding:
        if isinstance(raw, bool):
            raise ValueError("Embedding elements must be numeric, never bool")
        num = float(raw)
        if not math.isfinite(num):
            raise ValueError("Embedding elements must be finite numbers (no NaN/Inf)")
        parts.append(f"{num:.8f}")
    return "[" + ",".join(parts) + "]"


def extract_search_tokens(
    query_text: str,
    *,
    max_tokens: int = 12,
) -> list[str]:
    """Extract safe Arabic/English lexical tokens with definite-article expansion."""
    if max_tokens <= 0:
        raise ValueError("max_tokens must be > 0")
    raw_tokens = _TOKEN_RE.findall((query_text or "").lower())
    if not raw_tokens:
        return []

    filtered = [tok for tok in raw_tokens if tok not in _STOPWORDS]
    source_tokens = filtered if filtered else raw_tokens

    expanded: list[str] = []
    seen: set[str] = set()
    for tok in source_tokens:
        for candidate in (
            (tok, tok[2:]) if tok.startswith("ال") and len(tok) >= 5 else (tok,)
        ):
            if candidate not in seen:
                seen.add(candidate)
                expanded.append(candidate)
                if len(expanded) >= max_tokens:
                    return expanded
    return expanded


def build_or_tsquery(query_text: str) -> str | None:
    """Build a safe OR `to_tsquery('simple', ...)` expression (never raw user punctuation)."""
    tokens = extract_search_tokens(query_text)
    if not tokens:
        return None
    return " | ".join(tokens)


def classify_display_note_status(display_note: str | None) -> MeasureStatus:
    """Classify a recipe ingredient display note into verified / taste_only / unverified."""
    note = (display_note or "").strip()
    if note.startswith("[UNVERIFIED_UNIT]"):
        return "unverified"
    if note.startswith("[TASTE_ONLY]"):
        return "taste_only"
    return "verified"


def compute_rrf_score(
    *,
    vector_rank: int | None,
    fts_rank: int | None,
    pantry_coverage_ratio: Decimal = Decimal("0"),
    near_expiry_hits: int = 0,
    rrf_k: int = DEFAULT_RRF_K,
    vector_weight: Decimal = Decimal("1.0"),
    fts_weight: Decimal = Decimal("1.0"),
    pantry_weight: Decimal = Decimal("0.03"),
    near_expiry_weight: Decimal = Decimal("0.02"),
) -> Decimal:
    """Compute exact `Decimal` Reciprocal Rank Fusion score + pantry/expiry boosts."""
    if rrf_k <= 0:
        raise ValueError("rrf_k must be > 0")
    if near_expiry_hits < 0:
        raise ValueError("near_expiry_hits must be >= 0")

    cov = _require_decimal(pantry_coverage_ratio, "pantry_coverage_ratio")
    if cov < Decimal("0") or cov > Decimal("1"):
        raise ValueError("pantry_coverage_ratio must be between 0 and 1")

    w_vec = _require_decimal(vector_weight, "vector_weight")
    w_fts = _require_decimal(fts_weight, "fts_weight")
    w_pantry = _require_decimal(pantry_weight, "pantry_weight")
    w_expiry = _require_decimal(near_expiry_weight, "near_expiry_weight")

    score = Decimal("0")
    if vector_rank is not None:
        if vector_rank <= 0:
            raise ValueError("vector_rank must be >= 1 when provided")
        score += w_vec / Decimal(rrf_k + vector_rank)
    if fts_rank is not None:
        if fts_rank <= 0:
            raise ValueError("fts_rank must be >= 1 when provided")
        score += w_fts / Decimal(rrf_k + fts_rank)

    score += cov * w_pantry
    if near_expiry_hits > 0:
        # Cap boost gently at 3 near-expiry hits so relevance stays primary
        score += Decimal(min(near_expiry_hits, 3)) * w_expiry

    return score.quantize(SCORE_QUANT, rounding=ROUND_HALF_UP)


def embed_query_text(
    query_text: str,
    *,
    settings: Settings | None = None,
) -> list[float]:
    """Generate a query embedding via Gemini API (call OUTSIDE any DB transaction)."""
    cleaned = (query_text or "").strip()
    if not cleaned:
        raise EmbeddingServiceError("query_text cannot be empty when embedding")

    cfg = settings or get_settings()
    if cfg.gemini_api_key is None:
        raise EmbeddingServiceError("GEMINI_API_KEY is not configured")

    try:
        client = genai.Client(api_key=cfg.gemini_api_key.get_secret_value())
        response = client.models.embed_content(
            model=cfg.gemini_embedding_model,
            contents=[cleaned],
            config=types.EmbedContentConfig(output_dimensionality=cfg.embedding_dimensions),
        )
    except Exception as exc:
        raise EmbeddingServiceError(f"Failed to embed query text: {exc}") from exc

    if not response.embeddings or not response.embeddings[0].values:
        raise EmbeddingServiceError("Gemini embedding response was empty")

    vector = list(response.embeddings[0].values)
    if len(vector) != cfg.embedding_dimensions:
        raise EmbeddingServiceError(
            f"Expected {cfg.embedding_dimensions}-dim embedding, got {len(vector)}"
        )
    return vector


def _load_declaration_maps(
    conn: Any,
    *,
    ingredient_ids: Collection[UUID],
    product_ids: Collection[UUID],
    allergen_codes: Collection[AllergenCode],
) -> tuple[
    dict[tuple[UUID, str], AllergenDeclaration],
    dict[tuple[UUID, str], AllergenDeclaration],
]:
    """Batch-load dual-level `ingredient_allergens` and `product_allergens` rows."""
    ing_decls: dict[tuple[UUID, str], AllergenDeclaration] = {}
    prod_decls: dict[tuple[UUID, str], AllergenDeclaration] = {}
    codes_list = sorted(set(allergen_codes))
    if not codes_list:
        return ing_decls, prod_decls

    ing_list = list(set(ingredient_ids))
    if ing_list:
        rows = conn.execute(
            """
            SELECT ingredient_id, allergen_code, relation_type, is_verified
            FROM public.ingredient_allergens
            WHERE ingredient_id = ANY(%s::uuid[])
              AND allergen_code = ANY(%s::text[])
            """,
            (ing_list, codes_list),
        ).fetchall()
        for row in rows:
            ing_decls[(row["ingredient_id"], row["allergen_code"])] = AllergenDeclaration(
                relation_type=row["relation_type"],
                is_verified=bool(row["is_verified"]),
            )

    prod_list = list(set(product_ids))
    if prod_list:
        rows = conn.execute(
            """
            SELECT product_id, allergen_code, relation_type, is_verified
            FROM public.product_allergens
            WHERE product_id = ANY(%s::uuid[])
              AND allergen_code = ANY(%s::text[])
            """,
            (prod_list, codes_list),
        ).fetchall()
        for row in rows:
            prod_decls[(row["product_id"], row["allergen_code"])] = AllergenDeclaration(
                relation_type=row["relation_type"],
                is_verified=bool(row["is_verified"]),
            )

    return ing_decls, prod_decls


def fetch_safe_valid_pantry_ingredients(
    conn: Any,
    household_id: UUID,
    *,
    active_allergens: Collection[AllergenCode] = (),
    near_expiry_days: int = DEFAULT_NEAR_EXPIRY_DAYS,
) -> tuple[frozenset[UUID], frozenset[UUID]]:
    """Return `(valid_safe_ingredient_ids, near_expiry_safe_ingredient_ids)` for a household.

    Reads `public.v_user_inventory_status` so expiry is derived dynamically
    against `Africa/Cairo` `CURRENT_DATE`. `expired` and `unknown` batches are
    never returned. Packaged SKUs (`product_id IS NOT NULL`) are checked
    dual-level against `active_allergens` when constraints exist.
    """
    if near_expiry_days < 0:
        raise ValueError("near_expiry_days must be >= 0")

    rows = conn.execute(
        """
        SELECT ingredient_id, product_id, days_until_expiry
        FROM public.v_user_inventory_status
        WHERE household_id = %s
          AND derived_expiry_status = 'valid'
          AND quantity > 0
        """,
        (household_id,),
    ).fetchall()
    if not rows:
        return frozenset(), frozenset()

    codes = sorted(set(active_allergens))
    ing_decls: dict[tuple[UUID, str], AllergenDeclaration] = {}
    prod_decls: dict[tuple[UUID, str], AllergenDeclaration] = {}
    if codes:
        sku_rows = [r for r in rows if r.get("product_id") is not None]
        if sku_rows:
            ing_decls, prod_decls = _load_declaration_maps(
                conn,
                ingredient_ids=[r["ingredient_id"] for r in sku_rows],
                product_ids=[r["product_id"] for r in sku_rows],
                allergen_codes=codes,
            )

    valid_ids: set[UUID] = set()
    near_expiry_ids: set[UUID] = set()
    for row in rows:
        ing_id: UUID = row["ingredient_id"]
        prod_id: UUID | None = row.get("product_id")
        if codes and prod_id is not None:
            is_safe = all(
                classify_allergen_pair(
                    ing_decls.get((ing_id, code)),
                    prod_decls.get((prod_id, code)),
                )
                == "SAFE_VERIFIED"
                for code in codes
            )
            if not is_safe:
                continue

        valid_ids.add(ing_id)
        days_left = row.get("days_until_expiry")
        if days_left is not None and 0 <= int(days_left) <= near_expiry_days:
            near_expiry_ids.add(ing_id)

    return frozenset(valid_ids), frozenset(near_expiry_ids)


def _fetch_vector_candidates(
    conn: Any,
    *,
    vector_literal: str,
    candidate_pool_size: int,
    cuisine: str | None,
) -> list[dict[str, Any]]:
    cuisine_clause = "AND lower(r.cuisine) = lower(%s)" if cuisine else ""
    params: list[Any] = [vector_literal]
    if cuisine:
        params.append(cuisine.strip())
    params.extend([vector_literal, candidate_pool_size])
    return list(
        conn.execute(
            f"""
            SELECT
                r.id, r.slug, r.title_ar, r.title_en, r.cuisine, r.servings,
                r.prep_time_min, r.cook_time_min, r.instructions_ar, r.instructions_en,
                r.image_url, r.tags, r.data_source_id, r.source, r.source_url,
                r.license_status, r.is_verified,
                (r.embedding <=> %s::extensions.vector) AS cosine_distance
            FROM public.recipes r
            WHERE r.embedding IS NOT NULL
              AND r.source_url IS NOT NULL
              AND btrim(r.source_url) <> ''
              {cuisine_clause}
            ORDER BY r.embedding <=> %s::extensions.vector ASC, r.slug ASC
            LIMIT %s
            """,
            tuple(params),
        ).fetchall()
    )


def _fetch_lexical_candidates(
    conn: Any,
    *,
    or_tsquery: str,
    tokens: Sequence[str],
    candidate_pool_size: int,
    cuisine: str | None,
) -> list[dict[str, Any]]:
    like_patterns = [_escape_like_pattern(tok) for tok in tokens]
    cuisine_clause = "AND lower(r.cuisine) = lower(%s)" if cuisine else ""

    return list(
        conn.execute(
            f"""
            WITH fts_hits AS (
                SELECT
                    r.id,
                    ts_rank_cd(r.fts_vector, to_tsquery('simple', %s)) AS fts_rank_score
                FROM public.recipes r
                WHERE r.fts_vector @@ to_tsquery('simple', %s)
            ),
            alias_hits AS (
                SELECT
                    ri.recipe_id AS id,
                    count(DISTINCT ri.ingredient_id) AS ing_hit_count
                FROM public.recipe_ingredients ri
                JOIN public.ingredients i ON i.id = ri.ingredient_id
                LEFT JOIN public.ingredient_aliases ia ON ia.ingredient_id = i.id
                WHERE i.name_ar ILIKE ANY(%s::text[])
                   OR i.name_en ILIKE ANY(%s::text[])
                   OR i.slug ILIKE ANY(%s::text[])
                   OR ia.alias ILIKE ANY(%s::text[])
                GROUP BY ri.recipe_id
            ),
            combined AS (
                SELECT
                    COALESCE(f.id, a.id) AS id,
                    COALESCE(f.fts_rank_score, 0) AS fts_score,
                    COALESCE(a.ing_hit_count, 0) AS ing_hits
                FROM fts_hits f
                FULL OUTER JOIN alias_hits a ON a.id = f.id
            )
            SELECT
                r.id, r.slug, r.title_ar, r.title_en, r.cuisine, r.servings,
                r.prep_time_min, r.cook_time_min, r.instructions_ar, r.instructions_en,
                r.image_url, r.tags, r.data_source_id, r.source, r.source_url,
                r.license_status, r.is_verified,
                c.fts_score, c.ing_hits
            FROM combined c
            JOIN public.recipes r ON r.id = c.id
            WHERE r.source_url IS NOT NULL
              AND btrim(r.source_url) <> ''
              {cuisine_clause}
            ORDER BY c.ing_hits DESC, c.fts_score DESC, r.slug ASC
            LIMIT %s
            """,
            (
                or_tsquery,
                or_tsquery,
                like_patterns,
                like_patterns,
                like_patterns,
                like_patterns,
                *((cuisine.strip(),) if cuisine else ()),
                candidate_pool_size,
            ),
        ).fetchall()
    )


def _fetch_pantry_candidates(
    conn: Any,
    *,
    valid_ingredient_ids: Collection[UUID],
    near_expiry_ingredient_ids: Collection[UUID],
    candidate_pool_size: int,
    cuisine: str | None,
) -> list[dict[str, Any]]:
    cuisine_clause = "AND lower(r.cuisine) = lower(%s)" if cuisine else ""
    valid_list = list(valid_ingredient_ids)
    near_list = list(near_expiry_ingredient_ids)

    if not valid_list:
        params: list[Any] = [*( (cuisine.strip(),) if cuisine else () ), candidate_pool_size]
        return list(
            conn.execute(
                f"""
                SELECT
                    r.id, r.slug, r.title_ar, r.title_en, r.cuisine, r.servings,
                    r.prep_time_min, r.cook_time_min, r.instructions_ar, r.instructions_en,
                    r.image_url, r.tags, r.data_source_id, r.source, r.source_url,
                    r.license_status, r.is_verified
                FROM public.recipes r
                WHERE r.source_url IS NOT NULL
                  AND btrim(r.source_url) <> ''
                  {cuisine_clause}
                ORDER BY r.is_verified DESC, r.slug ASC
                LIMIT %s
                """,
                tuple(params),
            ).fetchall()
        )

    params = [
        valid_list,
        near_list,
        valid_list,
        *((cuisine.strip(),) if cuisine else ()),
        candidate_pool_size,
    ]
    return list(
        conn.execute(
            f"""
            SELECT
                r.id, r.slug, r.title_ar, r.title_en, r.cuisine, r.servings,
                r.prep_time_min, r.cook_time_min, r.instructions_ar, r.instructions_en,
                r.image_url, r.tags, r.data_source_id, r.source, r.source_url,
                r.license_status, r.is_verified,
                count(DISTINCT ri.ingredient_id) FILTER (
                    WHERE ri.ingredient_id = ANY(%s::uuid[]) AND ri.is_optional = false
                ) AS valid_hits,
                count(DISTINCT ri.ingredient_id) FILTER (
                    WHERE ri.ingredient_id = ANY(%s::uuid[]) AND ri.is_optional = false
                ) AS near_hits
            FROM public.recipes r
            JOIN public.recipe_ingredients ri ON ri.recipe_id = r.id
            WHERE r.source_url IS NOT NULL
              AND btrim(r.source_url) <> ''
              AND ri.ingredient_id = ANY(%s::uuid[])
              {cuisine_clause}
            GROUP BY r.id
            ORDER BY near_hits DESC, valid_hits DESC, r.slug ASC
            LIMIT %s
            """,
            tuple(params),
        ).fetchall()
    )


def _evaluate_candidates_allergens_sql(
    conn: Any,
    *,
    recipe_ids: Sequence[UUID],
    active_allergens: Sequence[AllergenCode],
) -> dict[UUID, dict[AllergenCode, AllergenSafetyState]]:
    """Call `public.fn_evaluate_recipe_allergen` in SQL for every `(recipe, allergen)` pair."""
    matrix: dict[UUID, dict[AllergenCode, AllergenSafetyState]] = {}
    if not recipe_ids or not active_allergens:
        return matrix

    rows = conn.execute(
        """
        SELECT
            r.id AS recipe_id,
            ac.code AS allergen_code,
            public.fn_evaluate_recipe_allergen(r.id, ac.code) AS safety_state
        FROM unnest(%s::uuid[]) AS r(id)
        CROSS JOIN unnest(%s::text[]) AS ac(code)
        """,
        (list(recipe_ids), list(active_allergens)),
    ).fetchall()
    for row in rows:
        matrix.setdefault(row["recipe_id"], {})[row["allergen_code"]] = row["safety_state"]
    return matrix


def _load_recipe_ingredients_map(
    conn: Any,
    recipe_ids: Sequence[UUID],
) -> dict[UUID, list[RecipeIngredientLine]]:
    """Batch-load ingredient lines for all eligible recipe IDs in a single query."""
    grouped: dict[UUID, list[RecipeIngredientLine]] = {}
    if not recipe_ids:
        return grouped

    rows = conn.execute(
        """
        SELECT
            ri.recipe_id,
            ri.ingredient_id,
            i.slug,
            i.name_ar,
            i.name_en,
            ri.quantity,
            ri.unit,
            ri.canonical_qty,
            ri.canonical_unit,
            ri.is_optional,
            ri.display_note
        FROM public.recipe_ingredients ri
        JOIN public.ingredients i ON i.id = ri.ingredient_id
        WHERE ri.recipe_id = ANY(%s::uuid[])
        ORDER BY ri.is_optional ASC, i.slug ASC
        """,
        (list(recipe_ids),),
    ).fetchall()
    for row in rows:
        grouped.setdefault(row["recipe_id"], []).append(
            RecipeIngredientLine(
                ingredient_id=row["ingredient_id"],
                slug=row["slug"],
                name_ar=row["name_ar"],
                name_en=row["name_en"],
                quantity=Decimal(str(row["quantity"])),
                unit=row["unit"],
                canonical_qty=Decimal(str(row["canonical_qty"])),
                canonical_unit=row["canonical_unit"],
                is_optional=bool(row["is_optional"]),
                display_note=row["display_note"],
                measure_status=classify_display_note_status(row["display_note"]),
            )
        )
    return grouped


def _resolve_query_embedding(
    *,
    query_text: str,
    query_embedding: Sequence[float] | None,
    embed_fn: Callable[[str], Sequence[float]] | None,
    or_tsquery: str | None,
    allow_fts_fallback: bool,
    expected_dimensions: int,
) -> tuple[str | None, bool]:
    """Return `(vector_literal_or_none, fell_back_to_fts)` without masking strict errors."""
    if query_embedding is not None:
        return format_vector_literal(
            query_embedding, expected_dimensions=expected_dimensions
        ), False

    if embed_fn is None or not query_text.strip():
        return None, False

    try:
        vec = embed_fn(query_text)
        return format_vector_literal(vec, expected_dimensions=expected_dimensions), False
    except EmbeddingServiceError:
        if allow_fts_fallback and or_tsquery:
            return None, True
        raise
    except Exception as exc:
        if allow_fts_fallback and or_tsquery:
            return None, True
        raise EmbeddingServiceError(f"Query embedding failed: {exc}") from exc


def retrieve_hybrid_recipes(
    conn: Any,
    *,
    query_text: str = "",
    query_embedding: Sequence[float] | None = None,
    embed_fn: Callable[[str], Sequence[float]] | None = None,
    household_id: UUID | None = None,
    constraints: Sequence[DietaryConstraintOut] | None = None,
    target_scope: TargetScope = "whole_household",
    target_member_ids: Collection[UUID] | None = None,
    active_member_profile_ids: Collection[UUID] | None = None,
    explicit_sku_by_ingredient: Mapping[UUID, UUID] | None = None,
    cuisine: str | None = None,
    top_k: int = DEFAULT_TOP_K,
    candidate_pool_size: int = DEFAULT_CANDIDATE_POOL,
    near_expiry_days: int = DEFAULT_NEAR_EXPIRY_DAYS,
    allow_fts_fallback: bool = True,
    expected_dimensions: int = 768,
) -> HybridRetrievalResult:
    """Retrieve safe, citation-grounded recipes via Hybrid RAG + deterministic SQL guardrails.

    Safety invariants:
    - Any recipe failing `SAFE_VERIFIED` across active household allergens
      (under `target_scope`) is hard-excluded from `result.recipes`.
    - When `explicit_sku_by_ingredient` is provided, dual-level SKU safety
      (`ingredient_allergens` + `product_allergens`) is also enforced.
    - Pantry matching strictly ignores `expired` and `unknown` batches.
    """
    if not 1 <= top_k <= MAX_TOP_K:
        raise ValueError(f"top_k must be between 1 and {MAX_TOP_K}")
    if candidate_pool_size < top_k:
        candidate_pool_size = max(top_k, DEFAULT_CANDIDATE_POOL)

    cleaned_query = (query_text or "").strip()
    active_allergens = tuple(
        sorted(
            extract_active_allergen_codes(
                constraints or (),
                target_scope=target_scope,
                target_member_ids=target_member_ids,
                active_member_profile_ids=active_member_profile_ids,
            )
        )
    )

    tokens = extract_search_tokens(cleaned_query)
    or_tsquery = " | ".join(tokens) if tokens else None

    vector_literal, _ = _resolve_query_embedding(
        query_text=cleaned_query,
        query_embedding=query_embedding,
        embed_fn=embed_fn,
        or_tsquery=or_tsquery,
        allow_fts_fallback=allow_fts_fallback,
        expected_dimensions=expected_dimensions,
    )

    valid_pantry_ids: frozenset[UUID] = frozenset()
    near_expiry_pantry_ids: frozenset[UUID] = frozenset()
    if household_id is not None:
        valid_pantry_ids, near_expiry_pantry_ids = fetch_safe_valid_pantry_ingredients(
            conn,
            household_id,
            active_allergens=active_allergens,
            near_expiry_days=near_expiry_days,
        )

    candidates: dict[UUID, dict[str, Any]] = {}
    vector_ranks: dict[UUID, int] = {}
    cosine_distances: dict[UUID, Decimal | None] = {}
    fts_ranks: dict[UUID, int] = {}

    if vector_literal is not None:
        for rank, row in enumerate(
            _fetch_vector_candidates(
                conn,
                vector_literal=vector_literal,
                candidate_pool_size=candidate_pool_size,
                cuisine=cuisine,
            ),
            start=1,
        ):
            rid: UUID = row["id"]
            candidates.setdefault(rid, row)
            vector_ranks[rid] = rank
            cosine_distances[rid] = _to_decimal_or_none(
                row.get("cosine_distance"), SCORE_QUANT
            )

    if or_tsquery is not None and tokens:
        for rank, row in enumerate(
            _fetch_lexical_candidates(
                conn,
                or_tsquery=or_tsquery,
                tokens=tokens,
                candidate_pool_size=candidate_pool_size,
                cuisine=cuisine,
            ),
            start=1,
        ):
            rid = row["id"]
            candidates.setdefault(rid, row)
            fts_ranks[rid] = rank

    retrieval_mode: RetrievalMode
    if vector_literal is not None and or_tsquery is not None:
        retrieval_mode = "hybrid"
    elif vector_literal is not None:
        retrieval_mode = "vector_only"
    elif or_tsquery is not None:
        retrieval_mode = "fts_only"
    else:
        retrieval_mode = "pantry_only"
        for row in _fetch_pantry_candidates(
            conn,
            valid_ingredient_ids=valid_pantry_ids,
            near_expiry_ingredient_ids=near_expiry_pantry_ids,
            candidate_pool_size=candidate_pool_size,
            cuisine=cuisine,
        ):
            candidates.setdefault(row["id"], row)

    if not candidates:
        return HybridRetrievalResult(
            query_text=cleaned_query,
            retrieval_mode=retrieval_mode,
            active_allergens=active_allergens,
            recipes=(),
            excluded_by_allergen=(),
            excluded_counts_by_state={},
            safety_notices_ar=(),
        )

    ordered_ids = list(candidates.keys())
    allergen_matrix = _evaluate_candidates_allergens_sql(
        conn,
        recipe_ids=ordered_ids,
        active_allergens=active_allergens,
    )

    eligible_ids: list[UUID] = []
    excluded: list[ExcludedRecipeDiagnostic] = []
    excluded_counts: dict[str, int] = {}
    safety_notices: list[str] = []
    seen_notices: set[str] = set()

    def _record_exclusion(
        recipe_row: Mapping[str, Any],
        worst_state: AllergenSafetyState,
        notices: Sequence[str],
    ) -> None:
        excluded_counts[worst_state] = excluded_counts.get(worst_state, 0) + 1
        excluded.append(
            ExcludedRecipeDiagnostic(
                recipe_id=recipe_row["id"],
                slug=recipe_row["slug"],
                title_ar=recipe_row["title_ar"],
                title_en=recipe_row["title_en"],
                worst_state=worst_state,
                notices_ar=tuple(notices),
            )
        )
        for msg in notices:
            if msg not in seen_notices:
                seen_notices.add(msg)
                safety_notices.append(msg)

    for rid in ordered_ids:
        row = candidates[rid]
        if not active_allergens:
            eligible_ids.append(rid)
            continue

        state_map = allergen_matrix.get(rid, {})
        states = [state_map.get(code, "UNKNOWN") for code in active_allergens]
        worst_state = aggregate_safety_states(states)
        if worst_state == "SAFE_VERIFIED":
            eligible_ids.append(rid)
            continue

        notices = [
            msg
            for code in active_allergens
            if (msg := format_allergen_notice_ar(code, state_map.get(code, "UNKNOWN")))
            is not None
        ]
        _record_exclusion(row, worst_state, notices)

    ingredients_map = _load_recipe_ingredients_map(conn, eligible_ids)

    sku_ing_decls: dict[tuple[UUID, str], AllergenDeclaration] = {}
    sku_prod_decls: dict[tuple[UUID, str], AllergenDeclaration] = {}
    sku_map = explicit_sku_by_ingredient or {}
    if active_allergens and sku_map and eligible_ids:
        referenced_ing_ids = {
            line.ingredient_id
            for rid in eligible_ids
            for line in ingredients_map.get(rid, ())
        }
        bound_prod_ids = [
            sku_map[ing_id] for ing_id in referenced_ing_ids if ing_id in sku_map
        ]
        if bound_prod_ids:
            sku_ing_decls, sku_prod_decls = _load_declaration_maps(
                conn,
                ingredient_ids=referenced_ing_ids,
                product_ids=bound_prod_ids,
                allergen_codes=active_allergens,
            )

    ranked_recipes: list[RetrievedRecipe] = []
    for rid in eligible_ids:
        row = candidates[rid]
        lines = ingredients_map.get(rid, [])

        # Dual-level SKU check when concrete store products are bound to ingredients
        if active_allergens and sku_map:
            refs = [
                RecipeIngredientRef(
                    ingredient_id=line.ingredient_id,
                    is_optional=line.is_optional,
                    product_id=sku_map.get(line.ingredient_id),
                )
                for line in lines
            ]
            is_ok, evaluations = evaluate_recipe_for_allergens(
                refs,
                active_allergens,
                ingredient_decls=sku_ing_decls,
                product_decls=sku_prod_decls,
            )
            if not is_ok:
                worst = aggregate_safety_states([ev.state for ev in evaluations])
                notices = [ev.notice_ar for ev in evaluations if ev.notice_ar is not None]
                _record_exclusion(row, worst, notices)
                continue

        required_lines = [line for line in lines if not line.is_optional]
        matched_slugs = sorted(
            {
                line.slug
                for line in required_lines
                if line.ingredient_id in valid_pantry_ids
            }
        )
        near_slugs = sorted(
            {
                line.slug
                for line in required_lines
                if line.ingredient_id in near_expiry_pantry_ids
            }
        )
        missing_slugs = sorted(
            {
                line.slug
                for line in required_lines
                if line.ingredient_id not in valid_pantry_ids
            }
        )

        if required_lines:
            matched_req = sum(
                1 for line in required_lines if line.ingredient_id in valid_pantry_ids
            )
            coverage_ratio = (
                Decimal(matched_req) / Decimal(len(required_lines))
            ).quantize(RATIO_QUANT, rounding=ROUND_HALF_UP)
        else:
            coverage_ratio = Decimal("0.0000")

        score = compute_rrf_score(
            vector_rank=vector_ranks.get(rid),
            fts_rank=fts_ranks.get(rid),
            pantry_coverage_ratio=coverage_ratio,
            near_expiry_hits=len(near_slugs),
        )
        citation = RecipeCitation(
            recipe_id=rid,
            slug=row["slug"],
            title_ar=row["title_ar"],
            title_en=row["title_en"],
            source=row["source"],
            source_url=row["source_url"],
            data_source_id=row.get("data_source_id"),
            license_status=row["license_status"],
            is_verified=bool(row["is_verified"]),
        )
        ranked_recipes.append(
            RetrievedRecipe(
                recipe_id=rid,
                slug=row["slug"],
                title_ar=row["title_ar"],
                title_en=row["title_en"],
                cuisine=row.get("cuisine"),
                servings=int(row["servings"]),
                prep_time_min=row.get("prep_time_min"),
                cook_time_min=row.get("cook_time_min"),
                instructions_ar=row.get("instructions_ar"),
                instructions_en=row.get("instructions_en"),
                image_url=row.get("image_url"),
                tags=tuple(row.get("tags") or ()),
                citation=citation,
                rrf_score=score,
                vector_rank=vector_ranks.get(rid),
                fts_rank=fts_ranks.get(rid),
                cosine_distance=cosine_distances.get(rid),
                ingredients=tuple(lines),
                matched_pantry_slugs=tuple(matched_slugs),
                near_expiry_matched_slugs=tuple(near_slugs),
                missing_ingredient_slugs=tuple(missing_slugs),
                pantry_coverage_ratio=coverage_ratio,
                has_unverified_units=any(
                    line.measure_status == "unverified" for line in required_lines
                ),
            )
        )

    ranked_recipes.sort(key=lambda rec: (-rec.rrf_score, rec.slug))
    return HybridRetrievalResult(
        query_text=cleaned_query,
        retrieval_mode=retrieval_mode,
        active_allergens=active_allergens,
        recipes=tuple(ranked_recipes[:top_k]),
        excluded_by_allergen=tuple(excluded),
        excluded_counts_by_state=excluded_counts,
        safety_notices_ar=tuple(safety_notices),
    )
