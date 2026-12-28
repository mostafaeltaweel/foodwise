"""Household membership, dietary safety constraints, and user price observations.

All DB functions expect a caller-managed `rls_transaction(...)` connection so
PostgreSQL RLS enforces household isolation and owner-only dietary writes.
"""

from collections.abc import Collection, Sequence
from datetime import datetime, timedelta
from decimal import Decimal
import json
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from app.schemas import (
    AgeGroup,
    DietaryConstraintCreate,
    DietaryConstraintOut,
    HouseholdCreate,
    HouseholdMemberOut,
    HouseholdMemberProfileCreate,
    HouseholdMemberProfileOut,
    HouseholdMemberProfileUpdate,
    HouseholdOut,
    HouseholdUpdate,
    ProductPriceCreate,
    ProductPriceOut,
    ProfileOut,
    ProfileUpdate,
    RecipeInteractionCreate,
    RecipeInteractionOut,
    RecipeInteractionSummaryOut,
)

TargetScope = Literal["whole_household", "selected_members"]
_CAIRO_TZ = ZoneInfo("Africa/Cairo")

PORTION_MULTIPLIERS: dict[AgeGroup, Decimal] = {
    "infant": Decimal("0.25"),
    "child": Decimal("0.60"),
    "teen": Decimal("1.00"),
    "adult": Decimal("1.00"),
    "senior": Decimal("0.85"),
}

_PROFILE_COLUMNS = (
    "id, full_name, phone, customer_segment, preferred_lang, created_at, updated_at"
)
_UPDATABLE_PROFILE_FIELDS: tuple[str, ...] = ("full_name", "phone", "preferred_lang")
_MEMBER_PROFILE_COLUMNS = (
    "id, household_id, linked_user_id, display_name, birth_year, age_group, "
    "avatar_color, status, created_by, created_at, updated_at"
)


class ProfileNotFoundError(LookupError):
    """Raised when the authenticated user's profile row does not exist."""


class HouseholdNotFoundError(LookupError):
    """Raised when the target household does not exist or is invisible under RLS."""


class MemberProfileNotFoundError(LookupError):
    """Raised when the target family member profile does not exist."""


class DietaryConstraintNotFoundError(LookupError):
    """Raised when the target dietary constraint does not exist."""


def derive_age_and_multiplier(
    birth_year: int | None,
    age_group: AgeGroup,
    *,
    current_year: int | None = None,
) -> tuple[int | None, Decimal]:
    """Derive current age dynamically from `birth_year` in Africa/Cairo timezone."""
    derived_age: int | None = None
    if birth_year is not None:
        year_now = current_year if current_year is not None else datetime.now(_CAIRO_TZ).year
        derived_age = max(0, year_now - birth_year)
    return derived_age, PORTION_MULTIPLIERS[age_group]


def _row_to_member_profile(row: dict[str, Any]) -> HouseholdMemberProfileOut:
    derived_age, multiplier = derive_age_and_multiplier(
        row.get("birth_year"),
        row["age_group"],
    )
    return HouseholdMemberProfileOut.model_validate(
        {
            **row,
            "derived_age_years": derived_age,
            "portion_multiplier": multiplier,
        }
    )


def get_profile(conn: Any, user_id: UUID) -> ProfileOut:
    """Fetch the authenticated user's profile under PostgreSQL RLS."""
    row = conn.execute(
        f"""
        SELECT {_PROFILE_COLUMNS}
        FROM public.profiles
        WHERE id = %s
        LIMIT 1
        """,
        (user_id,),
    ).fetchone()
    if row is None:
        raise ProfileNotFoundError(f"Profile not found: {user_id}")
    return ProfileOut.model_validate(row)


