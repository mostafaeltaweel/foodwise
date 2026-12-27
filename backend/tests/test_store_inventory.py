"""Unit tests for store checkout reservations."""

from datetime import date, datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.services.store_inventory import (
    InsufficientSellableInventoryError,
    ReservationStateConflictError,
    StoreInventoryContextError,
    StoreOfferUnavailableError,
    StoreOrderNotReservableError,
    reserve_checkout_inventory,
)


NOW = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)


class _FakeResult:
    def __init__(
        self,
        row: dict[str, Any] | None = None,
        rows: list[dict[str, Any]] | None = None,
    ) -> None:
        self._row = row
        self._rows = rows or []

    def fetchone(self) -> dict[str, Any] | None:
        return self._row

    def fetchall(self) -> list[dict[str, Any]]:
        return self._rows


class _FakeStoreConn:
    """Small SQL-aware fake for deterministic reservation service tests."""

    def __init__(
        self,
        actor_id: UUID,
        *,
        database_role: str = "foodwise_backend",
        authenticated_actor_id: UUID | None = None,
    ) -> None:
        self.actor_id = actor_id
        self.database_role = database_role
        self.authenticated_actor_id = authenticated_actor_id or actor_id
        self.store_id = uuid4()
        self.order_id = uuid4()
        self.order: dict[str, Any] = {
            "id": self.order_id,
            "store_id": self.store_id,
            "customer_id": actor_id,
            "payment_method": "cod",
            "status": "pending",
        }
        self.items: list[dict[str, Any]] = []
        self.offers: dict[UUID, dict[str, Any]] = {}
        self.batches: dict[UUID, list[dict[str, Any]]] = {}
        self.reservations: list[dict[str, Any]] = []
        self.offer_updates: list[tuple[UUID, int]] = []
        self.reservation_inserts: list[tuple[UUID, int]] = []
        self.queries: list[str] = []

    def add_item(
        self,
        *,
        qty: int = 1,
        offer_id: UUID | None = None,
        on_hand_qty: int = 5,
        reserved_qty: int = 0,
        batch_qty: int = 5,
        store_active: bool = True,
        offer_active: bool = True,
    ) -> UUID:
        actual_offer_id = offer_id or uuid4()
        item = {"id": uuid4(), "store_offer_id": actual_offer_id, "qty": qty}
        self.items.append(item)
        self.offers[actual_offer_id] = {
            "id": actual_offer_id,
            "store_id": self.store_id,
            "on_hand_qty": on_hand_qty,
            "reserved_qty": reserved_qty,
            "is_active": offer_active,
            "store_is_active": store_active,
        }
        self.batches[actual_offer_id] = (
            [{"id": uuid4(), "on_hand_qty": batch_qty}] if batch_qty else []
        )
        return actual_offer_id

    def execute(self, query: str, params: Any = None) -> _FakeResult:
        self.queries.append(query)
        if "SELECT current_user AS database_role, app_private.fn_caller_uid() AS actor_id" in query:
            return _FakeResult(
                row={
                    "database_role": self.database_role,
                    "actor_id": self.authenticated_actor_id,
                }
            )
        if "FROM public.orders" in query and "FOR UPDATE" in query:
            return _FakeResult(row=self.order)
        if "FROM public.order_items" in query and "FOR UPDATE" in query:
            return _FakeResult(rows=sorted(self.items, key=lambda item: (str(item["store_offer_id"]), str(item["id"]))))
        if "SELECT now() AS now" in query:
            return _FakeResult(row={"now": NOW})
        if "FROM public.inventory_reservations" in query and "FOR UPDATE" in query:
            return _FakeResult(rows=list(self.reservations))
        if "FROM public.store_offers so" in query and "FOR UPDATE OF so" in query:
            offer = self.offers.get(params[0])
            if offer is None or offer["store_id"] != params[1]:
                return _FakeResult()
            return _FakeResult(row=offer)
        if "FROM public.store_inventory_batches" in query and "FOR UPDATE" in query:
            assert "verification_status = 'verified'" in query
            assert "expires_at IS NOT NULL" in query
            assert "Africa/Cairo" in query
            return _FakeResult(rows=self.batches.get(params[1], []))
        if "UPDATE public.store_offers" in query:
            qty, offer_id, store_id, guard_qty = params
            offer = self.offers[offer_id]
            if (
                offer["store_id"] != store_id
                or not offer["is_active"]
                or offer["reserved_qty"] + guard_qty > offer["on_hand_qty"]
            ):
                return _FakeResult()
            offer["reserved_qty"] += qty
            self.offer_updates.append((offer_id, qty))
            return _FakeResult(row={"id": offer_id})
        if "INSERT INTO public.inventory_reservations" in query:
            store_id, offer_id, order_id, item_id, qty = params
            row = {
                "id": uuid4(),
                "order_id": order_id,
                "order_item_id": item_id,
                "store_id": store_id,
                "store_offer_id": offer_id,
                "qty": qty,
                "expires_at": None if self.order["payment_method"] == "cod" else NOW + timedelta(minutes=15),
            }
            self.reservations.append({**row, "status": "reserved"})
            self.reservation_inserts.append((offer_id, qty))
            return _FakeResult(row=row)
        raise AssertionError(f"Unexpected SQL query: {query}")


