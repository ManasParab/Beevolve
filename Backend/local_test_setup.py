"""Prepare a dedicated local Beevolve Test database and run local services."""
import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
import sys

import razorpay

from config import settings
from database import open_connection
from provision_razorpay_plan import link_test_plan
from razorpay_plans import matches_monthly_plan
from subscription_reminders import record

BACKEND = Path(__file__).resolve().parent
ROOT = BACKEND.parent
SERVICES = ("resume-architect", "career-toolkit", "portfolio-review", "career-roadmap")
MIGRATIONS = (
    "database/04_resume_architect_pg.sql", "database/04_razorpay_environment_plan_ids.sql",
    "database/06_recurring_checkout_plans.sql", "database/08_recurring_checkout_reference.sql",
    "database/09_zoho_invoice_outbox.sql", "database/10_zoho_customer_contacts.sql",
    "Backend/migrations/11_autopay_expires_at.sql", "Backend/migrations/12_ai_credits_tracking.sql",
    "Backend/migrations/13_paid_access_lifecycle.sql", "Backend/migrations/14_invoice_number.sql",
    "Backend/migrations/15_test_manual_plan_variants.sql", "Backend/migrations/16_subscription_notifications.sql",
    "Backend/migrations/17_internal_invoices.sql", "Backend/migrations/18_ai_credit_purchases.sql",
)


def check_database(conn):
    row = conn.execute("SELECT current_database() AS name, host(inet_server_addr()) AS host, current_setting('server_encoding') AS encoding").fetchone()
    test_name = row["name"] == "beevolve_test" or row["name"].startswith(("beevolve_test_", "beevolve_demo_"))
    if not test_name or row["host"] not in ("127.0.0.1", "::1") or row["encoding"] != "UTF8":
        raise SystemExit("Use a local UTF-8 database named beevolve_test or beevolve_test_<name>.")


def migrate(conn):
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('beevolve-presenter-setup'))")
        conn.execute("SET LOCAL lock_timeout = '5s'")
        state = conn.execute("""SELECT to_regclass('public.beevolve_demo_migrations') AS ledger,
                                (SELECT count(*) FROM pg_tables WHERE schemaname='public') AS tables""").fetchone()
        if not state["ledger"] and state["tables"]:
            raise SystemExit("Use a blank Test database or one already initialized by this command.")
        conn.execute("CREATE TABLE IF NOT EXISTS public.beevolve_demo_migrations (path text PRIMARY KEY)")
        for path in ("database/02_beevolve_postgres_standalone.sql", *MIGRATIONS):
            if not conn.execute("SELECT 1 FROM public.beevolve_demo_migrations WHERE path=%s", (path,)).fetchone():
                conn.execute((ROOT / path).read_text(encoding="utf-8-sig"))
                conn.execute("INSERT INTO public.beevolve_demo_migrations VALUES (%s)", (path,))


def configure_prices(conn, ids):
    provider = razorpay.Client(auth=(settings.razorpay_key_id, settings.razorpay_key_secret))
    if len(set(ids)) != len(SERVICES):
        raise SystemExit("Supply four distinct existing Razorpay Test plan IDs.")
    for provider_id in ids:
        if not matches_monthly_plan(provider.plan.fetch(provider_id, timeout=6), provider_id, {"amount": 500, "currency": "INR"}):
            raise SystemExit("Every provider plan must charge INR 500 paise once a month.")
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('beevolve-presenter-setup'))")
        old_index = conn.execute("SELECT to_regclass('public.mst_plan_test_manual_duration_uk') AS existing").fetchone()
        if old_index["existing"]:
            conn.execute("DROP INDEX public.mst_plan_test_manual_duration_uk")
        conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS mst_plan_demo_active_manual_uk ON public.mst_plan(product_id,duration_days)
                        WHERE checkout_scope='test' AND NOT recurring_only AND status='active'""")
        for slug, provider_id in zip(SERVICES, ids):
            product = conn.execute("SELECT id FROM public.mst_product WHERE slug=%s AND is_active", (slug,)).fetchone()["id"]
            for days, amount, interval, recurring in ((30, 500, "monthly", True), (30, 1000, "monthly", False), (365, 5000, "annual", False)):
                params = (product, days, recurring)
                old = conn.execute("""SELECT id,amount,currency FROM public.mst_plan WHERE product_id=%s AND duration_days=%s
                    AND recurring_only=%s AND status='active' AND (recurring_only OR checkout_scope='test')""", params).fetchone()
                if old and (old["amount"], old["currency"]) != (amount, "INR"):
                    conn.execute("UPDATE public.mst_plan SET status='inactive' WHERE id=%s", (old["id"],))
                    old = None
                if not old:
                    old = conn.execute("""INSERT INTO public.mst_plan(product_id,duration_days,amount,currency,plan_interval,recurring_only,checkout_scope)
                     VALUES (%s,%s,%s,'INR',%s,%s,'test') RETURNING id""", (product, days, amount, interval, recurring)).fetchone()
                if recurring:
                    link_test_plan(conn, provider, old["id"], provider_id)


def seed_notices(conn, email):
    user = conn.execute("SELECT id FROM public.users WHERE lower(email)=lower(%s) AND email_verified", (email,)).fetchone()
    if not user:
        raise SystemExit("Sign up and verify the local Test account first.")
    with conn.cursor() as cur:
        for slug, key, message in (
            ("portfolio-review", "one", "Portfolio Review — Expiring soon: Your access expires in 1 day. Renew to continue using this service."),
            ("career-roadmap", "seven", "Career Roadmap — Renewal reminder: Your access expires in 7 days. Renew before your subscription ends."),
        ):
            product = cur.execute("SELECT id FROM public.mst_product WHERE slug=%s", (slug,)).fetchone()
            record(cur, user["id"], product["id"], f"presenter:expiry:{key}", message, simulated=True, email=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "link", "notices", "api", "web", "invoice", "reminders"))
    parser.add_argument("values", nargs="*")
    args = parser.parse_args()
    if settings.app_env != "development" or settings.razorpay_mode != "test" or not settings.razorpay_key_id.startswith("rzp_test_"):
        parser.error("Configure development and Razorpay Test credentials.")
    with open_connection() as conn:
        check_database(conn)
        conn.commit()
        if args.action == "prepare" and not args.values:
            migrate(conn)
            return
        if args.action == "link" and len(args.values) == 4:
            configure_prices(conn, args.values)
            return
        if args.action == "notices" and len(args.values) == 1:
            seed_notices(conn, args.values[0])
            return
    launches = {
        "api": (BACKEND, ["uvicorn", "main:app", "--host", "127.0.0.1", "--port", "8000"]),
        "web": (ROOT, ["http.server", "5500", "--bind", "127.0.0.1"]),
        "invoice": (BACKEND, ["invoice_worker"]),
        "reminders": (BACKEND, ["subscription_reminders"]),
    }
    if args.values or args.action not in launches:
        parser.error("link takes four Test plan IDs; notices takes one verified customer email.")
    cwd, command = launches[args.action]
    env = os.environ.copy()
    if args.action == "reminders":
        env["BEEVOLVE_REMINDER_EMAIL_USER_ID"] = ""
        env["BEEVOLVE_REMINDERS_SINCE"] = env.get("BEEVOLVE_REMINDERS_SINCE") or datetime.now(timezone.utc).isoformat()
    raise SystemExit(subprocess.call([sys.executable, "-m", *command], cwd=cwd, env=env))


if __name__ == "__main__":
    main()
