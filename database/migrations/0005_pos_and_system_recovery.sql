-- =============================================================================
-- FoodWise AI — Migration 0005:
--   1) Dedicated Omnichannel Store POS Ledger (/pos)
--      - `pos_shifts` (cashier shift & Z-Report cash custody)
--      - `pos_cash_movements` (append-only paid_in / paid_out drawer ledger)
--      - `pos_sales` (immutable receipt header, optional customer link)
--      - `pos_sale_items` (supports decimal weighed qty, column-revoked cost)
--      - `pos_sale_returns` (append-only returns with Food-Safety Return Rule)
--   2) RBAC Expansion: `cashier` role template + `can_operate_pos` permission
--   3) Admin System Recovery & Restart Center (`store_settings` columns +
--      expanded `v_public_stores` with `security_invoker = true`)
--   4) Unified Omnichannel P&L (`app_private.fn_authorized_daily_profit`
--      combines Online orders + POS sales with zero double-counting)
--   5) 100% RLS coverage (65/65 public tables) + covering FK indexes
-- =============================================================================

BEGIN;

-- -----------------------------------------------------------------------------
-- 1. RBAC Expansion: `cashier` role template + `can_operate_pos` permission
-- -----------------------------------------------------------------------------
ALTER TABLE public.staff_memberships
    DROP CONSTRAINT IF EXISTS staff_memberships_role_template_check;

ALTER TABLE public.staff_memberships
    ADD CONSTRAINT staff_memberships_role_template_check CHECK (
        role_template IN (
            'store_admin',
            'dispatch_manager',
            'picker_packer',
            'delivery_driver',
            'catalog_pricing_manager',
            'cashier'
        )
    );

CREATE OR REPLACE FUNCTION app_private.fn_role_has_store_permission(
    p_role text,
    p_override jsonb,
    p_permission text
)
RETURNS boolean
LANGUAGE sql
IMMUTABLE
SET search_path = ''
AS $$
    SELECT CASE
        WHEN p_permission NOT IN (
            'can_view_costs',
            'can_edit_prices',
            'can_manage_staff',
            'can_cancel_orders',
            'can_settle_cash',
            'can_operate_pos'
        ) THEN false
        WHEN p_override ? p_permission AND jsonb_typeof(p_override -> p_permission) = 'boolean'
            THEN (p_override ->> p_permission)::boolean
        WHEN p_role = 'store_admin' THEN true
        WHEN p_role = 'dispatch_manager'
            THEN p_permission IN ('can_cancel_orders', 'can_settle_cash', 'can_operate_pos')
        WHEN p_role = 'catalog_pricing_manager'
            THEN p_permission IN ('can_view_costs', 'can_edit_prices')
        WHEN p_role = 'cashier'
            THEN p_permission = 'can_operate_pos'
        ELSE false
    END;
$$;

CREATE OR REPLACE FUNCTION app_private.fn_guard_staff_membership()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_actor_id uuid := (SELECT auth.uid());
    v_bootstrap boolean := current_setting('app.staff_bootstrap', true) = 'on';
    v_permission text;
    v_bootstrap_allowed boolean := false;
