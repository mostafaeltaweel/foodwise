"""MVP 1D Logistics, Dispatch Tower, Driver PWA, 4-Layer GPS, OTP PoD & COD Custody."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import hmac
import secrets
from typing import Any
from urllib.parse import quote_plus
from uuid import UUID

from app.schemas import (
    AssignDriverRequest,
    CodCustodyOut,
    CompleteDeliveryRequest,
    CustomerOtpRefreshOut,
    CustomerTrackingOut,
    DispatchBoardOrderOut,
    DispatchBoardOut,
    DispatchDriverOut,
    DriverAssignmentOut,
    DriverPingCreate,
    DriverPingOut,
    FailDeliveryRequest,
    OrderSlaOut,
    SettleCodRequest,
)
from app.services.crm import send_notification, trigger_post_delivery_automations
from app.services.observability import log_transaction_event
from app.services.store_ops import (
    StoreOpsError,
    StoreOpsForbiddenError,
    StoreOpsNotFoundError,
    _write_audit,
)

_QUANT = Decimal("0.01")
_OTP_TTL_MINUTES = 5
_OTP_MAX_ATTEMPTS = 3
_PING_THROTTLE_SECONDS = 20
_CAIRO_DEFAULT_LAT = Decimal("30.044400")
_CAIRO_DEFAULT_LNG = Decimal("31.235700")
_DELIVERY_FAILURE_LABELS = {
    "customer_unreachable": "العميل لم يرد على الهاتف",
    "wrong_address": "العنوان غير دقيق / غير واضح",
    "customer_refused": "العميل رفض استلام الطلب",
    "cash_unavailable": "قيمة الدفع غير متوفرة لدى العميل",
    "damaged_in_transit": "تلف أثناء النقل",
    "other": "سبب تشغيلي آخر",
}


# ---------------------------------------------------------------------------
# Pure Deterministic Helpers (Zero LLM Math, Constant-Time OTP)
# ---------------------------------------------------------------------------
def generate_4digit_otp() -> str:
    """Cryptographically random zero-padded 4-digit OTP."""
    return f"{secrets.randbelow(10000):04d}"


def hash_delivery_otp(order_id: UUID, otp_code: str, salt: str | None = None) -> str:
    """Store salted SHA-256 HMAC bound to single order_id (`v1$<salt>$<hex>`)."""
    use_salt = salt or secrets.token_hex(8)
    msg = f"{order_id}:{use_salt}:{otp_code.strip()}".encode("utf-8")
    digest = hashlib.sha256(msg).hexdigest()
    return f"v1${use_salt}${digest}"


def verify_delivery_otp(order_id: UUID, otp_code: str, stored_hash: str | None) -> bool:
    """Constant-time verification against `v1$<salt>$<hex>`."""
    if not stored_hash or not otp_code or not otp_code.strip().isdigit():
        return False
    parts = stored_hash.split("$")
    if len(parts) != 3 or parts[0] != "v1":
        return False
    salt, expected = parts[1], parts[2]
    computed = hash_delivery_otp(order_id, otp_code.strip(), salt=salt).split("$")[2]
    return hmac.compare_digest(computed, expected)


def _to_decimal_or_none(val: Any) -> Decimal | None:
    if val is None or val == "":
        return None
    try:
        return Decimal(str(val))
    except Exception:
        return None


def build_google_maps_url(
    lat: Decimal | None,
    lng: Decimal | None,
    district: str | None = None,
    street: str | None = None,
) -> str:
    """Free 1-click Google Maps navigation deep link."""
    if lat is not None and lng is not None:
        return f"https://www.google.com/maps/dir/?api=1&destination={lat},{lng}"
    query = " ".join(p.strip() for p in (street or "", district or "", "Cairo, Egypt") if p and p.strip())
    return f"https://www.google.com/maps/search/?api=1&query={quote_plus(query)}"


def compute_order_sla(
    *,
    created_at: datetime,
    confirmed_at: datetime | None,
    packed_at: datetime | None,
    dispatched_at: datetime | None,
    delivered_at: datetime | None,
    status: str,
    sla_pick_minutes: int,
    sla_delivery_minutes: int,
    now: datetime | None = None,
) -> OrderSlaOut:
    """Pure APT (pick) & ADT (delivery) SLA timer + breach evaluation."""
    ref = now or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)

    def _aware(dt: datetime | None) -> datetime | None:
        if dt is None:
            return None
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)

    c_at = _aware(confirmed_at) or _aware(created_at) or ref
    p_at = _aware(packed_at)
    d_at = _aware(dispatched_at)
    del_at = _aware(delivered_at)

    apt_end = p_at or (ref if status in ("pending", "confirmed", "picking") else None)
    apt_minutes = max(0, int((apt_end - c_at).total_seconds() // 60)) if apt_end else None

    adt_end = del_at or (ref if status in ("out_for_delivery", "delivery_failed") else None)
    adt_start = d_at or p_at
    adt_minutes = (
        max(0, int((adt_end - adt_start).total_seconds() // 60))
        if (adt_end and adt_start)
        else None
    )

    pick_breached = apt_minutes is not None and apt_minutes > sla_pick_minutes
    delivery_breached = adt_minutes is not None and adt_minutes > sla_delivery_minutes

    if status in ("delivered", "cancelled"):
        sla_state = "breached" if (pick_breached or delivery_breached) else "completed"
    elif pick_breached or delivery_breached:
        sla_state = "breached"
    elif (
        (apt_minutes is not None and apt_minutes >= max(1, int(sla_pick_minutes * 0.75)))
        or (adt_minutes is not None and adt_minutes >= max(1, int(sla_delivery_minutes * 0.75)))
    ):
        sla_state = "warning"
    else:
        sla_state = "on_track"

    return OrderSlaOut(
        apt_minutes=apt_minutes,
        adt_minutes=adt_minutes,
        sla_pick_minutes=sla_pick_minutes,
        sla_delivery_minutes=sla_delivery_minutes,
        pick_breached=pick_breached,
        delivery_breached=delivery_breached,
        sla_state=sla_state,
    )


def compute_cod_settlement(
    expected_egp: Decimal,
    collected_egp: Decimal,
    settled_egp: Decimal,
) -> tuple[Decimal, str]:
    """Pure `Decimal` shortage & status computation for COD cash custody."""
    exp = expected_egp.quantize(_QUANT, rounding=ROUND_HALF_UP)
    col = collected_egp.quantize(_QUANT, rounding=ROUND_HALF_UP)
    stl = settled_egp.quantize(_QUANT, rounding=ROUND_HALF_UP)
    shortage = max(Decimal("0.00"), col - stl).quantize(_QUANT, rounding=ROUND_HALF_UP)
    if stl >= col and col >= exp:
        return Decimal("0.00"), "settled"
    if stl >= col and col > Decimal("0.00"):
        return Decimal("0.00"), "settled"
    if stl > Decimal("0.00") and shortage > Decimal("0.00"):
        return shortage, "shortage_open"
    if col > Decimal("0.00"):
        return shortage, "collected_by_driver"
    return Decimal("0.00"), "pending_collection"


def _get_store_sla_config(conn: Any, store_id: UUID) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT s.id, s.name_ar, s.lat, s.lng,
               coalesce(ss.sla_pick_minutes, 10) AS sla_pick_minutes,
               coalesce(ss.sla_delivery_minutes, 30) AS sla_delivery_minutes,
               coalesce(ss.default_driver_trip_cost_egp, 15.00) AS default_driver_trip_cost_egp
        FROM public.stores s
        LEFT JOIN public.store_settings ss ON ss.store_id = s.id
        WHERE s.id = %s
        LIMIT 1
        """,
        (store_id,),
    ).fetchone()
    if row is None:
        raise StoreOpsNotFoundError("Store not found")
    return dict(row)


