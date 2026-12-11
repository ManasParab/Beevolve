ALTER TABLE public.notifications
  ADD COLUMN IF NOT EXISTS event_key text,
  ADD COLUMN IF NOT EXISTS message text,
  ADD COLUMN IF NOT EXISTS product_id uuid REFERENCES public.mst_product(id),
  ADD COLUMN IF NOT EXISTS read_at timestamptz,
  ADD COLUMN IF NOT EXISTS simulated boolean NOT NULL DEFAULT false;
CREATE UNIQUE INDEX IF NOT EXISTS notifications_event_key_uk
  ON public.notifications(user_id, event_key, channel);
