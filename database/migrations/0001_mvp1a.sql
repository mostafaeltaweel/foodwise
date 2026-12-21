-- =============================================================================
-- FoodWise AI — Migration 0001: MVP 1A (Customer-First Core)
-- =============================================================================
-- Target Engine : PostgreSQL 17 (Supabase `foodwise-ai` & Local Docker)
-- Contract Ref  : docs/domain_model.md (v1.2) & AGENTS.md
-- Scope (15 tables):
--   Context 1 (8): data_sources, allergens (EU-14), ingredients,
--                  ingredient_aliases, unit_conversions, products,
--                  food_storage_rules, product_prices
--   Context 2 (7): profiles, households, household_memberships, user_memory,
--                  user_dietary_constraints, user_inventory, consumption_logs
-- Non-goals     : No 0002..0004 tables (recipes, allergens mappings, store ops,
--                 orders, logistics) are created in this migration.
-- Forward FKs   :
--   - product_prices.store_id -> public.stores(id)       [attached in 0003]
--   - consumption_logs.recipe_id -> public.recipes(id)   [attached in 0002]
-- =============================================================================

BEGIN;

-- -----------------------------------------------------------------------------
-- 1. Extensions
-- -----------------------------------------------------------------------------
CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- -----------------------------------------------------------------------------
-- 2. Utility & Safety Functions (pinned search_path = '')
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.fn_set_updated_at()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
    NEW.updated_at := clock_timestamp();
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.fn_block_append_only_mutation()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
    RAISE EXCEPTION 'Table %.% is append-only; % is not allowed.',
        TG_TABLE_SCHEMA, TG_TABLE_NAME, TG_OP
        USING ERRCODE = 'integrity_constraint_violation';
END;
$$;

-- Dynamic expiry derivation (NO stale stored expiry_state column).
-- Uses Africa/Cairo calendar date by default.
-- Fail-closed rules:
--   * Any printed date strictly before reference date -> 'expired'
--   * Missing date OR unverified batch                -> 'unknown'
--   * Confirmed/verified date >= reference date       -> 'valid'
CREATE OR REPLACE FUNCTION public.fn_derive_expiry_status(
    p_expires_at date,
    p_verification_status text,
    p_reference_date date DEFAULT ((CURRENT_TIMESTAMP AT TIME ZONE 'Africa/Cairo')::date)
)
RETURNS text
LANGUAGE sql
STABLE
SET search_path = ''
AS $$
    SELECT CASE
        WHEN p_expires_at IS NOT NULL AND p_expires_at < p_reference_date THEN 'expired'
        WHEN p_expires_at IS NULL
             OR p_verification_status IS NULL
             OR p_verification_status NOT IN ('user_confirmed', 'verified') THEN 'unknown'
        ELSE 'valid'
    END;
$$;

-- -----------------------------------------------------------------------------
-- 3. Context 1 — Canonical Food Knowledge & Provenance (8 tables)
-- -----------------------------------------------------------------------------

-- 3.1 Unified Data Lineage / Provenance Registry
CREATE TABLE public.data_sources (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    source_name         text NOT NULL,
    source_url          text,
    license             text NOT NULL,
    retrieved_at        timestamptz NOT NULL DEFAULT now(),
    source_version      text NOT NULL,
    checksum            text,
    verification_status text NOT NULL DEFAULT 'needs_review'
        CHECK (verification_status IN ('verified', 'experimental', 'needs_review', 'deprecated')),
    notes               text,
    CONSTRAINT uq_data_sources_name_version UNIQUE (source_name, source_version)
);

-- 3.2 EU-14 Allergens Reference Taxonomy (in 0001 for real FK on dietary constraints)
CREATE TABLE public.allergens (
    code    text PRIMARY KEY
        CHECK (code IN (
            'gluten', 'crustaceans', 'eggs', 'fish', 'peanuts', 'soybeans',
            'milk', 'tree_nuts', 'celery', 'mustard', 'sesame', 'sulphites',
            'lupin', 'molluscs'
        )),
    name_ar text NOT NULL,
    name_en text NOT NULL
);

