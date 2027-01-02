-- =============================================================================
-- FoodWise AI — Migration 0005b:
--   Security & Live-Tracking Grant Fixes (caught by Live E2E on FW-20270101-15AF39)
--   1) HIGH: REVOKE `delivery_otp_hash` (and all write grants) on
--      `public.delivery_assignments` from `authenticated` / `anon` / `PUBLIC`,
--      granting SELECT ONLY on safe non-hash columns.
--   2) LEAST PRIVILEGE: REVOKE write grants on `public.driver_location_pings`
--      from `authenticated` / `anon` / `PUBLIC`, keeping SELECT only (RLS-scoped
--      strictly to `en_route` + `out_for_delivery`).
--   3) BUGFIX: GRANT SELECT (`address_snapshot_json`) on `public.orders` to
--      `authenticated` so `GET .../orders/{id}/tracking` renders the customer's
--      live Leaflet map with store, driver, and home markers (already household-
--      scoped by `orders` RLS).
-- =============================================================================

BEGIN;

-- 1. Strip broad default grants on delivery_assignments & hide delivery_otp_hash
REVOKE ALL ON public.delivery_assignments FROM PUBLIC, anon, authenticated;
GRANT SELECT (
    id,
    store_id,
    order_id,
    driver_id,
    status,
    assigned_at,
    assigned_by,
    en_route_at,
    arrived_at_door_at,
    completed_at,
    otp_expires_at,
    otp_attempts,
    otp_last_issued_at,
    pod_method,
    pod_photo_url,
    failure_reason,
    notes,
    created_at,
    updated_at
) ON public.delivery_assignments TO authenticated;

-- 2. Strip write grants on driver_location_pings from authenticated/anon
REVOKE ALL ON public.driver_location_pings FROM PUBLIC, anon, authenticated;
GRANT SELECT ON public.driver_location_pings TO authenticated;

-- 3. Allow owning household members to read their own order's delivery address pin for live map
GRANT SELECT (address_snapshot_json) ON public.orders TO authenticated;

COMMIT;
