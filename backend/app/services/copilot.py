"""Grounded Gemini Copilot & deterministic `per_100g` comparison service.

Enforces `AGENTS.md` §2 Principle 8, §5 #3, §6 & §8:
- Zero LLM math: all `per_100g` nutrition, protein density, price comparison,
  and ranking logic uses pure Python `Decimal` (`ROUND_HALF_UP`).
- Internal LLM schema (`_LlmCopilotDraft`) contains NO numeric price, calorie,
  quantity, or allergen-status fields; Python attaches all verified numbers,
  `RecipeCitation` provenance (`source_url`), and `safety_notices_ar`.
- Zero hallucinated recipes/SKUs: any slug returned by Gemini outside
  `retrieval.recipes` is stripped immediately; empty safe results refuse
  honestly without invoking the LLM.
- Zero DB connection hold: `generate_grounded_copilot_answer()` runs outside
  any DB transaction.
- Multi-model fallback (`cfg.gemini_model` -> `gemini-3.5-flash-lite` ->
  `gemini-3.8-flash`) plus a deterministic Arabic fallback if all LLM calls
  fail or `GEMINI_API_KEY` is unconfigured.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
import json
import re
from typing import Any, Literal
from uuid import UUID

from google import genai
from google.genai import types
from pydantic import BaseModel, Field

from app.config import Settings, get_settings
from app.services.rag import HybridRetrievalResult, RecipeCitation, RetrievedRecipe

PreparationState = Literal["raw", "cooked", "as_sold"]
ComparisonMetric = Literal[
    "protein_100g",
    "calories_100g",
    "fiber_100g",
    "sugar_100g",
    "fat_100g",
    "carbs_100g",
    "sodium_mg_100g",
    "price_per_100g_egp",
    "protein_per_100_kcal",
]
GenerationMode = Literal[
    "llm_grounded",
    "deterministic_fallback",
    "clarification_needed",
    "no_safe_match",
]

DEFAULT_FALLBACK_MODELS: tuple[str, ...] = ("gemini-3.5-flash-lite", "gemini-3.8-flash")
PRICE_QUANT = Decimal("0.01")
NUTRIENT_QUANT = Decimal("0.01")
_HIGHER_IS_BETTER_DEFAULTS: frozenset[str] = frozenset(
    {"protein_100g", "fiber_100g", "protein_per_100_kcal"}
)
_METRIC_LABELS_AR: dict[str, str] = {
    "protein_100g": "البروتين لكل 100جم",
    "calories_100g": "السعرات لكل 100جم",
    "fiber_100g": "الألياف لكل 100جم",
    "sugar_100g": "السكر لكل 100جم",
    "fat_100g": "الدهون لكل 100جم",
    "carbs_100g": "الكربوهيدرات لكل 100جم",
    "sodium_mg_100g": "الصوديوم (مجم) لكل 100جم",
    "price_per_100g_egp": "السعر لكل 100جم (ج.م)",
    "protein_per_100_kcal": "جرامات البروتين لكل 100 سعرة",
}
_STATE_LABELS_AR: dict[str, str] = {
    "raw": "خام",
    "cooked": "مطبوخ",
    "as_sold": "كما يُباع",
}

_TOKEN_RE = re.compile(r"[a-z0-9]+|[\u0621-\u064A]+")
_GENERIC_QUERY_TOKENS: frozenset[str] = frozenset(
    {
        "اكل",
        "أكل",
        "اكلة",
        "أكلة",
        "اكلاتي",
        "وجبة",
        "وجبات",
        "وصفة",
        "وصفات",
        "طبخ",
        "اطبخ",
        "أطبخ",
        "اقترح",
        "اقتراح",
        "ساعدني",
        "مساعدة",
        "عاوز",
        "عايز",
        "اريد",
        "أريد",
        "ممكن",
        "ايه",
        "إيه",
        "شو",
        "النهاردة",
        "اليوم",
        "غداء",
        "عشاء",
        "فطار",
        "food",
        "meal",
        "meals",
        "recipe",
        "recipes",
        "cook",
        "help",
        "hi",
        "hello",
        "suggest",
    }
)

_SYSTEM_INSTRUCTION = (
    "أنت مساعد المطبخ الذكي FoodWise AI باللهجة المصرية/العربية الواضحة.\n"
    "قواعد صارمة لا تقبل الاستثناء:\n"
    "1. اعتمد فقط على الوصفات والمقارنات الممررة لك في البيانات. يُمنع اختراع أي وصفة أو منتج أو سعر.\n"
    "2. لا تقم بأي حسابات رياضية أو تخمين أوزان أو أسعار أو سعرات أو كميات.\n"
    "3. استخدم فقط قيم `slug` الموجودة في قائمة `safe_recipes` داخل `recommended_reasons`.\n"
    "4. لا تدّعِ أبدًا أن وصفة `UNKNOWN` تحتوي على مسبب حساسية؛ قل إنها غير مؤكد خلوها فقط.\n"
    "5. أجب بإيجاز ووضوح ومباشرة."
)


class _LlmRecipeReason(BaseModel):
    """Structured LLM justification for one retrieved safe recipe (no math/prices)."""

    slug: str = Field(..., min_length=1, max_length=120)
    reason_ar: str = Field(..., min_length=1, max_length=320)


class _LlmCopilotDraft(BaseModel):
    """Strictly grounded Pydantic v2 schema passed to Gemini `response_schema`."""

    answer_ar: str = Field(..., min_length=1, max_length=1200)
    recommended_reasons: list[_LlmRecipeReason] = Field(default_factory=list, max_length=10)
    follow_up_tip_ar: str | None = Field(default=None, max_length=280)


@dataclass(frozen=True)
class NutritionComparisonItem:
    """Normalized per-100g nutrition & optional price observation for one item."""

    item_kind: Literal["ingredient", "product"]
    item_id: UUID
    slug_or_barcode: str
    name_ar: str
    name_en: str
    state: PreparationState
    calories_100g: Decimal | None
    protein_100g: Decimal | None
    carbs_100g: Decimal | None
    fat_100g: Decimal | None
    sugar_100g: Decimal | None
    fiber_100g: Decimal | None
    sodium_mg_100g: Decimal | None
    protein_per_100_kcal: Decimal | None
    price_egp: Decimal | None
    price_per_100g_egp: Decimal | None
    price_observed_at: datetime | None
    is_estimated: bool
    is_verified: bool
    source_url: str | None


@dataclass(frozen=True)
class Per100gComparisonResult:
    """Deterministic ranking across items per 100g (or per 100 kcal)."""

    metric: ComparisonMetric
    higher_is_better: bool
    ranked_items: tuple[NutritionComparisonItem, ...]
    unranked_items: tuple[NutritionComparisonItem, ...]
    winner_slug_or_barcode: str | None
    state_mismatch_warning_ar: str | None
    summary_ar: str


@dataclass(frozen=True)
class GroundedRecipeRecommendation:
    """Single safe recipe recommendation with Python-attached provenance & pantry state."""

    recipe_id: UUID
    slug: str
    title_ar: str
    title_en: str
    reason_ar: str
    source_url: str
    is_verified_recipe: bool
    matched_pantry_slugs: tuple[str, ...]
    near_expiry_matched_slugs: tuple[str, ...]
    missing_ingredient_slugs: tuple[str, ...]
    pantry_coverage_ratio: Decimal
    has_unverified_units: bool


@dataclass(frozen=True)
class CopilotAnswer:
    """Complete grounded Copilot response ready for API serialization."""

    answer_ar: str
    generation_mode: GenerationMode
    model_used: str | None
    needs_clarification: bool
    clarifying_question_ar: str | None
    recommendations: tuple[GroundedRecipeRecommendation, ...]
    safety_notices_ar: tuple[str, ...]
    excluded_counts_by_state: dict[str, int]
    comparison: Per100gComparisonResult | None
    citations: tuple[RecipeCitation, ...]


def _require_decimal(value: Decimal | int, name: str) -> Decimal:
    if isinstance(value, bool) or isinstance(value, float):
        raise TypeError(f"{name} must be Decimal or int, never float or bool")
    return Decimal(value)


def _to_decimal_or_none(value: Any, quant: Decimal) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool) or isinstance(value, float):
        raise TypeError("Numeric nutrition/price values must be Decimal, int, or str")
    return Decimal(str(value)).quantize(quant, rounding=ROUND_HALF_UP)


def compute_price_per_100g(
    price_egp: Decimal | int,
    canonical_pack_g_ml: Decimal | int,
) -> Decimal:
    """Compute exact `Decimal` price per 100g/100ml."""
    price = _require_decimal(price_egp, "price_egp")
    pack = _require_decimal(canonical_pack_g_ml, "canonical_pack_g_ml")
    if price < Decimal("0"):
        raise ValueError("price_egp must be >= 0")
    if pack <= Decimal("0"):
        raise ValueError("canonical_pack_g_ml must be > 0")
    return (price * Decimal("100") / pack).quantize(PRICE_QUANT, rounding=ROUND_HALF_UP)


def compute_protein_per_100_kcal(
    protein_100g: Decimal | None,
    calories_100g: Decimal | None,
) -> Decimal | None:
    """Compute exact `Decimal` grams of protein per 100 kcal."""
    if protein_100g is None or calories_100g is None:
        return None
    protein = _require_decimal(protein_100g, "protein_100g")
    calories = _require_decimal(calories_100g, "calories_100g")
    if protein < Decimal("0"):
        raise ValueError("protein_100g must be >= 0")
    if calories <= Decimal("0"):
        return None
    return (protein * Decimal("100") / calories).quantize(
        NUTRIENT_QUANT, rounding=ROUND_HALF_UP
    )


def compare_items_per_100g(
    items: Sequence[NutritionComparisonItem],
    *,
    metric: ComparisonMetric = "protein_100g",
    higher_is_better: bool | None = None,
) -> Per100gComparisonResult:
    """Deterministically rank items on a `per_100g` (or `per_100_kcal`) metric."""
    if metric not in _METRIC_LABELS_AR:
        raise ValueError(f"Unsupported comparison metric: {metric!r}")

    direction = (
        higher_is_better
        if higher_is_better is not None
        else (metric in _HIGHER_IS_BETTER_DEFAULTS)
    )

    ranked_src: list[tuple[Decimal, NutritionComparisonItem]] = []
    unranked: list[NutritionComparisonItem] = []
    for item in items:
        val = getattr(item, metric)
        if val is None:
            unranked.append(item)
        else:
            ranked_src.append((val, item))

    ranked_src.sort(
        key=lambda pair: (
            -pair[0] if direction else pair[0],
            pair[1].slug_or_barcode,
        )
    )
    ranked = tuple(item for _, item in ranked_src)

    states = sorted({item.state for item in ranked})
    state_warning: str | None = None
    if len(states) > 1:
        labels = " مقابل ".join(_STATE_LABELS_AR.get(s, s) for s in states)
        state_warning = (
            f"تنبيه: المقارنة تجمع بين حالات تحضير مختلفة ({labels})، "
            "فقد تختلف القيم الغذائية لنفس الوزن."
        )

    winner_key: str | None = None
    label = _METRIC_LABELS_AR[metric]
    if not ranked:
        summary_ar = f"لا تتوفر بيانات موثقة لمقياس {label} للمقارنة بين العناصر المحددة."
    else:
        winner = ranked[0]
        winner_key = winner.slug_or_barcode
        winner_val = getattr(winner, metric)
        state_ar = _STATE_LABELS_AR.get(winner.state, winner.state)
        est_note = " (تقديري)" if any(it.is_estimated for it in ranked) else ""
        summary_ar = (
            f"الأفضل حسب {label}: {winner.name_ar} ({state_ar}) "
            f"بقيمة {winner_val}{est_note}."
        )
        if state_warning:
            summary_ar = f"{summary_ar} {state_warning}"

    return Per100gComparisonResult(
        metric=metric,
        higher_is_better=direction,
        ranked_items=ranked,
        unranked_items=tuple(unranked),
        winner_slug_or_barcode=winner_key,
        state_mismatch_warning_ar=state_warning,
        summary_ar=summary_ar,
    )


def detect_ambiguous_query(
    query_text: str,
    *,
    has_pantry_context: bool = False,
    has_comparison: bool = False,
) -> str | None:
    """Return an Arabic clarifying question if query is too vague to search safely."""
    if has_pantry_context or has_comparison:
        return None

    cleaned = (query_text or "").strip()
    if len(cleaned) < 2:
        return "ممكن توضح عاوز تطبخ إيه تحديدًا (مثال: مكونات متوفرة عندك، ميزانية، أو نوع أكلة)؟"

    tokens = _TOKEN_RE.findall(cleaned.lower())
    if not tokens:
        return "ممكن تكتب اسم أكلة أو مكون واضح عشان أساعدك بدقة؟"

    if all(tok in _GENERIC_QUERY_TOKENS for tok in tokens):
        return (
            "ممكن تحدد أكتر: هل بتدور على أكلة سريعة، غنية بالبروتين، "
            "بمكونات معينة في البيت، ولا مقارنة بين منتجات؟"
        )
    return None


def build_model_fallback_chain(
    primary_model: str | None,
    fallback_models: Sequence[str] = DEFAULT_FALLBACK_MODELS,
) -> tuple[str, ...]:
    """Return deduplicated ordered model names starting with `primary_model`."""
    chain: list[str] = []
    for raw in (primary_model, *fallback_models):
        name = (raw or "").strip()
        if name and name not in chain:
            chain.append(name)
    return tuple(chain)


def _default_reason_for_recipe(rec: RetrievedRecipe) -> str:
    parts: list[str] = []
    if rec.near_expiry_matched_slugs:
        parts.append(
            f"بتستغل مكونات قربت تنتهي عندك ({', '.join(rec.near_expiry_matched_slugs)})"
        )
    elif rec.matched_pantry_slugs:
        parts.append(f"عندك من مكوناتها ({', '.join(rec.matched_pantry_slugs)})")
    if rec.missing_ingredient_slugs:
        parts.append(f"ينقصها ({', '.join(rec.missing_ingredient_slugs[:4])})")
    if rec.has_unverified_units:
        parts.append("بعض الوحدات منزلية غير موثقة بالجرام")
    return " — ".join(parts) if parts else f"وصفة موثقة المصدر ({rec.citation.source})."


def _to_recommendation(
    rec: RetrievedRecipe,
    reason_ar: str,
) -> GroundedRecipeRecommendation:
    return GroundedRecipeRecommendation(
        recipe_id=rec.recipe_id,
        slug=rec.slug,
        title_ar=rec.title_ar,
        title_en=rec.title_en,
        reason_ar=reason_ar.strip() or _default_reason_for_recipe(rec),
        source_url=rec.citation.source_url,
        is_verified_recipe=rec.citation.is_verified,
        matched_pantry_slugs=rec.matched_pantry_slugs,
        near_expiry_matched_slugs=rec.near_expiry_matched_slugs,
        missing_ingredient_slugs=rec.missing_ingredient_slugs,
        pantry_coverage_ratio=rec.pantry_coverage_ratio,
        has_unverified_units=rec.has_unverified_units,
    )


def build_deterministic_copilot_reply(
    retrieval: HybridRetrievalResult,
    *,
    comparison: Per100gComparisonResult | None = None,
) -> CopilotAnswer:
    """Build a fully grounded Arabic answer using zero LLM calls."""
    recs = tuple(
        _to_recommendation(rec, _default_reason_for_recipe(rec))
        for rec in retrieval.recipes
    )
    citations = tuple(rec.citation for rec in retrieval.recipes)

    lines: list[str] = []
    if comparison is not None:
        lines.append(comparison.summary_ar)
    if recs:
        titles = "، ".join(r.title_ar for r in recs[:3])
        lines.append(f"لقيت لك {len(recs)} وصفات مطابقة وآمنة: {titles}.")
    elif comparison is None:
        lines.append("مفيش وصفات آمنة وموثقة مطابقة للطلب ده حاليًا في قاعدة البيانات.")
    if retrieval.safety_notices_ar:
        lines.append("تنبيهات السلامة: " + " | ".join(retrieval.safety_notices_ar[:3]))

    return CopilotAnswer(
        answer_ar="\n".join(lines),
        generation_mode="deterministic_fallback",
        model_used=None,
        needs_clarification=False,
        clarifying_question_ar=None,
        recommendations=recs,
        safety_notices_ar=retrieval.safety_notices_ar,
        excluded_counts_by_state=dict(retrieval.excluded_counts_by_state),
        comparison=comparison,
        citations=citations,
    )


def _build_grounding_prompt(
    *,
    query_text: str,
    retrieval: HybridRetrievalResult,
    comparison: Per100gComparisonResult | None,
) -> str:
    payload: dict[str, Any] = {
        "user_query": query_text,
        "active_allergens": list(retrieval.active_allergens),
        "safe_recipes": [
            {
                "slug": rec.slug,
                "title_ar": rec.title_ar,
                "title_en": rec.title_en,
                "cuisine": rec.cuisine,
                "matched_pantry_slugs": list(rec.matched_pantry_slugs),
                "near_expiry_matched_slugs": list(rec.near_expiry_matched_slugs),
                "missing_ingredient_slugs": list(rec.missing_ingredient_slugs),
                "has_unverified_units": rec.has_unverified_units,
            }
            for rec in retrieval.recipes
        ],
        "excluded_counts_by_state": retrieval.excluded_counts_by_state,
        "safety_notices_ar": list(retrieval.safety_notices_ar),
    }
    if comparison is not None:
        payload["per_100g_comparison"] = {
            "metric": comparison.metric,
            "winner_slug_or_barcode": comparison.winner_slug_or_barcode,
            "state_mismatch_warning_ar": comparison.state_mismatch_warning_ar,
            "summary_ar": comparison.summary_ar,
        }
    return (
        "اشرح النتائج الآمنة التالية للمستخدم باختصار مع الالتزام التام بالقيم الممررة فقط:\n"
        + json.dumps(payload, ensure_ascii=False)
    )


def _row_to_ingredient_item(row: dict[str, Any]) -> NutritionComparisonItem:
    calories = _to_decimal_or_none(row.get("calories_100g"), NUTRIENT_QUANT)
    protein = _to_decimal_or_none(row.get("protein_100g"), NUTRIENT_QUANT)
    return NutritionComparisonItem(
        item_kind="ingredient",
        item_id=row["ingredient_id"],
        slug_or_barcode=row["slug"],
        name_ar=row["name_ar"],
        name_en=row["name_en"],
        state=row["state"],
        calories_100g=calories,
        protein_100g=protein,
        carbs_100g=_to_decimal_or_none(row.get("carbs_100g"), NUTRIENT_QUANT),
        fat_100g=_to_decimal_or_none(row.get("fat_100g"), NUTRIENT_QUANT),
        sugar_100g=_to_decimal_or_none(row.get("sugar_100g"), NUTRIENT_QUANT),
        fiber_100g=_to_decimal_or_none(row.get("fiber_100g"), NUTRIENT_QUANT),
        sodium_mg_100g=_to_decimal_or_none(row.get("sodium_mg_100g"), NUTRIENT_QUANT),
        protein_per_100_kcal=compute_protein_per_100_kcal(protein, calories),
        price_egp=None,
        price_per_100g_egp=None,
        price_observed_at=None,
        is_estimated=bool(row["is_estimated"]),
        is_verified=bool(row["is_verified"]),
        source_url=row.get("source_url"),
    )


def fetch_ingredient_nutrition_items(
    conn: Any,
    slugs: Sequence[str],
    *,
    preferred_state: PreparationState = "raw",
) -> list[NutritionComparisonItem]:
    """Fetch per-100g ingredient nutrition rows preferring `preferred_state` (`raw`/`cooked`/`as_sold`)."""
    cleaned = [s.strip().lower() for s in slugs if s and s.strip()]
    if not cleaned:
        return []

    rows = conn.execute(
        """
        SELECT DISTINCT ON (i.id)
            i.id AS ingredient_id,
            i.slug,
            i.name_ar,
            i.name_en,
            pn.state,
            pn.calories_100g,
            pn.protein_100g,
            pn.carbs_100g,
            pn.fat_100g,
            pn.sugar_100g,
            pn.fiber_100g,
            pn.sodium_mg_100g,
            pn.is_estimated,
            pn.is_verified,
            pn.source_url
        FROM public.ingredients i
        JOIN public.product_nutrition pn
          ON pn.ingredient_id = i.id
         AND pn.product_id IS NULL
        WHERE lower(i.slug) = ANY(%s::text[])
        ORDER BY
            i.id,
            (pn.state = %s) DESC,
            pn.is_verified DESC,
            pn.updated_at DESC
        """,
        (cleaned, preferred_state),
    ).fetchall()
    return [_row_to_ingredient_item(row) for row in rows]


def fetch_product_nutrition_items(
    conn: Any,
    product_ids: Sequence[UUID],
) -> list[NutritionComparisonItem]:
    """Fetch packaged product per-100g nutrition joined with latest price observation."""
    ids = list(dict.fromkeys(product_ids))
    if not ids:
        return []

    rows = conn.execute(
        """
        SELECT
            p.id AS product_id,
            p.barcode,
            p.name_ar,
            p.name_en,
            p.pack_size_canonical_g_ml,
            p.source_url AS product_source_url,
            p.is_estimated AS product_is_estimated,
            p.is_verified AS product_is_verified,
            pn.state,
            pn.calories_100g,
            pn.protein_100g,
            pn.carbs_100g,
            pn.fat_100g,
            pn.sugar_100g,
            pn.fiber_100g,
            pn.sodium_mg_100g,
            pn.is_estimated AS nutrition_is_estimated,
            pn.is_verified AS nutrition_is_verified,
            pn.source_url AS nutrition_source_url,
            lp.price AS latest_price,
            lp.price_per_100_base AS latest_price_per_100_base,
            lp.observed_at AS latest_price_observed_at
        FROM public.products p
        LEFT JOIN LATERAL (
            SELECT
                state, calories_100g, protein_100g, carbs_100g, fat_100g,
                sugar_100g, fiber_100g, sodium_mg_100g,
                is_estimated, is_verified, source_url
            FROM public.product_nutrition pn_sub
            WHERE pn_sub.product_id = p.id
            ORDER BY pn_sub.is_verified DESC, pn_sub.updated_at DESC
            LIMIT 1
        ) pn ON true
        LEFT JOIN LATERAL (
            SELECT price, price_per_100_base, observed_at
            FROM public.product_prices pp
            WHERE pp.product_id = p.id
            ORDER BY pp.observed_at DESC, pp.created_at DESC
            LIMIT 1
        ) lp ON true
        WHERE p.id = ANY(%s::uuid[])
        """,
        (ids,),
    ).fetchall()

    items: list[NutritionComparisonItem] = []
    for row in rows:
        calories = _to_decimal_or_none(row.get("calories_100g"), NUTRIENT_QUANT)
        protein = _to_decimal_or_none(row.get("protein_100g"), NUTRIENT_QUANT)
        latest_price = _to_decimal_or_none(row.get("latest_price"), PRICE_QUANT)
        price_100 = _to_decimal_or_none(row.get("latest_price_per_100_base"), PRICE_QUANT)
        pack_g_ml = row.get("pack_size_canonical_g_ml")
        if price_100 is None and latest_price is not None and pack_g_ml is not None:
            pack_dec = Decimal(str(pack_g_ml))
            if pack_dec > Decimal("0"):
                price_100 = compute_price_per_100g(latest_price, pack_dec)

        items.append(
            NutritionComparisonItem(
                item_kind="product",
                item_id=row["product_id"],
                slug_or_barcode=row["barcode"],
                name_ar=row["name_ar"],
                name_en=row["name_en"],
                state=row.get("state") or "as_sold",
                calories_100g=calories,
                protein_100g=protein,
                carbs_100g=_to_decimal_or_none(row.get("carbs_100g"), NUTRIENT_QUANT),
                fat_100g=_to_decimal_or_none(row.get("fat_100g"), NUTRIENT_QUANT),
                sugar_100g=_to_decimal_or_none(row.get("sugar_100g"), NUTRIENT_QUANT),
                fiber_100g=_to_decimal_or_none(row.get("fiber_100g"), NUTRIENT_QUANT),
                sodium_mg_100g=_to_decimal_or_none(row.get("sodium_mg_100g"), NUTRIENT_QUANT),
                protein_per_100_kcal=compute_protein_per_100_kcal(protein, calories),
                price_egp=latest_price,
                price_per_100g_egp=price_100,
                price_observed_at=row.get("latest_price_observed_at"),
                is_estimated=bool(
                    row.get("nutrition_is_estimated")
                    if row.get("nutrition_is_estimated") is not None
                    else row.get("product_is_estimated", True)
                ),
                is_verified=bool(
                    row.get("nutrition_is_verified")
                    if row.get("nutrition_is_verified") is not None
                    else row.get("product_is_verified", False)
                ),
                source_url=row.get("nutrition_source_url") or row.get("product_source_url"),
            )
        )
    return items


def _call_gemini_structured(
    *,
    api_key: str,
    model_name: str,
    prompt: str,
) -> _LlmCopilotDraft:
    client = genai.Client(api_key=api_key)
    response = client.models.generate_content(
        model=model_name,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=_SYSTEM_INSTRUCTION,
            temperature=0.1,
            response_mime_type="application/json",
            response_schema=_LlmCopilotDraft,
        ),
    )
    raw_text = (getattr(response, "text", None) or "").strip()
    if not raw_text:
        raise ValueError("Gemini returned empty structured output")
    return _LlmCopilotDraft.model_validate_json(raw_text)


def generate_grounded_copilot_answer(
    *,
    query_text: str,
    retrieval: HybridRetrievalResult,
    comparison: Per100gComparisonResult | None = None,
    has_pantry_context: bool = False,
    settings: Settings | None = None,
    llm_fn: Callable[[str, str], _LlmCopilotDraft] | None = None,
) -> CopilotAnswer:
    """Generate a grounded Arabic explanation with strict anti-hallucination & model fallback.

    MUST be called outside any PostgreSQL transaction.
    """
    clarifying = detect_ambiguous_query(
        query_text,
        has_pantry_context=has_pantry_context,
        has_comparison=(comparison is not None),
    )
    if clarifying is not None:
        return CopilotAnswer(
            answer_ar=clarifying,
            generation_mode="clarification_needed",
            model_used=None,
            needs_clarification=True,
            clarifying_question_ar=clarifying,
            recommendations=(),
            safety_notices_ar=(),
            excluded_counts_by_state={},
            comparison=None,
            citations=(),
        )

    if not retrieval.recipes and comparison is None:
        refusal = "عذرًا، مفيش وصفات آمنة وموثقة مطابقة لطلبك حاليًا في قاعدة البيانات."
        if retrieval.safety_notices_ar:
            refusal = f"{refusal}\nتنبيهات السلامة: " + " | ".join(
                retrieval.safety_notices_ar[:3]
            )
        return CopilotAnswer(
            answer_ar=refusal,
            generation_mode="no_safe_match",
            model_used=None,
            needs_clarification=False,
            clarifying_question_ar=None,
            recommendations=(),
            safety_notices_ar=retrieval.safety_notices_ar,
            excluded_counts_by_state=dict(retrieval.excluded_counts_by_state),
            comparison=None,
            citations=(),
        )

    allowed_by_slug: dict[str, RetrievedRecipe] = {
        rec.slug: rec for rec in retrieval.recipes
    }
    citations = tuple(rec.citation for rec in retrieval.recipes)
    prompt = _build_grounding_prompt(
        query_text=query_text,
        retrieval=retrieval,
        comparison=comparison,
    )

    draft: _LlmCopilotDraft | None = None
    model_used: str | None = None

    if llm_fn is not None:
        try:
            draft = _LlmCopilotDraft.model_validate(llm_fn("injected", prompt))
            model_used = "injected"
        except Exception:
            draft = None
    else:
        cfg = settings or get_settings()
        if cfg.gemini_api_key is not None:
            api_key = cfg.gemini_api_key.get_secret_value()
            for candidate_model in build_model_fallback_chain(cfg.gemini_model):
                try:
                    draft = _call_gemini_structured(
                        api_key=api_key,
                        model_name=candidate_model,
                        prompt=prompt,
                    )
                    model_used = candidate_model
                    break
                except Exception:
                    continue

    if draft is None:
        return build_deterministic_copilot_reply(retrieval, comparison=comparison)

    # Anti-hallucination guard: discard any slug not present in retrieval.recipes
    recommendations: list[GroundedRecipeRecommendation] = []
    seen_slugs: set[str] = set()
    for item in draft.recommended_reasons:
        rec = allowed_by_slug.get(item.slug.strip())
        if rec is None or rec.slug in seen_slugs:
            continue
        seen_slugs.add(rec.slug)
        recommendations.append(_to_recommendation(rec, item.reason_ar))

    if not recommendations and retrieval.recipes:
        recommendations = [
            _to_recommendation(rec, _default_reason_for_recipe(rec))
            for rec in retrieval.recipes
        ]

    answer_text = draft.answer_ar.strip()
    if draft.follow_up_tip_ar and draft.follow_up_tip_ar.strip():
        answer_text = f"{answer_text}\n{draft.follow_up_tip_ar.strip()}"

    return CopilotAnswer(
        answer_ar=answer_text,
        generation_mode="llm_grounded",
        model_used=model_used,
        needs_clarification=False,
        clarifying_question_ar=None,
        recommendations=tuple(recommendations),
        safety_notices_ar=retrieval.safety_notices_ar,
        excluded_counts_by_state=dict(retrieval.excluded_counts_by_state),
        comparison=comparison,
        citations=citations,
    )