# ---------------------------------------------------------------------------
# Dispatch Tower Operations (/dispatch)
# ---------------------------------------------------------------------------
def list_store_drivers(conn: Any, *, store_id: UUID) -> list[DispatchDriverOut]:
    rows = conn.execute(
        """
        SELECT
            sm.user_id,
            coalesce(p.full_name, '') AS full_name,
            p.phone,
            sm.role_template,
            (
                SELECT count(*) FROM public.delivery_assignments da
                WHERE da.store_id = sm.store_id
                  AND da.driver_id = sm.user_id
                  AND da.status IN ('assigned', 'en_route', 'arrived_at_door')
            ) AS active_assignments_count,
            coalesce((
                SELECT sum(c.expected_cod_egp - c.settled_egp)
                FROM public.driver_cash_custody c
                WHERE c.store_id = sm.store_id
                  AND c.driver_id = sm.user_id
                  AND c.status <> 'settled'
            ), 0)::numeric(12,2) AS open_cod_egp,
            lp.lat AS last_lat,
            lp.lng AS last_lng,
            lp.recorded_at AS last_ping_at
        FROM public.staff_memberships sm
        LEFT JOIN public.profiles p ON p.id = sm.user_id
        LEFT JOIN LATERAL (
            SELECT dp.lat, dp.lng, dp.recorded_at
            FROM public.driver_location_pings dp
            WHERE dp.store_id = sm.store_id AND dp.driver_id = sm.user_id AND dp.expires_at > now()
            ORDER BY dp.recorded_at DESC
            LIMIT 1
        ) lp ON true
        WHERE sm.store_id = %s
          AND sm.is_active = true
          AND sm.role_template IN ('delivery_driver', 'dispatch_manager', 'store_admin')
        ORDER BY sm.role_template = 'delivery_driver' DESC, active_assignments_count ASC, full_name ASC
        """,
        (store_id,),
    ).fetchall()
    return [DispatchDriverOut.model_validate(r) for r in rows]


