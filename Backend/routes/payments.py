"""Razorpay one-time checkout order creation and payment verification routes backed by PostgreSQL."""

from datetime import date
import logging
import uuid
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
import _pg_bootstrap  # noqa: F401
import psycopg
from pydantic import BaseModel, Field
import razorpay

from config import settings
from database import get_db
from credit_purchases import available as credit_available, fulfill_credit_capture, purchased_balance
from invoice_outbox import enqueue_invoice
from paid_access import guard_checkout
from routes.auth import get_current_user_id

router = APIRouter(prefix="/api/payments", tags=["Payments"])
logger = logging.getLogger(__name__)

client = (
    razorpay.Client(auth=(settings.razorpay_key_id, settings.razorpay_key_secret))
    if settings.razorpay_key_id and settings.razorpay_key_secret
    else None
)


class PaymentVerification(BaseModel):
    razorpay_order_id: str = Field(min_length=1)
    razorpay_payment_id: str = Field(min_length=1)
    razorpay_signature: str = Field(min_length=1)


class OrderRequest(BaseModel):
    service: str = ""
    plan_id: str | None = Field(default=None, min_length=1)
    coupon_code: str | None = None
    expected_amount: int | None = Field(default=None, gt=0)
    expected_currency: str | None = Field(default=None, min_length=3, max_length=3)


def _as_date(value: date | str | None) -> date | None:
    if value is None:
        return None
    return value if isinstance(value, date) else date.fromisoformat(value)


