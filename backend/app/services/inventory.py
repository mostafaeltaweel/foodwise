"""Home pantry inventory service (verified units, derived expiry, confirmed FEFO deduction).

All DB functions expect a caller-managed `rls_transaction(...)` connection so
PostgreSQL Row-Level Security enforces household membership automatically.
"""

from collections.abc import Sequence
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
import re
from typing import Any
from uuid import UUID

from app.schemas import (
    ConsumptionDeductionCreate,
    ConsumptionLogOut,
    IngredientOut,
    InventoryBatchCreate,
    InventoryBatchOut,
    InventoryBatchUpdate,
)
from app.services.expiry import derive_expiry_status, sort_fefo_valid_batches
from app.services.units import (
    CANONICAL_QUANT,
    UNIVERSAL_SI_CONVERSIONS,
    convert_to_canonical,
    fetch_conversions_for_unit,
)

EDIBLE_CONSUMPTION_EVENTS: frozenset[str] = frozenset({"cooked", "consumed_raw"})

_VIEW_COLUMNS = """
    id, household_id, ingredient_id, custom_item_name, ingredient_name_ar, ingredient_name_en, product_id,
    quantity, unit, canonical_qty, canonical_unit,
    purchased_at, expires_at, storage_location, opened_at, is_opened,
    identity_confidence, verification_status, source,
    derived_expiry_status, days_until_expiry, created_at, updated_at
"""

_INVENTORY_STATUS_SOURCE = """
    SELECT
        inventory_status.*,
        COALESCE(inventory_status.custom_item_name, ingredient.name_ar) AS ingredient_name_ar,
        COALESCE(inventory_status.custom_item_name, ingredient.name_en) AS ingredient_name_en
    FROM public.v_user_inventory_status AS inventory_status
    LEFT JOIN public.ingredients AS ingredient
        ON ingredient.id = inventory_status.ingredient_id
"""

_CUSTOM_SENTINEL_BY_UNIT: dict[str, tuple[str, str]] = {
    "g": ("custom-pantry-g", "g"),
    "kg": ("custom-pantry-g", "g"),
    "ml": ("custom-pantry-ml", "ml"),
    "l": ("custom-pantry-ml", "ml"),
    "pcs": ("custom-pantry-pcs", "pcs"),
}

_ARABIC_DIACRITICS_RE = re.compile(r"[\u064B-\u065F\u0670]")
_ARABIC_NORM_TABLE = str.maketrans({
    "أ": "ا",
    "إ": "ا",
    "آ": "ا",
    "ٱ": "ا",
    "ة": "ه",
    "ى": "ي",
})


def _normalize_arabic_py(text: str) -> str:
    """Normalize Arabic orthographic variants for forgiving pantry search."""
    cleaned = _ARABIC_DIACRITICS_RE.sub("", text.strip().lower())
    return cleaned.translate(_ARABIC_NORM_TABLE)

_INGREDIENT_COLUMNS = """
    i.id, i.slug, i.name_en, i.name_ar, i.category,
    i.canonical_unit, i.is_perishable, i.default_storage, i.is_active
"""

_UPDATABLE_BATCH_FIELDS: tuple[str, ...] = (
    "expires_at",
    "storage_location",
    "opened_at",
    "verification_status",
)


