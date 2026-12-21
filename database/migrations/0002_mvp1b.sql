-- =============================================================================
-- FoodWise AI — Migration 0002: MVP 1B (Recipes, Hybrid RAG & 5-State Allergens)
-- =============================================================================
-- Target Engine : PostgreSQL 17 + pgvector (Supabase `foodwise-ai`)
-- Contract Ref  : docs/domain_model.md (v1.2) & AGENTS.md
-- Scope (8 new tables + 1 forward FK + 2 pure SQL safety functions):
--   Context 1 (6): ingredient_allergens, product_allergens, product_nutrition,
--                  product_ingredient_matches, recipes (pgvector + FTS),
--                  recipe_ingredients
--   Context 2 (2): user_recipe_interactions, evaluation_results
--   Forward FK   : consumption_logs.recipe_id -> public.recipes(id)
-- Non-goals     : No 0003/0004 tables (meal_plans, shopping_lists, stores,
--                 orders, logistics) are created in this migration.
-- =============================================================================

BEGIN;

-- -----------------------------------------------------------------------------
-- 1. Extensions (install pgvector in `extensions`, never `public`)
-- -----------------------------------------------------------------------------
CREATE SCHEMA IF NOT EXISTS extensions;
CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA extensions;

-- -----------------------------------------------------------------------------
-- 2. Context 1 — Dual-Level Allergens, Nutrition, SKU Matches & Recipes (6 tables)
-- -----------------------------------------------------------------------------

-- 2.1 Ingredient-Level Allergen Declarations
CREATE TABLE public.ingredient_allergens (
    ingredient_id  uuid NOT NULL REFERENCES public.ingredients(id) ON DELETE CASCADE,
    allergen_code  text NOT NULL REFERENCES public.allergens(code) ON DELETE RESTRICT,
    relation_type  text NOT NULL CHECK (relation_type IN ('contains', 'may_contain', 'free_of')),
    data_source_id uuid NULL REFERENCES public.data_sources(id) ON DELETE SET NULL,
    source         text NOT NULL DEFAULT 'manual',
    is_verified    boolean NOT NULL DEFAULT false,
    verified_at    timestamptz NULL,
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (ingredient_id, allergen_code)
);

CREATE INDEX idx_ingredient_allergens_allergen_code
    ON public.ingredient_allergens (allergen_code);
CREATE INDEX idx_ingredient_allergens_data_source_id
    ON public.ingredient_allergens (data_source_id);

CREATE TRIGGER trg_ingredient_allergens_updated_at
    BEFORE UPDATE ON public.ingredient_allergens
    FOR EACH ROW EXECUTE FUNCTION public.fn_set_updated_at();

-- 2.2 Product-Level Allergen Declarations (captures factory cross-contact)
CREATE TABLE public.product_allergens (
    product_id     uuid NOT NULL REFERENCES public.products(id) ON DELETE CASCADE,
    allergen_code  text NOT NULL REFERENCES public.allergens(code) ON DELETE RESTRICT,
    relation_type  text NOT NULL CHECK (relation_type IN ('contains', 'may_contain', 'free_of')),
    data_source_id uuid NULL REFERENCES public.data_sources(id) ON DELETE SET NULL,
    source         text NOT NULL CHECK (source IN ('label_scan', 'off', 'manufacturer', 'admin')),
    is_verified    boolean NOT NULL DEFAULT false,
    verified_at    timestamptz NULL,
    notes          text NULL,
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (product_id, allergen_code)
);

CREATE INDEX idx_product_allergens_allergen_code
    ON public.product_allergens (allergen_code);
CREATE INDEX idx_product_allergens_data_source_id
    ON public.product_allergens (data_source_id);

CREATE TRIGGER trg_product_allergens_updated_at
    BEFORE UPDATE ON public.product_allergens
    FOR EACH ROW EXECUTE FUNCTION public.fn_set_updated_at();

