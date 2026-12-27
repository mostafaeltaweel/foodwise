-- =============================================================================
-- FoodWise AI — Migration 0003: MVP 1C Commerce, Fulfillment & Customer Planning
-- =============================================================================
-- Target: PostgreSQL 17 (Supabase) | Depends on migrations 0001, 0001b, 0002,
--        0002b and 0002c
-- Scope: household planning, store commerce, picker inventory, payment
--        reconciliation, append-only financial records, safe read views.
-- Excludes: driver dispatch/GPS/PoD, actual delivery cost, driver cash custody,
--           COD-shortage ledger types, delivery damage, daily delivery P&L.
-- No store/admin is seeded here. The first store and founding admin are created
-- by the protected, idempotent backend bootstrap described in the domain model.
-- FastAPI writes to protected commerce tables only inside trusted transactions
-- carrying the verified actor in request.jwt.claims; service-role access alone
-- is not an authorization check. The backend also performs row locks, FEFO and
-- inventory-counter changes, and writes audit records in the same transaction.
-- =============================================================================

BEGIN;

CREATE SCHEMA IF NOT EXISTS app_private;

GRANT USAGE ON SCHEMA app_private TO authenticated;
REVOKE ALL ON FUNCTION app_private.fn_is_household_member(uuid) FROM PUBLIC, anon;
REVOKE ALL ON FUNCTION app_private.fn_is_household_owner(uuid) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION app_private.fn_is_household_member(uuid) TO authenticated;
GRANT EXECUTE ON FUNCTION app_private.fn_is_household_owner(uuid) TO authenticated;

-- FastAPI uses this non-login, non-BYPASSRLS role for narrowly scoped commerce
-- transactions. The server connection must SET LOCAL ROLE foodwise_backend and
-- set the verified caller in request.jwt.claims before invoking commerce code.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'foodwise_backend'
    ) THEN
        CREATE ROLE foodwise_backend
            NOLOGIN NOCREATEDB NOCREATEROLE NOINHERIT;
    END IF;
END;
$$;

ALTER ROLE foodwise_backend
    WITH NOLOGIN NOCREATEDB NOCREATEROLE NOINHERIT;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM pg_catalog.pg_roles
        WHERE rolname = 'foodwise_backend'
          AND (rolsuper OR rolbypassrls OR rolreplication OR rolcanlogin)
    ) THEN
        RAISE EXCEPTION 'foodwise_backend must remain NOLOGIN, NOSUPERUSER, NOREPLICATION, and NOBYPASSRLS';
    END IF;
END;
$$;

-- DATABASE_URL uses the Supabase postgres login. Membership permits only the
-- trusted FastAPI connection to opt into this role with SET LOCAL ROLE.
GRANT foodwise_backend TO postgres;

CREATE OR REPLACE FUNCTION app_private.fn_caller_uid()
RETURNS uuid
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    SELECT auth.uid();
$$;
REVOKE ALL ON FUNCTION app_private.fn_caller_uid() FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION app_private.fn_caller_uid() TO authenticated, foodwise_backend;

-- -----------------------------------------------------------------------------
-- 1. Customer planning (household-scoped)
-- -----------------------------------------------------------------------------

CREATE TABLE public.meal_plans (
    id                              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    household_id                    uuid NOT NULL REFERENCES public.households(id) ON DELETE CASCADE,
    created_by                      uuid NOT NULL REFERENCES public.profiles(id) ON DELETE RESTRICT,
    title                           text NOT NULL CHECK (length(btrim(title)) > 0),
    target_scope                    text NOT NULL DEFAULT 'whole_household'
        CHECK (target_scope IN ('whole_household', 'selected_members')),
    target_member_ids               uuid[] NULL,
    budget_egp                      numeric(12,2) NULL CHECK (budget_egp IS NULL OR budget_egp >= 0),
    household_size                  integer NOT NULL CHECK (household_size > 0),
    start_date                      date NOT NULL,
    end_date                        date NOT NULL,
    estimated_pack_cost_egp         numeric(12,2) NOT NULL DEFAULT 0 CHECK (estimated_pack_cost_egp >= 0),
    estimated_consumption_cost_egp  numeric(12,2) NOT NULL DEFAULT 0 CHECK (estimated_consumption_cost_egp >= 0),
    status                          text NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'active', 'completed', 'archived')),
    created_at                      timestamptz NOT NULL DEFAULT now(),
    updated_at                      timestamptz NOT NULL DEFAULT now(),
    CHECK (end_date >= start_date),
    CHECK (
        (target_scope = 'whole_household' AND target_member_ids IS NULL)
        OR (target_scope = 'selected_members'
            AND target_member_ids IS NOT NULL
            AND cardinality(target_member_ids) > 0)
    )
);

CREATE INDEX idx_meal_plans_household_dates
    ON public.meal_plans (household_id, start_date, end_date);
CREATE INDEX idx_meal_plans_created_by ON public.meal_plans (created_by);
CREATE TRIGGER trg_meal_plans_updated_at
    BEFORE UPDATE ON public.meal_plans
    FOR EACH ROW EXECUTE FUNCTION public.fn_set_updated_at();

CREATE OR REPLACE FUNCTION app_private.fn_validate_meal_plan_targets()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM public.household_memberships hm
        WHERE hm.household_id = NEW.household_id AND hm.user_id = NEW.created_by AND hm.status = 'active'
    ) THEN
        RAISE EXCEPTION 'meal-plan creator must be an active household member';
    END IF;
    IF (SELECT auth.uid()) IS NOT NULL AND NEW.created_by <> (SELECT auth.uid()) THEN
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

CREATE TRIGGER trg_meal_plans_validate_targets
    BEFORE INSERT OR UPDATE ON public.meal_plans
    FOR EACH ROW EXECUTE FUNCTION app_private.fn_validate_meal_plan_targets();

CREATE TABLE public.meal_plan_items (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    meal_plan_id  uuid NOT NULL REFERENCES public.meal_plans(id) ON DELETE CASCADE,
    recipe_id     uuid NOT NULL REFERENCES public.recipes(id) ON DELETE RESTRICT,
    planned_date  date NOT NULL,
    meal_type     text NOT NULL CHECK (meal_type IN ('breakfast', 'lunch', 'dinner', 'snack')),
    servings      integer NOT NULL CHECK (servings > 0),
    is_cooked     boolean NOT NULL DEFAULT false,
    explanation_ar text NULL,
    source_urls   text[] NOT NULL DEFAULT '{}',
    created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX idx_meal_plan_items_plan_date
    ON public.meal_plan_items (meal_plan_id, planned_date);
CREATE INDEX idx_meal_plan_items_recipe_id ON public.meal_plan_items (recipe_id);

CREATE TABLE public.shopping_lists (
    id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    household_id         uuid NOT NULL REFERENCES public.households(id) ON DELETE CASCADE,
    meal_plan_id         uuid NULL REFERENCES public.meal_plans(id) ON DELETE SET NULL,
    title                text NOT NULL CHECK (length(btrim(title)) > 0),
    budget_egp           numeric(12,2) NULL CHECK (budget_egp IS NULL OR budget_egp >= 0),
    total_pack_cost_egp  numeric(12,2) NOT NULL DEFAULT 0 CHECK (total_pack_cost_egp >= 0),
    budget_exceeded     boolean NOT NULL DEFAULT false,
    status               text NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'converted_to_cart', 'archived')),
    created_by           uuid NOT NULL REFERENCES public.profiles(id) ON DELETE RESTRICT,
    created_at           timestamptz NOT NULL DEFAULT now(),
    updated_at           timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX idx_shopping_lists_household_status
    ON public.shopping_lists (household_id, status);
CREATE INDEX idx_shopping_lists_created_by ON public.shopping_lists (created_by);
CREATE INDEX idx_shopping_lists_meal_plan_id
    ON public.shopping_lists (meal_plan_id) WHERE meal_plan_id IS NOT NULL;
CREATE TRIGGER trg_shopping_lists_updated_at
    BEFORE UPDATE ON public.shopping_lists
    FOR EACH ROW EXECUTE FUNCTION public.fn_set_updated_at();

CREATE OR REPLACE FUNCTION app_private.fn_validate_shopping_list()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM public.household_memberships hm
        WHERE hm.household_id = NEW.household_id AND hm.user_id = NEW.created_by AND hm.status = 'active'
    ) THEN
        RAISE EXCEPTION 'shopping-list creator must be an active household member';
    END IF;
    IF (SELECT auth.uid()) IS NOT NULL AND NEW.created_by <> (SELECT auth.uid()) THEN
        RAISE EXCEPTION 'created_by must match the authenticated user';
    END IF;
    IF NEW.meal_plan_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM public.meal_plans mp
        WHERE mp.id = NEW.meal_plan_id AND mp.household_id = NEW.household_id
    ) THEN
        RAISE EXCEPTION 'linked meal plan must belong to the shopping-list household';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_shopping_lists_validate
    BEFORE INSERT OR UPDATE ON public.shopping_lists
    FOR EACH ROW EXECUTE FUNCTION app_private.fn_validate_shopping_list();

