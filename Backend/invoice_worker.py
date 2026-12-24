"""Process durable Beevolve PDF and email jobs with python -m invoice_worker."""

import argparse
import logging
import os
import smtplib
import time

from config import settings
from database import open_connection
from internal_invoice_pdf import render_invoice
from invoice_outbox import enabled
from routes.auth import _send_smtp_email

logger = logging.getLogger(__name__)


def _recipient(job):
    if job["provider_mode"] == "test":
        return os.getenv("BEEVOLVE_TEST_INVOICE_RECIPIENT", "").strip()
    if job["email_verified"] and job["email"] == job["customer_email"]:
        return job["customer_email"]
    return ""


def _send(job, recipient):
    number = job["invoice_number"]
    _send_smtp_email(
        recipient, f"Beevolve paid invoice {number}",
        f'Hi {job["customer_name"]},\n\n'
        f'We received your payment for {job["service_name"]}. Your paid invoice {number} is attached. '
        'No further payment is required.\n\nTeam Beevolve',
        pdf_attachment=(f"{number}.pdf", bytes(job["invoice_pdf"])),
        message_id=f'<{number.lower()}@beevolve.in>',
    )


def _retry(conn, job, column, error, permanent=False):
    delay = min(3600, 30 * 2 ** min(job["attempts"], 7))
    with conn.transaction():
        conn.execute(
            f"""UPDATE public.invoice_outbox
                   SET {column} = %s, attempts = attempts + 1, last_error = %s,
                       next_attempt_at = now() + make_interval(secs => %s)
                 WHERE id = %s""",
            ("review" if permanent else "queued", error, delay, job["id"]),
        )


def process_one(conn):
    with conn.transaction():
        job = conn.execute("""
            SELECT q.*, u.email_verified, u.email
              FROM public.invoice_outbox q JOIN public.orders o ON o.id = q.order_id
              JOIN public.users u ON u.id = o.user_id
             WHERE q.engine = 'internal' AND q.provider_mode = %s
               AND (q.state = 'queued' OR q.email_state = 'queued') AND q.next_attempt_at <= now()
             ORDER BY q.next_attempt_at, q.id LIMIT 1 FOR UPDATE OF q SKIP LOCKED
        """, (settings.razorpay_mode,)).fetchone()
        if not job:
            return False

        if job["state"] == "queued":
            number = f'INV-{job["paid_date"].year}-{job["id"]:03d}'
            try:
                pdf = render_invoice({**job, "invoice_number": number})
            except Exception as exc:
                _retry(conn, job, "state", type(exc).__name__, permanent=job["attempts"] >= 4)
                return True
            conn.execute("""
                UPDATE public.invoice_outbox SET invoice_number = %s, invoice_pdf = %s,
                       state = 'done', step = 'email', email_state = %s, attempts = 0,
                       next_attempt_at = now(), last_error = NULL WHERE id = %s
            """, (number, pdf, "queued" if os.getenv("BEEVOLVE_INVOICE_EMAIL_ENABLED") == "true"
                  else "disabled", job["id"]))
            return True

        if os.getenv("BEEVOLVE_INVOICE_EMAIL_ENABLED") != "true":
            conn.execute("UPDATE public.invoice_outbox SET email_state = 'disabled' WHERE id = %s", (job["id"],))
            return True
        recipient = _recipient(job)
        if not recipient or not settings.smtp_username or not settings.smtp_password:
            _retry(conn, job, "email_state", "Missing approved email or SMTP configuration", permanent=True)
            return True
        # Commit the reservation before SMTP. A restart cannot resend after an ambiguous outcome.
        conn.execute("UPDATE public.invoice_outbox SET email_state = 'uncertain' WHERE id = %s", (job["id"],))

    try:
        _send(job, recipient)
    except (smtplib.SMTPDataError, smtplib.SMTPAuthenticationError,
            smtplib.SMTPSenderRefused, smtplib.SMTPRecipientsRefused) as exc:
        codes = ([reply[0] for reply in exc.recipients.values()]
                 if isinstance(exc, smtplib.SMTPRecipientsRefused) else [exc.smtp_code])
        _retry(conn, job, "email_state", type(exc).__name__,
               permanent=not all(400 <= code < 500 for code in codes))
    except Exception as exc:
        with conn.transaction():
            conn.execute("UPDATE public.invoice_outbox SET last_error = %s WHERE id = %s",
                         (type(exc).__name__, job["id"]))
        logger.warning("Invoice email delivery uncertain for invoice job %s", job["id"])
    else:
        with conn.transaction():
            conn.execute("""
                UPDATE public.invoice_outbox SET email_state = 'sent', email_sent_at = now(),
                       last_error = NULL WHERE id = %s
            """, (job["id"],))
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="Drain ready jobs and exit.")
    args = parser.parse_args()
    if not enabled():
        parser.error("Enable internal invoicing with matching application and Razorpay modes.")
    logging.basicConfig(level=logging.INFO)
    while True:
        with open_connection() as conn:
            worked = process_one(conn)
        if not worked:
            if args.once:
                return
            time.sleep(5)


if __name__ == "__main__":
    main()
