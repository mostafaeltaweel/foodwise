"""Admin BI, Near-Expiry Action Center, Refund Ledger & Staff RBAC service (`/admin`).

Enforces `AGENTS.md` §2 Principles 1-2 & §3 Q4/Q7/Q12:
- Zero LLM math: every P&L metric, rolling forecast, What-If projection, and
  refund COGS reversal uses pure Python `Decimal` / PostgreSQL `NUMERIC`.
- Strict RBAC 5-permission allowlist & No-Escalation enforcement on staff writes.
- Append-only `refund_adjustment_ledger` enforcing the Food-Safety Return Rule
  (returned perishables log `waste_logs` + post `cogs_reversal_egp` with zero
  double-counting!).
- Founding Store Admin bootstrap runs strictly once while active staff count = 0.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
import json
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from app.schemas import (
    AdminProfitDashboardOut,
    AuditLogOut,
    DailyProfitRowOut,
    ForecastTierOut,
    NearExpiryBatchOut,
    RefundAdjustmentCreate,
    RefundAdjustmentOut,
    SkuMarginHealthOut,
    StaffMemberCreate,
    StaffMembershipOut,
    StaffMemberUpdate,
    StaffPermissionsOut,
    StoreBannerCreate,
    StoreBannerOut,
    StoreBannerUpdate,
    StoreBatchReceiveCreate,
    StoreBootstrapStatusOut,
    StoreExpenseCreate,
    StoreExpenseOut,
    StoreFeatureFlags,
    StoreFinanceSummaryOut,
    StoreOfferAdminUpdate,
    StoreOfferCatalogUpdate,
    StoreProductCreate,
    StoreSettingsOut,
    StoreSettingsUpdate,
    SupplierPurchaseCreate,
    SupplierPurchaseOut,
    SupplierPurchasePaymentUpdate,
    WasteLogOut,
    WhatIfSimulationOut,
    WhatIfSimulationRequest,
)
from app.services.observability import log_transaction_event
from app.services.store_ops import (
    ALLOWLISTED_PERMISSIONS,
    StoreOpsError,
    StoreOpsForbiddenError,
    StoreOpsNotFoundError,
    _write_audit,
    resolve_effective_permissions,
)

_MONEY_QUANT = Decimal("0.01")
_ZERO = Decimal("0.00")
_CAIRO_TZ = ZoneInfo("Africa/Cairo")


def validate_no_escalation(
    *,
    actor_permissions: StaffPermissionsOut,
    target_role: str,
    target_override: Mapping[str, Any] | None,
) -> dict[str, bool]:
    """Validate override allowlist and enforce strict No-Escalation guard."""
    cleaned: dict[str, bool] = {}
    for key, val in (target_override or {}).items():
        if key not in ALLOWLISTED_PERMISSIONS:
            raise StoreOpsError(f"Unknown permission key: {key}")
        if not isinstance(val, bool):
            raise StoreOpsError(f"Permission override {key} must be boolean")
        cleaned[key] = val

    target_effective = resolve_effective_permissions(target_role, cleaned)
    for perm in ALLOWLISTED_PERMISSIONS:
        if getattr(target_effective, perm) and not getattr(actor_permissions, perm):
            raise StoreOpsForbiddenError(
                f"Cannot grant permission '{perm}' above your own effective authority"
            )
    return cleaned


def compute_commercial_pnl_totals(
    *,
    gross_sales_egp: Decimal,
    discounts_egp: Decimal,
    refunds_egp: Decimal,
    gross_cogs_egp: Decimal,
    cogs_reversal_egp: Decimal,
    shrinkage_egp: Decimal,
    prorated_overhead_egp: Decimal,
) -> dict[str, Decimal]:
    """Pure `Decimal` 6-state P&L calculation (zero double-counting on returns)."""
    for k, v in locals().items():
        if isinstance(v, bool) or not isinstance(v, Decimal):
            raise TypeError(f"{k} must be Decimal, never float or bool")

    net_sales = (gross_sales_egp - discounts_egp - refunds_egp).quantize(
        _MONEY_QUANT, rounding=ROUND_HALF_UP
    )
    cogs = (gross_cogs_egp - cogs_reversal_egp).quantize(
        _MONEY_QUANT, rounding=ROUND_HALF_UP
    )
    gross_profit = (net_sales - cogs).quantize(_MONEY_QUANT, rounding=ROUND_HALF_UP)
    contribution_profit = (gross_profit - shrinkage_egp).quantize(
        _MONEY_QUANT, rounding=ROUND_HALF_UP
    )
    operating_profit = (contribution_profit - prorated_overhead_egp).quantize(
        _MONEY_QUANT, rounding=ROUND_HALF_UP
    )
    return {
        "gross_sales_egp": gross_sales_egp.quantize(_MONEY_QUANT, rounding=ROUND_HALF_UP),
        "discounts_egp": discounts_egp.quantize(_MONEY_QUANT, rounding=ROUND_HALF_UP),
        "refunds_egp": refunds_egp.quantize(_MONEY_QUANT, rounding=ROUND_HALF_UP),
        "net_sales_egp": net_sales,
        "cogs_egp": cogs,
        "gross_profit_egp": gross_profit,
        "shrinkage_egp": shrinkage_egp.quantize(_MONEY_QUANT, rounding=ROUND_HALF_UP),
        "contribution_profit_egp": contribution_profit,
        "prorated_overhead_egp": prorated_overhead_egp.quantize(_MONEY_QUANT, rounding=ROUND_HALF_UP),
        "operating_profit_egp": operating_profit,
    }


def compute_rolling_forecast(
    *,
    daily_net_sales: Sequence[Decimal],
    daily_gross_profit: Sequence[Decimal],
    horizon_days: int,
) -> ForecastTierOut:
    """Deterministic Low (0.85x) / Base (1.00x) / High (1.15x) run-rate projection."""
    count = len(daily_net_sales) or 1
    avg_sales = sum(daily_net_sales, _ZERO) / Decimal(count)
    avg_gp = sum(daily_gross_profit, _ZERO) / Decimal(count)
    h = Decimal(horizon_days)
    base_sales = (avg_sales * h).quantize(_MONEY_QUANT, rounding=ROUND_HALF_UP)
    base_gp = (avg_gp * h).quantize(_MONEY_QUANT, rounding=ROUND_HALF_UP)
    return ForecastTierOut(
        horizon_days=horizon_days,
        low_net_sales_egp=(base_sales * Decimal("0.85")).quantize(_MONEY_QUANT, rounding=ROUND_HALF_UP),
        base_net_sales_egp=base_sales,
        high_net_sales_egp=(base_sales * Decimal("1.15")).quantize(_MONEY_QUANT, rounding=ROUND_HALF_UP),
        low_gross_profit_egp=(base_gp * Decimal("0.85")).quantize(_MONEY_QUANT, rounding=ROUND_HALF_UP),
        base_gross_profit_egp=base_gp,
        high_gross_profit_egp=(base_gp * Decimal("1.15")).quantize(_MONEY_QUANT, rounding=ROUND_HALF_UP),
    )


def compute_what_if_projection(
    *,
    base_net_sales_egp: Decimal,
    base_cogs_egp: Decimal,
    base_shrinkage_egp: Decimal,
    payload: WhatIfSimulationRequest,
) -> WhatIfSimulationOut:
    """Pure `Decimal` What-If Price/Cost/Markdown-Recovery simulator."""
    base_contrib = (base_net_sales_egp - base_cogs_egp - base_shrinkage_egp).quantize(
        _MONEY_QUANT, rounding=ROUND_HALF_UP
    )
    proj_sales = (
        base_net_sales_egp * (Decimal("1") + payload.price_change_pct / Decimal("100"))
    ).quantize(_MONEY_QUANT, rounding=ROUND_HALF_UP)
    proj_cogs = (
        base_cogs_egp * (Decimal("1") + payload.cost_change_pct / Decimal("100"))
    ).quantize(_MONEY_QUANT, rounding=ROUND_HALF_UP)
    proj_shrinkage = (
        base_shrinkage_egp * (Decimal("1") - payload.markdown_recovery_pct / Decimal("100"))
    ).quantize(_MONEY_QUANT, rounding=ROUND_HALF_UP)
    proj_contrib = (proj_sales - proj_cogs - proj_shrinkage).quantize(
        _MONEY_QUANT, rounding=ROUND_HALF_UP
    )
    return WhatIfSimulationOut(
        base_net_sales_egp=base_net_sales_egp.quantize(_MONEY_QUANT),
        base_cogs_egp=base_cogs_egp.quantize(_MONEY_QUANT),
        base_shrinkage_egp=base_shrinkage_egp.quantize(_MONEY_QUANT),
        base_contribution_profit_egp=base_contrib,
        projected_net_sales_egp=proj_sales,
        projected_cogs_egp=proj_cogs,
        projected_shrinkage_egp=proj_shrinkage,
        projected_contribution_profit_egp=proj_contrib,
        profit_delta_egp=(proj_contrib - base_contrib).quantize(_MONEY_QUANT),
    )


def get_store_bootstrap_status(conn: Any, store_id: UUID) -> StoreBootstrapStatusOut:
    row = conn.execute(
        """
        SELECT EXISTS (
            SELECT 1 FROM public.staff_memberships
            WHERE store_id = %s AND is_active AND role_template = 'store_admin'
        ) AS has_active_admin
        """,
        (store_id,),
    ).fetchone()
    return StoreBootstrapStatusOut(
        store_id=store_id,
        has_active_admin=bool(row and row["has_active_admin"]),
    )


def bootstrap_founding_store_admin(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
) -> StaffMembershipOut:
    """One-time guarded bootstrap promoting the first authenticated owner to `store_admin`.

    Must run inside `db.db_transaction()` (non-RLS connection) which locks the
    store row, verifies zero active staff exist, and sets `app.staff_bootstrap = 'on'`.
    """
    store = conn.execute(
        "SELECT id, name_ar, name_en FROM public.stores WHERE id = %s AND is_active FOR UPDATE",
        (store_id,),
    ).fetchone()
    if store is None:
        raise StoreOpsNotFoundError("Store not found")

    existing = conn.execute(
        "SELECT count(*) AS cnt FROM public.staff_memberships WHERE store_id = %s AND is_active",
        (store_id,),
    ).fetchone()
    if int(existing["cnt"]) > 0:
        raise StoreOpsError("Founding store administrator already exists")

    conn.execute("SET LOCAL app.staff_bootstrap = 'on'")
    inserted = conn.execute(
        """
        INSERT INTO public.staff_memberships (
            store_id, user_id, role_template, permissions_override, is_active, created_by
        )
        VALUES (%s, %s, 'store_admin', '{}'::jsonb, true, %s)
        RETURNING id, store_id, user_id, role_template, permissions_override, is_active, created_at, updated_at
        """,
        (store_id, actor_user_id, actor_user_id),
    ).fetchone()
    prof = conn.execute(
        "SELECT coalesce(full_name, '') AS full_name FROM public.profiles WHERE id = %s",
        (actor_user_id,),
    ).fetchone()
    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role="store_admin",
        action="staff.bootstrap_founder",
        entity_type="staff_membership",
        entity_id=inserted["id"],
        after_json={"user_id": str(actor_user_id), "role_template": "store_admin"},
    )
    return StaffMembershipOut(
        id=inserted["id"],
        store_id=store_id,
        store_name_ar=store["name_ar"],
        store_name_en=store.get("name_en"),
        user_id=inserted["user_id"],
        full_name=prof["full_name"] if prof else "",
        role_template="store_admin",
        permissions_override={},
        effective_permissions=resolve_effective_permissions("store_admin", {}),
        is_active=True,
        created_at=inserted["created_at"],
        updated_at=inserted["updated_at"],
    )


def _get_actor_permissions(conn: Any, store_id: UUID, actor_user_id: UUID) -> tuple[str, StaffPermissionsOut]:
    row = conn.execute(
        """
        SELECT role_template, permissions_override
        FROM public.staff_memberships
        WHERE store_id = %s AND user_id = %s AND is_active
        LIMIT 1
        """,
        (store_id, actor_user_id),
    ).fetchone()
    if row is None:
        raise StoreOpsForbiddenError("Active store staff membership required")
    return row["role_template"], resolve_effective_permissions(
        row["role_template"], row.get("permissions_override")
    )


def list_store_staff(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
) -> list[StaffMembershipOut]:
    _, perms = _get_actor_permissions(conn, store_id, actor_user_id)
    if not perms.can_manage_staff:
        raise StoreOpsForbiddenError("Missing can_manage_staff permission")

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
        WHERE sm.store_id = %s
        ORDER BY sm.is_active DESC, sm.created_at ASC
        """,
        (store_id,),
    ).fetchall()
    return [
        StaffMembershipOut(
            id=r["id"],
            store_id=r["store_id"],
            store_name_ar=r["store_name_ar"],
            store_name_en=r.get("store_name_en"),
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


def add_store_staff(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    payload: StaffMemberCreate,
) -> StaffMembershipOut:
    actor_role, actor_perms = _get_actor_permissions(conn, store_id, actor_user_id)
    if not actor_perms.can_manage_staff:
        raise StoreOpsForbiddenError("Missing can_manage_staff permission")

    cleaned_override = validate_no_escalation(
        actor_permissions=actor_perms,
        target_role=payload.role_template,
        target_override=payload.permissions_override,
    )

    target_user_id = payload.user_id
    if target_user_id is None and payload.email:
        found = conn.execute(
            "SELECT app_private.fn_find_profile_id_by_email(%s, %s) AS uid",
            (store_id, payload.email.strip()),
        ).fetchone()
        if not found or not found["uid"]:
            raise StoreOpsNotFoundError(
                "لم يُعثر على حساب مسجل بهذا البريد الإلكتروني. اطلب من الموظف إنشاء حساب أولًا."
            )
        target_user_id = found["uid"]

    assert target_user_id is not None
    inserted = conn.execute(
        """
        INSERT INTO public.staff_memberships (
            store_id, user_id, role_template, permissions_override, is_active, created_by
        )
        VALUES (%s, %s, %s, %s::jsonb, true, %s)
        ON CONFLICT (store_id, user_id) DO UPDATE SET
            role_template = EXCLUDED.role_template,
            permissions_override = EXCLUDED.permissions_override,
            is_active = true
        RETURNING id, store_id, user_id, role_template, permissions_override, is_active, created_at, updated_at
        """,
        (
            store_id,
            target_user_id,
            payload.role_template,
            json.dumps(cleaned_override),
            actor_user_id,
        ),
    ).fetchone()
    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=actor_role,
        action="staff.upserted",
        entity_type="staff_membership",
        entity_id=inserted["id"],
        after_json={
            "target_user_id": str(target_user_id),
            "role_template": payload.role_template,
            "permissions_override": cleaned_override,
        },
    )
    prof = conn.execute(
        "SELECT coalesce(full_name, '') AS full_name FROM public.profiles WHERE id = %s",
        (target_user_id,),
    ).fetchone()
    return StaffMembershipOut(
        id=inserted["id"],
        store_id=store_id,
        user_id=inserted["user_id"],
        full_name=prof["full_name"] if prof else "",
        role_template=inserted["role_template"],
        permissions_override=dict(inserted.get("permissions_override") or {}),
        effective_permissions=resolve_effective_permissions(
            inserted["role_template"], inserted.get("permissions_override")
        ),
        is_active=bool(inserted["is_active"]),
        created_at=inserted["created_at"],
        updated_at=inserted["updated_at"],
    )


def update_store_staff(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    membership_id: UUID,
    payload: StaffMemberUpdate,
) -> StaffMembershipOut:
    actor_role, actor_perms = _get_actor_permissions(conn, store_id, actor_user_id)
    if not actor_perms.can_manage_staff:
        raise StoreOpsForbiddenError("Missing can_manage_staff permission")

    existing = conn.execute(
        """
        SELECT id, user_id, role_template, permissions_override, is_active
        FROM public.staff_memberships
        WHERE id = %s AND store_id = %s
        FOR UPDATE
        """,
        (membership_id, store_id),
    ).fetchone()
    if existing is None:
        raise StoreOpsNotFoundError("Staff membership not found")

    next_role = payload.role_template or existing["role_template"]
    next_override_raw = (
        payload.permissions_override
        if "permissions_override" in payload.model_fields_set and payload.permissions_override is not None
        else dict(existing.get("permissions_override") or {})
    )
    cleaned_override = validate_no_escalation(
        actor_permissions=actor_perms,
        target_role=next_role,
        target_override=next_override_raw,
    )
    next_active = (
        payload.is_active
        if "is_active" in payload.model_fields_set and payload.is_active is not None
        else bool(existing["is_active"])
    )

    updated = conn.execute(
        """
        UPDATE public.staff_memberships
        SET role_template = %s,
            permissions_override = %s::jsonb,
            is_active = %s
        WHERE id = %s AND store_id = %s
        RETURNING id, store_id, user_id, role_template, permissions_override, is_active, created_at, updated_at
        """,
        (next_role, json.dumps(cleaned_override), next_active, membership_id, store_id),
    ).fetchone()
    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=actor_role,
        action="staff.updated",
        entity_type="staff_membership",
        entity_id=membership_id,
        before_json={
            "role_template": existing["role_template"],
            "is_active": bool(existing["is_active"]),
        },
        after_json={
            "role_template": next_role,
            "permissions_override": cleaned_override,
            "is_active": next_active,
        },
    )
    prof = conn.execute(
        "SELECT coalesce(full_name, '') AS full_name FROM public.profiles WHERE id = %s",
        (updated["user_id"],),
    ).fetchone()
    return StaffMembershipOut(
        id=updated["id"],
        store_id=store_id,
        user_id=updated["user_id"],
        full_name=prof["full_name"] if prof else "",
        role_template=updated["role_template"],
        permissions_override=dict(updated.get("permissions_override") or {}),
        effective_permissions=resolve_effective_permissions(
            updated["role_template"], updated.get("permissions_override")
        ),
        is_active=bool(updated["is_active"]),
        created_at=updated["created_at"],
        updated_at=updated["updated_at"],
    )


