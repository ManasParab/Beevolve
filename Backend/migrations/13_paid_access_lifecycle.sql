-- Replace functions only. Existing records are preserved.
CREATE OR REPLACE FUNCTION public.apply_payment_success(
  p_provider_order_id   TEXT,
  p_provider_payment_id TEXT,
  p_payment_mode        TEXT    DEFAULT NULL,
  p_amount              INTEGER DEFAULT NULL,
  p_signature_verified  BOOLEAN DEFAULT FALSE
)
RETURNS UUID
LANGUAGE plpgsql
SET search_path = public
AS $$
DECLARE
  v_order public.orders%ROWTYPE;
  v_first BOOLEAN;
  v_mode  TEXT;
BEGIN
  SELECT * INTO v_order FROM public.orders
   WHERE provider_order_id = p_provider_order_id FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'ORDER_NOT_FOUND: %', p_provider_order_id USING ERRCODE = 'P0002';
  END IF;

  IF p_amount IS NOT NULL AND p_amount <> v_order.amount THEN
    RAISE EXCEPTION 'AMOUNT_MISMATCH: order % expects %, got %', v_order.id, v_order.amount, p_amount
      USING ERRCODE = 'P0003';
  END IF;

  v_mode := CASE LOWER(COALESCE(p_payment_mode, ''))
              WHEN 'emandate'   THEN 'e-mandate'
              WHEN 'e-mandate'  THEN 'e-mandate'
              WHEN 'card'       THEN 'card'
              WHEN 'upi'        THEN 'upi'
              WHEN 'netbanking' THEN 'netbanking'
              ELSE NULL END;

  v_first := (v_order.order_status <> 'placed');

  UPDATE public.orders
     SET order_status        = 'placed',
         payment_status      = 'credited',
         provider_payment_id = COALESCE(provider_payment_id, p_provider_payment_id),
         payment_mode        = COALESCE(v_mode, payment_mode),
         signature_verified  = signature_verified OR COALESCE(p_signature_verified, FALSE)
   WHERE id = v_order.id;

  IF v_first THEN
    -- Serialize extensions for this customer and product across orders.
    PERFORM pg_advisory_xact_lock(hashtextextended(
      'recurring:' || v_order.user_id::text || ':' || product_id::text, 0))
    FROM (SELECT DISTINCT p.product_id FROM public.order_items oi
          JOIN public.mst_plan p ON p.id = oi.plan_id
          WHERE oi.order_id = v_order.id ORDER BY p.product_id) products;

    INSERT INTO public.subscriptions
      (user_id, product_id, plan_id, order_id, subscription_status, starts_at, expires_at, auto_renew)
    SELECT v_order.user_id, p.product_id, oi.plan_id, v_order.id, 'active',
           period.starts_at, period.starts_at + make_interval(days => p.duration_days), FALSE
      FROM public.order_items oi
      JOIN public.mst_plan p ON p.id = oi.plan_id
      CROSS JOIN LATERAL (
        SELECT GREATEST(NOW(), MAX(s.expires_at)) AS starts_at
        FROM public.subscriptions s
        WHERE s.user_id = v_order.user_id AND s.product_id = p.product_id
          AND s.status = 'active' AND s.subscription_status = 'active'
      ) period
     WHERE oi.order_id = v_order.id
    ON CONFLICT (order_id, plan_id) DO NOTHING;

    IF v_order.coupon_id IS NOT NULL THEN
      UPDATE public.mst_coupon SET times_redeemed = times_redeemed + 1 WHERE id = v_order.coupon_id;
    END IF;
  END IF;

  RETURN v_order.id;
END;
$$;

CREATE OR REPLACE FUNCTION public.apply_subscription_status(
  p_provider_subscription_id TEXT,
  p_provider_status          TEXT,
  p_charge_at                TIMESTAMPTZ DEFAULT NULL
)
RETURNS UUID
LANGUAGE plpgsql
SET search_path = public
AS $$
DECLARE v_id UUID;
BEGIN
  UPDATE public.subscriptions s
     SET auth_status         = p_provider_status,
         subscription_status = CASE
                                 WHEN p_provider_status = 'cancelled' AND s.expires_at > NOW() THEN s.subscription_status
                                 WHEN p_provider_status = 'cancelled' THEN 'cancelled'
                                 WHEN p_provider_status = 'completed' AND s.expires_at > NOW() THEN s.subscription_status
                                 WHEN p_provider_status = 'completed' THEN 'expired'
                                 WHEN p_provider_status = 'halted' AND s.expires_at > NOW() THEN s.subscription_status
                                 WHEN p_provider_status = 'halted' THEN 'expired'
                                 ELSE s.subscription_status END,
         auto_renew          = (p_provider_status IN ('active','authenticated')),
         next_charge_at      = CASE WHEN p_provider_status IN ('cancelled','completed','halted') THEN NULL ELSE COALESCE(p_charge_at, s.next_charge_at) END
   WHERE s.provider_subscription_id = p_provider_subscription_id
     AND NOT (COALESCE(s.auth_status, '') IN ('cancelled','completed')
              AND p_provider_status NOT IN ('cancelled','completed'))
     AND NOT (s.subscription_status IN ('cancelled','refunded')
              AND p_provider_status IN ('created','authenticated','active','pending'))
  RETURNING s.id INTO v_id;
  RETURN v_id;
END;
$$;
