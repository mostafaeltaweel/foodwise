"""Household membership, dietary safety constraints, and user price observations.

All DB functions expect a caller-managed `rls_transaction(...)` connection so
PostgreSQL RLS enforces household isolation and owner-only dietary writes.
"""

from collections.abc import Collection, Sequence
from typing import Any, Literal
from uuid import UUID

from app.schemas import (
    DietaryConstraintCreate,
    DietaryConstraintOut,
    HouseholdCreate,
    HouseholdMemberOut,
    HouseholdOut,
    ProductPriceCreate,
    ProductPriceOut,
    ProfileOut,
    ProfileUpdate,
)

TargetScope = Literal["whole_household", "selected_members"]

_PROFILE_COLUMNS = (
    "id, full_name, phone, customer_segment, preferred_lang, created_at, updated_at"
)
_UPDATABLE_PROFILE_FIELDS: tuple[str, ...] = ("full_name", "phone", "preferred_lang")


class ProfileNotFoundError(LookupError):
    """Raised when the authenticated user's profile row does not exist."""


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
            id, household_id, member_user_id, constraint_type,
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
            household_id, member_user_id, constraint_type,
            allergen_code, diet_code, severity, created_by
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        RETURNING
            id, household_id, member_user_id, constraint_type,
            allergen_code, diet_code, severity, created_by, created_at, updated_at
        """,
        (
            household_id,
            payload.member_user_id,
            payload.constraint_type,
            payload.allergen_code,
            payload.diet_code,
            payload.severity,
            actor_user_id,
        ),
    ).fetchone()
    return DietaryConstraintOut.model_validate(row)


def resolve_effective_constraints(
    constraints: Sequence[DietaryConstraintOut],
    *,
    target_scope: TargetScope = "whole_household",
    target_member_ids: Collection[UUID] | None = None,
) -> list[DietaryConstraintOut]:
    """Apply the Household Safety Union Rule (`AGENTS.md` §3 Q9).

    - `whole_household`: union of household-wide rules (`member_user_id is None`)
      and ALL member-specific rules.
    - `selected_members`: union of household-wide rules and rules for `target_member_ids`
      (fails closed if `target_member_ids` is empty).
    """
    if target_scope == "whole_household":
        return list(constraints)

    if target_scope != "selected_members":
        raise ValueError(f"Unsupported target_scope: {target_scope!r}")

    member_set = set(target_member_ids or ())
    if not member_set:
        raise ValueError("selected_members scope requires at least one target_member_id")

    return [
        rule
        for rule in constraints
        if rule.member_user_id is None or rule.member_user_id in member_set
    ]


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