def test_checkout_reservation_updates_capacity_and_is_idempotent() -> None:
    actor_id = uuid4()
    conn = _FakeStoreConn(actor_id)
    offer_id = conn.add_item(qty=2, on_hand_qty=6, reserved_qty=1, batch_qty=7)

    created = reserve_checkout_inventory(
        conn,
        actor_user_id=actor_id,
        order_id=conn.order_id,
    )

    assert len(created) == 1
    assert created[0].qty == 2
    assert created[0].store_offer_id == offer_id
    assert created[0].expires_at is None  # COD holds stay until picking or cancellation.
    assert conn.offers[offer_id]["reserved_qty"] == 3
    assert conn.offer_updates == [(offer_id, 2)]
    assert len(conn.reservation_inserts) == 1
    assert conn.queries[0] == (
        "SELECT current_user AS database_role, app_private.fn_caller_uid() AS actor_id"
    )

    retried = reserve_checkout_inventory(
        conn,
        actor_user_id=actor_id,
        order_id=conn.order_id,
    )
    assert [reservation.id for reservation in retried] == [created[0].id]
    assert conn.offer_updates == [(offer_id, 2)]
    assert len(conn.reservation_inserts) == 1


def test_checkout_reservation_rejects_foreign_actor_and_non_pending_order() -> None:
    actor_id = uuid4()
    conn = _FakeStoreConn(actor_id)
    conn.add_item()

    with pytest.raises(StoreInventoryContextError):
        reserve_checkout_inventory(conn, actor_user_id=uuid4(), order_id=conn.order_id)
    assert len(conn.queries) == 1

    conn.order["status"] = "confirmed"
    with pytest.raises(StoreOrderNotReservableError):
        reserve_checkout_inventory(conn, actor_user_id=actor_id, order_id=conn.order_id)


@pytest.mark.parametrize(
    ("database_role", "authenticated_actor_id"),
    [
        ("postgres", None),
        ("foodwise_backend", uuid4()),
    ],
)
def test_checkout_reservation_rejects_invalid_database_context(
    database_role: str,
    authenticated_actor_id: UUID | None,
) -> None:
    actor_id = uuid4()
    conn = _FakeStoreConn(
        actor_id,
        database_role=database_role,
        authenticated_actor_id=authenticated_actor_id,
    )
    conn.add_item()

    with pytest.raises(StoreInventoryContextError, match="matching foodwise_backend"):
        reserve_checkout_inventory(conn, actor_user_id=actor_id, order_id=conn.order_id)

    assert len(conn.queries) == 1


def test_checkout_reservation_requires_items_and_active_offer_and_store() -> None:
    actor_id = uuid4()
    empty = _FakeStoreConn(actor_id)
    with pytest.raises(StoreOrderNotReservableError, match="contain items"):
        reserve_checkout_inventory(empty, actor_user_id=actor_id, order_id=empty.order_id)

    inactive_offer = _FakeStoreConn(actor_id)
    inactive_offer.add_item(offer_active=False)
    with pytest.raises(StoreOfferUnavailableError):
        reserve_checkout_inventory(
            inactive_offer,
            actor_user_id=actor_id,
            order_id=inactive_offer.order_id,
        )

    inactive_store = _FakeStoreConn(actor_id)
    inactive_store.add_item(store_active=False)
    with pytest.raises(StoreOfferUnavailableError):
        reserve_checkout_inventory(
            inactive_store,
            actor_user_id=actor_id,
            order_id=inactive_store.order_id,
        )


def test_checkout_reservation_rejects_insufficient_stock_without_partial_updates() -> None:
    actor_id = uuid4()
    conn = _FakeStoreConn(actor_id)
    first_offer = conn.add_item(qty=2, on_hand_qty=5, batch_qty=5)
    second_offer = conn.add_item(qty=1, on_hand_qty=5, batch_qty=0)

    with pytest.raises(InsufficientSellableInventoryError):
        reserve_checkout_inventory(conn, actor_user_id=actor_id, order_id=conn.order_id)

    assert conn.offer_updates == []
    assert conn.reservation_inserts == []
    assert conn.offers[first_offer]["reserved_qty"] == 0
    assert conn.offers[second_offer]["reserved_qty"] == 0


def test_checkout_reservation_rejects_expired_unreconciled_hold() -> None:
    actor_id = uuid4()
    conn = _FakeStoreConn(actor_id)
    offer_id = conn.add_item()
    conn.reservations.append(
        {
            "id": uuid4(),
            "order_id": conn.order_id,
            "order_item_id": conn.items[0]["id"],
            "store_id": conn.store_id,
            "store_offer_id": offer_id,
            "qty": 1,
            "status": "reserved",
            "expires_at": NOW - timedelta(seconds=1),
        }
    )

    with pytest.raises(ReservationStateConflictError, match="must be reconciled"):
        reserve_checkout_inventory(conn, actor_user_id=actor_id, order_id=conn.order_id)