def get_admin_profit_dashboard(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    days: int = 30,
) -> AdminProfitDashboardOut:
    _, perms = _get_actor_permissions(conn, store_id, actor_user_id)
    if not perms.can_view_costs:
        raise StoreOpsForbiddenError("Missing can_view_costs permission")

    rows = conn.execute(
        "SELECT * FROM app_private.fn_authorized_daily_profit(%s, %s)",
        (store_id, days),
    ).fetchall()

    daily_rows: list[DailyProfitRowOut] = []
    tot_orders = 0
    tot_gross = _ZERO
    tot_disc = _ZERO
    tot_ref = _ZERO
    tot_net = _ZERO
    tot_cogs = _ZERO
    tot_gp = _ZERO
    tot_shrink = _ZERO
    tot_contrib = _ZERO
    tot_oh = _ZERO
    tot_op = _ZERO

    for r in rows:
        item = DailyProfitRowOut(
            day_date=r["day_date"],
            store_id=r["store_id"],
            recognized_orders_count=int(r["recognized_orders_count"]),
            gross_sales_egp=Decimal(str(r["gross_sales_egp"])).quantize(_MONEY_QUANT),
            discounts_egp=Decimal(str(r["discounts_egp"])).quantize(_MONEY_QUANT),
            refunds_egp=Decimal(str(r["refunds_egp"])).quantize(_MONEY_QUANT),
            net_sales_egp=Decimal(str(r["net_sales_egp"])).quantize(_MONEY_QUANT),
            cogs_egp=Decimal(str(r["cogs_egp"])).quantize(_MONEY_QUANT),
            gross_profit_egp=Decimal(str(r["gross_profit_egp"])).quantize(_MONEY_QUANT),
            shrinkage_egp=Decimal(str(r["shrinkage_egp"])).quantize(_MONEY_QUANT),
            contribution_profit_egp=Decimal(str(r["contribution_profit_egp"])).quantize(_MONEY_QUANT),
            prorated_overhead_egp=Decimal(str(r["prorated_overhead_egp"])).quantize(_MONEY_QUANT),
            operating_profit_egp=Decimal(str(r["operating_profit_egp"])).quantize(_MONEY_QUANT),
        )
        daily_rows.append(item)
        tot_orders += item.recognized_orders_count
        tot_gross += item.gross_sales_egp
        tot_disc += item.discounts_egp
        tot_ref += item.refunds_egp
        tot_net += item.net_sales_egp
        tot_cogs += item.cogs_egp
        tot_gp += item.gross_profit_egp
        tot_shrink += item.shrinkage_egp
        tot_contrib += item.contribution_profit_egp
        tot_oh += item.prorated_overhead_egp
        tot_op += item.operating_profit_egp

    net_series = [d.net_sales_egp for d in daily_rows]
    gp_series = [d.gross_profit_egp for d in daily_rows]

    return AdminProfitDashboardOut(
        store_id=store_id,
        days=days,
        recognized_orders_count=tot_orders,
        gross_sales_egp=tot_gross.quantize(_MONEY_QUANT),
        discounts_egp=tot_disc.quantize(_MONEY_QUANT),
        refunds_egp=tot_ref.quantize(_MONEY_QUANT),
        net_sales_egp=tot_net.quantize(_MONEY_QUANT),
        cogs_egp=tot_cogs.quantize(_MONEY_QUANT),
        gross_profit_egp=tot_gp.quantize(_MONEY_QUANT),
        shrinkage_egp=tot_shrink.quantize(_MONEY_QUANT),
        contribution_profit_egp=tot_contrib.quantize(_MONEY_QUANT),
        prorated_overhead_egp=tot_oh.quantize(_MONEY_QUANT),
        operating_profit_egp=tot_op.quantize(_MONEY_QUANT),
        daily_rows=daily_rows,
        forecast_7d=compute_rolling_forecast(
            daily_net_sales=net_series, daily_gross_profit=gp_series, horizon_days=7
        ),
        forecast_30d=compute_rolling_forecast(
            daily_net_sales=net_series, daily_gross_profit=gp_series, horizon_days=30
        ),
    )


