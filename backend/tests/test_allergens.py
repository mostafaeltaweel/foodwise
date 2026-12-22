"""Offline unit tests for the dual-level 5-state Fail-Closed allergen safety engine."""

from datetime import datetime, timezone
from uuid import uuid4

import pytest

from app.schemas import DietaryConstraintOut
from app.services.allergens import (
    ALLERGEN_LABELS_AR,
    EU14_ALLERGENS,
    AllergenDeclaration,
    AllergenSafetyState,
    RecipeIngredientRef,
    aggregate_safety_states,
    classify_allergen_pair,
    classify_ingredient_allergen,
    evaluate_recipe_allergen,
    evaluate_recipe_for_allergens,
    extract_active_allergen_codes,
    format_allergen_notice_ar,
)

NOW = datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc)


def _constraint(
    *,
    member_user_id=None,
    constraint_type: str = "allergen",
    allergen_code=None,
    diet_code=None,
) -> DietaryConstraintOut:
    return DietaryConstraintOut(
        id=uuid4(),
        household_id=uuid4(),
        member_user_id=member_user_id,
        constraint_type=constraint_type,
        allergen_code=allergen_code,
        diet_code=diet_code,
        severity="strict",
        created_by=uuid4(),
        created_at=NOW,
        updated_at=NOW,
    )


def test_eu14_labels_and_honest_arabic_notices() -> None:
    assert len(EU14_ALLERGENS) == 14
    assert set(ALLERGEN_LABELS_AR.keys()) == EU14_ALLERGENS

    assert format_allergen_notice_ar("milk", "SAFE_VERIFIED") is None

    contains_msg = format_allergen_notice_ar("sesame", "BLOCKED_CONTAINS")
    assert contains_msg is not None and "لاحتوائه" in contains_msg and "سمسم" in contains_msg

    trace_msg = format_allergen_notice_ar("peanuts", "BLOCKED_TRACE")
    assert trace_msg is not None and "آثار" in trace_msg and "فول سوداني" in trace_msg

    conflict_msg = format_allergen_notice_ar("milk", "CONFLICT")
    assert conflict_msg is not None and "تعارض" in conflict_msg

    unknown_msg = format_allergen_notice_ar("gluten", "UNKNOWN")
    assert unknown_msg is not None
    assert "غير مؤكد خلوه من" in unknown_msg
    assert "لاحتوائه" not in unknown_msg


@pytest.mark.parametrize(
    ("decl", "expected"),
    [
        (None, "UNKNOWN"),
        (AllergenDeclaration("free_of", is_verified=False), "UNKNOWN"),
        (AllergenDeclaration("free_of", is_verified=True), "SAFE_VERIFIED"),
        (AllergenDeclaration("may_contain", is_verified=False), "BLOCKED_TRACE"),
        (AllergenDeclaration("may_contain", is_verified=True), "BLOCKED_TRACE"),
        (AllergenDeclaration("contains", is_verified=False), "BLOCKED_CONTAINS"),
        (AllergenDeclaration("contains", is_verified=True), "BLOCKED_CONTAINS"),
    ],
)
def test_classify_ingredient_allergen_fail_closed(
    decl: AllergenDeclaration | None,
    expected: AllergenSafetyState,
) -> None:
    assert classify_ingredient_allergen(decl) == expected


@pytest.mark.parametrize(
    ("ing_decl", "prod_decl", "expected"),
    [
        (
            AllergenDeclaration("free_of", True),
            AllergenDeclaration("free_of", True),
            "SAFE_VERIFIED",
        ),
        (AllergenDeclaration("free_of", True), None, "UNKNOWN"),
        (None, AllergenDeclaration("free_of", True), "UNKNOWN"),
        (
            AllergenDeclaration("free_of", False),
            AllergenDeclaration("free_of", True),
            "UNKNOWN",
        ),
        (
            AllergenDeclaration("free_of", True),
            AllergenDeclaration("free_of", False),
            "UNKNOWN",
        ),
        (
            AllergenDeclaration("free_of", True),
            AllergenDeclaration("may_contain", True),
            "BLOCKED_TRACE",
        ),
        (
            AllergenDeclaration("may_contain", False),
            AllergenDeclaration("free_of", True),
            "BLOCKED_TRACE",
        ),
        (
            AllergenDeclaration("free_of", True),
            AllergenDeclaration("contains", False),
            "BLOCKED_CONTAINS",
        ),
        (
            AllergenDeclaration("contains", False),
            AllergenDeclaration("free_of", True),
            "BLOCKED_CONTAINS",
        ),
        (
            AllergenDeclaration("contains", True),
            AllergenDeclaration("free_of", True),
            "CONFLICT",
        ),
    ],
)
def test_classify_allergen_pair_dual_level_matrix(
    ing_decl: AllergenDeclaration | None,
    prod_decl: AllergenDeclaration | None,
    expected: AllergenSafetyState,
) -> None:
    assert classify_allergen_pair(ing_decl, prod_decl) == expected


