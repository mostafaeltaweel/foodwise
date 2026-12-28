-- =============================================================================
-- FoodWise AI — Migration 0003c: Public Storefront View (Zero Internal Columns)
-- =============================================================================
-- Exposes active stores and their customer delivery fee ONLY, without granting
-- `anon` or customers SELECT access to `public.store_settings` (which holds
-- internal margins and monthly overhead).
-- =============================================================================

BEGIN;

CREATE OR REPLACE FUNCTION app_private.fn_public_delivery_fee(p_store_id uuid)
RETURNS numeric(12,2)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    SELECT COALESCE(ss.customer_delivery_fee_egp, 0.00)::numeric(12,2)
    FROM public.stores s
    LEFT JOIN public.store_settings ss ON ss.store_id = s.id
    WHERE s.id = p_store_id
      AND s.is_active = true
    LIMIT 1;
$$;

REVOKE ALL ON FUNCTION app_private.fn_public_delivery_fee(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app_private.fn_public_delivery_fee(uuid) TO anon, authenticated, foodwise_backend;

CREATE OR REPLACE VIEW public.v_public_stores
WITH (security_invoker = true) AS
SELECT
    s.id,
    s.name_ar,
    s.name_en,
    COALESCE(app_private.fn_public_delivery_fee(s.id), 0.00)::numeric(12,2) AS delivery_fee_egp
FROM public.stores s
WHERE s.is_active = true;

REVOKE ALL ON public.v_public_stores FROM PUBLIC;
GRANT SELECT ON public.v_public_stores TO anon, authenticated, foodwise_backend;

COMMIT;
