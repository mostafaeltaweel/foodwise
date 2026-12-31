-- =============================================================================
-- FoodWise AI — Migration 0003n:
--   CRM, Notifications, Targeted & Automated Offers Engine + Order Cancellation
--   1) Extend `notifications` grants/RLS (ops SELECT + backend INSERT/SELECT)
--   2) Extend `offers` (all-customers support, titles, max_uses_per_user,
--      automation_rule_id) + `offer_redemptions` table
--   3) Create `store_offer_automations` (first_order_delivered, nth_order, winback)
--   4) Add `admin_reply`/`replied_at` on `customer_feedback` + segment helper fn
--   5) Add `enable_automated_offers` feature flag
--   6) Enable customer order cancellation (pending/confirmed -> cancelled)
--      via `foodwise_backend` with hold release
-- =============================================================================

BEGIN;

-- -----------------------------------------------------------------------------
-- 1. Notifications grants & RLS
-- -----------------------------------------------------------------------------
GRANT SELECT ON public.notifications TO foodwise_ops;
GRANT SELECT, INSERT ON public.notifications TO foodwise_backend;

DROP POLICY IF EXISTS p_ops_notifications_select ON public.notifications;
CREATE POLICY p_ops_notifications_select ON public.notifications
    FOR SELECT TO foodwise_ops
    USING (store_id IS NOT NULL AND app_private.fn_is_any_active_store_staff(store_id));

DROP POLICY IF EXISTS p_backend_notifications_insert ON public.notifications;
CREATE POLICY p_backend_notifications_insert ON public.notifications
    FOR INSERT TO foodwise_backend
    WITH CHECK (true);

DROP POLICY IF EXISTS p_backend_notifications_select ON public.notifications;
CREATE POLICY p_backend_notifications_select ON public.notifications
    FOR SELECT TO foodwise_backend
    USING (user_id = (SELECT auth.uid()));

-- -----------------------------------------------------------------------------
-- 2. Extend public.offers + create public.offer_redemptions
-- -----------------------------------------------------------------------------
ALTER TABLE public.offers DROP CONSTRAINT IF EXISTS offers_check2;

ALTER TABLE public.offers
    ADD COLUMN IF NOT EXISTS title_ar text,
    ADD COLUMN IF NOT EXISTS title_en text,
    ADD COLUMN IF NOT EXISTS max_uses_per_user integer NOT NULL DEFAULT 1
        CHECK (max_uses_per_user > 0),
    ADD COLUMN IF NOT EXISTS automation_rule_id uuid;

GRANT SELECT, INSERT, UPDATE, DELETE ON public.offers TO foodwise_ops;
GRANT SELECT ON public.offers TO foodwise_backend;

DROP POLICY IF EXISTS p_ops_offers_select ON public.offers;
CREATE POLICY p_ops_offers_select ON public.offers
    FOR SELECT TO foodwise_ops
    USING (app_private.fn_is_any_active_store_staff(store_id));

DROP POLICY IF EXISTS p_ops_offers_insert ON public.offers;
CREATE POLICY p_ops_offers_insert ON public.offers
    FOR INSERT TO foodwise_ops
    WITH CHECK (
        app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_edit_prices')
        OR app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_manage_staff')
    );

DROP POLICY IF EXISTS p_ops_offers_update ON public.offers;
CREATE POLICY p_ops_offers_update ON public.offers
    FOR UPDATE TO foodwise_ops
    USING (
        app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_edit_prices')
        OR app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_manage_staff')
    );

DROP POLICY IF EXISTS p_ops_offers_delete ON public.offers;
CREATE POLICY p_ops_offers_delete ON public.offers
    FOR DELETE TO foodwise_ops
    USING (
        app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_edit_prices')
        OR app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_manage_staff')
    );

DROP POLICY IF EXISTS p_backend_offers_select ON public.offers;
CREATE POLICY p_backend_offers_select ON public.offers
    FOR SELECT TO foodwise_backend
    USING (is_active AND valid_from <= now() AND valid_until > now());

CREATE TABLE IF NOT EXISTS public.offer_redemptions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    offer_id uuid NOT NULL REFERENCES public.offers(id) ON DELETE CASCADE,
    store_id uuid NOT NULL REFERENCES public.stores(id) ON DELETE CASCADE,
    user_id uuid NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
    order_id uuid NOT NULL REFERENCES public.orders(id) ON DELETE CASCADE,
    discount_applied_egp numeric(12,2) NOT NULL CHECK (discount_applied_egp >= 0),
    redeemed_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (offer_id, order_id)
);

