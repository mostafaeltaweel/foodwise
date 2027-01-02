"""Store commerce service: public stores, addresses, carts, atomic checkout & orders.

All money math uses exact `Decimal` with `ROUND_HALF_UP` to 0.01 EGP (zero LLM math).
Checkout executes inside `db.backend_write_transaction()` (`foodwise_backend` role),
creating the order + immutable price/cost snapshots and reserving verified batches
atomically via `reserve_checkout_inventory()`.
Customer-facing responses NEVER include `cost_price_egp` or `unit_cost_egp`.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
import json
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from app.schemas import (
    CartItemOut,
    CartItemUpsert,
    CartOut,
    CheckoutCreate,
    CustomerAddressCreate,
    CustomerAddressOut,
    CustomerOrderItemOut,
    InventoryBatchOut,
    OrderInventorySyncOut,
    OrderOut,
    PublicStoreOut,
    StoreFeatureFlags,
)
from app.services.crm import (
    compute_best_offer_discount,
    list_eligible_offers_for_customer,
    send_notification,
)
from app.services.observability import log_transaction_event
from app.services.store_inventory import reserve_checkout_inventory
from app.services.units import (
    UnverifiedUnitConversionError,
    convert_to_canonical,
    fetch_conversions_for_unit,
)

_QUANT = Decimal("0.01")
_QTY_QUANT = Decimal("0.001")
_HUNDRED = Decimal("100")
_CAIRO_TZ = ZoneInfo("Africa/Cairo")

_ADDRESS_COLUMNS = (
    "id, household_id, user_id, label, district, street, building, "
    "floor, apartment, landmark, phone, lat, lng, is_default, "
    "is_shared_with_household, created_at, updated_at"
)


class CommerceError(ValueError):
    """Base error for cart/checkout validation and stock conflicts."""


class AddressNotFoundError(LookupError):
    """Raised when a customer address is missing or invisible under RLS."""


class CartEmptyError(CommerceError):
    """Raised when attempting to check out an empty or missing open cart."""


class OfferOutOfStockError(CommerceError):
    """Raised when requested cart quantity exceeds verified sellable stock."""


def _compute_sell_price(price_egp: Decimal, markdown_pct: Decimal) -> Decimal:
    return (price_egp * (_HUNDRED - markdown_pct) / _HUNDRED).quantize(
        _QUANT, rounding=ROUND_HALF_UP
    )


def _get_store_public_config(conn: Any, store_id: UUID) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT
            delivery_fee_egp,
            free_delivery_threshold_egp,
            min_order_egp,
            store_is_open,
            feature_flags,
            client_app_version,
            maintenance_mode,
            maintenance_message_ar,
            maintenance_message_en
        FROM public.v_public_stores
        WHERE id = %s
        LIMIT 1
        """,
        (store_id,),
    ).fetchone()
    if row is None:
        return {
            "delivery_fee_egp": Decimal("0.00"),
            "free_delivery_threshold_egp": None,
            "min_order_egp": Decimal("0.00"),
            "store_is_open": True,
            "feature_flags": StoreFeatureFlags(),
            "client_app_version": 1,
            "maintenance_mode": False,
            "maintenance_message_ar": None,
            "maintenance_message_en": None,
        }
    fee_val = (
        row.get("delivery_fee_egp")
        if row.get("delivery_fee_egp") is not None
        else row.get("customer_delivery_fee_egp")
    )
    return {
        "delivery_fee_egp": Decimal(str(fee_val if fee_val is not None else "0.00")).quantize(_QUANT),
        "free_delivery_threshold_egp": (
            Decimal(str(row["free_delivery_threshold_egp"])).quantize(_QUANT)
            if row.get("free_delivery_threshold_egp") is not None
            else None
        ),
        "min_order_egp": Decimal(str(row.get("min_order_egp") or "0.00")).quantize(_QUANT),
        "store_is_open": bool(row.get("store_is_open", True)),
        "feature_flags": StoreFeatureFlags.model_validate(row.get("feature_flags") or {}),
        "client_app_version": int(row.get("client_app_version") or 1),
        "maintenance_mode": bool(row.get("maintenance_mode", False)),
        "maintenance_message_ar": row.get("maintenance_message_ar"),
        "maintenance_message_en": row.get("maintenance_message_en"),
    }


def _effective_delivery_fee(
    subtotal: Decimal,
    delivery_fee_egp: Decimal,
    free_delivery_threshold_egp: Decimal | None,
) -> Decimal:
    if free_delivery_threshold_egp is not None and subtotal >= free_delivery_threshold_egp:
        return Decimal("0.00")
    return delivery_fee_egp.quantize(_QUANT)


def _get_store_delivery_fee(conn: Any, store_id: UUID) -> Decimal:
    return _get_store_public_config(conn, store_id)["delivery_fee_egp"]


