-- =============================================================================
-- FoodWise AI — Migration 0003j:
--   1) Fix `app_private.fn_authorized_sku_margin()` to true Gross Margin %
--   2) Extend `public.store_settings` with delivery threshold, min order,
--      open/closed switch & allowlisted `feature_flags` JSONB
--   3) Update `app_private.fn_public_sellable_qty()` for Simple Stock Mode
--      when `enable_fefo_batches = false`
--   4) Expand `public.v_public_stores` (`security_invoker = true`) with safe
--      public storefront settings & feature flags (zero internal margins/costs)
--   5) Scoped `foodwise_ops` write grants/RLS for catalog CRUD
--      (`products`, `product_ingredient_matches`, `product_allergens`, `store_offers`)
--   6) Supabase Storage bucket `product-media` (2 MB, jpeg/png/webp) + RBAC policies
--   7) `public.store_banners` promo banner management (RLS)
--   8) Observability & feedback: `transactions_log` signup trigger + ops policies,
--      `public.app_error_logs`, `public.customer_feedback` (all RLS-enabled)
-- =============================================================================

BEGIN;

-- -----------------------------------------------------------------------------
-- 1. True Gross Margin % = (price - cost) / price * 100
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION app_private.fn_authorized_sku_margin()
RETURNS TABLE(
    store_offer_id uuid,
    store_id uuid,
    product_id uuid,
    price_egp numeric,
    gross_margin_pct numeric,
    margin_status text,
    last_updated timestamp with time zone
)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path TO ''
AS $function$
    SELECT so.id,
           so.store_id,
           so.product_id,
           so.price_egp,
           round(((so.price_egp - so.cost_price_egp) / nullif(so.price_egp, 0)) * 100, 2)::numeric(8,2),
           CASE
               WHEN so.price_egp <= so.cost_price_egp THEN 'loss'
               WHEN ((so.price_egp - so.cost_price_egp) / nullif(so.price_egp, 0)) * 100
                    < coalesce(so.min_margin_pct, ss.min_margin_pct) THEN 'low_margin'
               ELSE 'healthy'
           END,
           so.last_updated
    FROM public.store_offers so
    JOIN public.store_settings ss ON ss.store_id = so.store_id
    WHERE app_private.fn_user_has_store_permission(so.store_id, (SELECT auth.uid()), 'can_view_costs');
$function$;

-- -----------------------------------------------------------------------------
-- 2. Extend store_settings with operational controls & modular feature_flags
-- -----------------------------------------------------------------------------
ALTER TABLE public.store_settings
    ADD COLUMN IF NOT EXISTS free_delivery_threshold_egp numeric(12,2) NULL
        CHECK (free_delivery_threshold_egp IS NULL OR free_delivery_threshold_egp >= 0),
    ADD COLUMN IF NOT EXISTS min_order_egp numeric(12,2) NOT NULL DEFAULT 0.00
        CHECK (min_order_egp >= 0),
    ADD COLUMN IF NOT EXISTS store_is_open boolean NOT NULL DEFAULT true,
    ADD COLUMN IF NOT EXISTS feature_flags jsonb NOT NULL DEFAULT jsonb_build_object(
        'enable_fefo_batches', true,
        'require_barcode_scan', true,
        'enable_substitutions', true,
        'enable_cod', true,
        'enable_instapay', true,
        'enable_promo_banners', true,
        'enable_meal_planner', true,
        'enable_ai_copilot', true,
        'enable_customer_feedback', true,
        'enable_client_error_logging', true
    );

