# Beevolve Authentication Module

## Project structure

- `Frontend/` — existing Beevolve UI, CSS, hero video and browser-side API calls.
- `Backend/` — FastAPI API backed by PostgreSQL.
- `supabase/schema.sql` — profiles table, RLS and signup trigger.

## Security architecture

The browser does **not** contain `SUPABASE_URL` or `SUPABASE_ANON_KEY` and does not initialize the Supabase JavaScript client.

Those values are stored only in:

`Backend/.env`

The browser communicates with FastAPI using `fetch()` and the backend communicates with Supabase.

Authentication sessions are stored in HttpOnly cookies so frontend JavaScript cannot read the access/refresh tokens.

## Local run

### Backend

Open a terminal in:

`Backend`

Copy `Backend/.env.example` to the untracked `Backend/.env`, then set the
PostgreSQL `DATABASE_URL`, JWT secrets, and any required email/OAuth settings.
Create the uv virtual environment and install dependencies:

    uv venv
    .\.venv\Scripts\Activate.ps1
    uv pip install -r requirements.txt

If PowerShell blocks script activation, run this once in PowerShell:

    Set-ExecutionPolicy -Scope CurrentUser RemoteSigned

The backend reads secrets from `Backend/.env` and non-secret defaults from
`Backend/config.yml`. Razorpay mode is selected with `APP_ENV`:

- `APP_ENV=development` (default) loads `Backend/dev.yml` and Razorpay Test
  credentials (`RAZORPAY_TEST_KEY_ID`, `RAZORPAY_TEST_KEY_SECRET`, and
  `RAZORPAY_TEST_WEBHOOK_SECRET`).
- `APP_ENV=production` loads `Backend/production.yml` and Razorpay Live
  credentials (`RAZORPAY_LIVE_KEY_ID`, `RAZORPAY_LIVE_KEY_SECRET`, and
  `RAZORPAY_LIVE_WEBHOOK_SECRET`).

Keep all credential values only in the untracked `Backend/.env` or deployment
environment. `Backend/.env.example` contains placeholders only. The selected
Key ID must match its mode (`rzp_test_...` or `rzp_live_...`).

Start FastAPI:

    uv run uvicorn main:app --reload

You can also start it after activation with:

    python -m uvicorn main:app --reload

API:

    http://127.0.0.1:8000

Swagger:

    http://127.0.0.1:8000/docs

### Payments

One-time payment order creation and verification are provided by
`/api/payments`. Active plans and PostgreSQL prices are returned by
`GET /api/subscriptions/plans`; checkout sends the selected PostgreSQL `plan_id`.
Autopay uses the matching environment-specific provider Plan ID. Existing
provider Plans must match the PostgreSQL plan amount and currency. Monthly
Autopay is offered only for a `monthly` PostgreSQL plan row; annual plan rows
remain one-time checkout options and cannot be used for monthly billing. A
monthly row and its own Test/Live Plan ID are required per service. To enable
separate Test and Live Plan IDs on an existing database, review and apply
`database/04_razorpay_environment_plan_ids.sql` through the normal database
change process; this project startup does not run it automatically.
For the local Beevolve Premium INR 1 monthly Test Plan, create a matching Plan in
your personal Razorpay Test account, replace the placeholder in
`database/05_seed_beevolve_premium_test_plan.sql`, and run that script in
pgAdmin's Query Tool. It updates only the identified Premium plan's
`provider_plan_id_test`; it does not change the price or Live Plan ID. The
legacy `RAZORPAY_PLAN_ID` environment variable is not used by the current
subscription route.

### PostgreSQL Setup Order (Fresh Database)

Run these SQL scripts in order against your PostgreSQL database (`beevolve_auth`):

1. `database/02_beevolve_postgres_standalone.sql` — creates all 14 core tables, triggers, Razorpay business functions, and base products/plans (`Career Toolkit`, `Portfolio Review`, `Career Roadmap`, `Beevolve Premium Plan`).
2. `database/04_razorpay_environment_plan_ids.sql` — ensures `provider_plan_id_test` and `provider_plan_id_live` columns and unique indexes exist on `mst_plan` (safe to re-run on existing DBs).
3. `database/04_resume_architect_pg.sql` — seeds `Resume Architect` product/plan and creates `resume_feature_limits`, `resumes`, `resume_downloads`, and `service_launch_tokens`.
4. `database/05_seed_beevolve_premium_test_plan.sql` — after replacing `REPLACE_WITH_MATCHING_PLAN_TEST_ID` with your Razorpay Test Mode INR 1 monthly Plan ID, sets `provider_plan_id_test` on `Beevolve Premium Plan`.

For Razorpay Autopay webhooks in Test Mode (`APP_ENV=development`), configure a webhook URL pointing to `<PUBLIC_TUNNEL_URL>/api/webhooks/razorpay` with secret matching `RAZORPAY_TEST_WEBHOOK_SECRET` and subscribe to `payment.authorized`, `payment.failed`, `payment.captured`, `subscription.authenticated`, `subscription.activated`, `subscription.pending`, `subscription.halted`, `subscription.charged`, `subscription.cancelled`, and `subscription.completed`. Checkout also verifies Autopay authorizations synchronously via `POST /api/subscriptions/verify` when returning from the Razorpay modal.

The registered user's email is stored in PostgreSQL and available to the
authenticated backend, but payment confirmation does not currently generate
an invoice or send invoice emails. SMTP configuration is currently used for
authentication emails only; invoice delivery needs a separately implemented
invoice workflow and its required provider configuration.

### Frontend

Use VS Code Live Server and open:

    http://127.0.0.1:5500/Frontend/index.html

After signing in, open **Explore services** from the dashboard. Each purchase
button opens the integrated checkout page at:

    http://127.0.0.1:5500/Frontend/checkout.html

The backend CORS configuration allows `127.0.0.1:5500` and `localhost:5500`.

## Authentication implemented

- Registration through FastAPI -> Supabase Auth
- Duplicate-account handling
- Email verification
- Login through FastAPI -> Supabase Auth
- HttpOnly access/refresh cookies
- Current-session check
- Refresh session
- Logout
- Forgot password
- Password reset page
- Google OAuth initiation
- Microsoft/Azure OAuth initiation
- OAuth callback token exchange into HttpOnly cookies
- Protected dashboard
- Profile retrieval through FastAPI -> Supabase PostgREST
- Dashboard service workspace with Resume Builder, Interview Prep and Notes Taker
- Individual career service checkout through Razorpay test mode

## Supabase setup

Run `supabase/schema.sql` in Supabase SQL Editor.

To get the values for `Backend/.env`, open your Supabase project at `https://app.supabase.com`, then go to **Project Settings -> API** (or **API Keys** in the newer dashboard). Copy **Project URL** into `SUPABASE_URL`. Copy the client-side **Publishable key** (or legacy **anon** key) into `SUPABASE_ANON_KEY`. Never put the `service_role` or secret key in this project or commit it.

For OAuth, enable Google and Microsoft/Azure providers in Supabase Authentication settings.

Add the local frontend callback URL to Supabase Redirect URLs:

    http://127.0.0.1:5500/Frontend/oauth-callback.html

For password reset:

    http://127.0.0.1:5500/Frontend/reset-password.html

Use the same URLs when deploying, replacing the local origin with the production frontend URL.

## Important

Do not commit `Backend/.env` to Git. The existing `.gitignore` excludes it.