def list_sku_margin_health(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
) -> list[SkuMarginHealthOut]:
    _, perms = _get_actor_permissions(conn, store_id, actor_user_id)
    if not perms.can_view_costs:
        raise StoreOpsForbiddenError("Missing can_view_costs permission")

    rows = conn.execute(
        """
        SELECT
            so.id AS store_offer_id, so.store_id, so.product_id,
            p.name_ar, p.name_en, p.brand, p.category, p.barcode,
            p.pack_size_value, p.pack_size_unit, p.is_perishable, p.image_url,
            pim.ingredient_id AS primary_ingredient_id,
            ing.name_ar AS primary_ingredient_name_ar,
            so.price_egp, so.cost_price_egp, so.markdown_pct, so.min_margin_pct,
            so.on_hand_qty, so.reserved_qty,
            app_private.fn_public_sellable_qty(so.id) AS sellable_qty,
            m.gross_margin_pct, m.margin_status, so.is_active, so.last_updated
        FROM public.store_offers so
        JOIN public.products p ON p.id = so.product_id
        LEFT JOIN public.v_sku_margin_health m ON m.store_offer_id = so.id
        LEFT JOIN LATERAL (
            SELECT m2.ingredient_id
            FROM public.product_ingredient_matches m2
            WHERE m2.product_id = p.id AND m2.is_primary = true
            LIMIT 1
        ) pim ON true
        LEFT JOIN public.ingredients ing ON ing.id = pim.ingredient_id
        WHERE so.store_id = %s
        ORDER BY
            CASE m.margin_status WHEN 'loss' THEN 0 WHEN 'low_margin' THEN 1 ELSE 2 END,
            p.name_ar ASC
        """,
        (store_id,),
    ).fetchall()
    return [
        SkuMarginHealthOut(
            store_offer_id=r["store_offer_id"],
            store_id=r["store_id"],
            product_id=r["product_id"],
            name_ar=r["name_ar"],
            name_en=r.get("name_en"),
            brand=r.get("brand"),
            category=r.get("category"),
            barcode=r.get("barcode"),
            pack_size_value=(
                Decimal(str(r["pack_size_value"]))
                if r.get("pack_size_value") is not None
                else None
            ),
            pack_size_unit=r.get("pack_size_unit"),
            is_perishable=bool(r.get("is_perishable", False)),
            image_url=r.get("image_url"),
            primary_ingredient_id=r.get("primary_ingredient_id"),
            primary_ingredient_name_ar=r.get("primary_ingredient_name_ar"),
            price_egp=Decimal(str(r["price_egp"])).quantize(_MONEY_QUANT),
            cost_price_egp=Decimal(str(r["cost_price_egp"])).quantize(_MONEY_QUANT),
            markdown_pct=Decimal(str(r["markdown_pct"])).quantize(_MONEY_QUANT),
            min_margin_pct=(
                Decimal(str(r["min_margin_pct"])).quantize(_MONEY_QUANT)
                if r.get("min_margin_pct") is not None
                else None
            ),
            on_hand_qty=int(r["on_hand_qty"]),
            reserved_qty=int(r["reserved_qty"]),
            sellable_qty=int(r["sellable_qty"]),
            gross_margin_pct=(
                Decimal(str(r["gross_margin_pct"])).quantize(_MONEY_QUANT)
                if r.get("gross_margin_pct") is not None
                else None
            ),
            margin_status=r.get("margin_status") or "healthy",
            is_active=bool(r["is_active"]),
            last_updated=r["last_updated"],
        )
        for r in rows
    ]


def update_store_offer_pricing(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    offer_id: UUID,
    payload: StoreOfferAdminUpdate,
) -> dict[str, Any]:
    role, perms = _get_actor_permissions(conn, store_id, actor_user_id)
    if not perms.can_edit_prices:
        raise StoreOpsForbiddenError("Missing can_edit_prices permission")

    before = conn.execute(
        """
        SELECT price_egp, cost_price_egp, markdown_pct, min_margin_pct, is_active
        FROM public.store_offers
        WHERE id = %s AND store_id = %s
        FOR UPDATE
        """,
        (offer_id, store_id),
    ).fetchone()
    if before is None:
        raise StoreOpsNotFoundError("Store offer not found")

    assignments: list[str] = []
    params: list[Any] = []
    after_snapshot: dict[str, Any] = {}
    for field in ("price_egp", "cost_price_egp", "markdown_pct", "min_margin_pct", "is_active"):
        if field in payload.model_fields_set:
            val = getattr(payload, field)
            assignments.append(f"{field} = %s")
            params.append(val)
            after_snapshot[field] = str(val) if isinstance(val, Decimal) else val

    if not assignments:
        return {"store_offer_id": str(offer_id), "updated": False}

    params.extend([offer_id, store_id])
    conn.execute(
        f"UPDATE public.store_offers SET {', '.join(assignments)} WHERE id = %s AND store_id = %s",
        tuple(params),
    )
    before_snapshot = {
        k: str(v)
        for k, v in before.items()
        if k != "cost_price_egp" or perms.can_view_costs or "cost_price_egp" in payload.model_fields_set
    }
    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=role,
        action="offer.pricing_updated",
        entity_type="store_offer",
        entity_id=offer_id,
        before_json=before_snapshot,
        after_json=after_snapshot,
    )
    return {"store_offer_id": str(offer_id), "updated": True}


