"""Razorpay asynchronous webhook verification, deduplication, and PostgreSQL dispatch routes."""

from datetime import datetime, timezone
import hashlib
import hmac
import json
import logging
import re
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
import _pg_bootstrap  # noqa: F401
import psycopg
import razorpay
from starlette.concurrency import run_in_threadpool

from config import settings
from database import open_connection
from invoice_outbox import enqueue_invoice
from credit_purchases import fulfill_credit_capture

router = APIRouter(prefix="/api/webhooks", tags=["Webhooks"])
logger = logging.getLogger(__name__)


def _webhook_log_token(value):
    """Only log bounded identifiers, never raw headers or payloads."""
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", value) else "-"


def epoch_to_dt(value: int | str | None) -> datetime | None:
    """Convert Razorpay epoch seconds into a UTC-aware datetime."""
    if value is None:
        return None
    return datetime.fromtimestamp(int(value), tz=timezone.utc)


def _capture_client():
    if (
        settings.razorpay_mode not in {"test", "live"}
        or not settings.razorpay_key_id.startswith(f"rzp_{settings.razorpay_mode}_")
        or not settings.razorpay_key_secret
    ):
        raise RuntimeError("Razorpay capture verification is not configured")
    return razorpay.Client(auth=(settings.razorpay_key_id, settings.razorpay_key_secret))


def _fetch_capture(payment, client=None):
    if payment.get("status") != "captured" or type(payment.get("amount")) is not int or payment["amount"] <= 0:
        raise RuntimeError("Capture event must contain a captured payment with a positive amount")
    payment_id = payment.get("id")
    if not isinstance(payment_id, str) or not re.fullmatch(r"pay_[A-Za-z0-9_]+", payment_id):
        raise RuntimeError("Capture event is missing a valid payment ID")
    actual = (client or _capture_client()).payment.fetch(payment_id, timeout=5)
    if (
        actual.get("status") != "captured"
        or type(actual.get("amount")) is not int
        or not actual.get("currency")
        or any(actual.get(field) != payment.get(field) for field in ("id", "amount", "currency", "order_id"))
    ):
        raise RuntimeError("Razorpay capture did not match the event")
    return actual


def _verify_recurring_capture(client, payment, subscription_id, order_id):
    provider_sub = client.subscription.fetch(subscription_id, timeout=5)
    notes = provider_sub.get("notes")
    if provider_sub.get("id") != subscription_id or not isinstance(notes, dict) or notes.get("order_id") != order_id:
        raise RuntimeError("Razorpay subscription does not match the checkout")
    if payment.get("subscription_id") not in (None, subscription_id):
        raise RuntimeError("Razorpay payment belongs to a different subscription")
    invoice_id = payment.get("invoice_id")
    if invoice_id:
        invoice = client.invoice.fetch(invoice_id, timeout=5)
        if (
            invoice.get("id") != invoice_id
            or invoice.get("subscription_id") != subscription_id
            or invoice.get("payment_id") != payment["id"]
            or (invoice.get("order_id") and invoice["order_id"] != payment.get("order_id"))
        ):
            raise RuntimeError("Razorpay invoice does not match the capture")
    elif payment.get("subscription_id") != subscription_id:
        raise RuntimeError("Razorpay has not confirmed the subscription payment linkage")
    return provider_sub


