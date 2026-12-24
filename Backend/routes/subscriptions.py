"""Recurring subscription creation, user subscription listing, and access check routes backed by PostgreSQL."""

from datetime import datetime, timedelta, timezone
import logging
import uuid
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
import _pg_bootstrap  # noqa: F401
import psycopg
from pydantic import BaseModel, Field
import razorpay

from config import settings
from fastapi.responses import Response
import httpx
from zoho_service import ZohoInvoice
from database import get_db
from invoice_outbox import enqueue_invoice
from paid_access import guard_checkout
from routes.auth import get_current_user_id
from routes.webhooks import dispatch_event, epoch_to_dt
from razorpay_plans import matches_monthly_plan

router = APIRouter(prefix="/api/subscriptions", tags=["Subscriptions"])
logger = logging.getLogger(__name__)

client = (
    razorpay.Client(auth=(settings.razorpay_key_id, settings.razorpay_key_secret))
    if settings.razorpay_key_id and settings.razorpay_key_secret
    else None
)

RAZORPAY_PLAN_COLUMN = (
    "provider_plan_id_test"
    if settings.razorpay_mode == "test"
    else "provider_plan_id_live"
)


class SubscriptionRequest(BaseModel):
    plan_id: str | None = None
    service: str | None = None


class SubscriptionVerification(BaseModel):
    razorpay_payment_id: str = Field(min_length=1)
    razorpay_subscription_id: str = Field(min_length=1)
    razorpay_signature: str = Field(min_length=1)


AUTOPAY_CYCLES = 12
TERMINAL_SUBSCRIPTION_STATES = {"cancelled", "completed", "expired"}


def _checkout_response(order_id, subscription):
    return {
        "success": True,
        "order_id": str(order_id),
        "subscription_id": subscription["id"],
        "short_url": subscription.get("short_url"),
        "status": subscription.get("status"),
        "key_id": settings.razorpay_key_id,
    }


def _resume_recurring_checkout(conn, user_id, product_id, plan):
    with conn.cursor() as cur:
        # Hold the transaction lock until the new pending order is reserved.
        cur.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"recurring:{user_id}:{product_id}",),
        )
        cur.execute(
            """
            SELECT DISTINCT o.id, o.order_status, o.checkout_razorpay_mode,
                            oi.plan_id, o.amount, o.currency,
                            COALESCE(o.checkout_subscription_id, s.provider_subscription_id) AS subscription_id
              FROM public.orders o
              JOIN public.order_items oi ON oi.order_id = o.id
              JOIN public.mst_plan pl ON pl.id = oi.plan_id
              LEFT JOIN public.subscriptions s ON s.order_id = o.id AND s.provider_subscription_id IS NOT NULL
             WHERE o.user_id = %s AND pl.product_id = %s
               AND (s.provider_subscription_id IS NOT NULL OR
                    (o.payment_mode = 'e-mandate' AND o.payment_provider = 'razorpay'
                     AND (o.order_status = 'pending' OR o.checkout_subscription_id IS NOT NULL)))
               AND (o.checkout_razorpay_mode IS NULL OR o.checkout_razorpay_mode = %s)
            """,
            (user_id, product_id, settings.razorpay_mode),
        )
        orders = cur.fetchall()

    pending = None
    unresolved = False
    incompatible = False
    for order in orders:
        subscription_id = order["subscription_id"]
        if not subscription_id:
            unresolved = True
            continue
        try:
            subscription = client.subscription.fetch(subscription_id)
        except Exception as exc:
            raise HTTPException(
                status_code=503, detail="Unable to confirm your existing Autopay checkout. Please try again later."
            ) from exc
        notes = subscription.get("notes")
        if subscription.get("id") != subscription_id or not isinstance(notes, dict) or notes.get("order_id") != str(order["id"]):
            raise HTTPException(status_code=409, detail="Your existing Autopay checkout needs review.")
        state = subscription.get("status")
        if state in TERMINAL_SUBSCRIPTION_STATES:
            continue
        if state == "created" and subscription.get("short_url"):
            provider_plan_id = plan.get("selected_provider_plan_id")
            if (
                pending or not provider_plan_id
                or order["plan_id"] != plan["id"]
                or order["amount"] != plan["amount"] or order["currency"] != plan["currency"]
                or subscription.get("plan_id") != provider_plan_id
                or subscription.get("total_count") != AUTOPAY_CYCLES
            ):
                incompatible = True
                continue
            try:
                provider_plan = client.plan.fetch(provider_plan_id, timeout=5)
            except Exception as exc:
                raise HTTPException(503, "Razorpay is temporarily unavailable. Your existing checkout was preserved.") from exc
            if not matches_monthly_plan(provider_plan, provider_plan_id, plan):
                incompatible = True
                continue
            pending = _checkout_response(order["id"], subscription)
            continue
        raise HTTPException(
            status_code=409,
            detail="You already have a recurring subscription for this service. Manage it before starting another.",
        )
    if unresolved:
        raise HTTPException(
            status_code=409,
            detail="An earlier Autopay checkout is still being confirmed. Please try again later or contact support.",
        )
    if incompatible:
        raise HTTPException(409, "An existing Auto-Renewal checkout conflicts with the current plan or pricing. No new checkout was created.")
    return pending


