"""Store Operations & Picker Fulfillment service (MVP 1C `/picker`).

Enforces `AGENTS.md` §2 Principles 1-5 & §3 Q2/Q5/Q11:
- All mutations execute inside `db.ops_write_transaction(user_id=actor_id)`
  (`SET LOCAL ROLE foodwise_ops`, RLS strictly enforced).
- Barcode scan verification before split-batch FEFO allocation.
- Pure Python `Decimal` math for weighted batch unit cost and substitution price diff.
- 5-step deterministic out-of-stock substitution (Dual-Level Fail-Closed Allergens
  + household `user_dietary_constraints` + category equivalence + `Decimal` price diff
  + explicit customer approval).
- Scheduled/on-demand inventory reconciliation releasing expired holds and reporting drift.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
import json
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from app.schemas import (
    PickerBatchOut,
    PickerOrderItemOut,
    PickerOrderOut,
    ReconciliationReportOut,
    SafeSubstituteCandidateOut,
    StaffMembershipOut,
    StaffPermissionsOut,
    SubstitutionProposeRequest,
    WasteLogCreate,
    WasteLogOut,
)
from app.services.allergens import (
    AllergenDeclaration,
    classify_allergen_pair,
    extract_active_allergen_codes,
)
from app.services.barcode import barcode_lookup_variants
from app.services.expiry import derive_expiry_status
from app.services.observability import log_transaction_event

_MONEY_QUANT = Decimal("0.01")
_CAIRO_TZ = ZoneInfo("Africa/Cairo")

ALLOWLISTED_PERMISSIONS: tuple[str, ...] = (
    "can_view_costs",
    "can_edit_prices",
    "can_manage_staff",
    "can_cancel_orders",
    "can_settle_cash",
    "can_operate_pos",
)


class StoreOpsError(ValueError):
    """Base error for store fulfillment, substitution, and reconciliation conflicts."""


class StoreOpsNotFoundError(LookupError):
    """Raised when an order, item, offer, or batch does not exist or is hidden by RLS."""


class StoreOpsForbiddenError(PermissionError):
    """Raised when caller lacks the required store role or permission."""


def resolve_effective_permissions(
    role_template: str,
    override: Mapping[str, Any] | None,
) -> StaffPermissionsOut:
    """Compute effective 5-permission allowlist mirroring `app_private.fn_role_has_store_permission`."""
    ov = override or {}

    def _has(perm: str) -> bool:
        if perm in ov and isinstance(ov[perm], bool):
            return ov[perm]
        if role_template == "store_admin":
            return True
        if role_template == "dispatch_manager":
            return perm in ("can_cancel_orders", "can_settle_cash", "can_operate_pos")
        if role_template == "catalog_pricing_manager":
            return perm in ("can_view_costs", "can_edit_prices")
        if role_template == "cashier":
            return perm == "can_operate_pos"
        return False

    return StaffPermissionsOut(
        can_view_costs=_has("can_view_costs"),
        can_edit_prices=_has("can_edit_prices"),
        can_manage_staff=_has("can_manage_staff"),
        can_cancel_orders=_has("can_cancel_orders"),
        can_settle_cash=_has("can_settle_cash"),
        can_operate_pos=_has("can_operate_pos"),
    )


def plan_split_batch_fefo(
    batches: Sequence[Mapping[str, Any]],
    required_qty: int,
    *,
    reference_date: date | None = None,
) -> tuple[list[tuple[UUID, int, Decimal]], Decimal]:
    """Deterministically allocate `required_qty` across verified unexpired batches (FEFO).

    Returns `(allocations, weighted_unit_cost_egp)` where each allocation is
    `(batch_id, take_qty, batch_unit_cost_egp)`. Uses pure `Decimal` exclusively.
    """
    if isinstance(required_qty, bool) or not isinstance(required_qty, int) or required_qty <= 0:
        raise ValueError("required_qty must be a positive integer")

    today = reference_date or datetime.now(_CAIRO_TZ).date()
    eligible: list[tuple[date, Any, str, UUID, int, Decimal]] = []
    for b in batches:
        qty = int(b["on_hand_qty"])
        if qty <= 0:
            continue
        if b.get("verification_status") != "verified":
            continue
        exp = b.get("expires_at")
        if exp is None or exp < today:
            continue
        raw_cost = b["unit_cost_egp"]
        if isinstance(raw_cost, bool) or isinstance(raw_cost, float):
            raise TypeError("unit_cost_egp must be Decimal/NUMERIC, never float or bool")
        cost = Decimal(str(raw_cost)).quantize(_MONEY_QUANT, rounding=ROUND_HALF_UP)
        eligible.append((exp, b.get("received_at") or "", str(b["id"]), b["id"], qty, cost))

    eligible.sort(key=lambda t: (t[0], str(t[1]), t[2]))

    allocations: list[tuple[UUID, int, Decimal]] = []
    remaining = required_qty
    total_cost = Decimal("0.00")

    for _, _, _, batch_id, avail_qty, unit_cost in eligible:
        if remaining <= 0:
            break
        take = min(avail_qty, remaining)
        if take > 0:
            allocations.append((batch_id, take, unit_cost))
            total_cost += (unit_cost * take).quantize(_MONEY_QUANT, rounding=ROUND_HALF_UP)
            remaining -= take

    if remaining > 0:
        raise StoreOpsError(
            f"لا توجد دفعات صالحة وموثقة كافية؛ المطلوب {required_qty} والمتاح {required_qty - remaining}."
        )

    weighted_cost = (total_cost / Decimal(required_qty)).quantize(
        _MONEY_QUANT, rounding=ROUND_HALF_UP
    )
    return allocations, weighted_cost


def compute_substitution_price_diff(
    *,
    original_unit_price_egp: Decimal,
    candidate_sell_price_egp: Decimal,
) -> Decimal:
    """Return exact `Decimal` difference (`candidate - original`)."""
    for name, val in (
        ("original_unit_price_egp", original_unit_price_egp),
        ("candidate_sell_price_egp", candidate_sell_price_egp),
    ):
        if isinstance(val, bool) or not isinstance(val, Decimal):
            raise TypeError(f"{name} must be Decimal, never float or bool")
    return (candidate_sell_price_egp - original_unit_price_egp).quantize(
        _MONEY_QUANT, rounding=ROUND_HALF_UP
    )


def _write_audit(
    conn: Any,
    *,
    store_id: UUID,
    actor_id: UUID,
    actor_role: str,
    action: str,
    entity_type: str,
    entity_id: UUID | None,
    before_json: dict[str, Any] | None = None,
    after_json: dict[str, Any] | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO public.audit_logs (
            store_id, actor_id, actor_role, action, entity_type,
            entity_id, before_json, after_json
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb)
        """,
        (
            store_id,
            actor_id,
            actor_role,
            action,
            entity_type,
            entity_id,
            json.dumps(before_json, default=str) if before_json is not None else None,
            json.dumps(after_json, default=str) if after_json is not None else None,
        ),
    )


