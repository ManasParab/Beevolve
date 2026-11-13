-- Replace the placeholder after creating an INR 1 monthly Plan in your
-- personal Razorpay Test Mode account, then run this script in pgAdmin.
-- This updates only the identified Beevolve Premium plan's Test Plan ID.
DO $$
DECLARE
  v_provider_plan_id TEXT := 'REPLACE_WITH_MATCHING_PLAN_TEST_ID';
  v_updated_rows INTEGER;
BEGIN
  IF left(v_provider_plan_id, 5) <> 'plan_' THEN
    RAISE EXCEPTION 'Set a Razorpay Plan ID before running this seed.';
  END IF;

  UPDATE public.mst_plan pl
     SET provider_plan_id_test = v_provider_plan_id
    FROM public.mst_product pr
   WHERE pr.id = pl.product_id
     AND pr.slug = 'beevolve-premium'
     AND pr.name = 'Beevolve Premium Plan'
     AND pl.id = 'f2abd14c-a2af-422c-95aa-01a1502dde9c'
     AND pl.plan_interval = 'monthly'
     AND pl.duration_days = 30
     AND pl.amount = 100
     AND pl.currency = 'INR'
     AND pl.status = 'active'
     AND pr.status = 'active'
     AND pr.is_active = TRUE
     AND (
       pl.provider_plan_id_test IS NULL
       OR pl.provider_plan_id_test = v_provider_plan_id
     );

  GET DIAGNOSTICS v_updated_rows = ROW_COUNT;
  IF v_updated_rows <> 1 THEN
    RAISE EXCEPTION
      'Expected exactly one matching INR 1 Beevolve Premium plan; no Test Plan ID was changed.';
  END IF;
END;
$$;