def receive_store_batch(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    payload: StoreBatchReceiveCreate,
) -> dict[str, Any]:
    role, perms = _get_actor_permissions(conn, store_id, actor_user_id)
    if not (perms.can_edit_prices or role == "store_admin"):
        raise StoreOpsForbiddenError("Requires can_edit_prices or store_admin")

    offer = conn.execute(
        "SELECT id FROM public.store_offers WHERE id = %s AND store_id = %s FOR UPDATE",
        (payload.store_offer_id, store_id),
    ).fetchone()
    if offer is None:
        raise StoreOpsNotFoundError("Store offer not found")

    batch = conn.execute(
        """
        INSERT INTO public.store_inventory_batches (
            store_id, store_offer_id, lot_code, on_hand_qty,
            expires_at, verification_status, unit_cost_egp
        )
        VALUES (%s, %s, %s, %s, %s, 'verified', %s)
        RETURNING id
        """,
        (
            store_id,
            payload.store_offer_id,
            payload.lot_code,
            payload.qty,
            payload.expires_at,
            payload.unit_cost_egp.quantize(_MONEY_QUANT),
        ),
    ).fetchone()
    conn.execute(
        "UPDATE public.store_offers SET on_hand_qty = on_hand_qty + %s WHERE id = %s AND store_id = %s",
        (payload.qty, payload.store_offer_id, store_id),
    )
    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=role,
        action="batch.received",
        entity_type="store_inventory_batch",
        entity_id=batch["id"],
        after_json={
            "store_offer_id": str(payload.store_offer_id),
            "qty": payload.qty,
            "expires_at": str(payload.expires_at),
            "unit_cost_egp": str(payload.unit_cost_egp),
        },
    )
    return {"batch_id": str(batch["id"]), "qty": payload.qty}


def list_near_expiry_action_center(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    horizon_days: int = 14,
) -> list[NearExpiryBatchOut]:
    _, perms = _get_actor_permissions(conn, store_id, actor_user_id)
    if not perms.can_view_costs:
        raise StoreOpsForbiddenError("Missing can_view_costs permission")

    today = datetime.now(_CAIRO_TZ).date()
    rows = conn.execute(
        """
        SELECT
            b.id AS batch_id, b.store_offer_id, so.product_id,
            p.name_ar, p.name_en, b.lot_code, b.on_hand_qty,
            b.expires_at, b.unit_cost_egp, so.price_egp, so.markdown_pct
        FROM public.store_inventory_batches b
        JOIN public.store_offers so ON so.id = b.store_offer_id
        JOIN public.products p ON p.id = so.product_id
        WHERE b.store_id = %s
          AND b.on_hand_qty > 0
          AND b.expires_at IS NOT NULL
          AND b.expires_at <= ((CURRENT_TIMESTAMP AT TIME ZONE 'Africa/Cairo')::date + %s)
        ORDER BY b.expires_at ASC, b.id ASC
        LIMIT 50
        """,
        (store_id, horizon_days),
    ).fetchall()
    return [
        NearExpiryBatchOut(
            batch_id=r["batch_id"],
            store_offer_id=r["store_offer_id"],
            product_id=r["product_id"],
            name_ar=r["name_ar"],
            name_en=r.get("name_en"),
            lot_code=r.get("lot_code"),
            on_hand_qty=int(r["on_hand_qty"]),
            expires_at=r["expires_at"],
            days_until_expiry=(r["expires_at"] - today).days,
            unit_cost_egp=Decimal(str(r["unit_cost_egp"])).quantize(_MONEY_QUANT),
            at_risk_cost_egp=(Decimal(str(r["unit_cost_egp"])) * int(r["on_hand_qty"])).quantize(_MONEY_QUANT),
            current_price_egp=Decimal(str(r["price_egp"])).quantize(_MONEY_QUANT),
            markdown_pct=Decimal(str(r["markdown_pct"])).quantize(_MONEY_QUANT),
        )
        for r in rows
    ]


def list_store_waste_logs(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    limit: int = 50,
) -> list[WasteLogOut]:
    role, perms = _get_actor_permissions(conn, store_id, actor_user_id)
    if not (perms.can_view_costs or role == "picker_packer"):
        raise StoreOpsForbiddenError("Unauthorized to view waste logs")

    rows = conn.execute(
        """
        SELECT
            wl.id, wl.store_id, wl.store_offer_id, p.name_ar AS product_name_ar, p.name_en AS product_name_en,
            wl.batch_id, wl.order_id, wl.qty, wl.unit_cost_egp, wl.total_cost_egp,
            wl.reason, wl.notes, wl.logged_by, wl.logged_at
        FROM public.waste_logs wl
        JOIN public.store_offers so ON so.id = wl.store_offer_id
        JOIN public.products p ON p.id = so.product_id
        WHERE wl.store_id = %s
        ORDER BY wl.logged_at DESC
        LIMIT %s
        """,
        (store_id, limit),
    ).fetchall()
    return [
        WasteLogOut(
            id=r["id"],
            store_id=r["store_id"],
            store_offer_id=r["store_offer_id"],
            product_name_ar=r["product_name_ar"],
            product_name_en=r.get("product_name_en"),
            batch_id=r.get("batch_id"),
            order_id=r.get("order_id"),
            qty=int(r["qty"]),
            unit_cost_egp=Decimal(str(r["unit_cost_egp"])).quantize(_MONEY_QUANT),
            total_cost_egp=Decimal(str(r["total_cost_egp"])).quantize(_MONEY_QUANT),
            reason=r["reason"],
            notes=r.get("notes"),
            logged_by=r["logged_by"],
            logged_at=r["logged_at"],
        )
        for r in rows
    ]


def list_refund_adjustments(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    limit: int = 50,
) -> list[RefundAdjustmentOut]:
    role, perms = _get_actor_permissions(conn, store_id, actor_user_id)
    if not (perms.can_view_costs or role == "store_admin"):
        raise StoreOpsForbiddenError("Missing can_view_costs permission")

    rows = conn.execute(
        """
        SELECT
            ral.id, ral.store_id, ral.order_id, o.order_number, ral.order_item_id,
            ral.adjustment_type, ral.qty, ral.sales_adjustment_egp, ral.cogs_reversal_egp,
            ral.is_perishable, ral.inspection_passed, ral.waste_log_id,
            ral.reason, ral.actor_id, ral.created_at
        FROM public.refund_adjustment_ledger ral
        JOIN public.orders o ON o.id = ral.order_id
        WHERE ral.store_id = %s
        ORDER BY ral.created_at DESC
        LIMIT %s
        """,
        (store_id, limit),
    ).fetchall()
    return [
        RefundAdjustmentOut(
            id=r["id"],
            store_id=r["store_id"],
            order_id=r["order_id"],
            order_number=r["order_number"],
            order_item_id=r.get("order_item_id"),
            adjustment_type=r["adjustment_type"],
            qty=int(r["qty"]),
            sales_adjustment_egp=Decimal(str(r["sales_adjustment_egp"])).quantize(_MONEY_QUANT),
            cogs_reversal_egp=Decimal(str(r["cogs_reversal_egp"])).quantize(_MONEY_QUANT),
            is_perishable=bool(r["is_perishable"]),
            inspection_passed=bool(r["inspection_passed"]),
            waste_log_id=r.get("waste_log_id"),
            reason=r["reason"],
            actor_id=r["actor_id"],
            created_at=r["created_at"],
        )
        for r in rows
    ]


