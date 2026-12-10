-- Store the overall autopay/mandate expiry date separately from the current billing cycle expires_at.
ALTER TABLE public.subscriptions
  ADD COLUMN IF NOT EXISTS autopay_expires_at TIMESTAMPTZ;

UPDATE public.subscriptions s
   SET autopay_expires_at = COALESCE(
           s.autopay_expires_at,
           s.starts_at + (COALESCE(pl.duration_days, 30) * 12) * INTERVAL '1 day'
       ),
       next_charge_at = COALESCE(
           s.next_charge_at,
           CASE WHEN s.subscription_status = 'active' THEN s.expires_at ELSE NULL END
       )
  FROM public.mst_plan pl
 WHERE pl.id = s.plan_id
   AND s.auto_renew = TRUE
   AND s.starts_at IS NOT NULL;