CREATE INDEX IF NOT EXISTS idx_offer_redemptions_offer_user ON public.offer_redemptions (offer_id, user_id);
CREATE INDEX IF NOT EXISTS idx_offer_redemptions_store_id ON public.offer_redemptions (store_id);
CREATE INDEX IF NOT EXISTS idx_offer_redemptions_user_id ON public.offer_redemptions (user_id);
CREATE INDEX IF NOT EXISTS idx_offer_redemptions_order_id ON public.offer_redemptions (order_id);

ALTER TABLE public.offer_redemptions ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.offer_redemptions FROM PUBLIC;
GRANT SELECT ON public.offer_redemptions TO authenticated, foodwise_ops;
GRANT SELECT, INSERT ON public.offer_redemptions TO foodwise_backend;

DROP POLICY IF EXISTS p_offer_redemptions_owner ON public.offer_redemptions;
CREATE POLICY p_offer_redemptions_owner ON public.offer_redemptions
    FOR SELECT TO authenticated
    USING (user_id = (SELECT auth.uid()));

DROP POLICY IF EXISTS p_backend_offer_redemptions_select ON public.offer_redemptions;
CREATE POLICY p_backend_offer_redemptions_select ON public.offer_redemptions
    FOR SELECT TO foodwise_backend
    USING (user_id = (SELECT auth.uid()));

DROP POLICY IF EXISTS p_backend_offer_redemptions_insert ON public.offer_redemptions;
CREATE POLICY p_backend_offer_redemptions_insert ON public.offer_redemptions
    FOR INSERT TO foodwise_backend
    WITH CHECK (user_id = (SELECT auth.uid()));

DROP POLICY IF EXISTS p_ops_offer_redemptions_select ON public.offer_redemptions;
CREATE POLICY p_ops_offer_redemptions_select ON public.offer_redemptions
    FOR SELECT TO foodwise_ops
    USING (app_private.fn_is_any_active_store_staff(store_id));

-- -----------------------------------------------------------------------------
-- 3. Automated Offer Rules (`public.store_offer_automations`)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.store_offer_automations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    store_id uuid NOT NULL REFERENCES public.stores(id) ON DELETE CASCADE,
    name_ar text NOT NULL,
    trigger_type text NOT NULL CHECK (trigger_type IN (
        'first_order_delivered', 'nth_order_delivered', 'winback_inactive'
    )),
    trigger_threshold integer NOT NULL DEFAULT 1 CHECK (trigger_threshold >= 1),
    store_offer_id uuid REFERENCES public.store_offers(id) ON DELETE SET NULL,
    discount_type text NOT NULL CHECK (discount_type IN ('percent', 'fixed')),
    discount_value numeric(12,2) NOT NULL CHECK (discount_value > 0),
    min_order_egp numeric(12,2) NOT NULL DEFAULT 0.00 CHECK (min_order_egp >= 0),
    valid_days integer NOT NULL DEFAULT 7 CHECK (valid_days BETWEEN 1 AND 180),
    notif_title_ar text NOT NULL,
    notif_body_ar text NOT NULL,
    is_active boolean NOT NULL DEFAULT true,
    created_by uuid REFERENCES public.profiles(id) ON DELETE SET NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK (discount_type <> 'percent' OR discount_value <= 100)
);

CREATE INDEX IF NOT EXISTS idx_store_offer_auto_store_active ON public.store_offer_automations (store_id, is_active);
CREATE INDEX IF NOT EXISTS idx_store_offer_auto_offer_id ON public.store_offer_automations (store_offer_id);
CREATE INDEX IF NOT EXISTS idx_store_offer_auto_created_by ON public.store_offer_automations (created_by);

ALTER TABLE public.store_offer_automations ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.store_offer_automations FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.store_offer_automations TO foodwise_ops;

DROP POLICY IF EXISTS p_ops_offer_auto_select ON public.store_offer_automations;
CREATE POLICY p_ops_offer_auto_select ON public.store_offer_automations
    FOR SELECT TO foodwise_ops
    USING (app_private.fn_is_any_active_store_staff(store_id));

DROP POLICY IF EXISTS p_ops_offer_auto_insert ON public.store_offer_automations;
CREATE POLICY p_ops_offer_auto_insert ON public.store_offer_automations
    FOR INSERT TO foodwise_ops
    WITH CHECK (
        app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_edit_prices')
        OR app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_manage_staff')
    );

DROP POLICY IF EXISTS p_ops_offer_auto_update ON public.store_offer_automations;
CREATE POLICY p_ops_offer_auto_update ON public.store_offer_automations
    FOR UPDATE TO foodwise_ops
    USING (
        app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_edit_prices')
        OR app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_manage_staff')
    );

DROP POLICY IF EXISTS p_ops_offer_auto_delete ON public.store_offer_automations;
CREATE POLICY p_ops_offer_auto_delete ON public.store_offer_automations
    FOR DELETE TO foodwise_ops
    USING (
        app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_edit_prices')
        OR app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_manage_staff')
    );