def _actor_role_for_store(conn: Any, store_id: UUID, user_id: UUID) -> str | None:
    row = conn.execute(
        """
        SELECT role_template FROM public.staff_memberships
        WHERE store_id = %s AND user_id = %s AND is_active
        LIMIT 1
        """,
        (store_id, user_id),
    ).fetchone()
    return row["role_template"] if row else None


def list_my_staff_memberships(conn: Any, actor_user_id: UUID) -> list[StaffMembershipOut]:
    """Return active staff memberships for the currently signed-in user."""
    rows = conn.execute(
        """
        SELECT
            sm.id, sm.store_id, st.name_ar AS store_name_ar, st.name_en AS store_name_en,
            sm.user_id, coalesce(p.full_name, '') AS full_name,
            sm.role_template, sm.permissions_override, sm.is_active,
            sm.created_at, sm.updated_at
        FROM public.staff_memberships sm
        JOIN public.stores st ON st.id = sm.store_id
        LEFT JOIN public.profiles p ON p.id = sm.user_id
        WHERE sm.user_id = %s AND sm.is_active
        ORDER BY st.name_ar ASC
        """,
        (actor_user_id,),
    ).fetchall()
    return [
        StaffMembershipOut(
            id=r["id"],
            store_id=r["store_id"],
            store_name_ar=r["store_name_ar"],
            store_name_en=r["store_name_en"],
            user_id=r["user_id"],
            full_name=r["full_name"],
            role_template=r["role_template"],
            permissions_override=dict(r.get("permissions_override") or {}),
            effective_permissions=resolve_effective_permissions(
                r["role_template"], r.get("permissions_override")
            ),
            is_active=bool(r["is_active"]),
            created_at=r["created_at"],
            updated_at=r["updated_at"],
        )
        for r in rows
    ]


def list_store_picker_queue(
    conn: Any,
    store_id: UUID,
    *,
    actor_user_id: UUID,
    status_filter: str | None = None,
) -> list[PickerOrderOut]:
    """Return store fulfillment queue with derived FEFO batches (zero cost columns leaked)."""
    role = _actor_role_for_store(conn, store_id, actor_user_id)
    if role not in ("picker_packer", "store_admin", "dispatch_manager"):
        raise StoreOpsForbiddenError("Active picker, dispatch manager, or store admin role required")

    params: list[Any] = [store_id]
    status_clause = ""
    if status_filter and status_filter in (
        "pending", "confirmed", "picking", "packed", "out_for_delivery", "delivered", "cancelled"
    ):
        status_clause = "AND o.status = %s"
        params.append(status_filter)

    orders = conn.execute(
        f"""
        SELECT
            o.id, o.order_number, o.store_id, o.household_id, o.status, o.payment_method,
            o.gross_sales_egp, o.order_discount_egp, o.customer_delivery_fee_egp, o.payable_total_egp,
            o.address_snapshot_json, o.confirmed_at, o.picking_started_at, o.packed_at,
            o.dispatched_at, o.delivered_at, o.driver_name, o.driver_phone, o.created_at
        FROM public.orders o
        WHERE o.store_id = %s {status_clause}
        ORDER BY
            CASE o.status
                WHEN 'pending' THEN 0
                WHEN 'confirmed' THEN 1
                WHEN 'picking' THEN 2
                WHEN 'packed' THEN 3
                WHEN 'out_for_delivery' THEN 4
                WHEN 'delivered' THEN 5
                ELSE 6
            END,
            o.created_at DESC
        LIMIT 60
        """,
        tuple(params),
    ).fetchall()
    if not orders:
        return []

    order_ids = [o["id"] for o in orders]
    items = conn.execute(
        """
        SELECT
            oi.id, oi.order_id, oi.store_offer_id, oi.product_id,
            p.name_ar, p.name_en, p.barcode, p.image_url,
            oi.qty, oi.picked_qty, oi.unit_price_egp, oi.item_discount_egp,
            oi.substitution_status, oi.substituted_from_product_id,
            oi.proposed_substitute_offer_id, oi.proposed_substitute_price_egp,
            oi.substitution_price_diff_egp, oi.substitution_reason
        FROM public.order_items oi
        JOIN public.products p ON p.id = oi.product_id
        WHERE oi.order_id = ANY(%s)
        ORDER BY oi.created_at ASC, oi.id ASC
        """,
        (order_ids,),
    ).fetchall()

    offer_ids = list({i["store_offer_id"] for i in items})
    today = datetime.now(_CAIRO_TZ).date()
    batches_by_offer: dict[UUID, list[PickerBatchOut]] = {}
    if offer_ids:
        b_rows = conn.execute(
            """
            SELECT id, store_offer_id, lot_code, on_hand_qty, expires_at, verification_status
            FROM public.store_inventory_batches
            WHERE store_id = %s AND store_offer_id = ANY(%s) AND on_hand_qty > 0
            ORDER BY expires_at ASC NULLS LAST, received_at ASC, id ASC
            """,
            (store_id, offer_ids),
        ).fetchall()
        for br in b_rows:
            status_derived = derive_expiry_status(
                br["expires_at"],
                "verified" if br["verification_status"] == "verified" else "unverified",
                reference_date=today,
            )
            days_left = (br["expires_at"] - today).days if br["expires_at"] else None
            batches_by_offer.setdefault(br["store_offer_id"], []).append(
                PickerBatchOut(
                    id=br["id"],
                    lot_code=br.get("lot_code"),
                    on_hand_qty=int(br["on_hand_qty"]),
                    expires_at=br["expires_at"],
                    verification_status=br["verification_status"],
                    derived_expiry_status=status_derived,
                    days_until_expiry=days_left,
                )
            )

    items_by_order: dict[UUID, list[PickerOrderItemOut]] = {}
    for row in items:
        items_by_order.setdefault(row["order_id"], []).append(
            PickerOrderItemOut(
                id=row["id"],
                store_offer_id=row["store_offer_id"],
                product_id=row["product_id"],
                name_ar=row["name_ar"],
                name_en=row.get("name_en"),
                barcode=row.get("barcode"),
                image_url=row.get("image_url"),
                qty=int(row["qty"]),
                picked_qty=int(row["picked_qty"]),
                unit_price_egp=Decimal(str(row["unit_price_egp"])).quantize(_MONEY_QUANT),
                item_discount_egp=Decimal(str(row["item_discount_egp"])).quantize(_MONEY_QUANT),
                substitution_status=row["substitution_status"],
                substituted_from_product_id=row.get("substituted_from_product_id"),
                proposed_substitute_offer_id=row.get("proposed_substitute_offer_id"),
                proposed_substitute_price_egp=(
                    Decimal(str(row["proposed_substitute_price_egp"])).quantize(_MONEY_QUANT)
                    if row.get("proposed_substitute_price_egp") is not None
                    else None
                ),
                substitution_price_diff_egp=(
                    Decimal(str(row["substitution_price_diff_egp"])).quantize(_MONEY_QUANT)
                    if row.get("substitution_price_diff_egp") is not None
                    else None
                ),
                substitution_reason=row.get("substitution_reason"),
                available_batches=batches_by_offer.get(row["store_offer_id"], []),
            )
        )

    out: list[PickerOrderOut] = []
    for o in orders:
        addr = o.get("address_snapshot_json") or {}
        out.append(
            PickerOrderOut(
                id=o["id"],
                order_number=o["order_number"],
                store_id=o["store_id"],
                household_id=o["household_id"],
                status=o["status"],
                payment_method=o["payment_method"],
                gross_sales_egp=Decimal(str(o["gross_sales_egp"])).quantize(_MONEY_QUANT),
                order_discount_egp=Decimal(str(o["order_discount_egp"])).quantize(_MONEY_QUANT),
                customer_delivery_fee_egp=Decimal(str(o["customer_delivery_fee_egp"])).quantize(_MONEY_QUANT),
                payable_total_egp=Decimal(str(o["payable_total_egp"])).quantize(_MONEY_QUANT),
                district=addr.get("district"),
                street=addr.get("street"),
                phone=addr.get("phone"),
                confirmed_at=o.get("confirmed_at"),
                picking_started_at=o.get("picking_started_at"),
                packed_at=o.get("packed_at"),
                dispatched_at=o.get("dispatched_at"),
                delivered_at=o.get("delivered_at"),
                driver_name=o.get("driver_name"),
                driver_phone=o.get("driver_phone"),
                created_at=o["created_at"],
                items=items_by_order.get(o["id"], []),
            )
        )
    return out


