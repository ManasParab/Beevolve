ALTER TABLE public.invoice_outbox
  ADD COLUMN IF NOT EXISTS zoho_invoice_number TEXT;