CREATE TABLE public.shopping_list_items (
    id                       uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    shopping_list_id         uuid NOT NULL REFERENCES public.shopping_lists(id) ON DELETE CASCADE,
    ingredient_id            uuid NOT NULL REFERENCES public.ingredients(id) ON DELETE RESTRICT,
    required_canonical_qty   numeric(10,3) NOT NULL CHECK (required_canonical_qty > 0),
    available_home_qty       numeric(10,3) NOT NULL DEFAULT 0 CHECK (available_home_qty >= 0),
    missing_canonical_qty    numeric(10,3) GENERATED ALWAYS AS
        (greatest(0::numeric, required_canonical_qty - available_home_qty)) STORED,
    canonical_unit           text NOT NULL CHECK (canonical_unit IN ('g', 'ml', 'pcs')),
    selected_product_id      uuid NULL REFERENCES public.products(id) ON DELETE SET NULL,
    selected_store_offer_id  uuid NULL,
    packs_to_buy             integer NOT NULL DEFAULT 0 CHECK (packs_to_buy >= 0),
    unit_pack_price_egp      numeric(12,2) NOT NULL DEFAULT 0 CHECK (unit_pack_price_egp >= 0),
    line_pack_cost_egp       numeric(12,2) NOT NULL DEFAULT 0 CHECK (line_pack_cost_egp >= 0),
    line_consumption_cost_egp numeric(12,2) NOT NULL DEFAULT 0 CHECK (line_consumption_cost_egp >= 0),
    is_checked               boolean NOT NULL DEFAULT false,
    created_at               timestamptz NOT NULL DEFAULT now(),
    updated_at               timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX idx_shopping_list_items_list_id
    ON public.shopping_list_items (shopping_list_id);
CREATE INDEX idx_shopping_list_items_ingredient_id
    ON public.shopping_list_items (ingredient_id);
CREATE INDEX idx_shopping_list_items_product_id
    ON public.shopping_list_items (selected_product_id) WHERE selected_product_id IS NOT NULL;
CREATE INDEX idx_shopping_list_items_store_offer_id
    ON public.shopping_list_items (selected_store_offer_id) WHERE selected_store_offer_id IS NOT NULL;
CREATE TRIGGER trg_shopping_list_items_updated_at
    BEFORE UPDATE ON public.shopping_list_items
    FOR EACH ROW EXECUTE FUNCTION public.fn_set_updated_at();

-- -----------------------------------------------------------------------------
-- 2. Store tenancy and staff RBAC
-- -----------------------------------------------------------------------------

CREATE TABLE public.stores (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    slug               text NOT NULL UNIQUE CHECK (slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$'),
    name_ar            text NOT NULL CHECK (length(btrim(name_ar)) > 0),
    name_en            text NULL,
    lat                numeric(9,6) NULL CHECK (lat IS NULL OR lat BETWEEN -90 AND 90),
    lng                numeric(9,6) NULL CHECK (lng IS NULL OR lng BETWEEN -180 AND 180),
    delivery_radius_km numeric(5,2) NULL CHECK (delivery_radius_km IS NULL OR delivery_radius_km > 0),
    is_active          boolean NOT NULL DEFAULT true,
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now()
);

CREATE TRIGGER trg_stores_updated_at
    BEFORE UPDATE ON public.stores
    FOR EACH ROW EXECUTE FUNCTION public.fn_set_updated_at();
CREATE TRIGGER trg_stores_no_delete
    BEFORE DELETE ON public.stores
    FOR EACH ROW EXECUTE FUNCTION public.fn_block_append_only_mutation();

CREATE TABLE public.store_settings (
    store_id                       uuid PRIMARY KEY REFERENCES public.stores(id) ON DELETE CASCADE,
    min_margin_pct                 numeric(5,2) NOT NULL DEFAULT 10.00
        CHECK (min_margin_pct BETWEEN 0 AND 100),
    customer_delivery_fee_egp      numeric(12,2) NOT NULL DEFAULT 0 CHECK (customer_delivery_fee_egp >= 0),
    monthly_fixed_overhead_egp     numeric(12,2) NOT NULL DEFAULT 0 CHECK (monthly_fixed_overhead_egp >= 0),
    sla_pick_minutes               integer NOT NULL DEFAULT 10 CHECK (sla_pick_minutes > 0),
    reservation_ttl_minutes        integer NOT NULL DEFAULT 15 CHECK (reservation_ttl_minutes > 0),
    near_expiry_days               integer NOT NULL DEFAULT 3 CHECK (near_expiry_days BETWEEN 0 AND 365),
    updated_at                     timestamptz NOT NULL DEFAULT now()
);

CREATE TRIGGER trg_store_settings_updated_at
    BEFORE UPDATE ON public.store_settings
    FOR EACH ROW EXECUTE FUNCTION public.fn_set_updated_at();

CREATE TABLE public.staff_memberships (
    id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    store_id             uuid NOT NULL REFERENCES public.stores(id) ON DELETE CASCADE,
    user_id              uuid NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
    role_template        text NOT NULL CHECK (role_template IN (
        'store_admin', 'dispatch_manager', 'picker_packer', 'delivery_driver', 'catalog_pricing_manager'
    )),
    permissions_override jsonb NOT NULL DEFAULT '{}'::jsonb,
    is_active            boolean NOT NULL DEFAULT true,
    created_by           uuid NOT NULL REFERENCES public.profiles(id) ON DELETE RESTRICT,
    updated_at           timestamptz NOT NULL DEFAULT now(),
    created_at           timestamptz NOT NULL DEFAULT now(),
    UNIQUE (store_id, user_id),
    UNIQUE (id, store_id),
    CHECK (jsonb_typeof(permissions_override) = 'object')
);

CREATE INDEX idx_staff_memberships_user_active
    ON public.staff_memberships (user_id, store_id) WHERE is_active;
CREATE INDEX idx_staff_memberships_store_role
    ON public.staff_memberships (store_id, role_template) WHERE is_active;
CREATE INDEX idx_staff_memberships_created_by ON public.staff_memberships (created_by);
CREATE TRIGGER trg_staff_memberships_updated_at
    BEFORE UPDATE ON public.staff_memberships
    FOR EACH ROW EXECUTE FUNCTION public.fn_set_updated_at();

CREATE OR REPLACE FUNCTION app_private.fn_role_has_store_permission(
    p_role text,
    p_override jsonb,
    p_permission text
)
RETURNS boolean
LANGUAGE sql
IMMUTABLE
SET search_path = ''
AS $$
    SELECT CASE
        WHEN p_permission NOT IN (
            'can_view_costs', 'can_edit_prices', 'can_manage_staff', 'can_cancel_orders', 'can_settle_cash'
        ) THEN false
        WHEN p_override ? p_permission AND jsonb_typeof(p_override -> p_permission) = 'boolean'
            THEN (p_override ->> p_permission)::boolean
        WHEN p_role = 'store_admin' THEN true
        WHEN p_role = 'dispatch_manager'
            THEN p_permission IN ('can_cancel_orders', 'can_settle_cash')
        WHEN p_role = 'catalog_pricing_manager'
            THEN p_permission IN ('can_view_costs', 'can_edit_prices')
        ELSE false
    END;
$$;

CREATE OR REPLACE FUNCTION app_private.fn_user_has_store_permission(
    p_store_id uuid,
    p_user_id uuid,
    p_permission text
)
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    SELECT EXISTS (
        SELECT 1
        FROM public.staff_memberships sm
        WHERE sm.store_id = p_store_id
          AND sm.user_id = p_user_id
          AND sm.is_active
          AND app_private.fn_role_has_store_permission(sm.role_template, sm.permissions_override, p_permission)
    );
$$;

CREATE OR REPLACE FUNCTION app_private.fn_user_has_store_role(
    p_store_id uuid,
    p_user_id uuid,
    p_role text
)
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    SELECT EXISTS (
        SELECT 1 FROM public.staff_memberships sm
        WHERE sm.store_id = p_store_id AND sm.user_id = p_user_id
          AND sm.role_template = p_role AND sm.is_active
    );
$$;

CREATE OR REPLACE FUNCTION app_private.fn_has_store_role(p_store_id uuid, p_role text)
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    SELECT app_private.fn_user_has_store_role(p_store_id, (SELECT auth.uid()), p_role);
$$;

CREATE OR REPLACE FUNCTION app_private.fn_has_store_permission(p_store_id uuid, p_permission text)
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    SELECT app_private.fn_user_has_store_permission(p_store_id, (SELECT auth.uid()), p_permission);
$$;

CREATE OR REPLACE FUNCTION app_private.fn_guard_staff_membership()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_actor_id uuid := (SELECT auth.uid());
    v_bootstrap boolean := current_setting('app.staff_bootstrap', true) = 'on';
    v_permission text;
    v_bootstrap_allowed boolean := false;
BEGIN
    IF TG_OP <> 'DELETE' THEN
        IF jsonb_typeof(NEW.permissions_override) <> 'object'
           OR EXISTS (
                SELECT 1
                FROM jsonb_each(NEW.permissions_override) item
                WHERE item.key NOT IN (
                    'can_view_costs', 'can_edit_prices', 'can_manage_staff', 'can_cancel_orders', 'can_settle_cash'
                ) OR jsonb_typeof(item.value) <> 'boolean'
           ) THEN
            RAISE EXCEPTION 'permissions_override contains an unknown key or non-boolean value';
        END IF;
    END IF;

    IF TG_OP = 'INSERT' AND v_bootstrap AND v_actor_id IS NULL
       AND current_user NOT IN ('anon', 'authenticated')
       AND NEW.role_template = 'store_admin'
       AND NEW.created_by = NEW.user_id
       AND NOT EXISTS (
            SELECT 1 FROM public.staff_memberships sm WHERE sm.store_id = NEW.store_id AND sm.is_active
       ) THEN
        v_bootstrap_allowed := true;
    END IF;

    IF NOT v_bootstrap_allowed THEN
        IF v_actor_id IS NULL OR NOT app_private.fn_user_has_store_permission(
            CASE WHEN TG_OP = 'DELETE' THEN OLD.store_id ELSE NEW.store_id END,
            v_actor_id,
            'can_manage_staff'
        ) THEN
            RAISE EXCEPTION 'actor lacks can_manage_staff for this store';
        END IF;

        IF TG_OP <> 'DELETE' THEN
            IF NEW.created_by <> v_actor_id AND TG_OP = 'INSERT' THEN
                RAISE EXCEPTION 'created_by must identify the authenticated staff actor';
            END IF;
            FOREACH v_permission IN ARRAY ARRAY[
                'can_view_costs', 'can_edit_prices', 'can_manage_staff', 'can_cancel_orders', 'can_settle_cash'
            ] LOOP
                IF app_private.fn_role_has_store_permission(
                       NEW.role_template, NEW.permissions_override, v_permission
                   ) AND NOT app_private.fn_user_has_store_permission(
                       NEW.store_id, v_actor_id, v_permission
                   ) THEN
                    RAISE EXCEPTION 'staff change would grant permission % above actor authority', v_permission;
                END IF;
            END LOOP;
        END IF;
    END IF;

    IF TG_OP = 'DELETE' AND OLD.is_active AND OLD.role_template = 'store_admin'
       AND (SELECT count(*) FROM public.staff_memberships sm
            WHERE sm.store_id = OLD.store_id AND sm.is_active AND sm.role_template = 'store_admin') <= 1 THEN
        RAISE EXCEPTION 'cannot remove or demote the last active store administrator';
    ELSIF TG_OP = 'UPDATE' AND OLD.is_active AND OLD.role_template = 'store_admin'
       AND (NOT NEW.is_active OR NEW.role_template <> 'store_admin')
       AND (SELECT count(*) FROM public.staff_memberships sm
            WHERE sm.store_id = OLD.store_id AND sm.is_active AND sm.role_template = 'store_admin') <= 1 THEN
        RAISE EXCEPTION 'cannot remove or demote the last active store administrator';
    END IF;

    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_staff_memberships_guard
    BEFORE INSERT OR UPDATE OR DELETE ON public.staff_memberships
    FOR EACH ROW EXECUTE FUNCTION app_private.fn_guard_staff_membership();
CREATE TRIGGER trg_staff_memberships_no_delete
    BEFORE DELETE ON public.staff_memberships
    FOR EACH ROW EXECUTE FUNCTION public.fn_block_append_only_mutation();

-- -----------------------------------------------------------------------------
-- 3. Store offers and inventory batches
-- -----------------------------------------------------------------------------

CREATE TABLE public.store_offers (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    store_id        uuid NOT NULL REFERENCES public.stores(id) ON DELETE CASCADE,
    product_id      uuid NOT NULL REFERENCES public.products(id) ON DELETE RESTRICT,
    price_egp       numeric(12,2) NOT NULL CHECK (price_egp > 0),
    cost_price_egp  numeric(12,2) NOT NULL CHECK (cost_price_egp > 0),
    on_hand_qty     integer NOT NULL DEFAULT 0 CHECK (on_hand_qty >= 0),
    reserved_qty    integer NOT NULL DEFAULT 0 CHECK (reserved_qty >= 0 AND reserved_qty <= on_hand_qty),
    available_qty   integer GENERATED ALWAYS AS (on_hand_qty - reserved_qty) STORED,
    min_margin_pct  numeric(5,2) NULL CHECK (min_margin_pct IS NULL OR min_margin_pct BETWEEN 0 AND 100),
    markdown_pct    numeric(5,2) NOT NULL DEFAULT 0 CHECK (markdown_pct BETWEEN 0 AND 100),
    is_active       boolean NOT NULL DEFAULT true,
    last_updated    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (store_id, product_id),
    UNIQUE (id, store_id)
);

CREATE INDEX idx_store_offers_store_active
    ON public.store_offers (store_id, product_id) WHERE is_active;
CREATE INDEX idx_store_offers_product_id ON public.store_offers (product_id);

CREATE OR REPLACE FUNCTION app_private.fn_touch_store_offer()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
    NEW.last_updated := now();
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_store_offers_touch
    BEFORE UPDATE ON public.store_offers
    FOR EACH ROW EXECUTE FUNCTION app_private.fn_touch_store_offer();
CREATE TRIGGER trg_store_offers_no_delete
    BEFORE DELETE ON public.store_offers
    FOR EACH ROW EXECUTE FUNCTION public.fn_block_append_only_mutation();

ALTER TABLE public.shopping_list_items
    ADD CONSTRAINT fk_shopping_list_items_selected_offer
    FOREIGN KEY (selected_store_offer_id) REFERENCES public.store_offers(id) ON DELETE SET NULL;

CREATE TABLE public.store_inventory_batches (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    store_id            uuid NOT NULL REFERENCES public.stores(id) ON DELETE CASCADE,
    store_offer_id      uuid NOT NULL,
    lot_code            text NULL,
    on_hand_qty         integer NOT NULL CHECK (on_hand_qty >= 0),
    expires_at          date NULL,
    verification_status text NOT NULL DEFAULT 'unverified'
        CHECK (verification_status IN ('verified', 'unverified')),
    unit_cost_egp       numeric(12,2) NOT NULL CHECK (unit_cost_egp > 0),
    received_at         timestamptz NOT NULL DEFAULT now(),
    created_at          timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (store_offer_id, store_id)
        REFERENCES public.store_offers(id, store_id) ON DELETE RESTRICT,
    UNIQUE (id, store_id, store_offer_id)
);

CREATE INDEX idx_store_inventory_batches_offer_expiry
    ON public.store_inventory_batches (store_offer_id, expires_at, received_at)
    WHERE verification_status = 'verified' AND expires_at IS NOT NULL AND on_hand_qty > 0;
CREATE INDEX idx_store_inventory_batches_store_id ON public.store_inventory_batches (store_id);
CREATE TRIGGER trg_store_inventory_batches_no_delete
    BEFORE DELETE ON public.store_inventory_batches
    FOR EACH ROW EXECUTE FUNCTION public.fn_block_append_only_mutation();

-- -----------------------------------------------------------------------------
-- 4. Offers, addresses, carts and core orders
-- -----------------------------------------------------------------------------

CREATE TABLE public.offers (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    store_id          uuid NOT NULL REFERENCES public.stores(id) ON DELETE CASCADE,
    target_user_id    uuid NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
    customer_segment  text NULL CHECK (customer_segment IS NULL OR customer_segment IN (
        'new', 'vip', 'occasional', 'at_risk'
    )),
    store_offer_id    uuid NULL,
    discount_type     text NOT NULL CHECK (discount_type IN ('percent', 'fixed')),
    discount_value    numeric(12,2) NOT NULL CHECK (discount_value > 0),
    min_order_egp     numeric(12,2) NOT NULL DEFAULT 0 CHECK (min_order_egp >= 0),
    valid_from        timestamptz NOT NULL,
    valid_until       timestamptz NOT NULL,
    is_active         boolean NOT NULL DEFAULT true,
    created_by        uuid NOT NULL REFERENCES public.profiles(id) ON DELETE RESTRICT,
    created_at        timestamptz NOT NULL DEFAULT now(),
    CHECK (valid_until > valid_from),
    CHECK (discount_type <> 'percent' OR discount_value <= 100),
    CHECK (target_user_id IS NOT NULL OR customer_segment IS NOT NULL),
    FOREIGN KEY (store_offer_id, store_id)
        REFERENCES public.store_offers(id, store_id) ON DELETE CASCADE
);

CREATE INDEX idx_offers_store_active_dates
    ON public.offers (store_id, valid_from, valid_until) WHERE is_active;
CREATE INDEX idx_offers_target_user ON public.offers (target_user_id) WHERE target_user_id IS NOT NULL;
CREATE INDEX idx_offers_customer_segment ON public.offers (customer_segment) WHERE customer_segment IS NOT NULL;
CREATE INDEX idx_offers_store_offer_id ON public.offers (store_offer_id) WHERE store_offer_id IS NOT NULL;
CREATE INDEX idx_offers_created_by ON public.offers (created_by);
CREATE TRIGGER trg_offers_no_delete
    BEFORE DELETE ON public.offers
    FOR EACH ROW EXECUTE FUNCTION public.fn_block_append_only_mutation();

CREATE TABLE public.customer_addresses (
    id                       uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    household_id             uuid NOT NULL REFERENCES public.households(id) ON DELETE CASCADE,
    user_id                  uuid NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
    label                    text NOT NULL DEFAULT 'home',
    district                 text NOT NULL CHECK (length(btrim(district)) > 0),
    street                   text NOT NULL CHECK (length(btrim(street)) > 0),
    building                 text NOT NULL CHECK (length(btrim(building)) > 0),
    floor                    text NULL,
    apartment                text NULL,
    landmark                 text NULL,
    phone                    text NOT NULL CHECK (length(btrim(phone)) > 0),
    lat                      numeric(9,6) NOT NULL CHECK (lat BETWEEN -90 AND 90),
    lng                      numeric(9,6) NOT NULL CHECK (lng BETWEEN -180 AND 180),
    is_default               boolean NOT NULL DEFAULT false,
    is_shared_with_household boolean NOT NULL DEFAULT false,
    created_at               timestamptz NOT NULL DEFAULT now(),
    updated_at               timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX idx_customer_addresses_household_user
    ON public.customer_addresses (household_id, user_id);
CREATE UNIQUE INDEX uq_customer_addresses_user_default
    ON public.customer_addresses (household_id, user_id) WHERE is_default;
CREATE TRIGGER trg_customer_addresses_updated_at
    BEFORE UPDATE ON public.customer_addresses
    FOR EACH ROW EXECUTE FUNCTION public.fn_set_updated_at();

CREATE OR REPLACE FUNCTION app_private.fn_validate_customer_address()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM public.household_memberships hm
        WHERE hm.household_id = NEW.household_id AND hm.user_id = NEW.user_id AND hm.status = 'active'
    ) THEN
        RAISE EXCEPTION 'address user must be an active member of its household';
    END IF;
    IF (SELECT auth.uid()) IS NOT NULL AND NEW.user_id <> (SELECT auth.uid()) THEN
        RAISE EXCEPTION 'a user may only create or update their own address';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_customer_addresses_validate
    BEFORE INSERT OR UPDATE ON public.customer_addresses
    FOR EACH ROW EXECUTE FUNCTION app_private.fn_validate_customer_address();

CREATE TABLE public.carts (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    household_id uuid NOT NULL REFERENCES public.households(id) ON DELETE CASCADE,
    store_id     uuid NOT NULL REFERENCES public.stores(id) ON DELETE RESTRICT,
    user_id      uuid NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
    status       text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'checked_out', 'abandoned')),
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX uq_open_cart_per_user_store
    ON public.carts (household_id, user_id, store_id) WHERE status = 'open';
CREATE INDEX idx_carts_household_status ON public.carts (household_id, status);
CREATE TRIGGER trg_carts_updated_at
    BEFORE UPDATE ON public.carts
    FOR EACH ROW EXECUTE FUNCTION public.fn_set_updated_at();

CREATE OR REPLACE FUNCTION app_private.fn_validate_cart()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM public.household_memberships hm
        WHERE hm.household_id = NEW.household_id AND hm.user_id = NEW.user_id AND hm.status = 'active'
    ) THEN
        RAISE EXCEPTION 'cart user must be an active member of its household';
    END IF;
    IF (SELECT auth.uid()) IS NOT NULL AND NEW.user_id <> (SELECT auth.uid()) THEN
        RAISE EXCEPTION 'cart user must match the authenticated user';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM public.stores st WHERE st.id = NEW.store_id AND st.is_active) THEN
        RAISE EXCEPTION 'cart store must be active';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_carts_validate
    BEFORE INSERT OR UPDATE ON public.carts
    FOR EACH ROW EXECUTE FUNCTION app_private.fn_validate_cart();