def confirm_prepaid_order(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    order_id: UUID,
    external_reference: str | None = None,
) -> dict[str, Any]:
    """Record manual InstaPay/Wallet collection confirmation and move order pending -> confirmed."""
    role = _actor_role_for_store(conn, store_id, actor_user_id)
    if role != "store_admin":
        raise StoreOpsForbiddenError("Only an active store administrator may confirm prepaid orders")

    order = conn.execute(
        """
        SELECT id, store_id, payment_method, status, payable_total_egp
        FROM public.orders
        WHERE id = %s AND store_id = %s
        FOR UPDATE
        """,
        (order_id, store_id),
    ).fetchone()
    if order is None:
        raise StoreOpsNotFoundError(f"Order not found: {order_id}")
    if order["payment_method"] == "cod":
        raise StoreOpsError("COD orders do not require prepaid confirmation")
    if order["status"] != "pending":
        raise StoreOpsError(f"Order must be pending to confirm payment (current: {order['status']})")

    amount = Decimal(str(order["payable_total_egp"])).quantize(_MONEY_QUANT)
    import uuid

    conn.execute(
        """
        INSERT INTO public.payment_reconciliation_events (
            store_id, order_id, event_type, payment_method, amount_egp,
            external_reference, operation_id, idempotency_key, actor_id, reason
        )
        VALUES (%s, %s, 'collection_confirmed', %s, %s, %s, %s, %s, %s, 'Admin manual collection confirmation')
        ON CONFLICT (store_id, idempotency_key) DO NOTHING
        """,
        (
            store_id,
            order_id,
            order["payment_method"],
            amount,
            external_reference,
            uuid.uuid4(),
            f"prepaid-confirm-{order_id}",
            actor_user_id,
        ),
    )
    conn.execute(
        "UPDATE public.orders SET status = 'confirmed' WHERE id = %s AND store_id = %s",
        (order_id, store_id),
    )
    from app.services.crm import send_notification

    owner_row = conn.execute(
        "SELECT customer_id, household_id, order_number FROM public.orders WHERE id = %s",
        (order_id,),
    ).fetchone()
    if owner_row:
        send_notification(
            conn,
            user_id=owner_row["customer_id"],
            household_id=owner_row.get("household_id"),
            store_id=store_id,
            order_id=order_id,
            notification_type="order_status",
            title=f"تم تأكيد طلبك {owner_row['order_number']} ✓",
            body="تم استلام الطلب من المخزن وسيبدأ التحضير قريبًا.",
        )
    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=role,
        action="order.prepaid_confirmed",
        entity_type="order",
        entity_id=order_id,
        before_json={"status": "pending"},
        after_json={"status": "confirmed", "amount_egp": str(amount)},
    )
    return {"order_id": str(order_id), "status": "confirmed"}


def confirm_store_order(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    order_id: UUID,
    external_reference: str | None = None,
) -> dict[str, Any]:
    """Unified confirm step moving pending -> confirmed (COD by picker/admin; prepaid by admin)."""
    role = _actor_role_for_store(conn, store_id, actor_user_id)
    if role not in ("picker_packer", "dispatch_manager", "store_admin"):
        raise StoreOpsForbiddenError("Active fulfillment or admin role required")

    order = conn.execute(
        "SELECT id, payment_method, status, payable_total_egp FROM public.orders WHERE id = %s AND store_id = %s FOR UPDATE",
        (order_id, store_id),
    ).fetchone()
    if order is None:
        raise StoreOpsNotFoundError(f"Order not found: {order_id}")
    if order["status"] != "pending":
        raise StoreOpsError(f"Order must be pending to confirm (current: {order['status']})")

    if order["payment_method"] != "cod":
        return confirm_prepaid_order(
            conn,
            store_id=store_id,
            actor_user_id=actor_user_id,
            order_id=order_id,
            external_reference=external_reference,
        )

    conn.execute(
        "UPDATE public.orders SET status = 'confirmed' WHERE id = %s AND store_id = %s",
        (order_id, store_id),
    )
    from app.services.crm import send_notification

    owner_row = conn.execute(
        "SELECT customer_id, household_id, order_number FROM public.orders WHERE id = %s",
        (order_id,),
    ).fetchone()
    if owner_row:
        send_notification(
            conn,
            user_id=owner_row["customer_id"],
            household_id=owner_row.get("household_id"),
            store_id=store_id,
            order_id=order_id,
            notification_type="order_status",
            title=f"تم تأكيد طلبك {owner_row['order_number']} ✓",
            body="تم استلام الطلب من المخزن وسيبدأ التحضير قريبًا.",
        )
    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=role,
        action="order.confirmed",
        entity_type="order",
        entity_id=order_id,
        before_json={"status": "pending"},
        after_json={"status": "confirmed", "payment_method": "cod"},
    )
    log_transaction_event(
        conn,
        event_type="order.confirmed",
        user_id=actor_user_id,
        store_id=store_id,
        order_id=order_id,
        details={"payment_method": "cod"},
    )
    return {"order_id": str(order_id), "status": "confirmed"}