def get_dispatch_board(conn: Any, *, store_id: UUID) -> DispatchBoardOut:
    cfg = _get_store_sla_config(conn, store_id)
    drivers = list_store_drivers(conn, store_id=store_id)
    sla_pick = int(cfg["sla_pick_minutes"])
    sla_del = int(cfg["sla_delivery_minutes"])

    order_rows = conn.execute(
        """
        SELECT
            o.id, o.order_number, o.store_id, o.status, o.payment_method,
            o.payable_total_egp, o.address_snapshot_json,
            o.confirmed_at, o.packed_at, o.dispatched_at, o.arrived_at_door_at,
            o.delivered_at, o.delivery_failed_at, o.delivery_failure_reason,
            o.driver_name, o.driver_phone, o.created_at,
            da.id AS assignment_id,
            da.driver_id,
            da.status AS assignment_status,
            lp.lat AS last_driver_lat,
            lp.lng AS last_driver_lng,
            lp.recorded_at AS last_driver_ping_at
        FROM public.orders o
        LEFT JOIN LATERAL (
            SELECT a.id, a.driver_id, a.status
            FROM public.delivery_assignments a
            WHERE a.order_id = o.id AND a.status <> 'reassigned'
            ORDER BY a.created_at DESC
            LIMIT 1
        ) da ON true
        LEFT JOIN LATERAL (
            SELECT dp.lat, dp.lng, dp.recorded_at
            FROM public.driver_location_pings dp
            WHERE dp.order_id = o.id
              AND da.status = 'en_route'
              AND o.status = 'out_for_delivery'
              AND dp.expires_at > now()
            ORDER BY dp.recorded_at DESC
            LIMIT 1
        ) lp ON true
        WHERE o.store_id = %s
          AND o.status IN ('packed', 'out_for_delivery', 'delivered', 'delivery_failed')
        ORDER BY
            CASE o.status
                WHEN 'delivery_failed' THEN 1
                WHEN 'packed' THEN 2
                WHEN 'out_for_delivery' THEN 3
                ELSE 4
            END,
            o.created_at DESC
        LIMIT 80
        """,
        (store_id,),
    ).fetchall()

    now = datetime.now(timezone.utc)
    orders_out: list[DispatchBoardOrderOut] = []
    breach_count = 0
    for r in order_rows:
        addr = r.get("address_snapshot_json") or {}
        sla = compute_order_sla(
            created_at=r["created_at"],
            confirmed_at=r.get("confirmed_at"),
            packed_at=r.get("packed_at"),
            dispatched_at=r.get("dispatched_at"),
            delivered_at=r.get("delivered_at"),
            status=r["status"],
            sla_pick_minutes=sla_pick,
            sla_delivery_minutes=sla_del,
            now=now,
        )
        if sla.sla_state == "breached" and r["status"] in ("packed", "out_for_delivery", "delivery_failed"):
            breach_count += 1
        orders_out.append(
            DispatchBoardOrderOut(
                id=r["id"],
                order_number=r["order_number"],
                store_id=r["store_id"],
                status=r["status"],
                payment_method=r["payment_method"],
                payable_total_egp=r["payable_total_egp"],
                district=addr.get("district"),
                street=addr.get("street"),
                building=addr.get("building"),
                phone=addr.get("phone"),
                customer_lat=_to_decimal_or_none(addr.get("lat")),
                customer_lng=_to_decimal_or_none(addr.get("lng")),
                packed_at=r.get("packed_at"),
                dispatched_at=r.get("dispatched_at"),
                arrived_at_door_at=r.get("arrived_at_door_at"),
                delivered_at=r.get("delivered_at"),
                delivery_failed_at=r.get("delivery_failed_at"),
                delivery_failure_reason=r.get("delivery_failure_reason"),
                driver_id=r.get("driver_id"),
                driver_name=r.get("driver_name"),
                driver_phone=r.get("driver_phone"),
                assignment_id=r.get("assignment_id"),
                assignment_status=r.get("assignment_status"),
                last_driver_lat=r.get("last_driver_lat"),
                last_driver_lng=r.get("last_driver_lng"),
                last_driver_ping_at=r.get("last_driver_ping_at"),
                sla=sla,
                created_at=r["created_at"],
            )
        )

    cod_row = conn.execute(
        """
        SELECT coalesce(sum(expected_cod_egp - settled_egp), 0)::numeric(12,2) AS total_open
        FROM public.driver_cash_custody
        WHERE store_id = %s AND status <> 'settled'
        """,
        (store_id,),
    ).fetchone()

    return DispatchBoardOut(
        store_id=store_id,
        store_name_ar=cfg["name_ar"],
        store_lat=cfg.get("lat") if cfg.get("lat") is not None else _CAIRO_DEFAULT_LAT,
        store_lng=cfg.get("lng") if cfg.get("lng") is not None else _CAIRO_DEFAULT_LNG,
        sla_pick_minutes=sla_pick,
        sla_delivery_minutes=sla_del,
        open_cod_total_egp=(cod_row["total_open"] if cod_row else Decimal("0.00")),
        sla_breach_count=breach_count,
        drivers=drivers,
        orders=orders_out,
    )