def _parse_optional_uuid(raw_value: str | None) -> str | None:
    if not raw_value:
        return None
    try:
        return str(UUID(raw_value.strip()))
    except ValueError:
        return None


@router.get("/plans")
def list_active_plans(conn: psycopg.Connection = Depends(get_db)):
    """Return active service plans and live pricing directly from PostgreSQL."""
    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT pl.id AS plan_id,
                   pl.product_id,
                   pr.slug,
                   pr.name,
                   pr.category,
                   pl.plan_interval,
                   pl.duration_days,
                   pl.amount AS amount_paise,
                   pl.currency,
                   to_jsonb(pl)->>'checkout_scope' AS checkout_scope,
                   COALESCE((to_jsonb(pl)->>'recurring_only')::boolean, FALSE) AS recurring_only,
                   pl.{RAZORPAY_PLAN_COLUMN} AS selected_provider_plan_id
              FROM public.mst_plan pl
              JOIN public.mst_product pr ON pr.id = pl.product_id
             WHERE pl.status = 'active'
               AND pr.status = 'active'
               AND pr.is_active = TRUE
                   AND pr.slug <> 'beevolve-premium'
               AND (to_jsonb(pl)->>'checkout_scope' IS NULL OR to_jsonb(pl)->>'checkout_scope' = %s)
             ORDER BY pl.created_date ASC
            """,
            (settings.razorpay_mode,),
        )
        rows = cur.fetchall()

    plans = []
    for row in rows:
        amount_paise = int(row["amount_paise"])
        amount_rupees = (
            amount_paise // 100
            if amount_paise % 100 == 0
            else round(amount_paise / 100, 2)
        )
        plans.append(
            {
                "plan_id": str(row["plan_id"]),
                "product_id": str(row["product_id"]),
                "slug": row["slug"],
                "name": row["name"],
                "category": row["category"],
                "plan_interval": row["plan_interval"],
                "duration_days": int(row["duration_days"]),
                "amount_paise": amount_paise,
                "amount_rupees": amount_rupees,
                "currency": row["currency"],
                "checkout_scope": row.get("checkout_scope"),
                "recurring_only": row.get("recurring_only", False),
                "billing_cycles": AUTOPAY_CYCLES if row["plan_interval"] == "monthly" else None,
                "autopay_enabled": (
                    row["plan_interval"] == "monthly"
                    and bool(row.get("selected_provider_plan_id"))
                ),
            }
        )

    return {"plans": plans}


@router.post("/create")
def create_subscription(
    data: SubscriptionRequest,
    user_id: str = Depends(get_current_user_id),
    conn: psycopg.Connection = Depends(get_db),
):
    """Create local order/order_items in PostgreSQL and start a Razorpay recurring subscription."""
    if client is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Payment service is currently unavailable.",
        )

    plan_uuid = _parse_optional_uuid(data.plan_id)
    service_name = (data.service or "").strip()
    if (data.plan_id is not None and not plan_uuid) or (not plan_uuid and not service_name):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A valid plan_id or service name is required.",
        )

    plan = None
    with conn.cursor() as cur:
        if plan_uuid:
            cur.execute(
                f"""
                SELECT pl.id, pl.product_id, pl.amount, pl.currency, pl.plan_interval,
                       pl.duration_days,
                       pl.{RAZORPAY_PLAN_COLUMN} AS selected_provider_plan_id
                  FROM public.mst_plan pl
                  JOIN public.mst_product pr ON pr.id = pl.product_id
                 WHERE pl.id = %s
                   AND pl.status = 'active'
                   AND pr.status = 'active'
                   AND pr.is_active = TRUE
                   AND pr.slug <> 'beevolve-premium'
                   AND (to_jsonb(pl)->>'checkout_scope' IS NULL OR to_jsonb(pl)->>'checkout_scope' = %s)
                 LIMIT 1
                """,
                (settings.razorpay_mode, plan_uuid),
            )
            plan = cur.fetchone()

        elif service_name:
            cur.execute(
                f"""
                SELECT pl.id, pl.product_id, pl.amount, pl.currency, pl.plan_interval,
                       pl.duration_days,
                       pl.{RAZORPAY_PLAN_COLUMN} AS selected_provider_plan_id
                  FROM public.mst_plan pl
                  JOIN public.mst_product pr ON pr.id = pl.product_id
                 WHERE LOWER(pr.name) = LOWER(%s)
                   AND pl.plan_interval = 'monthly'
                   AND pl.status = 'active'
                   AND pr.status = 'active'
                   AND pr.is_active = TRUE
                   AND pr.slug <> 'beevolve-premium'
                   AND (to_jsonb(pl)->>'checkout_scope' IS NULL OR to_jsonb(pl)->>'checkout_scope' = %s)
                 ORDER BY COALESCE((to_jsonb(pl)->>'recurring_only')::boolean, FALSE) DESC,
                          pl.created_date ASC
                 LIMIT 1
                """,
                (settings.razorpay_mode, service_name),
            )
            plan = cur.fetchone()

    if not plan:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Plan not found or not configured for autopay.",
        )

    if plan["plan_interval"] != "monthly":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Monthly Autopay requires a monthly PostgreSQL plan.",
        )

    pending = _resume_recurring_checkout(conn, user_id, plan["product_id"], plan)
    if pending:
        return pending
    guard_checkout(conn, user_id, plan["id"], recurring=True)

    provider_plan_id = plan.get("selected_provider_plan_id")
    if not provider_plan_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"No Razorpay {settings.razorpay_mode} Plan ID is configured for this plan.",
        )

    try:
        provider_plan = client.plan.fetch(provider_plan_id)
    except Exception as exc:
        logger.warning(
            "Razorpay Plan ID is unavailable in the configured %s account",
            settings.razorpay_mode,
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "The configured Razorpay Plan ID is unavailable in the selected "
                f"{settings.razorpay_mode} account. Check the matching provider_plan_id column."
            ),
        ) from exc

    if not matches_monthly_plan(provider_plan, provider_plan_id, plan):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "The Razorpay Plan price, currency or billing frequency does not match "
                "the selected monthly plan."
            ),
        )

    order_id = str(uuid.uuid4())
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO public.orders
              (id, user_id, payment_mode, payment_provider, amount, currency, checkout_razorpay_mode)
            VALUES (%s, %s, 'e-mandate', 'razorpay', %s, %s, %s)
            """,
            (order_id, user_id, int(plan["amount"]), str(plan["currency"]), settings.razorpay_mode),
        )
        cur.execute(
            """
            INSERT INTO public.order_items (order_id, plan_id, amount)
            VALUES (%s, %s, %s)
            """,
            (order_id, plan["id"], int(plan["amount"])),
        )
    conn.commit()

    try:
        subscription = client.subscription.create(
            {
                "plan_id": provider_plan_id,
                "customer_notify": 1,
                "total_count": AUTOPAY_CYCLES,
                "notes": {
                    "order_id": order_id,
                },
            }
        )
    except Exception as exc:
        logger.exception("Razorpay subscription creation failed for order %s", order_id)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=(
                "Unable to start the subscription. "
                "The local order may still exist; contact support before retrying."
            ),
        ) from exc

    with conn.cursor() as cur:
        cur.execute(
            "UPDATE public.orders SET checkout_subscription_id = %s WHERE id = %s",
            (subscription["id"], order_id),
        )
    conn.commit()
    return _checkout_response(order_id, subscription)


