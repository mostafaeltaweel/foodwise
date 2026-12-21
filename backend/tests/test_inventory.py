"""Offline unit tests for home pantry inventory, FEFO planning, and confirmed deduction."""

from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.schemas import ConsumptionDeductionCreate, InventoryBatchCreate
from app.services.expiry import derive_expiry_status
from app.services.inventory import (
    InsufficientInventoryError,
    InventoryNotFoundError,
    UnsafeBatchDeductionError,
    add_inventory_batch,
    deduct_inventory_batch,
    list_household_inventory,
    propose_fefo_deduction,
)
from app.services.units import UNIVERSAL_SI_CONVERSIONS, UnverifiedUnitConversionError

REF_DATE = date(2026, 12, 21)
NOW = datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc)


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


class _FakeInventoryConn:
    def __init__(
        self,
        *,
        ingredient_row: dict[str, Any] | None = None,
        conversions: list[dict[str, Any]] | None = None,
        batch_row: dict[str, Any] | None = None,
    ) -> None:
        self.ingredient_row = dict(ingredient_row) if ingredient_row is not None else None
        self.conversions = list(conversions) if conversions is not None else []
        self.batch_row = dict(batch_row) if batch_row is not None else None
        self.writes: list[tuple[str, Any]] = []

    def _view_row(self, batch: dict[str, Any]) -> dict[str, Any]:
        status = derive_expiry_status(
            batch["expires_at"],
            batch["verification_status"],
            reference_date=REF_DATE,
        )
        days = (batch["expires_at"] - REF_DATE).days if batch["expires_at"] else None
        return {
            **batch,
            "product_id": batch.get("product_id"),
            "purchased_at": batch.get("purchased_at"),
            "storage_location": batch.get("storage_location", "fridge"),
            "opened_at": batch.get("opened_at"),
            "is_opened": batch.get("opened_at") is not None,
            "identity_confidence": batch.get("identity_confidence", "manual"),
            "source": batch.get("source", "manual"),
            "derived_expiry_status": status,
            "days_until_expiry": days,
            "created_at": NOW,
            "updated_at": NOW,
        }

    def execute(self, query: str, params: Any = None) -> _FakeResult:
        if "FROM public.ingredients" in query:
            return _FakeResult(row=self.ingredient_row)
        if "FROM public.unit_conversions" in query:
            return _FakeResult(rows=self.conversions)
        if "INSERT INTO public.user_inventory" in query:
            self.writes.append(("insert_inventory", params))
            bid = uuid4()
            self.batch_row = {
                "id": bid,
                "household_id": params[0],
                "ingredient_id": params[1],
                "product_id": params[2],
                "quantity": params[3],
                "unit": params[4],
                "canonical_qty": params[5],
                "canonical_unit": params[6],
                "purchased_at": params[7],
                "expires_at": params[8],
                "storage_location": params[9],
                "opened_at": params[10],
                "identity_confidence": params[11],
                "verification_status": params[12],
                "source": params[13],
            }
            return _FakeResult(row={"id": bid})
        if "FROM public.user_inventory" in query and "FOR UPDATE" in query:
            return _FakeResult(row=dict(self.batch_row) if self.batch_row else None)
        if "UPDATE public.user_inventory" in query:
            self.writes.append(("update_inventory", params))
            assert self.batch_row is not None
            self.batch_row["canonical_qty"] = params[0]
            self.batch_row["quantity"] = params[1]
            return _FakeResult()
        if "INSERT INTO public.consumption_logs" in query:
            self.writes.append(("insert_log", params))
            return _FakeResult(
                row={
                    "id": uuid4(),
                    "household_id": params[0],
                    "inventory_batch_id": params[1],
                    "ingredient_id": params[2],
                    "recipe_id": params[3],
                    "event_type": params[4],
                    "qty_deducted": params[5],
                    "canonical_unit": params[6],
                    "is_confirmed": params[7],
                    "estimated_value_egp": params[8],
                    "logged_by": params[9],
                    "logged_at": NOW,
                }
            )
        if "FROM public.v_user_inventory_status" in query:
            if "WHERE id = %s" in query:
                return _FakeResult(row=self._view_row(self.batch_row) if self.batch_row else None)
            rows = [self._view_row(self.batch_row)] if self.batch_row else []
            return _FakeResult(rows=rows)
        raise AssertionError(f"Unexpected SQL query: {query}")


