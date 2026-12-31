-- FoodWise AI — Migration 0003k: allow foodwise_backend RETURNING on customer_feedback
-- Fixes `Permission denied for this resource` on POST /api/v1/feedback for signed-in users.

BEGIN;

GRANT SELECT ON public.customer_feedback TO foodwise_backend;

DROP POLICY IF EXISTS p_backend_feedback_select ON public.customer_feedback;
CREATE POLICY p_backend_feedback_select ON public.customer_feedback
    FOR SELECT TO foodwise_backend
    USING (user_id IS NULL OR user_id = (SELECT auth.uid()));

COMMIT;