INSERT INTO public.allergens (code, name_ar, name_en) VALUES
    ('gluten',      'جلوتين',          'Gluten'),
    ('crustaceans', 'قشريات',          'Crustaceans'),
    ('eggs',        'بيض',             'Eggs'),
    ('fish',        'أسماك',           'Fish'),
    ('peanuts',     'فول سوداني',      'Peanuts'),
    ('soybeans',    'فول الصويا',      'Soybeans'),
    ('milk',        'ألبان / حليب',    'Milk'),
    ('tree_nuts',   'مكسرات',          'Tree Nuts'),
    ('celery',      'كرفس',            'Celery'),
    ('mustard',     'خردل',            'Mustard'),
    ('sesame',      'سمسم',            'Sesame'),
    ('sulphites',   'كبريتيت',         'Sulphites'),
    ('lupin',       'ترمس',            'Lupin'),
    ('molluscs',    'رخويات',          'Molluscs')
ON CONFLICT (code) DO NOTHING;

-- 3.3 Canonical Ingredients
CREATE TABLE public.ingredients (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    slug            text NOT NULL UNIQUE,
    name_en         text NOT NULL,
    name_ar         text NOT NULL,
    category        text NOT NULL,
    canonical_unit  text NOT NULL CHECK (canonical_unit IN ('g', 'ml', 'pcs')),
    is_perishable   boolean NOT NULL DEFAULT false,
    default_storage text NOT NULL CHECK (default_storage IN ('fridge', 'freezer', 'pantry')),
    is_active       boolean NOT NULL DEFAULT true,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TRIGGER trg_ingredients_updated_at
    BEFORE UPDATE ON public.ingredients
    FOR EACH ROW EXECUTE FUNCTION public.fn_set_updated_at();

-- 3.4 Ingredient Aliases (AR / EN / Egyptian ARZ)
CREATE TABLE public.ingredient_aliases (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    ingredient_id uuid NOT NULL REFERENCES public.ingredients(id) ON DELETE CASCADE,
    alias         text NOT NULL,
    lang          text NOT NULL CHECK (lang IN ('ar', 'en', 'arz')),
    source        text NOT NULL DEFAULT 'manual',
    is_verified   boolean NOT NULL DEFAULT false,
    created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX idx_ingredient_aliases_lower_lang
    ON public.ingredient_aliases (lower(alias), lang);
CREATE INDEX idx_ingredient_aliases_ingredient_id
    ON public.ingredient_aliases (ingredient_id);

-- 3.5 Unit Conversions (universal SI + verified ingredient-specific household measures)
CREATE TABLE public.unit_conversions (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    ingredient_id     uuid NULL REFERENCES public.ingredients(id) ON DELETE CASCADE,
    from_unit         text NOT NULL,
    to_canonical_unit text NOT NULL CHECK (to_canonical_unit IN ('g', 'ml', 'pcs')),
    factor            NUMERIC(12,4) NOT NULL CHECK (factor > 0),
    is_verified       boolean NOT NULL DEFAULT false,
    notes             text,
    created_at        timestamptz NOT NULL DEFAULT now(),
    updated_at        timestamptz NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX idx_unit_conversions_universal_unique
    ON public.unit_conversions (lower(from_unit), to_canonical_unit)
    WHERE ingredient_id IS NULL;

CREATE UNIQUE INDEX idx_unit_conversions_ingredient_unique
    ON public.unit_conversions (ingredient_id, lower(from_unit), to_canonical_unit)
    WHERE ingredient_id IS NOT NULL;

CREATE INDEX idx_unit_conversions_ingredient_id
    ON public.unit_conversions (ingredient_id)
    WHERE ingredient_id IS NOT NULL;

CREATE TRIGGER trg_unit_conversions_updated_at
    BEFORE UPDATE ON public.unit_conversions
    FOR EACH ROW EXECUTE FUNCTION public.fn_set_updated_at();

-- Seed verified universal SI conversions only (household measures require ingredient_id)
INSERT INTO public.unit_conversions (ingredient_id, from_unit, to_canonical_unit, factor, is_verified, notes) VALUES
    (NULL, 'g',   'g',   1.0000,    true, 'Identity SI mass'),
    (NULL, 'kg',  'g',   1000.0000, true, '1 kilogram = 1000 grams'),
    (NULL, 'ml',  'ml',  1.0000,    true, 'Identity SI volume'),
    (NULL, 'l',   'ml',  1000.0000, true, '1 liter = 1000 milliliters'),
    (NULL, 'pcs', 'pcs', 1.0000,    true, 'Identity piece count')
ON CONFLICT DO NOTHING;

-- 3.6 Products (Commercial SKUs)
CREATE TABLE public.products (
    id                      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    barcode                 text UNIQUE,
    name_ar                 text NOT NULL,
    name_en                 text,
    brand                   text,
    category                text NOT NULL,
    pack_size_value         NUMERIC(10,2) NOT NULL CHECK (pack_size_value > 0),
    pack_size_unit          text NOT NULL CHECK (pack_size_unit IN ('g', 'ml', 'pcs')),
    pack_size_canonical_g_ml NUMERIC(10,2)
        CHECK (pack_size_canonical_g_ml IS NULL OR pack_size_canonical_g_ml > 0),
    is_perishable           boolean NOT NULL DEFAULT false,
    image_url               text,
    data_source_id          uuid NULL REFERENCES public.data_sources(id) ON DELETE SET NULL,
    data_source             text NOT NULL CHECK (data_source IN ('off', 'manual', 'local_store')),
    source_url              text,
    is_estimated            boolean NOT NULL DEFAULT false,
    is_verified             boolean NOT NULL DEFAULT false,
    created_at              timestamptz NOT NULL DEFAULT now(),
    updated_at              timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX idx_products_category ON public.products (category);
CREATE INDEX idx_products_data_source_id ON public.products (data_source_id) WHERE data_source_id IS NOT NULL;

CREATE TRIGGER trg_products_updated_at
    BEFORE UPDATE ON public.products
    FOR EACH ROW EXECUTE FUNCTION public.fn_set_updated_at();

-- 3.7 Food Storage Rules (USDA FoodKeeper — advisory only, never overrides Use By)
CREATE TABLE public.food_storage_rules (
    id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    ingredient_id        uuid NULL REFERENCES public.ingredients(id) ON DELETE SET NULL,
    food_category        text NOT NULL,
    storage_location     text NOT NULL CHECK (storage_location IN ('fridge', 'freezer', 'pantry')),
    opened_state         text NOT NULL CHECK (opened_state IN ('unopened', 'opened')),
    cooked_state         text NOT NULL CHECK (cooked_state IN ('raw', 'cooked', 'as_sold')),
    recommended_min_days integer NOT NULL CHECK (recommended_min_days >= 0),
    recommended_max_days integer NOT NULL CHECK (recommended_max_days >= recommended_min_days),
    guidance_note        text,
    data_source_id       uuid NULL REFERENCES public.data_sources(id) ON DELETE SET NULL,
    source               text NOT NULL DEFAULT 'usda_foodkeeper',
    source_url           text,
    created_at           timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX idx_food_storage_rules_ingredient_loc
    ON public.food_storage_rules (ingredient_id, storage_location, opened_state);
CREATE INDEX idx_food_storage_rules_data_source_id
    ON public.food_storage_rules (data_source_id) WHERE data_source_id IS NOT NULL;

-- 3.8 Product Prices History (append-only observation ledger)
CREATE TABLE public.product_prices (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    product_id        uuid NOT NULL REFERENCES public.products(id) ON DELETE CASCADE,
    store_id          uuid NULL, -- FK to public.stores(id) attached in 0003_mvp1c.sql
    price             NUMERIC(12,2) NOT NULL CHECK (price > 0),
    currency          char(3) NOT NULL DEFAULT 'EGP' CHECK (currency ~ '^[A-Z]{3}$'),
    package_quantity  NUMERIC(10,2) NOT NULL CHECK (package_quantity > 0),
    unit              text NOT NULL CHECK (unit IN ('g', 'kg', 'ml', 'l', 'pcs')),
    price_per_100_base NUMERIC(12,4) GENERATED ALWAYS AS (
        CASE
            WHEN unit IN ('g', 'ml') THEN ROUND((price / package_quantity) * 100, 4)
            WHEN unit IN ('kg', 'l') THEN ROUND((price / (package_quantity * 1000)) * 100, 4)
            ELSE NULL
        END
    ) STORED,
    observed_at       timestamptz NOT NULL DEFAULT now(),
    data_source_id    uuid NULL REFERENCES public.data_sources(id) ON DELETE SET NULL,
    source            text NOT NULL
        CHECK (source IN ('open_prices', 'manual_store', 'user_reported', 'admin')),
    submitted_by      uuid NULL, -- FK to public.profiles(id) attached below
    is_verified       boolean NOT NULL DEFAULT false,
    created_at        timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX idx_product_prices_product_observed
    ON public.product_prices (product_id, observed_at DESC);
CREATE INDEX idx_product_prices_data_source_id
    ON public.product_prices (data_source_id) WHERE data_source_id IS NOT NULL;

CREATE TRIGGER trg_product_prices_append_only
    BEFORE UPDATE OR DELETE ON public.product_prices
    FOR EACH ROW EXECUTE FUNCTION public.fn_block_append_only_mutation();

-- -----------------------------------------------------------------------------
-- 4. Context 2 — Customer-First Household Intelligence (7 tables)
-- -----------------------------------------------------------------------------

-- 4.1 User Profiles (1:1 with auth.users; no trusted client-editable privilege flags)
CREATE TABLE public.profiles (
    id               uuid PRIMARY KEY REFERENCES auth.users(id) ON DELETE CASCADE,
    full_name        text NOT NULL DEFAULT '',
    phone            text,
    customer_segment text NOT NULL DEFAULT 'new'
        CHECK (customer_segment IN ('new', 'vip', 'occasional', 'at_risk')),
    preferred_lang   text NOT NULL DEFAULT 'ar' CHECK (preferred_lang IN ('ar', 'en')),
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now()
);

CREATE TRIGGER trg_profiles_updated_at
    BEFORE UPDATE ON public.profiles
    FOR EACH ROW EXECUTE FUNCTION public.fn_set_updated_at();

ALTER TABLE public.product_prices
    ADD CONSTRAINT fk_product_prices_submitted_by
    FOREIGN KEY (submitted_by) REFERENCES public.profiles(id) ON DELETE SET NULL;

-- 4.2 Households (strict B2C isolation boundary)
CREATE TABLE public.households (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name               text NOT NULL,
    household_size     integer NOT NULL DEFAULT 1 CHECK (household_size >= 1),
    default_budget_egp NUMERIC(12,2) NULL
        CHECK (default_budget_egp IS NULL OR default_budget_egp >= 0),
    created_by         uuid NOT NULL REFERENCES public.profiles(id) ON DELETE RESTRICT,
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX idx_households_created_by ON public.households (created_by);

CREATE TRIGGER trg_households_updated_at
    BEFORE UPDATE ON public.households
    FOR EACH ROW EXECUTE FUNCTION public.fn_set_updated_at();

-- 4.3 Household Memberships (2 explicit roles: household_owner / household_member)
CREATE TABLE public.household_memberships (
    household_id uuid NOT NULL REFERENCES public.households(id) ON DELETE CASCADE,
    user_id      uuid NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
    role         text NOT NULL CHECK (role IN ('household_owner', 'household_member')),
    status       text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'invited', 'removed')),
    joined_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (household_id, user_id)
);

CREATE INDEX idx_household_memberships_user_status
    ON public.household_memberships (user_id, status);

-- Auto-enroll household creator as active household_owner
CREATE OR REPLACE FUNCTION public.fn_add_household_creator_as_owner()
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

CREATE TRIGGER trg_households_add_creator_owner
    AFTER INSERT ON public.households
    FOR EACH ROW EXECUTE FUNCTION public.fn_add_household_creator_as_owner();

-- Prevent removing, demoting, or deactivating the last active household_owner
-- (allows cascade deletion when the parent household itself is already deleted)
CREATE OR REPLACE FUNCTION public.fn_protect_last_household_owner()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = ''
AS $$
DECLARE
    v_remaining_owners integer;
BEGIN
    IF OLD.role = 'household_owner' AND OLD.status = 'active' THEN
        IF TG_OP = 'DELETE' THEN
            -- Allow ON DELETE CASCADE when parent household row is gone
            IF NOT EXISTS (SELECT 1 FROM public.households WHERE id = OLD.household_id) THEN
                RETURN OLD;
            END IF;
        ELSIF NEW.role = 'household_owner' AND NEW.status = 'active' THEN
            RETURN NEW;
        END IF;

        SELECT COUNT(*) INTO v_remaining_owners
        FROM public.household_memberships
        WHERE household_id = OLD.household_id
          AND role = 'household_owner'
          AND status = 'active'
          AND user_id <> OLD.user_id;

        IF v_remaining_owners = 0 THEN
            RAISE EXCEPTION 'Household % must keep at least one active household_owner.',
                OLD.household_id
                USING ERRCODE = 'integrity_constraint_violation';
        END IF;
    END IF;

    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_household_memberships_protect_owner
    BEFORE UPDATE OR DELETE ON public.household_memberships
    FOR EACH ROW EXECUTE FUNCTION public.fn_protect_last_household_owner();

-- 4.4 User Memory (PREFERENCES ONLY — never safety or allergen rules)
CREATE TABLE public.user_memory (
    id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    household_id         uuid NOT NULL REFERENCES public.households(id) ON DELETE CASCADE,
    user_id              uuid NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
    preferred_cuisines   text[] NOT NULL DEFAULT '{}',
    disliked_ingredients uuid[] NOT NULL DEFAULT '{}',
    max_prep_time_min    integer NULL CHECK (max_prep_time_min IS NULL OR max_prep_time_min > 0),
    skill_level          text NULL CHECK (skill_level IS NULL OR skill_level IN ('beginner', 'intermediate', 'advanced')),
    notes                text,
    updated_at           timestamptz NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX idx_user_memory_household_user_unique
    ON public.user_memory (household_id, user_id) NULLS NOT DISTINCT;
CREATE INDEX idx_user_memory_user_id
    ON public.user_memory (user_id) WHERE user_id IS NOT NULL;

CREATE TRIGGER trg_user_memory_updated_at
    BEFORE UPDATE ON public.user_memory
    FOR EACH ROW EXECUTE FUNCTION public.fn_set_updated_at();

-- 4.5 User Dietary Constraints (structured safety rules — owner-only writes)
CREATE TABLE public.user_dietary_constraints (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    household_id    uuid NOT NULL REFERENCES public.households(id) ON DELETE CASCADE,
    member_user_id  uuid NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
    constraint_type text NOT NULL CHECK (constraint_type IN ('allergen', 'diet')),
    allergen_code   text NULL REFERENCES public.allergens(code) ON DELETE RESTRICT,
    diet_code       text NULL
        CHECK (diet_code IS NULL OR diet_code IN (
            'lactose_free', 'gluten_free', 'vegan', 'vegetarian',
            'low_sugar', 'halal', 'diabetic_friendly'
        )),
    severity        text NOT NULL DEFAULT 'strict' CHECK (severity IN ('strict', 'avoid')),
    created_by      uuid NOT NULL REFERENCES public.profiles(id) ON DELETE RESTRICT,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT chk_udc_type_code CHECK (
        (constraint_type = 'allergen' AND allergen_code IS NOT NULL AND diet_code IS NULL)
        OR (constraint_type = 'diet' AND diet_code IS NOT NULL AND allergen_code IS NULL)
    )
);

CREATE UNIQUE INDEX idx_udc_unique_allergen
    ON public.user_dietary_constraints (household_id, member_user_id, allergen_code)
    NULLS NOT DISTINCT
    WHERE constraint_type = 'allergen';

CREATE UNIQUE INDEX idx_udc_unique_diet
    ON public.user_dietary_constraints (household_id, member_user_id, diet_code)
    NULLS NOT DISTINCT
    WHERE constraint_type = 'diet';

CREATE INDEX idx_udc_household_id ON public.user_dietary_constraints (household_id);
CREATE INDEX idx_udc_member_user_id ON public.user_dietary_constraints (member_user_id)
    WHERE member_user_id IS NOT NULL;
CREATE INDEX idx_udc_allergen_code ON public.user_dietary_constraints (allergen_code)
    WHERE allergen_code IS NOT NULL;

CREATE TRIGGER trg_user_dietary_constraints_updated_at
    BEFORE UPDATE ON public.user_dietary_constraints
    FOR EACH ROW EXECUTE FUNCTION public.fn_set_updated_at();

-- 4.6 Home Pantry Inventory Batches (NO stored expiry_state column!)
CREATE TABLE public.user_inventory (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    household_id        uuid NOT NULL REFERENCES public.households(id) ON DELETE CASCADE,
    ingredient_id       uuid NOT NULL REFERENCES public.ingredients(id) ON DELETE RESTRICT,
    product_id          uuid NULL REFERENCES public.products(id) ON DELETE SET NULL,
    quantity            NUMERIC(10,3) NOT NULL CHECK (quantity >= 0),
    unit                text NOT NULL,
    canonical_qty       NUMERIC(10,3) NOT NULL CHECK (canonical_qty >= 0),
    canonical_unit      text NOT NULL CHECK (canonical_unit IN ('g', 'ml', 'pcs')),
    purchased_at        date NULL,
    expires_at          date NULL,
    storage_location    text NOT NULL CHECK (storage_location IN ('fridge', 'freezer', 'pantry')),
    opened_at           timestamptz NULL,
    identity_confidence text NOT NULL
        CHECK (identity_confidence IN ('confirmed', 'barcode_matched', 'receipt_ocr', 'manual')),
    verification_status text NOT NULL DEFAULT 'unverified'
        CHECK (verification_status IN ('unverified', 'user_confirmed')),
    source              text NOT NULL
        CHECK (source IN ('barcode', 'manual', 'receipt', 'store_order')),
    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX idx_user_inventory_household_fefo
    ON public.user_inventory (household_id, opened_at ASC NULLS LAST, expires_at ASC NULLS LAST);
CREATE INDEX idx_user_inventory_ingredient_id ON public.user_inventory (ingredient_id);
CREATE INDEX idx_user_inventory_product_id ON public.user_inventory (product_id)
    WHERE product_id IS NOT NULL;
-- Composite unique key so consumption_logs enforces same-household batch ownership
ALTER TABLE public.user_inventory
    ADD CONSTRAINT uq_user_inventory_id_household UNIQUE (id, household_id);

CREATE TRIGGER trg_user_inventory_updated_at
    BEFORE UPDATE ON public.user_inventory
    FOR EACH ROW EXECUTE FUNCTION public.fn_set_updated_at();

-- 4.7 Household Consumption & Waste Logs (append-only confirmed deductions)
CREATE TABLE public.consumption_logs (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    household_id        uuid NOT NULL REFERENCES public.households(id) ON DELETE CASCADE,
    inventory_batch_id  uuid NOT NULL REFERENCES public.user_inventory(id) ON DELETE RESTRICT,
    ingredient_id       uuid NOT NULL REFERENCES public.ingredients(id) ON DELETE RESTRICT,
    recipe_id           uuid NULL, -- FK to public.recipes(id) attached in 0002_mvp1b.sql
    event_type          text NOT NULL
        CHECK (event_type IN ('cooked', 'consumed_raw', 'wasted_expired', 'wasted_spoiled', 'adjusted')),
    qty_deducted        NUMERIC(10,3) NOT NULL CHECK (qty_deducted > 0),
    canonical_unit      text NOT NULL CHECK (canonical_unit IN ('g', 'ml', 'pcs')),
    is_confirmed        boolean NOT NULL DEFAULT true,
    estimated_value_egp NUMERIC(12,2) NULL
        CHECK (estimated_value_egp IS NULL OR estimated_value_egp >= 0),
    logged_by           uuid NOT NULL REFERENCES public.profiles(id) ON DELETE RESTRICT,
    logged_at           timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT fk_consumption_logs_batch_household
        FOREIGN KEY (inventory_batch_id, household_id)
        REFERENCES public.user_inventory(id, household_id) ON DELETE RESTRICT
);

CREATE INDEX idx_consumption_logs_household_logged
    ON public.consumption_logs (household_id, logged_at DESC);
CREATE INDEX idx_consumption_logs_batch_id ON public.consumption_logs (inventory_batch_id);
CREATE INDEX idx_consumption_logs_ingredient_id ON public.consumption_logs (ingredient_id);

CREATE TRIGGER trg_consumption_logs_append_only
    BEFORE UPDATE OR DELETE ON public.consumption_logs
    FOR EACH ROW EXECUTE FUNCTION public.fn_block_append_only_mutation();

-- -----------------------------------------------------------------------------
-- 5. Security-Invoker View for Dynamic Home Inventory Expiry Status
-- -----------------------------------------------------------------------------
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
        ELSE NULL
    END AS days_until_expiry,
    ui.created_at,
    ui.updated_at
FROM public.user_inventory ui;

-- -----------------------------------------------------------------------------
-- 6. RLS Helper Functions (SECURITY DEFINER to avoid recursive policies)
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.fn_is_household_member(p_household_id uuid)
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

CREATE OR REPLACE FUNCTION public.fn_is_household_owner(p_household_id uuid)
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

CREATE OR REPLACE FUNCTION public.fn_shares_household_with(p_other_user_id uuid)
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

REVOKE ALL ON FUNCTION public.fn_is_household_member(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.fn_is_household_owner(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.fn_shares_household_with(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.fn_is_household_member(uuid) TO authenticated;
GRANT EXECUTE ON FUNCTION public.fn_is_household_owner(uuid) TO authenticated;
GRANT EXECUTE ON FUNCTION public.fn_shares_household_with(uuid) TO authenticated;

-- -----------------------------------------------------------------------------
-- 7. Strict Column-Level Grants & Privileges
-- -----------------------------------------------------------------------------
-- Context 1: public read-only catalog for anon & authenticated
REVOKE INSERT, UPDATE, DELETE ON
    public.data_sources,
    public.allergens,
    public.ingredients,
    public.ingredient_aliases,
    public.unit_conversions,
    public.products,
    public.food_storage_rules
FROM anon, authenticated;

GRANT SELECT ON
    public.data_sources,
    public.allergens,
    public.ingredients,
    public.ingredient_aliases,
    public.unit_conversions,
    public.products,
    public.food_storage_rules,
    public.product_prices
TO anon, authenticated;

-- Users may only submit unverified price observations (no update/delete)
REVOKE INSERT, UPDATE, DELETE ON public.product_prices FROM anon;
REVOKE UPDATE, DELETE ON public.product_prices FROM authenticated;
GRANT INSERT ON public.product_prices TO authenticated;

-- Context 2: profiles — block self-setting/modifying customer_segment on INSERT or UPDATE
REVOKE ALL ON public.profiles FROM anon;
REVOKE INSERT, UPDATE, DELETE ON public.profiles FROM authenticated;
GRANT SELECT ON public.profiles TO authenticated;
GRANT INSERT (id, full_name, phone, preferred_lang) ON public.profiles TO authenticated;
GRANT UPDATE (full_name, phone, preferred_lang) ON public.profiles TO authenticated;

-- Context 2: household tables — authenticated only, gated further by RLS
REVOKE ALL ON
    public.households,
    public.household_memberships,
    public.user_memory,
    public.user_dietary_constraints,
    public.user_inventory,
    public.consumption_logs,
    public.v_user_inventory_status
FROM anon;

GRANT SELECT, INSERT, UPDATE, DELETE ON
    public.households,
    public.household_memberships,
    public.user_memory,
    public.user_dietary_constraints,
    public.user_inventory
TO authenticated;

REVOKE UPDATE, DELETE ON public.consumption_logs FROM authenticated;
GRANT SELECT, INSERT ON public.consumption_logs TO authenticated;
GRANT SELECT ON public.v_user_inventory_status TO authenticated;

-- -----------------------------------------------------------------------------
-- 8. Row-Level Security (ENABLED on ALL 15 Tables)
-- -----------------------------------------------------------------------------

-- Context 1 RLS (public catalog read; server/service_role manages writes)
ALTER TABLE public.data_sources       ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.allergens          ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ingredients        ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ingredient_aliases ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.unit_conversions   ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.products           ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.food_storage_rules ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.product_prices     ENABLE ROW LEVEL SECURITY;

CREATE POLICY p_data_sources_select       ON public.data_sources       FOR SELECT TO anon, authenticated USING (true);
CREATE POLICY p_allergens_select          ON public.allergens          FOR SELECT TO anon, authenticated USING (true);
CREATE POLICY p_ingredients_select        ON public.ingredients        FOR SELECT TO anon, authenticated USING (true);
CREATE POLICY p_ingredient_aliases_select ON public.ingredient_aliases FOR SELECT TO anon, authenticated USING (true);
CREATE POLICY p_unit_conversions_select   ON public.unit_conversions   FOR SELECT TO anon, authenticated USING (true);
CREATE POLICY p_products_select           ON public.products           FOR SELECT TO anon, authenticated USING (true);
CREATE POLICY p_food_storage_rules_select ON public.food_storage_rules FOR SELECT TO anon, authenticated USING (true);
CREATE POLICY p_product_prices_select     ON public.product_prices     FOR SELECT TO anon, authenticated USING (true);

CREATE POLICY p_product_prices_insert_user ON public.product_prices
    FOR INSERT TO authenticated
    WITH CHECK (
        source = 'user_reported'
        AND is_verified = false
        AND submitted_by = (SELECT auth.uid())
    );

-- Context 2 RLS (strict per-user & household isolation)
ALTER TABLE public.profiles                 ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.households               ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.household_memberships    ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.user_memory              ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.user_dietary_constraints ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.user_inventory           ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.consumption_logs         ENABLE ROW LEVEL SECURITY;

-- profiles
CREATE POLICY p_profiles_select ON public.profiles
    FOR SELECT TO authenticated
    USING (id = (SELECT auth.uid()) OR public.fn_shares_household_with(id));

CREATE POLICY p_profiles_insert ON public.profiles
    FOR INSERT TO authenticated
    WITH CHECK (id = (SELECT auth.uid()));

CREATE POLICY p_profiles_update ON public.profiles
    FOR UPDATE TO authenticated
    USING (id = (SELECT auth.uid()))
    WITH CHECK (id = (SELECT auth.uid()));

-- households
CREATE POLICY p_households_select ON public.households
    FOR SELECT TO authenticated
    USING (public.fn_is_household_member(id) OR created_by = (SELECT auth.uid()));

CREATE POLICY p_households_insert ON public.households
    FOR INSERT TO authenticated
    WITH CHECK (created_by = (SELECT auth.uid()));

CREATE POLICY p_households_update ON public.households
    FOR UPDATE TO authenticated
    USING (public.fn_is_household_owner(id))
    WITH CHECK (public.fn_is_household_owner(id));

CREATE POLICY p_households_delete ON public.households
    FOR DELETE TO authenticated
    USING (public.fn_is_household_owner(id));

-- household_memberships (members read own HH; owners manage membership)
CREATE POLICY p_hm_select ON public.household_memberships
    FOR SELECT TO authenticated
    USING (public.fn_is_household_member(household_id));

CREATE POLICY p_hm_insert ON public.household_memberships
    FOR INSERT TO authenticated
    WITH CHECK (public.fn_is_household_owner(household_id));

CREATE POLICY p_hm_update ON public.household_memberships
    FOR UPDATE TO authenticated
    USING (public.fn_is_household_owner(household_id))
    WITH CHECK (public.fn_is_household_owner(household_id));

CREATE POLICY p_hm_delete ON public.household_memberships
    FOR DELETE TO authenticated
    USING (public.fn_is_household_owner(household_id));

-- user_memory (preferences only — all active HH members)
CREATE POLICY p_user_memory_select ON public.user_memory
    FOR SELECT TO authenticated
    USING (public.fn_is_household_member(household_id));

CREATE POLICY p_user_memory_insert ON public.user_memory
    FOR INSERT TO authenticated
    WITH CHECK (public.fn_is_household_member(household_id));

CREATE POLICY p_user_memory_update ON public.user_memory
    FOR UPDATE TO authenticated
    USING (public.fn_is_household_member(household_id))
    WITH CHECK (public.fn_is_household_member(household_id));

CREATE POLICY p_user_memory_delete ON public.user_memory
    FOR DELETE TO authenticated
    USING (public.fn_is_household_member(household_id));

-- user_dietary_constraints (safety rules — members read, ONLY owners write)
CREATE POLICY p_udc_select ON public.user_dietary_constraints
    FOR SELECT TO authenticated
    USING (public.fn_is_household_member(household_id));

CREATE POLICY p_udc_insert ON public.user_dietary_constraints
    FOR INSERT TO authenticated
    WITH CHECK (
        public.fn_is_household_owner(household_id)
        AND created_by = (SELECT auth.uid())
    );

CREATE POLICY p_udc_update ON public.user_dietary_constraints
    FOR UPDATE TO authenticated
    USING (public.fn_is_household_owner(household_id))
    WITH CHECK (public.fn_is_household_owner(household_id));

CREATE POLICY p_udc_delete ON public.user_dietary_constraints
    FOR DELETE TO authenticated
    USING (public.fn_is_household_owner(household_id));

-- user_inventory (all active HH members manage pantry batches)
CREATE POLICY p_user_inventory_select ON public.user_inventory
    FOR SELECT TO authenticated
    USING (public.fn_is_household_member(household_id));

CREATE POLICY p_user_inventory_insert ON public.user_inventory
    FOR INSERT TO authenticated
    WITH CHECK (public.fn_is_household_member(household_id));

CREATE POLICY p_user_inventory_update ON public.user_inventory
    FOR UPDATE TO authenticated
    USING (public.fn_is_household_member(household_id))
    WITH CHECK (public.fn_is_household_member(household_id));

CREATE POLICY p_user_inventory_delete ON public.user_inventory
    FOR DELETE TO authenticated
    USING (public.fn_is_household_member(household_id));

-- consumption_logs (append-only; active HH members view & insert own logs)
CREATE POLICY p_consumption_logs_select ON public.consumption_logs
    FOR SELECT TO authenticated
    USING (public.fn_is_household_member(household_id));

CREATE POLICY p_consumption_logs_insert ON public.consumption_logs
    FOR INSERT TO authenticated
    WITH CHECK (
        public.fn_is_household_member(household_id)
        AND logged_by = (SELECT auth.uid())
    );

COMMIT;