-- -----------------------------------------------------------------------------
-- 3. Sellable qty respects `enable_fefo_batches` (Simple Stock Mode when false)
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION app_private.fn_public_sellable_qty(p_store_offer_id uuid)
RETURNS integer
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path TO ''
AS $function$
    SELECT CASE
        WHEN so.is_active AND st.is_active THEN
            CASE
                WHEN coalesce((ss.feature_flags->>'enable_fefo_batches')::boolean, true) = false THEN
                    greatest(0, so.on_hand_qty - so.reserved_qty)
                ELSE
                    greatest(
                        0,
                        coalesce((
                            SELECT sum(b.on_hand_qty)::integer
                            FROM public.store_inventory_batches b
                            WHERE b.store_offer_id = so.id
                              AND b.store_id = so.store_id
                              AND b.verification_status = 'verified'
                              AND b.expires_at IS NOT NULL
                              AND b.expires_at >= ((statement_timestamp() AT TIME ZONE 'Africa/Cairo')::date)
                        ), 0) - so.reserved_qty
                    )
            END
        ELSE 0
    END
    FROM public.store_offers so
    JOIN public.stores st ON st.id = so.store_id
    LEFT JOIN public.store_settings ss ON ss.store_id = so.store_id
    WHERE so.id = p_store_offer_id;
$function$;

-- -----------------------------------------------------------------------------
-- 4. Public Store Config Helper & Expanded security_invoker v_public_stores
-- -----------------------------------------------------------------------------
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

