-- =============================================================================
-- FoodWise AI — Migration 0003h: Fix foodwise_backend Checkout Grants & Views
-- =============================================================================
-- Target: PostgreSQL 17 (Supabase) | Depends on 0001..0003g
-- Fixes:
--   1. `checkout_open_cart()` queries `public.v_public_stores` (`security_invoker`),
--      which selects `name_ar, name_en` from `public.stores`. `foodwise_backend`
--      previously only had `SELECT (id, is_active)`, causing 42501 during checkout.
--   2. Remove unintended write grants on read-only views
--      (`v_customer_order_items`, `v_public_store_offers`) for `authenticated`.
-- =============================================================================

BEGIN;

GRANT SELECT (name_ar, name_en) ON public.stores TO foodwise_backend;

REVOKE INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER
    ON public.v_customer_order_items FROM authenticated;
REVOKE INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER
    ON public.v_public_store_offers FROM authenticated;

COMMIT;
