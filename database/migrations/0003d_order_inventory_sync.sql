-- =============================================================================
-- Migration 0003d: Idempotent Order-to-Pantry Sync Ledger
-- Keeps `public.orders` strictly immutable while recording which orders have
-- already been transferred into `public.user_inventory` (`source='store_order'`).
-- =============================================================================

CREATE TABLE IF NOT EXISTS public.order_inventory_syncs (
    order_id      uuid PRIMARY KEY REFERENCES public.orders(id) ON DELETE CASCADE,
    household_id  uuid NOT NULL REFERENCES public.households(id) ON DELETE CASCADE,
    synced_by     uuid NOT NULL REFERENCES public.profiles(id) ON DELETE RESTRICT,
    added_count   integer NOT NULL CHECK (added_count >= 0),
    skipped_items jsonb NOT NULL DEFAULT '[]'::jsonb,
    synced_at     timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_order_inventory_syncs_household_id
    ON public.order_inventory_syncs (household_id);

ALTER TABLE public.order_inventory_syncs ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.order_inventory_syncs FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT ON public.order_inventory_syncs TO authenticated;

CREATE POLICY p_order_inventory_syncs_select
    ON public.order_inventory_syncs
    FOR SELECT
    TO authenticated
    USING (app_private.fn_is_household_member(household_id));

CREATE POLICY p_order_inventory_syncs_insert
    ON public.order_inventory_syncs
    FOR INSERT
    TO authenticated
    WITH CHECK (
        app_private.fn_is_household_member(household_id)
        AND synced_by = app_private.fn_caller_uid()
        AND EXISTS (
            SELECT 1
            FROM public.orders o
            WHERE o.id = order_id
              AND o.household_id = order_inventory_syncs.household_id
              AND o.status <> 'cancelled'
        )
    );
