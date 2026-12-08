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
from psycopg.errors import NoDataFound

from config import settings
from database import open_connection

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


def dispatch_event(conn: psycopg.Connection, event_type: str, payload: dict[str, Any]) -> None:
    """Apply a verified Razorpay webhook event directly against PostgreSQL functions and tables."""
    payment = payload.get("payload", {}).get("payment", {}).get("entity", {})
    subscription = payload.get("payload", {}).get("subscription", {}).get("entity", {})

    if event_type == "payment.captured":
        provider_order_id = payment.get("order_id")
        payment_id = payment.get("id")
        if not provider_order_id or not payment_id:
            raise RuntimeError("Captured payment is missing its IDs")

        try:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT public.apply_payment_success(
                          %s::text, %s::text, %s::text, %s::integer, %s::boolean
                        )
                        """,
                        (
                            provider_order_id,
                            payment_id,
                            payment.get("method"),
                            int(payment.get("amount", 0)),
                            False,
                        ),
                    )
        except NoDataFound:
            # Autopay payments arrive without a pre-existing checkout order row and are handled by subscription.charged.
            logger.info("Captured payment belongs to an autopay flow: %s", payment_id)
            return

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
        if payment.get("status") != "captured" or int(payment.get("amount") or 0) <= 0:
            raise RuntimeError("Subscription charge must contain a captured payment with a positive amount")
        raw_notes = subscription.get("notes")
        notes = raw_notes if isinstance(raw_notes, dict) else {}
        order_id = notes.get("order_id")
        payment_id = payment.get("id")
        if not order_id or not payment_id or not subscription.get("id"):
            raise RuntimeError("Subscription charge is missing required IDs or order notes")

        with conn.cursor() as cur:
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
        conn.commit()

        if not reg_row or reg_row["registered"] is not True:
            logger.info("Razorpay webhook event_id=%s event_type=%s result=duplicate", log_id, log_type)
            return {"status": "duplicate"}

        try:
            dispatch_event(conn, event_type, payload)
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
            # Remove deduplication entry so Razorpay can retry the event.
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "DELETE FROM public.webhook_events WHERE event_id = %s",
                        (event_id,),
                    )
                conn.commit()
            except Exception:
                logger.error("Razorpay webhook event_id=%s result=retry_registration_failed", log_id)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Webhook processing failed",
            ) from exc
    finally:
        if not conn.closed:
            conn.close()

    logger.info("Razorpay webhook event_id=%s event_type=%s result=processed", log_id, log_type)
    return {"status": "processed"}