CREATE TABLE public.cart_items (
    id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cart_id               uuid NOT NULL REFERENCES public.carts(id) ON DELETE CASCADE,
    store_offer_id        uuid NOT NULL REFERENCES public.store_offers(id) ON DELETE RESTRICT,
    qty                   integer NOT NULL CHECK (qty > 0),
    unit_price_preview_egp numeric(12,2) NOT NULL CHECK (unit_price_preview_egp > 0),
    created_at            timestamptz NOT NULL DEFAULT now(),
    updated_at            timestamptz NOT NULL DEFAULT now(),
    UNIQUE (cart_id, store_offer_id)
);

CREATE INDEX idx_cart_items_store_offer_id ON public.cart_items (store_offer_id);
CREATE TRIGGER trg_cart_items_updated_at
    BEFORE UPDATE ON public.cart_items
    FOR EACH ROW EXECUTE FUNCTION public.fn_set_updated_at();

CREATE OR REPLACE FUNCTION app_private.fn_validate_cart_item_offer()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM public.carts c
        JOIN public.store_offers so ON so.id = NEW.store_offer_id AND so.store_id = c.store_id
        WHERE c.id = NEW.cart_id AND c.status = 'open' AND so.is_active
    ) THEN
        RAISE EXCEPTION 'cart item offer must be active and belong to the cart store';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_cart_items_validate_offer
    BEFORE INSERT OR UPDATE ON public.cart_items
    FOR EACH ROW EXECUTE FUNCTION app_private.fn_validate_cart_item_offer();

CREATE TABLE public.orders (
    id                       uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cart_id                  uuid NOT NULL UNIQUE REFERENCES public.carts(id) ON DELETE RESTRICT,
    order_number             text NOT NULL UNIQUE,
    store_id                 uuid NOT NULL REFERENCES public.stores(id) ON DELETE RESTRICT,
    household_id             uuid NOT NULL REFERENCES public.households(id) ON DELETE RESTRICT,
    customer_id              uuid NOT NULL REFERENCES public.profiles(id) ON DELETE RESTRICT,
    address_snapshot_json    jsonb NOT NULL CHECK (jsonb_typeof(address_snapshot_json) = 'object'),
    status                   text NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'confirmed', 'picking', 'packed', 'cancelled')),
    payment_method           text NOT NULL CHECK (payment_method IN ('cod', 'instapay', 'wallet')),
    gross_sales_egp          numeric(12,2) NOT NULL CHECK (gross_sales_egp >= 0),
    order_discount_egp       numeric(12,2) NOT NULL DEFAULT 0 CHECK (order_discount_egp >= 0),
    customer_delivery_fee_egp numeric(12,2) NOT NULL DEFAULT 0 CHECK (customer_delivery_fee_egp >= 0),
    payable_total_egp        numeric(12,2) NOT NULL CHECK (payable_total_egp >= 0),
    confirmed_at             timestamptz NULL,
    picking_started_at       timestamptz NULL,
    packed_at                timestamptz NULL,
    created_at               timestamptz NOT NULL DEFAULT now(),
    UNIQUE (id, store_id),
    CHECK (order_discount_egp <= gross_sales_egp)
);

COMMENT ON COLUMN public.orders.order_discount_egp IS
    'Order-level discount only. Item discounts are snapshotted on order_items; FastAPI validates the combined payable total using Decimal.';
COMMENT ON COLUMN public.orders.payable_total_egp IS
    'Immutable checkout total after order and item discounts plus the customer delivery fee.';

CREATE INDEX idx_orders_household_created ON public.orders (household_id, created_at DESC);
CREATE INDEX idx_orders_store_status_created ON public.orders (store_id, status, created_at DESC);
CREATE INDEX idx_orders_customer_created ON public.orders (customer_id, created_at DESC);
CREATE TRIGGER trg_orders_no_delete
    BEFORE DELETE ON public.orders
    FOR EACH ROW EXECUTE FUNCTION public.fn_block_append_only_mutation();

CREATE TABLE public.order_items (
    id                         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    order_id                   uuid NOT NULL REFERENCES public.orders(id) ON DELETE RESTRICT,
    store_offer_id             uuid NOT NULL REFERENCES public.store_offers(id) ON DELETE RESTRICT,
    product_id                 uuid NOT NULL REFERENCES public.products(id) ON DELETE RESTRICT,
    qty                        integer NOT NULL CHECK (qty > 0),
    picked_qty                 integer NOT NULL DEFAULT 0 CHECK (picked_qty >= 0 AND picked_qty <= qty),
    unit_price_egp             numeric(12,2) NOT NULL CHECK (unit_price_egp > 0),
    item_discount_egp          numeric(12,2) NOT NULL DEFAULT 0 CHECK (item_discount_egp >= 0),
    unit_cost_egp              numeric(12,2) NOT NULL CHECK (unit_cost_egp > 0),
    substitution_status        text NOT NULL DEFAULT 'none'
        CHECK (substitution_status IN ('none', 'proposed', 'approved', 'rejected', 'replaced')),
    substituted_from_product_id uuid NULL REFERENCES public.products(id) ON DELETE RESTRICT,
    substitution_approved_by   uuid NULL REFERENCES public.profiles(id) ON DELETE SET NULL,
    substitution_approved_at   timestamptz NULL,
    created_at                 timestamptz NOT NULL DEFAULT now(),
    CHECK (item_discount_egp <= qty * unit_price_egp),
    UNIQUE (id, order_id),
    UNIQUE (id, order_id, store_offer_id)
);

COMMENT ON COLUMN public.order_items.unit_cost_egp IS
    'Backend may finalize the immutable batch-based cost during picking; the value is frozen when the order reaches packed.';

CREATE INDEX idx_order_items_order_id ON public.order_items (order_id);
CREATE INDEX idx_order_items_store_offer_id ON public.order_items (store_offer_id);
CREATE INDEX idx_order_items_product_id ON public.order_items (product_id);
CREATE INDEX idx_order_items_substituted_from_product
    ON public.order_items (substituted_from_product_id) WHERE substituted_from_product_id IS NOT NULL;

CREATE OR REPLACE FUNCTION app_private.fn_guard_order_mutation()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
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
    IF NEW.status = OLD.status AND NEW IS DISTINCT FROM OLD THEN
        RAISE EXCEPTION 'order fields may only change during a valid state transition';
    END IF;

    IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
        (OLD.status = 'pending' AND NEW.status IN ('confirmed', 'cancelled'))
        OR (OLD.status = 'confirmed' AND NEW.status IN ('picking', 'cancelled'))
        OR (OLD.status = 'picking' AND NEW.status IN ('packed', 'cancelled'))
    ) THEN
        RAISE EXCEPTION 'invalid order state transition: % -> %', OLD.status, NEW.status;
    END IF;

    IF NEW.status IS DISTINCT FROM OLD.status THEN
        IF NEW.status = 'confirmed' AND NEW.payment_method = 'cod' AND v_actor <> OLD.customer_id THEN
            RAISE EXCEPTION 'COD checkout confirmation must be initiated by the order customer';
        ELSIF NEW.status = 'confirmed' AND NEW.payment_method <> 'cod'
              AND NOT app_private.fn_user_has_store_role(OLD.store_id, v_actor, 'store_admin') THEN
            RAISE EXCEPTION 'prepaid order confirmation requires a store administrator';
        ELSIF NEW.status IN ('picking', 'packed') AND NOT (
            app_private.fn_user_has_store_role(OLD.store_id, v_actor, 'picker_packer')
            OR app_private.fn_user_has_store_role(OLD.store_id, v_actor, 'store_admin')
        ) THEN
            RAISE EXCEPTION 'picking and packing require an active picker or store administrator';
        ELSIF NEW.status = 'cancelled' AND NOT (
            (v_actor = OLD.customer_id AND OLD.status IN ('pending', 'confirmed'))
            OR app_private.fn_user_has_store_permission(OLD.store_id, v_actor, 'can_cancel_orders')
        ) THEN
            RAISE EXCEPTION 'order cancellation requires the customer before picking or can_cancel_orders';
        END IF;
    END IF;

    IF NEW.status = 'confirmed' AND OLD.status <> 'confirmed' THEN
        IF NEW.payment_method = 'cod' THEN
            NULL; -- COD is confirmed at order creation; collection is reconciled separately.
        ELSE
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
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_orders_guard
    BEFORE INSERT OR UPDATE ON public.orders
    FOR EACH ROW EXECUTE FUNCTION app_private.fn_guard_order_mutation();

CREATE OR REPLACE FUNCTION app_private.fn_guard_order_item_mutation()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_order_status text;
    v_order_id uuid;
    v_order_customer uuid;
    v_order_store uuid;
    v_actor uuid := (SELECT auth.uid());
BEGIN
    IF v_actor IS NULL THEN
        RAISE EXCEPTION 'order-item mutation requires a verified actor context';
    END IF;
    IF TG_OP = 'DELETE' THEN
        v_order_id := OLD.order_id;
    ELSE
        v_order_id := NEW.order_id;
    END IF;
    SELECT o.status, o.customer_id, o.store_id
    INTO v_order_status, v_order_customer, v_order_store
    FROM public.orders o WHERE o.id = v_order_id;
    IF TG_OP <> 'DELETE' AND NOT EXISTS (
        SELECT 1
        FROM public.orders o
        JOIN public.store_offers so
          ON so.id = NEW.store_offer_id AND so.store_id = o.store_id AND so.product_id = NEW.product_id
        WHERE o.id = NEW.order_id
    ) THEN
        RAISE EXCEPTION 'order item product and offer must belong to the order store';
    END IF;
    IF TG_OP = 'DELETE' THEN
        IF v_order_status <> 'pending' OR v_actor <> v_order_customer THEN
            RAISE EXCEPTION 'order items cannot be deleted after order confirmation';
        END IF;
        RETURN OLD;
    END IF;
    IF v_order_status IN ('packed', 'cancelled') THEN
        RAISE EXCEPTION 'order items are frozen after packing or cancellation';
    END IF;
    IF v_order_status = 'pending' AND v_actor <> v_order_customer THEN
        RAISE EXCEPTION 'only the order customer may edit pending order items';
    END IF;
    IF v_order_status = 'confirmed' THEN
        RAISE EXCEPTION 'confirmed order items cannot be edited before picking';
    END IF;
    IF v_order_status = 'picking' AND NOT (
        v_actor = v_order_customer
        OR app_private.fn_user_has_store_role(v_order_store, v_actor, 'picker_packer')
        OR app_private.fn_user_has_store_role(v_order_store, v_actor, 'store_admin')
    ) THEN
        RAISE EXCEPTION 'picking item changes require the customer or an active picker';
    END IF;
    IF TG_OP = 'INSERT' AND v_order_status = 'confirmed' THEN
        RAISE EXCEPTION 'new order items may only be added while pending or during picking substitution';
    END IF;
    IF TG_OP = 'INSERT' AND v_order_status = 'picking' AND NOT (
        app_private.fn_user_has_store_role(v_order_store, v_actor, 'picker_packer')
        OR app_private.fn_user_has_store_role(v_order_store, v_actor, 'store_admin')
    ) THEN
        RAISE EXCEPTION 'only an active picker may append a substitution item';
    END IF;
    IF TG_OP = 'UPDATE' AND NEW.picked_qty IS DISTINCT FROM OLD.picked_qty AND v_order_status <> 'picking' THEN
        RAISE EXCEPTION 'picked quantity can only change while an order is being picked';
    END IF;
    IF TG_OP = 'UPDATE' AND NEW.picked_qty IS DISTINCT FROM OLD.picked_qty AND NOT (
        app_private.fn_user_has_store_role(v_order_store, v_actor, 'picker_packer')
        OR app_private.fn_user_has_store_role(v_order_store, v_actor, 'store_admin')
    ) THEN
        RAISE EXCEPTION 'only an active picker may change picked quantity';
    END IF;
    IF TG_OP = 'UPDATE' AND v_order_status <> 'pending' AND (
        NEW.order_id IS DISTINCT FROM OLD.order_id
        OR NEW.store_offer_id IS DISTINCT FROM OLD.store_offer_id
        OR NEW.product_id IS DISTINCT FROM OLD.product_id
        OR NEW.qty IS DISTINCT FROM OLD.qty
        OR NEW.unit_price_egp IS DISTINCT FROM OLD.unit_price_egp
        OR NEW.item_discount_egp IS DISTINCT FROM OLD.item_discount_egp
    ) THEN
        RAISE EXCEPTION 'order item price and product snapshots cannot be edited after confirmation';
    END IF;
    IF TG_OP = 'UPDATE' AND NEW.unit_cost_egp IS DISTINCT FROM OLD.unit_cost_egp AND (
        v_order_status <> 'picking'
        OR NOT (
            app_private.fn_user_has_store_role(v_order_store, v_actor, 'picker_packer')
            OR app_private.fn_user_has_store_role(v_order_store, v_actor, 'store_admin')
        )
    ) THEN
        RAISE EXCEPTION 'batch-based unit cost may only be finalized by a picker before packing';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_order_items_guard
    BEFORE INSERT OR UPDATE OR DELETE ON public.order_items
    FOR EACH ROW EXECUTE FUNCTION app_private.fn_guard_order_item_mutation();

