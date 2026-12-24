"""Persist subscription reminders and deliver confirmed AutoPay email reminders."""
from html import escape
import logging
import os
import smtplib
from pathlib import Path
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
    mode = settings.razorpay_mode
    with conn.cursor() as cur:
        cur.execute("""WITH periods AS (
                         SELECT DISTINCT ON (s.user_id,s.product_id) s.id,s.user_id,s.product_id,
                                s.expires_at,p.name
                           FROM public.subscriptions s JOIN public.mst_product p ON p.id=s.product_id
                           JOIN public.orders o ON o.id=s.order_id
                          WHERE s.status='active' AND s.subscription_status='active'
                            AND s.expires_at IS NOT NULL AND o.payment_status='credited'
                            AND (o.checkout_razorpay_mode = %s OR (%s = 'test' AND o.checkout_razorpay_mode IS NULL))
                            AND (o.signature_verified OR EXISTS (
                                SELECT 1 FROM public.invoice_outbox q WHERE q.order_id=o.id
                                AND q.provider_mode=%s))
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
                             AND (o.checkout_razorpay_mode = %s OR (%s = 'test' AND o.checkout_razorpay_mode IS NULL))
                         ) a ON TRUE
                        WHERE periods.expires_at >= %s
                          AND (periods.expires_at <= %s OR a.next_charge_at BETWEEN %s AND %s)""",
                    (mode, mode, mode, mode, mode, cutoff, now + timedelta(days=7), now, now + timedelta(days=7)))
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
                    local_date = date.astimezone(timezone(timedelta(hours=5, minutes=30)))
                    message = (
                        f'{row["name"]}: your automatic payment of {row["currency"]} '
                        f'{row["amount"] / 100:.2f} is scheduled for {local_date:%d %b %Y at %H:%M} IST. '
                        'To manage or disable AutoPay, sign in to Beevolve and open '
                        'My Subscriptions → Manage Subscription → Turn Off Auto-Renewal.'
                    )
                    record(cur, row["user_id"], row["product_id"],
                           f'auto:{row["agreement_id"]}:{stamp}:{days}', message, email=days == 1)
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


def send_autopay_reminder(recipient, name, service, amount, currency, charge, method, *, simulated=False):
    local = charge.astimezone(timezone(timedelta(hours=5, minutes=30)))
    price = f"{'₹' if currency == 'INR' else currency + ' '}{amount / 100:,.2f}"
    billing = {"emandate": "eMandate", "e-mandate": "eMandate", "upi": "UPI AutoPay",
               "card": "Card AutoPay"}.get((method or "").lower(), "Monthly AutoPay")
    details = (("Service", service), ("Amount", price), ("Scheduled date", local.strftime("%d %b %Y")),
               ("Time", local.strftime("%H:%M IST")), ("Billing method", billing))
    greeting = f"Hi {name or 'there'},"
    heading = "Upcoming subscription payment"
    instructions = ("To manage or disable AutoPay, sign in to Beevolve and open My Subscriptions, "
                    "choose Manage Subscription, then select Turn Off Auto-Renewal.")
    manage_url = settings.frontend_url.rstrip("/") + "/dashboard.html"
    label = "QA simulation"
    plain = "\n".join([
        greeting, "", heading, *[f"{key}: {value}" for key, value in details],
        "", instructions, f"Manage Subscription: {manage_url}", "", "Team Beevolve",
        *(["", label] if simulated else []),
    ])
    summary = "".join(
        f'<p style="margin:0 0 5px"><strong>{escape(key)}:</strong> {escape(value)}</p>'
        for key, value in details
    )
    badge = f'<p style="margin:12px 0 0;color:#595959;font-size:12px">{label}</p>' if simulated else ""
    html = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;background:#fff;color:#232323;font:15px/1.5 Arial,sans-serif">