def update_profile(
    conn: Any,
    user_id: UUID,
    payload: ProfileUpdate,
) -> ProfileOut:
    """Update only the allowed profile columns (`full_name`, `phone`, `preferred_lang`).

    Never touches `customer_segment` or `updated_at` in `SET`, respecting
    column-level `GRANT UPDATE (full_name, phone, preferred_lang)` and letting
    `trg_profiles_updated_at` maintain `updated_at`.
    """
    if not payload.model_fields_set:
        raise ValueError("At least one profile field must be provided for update")
    if "full_name" in payload.model_fields_set and payload.full_name is None:
        raise ValueError("full_name cannot be null")
    if "preferred_lang" in payload.model_fields_set and payload.preferred_lang is None:
        raise ValueError("preferred_lang cannot be null")

    assignments: list[str] = []
    params: list[Any] = []
    for field_name in _UPDATABLE_PROFILE_FIELDS:
        if field_name in payload.model_fields_set:
            value = getattr(payload, field_name)
            if field_name == "phone" and value == "":
                value = None
            assignments.append(f"{field_name} = %s")
            params.append(value)

    if not assignments:
        raise ValueError("At least one profile field must be provided for update")

    params.append(user_id)
    set_sql = ", ".join(assignments)

    row = conn.execute(
        f"""
        UPDATE public.profiles
        SET {set_sql}
        WHERE id = %s
        RETURNING {_PROFILE_COLUMNS}
        """,
        tuple(params),
    ).fetchone()
    if row is None:
        raise ProfileNotFoundError(f"Profile not found: {user_id}")
    return ProfileOut.model_validate(row)


def create_household(
    conn: Any,
    actor_user_id: UUID,
    payload: HouseholdCreate,
) -> HouseholdOut:
    """Create a household (DB trigger auto-enrolls creator as active `household_owner`)."""
    row = conn.execute(
        """
        INSERT INTO public.households (name, household_size, default_budget_egp, created_by)
        VALUES (%s, %s, %s, %s)
        RETURNING id, name, household_size, default_budget_egp, created_by, created_at, updated_at
        """,
        (
            payload.name,
            payload.household_size,
            payload.default_budget_egp,
            actor_user_id,
        ),
    ).fetchone()
    return HouseholdOut.model_validate(row)


def list_households(conn: Any) -> list[HouseholdOut]:
    """List households visible to the authenticated user under PostgreSQL RLS."""
    rows = conn.execute(
        """
        SELECT id, name, household_size, default_budget_egp, created_by, created_at, updated_at
        FROM public.households
        ORDER BY created_at ASC
        """
    ).fetchall()
    return [HouseholdOut.model_validate(row) for row in rows]


def update_household(
    conn: Any,
    household_id: UUID,
    payload: HouseholdUpdate,
) -> HouseholdOut:
    """Update household name, size, or default budget (owner-only under RLS)."""
    if not payload.model_fields_set:
        raise ValueError("At least one household field must be provided for update")
    assignments: list[str] = []
    params: list[Any] = []
    if "name" in payload.model_fields_set:
        if payload.name is None or not payload.name.strip():
            raise ValueError("Household name cannot be empty")
        assignments.append("name = %s")
        params.append(payload.name.strip())
    if "household_size" in payload.model_fields_set:
        if payload.household_size is None:
            raise ValueError("household_size cannot be null")
        assignments.append("household_size = %s")
        params.append(payload.household_size)
    if "default_budget_egp" in payload.model_fields_set:
        assignments.append("default_budget_egp = %s")
        params.append(payload.default_budget_egp)

    params.append(household_id)
    row = conn.execute(
        f"""
        UPDATE public.households
        SET {", ".join(assignments)}
        WHERE id = %s
        RETURNING id, name, household_size, default_budget_egp, created_by, created_at, updated_at
        """,
        tuple(params),
    ).fetchone()
    if row is None:
        raise HouseholdNotFoundError(f"Household not found: {household_id}")
    return HouseholdOut.model_validate(row)


