-- =============================================================================
-- FoodWise AI — Migration 0003l:
--   1) Complete 6-stage Order Lifecycle:
--      pending -> confirmed -> picking -> packed -> out_for_delivery -> delivered
--      + driver_name, driver_phone, dispatched_at, delivered_at
--   2) Manual order confirmation toggle (`require_manual_order_confirm: true`)
--   3) `public.store_expenses` (Payroll & Operating Expenses -> Operating Profit)
--   4) `public.supplier_purchases` (Inventory Purchases -> Stock & Cash Flow,
--      ZERO double-counting against COGS/Shrinkage)
--   5) Update `app_private.fn_authorized_daily_profit` to recognize packed /
--      out_for_delivery / delivered orders and deduct actual daily store_expenses
-- =============================================================================

BEGIN;

-- -----------------------------------------------------------------------------
-- 1. Expand public.orders for 6-stage fulfillment & delivery tracking
-- -----------------------------------------------------------------------------
ALTER TABLE public.orders
    ADD COLUMN IF NOT EXISTS dispatched_at timestamptz,
    ADD COLUMN IF NOT EXISTS delivered_at timestamptz,
    ADD COLUMN IF NOT EXISTS driver_name text,
    ADD COLUMN IF NOT EXISTS driver_phone text;

ALTER TABLE public.orders DROP CONSTRAINT IF EXISTS orders_status_check;
ALTER TABLE public.orders
    ADD CONSTRAINT orders_status_check
    CHECK (status = ANY (ARRAY[
        'pending'::text,
        'confirmed'::text,
        'picking'::text,
        'packed'::text,
        'out_for_delivery'::text,
        'delivered'::text,
        'cancelled'::text
    ]));

CREATE OR REPLACE FUNCTION app_private.fn_guard_cart_checkout_transition()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO ''
AS $function$
DECLARE
    v_order_id uuid;
    v_order_status text;
    v_payment_method text;
    v_order_gross numeric(12,2);
    v_order_discount numeric(12,2);
    v_delivery_fee numeric(12,2);
    v_payable_total numeric(12,2);
    v_line_gross numeric(12,2);
    v_item_discounts numeric(12,2);
BEGIN
    IF OLD.status = 'open' AND NEW.status = 'checked_out' THEN
        SELECT o.id, o.status, o.payment_method, o.gross_sales_egp,
               o.order_discount_egp, o.customer_delivery_fee_egp, o.payable_total_egp
        INTO v_order_id, v_order_status, v_payment_method, v_order_gross,
             v_order_discount, v_delivery_fee, v_payable_total
        FROM public.orders o
        WHERE o.cart_id = NEW.id
          AND o.customer_id = NEW.user_id
          AND o.household_id = NEW.household_id
          AND o.store_id = NEW.store_id;

        IF v_order_id IS NULL THEN
            RAISE EXCEPTION 'a checked-out cart must have its matching order';
        END IF;
        IF NOT EXISTS (SELECT 1 FROM public.order_items oi WHERE oi.order_id = v_order_id) THEN
            RAISE EXCEPTION 'a checked-out cart order must contain items';
        END IF;
        IF EXISTS (
            SELECT 1
            FROM public.cart_items ci
            LEFT JOIN public.order_items oi
              ON oi.order_id = v_order_id
             AND oi.store_offer_id = ci.store_offer_id
            WHERE ci.cart_id = NEW.id
            GROUP BY ci.store_offer_id, ci.qty
            HAVING count(oi.id) <> 1 OR coalesce(sum(oi.qty), 0) <> ci.qty
        ) OR EXISTS (
            SELECT 1
            FROM public.order_items oi
            WHERE oi.order_id = v_order_id
              AND NOT EXISTS (
                  SELECT 1 FROM public.cart_items ci
                  WHERE ci.cart_id = NEW.id AND ci.store_offer_id = oi.store_offer_id
              )
        ) THEN
            RAISE EXCEPTION 'a checked-out cart order must preserve each cart item exactly once';
        END IF;
        SELECT coalesce(sum(oi.qty * oi.unit_price_egp), 0)::numeric(12,2),
               coalesce(sum(oi.item_discount_egp), 0)::numeric(12,2)
        INTO v_line_gross, v_item_discounts
        FROM public.order_items oi
        WHERE oi.order_id = v_order_id;
        IF v_order_gross <> v_line_gross
           OR v_payable_total <> v_line_gross - v_order_discount - v_item_discounts + v_delivery_fee THEN
            RAISE EXCEPTION 'checkout totals do not match the order item snapshots';
        END IF;
        IF EXISTS (
            SELECT 1
            FROM public.order_items oi
            WHERE oi.order_id = v_order_id
              AND NOT EXISTS (
                  SELECT 1
                  FROM public.inventory_reservations ir
                  WHERE ir.order_id = oi.order_id
                    AND ir.order_item_id = oi.id
                    AND ir.status = 'reserved'
                    AND ir.qty >= oi.qty
                    AND (ir.expires_at IS NULL OR ir.expires_at > statement_timestamp())
              )
        ) THEN
            RAISE EXCEPTION 'a checked-out cart order needs a live hold for every item';
        END IF;
        IF (v_payment_method = 'cod' AND v_order_status NOT IN ('pending', 'confirmed'))
           OR (v_payment_method <> 'cod' AND v_order_status <> 'pending') THEN
            RAISE EXCEPTION 'checkout order state does not match its payment method';
        END IF;
    END IF;
    RETURN NEW;
