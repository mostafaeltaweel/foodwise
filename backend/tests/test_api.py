"""Offline HTTP tests for FoodWise AI FastAPI routes, auth guards, and error handlers."""

from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg_pool import PoolTimeout
import pytest

from app import main
from app.auth import AuthenticatedUser, get_current_user
from app.config import Settings, get_settings
from app.schemas import (
    ConsumptionLogOut,
    DietaryConstraintOut,
    HouseholdMemberOut,
    HouseholdOut,
    InventoryBatchOut,
    ProductOut,
    ProductPriceOut,
)
from app.services.inventory import (
    InsufficientInventoryError,
    InventoryNotFoundError,
    UnsafeBatchDeductionError,
)
from app.services.units import UnverifiedUnitConversionError
from app.services.store_inventory import (
    StoreInventoryReservation,
    StoreInventoryReservationError,
)

NOW = datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc)


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        database_url="postgresql://postgres:test@localhost:5432/foodwise",
        supabase_url="https://example.supabase.co",
        supabase_anon_key="anon-test-key",
    )


class _FakeResult:
    def __init__(self, row: dict[str, Any] | None = None) -> None:
        self._row = row

    def fetchone(self) -> dict[str, Any] | None:
        return self._row


class _FakeConn:
    def __init__(self, *, ping_ok: bool = True) -> None:
        self.ping_ok = ping_ok
        self.rls_roles: list[str] = []

    @contextmanager
    def transaction(self):
        yield self

    def execute(self, query: Any, params: Any = None) -> _FakeResult:
        text = query.as_string(None) if hasattr(query, "as_string") else str(query)
        if text.startswith("SET LOCAL ROLE "):
            self.rls_roles.append(text)
            return _FakeResult()
        if "SELECT 1 AS ok" in text:
            if not self.ping_ok:
                raise RuntimeError("db down")
            return _FakeResult({"ok": 1})
        return _FakeResult()


class _FakePool:
    def __init__(self, *, ping_ok: bool = True) -> None:
        self.conn = _FakeConn(ping_ok=ping_ok)
        self.in_connection = False
        self.connection_checkouts = 0

    @contextmanager
    def connection(self):
        self.in_connection = True
        self.connection_checkouts += 1
        try:
            yield self.conn
        finally:
            self.in_connection = False


def _make_app(pool: _FakePool | None = None, *, user: AuthenticatedUser | None = None):
    app = main.create_app(manage_pool=False)
    app.dependency_overrides[get_settings] = _settings
    app.dependency_overrides[main.get_db_pool] = lambda: pool or _FakePool()
    if user is not None:
        app.dependency_overrides[get_current_user] = lambda: user
    return app


def test_health_returns_200_when_ok_and_503_when_degraded() -> None:
    with TestClient(_make_app(_FakePool(ping_ok=True))) as client:
        res = client.get("/health")
        assert res.status_code == 200
        assert res.json() == {"status": "ok", "database": "ok", "timezone": "Africa/Cairo"}

    with TestClient(_make_app(_FakePool(ping_ok=False))) as client:
        res = client.get("/health")
        assert res.status_code == 503
        assert res.json() == {"status": "degraded", "database": "error", "timezone": "Africa/Cairo"}


def _sample_product(
    barcode: str,
    *,
    product_id: Any = None,
    data_source: str = "off",
    is_estimated: bool = True,
    is_verified: bool = False,
) -> ProductOut:
    return ProductOut(
        id=product_id,
        barcode=barcode,
        name_ar="لبن اختبار",
        name_en="Test Milk",
        brand="Test",
        category="dairy",
        pack_size_value=Decimal("1000.00"),
        pack_size_unit="ml",
        pack_size_canonical_g_ml=Decimal("1000.00"),
        is_perishable=True,
        image_url=None,
        data_source=data_source,
        source_url=f"https://world.openfoodfacts.org/product/{barcode}",
        is_estimated=is_estimated,
        is_verified=is_verified,
    )


