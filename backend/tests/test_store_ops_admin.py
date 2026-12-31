"""Offline unit & route tests for Store Ops (/picker), Staff RBAC & Admin BI (/admin)."""

from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import MagicMock
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from app.config import Settings, get_settings
from app.main import create_app, get_db_pool
from app.schemas import RefundAdjustmentCreate, WhatIfSimulationRequest
from app.services.admin_bi import (
    compute_commercial_pnl_totals,
    compute_rolling_forecast,
    compute_what_if_projection,
    record_refund_adjustment,
    validate_no_escalation,
)
from app.services.store_ops import (
    StoreOpsError,
    StoreOpsForbiddenError,
    compute_substitution_price_diff,
    find_safe_substitutes,
    list_store_picker_queue,
    plan_split_batch_fefo,
    resolve_effective_permissions,
)


def _fake_settings() -> Settings:
    return Settings(
        _env_file=None,
        database_url="postgresql://postgres:test-pass@localhost:5432/foodwise",
        supabase_url="https://example.supabase.co",
        supabase_anon_key="test-anon-key",
    )


def _make_client(fake_pool: MagicMock | None = None, *, is_production: bool = False) -> TestClient:
    app = create_app(manage_pool=False, is_production=is_production)
    app.dependency_overrides[get_settings] = _fake_settings
    app.dependency_overrides[get_db_pool] = lambda: fake_pool or MagicMock()
    return TestClient(app)


# ---------------------------------------------------------------------------
# Split-Batch FEFO Allocation & Substitution Math
# ---------------------------------------------------------------------------
def test_plan_split_batch_fefo_splits_earliest_verified_and_weights_cost() -> None:
    today = date(2026, 12, 29)
    batch_expired = {
        "id": uuid4(),
        "on_hand_qty": 10,
        "expires_at": today - timedelta(days=1),
        "verification_status": "verified",
        "unit_cost_egp": Decimal("10.00"),
        "received_at": "2026-11-01",
    }
    batch_unverified = {
        "id": uuid4(),
        "on_hand_qty": 10,
        "expires_at": today + timedelta(days=2),
        "verification_status": "unverified",
        "unit_cost_egp": Decimal("15.00"),
        "received_at": "2026-11-02",
    }
    batch_a = {
        "id": uuid4(),
        "on_hand_qty": 2,
        "expires_at": today + timedelta(days=5),
        "verification_status": "verified",
        "unit_cost_egp": Decimal("40.00"),
        "received_at": "2026-12-01",
    }
    batch_b = {
        "id": uuid4(),
        "on_hand_qty": 4,
        "expires_at": today + timedelta(days=15),
        "verification_status": "verified",
        "unit_cost_egp": Decimal("55.00"),
        "received_at": "2026-12-10",
    }

    allocations, weighted_cost = plan_split_batch_fefo(
        [batch_b, batch_expired, batch_unverified, batch_a],
        required_qty=3,
        reference_date=today,
    )

    assert allocations == [
        (batch_a["id"], 2, Decimal("40.00")),
        (batch_b["id"], 1, Decimal("55.00")),
    ]
    # (2 * 40.00 + 1 * 55.00) / 3 = 135.00 / 3 = 45.00
    assert weighted_cost == Decimal("45.00")


def test_plan_split_batch_fefo_rejects_float_cost() -> None:
    today = date(2026, 12, 29)
    with pytest.raises(TypeError, match="Decimal"):
        plan_split_batch_fefo(
            [
                {
                    "id": uuid4(),
                    "on_hand_qty": 2,
                    "expires_at": today + timedelta(days=5),
                    "verification_status": "verified",
                    "unit_cost_egp": 25.5,  # type: ignore[dict-item]
                }
            ],
            required_qty=1,
            reference_date=today,
        )


def test_plan_split_batch_fefo_insufficient_raises_store_ops_error() -> None:
    today = date(2026, 12, 29)
    with pytest.raises(StoreOpsError):
        plan_split_batch_fefo(
            [
                {
                    "id": uuid4(),
                    "on_hand_qty": 1,
                    "expires_at": today + timedelta(days=5),
                    "verification_status": "verified",
                    "unit_cost_egp": Decimal("30.00"),
                }
            ],
            required_qty=2,
            reference_date=today,
        )


