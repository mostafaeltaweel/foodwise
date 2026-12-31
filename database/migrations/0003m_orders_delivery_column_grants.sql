-- FoodWise AI — Migration 0003m: column-level SELECT grants for new delivery tracking columns on public.orders
-- Fixes empty `طلباتي` list caused by 42501 when list_household_orders() reads dispatched_at/delivered_at/driver_*.

BEGIN;

GRANT SELECT (dispatched_at, delivered_at, driver_name, driver_phone)
    ON public.orders TO authenticated, foodwise_backend;

COMMIT;