def test_barcode_endpoint_rejects_malformed_and_uses_anon_rls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_off(*args: Any, **kwargs: Any) -> tuple[ProductOut | None, str | None]:
        raise AssertionError("Open Food Facts must not be called for malformed barcode")

    monkeypatch.setattr(main, "fetch_open_food_facts", fail_off)
    pool = _FakePool()
    with TestClient(_make_app(pool)) as client:
        bad = client.get("/api/v1/products/barcode/invalid")
        assert bad.status_code == 400
        assert pool.connection_checkouts == 0

    observed_in_connection: list[bool] = []
    pool2 = _FakePool()
    monkeypatch.setattr(main, "lookup_barcode_in_db", lambda conn, barcode: None)

    def fake_off_miss(barcode: str, **kwargs: Any) -> tuple[ProductOut | None, str | None]:
        observed_in_connection.append(pool2.in_connection)
        return None, None

    monkeypatch.setattr(main, "fetch_open_food_facts", fake_off_miss)
    with TestClient(_make_app(pool2)) as client:
        ok = client.get("/api/v1/products/barcode/6221000000012")
        assert ok.status_code == 200
        assert ok.json()["source"] == "not_found"
        assert pool2.connection_checkouts == 1
        assert pool2.conn.rls_roles == ['SET LOCAL ROLE "anon"']
        assert observed_in_connection == [False]


def test_barcode_endpoint_releases_db_before_off_and_skips_off_on_catalog_hit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool_miss = _FakePool()
    monkeypatch.setattr(main, "lookup_barcode_in_db", lambda conn, barcode: None)

    def fake_off_hit(barcode: str, **kwargs: Any) -> tuple[ProductOut | None, str | None]:
        assert pool_miss.in_connection is False
        return _sample_product(barcode), "تقديري"

    monkeypatch.setattr(main, "fetch_open_food_facts", fake_off_hit)
    with TestClient(_make_app(pool_miss)) as client:
        res = client.get("/api/v1/products/barcode/6221000000012")
        assert res.status_code == 200
        body = res.json()
        assert body["source"] == "open_food_facts"
        assert body["is_estimated"] is True
        assert body["is_verified"] is False
        assert body["latest_price"] is None
        assert body["notice"] == "تقديري"
        assert pool_miss.connection_checkouts == 1
        assert pool_miss.conn.rls_roles == ['SET LOCAL ROLE "anon"']

    def fail_off(*args: Any, **kwargs: Any) -> tuple[ProductOut | None, str | None]:
        raise AssertionError("Open Food Facts must not be called on catalog hit")

    pool_hit = _FakePool()
    monkeypatch.setattr(
        main,
        "lookup_barcode_in_db",
        lambda conn, barcode: (
            _sample_product(
                barcode,
                product_id=uuid4(),
                data_source="manual",
                is_estimated=False,
                is_verified=True,
            ),
            None,
        ),
    )
    monkeypatch.setattr(main, "fetch_open_food_facts", fail_off)
    with TestClient(_make_app(pool_hit)) as client:
        res_hit = client.get("/api/v1/products/barcode/6221000000012")
        assert res_hit.status_code == 200
        hit_body = res_hit.json()
        assert hit_body["source"] == "catalog"
        assert hit_body["is_verified"] is True
        assert pool_hit.connection_checkouts == 1
        assert pool_hit.conn.rls_roles == ['SET LOCAL ROLE "anon"']


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/api/v1/households", None),
        ("POST", "/api/v1/households", {"name": "Home", "household_size": 2}),
        ("GET", f"/api/v1/households/{uuid4()}/inventory", None),
        (
            "POST",
            "/api/v1/prices",
            {"product_id": str(uuid4()), "price": "25.00", "package_quantity": "500.00", "unit": "g"},
        ),
    ],
)
def test_authenticated_routes_require_bearer_token(
    method: str,
    path: str,
    body: dict[str, Any] | None,
) -> None:
    with TestClient(_make_app()) as client:
        res = client.request(method, path, json=body)
        assert res.status_code == 401