def record_refund_adjustment(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    payload: RefundAdjustmentCreate,
) -> RefundAdjustmentOut:
    """Append immutable refund/return entry enforcing the Food-Safety Return Rule."""
    role, perms = _get_actor_permissions(conn, store_id, actor_user_id)
    if payload.adjustment_type == "full_cancel":
        if not perms.can_cancel_orders:
            raise StoreOpsForbiddenError("Missing can_cancel_orders permission")
    elif role != "store_admin":
        raise StoreOpsForbiddenError("Refund & return entries require an active store_admin")

    cogs_reversal = _ZERO
    waste_log_id: UUID | None = None

    if payload.adjustment_type in ("return_to_stock", "return_to_waste"):
        if payload.order_item_id is None or payload.qty <= 0:
            raise StoreOpsError("Returns require order_item_id and qty > 0")
        item = conn.execute(
            """
            SELECT oi.id, oi.order_id, oi.store_offer_id, oi.qty, oi.unit_cost_egp
            FROM public.order_items oi
            JOIN public.orders o ON o.id = oi.order_id
            WHERE oi.id = %s AND oi.order_id = %s AND o.store_id = %s
            """,
            (payload.order_item_id, payload.order_id, store_id),
        ).fetchone()
        if item is None:
            raise StoreOpsNotFoundError("Order item not found")
        if payload.qty > int(item["qty"]):
            raise StoreOpsError("Return qty exceeds ordered qty")

        unit_cost = Decimal(str(item["unit_cost_egp"])).quantize(_MONEY_QUANT)
        cogs_reversal = (unit_cost * payload.qty).quantize(_MONEY_QUANT)

        if payload.adjustment_type == "return_to_waste":
            wl = conn.execute(
                """
                INSERT INTO public.waste_logs (
                    store_id, store_offer_id, order_id, qty, unit_cost_egp,
                    reason, notes, logged_by
                )
                VALUES (%s, %s, %s, %s, %s, 'returned_perishable', %s, %s)
                RETURNING id
                """,
                (
                    store_id,
                    item["store_offer_id"],
                    payload.order_id,
                    payload.qty,
                    unit_cost,
                    payload.reason,
                    actor_user_id,
                ),
            ).fetchone()
            waste_log_id = wl["id"]
            is_perishable = True
            inspection_passed = False
        else:
            if payload.is_perishable or not payload.inspection_passed:
                raise StoreOpsError(
                    "Perishables or uninspected goods cannot return to stock; use return_to_waste."
                )
            is_perishable = False
            inspection_passed = True
    else:
        is_perishable = payload.is_perishable
        inspection_passed = payload.inspection_passed

    ins = conn.execute(
        """
        INSERT INTO public.refund_adjustment_ledger (
            store_id, order_id, order_item_id, adjustment_type, qty,
            sales_adjustment_egp, cogs_reversal_egp, is_perishable,
            inspection_passed, waste_log_id, reason, actor_id
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id, store_id, order_id, order_item_id, adjustment_type, qty,
                  sales_adjustment_egp, cogs_reversal_egp, is_perishable,
                  inspection_passed, waste_log_id, reason, actor_id, created_at
        """,
        (
            store_id,
            payload.order_id,
            payload.order_item_id,
            payload.adjustment_type,
            payload.qty,
            payload.sales_adjustment_egp.quantize(_MONEY_QUANT),
            cogs_reversal,
            is_perishable,
            inspection_passed,
            waste_log_id,
            payload.reason.strip(),
            actor_user_id,
        ),
    ).fetchone()
    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=role,
        action="refund.recorded",
        entity_type="refund_adjustment_ledger",
        entity_id=ins["id"],
        after_json={
            "adjustment_type": payload.adjustment_type,
            "sales_adjustment_egp": str(ins["sales_adjustment_egp"]),
            "cogs_reversal_egp": str(cogs_reversal),
        },
    )
    return RefundAdjustmentOut(
        id=ins["id"],
        store_id=ins["store_id"],
        order_id=ins["order_id"],
        order_item_id=ins.get("order_item_id"),
        adjustment_type=ins["adjustment_type"],
        qty=int(ins["qty"]),
        sales_adjustment_egp=Decimal(str(ins["sales_adjustment_egp"])).quantize(_MONEY_QUANT),
        cogs_reversal_egp=Decimal(str(ins["cogs_reversal_egp"])).quantize(_MONEY_QUANT),
        is_perishable=bool(ins["is_perishable"]),
        inspection_passed=bool(ins["inspection_passed"]),
        waste_log_id=ins.get("waste_log_id"),
        reason=ins["reason"],
        actor_id=ins["actor_id"],
        created_at=ins["created_at"],
    )


ALLOWED_FEATURE_FLAG_KEYS = frozenset(StoreFeatureFlags.model_fields.keys())


def merge_feature_flags(
    existing: Mapping[str, Any] | None,
    updates: Mapping[str, Any] | None,
) -> dict[str, bool]:
    """Validate allowlisted feature flags and merge updates over existing flags."""
    defaults = StoreFeatureFlags().model_dump()
    merged: dict[str, bool] = {
        k: bool((existing or {}).get(k, defaults[k]))
        for k in ALLOWED_FEATURE_FLAG_KEYS
    }
    for key, val in (updates or {}).items():
        if key not in ALLOWED_FEATURE_FLAG_KEYS:
            raise StoreOpsError(f"Unknown feature flag: {key}")
        if not isinstance(val, bool):
            raise StoreOpsError(f"Feature flag '{key}' must be boolean")
        merged[key] = val
    return merged


def _safe_image_url(url: str | None) -> str | None:
    if not url or not url.strip():
        return None
    cleaned = url.strip()
    if not (cleaned.startswith("https://") or cleaned.startswith("http://")):
        raise StoreOpsError("رابط الصورة يجب أن يبدأ بـ https:// أو http://")
    return cleaned


def create_store_product_and_offer(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    payload: StoreProductCreate,
) -> dict[str, Any]:
    """Create a product, optional primary ingredient match, offer, and initial stock."""
    role, perms = _get_actor_permissions(conn, store_id, actor_user_id)
    if not perms.can_edit_prices:
        raise StoreOpsForbiddenError("Missing can_edit_prices permission")

    barcode_clean = payload.barcode.strip() if payload.barcode and payload.barcode.strip() else None
    image_clean = _safe_image_url(payload.image_url)
    canonical_qty = (
        payload.pack_size_value
        if payload.pack_size_unit in ("g", "ml")
        else None
    )

    product = conn.execute(
        """
        INSERT INTO public.products (
            barcode, name_ar, name_en, brand, category,
            pack_size_value, pack_size_unit, pack_size_canonical_g_ml,
            is_perishable, image_url, data_source, is_estimated, is_verified
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'local_store', false, false)
        RETURNING id
        """,
        (
            barcode_clean,
            payload.name_ar.strip(),
            payload.name_en.strip() if payload.name_en and payload.name_en.strip() else None,
            payload.brand.strip() if payload.brand and payload.brand.strip() else None,
            payload.category.strip() if payload.category and payload.category.strip() else None,
            payload.pack_size_value,
            payload.pack_size_unit,
            canonical_qty,
            payload.is_perishable,
            image_clean,
        ),
    ).fetchone()
    product_id: UUID = product["id"]

    if payload.primary_ingredient_id is not None:
        conn.execute(
            """
            INSERT INTO public.product_ingredient_matches (
                product_id, ingredient_id, match_confidence, is_primary, is_verified
            )
            VALUES (%s, %s, 1.00, true, false)
            """,
            (product_id, payload.primary_ingredient_id),
        )

    offer = conn.execute(
        """
        INSERT INTO public.store_offers (
            store_id, product_id, price_egp, cost_price_egp,
            on_hand_qty, reserved_qty, markdown_pct, min_margin_pct, is_active
        )
        VALUES (%s, %s, %s, %s, %s, 0, %s, %s, %s)
        RETURNING id
        """,
        (
            store_id,
            product_id,
            payload.price_egp.quantize(_MONEY_QUANT),
            payload.cost_price_egp.quantize(_MONEY_QUANT),
            payload.initial_qty,
            payload.markdown_pct.quantize(_MONEY_QUANT),
            payload.min_margin_pct.quantize(_MONEY_QUANT) if payload.min_margin_pct is not None else None,
            payload.is_active,
        ),
    ).fetchone()
    offer_id: UUID = offer["id"]

    if payload.initial_qty > 0:
        settings_row = conn.execute(
            "SELECT feature_flags FROM public.store_settings WHERE store_id = %s",
            (store_id,),
        ).fetchone()
        fefo_on = bool(((settings_row.get("feature_flags") if settings_row else None) or {}).get("enable_fefo_batches", True))
        if fefo_on or payload.initial_expires_at is not None:
            exp_date = payload.initial_expires_at or datetime.now(_CAIRO_TZ).date().replace(
                year=datetime.now(_CAIRO_TZ).year + 1
            )
            conn.execute(
                """
                INSERT INTO public.store_inventory_batches (
                    store_id, store_offer_id, lot_code, on_hand_qty,
                    expires_at, verification_status, unit_cost_egp
                )
                VALUES (%s, %s, %s, %s, %s, 'verified', %s)
                """,
                (
                    store_id,
                    offer_id,
                    payload.initial_lot_code.strip() if payload.initial_lot_code else "INIT-01",
                    payload.initial_qty,
                    exp_date,
                    payload.cost_price_egp.quantize(_MONEY_QUANT),
                ),
            )

    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=role,
        action="catalog.product_created",
        entity_type="store_offer",
        entity_id=offer_id,
        after_json={
            "product_id": str(product_id),
            "name_ar": payload.name_ar.strip(),
            "price_egp": str(payload.price_egp),
            "initial_qty": payload.initial_qty,
        },
    )
    log_transaction_event(
        conn,
        event_type="catalog.product_created",
        user_id=actor_user_id,
        store_id=store_id,
        details={"name_ar": payload.name_ar.strip(), "price_egp": str(payload.price_egp)},
    )
    return {"product_id": str(product_id), "store_offer_id": str(offer_id)}