def dispatch_packed_order(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    order_id: UUID,
    driver_name: str | None = None,
    driver_phone: str | None = None,
) -> dict[str, Any]:
    """Move a packed order to out_for_delivery with optional driver contact details."""
    role = _actor_role_for_store(conn, store_id, actor_user_id)
    if role not in ("picker_packer", "dispatch_manager", "delivery_driver", "store_admin"):
        raise StoreOpsForbiddenError("Active fulfillment or delivery role required")

    order = conn.execute(
        "SELECT id, status FROM public.orders WHERE id = %s AND store_id = %s FOR UPDATE",
        (order_id, store_id),
    ).fetchone()
    if order is None:
        raise StoreOpsNotFoundError(f"Order not found: {order_id}")
    if order["status"] != "packed":
        raise StoreOpsError(f"Order must be packed before dispatch (current: {order['status']})")

    d_name = driver_name.strip() if driver_name and driver_name.strip() else None
    d_phone = driver_phone.strip() if driver_phone and driver_phone.strip() else None
    conn.execute(
        """
        UPDATE public.orders
        SET status = 'out_for_delivery',
            driver_name = coalesce(%s, driver_name),
            driver_phone = coalesce(%s, driver_phone)
        WHERE id = %s AND store_id = %s
        """,
        (d_name, d_phone, order_id, store_id),
    )
    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=role,
        action="order.dispatched",
        entity_type="order",
        entity_id=order_id,
        before_json={"status": "packed"},
        after_json={"status": "out_for_delivery", "driver_name": d_name, "driver_phone": d_phone},
    )
    log_transaction_event(
        conn,
        event_type="order.dispatched",
        user_id=actor_user_id,
        store_id=store_id,
        order_id=order_id,
        details={"driver_name": d_name or ""},
    )
    return {"order_id": str(order_id), "status": "out_for_delivery"}


def mark_order_delivered(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    order_id: UUID,
) -> dict[str, Any]:
    """Close out a dispatched order as delivered."""
    role = _actor_role_for_store(conn, store_id, actor_user_id)
    if role not in ("picker_packer", "dispatch_manager", "delivery_driver", "store_admin"):
        raise StoreOpsForbiddenError("Active fulfillment or delivery role required")

    order = conn.execute(
        "SELECT id, status FROM public.orders WHERE id = %s AND store_id = %s FOR UPDATE",
        (order_id, store_id),
    ).fetchone()
    if order is None:
        raise StoreOpsNotFoundError(f"Order not found: {order_id}")
    if order["status"] != "out_for_delivery":
        raise StoreOpsError(f"Order must be out_for_delivery to mark delivered (current: {order['status']})")

    conn.execute(
        "UPDATE public.orders SET status = 'delivered' WHERE id = %s AND store_id = %s",
        (order_id, store_id),
    )
    from app.services.crm import send_notification, trigger_post_delivery_automations

    ord_info = conn.execute(
        "SELECT customer_id, household_id, order_number FROM public.orders WHERE id = %s",
        (order_id,),
    ).fetchone()
    if ord_info:
        send_notification(
            conn,
            user_id=ord_info["customer_id"],
            household_id=ord_info.get("household_id"),
            store_id=store_id,
            order_id=order_id,
            notification_type="order_status",
            title=f"تم تسليم طلبك {ord_info['order_number']} 🎉",
            body="نتمنى لك تجربة رائعة! يمكنك إضافة الأصناف لمخزونك الآن.",
        )
        trigger_post_delivery_automations(
            conn,
            store_id=store_id,
            order_id=order_id,
            customer_id=ord_info["customer_id"],
            household_id=ord_info.get("household_id"),
        )
    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=role,
        action="order.delivered",
        entity_type="order",
        entity_id=order_id,
        before_json={"status": "out_for_delivery"},
        after_json={"status": "delivered"},
    )
    log_transaction_event(
        conn,
        event_type="order.delivered",
        user_id=actor_user_id,
        store_id=store_id,
        order_id=order_id,
        details={"status": "delivered"},
    )
    return {"order_id": str(order_id), "status": "delivered"}


def cancel_store_order(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    order_id: UUID,
    reason: str | None = None,
) -> dict[str, Any]:
    """Staff cancellation (requires can_cancel_orders), releases active holds & notifies customer."""
    role = _actor_role_for_store(conn, store_id, actor_user_id)
    from app.services.admin_bi import _get_actor_permissions

    _, perms = _get_actor_permissions(conn, store_id, actor_user_id)
    if not perms.can_cancel_orders:
        raise StoreOpsForbiddenError("Missing can_cancel_orders permission")

    order = conn.execute(
        "SELECT id, customer_id, household_id, order_number, status FROM public.orders WHERE id = %s AND store_id = %s FOR UPDATE",
        (order_id, store_id),
    ).fetchone()
    if order is None:
        raise StoreOpsNotFoundError("Order not found")
    if order["status"] not in ("pending", "confirmed", "picking"):
        raise StoreOpsError(f"لا يمكن إلغاء طلب في حالة {order['status']}")

    resvs = conn.execute(
        """
        UPDATE public.inventory_reservations
        SET status = 'released'
        WHERE order_id = %s AND store_id = %s AND status = 'reserved'
        RETURNING store_offer_id, qty
        """,
        (order_id, store_id),
    ).fetchall()
    for rv in resvs:
        conn.execute(
            "UPDATE public.store_offers SET reserved_qty = greatest(0, reserved_qty - %s) WHERE id = %s AND store_id = %s",
            (int(rv["qty"]), rv["store_offer_id"], store_id),
        )
    conn.execute(
        "UPDATE public.orders SET status = 'cancelled' WHERE id = %s AND store_id = %s",
        (order_id, store_id),
    )
    from app.services.crm import send_notification

    send_notification(
        conn,
        user_id=order["customer_id"],
        household_id=order.get("household_id"),
        store_id=store_id,
        order_id=order_id,
        notification_type="order_status",
        title=f"تم إلغاء الطلب {order['order_number']}",
        body=(reason or "تم إلغاء الطلب من قِبل المتجر وتحرير الحجز.").strip(),
    )
    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=role,
        action="order.cancelled",
        entity_type="order",
        entity_id=order_id,
        before_json={"status": order["status"]},
        after_json={"status": "cancelled", "reason": reason},
    )
    log_transaction_event(
        conn,
        event_type="order.cancelled",
        user_id=actor_user_id,
        store_id=store_id,
        order_id=order_id,
        details={"reason": reason or ""},
    )
    return {"order_id": str(order_id), "status": "cancelled"}