-- -----------------------------------------------------------------------------
-- 5. Provisional holds, FEFO allocations and store waste
-- -----------------------------------------------------------------------------

CREATE TABLE public.inventory_reservations (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    store_id       uuid NOT NULL,
    store_offer_id uuid NOT NULL,
    order_id       uuid NOT NULL,
    order_item_id  uuid NOT NULL,
    qty            integer NOT NULL CHECK (qty > 0),
    status         text NOT NULL DEFAULT 'reserved'
        CHECK (status IN ('reserved', 'committed', 'released', 'expired')),
    expires_at     timestamptz NULL,
    created_at     timestamptz NOT NULL DEFAULT now(),
    resolved_at    timestamptz NULL,
    FOREIGN KEY (store_offer_id, store_id)
        REFERENCES public.store_offers(id, store_id) ON DELETE RESTRICT,
    FOREIGN KEY (order_id, store_id)
        REFERENCES public.orders(id, store_id) ON DELETE RESTRICT,
    FOREIGN KEY (order_item_id, order_id, store_offer_id)
        REFERENCES public.order_items(id, order_id, store_offer_id) ON DELETE RESTRICT,
    UNIQUE (id, order_item_id, order_id, store_id, store_offer_id),
    CHECK ((status = 'reserved' AND resolved_at IS NULL)
        OR (status <> 'reserved' AND resolved_at IS NOT NULL))
);

CREATE UNIQUE INDEX uq_one_live_reservation_per_order_item
    ON public.inventory_reservations (order_item_id) WHERE status = 'reserved';
CREATE INDEX idx_inventory_reservations_store_status_expiry
    ON public.inventory_reservations (store_id, status, expires_at);
CREATE INDEX idx_inventory_reservations_order_id ON public.inventory_reservations (order_id);
CREATE INDEX idx_inventory_reservations_order_item ON public.inventory_reservations (order_item_id);
CREATE INDEX idx_inventory_reservations_store_offer
    ON public.inventory_reservations (store_id, store_offer_id);
CREATE INDEX idx_inventory_reservations_offer_status
    ON public.inventory_reservations (store_offer_id, status);
CREATE TRIGGER trg_inventory_reservations_no_delete
    BEFORE DELETE ON public.inventory_reservations
    FOR EACH ROW EXECUTE FUNCTION public.fn_block_append_only_mutation();

CREATE OR REPLACE FUNCTION app_private.fn_guard_inventory_reservation()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_payment_method text;
    v_ttl integer;
    v_order_status text;
    v_order_customer uuid;
    v_actor uuid := (SELECT auth.uid());
BEGIN
    IF v_actor IS NULL THEN
        RAISE EXCEPTION 'reservation mutation requires a verified actor context';
    END IF;
    IF TG_OP = 'INSERT' THEN
        SELECT o.payment_method, o.status, o.customer_id
        INTO v_payment_method, v_order_status, v_order_customer
        FROM public.orders o WHERE o.id = NEW.order_id AND o.store_id = NEW.store_id;
        IF NOT FOUND THEN RAISE EXCEPTION 'reservation order/store mismatch'; END IF;
        IF v_order_status = 'pending' AND v_actor <> v_order_customer THEN
            RAISE EXCEPTION 'checkout reservation must be created by the order customer';
        ELSIF v_order_status = 'picking' AND NOT (
            app_private.fn_user_has_store_role(NEW.store_id, v_actor, 'picker_packer')
            OR app_private.fn_user_has_store_role(NEW.store_id, v_actor, 'store_admin')
        ) THEN
            RAISE EXCEPTION 'substitution reservation requires an active picker';
        ELSIF v_order_status NOT IN ('pending', 'picking') THEN
            RAISE EXCEPTION 'reservation can only be created at checkout or during picking';
        END IF;
        NEW.status := 'reserved';
        NEW.resolved_at := NULL;
        IF v_payment_method = 'cod' THEN
            NEW.expires_at := NULL;
        ELSE
            SELECT ss.reservation_ttl_minutes INTO v_ttl
            FROM public.store_settings ss WHERE ss.store_id = NEW.store_id;
            NEW.expires_at := NEW.created_at + make_interval(mins => coalesce(v_ttl, 15));
        END IF;
        RETURN NEW;
    END IF;
    IF OLD.status <> 'reserved' OR NEW.status NOT IN ('committed', 'released', 'expired') THEN
        RAISE EXCEPTION 'reservation must make one transition from reserved to a terminal state';
    END IF;
    SELECT o.status, o.customer_id INTO v_order_status, v_order_customer
    FROM public.orders o WHERE o.id = OLD.order_id AND o.store_id = OLD.store_id;
    IF NEW.status = 'committed' AND v_order_status <> 'picking' THEN
        RAISE EXCEPTION 'reservation can only be committed while its order is being picked';
    END IF;
    IF NEW.status = 'committed' AND NOT (
        app_private.fn_user_has_store_role(OLD.store_id, v_actor, 'picker_packer')
        OR app_private.fn_user_has_store_role(OLD.store_id, v_actor, 'store_admin')
    ) THEN
        RAISE EXCEPTION 'reservation commit requires an active picker';
    END IF;
    IF NEW.status = 'released' AND NOT (
        (v_actor = v_order_customer AND v_order_status IN ('pending', 'confirmed'))
        OR app_private.fn_user_has_store_permission(OLD.store_id, v_actor, 'can_cancel_orders')
        OR app_private.fn_user_has_store_role(OLD.store_id, v_actor, 'picker_packer')
    ) THEN
        RAISE EXCEPTION 'reservation release requires the customer, picker or can_cancel_orders';
    END IF;
    IF NEW.status = 'expired' AND NOT
       app_private.fn_user_has_store_permission(OLD.store_id, v_actor, 'can_cancel_orders') THEN
        RAISE EXCEPTION 'reservation expiry reconciliation requires a staff actor with can_cancel_orders';
    END IF;
    IF NEW.id IS DISTINCT FROM OLD.id
       OR NEW.store_id IS DISTINCT FROM OLD.store_id
       OR NEW.store_offer_id IS DISTINCT FROM OLD.store_offer_id
       OR NEW.order_id IS DISTINCT FROM OLD.order_id
       OR NEW.order_item_id IS DISTINCT FROM OLD.order_item_id
       OR NEW.qty IS DISTINCT FROM OLD.qty
       OR NEW.expires_at IS DISTINCT FROM OLD.expires_at
       OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
        RAISE EXCEPTION 'reservation identity, quantity and original expiry are immutable';
    END IF;
    IF NEW.status = 'expired' AND (OLD.expires_at IS NULL OR OLD.expires_at > now()) THEN
        RAISE EXCEPTION 'only a timed-out reservation may transition to expired';
    END IF;
    NEW.resolved_at := coalesce(NEW.resolved_at, now());
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_inventory_reservations_guard
    BEFORE INSERT OR UPDATE ON public.inventory_reservations
    FOR EACH ROW EXECUTE FUNCTION app_private.fn_guard_inventory_reservation();

CREATE TABLE public.order_item_batch_allocations (
    id                     uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    store_id               uuid NOT NULL,
    store_offer_id         uuid NOT NULL,
    order_id               uuid NOT NULL,
    order_item_id          uuid NOT NULL,
    reservation_id         uuid NOT NULL,
    store_inventory_batch_id uuid NOT NULL,
    qty                    integer NOT NULL CHECK (qty > 0),
    batch_unit_cost_egp    numeric(12,2) NOT NULL CHECK (batch_unit_cost_egp > 0),
    allocated_by           uuid NOT NULL REFERENCES public.profiles(id) ON DELETE RESTRICT,
    allocated_at           timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (reservation_id, order_item_id, order_id, store_id, store_offer_id)
        REFERENCES public.inventory_reservations(id, order_item_id, order_id, store_id, store_offer_id)
        ON DELETE RESTRICT,
    FOREIGN KEY (store_inventory_batch_id, store_id, store_offer_id)
        REFERENCES public.store_inventory_batches(id, store_id, store_offer_id) ON DELETE RESTRICT,
    UNIQUE (reservation_id, store_inventory_batch_id)
);

CREATE INDEX idx_batch_allocations_order_item
    ON public.order_item_batch_allocations (order_item_id, allocated_at);
CREATE INDEX idx_batch_allocations_reservation
    ON public.order_item_batch_allocations (reservation_id);
CREATE INDEX idx_batch_allocations_batch
    ON public.order_item_batch_allocations (store_inventory_batch_id);

CREATE OR REPLACE FUNCTION app_private.fn_guard_batch_allocation()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_order_status text;
    v_reservation_status text;
    v_reservation_expiry timestamptz;
    v_batch_expiry date;
    v_batch_verification text;
    v_batch_unit_cost numeric(12,2);
    v_actor uuid := (SELECT auth.uid());
BEGIN
    IF v_actor IS NULL THEN
        RAISE EXCEPTION 'batch allocation requires a verified actor context';
    END IF;
    SELECT o.status, ir.status, ir.expires_at
    INTO v_order_status, v_reservation_status, v_reservation_expiry
    FROM public.orders o
    JOIN public.inventory_reservations ir ON ir.order_id = o.id
    WHERE o.id = NEW.order_id
      AND ir.id = NEW.reservation_id
      AND ir.order_item_id = NEW.order_item_id
      AND ir.store_id = NEW.store_id;
    IF NOT FOUND OR v_order_status <> 'picking' OR v_reservation_status NOT IN ('reserved', 'committed') THEN
        RAISE EXCEPTION 'batch allocation requires a picking order and a live or committed reservation';
    END IF;
    IF v_reservation_status = 'reserved' AND v_reservation_expiry IS NOT NULL AND v_reservation_expiry <= now() THEN
        RAISE EXCEPTION 'expired provisional reservation cannot be allocated';
    END IF;

    SELECT b.expires_at, b.verification_status, b.unit_cost_egp
    INTO v_batch_expiry, v_batch_verification, v_batch_unit_cost
    FROM public.store_inventory_batches b
    WHERE b.id = NEW.store_inventory_batch_id
      AND b.store_id = NEW.store_id
      AND b.store_offer_id = NEW.store_offer_id
    FOR UPDATE;
    IF NOT FOUND OR v_batch_verification <> 'verified' OR v_batch_expiry IS NULL
       OR v_batch_expiry < ((statement_timestamp() AT TIME ZONE 'Africa/Cairo')::date) THEN
        RAISE EXCEPTION 'only verified, non-expired batches may be allocated';
    END IF;
    IF NEW.batch_unit_cost_egp <> v_batch_unit_cost THEN
        RAISE EXCEPTION 'allocation cost must match the immutable inventory-batch unit cost';
    END IF;
    IF (
        NEW.allocated_by <> v_actor
        OR NOT (
            app_private.fn_user_has_store_role(NEW.store_id, v_actor, 'picker_packer')
            OR app_private.fn_user_has_store_role(NEW.store_id, v_actor, 'store_admin')
        )
    ) THEN
        RAISE EXCEPTION 'only an active store picker or administrator may allocate batches';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_batch_allocation_guard
    BEFORE INSERT ON public.order_item_batch_allocations
    FOR EACH ROW EXECUTE FUNCTION app_private.fn_guard_batch_allocation();

CREATE TRIGGER trg_order_item_batch_allocations_append_only
    BEFORE UPDATE OR DELETE ON public.order_item_batch_allocations
    FOR EACH ROW EXECUTE FUNCTION public.fn_block_append_only_mutation();

CREATE OR REPLACE FUNCTION app_private.fn_assert_order_item_allocation_total()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_order_item_id uuid;
    v_picked_qty integer;
    v_ordered_qty integer;
    v_allocated_qty bigint;
    v_item_exists boolean;
BEGIN
    IF TG_TABLE_NAME = 'order_items' THEN
        IF TG_OP = 'DELETE' THEN v_order_item_id := OLD.id;
        ELSE v_order_item_id := NEW.id;
        END IF;
    ELSE
        IF TG_OP = 'DELETE' THEN v_order_item_id := OLD.order_item_id;
        ELSE v_order_item_id := NEW.order_item_id;
        END IF;
    END IF;

    SELECT oi.picked_qty, oi.qty INTO v_picked_qty, v_ordered_qty
    FROM public.order_items oi WHERE oi.id = v_order_item_id;
    v_item_exists := FOUND;
    SELECT coalesce(sum(a.qty), 0) INTO v_allocated_qty
    FROM public.order_item_batch_allocations a WHERE a.order_item_id = v_order_item_id;
    IF NOT v_item_exists AND v_allocated_qty <> 0 THEN
        RAISE EXCEPTION 'allocations cannot outlive their order item';
    END IF;
    IF v_item_exists AND (v_allocated_qty <> v_picked_qty OR v_allocated_qty > v_ordered_qty) THEN
        RAISE EXCEPTION 'batch allocation total must equal picked quantity and not exceed ordered quantity';
    END IF;
    RETURN NULL;
END;
$$;