def assign_driver_to_order(
    conn: Any,
    *,
    store_id: UUID,
    order_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    payload: AssignDriverRequest,
) -> dict[str, Any]:
    order = conn.execute(
        """
        SELECT id, order_number, status, household_id, customer_id, payment_method, payable_total_egp
        FROM public.orders
        WHERE id = %s AND store_id = %s
        FOR UPDATE
        """,
        (order_id, store_id),
    ).fetchone()
    if order is None:
        raise StoreOpsNotFoundError("Order not found")
    if order["status"] not in ("packed", "out_for_delivery", "delivery_failed"):
        raise StoreOpsError("Only packed, out-for-delivery, or failed orders can be assigned to a driver.")

    drv = conn.execute(
        """
        SELECT sm.user_id, coalesce(p.full_name, '') AS full_name, p.phone
        FROM public.staff_memberships sm
        LEFT JOIN public.profiles p ON p.id = sm.user_id
        WHERE sm.store_id = %s AND sm.user_id = %s AND sm.is_active = true
        LIMIT 1
        """,
        (store_id, payload.driver_id),
    ).fetchone()
    if drv is None:
        raise StoreOpsNotFoundError("Selected driver is not an active staff member of this store.")

    conn.execute(
        """
        UPDATE public.delivery_assignments
        SET status = 'reassigned', updated_at = now()
        WHERE order_id = %s AND status IN ('assigned', 'en_route', 'arrived_at_door')
        """,
        (order_id,),
    )

    new_status = "en_route" if payload.dispatch_now else "assigned"
    en_route_ts = datetime.now(timezone.utc) if payload.dispatch_now else None
    da_row = conn.execute(
        """
        INSERT INTO public.delivery_assignments (
            store_id, order_id, driver_id, assigned_by, status, en_route_at, notes
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        RETURNING id, status
        """,
        (store_id, order_id, payload.driver_id, actor_user_id, new_status, en_route_ts, payload.notes),
    ).fetchone()

    driver_name = drv["full_name"] or "مندوب فود وايز"
    driver_phone = drv["phone"]
    target_order_status = "out_for_delivery" if payload.dispatch_now else order["status"]
    conn.execute(
        """
        UPDATE public.orders
        SET status = %s,
            driver_name = %s,
            driver_phone = %s
        WHERE id = %s AND store_id = %s
        """,
        (target_order_status, driver_name, driver_phone, order_id, store_id),
    )

    if order["payment_method"] == "cod":
        conn.execute(
            """
            INSERT INTO public.driver_cash_custody (
                store_id, order_id, assignment_id, driver_id, expected_cod_egp, status
            )
            VALUES (%s, %s, %s, %s, %s, 'pending_collection')
            ON CONFLICT (order_id) DO UPDATE
              SET driver_id = EXCLUDED.driver_id,
                  assignment_id = EXCLUDED.assignment_id,
                  updated_at = now()
            WHERE public.driver_cash_custody.status = 'pending_collection'
            """,
            (store_id, order_id, da_row["id"], payload.driver_id, order["payable_total_egp"]),
        )

    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=actor_role,
        action="delivery.assigned",
        entity_type="delivery_assignment",
        entity_id=da_row["id"],
        after_json={
            "order_id": str(order_id),
            "driver_id": str(payload.driver_id),
            "driver_name": driver_name,
            "dispatch_now": payload.dispatch_now,
        },
    )
    send_notification(
        conn,
        user_id=order["customer_id"],
        household_id=order["household_id"],
        store_id=store_id,
        order_id=order_id,
        notification_type="order_status",
        title=f"المندوب في طريقه إليك — {order['order_number']}" if payload.dispatch_now else f"تم تعيين مندوب لطلبك {order['order_number']}",
        body=f"المندوب: {driver_name}" + (f" · {driver_phone}" if driver_phone else ""),
    )
    return {
        "assignment_id": str(da_row["id"]),
        "order_id": str(order_id),
        "status": da_row["status"],
        "order_status": target_order_status,
        "driver_name": driver_name,
    }


def list_cod_custody(
    conn: Any, *, store_id: UUID, status_filter: str | None = None
) -> list[CodCustodyOut]:
    params: list[Any] = [store_id]
    where_extra = ""
    if status_filter:
        where_extra = "AND c.status = %s"
        params.append(status_filter)
    rows = conn.execute(
        f"""
        SELECT c.id, c.store_id, c.order_id, o.order_number, c.assignment_id,
               c.driver_id, coalesce(p.full_name, '') AS driver_name,
               c.expected_cod_egp, c.collected_cod_egp, c.settled_egp,
               c.shortage_egp, c.status, c.collected_at, c.settled_at,
               c.notes, c.created_at
        FROM public.driver_cash_custody c
        JOIN public.orders o ON o.id = c.order_id
        LEFT JOIN public.profiles p ON p.id = c.driver_id
        WHERE c.store_id = %s {where_extra}
        ORDER BY c.status = 'settled' ASC, c.created_at DESC
        LIMIT 100
        """,
        tuple(params),
    ).fetchall()
    return [CodCustodyOut.model_validate(r) for r in rows]


def settle_cod_custody(
    conn: Any,
    *,
    store_id: UUID,
    custody_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    payload: SettleCodRequest,
) -> CodCustodyOut:
    row = conn.execute(
        """
        SELECT id, order_id, driver_id, expected_cod_egp, collected_cod_egp, settled_egp, status
        FROM public.driver_cash_custody
        WHERE id = %s AND store_id = %s
        FOR UPDATE
        """,
        (custody_id, store_id),
    ).fetchone()
    if row is None:
        raise StoreOpsNotFoundError("COD custody entry not found")
    if row["driver_id"] == actor_user_id and actor_role != "store_admin":
        raise StoreOpsForbiddenError(
            "Drivers cannot settle their own COD cash custody."
        )

    collected = row["collected_cod_egp"] if row["collected_cod_egp"] > Decimal("0.00") else row["expected_cod_egp"]
    shortage, new_status = compute_cod_settlement(
        row["expected_cod_egp"], collected, payload.settled_egp
    )
    conn.execute(
        """
        UPDATE public.driver_cash_custody
        SET collected_cod_egp = %s,
            settled_egp = %s,
            status = %s,
            settled_at = CASE WHEN %s = 'settled' THEN now() ELSE settled_at END,
            settled_by = %s,
            notes = coalesce(%s, notes),
            updated_at = now()
        WHERE id = %s
        """,
        (collected, payload.settled_egp, new_status, new_status, actor_user_id, payload.notes, custody_id),
    )
    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=actor_role,
        action="cod.settled",
        entity_type="driver_cash_custody",
        entity_id=custody_id,
        after_json={
            "expected": str(row["expected_cod_egp"]),
            "collected": str(collected),
            "settled": str(payload.settled_egp),
            "shortage": str(shortage),
            "status": new_status,
        },
    )
    updated = list_cod_custody(conn, store_id=store_id)
    for item in updated:
        if item.id == custody_id:
            return item
    raise StoreOpsNotFoundError("Updated COD custody entry not found")