def start_order_picking(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    order_id: UUID,
) -> dict[str, Any]:
    role = _actor_role_for_store(conn, store_id, actor_user_id)
    if role not in ("picker_packer", "store_admin"):
        raise StoreOpsForbiddenError("Active picker or store admin role required")

    order = conn.execute(
        "SELECT id, status FROM public.orders WHERE id = %s AND store_id = %s FOR UPDATE",
        (order_id, store_id),
    ).fetchone()
    if order is None:
        raise StoreOpsNotFoundError(f"Order not found: {order_id}")
    if order["status"] != "confirmed":
        raise StoreOpsError(f"Order must be confirmed before picking (current: {order['status']})")

    conn.execute(
        "UPDATE public.orders SET status = 'picking' WHERE id = %s AND store_id = %s",
        (order_id, store_id),
    )
    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=role,
        action="order.picking_started",
        entity_type="order",
        entity_id=order_id,
        before_json={"status": "confirmed"},
        after_json={"status": "picking"},
    )
    return {"order_id": str(order_id), "status": "picking"}


def verify_and_allocate_item_fefo(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    order_id: UUID,
    order_item_id: UUID,
    scanned_barcode: str,
    qty_to_pick: int | None = None,
) -> dict[str, Any]:
    """Verify scanned barcode matches product, then atomically allocate split-batch FEFO."""
    role = _actor_role_for_store(conn, store_id, actor_user_id)
    if role not in ("picker_packer", "store_admin"):
        raise StoreOpsForbiddenError("Active picker or store admin role required")

    order = conn.execute(
        "SELECT id, status FROM public.orders WHERE id = %s AND store_id = %s FOR UPDATE",
        (order_id, store_id),
    ).fetchone()
    if order is None:
        raise StoreOpsNotFoundError(f"Order not found: {order_id}")
    if order["status"] != "picking":
        raise StoreOpsError("Start picking the order before scanning items")

    item = conn.execute(
        """
        SELECT
            oi.id, oi.order_id, oi.store_offer_id, oi.product_id, oi.qty, oi.picked_qty,
            oi.substitution_status, p.barcode, p.name_ar
        FROM public.order_items oi
        JOIN public.products p ON p.id = oi.product_id
        WHERE oi.id = %s AND oi.order_id = %s
        FOR UPDATE OF oi
        """,
        (order_item_id, order_id),
    ).fetchone()
    if item is None:
        raise StoreOpsNotFoundError(f"Order item not found: {order_item_id}")
    if item["substitution_status"] == "replaced":
        raise StoreOpsError("Cannot pick a replaced item; pick its approved substitute row")

    expected_barcode = (item.get("barcode") or "").strip()
    scanned_clean = scanned_barcode.strip()
    cfg_row = conn.execute(
        "SELECT feature_flags FROM public.v_public_stores WHERE id = %s LIMIT 1",
        (store_id,),
    ).fetchone()
    raw_flags = (cfg_row.get("feature_flags") if cfg_row else None) or {}
    require_barcode = bool(raw_flags.get("require_barcode_scan", True))
    enable_fefo = bool(raw_flags.get("enable_fefo_batches", True))

    if scanned_clean or require_barcode:
        if expected_barcode:
            scanned_variants = set(barcode_lookup_variants(scanned_clean))
            expected_variants = set(barcode_lookup_variants(expected_barcode))
            if not scanned_clean or scanned_variants.isdisjoint(expected_variants):
                raise StoreOpsError(
                    f"الباركود غير مطابق للمنتج «{item['name_ar']}». المتوقع: {expected_barcode}"
                )

    target_qty = qty_to_pick if qty_to_pick is not None else int(item["qty"])
    already_picked = int(item["picked_qty"])
    if already_picked >= target_qty:
        raise StoreOpsError("تم تحضير هذه الكمية بالفعل.")
    remaining_to_allocate = target_qty - already_picked

    resv = conn.execute(
        """
        SELECT id, qty, status FROM public.inventory_reservations
        WHERE order_item_id = %s AND order_id = %s AND store_id = %s
          AND status IN ('reserved', 'committed')
        LIMIT 1
        """,
        (order_item_id, order_id, store_id),
    ).fetchone()
    if resv is None:
        raise StoreOpsError("لا يوجد حجز نشط لهذا الصنف.")

    batches = conn.execute(
        """
        SELECT id, on_hand_qty, expires_at, verification_status, unit_cost_egp, received_at
        FROM public.store_inventory_batches
        WHERE store_id = %s AND store_offer_id = %s AND on_hand_qty > 0
        ORDER BY expires_at ASC NULLS LAST, received_at ASC, id ASC
        FOR UPDATE
        """,
        (store_id, item["store_offer_id"]),
    ).fetchall()

    allocations: list[tuple[UUID, int, Decimal]] = []
    if not enable_fefo and not batches:
        offer_cost_row = conn.execute(
            "SELECT cost_price_egp FROM public.store_offers WHERE id = %s AND store_id = %s",
            (item["store_offer_id"], store_id),
        ).fetchone()
        weighted_cost = Decimal(str(offer_cost_row["cost_price_egp"])).quantize(_MONEY_QUANT)
    elif not enable_fefo:
        try:
            allocations, weighted_cost = plan_split_batch_fefo(batches, remaining_to_allocate)
        except StoreOpsError:
            offer_cost_row = conn.execute(
                "SELECT cost_price_egp FROM public.store_offers WHERE id = %s AND store_id = %s",
                (item["store_offer_id"], store_id),
            ).fetchone()
            weighted_cost = Decimal(str(offer_cost_row["cost_price_egp"])).quantize(_MONEY_QUANT)
            allocations = []
    else:
        allocations, weighted_cost = plan_split_batch_fefo(batches, remaining_to_allocate)

    for batch_id, take_qty, batch_unit_cost in allocations:
        conn.execute(
            """
            INSERT INTO public.order_item_batch_allocations (
                store_id, store_offer_id, order_id, order_item_id,
                reservation_id, store_inventory_batch_id, qty, batch_unit_cost_egp, allocated_by
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                store_id,
                item["store_offer_id"],
                order_id,
                order_item_id,
                resv["id"],
                batch_id,
                take_qty,
                batch_unit_cost,
                actor_user_id,
            ),
        )
        conn.execute(
            """
            UPDATE public.store_inventory_batches
            SET on_hand_qty = on_hand_qty - %s
            WHERE id = %s AND store_id = %s AND on_hand_qty >= %s
            """,
            (take_qty, batch_id, store_id, take_qty),
        )

    new_picked = already_picked + remaining_to_allocate
    conn.execute(
        """
        UPDATE public.order_items
        SET picked_qty = %s, unit_cost_egp = %s
        WHERE id = %s
        """,
        (new_picked, weighted_cost, order_item_id),
    )

    if new_picked >= int(item["qty"]):
        if resv["status"] == "reserved":
            conn.execute(
                "UPDATE public.inventory_reservations SET status = 'committed' WHERE id = %s",
                (resv["id"],),
            )
        conn.execute(
            """
            UPDATE public.store_offers
            SET on_hand_qty = greatest(0, on_hand_qty - %s),
                reserved_qty = greatest(0, reserved_qty - %s)
            WHERE id = %s AND store_id = %s
            """,
            (remaining_to_allocate, remaining_to_allocate, item["store_offer_id"], store_id),
        )
    else:
        conn.execute(
            "UPDATE public.store_offers SET on_hand_qty = greatest(0, on_hand_qty - %s) WHERE id = %s AND store_id = %s",
            (remaining_to_allocate, item["store_offer_id"], store_id),
        )

    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=role,
        action="order_item.fefo_allocated" if allocations else "order_item.simple_allocated",
        entity_type="order_item",
        entity_id=order_item_id,
        after_json={
            "picked_qty": new_picked,
            "batches": [
                {"batch_id": str(b), "qty": q, "unit_cost_egp": str(c)}
                for b, q, c in allocations
            ],
        },
    )
    return {
        "order_item_id": str(order_item_id),
        "picked_qty": new_picked,
        "weighted_unit_cost_egp": str(weighted_cost),
        "allocations_count": len(allocations),
    }


def complete_order_packing(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    order_id: UUID,
) -> dict[str, Any]:
    """Freeze order financial & cost snapshots by transitioning picking -> packed."""
    role = _actor_role_for_store(conn, store_id, actor_user_id)
    if role not in ("picker_packer", "store_admin"):
        raise StoreOpsForbiddenError("Active picker or store admin role required")

    order = conn.execute(
        "SELECT id, status FROM public.orders WHERE id = %s AND store_id = %s FOR UPDATE",
        (order_id, store_id),
    ).fetchone()
    if order is None:
        raise StoreOpsNotFoundError(f"Order not found: {order_id}")
    if order["status"] != "picking":
        raise StoreOpsError("Order must be in picking status to pack")

    pending_items = conn.execute(
        """
        SELECT count(*) AS cnt
        FROM public.order_items
        WHERE order_id = %s
          AND substitution_status <> 'replaced'
          AND (picked_qty < qty OR substitution_status = 'proposed')
        """,
        (order_id,),
    ).fetchone()
    if int(pending_items["cnt"]) > 0:
        raise StoreOpsError(
            "لا يمكن إغلاق التغليف قبل تحضير كل الأصناف الفعالة وحسم أي بدائل مقترحة."
        )

    conn.execute(
        "UPDATE public.orders SET status = 'packed' WHERE id = %s AND store_id = %s",
        (order_id, store_id),
    )
    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=role,
        action="order.packed",
        entity_type="order",
        entity_id=order_id,
        before_json={"status": "picking"},
        after_json={"status": "packed"},
    )
    log_transaction_event(
        conn,
        event_type="order.packed",
        user_id=actor_user_id,
        store_id=store_id,
        order_id=order_id,
        details={"status": "packed"},
    )
    return {"order_id": str(order_id), "status": "packed"}


def find_safe_substitutes(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    order_id: UUID,
    order_item_id: UUID,
) -> list[SafeSubstituteCandidateOut]:
    """5-step deterministic safe substitute finder (Fail-Closed Dual-Level Allergens)."""
    role = _actor_role_for_store(conn, store_id, actor_user_id)
    if role not in ("picker_packer", "store_admin"):
        raise StoreOpsForbiddenError("Active picker or store admin role required")

    order_item = conn.execute(
        """
        SELECT
            oi.id, oi.order_id, oi.store_offer_id, oi.product_id, oi.qty, oi.unit_price_egp,
            o.household_id, p.category
        FROM public.order_items oi
        JOIN public.orders o ON o.id = oi.order_id
        JOIN public.products p ON p.id = oi.product_id
        WHERE oi.id = %s AND oi.order_id = %s AND o.store_id = %s
        LIMIT 1
        """,
        (order_item_id, order_id, store_id),
    ).fetchone()
    if order_item is None:
        raise StoreOpsNotFoundError("Order item not found")

    constraints = conn.execute(
        """
        SELECT constraint_type, allergen_code
        FROM public.user_dietary_constraints
        WHERE household_id = %s AND constraint_type = 'allergen' AND allergen_code IS NOT NULL
        """,
        (order_item["household_id"],),
    ).fetchall()
    active_allergens = sorted({r["allergen_code"] for r in constraints})

    candidates = conn.execute(
        """
        SELECT
            so.store_offer_id, so.product_id, p.name_ar, p.name_en,
            p.barcode, p.image_url, p.category,
            ROUND(so.price_egp * (100 - so.markdown_pct) / 100, 2) AS sell_price_egp,
            so.sellable_qty
        FROM public.v_public_store_offers so
        JOIN public.products p ON p.id = so.product_id
        WHERE so.store_id = %s
          AND so.store_offer_id <> %s
          AND so.is_available = true
          AND so.sellable_qty >= %s
        ORDER BY (lower(p.category) = lower(%s)) DESC, sell_price_egp ASC
        LIMIT 40
        """,
        (store_id, order_item["store_offer_id"], int(order_item["qty"]), order_item["category"]),
    ).fetchall()

    if not candidates:
        return []

    cand_product_ids = [c["product_id"] for c in candidates]
    prod_allergen_map: dict[tuple[UUID, str], AllergenDeclaration] = {}
    if active_allergens:
        pa_rows = conn.execute(
            """
            SELECT product_id, allergen_code, status
            FROM public.product_allergens
            WHERE product_id = ANY(%s) AND allergen_code = ANY(%s)
            """,
            (cand_product_ids, active_allergens),
        ).fetchall()
        for r in pa_rows:
            prod_allergen_map[(r["product_id"], r["allergen_code"])] = r["status"]

    orig_price = Decimal(str(order_item["unit_price_egp"])).quantize(_MONEY_QUANT)
    safe_results: list[SafeSubstituteCandidateOut] = []
    for c in candidates:
        worst_state = "SAFE_VERIFIED"
        if active_allergens:
            for code in active_allergens:
                p_decl = prod_allergen_map.get((c["product_id"], code))
                pair_state = classify_allergen_pair(
                    ingredient_status=None,
                    product_status=p_decl,
                    has_verified_ingredient_match=False,
                )
                if pair_state != "SAFE_VERIFIED":
                    worst_state = pair_state
                    break
        if worst_state != "SAFE_VERIFIED":
            continue

        sell_price = Decimal(str(c["sell_price_egp"])).quantize(_MONEY_QUANT)
        diff = compute_substitution_price_diff(
            original_unit_price_egp=orig_price,
            candidate_sell_price_egp=sell_price,
        )
        safe_results.append(
            SafeSubstituteCandidateOut(
                store_offer_id=c["store_offer_id"],
                product_id=c["product_id"],
                name_ar=c["name_ar"],
                name_en=c.get("name_en"),
                barcode=c.get("barcode"),
                image_url=c.get("image_url"),
                sell_price_egp=sell_price,
                price_diff_egp=diff,
                sellable_qty=int(c["sellable_qty"]),
                allergen_state="SAFE_VERIFIED",
            )
        )
        if len(safe_results) >= 10:
            break
    return safe_results


def propose_item_substitution(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    order_id: UUID,
    order_item_id: UUID,
    payload: SubstitutionProposeRequest,
) -> dict[str, Any]:
    """Propose a validated safe replacement; waits for explicit customer approval."""
    role = _actor_role_for_store(conn, store_id, actor_user_id)
    if role not in ("picker_packer", "store_admin"):
        raise StoreOpsForbiddenError("Active picker or store admin role required")

    candidates = find_safe_substitutes(
        conn,
        store_id=store_id,
        actor_user_id=actor_user_id,
        order_id=order_id,
        order_item_id=order_item_id,
    )
    chosen = next(
        (c for c in candidates if c.store_offer_id == payload.substitute_offer_id),
        None,
    )
    if chosen is None:
        raise StoreOpsError(
            "البديل المختار غير متوفر أو لم يجتز فحص أمان الحساسية الصارم للأسرة."
        )

    conn.execute(
        """
        UPDATE public.order_items
        SET substitution_status = 'proposed',
            proposed_substitute_offer_id = %s,
            proposed_substitute_price_egp = %s,
            substitution_price_diff_egp = %s,
            substitution_reason = %s
        WHERE id = %s AND order_id = %s
        """,
        (
            chosen.store_offer_id,
            chosen.sell_price_egp,
            chosen.price_diff_egp,
            payload.reason.strip(),
            order_item_id,
            order_id,
        ),
    )
    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=role,
        action="substitution.proposed",
        entity_type="order_item",
        entity_id=order_item_id,
        after_json={
            "substitute_offer_id": str(chosen.store_offer_id),
            "price_diff_egp": str(chosen.price_diff_egp),
            "reason": payload.reason.strip(),
        },
    )
    return {
        "order_item_id": str(order_item_id),
        "substitution_status": "proposed",
        "price_diff_egp": str(chosen.price_diff_egp),
    }


def respond_to_substitution(
    conn: Any,
    *,
    household_id: UUID,
    customer_user_id: UUID,
    order_id: UUID,
    order_item_id: UUID,
    decision: str,
) -> dict[str, Any]:
    """Customer explicitly approves (replace + append) or rejects a proposed substitute."""
    row = conn.execute(
        """
        SELECT
            oi.id, oi.order_id, oi.store_offer_id, oi.product_id, oi.qty,
            oi.substitution_status, oi.proposed_substitute_offer_id,
            oi.proposed_substitute_price_egp,
            o.store_id, o.customer_id, o.household_id, o.status AS order_status
        FROM public.order_items oi
        JOIN public.orders o ON o.id = oi.order_id
        WHERE oi.id = %s AND oi.order_id = %s AND o.household_id = %s
        FOR UPDATE OF oi
        """,
        (order_item_id, order_id, household_id),
    ).fetchone()
    if row is None:
        raise StoreOpsNotFoundError("Order item not found")
    if row["customer_id"] != customer_user_id:
        raise StoreOpsForbiddenError("Only the order owner may approve or reject substitutions")
    if row["order_status"] != "picking":
        raise StoreOpsError("Substitutions can only be decided while the order is being picked")
    if row["substitution_status"] != "proposed" or row["proposed_substitute_offer_id"] is None:
        raise StoreOpsError("No pending substitution proposal on this item")

    if decision == "reject":
        conn.execute(
            """
            UPDATE public.order_items
            SET substitution_status = 'rejected',
                proposed_substitute_offer_id = NULL,
                proposed_substitute_price_egp = NULL,
                substitution_price_diff_egp = NULL
            WHERE id = %s
            """,
            (order_item_id,),
        )
        return {"order_item_id": str(order_item_id), "substitution_status": "rejected"}

    # Approve: mark original row `replaced`, release its reservation, append fresh substitute row + hold
    sub_offer = conn.execute(
        """
        SELECT id, product_id, price_egp, cost_price_egp, markdown_pct, on_hand_qty, reserved_qty
        FROM public.store_offers
        WHERE id = %s AND store_id = %s AND is_active
        FOR UPDATE
        """,
        (row["proposed_substitute_offer_id"], row["store_id"]),
    ).fetchone()
    if sub_offer is None or (int(sub_offer["on_hand_qty"]) - int(sub_offer["reserved_qty"])) < int(row["qty"]):
        raise StoreOpsError("البديل لم يعد متوفرًا بالكمية المطلوبة.")

    conn.execute(
        """
        UPDATE public.order_items
        SET substitution_status = 'replaced',
            substitution_approved_by = %s,
            substitution_approved_at = now()
        WHERE id = %s
        """,
        (customer_user_id, order_item_id),
    )

    old_resv = conn.execute(
        """
        SELECT id, qty, store_offer_id FROM public.inventory_reservations
        WHERE order_item_id = %s AND status = 'reserved'
        LIMIT 1
        """,
        (order_item_id,),
    ).fetchone()
    if old_resv is not None:
        conn.execute(
            "UPDATE public.inventory_reservations SET status = 'released' WHERE id = %s",
            (old_resv["id"],),
        )
        conn.execute(
            "UPDATE public.store_offers SET reserved_qty = greatest(0, reserved_qty - %s) WHERE id = %s",
            (int(old_resv["qty"]), old_resv["store_offer_id"]),
        )

    sub_price = Decimal(str(row["proposed_substitute_price_egp"])).quantize(_MONEY_QUANT)
    sub_cost = Decimal(str(sub_offer["cost_price_egp"])).quantize(_MONEY_QUANT)
    new_item = conn.execute(
        """
        INSERT INTO public.order_items (
            order_id, store_offer_id, product_id, qty, picked_qty,
            unit_price_egp, item_discount_egp, unit_cost_egp,
            substitution_status, substituted_from_product_id,
            substitution_approved_by, substitution_approved_at
        )
        VALUES (%s, %s, %s, %s, 0, %s, 0, %s, 'approved', %s, %s, now())
        RETURNING id
        """,
        (
            order_id,
            sub_offer["id"],
            sub_offer["product_id"],
            int(row["qty"]),
            sub_price,
            sub_cost,
            row["product_id"],
            customer_user_id,
        ),
    ).fetchone()
    conn.execute(
        """
        UPDATE public.store_offers
        SET reserved_qty = reserved_qty + %s
        WHERE id = %s
        """,
        (int(row["qty"]), sub_offer["id"]),
    )
    conn.execute(
        """
        INSERT INTO public.inventory_reservations (
            store_id, store_offer_id, order_id, order_item_id, qty
        )
        VALUES (%s, %s, %s, %s, %s)
        """,
        (row["store_id"], sub_offer["id"], order_id, new_item["id"], int(row["qty"])),
    )
    _write_audit(
        conn,
        store_id=row["store_id"],
        actor_id=customer_user_id,
        actor_role="customer",
        action="substitution.approved",
        entity_type="order_item",
        entity_id=order_item_id,
        after_json={"new_order_item_id": str(new_item["id"])},
    )
    return {
        "order_item_id": str(order_item_id),
        "new_order_item_id": str(new_item["id"]),
        "substitution_status": "approved",
    }


def log_store_waste(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    payload: WasteLogCreate,
) -> WasteLogOut:
    """Append an immutable shrinkage entry and decrement batch/offer on-hand stock."""
    role = _actor_role_for_store(conn, store_id, actor_user_id)
    if role not in ("picker_packer", "store_admin"):
        raise StoreOpsForbiddenError("Active picker or store admin role required")

    offer = conn.execute(
        """
        SELECT so.id, so.cost_price_egp, so.on_hand_qty, so.reserved_qty, p.name_ar, p.name_en
        FROM public.store_offers so
        JOIN public.products p ON p.id = so.product_id
        WHERE so.id = %s AND so.store_id = %s
        FOR UPDATE OF so
        """,
        (payload.store_offer_id, store_id),
    ).fetchone()
    if offer is None:
        raise StoreOpsNotFoundError("Store offer not found")

    unit_cost = Decimal(str(offer["cost_price_egp"])).quantize(_MONEY_QUANT)
    if payload.batch_id is not None:
        batch = conn.execute(
            """
            SELECT id, on_hand_qty, unit_cost_egp
            FROM public.store_inventory_batches
            WHERE id = %s AND store_id = %s AND store_offer_id = %s
            FOR UPDATE
            """,
            (payload.batch_id, store_id, payload.store_offer_id),
        ).fetchone()
        if batch is None:
            raise StoreOpsNotFoundError("Batch not found")
        if int(batch["on_hand_qty"]) < payload.qty:
            raise StoreOpsError("الكمية التالفة أكبر من المتبقي في هذه الدفعة.")
        unit_cost = Decimal(str(batch["unit_cost_egp"])).quantize(_MONEY_QUANT)
        conn.execute(
            "UPDATE public.store_inventory_batches SET on_hand_qty = on_hand_qty - %s WHERE id = %s",
            (payload.qty, payload.batch_id),
        )

    new_on_hand = max(int(offer["reserved_qty"]), int(offer["on_hand_qty"]) - payload.qty)
    conn.execute(
        "UPDATE public.store_offers SET on_hand_qty = %s WHERE id = %s AND store_id = %s",
        (new_on_hand, payload.store_offer_id, store_id),
    )

    ins = conn.execute(
        """
        INSERT INTO public.waste_logs (
            store_id, store_offer_id, batch_id, qty, unit_cost_egp, reason, notes, logged_by
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id, store_id, store_offer_id, batch_id, order_id, qty,
                  unit_cost_egp, total_cost_egp, reason, notes, logged_by, logged_at
        """,
        (
            store_id,
            payload.store_offer_id,
            payload.batch_id,
            payload.qty,
            unit_cost,
            payload.reason,
            payload.notes,
            actor_user_id,
        ),
    ).fetchone()
    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=role,
        action="waste.logged",
        entity_type="waste_log",
        entity_id=ins["id"],
        after_json={"qty": payload.qty, "reason": payload.reason, "unit_cost_egp": str(unit_cost)},
    )
    return WasteLogOut(
        id=ins["id"],
        store_id=ins["store_id"],
        store_offer_id=ins["store_offer_id"],
        product_name_ar=offer["name_ar"],
        product_name_en=offer.get("name_en"),
        batch_id=ins.get("batch_id"),
        order_id=ins.get("order_id"),
        qty=int(ins["qty"]),
        unit_cost_egp=Decimal(str(ins["unit_cost_egp"])).quantize(_MONEY_QUANT),
        total_cost_egp=Decimal(str(ins["total_cost_egp"])).quantize(_MONEY_QUANT),
        reason=ins["reason"],
        notes=ins.get("notes"),
        logged_by=ins["logged_by"],
        logged_at=ins["logged_at"],
    )


def run_inventory_reconciliation(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
) -> ReconciliationReportOut:
    """Release expired prepaid holds and report offer-vs-batch quantity drift."""
    role = _actor_role_for_store(conn, store_id, actor_user_id)
    if role not in ("store_admin", "dispatch_manager", "picker_packer"):
        raise StoreOpsForbiddenError("Active store staff role required")

    expired = conn.execute(
        """
        SELECT id, store_offer_id, qty
        FROM public.inventory_reservations
        WHERE store_id = %s AND status = 'reserved'
          AND expires_at IS NOT NULL AND expires_at <= now()
        FOR UPDATE
        """,
        (store_id,),
    ).fetchall()

    released_qty = 0
    for row in expired:
        conn.execute(
            "UPDATE public.inventory_reservations SET status = 'expired' WHERE id = %s",
            (row["id"],),
        )
        conn.execute(
            "UPDATE public.store_offers SET reserved_qty = greatest(0, reserved_qty - %s) WHERE id = %s",
            (int(row["qty"]), row["store_offer_id"]),
        )
        released_qty += int(row["qty"])

    drift_rows = conn.execute(
        """
        SELECT
            so.id AS store_offer_id,
            p.name_ar,
            so.on_hand_qty,
            coalesce(sum(b.on_hand_qty), 0)::int AS batch_sum_qty
        FROM public.store_offers so
        JOIN public.products p ON p.id = so.product_id
        LEFT JOIN public.store_inventory_batches b
          ON b.store_offer_id = so.id AND b.store_id = so.store_id
        WHERE so.store_id = %s
        GROUP BY so.id, p.name_ar, so.on_hand_qty
        HAVING so.on_hand_qty <> coalesce(sum(b.on_hand_qty), 0)::int
        """,
        (store_id,),
    ).fetchall()
    drifted = [
        {
            "store_offer_id": str(r["store_offer_id"]),
            "name_ar": r["name_ar"],
            "on_hand_qty": int(r["on_hand_qty"]),
            "batch_sum_qty": int(r["batch_sum_qty"]),
        }
        for r in drift_rows
    ]
    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=role,
        action="inventory.reconciled",
        entity_type="store",
        entity_id=store_id,
        after_json={
            "expired_reservations_released": len(expired),
            "released_qty_total": released_qty,
            "offer_drift_count": len(drifted),
        },
    )
    return ReconciliationReportOut(
        expired_reservations_released=len(expired),
        released_qty_total=released_qty,
        offer_drift_count=len(drifted),
        drifted_offers=drifted,
    )
