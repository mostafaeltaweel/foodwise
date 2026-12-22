"""Offline unit tests for Hybrid RAG & Fail-Closed SQL Safety (`app.services.rag`)."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import math
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest

from app.schemas import DietaryConstraintOut
from app.services.rag import (
    EmbeddingServiceError,
    MAX_TOP_K,
    build_or_tsquery,
    classify_display_note_status,
    compute_rrf_score,
    embed_query_text,
    extract_search_tokens,
    fetch_safe_valid_pantry_ingredients,
    format_vector_literal,
    retrieve_hybrid_recipes,
)


def _constraint(
    allergen_code: str,
    *,
    household_id: UUID | None = None,
    member_user_id: UUID | None = None,
) -> DietaryConstraintOut:
    now = datetime.now(timezone.utc)
    return DietaryConstraintOut(
        id=uuid4(),
        household_id=household_id or uuid4(),
        member_user_id=member_user_id,
        constraint_type="allergen",
        allergen_code=allergen_code,  # type: ignore[arg-type]
        diet_code=None,
        severity="strict",
        created_by=uuid4(),
        created_at=now,
        updated_at=now,
    )


def _recipe_row(
    recipe_id: UUID,
    slug: str,
    title_ar: str,
    title_en: str,
    *,
    cosine_distance: str | None = None,
    fts_score: str | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": recipe_id,
        "slug": slug,
        "title_ar": title_ar,
        "title_en": title_en,
        "cuisine": "egyptian",
        "servings": 4,
        "prep_time_min": 15,
        "cook_time_min": 30,
        "instructions_ar": None,
        "instructions_en": "Cook well.",
        "image_url": "https://example.com/meal.jpg",
        "tags": ["egyptian"],
        "data_source_id": uuid4(),
        "source": "themealdb",
        "source_url": f"https://example.com/recipes/{slug}",
        "license_status": "needs_review",
        "is_verified": True,
    }
    if cosine_distance is not None:
        row["cosine_distance"] = Decimal(cosine_distance)
    if fts_score is not None:
        row["fts_score"] = Decimal(fts_score)
    return row


def _ingredient_line_row(
    recipe_id: UUID,
    ingredient_id: UUID,
    slug: str,
    *,
    name_ar: str | None = None,
    name_en: str | None = None,
    is_optional: bool = False,
    display_note: str | None = "200g item",
) -> dict[str, Any]:
    return {
        "recipe_id": recipe_id,
        "ingredient_id": ingredient_id,
        "slug": slug,
        "name_ar": name_ar or slug,
        "name_en": name_en or slug,
        "quantity": Decimal("200.000"),
        "unit": "g",
        "canonical_qty": Decimal("200.000"),
        "canonical_unit": "g",
        "is_optional": is_optional,
        "display_note": display_note,
    }


class _FakeResult:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def fetchall(self) -> list[dict[str, Any]]:
        return self._rows


class _FakeConn:
    """Minimal query-routing connection double capturing executed SQL & params."""

    def __init__(
        self,
        *,
        pantry_rows: list[dict[str, Any]] | None = None,
        vector_rows: list[dict[str, Any]] | None = None,
        lexical_rows: list[dict[str, Any]] | None = None,
        pantry_candidate_rows: list[dict[str, Any]] | None = None,
        allergen_eval_rows: list[dict[str, Any]] | None = None,
        recipe_ing_rows: list[dict[str, Any]] | None = None,
        ing_decl_rows: list[dict[str, Any]] | None = None,
        prod_decl_rows: list[dict[str, Any]] | None = None,
    ) -> None:
        self.pantry_rows = pantry_rows or []
        self.vector_rows = vector_rows or []
        self.lexical_rows = lexical_rows or []
        self.pantry_candidate_rows = pantry_candidate_rows or []
        self.allergen_eval_rows = allergen_eval_rows or []
        self.recipe_ing_rows = recipe_ing_rows or []
        self.ing_decl_rows = ing_decl_rows or []
        self.prod_decl_rows = prod_decl_rows or []
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    def execute(self, sql_text: str, params: tuple[Any, ...] = ()) -> _FakeResult:
        self.calls.append((sql_text, params))
        if "FROM public.v_user_inventory_status" in sql_text:
            return _FakeResult(self.pantry_rows)
        if "FROM public.ingredient_allergens" in sql_text:
            return _FakeResult(self.ing_decl_rows)
        if "FROM public.product_allergens" in sql_text:
            return _FakeResult(self.prod_decl_rows)
        if "public.fn_evaluate_recipe_allergen" in sql_text:
            return _FakeResult(self.allergen_eval_rows)
        if "WITH fts_hits AS" in sql_text:
            return _FakeResult(self.lexical_rows)
        if "r.embedding <=>" in sql_text:
            return _FakeResult(self.vector_rows)
        if "FROM public.recipe_ingredients ri" in sql_text:
            return _FakeResult(self.recipe_ing_rows)
        if "FROM public.recipes r" in sql_text:
            return _FakeResult(self.pantry_candidate_rows)
        raise AssertionError(f"Unexpected SQL in _FakeConn: {sql_text}")


# ---------------------------------------------------------------------------
# 1. format_vector_literal
# ---------------------------------------------------------------------------


def test_format_vector_literal_formats_8_decimals() -> None:
    lit = format_vector_literal([0.1, -0.25, 0], expected_dimensions=3)
    assert lit == "[0.10000000,-0.25000000,0.00000000]"


@pytest.mark.parametrize(
    ("vec", "dims"),
    [
        ([0.1, 0.2], 3),
        ([0.1, 0.2, 0.3], 0),
        ([True, 0.2, 0.3], 3),
        ([0.1, False, 0.3], 3),
        ([0.1, math.nan, 0.3], 3),
        ([0.1, math.inf, 0.3], 3),
        ([-math.inf, 0.2, 0.3], 3),
    ],
)
def test_format_vector_literal_rejects_invalid_inputs(
    vec: list[Any], dims: int
) -> None:
    with pytest.raises(ValueError):
        format_vector_literal(vec, expected_dimensions=dims)


# ---------------------------------------------------------------------------
# 2. extract_search_tokens & build_or_tsquery
# ---------------------------------------------------------------------------


def test_extract_search_tokens_strips_stopwords_and_expands_al_prefix() -> None:
    tokens = extract_search_tokens("طريقة عمل الكشري أو الملوخية مع recipe")
    assert tokens == ["الكشري", "كشري", "الملوخية", "ملوخية"]


def test_extract_search_tokens_falls_back_when_only_stopwords() -> None:
    tokens = extract_search_tokens("recipe with the")
    assert tokens == ["recipe", "with", "the"]


def test_build_or_tsquery_sanitizes_operators_and_empty_input() -> None:
    assert build_or_tsquery("   !!! && || () ''  ") is None
    assert build_or_tsquery("koshari & | !(pasta)") == "koshari | pasta"


# ---------------------------------------------------------------------------
# 3. classify_display_note_status & compute_rrf_score
# ---------------------------------------------------------------------------


def test_classify_display_note_status() -> None:
    assert classify_display_note_status("[UNVERIFIED_UNIT] 2 cups Flour") == "unverified"
    assert classify_display_note_status("[TASTE_ONLY] Pinch Salt") == "taste_only"
    assert classify_display_note_status("200g Rice") == "verified"
    assert classify_display_note_status(None) == "verified"


def test_compute_rrf_score_exact_decimal_and_caps_near_expiry_at_3() -> None:
    score = compute_rrf_score(
        vector_rank=1,
        fts_rank=2,
        pantry_coverage_ratio=Decimal("0.5"),
        near_expiry_hits=5,  # capped at 3
    )
    expected = (
        Decimal("1.0") / Decimal(61)
        + Decimal("1.0") / Decimal(62)
        + Decimal("0.5") * Decimal("0.03")
        + Decimal("3") * Decimal("0.02")
    ).quantize(Decimal("0.000001"))
    assert isinstance(score, Decimal)
    assert score == expected


@pytest.mark.parametrize(
    "kwargs",
    [
        {"vector_rank": 1, "fts_rank": None, "pantry_coverage_ratio": 0.5},
        {"vector_rank": 1, "fts_rank": None, "pantry_coverage_ratio": True},
        {"vector_rank": 1, "fts_rank": None, "vector_weight": 1.0},
    ],
)
def test_compute_rrf_score_rejects_float_and_bool(kwargs: dict[str, Any]) -> None:
    with pytest.raises(TypeError):
        compute_rrf_score(**kwargs)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"vector_rank": 0, "fts_rank": None},
        {"vector_rank": None, "fts_rank": -1},
        {"vector_rank": 1, "fts_rank": None, "rrf_k": 0},
        {"vector_rank": 1, "fts_rank": None, "pantry_coverage_ratio": Decimal("1.2")},
        {"vector_rank": 1, "fts_rank": None, "pantry_coverage_ratio": Decimal("-0.1")},
        {"vector_rank": 1, "fts_rank": None, "near_expiry_hits": -1},
    ],
)
def test_compute_rrf_score_rejects_invalid_bounds(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        compute_rrf_score(**kwargs)


# ---------------------------------------------------------------------------
# 4. embed_query_text
# ---------------------------------------------------------------------------


def test_embed_query_text_rejects_blank_and_missing_key() -> None:
    with pytest.raises(EmbeddingServiceError):
        embed_query_text("   ", settings=SimpleNamespace(gemini_api_key=None))  # type: ignore[arg-type]

    with pytest.raises(EmbeddingServiceError):
        embed_query_text("كشري", settings=SimpleNamespace(gemini_api_key=None))  # type: ignore[arg-type]


def test_embed_query_text_validates_dimension_and_wraps_sdk_errors() -> None:
    fake_secret = SimpleNamespace(get_secret_value=lambda: "test-key")
    cfg = SimpleNamespace(
        gemini_api_key=fake_secret,
        gemini_embedding_model="gemini-embedding-001",
        embedding_dimensions=3,
    )

    mock_client = MagicMock()
    mock_client.models.embed_content.return_value = SimpleNamespace(
        embeddings=[SimpleNamespace(values=[0.1, 0.2, 0.3])]
    )
    with patch("app.services.rag.genai.Client", return_value=mock_client):
        assert embed_query_text("كشري", settings=cfg) == [0.1, 0.2, 0.3]  # type: ignore[arg-type]

    mock_client.models.embed_content.return_value = SimpleNamespace(
        embeddings=[SimpleNamespace(values=[0.1, 0.2])]
    )
    with patch("app.services.rag.genai.Client", return_value=mock_client):
        with pytest.raises(EmbeddingServiceError, match="Expected 3-dim"):
            embed_query_text("كشري", settings=cfg)  # type: ignore[arg-type]

    mock_client.models.embed_content.side_effect = RuntimeError("503 unavailable")
    with patch("app.services.rag.genai.Client", return_value=mock_client):
        with pytest.raises(EmbeddingServiceError, match="503 unavailable"):
            embed_query_text("كشري", settings=cfg)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 5. fetch_safe_valid_pantry_ingredients
# ---------------------------------------------------------------------------


def test_fetch_safe_valid_pantry_ingredients_filters_expired_sql_and_unsafe_skus() -> None:
    hh_id = uuid4()
    safe_raw_id = uuid4()
    safe_near_sku_ing = uuid4()
    safe_near_sku_prod = uuid4()
    trace_sku_ing = uuid4()
    trace_sku_prod = uuid4()
    unknown_sku_ing = uuid4()
    unknown_sku_prod = uuid4()

    conn = _FakeConn(
        pantry_rows=[
            {"ingredient_id": safe_raw_id, "product_id": None, "days_until_expiry": 10},
            {"ingredient_id": safe_near_sku_ing, "product_id": safe_near_sku_prod, "days_until_expiry": 2},
            {"ingredient_id": trace_sku_ing, "product_id": trace_sku_prod, "days_until_expiry": 1},
            {"ingredient_id": unknown_sku_ing, "product_id": unknown_sku_prod, "days_until_expiry": 0},
        ],
        ing_decl_rows=[
            {"ingredient_id": safe_near_sku_ing, "allergen_code": "sesame", "relation_type": "free_of", "is_verified": True},
            {"ingredient_id": trace_sku_ing, "allergen_code": "sesame", "relation_type": "free_of", "is_verified": True},
            {"ingredient_id": unknown_sku_ing, "allergen_code": "sesame", "relation_type": "free_of", "is_verified": True},
        ],
        prod_decl_rows=[
            {"product_id": safe_near_sku_prod, "allergen_code": "sesame", "relation_type": "free_of", "is_verified": True},
            {"product_id": trace_sku_prod, "allergen_code": "sesame", "relation_type": "may_contain", "is_verified": True},
            # unknown_sku_prod intentionally absent -> UNKNOWN (fail-closed)
        ],
    )

    valid_ids, near_ids = fetch_safe_valid_pantry_ingredients(
        conn,
        hh_id,
        active_allergens=("sesame",),
        near_expiry_days=3,
    )

    pantry_sql = conn.calls[0][0]
    assert "derived_expiry_status = 'valid'" in pantry_sql
    assert "quantity > 0" in pantry_sql
    assert valid_ids == frozenset({safe_raw_id, safe_near_sku_ing})
    assert near_ids == frozenset({safe_near_sku_ing})


# ---------------------------------------------------------------------------
# 6. retrieve_hybrid_recipes orchestration
# ---------------------------------------------------------------------------


def test_retrieve_hybrid_recipes_merges_rrf_pantry_and_citations() -> None:
    hh_id = uuid4()
    r1_id, r2_id = uuid4(), uuid4()
    lentils_id, rice_id, pasta_id, oil_id = uuid4(), uuid4(), uuid4(), uuid4()

    conn = _FakeConn(
        pantry_rows=[
            {"ingredient_id": lentils_id, "product_id": None, "days_until_expiry": 1},
            {"ingredient_id": rice_id, "product_id": None, "days_until_expiry": 15},
        ],
        vector_rows=[
            _recipe_row(r1_id, "koshari", "كشري مصري", "Koshari", cosine_distance="0.12"),
            _recipe_row(r2_id, "mulukhiyah", "ملوخية", "Mulukhiyah", cosine_distance="0.25"),
        ],
        lexical_rows=[
            _recipe_row(r1_id, "koshari", "كشري مصري", "Koshari", fts_score="0.2"),
        ],
        recipe_ing_rows=[
            _ingredient_line_row(r1_id, lentils_id, "red_lentils", display_note="[UNVERIFIED_UNIT] 1 cup lentils"),
            _ingredient_line_row(r1_id, rice_id, "white_rice", display_note="200g rice"),
            _ingredient_line_row(r1_id, pasta_id, "pasta_dry", display_note="200g pasta"),
            _ingredient_line_row(r1_id, oil_id, "olive_oil", is_optional=True, display_note="[TASTE_ONLY] dash"),
            _ingredient_line_row(r2_id, rice_id, "white_rice", display_note="200g rice"),
        ],
    )

    result = retrieve_hybrid_recipes(
        conn,
        query_text="كشري",
        query_embedding=[0.1, 0.2, 0.3],
        household_id=hh_id,
        expected_dimensions=3,
    )

    assert result.retrieval_mode == "hybrid"
    assert [r.slug for r in result.recipes] == ["koshari", "mulukhiyah"]

    koshari = result.recipes[0]
    assert koshari.vector_rank == 1
    assert koshari.fts_rank == 1
    assert koshari.cosine_distance == Decimal("0.120000")
    assert koshari.matched_pantry_slugs == ("red_lentils", "white_rice")
    assert koshari.near_expiry_matched_slugs == ("red_lentils",)
    assert koshari.missing_ingredient_slugs == ("pasta_dry",)
    assert koshari.pantry_coverage_ratio == Decimal("0.6667")
    assert koshari.has_unverified_units is True
    assert koshari.citation.source_url == "https://example.com/recipes/koshari"


def test_retrieve_hybrid_recipes_excludes_all_unsafe_allergen_states_and_honors_scope() -> None:
    hh_id = uuid4()
    member_a = uuid4()
    member_b = uuid4()
    r_safe, r_contains, r_trace, r_unknown, r_conflict = (uuid4() for _ in range(5))

    constraints = [
        _constraint("milk", household_id=hh_id, member_user_id=member_a),
        _constraint("peanuts", household_id=hh_id, member_user_id=member_b),
    ]

    conn = _FakeConn(
        vector_rows=[
            _recipe_row(r_safe, "safe_dish", "آمن", "Safe", cosine_distance="0.1"),
            _recipe_row(r_contains, "contains_dish", "يحتوي", "Contains", cosine_distance="0.2"),
            _recipe_row(r_trace, "trace_dish", "آثار", "Trace", cosine_distance="0.3"),
            _recipe_row(r_unknown, "unknown_dish", "مجهول", "Unknown", cosine_distance="0.4"),
            _recipe_row(r_conflict, "conflict_dish", "تعارض", "Conflict", cosine_distance="0.5"),
        ],
        allergen_eval_rows=[
            {"recipe_id": r_safe, "allergen_code": "milk", "safety_state": "SAFE_VERIFIED"},
            {"recipe_id": r_contains, "allergen_code": "milk", "safety_state": "BLOCKED_CONTAINS"},
            {"recipe_id": r_trace, "allergen_code": "milk", "safety_state": "BLOCKED_TRACE"},
            {"recipe_id": r_unknown, "allergen_code": "milk", "safety_state": "UNKNOWN"},
            {"recipe_id": r_conflict, "allergen_code": "milk", "safety_state": "CONFLICT"},
        ],
        recipe_ing_rows=[
            _ingredient_line_row(r_safe, uuid4(), "fava_beans"),
        ],
    )

    result = retrieve_hybrid_recipes(
        conn,
        query_text="",
        query_embedding=[0.1, 0.2, 0.3],
        constraints=constraints,
        target_scope="selected_members",
        target_member_ids=[member_a],
        expected_dimensions=3,
    )

    # Only member_a's milk allergy is active (peanuts for member_b excluded by scope)
    assert result.active_allergens == ("milk",)
    assert [r.slug for r in result.recipes] == ["safe_dish"]
    assert result.excluded_counts_by_state == {
        "BLOCKED_CONTAINS": 1,
        "BLOCKED_TRACE": 1,
        "UNKNOWN": 1,
        "CONFLICT": 1,
    }
    assert any("غير مؤكد خلوه من ألبان / حليب" in n for n in result.safety_notices_ar)
    unknown_diag = next(d for d in result.excluded_by_allergen if d.slug == "unknown_dish")
    assert unknown_diag.notices_ar == ("غير مؤكد خلوه من ألبان / حليب",)


def test_retrieve_hybrid_recipes_blocks_dual_level_sku_trace() -> None:
    r_id = uuid4()
    ing_id = uuid4()
    sku_id = uuid4()

    conn = _FakeConn(
        vector_rows=[_recipe_row(r_id, "tahini_free", "طبق آمن", "Safe", cosine_distance="0.1")],
        allergen_eval_rows=[
            {"recipe_id": r_id, "allergen_code": "sesame", "safety_state": "SAFE_VERIFIED"}
        ],
        recipe_ing_rows=[_ingredient_line_row(r_id, ing_id, "flour")],
        ing_decl_rows=[
            {"ingredient_id": ing_id, "allergen_code": "sesame", "relation_type": "free_of", "is_verified": True}
        ],
        prod_decl_rows=[
            {"product_id": sku_id, "allergen_code": "sesame", "relation_type": "may_contain", "is_verified": True}
        ],
    )

    result = retrieve_hybrid_recipes(
        conn,
        query_embedding=[0.1, 0.2, 0.3],
        constraints=[_constraint("sesame")],
        explicit_sku_by_ingredient={ing_id: sku_id},
        expected_dimensions=3,
    )

    assert result.recipes == ()
    assert result.excluded_counts_by_state == {"BLOCKED_TRACE": 1}
    assert result.excluded_by_allergen[0].worst_state == "BLOCKED_TRACE"


def test_retrieve_hybrid_recipes_fts_fallback_and_strict_mode() -> None:
    r_id = uuid4()
    conn = _FakeConn(
        lexical_rows=[_recipe_row(r_id, "ful", "فول مدمس", "Ful Medames", fts_score="0.3")],
        recipe_ing_rows=[_ingredient_line_row(r_id, uuid4(), "fava_beans")],
    )

    def _boom(_: str) -> list[float]:
        raise EmbeddingServiceError("Gemini 503")

    res = retrieve_hybrid_recipes(
        conn,
        query_text="فول مدمس",
        embed_fn=_boom,
        allow_fts_fallback=True,
        expected_dimensions=3,
    )
    assert res.retrieval_mode == "fts_only"
    assert [r.slug for r in res.recipes] == ["ful"]

    with pytest.raises(EmbeddingServiceError, match="Gemini 503"):
        retrieve_hybrid_recipes(
            conn,
            query_text="فول مدمس",
            embed_fn=_boom,
            allow_fts_fallback=False,
            expected_dimensions=3,
        )


def test_retrieve_hybrid_recipes_pantry_only_and_top_k_validation() -> None:
    r_id = uuid4()
    conn = _FakeConn(
        pantry_candidate_rows=[_recipe_row(r_id, "mulukhiyah", "ملوخية", "Mulukhiyah")],
        recipe_ing_rows=[_ingredient_line_row(r_id, uuid4(), "mulukhiyah")],
    )

    res = retrieve_hybrid_recipes(conn, query_text="", expected_dimensions=3)
    assert res.retrieval_mode == "pantry_only"
    assert [r.slug for r in res.recipes] == ["mulukhiyah"]

    with pytest.raises(ValueError, match="top_k"):
        retrieve_hybrid_recipes(conn, top_k=0)

    with pytest.raises(ValueError, match="top_k"):
        retrieve_hybrid_recipes(conn, top_k=MAX_TOP_K + 1)