def list_public_stores_with_settings(conn: Any) -> list[PublicStoreOut]:
    """Return active stores with safe public storefront settings & feature flags."""
    rows = conn.execute(
        """
        SELECT
            id, name_ar, name_en, delivery_fee_egp,
            free_delivery_threshold_egp, min_order_egp,
            store_is_open, feature_flags,
            client_app_version, maintenance_mode,
            maintenance_message_ar, maintenance_message_en
        FROM public.v_public_stores
        ORDER BY name_ar ASC, id ASC
        """
    ).fetchall()
    return [
        PublicStoreOut.model_validate(
            {
                **dict(row),
                "feature_flags": row.get("feature_flags") or {},
            }
        )
        for row in rows
    ]


def list_addresses(conn: Any, household_id: UUID) -> list[CustomerAddressOut]:
    rows = conn.execute(
        f"""
        SELECT {_ADDRESS_COLUMNS}
        FROM public.customer_addresses
        WHERE household_id = %s
        ORDER BY is_default DESC, created_at DESC
        """,
        (household_id,),
    ).fetchall()
    return [CustomerAddressOut.model_validate(row) for row in rows]


def create_address(
    conn: Any,
    household_id: UUID,
    user_id: UUID,
    payload: CustomerAddressCreate,
) -> CustomerAddressOut:
    if payload.is_default:
        conn.execute(
            """
            UPDATE public.customer_addresses
            SET is_default = false
            WHERE household_id = %s AND user_id = %s AND is_default = true
            """,
            (household_id, user_id),
        )
    row = conn.execute(
        f"""
        INSERT INTO public.customer_addresses (
            household_id, user_id, label, district, street, building,
            floor, apartment, landmark, phone, lat, lng,
            is_default, is_shared_with_household
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING {_ADDRESS_COLUMNS}
        """,
        (
            household_id,
            user_id,
            payload.label.strip(),
            payload.district.strip(),
            payload.street.strip(),
            payload.building.strip(),
            payload.floor.strip() if payload.floor else None,
            payload.apartment.strip() if payload.apartment else None,
            payload.landmark.strip() if payload.landmark else None,
            payload.phone.strip(),
            payload.lat,
            payload.lng,
            payload.is_default,
            payload.is_shared_with_household,
        ),
    ).fetchone()
    return CustomerAddressOut.model_validate(row)


def delete_address(conn: Any, household_id: UUID, address_id: UUID) -> None:
    row = conn.execute(
        """
        DELETE FROM public.customer_addresses
        WHERE id = %s AND household_id = %s
        RETURNING id
        """,
        (address_id, household_id),
    ).fetchone()
    if row is None:
        raise AddressNotFoundError(f"Address not found: {address_id}")


def get_open_cart(
    conn: Any,
    household_id: UUID,
    store_id: UUID,
    user_id: UUID,
) -> CartOut:
    delivery_fee = _get_store_delivery_fee(conn, store_id)
    cart_row = conn.execute(
        """
        SELECT id
        FROM public.carts
        WHERE household_id = %s AND store_id = %s AND user_id = %s AND status = 'open'
        LIMIT 1
        """,
        (household_id, store_id, user_id),
    ).fetchone()
    if cart_row is None:
        return CartOut(
            cart_id=None,
            store_id=store_id,
            household_id=household_id,
            items=[],
            subtotal_egp=Decimal("0.00"),
            delivery_fee_egp=delivery_fee,
            estimated_total_egp=Decimal("0.00"),
        )

    rows = conn.execute(
        """
        SELECT
            ci.id,
            ci.store_offer_id,
            so.product_id,
            p.name_ar,
            p.name_en,
            p.image_url,
            ci.qty,
            so.price_egp AS unit_price_egp,
            so.markdown_pct,
            so.sellable_qty
        FROM public.cart_items ci
        JOIN public.v_public_store_offers so ON so.store_offer_id = ci.store_offer_id
        JOIN public.products p ON p.id = so.product_id
        WHERE ci.cart_id = %s
        ORDER BY ci.created_at ASC, ci.id ASC
        """,
        (cart_row["id"],),
    ).fetchall()

    items: list[CartItemOut] = []
    subtotal = Decimal("0.00")
    for row in rows:
        price = Decimal(str(row["unit_price_egp"])).quantize(_QUANT)
        markdown = Decimal(str(row["markdown_pct"])).quantize(_QUANT)
        sell_price = _compute_sell_price(price, markdown)
        qty = int(row["qty"])
        line_total = (sell_price * qty).quantize(_QUANT, rounding=ROUND_HALF_UP)
        subtotal += line_total
        items.append(
            CartItemOut(
                id=row["id"],
                store_offer_id=row["store_offer_id"],
                product_id=row["product_id"],
                name_ar=row["name_ar"],
                name_en=row["name_en"],
                image_url=row["image_url"],
                qty=qty,
                unit_price_egp=price,
                markdown_pct=markdown,
                sell_price_egp=sell_price,
                line_total_egp=line_total,
                sellable_qty=int(row["sellable_qty"]),
            )
        )

    store_cfg = _get_store_public_config(conn, store_id)
    applied_offer_id: UUID | None = None
    applied_offer_title: str | None = None
    offer_discount = Decimal("0.00")
    if items:
        try:
            eligible_offers = list_eligible_offers_for_customer(conn, store_id=store_id, user_id=user_id)
            best_offer, offer_discount = compute_best_offer_discount(
                eligible_offers,
                [{"store_offer_id": i.store_offer_id, "line_total_egp": i.line_total_egp} for i in items],
                subtotal,
            )
            if best_offer is not None and offer_discount > Decimal("0.00"):
                applied_offer_id = best_offer.get("id")
                applied_offer_title = best_offer.get("title_ar") or best_offer.get("title_en") or "عرض خاص"
        except Exception:
            offer_discount = Decimal("0.00")
    net_after_offer = max(Decimal("0.00"), subtotal - offer_discount).quantize(_QUANT)
    effective_fee = (
        _effective_delivery_fee(
            net_after_offer,
            store_cfg["delivery_fee_egp"],
            store_cfg["free_delivery_threshold_egp"],
        )
        if items
        else Decimal("0.00")
    )
    total = (net_after_offer + effective_fee).quantize(_QUANT) if items else Decimal("0.00")
    return CartOut(
        cart_id=cart_row["id"],
        store_id=store_id,
        household_id=household_id,
        items=items,
        subtotal_egp=subtotal.quantize(_QUANT),
        offer_discount_egp=offer_discount.quantize(_QUANT),
        applied_offer_id=applied_offer_id,
        applied_offer_title=applied_offer_title,
        delivery_fee_egp=effective_fee,
        estimated_total_egp=total,
    )


