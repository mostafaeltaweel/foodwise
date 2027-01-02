"""Omnichannel Store POS (`/pos`) & Admin System Recovery Service.

Enforces `AGENTS.md` §2 Principles 1-3 & §3 Q4/Q7/Q12:
- Pure Python `Decimal` math (zero floats, zero LLM math) for line totals,
  discounts, split payments, change due, Z-Report cash variance, and returns.
- Dedicated POS ledger (`pos_shifts`, `pos_cash_movements`, `pos_sales`,
  `pos_sale_items`, `pos_sale_returns`) unified with online `orders` inside
  `app_private.fn_authorized_daily_profit`.
- Strict cost privacy: `cost_price_egp` / `unit_cost_egp` are NEVER returned
  in POS catalog items, receipts, or cashier-scoped endpoints.
- Food-Safety Return Rule: `return_to_waste` posts `cogs_reversal_egp` AND a
  matching `waste_logs` entry (zero P&L double-counting).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import json
import math
import secrets
import time
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx

from app.config import get_settings
from app.schemas import (
    PosCashMovementCreate,
    PosCashMovementOut,
    PosCatalogItemOut,
    PosReturnCreate,
    PosReturnOut,
    PosSaleCreate,
    PosSaleItemOut,
    PosSaleOut,
    PosShiftCloseRequest,
    PosShiftOpenRequest,
    PosShiftOut,
    SystemRestartOut,
    SystemRestartRequest,
    SystemStatusOut,
)
from app.services.admin_bi import _get_actor_permissions
from app.services.barcode import barcode_lookup_variants
from app.services.observability import log_transaction_event
from app.services.rate_limit import reset_all_limiters
from app.services.store_ops import (
    StoreOpsError,
    StoreOpsForbiddenError,
    StoreOpsNotFoundError,
    _write_audit,
    run_inventory_reconciliation,
)

_MONEY = Decimal("0.01")
_QTY = Decimal("0.001")
_ZERO = Decimal("0.00")
_CAIRO_TZ = ZoneInfo("Africa/Cairo")


def _dec(value: Any, *, quant: Decimal = _MONEY) -> Decimal:
    if isinstance(value, bool) or isinstance(value, float):
        raise TypeError("Monetary/quantity math must use Decimal/NUMERIC, never float or bool")
    return Decimal(str(value)).quantize(quant, rounding=ROUND_HALF_UP)


def compute_pos_sale_totals(
    *,
    lines: Sequence[Mapping[str, Any]],
    order_discount_egp: Decimal,
    payment_method: str,
    cash_paid_egp: Decimal = _ZERO,
    card_paid_egp: Decimal = _ZERO,
    instapay_paid_egp: Decimal = _ZERO,
    tendered_cash_egp: Decimal | None = None,
) -> dict[str, Decimal]:
    """Validate and compute exact `Decimal` POS sale totals, split tender & change due."""
    if not lines:
        raise StoreOpsError("POS sale requires at least one line item")

    order_disc = _dec(order_discount_egp)
    if order_disc < _ZERO:
        raise StoreOpsError("Sale discount cannot be negative")

    gross = _ZERO
    line_discounts = _ZERO
    for idx, line in enumerate(lines):
        qty = _dec(line["qty"], quant=_QTY)
        unit_price = _dec(line["unit_price_egp"])
        item_disc = _dec(line.get("item_discount_egp", _ZERO))
        if qty <= Decimal("0.000") or unit_price <= _ZERO:
            raise StoreOpsError(f"Line {idx + 1}: qty and price must be positive")
        line_gross = (qty * unit_price).quantize(_MONEY, rounding=ROUND_HALF_UP)
        if item_disc < _ZERO or item_disc > line_gross:
            raise StoreOpsError(f"Line {idx + 1}: item discount exceeds line total")
        gross += line_gross
        line_discounts += item_disc

    total_discount = (line_discounts + order_disc).quantize(_MONEY, rounding=ROUND_HALF_UP)
    if total_discount > gross:
        raise StoreOpsError("Total discounts cannot exceed gross sale amount")
    net = (gross - total_discount).quantize(_MONEY, rounding=ROUND_HALF_UP)

    if payment_method == "cash":
        cash_paid = net
        card_paid = _ZERO
        instapay_paid = _ZERO
        tendered = _dec(tendered_cash_egp) if tendered_cash_egp is not None else net
        if tendered < net:
            raise StoreOpsError("Tendered cash is less than net sale total")
        change_due = (tendered - net).quantize(_MONEY, rounding=ROUND_HALF_UP)
    elif payment_method == "card":
        cash_paid = _ZERO
        card_paid = net
        instapay_paid = _ZERO
        tendered = _ZERO
        change_due = _ZERO
    elif payment_method in ("instapay", "wallet"):
        cash_paid = _ZERO
        card_paid = _ZERO
        instapay_paid = net
        tendered = _ZERO
        change_due = _ZERO
    elif payment_method == "split":
        cash_paid = _dec(cash_paid_egp)
        card_paid = _dec(card_paid_egp)
        instapay_paid = _dec(instapay_paid_egp)
        if cash_paid < _ZERO or card_paid < _ZERO or instapay_paid < _ZERO:
            raise StoreOpsError("Split payment components cannot be negative")
        if (cash_paid + card_paid + instapay_paid) != net:
            raise StoreOpsError(
                f"Split payment sum ({cash_paid + card_paid + instapay_paid}) must equal net total ({net})"
            )
        tendered = _dec(tendered_cash_egp) if tendered_cash_egp is not None else cash_paid
        if tendered < cash_paid:
            raise StoreOpsError("Tendered cash is less than cash portion of split payment")
        change_due = (tendered - cash_paid).quantize(_MONEY, rounding=ROUND_HALF_UP)
    else:
        raise StoreOpsError(f"Unsupported POS payment method: {payment_method}")

    return {
        "gross_sales_egp": gross.quantize(_MONEY, rounding=ROUND_HALF_UP),
        "discount_egp": total_discount,
        "net_sales_egp": net,
        "cash_paid_egp": cash_paid,
        "card_paid_egp": card_paid,
        "instapay_paid_egp": instapay_paid,
        "tendered_cash_egp": tendered,
        "change_due_egp": change_due,
    }


def compute_shift_expected_cash(
    *,
    opening_float_egp: Decimal,
    cash_sales_egp: Decimal,
    cash_refunds_egp: Decimal,
    paid_in_egp: Decimal,
    paid_out_egp: Decimal,
    counted_cash_egp: Decimal | None = None,
) -> dict[str, Decimal | None]:
    """Pure `Decimal` drawer Z-Report expected cash & variance calculation."""
    expected = (
        _dec(opening_float_egp)
        + _dec(cash_sales_egp)
        - _dec(cash_refunds_egp)
        + _dec(paid_in_egp)
        - _dec(paid_out_egp)
    ).quantize(_MONEY, rounding=ROUND_HALF_UP)
    if expected < _ZERO:
        expected = _ZERO
    variance: Decimal | None = None
    if counted_cash_egp is not None:
        variance = (_dec(counted_cash_egp) - expected).quantize(_MONEY, rounding=ROUND_HALF_UP)
    return {"expected_cash_egp": expected, "variance_egp": variance}


def compute_pos_return_amounts(
    *,
    original_qty: Decimal,
    unit_price_egp: Decimal,
    item_discount_egp: Decimal,
    unit_cost_egp: Decimal,
    return_qty: Decimal,
    already_returned_qty: Decimal,
) -> dict[str, Decimal]:
    """Pure `Decimal` proportional refund & COGS reversal for POS returns."""
    orig_q = _dec(original_qty, quant=_QTY)
    ret_q = _dec(return_qty, quant=_QTY)
    prev_q = _dec(already_returned_qty, quant=_QTY)
    if ret_q <= Decimal("0.000"):
        raise StoreOpsError("Return quantity must be positive")
    if prev_q + ret_q > orig_q:
        raise StoreOpsError("Return quantity exceeds remaining returnable quantity")

    orig_net_line = (
        (orig_q * _dec(unit_price_egp)).quantize(_MONEY, rounding=ROUND_HALF_UP)
        - _dec(item_discount_egp)
    )
    ratio = ret_q / orig_q
    sales_adj = (orig_net_line * ratio).quantize(_MONEY, rounding=ROUND_HALF_UP)
    if sales_adj < _ZERO:
        sales_adj = _ZERO
    cogs_rev = (ret_q * _dec(unit_cost_egp)).quantize(_MONEY, rounding=ROUND_HALF_UP)
    return {
        "sales_adjustment_egp": sales_adj,
        "cogs_reversal_egp": cogs_rev,
    }


def _generate_receipt_number() -> str:
    today = datetime.now(_CAIRO_TZ).strftime("%Y%m%d")
    return f"POS-{today}-{secrets.token_hex(3).upper()}"


def _require_pos_permission(conn: Any, store_id: UUID, user_id: UUID) -> tuple[str, Any]:
    role, perms = _get_actor_permissions(conn, store_id, user_id)
    if not (perms.can_operate_pos or role == "store_admin"):
        raise StoreOpsForbiddenError("Active cashier or store admin permission required")
    return role, perms


def _hydrate_shift(conn: Any, row: Mapping[str, Any]) -> PosShiftOut:
    shift_id = row["id"]
    agg = conn.execute(
        """
        SELECT
            count(*) AS sales_count,
            coalesce(sum(cash_paid_egp), 0)::numeric(12,2) AS cash_sales_egp,
            coalesce(sum(card_paid_egp), 0)::numeric(12,2) AS card_sales_egp,
            coalesce(sum(instapay_paid_egp), 0)::numeric(12,2) AS instapay_sales_egp
        FROM public.pos_sales
        WHERE shift_id = %s
        """,
        (shift_id,),
    ).fetchone() or {}
    ref_agg = conn.execute(
        """
        SELECT coalesce(sum(sales_adjustment_egp), 0)::numeric(12,2) AS cash_refunds_egp
        FROM public.pos_sale_returns
        WHERE shift_id = %s AND refund_method = 'cash'
        """,
        (shift_id,),
    ).fetchone() or {}
    mov_agg = conn.execute(
        """
        SELECT
            coalesce(sum(amount_egp) FILTER (WHERE movement_type = 'paid_in'), 0)::numeric(12,2) AS paid_in_egp,
            coalesce(sum(amount_egp) FILTER (WHERE movement_type = 'paid_out'), 0)::numeric(12,2) AS paid_out_egp
        FROM public.pos_cash_movements
        WHERE shift_id = %s
        """,
        (shift_id,),
    ).fetchone() or {}

    opening_float = _dec(row["opening_float_egp"])
    cash_sales = _dec(agg.get("cash_sales_egp") or "0.00")
    cash_refunds = _dec(ref_agg.get("cash_refunds_egp") or "0.00")
    paid_in = _dec(mov_agg.get("paid_in_egp") or "0.00")
    paid_out = _dec(mov_agg.get("paid_out_egp") or "0.00")
    calc = compute_shift_expected_cash(
        opening_float_egp=opening_float,
        cash_sales_egp=cash_sales,
        cash_refunds_egp=cash_refunds,
        paid_in_egp=paid_in,
        paid_out_egp=paid_out,
        counted_cash_egp=row.get("counted_cash_egp"),
    )
    expected = (
        _dec(row["expected_cash_egp"])
        if row.get("expected_cash_egp") is not None
        else calc["expected_cash_egp"]
    )
    variance = (
        _dec(row["variance_egp"])
        if row.get("variance_egp") is not None
        else calc["variance_egp"]
    )
    return PosShiftOut(
        id=shift_id,
        store_id=row["store_id"],
        cashier_id=row["cashier_id"],
        cashier_name=row.get("cashier_name") or "",
        status=row["status"],
        opening_float_egp=opening_float,
        expected_cash_egp=expected,
        counted_cash_egp=_dec(row["counted_cash_egp"]) if row.get("counted_cash_egp") is not None else None,
        variance_egp=variance,
        cash_sales_egp=cash_sales,
        card_sales_egp=_dec(agg.get("card_sales_egp") or "0.00"),
        instapay_sales_egp=_dec(agg.get("instapay_sales_egp") or "0.00"),
        cash_refunds_egp=cash_refunds,
        paid_in_egp=paid_in,
        paid_out_egp=paid_out,
        sales_count=int(agg.get("sales_count") or 0),
        notes=row.get("notes"),
        opened_at=row["opened_at"],
        closed_at=row.get("closed_at"),
        closed_by=row.get("closed_by"),
    )


def get_active_pos_shift(conn: Any, *, store_id: UUID, actor_user_id: UUID) -> PosShiftOut | None:
    role, perms = _require_pos_permission(conn, store_id, actor_user_id)
    row = conn.execute(
        """
        SELECT s.*, coalesce(p.full_name, '') AS cashier_name
        FROM public.pos_shifts s
        LEFT JOIN public.profiles p ON p.id = s.cashier_id
        WHERE s.store_id = %s AND s.cashier_id = %s AND s.status = 'open'
        LIMIT 1
        """,
        (store_id, actor_user_id),
    ).fetchone()
    if row is None:
        return None
    out = _hydrate_shift(conn, row)
    # Blind Cash Drop: hide expected cash on open shifts unless supervisor/admin
    if out.status == "open" and not (
        perms.can_settle_cash or perms.can_view_costs or role == "store_admin"
    ):
        out.expected_cash_egp = None
    return out


def open_pos_shift(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    payload: PosShiftOpenRequest,
) -> PosShiftOut:
    role, _ = _require_pos_permission(conn, store_id, actor_user_id)
    existing = conn.execute(
        "SELECT id FROM public.pos_shifts WHERE store_id = %s AND cashier_id = %s AND status = 'open'",
        (store_id, actor_user_id),
    ).fetchone()
    if existing:
        raise StoreOpsError("You already have an open POS shift in this store")

    row = conn.execute(
        """
        INSERT INTO public.pos_shifts (store_id, cashier_id, opening_float_egp, notes)
        VALUES (%s, %s, %s, %s)
        RETURNING *
        """,
        (store_id, actor_user_id, payload.opening_float_egp, payload.notes),
    ).fetchone()
    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=role,
        action="pos_shift.opened",
        entity_type="pos_shifts",
        entity_id=row["id"],
        after_json={"opening_float_egp": str(payload.opening_float_egp)},
    )
    log_transaction_event(
        conn,
        event_type="pos_shift.opened",
        user_id=actor_user_id,
        store_id=store_id,
        details={"shift_id": str(row["id"]), "opening_float_egp": str(payload.opening_float_egp)},
    )
    return _hydrate_shift(conn, row)


def record_cash_movement(
    conn: Any,
    *,
    store_id: UUID,
    shift_id: UUID,
    actor_user_id: UUID,
    payload: PosCashMovementCreate,
) -> PosCashMovementOut:
    role, perms = _require_pos_permission(conn, store_id, actor_user_id)
    if payload.movement_type == "paid_out" and not (
        perms.can_settle_cash or role == "store_admin"
    ):
        raise StoreOpsForbiddenError(
            "Cash drawer paid_out requires can_settle_cash or store_admin permission."
        )
    shift = conn.execute(
        "SELECT id, status FROM public.pos_shifts WHERE id = %s AND store_id = %s FOR UPDATE",
        (shift_id, store_id),
    ).fetchone()
    if shift is None:
        raise StoreOpsNotFoundError("POS shift not found")
    if shift["status"] != "open":
        raise StoreOpsError("Cannot record drawer movement on a closed shift")

    row = conn.execute(
        """
        INSERT INTO public.pos_cash_movements (shift_id, store_id, movement_type, amount_egp, reason, actor_id)
        VALUES (%s, %s, %s, %s, %s, %s)
        RETURNING *
        """,
        (shift_id, store_id, payload.movement_type, payload.amount_egp, payload.reason.strip(), actor_user_id),
    ).fetchone()
    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=role,
        action=f"pos_cash.{payload.movement_type}",
        entity_type="pos_cash_movements",
        entity_id=row["id"],
        after_json={
            "shift_id": str(shift_id),
            "amount_egp": str(payload.amount_egp),
            "reason": payload.reason.strip(),
        },
    )
    return PosCashMovementOut.model_validate(dict(row))


def close_pos_shift(
    conn: Any,
    *,
    store_id: UUID,
    shift_id: UUID,
    actor_user_id: UUID,
    payload: PosShiftCloseRequest,
) -> PosShiftOut:
    role, perms = _require_pos_permission(conn, store_id, actor_user_id)
    shift = conn.execute(
        """
        SELECT s.*, coalesce(p.full_name, '') AS cashier_name
        FROM public.pos_shifts s
        LEFT JOIN public.profiles p ON p.id = s.cashier_id
        WHERE s.id = %s AND s.store_id = %s
        FOR UPDATE OF s
        """,
        (shift_id, store_id),
    ).fetchone()
    if shift is None:
        raise StoreOpsNotFoundError("POS shift not found")
    if shift["status"] != "open":
        raise StoreOpsError("POS shift is already closed")
    if shift["cashier_id"] != actor_user_id and not (perms.can_settle_cash or role == "store_admin"):
        raise StoreOpsForbiddenError("Only the shift cashier or cash supervisor may close this shift")

    live = _hydrate_shift(conn, shift)
    expected = live.expected_cash_egp if live.expected_cash_egp is not None else _ZERO
    updated = conn.execute(
        """
        UPDATE public.pos_shifts
        SET status = 'closed',
            expected_cash_egp = %s,
            counted_cash_egp = %s,
            notes = coalesce(%s, notes),
            closed_at = now(),
            closed_by = %s
        WHERE id = %s AND store_id = %s
        RETURNING *
        """,
        (expected, payload.counted_cash_egp, payload.notes, actor_user_id, shift_id, store_id),
    ).fetchone()
    updated["cashier_name"] = shift.get("cashier_name") or ""
    out = _hydrate_shift(conn, updated)
    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=role,
        action="pos_shift.closed",
        entity_type="pos_shifts",
        entity_id=shift_id,
        after_json={
            "expected_cash_egp": str(out.expected_cash_egp),
            "counted_cash_egp": str(out.counted_cash_egp),
            "variance_egp": str(out.variance_egp),
            "sales_count": out.sales_count,
        },
    )
    log_transaction_event(
        conn,
        event_type="pos_shift.closed",
        user_id=actor_user_id,
        store_id=store_id,
        details={
            "shift_id": str(shift_id),
            "variance_egp": str(out.variance_egp),
            "sales_count": out.sales_count,
        },
    )
    return out


def list_pos_shifts(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    limit: int = 25,
) -> list[PosShiftOut]:
    role, perms = _require_pos_permission(conn, store_id, actor_user_id)
    can_see_all = bool(perms.can_settle_cash or perms.can_view_costs or role == "store_admin")
    params: list[Any] = [store_id]
    owner_filter = ""
    if not can_see_all:
        owner_filter = "AND s.cashier_id = %s"
        params.append(actor_user_id)
    params.append(max(1, min(limit, 100)))
    rows = conn.execute(
        f"""
        SELECT s.*, coalesce(p.full_name, '') AS cashier_name
        FROM public.pos_shifts s
        LEFT JOIN public.profiles p ON p.id = s.cashier_id
        WHERE s.store_id = %s {owner_filter}
        ORDER BY s.opened_at DESC
        LIMIT %s
        """,
        tuple(params),
    ).fetchall()
    shifts_out: list[PosShiftOut] = []
    for r in rows:
        sh = _hydrate_shift(conn, r)
        if sh.status == "open" and not can_see_all:
            sh.expected_cash_egp = None
        shifts_out.append(sh)
    return shifts_out


def list_pos_catalog(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    q: str | None = None,
    barcode: str | None = None,
    limit: int = 60,
) -> list[PosCatalogItemOut]:
    """Return sellable store items for POS — NEVER returns `cost_price_egp`."""
    _require_pos_permission(conn, store_id, actor_user_id)
    where = ["so.store_id = %s", "so.is_active = true"]
    params: list[Any] = [store_id]

    if barcode and barcode.strip():
        variants = list(barcode_lookup_variants(barcode.strip()))
        where.append("p.barcode = ANY(%s)")
        params.append(variants)
    elif q and q.strip():
        like = f"%{q.strip()}%"
        where.append("(p.name_ar ILIKE %s OR coalesce(p.name_en, '') ILIKE %s OR coalesce(p.brand, '') ILIKE %s OR coalesce(p.barcode, '') ILIKE %s)")
        params.extend([like, like, like, like])

    params.append(max(1, min(limit, 120)))
    rows = conn.execute(
        f"""
        SELECT
            so.id AS store_offer_id,
            so.product_id,
            p.name_ar,
            p.name_en,
            p.brand,
            p.barcode,
            p.image_url,
            so.price_egp,
            app_private.fn_public_sellable_qty(so.id) AS sellable_qty,
            p.pack_size_value AS package_quantity,
            p.pack_size_unit AS package_unit
        FROM public.store_offers so
        JOIN public.products p ON p.id = so.product_id
        WHERE {' AND '.join(where)}
        ORDER BY p.name_ar ASC
        LIMIT %s
        """,
        tuple(params),
    ).fetchall()
    return [
        PosCatalogItemOut(
            store_offer_id=r["store_offer_id"],
            product_id=r["product_id"],
            name_ar=r["name_ar"],
            name_en=r.get("name_en"),
            brand=r.get("brand"),
            barcode=r.get("barcode"),
            image_url=r.get("image_url"),
            price_egp=_dec(r["price_egp"]),
            sellable_qty=int(r.get("sellable_qty") or 0),
            package_quantity=Decimal(str(r["package_quantity"])) if r.get("package_quantity") is not None else None,
            package_unit=r.get("package_unit"),
        )
        for r in rows
    ]


def _hydrate_sale(conn: Any, row: Mapping[str, Any]) -> PosSaleOut:
    items = conn.execute(
        """
        SELECT
            psi.id, psi.sale_id, psi.store_offer_id, psi.product_id,
            p.name_ar AS product_name_ar, p.name_en AS product_name_en,
            p.barcode, psi.qty, psi.unit_price_egp,
            psi.item_discount_egp, psi.returned_qty
        FROM public.pos_sale_items psi
        JOIN public.products p ON p.id = psi.product_id
        WHERE psi.sale_id = %s
        ORDER BY psi.created_at ASC
        """,
        (row["id"],),
    ).fetchall()
    item_outs: list[PosSaleItemOut] = []
    for it in items:
        q = _dec(it["qty"], quant=_QTY)
        up = _dec(it["unit_price_egp"])
        disc = _dec(it["item_discount_egp"])
        line_total = ((q * up).quantize(_MONEY, rounding=ROUND_HALF_UP) - disc).quantize(_MONEY)
        item_outs.append(
            PosSaleItemOut(
                id=it["id"],
                sale_id=it["sale_id"],
                store_offer_id=it["store_offer_id"],
                product_id=it["product_id"],
                product_name_ar=it["product_name_ar"],
                product_name_en=it.get("product_name_en"),
                barcode=it.get("barcode"),
                qty=q,
                unit_price_egp=up,
                item_discount_egp=disc,
                line_total_egp=line_total,
                returned_qty=_dec(it.get("returned_qty") or "0.000", quant=_QTY),
            )
        )
    return PosSaleOut(
        id=row["id"],
        store_id=row["store_id"],
        shift_id=row["shift_id"],
        receipt_number=row["receipt_number"],
        cashier_id=row["cashier_id"],
        cashier_name=row.get("cashier_name") or "",
        customer_id=row.get("customer_id"),
        customer_name=row.get("customer_name"),
        customer_phone=row.get("customer_phone"),
        status=row["status"],
        payment_method=row["payment_method"],
        gross_sales_egp=_dec(row["gross_sales_egp"]),
        discount_egp=_dec(row["discount_egp"]),
        net_sales_egp=_dec(row["net_sales_egp"]),
        cash_paid_egp=_dec(row["cash_paid_egp"]),
        card_paid_egp=_dec(row["card_paid_egp"]),
        instapay_paid_egp=_dec(row["instapay_paid_egp"]),
        tendered_cash_egp=_dec(row["tendered_cash_egp"]),
        change_due_egp=_dec(row["change_due_egp"]),
        payment_reference=row.get("payment_reference"),
        notes=row.get("notes"),
        created_at=row["created_at"],
        items=item_outs,
    )


def create_pos_sale(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    payload: PosSaleCreate,
) -> PosSaleOut:
    role, perms = _require_pos_permission(conn, store_id, actor_user_id)
    has_manual_discount = payload.discount_egp > _ZERO or any(
        li.item_discount_egp > _ZERO for li in payload.items
    )
    if has_manual_discount and not (perms.can_edit_prices or role == "store_admin"):
        raise StoreOpsForbiddenError(
            "Applying ad-hoc POS discounts requires can_edit_prices or store_admin permission."
        )
    shift = conn.execute(
        "SELECT id, cashier_id, status FROM public.pos_shifts WHERE id = %s AND store_id = %s FOR UPDATE",
        (payload.shift_id, store_id),
    ).fetchone()
    if shift is None:
        raise StoreOpsNotFoundError("POS shift not found")
    if shift["status"] != "open":
        raise StoreOpsError("POS shift is closed — open a new shift before selling")
    if shift["cashier_id"] != actor_user_id and role != "store_admin":
        raise StoreOpsForbiddenError("Cannot ring sales under another cashier's shift")

    settings_row = conn.execute(
        "SELECT feature_flags FROM public.store_settings WHERE store_id = %s",
        (store_id,),
    ).fetchone()
    flags = (settings_row.get("feature_flags") if settings_row else None) or {}
    if not flags.get("enable_pos", True):
        raise StoreOpsError("POS module is currently disabled in Store Settings")
    fefo_enabled = bool(flags.get("enable_fefo_batches", True))

    # Optional customer lookup via scoped helper
    customer_id: UUID | None = None
    customer_name: str | None = None
    customer_phone: str | None = None
    if payload.customer_query and payload.customer_query.strip():
        q_str = payload.customer_query.strip()
        cust = conn.execute(
            "SELECT id, full_name, phone FROM app_private.fn_find_customer_for_pos(%s, %s)",
            (store_id, q_str),
        ).fetchone()
        if cust:
            customer_id = cust["id"]
            customer_name = cust.get("full_name")
            customer_phone = cust.get("phone")
        else:
            customer_phone = q_str[:32]

    # Lock store offers in deterministic order to avoid deadlocks
    offer_ids = sorted({str(li.store_offer_id) for li in payload.items})
    offer_rows = conn.execute(
        """
        SELECT so.id, so.product_id, so.price_egp, so.cost_price_egp,
               so.on_hand_qty, so.reserved_qty, so.is_active,
               app_private.fn_public_sellable_qty(so.id) AS sellable_qty
        FROM public.store_offers so
        WHERE so.store_id = %s AND so.id = ANY(%s::uuid[])
        FOR UPDATE
        """,
        (store_id, offer_ids),
    ).fetchall()
    offers_by_id = {str(r["id"]): r for r in offer_rows}

    resolved_lines: list[dict[str, Any]] = []
    for li in payload.items:
        offer = offers_by_id.get(str(li.store_offer_id))
        if offer is None or not offer["is_active"]:
            raise StoreOpsNotFoundError(f"Store offer {li.store_offer_id} not found or inactive")
        need_units = math.ceil(float(li.qty))
        sellable = int(offer.get("sellable_qty") or 0)
        if sellable < need_units:
            raise StoreOpsError(
                f"Insufficient stock for offer {li.store_offer_id}: need {need_units}, sellable {sellable}"
            )
        resolved_lines.append(
            {
                "store_offer_id": offer["id"],
                "product_id": offer["product_id"],
                "qty": li.qty,
                "need_units": need_units,
                "unit_price_egp": _dec(offer["price_egp"]),
                "item_discount_egp": _dec(li.item_discount_egp),
                "fallback_cost_egp": _dec(offer["cost_price_egp"]),
            }
        )

    totals = compute_pos_sale_totals(
        lines=resolved_lines,
        order_discount_egp=payload.discount_egp,
        payment_method=payload.payment_method,
        cash_paid_egp=payload.cash_paid_egp,
        card_paid_egp=payload.card_paid_egp,
        instapay_paid_egp=payload.instapay_paid_egp,
        tendered_cash_egp=payload.tendered_cash_egp,
    )

    # Deduct inventory (FEFO batch deduction when enabled, else direct on_hand_qty)
    today = datetime.now(_CAIRO_TZ).date()
    for line in resolved_lines:
        need = line["need_units"]
        if fefo_enabled:
            batches = conn.execute(
                """
                SELECT id, on_hand_qty, unit_cost_egp
                FROM public.store_inventory_batches
                WHERE store_id = %s AND store_offer_id = %s
                  AND on_hand_qty > 0
                  AND verification_status = 'verified'
                  AND expires_at IS NOT NULL
                  AND expires_at >= %s
                ORDER BY expires_at ASC, received_at ASC, id ASC
                FOR UPDATE
                """,
                (store_id, line["store_offer_id"], today),
            ).fetchall()
            rem = need
            weighted_cost_total = _ZERO
            allocated_total = 0
            for b in batches:
                if rem <= 0:
                    break
                take = min(int(b["on_hand_qty"]), rem)
                conn.execute(
                    "UPDATE public.store_inventory_batches SET on_hand_qty = on_hand_qty - %s WHERE id = %s",
                    (take, b["id"]),
                )
                weighted_cost_total += (_dec(b["unit_cost_egp"]) * take)
                allocated_total += take
                rem -= take
            if rem > 0:
                raise StoreOpsError("Insufficient verified unexpired batches during FEFO POS deduction")
            line["unit_cost_egp"] = (weighted_cost_total / Decimal(allocated_total)).quantize(
                _MONEY, rounding=ROUND_HALF_UP
            )
        else:
            line["unit_cost_egp"] = line["fallback_cost_egp"]

        conn.execute(
            "UPDATE public.store_offers SET on_hand_qty = greatest(0, on_hand_qty - %s) WHERE id = %s",
            (need, line["store_offer_id"]),
        )

    receipt_number = _generate_receipt_number()
    sale_row = conn.execute(
        """
        INSERT INTO public.pos_sales (
            store_id, shift_id, receipt_number, cashier_id, customer_id, customer_phone,
            status, payment_method, gross_sales_egp, discount_egp, net_sales_egp,
            cash_paid_egp, card_paid_egp, instapay_paid_egp,
            tendered_cash_egp, change_due_egp, payment_reference, notes
        )
        VALUES (%s, %s, %s, %s, %s, %s, 'completed', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING *
        """,
        (
            store_id,
            payload.shift_id,
            receipt_number,
            actor_user_id,
            customer_id,
            customer_phone,
            payload.payment_method,
            totals["gross_sales_egp"],
            totals["discount_egp"],
            totals["net_sales_egp"],
            totals["cash_paid_egp"],
            totals["card_paid_egp"],
            totals["instapay_paid_egp"],
            totals["tendered_cash_egp"],
            totals["change_due_egp"],
            payload.payment_reference.strip() if payload.payment_reference else None,
            payload.notes.strip() if payload.notes else None,
        ),
    ).fetchone()

    for line in resolved_lines:
        conn.execute(
            """
            INSERT INTO public.pos_sale_items (
                sale_id, store_id, store_offer_id, product_id,
                qty, unit_price_egp, item_discount_egp, unit_cost_egp
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                sale_row["id"],
                store_id,
                line["store_offer_id"],
                line["product_id"],
                line["qty"],
                line["unit_price_egp"],
                line["item_discount_egp"],
                line["unit_cost_egp"],
            ),
        )

    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=role,
        action="pos_sale.created",
        entity_type="pos_sales",
        entity_id=sale_row["id"],
        after_json={
            "receipt_number": receipt_number,
            "payment_method": payload.payment_method,
            "net_sales_egp": str(totals["net_sales_egp"]),
            "items_count": len(resolved_lines),
        },
    )
    log_transaction_event(
        conn,
        event_type="pos_sale.created",
        user_id=customer_id or actor_user_id,
        store_id=store_id,
        details={
            "receipt_number": receipt_number,
            "net_sales_egp": str(totals["net_sales_egp"]),
            "payment_method": payload.payment_method,
        },
    )
    sale_row["customer_name"] = customer_name
    return _hydrate_sale(conn, sale_row)


