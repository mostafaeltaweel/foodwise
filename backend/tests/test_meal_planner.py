"""Offline unit tests for Lean LangGraph Meal Planner & Pack-Level Cost Engine."""

from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from app.config import Settings, get_settings
from app.main import create_app, get_db_pool
from app.schemas import MealPlanGenerateRequest
from app.services.meal_planner import (
    PricedCandidate,
    ValidPantrySnapshot,
    aggregate_plan_shopping_requirements,
    compute_ingredient_pack_and_consumption_cost,
    run_meal_planner_workflow,
)
from app.services.rag import (
    HybridRetrievalResult,
    RecipeCitation,
    RecipeIngredientLine,
    RetrievedRecipe,
)


def _fake_settings() -> Settings:
    return Settings(
        _env_file=None,
        database_url="postgresql://postgres:test-pass@localhost:5432/foodwise",
        supabase_url="https://example.supabase.co",
        supabase_anon_key="test-anon-key",
    )


def _make_recipe(
    *,
    slug: str,
    title_ar: str,
    title_en: str,
    ingredients: list[RecipeIngredientLine],
    pantry_coverage: str = "0.5000",
    near_expiry: tuple[str, ...] = (),
) -> RetrievedRecipe:
    rid = uuid4()
    return RetrievedRecipe(
        recipe_id=rid,
        slug=slug,
        title_ar=title_ar,
        title_en=title_en,
        cuisine="egyptian",
        servings=2,
        prep_time_min=15,
        cook_time_min=20,
        instructions_ar="خطوات",
        instructions_en="Steps",
        image_url="https://example.com/r.jpg",
        tags=(),
        citation=RecipeCitation(
            recipe_id=rid,
            slug=slug,
            title_ar=title_ar,
            title_en=title_en,
            source="themealdb",
            source_url=f"https://example.com/recipes/{slug}",
            data_source_id=None,
            license_status="needs_review",
            is_verified=False,
        ),
        rrf_score=Decimal("0.050000"),
        vector_rank=1,
        fts_rank=1,
        cosine_distance=Decimal("0.100000"),
        ingredients=tuple(ingredients),
        matched_pantry_slugs=(),
        near_expiry_matched_slugs=near_expiry,
        missing_ingredient_slugs=(),
        pantry_coverage_ratio=Decimal(pantry_coverage),
        has_unverified_units=any(i.measure_status == "unverified" for i in ingredients),
    )


def _ing(
    *,
    slug: str,
    name_ar: str,
    qty: str,
    unit: str,
    status: str = "verified",
) -> RecipeIngredientLine:
    return RecipeIngredientLine(
        ingredient_id=uuid4(),
        slug=slug,
        name_ar=name_ar,
        name_en=slug.replace("_", " ").title(),
        quantity=Decimal(qty),
        unit=unit,
        canonical_qty=Decimal(qty),
        canonical_unit=unit,
        is_optional=False,
        display_note=None,
        measure_status=status,  # type: ignore[arg-type]
    )


def test_pack_and_consumption_cost_exact_decimal_ceiling() -> None:
    # Need 250 ml from 1000 ml pack @ 45.00 EGP -> 1 pack (45.00), consumption 11.25
    packs, pack_cost, cons_cost = compute_ingredient_pack_and_consumption_cost(
        missing_qty=Decimal("250.000"),
        pack_size_value=Decimal("1000.000"),
        unit_pack_price_egp=Decimal("45.00"),
    )
    assert packs == 1
    assert pack_cost == Decimal("45.00")
    assert cons_cost == Decimal("11.25")

    # Need 1200 ml from 1000 ml pack @ 45.00 EGP -> 2 packs (90.00), consumption 54.00
    packs2, pack_cost2, cons_cost2 = compute_ingredient_pack_and_consumption_cost(
        missing_qty=Decimal("1200.000"),
        pack_size_value=Decimal("1000.000"),
        unit_pack_price_egp=Decimal("45.00"),
    )
    assert packs2 == 2
    assert pack_cost2 == Decimal("90.00")
    assert cons_cost2 == Decimal("54.00")


def test_pack_cost_rejects_float_math() -> None:
    with pytest.raises(TypeError, match="Decimal"):
        compute_ingredient_pack_and_consumption_cost(
            missing_qty=250.0,  # type: ignore[arg-type]
            pack_size_value=Decimal("1000"),
            unit_pack_price_egp=Decimal("45"),
        )


