"""Lean LangGraph Meal Planner & Pack-Level Cost Engine (MVP 1C).

Enforces `AGENTS.md` §2 Principles 4, 8, 9 & §6:
- Single lean `langgraph.graph.StateGraph` mixing deterministic nodes with ONE
  grounded explanation node (never 6 separate agents).
- Zero LLM math: EVERY scaling factor, missing-ingredient subtraction, pack
  ceiling (`ROUND_CEILING`), pack purchase cost, consumption cost, and budget
  check uses pure Python `Decimal` (`ROUND_HALF_UP`).
- Fail-closed allergen safety: relies exclusively on `retrieve_hybrid_recipes()`
  SQL hard filtering across the Household Safety Union Rule.
- Derived expiry & verified units: subtracts ONLY `valid` unexpired home pantry
  batches, never guesses dry gram conversions for `unverified` measures, and
  never fabricates prices for `unpriced` ingredients.
- Zero DB hold during external LLM/embedding calls: DB reads happen in a short
  `rls_transaction` #1, LangGraph runs outside DB, and optional persistence runs
  in a short `rls_transaction` #2.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP
from typing import Any, Literal, TypedDict
from uuid import UUID
from zoneinfo import ZoneInfo

from google import genai
from google.genai import types
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

from app.config import Settings, get_settings
from app.schemas import (
    AllergenCode,
    DietaryConstraintOut,
    MealPlanGenerateOut,
    MealPlanGenerateRequest,
    MealPlanItemOut,
    MealPlanMealType,
    MealPlanShoppingItemOut,
    SavedMealPlanSummaryOut,
    UseItFirstItemOut,
)
from app.services.copilot import DEFAULT_FALLBACK_MODELS
from app.services.households import TargetScope, list_member_profiles
from app.services.rag import (
    EmbeddingServiceError,
    HybridRetrievalResult,
    RetrievedRecipe,
    embed_query_text,
    retrieve_hybrid_recipes,
)

_CAIRO_TZ = ZoneInfo("Africa/Cairo")
_MONEY_QUANT = Decimal("0.01")
_QTY_QUANT = Decimal("0.001")
_ZERO = Decimal("0.00")
_ZERO_QTY = Decimal("0.000")
_MEAL_CYCLE: dict[int, tuple[MealPlanMealType, ...]] = {
    1: ("lunch",),
    2: ("lunch", "dinner"),
    3: ("breakfast", "lunch", "dinner"),
}


@dataclass(frozen=True)
class PricedCandidate:
    """Cheapest active store offer or latest verified catalog price for an ingredient."""

    ingredient_id: UUID
    product_id: UUID
    product_name_ar: str
    product_name_en: str | None
    store_offer_id: UUID | None
    store_id: UUID | None
    pack_size_value: Decimal
    pack_size_unit: str
    unit_pack_price_egp: Decimal
    pricing_status: Literal["store_offer", "catalog_price"]


@dataclass(frozen=True)
class ValidPantrySnapshot:
    """Aggregated valid unexpired home pantry quantity for one ingredient+unit."""

    ingredient_id: UUID
    slug: str
    name_ar: str
    name_en: str
    canonical_unit: str
    total_valid_qty: Decimal
    min_days_until_expiry: int | None


class _LlmPlanSummary(BaseModel):
    """Strictly grounded text-only schema (ZERO numeric/price/safety fields)."""

    summary_ar: str = Field(min_length=5, max_length=500)
    summary_en: str = Field(min_length=5, max_length=500)


class _PlannerState(TypedDict, total=False):
    # Input
    request: MealPlanGenerateRequest
    household_size: int
    default_budget_egp: Decimal | None
    retrieval: HybridRetrievalResult
    pantry_by_key: dict[tuple[UUID, str], ValidPantrySnapshot]
    pantry_by_slug: dict[str, ValidPantrySnapshot]
    prices_by_key: dict[tuple[UUID, str], PricedCandidate]
    settings: Settings | None
    llm_summarizer: Callable[[dict[str, Any]], tuple[str, str, str] | None] | None
    # Derived deterministic nodes
    days: int
    meals_per_day: int
    servings: int
    budget_egp: Decimal | None
    start_date: date
    end_date: date
    title: str
    scheduled_items: list[MealPlanItemOut]
    selected_recipes_by_id: dict[UUID, RetrievedRecipe]
    shopping_items: list[MealPlanShoppingItemOut]
    use_it_first_items: list[UseItFirstItemOut]
    unverified_ingredients: list[str]
    unpriced_ingredients: list[str]
    estimated_pack_cost_egp: Decimal
    estimated_consumption_cost_egp: Decimal
    budget_exceeded: bool
    budget_gap_egp: Decimal
    # Explanation node
    generation_mode: str
    model_used: str | None
    summary_ar: str
    summary_en: str


def compute_ingredient_pack_and_consumption_cost(
    *,
    missing_qty: Decimal,
    pack_size_value: Decimal,
    unit_pack_price_egp: Decimal,
) -> tuple[int, Decimal, Decimal]:
    """Calculate exact packs to buy, full pack cost, and recipe consumption cost.

    Uses pure `Decimal` arithmetic exclusively (rejects `float` and `bool`).
    """
    for name, val in (
        ("missing_qty", missing_qty),
        ("pack_size_value", pack_size_value),
        ("unit_pack_price_egp", unit_pack_price_egp),
    ):
        if isinstance(val, bool) or not isinstance(val, Decimal):
            raise TypeError(f"{name} must be Decimal, never float or bool")

    if missing_qty <= Decimal("0"):
        return 0, _ZERO, _ZERO
    if pack_size_value <= Decimal("0"):
        raise ValueError("pack_size_value must be > 0")
    if unit_pack_price_egp < Decimal("0"):
        raise ValueError("unit_pack_price_egp must be >= 0")

    packs_to_buy = max(
        1,
        int((missing_qty / pack_size_value).to_integral_value(rounding=ROUND_CEILING)),
    )
    line_pack_cost = (unit_pack_price_egp * packs_to_buy).quantize(
        _MONEY_QUANT, rounding=ROUND_HALF_UP
    )
    line_consumption_cost = (unit_pack_price_egp * missing_qty / pack_size_value).quantize(
        _MONEY_QUANT, rounding=ROUND_HALF_UP
    )
    return packs_to_buy, line_pack_cost, line_consumption_cost


def aggregate_plan_shopping_requirements(
    *,
    scheduled_items: Sequence[MealPlanItemOut],
    recipes_by_id: dict[UUID, RetrievedRecipe],
    pantry_by_key: dict[tuple[UUID, str], ValidPantrySnapshot],
    prices_by_key: dict[tuple[UUID, str], PricedCandidate],
) -> tuple[
    list[MealPlanShoppingItemOut],
    list[str],
    list[str],
    Decimal,
    Decimal,
]:
    """Aggregate verified missing ingredients across scheduled recipes in pure `Decimal`.

    Returns `(shopping_items, unverified_ingredients, unpriced_ingredients,
    total_pack_cost_egp, total_consumption_cost_egp)`.
    """
    required_by_key: dict[tuple[UUID, str], dict[str, Any]] = {}
    unverified_set: dict[str, str] = {}

    for item in scheduled_items:
        recipe = recipes_by_id.get(item.recipe_id)
        if recipe is None or recipe.servings <= 0:
            continue
        scale = Decimal(item.servings) / Decimal(recipe.servings)
        for line in recipe.ingredients:
            if line.is_optional:
                continue
            if line.measure_status == "taste_only":
                continue
            if line.measure_status != "verified":
                label = line.name_ar or line.name_en or line.slug
                unverified_set[line.slug] = label
                continue

            qty_needed = (line.canonical_qty * scale).quantize(
                _QTY_QUANT, rounding=ROUND_HALF_UP
            )
            if qty_needed <= _ZERO_QTY:
                continue

            key = (line.ingredient_id, line.canonical_unit)
            if key not in required_by_key:
                required_by_key[key] = {
                    "ingredient_id": line.ingredient_id,
                    "slug": line.slug,
                    "name_ar": line.name_ar,
                    "name_en": line.name_en,
                    "canonical_unit": line.canonical_unit,
                    "required_qty": _ZERO_QTY,
                }
            required_by_key[key]["required_qty"] = (
                required_by_key[key]["required_qty"] + qty_needed
            ).quantize(_QTY_QUANT, rounding=ROUND_HALF_UP)

    shopping_items: list[MealPlanShoppingItemOut] = []
    unpriced_list: list[str] = []
    total_pack_cost = _ZERO
    total_consumption_cost = _ZERO

    for key in sorted(required_by_key.keys(), key=lambda k: required_by_key[k]["slug"]):
        entry = required_by_key[key]
        req_qty: Decimal = entry["required_qty"]
        pantry_snap = pantry_by_key.get(key)
        avail_qty = (
            pantry_snap.total_valid_qty.quantize(_QTY_QUANT, rounding=ROUND_HALF_UP)
            if pantry_snap is not None
            else _ZERO_QTY
        )
        missing_qty = max(_ZERO_QTY, req_qty - avail_qty).quantize(
            _QTY_QUANT, rounding=ROUND_HALF_UP
        )

        # Skip ingredients already fully covered by valid home pantry stock
        if missing_qty <= _ZERO_QTY:
            continue

        priced = prices_by_key.get(key)
        if priced is None:
            unpriced_list.append(entry["name_ar"] or entry["name_en"] or entry["slug"])
            shopping_items.append(
                MealPlanShoppingItemOut(
                    ingredient_id=entry["ingredient_id"],
                    slug=entry["slug"],
                    name_ar=entry["name_ar"],
                    name_en=entry["name_en"],
                    required_canonical_qty=req_qty,
                    available_home_qty=avail_qty,
                    missing_canonical_qty=missing_qty,
                    canonical_unit=entry["canonical_unit"],
                    pricing_status="unpriced",
                )
            )
            continue

        packs, line_pack, line_cons = compute_ingredient_pack_and_consumption_cost(
            missing_qty=missing_qty,
            pack_size_value=priced.pack_size_value,
            unit_pack_price_egp=priced.unit_pack_price_egp,
        )
        total_pack_cost += line_pack
        total_consumption_cost += line_cons
        shopping_items.append(
            MealPlanShoppingItemOut(
                ingredient_id=entry["ingredient_id"],
                slug=entry["slug"],
                name_ar=entry["name_ar"],
                name_en=entry["name_en"],
                required_canonical_qty=req_qty,
                available_home_qty=avail_qty,
                missing_canonical_qty=missing_qty,
                canonical_unit=entry["canonical_unit"],
                pricing_status=priced.pricing_status,
                selected_product_id=priced.product_id,
                selected_product_name_ar=priced.product_name_ar,
                selected_product_name_en=priced.product_name_en,
                selected_store_offer_id=priced.store_offer_id,
                store_id=priced.store_id,
                pack_size_value=priced.pack_size_value,
                packs_to_buy=packs,
                unit_pack_price_egp=priced.unit_pack_price_egp,
                line_pack_cost_egp=line_pack,
                line_consumption_cost_egp=line_cons,
            )
        )

    return (
        shopping_items,
        sorted(unverified_set.values()),
        sorted(unpriced_list),
        total_pack_cost.quantize(_MONEY_QUANT, rounding=ROUND_HALF_UP),
        total_consumption_cost.quantize(_MONEY_QUANT, rounding=ROUND_HALF_UP),
    )


def _node_extract_intent(state: _PlannerState) -> dict[str, Any]:
    req = state["request"]
    today_cairo = datetime.now(_CAIRO_TZ).date()
    start_date = req.start_date or today_cairo
    days = req.days
    meals_per_day = req.meals_per_day
    end_date = start_date + timedelta(days=days - 1)
    servings = req.servings if req.servings is not None else max(1, state["household_size"])
    budget_egp = (
        req.budget_egp.quantize(_MONEY_QUANT, rounding=ROUND_HALF_UP)
        if req.budget_egp is not None
        else (
            state["default_budget_egp"].quantize(_MONEY_QUANT, rounding=ROUND_HALF_UP)
            if state.get("default_budget_egp") is not None
            else None
        )
    )
    cuisine_part = f" · {req.cuisine}" if req.cuisine else ""
    title = f"خطة وجبات ({days} أيام){cuisine_part}"
    return {
        "days": days,
        "meals_per_day": meals_per_day,
        "servings": servings,
        "budget_egp": budget_egp,
        "start_date": start_date,
        "end_date": end_date,
        "title": title,
    }


def _node_select_schedule(state: _PlannerState) -> dict[str, Any]:
    req = state["request"]
    retrieval = state["retrieval"]
    candidates = list(retrieval.recipes)
    total_slots = state["days"] * state["meals_per_day"]
    if not candidates or total_slots <= 0:
        return {"scheduled_items": [], "selected_recipes_by_id": {}}

    # Deterministic priority: near-expiry rescues -> pantry coverage -> verified units -> RRF
    if req.prioritize_near_expiry:
        ranked = sorted(
            candidates,
            key=lambda r: (
                -len(r.near_expiry_matched_slugs),
                -r.pantry_coverage_ratio,
                int(r.has_unverified_units),
                -r.rrf_score,
                r.slug,
            ),
        )
    else:
        ranked = sorted(
            candidates,
            key=lambda r: (
                -r.pantry_coverage_ratio,
                int(r.has_unverified_units),
                -r.rrf_score,
                r.slug,
            ),
        )

    meal_types = _MEAL_CYCLE[state["meals_per_day"]]
    scheduled: list[MealPlanItemOut] = []
    selected_by_id: dict[UUID, RetrievedRecipe] = {}

    for slot_idx in range(total_slots):
        recipe = ranked[slot_idx % len(ranked)]
        day_offset = slot_idx // state["meals_per_day"]
        meal_type = meal_types[slot_idx % state["meals_per_day"]]
        planned_date = state["start_date"] + timedelta(days=day_offset)

        selected_by_id[recipe.recipe_id] = recipe
        near_note = (
            f"تستفيد من مكونات قريبة الانتهاء ({len(recipe.near_expiry_matched_slugs)})."
            if recipe.near_expiry_matched_slugs
            else None
        )
        pantry_pct = int((recipe.pantry_coverage_ratio * Decimal("100")).quantize(Decimal("1")))
        reason_parts = []
        if near_note:
            reason_parts.append(near_note)
        if pantry_pct > 0:
            reason_parts.append(f"تغطية المخزون: {pantry_pct}%.")
        explanation = " ".join(reason_parts) or "وصفة متوافقة مع قيود الأسرة ومصنّفة من المصادر الموثقة."

        scheduled.append(
            MealPlanItemOut(
                recipe_id=recipe.recipe_id,
                slug=recipe.slug,
                title_ar=recipe.title_ar,
                title_en=recipe.title_en,
                image_url=recipe.image_url,
                cuisine=recipe.cuisine,
                planned_date=planned_date,
                meal_type=meal_type,
                servings=state["servings"],
                source_url=recipe.citation.source_url,
                matched_pantry_slugs=list(recipe.matched_pantry_slugs),
                near_expiry_matched_slugs=list(recipe.near_expiry_matched_slugs),
                missing_ingredient_slugs=list(recipe.missing_ingredient_slugs),
                pantry_coverage_ratio=recipe.pantry_coverage_ratio,
                has_unverified_units=recipe.has_unverified_units,
                explanation_ar=explanation,
            )
        )

    return {"scheduled_items": scheduled, "selected_recipes_by_id": selected_by_id}


def _node_compute_costs(state: _PlannerState) -> dict[str, Any]:
    scheduled = state.get("scheduled_items", [])
    recipes_by_id = state.get("selected_recipes_by_id", {})
    pantry_by_key = state.get("pantry_by_key", {})
    pantry_by_slug = state.get("pantry_by_slug", {})
    prices_by_key = state.get("prices_by_key", {})

    shopping_items, unverified_ings, unpriced_ings, pack_cost, cons_cost = (
        aggregate_plan_shopping_requirements(
            scheduled_items=scheduled,
            recipes_by_id=recipes_by_id,
            pantry_by_key=pantry_by_key,
            prices_by_key=prices_by_key,
        )
    )

    budget_egp = state.get("budget_egp")
    budget_exceeded = False
    budget_gap = _ZERO
    if budget_egp is not None and pack_cost > budget_egp:
        budget_exceeded = True
        budget_gap = (pack_cost - budget_egp).quantize(_MONEY_QUANT, rounding=ROUND_HALF_UP)

    rescued_counts: dict[str, int] = {}
    for item in scheduled:
        for slug in item.near_expiry_matched_slugs:
            rescued_counts[slug] = rescued_counts.get(slug, 0) + 1

    use_it_first: list[UseItFirstItemOut] = []
    for slug, cnt in sorted(rescued_counts.items(), key=lambda pair: (-pair[1], pair[0])):
        snap = pantry_by_slug.get(slug)
        use_it_first.append(
            UseItFirstItemOut(
                ingredient_slug=slug,
                name_ar=snap.name_ar if snap else slug,
                name_en=snap.name_en if snap else slug,
                days_until_expiry=snap.min_days_until_expiry if snap else None,
                recipes_using_count=cnt,
            )
        )

    return {
        "shopping_items": shopping_items,
        "unverified_ingredients": unverified_ings,
        "unpriced_ingredients": unpriced_ings,
        "estimated_pack_cost_egp": pack_cost,
        "estimated_consumption_cost_egp": cons_cost,
        "budget_exceeded": budget_exceeded,
        "budget_gap_egp": budget_gap,
        "use_it_first_items": use_it_first,
    }


def _deterministic_summary(state: _PlannerState) -> tuple[str, str]:
    items = state.get("scheduled_items", [])
    if not items:
        return (
            "لم نجد وصفات آمنة مطابقة لقيود أسرتك الحالية. جرّب توسيع البحث أو تغيير المطبخ.",
            "No safe recipes matched your current household constraints. Try broadening your query or cuisine.",
        )
    pack = state["estimated_pack_cost_egp"]
    cons = state["estimated_consumption_cost_egp"]
    rescued = len(state.get("use_it_first_items", []))
    unpriced = len(state.get("unpriced_ingredients", []))

    ar_parts = [
        f"جهّزنا لك {len(items)} وجبات آمنة لـ {state['days']} أيام ({state['servings']} حصص).",
        f"تكلفة شراء العبوات المسعّرة: {pack} ج.م مقابل تكلفة استهلاك الوصفات: {cons} ج.م.",
    ]
    en_parts = [
        f"Built {len(items)} allergy-safe meals for {state['days']} day(s) ({state['servings']} servings).",
        f"Priced pack purchase cost: {pack} EGP vs. recipe consumption cost: {cons} EGP.",
    ]
    if rescued > 0:
        ar_parts.append(f"أنقذنا {rescued} مكوّنًا قريب الانتهاء من مخزونك.")
        en_parts.append(f"Rescued {rescued} near-expiry pantry ingredient(s).")
    if state.get("budget_exceeded"):
        ar_parts.append(f"تنبيه: تكلفة العبوات تتجاوز الميزانية بـ {state['budget_gap_egp']} ج.م.")
        en_parts.append(f"Note: pack cost exceeds budget by {state['budget_gap_egp']} EGP.")
    if unpriced > 0:
        ar_parts.append(f"يوجد {unpriced} مكوّنًا غير مسعّر في المتجر حاليًا.")
        en_parts.append(f"{unpriced} missing ingredient(s) are currently unpriced in store.")
    return " ".join(ar_parts), " ".join(en_parts)


def _node_generate_explanation(state: _PlannerState) -> dict[str, Any]:
    det_ar, det_en = _deterministic_summary(state)
    items = state.get("scheduled_items", [])
    if not items:
        return {
            "generation_mode": "no_safe_match",
            "model_used": None,
            "summary_ar": det_ar,
            "summary_en": det_en,
        }

    custom_summarizer = state.get("llm_summarizer")
    if custom_summarizer is not None:
        context = {
            "days": state["days"],
            "meals": [f"{i.title_en} ({i.meal_type})" for i in items],
            "rescued_count": len(state.get("use_it_first_items", [])),
            "unpriced_count": len(state.get("unpriced_ingredients", [])),
            "budget_exceeded": state.get("budget_exceeded", False),
        }
        result = custom_summarizer(context)
        if result is not None:
            return {
                "generation_mode": "llm_grounded",
                "model_used": result[2],
                "summary_ar": result[0],
                "summary_en": result[1],
            }
        return {
            "generation_mode": "deterministic_fallback",
            "model_used": None,
            "summary_ar": det_ar,
            "summary_en": det_en,
        }

    settings = state.get("settings")
    if settings is None or settings.gemini_api_key is None:
        return {
            "generation_mode": "deterministic_fallback",
            "model_used": None,
            "summary_ar": det_ar,
            "summary_en": det_en,
        }

    models_to_try = [settings.gemini_model]
    for fallback in DEFAULT_FALLBACK_MODELS:
        if fallback not in models_to_try:
            models_to_try.append(fallback)

    meal_titles = [f"{i.title_ar} / {i.title_en} ({i.meal_type})" for i in items[:10]]
    prompt = (
        "You are FoodWise AI meal planner. Write ONE concise friendly 2-sentence overview "
        "in Egyptian Arabic (summary_ar) and English (summary_en) for this verified meal plan. "
        "STRICT RULE: Do NOT invent or calculate any prices, grams, budgets, calories, or allergen claims. "
        "Describe only the variety, cooking flow, and meal schedule.\n"
        f"Meals scheduled ({len(items)}): {'; '.join(meal_titles)}\n"
        f"Rescues near-expiry items: {len(state.get('use_it_first_items', [])) > 0}\n"
        f"Budget exceeded: {state.get('budget_exceeded', False)}\n"
    )
    client = genai.Client(api_key=settings.gemini_api_key.get_secret_value())
    for model_name in models_to_try:
        try:
            resp = client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=_LlmPlanSummary,
                    temperature=0.3,
                ),
            )
            if resp.text:
                parsed = _LlmPlanSummary.model_validate_json(resp.text)
                return {
                    "generation_mode": "llm_grounded",
                    "model_used": model_name,
                    "summary_ar": parsed.summary_ar.strip(),
                    "summary_en": parsed.summary_en.strip(),
                }
        except Exception:
            continue

    return {
        "generation_mode": "deterministic_fallback",
        "model_used": None,
        "summary_ar": det_ar,
        "summary_en": det_en,
    }


def build_meal_planner_graph():
    """Compile the single lean LangGraph workflow (deterministic-first + 1 explanation node)."""
    workflow = StateGraph(_PlannerState)
    workflow.add_node("extract_intent", _node_extract_intent)
    workflow.add_node("select_schedule", _node_select_schedule)
    workflow.add_node("compute_costs", _node_compute_costs)
    workflow.add_node("generate_explanation", _node_generate_explanation)

    workflow.add_edge(START, "extract_intent")
    workflow.add_edge("extract_intent", "select_schedule")
    workflow.add_edge("select_schedule", "compute_costs")
    workflow.add_edge("compute_costs", "generate_explanation")
    workflow.add_edge("generate_explanation", END)
    return workflow.compile()


_PLANNER_GRAPH = build_meal_planner_graph()


def run_meal_planner_workflow(
    *,
    request: MealPlanGenerateRequest,
    household_size: int,
    default_budget_egp: Decimal | None,
    retrieval: HybridRetrievalResult,
    pantry_by_key: dict[tuple[UUID, str], ValidPantrySnapshot],
    pantry_by_slug: dict[str, ValidPantrySnapshot],
    prices_by_key: dict[tuple[UUID, str], PricedCandidate],
    settings: Settings | None = None,
    llm_summarizer: Callable[[dict[str, Any]], tuple[str, str, str] | None] | None = None,
) -> dict[str, Any]:
    """Execute the compiled Lean LangGraph meal planner outside any DB transaction."""
    initial_state: _PlannerState = {
        "request": request,
        "household_size": household_size,
        "default_budget_egp": default_budget_egp,
        "retrieval": retrieval,
        "pantry_by_key": pantry_by_key,
        "pantry_by_slug": pantry_by_slug,
        "prices_by_key": prices_by_key,
        "settings": settings,
        "llm_summarizer": llm_summarizer,
    }
    return _PLANNER_GRAPH.invoke(initial_state)


def _load_pantry_snapshots(
    conn: Any,
    household_id: UUID,
) -> tuple[dict[tuple[UUID, str], ValidPantrySnapshot], dict[str, ValidPantrySnapshot]]:
    rows = conn.execute(
        """
        SELECT
            inv.ingredient_id,
            i.slug,
            i.name_ar,
            i.name_en,
            inv.canonical_unit,
            SUM(inv.canonical_qty) AS total_valid_qty,
            MIN(inv.days_until_expiry) AS min_days_until_expiry
        FROM public.v_user_inventory_status inv
        JOIN public.ingredients i ON i.id = inv.ingredient_id
        WHERE inv.household_id = %s
          AND inv.derived_expiry_status = 'valid'
          AND inv.canonical_qty > 0
        GROUP BY inv.ingredient_id, i.slug, i.name_ar, i.name_en, inv.canonical_unit
        """,
        (household_id,),
    ).fetchall()
    by_key: dict[tuple[UUID, str], ValidPantrySnapshot] = {}
    by_slug: dict[str, ValidPantrySnapshot] = {}
    for row in rows:
        snap = ValidPantrySnapshot(
            ingredient_id=row["ingredient_id"],
            slug=row["slug"],
            name_ar=row["name_ar"],
            name_en=row["name_en"],
            canonical_unit=row["canonical_unit"],
            total_valid_qty=Decimal(str(row["total_valid_qty"])).quantize(_QTY_QUANT),
            min_days_until_expiry=row["min_days_until_expiry"],
        )
        by_key[(snap.ingredient_id, snap.canonical_unit)] = snap
        by_slug[snap.slug] = snap
    return by_key, by_slug


def _load_ingredient_prices(
    conn: Any,
    ingredient_ids: Sequence[UUID],
) -> dict[tuple[UUID, str], PricedCandidate]:
    """Load cheapest active store offer (NO cost_price_egp) or latest verified catalog price."""
    if not ingredient_ids:
        return {}
    ids = list(set(ingredient_ids))
    best: dict[tuple[UUID, str], PricedCandidate] = {}

    offer_rows = conn.execute(
        """
        SELECT
            pim.ingredient_id,
            p.id AS product_id,
            p.name_ar AS product_name_ar,
            p.name_en AS product_name_en,
            p.pack_size_value,
            p.pack_size_unit,
            so.store_offer_id,
            so.store_id,
            ROUND(so.price_egp * (100 - so.markdown_pct) / 100, 2) AS sell_price_egp
        FROM public.product_ingredient_matches pim
        JOIN public.products p ON p.id = pim.product_id
        JOIN public.v_public_store_offers so ON so.product_id = p.id
        WHERE pim.ingredient_id = ANY(%s)
          AND so.is_available = true
          AND so.sellable_qty > 0
          AND p.pack_size_value IS NOT NULL
          AND p.pack_size_value > 0
          AND p.pack_size_unit IS NOT NULL
        ORDER BY sell_price_egp ASC, so.store_offer_id ASC
        """,
        (ids,),
    ).fetchall()
    for row in offer_rows:
        key = (row["ingredient_id"], row["pack_size_unit"])
        price = Decimal(str(row["sell_price_egp"])).quantize(_MONEY_QUANT)
        pack_val = Decimal(str(row["pack_size_value"])).quantize(_QTY_QUANT)
        existing = best.get(key)
        if existing is None or price < existing.unit_pack_price_egp:
            best[key] = PricedCandidate(
                ingredient_id=row["ingredient_id"],
                product_id=row["product_id"],
                product_name_ar=row["product_name_ar"],
                product_name_en=row["product_name_en"],
                store_offer_id=row["store_offer_id"],
                store_id=row["store_id"],
                pack_size_value=pack_val,
                pack_size_unit=row["pack_size_unit"],
                unit_pack_price_egp=price,
                pricing_status="store_offer",
            )

    # Fallback: latest verified product_prices observation when no store offer exists
    price_rows = conn.execute(
        """
        SELECT DISTINCT ON (pim.ingredient_id, p.pack_size_unit)
            pim.ingredient_id,
            p.id AS product_id,
            p.name_ar AS product_name_ar,
            p.name_en AS product_name_en,
            p.pack_size_value,
            p.pack_size_unit,
            pp.price
        FROM public.product_ingredient_matches pim
        JOIN public.products p ON p.id = pim.product_id
        JOIN public.product_prices pp ON pp.product_id = p.id
        WHERE pim.ingredient_id = ANY(%s)
          AND pp.is_verified = true
          AND pp.currency = 'EGP'
          AND p.pack_size_value IS NOT NULL
          AND p.pack_size_value > 0
          AND p.pack_size_unit IS NOT NULL
        ORDER BY pim.ingredient_id, p.pack_size_unit, pp.observed_at DESC, pp.created_at DESC
        """,
        (ids,),
    ).fetchall()
    for row in price_rows:
        key = (row["ingredient_id"], row["pack_size_unit"])
        if key in best:
            continue
        best[key] = PricedCandidate(
            ingredient_id=row["ingredient_id"],
            product_id=row["product_id"],
            product_name_ar=row["product_name_ar"],
            product_name_en=row["product_name_en"],
            store_offer_id=None,
            store_id=None,
            pack_size_value=Decimal(str(row["pack_size_value"])).quantize(_QTY_QUANT),
            pack_size_unit=row["pack_size_unit"],
            unit_pack_price_egp=Decimal(str(row["price"])).quantize(_MONEY_QUANT),
            pricing_status="catalog_price",
        )

    return best


def _persist_plan_and_shopping_list(
    conn: Any,
    *,
    actor_user_id: UUID,
    household_id: UUID,
    final_state: dict[str, Any],
) -> tuple[UUID, UUID]:
    # Always store target_scope='whole_household' on DB row so trigger checks on auth user_ids
    # stay clean when filtering was done for non-login household_member_profiles.
    plan_row = conn.execute(
        """
        INSERT INTO public.meal_plans (
            household_id, created_by, title, target_scope, target_member_ids,
            budget_egp, household_size, start_date, end_date,
            estimated_pack_cost_egp, estimated_consumption_cost_egp, status
        )
        VALUES (%s, %s, %s, 'whole_household', NULL, %s, %s, %s, %s, %s, %s, 'active')
        RETURNING id
        """,
        (
            household_id,
            actor_user_id,
            final_state["title"],
            final_state["budget_egp"],
            final_state["servings"],
            final_state["start_date"],
            final_state["end_date"],
            final_state["estimated_pack_cost_egp"],
            final_state["estimated_consumption_cost_egp"],
        ),
    ).fetchone()
    plan_id: UUID = plan_row["id"]

    for item in final_state["scheduled_items"]:
        conn.execute(
            """
            INSERT INTO public.meal_plan_items (
                meal_plan_id, recipe_id, planned_date, meal_type,
                servings, is_cooked, explanation_ar, source_urls
            )
            VALUES (%s, %s, %s, %s, %s, false, %s, %s)
            """,
            (
                plan_id,
                item.recipe_id,
                item.planned_date,
                item.meal_type,
                item.servings,
                item.explanation_ar,
                [item.source_url] if item.source_url else [],
            ),
        )

    sl_row = conn.execute(
        """
        INSERT INTO public.shopping_lists (
            household_id, meal_plan_id, title, budget_egp,
            total_pack_cost_egp, budget_exceeded, status, created_by
        )
        VALUES (%s, %s, %s, %s, %s, %s, 'open', %s)
        RETURNING id
        """,
        (
            household_id,
            plan_id,
            f"مشتريات {final_state['title']}",
            final_state["budget_egp"],
            final_state["estimated_pack_cost_egp"],
            final_state["budget_exceeded"],
            actor_user_id,
        ),
    ).fetchone()
    shopping_list_id: UUID = sl_row["id"]

    for s_item in final_state["shopping_items"]:
        conn.execute(
            """
            INSERT INTO public.shopping_list_items (
                shopping_list_id, ingredient_id,
                required_canonical_qty, available_home_qty, canonical_unit,
                selected_product_id, selected_store_offer_id,
                packs_to_buy, unit_pack_price_egp,
                line_pack_cost_egp, line_consumption_cost_egp, is_checked
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, false)
            """,
            (
                shopping_list_id,
                s_item.ingredient_id,
                s_item.required_canonical_qty,
                s_item.available_home_qty,
                s_item.canonical_unit,
                s_item.selected_product_id,
                s_item.selected_store_offer_id,
                s_item.packs_to_buy,
                s_item.unit_pack_price_egp,
                s_item.line_pack_cost_egp,
                s_item.line_consumption_cost_egp,
            ),
        )

    return plan_id, shopping_list_id


def generate_meal_plan(
    *,
    actor_user_id: UUID,
    household_id: UUID,
    request: MealPlanGenerateRequest,
    pool: Any,
    settings: Settings | None = None,
    rls_tx_fn: Callable[..., Any],
    load_constraints_fn: Callable[[Any, UUID], Sequence[DietaryConstraintOut]],
) -> MealPlanGenerateOut:
    """Full Lean LangGraph meal plan orchestration with zero DB hold during LLM/embedding calls."""
    cfg = settings or get_settings()

    # Step A: Embed OUTSIDE any DB transaction
    query_vec: list[float] | None = None
    if request.query_text.strip():
        try:
            query_vec = embed_query_text(request.query_text, settings=cfg)
        except EmbeddingServiceError:
            query_vec = None

    # Step B: Short RLS transaction #1 — fetch household, constraints, pantry, safe recipes & prices
    pool_size = min(max(request.days * request.meals_per_day * 4, 24), 80)
    with rls_tx_fn(user_id=actor_user_id, role="authenticated", pool=pool) as conn:
        hh_row = conn.execute(
            """
            SELECT household_size, default_budget_egp
            FROM public.households
            WHERE id = %s
            LIMIT 1
            """,
            (household_id,),
        ).fetchone()
        if hh_row is None:
            raise LookupError(f"Household not found: {household_id}")

        household_size = int(hh_row["household_size"])
        default_budget = (
            Decimal(str(hh_row["default_budget_egp"]))
            if hh_row.get("default_budget_egp") is not None
            else None
        )
        constraints = load_constraints_fn(conn, household_id)
        active_profiles = list_member_profiles(conn, household_id)
        active_profile_ids = {p.id for p in active_profiles}

        retrieval = retrieve_hybrid_recipes(
            conn,
            query_text=request.query_text,
            query_embedding=query_vec,
            household_id=household_id,
            constraints=constraints,
            target_scope=request.target_scope,
            target_member_ids=request.target_member_ids,
            active_member_profile_ids=active_profile_ids,
            cuisine=request.cuisine,
            top_k=pool_size,
            near_expiry_days=3,
            expected_dimensions=cfg.embedding_dimensions,
        )

        pantry_by_key, pantry_by_slug = _load_pantry_snapshots(conn, household_id)
        candidate_ing_ids = [
            line.ingredient_id
            for recipe in retrieval.recipes
            for line in recipe.ingredients
            if not line.is_optional
        ]
        prices_by_key = _load_ingredient_prices(conn, candidate_ing_ids)

    # Step C: Execute Lean LangGraph OUTSIDE DB transaction
    final_state = run_meal_planner_workflow(
        request=request,
        household_size=household_size,
        default_budget_egp=default_budget,
        retrieval=retrieval,
        pantry_by_key=pantry_by_key,
        pantry_by_slug=pantry_by_slug,
        prices_by_key=prices_by_key,
        settings=cfg,
    )

    # Step D: Short RLS transaction #2 — persist plan + linked shopping list if requested
    plan_id: UUID | None = None
    shopping_list_id: UUID | None = None
    if request.save_plan and final_state.get("scheduled_items"):
        with rls_tx_fn(user_id=actor_user_id, role="authenticated", pool=pool) as conn:
            plan_id, shopping_list_id = _persist_plan_and_shopping_list(
                conn,
                actor_user_id=actor_user_id,
                household_id=household_id,
                final_state=final_state,
            )

    return MealPlanGenerateOut(
        plan_id=plan_id,
        shopping_list_id=shopping_list_id,
        title=final_state["title"],
        start_date=final_state["start_date"],
        end_date=final_state["end_date"],
        days=final_state["days"],
        meals_per_day=final_state["meals_per_day"],
        servings=final_state["servings"],
        budget_egp=final_state["budget_egp"],
        estimated_pack_cost_egp=final_state["estimated_pack_cost_egp"],
        estimated_consumption_cost_egp=final_state["estimated_consumption_cost_egp"],
        budget_exceeded=final_state["budget_exceeded"],
        budget_gap_egp=final_state["budget_gap_egp"],
        generation_mode=final_state["generation_mode"],
        model_used=final_state.get("model_used"),
        summary_ar=final_state["summary_ar"],
        summary_en=final_state["summary_en"],
        items=final_state.get("scheduled_items", []),
        shopping_items=final_state.get("shopping_items", []),
        use_it_first_items=final_state.get("use_it_first_items", []),
        unverified_ingredients=final_state.get("unverified_ingredients", []),
        unpriced_ingredients=final_state.get("unpriced_ingredients", []),
        safety_notices_ar=list(retrieval.safety_notices_ar),
        excluded_counts_by_state=dict(retrieval.excluded_counts_by_state),
        active_allergens=list(retrieval.active_allergens),
    )


def list_household_meal_plans(conn: Any, household_id: UUID) -> list[SavedMealPlanSummaryOut]:
    """Return latest 10 saved meal plans for a household under RLS."""
    plan_rows = conn.execute(
        """
        SELECT
            id, title, start_date, end_date, household_size, budget_egp,
            estimated_pack_cost_egp, estimated_consumption_cost_egp, status, created_at
        FROM public.meal_plans
        WHERE household_id = %s
        ORDER BY created_at DESC
        LIMIT 10
        """,
        (household_id,),
    ).fetchall()
    if not plan_rows:
        return []

    plan_ids = [r["id"] for r in plan_rows]
    item_rows = conn.execute(
        """
        SELECT
            mpi.meal_plan_id,
            mpi.recipe_id,
            r.slug,
            r.title_ar,
            r.title_en,
            r.image_url,
            r.cuisine,
            mpi.planned_date,
            mpi.meal_type,
            mpi.servings,
            mpi.explanation_ar,
            mpi.source_urls
        FROM public.meal_plan_items mpi
        JOIN public.recipes r ON r.id = mpi.recipe_id
        WHERE mpi.meal_plan_id = ANY(%s)
        ORDER BY mpi.planned_date ASC, mpi.created_at ASC
        """,
        (plan_ids,),
    ).fetchall()

    items_by_plan: dict[UUID, list[MealPlanItemOut]] = {}
    for row in item_rows:
        urls = row.get("source_urls") or []
        items_by_plan.setdefault(row["meal_plan_id"], []).append(
            MealPlanItemOut(
                recipe_id=row["recipe_id"],
                slug=row["slug"],
                title_ar=row["title_ar"],
                title_en=row["title_en"],
                image_url=row["image_url"],
                cuisine=row["cuisine"],
                planned_date=row["planned_date"],
                meal_type=row["meal_type"],
                servings=int(row["servings"]),
                source_url=urls[0] if urls else "",
                explanation_ar=row.get("explanation_ar"),
            )
        )

    return [
        SavedMealPlanSummaryOut(
            id=row["id"],
            title=row["title"],
            start_date=row["start_date"],
            end_date=row["end_date"],
            household_size=int(row["household_size"]),
            budget_egp=(
                Decimal(str(row["budget_egp"])).quantize(_MONEY_QUANT)
                if row.get("budget_egp") is not None
                else None
            ),
            estimated_pack_cost_egp=Decimal(str(row["estimated_pack_cost_egp"])).quantize(_MONEY_QUANT),
            estimated_consumption_cost_egp=Decimal(str(row["estimated_consumption_cost_egp"])).quantize(_MONEY_QUANT),
            status=row["status"],
            created_at=row["created_at"],
            items=items_by_plan.get(row["id"], []),
        )
        for row in plan_rows
    ]
