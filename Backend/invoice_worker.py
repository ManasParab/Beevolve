"""Run the durable Test invoice queue with python -m invoice_worker."""

import argparse
import logging
import time

import httpx
from database import open_connection
from invoice_outbox import enabled
from zoho_service import ZohoInvoice, ZohoRejected, ZohoReview

logger = logging.getLogger(__name__)
STEPS = {
    "contact": ("zoho_contact_id", "invoice"),
    "invoice": ("zoho_invoice_id", "payment"),
    "payment": ("zoho_payment_id", "email"),
}


def process_one(conn, zoho):
    with conn.cursor() as cur:
        cur.execute("""
            SELECT q.*, (SELECT user_id FROM public.orders WHERE id = q.order_id) AS user_id
            FROM public.invoice_outbox q
            WHERE state = 'queued' AND provider_mode = 'test' AND next_attempt_at <= now()
              AND (zoho_organization_id IS NULL OR zoho_organization_id = %s)
            ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED
        """, (zoho.organization,))
        job = cur.fetchone()
        if not job:
            conn.commit()
            return False
        contact_key = (job["user_id"], job["provider_mode"], zoho.organization)
        if job["step"] == "contact":
            cur.execute("""
                INSERT INTO public.zoho_customer_contacts (user_id, provider_mode, organization_id)
                VALUES (%s, %s, %s) ON CONFLICT DO NOTHING RETURNING user_id
            """, contact_key)
            claimed = cur.fetchone()
            if not claimed:
                cur.execute("""
                    SELECT contact_id FROM public.zoho_customer_contacts
                    WHERE (user_id, provider_mode, organization_id) = (%s, %s, %s)
                """, contact_key)
                contact = cur.fetchone()
                if contact and contact["contact_id"]:
                    cur.execute("""
                        UPDATE public.invoice_outbox SET zoho_contact_id = %s,
                            zoho_organization_id = %s, step = 'invoice', attempts = 0
                        WHERE id = %s
                    """, (contact["contact_id"], zoho.organization, job["id"]))
                else:
                    cur.execute("""
                        UPDATE public.invoice_outbox SET next_attempt_at = now() + interval '30 seconds',
                            last_error = 'contact_creation_pending' WHERE id = %s
                    """, (job["id"],))
                conn.commit()
                return True
        # Persist before any remote write. A crash leaves an operator review
        # checkpoint, never permission to send the same write again.
        cur.execute("""
            UPDATE public.invoice_outbox SET state = 'uncertain',
                zoho_organization_id = %s, attempts = attempts + 1
            WHERE id = %s
        """, (zoho.organization, job["id"]))
        conn.commit()

        def retry():
            if job["step"] == "contact":
                cur.execute("""
                    DELETE FROM public.zoho_customer_contacts
                    WHERE (user_id, provider_mode, organization_id) = (%s, %s, %s)
                      AND contact_id IS NULL
                """, contact_key)
            delay = min(3600, 30 * 2 ** min(job["attempts"], 7))
            cur.execute("""
                UPDATE public.invoice_outbox
                SET state = CASE WHEN attempts >= 8 THEN 'review' ELSE 'queued' END,
                    next_attempt_at = now() + make_interval(secs => %s),
                    last_error = 'retryable_rejection'
                WHERE id = %s
            """, (delay, job["id"]))

        try:
            token = zoho.access_token()
        except Exception:
            retry()  # No invoice operation was attempted.
        else:
            try:
                remote_id = zoho.execute(job, token)
            except ZohoRejected:
                retry()
            except ZohoReview:
                cur.execute("""
                    UPDATE public.invoice_outbox SET state = 'review',
                        last_error = 'validation_or_configuration'
                    WHERE id = %s
                """, (job["id"],))
            except Exception as exc:
                logger.warning("Invoice job %s has uncertain outcome: %s", job["id"], type(exc).__name__)
            else:
                if job["step"] == "email":
                    cur.execute("""
                        UPDATE public.invoice_outbox SET state = 'done', last_error = NULL, zoho_invoice_number = %s
                        WHERE id = %s
                    """, (remote_id, job["id"]))
                elif remote_id:
                    if job["step"] == "contact":
                        cur.execute("""
                            UPDATE public.zoho_customer_contacts SET contact_id = %s
                            WHERE (user_id, provider_mode, organization_id) = (%s, %s, %s)
                        """, (remote_id, *contact_key))
                    column, next_step = STEPS[job["step"]]
                    cur.execute(f"""
                        UPDATE public.invoice_outbox
                        SET {column} = %s, step = %s, state = 'queued', attempts = 0,
                            next_attempt_at = now(), last_error = NULL
                        WHERE id = %s
                    """, (remote_id, next_step, job["id"]))
        conn.commit()
        return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="Drain currently ready steps and exit.")
    args = parser.parse_args()
    if not enabled():
        parser.error("Enable Zoho invoicing in development with a Razorpay Test Key ID.")
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    with httpx.Client(timeout=15, follow_redirects=False) as http:
        zoho = ZohoInvoice(http)
        while True:
            with open_connection() as conn:
                worked = process_one(conn, zoho)
            if not worked:
                if args.once:
                    return
                time.sleep(5)


if __name__ == "__main__":
    main()
