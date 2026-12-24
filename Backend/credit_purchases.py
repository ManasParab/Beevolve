"""QA-only credit purchases and the shared purchased-credit balance."""

from datetime import datetime, timezone
import os

from fastapi import HTTPException

from config import settings


def available():
    return (os.getenv("BEEVOLVE_QA_CREDIT_PURCHASES") == "true"
            and settings.app_env == "development" and settings.razorpay_mode == "test"
            and settings.razorpay_key_id.startswith("rzp_test_"))


def purchased_balance(conn, user_id, mode):
    """Read the purchased balance. Consumption policy is a separate integration."""
    return conn.execute("""
        SELECT COALESCE(sum(p.credits), 0) AS balance
          FROM public.ai_credit_purchases p JOIN public.orders o ON o.id = p.order_id
         WHERE o.user_id = %s AND o.checkout_razorpay_mode = %s
           AND p.captured_payment_id IS NOT NULL
    """, (user_id, mode)).fetchone()["balance"]


def fulfill_credit_capture(conn, payment, *, signature_verified=False):
    """Return True for credit orders, reserving allocation for matching captures."""
    with conn.cursor() as cur:
        cur.execute("""
            SELECT p.order_id, p.captured_payment_id, o.amount, o.currency, o.checkout_razorpay_mode
              FROM public.ai_credit_purchases p JOIN public.orders o ON o.id = p.order_id
             WHERE o.provider_order_id = %s AND o.payment_provider = 'razorpay'
               FOR UPDATE OF p, o
        """, (payment.get("order_id"),))
        row = cur.fetchone()
        if not row:
            return False
        if (not available() or row["checkout_razorpay_mode"] != "test"
                or payment.get("status") != "captured" or not payment.get("id")
                or type(payment.get("amount")) is not int or row["amount"] != payment["amount"]
                or row["currency"] != payment.get("currency") or payment.get("amount_refunded", 0) != 0
                or row["captured_payment_id"] not in (None, payment["id"])):
            raise HTTPException(409, "Credit purchase capture could not be verified.")
        captured_at = datetime.fromtimestamp(int(payment["created_at"]), timezone.utc)
        cur.execute("""
            UPDATE public.ai_credit_purchases
               SET captured_payment_id = %s, captured_at = %s
             WHERE order_id = %s AND captured_payment_id IS NULL
        """, (payment["id"], captured_at, row["order_id"]))
        cur.execute("""
            UPDATE public.orders SET order_status = 'placed', payment_status = 'credited',
                   provider_payment_id = %s, signature_verified = signature_verified OR %s
             WHERE id = %s
        """, (payment["id"], signature_verified, row["order_id"]))
    return True

