"""Exercise QA top-up verification and invoice generation using isolated PostgreSQL."""
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest

from config import settings
from database import open_connection
from fastapi import HTTPException
import invoice_worker
from routes import payments, webhooks


def test_credit_checkout_is_hidden_by_default():
    with patch.dict("os.environ", {"BEEVOLVE_QA_CREDIT_PURCHASES": "false"}):
        assert payments.credit_summary("customer", Mock()) == {"available": False}


def test_credit_purchase_capture_and_replay():
    if "postgres:test@" in settings.database_url:
        pytest.skip("Requires isolated PostgreSQL")
    user = uuid4()
    package = uuid4()
    ref = uuid4().hex
    order_ref = "order_" + ref
    capture = {"id": "pay_" + ref, "order_id": order_ref, "amount": 500,
               "currency": "INR", "status": "captured", "created_at": 1800000000, "method": "netbanking"}
    with open_connection() as conn:
        try:
            conn.execute("""INSERT INTO users(id,email,full_name,email_verified,account_status,status)
                VALUES (%s,%s,'QA Credits',true,'active','active')""", (user, f"{ref}@example.com"))
            conn.execute("INSERT INTO ai_credit_packages(id,name,credits,amount) VALUES (%s,'QA package',10,500)", (package,))
            with patch.dict("os.environ", {"BEEVOLVE_QA_CREDIT_PURCHASES": "true",
                                          "BEEVOLVE_INVOICES_ENABLED": "true",
                                          "BEEVOLVE_INVOICE_EMAIL_ENABLED": "false"}), \
                 patch("routes.resume_architect._fetch_plan_and_limits", return_value={"ai_audit_limit": 25}), \
                 patch("routes.resume_architect._fetch_ai_credit_usage", return_value=0), \
                 patch.object(payments, "client") as provider:
                provider.order.create.return_value = {"id": order_ref, "amount": 500, "currency": "INR"}
                provider.order.fetch.return_value = {**provider.order.create.return_value, "status": "created"}
                order = payments.CreditOrderRequest(package_id=package, expected_amount=500)
                assert payments.create_credit_order(order, user, conn)["id"] == order_ref
                assert payments.create_credit_order(order, user, conn)["id"] == order_ref
                provider.order.create.assert_called_once()
                callback = payments.PaymentVerification(razorpay_order_id=order_ref,
                    razorpay_payment_id=capture["id"], razorpay_signature="mock")
                with pytest.raises(HTTPException) as wrong_customer:
                    payments.verify_payment(callback, uuid4(), conn)
                assert wrong_customer.value.status_code == 404
                for status in ("failed", "authorized"):
                    provider.payment.fetch.return_value = {**capture, "status": status}
                    assert not payments.verify_payment(callback, user, conn)["success"]
                assert payments.credit_summary(user, conn)["purchased"] == 0
                provider.payment.fetch.return_value = {**capture, "amount": 501}
                with pytest.raises(HTTPException):
                    payments.verify_payment(callback, user, conn)
                provider.payment.fetch.return_value = capture
                assert payments.verify_payment(callback, user, conn)["success"]
                with patch.object(webhooks, "_fetch_capture", return_value=capture):
                    webhooks.dispatch_event(conn, "payment.captured", {"payload": {"payment": {"entity": capture}}})
                assert payments.verify_payment(callback, user, conn)["success"]
                assert conn.execute("SELECT count(*) AS n FROM subscriptions WHERE user_id=%s", (user,)).fetchone()["n"] == 0
                conn.commit()
                assert invoice_worker.process_one(conn)
                summary = payments.credit_summary(user, conn)
                assert summary["purchased"] == 10
                row, = summary["history"]
                assert row["pdf_available"] and row["invoice_number"]
                receipt = conn.execute("SELECT purchase_details FROM invoice_outbox WHERE id=%s",
                                       (row["invoice_id"],)).fetchone()["purchase_details"]
                assert receipt["method"] == "Net Banking"
                assert receipt["credit_purchase"] is True
                assert receipt["package"] == row["package_name"] == "10 AI Credits"
                assert next(p for p in summary["packages"] if p["id"] == package)["name"] == "10 AI Credits"
                assert not {"start", "end", "renewal"} & receipt.keys()
                assert payments.purchased_balance(conn, user, "live") == 0
        finally:
            conn.rollback()
            for table in ("invoice_outbox", "ai_credit_purchases"):
                conn.execute(f"DELETE FROM {table} WHERE order_id IN (SELECT id FROM orders WHERE user_id=%s)", (user,))
            conn.execute("DELETE FROM orders WHERE user_id=%s", (user,))
            conn.execute("DELETE FROM ai_credit_packages WHERE id=%s", (package,))
            conn.execute("DELETE FROM users WHERE id=%s", (user,))
            conn.commit()