def _set_autopay_schedule(
    conn: psycopg.Connection,
    order_id: str,
    subscription: dict,
) -> None:
    """Populate autopay_expires_at and fallback next_charge_at on active recurring subscriptions."""
    explicit_end = epoch_to_dt(subscription.get("end_at") or subscription.get("expire_by"))
    try:
        total_cycles = max(1, int(subscription.get("total_count") or 12))
    except (TypeError, ValueError):
        total_cycles = 12

    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE public.subscriptions s
               SET autopay_expires_at = COALESCE(
                       %s::timestamptz,
                       s.autopay_expires_at,
                       s.starts_at + (COALESCE(pl.duration_days, 30) * %s) * INTERVAL '1 day'
                   ),
                   next_charge_at = COALESCE(s.next_charge_at, s.expires_at)
              FROM public.mst_plan pl
             WHERE pl.id = s.plan_id
               AND s.order_id = %s::uuid
               AND s.auto_renew = TRUE
            """,
            (explicit_end, total_cycles, order_id),
        )


def _verify_payment_belongs_to_subscription(
    payment: dict,
    subscription_id: str,
    payment_id: str,
) -> bool:
    """Ensure the fetched Razorpay payment belongs to the verified subscription."""
    if payment.get("id") != payment_id or (
        payment.get("subscription_id") and payment["subscription_id"] != subscription_id
    ):
        raise HTTPException(status_code=400, detail="Payment subscription mismatch.")

    invoice_id = payment.get("invoice_id")
    if invoice_id:
        invoice = client.invoice.fetch(invoice_id)
        if invoice.get("id") != invoice_id or invoice.get("subscription_id") != subscription_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Payment subscription mismatch.",
            )
        if (
            invoice.get("order_id")
            and payment.get("order_id")
            and invoice.get("order_id") != payment.get("order_id")
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Payment order mismatch.",
            )
        if invoice.get("payment_id") and invoice["payment_id"] != payment_id:
            raise HTTPException(status_code=400, detail="Invoice payment mismatch.")
        return True

    if payment.get("subscription_id") == subscription_id:
        return True

    invoices = (client.invoice.all({"subscription_id": subscription_id}) or {}).get("items") or []
    for inv in invoices:
        if inv.get("subscription_id") != subscription_id:
            continue
        same_order = payment.get("order_id") and inv.get("order_id") == payment["order_id"]
        same_payment = inv.get("payment_id") == payment_id
        if not (same_order or same_payment):
            continue
        if (
            (inv.get("payment_id") and not same_payment)
            or (inv.get("order_id") and payment.get("order_id") and not same_order)
        ):
            raise HTTPException(status_code=400, detail="Invoice payment or order mismatch.")
        return True
    # The provider may not have published the invoice linkage yet.
    return False


@router.post("/recover/{plan_id}")
def recover_subscription(
    plan_id: UUID,
    user_id: str = Depends(get_current_user_id),
    conn: psycopg.Connection = Depends(get_db),
):
    """Check the original pending agreement without creating a subscription or payment."""
    if client is None:
        raise HTTPException(503, "Razorpay is temporarily unavailable.")
    with conn.cursor() as cur:
        cur.execute(
            """SELECT o.id, o.checkout_subscription_id, o.amount, o.currency
                 FROM public.orders o
                WHERE o.user_id = %s AND o.checkout_razorpay_mode = %s
                  AND o.payment_provider = 'razorpay' AND o.order_status = 'pending'
                  AND o.checkout_subscription_id IS NOT NULL
                  AND EXISTS (SELECT 1 FROM public.order_items i
                               JOIN public.mst_plan p ON p.id = i.plan_id
                               WHERE i.order_id = o.id AND p.product_id =
                                 (SELECT product_id FROM public.mst_plan WHERE id = %s))
                ORDER BY o.created_date DESC LIMIT 2""",
            (user_id, settings.razorpay_mode, plan_id),
        )
        orders = cur.fetchall()
    if not orders:
        raise HTTPException(404, "No pending AutoPay checkout was found. Check your dashboard for existing access.")
    if len(orders) != 1:
        raise HTTPException(409, "Multiple pending AutoPay setups require review. Do not pay again.")
    order = orders[0]
    sid = order["checkout_subscription_id"]
    try:
        subscription = client.subscription.fetch(sid, timeout=5)
        notes = subscription.get("notes")
        if subscription.get("id") != sid or not isinstance(notes, dict) or notes.get("order_id") != str(order["id"]):
            raise HTTPException(409, "Razorpay subscription does not match this checkout.")
        invoices = client.invoice.all({"subscription_id": sid, "count": 100}, timeout=5)["items"]
        if len(invoices) >= 100:
            raise HTTPException(409, "This agreement requires payment history review.")
        paid = [inv for inv in invoices if inv.get("status") == "paid"]
        if not paid:
            return {"success": False, "pending": True,
                    "message": "Razorpay has not confirmed the first payment. Do not authorize again."}
        if len(paid) != 1:
            raise HTTPException(409, "Multiple paid invoices require review before recovery.")
        invoice = paid[0]
        payment_id = invoice.get("payment_id")
        if not payment_id or invoice.get("subscription_id") != sid:
            raise HTTPException(409, "Razorpay has not confirmed the invoice payment link.")
        payment = client.payment.fetch(payment_id, timeout=5)
        if (payment.get("id") != payment_id or payment.get("status") != "captured"
            or type(payment.get("amount")) is not int or payment["amount"] <= 0
            or payment["amount"] != order["amount"] or payment.get("currency") != order["currency"]
            or invoice.get("amount_paid") != order["amount"]
            or not invoice.get("order_id") or invoice["order_id"] != payment.get("order_id")
            or payment.get("amount_refunded", 0) != 0):
            raise HTTPException(409, "Razorpay has not confirmed a matching captured first payment.")
        # Reuse the independently verified, idempotent charge path, including the invoice outbox.
        dispatch_event(conn, "subscription.charged", {"payload": {
            "subscription": {"entity": subscription}, "payment": {"entity": payment},
        }})
        conn.commit()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, "Could not verify the existing AutoPay payment. Retry this check without paying again.") from exc
    return {"success": True, "message": "AutoPay payment verified. Check your dashboard."}


@router.post("/verify")
def verify_subscription(
    data: SubscriptionVerification,
    user_id: str = Depends(get_current_user_id),
    conn: psycopg.Connection = Depends(get_db),
):
    """Verify Razorpay subscription checkout signature and capture status, then activate in PostgreSQL."""
    if client is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Payment service is currently unavailable.",
        )

    try:
        client.utility.verify_subscription_payment_signature(data.model_dump())
    except Exception:
        return {
            "success": False,
            "message": "Subscription verification failed.",
        }

    mandate_authorized = False
    try:
        subscription = client.subscription.fetch(data.razorpay_subscription_id, timeout=5)
        payment = client.payment.fetch(data.razorpay_payment_id, timeout=5)
        if subscription.get("id") != data.razorpay_subscription_id:
            raise HTTPException(status_code=400, detail="Subscription ID mismatch.")
        linked = _verify_payment_belongs_to_subscription(
            payment,
            data.razorpay_subscription_id,
            data.razorpay_payment_id,
        )
        mandate_authorized = (
            payment.get("method") == "emandate"
            and payment.get("amount") == 0
            and payment.get("status") == "authorized"
        )
    except HTTPException:
        raise
    except razorpay.errors.BadRequestError as exc:
        if str(exc).strip().lower() == "too many requests":
            raise HTTPException(
                503, "Razorpay is temporarily limiting verification requests. Please wait and retry verification without paying again.",
            ) from exc
        raise HTTPException(502, "Razorpay could not verify this checkout. Do not pay again until its status is known.") from exc
    except Exception as exc:
        logger.exception(
            "Unable to fetch Razorpay subscription %s or payment %s",
            data.razorpay_subscription_id,
            data.razorpay_payment_id,
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Razorpay is temporarily unavailable. Retry verification without making another payment.",
        ) from exc

    raw_notes = subscription.get("notes")
    notes = raw_notes if isinstance(raw_notes, dict) else {}
    order_uuid = _parse_optional_uuid(str(notes.get("order_id") or ""))
    if not order_uuid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Subscription order reference is missing.",
        )

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, user_id, amount, currency, order_status, payment_status
              FROM public.orders
             WHERE id = %s
               AND user_id = %s
             LIMIT 1
            """,
            (order_uuid, user_id),
        )
        order = cur.fetchone()

    if not order:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found.")

    if payment.get("currency") != order["currency"]:
        raise HTTPException(status_code=400, detail="Payment currency mismatch.")

    if mandate_authorized:
        amount = f'{int(order["amount"]) / 100:.2f}'.rstrip("0").rstrip(".")
        price = f"₹{amount}" if order["currency"] == "INR" else f'{order["currency"]} {amount}'
        return {
            "success": False,
            "pending": True,
            "message": f"Mandate authorized. Your first {price} payment is not confirmed yet.",
        }

    try:
        paid_amount = int(payment.get("amount", -1))
    except (TypeError, ValueError):
        paid_amount = -1

    if paid_amount != int(order["amount"]):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Payment amount mismatch.",
        )

    payment_status = payment.get("status")
    if not linked and payment_status in {"authorized", "captured"}:
        return {
            "success": False,
            "pending": True,
            "message": "Razorpay has not confirmed the payment link yet. Please do not pay again.",
        }
    if payment_status == "captured":
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT public.apply_subscription_charged(
                  %s::uuid, %s::text, %s::text, %s::text, %s::integer,
                  %s::timestamptz, %s::timestamptz, %s::timestamptz, %s::text
                )
                """,
                (
                    order_uuid,
                    data.razorpay_subscription_id,
                    data.razorpay_payment_id,
                    payment.get("order_id"),
                    paid_amount,
                    epoch_to_dt(payment.get("created_at")),
                    epoch_to_dt(subscription.get("current_end")),
                    epoch_to_dt(subscription.get("charge_at")),
                    payment.get("method"),
                ),
            )
        _set_autopay_schedule(conn, order_uuid, subscription)
        enqueue_invoice(conn, payment, recurring=True, cycle=subscription)
        conn.commit()
        return {
            "success": True,
            "message": "Autopay subscription activated successfully!",
        }

    if payment_status == "authorized":
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE public.orders
                   SET payment_status = 'submitted'
                 WHERE id = %s
                   AND user_id = %s
                """,
                (order_uuid, user_id),
            )
        conn.commit()
        return {
            "success": False,
            "pending": True,
            "message": "Autopay authorization is pending confirmation.",
        }

    return {
        "success": False,
        "message": "Subscription payment has not been captured.",
    }


