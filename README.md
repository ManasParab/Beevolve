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

## Razorpay setup and testing

### Local Development & Test Mode Setup

These commands are for development with Razorpay Test credentials. Production
uses its own database, Live credentials, and deployment procedure.

Create a dedicated, blank UTF-8 PostgreSQL database on loopback. Use pgAdmin or
run this as a PostgreSQL administrator:

```sql
CREATE DATABASE beevolve_test WITH TEMPLATE template0 ENCODING 'UTF8';
```

From the repository root, use the existing backend virtual environment and
copy `Backend/.env.example` to `Backend/.env` only if the destination is absent.
Set `DATABASE_URL` to the new Test database, generate private JWT secrets, set
`APP_ENV=development`, and use your own Razorpay Test key pair. Keep the
standard local frontend/backend URL settings. Configure `RAZORPAY_TEST_WEBHOOK_SECRET`
only for an actual Test webhook endpoint. For signup and password reset set
`SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD` and optionally
`SMTP_FROM_EMAIL`. For Resume Architect AI, configure `GEMINI_API_KEY` and
optionally `GEMINI_MODEL`.

Run these from `Backend` with the environment activated:

```powershell
python -m local_test_setup prepare
python -m local_test_setup link <resume-plan> <toolkit-plan> <portfolio-plan> <roadmap-plan>
```

Replace the placeholders with four distinct existing Razorpay Test plan IDs
from the account that issued your keys. Each plan must charge ₹5 INR monthly
with interval 1. Beevolve uses 12 billing cycles. The command verifies and
links the existing plans and configures ₹10 for 30 days and ₹50 for 365 days.
It never creates a Razorpay plan. `prepare` applies missing migrations
transactionally, recording them in the Test database so it can be rerun.
It refuses existing databases initialized outside the script. Back up the Test
database before changing a setup that already contains purchases.

Start each command in a separate terminal from `Backend`:

```powershell
python -m local_test_setup api
python -m local_test_setup web
python -m local_test_setup invoice
python -m local_test_setup reminders
```

The last two are optional. For invoices set `ZOHO_INVOICING_ENABLED=true`
before starting FastAPI and configure all five `ZOHO_TEST_*` variables from
the example. Set `ZOHO_TEST_EMAIL_RECIPIENT` to an inbox you control
and restart the worker after changing it. The worker sends the paid receipt and
PDF only to this configured address. The invoice uses the purchaser name,
Beevolve ownership, purchased service, and verified amount from PostgreSQL.
Zoho Test contacts use the controlled address for email and PostgreSQL retains
the actual purchaser email. The authenticated owner can view and download the
paid invoice from Manage Subscription regardless of receipt email delivery.
Legacy `ZOHO_*` names need to be mapped explicitly. Leave invoicing disabled if Zoho is unavailable.
The reminder command disables scheduled email. After creating and verifying a local Test customer, seed two labeled simulated
notices without sending email:

```powershell
python -m local_test_setup notices <verified-customer-email>
```