BEGIN
    IF TG_OP <> 'DELETE' THEN
        IF jsonb_typeof(NEW.permissions_override) <> 'object'
           OR EXISTS (
                SELECT 1
                FROM jsonb_each(NEW.permissions_override) item
                WHERE item.key NOT IN (
                    'can_view_costs',
                    'can_edit_prices',
                    'can_manage_staff',
                    'can_cancel_orders',
                    'can_settle_cash',
                    'can_operate_pos'
                ) OR jsonb_typeof(item.value) <> 'boolean'
           ) THEN
            RAISE EXCEPTION 'permissions_override contains an unknown key or non-boolean value';
        END IF;
    END IF;

    IF TG_OP = 'INSERT' AND v_bootstrap AND v_actor_id IS NULL
       AND current_user NOT IN ('anon', 'authenticated')
       AND NEW.role_template = 'store_admin'
       AND NEW.created_by = NEW.user_id
       AND NOT EXISTS (
            SELECT 1 FROM public.staff_memberships sm WHERE sm.store_id = NEW.store_id AND sm.is_active
       ) THEN
        v_bootstrap_allowed := true;
    END IF;

    IF NOT v_bootstrap_allowed THEN
        IF v_actor_id IS NULL OR NOT app_private.fn_user_has_store_permission(
            CASE WHEN TG_OP = 'DELETE' THEN OLD.store_id ELSE NEW.store_id END,
            v_actor_id,
            'can_manage_staff'
        ) THEN
            RAISE EXCEPTION 'actor lacks can_manage_staff for this store';
        END IF;

        IF TG_OP <> 'DELETE' THEN
            IF NEW.created_by <> v_actor_id AND TG_OP = 'INSERT' THEN
                RAISE EXCEPTION 'created_by must identify the authenticated staff actor';
            END IF;
            FOREACH v_permission IN ARRAY ARRAY[
                'can_view_costs',
                'can_edit_prices',
                'can_manage_staff',
                'can_cancel_orders',
                'can_settle_cash',
                'can_operate_pos'
            ] LOOP
                IF app_private.fn_role_has_store_permission(
                       NEW.role_template, NEW.permissions_override, v_permission
                   ) AND NOT app_private.fn_user_has_store_permission(
                       NEW.store_id, v_actor_id, v_permission
                   ) THEN
                    RAISE EXCEPTION 'staff change would grant permission % above actor authority', v_permission;
                END IF;
            END LOOP;
        END IF;
    END IF;

    IF TG_OP = 'DELETE' AND OLD.is_active AND OLD.role_template = 'store_admin'
       AND (SELECT count(*) FROM public.staff_memberships sm
            WHERE sm.store_id = OLD.store_id AND sm.is_active AND sm.role_template = 'store_admin') <= 1 THEN
        RAISE EXCEPTION 'cannot remove or demote the last active store administrator';
    ELSIF TG_OP = 'UPDATE' AND OLD.is_active AND OLD.role_template = 'store_admin'
       AND (NOT NEW.is_active OR NEW.role_template <> 'store_admin')
       AND (SELECT count(*) FROM public.staff_memberships sm
            WHERE sm.store_id = OLD.store_id AND sm.is_active AND sm.role_template = 'store_admin') <= 1 THEN
        RAISE EXCEPTION 'cannot remove or demote the last active store administrator';
    END IF;

    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END;
$$;

-- -----------------------------------------------------------------------------
-- 2. Store Settings & Public Store View (Recovery / Restart + enable_pos)
-- -----------------------------------------------------------------------------
ALTER TABLE public.store_settings
    ADD COLUMN IF NOT EXISTS client_app_version integer NOT NULL DEFAULT 1
        CHECK (client_app_version >= 1),
    ADD COLUMN IF NOT EXISTS maintenance_mode boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS maintenance_message_ar text,
    ADD COLUMN IF NOT EXISTS maintenance_message_en text,
    ADD COLUMN IF NOT EXISTS last_system_restart_at timestamptz,
    ADD COLUMN IF NOT EXISTS last_system_restart_by uuid
        REFERENCES public.profiles(id) ON DELETE SET NULL;

CREATE INDEX IF NOT EXISTS idx_store_settings_last_restart_by
    ON public.store_settings (last_system_restart_by)
    WHERE last_system_restart_by IS NOT NULL;

UPDATE public.store_settings
SET feature_flags = coalesce(feature_flags, '{}'::jsonb) || '{"enable_pos": true}'::jsonb
WHERE NOT (coalesce(feature_flags, '{}'::jsonb) ? 'enable_pos');

DROP VIEW IF EXISTS public.v_public_stores;
DROP FUNCTION IF EXISTS app_private.fn_public_store_config(uuid);

CREATE OR REPLACE FUNCTION app_private.fn_public_store_config(p_store_id uuid)
RETURNS TABLE(
    delivery_fee_egp numeric(12,2),
    free_delivery_threshold_egp numeric(12,2),
    min_order_egp numeric(12,2),
    store_is_open boolean,
    feature_flags jsonb,
    client_app_version integer,
    maintenance_mode boolean,
    maintenance_message_ar text,
    maintenance_message_en text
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
                'enable_automated_offers', true,
                'enable_meal_planner', true,
                'enable_ai_copilot', true,
                'enable_customer_feedback', true,
                'enable_client_error_logging', true,
                'enable_pos', true
            )
        ),
        coalesce(ss.client_app_version, 1),
        coalesce(ss.maintenance_mode, false),
        ss.maintenance_message_ar,
        ss.maintenance_message_en
    FROM public.stores s
    LEFT JOIN public.store_settings ss ON ss.store_id = s.id
    WHERE s.id = p_store_id
      AND s.is_active = true
    LIMIT 1;
$$;