END;
$function$;

CREATE OR REPLACE FUNCTION app_private.fn_guard_order_mutation()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO ''
AS $function$
DECLARE
    v_collected numeric(12,2);
    v_actor uuid := (SELECT auth.uid());
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF v_actor IS NULL THEN
            RAISE EXCEPTION 'order mutation requires a verified actor context';
        END IF;
        IF NEW.status <> 'pending' THEN
            RAISE EXCEPTION 'orders must be created pending';
        END IF;
        IF NOT EXISTS (
            SELECT 1 FROM public.household_memberships hm
            WHERE hm.household_id = NEW.household_id AND hm.user_id = NEW.customer_id
              AND hm.role = 'household_owner' AND hm.status = 'active'
        ) THEN
            RAISE EXCEPTION 'only an active household owner may place a store order';
        END IF;
        IF NEW.customer_id <> v_actor THEN
            RAISE EXCEPTION 'order customer must match the authenticated user';
        END IF;
        RETURN NEW;
    END IF;

    IF v_actor IS NULL THEN
        RAISE EXCEPTION 'order mutation requires a verified actor context';
    END IF;

    IF OLD.status <> 'pending' AND (
        NEW.store_id IS DISTINCT FROM OLD.store_id
        OR NEW.household_id IS DISTINCT FROM OLD.household_id
        OR NEW.customer_id IS DISTINCT FROM OLD.customer_id
        OR NEW.address_snapshot_json IS DISTINCT FROM OLD.address_snapshot_json
        OR NEW.payment_method IS DISTINCT FROM OLD.payment_method
        OR NEW.gross_sales_egp IS DISTINCT FROM OLD.gross_sales_egp
        OR NEW.order_discount_egp IS DISTINCT FROM OLD.order_discount_egp
        OR NEW.customer_delivery_fee_egp IS DISTINCT FROM OLD.customer_delivery_fee_egp
        OR NEW.payable_total_egp IS DISTINCT FROM OLD.payable_total_egp
    ) THEN
        RAISE EXCEPTION 'confirmed order identity, address and financial snapshots are immutable';
    END IF;
    IF NEW.status = OLD.status AND NEW IS DISTINCT FROM OLD THEN
        RAISE EXCEPTION 'order fields may only change during a valid state transition';
    END IF;

    IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
        (OLD.status = 'pending' AND NEW.status IN ('confirmed', 'cancelled'))
        OR (OLD.status = 'confirmed' AND NEW.status IN ('picking', 'cancelled'))
        OR (OLD.status = 'picking' AND NEW.status IN ('packed', 'cancelled'))
        OR (OLD.status = 'packed' AND NEW.status IN ('out_for_delivery', 'cancelled'))
        OR (OLD.status = 'out_for_delivery' AND NEW.status IN ('delivered', 'cancelled'))
    ) THEN
        RAISE EXCEPTION 'invalid order state transition: % -> %', OLD.status, NEW.status;
    END IF;

    IF NEW.status IS DISTINCT FROM OLD.status THEN
        IF NEW.status = 'confirmed' AND NEW.payment_method = 'cod' AND NOT (
            v_actor = OLD.customer_id
            OR app_private.fn_user_has_store_role(OLD.store_id, v_actor, 'picker_packer')
            OR app_private.fn_user_has_store_role(OLD.store_id, v_actor, 'dispatch_manager')
            OR app_private.fn_user_has_store_role(OLD.store_id, v_actor, 'store_admin')
        ) THEN
            RAISE EXCEPTION 'COD order confirmation requires the customer or active store staff';
        ELSIF NEW.status = 'confirmed' AND NEW.payment_method <> 'cod'
              AND NOT app_private.fn_user_has_store_role(OLD.store_id, v_actor, 'store_admin') THEN
            RAISE EXCEPTION 'prepaid order confirmation requires a store administrator';
        ELSIF NEW.status IN ('picking', 'packed') AND NOT (
            app_private.fn_user_has_store_role(OLD.store_id, v_actor, 'picker_packer')
            OR app_private.fn_user_has_store_role(OLD.store_id, v_actor, 'store_admin')
        ) THEN
            RAISE EXCEPTION 'picking and packing require an active picker or store administrator';
        ELSIF NEW.status IN ('out_for_delivery', 'delivered') AND NOT (
            app_private.fn_user_has_store_role(OLD.store_id, v_actor, 'picker_packer')
            OR app_private.fn_user_has_store_role(OLD.store_id, v_actor, 'dispatch_manager')
            OR app_private.fn_user_has_store_role(OLD.store_id, v_actor, 'delivery_driver')
            OR app_private.fn_user_has_store_role(OLD.store_id, v_actor, 'store_admin')
        ) THEN
            RAISE EXCEPTION 'dispatch and delivery require active fulfillment or delivery staff';
        ELSIF NEW.status = 'cancelled' AND NOT (
            (v_actor = OLD.customer_id AND OLD.status IN ('pending', 'confirmed'))
            OR app_private.fn_user_has_store_permission(OLD.store_id, v_actor, 'can_cancel_orders')
        ) THEN
            RAISE EXCEPTION 'order cancellation requires the customer before picking or can_cancel_orders';
        END IF;
    END IF;

    IF NEW.status = 'confirmed' AND OLD.status <> 'confirmed' THEN
        IF NEW.payment_method = 'cod' THEN
            NULL;
        ELSE
            SELECT coalesce(sum(pre.amount_egp), 0)
            INTO v_collected
            FROM public.payment_reconciliation_events pre
            WHERE pre.order_id = NEW.id
              AND pre.event_type = 'collection_confirmed'
              AND pre.payment_method = NEW.payment_method;
            IF v_collected < NEW.payable_total_egp THEN
                RAISE EXCEPTION 'prepaid order cannot be confirmed before full collection is confirmed';
            END IF;
        END IF;
        IF NOT EXISTS (SELECT 1 FROM public.order_items oi WHERE oi.order_id = NEW.id) THEN
            RAISE EXCEPTION 'an order needs at least one item before confirmation';
        END IF;
        IF EXISTS (
            SELECT 1
            FROM public.order_items oi
            WHERE oi.order_id = NEW.id
              AND NOT EXISTS (
                  SELECT 1 FROM public.inventory_reservations ir
                  WHERE ir.order_item_id = oi.id
                    AND ir.status = 'reserved'
                    AND ir.qty >= oi.qty
                    AND (ir.expires_at IS NULL OR ir.expires_at > now())
              )
        ) THEN
            RAISE EXCEPTION 'order cannot be confirmed without a live reservation for every item';
        END IF;
        NEW.confirmed_at := coalesce(NEW.confirmed_at, now());
    END IF;
    IF NEW.status = 'picking' AND OLD.status <> 'picking' THEN
        NEW.picking_started_at := coalesce(NEW.picking_started_at, now());
    END IF;
    IF NEW.status = 'packed' AND OLD.status <> 'packed' THEN
        NEW.packed_at := coalesce(NEW.packed_at, now());
    END IF;
    IF NEW.status = 'out_for_delivery' AND OLD.status <> 'out_for_delivery' THEN
        NEW.dispatched_at := coalesce(NEW.dispatched_at, now());
    END IF;
    IF NEW.status = 'delivered' AND OLD.status <> 'delivered' THEN
        NEW.delivered_at := coalesce(NEW.delivered_at, now());
    END IF;
    RETURN NEW;