def list_member_profiles(
    conn: Any,
    household_id: UUID,
    *,
    include_archived: bool = False,
) -> list[HouseholdMemberProfileOut]:
    """List household member profiles (active only by default, or all incl. archived)."""
    if include_archived:
        rows = conn.execute(
            f"""
            SELECT {_MEMBER_PROFILE_COLUMNS}
            FROM public.household_member_profiles
            WHERE household_id = %s
            ORDER BY (status = 'active') DESC, created_at ASC
            """,
            (household_id,),
        ).fetchall()
    else:
        rows = conn.execute(
            f"""
            SELECT {_MEMBER_PROFILE_COLUMNS}
            FROM public.household_member_profiles
            WHERE household_id = %s AND status = 'active'
            ORDER BY created_at ASC
            """,
            (household_id,),
        ).fetchall()
    return [_row_to_member_profile(row) for row in rows]


def create_member_profile(
    conn: Any,
    household_id: UUID,
    actor_user_id: UUID,
    payload: HouseholdMemberProfileCreate,
) -> HouseholdMemberProfileOut:
    """Create a family member profile (owner-only under RLS)."""
    row = conn.execute(
        f"""
        INSERT INTO public.household_member_profiles (
            household_id, linked_user_id, display_name, birth_year,
            age_group, avatar_color, status, created_by
        )
        VALUES (%s, %s, %s, %s, %s, %s, 'active', %s)
        RETURNING {_MEMBER_PROFILE_COLUMNS}
        """,
        (
            household_id,
            payload.linked_user_id,
            payload.display_name.strip(),
            payload.birth_year,
            payload.age_group,
            payload.avatar_color,
            actor_user_id,
        ),
    ).fetchone()
    return _row_to_member_profile(row)


def update_member_profile(
    conn: Any,
    household_id: UUID,
    profile_id: UUID,
    payload: HouseholdMemberProfileUpdate,
) -> HouseholdMemberProfileOut:
    """Update a family member profile or lifecycle status (active/away/moved_out/passed_away)."""
    if not payload.model_fields_set:
        raise ValueError("At least one member profile field must be provided for update")
    assignments: list[str] = []
    params: list[Any] = []
    if "display_name" in payload.model_fields_set:
        if payload.display_name is None or not payload.display_name.strip():
            raise ValueError("display_name cannot be empty")
        assignments.append("display_name = %s")
        params.append(payload.display_name.strip())
    if "birth_year" in payload.model_fields_set:
        assignments.append("birth_year = %s")
        params.append(payload.birth_year)
    if "age_group" in payload.model_fields_set:
        if payload.age_group is None:
            raise ValueError("age_group cannot be null")
        assignments.append("age_group = %s")
        params.append(payload.age_group)
    if "avatar_color" in payload.model_fields_set:
        if payload.avatar_color is None:
            raise ValueError("avatar_color cannot be null")
        assignments.append("avatar_color = %s")
        params.append(payload.avatar_color)
    if "status" in payload.model_fields_set:
        if payload.status is None:
            raise ValueError("status cannot be null")
        assignments.append("status = %s")
        params.append(payload.status)

    params.extend([profile_id, household_id])
    row = conn.execute(
        f"""
        UPDATE public.household_member_profiles
        SET {", ".join(assignments)}
        WHERE id = %s AND household_id = %s
        RETURNING {_MEMBER_PROFILE_COLUMNS}
        """,
        tuple(params),
    ).fetchone()
    if row is None:
        raise MemberProfileNotFoundError(f"Member profile not found: {profile_id}")
    return _row_to_member_profile(row)


def delete_member_profile(
    conn: Any,
    household_id: UUID,
    profile_id: UUID,
) -> None:
    """Hard-delete a member profile added by mistake (owner-only under RLS)."""
    row = conn.execute(
        """
        DELETE FROM public.household_member_profiles
        WHERE id = %s AND household_id = %s
        RETURNING id
        """,
        (profile_id, household_id),
    ).fetchone()
    if row is None:
        raise MemberProfileNotFoundError(f"Member profile not found: {profile_id}")


