CREATE TABLE IF NOT EXISTS public.invoice_outbox (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  provider text NOT NULL DEFAULT 'razorpay',
  provider_mode text NOT NULL CHECK (provider_mode IN ('test', 'live')),
  provider_payment_id text NOT NULL,
  order_id uuid NOT NULL REFERENCES public.orders(id),
  customer_name text NOT NULL,
  customer_email text NOT NULL,
  service_name text NOT NULL,
  amount integer NOT NULL CHECK (amount > 0),
  currency text NOT NULL,
  paid_date date NOT NULL,
  state text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued','uncertain','done','review')),
  step text NOT NULL DEFAULT 'contact' CHECK (step IN ('contact','invoice','payment','email')),
  zoho_contact_id text,
  zoho_organization_id text,
  zoho_invoice_id text UNIQUE,
  zoho_payment_id text UNIQUE,
  attempts integer NOT NULL DEFAULT 0,
  next_attempt_at timestamptz NOT NULL DEFAULT now(),
  last_error text,
  UNIQUE (provider, provider_mode, provider_payment_id)
);

CREATE INDEX IF NOT EXISTS invoice_outbox_ready_idx
  ON public.invoice_outbox (next_attempt_at, id) WHERE state = 'queued';
