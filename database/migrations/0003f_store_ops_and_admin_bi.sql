-- =============================================================================
-- FoodWise AI — Migration 0003f: Store Ops (/picker), Admin BI (/admin) & RBAC
-- =============================================================================
-- Target: PostgreSQL 17 (Supabase) | Depends on 0001..0003e
-- Scope:
--   1. Dedicated non-login, non-BYPASSRLS `foodwise_ops` DB role for store
--      fulfillment, FEFO batch allocation, safe substitutions, waste, refunds,
--      staff RBAC, and commercial P&L BI (keeps `foodwise_backend` checkout
--      role strictly isolated and untouched).
--   2. Substitution proposal metadata columns on `public.order_items` +
--      updated `public.v_customer_order_items` (`security_invoker = true`).
--   3. Customer-approved substitution insert support inside
--      `fn_guard_order_item_mutation()` and `fn_guard_inventory_reservation()`.
--   4. 6-state no-double-counting commercial P&L function & security_invoker
--      view (`public.v_daily_profit_summary`).
--   5. Safe staff email lookup helper gated by `can_manage_staff`.
--   6. Least-privilege grants & RLS policies for `foodwise_ops`.
-- =============================================================================

BEGIN;

-- -----------------------------------------------------------------------------
-- 1. Dedicated least-privilege role: foodwise_ops
-- -----------------------------------------------------------------------------
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'foodwise_ops'
    ) THEN
        CREATE ROLE foodwise_ops
            NOLOGIN NOCREATEDB NOCREATEROLE NOINHERIT;
    END IF;
END;
$$;

ALTER ROLE foodwise_ops
    WITH NOLOGIN NOCREATEDB NOCREATEROLE NOINHERIT;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM pg_catalog.pg_roles
        WHERE rolname = 'foodwise_ops'
          AND (rolsuper OR rolbypassrls OR rolreplication OR rolcanlogin)
    ) THEN
        RAISE EXCEPTION 'foodwise_ops must remain NOLOGIN, NOSUPERUSER, NOREPLICATION, and NOBYPASSRLS';
    END IF;
END;
$$;

GRANT foodwise_ops TO postgres;
GRANT USAGE ON SCHEMA public, app_private TO foodwise_ops;

GRANT EXECUTE ON FUNCTION app_private.fn_caller_uid() TO foodwise_ops;
GRANT EXECUTE ON FUNCTION app_private.fn_is_household_member(uuid) TO foodwise_ops;
GRANT EXECUTE ON FUNCTION app_private.fn_is_household_owner(uuid) TO foodwise_ops;
GRANT EXECUTE ON FUNCTION app_private.fn_has_store_role(uuid, text) TO foodwise_ops;
GRANT EXECUTE ON FUNCTION app_private.fn_has_store_permission(uuid, text) TO foodwise_ops;
GRANT EXECUTE ON FUNCTION app_private.fn_user_has_store_role(uuid, uuid, text) TO foodwise_ops;
GRANT EXECUTE ON FUNCTION app_private.fn_user_has_store_permission(uuid, uuid, text) TO foodwise_ops;
GRANT EXECUTE ON FUNCTION app_private.fn_public_sellable_qty(uuid) TO foodwise_ops;
GRANT EXECUTE ON FUNCTION app_private.fn_authorized_sku_margin() TO foodwise_ops;

-- -----------------------------------------------------------------------------
-- 2. Substitution proposal columns on order_items + v_customer_order_items
-- -----------------------------------------------------------------------------
ALTER TABLE public.order_items
    ADD COLUMN IF NOT EXISTS proposed_substitute_offer_id uuid NULL
        REFERENCES public.store_offers(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS proposed_substitute_price_egp numeric(12,2) NULL,
    ADD COLUMN IF NOT EXISTS substitution_price_diff_egp numeric(12,2) NULL,
    ADD COLUMN IF NOT EXISTS substitution_reason text NULL;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'chk_order_items_proposed_sub_price'
          AND conrelid = 'public.order_items'::regclass
    ) THEN
        ALTER TABLE public.order_items
            ADD CONSTRAINT chk_order_items_proposed_sub_price
            CHECK (proposed_substitute_price_egp IS NULL OR proposed_substitute_price_egp > 0);
    END IF;
END;
$$;

GRANT SELECT (
    proposed_substitute_offer_id,
    proposed_substitute_price_egp,
    substitution_price_diff_egp,
    substitution_reason
) ON public.order_items TO authenticated;

CREATE OR REPLACE VIEW public.v_customer_order_items
WITH (security_invoker = true)
AS
SELECT oi.id,
       oi.order_id,
       oi.product_id,
       oi.qty,
       oi.picked_qty,
       oi.unit_price_egp,
       oi.item_discount_egp,
       oi.substitution_status,
       oi.substituted_from_product_id,
       oi.proposed_substitute_offer_id,
       oi.proposed_substitute_price_egp,
       oi.substitution_price_diff_egp,
       oi.substitution_reason