def _get_or_create_open_cart_id(
    conn: Any,
    household_id: UUID,
    store_id: UUID,
    user_id: UUID,
) -> UUID:
    existing = conn.execute(
        """
        SELECT id
        FROM public.carts
        WHERE household_id = %s AND store_id = %s AND user_id = %s AND status = 'open'
        LIMIT 1
        """,
        (household_id, store_id, user_id),
    ).fetchone()
    if existing is not None:
        return existing["id"]

    created = conn.execute(
        """
        INSERT INTO public.carts (household_id, store_id, user_id, status)
        VALUES (%s, %s, %s, 'open')
        RETURNING id
        """,
        (household_id, store_id, user_id),
    ).fetchone()
    return created["id"]


def upsert_cart_item(
    conn: Any,
    household_id: UUID,
    store_id: UUID,
    user_id: UUID,
    payload: CartItemUpsert,
) -> CartOut:
    if payload.qty == 0:
        return remove_cart_item(conn, household_id, store_id, user_id, payload.store_offer_id)

    offer = conn.execute(
        """
        SELECT store_offer_id, price_egp, markdown_pct, sellable_qty, is_available
        FROM public.v_public_store_offers
        WHERE store_offer_id = %s AND store_id = %s
        LIMIT 1
        """,
        (payload.store_offer_id, store_id),
    ).fetchone()
    if offer is None or not offer["is_available"]:
        raise OfferOutOfStockError("This product is currently unavailable")
    if payload.qty > int(offer["sellable_qty"]):
        raise OfferOutOfStockError(
            f"Only {offer['sellable_qty']} units are currently available in stock"
        )

    cart_id = _get_or_create_open_cart_id(conn, household_id, store_id, user_id)
    sell_price = _compute_sell_price(
        Decimal(str(offer["price_egp"])),
        Decimal(str(offer["markdown_pct"])),
    )

    conn.execute(
        """
        INSERT INTO public.cart_items (cart_id, store_offer_id, qty, unit_price_preview_egp)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (cart_id, store_offer_id)
        DO UPDATE SET
            qty = EXCLUDED.qty,
            unit_price_preview_egp = EXCLUDED.unit_price_preview_egp
        """,
        (cart_id, payload.store_offer_id, payload.qty, sell_price),
    )
    return get_open_cart(conn, household_id, store_id, user_id)


def remove_cart_item(
    conn: Any,
    household_id: UUID,
    store_id: UUID,
    user_id: UUID,
    store_offer_id: UUID,
) -> CartOut:
    cart_row = conn.execute(
        """
        SELECT id
        FROM public.carts
        WHERE household_id = %s AND store_id = %s AND user_id = %s AND status = 'open'
        LIMIT 1
        """,
        (household_id, store_id, user_id),
    ).fetchone()
    if cart_row is not None:
        conn.execute(
            """
            DELETE FROM public.cart_items
            WHERE cart_id = %s AND store_offer_id = %s
            """,
            (cart_row["id"], store_offer_id),
        )
    return get_open_cart(conn, household_id, store_id, user_id)


