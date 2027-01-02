"""Unit & API smoke tests for Omnichannel Store POS (`/pos`) & Admin System Recovery."""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from pydantic import ValidationError

from app.main import app
from app.schemas import (
    PosCatalogItemOut,
    PosSaleOut,
    StaffRoleTemplate,
    StoreFeatureFlags,
    SystemRestartRequest,
)
from app.services.logistics import settle_cod_custody
from app.services.pos import (
    compute_pos_return_amounts,
    compute_pos_sale_totals,
    compute_shift_expected_cash,
    create_pos_return,
    create_pos_sale,
    get_active_pos_shift,
    record_cash_movement,
)
from app.services.rate_limit import ai_limiter, barcode_limiter, reset_all_limiters
from app.services.store_ops import (
    ALLOWLISTED_PERMISSIONS,
    StoreOpsError,
    StoreOpsForbiddenError,
    resolve_effective_permissions,
)
from app.schemas import (
    PosCashMovementCreate,
    PosReturnCreate,
    PosSaleCreate,
    PosSaleLineInput,
    SettleCodRequest,
)


def test_cashier_rbac_and_no_cost_access() -> None:
    assert "can_operate_pos" in ALLOWLISTED_PERMISSIONS
    cashier_perms = resolve_effective_permissions("cashier", {})
    assert cashier_perms.can_operate_pos is True
    assert cashier_perms.can_view_costs is False
    assert cashier_perms.can_edit_prices is False
    assert cashier_perms.can_manage_staff is False
    assert cashier_perms.can_cancel_orders is False
    assert cashier_perms.can_settle_cash is False

    admin_perms = resolve_effective_permissions("store_admin", {})
    assert admin_perms.can_operate_pos is True

    dispatch_perms = resolve_effective_permissions("dispatch_manager", {})
    assert dispatch_perms.can_operate_pos is True

    picker_perms = resolve_effective_permissions("picker_packer", {})
    assert picker_perms.can_operate_pos is False

    # Override can grant or revoke POS cleanly
    assert resolve_effective_permissions("picker_packer", {"can_operate_pos": True}).can_operate_pos is True
    assert resolve_effective_permissions("cashier", {"can_operate_pos": False}).can_operate_pos is False


def test_pos_feature_flag_and_no_cost_fields_in_public_schemas() -> None:
    flags = StoreFeatureFlags()
    assert flags.enable_pos is True
    assert "cost_price_egp" not in PosCatalogItemOut.model_fields
    assert "unit_cost_egp" not in PosSaleOut.model_fields
    assert "cashier" in StaffRoleTemplate.__args__


def test_compute_pos_sale_totals_cash_weighed_and_change() -> None:
    totals = compute_pos_sale_totals(
        lines=[
            {"qty": Decimal("0.350"), "unit_price_egp": Decimal("120.00"), "item_discount_egp": Decimal("2.00")},
            {"qty": Decimal("2.000"), "unit_price_egp": Decimal("25.50"), "item_discount_egp": Decimal("0.00")},
        ],
        order_discount_egp=Decimal("1.00"),
        payment_method="cash",
        tendered_cash_egp=Decimal("100.00"),
    )
    # 0.350 * 120 = 42.00; 2 * 25.50 = 51.00 => gross 93.00, disc 3.00, net 90.00, change 10.00
    assert totals["gross_sales_egp"] == Decimal("93.00")
    assert totals["discount_egp"] == Decimal("3.00")
    assert totals["net_sales_egp"] == Decimal("90.00")
    assert totals["cash_paid_egp"] == Decimal("90.00")
    assert totals["change_due_egp"] == Decimal("10.00")


def test_compute_pos_sale_totals_rejects_underpayment_and_float() -> None:
    with pytest.raises(StoreOpsError, match="less than net"):
        compute_pos_sale_totals(
            lines=[{"qty": Decimal("1"), "unit_price_egp": Decimal("50.00")}],
            order_discount_egp=Decimal("0.00"),
            payment_method="cash",
            tendered_cash_egp=Decimal("40.00"),
        )

    with pytest.raises(TypeError, match="Decimal"):
        compute_pos_sale_totals(
            lines=[{"qty": 1.5, "unit_price_egp": Decimal("50.00")}],
            order_discount_egp=Decimal("0.00"),
            payment_method="cash",
        )


