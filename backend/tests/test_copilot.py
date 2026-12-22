"""Offline unit tests for Grounded Gemini Copilot & per-100g comparison (`app.services.copilot`)."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest

from app.services.copilot import (
    NutritionComparisonItem,
    _LlmCopilotDraft,
    _LlmRecipeReason,
    build_model_fallback_chain,
    compare_items_per_100g,
    compute_price_per_100g,
    compute_protein_per_100_kcal,
    detect_ambiguous_query,
    fetch_ingredient_nutrition_items,
    fetch_product_nutrition_items,
    generate_grounded_copilot_answer,
)
from app.services.rag import (
    HybridRetrievalResult,
    RecipeCitation,
    RetrievedRecipe,
)


def _nut_item(
    slug: str,
    name_ar: str,
    *,
    state: str = "raw",
    protein_100g: str | None = "20.00",
    calories_100g: str | None = "200.00",
    sugar_100g: str | None = "2.00",
    price_per_100g_egp: str | None = None,
    is_estimated: bool = False,
) -> NutritionComparisonItem:
    p = Decimal(protein_100g) if protein_100g is not None else None
    c = Decimal(calories_100g) if calories_100g is not None else None
    return NutritionComparisonItem(
        item_kind="ingredient",
        item_id=uuid4(),
        slug_or_barcode=slug,
        name_ar=name_ar,
        name_en=slug,
        state=state,  # type: ignore[arg-type]
        calories_100g=c,
        protein_100g=p,
        carbs_100g=None,
        fat_100g=None,
        sugar_100g=Decimal(sugar_100g) if sugar_100g is not None else None,
        fiber_100g=None,
        sodium_mg_100g=None,
        protein_per_100_kcal=compute_protein_per_100_kcal(p, c),
        price_egp=None,
        price_per_100g_egp=(
            Decimal(price_per_100g_egp) if price_per_100g_egp is not None else None
        ),
        price_observed_at=None,
        is_estimated=is_estimated,
        is_verified=not is_estimated,
        source_url="https://fdc.nal.usda.gov/",
    )


def _retrieved_recipe(slug: str, title_ar: str, title_en: str) -> RetrievedRecipe:
    rid = uuid4()
    return RetrievedRecipe(
        recipe_id=rid,
        slug=slug,
        title_ar=title_ar,
        title_en=title_en,
        cuisine="egyptian",
        servings=4,
        prep_time_min=15,
        cook_time_min=30,
        instructions_ar=None,
        instructions_en="Cook well.",
        image_url="https://example.com/img.jpg",
        tags=("egyptian",),
        citation=RecipeCitation(
            recipe_id=rid,
            slug=slug,
            title_ar=title_ar,
            title_en=title_en,
            source="themealdb",
            source_url=f"https://example.com/recipes/{slug}",
            data_source_id=uuid4(),
            license_status="needs_review",
            is_verified=False,
        ),
        rrf_score=Decimal("0.032787"),
        vector_rank=1,
        fts_rank=1,
        cosine_distance=Decimal("0.150000"),
        ingredients=(),
        matched_pantry_slugs=("white_rice",),
        near_expiry_matched_slugs=(),
        missing_ingredient_slugs=("red_lentils",),
        pantry_coverage_ratio=Decimal("0.5000"),
        has_unverified_units=False,
    )


def _retrieval(
    recipes: tuple[RetrievedRecipe, ...],
    *,
    notices: tuple[str, ...] = (),
    excluded_counts: dict[str, int] | None = None,
) -> HybridRetrievalResult:
    return HybridRetrievalResult(
        query_text="كشري بدون ألبان",
        retrieval_mode="hybrid",
        active_allergens=("milk",),
        recipes=recipes,
        excluded_by_allergen=(),
        excluded_counts_by_state=excluded_counts or {},
        safety_notices_ar=notices,
    )


class _FakeResult:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def fetchall(self) -> list[dict[str, Any]]:
        return self._rows


class _FakeConn:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    def execute(self, sql_text: str, params: tuple[Any, ...] = ()) -> _FakeResult:
        self.calls.append((sql_text, params))
        return _FakeResult(self._rows)


# ---------------------------------------------------------------------------
# 1. Deterministic Decimal Math
# ---------------------------------------------------------------------------


def test_compute_price_per_100g_rounds_half_up() -> None:
    assert compute_price_per_100g(Decimal("45.00"), Decimal("400")) == Decimal("11.25")
    assert compute_price_per_100g(Decimal("10"), Decimal("300")) == Decimal("3.33")
    assert compute_price_per_100g(Decimal("10.005"), Decimal("100")) == Decimal("10.01")


@pytest.mark.parametrize(
    ("price", "pack", "exc_type"),
    [
        (10.5, Decimal("100"), TypeError),
        (Decimal("10"), 100.0, TypeError),
        (True, Decimal("100"), TypeError),
        (Decimal("10"), False, TypeError),
        (Decimal("-1"), Decimal("100"), ValueError),
        (Decimal("10"), Decimal("0"), ValueError),
        (Decimal("10"), Decimal("-50"), ValueError),
    ],
)
def test_compute_price_per_100g_rejects_invalid_inputs(
    price: Any, pack: Any, exc_type: type[Exception]
) -> None:
    with pytest.raises(exc_type):
        compute_price_per_100g(price, pack)


def test_compute_protein_per_100_kcal() -> None:
    assert compute_protein_per_100_kcal(Decimal("22.50"), Decimal("106.00")) == Decimal("21.23")
    assert compute_protein_per_100_kcal(None, Decimal("100")) is None
    assert compute_protein_per_100_kcal(Decimal("10"), None) is None
    assert compute_protein_per_100_kcal(Decimal("10"), Decimal("0")) is None
    with pytest.raises(TypeError):
        compute_protein_per_100_kcal(10.0, Decimal("100"))  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        compute_protein_per_100_kcal(Decimal("-1"), Decimal("100"))


# ---------------------------------------------------------------------------
# 2. compare_items_per_100g
# ---------------------------------------------------------------------------


def test_compare_items_per_100g_ranking_and_unranked() -> None:
    items = [
        _nut_item("chicken", "فراخ", protein_100g="22.50", calories_100g="106.00", price_per_100g_egp="25.00"),
        _nut_item("lentils", "عدس", protein_100g="23.60", calories_100g="360.00", price_per_100g_egp="7.50"),
        _nut_item("oil", "زيت", protein_100g=None, calories_100g="884.00", price_per_100g_egp=None),
    ]

    by_protein = compare_items_per_100g(items, metric="protein_100g")
    assert by_protein.higher_is_better is True
    assert [i.slug_or_barcode for i in by_protein.ranked_items] == ["lentils", "chicken"]
    assert [i.slug_or_barcode for i in by_protein.unranked_items] == ["oil"]
    assert by_protein.winner_slug_or_barcode == "lentils"
    assert by_protein.state_mismatch_warning_ar is None

    by_price = compare_items_per_100g(items, metric="price_per_100g_egp")
    assert by_price.higher_is_better is False
    assert [i.slug_or_barcode for i in by_price.ranked_items] == ["lentils", "chicken"]
    assert by_price.winner_slug_or_barcode == "lentils"

    with pytest.raises(ValueError, match="Unsupported comparison metric"):
        compare_items_per_100g(items, metric="unknown_metric")  # type: ignore[arg-type]


def test_compare_items_per_100g_warns_on_state_mismatch_and_estimated() -> None:
    items = [
        _nut_item("chicken_raw", "دجاج خام", state="raw", protein_100g="22.50"),
        _nut_item("chicken_cooked", "دجاج مطبوخ", state="cooked", protein_100g="29.80", is_estimated=True),
    ]
    res = compare_items_per_100g(items, metric="protein_100g")
    assert res.winner_slug_or_barcode == "chicken_cooked"
    assert res.state_mismatch_warning_ar is not None
    assert "خام" in res.state_mismatch_warning_ar
    assert "مطبوخ" in res.state_mismatch_warning_ar
    assert "(تقديري)" in res.summary_ar


# ---------------------------------------------------------------------------
# 3. detect_ambiguous_query & build_model_fallback_chain
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("query", ["", " ", "ا", "!!!", "عاوز أكل", "اقترح وصفة", "food", "help"])
def test_detect_ambiguous_query_flags_vague_prompts(query: str) -> None:
    assert detect_ambiguous_query(query) is not None


@pytest.mark.parametrize("query", ["كشري", "فراخ", "طحينة", "مقارنة بروتين"])
def test_detect_ambiguous_query_accepts_specific_prompts(query: str) -> None:
    assert detect_ambiguous_query(query) is None


def test_detect_ambiguous_query_bypassed_when_context_present() -> None:
    assert detect_ambiguous_query("عاوز أكل", has_pantry_context=True) is None
    assert detect_ambiguous_query("", has_comparison=True) is None


def test_build_model_fallback_chain_deduplicates_and_trims() -> None:
    chain = build_model_fallback_chain(
        "  gemini-4-hydrogen  ",
        ("gemini-3.5-flash-lite", "gemini-4-hydrogen", " ", "gemini-3.8-flash"),
    )
    assert chain == ("gemini-4-hydrogen", "gemini-3.5-flash-lite", "gemini-3.8-flash")


# ---------------------------------------------------------------------------
# 4. DB Fetch Helpers
# ---------------------------------------------------------------------------


def test_fetch_ingredient_nutrition_items_filters_null_product_id() -> None:
    ing_id = uuid4()
    conn = _FakeConn(
        [
            {
                "ingredient_id": ing_id,
                "slug": "chicken_breast",
                "name_ar": "صدور دجاج",
                "name_en": "Chicken Breast",
                "state": "raw",
                "calories_100g": Decimal("106.00"),
                "protein_100g": Decimal("22.50"),
                "carbs_100g": Decimal("0.00"),
                "fat_100g": Decimal("1.93"),
                "sugar_100g": None,
                "fiber_100g": None,
                "sodium_mg_100g": Decimal("45.00"),
                "is_estimated": False,
                "is_verified": True,
                "source_url": "https://fdc.nal.usda.gov/",
            }
        ]
    )
    assert fetch_ingredient_nutrition_items(conn, []) == []
    assert len(conn.calls) == 0

    items = fetch_ingredient_nutrition_items(conn, ["Chicken_Breast"], preferred_state="raw")
    assert "pn.product_id IS NULL" in conn.calls[0][0]
    assert len(items) == 1
    assert items[0].protein_per_100_kcal == Decimal("21.23")


def test_fetch_product_nutrition_items_derives_price_per_100g_when_missing() -> None:
    pid = uuid4()
    now = datetime.now(timezone.utc)
    conn = _FakeConn(
        [
            {
                "product_id": pid,
                "barcode": "6221007032700",
                "name_ar": "منتج",
                "name_en": "Product",
                "pack_size_canonical_g_ml": Decimal("400.00"),
                "product_source_url": "https://eg.openfoodfacts.org/product/6221007032700",
                "product_is_estimated": True,
                "product_is_verified": False,
                "state": "as_sold",
                "calories_100g": Decimal("400.00"),
                "protein_100g": Decimal("12.00"),
                "carbs_100g": None,
                "fat_100g": None,
                "sugar_100g": None,
                "fiber_100g": None,
                "sodium_mg_100g": None,
                "nutrition_is_estimated": True,
                "nutrition_is_verified": False,
                "nutrition_source_url": None,
                "latest_price": Decimal("80.00"),
                "latest_price_per_100_base": None,
                "latest_price_observed_at": now,
            }
        ]
    )
    assert fetch_product_nutrition_items(conn, []) == []
    assert len(conn.calls) == 0

    items = fetch_product_nutrition_items(conn, [pid])
    assert len(items) == 1
    assert items[0].price_per_100g_egp == Decimal("20.00")
    assert items[0].protein_per_100_kcal == Decimal("3.00")


# ---------------------------------------------------------------------------
# 5. generate_grounded_copilot_answer Guardrails & Fallbacks
# ---------------------------------------------------------------------------


def test_copilot_returns_clarification_without_calling_llm() -> None:
    called = False

    def _llm(_: str, __: str) -> _LlmCopilotDraft:
        nonlocal called
        called = True
        raise AssertionError("LLM must not be called for ambiguous queries")

    ans = generate_grounded_copilot_answer(
        query_text="عاوز أكل",
        retrieval=_retrieval((_retrieved_recipe("koshari", "كشري", "Koshari"),)),
        llm_fn=_llm,
    )
    assert called is False
    assert ans.generation_mode == "clarification_needed"
    assert ans.needs_clarification is True
    assert ans.clarifying_question_ar is not None


def test_copilot_refuses_when_no_safe_matches_without_calling_llm() -> None:
    called = False

    def _llm(_: str, __: str) -> _LlmCopilotDraft:
        nonlocal called
        called = True
        raise AssertionError("LLM must not be called when zero safe recipes exist")

    ans = generate_grounded_copilot_answer(
        query_text="وصفة تارت بالتفاح",
        retrieval=_retrieval((), notices=("غير مؤكد خلوه من ألبان / حليب",), excluded_counts={"UNKNOWN": 2}),
        llm_fn=_llm,
    )
    assert called is False
    assert ans.generation_mode == "no_safe_match"
    assert ans.recommendations == ()
    assert ans.safety_notices_ar == ("غير مؤكد خلوه من ألبان / حليب",)
    assert ans.excluded_counts_by_state == {"UNKNOWN": 2}


def test_copilot_strips_hallucinated_slugs_and_defaults_if_all_invalid() -> None:
    rec = _retrieved_recipe("koshari", "كشري مصري", "Koshari")
    retrieval = _retrieval((rec,))

    # Mix of valid + hallucinated slug -> keeps only valid slug
    ans_mixed = generate_grounded_copilot_answer(
        query_text="كشري",
        retrieval=retrieval,
        llm_fn=lambda _m, _p: _LlmCopilotDraft(
            answer_ar="كشري مصري اختيار ممتاز.",
            recommended_reasons=[
                _LlmRecipeReason(slug="invented_pizza", reason_ar="وصفة وهمية"),
                _LlmRecipeReason(slug="koshari", reason_ar="خالي من الألبان وموثق"),
            ],
            follow_up_tip_ar="راجع المكونات قبل الطبخ.",
        ),
    )
    assert ans_mixed.generation_mode == "llm_grounded"
    assert [r.slug for r in ans_mixed.recommendations] == ["koshari"]
    assert ans_mixed.recommendations[0].source_url == "https://example.com/recipes/koshari"
    assert "راجع المكونات" in ans_mixed.answer_ar

    # Only hallucinated slug -> safely falls back to retrieved safe recipes
    ans_bad = generate_grounded_copilot_answer(
        query_text="كشري",
        retrieval=retrieval,
        llm_fn=lambda _m, _p: _LlmCopilotDraft(
            answer_ar="ملخص",
            recommended_reasons=[_LlmRecipeReason(slug="fake_burger", reason_ar="وهمي")],
        ),
    )
    assert [r.slug for r in ans_bad.recommendations] == ["koshari"]


def test_copilot_model_fallback_chain_recovers_from_503() -> None:
    rec = _retrieved_recipe("ful", "فول مدمس", "Ful Medames")
    cfg = SimpleNamespace(
        gemini_api_key=SimpleNamespace(get_secret_value=lambda: "secret-test"),
        gemini_model="gemini-4-hydrogen",
    )
    attempted: list[str] = []

    def _fake_call(*, api_key: str, model_name: str, prompt: str) -> _LlmCopilotDraft:
        attempted.append(model_name)
        if model_name == "gemini-4-hydrogen":
            raise RuntimeError("503 UNAVAILABLE")
        return _LlmCopilotDraft(
            answer_ar="الفول المدمس آمن لك.",
            recommended_reasons=[_LlmRecipeReason(slug="ful", reason_ar="مصري وآمن")],
        )

    with patch("app.services.copilot._call_gemini_structured", side_effect=_fake_call):
        ans = generate_grounded_copilot_answer(
            query_text="فول مدمس",
            retrieval=_retrieval((rec,)),
            settings=cfg,  # type: ignore[arg-type]
        )

    assert attempted == ["gemini-4-hydrogen", "gemini-3.5-flash-lite"]
    assert ans.generation_mode == "llm_grounded"
    assert ans.model_used == "gemini-3.5-flash-lite"


def test_copilot_falls_back_deterministically_when_all_models_fail_or_no_key() -> None:
    rec = _retrieved_recipe("mulukhiyah", "ملوخية", "Mulukhiyah")
    cfg_no_key = SimpleNamespace(gemini_api_key=None, gemini_model="gemini-4-hydrogen")

    ans_no_key = generate_grounded_copilot_answer(
        query_text="ملوخية",
        retrieval=_retrieval((rec,), notices=("مستبعد لاحتوائه على ألبان / حليب",)),
        settings=cfg_no_key,  # type: ignore[arg-type]
    )
    assert ans_no_key.generation_mode == "deterministic_fallback"
    assert ans_no_key.model_used is None
    assert [r.slug for r in ans_no_key.recommendations] == ["mulukhiyah"]
    assert len(ans_no_key.citations) == 1

    cfg_with_key = SimpleNamespace(
        gemini_api_key=SimpleNamespace(get_secret_value=lambda: "secret-test"),
        gemini_model="gemini-4-hydrogen",
    )
    with patch(
        "app.services.copilot._call_gemini_structured",
        side_effect=RuntimeError("all models down"),
    ):
        ans_down = generate_grounded_copilot_answer(
            query_text="ملوخية",
            retrieval=_retrieval((rec,)),
            settings=cfg_with_key,  # type: ignore[arg-type]
        )
    assert ans_down.generation_mode == "deterministic_fallback"
    assert ans_down.model_used is None