FROM public.order_items oi;

GRANT SELECT ON public.v_customer_order_items TO authenticated, foodwise_ops;

-- -----------------------------------------------------------------------------
-- 3. Allow customer-approved substitution append during picking
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION app_private.fn_guard_order_item_mutation()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_order_status text;
    v_order_id uuid;
    v_order_customer uuid;
    v_order_store uuid;
    v_actor uuid := (SELECT auth.uid());
BEGIN
    IF v_actor IS NULL THEN
        RAISE EXCEPTION 'order-item mutation requires a verified actor context';
    END IF;
    IF TG_OP = 'DELETE' THEN
        v_order_id := OLD.order_id;
    ELSE
        v_order_id := NEW.order_id;
    END IF;
    SELECT o.status, o.customer_id, o.store_id
    INTO v_order_status, v_order_customer, v_order_store
    FROM public.orders o WHERE o.id = v_order_id;
    IF TG_OP <> 'DELETE' AND NOT EXISTS (
        SELECT 1
        FROM public.orders o
        JOIN public.store_offers so
          ON so.id = NEW.store_offer_id AND so.store_id = o.store_id AND so.product_id = NEW.product_id
        WHERE o.id = NEW.order_id
    ) THEN
        RAISE EXCEPTION 'order item product and offer must belong to the order store';
    END IF;
    IF TG_OP = 'DELETE' THEN
        IF v_order_status <> 'pending' OR v_actor <> v_order_customer THEN
            RAISE EXCEPTION 'order items cannot be deleted after order confirmation';
        END IF;
        RETURN OLD;
    END IF;
    IF v_order_status IN ('packed', 'cancelled') THEN
        RAISE EXCEPTION 'order items are frozen after packing or cancellation';
    END IF;
    IF v_order_status = 'pending' AND v_actor <> v_order_customer THEN
        RAISE EXCEPTION 'only the order customer may edit pending order items';
    END IF;
    IF v_order_status = 'confirmed' THEN
        RAISE EXCEPTION 'confirmed order items cannot be edited before picking';
    END IF;
    IF v_order_status = 'picking' AND NOT (
        v_actor = v_order_customer
        OR app_private.fn_user_has_store_role(v_order_store, v_actor, 'picker_packer')
        OR app_private.fn_user_has_store_role(v_order_store, v_actor, 'store_admin')
    ) THEN
        RAISE EXCEPTION 'picking item changes require the customer or an active picker';
    END IF;
    IF TG_OP = 'INSERT' AND v_order_status = 'picking' AND NOT (
        app_private.fn_user_has_store_role(v_order_store, v_actor, 'picker_packer')
        OR app_private.fn_user_has_store_role(v_order_store, v_actor, 'store_admin')
        OR (
            v_actor = v_order_customer
            AND NEW.substituted_from_product_id IS NOT NULL
            AND NEW.substitution_status = 'approved'
        )
    ) THEN
        RAISE EXCEPTION 'only an active picker or approving customer may append a substitution item';
    END IF;
    IF TG_OP = 'UPDATE' AND NEW.picked_qty IS DISTINCT FROM OLD.picked_qty AND v_order_status <> 'picking' THEN
        RAISE EXCEPTION 'picked quantity can only change while an order is being picked';
    END IF;
    IF TG_OP = 'UPDATE' AND NEW.picked_qty IS DISTINCT FROM OLD.picked_qty AND NOT (
        app_private.fn_user_has_store_role(v_order_store, v_actor, 'picker_packer')
        OR app_private.fn_user_has_store_role(v_order_store, v_actor, 'store_admin')
    ) THEN
        RAISE EXCEPTION 'only an active picker may change picked quantity';
    END IF;
    IF TG_OP = 'UPDATE' AND v_order_status <> 'pending' AND (
        NEW.order_id IS DISTINCT FROM OLD.order_id
        OR NEW.store_offer_id IS DISTINCT FROM OLD.store_offer_id
        OR NEW.product_id IS DISTINCT FROM OLD.product_id
        OR NEW.qty IS DISTINCT FROM OLD.qty
        OR NEW.unit_price_egp IS DISTINCT FROM OLD.unit_price_egp
        OR NEW.item_discount_egp IS DISTINCT FROM OLD.item_discount_egp
    ) THEN
        RAISE EXCEPTION 'order item price and product snapshots cannot be edited after confirmation';
    END IF;
    IF TG_OP = 'UPDATE' AND NEW.unit_cost_egp IS DISTINCT FROM OLD.unit_cost_egp AND (
        v_order_status <> 'picking'
        OR NOT (
            app_private.fn_user_has_store_role(v_order_store, v_actor, 'picker_packer')
            OR app_private.fn_user_has_store_role(v_order_store, v_actor, 'store_admin')
        )
    ) THEN
        RAISE EXCEPTION 'batch-based unit cost may only be finalized by a picker before packing';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION app_private.fn_guard_inventory_reservation()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_payment_method text;
    v_ttl integer;
    v_order_status text;
    v_order_customer uuid;
    v_item_sub_status text;
    v_actor uuid := (SELECT auth.uid());
