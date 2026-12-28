"""Dual-level 5-state Fail-Closed allergen safety engine.

Mirrors `public.fn_classify_allergen_pair` and `public.fn_evaluate_recipe_allergen`
from `database/migrations/0002_mvp1b.sql` and `docs/domain_model.md` Section 9.1:
- Evaluates BOTH ingredient-level (`ingredient_allergens`) and factory/SKU-level
  (`product_allergens`) declarations into 5 explicit states:
  `SAFE_VERIFIED`, `BLOCKED_CONTAINS`, `BLOCKED_TRACE`, `UNKNOWN`, `CONFLICT`.
- Missing `free_of` or `is_verified=False` yields `UNKNOWN` (never marked safe
  for constrained households, and never falsely claims allergen presence).
- Households without a constraint for allergen A are not blocked by `UNKNOWN` for A.
- Recipe safety requires EVERY required ingredient (and mapped SKU if provided)
  to be `SAFE_VERIFIED`.
"""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from app.schemas import AllergenCode, DietaryConstraintOut
from app.services.households import TargetScope, resolve_effective_constraints

AllergenRelation = Literal["contains", "may_contain", "free_of"]
AllergenSafetyState = Literal[
    "SAFE_VERIFIED",
    "BLOCKED_CONTAINS",
    "BLOCKED_TRACE",
    "UNKNOWN",
    "CONFLICT",
]

ALLERGEN_LABELS_AR: dict[str, str] = {
    "gluten": "جلوتين",
    "crustaceans": "قشريات",
    "eggs": "بيض",
    "fish": "أسماك",
    "peanuts": "فول سوداني",
    "soybeans": "فول الصويا",
    "milk": "ألبان / حليب",
    "tree_nuts": "مكسرات",
    "celery": "كرفس",
    "mustard": "خردل",
    "sesame": "سمسم",
    "sulphites": "كبريتيت",
    "lupin": "ترمس",
    "molluscs": "رخويات",
}
EU14_ALLERGENS: frozenset[str] = frozenset(ALLERGEN_LABELS_AR.keys())


@dataclass(frozen=True)
class AllergenDeclaration:
    """Single ingredient-level or product-level allergen declaration."""

    relation_type: AllergenRelation
    is_verified: bool = False


@dataclass(frozen=True)
class RecipeIngredientRef:
    """Structured recipe ingredient reference (with optional mapped SKU)."""

    ingredient_id: UUID
    is_optional: bool = False
    product_id: UUID | None = None


@dataclass(frozen=True)
class AllergenEvaluation:
    """Audit-ready result for one allergen constraint."""

    allergen_code: AllergenCode
    state: AllergenSafetyState
    is_eligible: bool
    notice_ar: str | None = None


def format_allergen_notice_ar(
    allergen_code: AllergenCode,
    state: AllergenSafetyState,
) -> str | None:
    """Format an honest Arabic notice (never falsely claims `UNKNOWN` contains allergen)."""
    label = ALLERGEN_LABELS_AR[allergen_code]
    if state == "SAFE_VERIFIED":
        return None
    if state == "BLOCKED_CONTAINS":
        return f"مستبعد لاحتوائه على {label}"
    if state == "BLOCKED_TRACE":
        return f"مستبعد لاحتمال وجود آثار {label} (تلوث عرضي)"
    if state == "CONFLICT":
        return f"مستبعد لوجود تعارض في بيانات {label} ويحتاج مراجعة"
    return f"غير مؤكد خلوه من {label}"


def classify_ingredient_allergen(
    declaration: AllergenDeclaration | None,
) -> AllergenSafetyState:
    """Classify a single ingredient-level declaration fail-closed."""
    if declaration is None:
        return "UNKNOWN"
    if declaration.relation_type == "contains":
        return "BLOCKED_CONTAINS"
    if declaration.relation_type == "may_contain":
        return "BLOCKED_TRACE"
    if declaration.relation_type == "free_of" and declaration.is_verified is True:
        return "SAFE_VERIFIED"
    return "UNKNOWN"