def list_pos_sales(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    q: str | None = None,
    limit: int = 30,
) -> list[PosSaleOut]:
    _require_pos_permission(conn, store_id, actor_user_id)
    where = ["ps.store_id = %s"]
    params: list[Any] = [store_id]
    if q and q.strip():
        like = f"%{q.strip()}%"
        where.append("(ps.receipt_number ILIKE %s OR coalesce(ps.customer_phone, '') ILIKE %s)")
        params.extend([like, like])
    params.append(max(1, min(limit, 100)))
    rows = conn.execute(
        f"""
        SELECT ps.*, coalesce(c.full_name, '') AS cashier_name, cu.full_name AS customer_name
        FROM public.pos_sales ps
        LEFT JOIN public.profiles c ON c.id = ps.cashier_id
        LEFT JOIN public.profiles cu ON cu.id = ps.customer_id
        WHERE {' AND '.join(where)}
        ORDER BY ps.created_at DESC
        LIMIT %s
        """,
        tuple(params),
    ).fetchall()
    return [_hydrate_sale(conn, r) for r in rows]


def create_pos_return(
    conn: Any,
    *,
    store_id: UUID,
    sale_id: UUID,
    actor_user_id: UUID,
    payload: PosReturnCreate,
) -> PosReturnOut:
    role, perms = _require_pos_permission(conn, store_id, actor_user_id)
    if not (perms.can_cancel_orders or perms.can_settle_cash or role == "store_admin"):
        raise StoreOpsForbiddenError(
            "POS returns/refunds require can_cancel_orders, can_settle_cash, or store_admin permission."
        )
    item = conn.execute(
        """
        SELECT psi.*, ps.status AS sale_status, ps.receipt_number
        FROM public.pos_sale_items psi
        JOIN public.pos_sales ps ON ps.id = psi.sale_id
        WHERE psi.id = %s AND psi.sale_id = %s AND psi.store_id = %s
        FOR UPDATE OF psi, ps
        """,
        (payload.sale_item_id, sale_id, store_id),
    ).fetchone()
    if item is None:
        raise StoreOpsNotFoundError("POS sale item not found")

    amounts = compute_pos_return_amounts(
        original_qty=_dec(item["qty"], quant=_QTY),
        unit_price_egp=_dec(item["unit_price_egp"]),
        item_discount_egp=_dec(item["item_discount_egp"]),
        unit_cost_egp=_dec(item["unit_cost_egp"]),
        return_qty=payload.qty,
        already_returned_qty=_dec(item["returned_qty"], quant=_QTY),
    )

    ret_row = conn.execute(
        """
        INSERT INTO public.pos_sale_returns (
            store_id, sale_id, sale_item_id, shift_id, qty,
            disposition, refund_method, sales_adjustment_egp,
            cogs_reversal_egp, reason, actor_id
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING *
        """,
        (
            store_id,
            sale_id,
            payload.sale_item_id,
            payload.shift_id,
            payload.qty,
            payload.disposition,
            payload.refund_method,
            amounts["sales_adjustment_egp"],
            amounts["cogs_reversal_egp"],
            payload.reason.strip(),
            actor_user_id,
        ),
    ).fetchone()

    conn.execute(
        "UPDATE public.pos_sale_items SET returned_qty = returned_qty + %s WHERE id = %s",
        (payload.qty, payload.sale_item_id),
    )

    # Food-Safety Return Rule (zero double-counting!)
    if payload.disposition == "return_to_waste":
        int_qty = max(1, math.ceil(float(payload.qty)))
        scaled_unit_cost = max(
            Decimal("0.01"),
            (amounts["cogs_reversal_egp"] / Decimal(int_qty)).quantize(_MONEY, rounding=ROUND_HALF_UP),
        )
        conn.execute(
            """
            INSERT INTO public.waste_logs (
                store_id, store_offer_id, qty, unit_cost_egp, reason, notes, logged_by
            )
            VALUES (%s, %s, %s, %s, 'returned_perishable', %s, %s)
            """,
            (
                store_id,
                item["store_offer_id"],
                int_qty,
                scaled_unit_cost,
                f"POS Return {item['receipt_number']}: {payload.reason.strip()}",
                actor_user_id,
            ),
        )
    else:
        restock_qty = max(1, math.ceil(float(payload.qty)))
        conn.execute(
            "UPDATE public.store_offers SET on_hand_qty = on_hand_qty + %s WHERE id = %s",
            (restock_qty, item["store_offer_id"]),
        )

    rem_check = conn.execute(
        """
        SELECT
            coalesce(sum(qty - returned_qty), 0) AS remaining,
            coalesce(sum(returned_qty), 0) AS total_returned
        FROM public.pos_sale_items
        WHERE sale_id = %s
        """,
        (sale_id,),
    ).fetchone()
    new_status = "completed"
    if rem_check and Decimal(str(rem_check["remaining"])) <= Decimal("0"):
        new_status = "refunded"
    elif rem_check and Decimal(str(rem_check["total_returned"])) > Decimal("0"):
        new_status = "partially_refunded"

    conn.execute(
        "UPDATE public.pos_sales SET status = %s WHERE id = %s",
        (new_status, sale_id),
    )
    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=role,
        action="pos_return.created",
        entity_type="pos_sale_returns",
        entity_id=ret_row["id"],
        after_json={
            "sale_id": str(sale_id),
            "qty": str(payload.qty),
            "disposition": payload.disposition,
            "sales_adjustment_egp": str(amounts["sales_adjustment_egp"]),
            "cogs_reversal_egp": str(amounts["cogs_reversal_egp"]),
            "sale_status": new_status,
        },
    )
    return PosReturnOut(
        id=ret_row["id"],
        store_id=ret_row["store_id"],
        sale_id=ret_row["sale_id"],
        sale_item_id=ret_row["sale_item_id"],
        shift_id=ret_row.get("shift_id"),
        qty=_dec(ret_row["qty"], quant=_QTY),
        disposition=ret_row["disposition"],
        refund_method=ret_row["refund_method"],
        sales_adjustment_egp=amounts["sales_adjustment_egp"],
        cogs_reversal_egp=amounts["cogs_reversal_egp"],
        reason=ret_row["reason"],
        actor_id=ret_row["actor_id"],
        sale_status=new_status,
        created_at=ret_row["created_at"],
    )


