from datetime import date
from unittest import TestCase
from unittest.mock import MagicMock

from zoho_service import ZohoInvoice, ZohoReview


class TestZohoInvoicing(TestCase):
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
        for value in ("Example Customer", "Example service", "\u20b910.00", "No further payment"):
            self.assertIn(value, email["body"])
        self.assertNotIn("<a ", email["body"])