END;
$function$;

-- -----------------------------------------------------------------------------
-- 2. Add `require_manual_order_confirm` feature flag (default true)
-- -----------------------------------------------------------------------------
UPDATE public.store_settings
SET feature_flags = jsonb_set(
    coalesce(feature_flags, '{}'::jsonb),
    '{require_manual_order_confirm}',
    'true'::jsonb,
    true
)
WHERE NOT (coalesce(feature_flags, '{}'::jsonb) ? 'require_manual_order_confirm');

ALTER TABLE public.store_settings
    ALTER COLUMN feature_flags SET DEFAULT jsonb_build_object(
        'enable_fefo_batches', true,
        'require_barcode_scan', true,
        'enable_substitutions', true,
        'require_manual_order_confirm', true,
        'enable_cod', true,
        'enable_instapay', true,
        'enable_promo_banners', true,
        'enable_meal_planner', true,
        'enable_ai_copilot', true,
        'enable_customer_feedback', true,
        'enable_client_error_logging', true
    );

CREATE OR REPLACE FUNCTION app_private.fn_public_store_config(p_store_id uuid)
RETURNS TABLE(
    delivery_fee_egp numeric(12,2),
    free_delivery_threshold_egp numeric(12,2),
    min_order_egp numeric(12,2),
    store_is_open boolean,
    feature_flags jsonb
)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    SELECT
        coalesce(ss.customer_delivery_fee_egp, 0.00)::numeric(12,2),
        ss.free_delivery_threshold_egp,
        coalesce(ss.min_order_egp, 0.00)::numeric(12,2),
        coalesce(ss.store_is_open, true),
        coalesce(
            ss.feature_flags,
            jsonb_build_object(
                'enable_fefo_batches', true,
                'require_barcode_scan', true,
                'enable_substitutions', true,
                'require_manual_order_confirm', true,
                'enable_cod', true,
                'enable_instapay', true,
                'enable_promo_banners', true,
                'enable_meal_planner', true,
                'enable_ai_copilot', true,
                'enable_customer_feedback', true,
                'enable_client_error_logging', true
            )
        )
    FROM public.stores s
    LEFT JOIN public.store_settings ss ON ss.store_id = s.id
    WHERE s.id = p_store_id
      AND s.is_active = true
    LIMIT 1;
