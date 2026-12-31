"""Transactional store stock reservations for checkout.

These functions must run inside `db.backend_write_transaction()` using the
restricted `foodwise_backend` role. The caller must pass the user ID returned
by the verified Supabase authentication dependency. The service checks that
the active database role and transaction-local `auth.uid()` match that context
before reading or changing checkout inventory.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID


class StoreInventoryReservationError(ValueError):
    """Base error for checkout reservation conflicts."""


class StoreOrderNotReservableError(StoreInventoryReservationError):
    """Raised when the order is missing, owned by another user, or not pending."""


class StoreOfferUnavailableError(StoreInventoryReservationError):
    """Raised when an order contains an inactive or invalid store offer."""


class InsufficientSellableInventoryError(StoreInventoryReservationError):
    """Raised when verified, unexpired stock cannot satisfy a checkout hold."""


class ReservationStateConflictError(StoreInventoryReservationError):
    """Raised when a previous hold needs reconciliation before a retry."""


class StoreInventoryContextError(RuntimeError):
    """Raised when checkout runs outside its restricted, user-scoped transaction."""


@dataclass(frozen=True, slots=True)
class StoreInventoryReservation:
    """A provisional hold created for one order item."""

    id: UUID
    order_id: UUID
    order_item_id: UUID
    store_id: UUID
    store_offer_id: UUID
    qty: int
    expires_at: datetime | None


def _reservation_from_row(row: Mapping[str, Any]) -> StoreInventoryReservation:
    return StoreInventoryReservation(
        id=row["id"],
        order_id=row["order_id"],
        order_item_id=row["order_item_id"],
        store_id=row["store_id"],
        store_offer_id=row["store_offer_id"],
        qty=row["qty"],
        expires_at=row["expires_at"],
    )


def reserve_checkout_inventory(
    conn: Any,
    *,
    actor_user_id: UUID,
    order_id: UUID,
    enable_fefo_batches: bool = True,
) -> tuple[StoreInventoryReservation, ...]:
    """Create a provisional stock hold for every item in a pending order.

    The order row serializes retries for the same checkout. Store-offer rows are
    locked in UUID order so competing checkouts cannot oversell a SKU and do not
    acquire offer locks in conflicting orders. Availability is based on verified
    batches whose printed expiry date is still valid in Africa/Cairo, bounded by
    both the offer's on-hand counter and sellable batch quantity.

    A completed live reservation set is returned unchanged on retry. Partial or
    timed-out-but-unreconciled holds fail closed; callers must let the normal
    reconciliation path resolve them before attempting another hold.
    """
    if not isinstance(actor_user_id, UUID):
        raise TypeError("actor_user_id must be the UUID from verified authentication")

    actor_context = conn.execute(
        "SELECT current_user AS database_role, app_private.fn_caller_uid() AS actor_id"
    ).fetchone()
    if (
        not actor_context
        or actor_context["database_role"] != "foodwise_backend"
        or actor_context["actor_id"] != actor_user_id
    ):
        raise StoreInventoryContextError(
            "Checkout reservation requires a matching foodwise_backend transaction"
        )

    order = conn.execute(
        """
        SELECT id, store_id, customer_id, payment_method, status
        FROM public.orders
        WHERE id = %s
        FOR UPDATE
        """,
        (order_id,),
    ).fetchone()
    if not order or order["customer_id"] != actor_user_id or order["status"] != "pending":
        raise StoreOrderNotReservableError("Only the customer can reserve stock for a pending order")

    items = conn.execute(
        """
        SELECT id, store_offer_id, qty
        FROM public.order_items
        WHERE order_id = %s
        ORDER BY store_offer_id, id
        FOR UPDATE
        """,
        (order_id,),
    ).fetchall()
    if not items:
        raise StoreOrderNotReservableError("An order must contain items before stock is reserved")

    database_now = conn.execute("SELECT now() AS now").fetchone()["now"]

    item_by_id = {item["id"]: item for item in items}
    existing_rows = conn.execute(
        """
        SELECT id, order_id, order_item_id, store_id, store_offer_id, qty,
               status, expires_at
        FROM public.inventory_reservations
        WHERE order_id = %s
        ORDER BY order_item_id, id
        FOR UPDATE
        """,
        (order_id,),
    ).fetchall()
    live_rows = [
        row
        for row in existing_rows
        if row["status"] == "reserved"
        and (row["expires_at"] is None or row["expires_at"] > database_now)
    ]
    stale_unreconciled_rows = [
        row
        for row in existing_rows
        if row["status"] == "reserved" and row not in live_rows
    ]

    if stale_unreconciled_rows:
        raise ReservationStateConflictError(
            "An expired reservation must be reconciled before checkout can retry"
        )
    if live_rows:
        live_by_item = {row["order_item_id"]: row for row in live_rows}
        if len(live_by_item) == len(items) and all(
            item_id in live_by_item
            and live_by_item[item_id]["qty"] == item["qty"]
            and live_by_item[item_id]["store_offer_id"] == item["store_offer_id"]
            for item_id, item in item_by_id.items()
        ):
            return tuple(_reservation_from_row(row) for row in live_rows)
        raise ReservationStateConflictError(
            "The order has a partial or mismatched live reservation set"
        )

    required_by_offer: dict[UUID, int] = defaultdict(int)
    for item in items:
        required_by_offer[item["store_offer_id"]] += item["qty"]

    offers: dict[UUID, Mapping[str, Any]] = {}
    for store_offer_id in sorted(required_by_offer, key=str):
        offer = conn.execute(
            """
            SELECT so.id, so.store_id, so.on_hand_qty, so.reserved_qty, so.is_active,
                   st.is_active AS store_is_active
            FROM public.store_offers so
            JOIN public.stores st ON st.id = so.store_id
            WHERE so.id = %s AND so.store_id = %s
            FOR UPDATE OF so
            """,
            (store_offer_id, order["store_id"]),
        ).fetchone()
        if not offer or not offer["is_active"] or not offer["store_is_active"]:
            raise StoreOfferUnavailableError(f"Store offer is unavailable: {store_offer_id}")
        offers[store_offer_id] = offer

    # Lock eligible batches after all offers when FEFO batch mode is enabled.
    # When `enable_fefo_batches` is False (Simple Stock Mode), capacity is
    # bounded strictly by `on_hand_qty - reserved_qty`.
    eligible_batch_qty: dict[UUID, int] = {}
    if enable_fefo_batches:
        for store_offer_id in sorted(required_by_offer, key=str):
            batches = conn.execute(
                """
                SELECT id, on_hand_qty
                FROM public.store_inventory_batches
                WHERE store_id = %s
                  AND store_offer_id = %s
                  AND verification_status = 'verified'
                  AND expires_at IS NOT NULL
                  AND expires_at >= ((statement_timestamp() AT TIME ZONE 'Africa/Cairo')::date)
                  AND on_hand_qty > 0
                ORDER BY expires_at, received_at, id
                FOR UPDATE
                """,
                (order["store_id"], store_offer_id),
            ).fetchall()
            eligible_batch_qty[store_offer_id] = sum(batch["on_hand_qty"] for batch in batches)

    for store_offer_id in sorted(required_by_offer, key=str):
        offer = offers[store_offer_id]
        already_reserved = offer["reserved_qty"]
        counter_capacity = offer["on_hand_qty"] - already_reserved
        if enable_fefo_batches:
            batch_capacity = eligible_batch_qty[store_offer_id] - already_reserved
            sellable_capacity = max(0, min(counter_capacity, batch_capacity))
        else:
            sellable_capacity = max(0, counter_capacity)
        required_qty = required_by_offer[store_offer_id]
        if required_qty > sellable_capacity:
            raise InsufficientSellableInventoryError(
                f"Offer {store_offer_id} has {sellable_capacity} sellable units; "
                f"checkout needs {required_qty}"
            )

    for store_offer_id in sorted(required_by_offer, key=str):
        reserved = conn.execute(
            """
            UPDATE public.store_offers
            SET reserved_qty = reserved_qty + %s
            WHERE id = %s
              AND store_id = %s
              AND is_active
              AND reserved_qty + %s <= on_hand_qty
            RETURNING id
            """,
            (
                required_by_offer[store_offer_id],
                store_offer_id,
                order["store_id"],
                required_by_offer[store_offer_id],
            ),
        ).fetchone()
        if not reserved:
            raise InsufficientSellableInventoryError(
                f"Offer {store_offer_id} no longer has enough checkout capacity"
            )

    created: list[StoreInventoryReservation] = []
    for item in items:
        row = conn.execute(
            """
            INSERT INTO public.inventory_reservations (
                store_id, store_offer_id, order_id, order_item_id, qty
            )
            VALUES (%s, %s, %s, %s, %s)
            RETURNING id, order_id, order_item_id, store_id, store_offer_id, qty, expires_at
            """,
            (
                order["store_id"],
                item["store_offer_id"],
                order_id,
                item["id"],
                item["qty"],
            ),
        ).fetchone()
        created.append(_reservation_from_row(row))

    return tuple(created)
