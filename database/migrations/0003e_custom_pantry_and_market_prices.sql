-- =============================================================================
-- FoodWise AI — Migration 0003e: Custom Pantry Items & Household Market Prices
-- =============================================================================
-- Idempotent migration adding:
--   1. Custom pantry item names on `public.user_inventory` using 3 inactive,
--      allergen-unclassified sentinel rows in `public.ingredients` so custom
--      items never match recipes falsely and stay strictly UNKNOWN fail-closed.
--   2. `public.household_ingredient_prices` (RLS household-scoped market price
--      book remembering each household's real local Egyptian pack prices).
--   3. `pricing_source` & `pack_size_value` columns on `public.shopping_list_items`.
--   4. Updated `app_private.fn_validate_meal_plan_targets()` permitting active
--      household members to update existing household plans while keeping
--      `created_by = auth.uid()` enforced on INSERT.
-- =============================================================================

BEGIN;

-- -----------------------------------------------------------------------------
-- 1. Custom Pantry Items (Safe Fail-Closed Sentinels)
-- -----------------------------------------------------------------------------
ALTER TABLE public.user_inventory
    ADD COLUMN IF NOT EXISTS custom_item_name text NULL;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'chk_user_inventory_custom_item_name'
          AND conrelid = 'public.user_inventory'::regclass
    ) THEN
        ALTER TABLE public.user_inventory
            ADD CONSTRAINT chk_user_inventory_custom_item_name
            CHECK (custom_item_name IS NULL OR length(btrim(custom_item_name)) > 0);
    END IF;
END;
$$;

-- Inactive sentinel ingredients (zero ingredient_allergens rows => fail-closed UNKNOWN)
INSERT INTO public.ingredients (
    slug, name_en, name_ar, category, canonical_unit,
    is_perishable, default_storage, is_active
)
VALUES
    ('custom-pantry-g',   'Custom Pantry Item (g)',   'مكوّن مخصص', 'custom', 'g',   false, 'pantry', false),
    ('custom-pantry-ml',  'Custom Pantry Item (ml)',  'مكوّن مخصص', 'custom', 'ml',  false, 'pantry', false),
    ('custom-pantry-pcs', 'Custom Pantry Item (pcs)', 'مكوّن مخصص', 'custom', 'pcs', false, 'pantry', false)
ON CONFLICT (slug) DO NOTHING;

-- Recreate security-invoker view preserving exact existing column order + custom_item_name
CREATE OR REPLACE VIEW public.v_user_inventory_status
WITH (security_invoker = true) AS
SELECT
    ui.id,
    ui.household_id,
    ui.ingredient_id,
    ui.product_id,
    ui.quantity,
    ui.unit,
    ui.canonical_qty,
    ui.canonical_unit,
    ui.purchased_at,
    ui.expires_at,
    ui.storage_location,
    ui.opened_at,
    (ui.opened_at IS NOT NULL) AS is_opened,
    ui.identity_confidence,
    ui.verification_status,
    ui.source,
    public.fn_derive_expiry_status(ui.expires_at, ui.verification_status) AS derived_expiry_status,
    CASE
        WHEN ui.expires_at IS NOT NULL
            THEN (ui.expires_at - (CURRENT_TIMESTAMP AT TIME ZONE 'Africa/Cairo')::date)
        ELSE NULL::integer
    END AS days_until_expiry,
    ui.created_at,
    ui.updated_at,
    ui.custom_item_name
FROM public.user_inventory ui;

GRANT SELECT ON public.v_user_inventory_status TO authenticated;

-- -----------------------------------------------------------------------------
-- 2. Household Market Prices Book (RLS household-scoped)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.household_ingredient_prices (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    household_id        uuid NOT NULL REFERENCES public.households(id) ON DELETE CASCADE,
    ingredient_id       uuid NOT NULL REFERENCES public.ingredients(id) ON DELETE CASCADE,
    canonical_unit      text NOT NULL CHECK (canonical_unit IN ('g', 'ml', 'pcs')),
    pack_size_value     numeric(10,3) NOT NULL DEFAULT 1 CHECK (pack_size_value > 0),
    unit_pack_price_egp numeric(12,2) NOT NULL CHECK (unit_pack_price_egp >= 0),
    market_note         text NULL,
    updated_by          uuid NOT NULL REFERENCES public.profiles(id) ON DELETE RESTRICT,
    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_household_ingredient_price UNIQUE (household_id, ingredient_id, canonical_unit)
);

