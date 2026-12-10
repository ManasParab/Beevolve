-- Rewire the 25-credit quota from exports to AI usage; exports become unlimited.
CREATE TABLE IF NOT EXISTS public.resume_ai_usage (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    action_type TEXT NOT NULL,
    credits_used INTEGER NOT NULL DEFAULT 1,
    model TEXT,
    status TEXT NOT NULL DEFAULT 'completed',
    created_date TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_resume_ai_usage_user_date
    ON public.resume_ai_usage (user_id, created_date DESC);

UPDATE public.resume_feature_limits
   SET ai_audit_limit = 25,
       daily_download_limit = -1,
       monthly_download_limit = -1,
       updated_date = NOW();