@router.post("/create-order")
def create_order(
    data: OrderRequest,
    user_id: str = Depends(get_current_user_id),
    conn: psycopg.Connection = Depends(get_db),
):
    """Create a Razorpay one-time order from PostgreSQL plan/coupon pricing and record it."""
    if client is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Payment service is currently unavailable.",
        )

    plan_uuid = None
    if data.plan_id:
        try:
            plan_uuid = str(UUID(data.plan_id))
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="A valid plan_id is required.",
            ) from exc

    with conn.cursor() as cur:
        if plan_uuid:
            cur.execute(
                """
                SELECT pl.id, pl.amount, pl.currency, pr.name AS service_name
                  FROM public.mst_plan pl
                  JOIN public.mst_product pr ON pr.id = pl.product_id
                 WHERE pl.status = 'active'
                   AND pr.status = 'active'
                   AND pr.is_active = TRUE
                   AND pr.slug <> 'beevolve-premium'
                   AND NOT COALESCE((to_jsonb(pl)->>'recurring_only')::boolean, FALSE)
                   AND (to_jsonb(pl)->>'checkout_scope' IS NULL OR to_jsonb(pl)->>'checkout_scope' = %s)
                   AND pl.id = %s
                   AND (LOWER(pr.name) = LOWER(%s) OR %s = '')
                 LIMIT 1
                """,
                (settings.razorpay_mode, plan_uuid, data.service.strip(), data.service.strip()),
            )
        else:
            cur.execute(
                """
                SELECT pl.id, pl.amount, pl.currency, pr.name AS service_name
                  FROM public.mst_plan pl
                  JOIN public.mst_product pr ON pr.id = pl.product_id
                 WHERE pl.status = 'active'
                   AND pr.status = 'active'
                   AND pr.is_active = TRUE
                   AND pr.slug <> 'beevolve-premium'
                   AND NOT COALESCE((to_jsonb(pl)->>'recurring_only')::boolean, FALSE)
                   AND (to_jsonb(pl)->>'checkout_scope' IS NULL OR to_jsonb(pl)->>'checkout_scope' = %s)
                   AND LOWER(pr.name) = LOWER(%s)
                 ORDER BY pl.created_date ASC
                 LIMIT 1
                """,
                (settings.razorpay_mode, data.service.strip()),
            )
        plan = cur.fetchone()

        if not plan:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Unknown or inactive service.",
            )

        pending = guard_checkout(conn, user_id, plan["id"], recurring=False)
        final_amount = int(plan["amount"])
        currency = str(plan["currency"])
        coupon_id = None

        if data.coupon_code:
            cur.execute(
                """
                SELECT id, code, discount_type, discount_value,
                       max_redemptions, times_redeemed, start_date, expiry_date
                  FROM public.mst_coupon
                 WHERE LOWER(code) = LOWER(%s)
                   AND status = 'active'
                 LIMIT 1
                """,
                (data.coupon_code.strip(),),
            )
            coupon = cur.fetchone()

            if not coupon:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid coupon code.")

            today = date.today()
            start_date = _as_date(coupon["start_date"])
            expiry_date = _as_date(coupon["expiry_date"])

            if start_date and today < start_date:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Coupon is not active yet.")
            if expiry_date and today > expiry_date:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Coupon has expired.")

            max_redemptions = coupon["max_redemptions"]
            if max_redemptions is not None and coupon["times_redeemed"] >= max_redemptions:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Coupon redemption limit reached.",
                )

            value = int(coupon["discount_value"])
            if coupon["discount_type"] == "percent":
                final_amount = final_amount - (final_amount * value // 100)
            else:
                final_amount = max(final_amount - value, 0)

            coupon_id = str(coupon["id"])

    if ((data.expected_amount is not None and data.expected_amount != final_amount)
        or (data.expected_currency is not None and data.expected_currency != currency)):
        raise HTTPException(409, "The checkout price changed. Reload to review the current amount.")

    if pending:
        if (
            not pending["provider_order_id"] or pending["plan_id"] != plan["id"]
            or pending["amount"] != final_amount or pending["currency"] != currency
            or str(pending["coupon_id"]) != str(coupon_id)
        ):
            raise HTTPException(409, "An earlier checkout is pending with different details.")
        try:
            existing = client.order.fetch(pending["provider_order_id"])
        except Exception as exc:
            raise HTTPException(502, "Could not confirm your earlier checkout.") from exc
        if (
            existing.get("id") != pending["provider_order_id"]
            or existing.get("status") not in {"created", "attempted"}
            or existing.get("amount") != final_amount or existing.get("currency") != currency
        ):
            raise HTTPException(409, "Your earlier checkout needs review before another payment.")
        return {"id": existing["id"], "amount": final_amount, "currency": currency,
                "key_id": settings.razorpay_key_id}

    order_id = str(uuid.uuid4())

    try:
        razorpay_order = client.order.create(
            {
                "amount": final_amount,
                "currency": currency,
                "receipt": order_id,
                "notes": {
                    "order_id": order_id,
                    "service": plan["service_name"],
                },
            }
        )
    except Exception as exc:
        logger.exception("Razorpay order.create failed for order %s", order_id)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Unable to create the payment order. Please try again.",
        ) from exc

    if (not razorpay_order.get("id") or razorpay_order.get("amount") != final_amount
        or razorpay_order.get("currency") != currency):
        raise HTTPException(502, "Razorpay returned a different checkout amount. Payment was not opened.")

    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO public.orders
              (id, user_id, coupon_id, provider_order_id, payment_provider, amount, currency, checkout_razorpay_mode)
            VALUES (%s, %s, %s, %s, 'razorpay', %s, %s, %s)
            """,
            (
                order_id,
                user_id,
                coupon_id,
                razorpay_order["id"],
                final_amount,
                currency,
                settings.razorpay_mode,
            ),
        )
        cur.execute(
            """
            INSERT INTO public.order_items (order_id, plan_id, amount)
            VALUES (%s, %s, %s)
            """,
            (order_id, plan["id"], final_amount),
        )
    conn.commit()

    return {
        "id": razorpay_order["id"],
        "amount": razorpay_order["amount"],
        "currency": razorpay_order["currency"],
        "key_id": settings.razorpay_key_id,
    }


def _fulfill_capture(conn, order, payment, *, signature_verified):
    if order.get("credit_purchase"):
        if not fulfill_credit_capture(conn, payment, signature_verified=signature_verified):
            raise HTTPException(409, "Credit order could not be resolved.")
        enqueue_invoice(conn, payment, credit_purchase=True)
        conn.commit()
        return {"success": True, "message": "AI credit payment verified.", "expires_at": None}
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT public.apply_payment_success(
              %s::text, %s::text, %s::text, %s::integer, %s::boolean
            )
            """,
            (
                order["provider_order_id"],
                payment["id"],
                payment.get("method"),
                int(payment["amount"]),
                signature_verified,
            ),
        )
    enqueue_invoice(conn, payment)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT MAX(expires_at) AS expires_at FROM public.subscriptions WHERE order_id = %s",
            (order["id"],),
        )
        expiry = cur.fetchone()["expires_at"]
    conn.commit()
    return {
        "success": True,
        "message": "Payment verified successfully!",
        "amount": payment["amount"],
        "currency": payment["currency"],
        "expires_at": expiry,
    }


