"""Unit & route smoke tests for MVP 1D Dispatch, Driver PWA, GPS, OTP PoD & COD custody."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from app import main
from app.auth import AuthenticatedUser
from app.routers import logistics as logistics_router
from app.schemas import (
    CodCustodyOut,
    CustomerOtpRefreshOut,
    CustomerTrackingOut,
    DispatchBoardOut,
    DriverAssignmentOut,
    DriverPingOut,
)
from app.services.logistics import (
    build_google_maps_url,
    compute_cod_settlement,
    compute_order_sla,
    generate_4digit_otp,
    hash_delivery_otp,
    verify_delivery_otp,
)


def test_otp_generation_hashing_and_constant_time_verify() -> None:
    order_id = uuid4()
    other_order_id = uuid4()
    code = generate_4digit_otp()
    assert len(code) == 4 and code.isdigit()

    hashed = hash_delivery_otp(order_id, code)
    assert hashed.startswith("v1$")
    assert code not in hashed  # Never plaintext

    assert verify_delivery_otp(order_id, code, hashed) is True
    assert verify_delivery_otp(order_id, "0000" if code != "0000" else "9999", hashed) is False
    # Bound to single order_id!
    assert verify_delivery_otp(other_order_id, code, hashed) is False
    assert verify_delivery_otp(order_id, "abcd", hashed) is False


def test_compute_order_sla_breach_and_warning() -> None:
    now = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)
    # Breached pick SLA (20m > 10m)
    sla_breach = compute_order_sla(
        created_at=now - timedelta(minutes=25),
        confirmed_at=now - timedelta(minutes=20),
        packed_at=None,
        dispatched_at=None,
        delivered_at=None,
        status="picking",
        sla_pick_minutes=10,
        sla_delivery_minutes=30,
        now=now,
    )
    assert sla_breach.pick_breached is True
    assert sla_breach.sla_state == "breached"

    # Delivery warning (25m / 30m = 83%)
    sla_warn = compute_order_sla(
        created_at=now - timedelta(minutes=35),
        confirmed_at=now - timedelta(minutes=34),
        packed_at=now - timedelta(minutes=28),
        dispatched_at=now - timedelta(minutes=25),
        delivered_at=None,
        status="out_for_delivery",
        sla_pick_minutes=10,
        sla_delivery_minutes=30,
        now=now,
    )
    assert sla_warn.pick_breached is False
    assert sla_warn.delivery_breached is False
    assert sla_warn.sla_state == "warning"


def test_compute_cod_settlement_decimal_shortage() -> None:
    assert compute_cod_settlement(Decimal("97.00"), Decimal("97.00"), Decimal("97.00")) == (
        Decimal("0.00"),
        "settled",
    )
    assert compute_cod_settlement(Decimal("100.00"), Decimal("100.00"), Decimal("75.50")) == (
        Decimal("24.50"),
        "shortage_open",
    )
    assert compute_cod_settlement(Decimal("50.00"), Decimal("50.00"), Decimal("0.00")) == (
        Decimal("50.00"),
        "collected_by_driver",
    )
    assert compute_cod_settlement(Decimal("50.00"), Decimal("0.00"), Decimal("0.00")) == (
        Decimal("0.00"),
        "pending_collection",
    )


def test_build_google_maps_url() -> None:
    url_coords = build_google_maps_url(Decimal("30.0444"), Decimal("31.2357"))
    assert "destination=30.0444,31.2357" in url_coords
    url_addr = build_google_maps_url(None, None, "المعادي", "شارع 9")
    assert "maps/search" in url_addr


def test_mvp1d_all_14_routes_smoke(monkeypatch: pytest.MonkeyPatch) -> None:
    store_id = uuid4()
    order_id = uuid4()
    household_id = uuid4()
    driver_id = uuid4()
    assignment_id = uuid4()
    custody_id = uuid4()
    now = datetime.now(timezone.utc)
    user = AuthenticatedUser(id=driver_id, email="admin@test.local")

    @contextmanager
    def _fake_tx(*_a: Any, **_k: Any):
        yield MagicMock()

    app = main.create_app(
        manage_pool=False,
        cors_origins=["https://foodwise.mostafa-eltaweel000.workers.dev"],
    )
    app.dependency_overrides[logistics_router.get_db_pool] = lambda: object()
    app.dependency_overrides[main.get_current_user] = lambda: user

    monkeypatch.setattr(logistics_router.db, "ops_write_transaction", _fake_tx)
    monkeypatch.setattr(logistics_router.db, "rls_transaction", _fake_tx)
    monkeypatch.setattr(logistics_router.db, "backend_write_transaction", _fake_tx)
    monkeypatch.setattr(
        logistics_router,
        "_require_dispatch_role",
        lambda _c, _s, _u: ("store_admin", type("P", (), {"can_settle_cash": True})()),
    )
    monkeypatch.setattr(
        logistics_router,
        "_get_actor_permissions",
        lambda _c, _s, _u: ("store_admin", type("P", (), {"can_settle_cash": True})()),
    )
    monkeypatch.setattr(
        logistics_router,
        "get_dispatch_board",
        lambda _c, **_k: DispatchBoardOut(
            store_id=store_id,
            store_name_ar="ماركت فود وايز",
            store_lat=Decimal("30.0444"),
            store_lng=Decimal("31.2357"),
            sla_pick_minutes=10,
            sla_delivery_minutes=30,
        ),
    )
    monkeypatch.setattr(logistics_router, "list_store_drivers", lambda _c, **_k: [])
    monkeypatch.setattr(
        logistics_router,
        "assign_driver_to_order",
        lambda _c, **_k: {"assignment_id": str(assignment_id), "status": "en_route"},
    )
    sample_cod = CodCustodyOut(
        id=custody_id,
        store_id=store_id,
        order_id=order_id,
        order_number="FW-1",
        driver_id=driver_id,
        driver_name="mostafa",
        expected_cod_egp=Decimal("97.00"),
        collected_cod_egp=Decimal("97.00"),
        settled_egp=Decimal("97.00"),
        shortage_egp=Decimal("0.00"),
        status="settled",
        created_at=now,
    )
    monkeypatch.setattr(logistics_router, "list_cod_custody", lambda _c, **_k: [sample_cod])
    monkeypatch.setattr(logistics_router, "settle_cod_custody", lambda _c, **_k: sample_cod)
    monkeypatch.setattr(logistics_router, "purge_expired_location_pings", lambda _c, **_k: {"deleted": 0})
    monkeypatch.setattr(
        logistics_router,
        "list_driver_assignments",
        lambda _c, **_k: [
            DriverAssignmentOut(
                id=assignment_id,
                store_id=store_id,
                order_id=order_id,
                order_number="FW-1",
                order_status="out_for_delivery",
                payment_method="cod",
                payable_total_egp=Decimal("97.00"),
                status="en_route",
                assigned_at=now,
                google_maps_url="https://www.google.com/maps",
            )
        ],
    )
    monkeypatch.setattr(
        logistics_router,
        "driver_start_route",
        lambda _c, **_k: {"assignment_id": str(assignment_id), "status": "en_route"},
    )
    monkeypatch.setattr(
        logistics_router,
        "driver_record_ping",
        lambda _c, **_k: DriverPingOut(
            id=uuid4(),
            order_id=order_id,
            assignment_id=assignment_id,
            lat=Decimal("30.0444"),
            lng=Decimal("31.2357"),
            recorded_at=now,
            expires_at=now + timedelta(hours=24),
        ),
    )
    monkeypatch.setattr(
        logistics_router,
        "driver_mark_arrived",
        lambda _c, **_k: {"assignment_id": str(assignment_id), "status": "arrived_at_door"},
    )
    monkeypatch.setattr(
        logistics_router,
        "driver_complete_delivery",
        lambda _c, **_k: {"assignment_id": str(assignment_id), "status": "delivered"},
    )
    monkeypatch.setattr(
        logistics_router,
        "driver_fail_delivery",
        lambda _c, **_k: {"assignment_id": str(assignment_id), "status": "delivery_failed"},
    )
    monkeypatch.setattr(
        logistics_router,
        "get_customer_order_tracking",
        lambda _c, **_k: CustomerTrackingOut(
            order_id=order_id,
            order_number="FW-1",
            order_status="out_for_delivery",
            live_tracking_active=True,
        ),
    )
    monkeypatch.setattr(
        logistics_router,
        "refresh_customer_delivery_otp",
        lambda _c, **_k: CustomerOtpRefreshOut(
            order_id=order_id,
            otp_code="1234",
            expires_at=now + timedelta(minutes=5),
            attempts_remaining=3,
        ),
    )

    client = TestClient(app)
    assert client.get(f"/api/v1/stores/{store_id}/dispatch/board").status_code == 200
    assert client.get(f"/api/v1/stores/{store_id}/dispatch/drivers").status_code == 200
    assert client.post(
        f"/api/v1/stores/{store_id}/dispatch/orders/{order_id}/assign",
        json={"driver_id": str(driver_id), "dispatch_now": True},
    ).status_code == 200
    assert client.get(f"/api/v1/stores/{store_id}/dispatch/cod-custody").status_code == 200
    assert client.post(
        f"/api/v1/stores/{store_id}/dispatch/cod-custody/{custody_id}/settle",
        json={"settled_egp": "97.00"},
    ).status_code == 200
    assert client.post(f"/api/v1/stores/{store_id}/dispatch/pings/purge").status_code == 200
    assert client.get("/api/v1/driver/assignments").status_code == 200
    assert client.post(f"/api/v1/driver/assignments/{assignment_id}/start").status_code == 200
    assert client.post(
        f"/api/v1/driver/assignments/{assignment_id}/ping",
        json={"lat": "30.0444", "lng": "31.2357"},
    ).status_code == 200
    assert client.post(f"/api/v1/driver/assignments/{assignment_id}/arrived").status_code == 200
    assert client.post(
        f"/api/v1/driver/assignments/{assignment_id}/complete",
        json={"pod_method": "otp", "otp_code": "1234"},
    ).status_code == 200
    assert client.post(
        f"/api/v1/driver/assignments/{assignment_id}/fail",
        json={"reason": "customer_unreachable"},
    ).status_code == 200
    assert client.get(f"/api/v1/households/{household_id}/orders/{order_id}/tracking").status_code == 200
    assert client.post(f"/api/v1/households/{household_id}/orders/{order_id}/otp/refresh").status_code == 200
