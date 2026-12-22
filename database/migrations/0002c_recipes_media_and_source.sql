-- =============================================================================
-- FoodWise AI — Migration 0002c: Recipe Media URL & TheMealDB Source Check
-- =============================================================================
-- Purpose:
--   Enable real attributed recipes from TheMealDB API (`source = 'themealdb'`)
--   and persist HTTPS recipe photography (`image_url`) alongside existing
--   provenance columns (`data_source_id`, `source_url`, `license_status`).
--
-- Safety:
--   - Additive nullable column (`image_url text NULL`).
--   - Widens `recipes_source_check` without removing any existing source value.
--   - Idempotent (`ADD COLUMN IF NOT EXISTS`, `DROP CONSTRAINT IF EXISTS`).
-- =============================================================================

BEGIN;

ALTER TABLE public.recipes
    ADD COLUMN IF NOT EXISTS image_url text NULL;

ALTER TABLE public.recipes
    DROP CONSTRAINT IF EXISTS recipes_source_check;

ALTER TABLE public.recipes
    ADD CONSTRAINT recipes_source_check
    CHECK (source IN ('recipenlg', 'egyptian_reviewed', 'food_com', 'themealdb'));

COMMIT;
