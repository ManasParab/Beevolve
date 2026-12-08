-- Track a Razorpay subscription before its first payment.
ALTER TABLE public.orders
  ADD COLUMN IF NOT EXISTS checkout_subscription_id TEXT,
  ADD COLUMN IF NOT EXISTS checkout_razorpay_mode TEXT;