-- 2.3 Product & Ingredient Nutrition (strictly separates raw vs cooked vs as_sold)
CREATE TABLE public.product_nutrition (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    product_id      uuid NULL REFERENCES public.products(id) ON DELETE CASCADE,
    ingredient_id   uuid NULL REFERENCES public.ingredients(id) ON DELETE CASCADE,
    state           text NOT NULL CHECK (state IN ('raw', 'cooked', 'as_sold')),
    calories_100g   NUMERIC(8,2) NULL CHECK (calories_100g IS NULL OR calories_100g >= 0),
    protein_100g    NUMERIC(8,2) NULL CHECK (protein_100g IS NULL OR protein_100g >= 0),
    carbs_100g      NUMERIC(8,2) NULL CHECK (carbs_100g IS NULL OR carbs_100g >= 0),
    fat_100g        NUMERIC(8,2) NULL CHECK (fat_100g IS NULL OR fat_100g >= 0),
    sugar_100g      NUMERIC(8,2) NULL CHECK (sugar_100g IS NULL OR sugar_100g >= 0),
    fiber_100g      NUMERIC(8,2) NULL CHECK (fiber_100g IS NULL OR fiber_100g >= 0),
    sodium_mg_100g  NUMERIC(8,2) NULL CHECK (sodium_mg_100g IS NULL OR sodium_mg_100g >= 0),
    nutri_score     text NULL CHECK (nutri_score IS NULL OR nutri_score IN ('a', 'b', 'c', 'd', 'e')),
    data_source_id  uuid NULL REFERENCES public.data_sources(id) ON DELETE SET NULL,
    source          text NOT NULL CHECK (source IN ('usda_fdc', 'off', 'egypt_hf_audited', 'manual')),
    source_url      text NULL,
    is_estimated    boolean NOT NULL DEFAULT false,
    is_verified     boolean NOT NULL DEFAULT false,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT chk_product_nutrition_target CHECK (
        product_id IS NOT NULL OR ingredient_id IS NOT NULL
    )
);

CREATE UNIQUE INDEX uq_product_nutrition_product_state
    ON public.product_nutrition (product_id, state)
    WHERE product_id IS NOT NULL;

CREATE UNIQUE INDEX uq_product_nutrition_ingredient_state
    ON public.product_nutrition (ingredient_id, state)
    WHERE ingredient_id IS NOT NULL AND product_id IS NULL;

CREATE INDEX idx_product_nutrition_product_id
    ON public.product_nutrition (product_id);
CREATE INDEX idx_product_nutrition_ingredient_id
    ON public.product_nutrition (ingredient_id);
CREATE INDEX idx_product_nutrition_data_source_id
    ON public.product_nutrition (data_source_id);

CREATE TRIGGER trg_product_nutrition_updated_at
    BEFORE UPDATE ON public.product_nutrition
    FOR EACH ROW EXECUTE FUNCTION public.fn_set_updated_at();

-- 2.4 Product-to-Ingredient Canonical Matches (enables Ingredient-to-SKU & substitutions)
CREATE TABLE public.product_ingredient_matches (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    product_id        uuid NOT NULL REFERENCES public.products(id) ON DELETE CASCADE,
    ingredient_id     uuid NOT NULL REFERENCES public.ingredients(id) ON DELETE CASCADE,
    match_confidence  NUMERIC(4,3) NOT NULL CHECK (match_confidence >= 0 AND match_confidence <= 1),
    is_primary        boolean NOT NULL DEFAULT false,
    is_verified       boolean NOT NULL DEFAULT false,
    equivalence_group text NULL,
    created_at        timestamptz NOT NULL DEFAULT now(),
    updated_at        timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_product_ingredient_matches UNIQUE (product_id, ingredient_id)
);

CREATE INDEX idx_product_ingredient_matches_ingredient_id
    ON public.product_ingredient_matches (ingredient_id);