BEGIN
    IF v_actor IS NULL THEN
        RAISE EXCEPTION 'reservation mutation requires a verified actor context';
    END IF;
    IF TG_OP = 'INSERT' THEN
        SELECT o.payment_method, o.status, o.customer_id
        INTO v_payment_method, v_order_status, v_order_customer
        FROM public.orders o WHERE o.id = NEW.order_id AND o.store_id = NEW.store_id;
        IF NOT FOUND THEN RAISE EXCEPTION 'reservation order/store mismatch'; END IF;
        IF v_order_status = 'pending' AND v_actor <> v_order_customer THEN
            RAISE EXCEPTION 'checkout reservation must be created by the order customer';
        ELSIF v_order_status = 'picking' THEN
            SELECT oi.substitution_status INTO v_item_sub_status
            FROM public.order_items oi WHERE oi.id = NEW.order_item_id;
            IF NOT (
                app_private.fn_user_has_store_role(NEW.store_id, v_actor, 'picker_packer')
                OR app_private.fn_user_has_store_role(NEW.store_id, v_actor, 'store_admin')
                OR (v_actor = v_order_customer AND v_item_sub_status = 'approved')
            ) THEN
                RAISE EXCEPTION 'substitution reservation requires an active picker or approving customer';
            END IF;
        ELSIF v_order_status NOT IN ('pending', 'picking') THEN
            RAISE EXCEPTION 'reservation can only be created at checkout or during picking';
        END IF;
        NEW.status := 'reserved';
        NEW.resolved_at := NULL;
        IF v_payment_method = 'cod' THEN
            NEW.expires_at := NULL;
        ELSE
            SELECT ss.reservation_ttl_minutes INTO v_ttl
            FROM public.store_settings ss WHERE ss.store_id = NEW.store_id;
            NEW.expires_at := NEW.created_at + make_interval(mins => coalesce(v_ttl, 15));
        END IF;
        RETURN NEW;
    END IF;
    IF OLD.status <> 'reserved' OR NEW.status NOT IN ('committed', 'released', 'expired') THEN
        RAISE EXCEPTION 'reservation must make one transition from reserved to a terminal state';
    END IF;
    SELECT o.status, o.customer_id INTO v_order_status, v_order_customer
    FROM public.orders o WHERE o.id = OLD.order_id AND o.store_id = OLD.store_id;
    IF NEW.status = 'committed' AND v_order_status <> 'picking' THEN
        RAISE EXCEPTION 'reservation can only be committed while its order is being picked';
    END IF;
    IF NEW.status = 'committed' AND NOT (
        app_private.fn_user_has_store_role(OLD.store_id, v_actor, 'picker_packer')
        OR app_private.fn_user_has_store_role(OLD.store_id, v_actor, 'store_admin')
    ) THEN
        RAISE EXCEPTION 'reservation commit requires an active picker';
    END IF;
    IF NEW.status = 'released' AND NOT (
        (v_actor = v_order_customer AND v_order_status IN ('pending', 'confirmed', 'picking'))
        OR app_private.fn_user_has_store_permission(OLD.store_id, v_actor, 'can_cancel_orders')
        OR app_private.fn_user_has_store_role(OLD.store_id, v_actor, 'picker_packer')
    ) THEN
        RAISE EXCEPTION 'reservation release requires the customer, picker or can_cancel_orders';
    END IF;
    IF NEW.status = 'expired' AND NOT
       app_private.fn_user_has_store_permission(OLD.store_id, v_actor, 'can_cancel_orders') THEN
        RAISE EXCEPTION 'reservation expiry reconciliation requires a staff actor with can_cancel_orders';
    END IF;
    IF NEW.id IS DISTINCT FROM OLD.id
       OR NEW.store_id IS DISTINCT FROM OLD.store_id
       OR NEW.store_offer_id IS DISTINCT FROM OLD.store_offer_id
       OR NEW.order_id IS DISTINCT FROM OLD.order_id
       OR NEW.order_item_id IS DISTINCT FROM OLD.order_item_id
       OR NEW.qty IS DISTINCT FROM OLD.qty
       OR NEW.expires_at IS DISTINCT FROM OLD.expires_at
       OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
        RAISE EXCEPTION 'reservation identity, quantity and original expiry are immutable';
    END IF;
    IF NEW.status = 'expired' AND (OLD.expires_at IS NULL OR OLD.expires_at > now()) THEN
        RAISE EXCEPTION 'only a timed-out reservation may transition to expired';
    END IF;
    NEW.resolved_at := coalesce(NEW.resolved_at, now());
    RETURN NEW;
END;
$$;

