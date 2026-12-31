"""Unit tests for 0003j catalog CRUD, feature flags, delivery threshold & observability."""

from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest

from app.schemas import StoreFeatureFlags
from app.services.admin_bi import _safe_image_url, merge_feature_flags
from app.services.commerce import _effective_delivery_fee
from app.services.observability import sanitize_log_text
from app.services.store_inventory import (
    InsufficientSellableInventoryError,
    reserve_checkout_inventory,
)
from app.services.store_ops import StoreOpsError


def test_merge_feature_flags_defaults_and_updates() -> None:
    merged = merge_feature_flags(
        {"enable_fefo_batches": True},
        {"enable_fefo_batches": False, "require_barcode_scan": False},
    )
    assert merged["enable_fefo_batches"] is False
    assert merged["require_barcode_scan"] is False
    assert merged["enable_cod"] is True
    assert set(merged.keys()) == set(StoreFeatureFlags.model_fields.keys())


def test_merge_feature_flags_rejects_unknown_or_non_bool() -> None:
    with pytest.raises(StoreOpsError, match="Unknown feature flag"):
        merge_feature_flags({}, {"hacked_flag": True})
    with pytest.raises(StoreOpsError, match="must be boolean"):
        merge_feature_flags({}, {"enable_cod": "yes"})  # type: ignore[dict-item]


def test_safe_image_url_rejects_javascript_scheme() -> None:
    assert _safe_image_url("") is None
    assert _safe_image_url("  https://cdn.example.com/a.webp ") == "https://cdn.example.com/a.webp"
    with pytest.raises(StoreOpsError):
        _safe_image_url("javascript:alert(1)")


def test_effective_delivery_fee_threshold() -> None:
    assert _effective_delivery_fee(Decimal("120.00"), Decimal("25.00"), None) == Decimal("25.00")
    assert _effective_delivery_fee(Decimal("200.00"), Decimal("25.00"), Decimal("300.00")) == Decimal("25.00")
    assert _effective_delivery_fee(Decimal("300.00"), Decimal("25.00"), Decimal("300.00")) == Decimal("0.00")
    assert _effective_delivery_fee(Decimal("450.50"), Decimal("25.00"), Decimal("300.00")) == Decimal("0.00")


def test_sanitize_log_text_redacts_secrets_and_jwts() -> None:
    raw = (
        "Failed auth Authorization: Bearer super-secret-token-123 "
        "token=eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcd1234 "
        "password=myPass!123 apikey=sk-live-999"
    )
    cleaned = sanitize_log_text(raw, 500)
    assert "super-secret-token-123" not in cleaned
    assert "eyJhbGciOiJIUzI1NiJ9" not in cleaned
    assert "myPass!123" not in cleaned
    assert "sk-live-999" not in cleaned
    assert "[REDACTED]" in cleaned


def test_simple_stock_mode_reserves_without_batches() -> None:
    actor_id = uuid4()
    store_id = uuid4()
    order_id = uuid4()
    item_id = uuid4()
    offer_id = uuid4()

    class _Res:
        def __init__(self, row: dict[str, Any] | None = None, rows: list[dict[str, Any]] | None = None) -> None:
            self._row = row
            self._rows = rows or []

        def fetchone(self) -> dict[str, Any] | None:
            return self._row

        def fetchall(self) -> list[dict[str, Any]]:
            return self._rows

    class _SimpleConn:
        def __init__(self, on_hand: int) -> None:
            self.on_hand = on_hand
            self.reserved = 0
            self.batch_queried = False

        def execute(self, sql: str, params: tuple[Any, ...] = ()) -> _Res:
            if "current_user AS database_role" in sql:
                return _Res({"database_role": "foodwise_backend", "actor_id": actor_id})
            if "FROM public.orders" in sql:
                return _Res({"id": order_id, "store_id": store_id, "customer_id": actor_id, "payment_method": "cod", "status": "pending"})
            if "FROM public.order_items" in sql:
                return _Res(rows=[{"id": item_id, "store_offer_id": offer_id, "qty": 2}])
            if "SELECT now() AS now" in sql:
                from datetime import datetime, timezone
                return _Res({"now": datetime(2027, 1, 1, tzinfo=timezone.utc)})
            if "FROM public.inventory_reservations" in sql:
                return _Res(rows=[])
            if "FROM public.store_offers so" in sql:
                return _Res({"id": offer_id, "store_id": store_id, "on_hand_qty": self.on_hand, "reserved_qty": self.reserved, "is_active": True, "store_is_active": True})
            if "FROM public.store_inventory_batches" in sql:
                self.batch_queried = True
                return _Res(rows=[])
            if "UPDATE public.store_offers" in sql:
                self.reserved += int(params[0])
                return _Res({"id": offer_id})
            if "INSERT INTO public.inventory_reservations" in sql:
                return _Res({"id": uuid4(), "order_id": order_id, "order_item_id": item_id, "store_id": store_id, "store_offer_id": offer_id, "qty": 2, "expires_at": None})
            raise AssertionError(f"Unexpected SQL: {sql}")

    conn_ok = _SimpleConn(on_hand=3)
    resv = reserve_checkout_inventory(conn_ok, actor_user_id=actor_id, order_id=order_id, enable_fefo_batches=False)
    assert len(resv) == 1
    assert conn_ok.batch_queried is False
    assert conn_ok.reserved == 2

    conn_short = _SimpleConn(on_hand=1)
    with pytest.raises(InsufficientSellableInventoryError):
        reserve_checkout_inventory(conn_short, actor_user_id=actor_id, order_id=order_id, enable_fefo_batches=False)


