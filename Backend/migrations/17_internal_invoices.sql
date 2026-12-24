ALTER TABLE public.invoice_outbox
    ADD COLUMN IF NOT EXISTS engine text NOT NULL DEFAULT 'zoho' CHECK (engine IN ('zoho', 'internal')),
    ADD COLUMN IF NOT EXISTS invoice_number text UNIQUE,
    ADD COLUMN IF NOT EXISTS invoice_pdf bytea,
    ADD COLUMN IF NOT EXISTS purchase_details jsonb,
    ADD COLUMN IF NOT EXISTS email_state text NOT NULL DEFAULT 'disabled'
        CHECK (email_state IN ('disabled', 'queued', 'uncertain', 'sent', 'review')),
    ADD COLUMN IF NOT EXISTS email_sent_at timestamptz;

CREATE INDEX IF NOT EXISTS invoice_outbox_internal_ready_idx
    ON public.invoice_outbox (next_attempt_at, id)
    WHERE engine = 'internal' AND (state = 'queued' OR email_state = 'queued');

