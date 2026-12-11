ALTER TABLE public.mst_plan ADD COLUMN IF NOT EXISTS checkout_scope TEXT
  CHECK (checkout_scope IN ('test'));

CREATE UNIQUE INDEX IF NOT EXISTS mst_plan_test_manual_duration_uk
  ON public.mst_plan(product_id, duration_days) WHERE checkout_scope = 'test';

INSERT INTO public.mst_plan
  (product_id, plan_interval, duration_days, amount, currency, checkout_scope)
SELECT p.id, v.plan_interval, v.duration_days, v.amount, 'INR', 'test'
FROM public.mst_product p
CROSS JOIN (VALUES ('monthly', 30, 500), ('annual', 365, 1000)) AS v(plan_interval,duration_days,amount)
WHERE p.is_active AND p.status = 'active'
  AND p.slug IN ('resume-architect','career-toolkit','portfolio-review','career-roadmap','beevolve-premium')
ON CONFLICT (product_id, duration_days) WHERE checkout_scope = 'test' DO NOTHING;
