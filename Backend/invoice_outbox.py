"""Snapshot independently verified Razorpay captures for the internal invoice worker."""

import logging
import os

from config import settings

logger = logging.getLogger(__name__)


def enabled():
    return os.getenv("BEEVOLVE_INVOICES_ENABLED") == "true" and (
        (settings.app_env, settings.razorpay_mode) in {("development", "test"), ("production", "live")}
        and settings.razorpay_key_id.startswith(f"rzp_{settings.razorpay_mode}_")
    )


def payment_method_label(method):
    return {
        "upi": "UPI", "card": "Card", "netbanking": "Net Banking",
        "emandate": "eMandate", "e-mandate": "eMandate",
        "bank_transfer": "Bank Transfer", "wallet": "Wallet",
    }.get(method, method.replace("_", " ").title() if method else None)


def enqueue_invoice(conn, payment, *, recurring=False, cycle=None, credit_purchase=False):
    if not enabled() or payment.get("status") != "captured":
        return
    amount = payment.get("amount")
    if type(amount) is not int or amount <= 0 or not payment.get("id"):
        return

    # Only verified payment flows call this helper, after recording the capture.
    source = """
        SELECT s.order_id, sp.amount, o.currency, s.plan_id,
               COALESCE(to_timestamp(%(cycle_start)s), sp.payment_date) AS starts_at,
               COALESCE(to_timestamp(%(cycle_end)s),
                        sp.payment_date + make_interval(days => plan.duration_days)) AS expires_at,
               to_timestamp(%(charge_at)s) AS next_charge_at
          FROM public.subscription_payments sp
          JOIN public.subscriptions s ON s.id = sp.subscription_id
          JOIN public.orders o ON o.id = s.order_id
          JOIN public.mst_plan plan ON plan.id = s.plan_id
         WHERE sp.provider_payment_id = %(payment)s AND sp.payment_status = 'captured'
           AND o.payment_provider = 'razorpay'
    """ if recurring else """
        SELECT id AS order_id, amount, currency, NULL::uuid AS plan_id,
               NULL::timestamptz AS starts_at, NULL::timestamptz AS expires_at,
               NULL::timestamptz AS next_charge_at
          FROM public.orders
         WHERE provider_payment_id = %(payment)s AND provider_order_id = %(order)s
           AND payment_status = 'credited' AND payment_provider = 'razorpay'
           AND checkout_subscription_id IS NULL
           AND NOT EXISTS (SELECT 1 FROM public.subscriptions s WHERE s.order_id = orders.id
                              AND s.provider_subscription_id IS NOT NULL)
    """
    if credit_purchase:
        try:
            with conn.transaction(), conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO public.invoice_outbox
                        (engine, provider_mode, provider_payment_id, order_id, customer_name,
                         customer_email, service_name, amount, currency, paid_date, purchase_details)
                    SELECT 'internal', 'test', p.captured_payment_id, o.id, u.full_name, u.email,
                           'AI Credit Top-Up', o.amount, o.currency,
                           (p.captured_at AT TIME ZONE 'Asia/Kolkata')::date,
                           jsonb_build_object('package', p.credits || ' AI Credits',
                                              'phone', u.mobile, 'method', %s::text, 'credit_purchase', true)
                      FROM public.ai_credit_purchases p JOIN public.orders o ON o.id = p.order_id
                      JOIN public.users u ON u.id = o.user_id
                     WHERE p.captured_payment_id = %s AND o.provider_order_id = %s
                       AND o.checkout_razorpay_mode = 'test' AND o.payment_status = 'credited'
                       AND o.amount = %s AND o.currency = %s
                    ON CONFLICT (provider, provider_mode, provider_payment_id) DO NOTHING
                """, (payment_method_label(payment.get("method")), payment["id"], payment.get("order_id"), amount, payment["currency"]))
        except Exception as exc:
            logger.error("Credit invoice enqueue failed: %s", type(exc).__name__)
        return
    cycle = cycle or {}
    try:
        # A missing migration or invoice-specific failure must not undo fulfillment.
        with conn.transaction(), conn.cursor() as cur:
            cur.execute(
                f"""
                INSERT INTO public.invoice_outbox
                    (engine, provider_mode, provider_payment_id, order_id, customer_name,
                     customer_email, service_name, amount, currency, paid_date, purchase_details)
                SELECT 'internal', %(mode)s, %(payment)s, paid.order_id, u.full_name, u.email,
                       string_agg(pr.name, ', ' ORDER BY oi.id), paid.amount, paid.currency,
                       (to_timestamp(%(created)s) AT TIME ZONE 'Asia/Kolkata')::date,
                       jsonb_build_object(
                           'phone', u.mobile, 'method', %(method)s::text,
                           'package', string_agg(
                               CASE WHEN %(recurring)s THEN 'Monthly (AutoPay)'
                                    WHEN pl.duration_days = 365 THEN 'Annual (365 days)'
                                    ELSE pl.duration_days || '-day access' END, ', ' ORDER BY oi.id),
                           'start', (min(COALESCE(paid.starts_at, s.starts_at)) AT TIME ZONE 'Asia/Kolkata')::date,
                           'end', (max(COALESCE(paid.expires_at, s.expires_at)) AT TIME ZONE 'Asia/Kolkata')::date,
                           'renewal', (max(paid.next_charge_at) AT TIME ZONE 'Asia/Kolkata')::date)
                  FROM ({source}) paid
                  JOIN public.orders o ON o.id = paid.order_id
                  JOIN public.users u ON u.id = o.user_id
                  JOIN public.order_items oi ON oi.order_id = o.id
                  JOIN public.mst_plan pl ON pl.id = oi.plan_id
                  JOIN public.mst_product pr ON pr.id = pl.product_id
                  LEFT JOIN public.subscriptions s ON s.order_id = o.id AND s.plan_id = pl.id
                 WHERE paid.amount = %(amount)s AND paid.currency = %(currency)s
                   AND (o.checkout_razorpay_mode = %(mode)s OR o.checkout_razorpay_mode IS NULL)
                   AND (paid.plan_id IS NULL OR paid.plan_id = pl.id)
                 GROUP BY paid.order_id, u.full_name, u.email, u.mobile, paid.amount, paid.currency
                ON CONFLICT (provider, provider_mode, provider_payment_id) DO NOTHING
                """,
                {
                    "payment": payment["id"], "order": payment.get("order_id"),
                    "mode": settings.razorpay_mode, "recurring": recurring,
                    "amount": amount, "currency": payment["currency"],
                    "created": int(payment["created_at"]),
                    "cycle_start": cycle.get("current_start"), "cycle_end": cycle.get("current_end"),
                    "charge_at": cycle.get("charge_at"),
                    "method": payment_method_label(payment.get("method")),
                },
            )
    except Exception as exc:
        logger.error("Invoice enqueue failed: %s", type(exc).__name__)