CREATE CONSTRAINT TRIGGER trg_batch_allocations_match_picked_qty
    AFTER INSERT OR UPDATE OR DELETE ON public.order_item_batch_allocations
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION app_private.fn_assert_order_item_allocation_total();
CREATE CONSTRAINT TRIGGER trg_order_items_match_allocations
    AFTER INSERT OR UPDATE OR DELETE ON public.order_items
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION app_private.fn_assert_order_item_allocation_total();

CREATE TABLE public.waste_logs (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    store_id       uuid NOT NULL REFERENCES public.stores(id) ON DELETE RESTRICT,
    store_offer_id uuid NOT NULL,
    batch_id       uuid NULL,
    order_id       uuid NULL,
    qty            integer NOT NULL CHECK (qty > 0),
    unit_cost_egp  numeric(12,2) NOT NULL CHECK (unit_cost_egp > 0),
    total_cost_egp numeric(14,2) GENERATED ALWAYS AS (qty * unit_cost_egp) STORED,
    reason         text NOT NULL CHECK (reason IN (
        'expired', 'damaged_shelf', 'returned_perishable', 'lost', 'theft'
    )),
    notes          text NULL,
    logged_by      uuid NOT NULL REFERENCES public.profiles(id) ON DELETE RESTRICT,
    logged_at      timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (store_offer_id, store_id)
        REFERENCES public.store_offers(id, store_id) ON DELETE RESTRICT,
    FOREIGN KEY (batch_id, store_id, store_offer_id)
        REFERENCES public.store_inventory_batches(id, store_id, store_offer_id) ON DELETE RESTRICT,
    FOREIGN KEY (order_id, store_id)
        REFERENCES public.orders(id, store_id) ON DELETE RESTRICT
);

CREATE INDEX idx_waste_logs_store_date ON public.waste_logs (store_id, logged_at DESC);
CREATE INDEX idx_waste_logs_store_offer ON public.waste_logs (store_id, store_offer_id, logged_at DESC);
CREATE INDEX idx_waste_logs_batch_id ON public.waste_logs (batch_id) WHERE batch_id IS NOT NULL;
CREATE INDEX idx_waste_logs_order_id ON public.waste_logs (order_id) WHERE order_id IS NOT NULL;
CREATE INDEX idx_waste_logs_logged_by ON public.waste_logs (logged_by);
CREATE TRIGGER trg_waste_logs_append_only
    BEFORE UPDATE OR DELETE ON public.waste_logs
    FOR EACH ROW EXECUTE FUNCTION public.fn_block_append_only_mutation();

-- -----------------------------------------------------------------------------
-- 6. Manual payment reconciliation and append-only adjustments
-- -----------------------------------------------------------------------------

CREATE TABLE public.payment_reconciliation_events (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    store_id         uuid NOT NULL,
    order_id         uuid NOT NULL,
    event_type       text NOT NULL CHECK (event_type IN (
        'reference_submitted', 'collection_confirmed', 'collection_rejected',
        'refund_requested', 'refund_completed', 'refund_failed', 'cod_collected'
    )),
    payment_method   text NOT NULL CHECK (payment_method IN ('instapay', 'wallet', 'cod')),
    amount_egp       numeric(12,2) NOT NULL CHECK (amount_egp > 0),
    external_reference text NULL,
    operation_id     uuid NOT NULL,
    idempotency_key  text NOT NULL CHECK (length(btrim(idempotency_key)) > 0),
    actor_id         uuid NOT NULL REFERENCES public.profiles(id) ON DELETE RESTRICT,
    reason           text NULL,
    occurred_at      timestamptz NOT NULL DEFAULT now(),
    created_at       timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (order_id, store_id) REFERENCES public.orders(id, store_id) ON DELETE RESTRICT,
    UNIQUE (store_id, idempotency_key),
    CHECK (event_type <> 'reference_submitted' OR external_reference IS NOT NULL),
    CHECK ((event_type IN ('reference_submitted', 'collection_confirmed', 'collection_rejected')
            AND payment_method IN ('instapay', 'wallet'))
        OR (event_type IN ('cod_collected') AND payment_method = 'cod')
        OR event_type IN ('refund_requested', 'refund_completed', 'refund_failed'))
);

CREATE INDEX idx_payment_events_order_time
    ON public.payment_reconciliation_events (order_id, occurred_at, event_type);
CREATE INDEX idx_payment_events_store_time
    ON public.payment_reconciliation_events (store_id, occurred_at DESC);
CREATE INDEX idx_payment_events_operation_id
    ON public.payment_reconciliation_events (operation_id);
CREATE INDEX idx_payment_events_actor_id ON public.payment_reconciliation_events (actor_id);

CREATE OR REPLACE FUNCTION app_private.fn_guard_payment_event_actor()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_order_customer uuid;
    v_order_method text;
    v_actor uuid := (SELECT auth.uid());
BEGIN
    IF v_actor IS NULL THEN
        RAISE EXCEPTION 'payment event requires a verified actor context';
    END IF;
    SELECT o.customer_id, o.payment_method INTO v_order_customer, v_order_method
    FROM public.orders o WHERE o.id = NEW.order_id AND o.store_id = NEW.store_id;
    IF NOT FOUND THEN RAISE EXCEPTION 'payment event order/store mismatch'; END IF;
    IF NEW.actor_id <> v_actor THEN
        RAISE EXCEPTION 'payment event actor must match the authenticated user';
    END IF;
    IF NEW.event_type IN ('reference_submitted', 'refund_requested')
       AND NEW.actor_id <> v_order_customer
       AND NOT app_private.fn_user_has_store_role(NEW.store_id, NEW.actor_id, 'store_admin') THEN
        RAISE EXCEPTION 'only the order customer or a store administrator may submit this event';
    END IF;
    IF NEW.event_type IN ('collection_confirmed', 'collection_rejected', 'refund_completed', 'refund_failed')
       AND NOT app_private.fn_user_has_store_role(NEW.store_id, NEW.actor_id, 'store_admin') THEN
        RAISE EXCEPTION 'manual payment decisions require an active store administrator';
    END IF;
    IF NEW.event_type = 'cod_collected' AND NOT (
        app_private.fn_user_has_store_role(NEW.store_id, NEW.actor_id, 'delivery_driver')
        OR app_private.fn_user_has_store_role(NEW.store_id, NEW.actor_id, 'store_admin')
    ) THEN
        RAISE EXCEPTION 'COD collection must be recorded by an active delivery driver or store administrator';
    END IF;
    IF NEW.event_type IN ('reference_submitted', 'collection_confirmed', 'collection_rejected')
       AND NEW.payment_method <> v_order_method THEN
        RAISE EXCEPTION 'manual payment event method does not match the order';
    END IF;
    IF NEW.event_type = 'cod_collected' AND v_order_method <> 'cod' THEN
        RAISE EXCEPTION 'COD collection can only be recorded for a COD order';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_payment_events_guard
    BEFORE INSERT ON public.payment_reconciliation_events
    FOR EACH ROW EXECUTE FUNCTION app_private.fn_guard_payment_event_actor();
CREATE TRIGGER trg_payment_events_append_only
    BEFORE UPDATE OR DELETE ON public.payment_reconciliation_events
    FOR EACH ROW EXECUTE FUNCTION public.fn_block_append_only_mutation();

CREATE TABLE public.refund_adjustment_ledger (
    id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    store_id              uuid NOT NULL,
    order_id              uuid NOT NULL,
    order_item_id         uuid NULL,
    operation_id          uuid NULL,
    adjustment_type       text NOT NULL CHECK (adjustment_type IN (
        'partial_refund', 'full_cancel', 'return_to_stock', 'return_to_waste', 'price_adjustment'
    )),
    qty                   integer NOT NULL DEFAULT 0 CHECK (qty >= 0),
    sales_adjustment_egp  numeric(12,2) NOT NULL DEFAULT 0 CHECK (sales_adjustment_egp >= 0),
    cogs_reversal_egp     numeric(12,2) NOT NULL DEFAULT 0 CHECK (cogs_reversal_egp >= 0),
    is_perishable         boolean NOT NULL DEFAULT false,
    inspection_passed     boolean NOT NULL DEFAULT false,
    waste_log_id          uuid NULL REFERENCES public.waste_logs(id) ON DELETE RESTRICT,
    reason                text NOT NULL CHECK (length(btrim(reason)) > 0),
    actor_id              uuid NOT NULL REFERENCES public.profiles(id) ON DELETE RESTRICT,
    created_at            timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (order_id, store_id) REFERENCES public.orders(id, store_id) ON DELETE RESTRICT,
    FOREIGN KEY (order_item_id, order_id) REFERENCES public.order_items(id, order_id) ON DELETE RESTRICT,
    CHECK (
        (adjustment_type = 'return_to_stock' AND NOT is_perishable AND inspection_passed
            AND order_item_id IS NOT NULL AND qty > 0 AND cogs_reversal_egp > 0 AND waste_log_id IS NULL)
        OR (adjustment_type = 'return_to_waste' AND is_perishable
            AND order_item_id IS NOT NULL AND qty > 0 AND cogs_reversal_egp > 0 AND waste_log_id IS NOT NULL)
        OR (adjustment_type NOT IN ('return_to_stock', 'return_to_waste')
            AND cogs_reversal_egp = 0 AND waste_log_id IS NULL)
    )
);

CREATE OR REPLACE FUNCTION app_private.fn_validate_refund_adjustment()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_actor uuid := (SELECT auth.uid());
    v_waste_store_id uuid;
    v_waste_order_id uuid;
    v_waste_qty integer;
    v_waste_cost numeric(14,2);
    v_waste_reason text;
    v_item_order_id uuid;
    v_item_qty integer;
    v_item_unit_cost numeric(12,2);
BEGIN
    IF v_actor IS NULL THEN
        RAISE EXCEPTION 'refund adjustment requires a verified actor context';
    END IF;
    IF NEW.actor_id <> v_actor THEN
        RAISE EXCEPTION 'refund adjustment actor must match the authenticated user';
    END IF;
    IF NEW.adjustment_type = 'full_cancel' THEN
        IF NOT app_private.fn_user_has_store_permission(NEW.store_id, NEW.actor_id, 'can_cancel_orders') THEN
            RAISE EXCEPTION 'order cancellation adjustment requires can_cancel_orders';
        END IF;
    ELSIF NOT app_private.fn_user_has_store_role(NEW.store_id, NEW.actor_id, 'store_admin') THEN
        RAISE EXCEPTION 'refund and return adjustments require an active store administrator';
    END IF;

    IF NEW.adjustment_type IN ('return_to_stock', 'return_to_waste') THEN
        SELECT oi.order_id, oi.qty, oi.unit_cost_egp
        INTO v_item_order_id, v_item_qty, v_item_unit_cost
        FROM public.order_items oi WHERE oi.id = NEW.order_item_id;
        IF NOT FOUND OR v_item_order_id <> NEW.order_id OR NEW.qty > v_item_qty
           OR NEW.cogs_reversal_egp <> (NEW.qty * v_item_unit_cost) THEN
            RAISE EXCEPTION 'return quantity and COGS reversal must match the immutable order-item cost snapshot';
        END IF;
    END IF;

    IF NEW.adjustment_type = 'return_to_waste' THEN
        SELECT wl.store_id, wl.order_id, wl.qty, wl.total_cost_egp, wl.reason
        INTO v_waste_store_id, v_waste_order_id, v_waste_qty, v_waste_cost, v_waste_reason
        FROM public.waste_logs wl WHERE wl.id = NEW.waste_log_id;
        IF NOT FOUND OR v_waste_store_id <> NEW.store_id OR v_waste_order_id <> NEW.order_id
           OR v_waste_qty <> NEW.qty OR v_waste_reason <> 'returned_perishable'
           OR v_waste_cost <> NEW.cogs_reversal_egp THEN
            RAISE EXCEPTION 'return-to-waste entry must match its perishable waste log and COGS reversal';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_refund_adjustment_validate
    BEFORE INSERT ON public.refund_adjustment_ledger
    FOR EACH ROW EXECUTE FUNCTION app_private.fn_validate_refund_adjustment();

CREATE INDEX idx_refund_ledger_order_time
    ON public.refund_adjustment_ledger (order_id, created_at DESC);
CREATE INDEX idx_refund_ledger_store_time
    ON public.refund_adjustment_ledger (store_id, created_at DESC);
CREATE INDEX idx_refund_ledger_operation_id
    ON public.refund_adjustment_ledger (operation_id) WHERE operation_id IS NOT NULL;
CREATE INDEX idx_refund_ledger_order_item
    ON public.refund_adjustment_ledger (order_item_id) WHERE order_item_id IS NOT NULL;
CREATE INDEX idx_refund_ledger_waste_log
    ON public.refund_adjustment_ledger (waste_log_id) WHERE waste_log_id IS NOT NULL;
CREATE INDEX idx_refund_ledger_actor_id ON public.refund_adjustment_ledger (actor_id);
CREATE TRIGGER trg_refund_adjustment_ledger_append_only
    BEFORE UPDATE OR DELETE ON public.refund_adjustment_ledger
    FOR EACH ROW EXECUTE FUNCTION public.fn_block_append_only_mutation();

