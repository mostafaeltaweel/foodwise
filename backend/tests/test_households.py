"""Offline unit tests for household membership, safety union rules, and user price reports."""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.schemas import DietaryConstraintCreate, HouseholdCreate, ProductPriceCreate
from app.services.households import (
    add_dietary_constraint,
    create_household,
    list_dietary_constraints,
    list_household_members,
    list_households,
    resolve_effective_constraints,
    submit_user_price_observation,
)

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


class _FakeHouseholdConn:
    def __init__(self, *, household_id: UUID, owner_id: UUID, member_id: UUID) -> None:
        self.household_id = household_id
        self.owner_id = owner_id
        self.member_id = member_id
        self.queries: list[tuple[str, Any]] = []
        self.hh_row = {
            "id": household_id,
            "name": "بيت مصطفى",
            "household_size": 4,
            "default_budget_egp": Decimal("3000.00"),
            "created_by": owner_id,
            "created_at": NOW,
            "updated_at": NOW,
        }
        self.constraints: list[dict[str, Any]] = []

    def execute(self, query: str, params: Any = None) -> _FakeResult:
        self.queries.append((query, params))
        if "INSERT INTO public.households" in query:
            return _FakeResult(row=self.hh_row)
        if "FROM public.households" in query:
            return _FakeResult(rows=[self.hh_row])
        if "FROM public.household_memberships" in query:
            return _FakeResult(
                rows=[
                    {
                        "household_id": self.household_id,
                        "user_id": self.owner_id,
                        "role": "household_owner",
                        "status": "active",
                        "joined_at": NOW,
                    },
                    {
                        "household_id": self.household_id,
                        "user_id": self.member_id,
                        "role": "household_member",
                        "status": "active",
                        "joined_at": NOW,
                    },
                ]
            )
        if "INSERT INTO public.user_dietary_constraints" in query:
            row = {
                "id": uuid4(),
                "household_id": params[0],
                "member_user_id": params[1],
                "member_profile_id": params[2],
                "constraint_type": params[3],
                "allergen_code": params[4],
                "diet_code": params[5],
                "severity": params[6],
                "created_by": params[7],
                "created_at": NOW,
                "updated_at": NOW,
            }
            self.constraints.append(row)
            return _FakeResult(row=row)
        if "FROM public.user_dietary_constraints" in query:
            return _FakeResult(rows=list(self.constraints))
        if "INSERT INTO public.product_prices" in query:
            return _FakeResult(
                row={
                    "id": uuid4(),
                    "product_id": params[0],
                    "store_id": None,
                    "price": params[1],
                    "currency": params[2],
                    "package_quantity": params[3],
                    "unit": params[4],
                    "price_per_100_base": Decimal("9.0000"),
                    "observed_at": params[5] or NOW,
                    "source": "user_reported",
                    "submitted_by": params[6],
                    "is_verified": False,
                    "created_at": NOW,
                }
            )
        raise AssertionError(f"Unexpected SQL query: {query}")


def test_create_and_list_households_and_members() -> None:
    hh_id, owner_id, member_id = uuid4(), uuid4(), uuid4()
    conn = _FakeHouseholdConn(household_id=hh_id, owner_id=owner_id, member_id=member_id)

    created = create_household(
        conn,
        owner_id,
        HouseholdCreate(name="بيت مصطفى", household_size=4, default_budget_egp=Decimal("3000.00")),
    )
    assert created.id == hh_id
    assert created.created_by == owner_id

    households = list_households(conn)
    assert len(households) == 1
    assert households[0].name == "بيت مصطفى"

    members = list_household_members(conn, hh_id)
    assert [m.role for m in members] == ["household_owner", "household_member"]


def test_add_list_and_resolve_effective_constraints_safety_union() -> None:
    hh_id, owner_id, member_a, member_b = uuid4(), uuid4(), uuid4(), uuid4()
    conn = _FakeHouseholdConn(household_id=hh_id, owner_id=owner_id, member_id=member_a)

    c_hh = add_dietary_constraint(
        conn,
        hh_id,
        owner_id,
        DietaryConstraintCreate(constraint_type="diet", diet_code="halal"),
    )
    c_a = add_dietary_constraint(
        conn,
        hh_id,
        owner_id,
        DietaryConstraintCreate(
            member_user_id=member_a,
            constraint_type="allergen",
            allergen_code="milk",
        ),
    )
    c_b = add_dietary_constraint(
        conn,
        hh_id,
        owner_id,
        DietaryConstraintCreate(
            member_user_id=member_b,
            constraint_type="allergen",
            allergen_code="peanuts",
        ),
    )

    all_rules = list_dietary_constraints(conn, hh_id)
    assert len(all_rules) == 3

    whole = resolve_effective_constraints(all_rules, target_scope="whole_household")
    assert {r.id for r in whole} == {c_hh.id, c_a.id, c_b.id}

    only_a = resolve_effective_constraints(
        all_rules,
        target_scope="selected_members",
        target_member_ids=[member_a],
    )
    assert {r.id for r in only_a} == {c_hh.id, c_a.id}


@pytest.mark.parametrize(
    ("scope", "member_ids"),
    [
        ("selected_members", []),
        ("selected_members", None),
        ("invalid_scope", [uuid4()]),
    ],
)
def test_resolve_effective_constraints_fails_closed_on_invalid_scope(
    scope: str,
    member_ids: list[UUID] | None,
) -> None:
    with pytest.raises(ValueError):
        resolve_effective_constraints(
            [],
            target_scope=scope,  # type: ignore[arg-type]
            target_member_ids=member_ids,
        )


def test_submit_user_price_observation_hardcodes_user_reported_unverified() -> None:
    hh_id, owner_id, member_id, product_id = uuid4(), uuid4(), uuid4(), uuid4()
    conn = _FakeHouseholdConn(household_id=hh_id, owner_id=owner_id, member_id=member_id)

    price = submit_user_price_observation(
        conn,
        owner_id,
        ProductPriceCreate(
            product_id=product_id,
            price=Decimal("45.00"),
            package_quantity=Decimal("500.00"),
            unit="g",
        ),
    )

    assert price.source == "user_reported"
    assert price.is_verified is False
    assert price.submitted_by == owner_id
    assert price.price == Decimal("45.00")
    insert_sql = conn.queries[-1][0]
    assert "'user_reported'" in insert_sql
    assert "false" in insert_sql
