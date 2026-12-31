-- =============================================================================
-- FoodWise AI — Migration 0003o:
--   Hotfix for 2 live E2E bugs found in 0003n:
--   1) Customer order cancellation (`foodwise_backend`) failed because
--      `fn_block_backend_checkout_row_update()` blocked releasing rows in
--      `public.inventory_reservations`, and RLS policies on `orders`,
--      `inventory_reservations`, and `store_offers` only allowed `pending`
--      (and lacked WITH CHECK for `cancelled` / `released`).
--   2) `list_eligible_offers_for_customer()` failed under `foodwise_backend`
--      because it lacked minimal column-level SELECT on `products` and
--      `profiles` (causing `my-offers` strip to stay empty and checkout offer
--      lookup to silently roll back to its SAVEPOINT).
-- =============================================================================

BEGIN;

-- -----------------------------------------------------------------------------
-- 1. Allow foodwise_backend to release reservations during owner pre-pick cancel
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
        ELSIF TG_TABLE_NAME = 'inventory_reservations' THEN
            IF OLD.status = 'reserved'
               AND NEW.status = 'released'
               AND NEW.id IS NOT DISTINCT FROM OLD.id
               AND NEW.store_id IS NOT DISTINCT FROM OLD.store_id
               AND NEW.store_offer_id IS NOT DISTINCT FROM OLD.store_offer_id
               AND NEW.order_id IS NOT DISTINCT FROM OLD.order_id
               AND NEW.order_item_id IS NOT DISTINCT FROM OLD.order_item_id
               AND NEW.qty IS NOT DISTINCT FROM OLD.qty
               AND NEW.expires_at IS NOT DISTINCT FROM OLD.expires_at
               AND NEW.created_at IS NOT DISTINCT FROM OLD.created_at
               AND EXISTS (
                   SELECT 1 FROM public.orders o
                   WHERE o.id = OLD.order_id
                     AND o.store_id = OLD.store_id
                     AND o.customer_id = (SELECT app_private.fn_caller_uid())
                     AND o.status IN ('pending', 'confirmed')
               ) THEN
                RETURN NEW;
            END IF;
        END IF;
        RAISE EXCEPTION 'foodwise_backend may lock checkout rows but cannot update them';
    END IF;
    RETURN NEW;
END;
$function$;

-- -----------------------------------------------------------------------------
-- 2. Widen foodwise_backend RLS policies for pending/confirmed -> cancelled
-- -----------------------------------------------------------------------------
DROP POLICY IF EXISTS p_backend_orders_lock ON public.orders;
CREATE POLICY p_backend_orders_lock ON public.orders
    FOR UPDATE TO foodwise_backend
    USING (
        customer_id = (SELECT app_private.fn_caller_uid())
        AND status IN ('pending', 'confirmed')
    )
    WITH CHECK (
        customer_id = (SELECT app_private.fn_caller_uid())
        AND status IN ('pending', 'confirmed', 'cancelled')
    );

DROP POLICY IF EXISTS p_backend_reservations_cancel ON public.inventory_reservations;
DROP POLICY IF EXISTS p_backend_reservations_lock ON public.inventory_reservations;
CREATE POLICY p_backend_reservations_lock ON public.inventory_reservations
    FOR UPDATE TO foodwise_backend
    USING (
        EXISTS (
            SELECT 1 FROM public.orders o
            WHERE o.id = order_id
              AND o.store_id = inventory_reservations.store_id
              AND o.customer_id = (SELECT app_private.fn_caller_uid())
              AND o.status IN ('pending', 'confirmed')
        )
    )
    WITH CHECK (status IN ('reserved', 'released'));

DROP POLICY IF EXISTS p_backend_store_offers_reserve_update ON public.store_offers;
CREATE POLICY p_backend_store_offers_reserve_update ON public.store_offers
    FOR UPDATE TO foodwise_backend
    USING (
        is_active AND EXISTS (
            SELECT 1
            FROM public.order_items oi
            JOIN public.orders o ON o.id = oi.order_id
            WHERE oi.store_offer_id = store_offers.id
              AND o.store_id = store_offers.store_id
              AND o.customer_id = (SELECT app_private.fn_caller_uid())
              AND o.status IN ('pending', 'confirmed')
        )
    );

DROP POLICY IF EXISTS p_backend_store_offers_select ON public.store_offers;
CREATE POLICY p_backend_store_offers_select ON public.store_offers
    FOR SELECT TO foodwise_backend
    USING (
        is_active AND (
            EXISTS (
                SELECT 1
                FROM public.carts c
                JOIN public.cart_items ci ON ci.cart_id = c.id
                WHERE ci.store_offer_id = store_offers.id
                  AND c.store_id = store_offers.store_id
                  AND c.user_id = (SELECT app_private.fn_caller_uid())
                  AND c.status = 'open'
            )
            OR EXISTS (
                SELECT 1
                FROM public.order_items oi
                JOIN public.orders o ON o.id = oi.order_id
                WHERE oi.store_offer_id = store_offers.id
                  AND o.store_id = store_offers.store_id
                  AND o.customer_id = (SELECT app_private.fn_caller_uid())
                  AND o.status IN ('pending', 'confirmed')
            )
        )
    );

-- -----------------------------------------------------------------------------
-- 3. Minimal column-level SELECT grants on products & profiles for checkout offers
-- -----------------------------------------------------------------------------
GRANT SELECT (id, name_ar, name_en) ON public.products TO foodwise_backend;
DROP POLICY IF EXISTS p_backend_products_select ON public.products;
CREATE POLICY p_backend_products_select ON public.products
    FOR SELECT TO foodwise_backend
    USING (true);

GRANT SELECT (id, customer_segment) ON public.profiles TO foodwise_backend;
DROP POLICY IF EXISTS p_backend_profiles_select ON public.profiles;
CREATE POLICY p_backend_profiles_select ON public.profiles
    FOR SELECT TO foodwise_backend
    USING (id = (SELECT app_private.fn_caller_uid()));

COMMIT;