def checkout_open_cart(
    conn: Any,
    *,
    actor_user_id: UUID,
    household_id: UUID,
    store_id: UUID,
    payload: CheckoutCreate,
) -> OrderOut:
    """Atomically convert an open cart into a pending order with reserved stock.

    Must execute inside `db.backend_write_transaction(user_id=actor_user_id)`.
    """
    cart = conn.execute(
        """
        SELECT id, household_id, store_id, user_id, status
        FROM public.carts
        WHERE household_id = %s AND store_id = %s AND user_id = %s AND status = 'open'
        FOR UPDATE
        """,
        (household_id, store_id, actor_user_id),
    ).fetchone()
    if cart is None:
        raise CartEmptyError("No open cart found for this store")

    cart_id: UUID = cart["id"]
    cart_rows = conn.execute(
        """
        SELECT
            ci.store_offer_id,
            ci.qty,
            so.product_id,
            so.price_egp,
            so.cost_price_egp,
            so.markdown_pct,
            so.is_active
        FROM public.cart_items ci
        JOIN public.store_offers so ON so.id = ci.store_offer_id AND so.store_id = %s
        WHERE ci.cart_id = %s
        ORDER BY ci.store_offer_id ASC
        """,
        (store_id, cart_id),
    ).fetchall()
    if not cart_rows:
        raise CartEmptyError("Your cart is empty")

    address = conn.execute(
        """
        SELECT id, label, district, street, building, floor, apartment,
               landmark, phone, lat, lng
        FROM public.customer_addresses
        WHERE id = %s AND household_id = %s
        LIMIT 1
        """,
        (payload.address_id, household_id),
    ).fetchone()
    if address is None:
        raise AddressNotFoundError(f"Address not found: {payload.address_id}")

    store_cfg = _get_store_public_config(conn, store_id)
    if not store_cfg["store_is_open"]:
        raise CommerceError("المتجر مغلق مؤقتًا لاستقبال الطلبات. يرجى المحاولة لاحقًا.")
    flags: StoreFeatureFlags = store_cfg["feature_flags"]
    if payload.payment_method == "cod" and not flags.enable_cod:
        raise CommerceError("الدفع عند الاستلام غير متاح حاليًا لهذا المتجر.")
    if payload.payment_method in ("instapay", "wallet", "mobile_wallet") and not flags.enable_instapay:
        raise CommerceError("الدفع عبر InstaPay / المحفظة غير متاح حاليًا لهذا المتجر.")

    gross_sales = Decimal("0.00")
    total_item_discount = Decimal("0.00")
    prepared_items: list[dict[str, Any]] = []
    for row in cart_rows:
        if not row["is_active"]:
            raise OfferOutOfStockError("One or more items in your cart are no longer active")
        qty = int(row["qty"])
        unit_price = Decimal(str(row["price_egp"])).quantize(_QUANT)
        unit_cost = Decimal(str(row["cost_price_egp"])).quantize(_QUANT)
        markdown_pct = Decimal(str(row["markdown_pct"])).quantize(_QUANT)
        sell_price = _compute_sell_price(unit_price, markdown_pct)
        line_gross = (unit_price * qty).quantize(_QUANT, rounding=ROUND_HALF_UP)
        line_discount = ((unit_price - sell_price) * qty).quantize(_QUANT, rounding=ROUND_HALF_UP)
        gross_sales += line_gross
        total_item_discount += line_discount
        prepared_items.append(
            {
                "store_offer_id": row["store_offer_id"],
                "product_id": row["product_id"],
                "qty": qty,
                "unit_price_egp": unit_price,
                "item_discount_egp": line_discount,
                "unit_cost_egp": unit_cost,
            }
        )

    net_subtotal = (gross_sales - total_item_discount).quantize(_QUANT, rounding=ROUND_HALF_UP)
    if store_cfg["min_order_egp"] > Decimal("0.00") and net_subtotal < store_cfg["min_order_egp"]:
        raise CommerceError(
            f"الحد الأدنى للطلب هو {store_cfg['min_order_egp']} ج.م (سلتك الحالية: {net_subtotal} ج.م)."
        )
    applied_offer: dict[str, Any] | None = None
    order_discount = Decimal("0.00")
    try:
        conn.execute("SAVEPOINT fw_offer_check")
        eligible_offers = list_eligible_offers_for_customer(
            conn, store_id=store_id, user_id=actor_user_id
        )
        best_o, best_d = compute_best_offer_discount(
            eligible_offers,
            [
                {
                    "store_offer_id": it["store_offer_id"],
                    "line_total_egp": (it["unit_price_egp"] * it["qty"] - it["item_discount_egp"]).quantize(_QUANT),
                }
                for it in prepared_items
            ],
            net_subtotal,
        )
        if best_o is not None and best_d > Decimal("0.00"):
            applied_offer = dict(best_o)
            order_discount = best_d
        conn.execute("RELEASE SAVEPOINT fw_offer_check")
    except Exception:
        try:
            conn.execute("ROLLBACK TO SAVEPOINT fw_offer_check")
        except Exception:
            pass
        applied_offer = None
        order_discount = Decimal("0.00")

    net_after_offer = max(Decimal("0.00"), net_subtotal - order_discount).quantize(_QUANT)
    delivery_fee = _effective_delivery_fee(
        net_after_offer,
        store_cfg["delivery_fee_egp"],
        store_cfg["free_delivery_threshold_egp"],
    )
    payable_total = (net_after_offer + delivery_fee).quantize(
        _QUANT, rounding=ROUND_HALF_UP
    )
    cairo_date = datetime.now(_CAIRO_TZ).strftime("%Y%m%d")
    order_number = f"FW-{cairo_date}-{uuid4().hex[:6].upper()}"

    snapshot: dict[str, Any] = {
        "label": address["label"],
        "district": address["district"],
        "street": address["street"],
        "building": address["building"],
        "floor": address["floor"],
        "apartment": address["apartment"],
        "landmark": address["landmark"],
        "phone": address["phone"],
        "lat": str(address["lat"]),
        "lng": str(address["lng"]),
    }
    if payload.payment_reference and payload.payment_reference.strip():
        snapshot["payment_reference"] = payload.payment_reference.strip()

    order_row = conn.execute(
        """
        INSERT INTO public.orders (
            cart_id, order_number, store_id, household_id, customer_id,
            address_snapshot_json, payment_method, gross_sales_egp,
            order_discount_egp, customer_delivery_fee_egp, payable_total_egp
        )
        VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s)
        RETURNING
            id, order_number, store_id, household_id, status, payment_method,
            gross_sales_egp, order_discount_egp, customer_delivery_fee_egp,
            payable_total_egp, created_at
        """,
        (
            cart_id,
            order_number,
            store_id,
            household_id,
            actor_user_id,
            json.dumps(snapshot),
            payload.payment_method,
            gross_sales.quantize(_QUANT),
            order_discount.quantize(_QUANT),
            delivery_fee,
            payable_total,
        ),
    ).fetchone()
    order_id: UUID = order_row["id"]

    inserted_items: list[CustomerOrderItemOut] = []
    for item in prepared_items:
        oi_row = conn.execute(
            """
            INSERT INTO public.order_items (
                order_id, store_offer_id, product_id, qty,
                unit_price_egp, item_discount_egp, unit_cost_egp
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            RETURNING id, product_id, qty, picked_qty, unit_price_egp, item_discount_egp
            """,
            (
                order_id,
                item["store_offer_id"],
                item["product_id"],
                item["qty"],
                item["unit_price_egp"],
                item["item_discount_egp"],
                item["unit_cost_egp"],
            ),
        ).fetchone()
        inserted_items.append(
            CustomerOrderItemOut(
                id=oi_row["id"],
                product_id=oi_row["product_id"],
                name_ar="",
                name_en=None,
                image_url=None,
                qty=oi_row["qty"],
                picked_qty=oi_row["picked_qty"],
                unit_price_egp=Decimal(str(oi_row["unit_price_egp"])).quantize(_QUANT),
                item_discount_egp=Decimal(str(oi_row["item_discount_egp"])).quantize(_QUANT),
                substitution_status="none",
            )
        )

    reservations = reserve_checkout_inventory(
        conn,
        actor_user_id=actor_user_id,
        order_id=order_id,
        enable_fefo_batches=flags.enable_fefo_batches,
    )

    final_status = order_row["status"]
    if payload.payment_method == "cod" and not flags.require_manual_order_confirm:
        confirmed = conn.execute(
            """
            UPDATE public.orders
            SET status = 'confirmed'
            WHERE id = %s AND customer_id = %s
            RETURNING status
            """,
            (order_id, actor_user_id),
        ).fetchone()
        final_status = confirmed["status"] if confirmed else "confirmed"

    conn.execute(
        """
        UPDATE public.carts
        SET status = 'checked_out'
        WHERE id = %s
        """,
        (cart_id,),
    )
    if applied_offer is not None and order_discount > Decimal("0.00"):
        try:
            conn.execute("SAVEPOINT fw_redemption")
            conn.execute(
                """
                INSERT INTO public.offer_redemptions (
                    offer_id, store_id, user_id, order_id, discount_applied_egp
                )
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (offer_id, order_id) DO NOTHING
                """,
                (applied_offer["id"], store_id, actor_user_id, order_id, order_discount),
            )
            conn.execute("RELEASE SAVEPOINT fw_redemption")
        except Exception:
            try:
                conn.execute("ROLLBACK TO SAVEPOINT fw_redemption")
            except Exception:
                pass
    send_notification(
        conn,
        user_id=actor_user_id,
        household_id=household_id,
        store_id=store_id,
        order_id=order_id,
        notification_type="order_status",
        title=f"تم استلام طلبك {order_number}",
        body="طلبك الآن بانتظار تأكيد المخزن قبل بدء التحضير.",
    )
    log_transaction_event(
        conn,
        event_type="order.created",
        user_id=actor_user_id,
        household_id=household_id,
        store_id=store_id,
        order_id=order_id,
        details={
            "order_number": order_number,
            "payment_method": payload.payment_method,
            "payable_total_egp": str(payable_total),
            "items_count": len(prepared_items),
        },
    )

    return OrderOut(
        id=order_row["id"],
        order_number=order_row["order_number"],
        store_id=order_row["store_id"],
        household_id=order_row["household_id"],
        status=final_status,
        payment_method=order_row["payment_method"],
        gross_sales_egp=Decimal(str(order_row["gross_sales_egp"])).quantize(_QUANT),
        order_discount_egp=Decimal(str(order_row["order_discount_egp"])).quantize(_QUANT),
        customer_delivery_fee_egp=Decimal(str(order_row["customer_delivery_fee_egp"])).quantize(_QUANT),
        payable_total_egp=Decimal(str(order_row["payable_total_egp"])).quantize(_QUANT),
        created_at=order_row["created_at"],
        items=inserted_items,
        reservations_count=len(reservations),
    )