-- -----------------------------------------------------------------------------
-- 4. Feedback Reply Columns + Scoped Segment Helper + Feature Flag
-- -----------------------------------------------------------------------------
ALTER TABLE public.customer_feedback
    ADD COLUMN IF NOT EXISTS admin_reply text,
    ADD COLUMN IF NOT EXISTS replied_at timestamptz;

CREATE OR REPLACE FUNCTION app_private.fn_update_customer_segment(
    p_store_id uuid,
    p_user_id uuid,
    p_segment text
)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
BEGIN
    IF p_segment NOT IN ('new', 'vip', 'occasional', 'at_risk') THEN
        RAISE EXCEPTION 'invalid customer segment: %', p_segment;
    END IF;
    IF NOT (
        app_private.fn_is_any_active_store_staff(p_store_id)
    ) THEN
        RAISE EXCEPTION 'staff role required to update customer segment';
    END IF;
    UPDATE public.profiles
    SET customer_segment = p_segment,
        updated_at = now()
    WHERE id = p_user_id;
END;
$$;

REVOKE ALL ON FUNCTION app_private.fn_update_customer_segment(uuid, uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app_private.fn_update_customer_segment(uuid, uuid, text) TO foodwise_ops;

UPDATE public.store_settings
SET feature_flags = jsonb_set(
    coalesce(feature_flags, '{}'::jsonb),
    '{enable_automated_offers}',
    'true'::jsonb,
    true
)
WHERE NOT (coalesce(feature_flags, '{}'::jsonb) ? 'enable_automated_offers');

ALTER TABLE public.store_settings
    ALTER COLUMN feature_flags SET DEFAULT jsonb_build_object(
        'enable_fefo_batches', true,
        'require_barcode_scan', true,
        'enable_substitutions', true,
        'require_manual_order_confirm', true,
        'enable_automated_offers', true,
        'enable_cod', true,
        'enable_instapay', true,
        'enable_promo_banners', true,
        'enable_meal_planner', true,
        'enable_ai_copilot', true,
        'enable_customer_feedback', true,
        'enable_client_error_logging', true
    );

-- -----------------------------------------------------------------------------
-- 5. Enable customer cancellation (pending/confirmed -> cancelled) on foodwise_backend
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION app_private.fn_block_backend_checkout_row_update()
RETURNS trigger
LANGUAGE plpgsql
SET search_path TO ''
AS $function$
BEGIN
    IF current_user = 'foodwise_backend' THEN
        IF TG_TABLE_NAME = 'orders' THEN
            IF (
                (OLD.status = 'pending' AND NEW.status = 'confirmed' AND OLD.payment_method = 'cod' AND NEW.payment_method = 'cod')
                OR (OLD.status IN ('pending', 'confirmed') AND NEW.status = 'cancelled')
               )
               AND NEW.customer_id = (SELECT app_private.fn_caller_uid())
               AND NEW.cart_id IS NOT DISTINCT FROM OLD.cart_id
               AND NEW.order_number IS NOT DISTINCT FROM OLD.order_number
               AND NEW.store_id IS NOT DISTINCT FROM OLD.store_id
               AND NEW.household_id IS NOT DISTINCT FROM OLD.household_id
               AND NEW.address_snapshot_json IS NOT DISTINCT FROM OLD.address_snapshot_json
               AND NEW.gross_sales_egp IS NOT DISTINCT FROM OLD.gross_sales_egp
               AND NEW.order_discount_egp IS NOT DISTINCT FROM OLD.order_discount_egp
               AND NEW.customer_delivery_fee_egp IS NOT DISTINCT FROM OLD.customer_delivery_fee_egp
               AND NEW.payable_total_egp IS NOT DISTINCT FROM OLD.payable_total_egp
               AND NEW.created_at IS NOT DISTINCT FROM OLD.created_at THEN
                RETURN NEW;
            END IF;
        END IF;
        RAISE EXCEPTION 'foodwise_backend may lock checkout rows but cannot update them';
    END IF;
    RETURN NEW;
END;
$function$;

GRANT SELECT, UPDATE ON public.inventory_reservations TO foodwise_backend;

DROP POLICY IF EXISTS p_backend_reservations_cancel ON public.inventory_reservations;
CREATE POLICY p_backend_reservations_cancel ON public.inventory_reservations
    FOR UPDATE TO foodwise_backend
    USING (
        EXISTS (
            SELECT 1 FROM public.orders o
            WHERE o.id = order_id AND o.customer_id = (SELECT auth.uid())
        )
    )
    WITH CHECK (status = 'released');

COMMIT;