-- -----------------------------------------------------------------------------
-- 4. Commercial 6-State P&L Function & security_invoker View
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION app_private.fn_authorized_daily_profit(
    p_store_id uuid,
    p_days integer DEFAULT 30
)
RETURNS TABLE (
    day_date date,
    store_id uuid,
    recognized_orders_count bigint,
    gross_sales_egp numeric(12,2),
    discounts_egp numeric(12,2),
    refunds_egp numeric(12,2),
    net_sales_egp numeric(12,2),
    cogs_egp numeric(12,2),
    gross_profit_egp numeric(12,2),
    shrinkage_egp numeric(12,2),
    contribution_profit_egp numeric(12,2),
    prorated_overhead_egp numeric(12,2),
    operating_profit_egp numeric(12,2)
)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    WITH params AS (
        SELECT
            ((CURRENT_TIMESTAMP AT TIME ZONE 'Africa/Cairo')::date - greatest(0, least(p_days, 365) - 1)) AS start_date,
            (CURRENT_TIMESTAMP AT TIME ZONE 'Africa/Cairo')::date AS end_date,
            coalesce(
                (SELECT round(ss.monthly_fixed_overhead_egp / 30.0, 2)
                 FROM public.store_settings ss WHERE ss.store_id = p_store_id),
                0::numeric(12,2)
            ) AS daily_overhead
    ),
    days AS (
        SELECT generate_series(p.start_date, p.end_date, interval '1 day')::date AS day_date,
               p.daily_overhead
        FROM params p
        WHERE app_private.fn_user_has_store_permission(p_store_id, (SELECT auth.uid()), 'can_view_costs')
    ),
    recognized_orders AS (
        SELECT o.id,
               ((coalesce(o.packed_at, o.created_at)) AT TIME ZONE 'Africa/Cairo')::date AS day_date,
               o.order_discount_egp
        FROM public.orders o
        WHERE o.store_id = p_store_id
          AND (
              o.status = 'packed'
              OR (
                  o.status = 'cancelled'
                  AND o.payment_method <> 'cod'
                  AND EXISTS (
                      SELECT 1 FROM public.payment_reconciliation_events pre
                      WHERE pre.order_id = o.id AND pre.event_type = 'collection_confirmed'
                  )
              )
          )
    ),
    order_sales AS (
        SELECT ro.day_date,
               count(DISTINCT ro.id) AS orders_count,
               coalesce(sum(oi.qty * oi.unit_price_egp), 0)::numeric(12,2) AS gross_sales_egp,
               (
                   coalesce((SELECT sum(ro2.order_discount_egp) FROM recognized_orders ro2 WHERE ro2.day_date = ro.day_date), 0)
                   + coalesce(sum(oi.item_discount_egp), 0)
               )::numeric(12,2) AS discounts_egp,
               coalesce(sum(oi.qty * oi.unit_cost_egp), 0)::numeric(12,2) AS gross_cogs_egp
        FROM recognized_orders ro
        LEFT JOIN public.order_items oi
          ON oi.order_id = ro.id AND oi.substitution_status <> 'replaced'
        GROUP BY ro.day_date
    ),
    refund_agg AS (
        SELECT (ral.created_at AT TIME ZONE 'Africa/Cairo')::date AS day_date,
               coalesce(sum(ral.sales_adjustment_egp), 0)::numeric(12,2) AS refunds_egp,
               coalesce(sum(ral.cogs_reversal_egp), 0)::numeric(12,2) AS cogs_reversal_egp
        FROM public.refund_adjustment_ledger ral
        WHERE ral.store_id = p_store_id
        GROUP BY 1
    ),
    waste_agg AS (
        SELECT (wl.logged_at AT TIME ZONE 'Africa/Cairo')::date AS day_date,
               coalesce(sum(wl.total_cost_egp), 0)::numeric(12,2) AS shrinkage_egp
        FROM public.waste_logs wl
        WHERE wl.store_id = p_store_id
        GROUP BY 1
    )
    SELECT
        d.day_date,
        p_store_id AS store_id,
        coalesce(os.orders_count, 0) AS recognized_orders_count,
        coalesce(os.gross_sales_egp, 0)::numeric(12,2) AS gross_sales_egp,
        coalesce(os.discounts_egp, 0)::numeric(12,2) AS discounts_egp,
        coalesce(ra.refunds_egp, 0)::numeric(12,2) AS refunds_egp,
        (coalesce(os.gross_sales_egp, 0) - coalesce(os.discounts_egp, 0) - coalesce(ra.refunds_egp, 0))::numeric(12,2) AS net_sales_egp,
        (coalesce(os.gross_cogs_egp, 0) - coalesce(ra.cogs_reversal_egp, 0))::numeric(12,2) AS cogs_egp,
        (
            (coalesce(os.gross_sales_egp, 0) - coalesce(os.discounts_egp, 0) - coalesce(ra.refunds_egp, 0))
            - (coalesce(os.gross_cogs_egp, 0) - coalesce(ra.cogs_reversal_egp, 0))
        )::numeric(12,2) AS gross_profit_egp,
        coalesce(wa.shrinkage_egp, 0)::numeric(12,2) AS shrinkage_egp,
        (
            (coalesce(os.gross_sales_egp, 0) - coalesce(os.discounts_egp, 0) - coalesce(ra.refunds_egp, 0))
            - (coalesce(os.gross_cogs_egp, 0) - coalesce(ra.cogs_reversal_egp, 0))
            - coalesce(wa.shrinkage_egp, 0)
        )::numeric(12,2) AS contribution_profit_egp,
        d.daily_overhead::numeric(12,2) AS prorated_overhead_egp,
        (
            (coalesce(os.gross_sales_egp, 0) - coalesce(os.discounts_egp, 0) - coalesce(ra.refunds_egp, 0))
            - (coalesce(os.gross_cogs_egp, 0) - coalesce(ra.cogs_reversal_egp, 0))
            - coalesce(wa.shrinkage_egp, 0)
            - d.daily_overhead
        )::numeric(12,2) AS operating_profit_egp
    FROM days d
    LEFT JOIN order_sales os ON os.day_date = d.day_date
    LEFT JOIN refund_agg ra ON ra.day_date = d.day_date
    LEFT JOIN waste_agg wa ON wa.day_date = d.day_date
    ORDER BY d.day_date ASC;