def test_households_members_and_dietary_constraints_routes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uid, hh_id = uuid4(), uuid4()
    user = AuthenticatedUser(id=uid, email="m@example.com")
    hh = HouseholdOut(
        id=hh_id,
        name="بيت مصطفى",
        household_size=4,
        default_budget_egp=Decimal("2500.00"),
        created_by=uid,
        created_at=NOW,
        updated_at=NOW,
    )
    member = HouseholdMemberOut(
        household_id=hh_id,
        user_id=uid,
        role="household_owner",
        status="active",
        joined_at=NOW,
    )
    constraint = DietaryConstraintOut(
        id=uuid4(),
        household_id=hh_id,
        member_user_id=None,
        constraint_type="allergen",
        allergen_code="milk",
        diet_code=None,
        severity="strict",
        created_by=uid,
        created_at=NOW,
        updated_at=NOW,
    )

    monkeypatch.setattr(main, "create_household", lambda conn, actor, payload: hh)
    monkeypatch.setattr(main, "list_households", lambda conn: [hh])
    monkeypatch.setattr(main, "list_household_members", lambda conn, hid: [member])
    monkeypatch.setattr(main, "list_dietary_constraints", lambda conn, hid: [constraint])
    monkeypatch.setattr(main, "add_dietary_constraint", lambda conn, hid, actor, payload: constraint)

    pool = _FakePool()
    with TestClient(_make_app(pool, user=user)) as client:
        r_create = client.post("/api/v1/households", json={"name": "بيت مصطفى", "household_size": 4})
        assert r_create.status_code == 201
        assert r_create.json()["id"] == str(hh_id)

        r_list = client.get("/api/v1/households")
        assert r_list.status_code == 200
        assert len(r_list.json()) == 1

        r_members = client.get(f"/api/v1/households/{hh_id}/members")
        assert r_members.status_code == 200
        assert r_members.json()[0]["role"] == "household_owner"

        r_c_list = client.get(f"/api/v1/households/{hh_id}/dietary-constraints")
        assert r_c_list.status_code == 200
        assert r_c_list.json()[0]["allergen_code"] == "milk"

        r_c_add = client.post(
            f"/api/v1/households/{hh_id}/dietary-constraints",
            json={"constraint_type": "allergen", "allergen_code": "milk"},
        )
        assert r_c_add.status_code == 201
        assert all(r == 'SET LOCAL ROLE "authenticated"' for r in pool.conn.rls_roles)


def test_inventory_and_price_routes_happy_path(monkeypatch: pytest.MonkeyPatch) -> None:
    uid, hh_id, ing_id, bid, pid = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
    user = AuthenticatedUser(id=uid, email="m@example.com")

    batch = InventoryBatchOut(
        id=bid,
        household_id=hh_id,
        ingredient_id=ing_id,
        product_id=None,
        quantity=Decimal("1.500"),
        unit="kg",
        canonical_qty=Decimal("1500.000"),
        canonical_unit="g",
        purchased_at=None,
        expires_at=date(2026, 12, 30),
        storage_location="fridge",
        opened_at=None,
        is_opened=False,
        identity_confidence="manual",
        verification_status="user_confirmed",
        source="manual",
        derived_expiry_status="valid",
        days_until_expiry=9,
        created_at=NOW,
        updated_at=NOW,
    )
    log = ConsumptionLogOut(
        id=uuid4(),
        household_id=hh_id,
        inventory_batch_id=bid,
        ingredient_id=ing_id,
        recipe_id=None,
        event_type="cooked",
        qty_deducted=Decimal("500.000"),
        canonical_unit="g",
        is_confirmed=True,
        estimated_value_egp=None,
        logged_by=uid,
        logged_at=NOW,
    )
    price = ProductPriceOut(
        id=uuid4(),
        product_id=pid,
        store_id=None,
        price=Decimal("45.00"),
        currency="EGP",
        package_quantity=Decimal("500.00"),
        unit="g",
        price_per_100_base=Decimal("9.0000"),
        observed_at=NOW,
        source="user_reported",
        submitted_by=uid,
        is_verified=False,
        created_at=NOW,
    )

    monkeypatch.setattr(main, "list_household_inventory", lambda conn, hid: [batch])
    monkeypatch.setattr(main, "add_inventory_batch", lambda conn, hid, payload: batch)
    monkeypatch.setattr(main, "deduct_inventory_batch", lambda conn, hid, actor, payload: (batch, log))
    monkeypatch.setattr(main, "submit_user_price_observation", lambda conn, actor, payload: price)

    with TestClient(_make_app(user=user)) as client:
        assert client.get(f"/api/v1/households/{hh_id}/inventory").status_code == 200

        r_add = client.post(
            f"/api/v1/households/{hh_id}/inventory",
            json={"ingredient_id": str(ing_id), "quantity": "1.500", "unit": "kg", "storage_location": "fridge"},
        )
        assert r_add.status_code == 201
        assert r_add.json()["canonical_qty"] == "1500.000"

        r_deduct = client.post(
            f"/api/v1/households/{hh_id}/inventory/deduct",
            json={
                "inventory_batch_id": str(bid),
                "event_type": "cooked",
                "qty_deducted": "500.000",
                "canonical_unit": "g",
                "is_confirmed": True,
            },
        )
        assert r_deduct.status_code == 200
        assert r_deduct.json()["consumption_log"]["is_confirmed"] is True

        r_price = client.post(
            "/api/v1/prices",
            json={"product_id": str(pid), "price": "45.00", "package_quantity": "500.00", "unit": "g"},
        )
        assert r_price.status_code == 201
        assert r_price.json()["source"] == "user_reported"
        assert r_price.json()["is_verified"] is False