def list_household_members(
    conn: Any,
    household_id: UUID,
) -> list[HouseholdMemberOut]:
    """List active members of a household (owners first)."""
    rows = conn.execute(
        """
        SELECT household_id, user_id, role, status, joined_at
        FROM public.household_memberships
        WHERE household_id = %s AND status = 'active'
        ORDER BY (role = 'household_owner') DESC, joined_at ASC
        """,
        (household_id,),
    ).fetchall()
    return [HouseholdMemberOut.model_validate(row) for row in rows]


def list_dietary_constraints(
    conn: Any,
    household_id: UUID,
) -> list[DietaryConstraintOut]:
    """List all allergen and dietary constraints for a household."""
    rows = conn.execute(
        """
        SELECT
            id, household_id, member_user_id, member_profile_id, constraint_type,
            allergen_code, diet_code, severity, created_by, created_at, updated_at
        FROM public.user_dietary_constraints
        WHERE household_id = %s
        ORDER BY created_at ASC
        """,
        (household_id,),
    ).fetchall()
    return [DietaryConstraintOut.model_validate(row) for row in rows]


def add_dietary_constraint(
    conn: Any,
    household_id: UUID,
    actor_user_id: UUID,
    payload: DietaryConstraintCreate,
) -> DietaryConstraintOut:
    """Insert an allergen/diet constraint (PostgreSQL RLS restricts writes to `household_owner`)."""
    row = conn.execute(
        """
        INSERT INTO public.user_dietary_constraints (
            household_id, member_user_id, member_profile_id, constraint_type,
            allergen_code, diet_code, severity, created_by
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING
            id, household_id, member_user_id, member_profile_id, constraint_type,
            allergen_code, diet_code, severity, created_by, created_at, updated_at
        """,
        (
            household_id,
            payload.member_user_id,
            payload.member_profile_id,
            payload.constraint_type,
            payload.allergen_code,
            payload.diet_code,
            payload.severity,
            actor_user_id,
        ),
    ).fetchone()
    return DietaryConstraintOut.model_validate(row)


def delete_dietary_constraint(
    conn: Any,
    household_id: UUID,
    constraint_id: UUID,
) -> None:
    """Delete an allergen/diet constraint (owner-only under RLS)."""
    row = conn.execute(
        """
        DELETE FROM public.user_dietary_constraints
        WHERE id = %s AND household_id = %s
        RETURNING id
        """,
        (constraint_id, household_id),
    ).fetchone()
    if row is None:
        raise DietaryConstraintNotFoundError(f"Dietary constraint not found: {constraint_id}")


def resolve_effective_constraints(
    constraints: Sequence[DietaryConstraintOut],
    *,
    target_scope: TargetScope = "whole_household",
    target_member_ids: Collection[UUID] | None = None,
    active_member_profile_ids: Collection[UUID] | None = None,
) -> list[DietaryConstraintOut]:
    """Apply the Household Safety Union Rule (`AGENTS.md` §3 Q9).

    - `whole_household`: union of household-wide rules (`member_user_id is None`
      and `member_profile_id is None`), all `member_user_id` rules, and
      `member_profile_id` rules belonging to active family members (if
      `active_member_profile_ids` is supplied).
    - `selected_members`: union of household-wide rules and rules whose
      `member_user_id` or `member_profile_id` is in `target_member_ids`
      (fails closed if `target_member_ids` is empty).
    """
    if target_scope == "whole_household":
        if active_member_profile_ids is None:
            return list(constraints)
        active_set = set(active_member_profile_ids)
        return [
            rule
            for rule in constraints
            if rule.member_profile_id is None or rule.member_profile_id in active_set
        ]

    if target_scope != "selected_members":
        raise ValueError(f"Unsupported target_scope: {target_scope!r}")

    member_set = set(target_member_ids or ())
    if not member_set:
        raise ValueError("selected_members scope requires at least one target_member_id")

    return [
        rule
        for rule in constraints
        if (rule.member_user_id is None and rule.member_profile_id is None)
        or (rule.member_user_id is not None and rule.member_user_id in member_set)
        or (rule.member_profile_id is not None and rule.member_profile_id in member_set)
    ]