def list_household_orders(conn: Any, household_id: UUID) -> list[OrderOut]:
    """List safe customer-visible orders (never selects `unit_cost_egp`)."""
    order_rows = conn.execute(
        """
        SELECT
            o.id, o.order_number, o.store_id, o.household_id, o.status, o.payment_method,
            o.gross_sales_egp, o.order_discount_egp, o.customer_delivery_fee_egp,
            o.payable_total_egp, o.dispatched_at, o.arrived_at_door_at, o.delivered_at,
            o.delivery_failed_at, o.delivery_failure_reason, o.driver_name, o.driver_phone,
            o.created_at,
            (ois.order_id IS NOT NULL) AS inventory_synced
        FROM public.orders o
        LEFT JOIN public.order_inventory_syncs ois ON ois.order_id = o.id
        WHERE o.household_id = %s
        ORDER BY o.created_at DESC
        LIMIT 25
        """,
        (household_id,),
    ).fetchall()
    if not order_rows:
        return []

    order_ids = [row["id"] for row in order_rows]
    item_rows = conn.execute(
        """
        SELECT
            oi.id,
            oi.order_id,
            oi.product_id,
            p.name_ar,
            p.name_en,
            p.image_url,
            oi.qty,
            oi.picked_qty,
            oi.unit_price_egp,
            oi.item_discount_egp,
            oi.substitution_status,
            oi.proposed_substitute_offer_id,
            oi.proposed_substitute_price_egp,
            oi.substitution_price_diff_egp,
            oi.substitution_reason,
            sp.name_ar AS proposed_substitute_name_ar,
            sp.name_en AS proposed_substitute_name_en
        FROM public.v_customer_order_items oi
        JOIN public.products p ON p.id = oi.product_id
        LEFT JOIN public.v_public_store_offers so ON so.store_offer_id = oi.proposed_substitute_offer_id
        LEFT JOIN public.products sp ON sp.id = so.product_id
        WHERE oi.order_id = ANY(%s)
        ORDER BY oi.id ASC
        """,
        (order_ids,),
    ).fetchall()

    items_by_order: dict[UUID, list[CustomerOrderItemOut]] = {}
    for row in item_rows:
        oid: UUID = row["order_id"]
        items_by_order.setdefault(oid, []).append(
            CustomerOrderItemOut(
                id=row["id"],
                product_id=row["product_id"],
                name_ar=row["name_ar"],
                name_en=row["name_en"],
                image_url=row["image_url"],
                qty=int(row["qty"]),
                picked_qty=int(row["picked_qty"]),
                unit_price_egp=Decimal(str(row["unit_price_egp"])).quantize(_QUANT),
                item_discount_egp=Decimal(str(row["item_discount_egp"])).quantize(_QUANT),
                substitution_status=row["substitution_status"],
                proposed_substitute_offer_id=row.get("proposed_substitute_offer_id"),
                proposed_substitute_price_egp=(
                    Decimal(str(row["proposed_substitute_price_egp"])).quantize(_QUANT)
                    if row.get("proposed_substitute_price_egp") is not None
                    else None
                ),
                substitution_price_diff_egp=(
                    Decimal(str(row["substitution_price_diff_egp"])).quantize(_QUANT)
                    if row.get("substitution_price_diff_egp") is not None
                    else None
                ),
                substitution_reason=row.get("substitution_reason"),
                proposed_substitute_name_ar=row.get("proposed_substitute_name_ar"),
                proposed_substitute_name_en=row.get("proposed_substitute_name_en"),
            )
        )

    return [
        OrderOut(
            id=row["id"],
            order_number=row["order_number"],
            store_id=row["store_id"],
            household_id=row["household_id"],
            status=row["status"],
            payment_method=row["payment_method"],
            gross_sales_egp=Decimal(str(row["gross_sales_egp"])).quantize(_QUANT),
            order_discount_egp=Decimal(str(row["order_discount_egp"])).quantize(_QUANT),
            customer_delivery_fee_egp=Decimal(str(row["customer_delivery_fee_egp"])).quantize(_QUANT),
            payable_total_egp=Decimal(str(row["payable_total_egp"])).quantize(_QUANT),
            dispatched_at=row.get("dispatched_at"),
            arrived_at_door_at=row.get("arrived_at_door_at"),
            delivered_at=row.get("delivered_at"),
            delivery_failed_at=row.get("delivery_failed_at"),
            delivery_failure_reason=row.get("delivery_failure_reason"),
            driver_name=row.get("driver_name"),
            driver_phone=row.get("driver_phone"),
            created_at=row["created_at"],
            items=items_by_order.get(row["id"], []),
            reservations_count=0,
            inventory_synced=bool(row.get("inventory_synced", False)),
        )
        for row in order_rows
    ]