CREATE TABLE public.audit_logs (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    store_id    uuid NULL REFERENCES public.stores(id) ON DELETE RESTRICT,
    actor_id    uuid NULL REFERENCES public.profiles(id) ON DELETE SET NULL,
    actor_role  text NULL,
    action      text NOT NULL CHECK (length(btrim(action)) > 0),
    entity_type text NOT NULL CHECK (length(btrim(entity_type)) > 0),
    entity_id   uuid NULL,
    before_json jsonb NULL,
    after_json  jsonb NULL,
    ip_addr     inet NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX idx_audit_logs_store_created ON public.audit_logs (store_id, created_at DESC);
CREATE INDEX idx_audit_logs_actor_created ON public.audit_logs (actor_id, created_at DESC);
CREATE INDEX idx_audit_logs_entity ON public.audit_logs (entity_type, entity_id, created_at DESC);
CREATE TRIGGER trg_audit_logs_append_only
    BEFORE UPDATE OR DELETE ON public.audit_logs
    FOR EACH ROW EXECUTE FUNCTION public.fn_block_append_only_mutation();

CREATE TABLE public.transactions_log (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id     uuid NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
    household_id uuid NULL REFERENCES public.households(id) ON DELETE CASCADE,
    store_id    uuid NULL REFERENCES public.stores(id) ON DELETE CASCADE,
    order_id    uuid NULL REFERENCES public.orders(id) ON DELETE CASCADE,
    event_type  text NOT NULL,
    details_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX idx_transactions_log_user_created
    ON public.transactions_log (user_id, created_at DESC);
CREATE INDEX idx_transactions_log_store_created
    ON public.transactions_log (store_id, created_at DESC) WHERE store_id IS NOT NULL;
CREATE INDEX idx_transactions_log_household
    ON public.transactions_log (household_id, created_at DESC) WHERE household_id IS NOT NULL;
CREATE INDEX idx_transactions_log_order
    ON public.transactions_log (order_id) WHERE order_id IS NOT NULL;
CREATE TRIGGER trg_transactions_log_append_only
    BEFORE UPDATE OR DELETE ON public.transactions_log
    FOR EACH ROW EXECUTE FUNCTION public.fn_block_append_only_mutation();

CREATE TABLE public.notifications (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id     uuid NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
    household_id uuid NULL REFERENCES public.households(id) ON DELETE CASCADE,
    store_id    uuid NULL REFERENCES public.stores(id) ON DELETE CASCADE,
    order_id    uuid NULL REFERENCES public.orders(id) ON DELETE CASCADE,
    notification_type text NOT NULL,
    title       text NOT NULL,
    body        text NOT NULL,
    payload_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    read_at     timestamptz NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX idx_notifications_user_unread
    ON public.notifications (user_id, created_at DESC) WHERE read_at IS NULL;
CREATE INDEX idx_notifications_order_id ON public.notifications (order_id) WHERE order_id IS NOT NULL;

CREATE TABLE public.push_subscriptions (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id     uuid NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
    endpoint    text NOT NULL UNIQUE,
    p256dh      text NOT NULL,
    auth_secret text NOT NULL,
    user_agent  text NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX idx_push_subscriptions_user_id ON public.push_subscriptions (user_id);
CREATE TRIGGER trg_push_subscriptions_updated_at
    BEFORE UPDATE ON public.push_subscriptions
    FOR EACH ROW EXECUTE FUNCTION public.fn_set_updated_at();

-- -----------------------------------------------------------------------------
-- 7. Safe derived views and role-checked internal margin function
-- -----------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION app_private.fn_public_sellable_qty(p_store_offer_id uuid)
RETURNS integer
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    SELECT CASE
        WHEN so.is_active AND st.is_active THEN greatest(
            0,
            coalesce((
                SELECT sum(b.on_hand_qty)::integer
                FROM public.store_inventory_batches b
                WHERE b.store_offer_id = so.id
                  AND b.store_id = so.store_id
                  AND b.verification_status = 'verified'
                  AND b.expires_at IS NOT NULL
                  AND b.expires_at >= ((statement_timestamp() AT TIME ZONE 'Africa/Cairo')::date)
            ), 0) - so.reserved_qty
        )
        ELSE 0
    END
    FROM public.store_offers so
    JOIN public.stores st ON st.id = so.store_id
    WHERE so.id = p_store_offer_id;
$$;

CREATE OR REPLACE FUNCTION app_private.fn_authorized_sku_margin()
RETURNS TABLE (
    store_offer_id uuid,
    store_id uuid,
    product_id uuid,
    price_egp numeric(12,2),
    gross_margin_pct numeric(8,2),
    margin_status text,
    last_updated timestamptz
)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    SELECT so.id,
           so.store_id,
           so.product_id,
           so.price_egp,
           round(((so.price_egp - so.cost_price_egp) / nullif(so.cost_price_egp, 0)) * 100, 2)::numeric(8,2),
           CASE
               WHEN so.price_egp <= so.cost_price_egp THEN 'loss'
               WHEN ((so.price_egp - so.cost_price_egp) / nullif(so.cost_price_egp, 0)) * 100
                    < coalesce(so.min_margin_pct, ss.min_margin_pct) THEN 'low_margin'
               ELSE 'healthy'
           END,
           so.last_updated
    FROM public.store_offers so
    JOIN public.store_settings ss ON ss.store_id = so.store_id
    WHERE app_private.fn_user_has_store_permission(so.store_id, (SELECT auth.uid()), 'can_view_costs');
$$;

CREATE OR REPLACE VIEW public.v_public_store_offers
WITH (security_invoker = true)
AS
SELECT so.id AS store_offer_id,
       so.store_id,
       so.product_id,
       so.price_egp,
       so.markdown_pct,
       app_private.fn_public_sellable_qty(so.id) AS sellable_qty,
       (so.is_active AND app_private.fn_public_sellable_qty(so.id) > 0) AS is_available,
       so.last_updated
FROM public.store_offers so;

CREATE OR REPLACE VIEW public.v_customer_order_items
WITH (security_invoker = true)
AS
SELECT oi.id,
       oi.order_id,
       oi.product_id,
       oi.qty,
       oi.picked_qty,
       oi.unit_price_egp,
       oi.item_discount_egp,
       oi.substitution_status,
       oi.substituted_from_product_id
FROM public.order_items oi;

CREATE OR REPLACE VIEW public.v_order_payment_reconciliation
WITH (security_invoker = true)
AS
WITH event_totals AS (
    SELECT pre.order_id,
           sum(pre.amount_egp) FILTER (WHERE pre.event_type IN ('collection_confirmed', 'cod_collected')) AS collected_egp,
           sum(pre.amount_egp) FILTER (WHERE pre.event_type = 'refund_completed') AS refunded_egp,
           sum(pre.amount_egp) FILTER (WHERE pre.event_type = 'refund_failed') AS refund_failed_egp,
           sum(pre.amount_egp) FILTER (WHERE pre.event_type = 'refund_requested') AS refund_requested_egp
    FROM public.payment_reconciliation_events pre
    GROUP BY pre.order_id
)
SELECT o.id AS order_id,
       o.payment_method,
       o.payable_total_egp,
       coalesce(et.collected_egp, 0)::numeric(12,2) AS collected_egp,
       coalesce(et.refunded_egp, 0)::numeric(12,2) AS refunded_egp,
       greatest(0::numeric, coalesce(et.refund_requested_egp, 0) - coalesce(et.refunded_egp, 0)
                - coalesce(et.refund_failed_egp, 0))::numeric(12,2)
           AS outstanding_refund_request_egp,
       CASE
           WHEN coalesce(et.refund_requested_egp, 0) > coalesce(et.refunded_egp, 0) + coalesce(et.refund_failed_egp, 0)
               THEN 'refund_pending'
           WHEN coalesce(et.collected_egp, 0) >= o.payable_total_egp THEN 'collected'
           WHEN coalesce(et.collected_egp, 0) > 0 THEN 'partially_collected'
           ELSE 'uncollected'
       END AS reconciliation_state
FROM public.orders o
LEFT JOIN event_totals et ON et.order_id = o.id;

CREATE OR REPLACE VIEW public.v_sku_margin_health
WITH (security_invoker = true)
AS
SELECT m.store_offer_id, m.store_id, m.product_id, m.price_egp,
       m.gross_margin_pct, m.margin_status, m.last_updated
FROM app_private.fn_authorized_sku_margin() m;

-- -----------------------------------------------------------------------------
-- 8. Store FK on existing price history and RLS
-- -----------------------------------------------------------------------------

ALTER TABLE public.product_prices
    ADD CONSTRAINT fk_product_prices_store_id
    FOREIGN KEY (store_id) REFERENCES public.stores(id) ON DELETE SET NULL;
CREATE INDEX idx_product_prices_store_observed
    ON public.product_prices (store_id, observed_at DESC) WHERE store_id IS NOT NULL;

ALTER TABLE public.meal_plans ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.meal_plan_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.shopping_lists ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.shopping_list_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.stores ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.store_settings ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.staff_memberships ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.store_offers ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.store_inventory_batches ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.offers ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.customer_addresses ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.carts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.cart_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.orders ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.order_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.inventory_reservations ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.order_item_batch_allocations ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.waste_logs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.payment_reconciliation_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.refund_adjustment_ledger ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.audit_logs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.transactions_log ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.notifications ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.push_subscriptions ENABLE ROW LEVEL SECURITY;

CREATE POLICY p_meal_plans_household ON public.meal_plans
    FOR ALL TO authenticated
    USING (app_private.fn_is_household_member(household_id))
    WITH CHECK (app_private.fn_is_household_member(household_id));
CREATE POLICY p_meal_plan_items_household ON public.meal_plan_items
    FOR ALL TO authenticated
    USING (EXISTS (
        SELECT 1 FROM public.meal_plans mp
        WHERE mp.id = meal_plan_id AND app_private.fn_is_household_member(mp.household_id)
    ))
    WITH CHECK (EXISTS (
        SELECT 1 FROM public.meal_plans mp
        WHERE mp.id = meal_plan_id AND app_private.fn_is_household_member(mp.household_id)
    ));
CREATE POLICY p_shopping_lists_household ON public.shopping_lists
    FOR ALL TO authenticated
    USING (app_private.fn_is_household_member(household_id))
    WITH CHECK (app_private.fn_is_household_member(household_id));
CREATE POLICY p_shopping_list_items_household ON public.shopping_list_items
    FOR ALL TO authenticated
    USING (EXISTS (
        SELECT 1 FROM public.shopping_lists sl
        WHERE sl.id = shopping_list_id AND app_private.fn_is_household_member(sl.household_id)
    ))
    WITH CHECK (EXISTS (
        SELECT 1 FROM public.shopping_lists sl
        WHERE sl.id = shopping_list_id AND app_private.fn_is_household_member(sl.household_id)
    ));

CREATE POLICY p_stores_active_select ON public.stores
    FOR SELECT TO anon, authenticated USING (is_active);
CREATE POLICY p_store_settings_staff_select ON public.store_settings
    FOR SELECT TO authenticated USING (app_private.fn_has_store_permission(store_id, 'can_manage_staff'));
CREATE POLICY p_staff_memberships_select ON public.staff_memberships
    FOR SELECT TO authenticated
    USING (
        user_id = (SELECT auth.uid())
        OR app_private.fn_has_store_permission(store_id, 'can_manage_staff')
    );
CREATE POLICY p_store_offers_active_select ON public.store_offers
    FOR SELECT TO anon, authenticated
    USING (is_active AND EXISTS (
        SELECT 1 FROM public.stores st WHERE st.id = store_id AND st.is_active
    ));
CREATE POLICY p_store_inventory_batches_staff_select ON public.store_inventory_batches
    FOR SELECT TO authenticated
    USING (
        app_private.fn_has_store_permission(store_id, 'can_view_costs')
        OR app_private.fn_has_store_role(store_id, 'picker_packer')
    );
CREATE POLICY p_offers_customer_select ON public.offers
    FOR SELECT TO authenticated
    USING (
        is_active
        AND valid_from <= now() AND valid_until > now()
        AND (target_user_id IS NULL OR target_user_id = (SELECT auth.uid()))
        AND (
            target_user_id = (SELECT auth.uid())
            OR customer_segment IS NULL
            OR customer_segment = (
                SELECT p.customer_segment FROM public.profiles p WHERE p.id = (SELECT auth.uid())
            )
        )
    );

CREATE POLICY p_customer_addresses_select ON public.customer_addresses
    FOR SELECT TO authenticated
    USING (
        user_id = (SELECT auth.uid())
        OR (
            is_shared_with_household
            AND app_private.fn_is_household_owner(household_id)
            AND EXISTS (
                SELECT 1 FROM public.household_memberships hm
                WHERE hm.household_id = customer_addresses.household_id
                  AND hm.user_id = customer_addresses.user_id AND hm.status = 'active'
            )
        )
    );
CREATE POLICY p_customer_addresses_insert ON public.customer_addresses
    FOR INSERT TO authenticated
    WITH CHECK (
        user_id = (SELECT auth.uid()) AND app_private.fn_is_household_member(household_id)
    );
CREATE POLICY p_customer_addresses_update ON public.customer_addresses
    FOR UPDATE TO authenticated
    USING (user_id = (SELECT auth.uid()))
    WITH CHECK (user_id = (SELECT auth.uid()) AND app_private.fn_is_household_member(household_id));
CREATE POLICY p_customer_addresses_delete ON public.customer_addresses
    FOR DELETE TO authenticated USING (user_id = (SELECT auth.uid()));

CREATE POLICY p_carts_select ON public.carts
    FOR SELECT TO authenticated USING (
        user_id = (SELECT auth.uid()) AND app_private.fn_is_household_member(household_id)
    );
CREATE POLICY p_carts_insert ON public.carts
    FOR INSERT TO authenticated WITH CHECK (
        user_id = (SELECT auth.uid()) AND app_private.fn_is_household_member(household_id)
    );
CREATE POLICY p_carts_update ON public.carts
    FOR UPDATE TO authenticated USING (user_id = (SELECT auth.uid()))
    WITH CHECK (user_id = (SELECT auth.uid()) AND app_private.fn_is_household_member(household_id));
CREATE POLICY p_carts_delete ON public.carts
    FOR DELETE TO authenticated USING (user_id = (SELECT auth.uid()));
CREATE POLICY p_cart_items_select ON public.cart_items
    FOR SELECT TO authenticated USING (EXISTS (
        SELECT 1 FROM public.carts c WHERE c.id = cart_id AND c.user_id = (SELECT auth.uid())
    ));
CREATE POLICY p_cart_items_insert ON public.cart_items
    FOR INSERT TO authenticated WITH CHECK (EXISTS (
        SELECT 1 FROM public.carts c WHERE c.id = cart_id AND c.user_id = (SELECT auth.uid()) AND c.status = 'open'
    ));
CREATE POLICY p_cart_items_update ON public.cart_items
    FOR UPDATE TO authenticated USING (EXISTS (
        SELECT 1 FROM public.carts c WHERE c.id = cart_id AND c.user_id = (SELECT auth.uid()) AND c.status = 'open'
    )) WITH CHECK (EXISTS (
        SELECT 1 FROM public.carts c WHERE c.id = cart_id AND c.user_id = (SELECT auth.uid()) AND c.status = 'open'
    ));
CREATE POLICY p_cart_items_delete ON public.cart_items
    FOR DELETE TO authenticated USING (EXISTS (
        SELECT 1 FROM public.carts c WHERE c.id = cart_id AND c.user_id = (SELECT auth.uid()) AND c.status = 'open'
    ));

CREATE POLICY p_orders_customer_select ON public.orders
    FOR SELECT TO authenticated USING (app_private.fn_is_household_member(household_id));
CREATE POLICY p_order_items_customer_select ON public.order_items
    FOR SELECT TO authenticated USING (EXISTS (
        SELECT 1 FROM public.orders o
        WHERE o.id = order_id AND app_private.fn_is_household_member(o.household_id)
    ));
CREATE POLICY p_inventory_reservations_staff_select ON public.inventory_reservations
    FOR SELECT TO authenticated USING (app_private.fn_has_store_permission(store_id, 'can_manage_staff'));
CREATE POLICY p_batch_allocations_staff_select ON public.order_item_batch_allocations
    FOR SELECT TO authenticated USING (
        app_private.fn_has_store_permission(store_id, 'can_view_costs')
        OR app_private.fn_has_store_role(store_id, 'picker_packer')
    );
CREATE POLICY p_waste_logs_staff_select ON public.waste_logs
    FOR SELECT TO authenticated USING (app_private.fn_has_store_permission(store_id, 'can_view_costs'));
CREATE POLICY p_payment_events_household_select ON public.payment_reconciliation_events
    FOR SELECT TO authenticated USING (EXISTS (
        SELECT 1 FROM public.orders o
        WHERE o.id = order_id AND o.store_id = payment_reconciliation_events.store_id
          AND app_private.fn_is_household_member(o.household_id)
    ));
CREATE POLICY p_refund_ledger_staff_select ON public.refund_adjustment_ledger
    FOR SELECT TO authenticated USING (app_private.fn_has_store_permission(store_id, 'can_view_costs'));
CREATE POLICY p_audit_logs_admin_select ON public.audit_logs
    FOR SELECT TO authenticated USING (
        store_id IS NOT NULL AND app_private.fn_has_store_permission(store_id, 'can_manage_staff')
    );

-- The FastAPI checkout writer can see only the authenticated user's open cart,
-- eligible address, matching active offers, own orders/items, eligible batches,
-- and reservations.
-- UPDATE policies below let PostgreSQL lock rows. A trigger blocks actual
-- updates except for the single customer-initiated COD confirmation transition.
CREATE OR REPLACE FUNCTION app_private.fn_backend_can_use_customer_address(
    p_household_id uuid,
    p_address_user_id uuid,
    p_is_shared_with_household boolean
)
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    SELECT EXISTS (
        SELECT 1
        FROM public.household_memberships caller
        WHERE caller.household_id = p_household_id
          AND caller.user_id = (SELECT auth.uid())
          AND caller.status = 'active'
          AND (
              p_address_user_id = caller.user_id
              OR (
                  caller.role = 'household_owner'
                  AND p_is_shared_with_household
                  AND EXISTS (
                      SELECT 1
                      FROM public.household_memberships address_owner
                      WHERE address_owner.household_id = p_household_id
                        AND address_owner.user_id = p_address_user_id
                        AND address_owner.status = 'active'
                  )
              )
          )
    );
$$;

CREATE OR REPLACE FUNCTION app_private.fn_guard_cart_checkout_transition()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_order_id uuid;
    v_order_status text;
    v_payment_method text;
    v_order_gross numeric(12,2);
    v_order_discount numeric(12,2);
    v_delivery_fee numeric(12,2);
    v_payable_total numeric(12,2);
    v_line_gross numeric(12,2);
    v_item_discounts numeric(12,2);
BEGIN
    IF OLD.status = 'open' AND NEW.status = 'checked_out' THEN
        SELECT o.id, o.status, o.payment_method, o.gross_sales_egp,
               o.order_discount_egp, o.customer_delivery_fee_egp, o.payable_total_egp
        INTO v_order_id, v_order_status, v_payment_method, v_order_gross,
             v_order_discount, v_delivery_fee, v_payable_total
        FROM public.orders o
        WHERE o.cart_id = NEW.id
          AND o.customer_id = NEW.user_id
          AND o.household_id = NEW.household_id
          AND o.store_id = NEW.store_id;

        IF v_order_id IS NULL THEN
            RAISE EXCEPTION 'a checked-out cart must have its matching order';
        END IF;
        IF NOT EXISTS (
            SELECT 1 FROM public.order_items oi WHERE oi.order_id = v_order_id
        ) THEN
            RAISE EXCEPTION 'a checked-out cart order must contain items';
        END IF;
        IF EXISTS (
            SELECT 1
            FROM public.cart_items ci
            LEFT JOIN public.order_items oi
              ON oi.order_id = v_order_id
             AND oi.store_offer_id = ci.store_offer_id
            WHERE ci.cart_id = NEW.id
            GROUP BY ci.store_offer_id, ci.qty
            HAVING count(oi.id) <> 1 OR coalesce(sum(oi.qty), 0) <> ci.qty
        ) OR EXISTS (
            SELECT 1
            FROM public.order_items oi
            WHERE oi.order_id = v_order_id
              AND NOT EXISTS (
                  SELECT 1 FROM public.cart_items ci
                  WHERE ci.cart_id = NEW.id AND ci.store_offer_id = oi.store_offer_id
              )
        ) THEN
            RAISE EXCEPTION 'a checked-out cart order must preserve each cart item exactly once';
        END IF;
        SELECT coalesce(sum(oi.qty * oi.unit_price_egp), 0)::numeric(12,2),
               coalesce(sum(oi.item_discount_egp), 0)::numeric(12,2)
        INTO v_line_gross, v_item_discounts
        FROM public.order_items oi
        WHERE oi.order_id = v_order_id;
        IF v_order_gross <> v_line_gross
           OR v_payable_total <> v_line_gross - v_order_discount - v_item_discounts + v_delivery_fee THEN
            RAISE EXCEPTION 'checkout totals do not match the order item snapshots';
        END IF;
        IF EXISTS (
            SELECT 1
            FROM public.order_items oi
            WHERE oi.order_id = v_order_id
              AND NOT EXISTS (
                  SELECT 1
                  FROM public.inventory_reservations ir
                  WHERE ir.order_id = oi.order_id
                    AND ir.order_item_id = oi.id
                    AND ir.status = 'reserved'
                    AND ir.qty >= oi.qty
                    AND (ir.expires_at IS NULL OR ir.expires_at > statement_timestamp())
              )
        ) THEN
            RAISE EXCEPTION 'a checked-out cart order needs a live hold for every item';
        END IF;
        IF (v_payment_method = 'cod' AND v_order_status <> 'confirmed')
           OR (v_payment_method <> 'cod' AND v_order_status <> 'pending') THEN
            RAISE EXCEPTION 'checkout order state does not match its payment method';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_carts_checkout_guard
    BEFORE UPDATE OF status ON public.carts
    FOR EACH ROW EXECUTE FUNCTION app_private.fn_guard_cart_checkout_transition();

CREATE OR REPLACE FUNCTION app_private.fn_block_backend_checkout_row_update()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
    IF current_user = 'foodwise_backend' THEN
        IF TG_TABLE_NAME = 'orders' THEN
            IF OLD.status = 'pending'
               AND NEW.status = 'confirmed'
               AND OLD.payment_method = 'cod'
               AND NEW.payment_method = 'cod'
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
        END IF;
        RAISE EXCEPTION 'foodwise_backend may lock checkout rows but cannot update them';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_backend_checkout_orders_lock_only
    BEFORE UPDATE ON public.orders
    FOR EACH ROW EXECUTE FUNCTION app_private.fn_block_backend_checkout_row_update();
CREATE TRIGGER trg_backend_checkout_items_lock_only
    BEFORE UPDATE ON public.order_items
    FOR EACH ROW EXECUTE FUNCTION app_private.fn_block_backend_checkout_row_update();
CREATE TRIGGER trg_backend_checkout_batches_lock_only
    BEFORE UPDATE ON public.store_inventory_batches
    FOR EACH ROW EXECUTE FUNCTION app_private.fn_block_backend_checkout_row_update();
CREATE TRIGGER trg_backend_checkout_reservations_lock_only
    BEFORE UPDATE ON public.inventory_reservations
    FOR EACH ROW EXECUTE FUNCTION app_private.fn_block_backend_checkout_row_update();

CREATE POLICY p_backend_store_select ON public.stores
    FOR SELECT TO foodwise_backend
    USING (is_active AND EXISTS (
        SELECT 1 FROM public.orders o
        WHERE o.store_id = stores.id
          AND o.customer_id = (SELECT app_private.fn_caller_uid())
          AND o.status = 'pending'
    ));
CREATE POLICY p_backend_store_cart_select ON public.stores
    FOR SELECT TO foodwise_backend
    USING (is_active AND EXISTS (
        SELECT 1 FROM public.carts c
        WHERE c.store_id = stores.id
          AND c.user_id = (SELECT app_private.fn_caller_uid())
          AND c.status = 'open'
    ));
CREATE POLICY p_backend_store_settings_cart_select ON public.store_settings
    FOR SELECT TO foodwise_backend
    USING (EXISTS (
        SELECT 1 FROM public.carts c
        WHERE c.store_id = store_settings.store_id
          AND c.user_id = (SELECT app_private.fn_caller_uid())
          AND c.status = 'open'
    ));
CREATE POLICY p_backend_carts_select ON public.carts
    FOR SELECT TO foodwise_backend
    USING (
        user_id = (SELECT app_private.fn_caller_uid())
        AND status IN ('open', 'checked_out')
        AND app_private.fn_is_household_member(household_id)
    );
CREATE POLICY p_backend_carts_checkout ON public.carts
    FOR UPDATE TO foodwise_backend
    USING (
        user_id = (SELECT app_private.fn_caller_uid())
        AND status = 'open'
        AND app_private.fn_is_household_member(household_id)
    )
    WITH CHECK (
        user_id = (SELECT app_private.fn_caller_uid())
        AND status = 'checked_out'
        AND app_private.fn_is_household_member(household_id)
    );
CREATE POLICY p_backend_cart_items_select ON public.cart_items
    FOR SELECT TO foodwise_backend
    USING (EXISTS (
        SELECT 1 FROM public.carts c
        WHERE c.id = cart_items.cart_id
          AND c.user_id = (SELECT app_private.fn_caller_uid())
          AND c.status = 'open'
          AND app_private.fn_is_household_member(c.household_id)
    ));
CREATE POLICY p_backend_addresses_checkout_select ON public.customer_addresses
    FOR SELECT TO foodwise_backend
    USING (
        app_private.fn_backend_can_use_customer_address(
            household_id,
            user_id,
            is_shared_with_household
        )
    );
CREATE POLICY p_backend_orders_select ON public.orders
    FOR SELECT TO foodwise_backend
    USING (customer_id = (SELECT app_private.fn_caller_uid()));
CREATE POLICY p_backend_orders_lock ON public.orders
    FOR UPDATE TO foodwise_backend
    USING (customer_id = (SELECT app_private.fn_caller_uid()) AND status = 'pending')
    WITH CHECK (customer_id = (SELECT app_private.fn_caller_uid()) AND status IN ('pending', 'confirmed'));
CREATE POLICY p_backend_orders_insert ON public.orders
    FOR INSERT TO foodwise_backend
    WITH CHECK (
        customer_id = (SELECT app_private.fn_caller_uid())
        AND status = 'pending'
        AND app_private.fn_is_household_owner(household_id)
        AND EXISTS (
            SELECT 1
            FROM public.carts c
            WHERE c.id = orders.cart_id
              AND c.household_id = orders.household_id
              AND c.store_id = orders.store_id
              AND c.user_id = (SELECT app_private.fn_caller_uid())
              AND c.status = 'open'
              AND EXISTS (
                  SELECT 1 FROM public.cart_items ci WHERE ci.cart_id = c.id
              )
        )
    );
CREATE POLICY p_backend_order_items_select ON public.order_items
    FOR SELECT TO foodwise_backend
    USING (EXISTS (
        SELECT 1 FROM public.orders o
        WHERE o.id = order_id
          AND o.customer_id = (SELECT app_private.fn_caller_uid())
    ));
CREATE POLICY p_backend_order_items_insert ON public.order_items
    FOR INSERT TO foodwise_backend
    WITH CHECK (EXISTS (
        SELECT 1
        FROM public.orders o
        JOIN public.cart_items ci
          ON ci.cart_id = o.cart_id
         AND ci.store_offer_id = order_items.store_offer_id
         AND ci.qty = order_items.qty
        WHERE o.id = order_items.order_id
          AND o.customer_id = (SELECT app_private.fn_caller_uid())
          AND o.status = 'pending'
    ));
CREATE POLICY p_backend_order_items_lock ON public.order_items
    FOR UPDATE TO foodwise_backend
    USING (EXISTS (
        SELECT 1 FROM public.orders o
        WHERE o.id = order_id
          AND o.customer_id = (SELECT app_private.fn_caller_uid())
          AND o.status = 'pending'
    ))
    WITH CHECK (EXISTS (
        SELECT 1 FROM public.orders o
        WHERE o.id = order_id
          AND o.customer_id = (SELECT app_private.fn_caller_uid())
          AND o.status = 'pending'
    ));
CREATE POLICY p_backend_store_offers_select ON public.store_offers
    FOR SELECT TO foodwise_backend
    USING (is_active AND EXISTS (
        SELECT 1
        FROM public.order_items oi
        JOIN public.orders o ON o.id = oi.order_id
        WHERE oi.store_offer_id = store_offers.id
          AND o.store_id = store_offers.store_id
          AND o.customer_id = (SELECT app_private.fn_caller_uid())
          AND o.status = 'pending'
    ));
CREATE POLICY p_backend_store_offers_cart_select ON public.store_offers
    FOR SELECT TO foodwise_backend
    USING (is_active AND EXISTS (
        SELECT 1
        FROM public.carts c
        JOIN public.cart_items ci ON ci.cart_id = c.id
        WHERE ci.store_offer_id = store_offers.id
          AND c.store_id = store_offers.store_id
          AND c.user_id = (SELECT app_private.fn_caller_uid())
          AND c.status = 'open'
    ));
CREATE POLICY p_backend_store_offers_reserve_update ON public.store_offers
    FOR UPDATE TO foodwise_backend
    USING (is_active AND EXISTS (
        SELECT 1
        FROM public.order_items oi
        JOIN public.orders o ON o.id = oi.order_id
        WHERE oi.store_offer_id = store_offers.id
          AND o.store_id = store_offers.store_id
          AND o.customer_id = (SELECT app_private.fn_caller_uid())
          AND o.status = 'pending'
    ))
    WITH CHECK (is_active AND EXISTS (
        SELECT 1
        FROM public.order_items oi
        JOIN public.orders o ON o.id = oi.order_id
        WHERE oi.store_offer_id = store_offers.id
          AND o.store_id = store_offers.store_id
          AND o.customer_id = (SELECT app_private.fn_caller_uid())
          AND o.status = 'pending'
    ));
CREATE POLICY p_backend_store_batches_select ON public.store_inventory_batches
    FOR SELECT TO foodwise_backend
    USING (
        verification_status = 'verified'
        AND expires_at IS NOT NULL
        AND expires_at >= ((statement_timestamp() AT TIME ZONE 'Africa/Cairo')::date)
        AND on_hand_qty > 0
        AND EXISTS (
            SELECT 1
            FROM public.order_items oi
            JOIN public.orders o ON o.id = oi.order_id
            WHERE oi.store_offer_id = store_inventory_batches.store_offer_id
              AND o.store_id = store_inventory_batches.store_id
              AND o.customer_id = (SELECT app_private.fn_caller_uid())
              AND o.status = 'pending'
        )
    );
CREATE POLICY p_backend_store_batches_lock ON public.store_inventory_batches
    FOR UPDATE TO foodwise_backend
    USING (
        verification_status = 'verified'
        AND expires_at IS NOT NULL
        AND expires_at >= ((statement_timestamp() AT TIME ZONE 'Africa/Cairo')::date)
        AND on_hand_qty > 0
        AND EXISTS (
            SELECT 1
            FROM public.order_items oi
            JOIN public.orders o ON o.id = oi.order_id
            WHERE oi.store_offer_id = store_inventory_batches.store_offer_id
              AND o.store_id = store_inventory_batches.store_id
              AND o.customer_id = (SELECT app_private.fn_caller_uid())
              AND o.status = 'pending'
        )
    )
    WITH CHECK (
        verification_status = 'verified'
        AND expires_at IS NOT NULL
        AND expires_at >= ((statement_timestamp() AT TIME ZONE 'Africa/Cairo')::date)
        AND on_hand_qty > 0
        AND EXISTS (
            SELECT 1
            FROM public.order_items oi
            JOIN public.orders o ON o.id = oi.order_id
            WHERE oi.store_offer_id = store_inventory_batches.store_offer_id
              AND o.store_id = store_inventory_batches.store_id
              AND o.customer_id = (SELECT app_private.fn_caller_uid())
              AND o.status = 'pending'
        )
    );
CREATE POLICY p_backend_reservations_select ON public.inventory_reservations
    FOR SELECT TO foodwise_backend
    USING (EXISTS (
        SELECT 1 FROM public.orders o
        WHERE o.id = order_id
          AND o.store_id = inventory_reservations.store_id
          AND o.customer_id = (SELECT app_private.fn_caller_uid())
    ));
CREATE POLICY p_backend_reservations_lock ON public.inventory_reservations
    FOR UPDATE TO foodwise_backend
    USING (EXISTS (
        SELECT 1 FROM public.orders o
        WHERE o.id = order_id
          AND o.store_id = inventory_reservations.store_id
          AND o.customer_id = (SELECT app_private.fn_caller_uid())
          AND o.status = 'pending'
    ))
    WITH CHECK (EXISTS (
        SELECT 1 FROM public.orders o
        WHERE o.id = order_id
          AND o.store_id = inventory_reservations.store_id
          AND o.customer_id = (SELECT app_private.fn_caller_uid())
          AND o.status = 'pending'
    ));
CREATE POLICY p_backend_reservations_insert ON public.inventory_reservations
    FOR INSERT TO foodwise_backend
    WITH CHECK (EXISTS (
        SELECT 1
        FROM public.orders o
        JOIN public.order_items oi
          ON oi.order_id = o.id
         AND oi.id = inventory_reservations.order_item_id
         AND oi.store_offer_id = inventory_reservations.store_offer_id
        WHERE o.id = inventory_reservations.order_id
          AND o.store_id = inventory_reservations.store_id
          AND o.customer_id = (SELECT app_private.fn_caller_uid())
          AND o.status = 'pending'
          AND inventory_reservations.qty <= oi.qty
    ));
CREATE POLICY p_transactions_log_owner_select ON public.transactions_log
    FOR SELECT TO authenticated USING (user_id = (SELECT auth.uid()));
CREATE POLICY p_notifications_owner ON public.notifications
    FOR SELECT TO authenticated USING (user_id = (SELECT auth.uid()));
CREATE POLICY p_notifications_read_update ON public.notifications
    FOR UPDATE TO authenticated USING (user_id = (SELECT auth.uid()))
    WITH CHECK (user_id = (SELECT auth.uid()));
CREATE POLICY p_push_subscriptions_owner ON public.push_subscriptions
    FOR ALL TO authenticated USING (user_id = (SELECT auth.uid()))
    WITH CHECK (user_id = (SELECT auth.uid()));

-- -----------------------------------------------------------------------------
-- 9. Least-privilege browser grants
-- -----------------------------------------------------------------------------

REVOKE ALL ON
    public.meal_plans, public.meal_plan_items, public.shopping_lists, public.shopping_list_items,
    public.stores, public.store_settings, public.staff_memberships, public.store_offers,
    public.store_inventory_batches, public.offers, public.customer_addresses, public.carts,
    public.cart_items, public.orders, public.order_items, public.inventory_reservations,
    public.order_item_batch_allocations, public.waste_logs, public.payment_reconciliation_events,
    public.refund_adjustment_ledger, public.audit_logs, public.transactions_log,
    public.notifications, public.push_subscriptions
FROM PUBLIC, anon, authenticated;

-- Least-privilege FastAPI checkout writer. UPDATE column grants on read-locked
-- rows exist only because PostgreSQL requires UPDATE privilege for FOR UPDATE.
-- RLS intentionally has no UPDATE policy for orders, items, batches or holds.
GRANT USAGE ON SCHEMA public, app_private TO foodwise_backend;
GRANT EXECUTE ON FUNCTION app_private.fn_caller_uid() TO foodwise_backend;
GRANT EXECUTE ON FUNCTION app_private.fn_is_household_member(uuid) TO foodwise_backend;
GRANT EXECUTE ON FUNCTION app_private.fn_is_household_owner(uuid) TO foodwise_backend;
GRANT SELECT (id, is_active) ON public.stores TO foodwise_backend;
GRANT SELECT (id, cart_id, order_number, store_id, household_id, customer_id,
              address_snapshot_json, payment_method, status, gross_sales_egp,
              order_discount_egp, customer_delivery_fee_egp, payable_total_egp,
              confirmed_at, created_at),
      INSERT (cart_id, order_number, store_id, household_id, customer_id,
              address_snapshot_json, payment_method, gross_sales_egp,
              order_discount_egp, customer_delivery_fee_egp, payable_total_egp),
      UPDATE (status) ON public.orders TO foodwise_backend;
GRANT SELECT (id, order_id, store_offer_id, product_id, qty, picked_qty,
              unit_price_egp, item_discount_egp, unit_cost_egp),
      INSERT (order_id, store_offer_id, product_id, qty, unit_price_egp,
              item_discount_egp, unit_cost_egp),
      UPDATE (picked_qty) ON public.order_items TO foodwise_backend;
GRANT SELECT (id, store_id, product_id, price_egp, cost_price_egp, markdown_pct,
              is_active, on_hand_qty, reserved_qty),
      UPDATE (reserved_qty) ON public.store_offers TO foodwise_backend;
GRANT SELECT (id, store_id, store_offer_id, on_hand_qty, expires_at,
              verification_status, received_at),
      UPDATE (on_hand_qty) ON public.store_inventory_batches TO foodwise_backend;
GRANT SELECT (id, store_id, store_offer_id, order_id, order_item_id, qty,
              status, expires_at),
      INSERT (store_id, store_offer_id, order_id, order_item_id, qty),
      UPDATE (status) ON public.inventory_reservations TO foodwise_backend;
GRANT SELECT (id, household_id, store_id, user_id, status),
      UPDATE (status) ON public.carts TO foodwise_backend;
GRANT SELECT (id, cart_id, store_offer_id, qty, unit_price_preview_egp)
    ON public.cart_items TO foodwise_backend;
GRANT SELECT (id, household_id, user_id, label, district, street, building,
              floor, apartment, landmark, phone, lat, lng, is_shared_with_household)
    ON public.customer_addresses TO foodwise_backend;
GRANT SELECT (store_id, customer_delivery_fee_egp) ON public.store_settings TO foodwise_backend;
REVOKE ALL ON FUNCTION app_private.fn_backend_can_use_customer_address(uuid, uuid, boolean)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION app_private.fn_backend_can_use_customer_address(uuid, uuid, boolean)
    TO foodwise_backend;
REVOKE ALL ON FUNCTION app_private.fn_guard_cart_checkout_transition()
    FROM PUBLIC, anon, authenticated, foodwise_backend;

REVOKE SELECT (cost_price_egp, available_qty) ON public.store_offers FROM PUBLIC, anon, authenticated;
REVOKE SELECT (unit_cost_egp) ON public.store_inventory_batches FROM PUBLIC, anon, authenticated;
REVOKE SELECT (unit_cost_egp) ON public.order_items FROM PUBLIC, anon, authenticated;
REVOKE SELECT (batch_unit_cost_egp) ON public.order_item_batch_allocations FROM PUBLIC, anon, authenticated;

-- Household plans and pre-checkout state are isolated by RLS.
GRANT SELECT, INSERT, UPDATE, DELETE ON
    public.meal_plans, public.meal_plan_items, public.shopping_lists, public.shopping_list_items,
    public.carts, public.cart_items, public.customer_addresses
TO authenticated;
GRANT SELECT ON public.stores TO anon, authenticated;
GRANT SELECT (id, store_id, product_id, price_egp, markdown_pct, is_active, last_updated)
    ON public.store_offers TO anon, authenticated;
GRANT SELECT ON public.v_public_store_offers TO anon, authenticated;
GRANT SELECT ON public.offers TO authenticated;

-- Customers can read safe order/payment projections. No direct DML on commerce,
-- inventory, payment events, refund ledger or staff tables is granted.
GRANT SELECT (id, order_number, store_id, household_id, customer_id, status, payment_method,
              gross_sales_egp, order_discount_egp, customer_delivery_fee_egp, payable_total_egp,
              confirmed_at, picking_started_at, packed_at, created_at)
    ON public.orders TO authenticated;
GRANT SELECT (id, order_id, product_id, qty, picked_qty, unit_price_egp, item_discount_egp,
              substitution_status, substituted_from_product_id)
    ON public.order_items TO authenticated;
GRANT SELECT ON public.v_customer_order_items TO authenticated;
GRANT SELECT (order_id, event_type, payment_method, amount_egp, occurred_at)
    ON public.payment_reconciliation_events TO authenticated;
GRANT SELECT ON public.v_order_payment_reconciliation TO authenticated;
GRANT SELECT ON public.v_sku_margin_health TO authenticated;
GRANT SELECT ON public.staff_memberships TO authenticated;
GRANT SELECT ON public.store_settings TO authenticated;
GRANT SELECT (id, store_id, store_offer_id, lot_code, on_hand_qty, expires_at,
              verification_status, received_at, created_at)
    ON public.store_inventory_batches TO authenticated;
GRANT SELECT ON public.inventory_reservations TO authenticated;
GRANT SELECT (id, store_id, store_offer_id, order_id, order_item_id, reservation_id,
              store_inventory_batch_id, qty, allocated_by, allocated_at)
    ON public.order_item_batch_allocations TO authenticated;
GRANT SELECT ON public.waste_logs TO authenticated;
GRANT SELECT ON public.refund_adjustment_ledger TO authenticated;
GRANT SELECT ON public.audit_logs TO authenticated;
GRANT SELECT ON public.transactions_log, public.notifications TO authenticated;
GRANT UPDATE (read_at) ON public.notifications TO authenticated;

-- Existing public price history remains append-only; authenticated users can
-- read it under the pre-existing policy. Store IDs are now referentially valid.
GRANT USAGE ON SCHEMA app_private TO anon, authenticated;
GRANT EXECUTE ON FUNCTION app_private.fn_public_sellable_qty(uuid) TO anon, authenticated;
GRANT EXECUTE ON FUNCTION app_private.fn_has_store_role(uuid, text) TO authenticated;
GRANT EXECUTE ON FUNCTION app_private.fn_has_store_permission(uuid, text) TO authenticated;
GRANT EXECUTE ON FUNCTION app_private.fn_authorized_sku_margin() TO authenticated;
REVOKE ALL ON FUNCTION app_private.fn_public_sellable_qty(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION app_private.fn_role_has_store_permission(text, jsonb, text) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION app_private.fn_user_has_store_permission(uuid, uuid, text) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION app_private.fn_user_has_store_role(uuid, uuid, text) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION app_private.fn_has_store_role(uuid, text) FROM PUBLIC, anon;
REVOKE ALL ON FUNCTION app_private.fn_has_store_permission(uuid, text) FROM PUBLIC, anon;
REVOKE ALL ON FUNCTION app_private.fn_guard_staff_membership() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION app_private.fn_validate_meal_plan_targets() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION app_private.fn_validate_shopping_list() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION app_private.fn_touch_store_offer() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION app_private.fn_validate_customer_address() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION app_private.fn_validate_cart() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION app_private.fn_validate_cart_item_offer() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION app_private.fn_guard_order_mutation() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION app_private.fn_guard_order_item_mutation() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION app_private.fn_guard_inventory_reservation() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION app_private.fn_guard_batch_allocation() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION app_private.fn_assert_order_item_allocation_total() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION app_private.fn_guard_payment_event_actor() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION app_private.fn_validate_refund_adjustment() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION app_private.fn_authorized_sku_margin() FROM PUBLIC, anon;

COMMIT;
