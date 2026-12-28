-- =============================================================================
-- FoodWise AI — Migration 0003b: Household Member Profiles & Scoped Allergens
-- =============================================================================
-- Adds `public.household_member_profiles` for non-account family members
-- (infants, children, teens, adults, seniors) with respectful lifecycle status
-- (`active`, `away`, `moved_out`, `passed_away`), optional `birth_year`
-- (age is derived dynamically, never stored statically), and per-member
-- dietary/allergen scoping on `public.user_dietary_constraints`.
--
-- Security:
--   - Household-isolated RLS via `app_private.fn_is_household_member/owner`.
--   - Active household members can READ member profiles.
--   - Only `household_owner` can INSERT / UPDATE / DELETE member profiles.
-- =============================================================================

BEGIN;

-- -----------------------------------------------------------------------------
-- 1. Household Member Profiles (family roster incl. infants, kids & seniors)
-- -----------------------------------------------------------------------------
CREATE TABLE public.household_member_profiles (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    household_id   uuid NOT NULL REFERENCES public.households(id) ON DELETE CASCADE,
    linked_user_id uuid NULL REFERENCES public.profiles(id) ON DELETE SET NULL,
    display_name   text NOT NULL CHECK (char_length(trim(display_name)) BETWEEN 1 AND 80),
    birth_year     integer NULL CHECK (birth_year IS NULL OR birth_year BETWEEN 1900 AND 2100),
    age_group      text NOT NULL DEFAULT 'adult'
        CHECK (age_group IN ('infant', 'child', 'teen', 'adult', 'senior')),
    avatar_color   text NOT NULL DEFAULT '#f96302'
        CHECK (avatar_color ~ '^#[0-9A-Fa-f]{6}$'),
    status         text NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'away', 'moved_out', 'passed_away')),
    created_by     uuid NOT NULL REFERENCES public.profiles(id) ON DELETE RESTRICT,
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_hmp_id_household UNIQUE (id, household_id)
);

CREATE INDEX idx_hmp_household_status_created
    ON public.household_member_profiles (household_id, status, created_at ASC);

CREATE UNIQUE INDEX idx_hmp_household_linked_user
    ON public.household_member_profiles (household_id, linked_user_id)
    WHERE linked_user_id IS NOT NULL;

CREATE TRIGGER trg_household_member_profiles_updated_at
    BEFORE UPDATE ON public.household_member_profiles
    FOR EACH ROW EXECUTE FUNCTION public.fn_set_updated_at();

-- Grants & strict RLS
REVOKE ALL ON public.household_member_profiles FROM anon;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.household_member_profiles TO authenticated;

ALTER TABLE public.household_member_profiles ENABLE ROW LEVEL SECURITY;

CREATE POLICY p_hmp_select ON public.household_member_profiles
    FOR SELECT TO authenticated
    USING (app_private.fn_is_household_member(household_id));

CREATE POLICY p_hmp_insert ON public.household_member_profiles
    FOR INSERT TO authenticated
    WITH CHECK (
        app_private.fn_is_household_owner(household_id)
        AND created_by = (SELECT auth.uid())
    );

CREATE POLICY p_hmp_update ON public.household_member_profiles
    FOR UPDATE TO authenticated
    USING (app_private.fn_is_household_owner(household_id))
    WITH CHECK (app_private.fn_is_household_owner(household_id));

CREATE POLICY p_hmp_delete ON public.household_member_profiles
    FOR DELETE TO authenticated
    USING (app_private.fn_is_household_owner(household_id));

-- -----------------------------------------------------------------------------
-- 2. Extend user_dietary_constraints for per-member profile scoping
-- -----------------------------------------------------------------------------
ALTER TABLE public.user_dietary_constraints
    ADD COLUMN IF NOT EXISTS member_profile_id uuid NULL;

ALTER TABLE public.user_dietary_constraints
    ADD CONSTRAINT chk_udc_member_xor
    CHECK (NOT (member_user_id IS NOT NULL AND member_profile_id IS NOT NULL));

ALTER TABLE public.user_dietary_constraints
    ADD CONSTRAINT fk_udc_member_profile_household
    FOREIGN KEY (member_profile_id, household_id)
    REFERENCES public.household_member_profiles(id, household_id)
    ON DELETE CASCADE;

-- Recreate unique indexes so multiple family members can hold the same allergen independently
DROP INDEX IF EXISTS public.idx_udc_unique_allergen;
DROP INDEX IF EXISTS public.idx_udc_unique_diet;

CREATE UNIQUE INDEX idx_udc_unique_allergen
    ON public.user_dietary_constraints (household_id, member_user_id, member_profile_id, allergen_code)
    NULLS NOT DISTINCT
    WHERE constraint_type = 'allergen';

CREATE UNIQUE INDEX idx_udc_unique_diet
    ON public.user_dietary_constraints (household_id, member_user_id, member_profile_id, diet_code)
    NULLS NOT DISTINCT
    WHERE constraint_type = 'diet';

CREATE INDEX idx_udc_member_profile_id
    ON public.user_dietary_constraints (member_profile_id)
    WHERE member_profile_id IS NOT NULL;

COMMIT;