def test_compute_substitution_price_diff_decimal_only() -> None:
    assert compute_substitution_price_diff(
        original_unit_price_egp=Decimal("50.00"),
        candidate_sell_price_egp=Decimal("42.75"),
    ) == Decimal("-7.25")
    assert compute_substitution_price_diff(
        original_unit_price_egp=Decimal("50.00"),
        candidate_sell_price_egp=Decimal("65.50"),
    ) == Decimal("15.50")
    with pytest.raises(TypeError):
        compute_substitution_price_diff(
            original_unit_price_egp=50.0,  # type: ignore[arg-type]
            candidate_sell_price_egp=Decimal("65.50"),
        )


# ---------------------------------------------------------------------------
# RBAC No-Escalation & Food-Safety Return Rule
# ---------------------------------------------------------------------------
def test_validate_no_escalation_blocks_unknown_keys_and_higher_authority() -> None:
    pricing_perms = resolve_effective_permissions("catalog_pricing_manager", {})
    assert pricing_perms.can_view_costs is True
    assert pricing_perms.can_edit_prices is True
    assert pricing_perms.can_manage_staff is False

    # Cannot grant unknown key
    with pytest.raises(StoreOpsError, match="Unknown permission"):
        validate_no_escalation(
            actor_permissions=resolve_effective_permissions("store_admin", {}),
            target_role="picker_packer",
            target_override={"can_drop_db": True},
        )

    # Cannot escalate to store_admin or grant can_manage_staff
    with pytest.raises(StoreOpsForbiddenError):
        validate_no_escalation(
            actor_permissions=pricing_perms,
            target_role="store_admin",
            target_override={},
        )
    with pytest.raises(StoreOpsForbiddenError):
        validate_no_escalation(
            actor_permissions=pricing_perms,
            target_role="picker_packer",
            target_override={"can_manage_staff": True},
        )

    # Admin can grant a strict subset toggle
    cleaned = validate_no_escalation(
        actor_permissions=resolve_effective_permissions("store_admin", {}),
        target_role="picker_packer",
        target_override={"can_view_costs": True},
    )
    assert cleaned == {"can_view_costs": True}


def test_refund_return_to_stock_blocks_perishable_or_uninspected() -> None:
    fake_conn = MagicMock()
    # Actor is active store_admin
    fake_conn.execute.return_value.fetchone.side_effect = [
        {"role_template": "store_admin", "permissions_override": {}},
        {
            "id": uuid4(),
            "order_id": uuid4(),
            "store_offer_id": uuid4(),
            "qty": 2,
            "unit_cost_egp": Decimal("20.00"),
        },
    ]
    payload = RefundAdjustmentCreate(
        order_id=uuid4(),
        order_item_id=uuid4(),
        adjustment_type="return_to_stock",
        qty=1,
        sales_adjustment_egp=Decimal("30.00"),
        is_perishable=True,
        inspection_passed=True,
        reason="Returned chilled milk",
    )
    with pytest.raises(StoreOpsError, match="Perishables or uninspected"):
        record_refund_adjustment(
            fake_conn,
            store_id=uuid4(),
            actor_user_id=uuid4(),
            payload=payload,
        )


# ---------------------------------------------------------------------------
# Commercial 6-State P&L, Forecast & What-If Math
# ---------------------------------------------------------------------------
def test_commercial_pnl_prevents_double_counting_returned_perishables() -> None:
    # 1 order sold 100 EGP, discount 10 EGP, cost 60 EGP.
    # Half returned & wasted: sales refund = 50, cogs_reversal = 30, shrinkage = 30.
    # Net Sales = 100 - 10 - 50 = 40.00
    # COGS = 60 - 30 = 30.00
    # Gross Profit = 40 - 30 = 10.00
    # Contribution Profit = 10 - 30 = -20.00 (cost of wasted return counted ONCE!)
    # Operating Profit = -20 - 5 = -25.00
    totals = compute_commercial_pnl_totals(
        gross_sales_egp=Decimal("100.00"),
        discounts_egp=Decimal("10.00"),
        refunds_egp=Decimal("50.00"),
        gross_cogs_egp=Decimal("60.00"),
        cogs_reversal_egp=Decimal("30.00"),
        shrinkage_egp=Decimal("30.00"),
        prorated_overhead_egp=Decimal("5.00"),
    )
    assert totals["net_sales_egp"] == Decimal("40.00")
    assert totals["cogs_egp"] == Decimal("30.00")
    assert totals["gross_profit_egp"] == Decimal("10.00")
    assert totals["contribution_profit_egp"] == Decimal("-20.00")
    assert totals["operating_profit_egp"] == Decimal("-25.00")

    with pytest.raises(TypeError):
        compute_commercial_pnl_totals(
            gross_sales_egp=100.0,  # type: ignore[arg-type]
            discounts_egp=Decimal("0.00"),
            refunds_egp=Decimal("0.00"),
            gross_cogs_egp=Decimal("0.00"),
            cogs_reversal_egp=Decimal("0.00"),
            shrinkage_egp=Decimal("0.00"),
            prorated_overhead_egp=Decimal("0.00"),
        )


