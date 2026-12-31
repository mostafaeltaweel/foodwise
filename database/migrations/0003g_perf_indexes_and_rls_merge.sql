-- =============================================================================
-- FoodWise AI — Migration 0003g: RLS Policy Merge & Covering FK Indexes
-- =============================================================================
-- Target: PostgreSQL 17 (Supabase) | Depends on 0001..0003f
-- Scope:
--   1. Merge duplicate permissive `SELECT` RLS policies for `foodwise_backend`
--      on `public.stores` and `public.store_offers` (preserves exact OR union).
--   2. Add covering indexes for hot unindexed foreign keys reported by
--      Supabase Performance Advisor.
-- =============================================================================

BEGIN;

-- 1. Merge duplicate permissive SELECT policies for foodwise_backend
DROP POLICY IF EXISTS p_backend_store_cart_select ON public.stores;
DROP POLICY IF EXISTS p_backend_store_select ON public.stores;
CREATE POLICY p_backend_store_select ON public.stores
    FOR SELECT TO foodwise_backend
    USING (
        is_active
        AND (
            EXISTS (
                SELECT 1
                FROM public.carts c
                WHERE c.store_id = stores.id
                  AND c.user_id = (SELECT app_private.fn_caller_uid())
                  AND c.status = 'open'::text
            )
            OR EXISTS (
                SELECT 1
                FROM public.orders o
                WHERE o.store_id = stores.id
                  AND o.customer_id = (SELECT app_private.fn_caller_uid())
                  AND o.status = 'pending'::text
            )
        )
    );

DROP POLICY IF EXISTS p_backend_store_offers_cart_select ON public.store_offers;
DROP POLICY IF EXISTS p_backend_store_offers_select ON public.store_offers;
CREATE POLICY p_backend_store_offers_select ON public.store_offers
    FOR SELECT TO foodwise_backend
    USING (
        is_active
        AND (
            EXISTS (
                SELECT 1
                FROM public.carts c
                JOIN public.cart_items ci ON ci.cart_id = c.id
                WHERE ci.store_offer_id = store_offers.id
                  AND c.store_id = store_offers.store_id
                  AND c.user_id = (SELECT app_private.fn_caller_uid())
                  AND c.status = 'open'::text
            )
            OR EXISTS (
                SELECT 1
                FROM public.order_items oi
                JOIN public.orders o ON o.id = oi.order_id
                WHERE oi.store_offer_id = store_offers.id
                  AND o.store_id = store_offers.store_id
                  AND o.customer_id = (SELECT app_private.fn_caller_uid())
                  AND o.status = 'pending'::text
            )
        )
    );

-- 2. Covering indexes for hot unindexed foreign keys
CREATE INDEX IF NOT EXISTS idx_carts_store_id
    ON public.carts (store_id);
CREATE INDEX IF NOT EXISTS idx_carts_user_id
    ON public.carts (user_id);
CREATE INDEX IF NOT EXISTS idx_customer_addresses_user_id
    ON public.customer_addresses (user_id);
CREATE INDEX IF NOT EXISTS idx_hip_ingredient_id
    ON public.household_ingredient_prices (ingredient_id);
CREATE INDEX IF NOT EXISTS idx_hmp_linked_user_id
    ON public.household_member_profiles (linked_user_id);
CREATE INDEX IF NOT EXISTS idx_inv_resv_order_store
    ON public.inventory_reservations (order_id, store_id);
CREATE INDEX IF NOT EXISTS idx_inv_resv_offer_store
    ON public.inventory_reservations (store_offer_id, store_id);
CREATE INDEX IF NOT EXISTS idx_inv_resv_item_order_offer
    ON public.inventory_reservations (order_item_id, order_id, store_offer_id);
CREATE INDEX IF NOT EXISTS idx_oiba_batch_store_offer
    ON public.order_item_batch_allocations (store_inventory_batch_id, store_id, store_offer_id);
CREATE INDEX IF NOT EXISTS idx_oiba_resv_composite
    ON public.order_item_batch_allocations (reservation_id, order_item_id, order_id, store_id, store_offer_id);
CREATE INDEX IF NOT EXISTS idx_order_items_proposed_sub_offer
    ON public.order_items (proposed_substitute_offer_id);
CREATE INDEX IF NOT EXISTS idx_pre_order_store
    ON public.payment_reconciliation_events (order_id, store_id);
CREATE INDEX IF NOT EXISTS idx_ral_order_store
    ON public.refund_adjustment_ledger (order_id, store_id);
CREATE INDEX IF NOT EXISTS idx_ral_item_order
    ON public.refund_adjustment_ledger (order_item_id, order_id);
CREATE INDEX IF NOT EXISTS idx_sib_offer_store
    ON public.store_inventory_batches (store_offer_id, store_id);
CREATE INDEX IF NOT EXISTS idx_udc_member_profile_hh
    ON public.user_dietary_constraints (member_profile_id, household_id);
CREATE INDEX IF NOT EXISTS idx_waste_offer_store
    ON public.waste_logs (store_offer_id, store_id);
CREATE INDEX IF NOT EXISTS idx_waste_order_store
    ON public.waste_logs (order_id, store_id);
CREATE INDEX IF NOT EXISTS idx_waste_batch_store_offer
    ON public.waste_logs (batch_id, store_id, store_offer_id);

COMMIT;
