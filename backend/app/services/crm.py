"""CRM, Notifications, Customer Segments, Targeted & Automated Offers service (0003n).

All discount math uses pure Python `Decimal` with `ROUND_HALF_UP` (zero LLM math).
Notifications are best-effort via SAVEPOINT so order/feedback writes never fail
if a notification insert hits an unexpected error.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import json
from typing import Any
from uuid import UUID

from app.schemas import (
    AdminNotificationSendRequest,
    CustomerCrmSummaryOut,
    NotificationOut,
    OfferAutomationCreate,
    OfferAutomationOut,
    OfferAutomationUpdate,
    StoreOfferPromoCreate,
    StoreOfferPromoOut,
    StoreOfferPromoUpdate,
)
from app.services.observability import log_transaction_event, sanitize_log_text
from app.services.store_ops import (
    StoreOpsError,
    StoreOpsForbiddenError,
    StoreOpsNotFoundError,
    _write_audit,
)

_QUANT = Decimal("0.01")
_HUNDRED = Decimal("100")
_VIP_ORDERS = 5
_VIP_SPEND_EGP = Decimal("1500.00")
_AT_RISK_DAYS = 21


def classify_customer_segment(
    *,
    delivered_count: int,
    total_spent_egp: Decimal,
    last_order_at: datetime | None,
    now: datetime | None = None,
) -> str:
    """Deterministic CRM segment classifier (new / occasional / vip / at_risk)."""
    ref = now or datetime.now(timezone.utc)
    if delivered_count >= _VIP_ORDERS or total_spent_egp >= _VIP_SPEND_EGP:
        return "vip"
    if last_order_at is not None and delivered_count >= 1:
        ts = last_order_at if last_order_at.tzinfo else last_order_at.replace(tzinfo=timezone.utc)
        if (ref - ts).days >= _AT_RISK_DAYS:
            return "at_risk"
    if delivered_count >= 2:
        return "occasional"
    return "new"


def compute_best_offer_discount(
    offers: Sequence[Mapping[str, Any]],
    cart_items: Sequence[Mapping[str, Any]],
    subtotal_egp: Decimal,
) -> tuple[Mapping[str, Any] | None, Decimal]:
    """Pure `Decimal` selector picking the single highest-value eligible offer."""
    if subtotal_egp <= Decimal("0.00") or not offers:
        return None, Decimal("0.00")

    line_total_by_offer: dict[str, Decimal] = {}
    for item in cart_items:
        oid = str(item.get("store_offer_id") or "")
        lt = Decimal(str(item.get("line_total_egp") or "0.00"))
        line_total_by_offer[oid] = line_total_by_offer.get(oid, Decimal("0.00")) + lt

    best_offer: Mapping[str, Any] | None = None
    best_discount = Decimal("0.00")

    for offer in offers:
        min_order = Decimal(str(offer.get("min_order_egp") or "0.00"))
        if subtotal_egp < min_order:
            continue
        target_sku = offer.get("store_offer_id")
        if target_sku is not None:
            base_amount = line_total_by_offer.get(str(target_sku), Decimal("0.00"))
            if base_amount <= Decimal("0.00"):
                continue
        else:
            base_amount = subtotal_egp

        d_type = str(offer.get("discount_type") or "")
        d_val = Decimal(str(offer.get("discount_value") or "0.00"))
        if d_val <= Decimal("0.00"):
            continue
        if d_type == "percent":
            raw_disc = (base_amount * d_val / _HUNDRED).quantize(_QUANT, rounding=ROUND_HALF_UP)
        elif d_type == "fixed":
            raw_disc = d_val.quantize(_QUANT, rounding=ROUND_HALF_UP)
        else:
            continue

        capped = min(base_amount, raw_disc, subtotal_egp).quantize(_QUANT, rounding=ROUND_HALF_UP)
        if capped > best_discount:
            best_discount = capped
            best_offer = offer

    return best_offer, best_discount


def send_notification(
    conn: Any,
    *,
    user_id: UUID,
    title: str,
    body: str,
    notification_type: str = "system",
    store_id: UUID | None = None,
    household_id: UUID | None = None,
    order_id: UUID | None = None,
    payload: dict[str, Any] | None = None,
) -> None:
    """Best-effort insert into `public.notifications` protected by a SAVEPOINT."""
    try:
        conn.execute("SAVEPOINT fw_notif")
        conn.execute(
            """
            INSERT INTO public.notifications (
                user_id, household_id, store_id, order_id,
                notification_type, title, body, payload_json
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb)
            """,
            (
                user_id,
                household_id,
                store_id,
                order_id,
                notification_type[:60],
                sanitize_log_text(title, 120),
                sanitize_log_text(body, 600),
                json.dumps(payload or {}, default=str),
            ),
        )
        conn.execute("RELEASE SAVEPOINT fw_notif")
    except Exception:
        try:
            conn.execute("ROLLBACK TO SAVEPOINT fw_notif")
        except Exception:
            pass


def list_my_notifications(conn: Any, *, user_id: UUID, limit: int = 40) -> list[NotificationOut]:
    rows = conn.execute(
        """
        SELECT id, user_id, household_id, store_id, order_id,
               notification_type, title, body, payload_json, read_at, created_at
        FROM public.notifications
        WHERE user_id = %s
        ORDER BY created_at DESC
        LIMIT %s
        """,
        (user_id, min(max(limit, 1), 100)),
    ).fetchall()
    return [NotificationOut.model_validate(r) for r in rows]


def mark_notification_read(conn: Any, *, user_id: UUID, notification_id: UUID) -> bool:
    row = conn.execute(
        """
        UPDATE public.notifications
        SET read_at = coalesce(read_at, now())
        WHERE id = %s AND user_id = %s
        RETURNING id
        """,
        (notification_id, user_id),
    ).fetchone()
    return row is not None


def mark_all_notifications_read(conn: Any, *, user_id: UUID) -> int:
    rows = conn.execute(
        """
        UPDATE public.notifications
        SET read_at = now()
        WHERE user_id = %s AND read_at IS NULL
        RETURNING id
        """,
        (user_id,),
    ).fetchall()
    return len(rows)


def list_eligible_offers_for_customer(
    conn: Any, *, store_id: UUID, user_id: UUID
) -> list[dict[str, Any]]:
    """Return active offers visible to `user_id` with remaining usage quota."""
    rows = conn.execute(
        """
        SELECT
            o.id, o.store_id, o.target_user_id, o.customer_segment,
            o.store_offer_id, o.title_ar, o.title_en,
            o.discount_type, o.discount_value, o.min_order_egp,
            o.max_uses_per_user, o.valid_from, o.valid_until,
            p.name_ar AS product_name_ar
        FROM public.offers o
        LEFT JOIN public.store_offers so ON so.id = o.store_offer_id
        LEFT JOIN public.products p ON p.id = so.product_id
        WHERE o.store_id = %s
          AND o.is_active = true
          AND o.valid_from <= now()
          AND o.valid_until > now()
          AND (
              (o.target_user_id = %s)
              OR (o.target_user_id IS NULL AND o.customer_segment IS NULL)
              OR (o.target_user_id IS NULL AND o.customer_segment = (
                  SELECT pr.customer_segment FROM public.profiles pr WHERE pr.id = %s
              ))
          )
          AND (
              SELECT count(*) FROM public.offer_redemptions r
              WHERE r.offer_id = o.id AND r.user_id = %s
          ) < o.max_uses_per_user
        ORDER BY o.created_at DESC
        LIMIT 30
        """,
        (store_id, user_id, user_id, user_id),
    ).fetchall()
    return [dict(r) for r in rows]


def list_store_customers_crm(
    conn: Any, *, store_id: UUID, segment: str | None = None
) -> list[CustomerCrmSummaryOut]:
    rows = conn.execute(
        """
        SELECT
            p.id AS user_id,
            coalesce(p.full_name, '') AS full_name,
            p.phone,
            p.customer_segment,
            count(o.id) AS orders_count,
            count(o.id) FILTER (WHERE o.status IN ('packed', 'out_for_delivery', 'delivered')) AS delivered_count,
            coalesce(sum(o.payable_total_egp) FILTER (WHERE o.status IN ('packed', 'out_for_delivery', 'delivered')), 0)::numeric(12,2) AS total_spent_egp,
            max(o.created_at) AS last_order_at
        FROM public.profiles p
        LEFT JOIN public.orders o ON o.customer_id = p.id AND o.store_id = %s
        GROUP BY p.id, p.full_name, p.phone, p.customer_segment
        ORDER BY total_spent_egp DESC, orders_count DESC
        LIMIT 200
        """,
        (store_id,),
    ).fetchall()
    now = datetime.now(timezone.utc)
    out: list[CustomerCrmSummaryOut] = []
    for r in rows:
        spent = Decimal(str(r["total_spent_egp"] or "0.00")).quantize(_QUANT)
        d_cnt = int(r["delivered_count"] or 0)
        comp = classify_customer_segment(
            delivered_count=d_cnt,
            total_spent_egp=spent,
            last_order_at=r.get("last_order_at"),
            now=now,
        )
        if segment and segment in ("new", "vip", "occasional", "at_risk"):
            if comp != segment and r["customer_segment"] != segment:
                continue
        out.append(
            CustomerCrmSummaryOut(
                user_id=r["user_id"],
                full_name=r["full_name"],
                phone=r.get("phone"),
                customer_segment=r["customer_segment"] or "new",
                computed_segment=comp,  # type: ignore[arg-type]
                orders_count=int(r["orders_count"] or 0),
                delivered_count=d_cnt,
                total_spent_egp=spent,
                last_order_at=r.get("last_order_at"),
            )
        )
    return out


def send_admin_notification(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    payload: AdminNotificationSendRequest,
) -> dict[str, int]:
    targets: list[UUID] = []
    if payload.target_user_id is not None:
        targets = [payload.target_user_id]
    else:
        customers = list_store_customers_crm(conn, store_id=store_id, segment=payload.customer_segment)
        targets = [c.user_id for c in customers]

    for uid in targets:
        send_notification(
            conn,
            user_id=uid,
            store_id=store_id,
            title=payload.title,
            body=payload.body,
            notification_type=payload.notification_type,
        )

    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=actor_role,
        action="notification.sent",
        entity_type="notification",
        entity_id=store_id,
        after_json={
            "sent_count": len(targets),
            "segment": payload.customer_segment,
            "target_user_id": str(payload.target_user_id) if payload.target_user_id else None,
            "title": payload.title,
        },
    )
    log_transaction_event(
        conn,
        event_type="notification.sent",
        user_id=actor_user_id,
        store_id=store_id,
        details={"sent_count": len(targets), "segment": payload.customer_segment or "all"},
    )
    return {"sent_count": len(targets)}


def list_admin_offers(conn: Any, *, store_id: UUID) -> list[StoreOfferPromoOut]:
    rows = conn.execute(
        """
        SELECT
            o.id, o.store_id, o.target_user_id,
            pr.full_name AS target_user_name,
            o.customer_segment, o.store_offer_id,
            p.name_ar AS product_name_ar,
            o.title_ar, o.title_en, o.discount_type, o.discount_value,
            o.min_order_egp, o.max_uses_per_user, o.valid_from, o.valid_until,
            o.is_active, o.automation_rule_id, o.created_at
        FROM public.offers o
        LEFT JOIN public.profiles pr ON pr.id = o.target_user_id
        LEFT JOIN public.store_offers so ON so.id = o.store_offer_id
        LEFT JOIN public.products p ON p.id = so.product_id
        WHERE o.store_id = %s
        ORDER BY o.created_at DESC
        LIMIT 100
        """,
        (store_id,),
    ).fetchall()
    return [StoreOfferPromoOut.model_validate(r) for r in rows]


def create_admin_offer(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    payload: StoreOfferPromoCreate,
) -> StoreOfferPromoOut:
    if payload.discount_type == "percent" and payload.discount_value > Decimal("100"):
        raise StoreOpsError("نسبة الخصم لا تتجاوز 100%")
    now = datetime.now(timezone.utc)
    valid_until = now + timedelta(days=payload.valid_days)
    row = conn.execute(
        """
        INSERT INTO public.offers (
            store_id, target_user_id, customer_segment, store_offer_id,
            title_ar, title_en, discount_type, discount_value,
            min_order_egp, max_uses_per_user, valid_from, valid_until,
            is_active, created_by
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING
            id, store_id, target_user_id, customer_segment, store_offer_id,
            title_ar, title_en, discount_type, discount_value,
            min_order_egp, max_uses_per_user, valid_from, valid_until,
            is_active, automation_rule_id, created_at
        """,
        (
            store_id,
            payload.target_user_id,
            payload.customer_segment,
            payload.store_offer_id,
            payload.title_ar.strip(),
            payload.title_en.strip() if payload.title_en else None,
            payload.discount_type,
            payload.discount_value.quantize(_QUANT),
            payload.min_order_egp.quantize(_QUANT),
            payload.max_uses_per_user,
            now,
            valid_until,
            payload.is_active,
            actor_user_id,
        ),
    ).fetchone()

    if payload.notify_customers and payload.is_active:
        disc_txt = (
            f"{payload.discount_value}%"
            if payload.discount_type == "percent"
            else f"{payload.discount_value} ج.م"
        )
        body = f"{payload.title_ar.strip()} — خصم {disc_txt} متاح الآن في سلة الشراء!"
        if payload.target_user_id is not None:
            send_notification(
                conn,
                user_id=payload.target_user_id,
                store_id=store_id,
                title="عرض خاص لك 🎉",
                body=body,
                notification_type="promo_offer",
                payload={"offer_id": str(row["id"])},
            )
        else:
            for c in list_store_customers_crm(conn, store_id=store_id, segment=payload.customer_segment):
                send_notification(
                    conn,
                    user_id=c.user_id,
                    store_id=store_id,
                    title="عرض جديد لك 🎉",
                    body=body,
                    notification_type="promo_offer",
                    payload={"offer_id": str(row["id"])},
                )

    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=actor_role,
        action="offer.created",
        entity_type="offer",
        entity_id=row["id"],
        after_json={"title_ar": payload.title_ar.strip(), "discount_type": payload.discount_type, "discount_value": str(payload.discount_value)},
    )
    return StoreOfferPromoOut.model_validate(row)


def update_admin_offer(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    offer_id: UUID,
    payload: StoreOfferPromoUpdate,
) -> StoreOfferPromoOut:
    sets: list[str] = []
    params: list[Any] = []
    for f in ("title_ar", "is_active", "valid_until"):
        if f in payload.model_fields_set and getattr(payload, f) is not None:
            sets.append(f"{f} = %s")
            params.append(getattr(payload, f))
    if not sets:
        row = conn.execute(
            "SELECT * FROM public.offers WHERE id = %s AND store_id = %s",
            (offer_id, store_id),
        ).fetchone()
    else:
        params.extend([offer_id, store_id])
        row = conn.execute(
            f"UPDATE public.offers SET {', '.join(sets)} WHERE id = %s AND store_id = %s RETURNING *",
            tuple(params),
        ).fetchone()
    if row is None:
        raise StoreOpsNotFoundError("Offer not found")
    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=actor_role,
        action="offer.updated",
        entity_type="offer",
        entity_id=offer_id,
    )
    return StoreOfferPromoOut.model_validate(row)


def delete_admin_offer(conn: Any, *, store_id: UUID, offer_id: UUID) -> dict[str, Any]:
    row = conn.execute(
        "DELETE FROM public.offers WHERE id = %s AND store_id = %s RETURNING id",
        (offer_id, store_id),
    ).fetchone()
    if row is None:
        raise StoreOpsNotFoundError("Offer not found")
    return {"deleted": True, "offer_id": str(offer_id)}


def list_offer_automations(conn: Any, *, store_id: UUID) -> list[OfferAutomationOut]:
    rows = conn.execute(
        """
        SELECT
            a.id, a.store_id, a.name_ar, a.trigger_type, a.trigger_threshold,
            a.store_offer_id, p.name_ar AS product_name_ar,
            a.discount_type, a.discount_value, a.min_order_egp, a.valid_days,
            a.notif_title_ar, a.notif_body_ar, a.is_active, a.created_at, a.updated_at
        FROM public.store_offer_automations a
        LEFT JOIN public.store_offers so ON so.id = a.store_offer_id
        LEFT JOIN public.products p ON p.id = so.product_id
        WHERE a.store_id = %s
        ORDER BY a.created_at DESC
        """,
        (store_id,),
    ).fetchall()
    return [OfferAutomationOut.model_validate(r) for r in rows]


def create_offer_automation(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    payload: OfferAutomationCreate,
) -> OfferAutomationOut:
    row = conn.execute(
        """
        INSERT INTO public.store_offer_automations (
            store_id, name_ar, trigger_type, trigger_threshold,
            store_offer_id, discount_type, discount_value, min_order_egp,
            valid_days, notif_title_ar, notif_body_ar, is_active, created_by
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING *
        """,
        (
            store_id,
            payload.name_ar.strip(),
            payload.trigger_type,
            payload.trigger_threshold,
            payload.store_offer_id,
            payload.discount_type,
            payload.discount_value.quantize(_QUANT),
            payload.min_order_egp.quantize(_QUANT),
            payload.valid_days,
            payload.notif_title_ar.strip(),
            payload.notif_body_ar.strip(),
            payload.is_active,
            actor_user_id,
        ),
    ).fetchone()
    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=actor_role,
        action="automation.created",
        entity_type="store_offer_automation",
        entity_id=row["id"],
        after_json={"name_ar": payload.name_ar.strip(), "trigger_type": payload.trigger_type},
    )
    return OfferAutomationOut.model_validate(row)


def update_offer_automation(
    conn: Any,
    *,
    store_id: UUID,
    rule_id: UUID,
    payload: OfferAutomationUpdate,
) -> OfferAutomationOut:
    sets: list[str] = ["updated_at = now()"]
    params: list[Any] = []
    for f in ("name_ar", "is_active", "discount_value", "notif_title_ar", "notif_body_ar"):
        if f in payload.model_fields_set and getattr(payload, f) is not None:
            sets.append(f"{f} = %s")
            params.append(getattr(payload, f))
    params.extend([rule_id, store_id])
    row = conn.execute(
        f"UPDATE public.store_offer_automations SET {', '.join(sets)} WHERE id = %s AND store_id = %s RETURNING *",
        tuple(params),
    ).fetchone()
    if row is None:
        raise StoreOpsNotFoundError("Automation rule not found")
    return OfferAutomationOut.model_validate(row)


def delete_offer_automation(conn: Any, *, store_id: UUID, rule_id: UUID) -> dict[str, Any]:
    row = conn.execute(
        "DELETE FROM public.store_offer_automations WHERE id = %s AND store_id = %s RETURNING id",
        (rule_id, store_id),
    ).fetchone()
    if row is None:
        raise StoreOpsNotFoundError("Automation rule not found")
    return {"deleted": True, "rule_id": str(rule_id)}


def trigger_post_delivery_automations(
    conn: Any,
    *,
    store_id: UUID,
    order_id: UUID,
    customer_id: UUID,
    household_id: UUID | None = None,
) -> None:
    """Update customer segment & fire automated reward offers after an order is delivered."""
    try:
        conn.execute("SAVEPOINT fw_auto")
        stats = conn.execute(
            """
            SELECT
                count(*) AS delivered_cnt,
                coalesce(sum(payable_total_egp), 0)::numeric(12,2) AS spent
            FROM public.orders
            WHERE store_id = %s AND customer_id = %s AND status = 'delivered'
            """,
            (store_id, customer_id),
        ).fetchone()
        delivered_cnt = int(stats["delivered_cnt"] or 0)
        spent = Decimal(str(stats["spent"] or "0.00"))
        new_seg = classify_customer_segment(
            delivered_count=delivered_cnt,
            total_spent_egp=spent,
            last_order_at=datetime.now(timezone.utc),
        )
        conn.execute("SELECT app_private.fn_update_customer_segment(%s, %s, %s)", (store_id, customer_id, new_seg))

        cfg = conn.execute(
            "SELECT feature_flags FROM public.v_public_stores WHERE id = %s LIMIT 1",
            (store_id,),
        ).fetchone()
        if not bool(((cfg.get("feature_flags") if cfg else None) or {}).get("enable_automated_offers", True)):
            conn.execute("RELEASE SAVEPOINT fw_auto")
            return

        rules = conn.execute(
            """
            SELECT * FROM public.store_offer_automations
            WHERE store_id = %s AND is_active = true
              AND trigger_type IN ('first_order_delivered', 'nth_order_delivered')
            """,
            (store_id,),
        ).fetchall()
        now = datetime.now(timezone.utc)
        for rule in rules:
            matched = (
                (rule["trigger_type"] == "first_order_delivered" and delivered_cnt == 1)
                or (
                    rule["trigger_type"] == "nth_order_delivered"
                    and delivered_cnt > 0
                    and delivered_cnt % max(1, int(rule["trigger_threshold"])) == 0
                )
            )
            if not matched:
                continue
            if rule["trigger_type"] == "first_order_delivered":
                dup = conn.execute(
                    """
                    SELECT 1 FROM public.offers
                    WHERE automation_rule_id = %s AND target_user_id = %s
                    LIMIT 1
                    """,
                    (rule["id"], customer_id),
                ).fetchone()
                if dup:
                    continue
            valid_until = now + timedelta(days=int(rule["valid_days"] or 7))
            offer_row = conn.execute(
                """
                INSERT INTO public.offers (
                    store_id, target_user_id, store_offer_id, title_ar,
                    discount_type, discount_value, min_order_egp,
                    max_uses_per_user, valid_from, valid_until,
                    is_active, automation_rule_id
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, 1, %s, %s, true, %s)
                RETURNING id
                """,
                (
                    store_id,
                    customer_id,
                    rule.get("store_offer_id"),
                    rule["name_ar"],
                    rule["discount_type"],
                    rule["discount_value"],
                    rule["min_order_egp"],
                    now,
                    valid_until,
                    rule["id"],
                ),
            ).fetchone()
            send_notification(
                conn,
                user_id=customer_id,
                household_id=household_id,
                store_id=store_id,
                order_id=order_id,
                notification_type="auto_offer",
                title=rule["notif_title_ar"],
                body=rule["notif_body_ar"],
                payload={"offer_id": str(offer_row["id"]), "rule_id": str(rule["id"])},
            )
        conn.execute("RELEASE SAVEPOINT fw_auto")
    except Exception:
        try:
            conn.execute("ROLLBACK TO SAVEPOINT fw_auto")
        except Exception:
            pass