def update_store_offer_catalog(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    offer_id: UUID,
    payload: StoreOfferCatalogUpdate,
) -> dict[str, Any]:
    """Update product details, image, pricing, discount, ingredient link & simple stock qty."""
    role, perms = _get_actor_permissions(conn, store_id, actor_user_id)
    if not perms.can_edit_prices:
        raise StoreOpsForbiddenError("Missing can_edit_prices permission")

    row = conn.execute(
        """
        SELECT so.id, so.product_id, so.price_egp, so.cost_price_egp,
               so.on_hand_qty, so.reserved_qty, so.markdown_pct, so.is_active
        FROM public.store_offers so
        WHERE so.id = %s AND so.store_id = %s
        FOR UPDATE
        """,
        (offer_id, store_id),
    ).fetchone()
    if row is None:
        raise StoreOpsNotFoundError("Store offer not found")
    product_id: UUID = row["product_id"]

    # Product field updates
    prod_sets: list[str] = []
    prod_params: list[Any] = []
    if "name_ar" in payload.model_fields_set and payload.name_ar is not None:
        prod_sets.append("name_ar = %s")
        prod_params.append(payload.name_ar.strip())
    for txt_field in ("name_en", "brand", "category", "barcode"):
        if txt_field in payload.model_fields_set:
            val = getattr(payload, txt_field)
            prod_sets.append(f"{txt_field} = %s")
            prod_params.append(val.strip() if isinstance(val, str) and val.strip() else None)
    if "image_url" in payload.model_fields_set:
        prod_sets.append("image_url = %s")
        prod_params.append(_safe_image_url(payload.image_url))
    if "pack_size_value" in payload.model_fields_set and payload.pack_size_value is not None:
        prod_sets.append("pack_size_value = %s")
        prod_params.append(payload.pack_size_value)
    if "pack_size_unit" in payload.model_fields_set and payload.pack_size_unit is not None:
        prod_sets.append("pack_size_unit = %s")
        prod_params.append(payload.pack_size_unit)
    if "is_perishable" in payload.model_fields_set and payload.is_perishable is not None:
        prod_sets.append("is_perishable = %s")
        prod_params.append(payload.is_perishable)

    if prod_sets:
        prod_params.append(product_id)
        conn.execute(
            f"UPDATE public.products SET {', '.join(prod_sets)}, updated_at = now() WHERE id = %s",
            tuple(prod_params),
        )

    if "primary_ingredient_id" in payload.model_fields_set:
        conn.execute(
            "DELETE FROM public.product_ingredient_matches WHERE product_id = %s AND is_primary = true",
            (product_id,),
        )
        if payload.primary_ingredient_id is not None:
            conn.execute(
                """
                INSERT INTO public.product_ingredient_matches (
                    product_id, ingredient_id, match_confidence, is_primary, is_verified
                )
                VALUES (%s, %s, 1.00, true, false)
                ON CONFLICT (product_id, ingredient_id) DO UPDATE SET is_primary = true
                """,
                (product_id, payload.primary_ingredient_id),
            )

    offer_sets: list[str] = []
    offer_params: list[Any] = []
    after_snapshot: dict[str, Any] = {}
    for f in ("price_egp", "cost_price_egp", "markdown_pct", "min_margin_pct", "is_active"):
        if f in payload.model_fields_set:
            val = getattr(payload, f)
            offer_sets.append(f"{f} = %s")
            offer_params.append(val)
            after_snapshot[f] = str(val) if isinstance(val, Decimal) else val
    if "on_hand_qty" in payload.model_fields_set and payload.on_hand_qty is not None:
        if payload.on_hand_qty < int(row["reserved_qty"]):
            raise StoreOpsError(
                f"لا يمكن تقليل الكمية عن المحجوز للطلبات ({row['reserved_qty']})."
            )
        offer_sets.append("on_hand_qty = %s")
        offer_params.append(payload.on_hand_qty)
        after_snapshot["on_hand_qty"] = payload.on_hand_qty

    if offer_sets:
        offer_params.extend([offer_id, store_id])
        conn.execute(
            f"UPDATE public.store_offers SET {', '.join(offer_sets)} WHERE id = %s AND store_id = %s",
            tuple(offer_params),
        )

    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=role,
        action="catalog.offer_updated",
        entity_type="store_offer",
        entity_id=offer_id,
        after_json=after_snapshot or {"product_updated": True},
    )
    log_transaction_event(
        conn,
        event_type="catalog.offer_updated",
        user_id=actor_user_id,
        store_id=store_id,
        details={"store_offer_id": str(offer_id), **after_snapshot},
    )
    return {"store_offer_id": str(offer_id), "updated": True}


def list_public_store_banners(conn: Any, *, store_id: UUID) -> list[StoreBannerOut]:
    rows = conn.execute(
        """
        SELECT
            id, store_id, title_ar, title_en, subtitle_ar, subtitle_en,
            badge_text_ar, badge_text_en, image_url, gradient_theme,
            cta_target, cta_value, sort_order, starts_at, ends_at,
            is_active, created_at, updated_at
        FROM public.store_banners
        WHERE store_id = %s
          AND is_active = true
          AND (starts_at IS NULL OR starts_at <= now())
          AND (ends_at IS NULL OR ends_at >= now())
        ORDER BY sort_order ASC, created_at DESC
        LIMIT 12
        """,
        (store_id,),
    ).fetchall()
    return [StoreBannerOut.model_validate(r) for r in rows]


def list_admin_store_banners(
    conn: Any, *, store_id: UUID, actor_user_id: UUID
) -> list[StoreBannerOut]:
    _get_actor_permissions(conn, store_id, actor_user_id)
    rows = conn.execute(
        """
        SELECT
            id, store_id, title_ar, title_en, subtitle_ar, subtitle_en,
            badge_text_ar, badge_text_en, image_url, gradient_theme,
            cta_target, cta_value, sort_order, starts_at, ends_at,
            is_active, created_at, updated_at
        FROM public.store_banners
        WHERE store_id = %s
        ORDER BY sort_order ASC, created_at DESC
        """,
        (store_id,),
    ).fetchall()
    return [StoreBannerOut.model_validate(r) for r in rows]


def create_store_banner(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    payload: StoreBannerCreate,
) -> StoreBannerOut:
    role, perms = _get_actor_permissions(conn, store_id, actor_user_id)
    if not perms.can_edit_prices:
        raise StoreOpsForbiddenError("Missing can_edit_prices permission")
    image_clean = _safe_image_url(payload.image_url)
    row = conn.execute(
        """
        INSERT INTO public.store_banners (
            store_id, title_ar, title_en, subtitle_ar, subtitle_en,
            badge_text_ar, badge_text_en, image_url, gradient_theme,
            cta_target, cta_value, sort_order, starts_at, ends_at,
            is_active, created_by
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING
            id, store_id, title_ar, title_en, subtitle_ar, subtitle_en,
            badge_text_ar, badge_text_en, image_url, gradient_theme,
            cta_target, cta_value, sort_order, starts_at, ends_at,
            is_active, created_at, updated_at
        """,
        (
            store_id,
            payload.title_ar.strip(),
            payload.title_en.strip() if payload.title_en else None,
            payload.subtitle_ar.strip() if payload.subtitle_ar else None,
            payload.subtitle_en.strip() if payload.subtitle_en else None,
            payload.badge_text_ar.strip() if payload.badge_text_ar else None,
            payload.badge_text_en.strip() if payload.badge_text_en else None,
            image_clean,
            payload.gradient_theme,
            payload.cta_target,
            payload.cta_value.strip() if payload.cta_value else None,
            payload.sort_order,
            payload.starts_at,
            payload.ends_at,
            payload.is_active,
            actor_user_id,
        ),
    ).fetchone()
    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=role,
        action="banner.created",
        entity_type="store_banner",
        entity_id=row["id"],
        after_json={"title_ar": row["title_ar"], "is_active": row["is_active"]},
    )
    return StoreBannerOut.model_validate(row)


def update_store_banner(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    banner_id: UUID,
    payload: StoreBannerUpdate,
) -> StoreBannerOut:
    role, perms = _get_actor_permissions(conn, store_id, actor_user_id)
    if not perms.can_edit_prices:
        raise StoreOpsForbiddenError("Missing can_edit_prices permission")

    sets: list[str] = ["updated_at = now()"]
    params: list[Any] = []
    for f in (
        "title_ar", "title_en", "subtitle_ar", "subtitle_en",
        "badge_text_ar", "badge_text_en", "image_url", "gradient_theme",
        "cta_target", "cta_value", "sort_order", "starts_at", "ends_at", "is_active",
    ):
        if f in payload.model_fields_set:
            val = getattr(payload, f)
            if f == "image_url":
                val = _safe_image_url(val)
            elif isinstance(val, str):
                val = val.strip() or None if f != "title_ar" else val.strip()
            sets.append(f"{f} = %s")
            params.append(val)

    params.extend([banner_id, store_id])
    row = conn.execute(
        f"""
        UPDATE public.store_banners
        SET {', '.join(sets)}
        WHERE id = %s AND store_id = %s
        RETURNING
            id, store_id, title_ar, title_en, subtitle_ar, subtitle_en,
            badge_text_ar, badge_text_en, image_url, gradient_theme,
            cta_target, cta_value, sort_order, starts_at, ends_at,
            is_active, created_at, updated_at
        """,
        tuple(params),
    ).fetchone()
    if row is None:
        raise StoreOpsNotFoundError("Banner not found")
    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=role,
        action="banner.updated",
        entity_type="store_banner",
        entity_id=banner_id,
        after_json={"title_ar": row["title_ar"], "is_active": row["is_active"]},
    )
    return StoreBannerOut.model_validate(row)


def delete_store_banner(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    banner_id: UUID,
) -> dict[str, Any]:
    role, perms = _get_actor_permissions(conn, store_id, actor_user_id)
    if not perms.can_edit_prices:
        raise StoreOpsForbiddenError("Missing can_edit_prices permission")
    row = conn.execute(
        "DELETE FROM public.store_banners WHERE id = %s AND store_id = %s RETURNING id",
        (banner_id, store_id),
    ).fetchone()
    if row is None:
        raise StoreOpsNotFoundError("Banner not found")
    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=role,
        action="banner.deleted",
        entity_type="store_banner",
        entity_id=banner_id,
    )
    return {"deleted": True, "banner_id": str(banner_id)}