@router.post("/recover/{plan_id}")
def recover_payment(
    plan_id: UUID,
    user_id: str = Depends(get_current_user_id),
    conn: psycopg.Connection = Depends(get_db),
):
    """Recover a previously captured one-time order without creating a charge."""
    if client is None:
        raise HTTPException(503, "Payment service is currently unavailable.")
    with conn.cursor() as cur:
        cur.execute(
            """SELECT o.id, o.provider_order_id, o.amount, o.currency, o.provider_payment_id,
                      o.order_status
                 FROM public.orders o
                WHERE o.user_id = %s AND o.payment_provider = 'razorpay'
                  AND o.checkout_razorpay_mode = %s AND o.checkout_subscription_id IS NULL
                  AND o.payment_mode IS DISTINCT FROM 'e-mandate'
                  AND o.provider_order_id IS NOT NULL
                  AND NOT EXISTS (SELECT 1 FROM public.subscriptions s WHERE s.order_id = o.id
                                  AND s.provider_subscription_id IS NOT NULL)
                  AND EXISTS (SELECT 1 FROM public.order_items i
                              WHERE i.order_id = o.id AND i.plan_id = %s)
                ORDER BY (o.order_status = 'pending') DESC, o.created_date DESC
                LIMIT 1 FOR UPDATE OF o""",
            (user_id, settings.razorpay_mode, plan_id),
        )
        order = cur.fetchone()
    if not order:
        raise HTTPException(404, "No matching checkout was found.")
    if order["order_status"] == "placed":
        return {"success": True, "message": "This payment is already recorded. Check your dashboard."}
    order_id = order["provider_order_id"]
    try:
        remote = client.order.fetch(order_id, timeout=5)
        if (remote.get("id") != order_id or remote.get("amount") != order["amount"]
            or remote.get("currency") != order["currency"]):
            raise HTTPException(409, "Razorpay order details do not match Beevolve.")
        if remote.get("status") != "paid":
            return {"success": False, "message": "Razorpay has not confirmed a captured payment for this checkout."}
        if remote.get("amount_paid") != order["amount"]:
            raise HTTPException(409, "Razorpay paid amount does not match Beevolve.")
        items = client.order.payments(order_id, timeout=5).get("items", [])
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, "Could not check Razorpay. Retry this check without paying again.") from exc

    captures = [p for p in items if p.get("status") == "captured"]
    if len(captures) != 1:
        raise HTTPException(409, "Razorpay did not return exactly one captured payment for this order.")
    payment = captures[0]
    if (not payment.get("id") or payment.get("order_id") != order_id
        or type(payment.get("amount")) is not int or payment["amount"] <= 0
        or payment["amount"] != order["amount"] or payment.get("currency") != order["currency"]
        or payment.get("amount_refunded", 0) != 0
        or order["provider_payment_id"] not in (None, payment["id"])):
        raise HTTPException(409, "The captured payment does not match the original order.")
    return _fulfill_capture(conn, order, payment, signature_verified=False)