def test_langgraph_workflow_prioritizes_near_expiry_and_checks_pack_budget() -> None:
    milk = _ing(slug="milk_whole", name_ar="حليب", qty="500.000", unit="ml")
    unverified_flour = _ing(slug="wheat_flour", name_ar="دقيق", qty="1.000", unit="g", status="unverified")
    unpriced_spice = _ing(slug="sumac", name_ar="سماق", qty="20.000", unit="g", status="verified")

    rec_normal = _make_recipe(
        slug="normal_dish",
        title_ar="طبق عادي",
        title_en="Normal Dish",
        ingredients=[milk],
        pantry_coverage="0.9000",
        near_expiry=(),
    )
    rec_rescue = _make_recipe(
        slug="rescue_dish",
        title_ar="طبق إنقاذ",
        title_en="Rescue Dish",
        ingredients=[milk, unverified_flour, unpriced_spice],
        pantry_coverage="0.4000",
        near_expiry=("tomato",),
    )

    retrieval = HybridRetrievalResult(
        query_text="",
        retrieval_mode="pantry_only",
        active_allergens=(),
        recipes=(rec_normal, rec_rescue),
        excluded_by_allergen=(),
        excluded_counts_by_state={},
        safety_notices_ar=(),
    )

    pantry_by_slug = {
        "tomato": ValidPantrySnapshot(
            ingredient_id=uuid4(),
            slug="tomato",
            name_ar="طماطم",
            name_en="Tomato",
            canonical_unit="g",
            total_valid_qty=Decimal("500.000"),
            min_days_until_expiry=1,
        )
    }
    offer_id = uuid4()
    prices_by_key = {
        (milk.ingredient_id, "ml"): PricedCandidate(
            ingredient_id=milk.ingredient_id,
            product_id=uuid4(),
            product_name_ar="لبن جهينة 1 لتر",
            product_name_en="Juhayna Milk 1L",
            store_offer_id=offer_id,
            store_id=uuid4(),
            pack_size_value=Decimal("1000.000"),
            pack_size_unit="ml",
            unit_pack_price_egp=Decimal("50.00"),
            pricing_status="store_offer",
        )
    }

    req = MealPlanGenerateRequest(
        days=1,
        meals_per_day=1,
        servings=2,
        budget_egp=Decimal("40.00"),  # < 50.00 pack cost, > 25.00 consumption cost
        start_date=date(2026, 12, 28),
        prioritize_near_expiry=True,
        save_plan=False,
    )

    final = run_meal_planner_workflow(
        request=req,
        household_size=2,
        default_budget_egp=None,
        retrieval=retrieval,
        pantry_by_key={},
        pantry_by_slug=pantry_by_slug,
        prices_by_key=prices_by_key,
        settings=None,
    )

    # Near-expiry rescue dish wins first slot
    assert len(final["scheduled_items"]) == 1
    assert final["scheduled_items"][0].slug == "rescue_dish"
    assert final["use_it_first_items"][0].ingredient_slug == "tomato"

    # Unverified flour is blocked from math; unpriced sumac stays 0.00 EGP
    assert final["unverified_ingredients"] == ["دقيق"]
    assert final["unpriced_ingredients"] == ["سماق"]

    # Budget check MUST compare against Actual Pack Cost (50.00 > 40.00), NOT consumption cost (25.00)
    assert final["estimated_pack_cost_egp"] == Decimal("50.00")
    assert final["estimated_consumption_cost_egp"] == Decimal("25.00")
    assert final["budget_exceeded"] is True
    assert final["budget_gap_egp"] == Decimal("10.00")
    assert final["generation_mode"] == "deterministic_fallback"


def test_meal_plan_route_requires_auth_401() -> None:
    app = create_app(manage_pool=False)
    app.dependency_overrides[get_settings] = _fake_settings
    app.dependency_overrides[get_db_pool] = lambda: MagicMock()
    client = TestClient(app)

    res = client.post(
        f"/api/v1/households/{uuid4()}/meal-plans/generate",
        json={"days": 3, "meals_per_day": 2},
    )
    assert res.status_code == 401
