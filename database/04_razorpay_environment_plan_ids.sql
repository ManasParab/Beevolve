-- Add mode-specific Razorpay Plan ID columns without changing existing data.
-- Payment code uses only the column matching the selected environment. The
-- legacy provider_plan_id is retained for existing data but is not a fallback.

ALTER TABLE public.mst_plan
  ADD COLUMN IF NOT EXISTS provider_plan_id_test TEXT,
  ADD COLUMN IF NOT EXISTS provider_plan_id_live TEXT;

CREATE UNIQUE INDEX IF NOT EXISTS mst_plan_provider_plan_test_uk
  ON public.mst_plan (provider_plan_id_test)
  WHERE provider_plan_id_test IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS mst_plan_provider_plan_live_uk
  ON public.mst_plan (provider_plan_id_live)
  WHERE provider_plan_id_live IS NOT NULL;

-- Configure the Beevolve Premium Test Plan only after creating a matching
-- INR 1 monthly Plan in your personal Razorpay Test account. See
-- database/05_seed_beevolve_premium_test_plan.sql.