def log_recipe_interaction(
    conn: Any,
    household_id: UUID,
    actor_user_id: UUID,
    payload: RecipeInteractionCreate,
) -> RecipeInteractionOut:
    """Append an immutable household recipe reaction to `user_recipe_interactions`."""
    row = conn.execute(
        """
        INSERT INTO public.user_recipe_interactions (
            household_id, user_id, recipe_id, event_type, context_json
        )
        VALUES (%s, %s, %s, %s, %s::jsonb)
        RETURNING id, household_id, user_id, recipe_id, event_type, context_json, created_at
        """,
        (
            household_id,
            actor_user_id,
            payload.recipe_id,
            payload.event_type,
            json.dumps(payload.context_json or {}),
        ),
    ).fetchone()
    return RecipeInteractionOut.model_validate(row)


def get_recipe_interaction_summary(
    conn: Any,
    household_id: UUID,
) -> RecipeInteractionSummaryOut:
    """Summarize saved, hidden/disliked, and recently cooked recipes from append-only events."""
    rows = conn.execute(
        """
        SELECT recipe_id, event_type, context_json, created_at
        FROM public.user_recipe_interactions
        WHERE household_id = %s
        ORDER BY created_at ASC
        """,
        (household_id,),
    ).fetchall()

    saved: set[UUID] = set()
    disliked: set[UUID] = set()
    cooked: set[UUID] = set()
    week_cutoff = datetime.now(_CAIRO_TZ) - timedelta(days=7)
    cooked_this_week = 0

    for row in rows:
        recipe_id: UUID = row["recipe_id"]
        event_type: str = row["event_type"]
        ctx = row.get("context_json") or {}
        removed = bool(ctx.get("removed", False)) if isinstance(ctx, dict) else False
        if event_type == "save":
            if removed:
                saved.discard(recipe_id)
            else:
                saved.add(recipe_id)
        elif event_type == "dislike":
            if removed:
                disliked.discard(recipe_id)
            else:
                disliked.add(recipe_id)
        elif event_type == "cook":
            cooked.add(recipe_id)
            created_at = row.get("created_at")
            if isinstance(created_at, datetime):
                ts = created_at if created_at.tzinfo is not None else created_at.replace(tzinfo=_CAIRO_TZ)
                if ts >= week_cutoff:
                    cooked_this_week += 1

    return RecipeInteractionSummaryOut(
        saved_recipe_ids=sorted(saved, key=str),
        disliked_recipe_ids=sorted(disliked, key=str),
        cooked_recipe_ids=sorted(cooked, key=str),
        cooked_this_week_count=cooked_this_week,
    )


def submit_user_price_observation(
    conn: Any,
    actor_user_id: UUID,
    payload: ProductPriceCreate,
) -> ProductPriceOut:
    """Append an unverified user-reported price observation (`source='user_reported'`)."""
    row = conn.execute(
        """
        INSERT INTO public.product_prices (
            product_id, price, currency, package_quantity, unit,
            observed_at, source, submitted_by, is_verified
        )
        VALUES (%s, %s, %s, %s, %s, COALESCE(%s, now()), 'user_reported', %s, false)
        RETURNING
            id, product_id, store_id, price, currency,
            package_quantity, unit, price_per_100_base,
            observed_at, source, submitted_by, is_verified, created_at
        """,
        (
            payload.product_id,
            payload.price,
            payload.currency,
            payload.package_quantity,
            payload.unit,
            payload.observed_at,
            actor_user_id,
        ),
    ).fetchone()
    return ProductPriceOut.model_validate(row)
