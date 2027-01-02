-- =============================================================================
-- FoodWise AI — Migration 0004: MVP 1D
--   Dispatch Tower (/dispatch), Driver Mobile PWA (/driver),
--   4-Layer Private GPS Tracking, Hardened On-Arrival PoD OTP,
--   Photo PoD Bucket (`pod-evidence`), & Driver COD Cash Custody
--
--   Security & Architectural Invariants:
--   1) 4-layer GPS privacy: `driver_location_pings` + `realtime.messages`
--      allow access ONLY while orders.status = 'out_for_delivery' AND
--      delivery_assignments.status = 'en_route'. Stops at `arrived_at_door`
--      and revoked immediately on `delivered`/`delivery_failed`/`cancelled`.
--   2) Hardened OTP: stored as salted hash ONLY (`delivery_otp_hash`), NEVER
--      returned to `authenticated` via direct table SELECT.
--   3) Column protection: `actual_delivery_cost_egp` is NEVER granted to
--      `authenticated` or `foodwise_backend`.
--   4) 100% RLS coverage across all 60 public tables + covering FK indexes.
-- =============================================================================

BEGIN;

-- -----------------------------------------------------------------------------
-- 1. Extend `public.orders` (delivery_failed + PoD/failure/cost columns)
-- -----------------------------------------------------------------------------
ALTER TABLE public.orders DROP CONSTRAINT IF EXISTS orders_status_check;
ALTER TABLE public.orders ADD CONSTRAINT orders_status_check CHECK (
    status IN (
        'pending', 'confirmed', 'picking', 'packed',
        'out_for_delivery', 'delivered', 'delivery_failed', 'cancelled'
    )
);

ALTER TABLE public.orders
    ADD COLUMN IF NOT EXISTS arrived_at_door_at timestamptz,
    ADD COLUMN IF NOT EXISTS delivery_failed_at timestamptz,
    ADD COLUMN IF NOT EXISTS delivery_failure_reason text,
    ADD COLUMN IF NOT EXISTS actual_delivery_cost_egp numeric(12,2) NOT NULL DEFAULT 0.00
        CHECK (actual_delivery_cost_egp >= 0);

-- Column-level SELECT only for safe customer-facing tracking columns (NOT actual_delivery_cost_egp!)
GRANT SELECT (arrived_at_door_at, delivery_failed_at, delivery_failure_reason)
    ON public.orders TO authenticated, foodwise_backend;

