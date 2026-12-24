from datetime import date
import smtplib
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi import HTTPException

from config import settings
from database import open_connection
import invoice_worker
from internal_invoice_pdf import amount_in_words
from invoice_outbox import enqueue_invoice
from routes.subscriptions import download_invoice, get_purchase_history, list_service_invoices


def test_amount_in_words():
    assert amount_in_words(501025) == "Rupees Five Thousand Ten and Twenty Five Paise Only"
    assert amount_in_words(100) == "Rupees One Only"


def test_internal_invoice_lifecycle_on_postgresql():
    if "postgres:test@" in settings.database_url:
        pytest.skip("Requires isolated PostgreSQL")

    ref = uuid4().hex
    user, order = uuid4(), uuid4()
    capture = dict(id=f"pay_{ref}", order_id=f"order_{ref}", amount=1050,
                   currency="INR", status="captured", method="upi", created_at=1800000000)
    with open_connection() as conn:
        try:
            conn.execute("""
                INSERT INTO public.users (id,email,full_name,email_verified,account_status,status)
                VALUES (%s, %s, 'QA Invoice Customer', true, 'active', 'active')
            """, (user, f"{ref}@example.com"))
            plan = conn.execute("""
                SELECT p.id, p.product_id FROM public.mst_plan p
                JOIN public.mst_product s ON s.id = p.product_id
                WHERE s.slug = 'career-roadmap' ORDER BY p.id LIMIT 1
            """).fetchone()
            conn.execute("""
                INSERT INTO public.orders
                    (id,user_id,amount,currency,payment_mode,provider_order_id,checkout_razorpay_mode)
                VALUES (%s,%s,%s,'INR','upi',%s,'test')
            """, (order, user, capture["amount"], capture["order_id"]))
            conn.execute("""
                INSERT INTO public.order_items (order_id,plan_id,amount) VALUES (%s,%s,%s)
            """, (order, plan["id"], capture["amount"]))
            with patch.dict("os.environ", {
                "BEEVOLVE_INVOICES_ENABLED": "true",
                "BEEVOLVE_INVOICE_EMAIL_ENABLED": "true",
                "BEEVOLVE_TEST_INVOICE_RECIPIENT": "controlled@example.com",
            }), patch.object(invoice_worker, "settings", SimpleNamespace(
                razorpay_mode="test", smtp_username="test", smtp_password="test",
            )):
                enqueue_invoice(conn, capture)
                assert conn.execute("SELECT 1 FROM invoice_outbox WHERE order_id=%s", (order,)).fetchone() is None
                conn.execute("SELECT public.apply_payment_success(%s,%s,%s,%s,true)",
                             (capture["order_id"], capture["id"], capture["method"], capture["amount"]))
                for status in ("failed", "authorized"):
                    enqueue_invoice(conn, {**capture, "status": status})
                enqueue_invoice(conn, {**capture, "amount": 0})
                assert conn.execute("SELECT 1 FROM invoice_outbox WHERE order_id=%s", (order,)).fetchone() is None
                enqueue_invoice(conn, capture)
                enqueue_invoice(conn, capture)
                conn.commit()

                def job():
                    row = conn.execute("SELECT * FROM invoice_outbox WHERE order_id=%s", (order,)).fetchone()
                    conn.commit()
                    return row

                def ready():
                    conn.execute("UPDATE invoice_outbox SET next_attempt_at=now()-interval '1 second' WHERE order_id=%s", (order,))
                    conn.commit()

                first = job()
                assert first["state"] == "queued"
                assert first["customer_name"] == "QA Invoice Customer"
                assert first["service_name"] == "Career Roadmap"
                assert first["purchase_details"]["method"] == "UPI"
                assert first["purchase_details"]["end"]
                assert first["paid_date"] == date(2027, 1, 15)
                with patch.object(invoice_worker, "render_invoice", side_effect=OSError):
                    assert invoice_worker.process_one(conn)
                assert job()["attempts"] == 1
                ready()
                assert invoice_worker.process_one(conn)
                done = job()
                assert done["state"] == "done"
                assert bytes(done["invoice_pdf"]).startswith(b"%PDF-")
                assert done["invoice_number"].endswith(f'{done["id"]:03d}')

                with patch.object(invoice_worker, "_send_smtp_email") as send:
                    send.side_effect = smtplib.SMTPDataError(451, b"temporary")
                    assert invoice_worker.process_one(conn)
                    assert job()["email_state"] == "queued"
                    ready()
                    send.side_effect = None
                    assert invoice_worker.process_one(conn)
                    assert job()["email_state"] == "sent"
                    assert send.call_args.args[0] == "controlled@example.com"
                    assert send.call_args.kwargs["pdf_attachment"][1] == bytes(done["invoice_pdf"])
                    assert not invoice_worker.process_one(conn)
                    assert send.call_count == 2
                    # A disconnect after submission has an ambiguous outcome and must not resend.
                    conn.execute("UPDATE invoice_outbox SET email_state='queued' WHERE order_id=%s", (order,))
                    conn.commit()
                    send.side_effect = smtplib.SMTPServerDisconnected()
                    assert invoice_worker.process_one(conn)
                    assert job()["email_state"] == "uncertain"
                    assert not invoice_worker.process_one(conn)

                with patch("routes.subscriptions.ZohoInvoice") as zoho:
                    assert download_invoice(done["id"], str(user), conn).body == bytes(done["invoice_pdf"])
                    with pytest.raises(HTTPException) as error:
                        download_invoice(done["id"], str(uuid4()), conn)
                    assert error.value.status_code == 404
                    assert get_purchase_history(str(user), conn)["history"][0]["invoice_pdf_available"]
                    listings = list_service_invoices(plan["product_id"], str(user), conn)["invoices"]
                    assert listings[0]["invoice_number"] == done["invoice_number"]
                    assert listings[0]["pdf_available"]
                    zoho.assert_not_called()
                count = conn.execute("SELECT count(*) AS n FROM invoice_outbox WHERE order_id=%s", (order,)).fetchone()
                assert count["n"] == 1
        finally:
            conn.rollback()
            for table, key, value in (
                ("invoice_outbox", "order_id", order),
                ("subscriptions", "order_id", order),
                ("order_items", "order_id", order),
                ("orders", "id", order),
                ("users", "id", user),
            ):
                conn.execute(f"DELETE FROM {table} WHERE {key}=%s", (value,))
            conn.commit()


def test_invoice_smtp_builds_pdf_attachment():
    from routes import auth

    configuration = SimpleNamespace(
        smtp_username="sender@example.com", smtp_password="test", smtp_from_name="Beevolve",
        smtp_from_email="sender@example.com", smtp_host="localhost", smtp_port=587,
    )
    with patch.object(auth, "settings", configuration), patch.object(auth.smtplib, "SMTP") as smtp:
        auth._send_smtp_email("controlled@example.com", "Paid invoice", "Payment received.",
                              pdf_attachment=("INV-TEST.pdf", b"%PDF-fixture"),
                              message_id="<inv-test@beevolve.in>")
    message = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
    assert message["To"] == "controlled@example.com"
    assert message["Message-ID"] == "<inv-test@beevolve.in>"
    attachment, = message.iter_attachments()
    assert attachment.get_content_type() == "application/pdf"
    assert attachment.get_filename() == "INV-TEST.pdf"
    assert attachment.get_payload(decode=True) == b"%PDF-fixture"