@router.post("/verify")
def verify_payment(
    data: PaymentVerification,
    user_id: str = Depends(get_current_user_id),
    conn: psycopg.Connection = Depends(get_db),
):
    """Verify Razorpay signature and capture status, then activate access via PostgreSQL."""
    if client is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Payment service is currently unavailable.",
        )

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, provider_order_id, amount, payment_status, currency, checkout_razorpay_mode,
                   EXISTS (SELECT 1 FROM public.ai_credit_purchases p WHERE p.order_id = orders.id) AS credit_purchase
              FROM public.orders
             WHERE provider_order_id = %s
               AND user_id = %s
             LIMIT 1
            """,
            (data.razorpay_order_id, user_id),
        )
        order = cur.fetchone()

    if not order:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found.")

    try:
        client.utility.verify_payment_signature(data.model_dump())
    except Exception:
        return {
            "success": False,
            "message": "Payment verification failed.",
        }

    try:
        payment = client.payment.fetch(data.razorpay_payment_id)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Unable to check the payment status. Please try again.",
        ) from exc

    if order.get("checkout_razorpay_mode") not in (None, settings.razorpay_mode):
        raise HTTPException(400, "Payment environment mismatch.")
    if payment.get("id") != data.razorpay_payment_id or payment.get("order_id") != data.razorpay_order_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Payment order mismatch.")

    if payment.get("currency") != order["currency"]:
        raise HTTPException(400, "Payment currency mismatch.")
    if type(payment.get("amount")) is not int or payment["amount"] <= 0 or payment["amount"] != order["amount"]:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Payment amount mismatch.")

    payment_status = payment.get("status")
    if payment_status == "captured":
        return _fulfill_capture(conn, order, payment, signature_verified=True)

    if payment_status == "authorized":
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE public.orders
                   SET payment_status = 'submitted'
                 WHERE provider_order_id = %s
                   AND user_id = %s
                """,
                (data.razorpay_order_id, user_id),
            )
        conn.commit()
        return {
            "success": False,
            "pending": True,
            "message": "Payment is authorized and awaiting confirmation.",
        }

    return {
        "success": False,
        "message": "Payment has not been captured.",
    }

class CreditOrderRequest(BaseModel):
    package_id: UUID
    expected_amount: int = Field(gt=0)


@router.get("/credits")
def credit_summary(user_id: str = Depends(get_current_user_id), conn: psycopg.Connection = Depends(get_db)):
    if not credit_available():
        return {"available": False}
    from routes.resume_architect import _fetch_ai_credit_usage, _fetch_plan_and_limits

    plan = _fetch_plan_and_limits(conn, user_id)
    daily_limit = int(plan["ai_audit_limit"]) if plan else None
    daily_used = _fetch_ai_credit_usage(conn, user_id) if plan else None
    packages = conn.execute("""
        SELECT id, credits || ' AI Credits' AS name, credits, amount, currency FROM public.ai_credit_packages
        WHERE active ORDER BY amount, id
    """).fetchall()
    history = conn.execute("""
        SELECT o.provider_order_id, o.amount, o.currency, o.payment_status, o.order_status, o.created_date,
               p.credits || ' AI Credits' AS package_name, p.credits, p.captured_at, p.captured_payment_id, q.id AS invoice_id,
               q.invoice_number, q.invoice_pdf IS NOT NULL AS pdf_available
          FROM public.ai_credit_purchases p JOIN public.orders o ON o.id = p.order_id
          LEFT JOIN public.invoice_outbox q ON q.order_id = o.id AND q.provider_mode = 'test'
            AND q.provider_payment_id = p.captured_payment_id
         WHERE o.user_id = %s AND o.checkout_razorpay_mode = 'test'
         ORDER BY o.created_date DESC LIMIT 30
    """, (user_id,)).fetchall()
    return {"available": True, "eligible": plan is not None, "daily_limit": daily_limit,
            "daily_used": daily_used, "purchased": purchased_balance(conn, user_id, "test"),
            "packages": packages, "history": history}