def get_store_settings(conn: Any, *, store_id: UUID, actor_user_id: UUID) -> StoreSettingsOut:
    _get_actor_permissions(conn, store_id, actor_user_id)
    r = conn.execute(
        """
        SELECT store_id, min_margin_pct, customer_delivery_fee_egp,
               free_delivery_threshold_egp, min_order_egp, store_is_open,
               monthly_fixed_overhead_egp, sla_pick_minutes,
               sla_delivery_minutes, default_driver_trip_cost_egp,
               reservation_ttl_minutes, near_expiry_days, feature_flags,
               client_app_version, maintenance_mode,
               maintenance_message_ar, maintenance_message_en,
               last_system_restart_at, updated_at
        FROM public.store_settings
        WHERE store_id = %s
        """,
        (store_id,),
    ).fetchone()
    if r is None:
        raise StoreOpsNotFoundError("Store settings not found")
    return StoreSettingsOut(
        store_id=r["store_id"],
        min_margin_pct=Decimal(str(r["min_margin_pct"])).quantize(_MONEY_QUANT),
        customer_delivery_fee_egp=Decimal(str(r["customer_delivery_fee_egp"])).quantize(_MONEY_QUANT),
        free_delivery_threshold_egp=(
            Decimal(str(r["free_delivery_threshold_egp"])).quantize(_MONEY_QUANT)
            if r.get("free_delivery_threshold_egp") is not None
            else None
        ),
        min_order_egp=Decimal(str(r.get("min_order_egp") or "0.00")).quantize(_MONEY_QUANT),
        store_is_open=bool(r.get("store_is_open", True)),
        monthly_fixed_overhead_egp=Decimal(str(r["monthly_fixed_overhead_egp"])).quantize(_MONEY_QUANT),
        sla_pick_minutes=int(r["sla_pick_minutes"]),
        sla_delivery_minutes=int(r.get("sla_delivery_minutes") or 30),
        default_driver_trip_cost_egp=Decimal(str(r.get("default_driver_trip_cost_egp") or "15.00")).quantize(_MONEY_QUANT),
        reservation_ttl_minutes=int(r["reservation_ttl_minutes"]),
        near_expiry_days=int(r["near_expiry_days"]),
        feature_flags=StoreFeatureFlags.model_validate(r.get("feature_flags") or {}),
        client_app_version=int(r.get("client_app_version") or 1),
        maintenance_mode=bool(r.get("maintenance_mode", False)),
        maintenance_message_ar=r.get("maintenance_message_ar"),
        maintenance_message_en=r.get("maintenance_message_en"),
        last_system_restart_at=r.get("last_system_restart_at"),
        updated_at=r["updated_at"],
    )


def update_store_settings(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    payload: StoreSettingsUpdate,
) -> StoreSettingsOut:
    role, perms = _get_actor_permissions(conn, store_id, actor_user_id)
    if not (perms.can_manage_staff or perms.can_edit_prices):
        raise StoreOpsForbiddenError("Missing can_manage_staff or can_edit_prices permission")

    assignments: list[str] = []
    params: list[Any] = []
    changed: dict[str, Any] = {}
    for field in (
        "min_margin_pct",
        "customer_delivery_fee_egp",
        "free_delivery_threshold_egp",
        "min_order_egp",
        "store_is_open",
        "monthly_fixed_overhead_egp",
        "sla_pick_minutes",
        "sla_delivery_minutes",
        "default_driver_trip_cost_egp",
        "reservation_ttl_minutes",
        "near_expiry_days",
        "maintenance_mode",
        "maintenance_message_ar",
        "maintenance_message_en",
    ):
        if field in payload.model_fields_set:
            val = getattr(payload, field)
            if val is not None or field in (
                "free_delivery_threshold_egp",
                "maintenance_message_ar",
                "maintenance_message_en",
            ):
                assignments.append(f"{field} = %s")
                params.append(val)
                changed[field] = str(val) if isinstance(val, Decimal) else val

    if "feature_flags" in payload.model_fields_set and payload.feature_flags is not None:
        cur = conn.execute(
            "SELECT feature_flags FROM public.store_settings WHERE store_id = %s FOR UPDATE",
            (store_id,),
        ).fetchone()
        merged_flags = merge_feature_flags(
            cur.get("feature_flags") if cur else None,
            payload.feature_flags,
        )
        assignments.append("feature_flags = %s::jsonb")
        params.append(json.dumps(merged_flags))
        changed["feature_flags"] = payload.feature_flags

    if assignments:
        params.append(store_id)
        conn.execute(
            f"UPDATE public.store_settings SET {', '.join(assignments)} WHERE store_id = %s",
            tuple(params),
        )
        _write_audit(
            conn,
            store_id=store_id,
            actor_id=actor_user_id,
            actor_role=role,
            action="store_settings.updated",
            entity_type="store_settings",
            entity_id=store_id,
            after_json=changed,
        )
        log_transaction_event(
            conn,
            event_type="store_settings.updated",
            user_id=actor_user_id,
            store_id=store_id,
            details={"fields": list(changed.keys())},
        )
    return get_store_settings(conn, store_id=store_id, actor_user_id=actor_user_id)


def list_store_audit_logs(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    limit: int = 80,
) -> list[AuditLogOut]:
    _, perms = _get_actor_permissions(conn, store_id, actor_user_id)
    if not perms.can_manage_staff:
        raise StoreOpsForbiddenError("Missing can_manage_staff permission")

    rows = conn.execute(
        """
        SELECT id, store_id, actor_id, actor_role, action, entity_type,
               entity_id, before_json, after_json, created_at
        FROM public.audit_logs
        WHERE store_id = %s
        ORDER BY created_at DESC
        LIMIT %s
        """,
        (store_id, limit),
    ).fetchall()
    return [AuditLogOut.model_validate(r) for r in rows]


# -----------------------------------------------------------------------------
# Payroll, Operating Expenses & Supplier Purchases (0003l)
# -----------------------------------------------------------------------------
def list_store_expenses(
    conn: Any, *, store_id: UUID, actor_user_id: UUID, days: int = 90
) -> list[StoreExpenseOut]:
    _, perms = _get_actor_permissions(conn, store_id, actor_user_id)
    if not perms.can_view_costs:
        raise StoreOpsForbiddenError("Missing can_view_costs permission")
    rows = conn.execute(
        """
        SELECT id, store_id, category, title, payee_name, amount_egp,
               expense_date, payment_method, notes, created_by, created_at
        FROM public.store_expenses
        WHERE store_id = %s
          AND expense_date >= ((CURRENT_TIMESTAMP AT TIME ZONE 'Africa/Cairo')::date - %s)
        ORDER BY expense_date DESC, created_at DESC
        LIMIT 200
        """,
        (store_id, min(max(days, 1), 365)),
    ).fetchall()
    return [StoreExpenseOut.model_validate(r) for r in rows]


def create_store_expense(
    conn: Any, *, store_id: UUID, actor_user_id: UUID, payload: StoreExpenseCreate
) -> StoreExpenseOut:
    role, perms = _get_actor_permissions(conn, store_id, actor_user_id)
    if not perms.can_manage_staff:
        raise StoreOpsForbiddenError("Missing can_manage_staff permission")
    exp_date = payload.expense_date or datetime.now(_CAIRO_TZ).date()
    row = conn.execute(
        """
        INSERT INTO public.store_expenses (
            store_id, category, title, payee_name, amount_egp,
            expense_date, payment_method, notes, created_by
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id, store_id, category, title, payee_name, amount_egp,
                  expense_date, payment_method, notes, created_by, created_at
        """,
        (
            store_id,
            payload.category,
            payload.title.strip(),
            payload.payee_name.strip() if payload.payee_name else None,
            payload.amount_egp.quantize(_MONEY_QUANT),
            exp_date,
            payload.payment_method,
            payload.notes.strip() if payload.notes else None,
            actor_user_id,
        ),
    ).fetchone()
    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=role,
        action="expense.created",
        entity_type="store_expense",
        entity_id=row["id"],
        after_json={"category": payload.category, "title": payload.title.strip(), "amount_egp": str(payload.amount_egp)},
    )
    log_transaction_event(
        conn,
        event_type="expense.created",
        user_id=actor_user_id,
        store_id=store_id,
        details={"category": payload.category, "amount_egp": str(payload.amount_egp)},
    )
    return StoreExpenseOut.model_validate(row)


def delete_store_expense(
    conn: Any, *, store_id: UUID, actor_user_id: UUID, expense_id: UUID
) -> dict[str, Any]:
    role, perms = _get_actor_permissions(conn, store_id, actor_user_id)
    if not perms.can_manage_staff:
        raise StoreOpsForbiddenError("Missing can_manage_staff permission")
    row = conn.execute(
        "DELETE FROM public.store_expenses WHERE id = %s AND store_id = %s RETURNING id, title, amount_egp",
        (expense_id, store_id),
    ).fetchone()
    if row is None:
        raise StoreOpsNotFoundError("Expense entry not found")
    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=role,
        action="expense.deleted",
        entity_type="store_expense",
        entity_id=expense_id,
        before_json={"title": row["title"], "amount_egp": str(row["amount_egp"])},
    )
    return {"deleted": True, "expense_id": str(expense_id)}