@router.post("/{subscription_id}/turn-off-auto-renewal")
def turn_off_auto_renewal(
    subscription_id: UUID,
    user_id: str = Depends(get_current_user_id),
    conn: psycopg.Connection = Depends(get_db),
):
    if client is None:
        raise HTTPException(status_code=503, detail="Payment service is currently unavailable.")
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT s.provider_subscription_id, s.order_id, s.expires_at,
                   o.checkout_razorpay_mode
              FROM public.subscriptions s JOIN public.orders o ON o.id = s.order_id
             WHERE s.id = %s AND s.user_id = %s AND s.provider_subscription_id IS NOT NULL
             FOR UPDATE OF s
            """,
            (subscription_id, user_id),
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Recurring subscription not found.")
        if row["checkout_razorpay_mode"] not in (None, settings.razorpay_mode):
            raise HTTPException(status_code=409, detail="This subscription belongs to another payment environment.")
        sid = row["provider_subscription_id"]
        try:
            remote = client.subscription.fetch(sid)
            notes = remote.get("notes")
            if remote.get("id") != sid or not isinstance(notes, dict) or notes.get("order_id") != str(row["order_id"]):
                raise HTTPException(status_code=409, detail="Could not confirm subscription ownership with Razorpay.")
            if remote.get("status") not in TERMINAL_SUBSCRIPTION_STATES:
                # Stop provider billing now. Beevolve retains the already-paid access period.
                client.subscription.cancel(sid, {"cancel_at_cycle_end": 0})
                remote = client.subscription.fetch(sid)
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=502, detail="Razorpay did not confirm that Auto-Renewal stopped. Check again before retrying.") from exc
        if remote.get("id") != sid or remote.get("status") not in TERMINAL_SUBSCRIPTION_STATES:
            raise HTTPException(status_code=502, detail="Razorpay has not confirmed that Auto-Renewal stopped.")
        cur.execute(
            "SELECT public.apply_subscription_status(%s::text, 'cancelled', NULL)",
            (sid,),
        )
    return {"auto_renew": False, "access_valid_until": row["expires_at"]}


@router.post("/orders/{order_id}/discard-recurring-checkout")
def discard_recurring_checkout(
    order_id: UUID,
    user_id: str = Depends(get_current_user_id),
    conn: psycopg.Connection = Depends(get_db),
):
    if client is None:
        raise HTTPException(503, "Razorpay is temporarily unavailable.")
    with conn.cursor() as cur:
        cur.execute(
            """SELECT checkout_subscription_id, order_status, provider_payment_id
                 FROM public.orders WHERE id = %s AND user_id = %s
                  AND checkout_razorpay_mode = %s AND payment_provider = 'razorpay'
                 FOR UPDATE""", (order_id, user_id, settings.razorpay_mode),
        )
        order = cur.fetchone()
        if not order or not order["checkout_subscription_id"]:
            raise HTTPException(404, "Pending recurring checkout not found.")
        if order["order_status"] not in {"pending", "failed"} or order["provider_payment_id"]:
            raise HTTPException(409, "This checkout has payment activity and cannot be discarded.")
        sid = order["checkout_subscription_id"]
        try:
            remote = client.subscription.fetch(sid, timeout=5)
            notes = remote.get("notes")
            if remote.get("id") != sid or not isinstance(notes, dict) or notes.get("order_id") != str(order_id):
                raise HTTPException(409, "Razorpay could not confirm the checkout reference.")
            if remote.get("status") not in TERMINAL_SUBSCRIPTION_STATES:
                if (remote.get("status") != "created" or remote.get("paid_count") != 0
                    or remote.get("auth_attempts") != 0 or remote.get("charge_at")
                    or remote.get("token_id") or remote.get("payment_method")):
                    raise HTTPException(409, "Razorpay reports authorization or billing activity. This checkout cannot be discarded.")
                invoices = client.invoice.all({"subscription_id": sid, "count": 100}, timeout=5)
                items = invoices.get("items")
                if (not isinstance(items, list) or len(items) >= 100
                    or any(i.get("subscription_id") != sid or i.get("payment_id")
                           or (i.get("status") == "issued" and i.get("amount_paid") != 0)
                           or i.get("status") not in {"draft", "issued", "expired", "cancelled", "failed"}
                           for i in items)):
                    raise HTTPException(409, "Razorpay reports invoice activity that prevents safe discard.")
                client.subscription.cancel(sid, {"cancel_at_cycle_end": 0}, timeout=5)
                remote = client.subscription.fetch(sid, timeout=5)
            if remote.get("id") != sid or remote.get("status") not in TERMINAL_SUBSCRIPTION_STATES:
                raise HTTPException(503, "Razorpay has not confirmed closure. Retry Discard Checkout.")
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(503, "Razorpay could not verify closure. Retry Discard Checkout before starting a replacement.") from exc
        cur.execute("UPDATE public.orders SET order_status = 'failed' WHERE id = %s AND order_status = 'pending'", (order_id,))
    return {"discarded": True}


@router.get("/history")
def get_purchase_history(
    user_id: str = Depends(get_current_user_id),
    conn: psycopg.Connection = Depends(get_db),
):
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT o.id AS order_id, pr.id AS product_id, pr.name AS product_name, pr.slug AS product_slug,
                   o.created_date, o.order_status, o.checkout_subscription_id,
                   s.subscription_status, s.starts_at, s.expires_at,
                   COALESCE(sp.provider_payment_id, o.provider_payment_id) AS payment_id,
                   COALESCE(sp.payment_status, o.payment_status) AS payment_status,
                   COALESCE(sp.amount, oi.amount) AS amount, o.currency,
                   COALESCE(sp.payment_date, inv.paid_date::timestamptz) AS payment_date,
                   inv.id AS invoice_id, inv.state AS invoice_state, COALESCE(inv.invoice_number, inv.zoho_invoice_number) AS invoice_number,
                   (inv.invoice_pdf IS NOT NULL OR (inv.zoho_invoice_id IS NOT NULL AND inv.zoho_payment_id IS NOT NULL
                        AND inv.step = 'email')) AS invoice_pdf_available,
                   (inv.id IS NOT NULL OR (sp.id IS NULL AND o.signature_verified
                      AND o.payment_status = 'credited' AND o.provider_payment_id IS NOT NULL)) AS verified_paid
              FROM public.orders o
              JOIN public.order_items oi ON oi.order_id = o.id
              JOIN public.mst_plan pl ON pl.id = oi.plan_id
              JOIN public.mst_product pr ON pr.id = pl.product_id
              LEFT JOIN public.subscriptions s ON s.order_id = o.id AND s.plan_id = oi.plan_id
              LEFT JOIN public.subscription_payments sp ON sp.subscription_id = s.id
              LEFT JOIN public.invoice_outbox inv ON inv.order_id = o.id
                AND inv.provider_payment_id = COALESCE(sp.provider_payment_id, o.provider_payment_id)
             WHERE o.user_id = %s
               AND (o.checkout_razorpay_mode IS NULL OR o.checkout_razorpay_mode = %s)
             ORDER BY COALESCE(sp.payment_date, o.created_date) DESC
            """,
            (user_id, settings.razorpay_mode),
        )
        return {"history": cur.fetchall()}


