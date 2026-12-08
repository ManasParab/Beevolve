CREATE TABLE IF NOT EXISTS public.zoho_customer_contacts (
  user_id uuid NOT NULL REFERENCES public.users(id),
  provider_mode text NOT NULL CHECK (provider_mode IN ('test', 'live')),
  organization_id text NOT NULL,
  contact_id text,
  PRIMARY KEY (user_id, provider_mode, organization_id),
  UNIQUE (provider_mode, organization_id, contact_id)
);
