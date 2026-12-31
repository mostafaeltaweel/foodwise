-- FoodWise AI — Migration 0003i: foodwise_ops SELECT RLS policies on 7 public catalog tables
-- Why: Migration 0003f granted SELECT on these read-only catalog tables to `foodwise_ops`,
-- and all 7 have RLS enabled with policies only for {anon, authenticated}.
-- Without `foodwise_ops` SELECT policies, joins in `/picker` queue, `find_safe_substitutes`,
-- `/admin` SKU Margin Health, Near-Expiry Action Center, and Waste Logs silently return 0 rows.

BEGIN;

DROP POLICY IF EXISTS p_ops_allergens_select ON public.allergens;
CREATE POLICY p_ops_allergens_select
    ON public.allergens
    FOR SELECT
    TO foodwise_ops
    USING (true);

DROP POLICY IF EXISTS p_ops_ingredients_select ON public.ingredients;
CREATE POLICY p_ops_ingredients_select
    ON public.ingredients
    FOR SELECT
    TO foodwise_ops
    USING (true);

DROP POLICY IF EXISTS p_ops_ingredient_aliases_select ON public.ingredient_aliases;
CREATE POLICY p_ops_ingredient_aliases_select
    ON public.ingredient_aliases
    FOR SELECT
    TO foodwise_ops
    USING (true);

DROP POLICY IF EXISTS p_ops_ingredient_allergens_select ON public.ingredient_allergens;
CREATE POLICY p_ops_ingredient_allergens_select
    ON public.ingredient_allergens
    FOR SELECT
    TO foodwise_ops
    USING (true);

DROP POLICY IF EXISTS p_ops_products_select ON public.products;
CREATE POLICY p_ops_products_select
    ON public.products
    FOR SELECT
    TO foodwise_ops
    USING (true);

DROP POLICY IF EXISTS p_ops_product_allergens_select ON public.product_allergens;
CREATE POLICY p_ops_product_allergens_select
    ON public.product_allergens
    FOR SELECT
    TO foodwise_ops
    USING (true);

DROP POLICY IF EXISTS p_ops_product_ingredient_matches_select ON public.product_ingredient_matches;
CREATE POLICY p_ops_product_ingredient_matches_select
    ON public.product_ingredient_matches
    FOR SELECT
    TO foodwise_ops
    USING (true);

COMMIT;
