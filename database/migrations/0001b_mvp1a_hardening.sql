-- =============================================================================
-- FoodWise AI — Migration 0001b: MVP 1A Security & Index Hardening
-- =============================================================================
-- Purpose:
--   1. Move all 4 SECURITY DEFINER helper/trigger functions out of exposed
--      schema `public` into non-exposed schema `app_private` (clears Supabase
--      linter warnings 0028_anon_security_definer_function_executable and
--      0029_authenticated_security_definer_function_executable).
--   2. Re-wire trigger and RLS policies to `app_private.*`.
--   3. Revoke direct execution of trigger function from PUBLIC/anon/authenticated
--      and helper functions from PUBLIC/anon.
--   4. Add the 4 missing non-partial FK covering indexes flagged by
--      0001_unindexed_foreign_keys and drop redundant single-column index.
-- =============================================================================

BEGIN;

-- -----------------------------------------------------------------------------
-- 1. Non-Exposed Private Schema for Internal Helpers & Triggers
-- -----------------------------------------------------------------------------
CREATE SCHEMA IF NOT EXISTS app_private;

REVOKE ALL ON SCHEMA app_private FROM PUBLIC, anon, authenticated;
GRANT USAGE ON SCHEMA app_private TO authenticated;

-- -----------------------------------------------------------------------------
-- 2. Move SECURITY DEFINER Functions into app_private (pinned search_path = '')
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION app_private.fn_add_household_creator_as_owner()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
BEGIN
    INSERT INTO public.household_memberships (household_id, user_id, role, status)
    VALUES (NEW.id, NEW.created_by, 'household_owner', 'active')
    ON CONFLICT (household_id, user_id) DO NOTHING;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION app_private.fn_is_household_member(p_household_id uuid)
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    SELECT EXISTS (
        SELECT 1
        FROM public.household_memberships hm
        WHERE hm.household_id = p_household_id
          AND hm.user_id = (SELECT auth.uid())
          AND hm.status = 'active'
    );
$$;

CREATE OR REPLACE FUNCTION app_private.fn_is_household_owner(p_household_id uuid)
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    SELECT EXISTS (
        SELECT 1
        FROM public.household_memberships hm
        WHERE hm.household_id = p_household_id
          AND hm.user_id = (SELECT auth.uid())
          AND hm.role = 'household_owner'
          AND hm.status = 'active'
    );
$$;

CREATE OR REPLACE FUNCTION app_private.fn_shares_household_with(p_other_user_id uuid)
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    SELECT EXISTS (
        SELECT 1
        FROM public.household_memberships me
        JOIN public.household_memberships them
          ON them.household_id = me.household_id
        WHERE me.user_id = (SELECT auth.uid())
          AND me.status = 'active'
          AND them.user_id = p_other_user_id
          AND them.status = 'active'
    );
$$;

-- Trigger function: never directly callable by client roles
REVOKE ALL ON FUNCTION app_private.fn_add_household_creator_as_owner() FROM PUBLIC, anon, authenticated;

-- RLS helper functions: callable strictly by authenticated (never PUBLIC or anon)
REVOKE ALL ON FUNCTION app_private.fn_is_household_member(uuid) FROM PUBLIC, anon;
REVOKE ALL ON FUNCTION app_private.fn_is_household_owner(uuid) FROM PUBLIC, anon;
REVOKE ALL ON FUNCTION app_private.fn_shares_household_with(uuid) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION app_private.fn_is_household_member(uuid) TO authenticated;
GRANT EXECUTE ON FUNCTION app_private.fn_is_household_owner(uuid) TO authenticated;
GRANT EXECUTE ON FUNCTION app_private.fn_shares_household_with(uuid) TO authenticated;

-- -----------------------------------------------------------------------------
-- 3. Re-wire Trigger & RLS Policies to app_private.*
-- -----------------------------------------------------------------------------
DROP TRIGGER IF EXISTS trg_households_add_creator_owner ON public.households;
CREATE TRIGGER trg_households_add_creator_owner
    AFTER INSERT ON public.households
    FOR EACH ROW EXECUTE FUNCTION app_private.fn_add_household_creator_as_owner();

-- profiles
DROP POLICY IF EXISTS p_profiles_select ON public.profiles;
CREATE POLICY p_profiles_select ON public.profiles
    FOR SELECT TO authenticated
    USING (id = (SELECT auth.uid()) OR app_private.fn_shares_household_with(id));

-- households
DROP POLICY IF EXISTS p_households_select ON public.households;
CREATE POLICY p_households_select ON public.households
    FOR SELECT TO authenticated
    USING (app_private.fn_is_household_member(id) OR created_by = (SELECT auth.uid()));

DROP POLICY IF EXISTS p_households_update ON public.households;
CREATE POLICY p_households_update ON public.households
    FOR UPDATE TO authenticated
    USING (app_private.fn_is_household_owner(id))
    WITH CHECK (app_private.fn_is_household_owner(id));

DROP POLICY IF EXISTS p_households_delete ON public.households;
CREATE POLICY p_households_delete ON public.households
    FOR DELETE TO authenticated
    USING (app_private.fn_is_household_owner(id));

-- household_memberships
DROP POLICY IF EXISTS p_hm_select ON public.household_memberships;
CREATE POLICY p_hm_select ON public.household_memberships
    FOR SELECT TO authenticated
    USING (app_private.fn_is_household_member(household_id));

DROP POLICY IF EXISTS p_hm_insert ON public.household_memberships;
CREATE POLICY p_hm_insert ON public.household_memberships
    FOR INSERT TO authenticated
    WITH CHECK (app_private.fn_is_household_owner(household_id));