@pytest.mark.parametrize(
    ("states", "expected"),
    [
        ([], "UNKNOWN"),
        (["SAFE_VERIFIED", "SAFE_VERIFIED"], "SAFE_VERIFIED"),
        (["SAFE_VERIFIED", "UNKNOWN"], "UNKNOWN"),
        (["UNKNOWN", "BLOCKED_TRACE"], "BLOCKED_TRACE"),
        (["BLOCKED_TRACE", "BLOCKED_CONTAINS"], "BLOCKED_CONTAINS"),
        (["BLOCKED_CONTAINS", "CONFLICT"], "CONFLICT"),
        (["SAFE_VERIFIED", "CONFLICT", "BLOCKED_TRACE"], "CONFLICT"),
    ],
)
def test_aggregate_safety_states_precedence(
    states: list[AllergenSafetyState],
    expected: AllergenSafetyState,
) -> None:
    assert aggregate_safety_states(states) == expected


def test_extract_active_allergen_codes_household_safety_union() -> None:
    member_a, member_b = uuid4(), uuid4()
    rules = [
        _constraint(member_user_id=None, allergen_code="gluten"),
        _constraint(member_user_id=member_a, allergen_code="milk"),
        _constraint(member_user_id=member_b, allergen_code="sesame"),
        _constraint(member_user_id=None, constraint_type="diet", diet_code="halal"),
    ]

    assert extract_active_allergen_codes(rules, target_scope="whole_household") == frozenset(
        {"gluten", "milk", "sesame"}
    )
    assert extract_active_allergen_codes(
        rules,
        target_scope="selected_members",
        target_member_ids=[member_a],
    ) == frozenset({"gluten", "milk"})

    with pytest.raises(ValueError, match="selected_members"):
        extract_active_allergen_codes(rules, target_scope="selected_members", target_member_ids=[])


def test_evaluate_recipe_egyptian_compound_staples_and_optional_ingredients() -> None:
    chickpeas, lemon, tahini = uuid4(), uuid4(), uuid4()
    decls = {
        (chickpeas, "sesame"): AllergenDeclaration("free_of", is_verified=True),
        (lemon, "sesame"): AllergenDeclaration("free_of", is_verified=True),
        # Egyptian compound staple: tahini contains sesame
        (tahini, "sesame"): AllergenDeclaration("contains", is_verified=True),
    }

    with_required_tahini = [
        RecipeIngredientRef(chickpeas),
        RecipeIngredientRef(lemon),
        RecipeIngredientRef(tahini, is_optional=False),
    ]
    blocked = evaluate_recipe_allergen(with_required_tahini, "sesame", ingredient_decls=decls)
    assert blocked.state == "BLOCKED_CONTAINS"
    assert blocked.is_eligible is False
    assert blocked.notice_ar is not None and "سمسم" in blocked.notice_ar

    with_optional_tahini = [
        RecipeIngredientRef(chickpeas),
        RecipeIngredientRef(lemon),
        RecipeIngredientRef(tahini, is_optional=True),
    ]
    safe = evaluate_recipe_allergen(with_optional_tahini, "sesame", ingredient_decls=decls)
    assert safe.state == "SAFE_VERIFIED"
    assert safe.is_eligible is True
    assert safe.notice_ar is None

    only_optional = [RecipeIngredientRef(tahini, is_optional=True)]
    empty_req = evaluate_recipe_allergen(only_optional, "sesame", ingredient_decls=decls)
    assert empty_req.state == "UNKNOWN"
    assert empty_req.is_eligible is False

    with pytest.raises(ValueError, match="Unsupported EU-14"):
        evaluate_recipe_allergen(with_required_tahini, "corn", ingredient_decls=decls)  # type: ignore[arg-type]


def test_evaluate_recipe_for_allergens_unconstrained_vs_multi_allergen_household() -> None:
    rice, oil, milk_sku = uuid4(), uuid4(), uuid4()
    recipe = [
        RecipeIngredientRef(rice),
        RecipeIngredientRef(oil, product_id=milk_sku),
    ]

    # Household without allergen constraints is never blocked even with empty declarations
    eligible_none, evals_none = evaluate_recipe_for_allergens(recipe, [], ingredient_decls={})
    assert eligible_none is True
    assert evals_none == []

    ing_decls = {
        (rice, "milk"): AllergenDeclaration("free_of", is_verified=True),
        (oil, "milk"): AllergenDeclaration("free_of", is_verified=True),
        (rice, "sesame"): AllergenDeclaration("free_of", is_verified=True),
        (oil, "sesame"): AllergenDeclaration("free_of", is_verified=True),
    }
    prod_decls = {
        # Factory cross-contact trace blocks milk even though base oil is free_of milk
        (milk_sku, "milk"): AllergenDeclaration("may_contain", is_verified=True),
        (milk_sku, "sesame"): AllergenDeclaration("free_of", is_verified=True),
    }

    eligible, evals = evaluate_recipe_for_allergens(
        recipe,
        {"milk", "sesame"},
        ingredient_decls=ing_decls,
        product_decls=prod_decls,
    )
    assert eligible is False
    by_code = {ev.allergen_code: ev for ev in evals}
    assert by_code["milk"].state == "BLOCKED_TRACE"
    assert by_code["milk"].is_eligible is False
    assert by_code["sesame"].state == "SAFE_VERIFIED"
    assert by_code["sesame"].is_eligible is True