CREATE TRIGGER trg_product_ingredient_matches_updated_at
    BEFORE UPDATE ON public.product_ingredient_matches
    FOR EACH ROW EXECUTE FUNCTION public.fn_set_updated_at();

-- 2.5 Recipes (Hybrid RAG: pgvector HNSW + PostgreSQL simple FTS + source_url citations)
CREATE TABLE public.recipes (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    slug             text NOT NULL UNIQUE,
    title_ar         text NOT NULL,
    title_en         text NULL,
    cuisine          text NOT NULL DEFAULT 'egyptian',
    servings         integer NOT NULL CHECK (servings > 0),
    prep_time_min    integer NULL CHECK (prep_time_min IS NULL OR prep_time_min >= 0),
    cook_time_min    integer NULL CHECK (cook_time_min IS NULL OR cook_time_min >= 0),
    instructions_ar  text NULL,
    instructions_en  text NULL,
    tags             text[] NOT NULL DEFAULT '{}',
    data_source_id   uuid NULL REFERENCES public.data_sources(id) ON DELETE SET NULL,
    source           text NOT NULL CHECK (source IN ('recipenlg', 'egyptian_reviewed', 'food_com')),
    source_url       text NOT NULL,
    license_status   text NOT NULL DEFAULT 'needs_review'
        CHECK (license_status IN ('cleared_commercial', 'research_only', 'needs_review', 'restricted')),
    youtube_query    text NULL,
    fts_vector       tsvector GENERATED ALWAYS AS (
        to_tsvector(
            'simple'::regconfig,
            coalesce(title_ar, '') || ' '
            || coalesce(title_en, '') || ' '
            || coalesce(cuisine, '') || ' '
            || coalesce(instructions_ar, '') || ' '
            || coalesce(instructions_en, '')
        )
    ) STORED,
    embedding        extensions.vector(768) NULL,
    is_verified      boolean NOT NULL DEFAULT false,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX idx_recipes_fts_gin
    ON public.recipes USING gin (fts_vector);
CREATE INDEX idx_recipes_embedding_hnsw
    ON public.recipes USING hnsw (embedding extensions.vector_cosine_ops);
CREATE INDEX idx_recipes_cuisine_verified
    ON public.recipes (cuisine, is_verified);
CREATE INDEX idx_recipes_data_source_id
    ON public.recipes (data_source_id);

CREATE TRIGGER trg_recipes_updated_at
    BEFORE UPDATE ON public.recipes
    FOR EACH ROW EXECUTE FUNCTION public.fn_set_updated_at();

-- 2.6 Structured Recipe Ingredients (linked strictly to canonical `ingredients`)
CREATE TABLE public.recipe_ingredients (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    recipe_id         uuid NOT NULL REFERENCES public.recipes(id) ON DELETE CASCADE,
    ingredient_id     uuid NOT NULL REFERENCES public.ingredients(id) ON DELETE RESTRICT,
    quantity          NUMERIC(10,3) NOT NULL CHECK (quantity > 0),
    unit              text NOT NULL,
    canonical_qty     NUMERIC(10,3) NOT NULL CHECK (canonical_qty > 0),
    canonical_unit    text NOT NULL CHECK (canonical_unit IN ('g', 'ml', 'pcs')),
    preparation_state text NOT NULL DEFAULT 'raw' CHECK (preparation_state IN ('raw', 'cooked')),
    is_optional       boolean NOT NULL DEFAULT false,
    display_note      text NULL,
    created_at        timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX idx_recipe_ingredients_recipe_id
    ON public.recipe_ingredients (recipe_id);
CREATE INDEX idx_recipe_ingredients_ingredient_id
    ON public.recipe_ingredients (ingredient_id);

-- Attach forward FK planned in 0001_mvp1a.sql
ALTER TABLE public.consumption_logs
    ADD CONSTRAINT fk_consumption_logs_recipe_id
    FOREIGN KEY (recipe_id) REFERENCES public.recipes(id) ON DELETE SET NULL;

CREATE INDEX idx_consumption_logs_recipe_id
    ON public.consumption_logs (recipe_id);

-- -----------------------------------------------------------------------------
-- 3. Context 2 — Recipe Interactions & AI Evaluation History (2 tables)
-- -----------------------------------------------------------------------------

-- 3.1 Immutable Household Recipe Interaction Log (feeds MVP content ranking & Phase 2 ML)
CREATE TABLE public.user_recipe_interactions (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    household_id uuid NOT NULL REFERENCES public.households(id) ON DELETE CASCADE,
    user_id      uuid NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
    recipe_id    uuid NOT NULL REFERENCES public.recipes(id) ON DELETE CASCADE,
    event_type   text NOT NULL CHECK (event_type IN ('view', 'save', 'cook', 'skip', 'dislike')),
    context_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX idx_uri_household_created
    ON public.user_recipe_interactions (household_id, created_at DESC);
CREATE INDEX idx_uri_user_id
    ON public.user_recipe_interactions (user_id);
CREATE INDEX idx_uri_recipe_id
    ON public.user_recipe_interactions (recipe_id);

CREATE TRIGGER trg_user_recipe_interactions_append_only
    BEFORE UPDATE OR DELETE ON public.user_recipe_interactions
    FOR EACH ROW EXECUTE FUNCTION public.fn_block_append_only_mutation();

-- 3.2 Automated AI & RAG Evaluation Results (append-only, server/service_role only)
CREATE TABLE public.evaluation_results (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id       text NOT NULL,
    case_id      text NOT NULL,
    category     text NOT NULL,
    passed       boolean NOT NULL,
    latency_ms   integer NULL CHECK (latency_ms IS NULL OR latency_ms >= 0),
    details_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    executed_at  timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX idx_evaluation_results_run_case
    ON public.evaluation_results (run_id, case_id);
CREATE INDEX idx_evaluation_results_executed_at
    ON public.evaluation_results (executed_at DESC);

CREATE TRIGGER trg_evaluation_results_append_only
    BEFORE UPDATE OR DELETE ON public.evaluation_results
    FOR EACH ROW EXECUTE FUNCTION public.fn_block_append_only_mutation();

-- -----------------------------------------------------------------------------
-- 4. Dual-Level 5-State Fail-Closed Allergen Safety Functions (SECURITY INVOKER)
-- -----------------------------------------------------------------------------

-- Pure 5-state dual-level classifier matching docs/domain_model.md Section 9.1:
--   SAFE_VERIFIED | BLOCKED_CONTAINS | BLOCKED_TRACE | UNKNOWN | CONFLICT
CREATE OR REPLACE FUNCTION public.fn_classify_allergen_pair(
    p_ingredient_relation text,
    p_ingredient_verified boolean,
    p_product_relation    text,
    p_product_verified    boolean
)
RETURNS text
LANGUAGE sql
IMMUTABLE
SET search_path = ''
AS $$
    SELECT CASE
        WHEN p_ingredient_relation = 'contains' AND p_ingredient_verified IS TRUE
         AND p_product_relation = 'free_of' AND p_product_verified IS TRUE
            THEN 'CONFLICT'
        WHEN p_ingredient_relation = 'contains' OR p_product_relation = 'contains'
            THEN 'BLOCKED_CONTAINS'
        WHEN p_ingredient_relation = 'may_contain' OR p_product_relation = 'may_contain'
            THEN 'BLOCKED_TRACE'
        WHEN p_ingredient_relation = 'free_of' AND p_ingredient_verified IS TRUE
         AND p_product_relation = 'free_of' AND p_product_verified IS TRUE
            THEN 'SAFE_VERIFIED'
        ELSE 'UNKNOWN'
    END;
$$;

-- Recipe-level fail-closed aggregation across all REQUIRED ingredients (`is_optional = false`)
CREATE OR REPLACE FUNCTION public.fn_evaluate_recipe_allergen(
    p_recipe_id     uuid,
    p_allergen_code text
)
RETURNS text
LANGUAGE sql
STABLE
SET search_path = ''
AS $$
    WITH req AS (
        SELECT
            ia.relation_type,
            ia.is_verified
        FROM public.recipe_ingredients ri
        LEFT JOIN public.ingredient_allergens ia
          ON ia.ingredient_id = ri.ingredient_id
         AND ia.allergen_code = p_allergen_code
        WHERE ri.recipe_id = p_recipe_id
          AND ri.is_optional = false
    )
    SELECT CASE
        WHEN NOT EXISTS (SELECT 1 FROM req) THEN 'UNKNOWN'
        WHEN EXISTS (SELECT 1 FROM req WHERE relation_type = 'contains') THEN 'BLOCKED_CONTAINS'
        WHEN EXISTS (SELECT 1 FROM req WHERE relation_type = 'may_contain') THEN 'BLOCKED_TRACE'
        WHEN BOOL_AND(relation_type = 'free_of' AND is_verified IS TRUE) THEN 'SAFE_VERIFIED'
        ELSE 'UNKNOWN'
    END
    FROM req;
$$;

-- -----------------------------------------------------------------------------
-- 5. Strict Table Privileges & Row-Level Security (ENABLED on ALL 8 New Tables)
-- -----------------------------------------------------------------------------

-- Context 1 catalog tables: read-only for anon & authenticated; server/ETL writes only
REVOKE INSERT, UPDATE, DELETE ON
    public.ingredient_allergens,
    public.product_allergens,
    public.product_nutrition,
    public.product_ingredient_matches,
    public.recipes,
    public.recipe_ingredients
FROM anon, authenticated;

GRANT SELECT ON
    public.ingredient_allergens,
    public.product_allergens,
    public.product_nutrition,
    public.product_ingredient_matches,
    public.recipes,
    public.recipe_ingredients
TO anon, authenticated;

-- Context 2 interactions: authenticated household members read & append only
REVOKE ALL ON public.user_recipe_interactions FROM anon;
REVOKE UPDATE, DELETE ON public.user_recipe_interactions FROM authenticated;
GRANT SELECT, INSERT ON public.user_recipe_interactions TO authenticated;

-- Evaluation results: strictly server/service_role only
REVOKE ALL ON public.evaluation_results FROM anon, authenticated;

-- Enable RLS on all 8 new tables
ALTER TABLE public.ingredient_allergens       ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.product_allergens          ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.product_nutrition          ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.product_ingredient_matches ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.recipes                    ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.recipe_ingredients         ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.user_recipe_interactions   ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.evaluation_results         ENABLE ROW LEVEL SECURITY;

-- Context 1 SELECT policies
CREATE POLICY p_ingredient_allergens_select       ON public.ingredient_allergens       FOR SELECT TO anon, authenticated USING (true);
CREATE POLICY p_product_allergens_select          ON public.product_allergens          FOR SELECT TO anon, authenticated USING (true);
CREATE POLICY p_product_nutrition_select          ON public.product_nutrition          FOR SELECT TO anon, authenticated USING (true);
CREATE POLICY p_product_ingredient_matches_select ON public.product_ingredient_matches FOR SELECT TO anon, authenticated USING (true);
CREATE POLICY p_recipes_select                    ON public.recipes                    FOR SELECT TO anon, authenticated USING (true);
CREATE POLICY p_recipe_ingredients_select         ON public.recipe_ingredients         FOR SELECT TO anon, authenticated USING (true);

-- Context 2 user_recipe_interactions policies (household-isolated, append-only)
CREATE POLICY p_uri_select ON public.user_recipe_interactions
    FOR SELECT TO authenticated
    USING (app_private.fn_is_household_member(household_id));

CREATE POLICY p_uri_insert ON public.user_recipe_interactions
    FOR INSERT TO authenticated
    WITH CHECK (
        app_private.fn_is_household_member(household_id)
        AND user_id = (SELECT auth.uid())
    );

COMMIT;
