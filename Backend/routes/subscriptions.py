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
from database import get_db
from invoice_outbox import enqueue_invoice
from routes.auth import get_current_user_id
from routes.webhooks import epoch_to_dt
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


def _resume_recurring_checkout(conn, user_id, product_id):
    with conn.cursor() as cur:
        # Hold the transaction lock until the new pending order is reserved.
        cur.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"recurring:{user_id}:{product_id}",),
        )
        cur.execute(
            """
            SELECT DISTINCT o.id, o.order_status, o.checkout_razorpay_mode,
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
                   COALESCE((to_jsonb(pl)->>'recurring_only')::boolean, FALSE) AS recurring_only,
                   pl.{RAZORPAY_PLAN_COLUMN} AS selected_provider_plan_id
              FROM public.mst_plan pl
              JOIN public.mst_product pr ON pr.id = pl.product_id
             WHERE pl.status = 'active'
               AND pr.status = 'active'
               AND pr.is_active = TRUE
             ORDER BY pl.created_date ASC
            """,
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
                "recurring_only": row.get("recurring_only", False),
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
                 LIMIT 1
                """,
                (plan_uuid,),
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
                 ORDER BY COALESCE((to_jsonb(pl)->>'recurring_only')::boolean, FALSE) DESC,
                          pl.created_date ASC
                 LIMIT 1
                """,
                (service_name,),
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

    pending = _resume_recurring_checkout(conn, user_id, plan["product_id"])
    if pending:
        return pending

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
                "total_count": 12,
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
        subscription = client.subscription.fetch(data.razorpay_subscription_id)
        payment = client.payment.fetch(data.razorpay_payment_id)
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
    except Exception as exc:
        logger.exception(
            "Unable to fetch Razorpay subscription %s or payment %s",
            data.razorpay_subscription_id,
            data.razorpay_payment_id,
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Unable to check the subscription status. Please try again.",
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
        # In Razorpay Test Mode, eMandate checkout only creates a ₹0 authorized
        # mandate and Razorpay does not auto-debit the first cycle. Once the
        # Razorpay signature and subscription/payment linkage are verified, record
        # the first cycle identically to a captured subscription charge.
        if settings.razorpay_mode == "test":
            charge_amount = int(order["amount"])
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
                        charge_amount,
                        epoch_to_dt(payment.get("created_at")),
                        epoch_to_dt(subscription.get("current_end")),
                        epoch_to_dt(subscription.get("charge_at")),
                        payment.get("method"),
                    ),
                )
            _set_autopay_schedule(conn, order_uuid, subscription)
            enqueue_invoice(
                conn,
                {**payment, "amount": charge_amount, "status": "captured"},
                recurring=True,
            )
            conn.commit()
            return {
                "success": True,
                "message": "eMandate authorized and subscription activated!",
            }

        # In Live Mode (or when linkage is not yet published), do not grant access
        # until bank debit (subscription.charged) is confirmed.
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
        enqueue_invoice(conn, payment, recurring=True)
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
                   s.auth_status, s.next_charge_at, s.autopay_expires_at, s.created_date,
                   pl.plan_interval, pl.duration_days, pl.amount, pl.currency,
                   pr.slug AS product_slug, pr.name AS product_name,
                   pr.category AS product_category
              FROM public.subscriptions s
              JOIN public.mst_plan pl ON pl.id = s.plan_id
              JOIN public.mst_product pr ON pr.id = s.product_id
             WHERE s.user_id = %s
             ORDER BY s.created_date DESC
            """,
            (user_id,),
        )
        rows = cur.fetchall()

    subscriptions = []
    for row in rows:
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