def cancel_customer_order(
    conn: Any,
    *,
    household_id: UUID,
    actor_user_id: UUID,
    order_id: UUID,
    reason: str | None = None,
) -> dict[str, Any]:
    """Allow order owner to cancel pending/confirmed orders and release provisional holds."""
    order = conn.execute(
        """
        SELECT id, store_id, customer_id, order_number, status
        FROM public.orders
        WHERE id = %s AND household_id = %s AND customer_id = %s
        FOR UPDATE
        """,
        (order_id, household_id, actor_user_id),
    ).fetchone()
    if order is None:
        raise CommerceError("الطلب غير موجود أو لا تملك صلاحية إلغائه.")
    if order["status"] not in ("pending", "confirmed"):
        raise CommerceError("لا يمكن إلغاء الطلب بعد بدء التحضير.")

    resvs = conn.execute(
        """
        UPDATE public.inventory_reservations
        SET status = 'released'
        WHERE order_id = %s AND status = 'reserved'
        RETURNING store_offer_id, qty
        """,
        (order_id,),
    ).fetchall()
    for rv in resvs:
        conn.execute(
            "UPDATE public.store_offers SET reserved_qty = greatest(0, reserved_qty - %s) WHERE id = %s AND store_id = %s",
            (int(rv["qty"]), rv["store_offer_id"], order["store_id"]),
        )
    conn.execute(
        "UPDATE public.orders SET status = 'cancelled' WHERE id = %s AND customer_id = %s",
        (order_id, actor_user_id),
    )
    send_notification(
        conn,
        user_id=actor_user_id,
        household_id=household_id,
        store_id=order["store_id"],
        order_id=order_id,
        notification_type="order_status",
        title=f"تم إلغاء طلبك {order['order_number']}",
        body=(reason or "تم إلغاء الطلب بنجاح وتحرير المنتجات المحجوزة.").strip(),
    )
    log_transaction_event(
        conn,
        event_type="order.cancelled",
        user_id=actor_user_id,
        household_id=household_id,
        store_id=order["store_id"],
        order_id=order_id,
        details={"by": "customer", "reason": reason or ""},
    )
    return {"order_id": str(order_id), "status": "cancelled"}