def test_rolling_forecast_and_what_if_projection() -> None:
    fc = compute_rolling_forecast(
        daily_net_sales=[Decimal("100.00"), Decimal("200.00")],
        daily_gross_profit=[Decimal("30.00"), Decimal("50.00")],
        horizon_days=7,
    )
    # Avg daily net sales = 150 -> 7d base = 1050.00
    assert fc.base_net_sales_egp == Decimal("1050.00")
    assert fc.low_net_sales_egp == Decimal("892.50")
    assert fc.high_net_sales_egp == Decimal("1207.50")
    assert fc.base_gross_profit_egp == Decimal("280.00")

    sim = compute_what_if_projection(
        base_net_sales_egp=Decimal("1000.00"),
        base_cogs_egp=Decimal("700.00"),
        base_shrinkage_egp=Decimal("100.00"),
        payload=WhatIfSimulationRequest(
            days=30,
            price_change_pct=Decimal("10"),
            cost_change_pct=Decimal("5"),
            markdown_recovery_pct=Decimal("40"),
        ),
    )
    assert sim.base_contribution_profit_egp == Decimal("200.00")
    assert sim.projected_net_sales_egp == Decimal("1100.00")
    assert sim.projected_cogs_egp == Decimal("735.00")
    assert sim.projected_shrinkage_egp == Decimal("60.00")
    assert sim.projected_contribution_profit_egp == Decimal("305.00")
    assert sim.profit_delta_egp == Decimal("105.00")


# ---------------------------------------------------------------------------
# Non-Staff Defense-in-Depth & Route Auth Guards
# ---------------------------------------------------------------------------
def test_picker_service_rejects_non_staff_caller() -> None:
    fake_conn = MagicMock()
    fake_conn.execute.return_value.fetchone.return_value = None
    with pytest.raises(StoreOpsForbiddenError):
        list_store_picker_queue(fake_conn, uuid4(), actor_user_id=uuid4())
    with pytest.raises(StoreOpsForbiddenError):
        find_safe_substitutes(
            fake_conn,
            store_id=uuid4(),
            actor_user_id=uuid4(),
            order_id=uuid4(),
            order_item_id=uuid4(),
        )


def test_store_ops_and_admin_routes_require_auth() -> None:
    client = _make_client()
    store_id = uuid4()
    order_id = uuid4()
    item_id = uuid4()
    household_id = uuid4()
    membership_id = uuid4()
    offer_id = uuid4()

    protected_calls = [
        ("GET", "/api/v1/staff/me", None),
        ("POST", f"/api/v1/stores/{store_id}/staff/bootstrap-founder", None),
        ("GET", f"/api/v1/stores/{store_id}/picker/orders", None),
        ("POST", f"/api/v1/stores/{store_id}/orders/{order_id}/confirm-prepaid", {}),
        ("POST", f"/api/v1/stores/{store_id}/orders/{order_id}/start-picking", None),
        (
            "POST",
            f"/api/v1/stores/{store_id}/orders/{order_id}/items/{item_id}/allocate",
            {"scanned_barcode": "6221234567890"},
        ),
        ("POST", f"/api/v1/stores/{store_id}/orders/{order_id}/pack", None),
        (
            "GET",
            f"/api/v1/stores/{store_id}/orders/{order_id}/items/{item_id}/safe-substitutes",
            None,
        ),
        (
            "POST",
            f"/api/v1/stores/{store_id}/orders/{order_id}/items/{item_id}/propose-substitution",
            {"substitute_offer_id": str(offer_id), "reason": "نفد المخزون"},
        ),
        (
            "POST",
            f"/api/v1/households/{household_id}/orders/{order_id}/items/{item_id}/substitution-decision",
            {"decision": "approve"},
        ),
        ("GET", f"/api/v1/stores/{store_id}/waste", None),
        (
            "POST",
            f"/api/v1/stores/{store_id}/waste",
            {"store_offer_id": str(offer_id), "qty": 1, "reason": "expired"},
        ),
        ("POST", f"/api/v1/stores/{store_id}/reconcile", None),
        ("GET", f"/api/v1/stores/{store_id}/admin/staff", None),
        (
            "POST",
            f"/api/v1/stores/{store_id}/admin/staff",
            {"email": "picker@example.com", "role_template": "picker_packer"},
        ),
        (
            "PATCH",
            f"/api/v1/stores/{store_id}/admin/staff/{membership_id}",
            {"is_active": False},
        ),
        ("GET", f"/api/v1/stores/{store_id}/admin/pnl", None),
        ("POST", f"/api/v1/stores/{store_id}/admin/what-if", {"days": 30}),
        ("GET", f"/api/v1/stores/{store_id}/admin/margins", None),
        ("PATCH", f"/api/v1/stores/{store_id}/admin/offers/{offer_id}", {"markdown_pct": "20"}),
        (
            "POST",
            f"/api/v1/stores/{store_id}/admin/batches",
            {
                "store_offer_id": str(offer_id),
                "qty": 5,
                "expires_at": "2027-06-30",
                "unit_cost_egp": "18.50",
            },
        ),
        ("GET", f"/api/v1/stores/{store_id}/admin/near-expiry", None),
        ("GET", f"/api/v1/stores/{store_id}/admin/refunds", None),
        (
            "POST",
            f"/api/v1/stores/{store_id}/admin/refunds",
            {"order_id": str(order_id), "adjustment_type": "partial_refund", "reason": "Damaged"},
        ),
        ("GET", f"/api/v1/stores/{store_id}/admin/settings", None),
        ("PATCH", f"/api/v1/stores/{store_id}/admin/settings", {"min_margin_pct": "12"}),
        ("GET", f"/api/v1/stores/{store_id}/admin/audit-logs", None),
    ]

    for method, url, body in protected_calls:
        resp = client.request(method, url, json=body)
        assert resp.status_code == 401, f"{method} {url} returned {resp.status_code}"