def _make_batch_row(
    *,
    household_id: UUID,
    ingredient_id: UUID,
    expires_at: date | None = date(2026, 12, 30),
    verification_status: str = "user_confirmed",
) -> dict[str, Any]:
    return {
        "id": uuid4(),
        "household_id": household_id,
        "ingredient_id": ingredient_id,
        "quantity": Decimal("2.000"),
        "unit": "kg",
        "canonical_qty": Decimal("2000.000"),
        "canonical_unit": "g",
        "expires_at": expires_at,
        "verification_status": verification_status,
    }


def test_list_household_inventory_returns_validated_models() -> None:
    hh_id, ing_id = uuid4(), uuid4()
    batch = _make_batch_row(household_id=hh_id, ingredient_id=ing_id)
    conn = _FakeInventoryConn(batch_row=batch)

    items = list_household_inventory(conn, hh_id)
    assert len(items) == 1
    assert items[0].id == batch["id"]
    assert items[0].derived_expiry_status == "valid"


def test_add_inventory_batch_converts_verified_units() -> None:
    hh_id, ing_id = uuid4(), uuid4()
    conn = _FakeInventoryConn(
        ingredient_row={"id": ing_id, "canonical_unit": "g"},
        conversions=[dict(UNIVERSAL_SI_CONVERSIONS[1])],
    )

    added = add_inventory_batch(
        conn,
        hh_id,
        InventoryBatchCreate(
            ingredient_id=ing_id,
            quantity=Decimal("1.500"),
            unit="KG",
            expires_at=date(2026, 12, 30),
            storage_location="fridge",
            verification_status="user_confirmed",
        ),
    )

    assert added.canonical_qty == Decimal("1500.000")
    assert added.canonical_unit == "g"
    assert added.derived_expiry_status == "valid"


def test_add_inventory_batch_rejects_missing_ingredient_and_unverified_unit() -> None:
    hh_id, ing_id = uuid4(), uuid4()
    payload = InventoryBatchCreate(
        ingredient_id=ing_id,
        quantity=Decimal("2.000"),
        unit="cup",
        storage_location="pantry",
    )

    with pytest.raises(InventoryNotFoundError):
        add_inventory_batch(_FakeInventoryConn(ingredient_row=None), hh_id, payload)

    with pytest.raises(UnverifiedUnitConversionError):
        add_inventory_batch(
            _FakeInventoryConn(
                ingredient_row={"id": ing_id, "canonical_unit": "g"},
                conversions=[],
            ),
            hh_id,
            payload,
        )


def test_propose_fefo_deduction_splits_valid_batches_and_reports_shortfall() -> None:
    opened_id, valid_id, expired_id, unknown_id = uuid4(), uuid4(), uuid4(), uuid4()
    batches = [
        {"id": expired_id, "canonical_qty": Decimal("500.000"), "expires_at": date(2026, 12, 20), "verification_status": "user_confirmed", "opened_at": None},
        {"id": unknown_id, "canonical_qty": Decimal("500.000"), "expires_at": date(2026, 12, 22), "verification_status": "unverified", "opened_at": None},
        {"id": valid_id, "canonical_qty": Decimal("300.000"), "expires_at": date(2026, 12, 23), "verification_status": "user_confirmed", "opened_at": None},
        {"id": opened_id, "canonical_qty": Decimal("200.000"), "expires_at": date(2026, 12, 28), "verification_status": "user_confirmed", "opened_at": NOW},
    ]

    allocs, shortfall = propose_fefo_deduction(
        batches,
        required_canonical_qty=Decimal("350.000"),
        reference_date=REF_DATE,
    )
    assert allocs == [(opened_id, Decimal("200.000")), (valid_id, Decimal("150.000"))]
    assert shortfall == Decimal("0.000")

    allocs2, shortfall2 = propose_fefo_deduction(
        batches,
        required_canonical_qty=Decimal("700.000"),
        reference_date=REF_DATE,
    )
    assert allocs2 == [(opened_id, Decimal("200.000")), (valid_id, Decimal("300.000"))]
    assert shortfall2 == Decimal("200.000")

    with pytest.raises(TypeError):
        propose_fefo_deduction(batches, required_canonical_qty=100.0, reference_date=REF_DATE)  # type: ignore[arg-type]

    with pytest.raises(ValueError):
        propose_fefo_deduction(batches, required_canonical_qty=Decimal("0"), reference_date=REF_DATE)