def purge_expired_location_pings(conn: Any, *, store_id: UUID) -> dict[str, int]:
    deleted = conn.execute(
        """
        DELETE FROM public.driver_location_pings
        WHERE store_id = %s AND expires_at <= now()
        RETURNING id
        """,
        (store_id,),
    ).fetchall()
    return {"deleted": len(deleted)}


# ---------------------------------------------------------------------------
# Driver Mobile PWA Operations (/driver)
# ---------------------------------------------------------------------------
def _fetch_assignment_with_order(conn: Any, assignment_id: UUID) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT da.*, o.order_number, o.status AS order_status, o.payment_method,
               o.payable_total_egp, o.household_id, o.customer_id, o.address_snapshot_json
        FROM public.delivery_assignments da
        JOIN public.orders o ON o.id = da.order_id
        WHERE da.id = %s
        FOR UPDATE OF da
        """,
        (assignment_id,),
    ).fetchone()
    if row is None:
        raise StoreOpsNotFoundError("Delivery assignment not found")
    return dict(row)


def _assert_driver_or_manager(conn: Any, store_id: UUID, actor_id: UUID, driver_id: UUID) -> str:
    if actor_id == driver_id:
        return "delivery_driver"
    row = conn.execute(
        """
        SELECT role_template FROM public.staff_memberships
        WHERE store_id = %s AND user_id = %s AND is_active = true
        LIMIT 1
        """,
        (store_id, actor_id),
    ).fetchone()
    if row and row["role_template"] in ("dispatch_manager", "store_admin"):
        return str(row["role_template"])
    raise StoreOpsForbiddenError("Only the assigned driver or dispatch/admin staff may perform this action.")


def list_driver_assignments(conn: Any, *, driver_user_id: UUID) -> list[DriverAssignmentOut]:
    rows = conn.execute(
        """
        SELECT da.id, da.store_id, da.order_id, o.order_number, o.status AS order_status,
               o.payment_method, o.payable_total_egp, da.status, da.assigned_at,
               da.en_route_at, da.arrived_at_door_at, da.completed_at,
               da.otp_expires_at, da.otp_attempts, da.pod_method, da.failure_reason,
               o.address_snapshot_json,
               (SELECT count(*) FROM public.order_items oi WHERE oi.order_id = o.id AND oi.substitution_status <> 'replaced') AS items_count
        FROM public.delivery_assignments da
        JOIN public.orders o ON o.id = da.order_id
        WHERE da.driver_id = %s AND da.status <> 'reassigned'
        ORDER BY da.status IN ('assigned', 'en_route', 'arrived_at_door') DESC, da.assigned_at DESC
        LIMIT 30
        """,
        (driver_user_id,),
    ).fetchall()

    out: list[DriverAssignmentOut] = []
    for r in rows:
        addr = r.get("address_snapshot_json") or {}
        clat = _to_decimal_or_none(addr.get("lat"))
        clng = _to_decimal_or_none(addr.get("lng"))
        out.append(
            DriverAssignmentOut(
                id=r["id"],
                store_id=r["store_id"],
                order_id=r["order_id"],
                order_number=r["order_number"],
                order_status=r["order_status"],
                payment_method=r["payment_method"],
                payable_total_egp=r["payable_total_egp"],
                status=r["status"],
                assigned_at=r["assigned_at"],
                en_route_at=r.get("en_route_at"),
                arrived_at_door_at=r.get("arrived_at_door_at"),
                completed_at=r.get("completed_at"),
                otp_expires_at=r.get("otp_expires_at"),
                otp_attempts=int(r.get("otp_attempts") or 0),
                pod_method=r.get("pod_method"),
                failure_reason=r.get("failure_reason"),
                district=addr.get("district"),
                street=addr.get("street"),
                building=addr.get("building"),
                floor=addr.get("floor"),
                apartment=addr.get("apartment"),
                landmark=addr.get("landmark"),
                phone=addr.get("phone"),
                customer_lat=clat,
                customer_lng=clng,
                google_maps_url=build_google_maps_url(clat, clng, addr.get("district"), addr.get("street")),
                items_count=int(r.get("items_count") or 0),
            )
        )
    return out


def driver_start_route(conn: Any, *, assignment_id: UUID, actor_user_id: UUID) -> dict[str, Any]:
    da = _fetch_assignment_with_order(conn, assignment_id)
    _assert_driver_or_manager(conn, da["store_id"], actor_user_id, da["driver_id"])
    if da["status"] not in ("assigned", "en_route"):
        raise StoreOpsError("Route can only be started from assigned status.")

    conn.execute(
        "UPDATE public.delivery_assignments SET status = 'en_route', en_route_at = coalesce(en_route_at, now()), updated_at = now() WHERE id = %s",
        (assignment_id,),
    )
    if da["order_status"] in ("packed", "delivery_failed"):
        conn.execute(
            "UPDATE public.orders SET status = 'out_for_delivery' WHERE id = %s",
            (da["order_id"],),
        )
    return {"assignment_id": str(assignment_id), "status": "en_route", "order_status": "out_for_delivery"}


def driver_record_ping(
    conn: Any, *, assignment_id: UUID, actor_user_id: UUID, payload: DriverPingCreate
) -> DriverPingOut:
    da = _fetch_assignment_with_order(conn, assignment_id)
    if da["driver_id"] != actor_user_id:
        raise StoreOpsForbiddenError("Only the assigned driver may push GPS pings.")
    if da["status"] != "en_route" or da["order_status"] != "out_for_delivery":
        raise StoreOpsError("GPS tracking is only active while en route (stops at arrived_at_door).")

    last = conn.execute(
        """
        SELECT id, order_id, assignment_id, lat, lng, recorded_at, expires_at
        FROM public.driver_location_pings
        WHERE assignment_id = %s
        ORDER BY recorded_at DESC
        LIMIT 1
        """,
        (assignment_id,),
    ).fetchone()
    if last is not None:
        ts = last["recorded_at"]
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        if (datetime.now(timezone.utc) - ts).total_seconds() < _PING_THROTTLE_SECONDS:
            return DriverPingOut.model_validate(last)

    row = conn.execute(
        """
        INSERT INTO public.driver_location_pings (
            store_id, order_id, assignment_id, driver_id,
            lat, lng, accuracy_m, heading_deg, speed_mps,
            expires_at
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, now() + interval '24 hours')
        RETURNING id, order_id, assignment_id, lat, lng, recorded_at, expires_at
        """,
        (
            da["store_id"],
            da["order_id"],
            assignment_id,
            actor_user_id,
            payload.lat,
            payload.lng,
            payload.accuracy_m,
            payload.heading_deg,
            payload.speed_mps,
        ),
    ).fetchone()
    return DriverPingOut.model_validate(row)


def driver_mark_arrived(conn: Any, *, assignment_id: UUID, actor_user_id: UUID) -> dict[str, Any]:
    """Stop live GPS broadcast, generate 4-digit hashed OTP (5-min TTL) & notify customer."""
    da = _fetch_assignment_with_order(conn, assignment_id)
    role = _assert_driver_or_manager(conn, da["store_id"], actor_user_id, da["driver_id"])
    if da["status"] not in ("en_route", "assigned"):
        raise StoreOpsError("Order must be en route before marking arrived at door.")

    otp_code = generate_4digit_otp()
    otp_hash = hash_delivery_otp(da["order_id"], otp_code)
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=_OTP_TTL_MINUTES)

    conn.execute(
        """
        UPDATE public.delivery_assignments
        SET status = 'arrived_at_door',
            arrived_at_door_at = coalesce(arrived_at_door_at, now()),
            delivery_otp_hash = %s,
            otp_expires_at = %s,
            otp_attempts = 0,
            otp_last_issued_at = now(),
            updated_at = now()
        WHERE id = %s
        """,
        (otp_hash, expires_at, assignment_id),
    )
    conn.execute(
        """
        UPDATE public.orders
        SET arrived_at_door_at = coalesce(arrived_at_door_at, now())
        WHERE id = %s
        """,
        (da["order_id"],),
    )
    _write_audit(
        conn,
        store_id=da["store_id"],
        actor_id=actor_user_id,
        actor_role=role,
        action="delivery.arrived_at_door",
        entity_type="order",
        entity_id=da["order_id"],
        after_json={"assignment_id": str(assignment_id), "otp_ttl_minutes": _OTP_TTL_MINUTES},
    )
    send_notification(
        conn,
        user_id=da["customer_id"],
        household_id=da["household_id"],
        store_id=da["store_id"],
        order_id=da["order_id"],
        notification_type="order_status",
        title=f"المندوب وصل للباب — {da['order_number']}",
        body=f"كود تأكيد التسليم الخاص بك هو {otp_code} (صالح لمدة {_OTP_TTL_MINUTES} دقائق). شاركه مع المندوب عند الاستلام.",
    )
    return {
        "assignment_id": str(assignment_id),
        "order_id": str(da["order_id"]),
        "status": "arrived_at_door",
        "otp_expires_at": expires_at.isoformat(),
    }


def driver_complete_delivery(
    conn: Any,
    *,
    assignment_id: UUID,
    actor_user_id: UUID,
    payload: CompleteDeliveryRequest,
) -> dict[str, Any]:
    da = _fetch_assignment_with_order(conn, assignment_id)
    role = _assert_driver_or_manager(conn, da["store_id"], actor_user_id, da["driver_id"])
    if da["status"] not in ("arrived_at_door", "en_route"):
        raise StoreOpsError("Order is not ready for delivery completion.")

    if payload.pod_method == "otp":
        if int(da.get("otp_attempts") or 0) >= _OTP_MAX_ATTEMPTS:
            raise StoreOpsError("تم تجاوز الحد الأقصى لمحاولات كود التسليم (3). اطلب تحديث الكود من العميل أو استخدم صورة التسليم.")
        exp = da.get("otp_expires_at")
        if exp is None:
            raise StoreOpsError("اضغط «وصلت للباب» أولًا لتوليد كود التسليم.")
        exp_aware = exp if exp.tzinfo else exp.replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) > exp_aware:
            raise StoreOpsError("انتهت صلاحية كود التسليم (5 دقائق). اطلب من العميل تحديث الكود.")
        is_valid = verify_delivery_otp(da["order_id"], payload.otp_code or "", da.get("delivery_otp_hash"))
        new_attempts = int(da.get("otp_attempts") or 0) + 1
        conn.execute(
            "UPDATE public.delivery_assignments SET otp_attempts = %s, updated_at = now() WHERE id = %s",
            (new_attempts, assignment_id),
        )
        _write_audit(
            conn,
            store_id=da["store_id"],
            actor_id=actor_user_id,
            actor_role=role,
            action="delivery.otp_attempt",
            entity_type="order",
            entity_id=da["order_id"],
            after_json={"attempt": new_attempts, "matched": is_valid},
        )
        if not is_valid:
            remaining = max(0, _OTP_MAX_ATTEMPTS - new_attempts)
            return {
                "_otp_error": f"كود التسليم غير صحيح. المحاولات المتبقية: {remaining}",
                "otp_attempts": new_attempts,
            }
    else:
        if not payload.pod_photo_url or not payload.pod_photo_url.startswith("https://"):
            raise StoreOpsError("يرجى رفع صورة إثبات التسليم أولًا.")

    conn.execute(
        """
        UPDATE public.delivery_assignments
        SET status = 'delivered',
            completed_at = now(),
            pod_method = %s,
            pod_photo_url = %s,
            delivery_otp_hash = NULL,
            notes = coalesce(%s, notes),
            updated_at = now()
        WHERE id = %s
        """,
        (payload.pod_method, payload.pod_photo_url, payload.notes, assignment_id),
    )
    conn.execute(
        "UPDATE public.orders SET status = 'delivered', delivered_at = now() WHERE id = %s",
        (da["order_id"],),
    )

    if da["payment_method"] == "cod":
        collected = payload.collected_cod_egp if payload.collected_cod_egp is not None else da["payable_total_egp"]
        conn.execute(
            """
            INSERT INTO public.driver_cash_custody (
                store_id, order_id, assignment_id, driver_id,
                expected_cod_egp, collected_cod_egp, status, collected_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, 'collected_by_driver', now())
            ON CONFLICT (order_id) DO UPDATE
              SET collected_cod_egp = EXCLUDED.collected_cod_egp,
                  status = CASE WHEN public.driver_cash_custody.status = 'settled' THEN 'settled' ELSE 'collected_by_driver' END,
                  collected_at = coalesce(public.driver_cash_custody.collected_at, now()),
                  updated_at = now()
            """,
            (da["store_id"], da["order_id"], assignment_id, da["driver_id"], da["payable_total_egp"], collected),
        )

    _write_audit(
        conn,
        store_id=da["store_id"],
        actor_id=actor_user_id,
        actor_role=role,
        action="order.delivered",
        entity_type="order",
        entity_id=da["order_id"],
        after_json={"pod_method": payload.pod_method, "assignment_id": str(assignment_id)},
    )
    log_transaction_event(
        conn,
        event_type="order.delivered",
        user_id=da["customer_id"],
        household_id=da["household_id"],
        store_id=da["store_id"],
        order_id=da["order_id"],
        details={"pod_method": payload.pod_method},
    )
    send_notification(
        conn,
        user_id=da["customer_id"],
        household_id=da["household_id"],
        store_id=da["store_id"],
        order_id=da["order_id"],
        notification_type="order_status",
        title=f"تم تسليم طلبك {da['order_number']} بنجاح!",
        body="شكرًا لتسوقك من فود وايز — يمكنك الآن إضافة مشترياتك مباشرة إلى مخزون بيتك.",
    )
    try:
        trigger_post_delivery_automations(
            conn,
            store_id=da["store_id"],
            customer_id=da["customer_id"],
            household_id=da["household_id"],
            order_id=da["order_id"],
        )
    except Exception:
        pass
    return {"assignment_id": str(assignment_id), "order_id": str(da["order_id"]), "status": "delivered"}


def driver_fail_delivery(
    conn: Any,
    *,
    assignment_id: UUID,
    actor_user_id: UUID,
    payload: FailDeliveryRequest,
) -> dict[str, Any]:
    da = _fetch_assignment_with_order(conn, assignment_id)
    role = _assert_driver_or_manager(conn, da["store_id"], actor_user_id, da["driver_id"])
    if da["status"] not in ("assigned", "en_route", "arrived_at_door"):
        raise StoreOpsError("Cannot mark completed assignment as failed.")

    label_ar = _DELIVERY_FAILURE_LABELS.get(payload.reason, payload.reason)
    conn.execute(
        """
        UPDATE public.delivery_assignments
        SET status = 'delivery_failed',
            completed_at = now(),
            delivery_otp_hash = NULL,
            failure_reason = %s,
            notes = coalesce(%s, notes),
            updated_at = now()
        WHERE id = %s
        """,
        (payload.reason, payload.notes, assignment_id),
    )
    conn.execute(
        """
        UPDATE public.orders
        SET status = 'delivery_failed',
            delivery_failed_at = now(),
            delivery_failure_reason = %s
        WHERE id = %s
        """,
        (label_ar, da["order_id"]),
    )
    _write_audit(
        conn,
        store_id=da["store_id"],
        actor_id=actor_user_id,
        actor_role=role,
        action="delivery.failed",
        entity_type="order",
        entity_id=da["order_id"],
        after_json={"reason": payload.reason, "notes": payload.notes or ""},
    )
    send_notification(
        conn,
        user_id=da["customer_id"],
        household_id=da["household_id"],
        store_id=da["store_id"],
        order_id=da["order_id"],
        notification_type="order_status",
        title=f"تعذّر تسليم طلبك {da['order_number']}",
        body=f"السبب: {label_ar}. سيتواصل معك فريق المتجر لإعادة الجدولة.",
    )
    return {"assignment_id": str(assignment_id), "order_id": str(da["order_id"]), "status": "delivery_failed"}


# ---------------------------------------------------------------------------
# Customer Tracking & On-Demand OTP Refresh (rls / backend roles)
# ---------------------------------------------------------------------------
def get_customer_order_tracking(
    conn: Any, *, household_id: UUID, order_id: UUID
) -> CustomerTrackingOut:
    row = conn.execute(
        """
        SELECT o.id, o.order_number, o.store_id, o.status, o.address_snapshot_json,
               o.driver_name, o.driver_phone, o.arrived_at_door_at,
               o.delivered_at, o.delivery_failed_at, o.delivery_failure_reason,
               s.lat AS store_lat, s.lng AS store_lng,
               da.id AS assignment_id, da.status AS assignment_status,
               da.otp_expires_at, da.otp_attempts
        FROM public.orders o
        JOIN public.stores s ON s.id = o.store_id
        LEFT JOIN LATERAL (
            SELECT a.id, a.status, a.otp_expires_at, a.otp_attempts
            FROM public.delivery_assignments a
            WHERE a.order_id = o.id AND a.status <> 'reassigned'
            ORDER BY a.created_at DESC
            LIMIT 1
        ) da ON true
        WHERE o.id = %s AND o.household_id = %s
        LIMIT 1
        """,
        (order_id, household_id),
    ).fetchone()
    if row is None:
        raise StoreOpsNotFoundError("Order not found")

    live_active = row["status"] == "out_for_delivery" and row.get("assignment_status") == "en_route"
    driver_lat = None
    driver_lng = None
    driver_ping_at = None
    if live_active and row.get("assignment_id"):
        ping = conn.execute(
            """
            SELECT lat, lng, recorded_at
            FROM public.driver_location_pings
            WHERE order_id = %s AND assignment_id = %s AND expires_at > now()
            ORDER BY recorded_at DESC
            LIMIT 1
            """,
            (order_id, row["assignment_id"]),
        ).fetchone()
        if ping:
            driver_lat = ping["lat"]
            driver_lng = ping["lng"]
            driver_ping_at = ping["recorded_at"]

    addr = row.get("address_snapshot_json") or {}
    return CustomerTrackingOut(
        order_id=row["id"],
        order_number=row["order_number"],
        order_status=row["status"],
        assignment_status=row.get("assignment_status"),
        driver_name=row.get("driver_name"),
        driver_phone=row.get("driver_phone"),
        store_lat=row.get("store_lat") if row.get("store_lat") is not None else _CAIRO_DEFAULT_LAT,
        store_lng=row.get("store_lng") if row.get("store_lng") is not None else _CAIRO_DEFAULT_LNG,
        customer_lat=_to_decimal_or_none(addr.get("lat")),
        customer_lng=_to_decimal_or_none(addr.get("lng")),
        live_tracking_active=live_active,
        driver_lat=driver_lat,
        driver_lng=driver_lng,
        driver_ping_at=driver_ping_at,
        arrived_at_door_at=row.get("arrived_at_door_at"),
        delivered_at=row.get("delivered_at"),
        delivery_failed_at=row.get("delivery_failed_at"),
        delivery_failure_reason=row.get("delivery_failure_reason"),
        otp_expires_at=row.get("otp_expires_at"),
        otp_attempts=int(row.get("otp_attempts") or 0),
        realtime_channel=(f"order-tracking:{order_id}" if live_active else None),
    )


def refresh_customer_delivery_otp(
    conn: Any, *, household_id: UUID, order_id: UUID, actor_user_id: UUID
) -> CustomerOtpRefreshOut:
    """Issue a fresh 4-digit OTP strictly for the owning customer while arrived_at_door."""
    da = conn.execute(
        """
        SELECT da.id, da.order_id, da.store_id, da.status, o.status AS order_status
        FROM public.delivery_assignments da
        JOIN public.orders o ON o.id = da.order_id
        WHERE da.order_id = %s
          AND o.household_id = %s
          AND o.customer_id = %s
          AND da.status = 'arrived_at_door'
          AND o.status = 'out_for_delivery'
        FOR UPDATE OF da
        """,
        (order_id, household_id, actor_user_id),
    ).fetchone()
    if da is None:
        raise StoreOpsError("كود التسليم متاح فقط بعد وصول المندوب إلى الباب.")

    otp_code = generate_4digit_otp()
    otp_hash = hash_delivery_otp(order_id, otp_code)
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=_OTP_TTL_MINUTES)

    conn.execute(
        """
        UPDATE public.delivery_assignments
        SET delivery_otp_hash = %s,
            otp_expires_at = %s,
            otp_attempts = 0,
            otp_last_issued_at = now(),
            updated_at = now()
        WHERE id = %s
        """,
        (otp_hash, expires_at, da["id"]),
    )
    return CustomerOtpRefreshOut(
        order_id=order_id,
        otp_code=otp_code,
        expires_at=expires_at,
        attempts_remaining=_OTP_MAX_ATTEMPTS,
    )
