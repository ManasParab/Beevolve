-- Existing plans retain their current one-time checkout eligibility.
ALTER TABLE public.mst_plan
  ADD COLUMN IF NOT EXISTS recurring_only BOOLEAN NOT NULL DEFAULT FALSE;

CREATE UNIQUE INDEX IF NOT EXISTS mst_plan_active_recurring_product_uk
  ON public.mst_plan (product_id)
  WHERE recurring_only AND status = 'active';