<div style="max-width:540px;margin:0 auto;padding:20px">
<div style="border-bottom:1px solid #c69849;padding-bottom:10px">
<img src="cid:beevolve-logo" alt="Beevolve" width="42" height="42" style="vertical-align:middle;background:#1b1815;border-radius:6px">
<strong style="margin-left:8px">Beevolve</strong>
</div>
<h1 style="margin:16px 0 8px;font:600 19px/1.35 Arial,sans-serif">{heading}</h1>
<p style="margin:0 0 12px">{escape(greeting)} Your next automatic subscription payment is coming up.</p>
<div style="margin:0 0 14px">{summary}</div>
<p style="margin:0 0 8px">{escape(instructions)}</p>
<p style="margin:0 0 14px"><a style="color:#795813;text-decoration:underline;font-weight:bold"
href="{escape(manage_url, quote=True)}">Manage Subscription</a></p>
<p style="margin:0">Team Beevolve</p>{badge}
</div></body></html>"""
    logo = Path(__file__).resolve().parents[1] / "Frontend" / "assets" / "beevolve-logo.png"
    _send_smtp_email(recipient, "Upcoming Beevolve AutoPay payment", plain, body_html=html,
                     inline_logo=logo.read_bytes())



def send_autopay_email(conn, provider, *, now=None):
    """Deliver one due reminder to the registered address, subject to the Test allowlist."""
    now = now or datetime.now(timezone.utc)
    mode = settings.razorpay_mode
    test_user = os.getenv("BEEVOLVE_REMINDER_EMAIL_USER_ID") or None
    test_recipient = os.getenv("ZOHO_TEST_EMAIL_RECIPIENT", "")
    if mode == "test" and not (test_user and test_recipient):
        return False

    with conn.cursor() as cur:
        cur.execute("""SELECT n.id, n.event_key, n.message, u.email, u.full_name, p.name AS service_name, o.amount, o.currency,
                              s.payment_method, s.id AS agreement_id,
                              s.provider_subscription_id, s.order_id
                         FROM public.notifications n
                         JOIN public.users u ON u.id=n.user_id
                         JOIN public.subscriptions s ON s.user_id=n.user_id AND s.product_id=n.product_id
                         JOIN public.orders o ON o.id=s.order_id
                         JOIN public.mst_product p ON p.id=s.product_id
                        WHERE n.channel='email' AND n.delivery_status='pending' AND NOT n.simulated
                          AND n.event_key LIKE 'auto:' || s.id::text || ':%%:1'
                          AND n.status='active' AND u.email_verified AND u.status='active'
                          AND s.status='active' AND s.auto_renew AND s.provider_subscription_id IS NOT NULL
                          AND (o.checkout_razorpay_mode=%s OR (%s='test' AND o.checkout_razorpay_mode IS NULL))
                          AND (%s <> 'test' OR (u.id=%s::uuid AND lower(u.email)=lower(%s)))
                        ORDER BY n.created_date LIMIT 1 FOR UPDATE OF n SKIP LOCKED""",
                    (mode, mode, mode, test_user, test_recipient))
        row = cur.fetchone()
        if not row:
            conn.commit()
            return False
        remote = provider.subscription.fetch(row["provider_subscription_id"], timeout=5)
        stamp = remote.get("charge_at")
        notes = remote.get("notes")
        due = (
            remote.get("id") == row["provider_subscription_id"] and remote.get("status") == "active"
            and isinstance(notes, dict) and notes.get("order_id") == str(row["order_id"])
            and type(stamp) is int and row["event_key"] == f'auto:{row["agreement_id"]}:{stamp}:1'
            and reminder_window(datetime.fromtimestamp(stamp, timezone.utc), now) == 1
        )
        # Commit the claim before SMTP so overlapping workers and restarts cannot resend it.
        cur.execute("UPDATE public.notifications SET delivery_status=%s WHERE id=%s",
                    ("uncertain" if due else "skipped", row["id"]))
    conn.commit()
    if not due:
        return True

    try:
        send_autopay_reminder(row["email"], row["full_name"], row["service_name"], row["amount"],
                             row["currency"], datetime.fromtimestamp(stamp, timezone.utc),
                             remote.get("payment_method") or row["payment_method"])
    except (smtplib.SMTPDataError, smtplib.SMTPSenderRefused,
            smtplib.SMTPAuthenticationError, smtplib.SMTPRecipientsRefused) as exc:
        # An explicit 4xx reply means SMTP rejected the message. Retry on the
        # next scan. A disconnect or timeout can occur after acceptance.
        codes = ([details[0] for details in exc.recipients.values()]
                 if isinstance(exc, smtplib.SMTPRecipientsRefused) else [exc.smtp_code])
        if codes and all(400 <= code < 500 for code in codes):
            with conn.cursor() as cur:
                cur.execute("UPDATE public.notifications SET delivery_status='pending' WHERE id=%s", (row["id"],))
            conn.commit()
            return False
        logger.warning("AutoPay email rejected: %s", type(exc).__name__)
        return True
    except Exception as exc:
        logger.warning("AutoPay email outcome requires review: %s", type(exc).__name__)
        return True
    with conn.cursor() as cur:
        cur.execute("UPDATE public.notifications SET delivery_status='sent',sent_at=NOW() WHERE id=%s", (row["id"],))
    conn.commit()
    return True


def main():
    if not settings.razorpay_key_id.startswith(f"rzp_{settings.razorpay_mode}_") or not settings.razorpay_key_secret:
        raise SystemExit("Configure Razorpay credentials for the selected environment.")
    cutoff = datetime.fromisoformat(os.environ["BEEVOLVE_REMINDERS_SINCE"])
    if cutoff.tzinfo is None:
        raise SystemExit("Reminder cutoff must include a timezone.")
    provider = razorpay.Client(auth=(settings.razorpay_key_id, settings.razorpay_key_secret))
    while True:
        try:
            with open_connection() as conn:
                scan(conn, cutoff, provider)
                if settings.smtp_username and settings.smtp_password:
                    while send_autopay_email(conn, provider):
                        pass
        except Exception as exc:
            logger.warning("Reminder scan failed: %s", type(exc).__name__)
        time.sleep(300)


if __name__ == "__main__":
    main()
