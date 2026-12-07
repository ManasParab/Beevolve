-- ============================================================================
-- Resume Architect PostgreSQL Migration for beevolve_auth
-- Replaces SQLite resume_maker.db with unified PostgreSQL tables & product seed.
-- Safe to re-run (IF NOT EXISTS / ON CONFLICT DO NOTHING).
-- ============================================================================

-- 1. Seed Resume Architect as a purchasable product & plan
INSERT INTO public.mst_product (slug, name, category, ai_provider, is_active, status)
VALUES ('resume-architect', 'Resume Architect', 'Career Tools', 'openrouter', TRUE, 'active')
ON CONFLICT (slug) DO NOTHING;

INSERT INTO public.mst_plan (
  product_id, plan_interval, duration_days, amount, currency, status
)
SELECT pr.id, 'monthly', 30, 100, 'INR', 'active'
  FROM public.mst_product pr
 WHERE pr.slug = 'resume-architect'
   AND NOT EXISTS (
     SELECT 1 FROM public.mst_plan pl WHERE pl.product_id = pr.id AND pl.status = 'active'
   );

-- 2. Resume feature limits per plan
CREATE TABLE IF NOT EXISTS public.resume_feature_limits (
  id                     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  plan_id                UUID NOT NULL UNIQUE REFERENCES public.mst_plan(id) ON DELETE CASCADE,
  daily_download_limit   INTEGER NOT NULL DEFAULT 10,
  monthly_download_limit INTEGER NOT NULL DEFAULT 100,
  allowed_formats        JSONB NOT NULL DEFAULT '["pdf","docx","txt"]'::jsonb,
  watermark_required     BOOLEAN NOT NULL DEFAULT FALSE,
  ai_audit_limit         INTEGER NOT NULL DEFAULT 50,
  created_date           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_date           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  status                 TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','inactive'))
);

-- Seed feature limits for Resume Architect, Career Toolkit, and Beevolve Premium Plan
INSERT INTO public.resume_feature_limits (
  plan_id, daily_download_limit, monthly_download_limit, allowed_formats,
  watermark_required, ai_audit_limit, status
)
SELECT pl.id, 25, 250, '["pdf","docx","txt"]'::jsonb, FALSE, 100, 'active'
  FROM public.mst_plan pl
  JOIN public.mst_product pr ON pr.id = pl.product_id
 WHERE pr.slug IN ('resume-architect', 'career-toolkit', 'beevolve-premium')
ON CONFLICT (plan_id) DO NOTHING;

-- 3. Saved resumes per user
CREATE TABLE IF NOT EXISTS public.resumes (
  id                     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id                UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
  title                  TEXT NOT NULL DEFAULT 'Untitled Resume',
  detected_domain        TEXT,
  target_job_description TEXT,
  resume_recipe          JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_date           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_date           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  status                 TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','archived','deleted'))
);

CREATE INDEX IF NOT EXISTS idx_resumes_user_id ON public.resumes(user_id);

-- 4. Resume download audit log
CREATE TABLE IF NOT EXISTS public.resume_downloads (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id       UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
  resume_id     UUID REFERENCES public.resumes(id) ON DELETE SET NULL,
  export_format TEXT NOT NULL,
  template_name TEXT,
  created_date  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  status        TEXT NOT NULL DEFAULT 'completed' CHECK (status IN ('completed','failed'))
);

CREATE INDEX IF NOT EXISTS idx_resume_downloads_user_date
  ON public.resume_downloads(user_id, created_date DESC);

-- 5. One-time encrypted service launch tokens (anti-copy / anti-replay)
CREATE TABLE IF NOT EXISTS public.service_launch_tokens (
  jti          UUID PRIMARY KEY,
  user_id      UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
  service_slug TEXT NOT NULL,
  expires_at   TIMESTAMPTZ NOT NULL,
  used_at      TIMESTAMPTZ,
  created_date TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_service_launch_tokens_user
  ON public.service_launch_tokens(user_id, service_slug);