def test_compute_pos_sale_totals_split_payment() -> None:
    totals = compute_pos_sale_totals(
        lines=[{"qty": Decimal("2"), "unit_price_egp": Decimal("75.00")}],
        order_discount_egp=Decimal("0.00"),
        payment_method="split",
        cash_paid_egp=Decimal("50.00"),
        card_paid_egp=Decimal("60.00"),
        instapay_paid_egp=Decimal("40.00"),
        tendered_cash_egp=Decimal("100.00"),
    )
    assert totals["net_sales_egp"] == Decimal("150.00")
    assert totals["change_due_egp"] == Decimal("50.00")

    with pytest.raises(StoreOpsError, match="must equal net total"):
        compute_pos_sale_totals(
            lines=[{"qty": Decimal("2"), "unit_price_egp": Decimal("75.00")}],
            order_discount_egp=Decimal("0.00"),
            payment_method="split",
            cash_paid_egp=Decimal("50.00"),
            card_paid_egp=Decimal("50.00"),
            instapay_paid_egp=Decimal("0.00"),
        )


def test_compute_shift_expected_cash_z_report_variance() -> None:
    exact = compute_shift_expected_cash(
        opening_float_egp=Decimal("500.00"),
        cash_sales_egp=Decimal("1200.50"),
        cash_refunds_egp=Decimal("100.50"),
        paid_in_egp=Decimal("200.00"),
        paid_out_egp=Decimal("50.00"),
        counted_cash_egp=Decimal("1750.00"),
    )
    assert exact["expected_cash_egp"] == Decimal("1750.00")
    assert exact["variance_egp"] == Decimal("0.00")

    shortage = compute_shift_expected_cash(
        opening_float_egp=Decimal("500.00"),
        cash_sales_egp=Decimal("200.00"),
        cash_refunds_egp=Decimal("0.00"),
        paid_in_egp=Decimal("0.00"),
        paid_out_egp=Decimal("0.00"),
        counted_cash_egp=Decimal("685.00"),
    )
    assert shortage["expected_cash_egp"] == Decimal("700.00")
    assert shortage["variance_egp"] == Decimal("-15.00")


def test_compute_pos_return_amounts_proportional_and_guarded() -> None:
    res = compute_pos_return_amounts(
        original_qty=Decimal("2.000"),
        unit_price_egp=Decimal("50.00"),
        item_discount_egp=Decimal("10.00"),
        unit_cost_egp=Decimal("32.00"),
        return_qty=Decimal("1.000"),
        already_returned_qty=Decimal("0.000"),
    )
    assert res["sales_adjustment_egp"] == Decimal("45.00")
    assert res["cogs_reversal_egp"] == Decimal("32.00")

    with pytest.raises(StoreOpsError, match="exceeds remaining"):
        compute_pos_return_amounts(
            original_qty=Decimal("2.000"),
            unit_price_egp=Decimal("50.00"),
            item_discount_egp=Decimal("0.00"),
            unit_cost_egp=Decimal("30.00"),
            return_qty=Decimal("1.500"),
            already_returned_qty=Decimal("1.000"),
        )


def test_system_restart_request_validation_and_rate_limit_reset() -> None:
    # soft_recovery & force_client_reload don't require confirm phrase
    assert SystemRestartRequest(action="soft_recovery").action == "soft_recovery"
    assert SystemRestartRequest(action="force_client_reload", maintenance_mode=True).maintenance_mode is True

    # hard_redeploy requires RESTART confirmation
    with pytest.raises(ValidationError):
        SystemRestartRequest(action="hard_redeploy")
    with pytest.raises(ValidationError):
        SystemRestartRequest(action="hard_redeploy", confirm_phrase="yes")
    assert SystemRestartRequest(action="hard_redeploy", confirm_phrase="restart").action == "hard_redeploy"

    barcode_limiter.check("test-k1")
    ai_limiter.check("test-k2")
    cleared = reset_all_limiters()
    assert cleared >= 2
    assert barcode_limiter.tracked_keys_count == 0
    assert ai_limiter.tracked_keys_count == 0


def test_all_pos_and_system_routes_require_auth() -> None:
    client = TestClient(app)
    sid = str(uuid4())
    shid = str(uuid4())
    sale_id = str(uuid4())
    checks = [
        ("GET", "/api/v1/pos/my-receipts"),
        ("GET", f"/api/v1/pos/{sid}/shifts/active"),
        ("POST", f"/api/v1/pos/{sid}/shifts/open"),
        ("GET", f"/api/v1/pos/{sid}/shifts"),
        ("POST", f"/api/v1/pos/{sid}/shifts/{shid}/cash-movements"),
        ("POST", f"/api/v1/pos/{sid}/shifts/{shid}/close"),
        ("GET", f"/api/v1/pos/{sid}/catalog"),
        ("POST", f"/api/v1/pos/{sid}/sales"),
        ("GET", f"/api/v1/pos/{sid}/sales"),
        ("POST", f"/api/v1/pos/{sid}/sales/{sale_id}/returns"),
        ("GET", f"/api/v1/admin/stores/{sid}/system/status"),
        ("POST", f"/api/v1/admin/stores/{sid}/system/restart"),
    ]
    for method, path in checks:
        resp = client.request(method, path, json={} if method == "POST" else None)
        assert resp.status_code == 401, f"{method} {path} returned {resp.status_code}"