@pytest.mark.parametrize(
    ("exc", "expected_status"),
    [
        (InventoryNotFoundError("not found"), 404),
        (UnverifiedUnitConversionError("unverified cup"), 422),
        (UnsafeBatchDeductionError("expired batch"), 409),
        (InsufficientInventoryError("not enough"), 409),
        (psycopg.errors.InsufficientPrivilege("raw postgres policy name"), 403),
        (psycopg.errors.UniqueViolation("duplicate key"), 409),
        (psycopg.errors.ForeignKeyViolation("fk missing"), 404),
        (psycopg.errors.CheckViolation("check failed"), 422),
        (psycopg.OperationalError("connection refused"), 503),
        (PoolTimeout("pool exhausted"), 503),
    ],
)
def test_exception_handlers_map_domain_and_postgres_errors(
    monkeypatch: pytest.MonkeyPatch,
    exc: Exception,
    expected_status: int,
) -> None:
    user = AuthenticatedUser(id=uuid4(), email="m@example.com")

    def boom(*args, **kwargs):
        raise exc

    monkeypatch.setattr(main, "list_households", boom)

    with TestClient(_make_app(user=user)) as client:
        res = client.get("/api/v1/households")
        assert res.status_code == expected_status
        if isinstance(exc, psycopg.errors.InsufficientPrivilege):
            assert "raw postgres policy name" not in res.json()["detail"]


def test_checkout_route_uses_verified_user_and_backend_write_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = AuthenticatedUser(id=uuid4(), email="checkout@example.com")
    order_id = uuid4()
    reservation = StoreInventoryReservation(
        id=uuid4(),
        order_id=order_id,
        order_item_id=uuid4(),
        store_id=uuid4(),
        store_offer_id=uuid4(),
        qty=2,
        expires_at=NOW,
    )
    conn = object()
    observed: dict[str, Any] = {}

    @contextmanager
    def fake_backend_write_transaction(*, user_id, pool):
        observed["transaction_user_id"] = user_id
        observed["pool"] = pool
        yield conn

    def fake_reserve_checkout_inventory(received_conn, *, actor_user_id, order_id):
        observed["conn"] = received_conn
        observed["actor_user_id"] = actor_user_id
        observed["order_id"] = order_id
        return (reservation,)

    monkeypatch.setattr(main.db, "backend_write_transaction", fake_backend_write_transaction)
    monkeypatch.setattr(main, "reserve_checkout_inventory", fake_reserve_checkout_inventory)
    pool = _FakePool()

    with TestClient(_make_app(pool, user=user)) as client:
        response = client.post(f"/api/v1/orders/{order_id}/checkout")

    assert response.status_code == 200
    assert response.json() == [
        {
            "id": str(reservation.id),
            "order_id": str(order_id),
            "order_item_id": str(reservation.order_item_id),
            "store_id": str(reservation.store_id),
            "store_offer_id": str(reservation.store_offer_id),
            "qty": 2,
            "expires_at": NOW.isoformat().replace("+00:00", "Z"),
        }
    ]
    assert observed == {
        "transaction_user_id": user.id,
        "pool": pool,
        "conn": conn,
        "actor_user_id": user.id,
        "order_id": order_id,
    }


def test_checkout_route_maps_reservation_conflict_to_409(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = AuthenticatedUser(id=uuid4(), email="checkout@example.com")

    @contextmanager
    def fake_backend_write_transaction(*, user_id, pool):
        yield object()

    def fail_reservation(*args, **kwargs):
        raise StoreInventoryReservationError("stock is unavailable")

    monkeypatch.setattr(main.db, "backend_write_transaction", fake_backend_write_transaction)
    monkeypatch.setattr(main, "reserve_checkout_inventory", fail_reservation)

    with TestClient(_make_app(user=user)) as client:
        response = client.post(f"/api/v1/orders/{uuid4()}/checkout")

    assert response.status_code == 409
    assert response.json() == {"detail": "stock is unavailable"}


def test_checkout_route_requires_verified_authentication() -> None:
    pool = _FakePool()

    with TestClient(_make_app(pool)) as client:
        response = client.post(f"/api/v1/orders/{uuid4()}/checkout")

    assert response.status_code == 401
    assert pool.connection_checkouts == 0