def list_supplier_purchases(
    conn: Any, *, store_id: UUID, actor_user_id: UUID, days: int = 90
) -> list[SupplierPurchaseOut]:
    _, perms = _get_actor_permissions(conn, store_id, actor_user_id)
    if not perms.can_view_costs:
        raise StoreOpsForbiddenError("Missing can_view_costs permission")
    rows = conn.execute(
        """
        SELECT id, store_id, store_offer_id, product_name_snapshot, supplier_name,
               invoice_number, qty, unit_cost_egp, total_cost_egp, purchase_date,
               expires_at, payment_status, paid_amount_egp, batch_id, notes, created_by, created_at
        FROM public.supplier_purchases
        WHERE store_id = %s
          AND purchase_date >= ((CURRENT_TIMESTAMP AT TIME ZONE 'Africa/Cairo')::date - %s)
        ORDER BY purchase_date DESC, created_at DESC
        LIMIT 200
        """,
        (store_id, min(max(days, 1), 365)),
    ).fetchall()
    return [SupplierPurchaseOut.model_validate(r) for r in rows]


def create_supplier_purchase(
    conn: Any, *, store_id: UUID, actor_user_id: UUID, payload: SupplierPurchaseCreate
) -> SupplierPurchaseOut:
    """Record supplier invoice and optionally auto-receive stock batch (NO P&L double-count)."""
    role, perms = _get_actor_permissions(conn, store_id, actor_user_id)
    if not (perms.can_edit_prices or perms.can_manage_staff):
        raise StoreOpsForbiddenError("Missing can_edit_prices or can_manage_staff permission")

    total_cost = (payload.unit_cost_egp * payload.qty).quantize(_MONEY_QUANT, rounding=ROUND_HALF_UP)
    if payload.payment_status == "paid":
        paid_amt = total_cost
    elif payload.payment_status == "credit":
        paid_amt = Decimal("0.00")
    else:
        paid_amt = min(total_cost, (payload.paid_amount_egp or Decimal("0.00")).quantize(_MONEY_QUANT))

    batch_id: UUID | None = None
    if payload.store_offer_id is not None:
        offer = conn.execute(
            "SELECT id FROM public.store_offers WHERE id = %s AND store_id = %s FOR UPDATE",
            (payload.store_offer_id, store_id),
        ).fetchone()
        if offer is None:
            raise StoreOpsNotFoundError("Linked store offer not found")
        settings_row = conn.execute(
            "SELECT feature_flags FROM public.store_settings WHERE store_id = %s",
            (store_id,),
        ).fetchone()
        fefo_on = bool(
            ((settings_row.get("feature_flags") if settings_row else None) or {}).get(
                "enable_fefo_batches", True
            )
        )
        if fefo_on or payload.expires_at is not None:
            exp_date = payload.expires_at or datetime.now(_CAIRO_TZ).date().replace(
                year=datetime.now(_CAIRO_TZ).year + 1
            )
            batch_row = conn.execute(
                """
                INSERT INTO public.store_inventory_batches (
                    store_id, store_offer_id, lot_code, on_hand_qty,
                    expires_at, verification_status, unit_cost_egp
                )
                VALUES (%s, %s, %s, %s, %s, 'verified', %s)
                RETURNING id
                """,
                (
                    store_id,
                    payload.store_offer_id,
                    payload.invoice_number.strip() if payload.invoice_number else "PO-BATCH",
                    payload.qty,
                    exp_date,
                    payload.unit_cost_egp.quantize(_MONEY_QUANT),
                ),
            ).fetchone()
            batch_id = batch_row["id"]
        conn.execute(
            """
            UPDATE public.store_offers
            SET on_hand_qty = on_hand_qty + %s,
                cost_price_egp = %s
            WHERE id = %s AND store_id = %s
            """,
            (payload.qty, payload.unit_cost_egp.quantize(_MONEY_QUANT), payload.store_offer_id, store_id),
        )

    p_date = payload.purchase_date or datetime.now(_CAIRO_TZ).date()
    row = conn.execute(
        """
        INSERT INTO public.supplier_purchases (
            store_id, store_offer_id, product_name_snapshot, supplier_name,
            invoice_number, qty, unit_cost_egp, purchase_date, expires_at,
            payment_status, paid_amount_egp, batch_id, notes, created_by
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id, store_id, store_offer_id, product_name_snapshot, supplier_name,
                  invoice_number, qty, unit_cost_egp, total_cost_egp, purchase_date,
                  expires_at, payment_status, paid_amount_egp, batch_id, notes, created_by, created_at
        """,
        (
            store_id,
            payload.store_offer_id,
            payload.product_name_snapshot.strip(),
            payload.supplier_name.strip(),
            payload.invoice_number.strip() if payload.invoice_number else None,
            payload.qty,
            payload.unit_cost_egp.quantize(_MONEY_QUANT),
            p_date,
            payload.expires_at,
            payload.payment_status,
            paid_amt,
            batch_id,
            payload.notes.strip() if payload.notes else None,
            actor_user_id,
        ),
    ).fetchone()
    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=role,
        action="purchase.recorded",
        entity_type="supplier_purchase",
        entity_id=row["id"],
        after_json={
            "supplier_name": payload.supplier_name.strip(),
            "qty": payload.qty,
            "total_cost_egp": str(total_cost),
            "payment_status": payload.payment_status,
        },
    )
    log_transaction_event(
        conn,
        event_type="purchase.recorded",
        user_id=actor_user_id,
        store_id=store_id,
        details={"supplier_name": payload.supplier_name.strip(), "total_cost_egp": str(total_cost)},
    )
    return SupplierPurchaseOut.model_validate(row)


def update_supplier_purchase_payment(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    purchase_id: UUID,
    payload: SupplierPurchasePaymentUpdate,
) -> SupplierPurchaseOut:
    role, perms = _get_actor_permissions(conn, store_id, actor_user_id)
    if not (perms.can_edit_prices or perms.can_manage_staff):
        raise StoreOpsForbiddenError("Missing permission to update purchase payment")
    cur = conn.execute(
        "SELECT total_cost_egp FROM public.supplier_purchases WHERE id = %s AND store_id = %s FOR UPDATE",
        (purchase_id, store_id),
    ).fetchone()
    if cur is None:
        raise StoreOpsNotFoundError("Purchase invoice not found")
    total = Decimal(str(cur["total_cost_egp"])).quantize(_MONEY_QUANT)
    paid = total if payload.payment_status == "paid" else min(total, payload.paid_amount_egp.quantize(_MONEY_QUANT))
    row = conn.execute(
        """
        UPDATE public.supplier_purchases
        SET payment_status = %s, paid_amount_egp = %s
        WHERE id = %s AND store_id = %s
        RETURNING id, store_id, store_offer_id, product_name_snapshot, supplier_name,
                  invoice_number, qty, unit_cost_egp, total_cost_egp, purchase_date,
                  expires_at, payment_status, paid_amount_egp, batch_id, notes, created_by, created_at
        """,
        (payload.payment_status, paid, purchase_id, store_id),
    ).fetchone()
    _write_audit(
        conn,
        store_id=store_id,
        actor_id=actor_user_id,
        actor_role=role,
        action="purchase.payment_updated",
        entity_type="supplier_purchase",
        entity_id=purchase_id,
        after_json={"payment_status": payload.payment_status, "paid_amount_egp": str(paid)},
    )
    return SupplierPurchaseOut.model_validate(row)


def get_store_finance_summary(
    conn: Any, *, store_id: UUID, actor_user_id: UUID, days: int = 30
) -> StoreFinanceSummaryOut:
    _, perms = _get_actor_permissions(conn, store_id, actor_user_id)
    if not perms.can_view_costs:
        raise StoreOpsForbiddenError("Missing can_view_costs permission")
    w = min(max(days, 1), 365)
    exp = conn.execute(
        """
        SELECT
            coalesce(sum(amount_egp) FILTER (WHERE category = 'payroll'), 0)::numeric(12,2) AS payroll,
            coalesce(sum(amount_egp) FILTER (WHERE category <> 'payroll'), 0)::numeric(12,2) AS other_opex,
            coalesce(sum(amount_egp), 0)::numeric(12,2) AS total_exp
        FROM public.store_expenses
        WHERE store_id = %s
          AND expense_date >= ((CURRENT_TIMESTAMP AT TIME ZONE 'Africa/Cairo')::date - %s)
        """,
        (store_id, w),
    ).fetchone()
    pur = conn.execute(
        """
        SELECT
            coalesce(sum(total_cost_egp), 0)::numeric(12,2) AS total_pur,
            coalesce(sum(paid_amount_egp), 0)::numeric(12,2) AS cash_paid,
            coalesce(sum(greatest(0, total_cost_egp - paid_amount_egp)), 0)::numeric(12,2) AS credit_due
        FROM public.supplier_purchases
        WHERE store_id = %s
          AND purchase_date >= ((CURRENT_TIMESTAMP AT TIME ZONE 'Africa/Cairo')::date - %s)
        """,
        (store_id, w),
    ).fetchone()
    return StoreFinanceSummaryOut(
        store_id=store_id,
        days=w,
        total_payroll_egp=Decimal(str(exp["payroll"])).quantize(_MONEY_QUANT),
        total_other_expenses_egp=Decimal(str(exp["other_opex"])).quantize(_MONEY_QUANT),
        total_expenses_egp=Decimal(str(exp["total_exp"])).quantize(_MONEY_QUANT),
        total_purchases_egp=Decimal(str(pur["total_pur"])).quantize(_MONEY_QUANT),
        purchases_cash_paid_egp=Decimal(str(pur["cash_paid"])).quantize(_MONEY_QUANT),
        purchases_credit_due_egp=Decimal(str(pur["credit_due"])).quantize(_MONEY_QUANT),
    )
