"""Snapshot successful payments for the independent Zoho worker."""

import logging
import os

from config import settings

logger = logging.getLogger(__name__)


def enabled():
    return (
        os.getenv("ZOHO_INVOICING_ENABLED") == "true"
        and settings.app_env == "development"
        and settings.razorpay_mode == "test"
        and settings.razorpay_key_id.startswith("rzp_test_")
    )


def enqueue_invoice(conn, payment, *, recurring=False):
    if not enabled() or payment.get("status") != "captured":
        return
    amount = payment.get("amount")
    if type(amount) is not int or amount <= 0 or not payment.get("id"):
        return
    if recurring:
        source = """
            SELECT s.order_id, sp.amount, o.currency
              FROM public.subscription_payments sp
              JOIN public.subscriptions s ON s.id = sp.subscription_id
              JOIN public.orders o ON o.id = s.order_id
             WHERE sp.provider_payment_id = %(payment)s AND sp.payment_status = 'captured'
               AND o.payment_provider = 'razorpay'
        """
    else:
        source = """
            SELECT id AS order_id, amount, currency FROM public.orders
             WHERE provider_payment_id = %(payment)s AND provider_order_id = %(order)s
               AND payment_status = 'credited' AND payment_provider = 'razorpay'
               AND payment_mode IS DISTINCT FROM 'e-mandate'
        """
    try:
        # A missing migration or invoice-specific failure must not undo fulfillment.
        with conn.transaction(), conn.cursor() as cur:
            cur.execute(
                f"""
                INSERT INTO public.invoice_outbox
                    (provider_mode, provider_payment_id, order_id, customer_name,
                     customer_email, service_name, amount, currency, paid_date)
                SELECT 'test', %(payment)s, paid.order_id, u.full_name, u.email,
                       string_agg(pr.name, ', ' ORDER BY oi.id), paid.amount, paid.currency,
                       (to_timestamp(%(created)s) AT TIME ZONE 'Asia/Kolkata')::date
                  FROM ({source}) paid
                  JOIN public.orders o ON o.id = paid.order_id
                  JOIN public.users u ON u.id = o.user_id
                  JOIN public.order_items oi ON oi.order_id = o.id
                  JOIN public.mst_plan pl ON pl.id = oi.plan_id
                  JOIN public.mst_product pr ON pr.id = pl.product_id
                 WHERE paid.amount = %(amount)s AND paid.currency = %(currency)s
                 GROUP BY paid.order_id, u.full_name, u.email, paid.amount, paid.currency
                ON CONFLICT (provider, provider_mode, provider_payment_id) DO NOTHING
                """,
                {
                    "payment": payment["id"], "order": payment.get("order_id"),
                    "amount": amount, "currency": payment["currency"],
                    "created": int(payment["created_at"]),
                },
            )
    except Exception as exc:
        logger.error("Invoice enqueue failed: %s", type(exc).__name__)