def test_new_routes_smoke_without_type_or_import_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    from contextlib import contextmanager
    from datetime import datetime, timezone
    from unittest.mock import MagicMock
    from fastapi.testclient import TestClient

    from app import main
    from app.auth import AuthenticatedUser

    fake_conn = MagicMock()

    @contextmanager
    def _fake_tx(*_args: Any, **_kwargs: Any):
        yield fake_conn

    store_id = uuid4()
    admin_user = AuthenticatedUser(id=uuid4(), email="admin@test.local")

    app = main.create_app(manage_pool=False, cors_origins=["https://foodwise.mostafa-eltaweel000.workers.dev"])
    app.dependency_overrides[main.get_db_pool] = lambda: object()
    app.dependency_overrides[main.get_current_user] = lambda: admin_user

    monkeypatch.setattr(main.db, "db_transaction", _fake_tx)
    monkeypatch.setattr(main.db, "ops_write_transaction", _fake_tx)
    monkeypatch.setattr(main, "list_public_store_banners", lambda _c, **_k: [])
    monkeypatch.setattr(main, "record_app_error", lambda **_k: None)
    monkeypatch.setattr(
        main,
        "submit_customer_feedback",
        lambda _c, **_k: {
            "id": uuid4(),
            "store_id": store_id,
            "user_id": None,
            "user_name": None,
            "household_id": None,
            "category": "general",
            "rating": 5,
            "message": "smoke ok",
            "page_path": "/",
            "contact_info": None,
            "status": "new",
            "admin_note": None,
            "handled_by": None,
            "created_at": datetime.now(timezone.utc),
            "updated_at": datetime.now(timezone.utc),
        },
    )
    monkeypatch.setattr(
        "app.services.admin_bi._get_actor_permissions",
        lambda _c, _s, _u: ("store_admin", main.StaffPermissionsOut(can_manage_staff=True, can_view_costs=True, can_edit_prices=True) if hasattr(main, "StaffPermissionsOut") else type("P", (), {"can_manage_staff": True})()),
    )
    monkeypatch.setattr(main, "list_transactions_log", lambda _c, **_k: [])
    monkeypatch.setattr(main, "list_app_error_logs", lambda _c, **_k: [])
    monkeypatch.setattr(main, "list_customer_feedback", lambda _c, **_k: [])

    client = TestClient(app)
    assert client.get(f"/api/v1/stores/{store_id}/banners").status_code == 200
    assert client.post("/api/v1/telemetry/client-error", json={"endpoint_or_path": "/", "message": "test"}).status_code == 202
    assert client.post("/api/v1/feedback", json={"category": "general", "rating": 5, "message": "smoke ok"}).status_code == 201
    assert client.get(f"/api/v1/stores/{store_id}/admin/transactions").status_code == 200
    assert client.get(f"/api/v1/stores/{store_id}/admin/error-logs").status_code == 200
    assert client.get(f"/api/v1/stores/{store_id}/admin/feedback").status_code == 200