$$;

REVOKE ALL ON FUNCTION app_private.fn_authorized_daily_profit(uuid, integer) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION app_private.fn_authorized_daily_profit(uuid, integer) TO authenticated, foodwise_ops;

CREATE OR REPLACE VIEW public.v_daily_profit_summary
WITH (security_invoker = true)
AS
SELECT dp.*
FROM public.stores s
CROSS JOIN LATERAL app_private.fn_authorized_daily_profit(s.id, 30) dp
WHERE s.is_active
  AND app_private.fn_has_store_permission(s.id, 'can_view_costs');

GRANT SELECT ON public.v_daily_profit_summary TO authenticated, foodwise_ops;

-- -----------------------------------------------------------------------------
-- 5. Safe email -> profile_id lookup for 1-click Admin Staff Provisioning
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION app_private.fn_find_profile_id_by_email(
    p_store_id uuid,
    p_email text
)
RETURNS uuid
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    SELECT p.id
    FROM auth.users u
    JOIN public.profiles p ON p.id = u.id
    WHERE app_private.fn_user_has_store_permission(p_store_id, (SELECT auth.uid()), 'can_manage_staff')
      AND lower(u.email) = lower(btrim(p_email))
    LIMIT 1;
$$;

REVOKE ALL ON FUNCTION app_private.fn_find_profile_id_by_email(uuid, text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION app_private.fn_find_profile_id_by_email(uuid, text) TO foodwise_ops;

-- -----------------------------------------------------------------------------
-- 6. Scoped grants & RLS policies for foodwise_ops
-- -----------------------------------------------------------------------------
GRANT SELECT ON
    public.stores,
    public.products,
    public.ingredients,
    public.ingredient_aliases,
    public.ingredient_allergens,
    public.product_allergens,
    public.product_ingredient_matches,
    public.allergens,
    public.profiles,
    public.v_public_store_offers,
    public.v_sku_margin_health,
    public.v_order_payment_reconciliation,
    public.user_dietary_constraints,
    public.household_member_profiles
TO foodwise_ops;

GRANT SELECT, INSERT, UPDATE ON
    public.staff_memberships,
    public.store_offers,
    public.store_inventory_batches,
    public.orders,
    public.order_items,
    public.inventory_reservations
TO foodwise_ops;

GRANT SELECT, UPDATE ON public.store_settings TO foodwise_ops;

GRANT SELECT, INSERT ON
    public.order_item_batch_allocations,
    public.waste_logs,
    public.payment_reconciliation_events,
    public.refund_adjustment_ledger,
    public.audit_logs
TO foodwise_ops;

GRANT INSERT ON public.notifications TO foodwise_ops;

-- Helper predicates for staff policies
CREATE OR REPLACE FUNCTION app_private.fn_is_any_active_store_staff(p_store_id uuid)
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    SELECT EXISTS (
        SELECT 1 FROM public.staff_memberships sm
        WHERE sm.store_id = p_store_id
          AND sm.user_id = (SELECT auth.uid())
          AND sm.is_active
    );
$$;
REVOKE ALL ON FUNCTION app_private.fn_is_any_active_store_staff(uuid) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION app_private.fn_is_any_active_store_staff(uuid) TO authenticated, foodwise_ops;

-- Policies (dropped safely before recreate for idempotency)
DROP POLICY IF EXISTS p_ops_stores_select ON public.stores;
CREATE POLICY p_ops_stores_select ON public.stores
    FOR SELECT TO foodwise_ops USING (is_active);

DROP POLICY IF EXISTS p_ops_profiles_select ON public.profiles;
CREATE POLICY p_ops_profiles_select ON public.profiles
    FOR SELECT TO foodwise_ops USING (
        id = (SELECT auth.uid())
        OR EXISTS (
            SELECT 1 FROM public.staff_memberships me
            WHERE me.user_id = (SELECT auth.uid()) AND me.is_active
        )
    );

DROP POLICY IF EXISTS p_ops_staff_select ON public.staff_memberships;
CREATE POLICY p_ops_staff_select ON public.staff_memberships
    FOR SELECT TO foodwise_ops USING (
        user_id = (SELECT auth.uid())
        OR app_private.fn_has_store_permission(store_id, 'can_manage_staff')
    );

DROP POLICY IF EXISTS p_ops_staff_insert ON public.staff_memberships;
CREATE POLICY p_ops_staff_insert ON public.staff_memberships
    FOR INSERT TO foodwise_ops
    WITH CHECK (app_private.fn_has_store_permission(store_id, 'can_manage_staff'));

DROP POLICY IF EXISTS p_ops_staff_update ON public.staff_memberships;
CREATE POLICY p_ops_staff_update ON public.staff_memberships
    FOR UPDATE TO foodwise_ops
    USING (app_private.fn_has_store_permission(store_id, 'can_manage_staff'))
    WITH CHECK (app_private.fn_has_store_permission(store_id, 'can_manage_staff'));

DROP POLICY IF EXISTS p_ops_store_settings_select ON public.store_settings;
CREATE POLICY p_ops_store_settings_select ON public.store_settings
    FOR SELECT TO foodwise_ops
    USING (app_private.fn_is_any_active_store_staff(store_id));

DROP POLICY IF EXISTS p_ops_store_settings_update ON public.store_settings;
CREATE POLICY p_ops_store_settings_update ON public.store_settings
    FOR UPDATE TO foodwise_ops
    USING (
        app_private.fn_has_store_permission(store_id, 'can_manage_staff')
        OR app_private.fn_has_store_permission(store_id, 'can_edit_prices')
    )
    WITH CHECK (
        app_private.fn_has_store_permission(store_id, 'can_manage_staff')
        OR app_private.fn_has_store_permission(store_id, 'can_edit_prices')
    );

DROP POLICY IF EXISTS p_ops_store_offers_select ON public.store_offers;
CREATE POLICY p_ops_store_offers_select ON public.store_offers
    FOR SELECT TO foodwise_ops
    USING (
        is_active
        OR app_private.fn_is_any_active_store_staff(store_id)
    );

DROP POLICY IF EXISTS p_ops_store_offers_write ON public.store_offers;
CREATE POLICY p_ops_store_offers_write ON public.store_offers
    FOR UPDATE TO foodwise_ops
    USING (
        app_private.fn_has_store_permission(store_id, 'can_edit_prices')
        OR app_private.fn_has_store_permission(store_id, 'can_cancel_orders')
        OR app_private.fn_has_store_role(store_id, 'picker_packer')
        OR app_private.fn_has_store_role(store_id, 'store_admin')
        OR EXISTS (
            SELECT 1 FROM public.orders o
            WHERE o.store_id = store_offers.store_id
              AND o.customer_id = (SELECT auth.uid())
              AND o.status = 'picking'
        )
    )
    WITH CHECK (
        app_private.fn_has_store_permission(store_id, 'can_edit_prices')
        OR app_private.fn_has_store_permission(store_id, 'can_cancel_orders')
        OR app_private.fn_has_store_role(store_id, 'picker_packer')
        OR app_private.fn_has_store_role(store_id, 'store_admin')
        OR EXISTS (
            SELECT 1 FROM public.orders o
            WHERE o.store_id = store_offers.store_id
              AND o.customer_id = (SELECT auth.uid())
              AND o.status = 'picking'
        )
    );

DROP POLICY IF EXISTS p_ops_store_batches_select ON public.store_inventory_batches;
CREATE POLICY p_ops_store_batches_select ON public.store_inventory_batches
    FOR SELECT TO foodwise_ops
    USING (app_private.fn_is_any_active_store_staff(store_id));

DROP POLICY IF EXISTS p_ops_store_batches_insert ON public.store_inventory_batches;
CREATE POLICY p_ops_store_batches_insert ON public.store_inventory_batches
    FOR INSERT TO foodwise_ops
    WITH CHECK (
        app_private.fn_has_store_permission(store_id, 'can_edit_prices')
        OR app_private.fn_has_store_role(store_id, 'store_admin')
    );

DROP POLICY IF EXISTS p_ops_store_batches_update ON public.store_inventory_batches;
CREATE POLICY p_ops_store_batches_update ON public.store_inventory_batches
    FOR UPDATE TO foodwise_ops
    USING (
        app_private.fn_has_store_permission(store_id, 'can_edit_prices')
        OR app_private.fn_has_store_role(store_id, 'picker_packer')
        OR app_private.fn_has_store_role(store_id, 'store_admin')
    )
    WITH CHECK (
        app_private.fn_has_store_permission(store_id, 'can_edit_prices')
        OR app_private.fn_has_store_role(store_id, 'picker_packer')
        OR app_private.fn_has_store_role(store_id, 'store_admin')
    );

DROP POLICY IF EXISTS p_ops_orders_select ON public.orders;
CREATE POLICY p_ops_orders_select ON public.orders
    FOR SELECT TO foodwise_ops
    USING (
        app_private.fn_is_any_active_store_staff(store_id)
        OR app_private.fn_is_household_member(household_id)
    );

DROP POLICY IF EXISTS p_ops_orders_update ON public.orders;
CREATE POLICY p_ops_orders_update ON public.orders
    FOR UPDATE TO foodwise_ops
    USING (
        app_private.fn_has_store_role(store_id, 'picker_packer')
        OR app_private.fn_has_store_role(store_id, 'store_admin')
        OR app_private.fn_has_store_permission(store_id, 'can_cancel_orders')
    )
    WITH CHECK (
        app_private.fn_has_store_role(store_id, 'picker_packer')
        OR app_private.fn_has_store_role(store_id, 'store_admin')
        OR app_private.fn_has_store_permission(store_id, 'can_cancel_orders')
    );

DROP POLICY IF EXISTS p_ops_order_items_select ON public.order_items;
CREATE POLICY p_ops_order_items_select ON public.order_items
    FOR SELECT TO foodwise_ops
    USING (EXISTS (
        SELECT 1 FROM public.orders o
        WHERE o.id = order_items.order_id
          AND (
              app_private.fn_is_any_active_store_staff(o.store_id)
              OR app_private.fn_is_household_member(o.household_id)
          )
    ));

DROP POLICY IF EXISTS p_ops_order_items_insert ON public.order_items;
CREATE POLICY p_ops_order_items_insert ON public.order_items
    FOR INSERT TO foodwise_ops
    WITH CHECK (EXISTS (
        SELECT 1 FROM public.orders o
        WHERE o.id = order_items.order_id
          AND o.status = 'picking'
          AND (
              o.customer_id = (SELECT auth.uid())
              OR app_private.fn_has_store_role(o.store_id, 'picker_packer')
              OR app_private.fn_has_store_role(o.store_id, 'store_admin')
          )
    ));

DROP POLICY IF EXISTS p_ops_order_items_update ON public.order_items;
CREATE POLICY p_ops_order_items_update ON public.order_items
    FOR UPDATE TO foodwise_ops
    USING (EXISTS (
        SELECT 1 FROM public.orders o
        WHERE o.id = order_items.order_id
          AND (
              o.customer_id = (SELECT auth.uid())
              OR app_private.fn_has_store_role(o.store_id, 'picker_packer')
              OR app_private.fn_has_store_role(o.store_id, 'store_admin')
          )
    ))
    WITH CHECK (EXISTS (
        SELECT 1 FROM public.orders o
        WHERE o.id = order_items.order_id
          AND (
              o.customer_id = (SELECT auth.uid())
              OR app_private.fn_has_store_role(o.store_id, 'picker_packer')
              OR app_private.fn_has_store_role(o.store_id, 'store_admin')
          )
    ));

DROP POLICY IF EXISTS p_ops_reservations_all ON public.inventory_reservations;
CREATE POLICY p_ops_reservations_all ON public.inventory_reservations
    FOR ALL TO foodwise_ops
    USING (
        app_private.fn_is_any_active_store_staff(store_id)
        OR EXISTS (
            SELECT 1 FROM public.orders o
            WHERE o.id = inventory_reservations.order_id
              AND o.customer_id = (SELECT auth.uid())
        )
    )
    WITH CHECK (
        app_private.fn_has_store_role(store_id, 'picker_packer')
        OR app_private.fn_has_store_role(store_id, 'store_admin')
        OR app_private.fn_has_store_permission(store_id, 'can_cancel_orders')
        OR EXISTS (
            SELECT 1 FROM public.orders o
            WHERE o.id = inventory_reservations.order_id
              AND o.customer_id = (SELECT auth.uid())
        )
    );

DROP POLICY IF EXISTS p_ops_allocations_select ON public.order_item_batch_allocations;
CREATE POLICY p_ops_allocations_select ON public.order_item_batch_allocations
    FOR SELECT TO foodwise_ops
    USING (
        app_private.fn_has_store_role(store_id, 'picker_packer')
        OR app_private.fn_has_store_permission(store_id, 'can_view_costs')
    );

DROP POLICY IF EXISTS p_ops_allocations_insert ON public.order_item_batch_allocations;
CREATE POLICY p_ops_allocations_insert ON public.order_item_batch_allocations
    FOR INSERT TO foodwise_ops
    WITH CHECK (
        app_private.fn_has_store_role(store_id, 'picker_packer')
        OR app_private.fn_has_store_role(store_id, 'store_admin')
    );

DROP POLICY IF EXISTS p_ops_waste_select ON public.waste_logs;
CREATE POLICY p_ops_waste_select ON public.waste_logs
    FOR SELECT TO foodwise_ops
    USING (
        app_private.fn_has_store_permission(store_id, 'can_view_costs')
        OR app_private.fn_has_store_role(store_id, 'picker_packer')
    );

DROP POLICY IF EXISTS p_ops_waste_insert ON public.waste_logs;
CREATE POLICY p_ops_waste_insert ON public.waste_logs
    FOR INSERT TO foodwise_ops
    WITH CHECK (
        logged_by = (SELECT auth.uid())
        AND (
            app_private.fn_has_store_role(store_id, 'picker_packer')
            OR app_private.fn_has_store_role(store_id, 'store_admin')
        )
    );

DROP POLICY IF EXISTS p_ops_payment_events_all ON public.payment_reconciliation_events;
CREATE POLICY p_ops_payment_events_all ON public.payment_reconciliation_events
    FOR ALL TO foodwise_ops
    USING (
        app_private.fn_has_store_role(store_id, 'store_admin')
        OR app_private.fn_has_store_permission(store_id, 'can_settle_cash')
    )
    WITH CHECK (
        actor_id = (SELECT auth.uid())
        AND app_private.fn_has_store_role(store_id, 'store_admin')
    );

DROP POLICY IF EXISTS p_ops_refunds_select ON public.refund_adjustment_ledger;
CREATE POLICY p_ops_refunds_select ON public.refund_adjustment_ledger
    FOR SELECT TO foodwise_ops
    USING (
        app_private.fn_has_store_permission(store_id, 'can_view_costs')
        OR app_private.fn_has_store_role(store_id, 'store_admin')
    );

DROP POLICY IF EXISTS p_ops_refunds_insert ON public.refund_adjustment_ledger;
CREATE POLICY p_ops_refunds_insert ON public.refund_adjustment_ledger
    FOR INSERT TO foodwise_ops
    WITH CHECK (
        actor_id = (SELECT auth.uid())
        AND (
            app_private.fn_has_store_role(store_id, 'store_admin')
            OR app_private.fn_has_store_permission(store_id, 'can_cancel_orders')
        )
    );

DROP POLICY IF EXISTS p_ops_audit_select ON public.audit_logs;
CREATE POLICY p_ops_audit_select ON public.audit_logs
    FOR SELECT TO foodwise_ops
    USING (
        store_id IS NOT NULL
        AND app_private.fn_has_store_permission(store_id, 'can_manage_staff')
    );

DROP POLICY IF EXISTS p_ops_audit_insert ON public.audit_logs;
CREATE POLICY p_ops_audit_insert ON public.audit_logs
    FOR INSERT TO foodwise_ops
    WITH CHECK (
        store_id IS NOT NULL
        AND actor_id = (SELECT auth.uid())
        AND (
            app_private.fn_is_any_active_store_staff(store_id)
            OR EXISTS (
                SELECT 1 FROM public.orders o
                WHERE o.store_id = audit_logs.store_id
                  AND o.customer_id = (SELECT auth.uid())
            )
        )
    );

DROP POLICY IF EXISTS p_ops_notifications_insert ON public.notifications;
CREATE POLICY p_ops_notifications_insert ON public.notifications
    FOR INSERT TO foodwise_ops
    WITH CHECK (
        store_id IS NOT NULL
        AND app_private.fn_is_any_active_store_staff(store_id)
    );

DROP POLICY IF EXISTS p_ops_constraints_for_picking ON public.user_dietary_constraints;
CREATE POLICY p_ops_constraints_for_picking ON public.user_dietary_constraints
    FOR SELECT TO foodwise_ops
    USING (
        app_private.fn_is_household_member(household_id)
        OR EXISTS (
            SELECT 1 FROM public.orders o
            WHERE o.household_id = user_dietary_constraints.household_id
              AND o.status IN ('confirmed', 'picking')
              AND (
                  app_private.fn_has_store_role(o.store_id, 'picker_packer')
                  OR app_private.fn_has_store_role(o.store_id, 'store_admin')
              )
        )
    );

DROP POLICY IF EXISTS p_ops_member_profiles_for_picking ON public.household_member_profiles;
CREATE POLICY p_ops_member_profiles_for_picking ON public.household_member_profiles
    FOR SELECT TO foodwise_ops
    USING (
        app_private.fn_is_household_member(household_id)
        OR EXISTS (
            SELECT 1 FROM public.orders o
            WHERE o.household_id = household_member_profiles.household_id
              AND o.status IN ('confirmed', 'picking')
              AND (
                  app_private.fn_has_store_role(o.store_id, 'picker_packer')
                  OR app_private.fn_has_store_role(o.store_id, 'store_admin')
              )
        )
    );

COMMIT;