REVOKE ALL ON FUNCTION app_private.fn_public_store_config(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app_private.fn_public_store_config(uuid)
    TO anon, authenticated, foodwise_backend, foodwise_ops;

CREATE OR REPLACE VIEW public.v_public_stores
WITH (security_invoker = true) AS
SELECT
    s.id,
    s.name_ar,
    s.name_en,
    coalesce(cfg.delivery_fee_egp, 0.00)::numeric(12,2) AS delivery_fee_egp,
    cfg.free_delivery_threshold_egp,
    coalesce(cfg.min_order_egp, 0.00)::numeric(12,2) AS min_order_egp,
    coalesce(cfg.store_is_open, true) AS store_is_open,
    coalesce(cfg.feature_flags, '{}'::jsonb) AS feature_flags,
    coalesce(cfg.client_app_version, 1) AS client_app_version,
    coalesce(cfg.maintenance_mode, false) AS maintenance_mode,
    cfg.maintenance_message_ar,
    cfg.maintenance_message_en
FROM public.stores s
LEFT JOIN LATERAL app_private.fn_public_store_config(s.id) cfg ON true
WHERE s.is_active = true;

REVOKE ALL ON public.v_public_stores FROM PUBLIC;
GRANT SELECT ON public.v_public_stores
    TO anon, authenticated, foodwise_backend, foodwise_ops;

GRANT UPDATE (
    client_app_version,
    maintenance_mode,
    maintenance_message_ar,
    maintenance_message_en,
    last_system_restart_at,
    last_system_restart_by
) ON public.store_settings TO foodwise_ops;

-- -----------------------------------------------------------------------------
-- 3. Scoped Customer Lookup Helper for POS (never exposes full profile table)
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION app_private.fn_find_customer_for_pos(
    p_store_id uuid,
    p_query text
)
RETURNS TABLE(
    id uuid,
    full_name text,
    phone text,
    customer_segment text
)
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_actor uuid := (SELECT auth.uid());
    v_q text := lower(btrim(coalesce(p_query, '')));
BEGIN
    IF v_actor IS NULL OR NOT app_private.fn_user_has_store_permission(p_store_id, v_actor, 'can_operate_pos') THEN
        RAISE EXCEPTION 'actor lacks can_operate_pos for this store';
    END IF;
    IF length(v_q) < 3 THEN
        RETURN;
    END IF;

    RETURN QUERY
    SELECT p.id, p.full_name, p.phone, p.customer_segment
    FROM public.profiles p
    LEFT JOIN auth.users u ON u.id = p.id
    WHERE lower(coalesce(u.email, '')) = v_q
       OR (
            length(regexp_replace(v_q, '[^0-9]', '', 'g')) >= 8
            AND regexp_replace(coalesce(p.phone, ''), '[^0-9]', '', 'g')
                = regexp_replace(v_q, '[^0-9]', '', 'g')
       )
    LIMIT 1;
END;
$$;

REVOKE ALL ON FUNCTION app_private.fn_find_customer_for_pos(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app_private.fn_find_customer_for_pos(uuid, text) TO authenticated, foodwise_ops;

-- -----------------------------------------------------------------------------
-- 4. Dedicated Omnichannel POS Tables (5 RLS-enabled tables)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.pos_shifts (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    store_id           uuid NOT NULL REFERENCES public.stores(id) ON DELETE RESTRICT,
    cashier_id         uuid NOT NULL REFERENCES public.profiles(id) ON DELETE RESTRICT,
    status             text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
    opening_float_egp  numeric(12,2) NOT NULL DEFAULT 0.00 CHECK (opening_float_egp >= 0),
    expected_cash_egp  numeric(12,2) NULL CHECK (expected_cash_egp IS NULL OR expected_cash_egp >= 0),
    counted_cash_egp   numeric(12,2) NULL CHECK (counted_cash_egp IS NULL OR counted_cash_egp >= 0),
    variance_egp       numeric(12,2) GENERATED ALWAYS AS (
        CASE
            WHEN counted_cash_egp IS NOT NULL AND expected_cash_egp IS NOT NULL
                THEN counted_cash_egp - expected_cash_egp
            ELSE NULL
        END
    ) STORED,
    notes              text NULL,
    opened_at          timestamptz NOT NULL DEFAULT now(),
    closed_at          timestamptz NULL,
    closed_by          uuid NULL REFERENCES public.profiles(id) ON DELETE SET NULL,
    created_at         timestamptz NOT NULL DEFAULT now(),
    UNIQUE (id, store_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_pos_shifts_one_open_per_cashier
    ON public.pos_shifts (store_id, cashier_id)
    WHERE status = 'open';
CREATE INDEX IF NOT EXISTS idx_pos_shifts_store_opened
    ON public.pos_shifts (store_id, opened_at DESC);
CREATE INDEX IF NOT EXISTS idx_pos_shifts_cashier
    ON public.pos_shifts (cashier_id);
CREATE INDEX IF NOT EXISTS idx_pos_shifts_closed_by
    ON public.pos_shifts (closed_by) WHERE closed_by IS NOT NULL;

CREATE TABLE IF NOT EXISTS public.pos_cash_movements (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    shift_id       uuid NOT NULL,
    store_id       uuid NOT NULL,
    movement_type  text NOT NULL CHECK (movement_type IN ('paid_in', 'paid_out')),
    amount_egp     numeric(12,2) NOT NULL CHECK (amount_egp > 0),
    reason         text NOT NULL CHECK (length(btrim(reason)) >= 2),
    actor_id       uuid NOT NULL REFERENCES public.profiles(id) ON DELETE RESTRICT,
    created_at     timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (shift_id, store_id) REFERENCES public.pos_shifts(id, store_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_pos_cash_movements_shift
    ON public.pos_cash_movements (shift_id, created_at ASC);
CREATE INDEX IF NOT EXISTS idx_pos_cash_movements_store
    ON public.pos_cash_movements (store_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_pos_cash_movements_actor
    ON public.pos_cash_movements (actor_id);

DROP TRIGGER IF EXISTS trg_pos_cash_movements_append_only ON public.pos_cash_movements;
CREATE TRIGGER trg_pos_cash_movements_append_only
    BEFORE UPDATE OR DELETE ON public.pos_cash_movements
    FOR EACH ROW EXECUTE FUNCTION public.fn_block_append_only_mutation();

CREATE TABLE IF NOT EXISTS public.pos_sales (
    id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    store_id             uuid NOT NULL REFERENCES public.stores(id) ON DELETE RESTRICT,
    shift_id             uuid NOT NULL,
    receipt_number       text NOT NULL UNIQUE,
    cashier_id           uuid NOT NULL REFERENCES public.profiles(id) ON DELETE RESTRICT,
    customer_id          uuid NULL REFERENCES public.profiles(id) ON DELETE SET NULL,
    customer_phone       text NULL,
    status               text NOT NULL DEFAULT 'completed'
        CHECK (status IN ('completed', 'partially_refunded', 'refunded')),
    payment_method       text NOT NULL
        CHECK (payment_method IN ('cash', 'card', 'instapay', 'wallet', 'split')),
    gross_sales_egp      numeric(12,2) NOT NULL CHECK (gross_sales_egp >= 0),
    discount_egp         numeric(12,2) NOT NULL DEFAULT 0.00 CHECK (discount_egp >= 0),
    net_sales_egp        numeric(12,2) NOT NULL CHECK (net_sales_egp >= 0),
    cash_paid_egp        numeric(12,2) NOT NULL DEFAULT 0.00 CHECK (cash_paid_egp >= 0),
    card_paid_egp        numeric(12,2) NOT NULL DEFAULT 0.00 CHECK (card_paid_egp >= 0),
    instapay_paid_egp    numeric(12,2) NOT NULL DEFAULT 0.00 CHECK (instapay_paid_egp >= 0),
    tendered_cash_egp    numeric(12,2) NOT NULL DEFAULT 0.00 CHECK (tendered_cash_egp >= 0),
    change_due_egp       numeric(12,2) NOT NULL DEFAULT 0.00 CHECK (change_due_egp >= 0),
    payment_reference    text NULL,
    notes                text NULL,
    synced_to_pantry_at  timestamptz NULL,
    created_at           timestamptz NOT NULL DEFAULT now(),
    UNIQUE (id, store_id),
    CHECK (discount_egp <= gross_sales_egp),
    CHECK (net_sales_egp = gross_sales_egp - discount_egp),
    FOREIGN KEY (shift_id, store_id) REFERENCES public.pos_shifts(id, store_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_pos_sales_store_created
    ON public.pos_sales (store_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_pos_sales_shift
    ON public.pos_sales (shift_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_pos_sales_cashier
    ON public.pos_sales (cashier_id);
CREATE INDEX IF NOT EXISTS idx_pos_sales_customer
    ON public.pos_sales (customer_id, created_at DESC) WHERE customer_id IS NOT NULL;

DROP TRIGGER IF EXISTS trg_pos_sales_no_delete ON public.pos_sales;
CREATE TRIGGER trg_pos_sales_no_delete
    BEFORE DELETE ON public.pos_sales
    FOR EACH ROW EXECUTE FUNCTION public.fn_block_append_only_mutation();

CREATE TABLE IF NOT EXISTS public.pos_sale_items (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    sale_id           uuid NOT NULL,
    store_id          uuid NOT NULL,
    store_offer_id    uuid NOT NULL REFERENCES public.store_offers(id) ON DELETE RESTRICT,
    product_id        uuid NOT NULL REFERENCES public.products(id) ON DELETE RESTRICT,
    qty               numeric(12,3) NOT NULL CHECK (qty > 0),
    unit_price_egp    numeric(12,2) NOT NULL CHECK (unit_price_egp > 0),
    item_discount_egp numeric(12,2) NOT NULL DEFAULT 0.00 CHECK (item_discount_egp >= 0),
    unit_cost_egp     numeric(12,2) NOT NULL CHECK (unit_cost_egp > 0),
    returned_qty      numeric(12,3) NOT NULL DEFAULT 0.000
        CHECK (returned_qty >= 0 AND returned_qty <= qty),
    created_at        timestamptz NOT NULL DEFAULT now(),
    UNIQUE (id, sale_id, store_id),
    CHECK (item_discount_egp <= round(qty * unit_price_egp, 2)),
    FOREIGN KEY (sale_id, store_id) REFERENCES public.pos_sales(id, store_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_pos_sale_items_sale
    ON public.pos_sale_items (sale_id);
CREATE INDEX IF NOT EXISTS idx_pos_sale_items_offer
    ON public.pos_sale_items (store_offer_id);
CREATE INDEX IF NOT EXISTS idx_pos_sale_items_product
    ON public.pos_sale_items (product_id);
CREATE INDEX IF NOT EXISTS idx_pos_sale_items_store
    ON public.pos_sale_items (store_id);

DROP TRIGGER IF EXISTS trg_pos_sale_items_no_delete ON public.pos_sale_items;
CREATE TRIGGER trg_pos_sale_items_no_delete
    BEFORE DELETE ON public.pos_sale_items
    FOR EACH ROW EXECUTE FUNCTION public.fn_block_append_only_mutation();

CREATE TABLE IF NOT EXISTS public.pos_sale_returns (
    id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    store_id              uuid NOT NULL REFERENCES public.stores(id) ON DELETE RESTRICT,
    sale_id               uuid NOT NULL,
    sale_item_id          uuid NOT NULL,
    shift_id              uuid NULL,
    qty                   numeric(12,3) NOT NULL CHECK (qty > 0),
    disposition           text NOT NULL CHECK (disposition IN ('return_to_stock', 'return_to_waste')),
    refund_method         text NOT NULL CHECK (refund_method IN ('cash', 'card', 'instapay', 'wallet')),
    sales_adjustment_egp  numeric(12,2) NOT NULL CHECK (sales_adjustment_egp >= 0),
    cogs_reversal_egp     numeric(12,2) NOT NULL CHECK (cogs_reversal_egp >= 0),
    reason                text NOT NULL CHECK (length(btrim(reason)) >= 2),
    actor_id              uuid NOT NULL REFERENCES public.profiles(id) ON DELETE RESTRICT,
    created_at            timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (sale_item_id, sale_id, store_id)
        REFERENCES public.pos_sale_items(id, sale_id, store_id) ON DELETE RESTRICT,
    FOREIGN KEY (shift_id, store_id)
        REFERENCES public.pos_shifts(id, store_id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_pos_sale_returns_store_created
    ON public.pos_sale_returns (store_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_pos_sale_returns_sale
    ON public.pos_sale_returns (sale_id);
CREATE INDEX IF NOT EXISTS idx_pos_sale_returns_item
    ON public.pos_sale_returns (sale_item_id);
CREATE INDEX IF NOT EXISTS idx_pos_sale_returns_shift
    ON public.pos_sale_returns (shift_id) WHERE shift_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_pos_sale_returns_actor
    ON public.pos_sale_returns (actor_id);

DROP TRIGGER IF EXISTS trg_pos_sale_returns_append_only ON public.pos_sale_returns;
CREATE TRIGGER trg_pos_sale_returns_append_only
    BEFORE UPDATE OR DELETE ON public.pos_sale_returns
    FOR EACH ROW EXECUTE FUNCTION public.fn_block_append_only_mutation();

-- -----------------------------------------------------------------------------
-- 5. Enable RLS, Least-Privilege Grants & Column-Level Cost Protection
-- -----------------------------------------------------------------------------
ALTER TABLE public.pos_shifts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.pos_cash_movements ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.pos_sales ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.pos_sale_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.pos_sale_returns ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.pos_shifts FROM PUBLIC, anon, authenticated;
REVOKE ALL ON public.pos_cash_movements FROM PUBLIC, anon, authenticated;
REVOKE ALL ON public.pos_sales FROM PUBLIC, anon, authenticated;
REVOKE ALL ON public.pos_sale_items FROM PUBLIC, anon, authenticated;
REVOKE ALL ON public.pos_sale_returns FROM PUBLIC, anon, authenticated;

-- Customers can read ONLY their own linked POS receipts (NO unit_cost_egp!)
GRANT SELECT ON public.pos_sales TO authenticated;
GRANT SELECT (
    id, sale_id, store_id, store_offer_id, product_id,
    qty, unit_price_egp, item_discount_egp, returned_qty, created_at
) ON public.pos_sale_items TO authenticated;

-- Store ops role gets controlled access governed by RLS
GRANT SELECT, INSERT, UPDATE ON public.pos_shifts TO foodwise_ops;
GRANT SELECT, INSERT ON public.pos_cash_movements TO foodwise_ops;
GRANT SELECT, INSERT, UPDATE ON public.pos_sales TO foodwise_ops;
GRANT SELECT, INSERT, UPDATE ON public.pos_sale_items TO foodwise_ops;
GRANT SELECT, INSERT ON public.pos_sale_returns TO foodwise_ops;

-- RLS: pos_shifts
DROP POLICY IF EXISTS p_ops_pos_shifts_select ON public.pos_shifts;
CREATE POLICY p_ops_pos_shifts_select ON public.pos_shifts
    FOR SELECT TO foodwise_ops
    USING (
        app_private.fn_has_store_permission(store_id, 'can_operate_pos')
        OR app_private.fn_has_store_permission(store_id, 'can_settle_cash')
        OR app_private.fn_has_store_permission(store_id, 'can_view_costs')
    );

DROP POLICY IF EXISTS p_ops_pos_shifts_insert ON public.pos_shifts;
CREATE POLICY p_ops_pos_shifts_insert ON public.pos_shifts
    FOR INSERT TO foodwise_ops
    WITH CHECK (
        cashier_id = (SELECT auth.uid())
        AND app_private.fn_has_store_permission(store_id, 'can_operate_pos')
    );

DROP POLICY IF EXISTS p_ops_pos_shifts_update ON public.pos_shifts;
CREATE POLICY p_ops_pos_shifts_update ON public.pos_shifts
    FOR UPDATE TO foodwise_ops
    USING (
        (cashier_id = (SELECT auth.uid()) AND app_private.fn_has_store_permission(store_id, 'can_operate_pos'))
        OR app_private.fn_has_store_permission(store_id, 'can_settle_cash')
        OR app_private.fn_has_store_role(store_id, 'store_admin')
    )
    WITH CHECK (
        app_private.fn_has_store_permission(store_id, 'can_operate_pos')
        OR app_private.fn_has_store_permission(store_id, 'can_settle_cash')
        OR app_private.fn_has_store_role(store_id, 'store_admin')
    );

-- RLS: pos_cash_movements
DROP POLICY IF EXISTS p_ops_pos_cash_mov_select ON public.pos_cash_movements;
CREATE POLICY p_ops_pos_cash_mov_select ON public.pos_cash_movements
    FOR SELECT TO foodwise_ops
    USING (
        app_private.fn_has_store_permission(store_id, 'can_operate_pos')
        OR app_private.fn_has_store_permission(store_id, 'can_settle_cash')
        OR app_private.fn_has_store_permission(store_id, 'can_view_costs')
    );

DROP POLICY IF EXISTS p_ops_pos_cash_mov_insert ON public.pos_cash_movements;
CREATE POLICY p_ops_pos_cash_mov_insert ON public.pos_cash_movements
    FOR INSERT TO foodwise_ops
    WITH CHECK (
        actor_id = (SELECT auth.uid())
        AND app_private.fn_has_store_permission(store_id, 'can_operate_pos')
    );

-- RLS: pos_sales
DROP POLICY IF EXISTS p_auth_pos_sales_own_select ON public.pos_sales;
CREATE POLICY p_auth_pos_sales_own_select ON public.pos_sales
    FOR SELECT TO authenticated
    USING (customer_id = (SELECT auth.uid()));

DROP POLICY IF EXISTS p_ops_pos_sales_select ON public.pos_sales;
CREATE POLICY p_ops_pos_sales_select ON public.pos_sales
    FOR SELECT TO foodwise_ops
    USING (
        app_private.fn_has_store_permission(store_id, 'can_operate_pos')
        OR app_private.fn_has_store_permission(store_id, 'can_view_costs')
        OR app_private.fn_has_store_permission(store_id, 'can_settle_cash')
    );

DROP POLICY IF EXISTS p_ops_pos_sales_insert ON public.pos_sales;
CREATE POLICY p_ops_pos_sales_insert ON public.pos_sales
    FOR INSERT TO foodwise_ops
    WITH CHECK (
        cashier_id = (SELECT auth.uid())
        AND app_private.fn_has_store_permission(store_id, 'can_operate_pos')
    );

DROP POLICY IF EXISTS p_ops_pos_sales_update ON public.pos_sales;
CREATE POLICY p_ops_pos_sales_update ON public.pos_sales
    FOR UPDATE TO foodwise_ops
    USING (
        app_private.fn_has_store_permission(store_id, 'can_operate_pos')
        OR app_private.fn_has_store_role(store_id, 'store_admin')
    )
    WITH CHECK (
        app_private.fn_has_store_permission(store_id, 'can_operate_pos')
        OR app_private.fn_has_store_role(store_id, 'store_admin')
    );

-- RLS: pos_sale_items
DROP POLICY IF EXISTS p_auth_pos_sale_items_own_select ON public.pos_sale_items;
CREATE POLICY p_auth_pos_sale_items_own_select ON public.pos_sale_items
    FOR SELECT TO authenticated
    USING (
        EXISTS (
            SELECT 1 FROM public.pos_sales ps
            WHERE ps.id = sale_id AND ps.customer_id = (SELECT auth.uid())
        )
    );

DROP POLICY IF EXISTS p_ops_pos_sale_items_select ON public.pos_sale_items;
CREATE POLICY p_ops_pos_sale_items_select ON public.pos_sale_items
    FOR SELECT TO foodwise_ops
    USING (
        app_private.fn_has_store_permission(store_id, 'can_operate_pos')
        OR app_private.fn_has_store_permission(store_id, 'can_view_costs')
        OR app_private.fn_has_store_permission(store_id, 'can_settle_cash')
    );

DROP POLICY IF EXISTS p_ops_pos_sale_items_insert ON public.pos_sale_items;
CREATE POLICY p_ops_pos_sale_items_insert ON public.pos_sale_items
    FOR INSERT TO foodwise_ops
    WITH CHECK (app_private.fn_has_store_permission(store_id, 'can_operate_pos'));

DROP POLICY IF EXISTS p_ops_pos_sale_items_update ON public.pos_sale_items;
CREATE POLICY p_ops_pos_sale_items_update ON public.pos_sale_items
    FOR UPDATE TO foodwise_ops
    USING (
        app_private.fn_has_store_permission(store_id, 'can_operate_pos')
        OR app_private.fn_has_store_role(store_id, 'store_admin')
    )
    WITH CHECK (
        app_private.fn_has_store_permission(store_id, 'can_operate_pos')
        OR app_private.fn_has_store_role(store_id, 'store_admin')
    );

-- RLS: pos_sale_returns
DROP POLICY IF EXISTS p_ops_pos_sale_returns_select ON public.pos_sale_returns;
CREATE POLICY p_ops_pos_sale_returns_select ON public.pos_sale_returns
    FOR SELECT TO foodwise_ops
    USING (
        app_private.fn_has_store_permission(store_id, 'can_operate_pos')
        OR app_private.fn_has_store_permission(store_id, 'can_view_costs')
        OR app_private.fn_has_store_permission(store_id, 'can_settle_cash')
    );

DROP POLICY IF EXISTS p_ops_pos_sale_returns_insert ON public.pos_sale_returns;
CREATE POLICY p_ops_pos_sale_returns_insert ON public.pos_sale_returns
    FOR INSERT TO foodwise_ops
    WITH CHECK (
        actor_id = (SELECT auth.uid())
        AND app_private.fn_has_store_permission(store_id, 'can_operate_pos')
    );

-- Widen `waste_logs` insert policy so cashiers can record `return_to_waste` POS returns
DROP POLICY IF EXISTS p_ops_waste_insert ON public.waste_logs;
CREATE POLICY p_ops_waste_insert ON public.waste_logs
    FOR INSERT TO foodwise_ops
    WITH CHECK (
        logged_by = (SELECT auth.uid())
        AND (
            app_private.fn_has_store_role(store_id, 'picker_packer')
            OR app_private.fn_has_store_role(store_id, 'store_admin')
            OR app_private.fn_has_store_permission(store_id, 'can_operate_pos')
        )
    );

-- -----------------------------------------------------------------------------
-- 6. Unified Omnichannel P&L (`orders` + `pos_sales`, zero double-counting)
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
    pos_header_agg AS (
        SELECT (ps.created_at AT TIME ZONE 'Africa/Cairo')::date AS day_date,
               count(*) AS pos_count,
               coalesce(sum(ps.gross_sales_egp), 0)::numeric(12,2) AS gross_sales_egp,
               coalesce(sum(ps.discount_egp), 0)::numeric(12,2) AS discounts_egp
        FROM public.pos_sales ps
        WHERE ps.store_id = p_store_id
        GROUP BY 1
    ),
    pos_cogs_agg AS (
        SELECT (ps.created_at AT TIME ZONE 'Africa/Cairo')::date AS day_date,
               coalesce(sum(round(psi.qty * psi.unit_cost_egp, 2)), 0)::numeric(12,2) AS gross_cogs_egp
        FROM public.pos_sales ps
        JOIN public.pos_sale_items psi ON psi.sale_id = ps.id
        WHERE ps.store_id = p_store_id
        GROUP BY 1
    ),
    refund_agg AS (
        SELECT day_date,
               coalesce(sum(refunds_egp), 0)::numeric(12,2) AS refunds_egp,
               coalesce(sum(cogs_reversal_egp), 0)::numeric(12,2) AS cogs_reversal_egp
        FROM (
            SELECT (ral.created_at AT TIME ZONE 'Africa/Cairo')::date AS day_date,
                   ral.sales_adjustment_egp AS refunds_egp,
                   ral.cogs_reversal_egp AS cogs_reversal_egp
            FROM public.refund_adjustment_ledger ral
            WHERE ral.store_id = p_store_id
            UNION ALL
            SELECT (psr.created_at AT TIME ZONE 'Africa/Cairo')::date AS day_date,
                   psr.sales_adjustment_egp AS refunds_egp,
                   psr.cogs_reversal_egp AS cogs_reversal_egp
            FROM public.pos_sale_returns psr
            WHERE psr.store_id = p_store_id
        ) combined_refunds
        GROUP BY day_date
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
        (coalesce(os.orders_count, 0) + coalesce(ph.pos_count, 0)) AS recognized_orders_count,
        (coalesce(os.gross_sales_egp, 0) + coalesce(ph.gross_sales_egp, 0))::numeric(12,2) AS gross_sales_egp,
        (coalesce(os.discounts_egp, 0) + coalesce(ph.discounts_egp, 0))::numeric(12,2) AS discounts_egp,
        coalesce(ra.refunds_egp, 0)::numeric(12,2) AS refunds_egp,
        (
            (coalesce(os.gross_sales_egp, 0) + coalesce(ph.gross_sales_egp, 0))
            - (coalesce(os.discounts_egp, 0) + coalesce(ph.discounts_egp, 0))
            - coalesce(ra.refunds_egp, 0)
        )::numeric(12,2) AS net_sales_egp,
        (
            (coalesce(os.gross_cogs_egp, 0) + coalesce(pc.gross_cogs_egp, 0))
            - coalesce(ra.cogs_reversal_egp, 0)
        )::numeric(12,2) AS cogs_egp,
        (
            (
                (coalesce(os.gross_sales_egp, 0) + coalesce(ph.gross_sales_egp, 0))
                - (coalesce(os.discounts_egp, 0) + coalesce(ph.discounts_egp, 0))
                - coalesce(ra.refunds_egp, 0)
            )
            - (
                (coalesce(os.gross_cogs_egp, 0) + coalesce(pc.gross_cogs_egp, 0))
                - coalesce(ra.cogs_reversal_egp, 0)
            )
        )::numeric(12,2) AS gross_profit_egp,
        coalesce(wa.shrinkage_egp, 0)::numeric(12,2) AS shrinkage_egp,
        (
            (
                (coalesce(os.gross_sales_egp, 0) + coalesce(ph.gross_sales_egp, 0))
                - (coalesce(os.discounts_egp, 0) + coalesce(ph.discounts_egp, 0))
                - coalesce(ra.refunds_egp, 0)
            )
            - (
                (coalesce(os.gross_cogs_egp, 0) + coalesce(pc.gross_cogs_egp, 0))
                - coalesce(ra.cogs_reversal_egp, 0)
            )
            - coalesce(wa.shrinkage_egp, 0)
        )::numeric(12,2) AS contribution_profit_egp,
        (d.daily_overhead + coalesce(ea.opex_egp, 0))::numeric(12,2) AS prorated_overhead_egp,
        (
            (
                (coalesce(os.gross_sales_egp, 0) + coalesce(ph.gross_sales_egp, 0))
                - (coalesce(os.discounts_egp, 0) + coalesce(ph.discounts_egp, 0))
                - coalesce(ra.refunds_egp, 0)
            )
            - (
                (coalesce(os.gross_cogs_egp, 0) + coalesce(pc.gross_cogs_egp, 0))
                - coalesce(ra.cogs_reversal_egp, 0)
            )
            - coalesce(wa.shrinkage_egp, 0)
            - (d.daily_overhead + coalesce(ea.opex_egp, 0))
        )::numeric(12,2) AS operating_profit_egp
    FROM days d
    LEFT JOIN order_sales os ON os.day_date = d.day_date
    LEFT JOIN pos_header_agg ph ON ph.day_date = d.day_date
    LEFT JOIN pos_cogs_agg pc ON pc.day_date = d.day_date
    LEFT JOIN refund_agg ra ON ra.day_date = d.day_date
    LEFT JOIN waste_agg wa ON wa.day_date = d.day_date
    LEFT JOIN expense_agg ea ON ea.day_date = d.day_date
    ORDER BY d.day_date ASC;
$function$;

COMMIT;