def test_service_root_returns_ok() -> None:
    client = _make_client()
    resp = client.get("/")
    assert resp.status_code == 200
    assert resp.json() == {
        "service": "FoodWise AI API",
        "status": "ok",
        "health": "/health",
    }


def test_system_config_check_never_leaks_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.main as main_mod

    # Valid config returns config_ready=True and contains zero secret strings
    monkeypatch.setattr(main_mod, "get_settings", _fake_settings)
    client = _make_client()
    ok_resp = client.get("/api/v1/system/config-check")
    assert ok_resp.status_code == 200
    ok_body = ok_resp.json()
    assert ok_body == {
        "config_ready": True,
        "app_env": "development",
        "timezone": "Africa/Cairo",
        "cors_origins_count": 1,
        "missing_or_invalid_fields": [],
    }
    assert "test-pass" not in ok_resp.text
    assert "test-anon-key" not in ok_resp.text

    # Invalid/missing config returns field names only (never crashes with 500)
    def _raise_missing() -> Settings:
        return Settings(_env_file=None)  # type: ignore[call-arg]

    monkeypatch.setattr(main_mod, "get_settings", _raise_missing)
    bad_resp = client.get("/api/v1/system/config-check")
    assert bad_resp.status_code == 200
    bad_body = bad_resp.json()
    assert bad_body["config_ready"] is False
    assert "database_url" in bad_body["missing_or_invalid_fields"]
    assert "supabase_url" in bad_body["missing_or_invalid_fields"]
    assert "supabase_anon_key" in bad_body["missing_or_invalid_fields"]


def test_production_mode_hides_docs_and_sets_security_headers() -> None:
    prod_client = _make_client(is_production=True)
    for path in ("/docs", "/redoc", "/openapi.json", "/api/v1/system/config-check"):
        resp = prod_client.get(path)
        assert resp.status_code == 404, f"{path} should be hidden in production (got {resp.status_code})"

    root = prod_client.get("/")
    assert root.status_code == 200
    assert root.headers.get("x-content-type-options") == "nosniff"
    assert root.headers.get("x-frame-options") == "DENY"
    assert root.headers.get("referrer-policy") == "no-referrer"

    unauth = prod_client.get("/api/v1/staff/me")
    assert unauth.status_code == 401
    assert unauth.headers.get("cache-control") == "no-store"


def test_bootstrap_status_route_public_response() -> None:
    store_id = uuid4()
    fake_conn = MagicMock()
    fake_conn.execute.return_value.fetchone.return_value = {"has_active_admin": False}
    fake_pool = MagicMock()
    fake_pool.connection.return_value.__enter__.return_value = fake_conn
    fake_conn.transaction.return_value.__enter__.return_value = None

    client = _make_client(fake_pool=fake_pool)
    resp = client.get(f"/api/v1/stores/{store_id}/bootstrap-status")
    assert resp.status_code == 200
    assert resp.json() == {"store_id": str(store_id), "has_active_admin": False}