@router.get("/products/{product_id}/invoices")
def list_service_invoices(
    product_id: uuid.UUID,
    user_id: str = Depends(get_current_user_id),
    conn: psycopg.Connection = Depends(get_db),
):
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT q.id, COALESCE(q.invoice_number, q.zoho_invoice_number) AS invoice_number, q.paid_date,
                   q.amount, q.currency, q.state, q.step, q.customer_name, q.service_name, q.email_state,
                   q.provider_payment_id AS payment_reference,
                   (SELECT max(s.expires_at) FROM public.subscriptions s WHERE s.order_id = o.id
                     AND s.provider_subscription_id IS NULL) AS access_valid_until,
                   (q.invoice_pdf IS NOT NULL OR (q.zoho_invoice_id IS NOT NULL AND q.zoho_payment_id IS NOT NULL
                     AND q.step = 'email')) AS pdf_available,
                   EXISTS (SELECT 1 FROM public.subscriptions s
                           JOIN public.subscription_payments sp ON sp.subscription_id = s.id
                           WHERE s.order_id = o.id AND sp.provider_payment_id = q.provider_payment_id)
                     AS recurring
              FROM public.invoice_outbox q
              JOIN public.orders o ON o.id = q.order_id
             WHERE o.user_id = %s AND q.provider_mode = %s
               AND EXISTS (
                 SELECT 1 FROM public.order_items i JOIN public.mst_plan p ON p.id = i.plan_id
                 WHERE i.order_id = o.id AND p.product_id = %s
               )
             ORDER BY q.paid_date DESC, q.id DESC
            """,
            (user_id, settings.razorpay_mode, product_id),
        )
        return {"invoices": cur.fetchall()}


@router.get("/invoices/{invoice_id}")
def download_invoice(
    invoice_id: int,
    user_id: str = Depends(get_current_user_id),
    conn: psycopg.Connection = Depends(get_db),
    inline: bool = False,
):
    with conn.cursor() as cur:
        cur.execute(
            """SELECT inv.zoho_invoice_id, inv.zoho_organization_id, inv.invoice_number, inv.invoice_pdf
                 FROM public.invoice_outbox inv JOIN public.orders o ON o.id = inv.order_id
                WHERE inv.id = %s AND o.user_id = %s AND inv.provider_mode = %s
                  AND (inv.invoice_pdf IS NOT NULL OR (inv.step = 'email' AND inv.zoho_payment_id IS NOT NULL))""",
            (invoice_id, user_id, settings.razorpay_mode),
        )
        invoice = cur.fetchone()
    if invoice and invoice["invoice_pdf"]:
        return Response(bytes(invoice["invoice_pdf"]), media_type="application/pdf", headers={
            "Content-Disposition": f'{("inline" if inline else "attachment")}; filename="{invoice["invoice_number"]}.pdf"',
            "Cache-Control": "private, no-store",
        })
    if not invoice or settings.razorpay_mode != "test":
        raise HTTPException(404, "Paid invoice unavailable.")
    provider_id = str(invoice["zoho_invoice_id"] or "")
    if not provider_id.isascii() or not provider_id.isdecimal():
        raise HTTPException(404, "Paid invoice unavailable.")
    try:
        with httpx.Client(timeout=12, follow_redirects=False) as http:
            zoho = ZohoInvoice(http)
            if invoice["zoho_organization_id"] != zoho.organization:
                raise HTTPException(404, "Paid invoice unavailable.")
            result = http.get(
                f"https://www.zohoapis.in/invoice/v3/invoices/{provider_id}",
                params={"organization_id": zoho.organization},
                headers={"Authorization": f"Zoho-oauthtoken {zoho.access_token()}",
                         "Accept": "application/pdf"},
            )
            result.raise_for_status()
            if not result.content.startswith(b"%PDF-"):
                raise ValueError("Zoho did not return a PDF")
    except HTTPException:
        raise
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        raise HTTPException(502, "The invoice PDF is temporarily unavailable.") from exc
    return Response(result.content, media_type="application/pdf", headers={
        "Content-Disposition": f'{("inline" if inline else "attachment")}; filename="Beevolve-invoice-{invoice_id}.pdf"',
        "Cache-Control": "private, no-store",
    })


@router.get("/me")
def get_my_subscriptions(
    user_id: str = Depends(get_current_user_id),
    conn: psycopg.Connection = Depends(get_db),
):
    """Return the logged-in user's subscriptions joined with plan and product metadata."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT s.id, s.product_id, s.plan_id, s.order_id,
                   s.subscription_status, s.starts_at, s.expires_at,
                   s.auto_renew, s.provider_subscription_id,
                   s.auth_status, s.next_charge_at, s.autopay_expires_at, s.created_date, s.status,
                   pl.plan_interval, pl.duration_days, COALESCE(o.amount, pl.amount) AS amount, pl.currency,
                   pr.slug AS product_slug, pr.name AS product_name,
                   pr.category AS product_category
              FROM public.subscriptions s
              JOIN public.mst_plan pl ON pl.id = s.plan_id
              LEFT JOIN public.orders o ON o.id = s.order_id
              JOIN public.mst_product pr ON pr.id = s.product_id
             WHERE s.user_id = %s
             ORDER BY s.created_date DESC
            """,
            (user_id,),
        )
        rows = cur.fetchall()

    subscriptions = []
    now = datetime.now(timezone.utc)
    for row in rows:
        access_status = "unavailable"
        if row.get("status", "active") == "active" and row["subscription_status"] in {"active", "expired"}:
            if row["expires_at"] and row["expires_at"] <= now:
                access_status = "expired"
            elif row["subscription_status"] == "active" and (not row["starts_at"] or row["starts_at"] <= now):
                access_status = "active"
        autopay_expires = row.get("autopay_expires_at")
        if autopay_expires is None and row.get("auto_renew") and row.get("starts_at"):
            autopay_expires = row["starts_at"] + timedelta(days=int(row.get("duration_days") or 30) * 12)
        subscriptions.append(
            {
                "id": str(row["id"]),
                "product_id": str(row["product_id"]),
                "product_name": row["product_name"],
                "plan_id": str(row["plan_id"]),
                "order_id": str(row["order_id"]),
                "subscription_status": row["subscription_status"],
                "access_status": access_status,
                "provider_confirmed_next_payment": False,
                "starts_at": row["starts_at"].isoformat() if row["starts_at"] else None,
                "expires_at": row["expires_at"].isoformat() if row["expires_at"] else None,
                "auto_renew": bool(row["auto_renew"]),
                "provider_subscription_id": row["provider_subscription_id"],
                "auth_status": row["auth_status"],
                "next_charge_at": (
                    row["next_charge_at"].isoformat() if row["next_charge_at"] else None
                ),
                "autopay_expires_at": (
                    autopay_expires.isoformat() if autopay_expires else None
                ),
                "created_date": (
                    row["created_date"].isoformat() if row["created_date"] else None
                ),
                "mst_plan": {
                    "plan_interval": row["plan_interval"],
                    "duration_days": row["duration_days"],
                    "amount": row["amount"],
                    "currency": row["currency"],
                    "mst_product": {
                        "id": str(row["product_id"]),
                        "slug": row["product_slug"],
                        "name": row["product_name"],
                        "category": row["product_category"],
                    },
                },
            }
        )

    # Local dates may include a fallback estimate. Only expose a charge date
    # as confirmed when the current provider record agrees with this order.
    if client is not None:
        for item in subscriptions:
            if not item["provider_subscription_id"]:
                continue
            expected_status = "pending" if item["auth_status"] == "pending" else "active"
            if expected_status == "active" and not item["auto_renew"]:
                continue
            try:
                remote = client.subscription.fetch(item["provider_subscription_id"], timeout=3)
                notes = remote.get("notes")
                if (remote.get("id") == item["provider_subscription_id"]
                    and remote.get("status") == expected_status and type(remote.get("charge_at")) is int
                    and isinstance(notes, dict) and notes.get("order_id") == item["order_id"]):
                    charge = epoch_to_dt(remote["charge_at"])
                    if charge > now:
                        item["next_charge_at"] = charge.isoformat()
                        item["provider_confirmed_next_payment"] = True
            except Exception:
                logger.warning("Upcoming payment could not be confirmed with Razorpay")
    return {"subscriptions": subscriptions}


@router.get("/access/{product_id}")
def check_product_access(
    product_id: UUID,
    user_id: str = Depends(get_current_user_id),
    conn: psycopg.Connection = Depends(get_db),
):
    """Check whether the user currently holds an active non-expired subscription for product_id."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, subscription_status, starts_at, expires_at
              FROM public.subscriptions
             WHERE user_id = %s
               AND product_id = %s
               AND subscription_status = 'active'
               AND status = 'active'
            """,
            (user_id, str(product_id)),
        )
        records = cur.fetchall()

    now = datetime.now(timezone.utc)
    for record in records:
        starts_at = record.get("starts_at")
        expires_at = record.get("expires_at")
        if starts_at and starts_at > now:
            continue
        if expires_at and expires_at <= now:
            continue
        return {
            "has_access": True,
            "product_id": str(product_id),
            "message": "Access granted.",
        }

    return {
        "has_access": False,
        "product_id": str(product_id),
        "message": "An active purchase is required to access this service.",
    }