def list_customer_pos_sales(conn: Any, *, limit: int = 25) -> list[PosSaleOut]:
    """Return authenticated customer's own linked POS receipts (RLS-enforced, NO costs)."""
    rows = conn.execute(
        """
        SELECT ps.*, '' AS cashier_name, NULL AS customer_name
        FROM public.pos_sales ps
        ORDER BY ps.created_at DESC
        LIMIT %s
        """,
        (max(1, min(limit, 50)),),
    ).fetchall()
    return [_hydrate_sale(conn, r) for r in rows]


# ---------------------------------------------------------------------------
# Admin System Recovery & Restart Center (`store_admin` only)
# ---------------------------------------------------------------------------
def get_system_status(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    pool: Any = None,
) -> SystemStatusOut:
    role, _ = _get_actor_permissions(conn, store_id, actor_user_id)
    if role != "store_admin":
        raise StoreOpsForbiddenError("Only store_admin may view system recovery status")

    t0 = time.perf_counter()
    conn.execute("SELECT 1").fetchone()
    latency_ms = max(0, int((time.perf_counter() - t0) * 1000))

    ss = conn.execute(
        """
        SELECT client_app_version, maintenance_mode, maintenance_message_ar,
               maintenance_message_en, last_system_restart_at
        FROM public.store_settings
        WHERE store_id = %s
        """,
        (store_id,),
    ).fetchone() or {}
    open_shifts = conn.execute(
        "SELECT count(*) AS cnt FROM public.pos_shifts WHERE store_id = %s AND status = 'open'",
        (store_id,),
    ).fetchone() or {}

    pool_size = 0
    pool_available = 0
    if pool is not None and hasattr(pool, "get_stats"):
        try:
            stats = pool.get_stats()
            pool_size = int(stats.get("pool_size", 0))
            pool_available = int(stats.get("pool_available", 0))
        except Exception:
            pass

    cfg = get_settings()
    return SystemStatusOut(
        store_id=store_id,
        db_ok=True,
        db_latency_ms=latency_ms,
        pool_size=pool_size,
        pool_available=pool_available,
        client_app_version=int(ss.get("client_app_version") or 1),
        maintenance_mode=bool(ss.get("maintenance_mode", False)),
        maintenance_message_ar=ss.get("maintenance_message_ar"),
        maintenance_message_en=ss.get("maintenance_message_en"),
        last_system_restart_at=ss.get("last_system_restart_at"),
        open_pos_shifts=int(open_shifts.get("cnt") or 0),
        vercel_deploy_hook_configured=cfg.vercel_deploy_hook_url is not None,
        server_time_utc=datetime.now(timezone.utc),
    )


