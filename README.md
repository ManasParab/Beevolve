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

#### Monthly Autopay setup

The local regression suite and signed synthetic webhook tests cover checkout,
duplicate protection, and renewal processing. Team testing still needs to
confirm genuine Razorpay Test webhook delivery and signature verification,
capture of the first recurring payment, and automatic renewal with the
expected expiry and next billing date. Verify these without manually
reconciling the test payments.

For the normal local setup, serve the repository root on port 5500 and run
FastAPI on port 8000. Use `127.0.0.1` consistently for both URLs. Set
`FRONTEND_URL=http://127.0.0.1:5500/Frontend`,
`BACKEND_URL=http://127.0.0.1:8000`, and `COOKIE_SECURE=false` for local HTTP.
Keep your existing database connection and authentication settings.
If the frontend server serves the `Frontend` directory itself, open
`http://127.0.0.1:5500/index.html` and set
`FRONTEND_URL=http://127.0.0.1:5500`. The configured frontend URL must resolve
to the same directory as `reset-password.html` so emailed reset links work.

For an existing standalone `beevolve_auth`, take a backup and confirm the
target database in pgAdmin. Apply only the additive migrations in this order:
`04_razorpay_environment_plan_ids.sql`, then `06_recurring_checkout_plans.sql`.
Apply `08_recurring_checkout_reference.sql` before using recurring checkout.
It adds order metadata so unfinished Autopay checkout can be resumed safely.
An older pending order without a stored provider reference requires review
before another recurring enrollment is allowed for the same product.
If Razorpay creation times out, keep the pending reservation. In Test Mode,
find the subscription whose notes contain that exact local order ID. Confirm
the same account, plan, amount and currency before backfilling
`checkout_subscription_id` and `checkout_razorpay_mode` under the same
user/product advisory lock. A created subscription can then be resumed. If
Razorpay confirms that the request did not create a subscription and cannot
still complete, support can mark only that unlinked, unpaid reservation
`failed` under the same lock. An ambiguous timeout alone is insufficient
evidence to release the reservation.
The second migration leaves existing plans eligible for one-time checkout.
Keep the ₹10 seed fixture in the isolated QA database. Add monthly rows to a
teammate's local database only after agreeing on the prices for that database.

1. On your development database, apply the Razorpay environment Plan ID migration
   if needed, then apply `database/06_recurring_checkout_plans.sql` followed by
   `database/08_recurring_checkout_reference.sql`.
2. Register the paid service in `mst_product` and configure its one-time plan
   in `mst_plan` as usual. Keep existing plan prices and access periods intact.
3. After monthly pricing is approved, add an active plan for the same product
   with `recurring_only = TRUE`, `plan_interval = 'monthly'`, and the approved
   amount in minor units, currency and access duration. Keep one active
   recurring-only plan per product. An existing approved monthly plan can
   retain its current checkout behavior and be linked directly.
4. In Razorpay Test Mode, reuse a matching monthly Plan if one exists. If none
   exists, obtain approval before creating one. From `Backend`, with
   `APP_ENV=development`, run:

       python -m provision_razorpay_plan <postgres-plan-uuid> --provider-plan-id <razorpay-test-plan-id>

   The command verifies the ID, price, currency and single-month billing interval.
   Run it without the flag to revalidate an already linked plan. The command
   only reads Razorpay Test Plans and writes the local Test Plan ID. Live IDs
   remain separate. Changing PostgreSQL pricing does not change a Razorpay Plan.
   Teammates using the same Razorpay Test account can link the same provider
   IDs in their own databases. With separate accounts, check that account's
   existing Plans first and reuse a match before creating a new one. Each local
   database requires a distinct provider Plan ID for each linked plan row.

For Google sign-in, set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` privately.
Set `GOOGLE_REDIRECT_URI=http://127.0.0.1:8000/api/auth/oauth/google/callback`
and register that exact URI on the Google OAuth client. Restart FastAPI after
changing local configuration. For password reset, use **Forgot password** on
the login page. The backend sends the reset link through its configured SMTP
account, and the link opens under `FRONTEND_URL`.

5. Open the services catalog, choose the service, and confirm checkout displays
   the one-time price with Monthly Autopay unchecked. Select it to verify the
   monthly price and consent for 12 payments. Use Test credentials for checkout
   and webhook verification. Future products appear from the active plan catalog.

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