class _FakeResult:
    def __init__(self, row=None):
        self._row = row

    def fetchone(self):
        return self._row


class _FakeConn:
    def __init__(self, handler):
        self._handler = handler

    def execute(self, sql: str, params=()):
        return _FakeResult(self._handler(sql, params))


def test_cashier_separation_of_duties_and_blind_cash_drop() -> None:
    store_id = uuid4()
    cashier_id = uuid4()
    shift_id = uuid4()
    sale_id = uuid4()
    offer_id = uuid4()

    def _cashier_handler(sql: str, _params):
        if "FROM public.staff_memberships" in sql:
            return {"role_template": "cashier", "permissions_override": {}}
        if "FROM public.pos_shifts s" in sql:
            from datetime import datetime, timezone
            return {
                "id": shift_id,
                "store_id": store_id,
                "cashier_id": cashier_id,
                "cashier_name": "Ali",
                "status": "open",
                "opening_float_egp": Decimal("500.00"),
                "expected_cash_egp": None,
                "counted_cash_egp": None,
                "variance_egp": None,
                "notes": None,
                "opened_at": datetime.now(timezone.utc),
                "closed_at": None,
                "closed_by": None,
            }
        if "FROM public.pos_sales" in sql:
            return {
                "sales_count": 2,
                "cash_sales_egp": Decimal("150.00"),
                "card_sales_egp": Decimal("0.00"),
                "instapay_sales_egp": Decimal("0.00"),
            }
        if "FROM public.pos_sale_returns" in sql:
            return {"cash_refunds_egp": Decimal("0.00")}
        if "FROM public.pos_cash_movements" in sql:
            return {"paid_in_egp": Decimal("0.00"), "paid_out_egp": Decimal("0.00")}
        return None

    conn = _FakeConn(_cashier_handler)

    # 1. Blind Cash Drop: cashier cannot peek expected cash on an open shift
    active = get_active_pos_shift(conn, store_id=store_id, actor_user_id=cashier_id)
    assert active is not None
    assert active.expected_cash_egp is None
    assert active.cash_sales_egp == Decimal("150.00")

    # 2. Cashier cannot apply ad-hoc order or line discounts
    with pytest.raises(StoreOpsForbiddenError, match="discount"):
        create_pos_sale(
            conn,
            store_id=store_id,
            actor_user_id=cashier_id,
            payload=PosSaleCreate(
                shift_id=shift_id,
                discount_egp=Decimal("5.00"),
                items=[PosSaleLineInput(store_offer_id=offer_id, qty=Decimal("1"))],
            ),
        )

    # 3. Cashier cannot record paid_out cash withdrawals without can_settle_cash
    with pytest.raises(StoreOpsForbiddenError, match="paid_out"):
        record_cash_movement(
            conn,
            store_id=store_id,
            shift_id=shift_id,
            actor_user_id=cashier_id,
            payload=PosCashMovementCreate(
                movement_type="paid_out", amount_egp=Decimal("50.00"), reason="petty cash"
            ),
        )

    # 4. Cashier cannot process refunds/returns without cancel/settle permission
    with pytest.raises(StoreOpsForbiddenError, match="return"):
        create_pos_return(
            conn,
            store_id=store_id,
            sale_id=sale_id,
            actor_user_id=cashier_id,
            payload=PosReturnCreate(
                sale_item_id=uuid4(),
                qty=Decimal("1"),
                disposition="return_to_waste",
                refund_method="cash",
                reason="damaged",
            ),
        )


def test_driver_cannot_self_settle_cod_custody() -> None:
    store_id = uuid4()
    custody_id = uuid4()
    driver_id = uuid4()

    conn = _FakeConn(
        lambda _sql, _p: {
            "id": custody_id,
            "order_id": uuid4(),
            "driver_id": driver_id,
            "expected_cod_egp": Decimal("100.00"),
            "collected_cod_egp": Decimal("100.00"),
            "settled_egp": Decimal("0.00"),
            "status": "collected_by_driver",
        }
    )

    with pytest.raises(StoreOpsForbiddenError, match="own COD"):
        settle_cod_custody(
            conn,
            store_id=store_id,
            custody_id=custody_id,
            actor_user_id=driver_id,
            actor_role="dispatch_manager",
            payload=SettleCodRequest(settled_egp=Decimal("100.00")),
        )
