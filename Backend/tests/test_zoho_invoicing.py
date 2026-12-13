from contextlib import nullcontext
from datetime import date
from unittest import TestCase
from unittest.mock import MagicMock, patch

import invoice_outbox
from invoice_worker import process_one
from zoho_service import ZohoInvoice, ZohoRejected, ZohoReview


class TestZohoInvoicing(TestCase):
    def test_capture_only_and_postgres_sources(self):
        conn = MagicMock()
        conn.transaction.return_value = nullcontext()
        cur = conn.cursor.return_value.__enter__.return_value
        payment = {"id": "pay_fixture", "status": "captured", "amount": 1000,
                   "currency": "INR", "created_at": 10000}
        with patch.object(invoice_outbox, "enabled", return_value=True):
            invoice_outbox.enqueue_invoice(conn, {**payment, "status": "authorized"})
            invoice_outbox.enqueue_invoice(conn, {**payment, "amount": 0})
            cur.execute.assert_not_called()
            invoice_outbox.enqueue_invoice(conn, payment)
            invoice_outbox.enqueue_invoice(conn, payment, recurring=True)
        once, recurring = cur.execute.call_args_list
        self.assertIn("FROM public.orders", once.args[0])
        self.assertIn("subscription_payments", recurring.args[0])
        for call in (once, recurring):
            self.assertIn("ON CONFLICT", call.args[0])
            self.assertIn("u.full_name, u.email", call.args[0])
            self.assertIn("string_agg(pr.name", call.args[0])

    def test_ambiguous_write_is_not_requeued_but_definite_rejection_is(self):
        for error, retry in ((TimeoutError(), False), (ZohoRejected(), True)):
            conn, zoho = MagicMock(), MagicMock()
            cur = conn.cursor.return_value.__enter__.return_value
            cur.fetchone.return_value = {"id": 1, "step": "invoice", "attempts": 0,
                                         "user_id": "user", "provider_mode": "test"}
            zoho.execute.side_effect = error
            self.assertTrue(process_one(conn, zoho))
            sql = [call.args[0] for call in cur.execute.call_args_list]
            self.assertIn("SKIP LOCKED", sql[0])
            self.assertIn("state = 'uncertain'", sql[1])
            self.assertEqual(any("retryable_rejection" in x for x in sql), retry)

    def test_payloads_and_tax_validation(self):
        zoho = object.__new__(ZohoInvoice)
        zoho.recipient = "controlled@example.invalid"
        zoho.request = MagicMock()
        job = {"customer_name": "Example Customer", "customer_email": "owner@example.invalid",
               "service_name": "Example service", "provider_payment_id": "pay_fixture",
               "amount": 1000, "currency": "INR", "paid_date": date(2026, 12, 8),
               "zoho_contact_id": "contact", "zoho_invoice_id": "invoice", "step": "invoice"}
        zoho.request.return_value = {"contact": {"contact_id": "contact"}}
        self.assertEqual(zoho.execute({**job, "step": "contact"}, "token"), "contact")
        contact = zoho.request.call_args.kwargs["json"]
        self.assertEqual(contact["contact_name"], job["customer_name"])
        self.assertEqual(contact["contact_persons"][0]["email"], zoho.recipient)
        self.assertNotEqual(zoho.recipient, job["customer_email"])
        zoho.request.return_value = {"invoice": {"invoice_id": "invoice"}}
        self.assertEqual(zoho.execute(job, "token"), "invoice")
        payload = zoho.request.call_args.kwargs["json"]
        self.assertEqual(payload["line_items"][0]["name"], "Example service")
        self.assertEqual(payload["line_items"][0]["rate"], 10)
        invoice = {"currency_code": "INR", "total": 10, "balance": 10, "tax_total": 1,
                   "customer_id": "contact", "reference_number": "pay_fixture"}
        zoho.request.return_value = {"invoice": invoice}
        job["step"] = "payment"
        with self.assertRaises(ZohoReview):
            zoho.execute(job, "token")
        invoice["tax_total"] = 0
        zoho.request.side_effect = [{"invoice": invoice}, {"payment": {"payment_id": "recorded"}}]
        self.assertEqual(zoho.execute(job, "token"), "recorded")
        self.assertEqual(zoho.request.call_args.args[:2], ("POST", "customerpayments"))
        zoho.request.side_effect = None
        with self.assertRaises(ZohoReview):
            zoho.execute({**job, "step": "email"}, "token")
        invoice.update(status="paid", balance=0, invoice_number="INV-TEST")
        self.assertEqual(zoho.execute({**job, "step": "email"}, "token"), "INV-TEST")
        email = zoho.request.call_args.kwargs["json"]
        self.assertEqual(email["to_mail_ids"], [zoho.recipient])
        self.assertEqual(zoho.request.call_args.kwargs["params"], {"send_attachment": "true"})
        self.assertIn("INV-TEST", email["subject"])
        for value in ("Example Customer", "Example service", "₹10.00", "No further payment"):
            self.assertIn(value, email["body"])
        self.assertNotIn("<a ", email["body"])

    def test_existing_contact_is_reused_even_after_customer_details_change(self):
        conn, zoho = MagicMock(), MagicMock()
        cur = conn.cursor.return_value.__enter__.return_value
        job = {"id": 2, "step": "contact", "user_id": "user", "provider_mode": "test"}
        cur.fetchone.side_effect = [job, None, {"contact_id": "existing"}]
        self.assertTrue(process_one(conn, zoho))
        self.assertEqual(cur.execute.call_args.args[1][0], "existing")
        zoho.execute.assert_not_called()