@router.post("/credits/orders")
def create_credit_order(data: CreditOrderRequest, user_id: str = Depends(get_current_user_id),
                        conn: psycopg.Connection = Depends(get_db)):
    if not credit_available():
        raise HTTPException(404, "QA credit purchases are unavailable.")
    from routes.resume_architect import _fetch_plan_and_limits

    if not _fetch_plan_and_limits(conn, user_id):
        raise HTTPException(403, "An active eligible AI service is required.")
    if client is None:
        raise HTTPException(503, "Payment service is currently unavailable.")
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                 (f"qa-credit-purchase:{user_id}",))
    package = conn.execute("""
        SELECT id, credits || ' AI Credits' AS name, credits, amount, currency FROM public.ai_credit_packages
        WHERE id = %s AND active
    """, (data.package_id,)).fetchone()
    if not package or package["amount"] != data.expected_amount:
        raise HTTPException(409, "This package changed. Reload to review the current price.")
    pending = conn.execute("""
        SELECT o.provider_order_id FROM public.orders o JOIN public.ai_credit_purchases p ON p.order_id = o.id
        WHERE o.user_id = %s AND o.checkout_razorpay_mode = 'test'
          AND o.order_status = 'pending' AND p.package_id = %s
          AND o.amount = %s AND p.credits = %s
        ORDER BY o.created_date DESC LIMIT 1
    """, (user_id, data.package_id, package["amount"], package["credits"])).fetchone()
    order_id = uuid.uuid4()
    try:
        if pending:
            response = client.order.fetch(pending["provider_order_id"], timeout=6)
        else:
            response = client.order.create({
                "amount": package["amount"], "currency": package["currency"], "receipt": str(order_id),
                "notes": {"order_id": str(order_id), "purpose": "qa_ai_credit_topup"},
            }, timeout=6)
    except Exception as exc:
        raise HTTPException(502, "Could not open the Test payment order.") from exc
    if (not response.get("id") or response.get("amount") != package["amount"]
            or response.get("currency") != package["currency"]
            or (pending and response["id"] != pending["provider_order_id"])):
        raise HTTPException(502, "Payment order details do not match the package.")
    if pending and response.get("status") not in {"created", "attempted"}:
        raise HTTPException(409, "Check the existing credit payment in purchase history.")
    if not pending:
        conn.execute("""
            INSERT INTO public.orders (id, user_id, amount, currency, provider_order_id, checkout_razorpay_mode)
            VALUES (%s, %s, %s, %s, %s, 'test')
        """, (order_id, user_id, package["amount"], package["currency"], response["id"]))
        conn.execute("""
            INSERT INTO public.ai_credit_purchases (order_id, package_id, package_name, credits)
            VALUES (%s, %s, %s, %s)
        """, (order_id, package["id"], package["name"], package["credits"]))
    conn.commit()
    return {"id": response["id"], "amount": package["amount"], "currency": package["currency"],
            "key_id": settings.razorpay_key_id}


@router.post("/credits/recover/{provider_order_id}")
def recover_credit_order(provider_order_id: str, user_id: str = Depends(get_current_user_id),
                         conn: psycopg.Connection = Depends(get_db)):
    if not credit_available():
        raise HTTPException(404, "QA credit purchases are unavailable.")
    order = conn.execute("""
        SELECT o.id, o.amount, o.currency, p.captured_payment_id, true AS credit_purchase
          FROM public.orders o JOIN public.ai_credit_purchases p ON p.order_id = o.id
         WHERE o.user_id = %s AND o.provider_order_id = %s AND o.checkout_razorpay_mode = 'test'
           AND o.payment_provider = 'razorpay'
    """, (user_id, provider_order_id)).fetchone()
    if not order:
        raise HTTPException(404, "Credit order not found.")
    if client is None:
        raise HTTPException(503, "Payment service is currently unavailable.")
    try:
        response = client.order.fetch(provider_order_id, timeout=6)
        if response.get("status") != "paid":
            return {"success": False, "message": "Razorpay has not confirmed a captured payment."}
        payments = client.order.payments(provider_order_id, timeout=6).get("items", [])
    except Exception as exc:
        raise HTTPException(502, "Could not check the existing payment.") from exc
    captures = [payment for payment in payments if payment.get("status") == "captured"]
    if (response.get("id") != provider_order_id or response.get("amount_paid") != order["amount"]
            or response.get("currency") != order["currency"] or len(captures) != 1
            or captures[0].get("order_id") != provider_order_id):
        raise HTTPException(409, "The captured payment does not match this credit purchase.")
    return _fulfill_capture(conn, order, captures[0], signature_verified=False)