def execute_system_restart(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    payload: SystemRestartRequest,
) -> SystemRestartOut:
    role, _ = _get_actor_permissions(conn, store_id, actor_user_id)
    if role != "store_admin":
        raise StoreOpsForbiddenError("Only store_admin may execute system restart actions")

    now = datetime.now(timezone.utc)
    released_reservations = 0
    cleared_limiters = 0
    redeploy_triggered = False

    if payload.action == "soft_recovery":
        cleared_limiters = reset_all_limiters()
        get_settings.cache_clear()
        get_settings()
        report = run_inventory_reconciliation(conn, store_id=store_id, actor_user_id=actor_user_id)
        released_reservations = report.expired_reservations_released
        ss = conn.execute(
            """
            UPDATE public.store_settings
            SET last_system_restart_at = %s, last_system_restart_by = %s
            WHERE store_id = %s
            RETURNING client_app_version, maintenance_mode
            """,
            (now, actor_user_id, store_id),
        ).fetchone()
        msg_ar = f"تم إنعاش السيرفر: تصفير {cleared_limiters} مفتاح حظر وتحرير {released_reservations} حجز منتهٍ."
        msg_en = f"Soft recovery complete: cleared {cleared_limiters} rate-limit buckets and released {released_reservations} expired holds."
    elif payload.action == "force_client_reload":
        assignments = [
            "client_app_version = client_app_version + 1",
            "last_system_restart_at = %s",
            "last_system_restart_by = %s",
        ]
        params: list[Any] = [now, actor_user_id]
        if payload.maintenance_mode is not None:
            assignments.append("maintenance_mode = %s")
            params.append(payload.maintenance_mode)
        if "maintenance_message_ar" in payload.model_fields_set:
            assignments.append("maintenance_message_ar = %s")
            params.append(payload.maintenance_message_ar)
        if "maintenance_message_en" in payload.model_fields_set:
            assignments.append("maintenance_message_en = %s")
            params.append(payload.maintenance_message_en)
        params.append(store_id)
        ss = conn.execute(
            f"""
            UPDATE public.store_settings
            SET {', '.join(assignments)}
            WHERE store_id = %s
            RETURNING client_app_version, maintenance_mode
            """,
            tuple(params),
        ).fetchone()
        msg_ar = f"تم رفع نسخة التطبيق إلى v{ss['client_app_version']} — ستُعاد تحميل شاشات المستخدمين تلقائيًا."
        msg_en = f"Bumped app version to v{ss['client_app_version']} — connected clients will reload automatically."
    else:  # hard_redeploy
        cfg = get_settings()
        if cfg.vercel_deploy_hook_url is None:
            raise StoreOpsError(
                "VERCEL_DEPLOY_HOOK_URL is not configured on the backend environment."
            )
        hook_url = cfg.vercel_deploy_hook_url.get_secret_value()
        try:
            resp = httpx.post(hook_url, timeout=10.0)
            if resp.status_code >= 400:
                raise StoreOpsError(f"Vercel Deploy Hook returned HTTP {resp.status_code}")
            redeploy_triggered = True
        except httpx.HTTPError as exc:
            raise StoreOpsError(f"Could not reach Vercel Deploy Hook: {exc.__class__.__name__}") from exc
        ss = conn.execute(
            """
            UPDATE public.store_settings
            SET last_system_restart_at = %s, last_system_restart_by = %s
            WHERE store_id = %s
            RETURNING client_app_version, maintenance_mode
            """,
            (now, actor_user_id, store_id),
        ).fetchone()
        msg_ar = "تم إرسال أمر إعادة بناء وتشغيل خادم Vercel بنجاح (يستغرق ~40 ثانية)."
        msg_en = "Vercel backend redeploy triggered successfully (~40 seconds)."

    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=role,
        action=f"system.{payload.action}",
        entity_type="store_settings",
        entity_id=store_id,
        after_json={
            "action": payload.action,
            "reason": (payload.reason or "").strip() or None,
            "client_app_version": int(ss["client_app_version"]),
            "maintenance_mode": bool(ss["maintenance_mode"]),
            "released_reservations": released_reservations,
            "cleared_rate_limit_keys": cleared_limiters,
            "redeploy_triggered": redeploy_triggered,
        },
    )
    log_transaction_event(
        conn,
        event_type=f"system.{payload.action}",
        user_id=actor_user_id,
        store_id=store_id,
        details={
            "client_app_version": int(ss["client_app_version"]),
            "maintenance_mode": bool(ss["maintenance_mode"]),
            "redeploy_triggered": redeploy_triggered,
        },
    )
    return SystemRestartOut(
        action=payload.action,
        ok=True,
        message_ar=msg_ar,
        message_en=msg_en,
        client_app_version=int(ss["client_app_version"]),
        maintenance_mode=bool(ss["maintenance_mode"]),
        released_reservations=released_reservations,
        cleared_rate_limit_keys=cleared_limiters,
        redeploy_triggered=redeploy_triggered,
        pool_reinitialized=False,
        performed_at=now,
    )
