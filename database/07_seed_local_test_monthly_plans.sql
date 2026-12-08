-- Local isolated QA fixture. Never run against the application database.
DO $$
BEGIN
  IF current_database() <> 'beevolve_autopay_test' THEN
    RAISE EXCEPTION 'This fixture requires beevolve_autopay_test';
  END IF;

  INSERT INTO public.mst_plan
    (product_id, plan_interval, duration_days, amount, currency, status, recurring_only)
  SELECT id, 'monthly', 30, 1000, 'INR', 'active', TRUE
    FROM public.mst_product
   WHERE slug IN ('career-toolkit', 'portfolio-review', 'career-roadmap',
                  'beevolve-premium', 'resume-architect')
     AND status = 'active' AND is_active
  ON CONFLICT (product_id) WHERE recurring_only AND status = 'active' DO NOTHING;

  IF (SELECT count(*) FROM public.mst_plan pl JOIN public.mst_product pr ON pr.id = pl.product_id
       WHERE pr.slug IN ('career-toolkit', 'portfolio-review', 'career-roadmap',
                         'beevolve-premium', 'resume-architect')
         AND pl.recurring_only AND pl.status = 'active' AND pl.plan_interval = 'monthly'
         AND pl.amount = 1000 AND pl.currency = 'INR' AND pl.duration_days = 30) <> 5 THEN
    RAISE EXCEPTION 'Expected five active INR 10 monthly fixture plans';
  END IF;
END $$;