$$;

-- -----------------------------------------------------------------------------
-- 3. Payroll & Operating Expenses (`public.store_expenses`)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.store_expenses (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    store_id uuid NOT NULL REFERENCES public.stores(id) ON DELETE CASCADE,
    category text NOT NULL CHECK (category IN (
        'payroll', 'rent', 'utilities', 'packaging',
        'marketing', 'maintenance', 'delivery', 'other'
    )),
    title text NOT NULL,
    payee_name text,
    amount_egp numeric(12,2) NOT NULL CHECK (amount_egp > 0),
    expense_date date NOT NULL DEFAULT ((CURRENT_TIMESTAMP AT TIME ZONE 'Africa/Cairo')::date),
    payment_method text NOT NULL DEFAULT 'cash' CHECK (payment_method IN (
        'cash', 'bank_transfer', 'instapay', 'petty_cash'
    )),
    notes text,
    created_by uuid REFERENCES public.profiles(id) ON DELETE SET NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_store_expenses_store_date ON public.store_expenses (store_id, expense_date DESC);
CREATE INDEX IF NOT EXISTS idx_store_expenses_store_category ON public.store_expenses (store_id, category);
CREATE INDEX IF NOT EXISTS idx_store_expenses_created_by ON public.store_expenses (created_by);

ALTER TABLE public.store_expenses ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.store_expenses FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON public.store_expenses TO foodwise_ops;

DROP POLICY IF EXISTS p_ops_store_expenses_select ON public.store_expenses;
CREATE POLICY p_ops_store_expenses_select ON public.store_expenses
    FOR SELECT TO foodwise_ops
    USING (app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_view_costs'));

DROP POLICY IF EXISTS p_ops_store_expenses_insert ON public.store_expenses;
CREATE POLICY p_ops_store_expenses_insert ON public.store_expenses
    FOR INSERT TO foodwise_ops
    WITH CHECK (app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_manage_staff'));

DROP POLICY IF EXISTS p_ops_store_expenses_delete ON public.store_expenses;
CREATE POLICY p_ops_store_expenses_delete ON public.store_expenses
    FOR DELETE TO foodwise_ops
    USING (app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_manage_staff'));

-- -----------------------------------------------------------------------------
-- 4. Supplier Inventory Purchases (`public.supplier_purchases` — NO P&L double-count)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.supplier_purchases (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    store_id uuid NOT NULL REFERENCES public.stores(id) ON DELETE CASCADE,
    store_offer_id uuid REFERENCES public.store_offers(id) ON DELETE SET NULL,
    product_name_snapshot text NOT NULL,
    supplier_name text NOT NULL,
    invoice_number text,
    qty integer NOT NULL CHECK (qty > 0),
    unit_cost_egp numeric(12,2) NOT NULL CHECK (unit_cost_egp > 0),
    total_cost_egp numeric(12,2) GENERATED ALWAYS AS (round((qty * unit_cost_egp)::numeric, 2)) STORED,
    purchase_date date NOT NULL DEFAULT ((CURRENT_TIMESTAMP AT TIME ZONE 'Africa/Cairo')::date),
    expires_at date,
    payment_status text NOT NULL DEFAULT 'paid' CHECK (payment_status IN ('paid', 'partial', 'credit')),
    paid_amount_egp numeric(12,2) NOT NULL DEFAULT 0.00 CHECK (paid_amount_egp >= 0),
    batch_id uuid REFERENCES public.store_inventory_batches(id) ON DELETE SET NULL,
    notes text,
    created_by uuid REFERENCES public.profiles(id) ON DELETE SET NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_supplier_purchases_store_date ON public.supplier_purchases (store_id, purchase_date DESC);
CREATE INDEX IF NOT EXISTS idx_supplier_purchases_offer_id ON public.supplier_purchases (store_offer_id);
CREATE INDEX IF NOT EXISTS idx_supplier_purchases_batch_id ON public.supplier_purchases (batch_id);
CREATE INDEX IF NOT EXISTS idx_supplier_purchases_created_by ON public.supplier_purchases (created_by);

ALTER TABLE public.supplier_purchases ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.supplier_purchases FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON public.supplier_purchases TO foodwise_ops;

DROP POLICY IF EXISTS p_ops_supplier_purchases_select ON public.supplier_purchases;
CREATE POLICY p_ops_supplier_purchases_select ON public.supplier_purchases
    FOR SELECT TO foodwise_ops
    USING (app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_view_costs'));

DROP POLICY IF EXISTS p_ops_supplier_purchases_insert ON public.supplier_purchases;
CREATE POLICY p_ops_supplier_purchases_insert ON public.supplier_purchases
    FOR INSERT TO foodwise_ops
    WITH CHECK (
        app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_edit_prices')
        OR app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_manage_staff')
    );

DROP POLICY IF EXISTS p_ops_supplier_purchases_update ON public.supplier_purchases;
CREATE POLICY p_ops_supplier_purchases_update ON public.supplier_purchases
    FOR UPDATE TO foodwise_ops
    USING (
        app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_edit_prices')
        OR app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_manage_staff')
    );

-- -----------------------------------------------------------------------------
-- 5. Update Daily Profit function (include out_for_delivery/delivered & store_expenses)
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION app_private.fn_authorized_daily_profit(
    p_store_id uuid,
    p_days integer DEFAULT 30
)
RETURNS TABLE(
    day_date date,
    store_id uuid,
    recognized_orders_count bigint,
    gross_sales_egp numeric,
    discounts_egp numeric,
    refunds_egp numeric,
    net_sales_egp numeric,
    cogs_egp numeric,
    gross_profit_egp numeric,
    shrinkage_egp numeric,
    contribution_profit_egp numeric,
    prorated_overhead_egp numeric,
    operating_profit_egp numeric
)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path TO ''
AS $function$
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
              o.status IN ('packed', 'out_for_delivery', 'delivered')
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
    ),
    expense_agg AS (
        SELECT se.expense_date AS day_date,
               coalesce(sum(se.amount_egp), 0)::numeric(12,2) AS opex_egp
        FROM public.store_expenses se
        WHERE se.store_id = p_store_id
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
        (d.daily_overhead + coalesce(ea.opex_egp, 0))::numeric(12,2) AS prorated_overhead_egp,
        (
            (coalesce(os.gross_sales_egp, 0) - coalesce(os.discounts_egp, 0) - coalesce(ra.refunds_egp, 0))
            - (coalesce(os.gross_cogs_egp, 0) - coalesce(ra.cogs_reversal_egp, 0))
            - coalesce(wa.shrinkage_egp, 0)
            - (d.daily_overhead + coalesce(ea.opex_egp, 0))
        )::numeric(12,2) AS operating_profit_egp
    FROM days d
    LEFT JOIN order_sales os ON os.day_date = d.day_date
    LEFT JOIN refund_agg ra ON ra.day_date = d.day_date
    LEFT JOIN waste_agg wa ON wa.day_date = d.day_date
    LEFT JOIN expense_agg ea ON ea.day_date = d.day_date
    ORDER BY d.day_date ASC;
$function$;

COMMIT;