def dispatch_event(conn: psycopg.Connection, event_type: str, payload: dict[str, Any]) -> None:
    """Apply a verified Razorpay webhook event directly against PostgreSQL functions and tables."""
    payment = payload.get("payload", {}).get("payment", {}).get("entity", {})
    subscription = payload.get("payload", {}).get("subscription", {}).get("entity", {})

    if event_type == "payment.captured":
        payment = _fetch_capture(payment)
        provider_order_id = payment.get("order_id")
        if not provider_order_id:
            # Recurring captures are applied by subscription.charged.
            return
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT o.amount, o.currency, o.checkout_razorpay_mode,
                       EXISTS (SELECT 1 FROM public.ai_credit_purchases p WHERE p.order_id = o.id) AS credit_purchase
                  FROM public.orders o
                 WHERE o.provider_order_id = %s AND o.payment_provider = 'razorpay'
                   AND o.checkout_subscription_id IS NULL
                   AND NOT EXISTS (
                       SELECT 1 FROM public.subscriptions s
                        WHERE s.order_id = o.id AND s.provider_subscription_id IS NOT NULL
                   )
                 FOR UPDATE OF o
                """,
                (provider_order_id,),
            )
            order = cur.fetchone()
            if not order:
                return
            if (
                order["checkout_razorpay_mode"] not in (None, settings.razorpay_mode)
                or order["amount"] != payment["amount"]
                or order["currency"] != payment["currency"]
            ):
                raise RuntimeError("Razorpay capture does not match the local order")
            if order.get("credit_purchase"):
                if not fulfill_credit_capture(conn, payment):
                    raise RuntimeError("Credit order could not be resolved")
                enqueue_invoice(conn, payment, credit_purchase=True)
                return
            cur.execute(
                """SELECT public.apply_payment_success(
                     %s::text, %s::text, %s::text, %s::integer, %s::boolean
                   )""",
                (provider_order_id, payment["id"], payment.get("method"), payment["amount"], False),
            )

        enqueue_invoice(conn, payment)

    elif event_type == "payment.authorized":
        provider_order_id = payment.get("order_id")
        if not provider_order_id:
            raise RuntimeError("Authorized payment has no order ID")

        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE public.orders
                   SET payment_status = 'submitted'
                 WHERE provider_order_id = %s
                   AND order_status = 'pending'
                """,
                (provider_order_id,),
            )

    elif event_type == "payment.failed":
        provider_order_id = payment.get("order_id")
        if provider_order_id:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT public.apply_payment_failure(%s::text)",
                    (provider_order_id,),
                )

    elif event_type == "subscription.charged":
        if payment.get("status") != "captured" or type(payment.get("amount")) is not int or payment["amount"] <= 0:
            raise RuntimeError("Subscription charge must contain a captured payment with a positive amount")
        raw_notes = subscription.get("notes")
        notes = raw_notes if isinstance(raw_notes, dict) else {}
        order_id = notes.get("order_id")
        payment_id = payment.get("id")
        if not order_id or not payment_id or not subscription.get("id"):
            raise RuntimeError("Subscription charge is missing required IDs or order notes")

        provider_client = _capture_client()
        payment = _fetch_capture(payment, provider_client)
        subscription = _verify_recurring_capture(provider_client, payment, subscription["id"], order_id)

        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT o.currency, o.checkout_razorpay_mode, o.checkout_subscription_id,
                       s.provider_subscription_id
                  FROM public.orders o
                  LEFT JOIN public.subscriptions s ON s.order_id = o.id
                 WHERE o.id = %s AND o.payment_provider = 'razorpay'
                 FOR UPDATE OF o
                """,
                (order_id,),
            )
            order = cur.fetchone()
            if (
                not order
                or order["checkout_razorpay_mode"] not in (None, settings.razorpay_mode)
                or (order["checkout_subscription_id"] or order["provider_subscription_id"]) != subscription["id"]
                or order["currency"] != payment["currency"]
            ):
                raise RuntimeError("Razorpay subscription does not match the local order")
            cur.execute(
                "SELECT 1 FROM public.subscription_payments WHERE provider_payment_id = %s",
                (payment_id,),
            )
            if cur.fetchone():
                # A browser verification or another event already applied the charge.
                # Enqueue is independently idempotent and can recover a failed enqueue.
                enqueue_invoice(conn, payment, recurring=True, cycle=subscription)
                return
            cur.execute(
                """
                SELECT public.apply_subscription_charged(
                  %s::uuid, %s::text, %s::text, %s::text, %s::integer,
                  %s::timestamptz, %s::timestamptz, %s::timestamptz, %s::text
                )
                """,
                (
                    order_id,
                    subscription["id"],
                    payment_id,
                    payment.get("order_id"),
                    int(payment.get("amount") or 0),
                    epoch_to_dt(payment.get("created_at")),
                    epoch_to_dt(subscription.get("current_end")),
                    epoch_to_dt(subscription.get("charge_at")),
                    payment.get("method"),
                ),
            )

        enqueue_invoice(conn, payment, recurring=True, cycle=subscription)

    elif event_type in {
        "subscription.authenticated",
        "subscription.activated",
        "subscription.pending",
        "subscription.halted",
        "subscription.cancelled",
        "subscription.completed",
    }:
        subscription_id = subscription.get("id")
        if not subscription_id:
            raise RuntimeError("Subscription event is missing its ID")

        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT public.apply_subscription_status(
                  %s::text, %s::text, %s::timestamptz
                )
                """,
                (
                    subscription_id,
                    subscription.get("status") or (
                        "active" if event_type == "subscription.activated"
                        else event_type.split(".", 1)[1]
                    ),
                    epoch_to_dt(subscription.get("charge_at")),
                ),
            )