def _resolve_ingredient_for_product(conn: Any, name_ar: str | None, name_en: str | None) -> dict[str, Any] | None:
    """Conservative fallback lookup by exact AR/EN ingredient or alias name."""
    candidates = [c.strip() for c in (name_en, name_ar) if c and c.strip()]
    for name in candidates:
        row = conn.execute(
            """
            SELECT i.id, i.canonical_unit, i.default_storage, i.name_ar, i.name_en
            FROM public.ingredients i
            WHERE i.is_active = true
              AND (
                  lower(i.name_en) = lower(%s)
                  OR lower(i.name_ar) = lower(%s)
                  OR EXISTS (
                      SELECT 1 FROM public.ingredient_aliases ia
                      WHERE ia.ingredient_id = i.id AND lower(ia.alias) = lower(%s)
                  )
              )
            ORDER BY i.id ASC
            LIMIT 1
            """,
            (name, name, name),
        ).fetchone()
        if row is not None:
            return row
    return None


def sync_order_to_inventory(
    conn: Any,
    *,
    actor_user_id: UUID,
    household_id: UUID,
    order_id: UUID,
) -> OrderInventorySyncOut:
    """Idempotently transfer an order's active items into `public.user_inventory`.

    Must run inside `db.rls_transaction(user_id=actor_user_id)` (`authenticated` role).
    Never mutates `public.orders`; records sync completion in `public.order_inventory_syncs`.
    Leaves `expires_at=None` (`unknown` derived expiry) per `AGENTS.md` Q10.
    """
    order = conn.execute(
        """
        SELECT id, status
        FROM public.orders
        WHERE id = %s AND household_id = %s
        LIMIT 1
        """,
        (order_id, household_id),
    ).fetchone()
    if order is None:
        raise LookupError(f"Order not found: {order_id}")
    if order["status"] == "cancelled":
        raise CommerceError("Cancelled orders cannot be synced to inventory")

    already = conn.execute(
        """
        SELECT order_id
        FROM public.order_inventory_syncs
        WHERE order_id = %s
        LIMIT 1
        """,
        (order_id,),
    ).fetchone()
    if already is not None:
        return OrderInventorySyncOut(
            order_id=order_id,
            already_synced=True,
            added_batches=[],
            skipped_items=[],
        )

    item_rows = conn.execute(
        """
        SELECT
            oi.product_id,
            oi.qty,
            p.name_ar,
            p.name_en,
            p.pack_size_value,
            p.pack_size_unit,
            pim.ingredient_id
        FROM public.v_customer_order_items oi
        JOIN public.products p ON p.id = oi.product_id
        LEFT JOIN LATERAL (
            SELECT ingredient_id
            FROM public.product_ingredient_matches
            WHERE product_id = p.id
            ORDER BY is_primary DESC, match_confidence DESC
            LIMIT 1
        ) pim ON true
        WHERE oi.order_id = %s
          AND oi.substitution_status <> 'replaced'
        ORDER BY oi.id ASC
        """,
        (order_id,),
    ).fetchall()

    prepared: list[dict[str, Any]] = []
    skipped_items: list[str] = []
    for row in item_rows:
        display_name = (row.get("name_ar") or row.get("name_en") or str(row["product_id"])).strip()
        ing_row: dict[str, Any] | None = None
        if row.get("ingredient_id") is not None:
            ing_row = conn.execute(
                """
                SELECT id, canonical_unit, default_storage, name_ar, name_en
                FROM public.ingredients
                WHERE id = %s AND is_active = true
                LIMIT 1
                """,
                (row["ingredient_id"],),
            ).fetchone()
        if ing_row is None:
            ing_row = _resolve_ingredient_for_product(conn, row.get("name_ar"), row.get("name_en"))
        if ing_row is None:
            skipped_items.append(display_name)
            continue

        canonical_unit = ing_row["canonical_unit"]
        item_qty = Decimal(int(row["qty"]))
        pack_val = row.get("pack_size_value")
        pack_unit = row.get("pack_size_unit")

        batch_qty: Decimal | None = None
        batch_unit: str = canonical_unit
        if pack_val is not None and Decimal(str(pack_val)) > 0 and pack_unit == canonical_unit:
            batch_qty = (Decimal(str(pack_val)) * item_qty).quantize(
                _QTY_QUANT, rounding=ROUND_HALF_UP
            )
            batch_unit = canonical_unit
        elif canonical_unit == "pcs":
            batch_qty = item_qty.quantize(_QTY_QUANT, rounding=ROUND_HALF_UP)
            batch_unit = "pcs"
        elif pack_val is not None and Decimal(str(pack_val)) > 0 and pack_unit:
            conversions = fetch_conversions_for_unit(
                conn,
                ingredient_id=ing_row["id"],
                from_unit=str(pack_unit),
                to_canonical_unit=canonical_unit,
            )
            try:
                batch_qty = convert_to_canonical(
                    quantity=(Decimal(str(pack_val)) * item_qty),
                    from_unit=str(pack_unit),
                    target_canonical_unit=canonical_unit,
                    conversions=conversions,
                    ingredient_id=ing_row["id"],
                )
                batch_unit = canonical_unit
            except (UnverifiedUnitConversionError, ValueError):
                batch_qty = None

        if batch_qty is None or batch_qty <= 0:
            skipped_items.append(display_name)
            continue

        prepared.append(
            {
                "ingredient_id": ing_row["id"],
                "product_id": row["product_id"],
                "quantity": batch_qty,
                "unit": batch_unit,
                "canonical_qty": batch_qty,
                "canonical_unit": canonical_unit,
                "storage_location": ing_row["default_storage"],
            }
        )

    if not prepared:
        return OrderInventorySyncOut(
            order_id=order_id,
            already_synced=False,
            added_batches=[],
            skipped_items=skipped_items,
        )

    claimed = conn.execute(
        """
        INSERT INTO public.order_inventory_syncs (
            order_id, household_id, synced_by, added_count, skipped_items
        )
        VALUES (%s, %s, %s, %s, %s::jsonb)
        ON CONFLICT (order_id) DO NOTHING
        RETURNING order_id
        """,
        (
            order_id,
            household_id,
            actor_user_id,
            len(prepared),
            json.dumps(skipped_items, ensure_ascii=False),
        ),
    ).fetchone()
    if claimed is None:
        return OrderInventorySyncOut(
            order_id=order_id,
            already_synced=True,
            added_batches=[],
            skipped_items=[],
        )

    today_cairo = datetime.now(_CAIRO_TZ).date()
    added_batches: list[InventoryBatchOut] = []
    for item in prepared:
        inserted = conn.execute(
            """
            INSERT INTO public.user_inventory (
                household_id, ingredient_id, product_id,
                quantity, unit, canonical_qty, canonical_unit,
                purchased_at, expires_at, storage_location, opened_at,
                identity_confidence, verification_status, source
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NULL, %s, NULL, 'confirmed', 'unverified', 'store_order')
            RETURNING id
            """,
            (
                household_id,
                item["ingredient_id"],
                item["product_id"],
                item["quantity"],
                item["unit"],
                item["canonical_qty"],
                item["canonical_unit"],
                today_cairo,
                item["storage_location"],
            ),
        ).fetchone()
        view_row = conn.execute(
            """
            SELECT
                inv.id, inv.household_id, inv.ingredient_id,
                i.name_ar AS ingredient_name_ar,
                i.name_en AS ingredient_name_en,
                inv.product_id, inv.quantity, inv.unit,
                inv.canonical_qty, inv.canonical_unit,
                inv.purchased_at, inv.expires_at, inv.storage_location,
                inv.opened_at, inv.is_opened, inv.identity_confidence,
                inv.verification_status, inv.source,
                inv.derived_expiry_status, inv.days_until_expiry,
                inv.created_at, inv.updated_at
            FROM public.v_user_inventory_status inv
            LEFT JOIN public.ingredients i ON i.id = inv.ingredient_id
            WHERE inv.id = %s AND inv.household_id = %s
            LIMIT 1
            """,
            (inserted["id"], household_id),
        ).fetchone()
        if view_row is not None:
            added_batches.append(InventoryBatchOut.model_validate(view_row))

    return OrderInventorySyncOut(
        order_id=order_id,
        already_synced=False,
        added_batches=added_batches,
        skipped_items=skipped_items,
    )