CREATE INDEX IF NOT EXISTS idx_household_ingredient_prices_household
    ON public.household_ingredient_prices (household_id);

DROP TRIGGER IF EXISTS trg_household_ingredient_prices_updated_at
    ON public.household_ingredient_prices;
CREATE TRIGGER trg_household_ingredient_prices_updated_at
    BEFORE UPDATE ON public.household_ingredient_prices
    FOR EACH ROW EXECUTE FUNCTION public.fn_set_updated_at();

ALTER TABLE public.household_ingredient_prices ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.household_ingredient_prices FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS p_household_ingredient_prices_member
    ON public.household_ingredient_prices;
CREATE POLICY p_household_ingredient_prices_member
    ON public.household_ingredient_prices
    FOR ALL
    TO authenticated
    USING (app_private.fn_is_household_member(household_id))
    WITH CHECK (app_private.fn_is_household_member(household_id));

GRANT SELECT, INSERT, UPDATE, DELETE ON public.household_ingredient_prices TO authenticated;

-- -----------------------------------------------------------------------------
-- 3. Meal Plan Shopping List Pricing Source & Pack Size
-- -----------------------------------------------------------------------------
ALTER TABLE public.shopping_list_items
    ADD COLUMN IF NOT EXISTS pricing_source text NOT NULL DEFAULT 'unpriced';

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'chk_shopping_list_items_pricing_source'
          AND conrelid = 'public.shopping_list_items'::regclass
    ) THEN
        ALTER TABLE public.shopping_list_items
            ADD CONSTRAINT chk_shopping_list_items_pricing_source
            CHECK (pricing_source IN ('store_offer', 'catalog_price', 'user_market', 'unpriced'));
    END IF;
END;
$$;

ALTER TABLE public.shopping_list_items
    ADD COLUMN IF NOT EXISTS pack_size_value numeric(10,3) NULL;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'chk_shopping_list_items_pack_size_value'
          AND conrelid = 'public.shopping_list_items'::regclass
    ) THEN
        ALTER TABLE public.shopping_list_items
            ADD CONSTRAINT chk_shopping_list_items_pack_size_value
            CHECK (pack_size_value IS NULL OR pack_size_value > 0);
    END IF;
END;
$$;

-- -----------------------------------------------------------------------------
-- 4. Allow active household members to update existing household meal plans
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION app_private.fn_validate_meal_plan_targets()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM public.household_memberships hm
        WHERE hm.household_id = NEW.household_id
          AND hm.user_id = NEW.created_by
          AND hm.status = 'active'
    ) THEN
        RAISE EXCEPTION 'meal-plan creator must be an active household member';
    END IF;
    IF TG_OP = 'INSERT' AND (SELECT auth.uid()) IS NOT NULL AND NEW.created_by <> (SELECT auth.uid()) THEN
        RAISE EXCEPTION 'created_by must match the authenticated user';
    END IF;
    IF NEW.target_scope = 'selected_members' AND (
        cardinality(NEW.target_member_ids) <>
            (SELECT count(DISTINCT member_id) FROM unnest(NEW.target_member_ids) AS members(member_id))
        OR EXISTS (
            SELECT 1 FROM unnest(NEW.target_member_ids) AS targets(member_id)
            WHERE NOT EXISTS (
                SELECT 1 FROM public.household_memberships hm
                WHERE hm.household_id = NEW.household_id
                  AND hm.user_id = targets.member_id AND hm.status = 'active'
            )
        )
    ) THEN
        RAISE EXCEPTION 'selected meal-plan members must be unique active members of the household';
    END IF;
    RETURN NEW;
END;
$$;

COMMIT;