@router.post("/razorpay")
async def razorpay_webhook(request: Request):
    """Verify Razorpay webhook signature, deduplicate in PostgreSQL, and process event."""
    if not settings.razorpay_webhook_secret:
        logger.error("RAZORPAY_WEBHOOK_SECRET is not configured")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Webhook configuration is missing",
        )

    raw_body = await request.body()
    signature = request.headers.get("X-Razorpay-Signature")
    event_id = request.headers.get("X-Razorpay-Event-Id")
    log_id = _webhook_log_token(event_id)

    if not signature or not event_id:
        logger.warning("Razorpay webhook event_id=%s event_type=- signature=not_checked reason=missing_headers", log_id)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing Razorpay webhook headers",
        )

    expected_signature = hmac.new(
        settings.razorpay_webhook_secret.encode("utf-8"),
        raw_body,
        hashlib.sha256,
    ).hexdigest()

    if not re.fullmatch(r"[0-9a-f]{64}", signature) or not hmac.compare_digest(expected_signature, signature):
        logger.warning("Razorpay webhook event_id=%s event_type=- signature=invalid reason=signature_mismatch", log_id)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid webhook signature",
        )

    try:
        payload = json.loads(raw_body)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        logger.warning("Razorpay webhook event_id=%s event_type=- signature=valid reason=invalid_json", log_id)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid JSON payload",
        ) from exc

    event_type = payload.get("event") if isinstance(payload, dict) else None
    if not isinstance(event_type, str) or not event_type.strip():
        logger.warning("Razorpay webhook event_id=%s event_type=- signature=valid reason=missing_event_type", log_id)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing event type",
        )

    log_type = _webhook_log_token(event_type)
    logger.info("Razorpay webhook event_id=%s event_type=%s signature=valid", log_id, log_type)
    conn = open_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT public.register_webhook_event(%s::text, %s::text, %s::jsonb) AS registered",
                (event_id, event_type, json.dumps(payload)),
            )
            reg_row = cur.fetchone()
        if not reg_row or reg_row["registered"] is not True:
            logger.info("Razorpay webhook event_id=%s event_type=%s result=duplicate", log_id, log_type)
            return {"status": "duplicate"}

        try:
            await run_in_threadpool(dispatch_event, conn, event_type, payload)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE public.webhook_events
                       SET processed_at = %s
                     WHERE event_id = %s
                    """,
                    (datetime.now(timezone.utc), event_id),
                )
            conn.commit()
        except Exception as exc:
            logger.error("Razorpay webhook event_id=%s event_type=%s result=processing_failed error_class=%s", log_id, log_type, type(exc).__name__)
            if not conn.closed:
                conn.rollback()
            # Rollback also removes registration so Razorpay can retry.
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Webhook processing failed",
            ) from exc
    finally:
        if not conn.closed:
            conn.close()

    logger.info("Razorpay webhook event_id=%s event_type=%s result=processed", log_id, log_type)
    return {"status": "processed"}