def _escape_ilike(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class InventoryNotFoundError(LookupError):
    """Raised when an ingredient or inventory batch does not exist or is hidden by RLS."""


class UnsafeBatchDeductionError(ValueError):
    """Raised when attempting to cook/consume an `expired` or `unknown` batch."""


class InsufficientInventoryError(ValueError):
    """Raised when requested deduction exceeds batch quantity or mismatches canonical unit."""


def search_ingredients(
    conn: Any,
    *,
    query: str | None = None,
    category: str | None = None,
    limit: int = 25,
) -> list[IngredientOut]:
    """Search active canonical ingredients and their AR/EN/ARZ aliases."""
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")

    clean_query = query.strip() if query is not None else ""
    clean_category = category.strip() if category is not None else ""

    conditions: list[str] = ["i.is_active = true"]
    params: list[Any] = []

    if clean_category:
        conditions.append("lower(i.category) = lower(%s)")
        params.append(clean_category)

    if clean_query:
        norm_query = _normalize_arabic_py(clean_query)
        variants = [norm_query]
        if norm_query.startswith("ال") and len(norm_query) >= 4:
            variants.append(norm_query[2:])

        or_clauses: list[str] = []
        for variant in variants:
            pattern = f"%{_escape_ilike(variant)}%"
            or_clauses.append(
                "("
                "translate(lower(i.name_en), 'أإآٱةى', 'اااااهي') ILIKE %s ESCAPE '\\' OR "
                "translate(lower(i.name_ar), 'أإآٱةى', 'اااااهي') ILIKE %s ESCAPE '\\' OR "
                "i.slug ILIKE %s ESCAPE '\\' OR "
                "EXISTS ("
                "SELECT 1 FROM public.ingredient_aliases ia "
                "WHERE ia.ingredient_id = i.id "
                "AND translate(lower(ia.alias), 'أإآٱةى', 'اااااهي') ILIKE %s ESCAPE '\\'"
                ")"
                ")"
            )
            params.extend([pattern, pattern, pattern, pattern])

        conditions.append("(" + " OR ".join(or_clauses) + ")")

    where_sql = " AND ".join(conditions)
    order_sql = "i.name_en ASC, i.id ASC"
    if clean_query:
        norm_query = _normalize_arabic_py(clean_query)
        prefix = f"{_escape_ilike(norm_query)}%"
        order_sql = (
            "CASE "
            "WHEN translate(lower(i.name_ar), 'أإآٱةى', 'اااااهي') = %s "
            "OR lower(i.name_en) = %s THEN 0 "
            "WHEN translate(lower(i.name_ar), 'أإآٱةى', 'اااااهي') LIKE %s ESCAPE '\\' "
            "OR lower(i.name_en) LIKE %s ESCAPE '\\' THEN 1 "
            "ELSE 2 END, i.name_ar ASC, i.name_en ASC"
        )
        params.extend([norm_query, norm_query, prefix, prefix])
    params.append(limit)

    rows = conn.execute(
        f"""
        SELECT {_INGREDIENT_COLUMNS}
        FROM public.ingredients i
        WHERE {where_sql}
        ORDER BY {order_sql}
        LIMIT %s
        """,
        tuple(params),
    ).fetchall()
    return [IngredientOut.model_validate(row) for row in rows]


def list_household_inventory(
    conn: Any,
    household_id: UUID,
) -> list[InventoryBatchOut]:
    """List household inventory batches with dynamic derived expiry in FEFO order."""
    rows = conn.execute(
        f"""
        SELECT {_VIEW_COLUMNS}
        FROM ({_INVENTORY_STATUS_SOURCE}) AS inventory_status
        WHERE household_id = %s
        ORDER BY opened_at ASC NULLS LAST, expires_at ASC NULLS LAST, created_at ASC
        """,
        (household_id,),
    ).fetchall()
    return [InventoryBatchOut.model_validate(row) for row in rows]


def add_inventory_batch(
    conn: Any,
    household_id: UUID,
    payload: InventoryBatchCreate,
) -> InventoryBatchOut:
    """Create a pantry batch after verifying unit conversion into the ingredient's canonical unit.

    Supports both active catalog ingredients (`payload.ingredient_id`) and free-form
    custom pantry items (`payload.custom_item_name`), mapped to inactive fail-closed
    sentinels with zero fabricated allergen declarations.
    """
    custom_name: str | None = None
    if payload.custom_item_name is not None:
        custom_name = payload.custom_item_name.strip()
        sentinel_info = _CUSTOM_SENTINEL_BY_UNIT.get(payload.unit)
        if sentinel_info is None:
            raise ValueError(
                f"Custom pantry items only support SI units (g, kg, ml, l, pcs); got {payload.unit!r}"
            )
        sentinel_slug, canonical_unit = sentinel_info
        ingredient = conn.execute(
            """
            SELECT id, canonical_unit
            FROM public.ingredients
            WHERE slug = %s
            LIMIT 1
            """,
            (sentinel_slug,),
        ).fetchone()
        if not ingredient:
            raise InventoryNotFoundError(f"Custom pantry sentinel not found: {sentinel_slug}")
        resolved_ingredient_id: UUID = ingredient["id"]
        canonical_qty = convert_to_canonical(
            quantity=payload.quantity,
            from_unit=payload.unit,
            target_canonical_unit=canonical_unit,
            conversions=UNIVERSAL_SI_CONVERSIONS,
            ingredient_id=resolved_ingredient_id,
        )
    else:
        assert payload.ingredient_id is not None
        ingredient = conn.execute(
            """
            SELECT id, canonical_unit
            FROM public.ingredients
            WHERE id = %s AND is_active = true
            LIMIT 1
            """,
            (payload.ingredient_id,),
        ).fetchone()
        if not ingredient:
            raise InventoryNotFoundError(f"Active ingredient not found: {payload.ingredient_id}")

        resolved_ingredient_id = payload.ingredient_id
        canonical_unit = ingredient["canonical_unit"]
        conversions = fetch_conversions_for_unit(
            conn,
            ingredient_id=resolved_ingredient_id,
            from_unit=payload.unit,
            to_canonical_unit=canonical_unit,
        )
        canonical_qty = convert_to_canonical(
            quantity=payload.quantity,
            from_unit=payload.unit,
            target_canonical_unit=canonical_unit,
            conversions=conversions,
            ingredient_id=resolved_ingredient_id,
        )

    inserted = conn.execute(
        """
        INSERT INTO public.user_inventory (
            household_id, ingredient_id, product_id,
            quantity, unit, canonical_qty, canonical_unit,
            purchased_at, expires_at, storage_location, opened_at,
            identity_confidence, verification_status, source, custom_item_name
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (
            household_id,
            resolved_ingredient_id,
            payload.product_id,
            payload.quantity,
            payload.unit,
            canonical_qty,
            canonical_unit,
            payload.purchased_at,
            payload.expires_at,
            payload.storage_location,
            payload.opened_at,
            payload.identity_confidence,
            payload.verification_status,
            payload.source,
            custom_name,
        ),
    ).fetchone()

    view_row = conn.execute(
        f"""
        SELECT {_VIEW_COLUMNS}
        FROM ({_INVENTORY_STATUS_SOURCE}) AS inventory_status
        WHERE id = %s AND household_id = %s
        LIMIT 1
        """,
        (inserted["id"], household_id),
    ).fetchone()
    return InventoryBatchOut.model_validate(view_row)


def delete_inventory_batch(
    conn: Any,
    household_id: UUID,
    batch_id: UUID,
) -> None:
    """Delete an unlogged household pantry batch; rejects if referenced by consumption_logs."""
    has_logs = conn.execute(
        """
        SELECT 1 FROM public.consumption_logs
        WHERE inventory_batch_id = %s AND household_id = %s
        LIMIT 1
        """,
        (batch_id, household_id),
    ).fetchone()
    if has_logs:
        raise ValueError(
            "Cannot delete a batch that already has consumption logs; deduct its remaining quantity instead."
        )

    deleted = conn.execute(
        """
        DELETE FROM public.user_inventory
        WHERE id = %s AND household_id = %s
        RETURNING id
        """,
        (batch_id, household_id),
    ).fetchone()
    if not deleted:
        raise InventoryNotFoundError(f"Inventory batch not found: {batch_id}")


def update_inventory_batch(
    conn: Any,
    household_id: UUID,
    batch_id: UUID,
    payload: InventoryBatchUpdate,
) -> InventoryBatchOut:
    """Update allowed metadata fields on a household batch and re-read derived expiry."""
    assignments: list[str] = []
    params: list[Any] = []
    for field_name in _UPDATABLE_BATCH_FIELDS:
        if field_name in payload.model_fields_set:
            assignments.append(f"{field_name} = %s")
            params.append(getattr(payload, field_name))

    if not assignments:
        raise ValueError("At least one updatable field must be provided")

    params.extend([batch_id, household_id])
    set_sql = ", ".join(assignments)

    updated = conn.execute(
        f"""
        UPDATE public.user_inventory
        SET {set_sql}
        WHERE id = %s AND household_id = %s
        RETURNING id
        """,
        tuple(params),
    ).fetchone()
    if not updated:
        raise InventoryNotFoundError(f"Inventory batch not found: {batch_id}")

    view_row = conn.execute(
        f"""
        SELECT {_VIEW_COLUMNS}
        FROM ({_INVENTORY_STATUS_SOURCE}) AS inventory_status
        WHERE id = %s AND household_id = %s
        LIMIT 1
        """,
        (updated["id"], household_id),
    ).fetchone()
    return InventoryBatchOut.model_validate(view_row)


def propose_fefo_deduction(
    batches: Sequence[Any],
    *,
    required_canonical_qty: Decimal,
    reference_date: date | None = None,
) -> tuple[list[tuple[UUID, Decimal]], Decimal]:
    """Plan non-mutating FEFO split allocations across `valid` batches only.

    Returns `(allocations, shortfall_qty)` where `allocations` is a list of
    `(batch_id, qty_to_deduct)` pairs; never mutates the DB and never selects
    `expired` or `unknown` batches.
    """
    if isinstance(required_canonical_qty, bool) or isinstance(required_canonical_qty, float):
        raise TypeError("required_canonical_qty must be Decimal, never float or bool")
    remaining = Decimal(required_canonical_qty)
    if remaining <= Decimal("0"):
        raise ValueError("required_canonical_qty must be > 0")

    valid_batches = sort_fefo_valid_batches(batches, reference_date=reference_date)
    allocations: list[tuple[UUID, Decimal]] = []

    for batch in valid_batches:
        if remaining <= Decimal("0"):
            break
        batch_id = batch["id"] if isinstance(batch, dict) else batch.id
        available = Decimal(
            str(batch["canonical_qty"] if isinstance(batch, dict) else batch.canonical_qty)
        )
        take = min(available, remaining).quantize(CANONICAL_QUANT, rounding=ROUND_HALF_UP)
        if take > Decimal("0"):
            allocations.append((batch_id, take))
            remaining = (remaining - take).quantize(CANONICAL_QUANT, rounding=ROUND_HALF_UP)

    return allocations, remaining


def deduct_inventory_batch(
    conn: Any,
    household_id: UUID,
    actor_user_id: UUID,
    payload: ConsumptionDeductionCreate,
    *,
    reference_date: date | None = None,
) -> tuple[InventoryBatchOut, ConsumptionLogOut]:
    """Atomically deduct a confirmed quantity from one batch and append a consumption log.

    Rules:
    - Requires explicit `payload.is_confirmed is True`.
    - Blocks `cooked`/`consumed_raw` on `expired` or `unknown` batches; permits
      waste/adjustment logging (`wasted_expired`, `wasted_spoiled`, `adjusted`).
    - Locks the batch row (`FOR UPDATE`), prevents over-deduction, scales `quantity`
      proportionally in `Decimal`, and appends an immutable `consumption_logs` row.
    """
    if payload.is_confirmed is not True:
        raise ValueError("Inventory deduction requires explicit user confirmation")

    batch = conn.execute(
        """
        SELECT
            id, household_id, ingredient_id, quantity, unit,
            canonical_qty, canonical_unit, expires_at, verification_status
        FROM public.user_inventory
        WHERE id = %s AND household_id = %s
        FOR UPDATE
        """,
        (payload.inventory_batch_id, household_id),
    ).fetchone()
    if not batch:
        raise InventoryNotFoundError(f"Inventory batch not found: {payload.inventory_batch_id}")

    if payload.canonical_unit != batch["canonical_unit"]:
        raise InsufficientInventoryError(
            f"Unit mismatch: batch uses {batch['canonical_unit']!r}, "
            f"got {payload.canonical_unit!r}"
        )

    expiry_status = derive_expiry_status(
        batch["expires_at"],
        batch["verification_status"],
        reference_date=reference_date,
    )
    if payload.event_type in EDIBLE_CONSUMPTION_EVENTS and expiry_status != "valid":
        raise UnsafeBatchDeductionError(
            f"Cannot log {payload.event_type!r} on batch with derived status {expiry_status!r}"
        )

    current_canonical = Decimal(str(batch["canonical_qty"]))
    if payload.qty_deducted > current_canonical:
        raise InsufficientInventoryError(
            f"Requested {payload.qty_deducted} exceeds available {current_canonical}"
        )

    new_canonical = (current_canonical - payload.qty_deducted).quantize(
        CANONICAL_QUANT,
        rounding=ROUND_HALF_UP,
    )
    current_qty = Decimal(str(batch["quantity"]))
    if new_canonical == Decimal("0"):
        new_quantity = Decimal("0.000")
    else:
        new_quantity = (current_qty * new_canonical / current_canonical).quantize(
            CANONICAL_QUANT,
            rounding=ROUND_HALF_UP,
        )

    conn.execute(
        """
        UPDATE public.user_inventory
        SET canonical_qty = %s, quantity = %s
        WHERE id = %s AND household_id = %s
        """,
        (new_canonical, new_quantity, batch["id"], household_id),
    )

    log_row = conn.execute(
        """
        INSERT INTO public.consumption_logs (
            household_id, inventory_batch_id, ingredient_id, recipe_id,
            event_type, qty_deducted, canonical_unit,
            is_confirmed, estimated_value_egp, logged_by
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING
            id, household_id, inventory_batch_id, ingredient_id, recipe_id,
            event_type, qty_deducted, canonical_unit,
            is_confirmed, estimated_value_egp, logged_by, logged_at
        """,
        (
            household_id,
            batch["id"],
            batch["ingredient_id"],
            payload.recipe_id,
            payload.event_type,
            payload.qty_deducted,
            payload.canonical_unit,
            True,
            payload.estimated_value_egp,
            actor_user_id,
        ),
    ).fetchone()

    view_row = conn.execute(
        f"""
        SELECT {_VIEW_COLUMNS}
        FROM ({_INVENTORY_STATUS_SOURCE}) AS inventory_status
        WHERE id = %s AND household_id = %s
        LIMIT 1
        """,
        (batch["id"], household_id),
    ).fetchone()

    return (
        InventoryBatchOut.model_validate(view_row),
        ConsumptionLogOut.model_validate(log_row),
    )