DROP POLICY IF EXISTS p_hm_update ON public.household_memberships;
CREATE POLICY p_hm_update ON public.household_memberships
    FOR UPDATE TO authenticated
    USING (app_private.fn_is_household_owner(household_id))
    WITH CHECK (app_private.fn_is_household_owner(household_id));

DROP POLICY IF EXISTS p_hm_delete ON public.household_memberships;
CREATE POLICY p_hm_delete ON public.household_memberships
    FOR DELETE TO authenticated
    USING (app_private.fn_is_household_owner(household_id));

-- user_memory
DROP POLICY IF EXISTS p_user_memory_select ON public.user_memory;
CREATE POLICY p_user_memory_select ON public.user_memory
    FOR SELECT TO authenticated
    USING (app_private.fn_is_household_member(household_id));

DROP POLICY IF EXISTS p_user_memory_insert ON public.user_memory;
CREATE POLICY p_user_memory_insert ON public.user_memory
    FOR INSERT TO authenticated
    WITH CHECK (app_private.fn_is_household_member(household_id));

DROP POLICY IF EXISTS p_user_memory_update ON public.user_memory;
CREATE POLICY p_user_memory_update ON public.user_memory
    FOR UPDATE TO authenticated
    USING (app_private.fn_is_household_member(household_id))
    WITH CHECK (app_private.fn_is_household_member(household_id));

DROP POLICY IF EXISTS p_user_memory_delete ON public.user_memory;
CREATE POLICY p_user_memory_delete ON public.user_memory
    FOR DELETE TO authenticated
    USING (app_private.fn_is_household_member(household_id));

-- user_dietary_constraints
DROP POLICY IF EXISTS p_udc_select ON public.user_dietary_constraints;
CREATE POLICY p_udc_select ON public.user_dietary_constraints
    FOR SELECT TO authenticated
    USING (app_private.fn_is_household_member(household_id));

DROP POLICY IF EXISTS p_udc_insert ON public.user_dietary_constraints;
CREATE POLICY p_udc_insert ON public.user_dietary_constraints
    FOR INSERT TO authenticated
    WITH CHECK (
        app_private.fn_is_household_owner(household_id)
        AND created_by = (SELECT auth.uid())
    );

DROP POLICY IF EXISTS p_udc_update ON public.user_dietary_constraints;
CREATE POLICY p_udc_update ON public.user_dietary_constraints
    FOR UPDATE TO authenticated
    USING (app_private.fn_is_household_owner(household_id))
    WITH CHECK (app_private.fn_is_household_owner(household_id));

DROP POLICY IF EXISTS p_udc_delete ON public.user_dietary_constraints;
CREATE POLICY p_udc_delete ON public.user_dietary_constraints
    FOR DELETE TO authenticated
    USING (app_private.fn_is_household_owner(household_id));

-- user_inventory
DROP POLICY IF EXISTS p_user_inventory_select ON public.user_inventory;
CREATE POLICY p_user_inventory_select ON public.user_inventory
    FOR SELECT TO authenticated
    USING (app_private.fn_is_household_member(household_id));

DROP POLICY IF EXISTS p_user_inventory_insert ON public.user_inventory;
CREATE POLICY p_user_inventory_insert ON public.user_inventory
    FOR INSERT TO authenticated
    WITH CHECK (app_private.fn_is_household_member(household_id));

DROP POLICY IF EXISTS p_user_inventory_update ON public.user_inventory;
CREATE POLICY p_user_inventory_update ON public.user_inventory
    FOR UPDATE TO authenticated
    USING (app_private.fn_is_household_member(household_id))
    WITH CHECK (app_private.fn_is_household_member(household_id));

DROP POLICY IF EXISTS p_user_inventory_delete ON public.user_inventory;
CREATE POLICY p_user_inventory_delete ON public.user_inventory
    FOR DELETE TO authenticated
    USING (app_private.fn_is_household_member(household_id));

-- consumption_logs
DROP POLICY IF EXISTS p_consumption_logs_select ON public.consumption_logs;
CREATE POLICY p_consumption_logs_select ON public.consumption_logs
    FOR SELECT TO authenticated
    USING (app_private.fn_is_household_member(household_id));

DROP POLICY IF EXISTS p_consumption_logs_insert ON public.consumption_logs;
CREATE POLICY p_consumption_logs_insert ON public.consumption_logs
    FOR INSERT TO authenticated
    WITH CHECK (
        app_private.fn_is_household_member(household_id)
        AND logged_by = (SELECT auth.uid())
    );

-- -----------------------------------------------------------------------------
-- 4. Drop Old SECURITY DEFINER Functions from Exposed `public` Schema
-- -----------------------------------------------------------------------------
DROP FUNCTION IF EXISTS public.fn_add_household_creator_as_owner();
DROP FUNCTION IF EXISTS public.fn_is_household_member(uuid);
DROP FUNCTION IF EXISTS public.fn_is_household_owner(uuid);
DROP FUNCTION IF EXISTS public.fn_shares_household_with(uuid);

-- -----------------------------------------------------------------------------
-- 5. Add Missing Non-Partial Foreign-Key Covering Indexes
-- -----------------------------------------------------------------------------
DROP INDEX IF EXISTS public.idx_consumption_logs_batch_id;

CREATE INDEX IF NOT EXISTS idx_consumption_logs_batch_household
    ON public.consumption_logs (inventory_batch_id, household_id);

CREATE INDEX IF NOT EXISTS idx_consumption_logs_logged_by
    ON public.consumption_logs (logged_by);

CREATE INDEX IF NOT EXISTS idx_product_prices_submitted_by
    ON public.product_prices (submitted_by);

CREATE INDEX IF NOT EXISTS idx_udc_created_by
    ON public.user_dietary_constraints (created_by);

COMMIT;