REVOKE ALL ON FUNCTION app_private.fn_public_store_config(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app_private.fn_public_store_config(uuid) TO anon, authenticated, foodwise_backend, foodwise_ops;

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
    coalesce(cfg.feature_flags, '{}'::jsonb) AS feature_flags
FROM public.stores s
LEFT JOIN LATERAL app_private.fn_public_store_config(s.id) cfg ON true
WHERE s.is_active = true;

REVOKE ALL ON public.v_public_stores FROM PUBLIC;
GRANT SELECT ON public.v_public_stores TO anon, authenticated, foodwise_backend, foodwise_ops;

-- -----------------------------------------------------------------------------
-- 5. Scoped catalog write permissions for `foodwise_ops`
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION app_private.fn_user_has_any_store_permission(
    p_user_id uuid,
    p_permission text
)
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    SELECT EXISTS (
        SELECT 1
        FROM public.staff_memberships sm
        JOIN public.stores s ON s.id = sm.store_id AND s.is_active = true
        WHERE sm.user_id = p_user_id
          AND sm.is_active = true
          AND app_private.fn_user_has_store_permission(sm.store_id, p_user_id, p_permission)
    );
$$;

REVOKE ALL ON FUNCTION app_private.fn_user_has_any_store_permission(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app_private.fn_user_has_any_store_permission(uuid, text) TO authenticated, foodwise_ops;

GRANT INSERT, UPDATE ON public.products TO foodwise_ops;
GRANT INSERT, UPDATE, DELETE ON public.product_ingredient_matches TO foodwise_ops;
GRANT INSERT, UPDATE, DELETE ON public.product_allergens TO foodwise_ops;
GRANT SELECT, INSERT, UPDATE ON public.store_offers TO foodwise_ops;

DROP POLICY IF EXISTS p_ops_products_insert ON public.products;
CREATE POLICY p_ops_products_insert ON public.products
    FOR INSERT TO foodwise_ops
    WITH CHECK (app_private.fn_user_has_any_store_permission((SELECT auth.uid()), 'can_edit_prices'));

DROP POLICY IF EXISTS p_ops_products_update ON public.products;
CREATE POLICY p_ops_products_update ON public.products
    FOR UPDATE TO foodwise_ops
    USING (app_private.fn_user_has_any_store_permission((SELECT auth.uid()), 'can_edit_prices'))
    WITH CHECK (app_private.fn_user_has_any_store_permission((SELECT auth.uid()), 'can_edit_prices'));

DROP POLICY IF EXISTS p_ops_pim_insert ON public.product_ingredient_matches;
CREATE POLICY p_ops_pim_insert ON public.product_ingredient_matches
    FOR INSERT TO foodwise_ops
    WITH CHECK (app_private.fn_user_has_any_store_permission((SELECT auth.uid()), 'can_edit_prices'));

DROP POLICY IF EXISTS p_ops_pim_update ON public.product_ingredient_matches;
CREATE POLICY p_ops_pim_update ON public.product_ingredient_matches
    FOR UPDATE TO foodwise_ops
    USING (app_private.fn_user_has_any_store_permission((SELECT auth.uid()), 'can_edit_prices'))
    WITH CHECK (app_private.fn_user_has_any_store_permission((SELECT auth.uid()), 'can_edit_prices'));

DROP POLICY IF EXISTS p_ops_pim_delete ON public.product_ingredient_matches;
CREATE POLICY p_ops_pim_delete ON public.product_ingredient_matches
    FOR DELETE TO foodwise_ops
    USING (app_private.fn_user_has_any_store_permission((SELECT auth.uid()), 'can_edit_prices'));

DROP POLICY IF EXISTS p_ops_pa_insert ON public.product_allergens;
CREATE POLICY p_ops_pa_insert ON public.product_allergens
    FOR INSERT TO foodwise_ops
    WITH CHECK (app_private.fn_user_has_any_store_permission((SELECT auth.uid()), 'can_edit_prices'));

DROP POLICY IF EXISTS p_ops_pa_update ON public.product_allergens;
CREATE POLICY p_ops_pa_update ON public.product_allergens
    FOR UPDATE TO foodwise_ops
    USING (app_private.fn_user_has_any_store_permission((SELECT auth.uid()), 'can_edit_prices'))
    WITH CHECK (app_private.fn_user_has_any_store_permission((SELECT auth.uid()), 'can_edit_prices'));

DROP POLICY IF EXISTS p_ops_pa_delete ON public.product_allergens;
CREATE POLICY p_ops_pa_delete ON public.product_allergens
    FOR DELETE TO foodwise_ops
    USING (app_private.fn_user_has_any_store_permission((SELECT auth.uid()), 'can_edit_prices'));

-- -----------------------------------------------------------------------------
-- 6. Supabase Storage bucket `product-media` + store-scoped RBAC policies
-- -----------------------------------------------------------------------------
INSERT INTO storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
VALUES ('product-media', 'product-media', true, 2097152, ARRAY['image/jpeg', 'image/png', 'image/webp'])
ON CONFLICT (id) DO NOTHING;

DROP POLICY IF EXISTS p_product_media_public_select ON storage.objects;
CREATE POLICY p_product_media_public_select ON storage.objects
    FOR SELECT TO anon, authenticated
    USING (bucket_id = 'product-media');

DROP POLICY IF EXISTS p_product_media_staff_insert ON storage.objects;
CREATE POLICY p_product_media_staff_insert ON storage.objects
    FOR INSERT TO authenticated
    WITH CHECK (
        bucket_id = 'product-media'
        AND (storage.foldername(name))[1] ~ '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'
        AND app_private.fn_user_has_store_permission(
            ((storage.foldername(name))[1])::uuid,
            (SELECT auth.uid()),
            'can_edit_prices'
        )
    );

DROP POLICY IF EXISTS p_product_media_staff_update ON storage.objects;
CREATE POLICY p_product_media_staff_update ON storage.objects
    FOR UPDATE TO authenticated
    USING (
        bucket_id = 'product-media'
        AND (storage.foldername(name))[1] ~ '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'
        AND app_private.fn_user_has_store_permission(
            ((storage.foldername(name))[1])::uuid,
            (SELECT auth.uid()),
            'can_edit_prices'
        )
    );

DROP POLICY IF EXISTS p_product_media_staff_delete ON storage.objects;
CREATE POLICY p_product_media_staff_delete ON storage.objects
    FOR DELETE TO authenticated
    USING (
        bucket_id = 'product-media'
        AND (storage.foldername(name))[1] ~ '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'
        AND app_private.fn_user_has_store_permission(
            ((storage.foldername(name))[1])::uuid,
            (SELECT auth.uid()),
            'can_edit_prices'
        )
    );

-- -----------------------------------------------------------------------------
-- 7. Promotional Banners table (`public.store_banners`)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.store_banners (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    store_id uuid NOT NULL REFERENCES public.stores(id) ON DELETE CASCADE,
    title_ar text NOT NULL,
    title_en text,
    subtitle_ar text,
    subtitle_en text,
    badge_text_ar text,
    badge_text_en text,
    image_url text,
    gradient_theme text NOT NULL DEFAULT 'brand'
        CHECK (gradient_theme IN ('brand', 'emerald', 'navy', 'sunset')),
    cta_target text NOT NULL DEFAULT 'store'
        CHECK (cta_target IN ('store', 'recipes', 'meal_plan', 'category')),
    cta_value text,
    sort_order integer NOT NULL DEFAULT 0,
    starts_at timestamptz,
    ends_at timestamptz,
    is_active boolean NOT NULL DEFAULT true,
    created_by uuid REFERENCES public.profiles(id) ON DELETE SET NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_store_banners_store_active_order
    ON public.store_banners (store_id, is_active, sort_order);
CREATE INDEX IF NOT EXISTS idx_store_banners_created_by
    ON public.store_banners (created_by);

ALTER TABLE public.store_banners ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.store_banners FROM PUBLIC;
GRANT SELECT ON public.store_banners TO anon, authenticated, foodwise_backend, foodwise_ops;
GRANT INSERT, UPDATE, DELETE ON public.store_banners TO foodwise_ops;

DROP POLICY IF EXISTS p_store_banners_public_select ON public.store_banners;
CREATE POLICY p_store_banners_public_select ON public.store_banners
    FOR SELECT TO anon, authenticated, foodwise_backend
    USING (
        is_active = true
        AND (starts_at IS NULL OR starts_at <= now())
        AND (ends_at IS NULL OR ends_at >= now())
        AND EXISTS (
            SELECT 1 FROM public.stores s WHERE s.id = store_id AND s.is_active = true
        )
    );

DROP POLICY IF EXISTS p_ops_store_banners_select ON public.store_banners;
CREATE POLICY p_ops_store_banners_select ON public.store_banners
    FOR SELECT TO foodwise_ops
    USING (app_private.fn_is_any_active_store_staff(store_id));

DROP POLICY IF EXISTS p_ops_store_banners_insert ON public.store_banners;
CREATE POLICY p_ops_store_banners_insert ON public.store_banners
    FOR INSERT TO foodwise_ops
    WITH CHECK (app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_edit_prices'));

DROP POLICY IF EXISTS p_ops_store_banners_update ON public.store_banners;
CREATE POLICY p_ops_store_banners_update ON public.store_banners
    FOR UPDATE TO foodwise_ops
    USING (app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_edit_prices'))
    WITH CHECK (app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_edit_prices'));

DROP POLICY IF EXISTS p_ops_store_banners_delete ON public.store_banners;
CREATE POLICY p_ops_store_banners_delete ON public.store_banners
    FOR DELETE TO foodwise_ops
    USING (app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_edit_prices'));

-- -----------------------------------------------------------------------------
-- 8. Observability: Signup Trigger + `transactions_log`, `app_error_logs`, `customer_feedback`
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION app_private.fn_log_new_profile_signup()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
BEGIN
    INSERT INTO public.transactions_log (user_id, event_type, details_json)
    VALUES (
        NEW.id,
        'customer.signup',
        jsonb_build_object(
            'full_name', coalesce(NEW.full_name, ''),
            'preferred_lang', coalesce(NEW.preferred_lang, 'ar')
        )
    );
    RETURN NEW;
EXCEPTION WHEN OTHERS THEN
    -- Never block user registration on telemetry failure
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_profiles_log_signup ON public.profiles;
CREATE TRIGGER trg_profiles_log_signup
    AFTER INSERT ON public.profiles
    FOR EACH ROW
    EXECUTE FUNCTION app_private.fn_log_new_profile_signup();

GRANT SELECT, INSERT ON public.transactions_log TO foodwise_ops;
GRANT INSERT ON public.transactions_log TO foodwise_backend;

DROP POLICY IF EXISTS p_ops_transactions_log_select ON public.transactions_log;
CREATE POLICY p_ops_transactions_log_select ON public.transactions_log
    FOR SELECT TO foodwise_ops
    USING (
        (store_id IS NULL AND app_private.fn_user_has_any_store_permission((SELECT auth.uid()), 'can_manage_staff'))
        OR (store_id IS NOT NULL AND app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_manage_staff'))
    );

DROP POLICY IF EXISTS p_ops_transactions_log_insert ON public.transactions_log;
CREATE POLICY p_ops_transactions_log_insert ON public.transactions_log
    FOR INSERT TO foodwise_ops
    WITH CHECK (true);

DROP POLICY IF EXISTS p_backend_transactions_log_insert ON public.transactions_log;
CREATE POLICY p_backend_transactions_log_insert ON public.transactions_log
    FOR INSERT TO foodwise_backend
    WITH CHECK (true);

-- App error logs (backend + frontend crashes/API errors, 30d purge)
CREATE TABLE IF NOT EXISTS public.app_error_logs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    source text NOT NULL CHECK (source IN ('backend', 'frontend')),
    severity text NOT NULL DEFAULT 'error' CHECK (severity IN ('warning', 'error', 'critical')),
    store_id uuid REFERENCES public.stores(id) ON DELETE SET NULL,
    user_id uuid REFERENCES public.profiles(id) ON DELETE SET NULL,
    endpoint_or_path text NOT NULL,
    http_status integer,
    error_code text,
    message text NOT NULL,
    stack_excerpt text,
    user_agent text,
    request_id text,
    is_resolved boolean NOT NULL DEFAULT false,
    resolved_by uuid REFERENCES public.profiles(id) ON DELETE SET NULL,
    resolved_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_app_error_logs_created_at ON public.app_error_logs (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_app_error_logs_resolved_created ON public.app_error_logs (is_resolved, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_app_error_logs_store_id ON public.app_error_logs (store_id);
CREATE INDEX IF NOT EXISTS idx_app_error_logs_user_id ON public.app_error_logs (user_id);
CREATE INDEX IF NOT EXISTS idx_app_error_logs_resolved_by ON public.app_error_logs (resolved_by);

ALTER TABLE public.app_error_logs ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.app_error_logs FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.app_error_logs TO foodwise_ops;
GRANT INSERT ON public.app_error_logs TO foodwise_backend;

DROP POLICY IF EXISTS p_ops_error_logs_select ON public.app_error_logs;
CREATE POLICY p_ops_error_logs_select ON public.app_error_logs
    FOR SELECT TO foodwise_ops
    USING (
        (store_id IS NULL AND app_private.fn_user_has_any_store_permission((SELECT auth.uid()), 'can_manage_staff'))
        OR (store_id IS NOT NULL AND app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_manage_staff'))
    );

DROP POLICY IF EXISTS p_ops_error_logs_insert ON public.app_error_logs;
CREATE POLICY p_ops_error_logs_insert ON public.app_error_logs
    FOR INSERT TO foodwise_ops
    WITH CHECK (true);

DROP POLICY IF EXISTS p_backend_error_logs_insert ON public.app_error_logs;
CREATE POLICY p_backend_error_logs_insert ON public.app_error_logs
    FOR INSERT TO foodwise_backend
    WITH CHECK (true);

DROP POLICY IF EXISTS p_ops_error_logs_update ON public.app_error_logs;
CREATE POLICY p_ops_error_logs_update ON public.app_error_logs
    FOR UPDATE TO foodwise_ops
    USING (
        (store_id IS NULL AND app_private.fn_user_has_any_store_permission((SELECT auth.uid()), 'can_manage_staff'))
        OR (store_id IS NOT NULL AND app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_manage_staff'))
    );

DROP POLICY IF EXISTS p_ops_error_logs_delete ON public.app_error_logs;
CREATE POLICY p_ops_error_logs_delete ON public.app_error_logs
    FOR DELETE TO foodwise_ops
    USING (
        (store_id IS NULL AND app_private.fn_user_has_any_store_permission((SELECT auth.uid()), 'can_manage_staff'))
        OR (store_id IS NOT NULL AND app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_manage_staff'))
    );

-- Customer feedback inbox
CREATE TABLE IF NOT EXISTS public.customer_feedback (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    store_id uuid REFERENCES public.stores(id) ON DELETE SET NULL,
    user_id uuid REFERENCES public.profiles(id) ON DELETE SET NULL,
    household_id uuid REFERENCES public.households(id) ON DELETE SET NULL,
    category text NOT NULL CHECK (category IN ('bug', 'feature_request', 'missing_product', 'order_issue', 'general')),
    rating smallint CHECK (rating IS NULL OR rating BETWEEN 1 AND 5),
    message text NOT NULL,
    page_path text,
    contact_info text,
    status text NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'in_review', 'resolved', 'dismissed')),
    admin_note text,
    handled_by uuid REFERENCES public.profiles(id) ON DELETE SET NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_customer_feedback_status_created ON public.customer_feedback (status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_customer_feedback_store_id ON public.customer_feedback (store_id);
CREATE INDEX IF NOT EXISTS idx_customer_feedback_user_id ON public.customer_feedback (user_id);
CREATE INDEX IF NOT EXISTS idx_customer_feedback_household_id ON public.customer_feedback (household_id);
CREATE INDEX IF NOT EXISTS idx_customer_feedback_handled_by ON public.customer_feedback (handled_by);

ALTER TABLE public.customer_feedback ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.customer_feedback FROM PUBLIC;
GRANT SELECT, INSERT ON public.customer_feedback TO authenticated;
GRANT SELECT, UPDATE ON public.customer_feedback TO foodwise_ops;
GRANT INSERT ON public.customer_feedback TO foodwise_backend;

DROP POLICY IF EXISTS p_feedback_owner_select ON public.customer_feedback;
CREATE POLICY p_feedback_owner_select ON public.customer_feedback
    FOR SELECT TO authenticated
    USING (user_id = (SELECT auth.uid()));

DROP POLICY IF EXISTS p_feedback_owner_insert ON public.customer_feedback;
CREATE POLICY p_feedback_owner_insert ON public.customer_feedback
    FOR INSERT TO authenticated
    WITH CHECK (user_id = (SELECT auth.uid()));

DROP POLICY IF EXISTS p_backend_feedback_insert ON public.customer_feedback;
CREATE POLICY p_backend_feedback_insert ON public.customer_feedback
    FOR INSERT TO foodwise_backend
    WITH CHECK (true);

DROP POLICY IF EXISTS p_ops_feedback_select ON public.customer_feedback;
CREATE POLICY p_ops_feedback_select ON public.customer_feedback
    FOR SELECT TO foodwise_ops
    USING (
        (store_id IS NULL AND app_private.fn_user_has_any_store_permission((SELECT auth.uid()), 'can_manage_staff'))
        OR (store_id IS NOT NULL AND app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_manage_staff'))
    );

DROP POLICY IF EXISTS p_ops_feedback_update ON public.customer_feedback;
CREATE POLICY p_ops_feedback_update ON public.customer_feedback
    FOR UPDATE TO foodwise_ops
    USING (
        (store_id IS NULL AND app_private.fn_user_has_any_store_permission((SELECT auth.uid()), 'can_manage_staff'))
        OR (store_id IS NOT NULL AND app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_manage_staff'))
    );

COMMIT;
