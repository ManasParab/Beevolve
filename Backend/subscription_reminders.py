"""Persist subscription reminders and optionally deliver controlled Test emails."""
import logging
import os
import time
from datetime import datetime, timedelta, timezone

import razorpay

from config import settings
from database import open_connection
from routes.auth import _send_smtp_email

logger = logging.getLogger(__name__)


def record(cur, user, product, key, message, *, simulated=False, email=True):
    for channel in ("in_app", "email") if email else ("in_app",):
        cur.execute("""INSERT INTO public.notifications
                        (user_id, product_id, event_key, message, channel, simulated)
                        VALUES (%s,%s,%s,%s,%s,%s)
                        ON CONFLICT (user_id,event_key,channel) DO NOTHING""",
                    (user, product, key, message, channel, simulated))


def reminder_window(target, now):
    """Each reminder belongs to exactly one day-wide window."""
    remaining = target - now
    if timedelta(days=6) < remaining <= timedelta(days=7):
        return 7
    if timedelta(0) < remaining <= timedelta(days=1):
        return 1
    return None


def scan(conn, cutoff, provider, now=None):
    now = now or datetime.now(timezone.utc)
    with conn.cursor() as cur:
        cur.execute("""WITH periods AS (
                         SELECT DISTINCT ON (s.user_id,s.product_id) s.id,s.user_id,s.product_id,
                                s.expires_at,p.name
                           FROM public.subscriptions s JOIN public.mst_product p ON p.id=s.product_id
                           JOIN public.orders o ON o.id=s.order_id
                          WHERE s.status='active' AND s.subscription_status='active'
                            AND s.expires_at IS NOT NULL AND o.payment_status='credited'
                            AND (o.checkout_razorpay_mode IS NULL OR o.checkout_razorpay_mode='test')
                            AND (o.signature_verified OR EXISTS (
                                SELECT 1 FROM public.invoice_outbox q WHERE q.order_id=o.id
                                AND q.provider_mode='test'))
                          ORDER BY s.user_id,s.product_id,s.expires_at DESC
                       )
                       SELECT periods.*, a.id AS agreement_id, a.provider_subscription_id, a.order_id, a.amount, a.currency,
                              a.next_charge_at
                         FROM periods LEFT JOIN LATERAL (
                           SELECT s.id,s.provider_subscription_id,o.id AS order_id,o.amount,o.currency,s.next_charge_at
                           FROM public.subscriptions s JOIN public.orders o ON o.id=s.order_id
                           WHERE s.user_id=periods.user_id AND s.product_id=periods.product_id
                             AND s.provider_subscription_id IS NOT NULL
                             AND (s.auto_renew OR s.auth_status IN ('authenticated','active','pending','halted','paused'))
                             AND (o.checkout_razorpay_mode IS NULL OR o.checkout_razorpay_mode='test')
                         ) a ON TRUE
                        WHERE periods.expires_at >= %s
                          AND (periods.expires_at <= %s OR a.next_charge_at BETWEEN %s AND %s)""",
                    (cutoff, now + timedelta(days=7), now, now + timedelta(days=7)))
        for row in cur.fetchall():
            expiry = row["expires_at"]
            if row["provider_subscription_id"]:
                candidate = row["next_charge_at"]
                if not candidate or not reminder_window(candidate, now):
                    continue
                try:
                    remote = provider.subscription.fetch(row["provider_subscription_id"], timeout=5)
                    stamp = remote.get("charge_at")
                    if (remote.get("id") != row["provider_subscription_id"]
                        or remote.get("status") != "active" or type(stamp) is not int
                        or not isinstance(remote.get("notes"), dict)
                        or remote["notes"].get("order_id") != str(row["order_id"])):
                        continue
                    date = datetime.fromtimestamp(stamp, timezone.utc)
                except Exception:
                    logger.warning("Razorpay reminder schedule could not be verified")
                    continue
                days = reminder_window(date, now)
                if days:
                    message = f'{row["name"]}: automatic payment of {row["currency"]} {row["amount"]/100:.2f} on {date:%d %b %Y}.'
                    record(cur,row["user_id"],row["product_id"],f'auto:{row["agreement_id"]}:{stamp}:{days}',message)
                continue
            days = reminder_window(expiry, now)
            if days or cutoff <= expiry <= now:
                event = days or "expired"
                name = row["name"]
                if days == 1:
                    message = f"{name} — Expiring soon: Your access expires in 1 day. Renew to continue using this service."
                elif days == 7:
                    message = f"{name} — Renewal reminder: Your access expires in 7 days. Renew before your subscription ends."
                else:
                    message = f"{name} — Access expired: Renew to continue using this service."
                record(cur,row["user_id"],row["product_id"],f'expiry:{row["product_id"]}:{expiry.isoformat()}:{event}',message)
    conn.commit()


def send_one(conn, recipient, *, simulated=False, user_id=None):
    if not simulated and not user_id:
        return False
    # Persist the claim before SMTP. Ambiguous failures require review to avoid duplicate sends.
    with conn.cursor() as cur:
        cur.execute("""SELECT id,message FROM public.notifications WHERE channel='email'
                       AND delivery_status='pending' AND simulated=%s AND event_key IS NOT NULL
                       AND (%s::uuid IS NULL OR user_id=%s)
                       ORDER BY created_date LIMIT 1 FOR UPDATE SKIP LOCKED""", (simulated, user_id, user_id))
        row = cur.fetchone()
        if not row:
            conn.commit()
            return False
        cur.execute("UPDATE public.notifications SET delivery_status='uncertain' WHERE id=%s", (row["id"],))
    conn.commit()
    try:
        _send_smtp_email(recipient, "Beevolve demo reminder" if simulated else "Beevolve subscription reminder",
                         row["message"] + "\n\nOpen My Subscriptions in Beevolve to review your access.")
    except Exception as exc:
        logger.warning("Reminder email outcome requires review: %s", type(exc).__name__)
        return False
    with conn.cursor() as cur:
        cur.execute("UPDATE public.notifications SET delivery_status='sent',sent_at=NOW() WHERE id=%s", (row["id"],))
    conn.commit()
    return True


def main():
    if settings.app_env != "development" or settings.razorpay_mode != "test" or not settings.razorpay_key_id.startswith("rzp_test_"):
        raise SystemExit("Reminders are enabled only in development/Test Mode.")
    cutoff = datetime.fromisoformat(os.environ["BEEVOLVE_REMINDERS_SINCE"])
    if cutoff.tzinfo is None:
        raise SystemExit("Reminder cutoff must include a timezone.")
    provider = razorpay.Client(auth=(settings.razorpay_key_id, settings.razorpay_key_secret))
    while True:
        try:
            with open_connection() as conn:
                scan(conn, cutoff, provider)
                recipient = os.getenv("ZOHO_TEST_EMAIL_RECIPIENT")
                email_user = os.getenv("BEEVOLVE_REMINDER_EMAIL_USER_ID")
                if recipient and email_user:
                    while send_one(conn, recipient, user_id=email_user):
                        pass
        except Exception as exc:
            logger.warning("Reminder scan failed: %s", type(exc).__name__)
        time.sleep(300)


if __name__ == "__main__":
    main()