def classify_allergen_pair(
    ingredient_decl: AllergenDeclaration | None,
    product_decl: AllergenDeclaration | None,
) -> AllergenSafetyState:
    """Classify dual-level (ingredient + product) declarations (1:1 with SQL)."""
    ing_rel = ingredient_decl.relation_type if ingredient_decl is not None else None
    ing_ver = bool(ingredient_decl.is_verified) if ingredient_decl is not None else False
    prod_rel = product_decl.relation_type if product_decl is not None else None
    prod_ver = bool(product_decl.is_verified) if product_decl is not None else False

    if ing_rel == "contains" and ing_ver and prod_rel == "free_of" and prod_ver:
        return "CONFLICT"
    if ing_rel == "contains" or prod_rel == "contains":
        return "BLOCKED_CONTAINS"
    if ing_rel == "may_contain" or prod_rel == "may_contain":
        return "BLOCKED_TRACE"
    if ing_rel == "free_of" and ing_ver and prod_rel == "free_of" and prod_ver:
        return "SAFE_VERIFIED"
    return "UNKNOWN"


def aggregate_safety_states(states: Sequence[AllergenSafetyState]) -> AllergenSafetyState:
    """Aggregate multiple ingredient/SKU states fail-closed (worst state wins)."""
    if not states:
        return "UNKNOWN"
    state_set = set(states)
    if "CONFLICT" in state_set:
        return "CONFLICT"
    if "BLOCKED_CONTAINS" in state_set:
        return "BLOCKED_CONTAINS"
    if "BLOCKED_TRACE" in state_set:
        return "BLOCKED_TRACE"
    if all(state == "SAFE_VERIFIED" for state in states):
        return "SAFE_VERIFIED"
    return "UNKNOWN"


def extract_active_allergen_codes(
    constraints: Sequence[DietaryConstraintOut],
    *,
    target_scope: TargetScope = "whole_household",
    target_member_ids: Collection[UUID] | None = None,
    active_member_profile_ids: Collection[UUID] | None = None,
) -> frozenset[AllergenCode]:
    """Return active EU-14 allergen codes using the Household Safety Union Rule."""
    effective = resolve_effective_constraints(
        constraints,
        target_scope=target_scope,
        target_member_ids=target_member_ids,
        active_member_profile_ids=active_member_profile_ids,
    )
    codes: set[AllergenCode] = set()
    for rule in effective:
        if rule.constraint_type == "allergen" and rule.allergen_code is not None:
            codes.add(rule.allergen_code)
    return frozenset(codes)


def evaluate_recipe_allergen(
    recipe_ingredients: Sequence[RecipeIngredientRef],
    allergen_code: AllergenCode,
    *,
    ingredient_decls: Mapping[tuple[UUID, str], AllergenDeclaration],
    product_decls: Mapping[tuple[UUID, str], AllergenDeclaration] | None = None,
) -> AllergenEvaluation:
    """Evaluate a recipe against one allergen across all required ingredients (and mapped SKUs)."""
    if allergen_code not in EU14_ALLERGENS:
        raise ValueError(f"Unsupported EU-14 allergen code: {allergen_code!r}")

    required = [item for item in recipe_ingredients if not item.is_optional]
    if not required:
        return AllergenEvaluation(
            allergen_code=allergen_code,
            state="UNKNOWN",
            is_eligible=False,
            notice_ar=format_allergen_notice_ar(allergen_code, "UNKNOWN"),
        )

    states: list[AllergenSafetyState] = []
    prod_map = product_decls or {}
    for item in required:
        ing_decl = ingredient_decls.get((item.ingredient_id, allergen_code))
        if item.product_id is not None:
            prod_decl = prod_map.get((item.product_id, allergen_code))
            states.append(classify_allergen_pair(ing_decl, prod_decl))
        else:
            states.append(classify_ingredient_allergen(ing_decl))

    final_state = aggregate_safety_states(states)
    return AllergenEvaluation(
        allergen_code=allergen_code,
        state=final_state,
        is_eligible=(final_state == "SAFE_VERIFIED"),
        notice_ar=format_allergen_notice_ar(allergen_code, final_state),
    )


def evaluate_recipe_for_allergens(
    recipe_ingredients: Sequence[RecipeIngredientRef],
    active_allergens: Collection[AllergenCode],
    *,
    ingredient_decls: Mapping[tuple[UUID, str], AllergenDeclaration],
    product_decls: Mapping[tuple[UUID, str], AllergenDeclaration] | None = None,
) -> tuple[bool, list[AllergenEvaluation]]:
    """Evaluate a recipe against all active household allergens.

    Households with NO active allergen constraints are never blocked (`(True, [])`).
    Otherwise, every constrained allergen must evaluate to `SAFE_VERIFIED`.
    """
    if not active_allergens:
        return True, []

    evaluations = [
        evaluate_recipe_allergen(
            recipe_ingredients,
            code,
            ingredient_decls=ingredient_decls,
            product_decls=product_decls,
        )
        for code in sorted(set(active_allergens))
    ]
    return all(ev.is_eligible for ev in evaluations), evaluations