def test_deduct_inventory_batch_updates_proportionally_and_depletes_cleanly() -> None:
    hh_id, ing_id, actor_id = uuid4(), uuid4(), uuid4()
    batch = _make_batch_row(household_id=hh_id, ingredient_id=ing_id)
    conn = _FakeInventoryConn(batch_row=batch)

    updated, log = deduct_inventory_batch(
        conn,
        hh_id,
        actor_id,
        ConsumptionDeductionCreate(
            inventory_batch_id=batch["id"],
            event_type="cooked",
            qty_deducted=Decimal("500.000"),
            canonical_unit="g",
        ),
        reference_date=REF_DATE,
    )
    assert updated.canonical_qty == Decimal("1500.000")
    assert updated.quantity == Decimal("1.500")
    assert log.qty_deducted == Decimal("500.000")
    assert log.logged_by == actor_id
    assert log.is_confirmed is True

    depleted, _ = deduct_inventory_batch(
        conn,
        hh_id,
        actor_id,
        ConsumptionDeductionCreate(
            inventory_batch_id=batch["id"],
            event_type="cooked",
            qty_deducted=Decimal("1500.000"),
            canonical_unit="g",
        ),
        reference_date=REF_DATE,
    )
    assert depleted.canonical_qty == Decimal("0.000")
    assert depleted.quantity == Decimal("0.000")


@pytest.mark.parametrize(
    ("expires_at", "verification_status", "event_type"),
    [
        (date(2026, 12, 20), "user_confirmed", "cooked"),
        (date(2026, 12, 20), "user_confirmed", "consumed_raw"),
        (date(2026, 12, 30), "unverified", "cooked"),
        (None, "user_confirmed", "consumed_raw"),
    ],
)
def test_deduct_inventory_batch_blocks_edible_events_on_unsafe_batches(
    expires_at: date | None,
    verification_status: str,
    event_type: str,
) -> None:
    hh_id, ing_id, actor_id = uuid4(), uuid4(), uuid4()
    batch = _make_batch_row(
        household_id=hh_id,
        ingredient_id=ing_id,
        expires_at=expires_at,
        verification_status=verification_status,
    )
    conn = _FakeInventoryConn(batch_row=batch)

    with pytest.raises(UnsafeBatchDeductionError):
        deduct_inventory_batch(
            conn,
            hh_id,
            actor_id,
            ConsumptionDeductionCreate(
                inventory_batch_id=batch["id"],
                event_type=event_type,
                qty_deducted=Decimal("100.000"),
                canonical_unit="g",
            ),
            reference_date=REF_DATE,
        )
    assert conn.writes == []


@pytest.mark.parametrize("event_type", ["wasted_expired", "wasted_spoiled", "adjusted"])
def test_deduct_inventory_batch_allows_waste_and_adjustment_on_expired_batch(
    event_type: str,
) -> None:
    hh_id, ing_id, actor_id = uuid4(), uuid4(), uuid4()
    expired_batch = _make_batch_row(
        household_id=hh_id,
        ingredient_id=ing_id,
        expires_at=date(2026, 12, 20),
    )
    conn = _FakeInventoryConn(batch_row=expired_batch)

    updated, log = deduct_inventory_batch(
        conn,
        hh_id,
        actor_id,
        ConsumptionDeductionCreate(
            inventory_batch_id=expired_batch["id"],
            event_type=event_type,
            qty_deducted=Decimal("2000.000"),
            canonical_unit="g",
        ),
        reference_date=REF_DATE,
    )
    assert updated.canonical_qty == Decimal("0.000")
    assert log.event_type == event_type


def test_deduct_inventory_batch_rejects_missing_unit_mismatch_and_over_deduction() -> None:
    hh_id, ing_id, actor_id = uuid4(), uuid4(), uuid4()
    batch = _make_batch_row(household_id=hh_id, ingredient_id=ing_id)

    with pytest.raises(InventoryNotFoundError):
        deduct_inventory_batch(
            _FakeInventoryConn(batch_row=None),
            hh_id,
            actor_id,
            ConsumptionDeductionCreate(
                inventory_batch_id=uuid4(),
                event_type="cooked",
                qty_deducted=Decimal("100.000"),
                canonical_unit="g",
            ),
            reference_date=REF_DATE,
        )

    with pytest.raises(InsufficientInventoryError, match="Unit mismatch"):
        deduct_inventory_batch(
            _FakeInventoryConn(batch_row=batch),
            hh_id,
            actor_id,
            ConsumptionDeductionCreate(
                inventory_batch_id=batch["id"],
                event_type="cooked",
                qty_deducted=Decimal("100.000"),
                canonical_unit="ml",
            ),
            reference_date=REF_DATE,
        )

    with pytest.raises(InsufficientInventoryError, match="exceeds available"):
        deduct_inventory_batch(
            _FakeInventoryConn(batch_row=batch),
            hh_id,
            actor_id,
            ConsumptionDeductionCreate(
                inventory_batch_id=batch["id"],
                event_type="cooked",
                qty_deducted=Decimal("9999.000"),
                canonical_unit="g",
            ),
            reference_date=REF_DATE,
        )
