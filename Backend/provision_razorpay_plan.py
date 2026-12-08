"""Link an existing Test Mode Razorpay Plan to any monthly PostgreSQL plan."""

import argparse
from uuid import UUID

import razorpay

from config import settings
from database import open_connection
from razorpay_plans import matches_monthly_plan


def link_test_plan(conn, client, plan_id, provider_id):
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT pl.amount, pl.currency, pl.provider_plan_id_test
            FROM public.mst_plan pl JOIN public.mst_product pr ON pr.id = pl.product_id
            WHERE pl.id = %s AND pl.plan_interval = 'monthly'
              AND pl.amount > 0 AND pl.status = 'active'
              AND pr.is_active AND pr.status = 'active'
            FOR UPDATE OF pl
            """,
            (plan_id,),
        )
        plan = cur.fetchone()
        if not plan:
            raise ValueError("Select an active, priced monthly plan.")
        linked = plan["provider_plan_id_test"]
        if linked and provider_id and linked != provider_id:
            raise ValueError("This plan already has a Test Plan ID. Review it before replacing it.")
        provider_id = linked or provider_id
        if not provider_id or not provider_id.startswith("plan_"):
            raise ValueError("Supply an existing Razorpay Test Plan ID.")
        if not matches_monthly_plan(client.plan.fetch(provider_id), provider_id, plan):
            raise ValueError("The Test Plan must match the PostgreSQL amount, currency and monthly billing.")
        if not linked:
            cur.execute(
                "UPDATE public.mst_plan SET provider_plan_id_test = %s WHERE id = %s",
                (provider_id, plan_id),
            )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan_id", type=UUID)
    parser.add_argument("--provider-plan-id")
    args = parser.parse_args()
    if settings.razorpay_mode != "test" or not settings.razorpay_key_id or not settings.razorpay_key_secret:
        parser.error("Configure development mode and Razorpay Test credentials first.")
    client = razorpay.Client(auth=(settings.razorpay_key_id, settings.razorpay_key_secret))
    try:
        with open_connection() as conn:
            link_test_plan(conn, client, args.plan_id, args.provider_plan_id)
    except ValueError as exc:
        parser.error(str(exc))
    print("Razorpay Test Plan verified and linked.")


if __name__ == "__main__":
    main()