-- Update order mutation guard trigger for MVP 1D transitions + arrived_at_door stamp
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

    -- Allow ONLY stamping arrived_at_door_at while order remains out_for_delivery
    IF NEW.status = OLD.status AND NEW IS DISTINCT FROM OLD THEN
        IF OLD.status = 'out_for_delivery'
           AND NEW.arrived_at_door_at IS NOT NULL
           AND OLD.arrived_at_door_at IS NULL
           AND NEW.delivery_failed_at IS NOT DISTINCT FROM OLD.delivery_failed_at
           AND NEW.delivered_at IS NOT DISTINCT FROM OLD.delivered_at
           AND NEW.packed_at IS NOT DISTINCT FROM OLD.packed_at
           AND NEW.dispatched_at IS NOT DISTINCT FROM OLD.dispatched_at
           AND NEW.driver_name IS NOT DISTINCT FROM OLD.driver_name
           AND NEW.driver_phone IS NOT DISTINCT FROM OLD.driver_phone
           AND (
               app_private.fn_user_has_store_role(OLD.store_id, v_actor, 'delivery_driver')
               OR app_private.fn_user_has_store_role(OLD.store_id, v_actor, 'dispatch_manager')
               OR app_private.fn_user_has_store_role(OLD.store_id, v_actor, 'store_admin')
           ) THEN
            RETURN NEW;
        END IF;
        -- Allow dispatch re-assigning driver name/phone while packed or out_for_delivery
        IF OLD.status IN ('packed', 'out_for_delivery')
           AND (NEW.driver_name IS DISTINCT FROM OLD.driver_name OR NEW.driver_phone IS DISTINCT FROM OLD.driver_phone)
           AND NEW.arrived_at_door_at IS NOT DISTINCT FROM OLD.arrived_at_door_at
           AND NEW.delivery_failed_at IS NOT DISTINCT FROM OLD.delivery_failed_at
           AND NEW.delivered_at IS NOT DISTINCT FROM OLD.delivered_at
           AND (
               app_private.fn_user_has_store_role(OLD.store_id, v_actor, 'dispatch_manager')
               OR app_private.fn_user_has_store_role(OLD.store_id, v_actor, 'store_admin')
           ) THEN
            RETURN NEW;
        END IF;
        RAISE EXCEPTION 'order fields may only change during a valid state transition';
    END IF;

    IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
        (OLD.status = 'pending' AND NEW.status IN ('confirmed', 'cancelled'))
        OR (OLD.status = 'confirmed' AND NEW.status IN ('picking', 'cancelled'))
        OR (OLD.status = 'picking' AND NEW.status IN ('packed', 'cancelled'))
        OR (OLD.status = 'packed' AND NEW.status IN ('out_for_delivery', 'cancelled'))
        OR (OLD.status = 'out_for_delivery' AND NEW.status IN ('delivered', 'delivery_failed', 'cancelled'))
        OR (OLD.status = 'delivery_failed' AND NEW.status IN ('out_for_delivery', 'cancelled'))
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
        ELSIF NEW.status IN ('out_for_delivery', 'delivered', 'delivery_failed') AND NOT (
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
        IF NEW.payment_method <> 'cod' THEN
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
        IF OLD.status = 'delivery_failed' THEN
            NEW.arrived_at_door_at := NULL;
            NEW.delivery_failed_at := NULL;
            NEW.delivery_failure_reason := NULL;
        END IF;
    END IF;
    IF NEW.status = 'delivered' AND OLD.status <> 'delivered' THEN
        NEW.delivered_at := coalesce(NEW.delivered_at, now());
    END IF;
    IF NEW.status = 'delivery_failed' AND OLD.status <> 'delivery_failed' THEN
        NEW.delivery_failed_at := coalesce(NEW.delivery_failed_at, now());
    END IF;
    RETURN NEW;
END;
$function$;

DROP POLICY IF EXISTS p_ops_orders_update ON public.orders;
CREATE POLICY p_ops_orders_update ON public.orders
    FOR UPDATE TO foodwise_ops
    USING (
        app_private.fn_has_store_role(store_id, 'picker_packer')
        OR app_private.fn_has_store_role(store_id, 'dispatch_manager')
        OR app_private.fn_has_store_role(store_id, 'delivery_driver')
        OR app_private.fn_has_store_role(store_id, 'store_admin')
        OR app_private.fn_has_store_permission(store_id, 'can_cancel_orders')
    );

-- -----------------------------------------------------------------------------
-- 2. Extend `public.store_settings` with Delivery SLA & Trip Cost
-- -----------------------------------------------------------------------------
ALTER TABLE public.store_settings
    ADD COLUMN IF NOT EXISTS sla_delivery_minutes integer NOT NULL DEFAULT 30
        CHECK (sla_delivery_minutes BETWEEN 5 AND 240),
    ADD COLUMN IF NOT EXISTS default_driver_trip_cost_egp numeric(12,2) NOT NULL DEFAULT 15.00
        CHECK (default_driver_trip_cost_egp >= 0);

-- -----------------------------------------------------------------------------
-- 3. `public.delivery_assignments` (Active driver dispatch + Hardened OTP hash)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.delivery_assignments (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    store_id uuid NOT NULL REFERENCES public.stores(id) ON DELETE RESTRICT,
    order_id uuid NOT NULL REFERENCES public.orders(id) ON DELETE RESTRICT,
    driver_id uuid NOT NULL REFERENCES public.profiles(id) ON DELETE RESTRICT,
    assigned_by uuid NOT NULL REFERENCES public.profiles(id) ON DELETE RESTRICT,
    status text NOT NULL DEFAULT 'assigned' CHECK (status IN (
        'assigned', 'en_route', 'arrived_at_door', 'delivered', 'delivery_failed', 'reassigned'
    )),
    assigned_at timestamptz NOT NULL DEFAULT now(),
    en_route_at timestamptz,
    arrived_at_door_at timestamptz,
    completed_at timestamptz,
    delivery_otp_hash text,
    otp_expires_at timestamptz,
    otp_attempts integer NOT NULL DEFAULT 0 CHECK (otp_attempts >= 0 AND otp_attempts <= 10),
    otp_last_issued_at timestamptz,
    pod_method text CHECK (pod_method IS NULL OR pod_method IN ('otp', 'photo_doorstep', 'photo_doorman')),
    pod_photo_url text,
    failure_reason text,
    notes text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_delivery_assignments_active_order
    ON public.delivery_assignments (order_id)
    WHERE status IN ('assigned', 'en_route', 'arrived_at_door');

CREATE INDEX IF NOT EXISTS idx_delivery_assignments_store_id ON public.delivery_assignments (store_id);
CREATE INDEX IF NOT EXISTS idx_delivery_assignments_order_id ON public.delivery_assignments (order_id);
CREATE INDEX IF NOT EXISTS idx_delivery_assignments_driver_status ON public.delivery_assignments (driver_id, status);
CREATE INDEX IF NOT EXISTS idx_delivery_assignments_assigned_by ON public.delivery_assignments (assigned_by);

ALTER TABLE public.delivery_assignments ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.delivery_assignments FROM PUBLIC;

-- Staff (`foodwise_ops`) manage assignments inside their store
GRANT SELECT, INSERT, UPDATE ON public.delivery_assignments TO foodwise_ops;

-- Customers NEVER read `delivery_otp_hash` directly via `authenticated`
GRANT SELECT (id, store_id, order_id, driver_id, status, assigned_at, en_route_at, arrived_at_door_at, completed_at, otp_expires_at, otp_attempts, pod_method, failure_reason)
    ON public.delivery_assignments TO authenticated;

-- Customer OTP refresh runs strictly via `foodwise_backend` role
GRANT SELECT (id, store_id, order_id, driver_id, status, assigned_at, en_route_at, arrived_at_door_at, completed_at, delivery_otp_hash, otp_expires_at, otp_attempts, otp_last_issued_at, pod_method, failure_reason)
    ON public.delivery_assignments TO foodwise_backend;
GRANT UPDATE (delivery_otp_hash, otp_expires_at, otp_attempts, otp_last_issued_at, updated_at)
    ON public.delivery_assignments TO foodwise_backend;

DROP POLICY IF EXISTS p_ops_delivery_assignments_select ON public.delivery_assignments;
CREATE POLICY p_ops_delivery_assignments_select ON public.delivery_assignments
    FOR SELECT TO foodwise_ops
    USING (
        driver_id = (SELECT auth.uid())
        OR app_private.fn_is_any_active_store_staff(store_id)
    );

DROP POLICY IF EXISTS p_ops_delivery_assignments_insert ON public.delivery_assignments;
CREATE POLICY p_ops_delivery_assignments_insert ON public.delivery_assignments
    FOR INSERT TO foodwise_ops
    WITH CHECK (
        app_private.fn_user_has_store_role(store_id, (SELECT auth.uid()), 'dispatch_manager')
        OR app_private.fn_user_has_store_role(store_id, (SELECT auth.uid()), 'store_admin')
        OR app_private.fn_user_has_store_role(store_id, (SELECT auth.uid()), 'picker_packer')
    );

DROP POLICY IF EXISTS p_ops_delivery_assignments_update ON public.delivery_assignments;
CREATE POLICY p_ops_delivery_assignments_update ON public.delivery_assignments
    FOR UPDATE TO foodwise_ops
    USING (
        driver_id = (SELECT auth.uid())
        OR app_private.fn_user_has_store_role(store_id, (SELECT auth.uid()), 'dispatch_manager')
        OR app_private.fn_user_has_store_role(store_id, (SELECT auth.uid()), 'store_admin')
    );

DROP POLICY IF EXISTS p_auth_delivery_assignments_select ON public.delivery_assignments;
CREATE POLICY p_auth_delivery_assignments_select ON public.delivery_assignments
    FOR SELECT TO authenticated
    USING (
        EXISTS (
            SELECT 1 FROM public.orders o
            WHERE o.id = delivery_assignments.order_id
              AND app_private.fn_is_household_member(o.household_id)
        )
    );

DROP POLICY IF EXISTS p_backend_delivery_assignments_select ON public.delivery_assignments;
CREATE POLICY p_backend_delivery_assignments_select ON public.delivery_assignments
    FOR SELECT TO foodwise_backend
    USING (
        EXISTS (
            SELECT 1 FROM public.orders o
            WHERE o.id = delivery_assignments.order_id
              AND o.customer_id = (SELECT app_private.fn_caller_uid())
        )
    );

DROP POLICY IF EXISTS p_backend_delivery_assignments_otp_refresh ON public.delivery_assignments;
CREATE POLICY p_backend_delivery_assignments_otp_refresh ON public.delivery_assignments
    FOR UPDATE TO foodwise_backend
    USING (
        status = 'arrived_at_door'
        AND EXISTS (
            SELECT 1 FROM public.orders o
            WHERE o.id = delivery_assignments.order_id
              AND o.customer_id = (SELECT app_private.fn_caller_uid())
              AND o.status = 'out_for_delivery'
        )
    )
    WITH CHECK (status = 'arrived_at_door');

-- -----------------------------------------------------------------------------
-- 4. `public.driver_location_pings` (Throttled checkpoints, 24h TTL, revoked after en_route)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.driver_location_pings (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    store_id uuid NOT NULL REFERENCES public.stores(id) ON DELETE CASCADE,
    order_id uuid NOT NULL REFERENCES public.orders(id) ON DELETE CASCADE,
    assignment_id uuid NOT NULL REFERENCES public.delivery_assignments(id) ON DELETE CASCADE,
    driver_id uuid NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
    lat numeric(9,6) NOT NULL CHECK (lat BETWEEN -90 AND 90),
    lng numeric(9,6) NOT NULL CHECK (lng BETWEEN -180 AND 180),
    accuracy_m numeric(8,2) CHECK (accuracy_m IS NULL OR accuracy_m >= 0),
    heading_deg numeric(6,2) CHECK (heading_deg IS NULL OR heading_deg BETWEEN 0 AND 360),
    speed_mps numeric(6,2) CHECK (speed_mps IS NULL OR speed_mps >= 0),
    recorded_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL DEFAULT (now() + interval '24 hours')
);

CREATE INDEX IF NOT EXISTS idx_driver_pings_order_time ON public.driver_location_pings (order_id, recorded_at DESC);
CREATE INDEX IF NOT EXISTS idx_driver_pings_store_time ON public.driver_location_pings (store_id, recorded_at DESC);
CREATE INDEX IF NOT EXISTS idx_driver_pings_driver_id ON public.driver_location_pings (driver_id);
CREATE INDEX IF NOT EXISTS idx_driver_pings_assignment_id ON public.driver_location_pings (assignment_id);
CREATE INDEX IF NOT EXISTS idx_driver_pings_expires_at ON public.driver_location_pings (expires_at);

ALTER TABLE public.driver_location_pings ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.driver_location_pings FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON public.driver_location_pings TO foodwise_ops;
GRANT SELECT ON public.driver_location_pings TO authenticated;

DROP POLICY IF EXISTS p_ops_driver_pings_insert ON public.driver_location_pings;
CREATE POLICY p_ops_driver_pings_insert ON public.driver_location_pings
    FOR INSERT TO foodwise_ops
    WITH CHECK (
        driver_id = (SELECT auth.uid())
        AND EXISTS (
            SELECT 1 FROM public.delivery_assignments da
            JOIN public.orders o ON o.id = da.order_id
            WHERE da.id = driver_location_pings.assignment_id
              AND da.order_id = driver_location_pings.order_id
              AND da.driver_id = (SELECT auth.uid())
              AND da.status = 'en_route'
              AND o.status = 'out_for_delivery'
        )
    );

DROP POLICY IF EXISTS p_ops_driver_pings_select ON public.driver_location_pings;
CREATE POLICY p_ops_driver_pings_select ON public.driver_location_pings
    FOR SELECT TO foodwise_ops
    USING (
        driver_id = (SELECT auth.uid())
        OR app_private.fn_user_has_store_role(store_id, (SELECT auth.uid()), 'dispatch_manager')
        OR app_private.fn_user_has_store_role(store_id, (SELECT auth.uid()), 'store_admin')
    );

DROP POLICY IF EXISTS p_ops_driver_pings_delete ON public.driver_location_pings;
CREATE POLICY p_ops_driver_pings_delete ON public.driver_location_pings
    FOR DELETE TO foodwise_ops
    USING (
        app_private.fn_user_has_store_role(store_id, (SELECT auth.uid()), 'dispatch_manager')
        OR app_private.fn_user_has_store_role(store_id, (SELECT auth.uid()), 'store_admin')
    );

-- Customer reads GPS strictly ONLY while order is out_for_delivery AND assignment is en_route
DROP POLICY IF EXISTS p_auth_driver_pings_select ON public.driver_location_pings;
CREATE POLICY p_auth_driver_pings_select ON public.driver_location_pings
    FOR SELECT TO authenticated
    USING (
        expires_at > now()
        AND EXISTS (
            SELECT 1 FROM public.delivery_assignments da
            JOIN public.orders o ON o.id = da.order_id
            WHERE da.id = driver_location_pings.assignment_id
              AND da.order_id = driver_location_pings.order_id
              AND da.status = 'en_route'
              AND o.status = 'out_for_delivery'
              AND app_private.fn_is_household_member(o.household_id)
        )
    );

-- -----------------------------------------------------------------------------
-- 5. `public.driver_cash_custody` (COD tracking without distorting Net Sales)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.driver_cash_custody (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    store_id uuid NOT NULL REFERENCES public.stores(id) ON DELETE RESTRICT,
    order_id uuid NOT NULL UNIQUE REFERENCES public.orders(id) ON DELETE RESTRICT,
    assignment_id uuid REFERENCES public.delivery_assignments(id) ON DELETE SET NULL,
    driver_id uuid NOT NULL REFERENCES public.profiles(id) ON DELETE RESTRICT,
    expected_cod_egp numeric(12,2) NOT NULL CHECK (expected_cod_egp >= 0),
    collected_cod_egp numeric(12,2) NOT NULL DEFAULT 0.00 CHECK (collected_cod_egp >= 0),
    settled_egp numeric(12,2) NOT NULL DEFAULT 0.00 CHECK (settled_egp >= 0),
    shortage_egp numeric(12,2) GENERATED ALWAYS AS (greatest(0.00, collected_cod_egp - settled_egp)) STORED,
    status text NOT NULL DEFAULT 'pending_collection' CHECK (status IN (
        'pending_collection', 'collected_by_driver', 'settled', 'shortage_open'
    )),
    collected_at timestamptz,
    settled_at timestamptz,
    settled_by uuid REFERENCES public.profiles(id) ON DELETE SET NULL,
    notes text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_driver_cod_store_status ON public.driver_cash_custody (store_id, status);
CREATE INDEX IF NOT EXISTS idx_driver_cod_driver_id ON public.driver_cash_custody (driver_id);
CREATE INDEX IF NOT EXISTS idx_driver_cod_assignment_id ON public.driver_cash_custody (assignment_id);
CREATE INDEX IF NOT EXISTS idx_driver_cod_settled_by ON public.driver_cash_custody (settled_by);

ALTER TABLE public.driver_cash_custody ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.driver_cash_custody FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON public.driver_cash_custody TO foodwise_ops;

DROP POLICY IF EXISTS p_ops_driver_cod_select ON public.driver_cash_custody;
CREATE POLICY p_ops_driver_cod_select ON public.driver_cash_custody
    FOR SELECT TO foodwise_ops
    USING (
        driver_id = (SELECT auth.uid())
        OR app_private.fn_user_has_store_role(store_id, (SELECT auth.uid()), 'dispatch_manager')
        OR app_private.fn_user_has_store_role(store_id, (SELECT auth.uid()), 'store_admin')
        OR app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_settle_cash')
    );

DROP POLICY IF EXISTS p_ops_driver_cod_insert ON public.driver_cash_custody;
CREATE POLICY p_ops_driver_cod_insert ON public.driver_cash_custody
    FOR INSERT TO foodwise_ops
    WITH CHECK (
        driver_id = (SELECT auth.uid())
        OR app_private.fn_user_has_store_role(store_id, (SELECT auth.uid()), 'dispatch_manager')
        OR app_private.fn_user_has_store_role(store_id, (SELECT auth.uid()), 'store_admin')
        OR app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_settle_cash')
    );

DROP POLICY IF EXISTS p_ops_driver_cod_update ON public.driver_cash_custody;
CREATE POLICY p_ops_driver_cod_update ON public.driver_cash_custody
    FOR UPDATE TO foodwise_ops
    USING (
        app_private.fn_user_has_store_role(store_id, (SELECT auth.uid()), 'dispatch_manager')
        OR app_private.fn_user_has_store_role(store_id, (SELECT auth.uid()), 'store_admin')
        OR app_private.fn_user_has_store_permission(store_id, (SELECT auth.uid()), 'can_settle_cash')
    );

-- -----------------------------------------------------------------------------
-- 6. Private Realtime Broadcast Authorization (`realtime.messages`)
--    Topic format: `order-tracking:<order_uuid>`
--    Open ONLY while orders.status = 'out_for_delivery' AND da.status = 'en_route'
-- -----------------------------------------------------------------------------
DROP POLICY IF EXISTS p_fw_order_tracking_broadcast_read ON realtime.messages;
CREATE POLICY p_fw_order_tracking_broadcast_read ON realtime.messages
    FOR SELECT TO authenticated
    USING (
        realtime.messages.topic LIKE 'order-tracking:%'
        AND EXISTS (
            SELECT 1
            FROM public.delivery_assignments da
            JOIN public.orders o ON o.id = da.order_id
            WHERE realtime.messages.topic = ('order-tracking:' || o.id::text)
              AND o.status = 'out_for_delivery'
              AND da.status = 'en_route'
              AND (
                  da.driver_id = (SELECT auth.uid())
                  OR o.customer_id = (SELECT auth.uid())
                  OR app_private.fn_is_household_member(o.household_id)
                  OR app_private.fn_user_has_store_role(o.store_id, (SELECT auth.uid()), 'dispatch_manager')
                  OR app_private.fn_user_has_store_role(o.store_id, (SELECT auth.uid()), 'store_admin')
              )
        )
    );

DROP POLICY IF EXISTS p_fw_order_tracking_broadcast_send ON realtime.messages;
CREATE POLICY p_fw_order_tracking_broadcast_send ON realtime.messages
    FOR INSERT TO authenticated
    WITH CHECK (
        realtime.messages.topic LIKE 'order-tracking:%'
        AND EXISTS (
            SELECT 1
            FROM public.delivery_assignments da
            JOIN public.orders o ON o.id = da.order_id
            WHERE realtime.messages.topic = ('order-tracking:' || o.id::text)
              AND o.status = 'out_for_delivery'
              AND da.status = 'en_route'
              AND da.driver_id = (SELECT auth.uid())
        )
    );

-- -----------------------------------------------------------------------------
-- 7. Proof-of-Delivery Photo Bucket (`pod-evidence`)
-- -----------------------------------------------------------------------------
INSERT INTO storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
VALUES ('pod-evidence', 'pod-evidence', true, 3145728, ARRAY['image/jpeg', 'image/png', 'image/webp'])
ON CONFLICT (id) DO NOTHING;

DROP POLICY IF EXISTS p_pod_evidence_public_read ON storage.objects;
CREATE POLICY p_pod_evidence_public_read ON storage.objects
    FOR SELECT TO anon, authenticated
    USING (bucket_id = 'pod-evidence');

DROP POLICY IF EXISTS p_pod_evidence_staff_upload ON storage.objects;
CREATE POLICY p_pod_evidence_staff_upload ON storage.objects
    FOR INSERT TO authenticated
    WITH CHECK (
        bucket_id = 'pod-evidence'
        AND EXISTS (
            SELECT 1 FROM public.staff_memberships sm
            WHERE sm.user_id = (SELECT auth.uid())
              AND sm.is_active = true
              AND sm.role_template IN ('delivery_driver', 'dispatch_manager', 'store_admin')
        )
    );

COMMIT;