Open [Beevolve](http://127.0.0.1:5500/Frontend/index.html) and
[database health](http://127.0.0.1:8000/api/health/db).

### 1. Prepare PostgreSQL

For a fresh local database, run `database/02_beevolve_postgres_standalone.sql`,
then `database/04_resume_architect_pg.sql` for Resume Architect. For an existing
database, back it up and run only the applicable additive migrations below.

1. `database/04_razorpay_environment_plan_ids.sql` if the mode-specific columns
   or indexes are missing.
2. `database/06_recurring_checkout_plans.sql` to add recurring-only plans while
   retaining existing one-time plans and access periods.
3. `database/08_recurring_checkout_reference.sql` to track and resume pending
   Autopay checkouts.

`database/07_seed_local_test_monthly_plans.sql` is optional and restricted to
`beevolve_autopay_test`. The older Premium-only seed `05` is optional for the
legacy ₹1 monthly fixture. Use the provisioning command below for new plans.

For the subscription dashboard, apply the following after the prerequisites
above. Back up the target database and use `psql -v ON_ERROR_STOP=1 -f <file>`
or run each file in pgAdmin in this order:

1. `database/09_zoho_invoice_outbox.sql`
2. `database/10_zoho_customer_contacts.sql`
3. `Backend/migrations/11_autopay_expires_at.sql` and
   `Backend/migrations/12_ai_credits_tracking.sql` if not already applied (follow the
   actual filenames in that directory).
4. `Backend/migrations/13_paid_access_lifecycle.sql`
5. `Backend/migrations/14_invoice_number.sql`
6. `Backend/migrations/15_test_manual_plan_variants.sql` for local Test pricing.
7. `Backend/migrations/16_subscription_notifications.sql`

Migration 15 adds a scoped catalog column and local Test plan rows. Skip it on
production databases. The checkout queries support databases without that
column and exclude Test-scoped rows when using Live credentials. Migration 14
does not create invoices or backfill historical invoice numbers.

### 2. Configure and start Test Mode

Use the [backend setup above](#backend) to install dependencies and configure
`DATABASE_URL` and `JWT_SECRET_KEY`. In your private `Backend/.env`, set:

```dotenv
APP_ENV=development
RAZORPAY_TEST_KEY_ID=rzp_test_<key_id>
RAZORPAY_TEST_KEY_SECRET=<test_api_key_secret>
RAZORPAY_TEST_WEBHOOK_SECRET=<test_webhook_signing_secret>
BACKEND_URL=http://127.0.0.1:8000
FRONTEND_URL=http://127.0.0.1:5500/Frontend
COOKIE_SECURE=false
```

Start FastAPI from `Backend` with `uv run uvicorn main:app --reload` as above.
In another terminal, serve the repository root with:

```powershell
python -m http.server 5500 --bind 127.0.0.1
```

Open [Beevolve](http://127.0.0.1:5500/Frontend/index.html). If Live Server
serves the `Frontend` directory itself, open
[the root login page](http://127.0.0.1:5500/index.html) and set
`FRONTEND_URL=http://127.0.0.1:5500` so reset links use the correct path.

### 3. Link Test Plans

Register services in `mst_product` and keep their one-time rows in `mst_plan`.
For monthly billing, add one active row per product with
`recurring_only = TRUE`, `plan_interval = 'monthly'`, the agreed amount in
minor units, currency, and access duration. Reuse a matching Razorpay Test
Plan with a one-month interval, identical amount, and identical currency.
Create a Test Plan only if no approved match exists.

From `Backend`, run:

```powershell
uv run python -m provision_razorpay_plan "<postgres-plan-uuid>" --provider-plan-id "<razorpay-test-plan-id>"
```

The helper validates and stores the Test ID. Omit the flag to revalidate a
linked plan. Each linked row in a database needs a distinct provider Plan ID.
Teammates using the same Razorpay Test account can reuse those IDs in their
own databases. PostgreSQL price edits do not update Razorpay Plans.

If creation times out, retain the reservation. Support can recover a provider
reference by matching the exact local order ID in the subscription notes,
account, plan, amount, and currency. Update the reference under the same
user/product lock, or release the unpaid reservation only after Razorpay
confirms it created no subscription and cannot still complete the request.

### 4. Connect Test webhooks

1. Run a loopback proxy that accepts only `POST /api/webhooks/razorpay` and
   forwards the original body, `X-Razorpay-Signature`, and
   `X-Razorpay-Event-Id` headers to FastAPI. Reject other routes. Start
   `cloudflared tunnel --url http://127.0.0.1:<proxy-port>` and keep it running.
2. In Razorpay Dashboard **Test Mode**, set the webhook URL to
   `https://<tunnel-host>/api/webhooks/razorpay`. Use the same signing secret as
   `RAZORPAY_TEST_WEBHOOK_SECRET`. Update the Dashboard URL when the tunnel changes.
3. Enable `payment.authorized`, `payment.failed`, `payment.captured`,
   `subscription.authenticated`, `subscription.activated`,
   `subscription.pending`, `subscription.halted`, `subscription.charged`,
   `subscription.cancelled`, and `subscription.completed`.
4. Verify an actual delivery in the Razorpay webhook log. Expect HTTP 2xx
   and a matching processed event in Beevolve. Use a Test redelivery when available.

### 5. Test checkout

Use only Razorpay Test instruments:

| Method | Test details |
| --- | --- |
| Card | Domestic Visa `4718 6091 0820 4366`, any future expiry and a dummy CVV. Choose **Success** if prompted by the mock bank page. [Subscription test card](https://razorpay.com/docs/payments/subscriptions/test/#test-card-details) |
| UPI | Where Checkout offers a simulated UPI ID field, use `success@razorpay` or `failure@razorpay`. These are documented for Test Checkout. Availability in subscription checkout depends on the offered payment methods. [Test Checkout details](https://razorpay.com/docs/payments/server-integration/nodejs/integration-steps/) |
| eMandate | Use the Test flow offered for your account. The subscription testing guide provides no universal dummy bank credentials. A ₹0 authorization can leave the first invoice unpaid and must leave access pending. [Supported methods](https://razorpay.com/docs/payments/subscriptions/supported-payment-methods/) |

1. **One-time:** Sign in, open **Explore services**, choose a service, and leave
   **Monthly Autopay** unchecked. Confirm the one-time price, complete Test
   Checkout, then check **Payments** in Razorpay for the captured amount.
   Beevolve should show access for the plan's original validity with auto-renew off.
2. **Monthly Autopay:** Select the checkbox, confirm the monthly price and
   consent for 12 payments, and complete Test authorization. In Razorpay
   **Subscriptions**, verify the paid invoice and captured first payment before
   expecting `active`, `paid_count: 1`, and a next billing date. Beevolve should
   then show active access and auto-renew. A mandate-only authorization should
   show a pending first-payment message and leave paid access disabled.
3. **Renewal:** Once the first payment is captured, use Razorpay's documented
   **Charge this now** simulator when available. Confirm a successful charge
   advances Beevolve's expiry and next billing date exactly once. A failed
   renewal should leave the paid expiry unchanged. Check automatic recording
   via the webhook without manual reconciliation. [Subscription test procedure](https://razorpay.com/docs/payments/subscriptions/test/)

### Production checklist and pending checks

- Set `APP_ENV=production` and configure `RAZORPAY_LIVE_KEY_ID`,
  `RAZORPAY_LIVE_KEY_SECRET`, and `RAZORPAY_LIVE_WEBHOOK_SECRET` privately.
- Confirm approved production prices and link matching Live Plans in
  `provider_plan_id_live`. Keep the QA seed and Test Plan IDs out of Live setup.
- Register a permanent HTTPS webhook URL and verify Live event configuration.
- Before release, finish Test verification of first recurring payment capture,
  genuine webhook signatures and processing, and automatic renewal. Synthetic
  webhook tests passed, but these provider flows remain pending.
- Zoho Test Invoice is available with the optional worker described below. SMTP currently
  handles authentication emails only.

### Local Google sign-in and password reset

For Google sign-in, set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` privately.
Set `GOOGLE_REDIRECT_URI=http://127.0.0.1:8000/api/auth/oauth/google/callback`
and register that exact URI on the Google OAuth client. Restart FastAPI after
changing local configuration. For password reset, use **Forgot password** on
the login page. The backend sends the reset link through its configured SMTP
account, and the link opens under `FRONTEND_URL`.


## Zoho Invoice automation (SCRUM-46)

Back up PostgreSQL and apply `database/09_zoho_invoice_outbox.sql` after the
payment migrations. It starts empty and does not queue historical purchases.
Apply `database/10_zoho_customer_contacts.sql` before restarting the worker.
New jobs reuse one contact per Beevolve user, payment environment, and Zoho
organization, even when the user's name or email changes. Historical contacts
and invoices are left as they are. Receipts include a paid PDF and are sent
only after Zoho confirms a zero balance.
One-time Test checkout, contact mapping, and paid receipt delivery were
verified against Zoho. Genuine Razorpay renewal webhook delivery and
automatic renewal invoicing still need end-to-end testing. Zoho may add
email elements through organization settings, so check the received PDF
and receipt layout during acceptance testing.
The feature is disabled by default and runs only in development with Razorpay
Test credentials. Keep Live invoicing disabled.

Configure the `ZOHO_TEST_*` placeholders in `Backend/.env.example` privately in
`Backend/.env`. Use a dedicated Zoho Invoice India organization, an offline
OAuth refresh token with Contacts create, Invoices create/read and Customer
Payments create access, and a controlled email address. Confirm the sender,
INR currency, and zero-tax test configuration. Test email goes only to
`ZOHO_TEST_EMAIL_RECIPIENT`. The purchaser's actual email stays in PostgreSQL.

Set `ZOHO_INVOICING_ENABLED=true`, restart FastAPI, and from `Backend` run
`uv run python -m invoice_worker` or add `--once` to drain ready steps.
Verify a new captured Test purchase produces one outbox row with a Zoho
invoice ID, payment ID and `done` status. Replay its verification and verify
there is still one invoice, one payment and one email. A captured renewal
has its own payment reference and invoice. A ₹0 mandate does not queue one.

Definite temporary rejections are retried with backoff. An `uncertain` job
may have completed its last write at Zoho. Before requeuing it, inspect the
contact or invoice and payment reference, or the invoice's email history.
Record a confirmed result and advance the completed step. Requeue the same
step only after confirming that no write occurred. Jobs in `review` need
configuration or data validation before retrying. Do not change a job's Zoho
organization after it has started.
For an uncertain contact creation, verify the contact in Zoho before filling
its ID in `zoho_customer_contacts` and requeuing the job. Clear an unresolved
contact reservation only after confirming that the original write did not
occur and cannot still complete.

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


### Local Test subscription reminders

After migration 16, set `BEEVOLVE_REMINDERS_SINCE` to a timezone-aware ISO
timestamp representing the start of the test run, then run
`python -m subscription_reminders` from `Backend`. The worker only starts in
development with Razorpay Test credentials. To deliver scheduled reminder email,
set `BEEVOLVE_REMINDER_EMAIL_USER_ID` to the UUID of a dedicated Test user and
use the existing SMTP settings and controlled `ZOHO_TEST_EMAIL_RECIPIENT`.
Leave the user ID blank to disable scheduled email. Use a dedicated Test
database and do not import Test users or notification records into production.

Zoho invoicing remains off by default and the current worker is Test-only.
Genuine Razorpay webhook delivery, initial recurring capture and automatic
renewal still require end-to-end acceptance. Lifecycle-triggered payment
failure, renewal and cancellation notices are not yet wired up.
