-- =============================================================================
-- FoodWise AI — Migration 0002b: Auth Profile Bootstrap Trigger
-- =============================================================================
-- Purpose:
--   Fix P0 #1 from cross-system audit: ensure every row inserted into
--   auth.users automatically gets a matching public.profiles row so downstream
--   FKs (households.created_by, household_memberships.user_id, etc.) never fail
--   on first signup.
--
-- Security:
--   - Trigger function lives in non-exposed schema `app_private` with
--     SECURITY DEFINER and pinned `search_path = ''`.
--   - Never directly executable by PUBLIC, anon, or authenticated.
--   - Never trusts client-supplied `customer_segment` (always defaults to 'new').
--   - Sanitizes `preferred_lang` to ('ar', 'en'), falling back to 'ar'.
--   - Idempotent via ON CONFLICT (id) DO NOTHING + backfill for existing users.
-- =============================================================================

BEGIN;

CREATE OR REPLACE FUNCTION app_private.fn_handle_new_auth_user()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_full_name      text;
    v_preferred_lang text;
    v_phone          text;
BEGIN
    v_full_name := COALESCE(
        NULLIF(btrim(NEW.raw_user_meta_data->>'full_name'), ''),
        NULLIF(btrim(NEW.raw_user_meta_data->>'name'), ''),
        ''
    );

    v_preferred_lang := CASE
        WHEN lower(btrim(COALESCE(NEW.raw_user_meta_data->>'preferred_lang', ''))) IN ('ar', 'en')
            THEN lower(btrim(NEW.raw_user_meta_data->>'preferred_lang'))
        ELSE 'ar'
    END;

    v_phone := NULLIF(btrim(COALESCE(NEW.phone, '')), '');

    -- Deliberately omit customer_segment so it always uses the column default ('new').
    INSERT INTO public.profiles (id, full_name, phone, preferred_lang)
    VALUES (NEW.id, v_full_name, v_phone, v_preferred_lang)
    ON CONFLICT (id) DO NOTHING;

    RETURN NEW;
END;
$$;

REVOKE ALL ON FUNCTION app_private.fn_handle_new_auth_user() FROM PUBLIC, anon, authenticated;

DROP TRIGGER IF EXISTS trg_auth_users_create_profile ON auth.users;
CREATE TRIGGER trg_auth_users_create_profile
    AFTER INSERT ON auth.users
    FOR EACH ROW EXECUTE FUNCTION app_private.fn_handle_new_auth_user();

-- Backfill any pre-existing auth.users rows missing a public.profiles row
INSERT INTO public.profiles (id, full_name, phone, preferred_lang)
SELECT
    u.id,
    COALESCE(
        NULLIF(btrim(u.raw_user_meta_data->>'full_name'), ''),
        NULLIF(btrim(u.raw_user_meta_data->>'name'), ''),
        ''
    ),
    NULLIF(btrim(COALESCE(u.phone, '')), ''),
    CASE
        WHEN lower(btrim(COALESCE(u.raw_user_meta_data->>'preferred_lang', ''))) IN ('ar', 'en')
            THEN lower(btrim(u.raw_user_meta_data->>'preferred_lang'))
        ELSE 'ar'
    END
FROM auth.users u
LEFT JOIN public.profiles p ON p.id = u.id
WHERE p.id IS NULL
ON CONFLICT (id) DO NOTHING;

COMMIT;
