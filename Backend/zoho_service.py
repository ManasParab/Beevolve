"""Zoho Invoice v3 operations adapted from RazorpaySandbox."""

import os
import time
from decimal import Decimal
from html import escape

import httpx


class ZohoRejected(Exception):
    """Zoho rejected the request before applying it."""


class ZohoReview(Exception):
    """The job requires operator review."""


class ZohoInvoice:
    def __init__(self, http):
        self.http = http
        self.organization = os.environ["ZOHO_TEST_ORGANIZATION_ID"]
        self.recipient = os.environ["ZOHO_TEST_EMAIL_RECIPIENT"]
        self.client_id = os.environ["ZOHO_TEST_CLIENT_ID"]
        self.client_secret = os.environ["ZOHO_TEST_CLIENT_SECRET"]
        self.refresh_token = os.environ["ZOHO_TEST_REFRESH_TOKEN"]
        if not all((self.organization, self.recipient, self.client_id, self.client_secret, self.refresh_token)):
            raise ValueError("Incomplete Zoho Test configuration")
        self.token = None
        self.token_expiry = 0

    def access_token(self):
        if time.monotonic() >= self.token_expiry:
            result = self.http.post("https://accounts.zoho.in/oauth/v2/token", data={
                "grant_type": "refresh_token", "refresh_token": self.refresh_token,
                "client_id": self.client_id, "client_secret": self.client_secret,
            })
            result.raise_for_status()
            data = result.json()
            self.token = data["access_token"]
            self.token_expiry = time.monotonic() + max(0, int(data["expires_in"]) - 60)
        return self.token

    def request(self, method, path, token, **kwargs):
        response = self.http.request(method, "https://www.zohoapis.in/invoice/v3/" + path,
                                     headers={"Authorization": "Zoho-oauthtoken " + token,
                                              "X-com-zoho-invoice-organizationid": self.organization},
                                     **kwargs)
        if response.status_code in {401, 429}:
            if response.status_code == 401:
                self.token_expiry = 0
            raise ZohoRejected()
        if 400 <= response.status_code < 500 and response.status_code != 408:
            raise ZohoReview()
        response.raise_for_status()
        data = response.json()
        if data.get("code") != 0:
            raise ZohoReview()
        return data

    def execute(self, job, token):
        step = job["step"]
        reference = job["provider_payment_id"]
        if job["currency"] != "INR":
            raise ZohoReview()
        amount = Decimal(job["amount"]) / 100
        if step == "contact":
            return self.request("POST", "contacts", token, json={
                "contact_name": job["customer_name"] or "Beevolve customer",
                "contact_type": "customer",
                "contact_persons": [{"email": self.recipient, "is_primary_contact": True}],
            })["contact"]["contact_id"]
        if step == "invoice":
            invoice = self.request("POST", "invoices", token, json={
                "customer_id": job["zoho_contact_id"], "reference_number": reference,
                "date": str(job["paid_date"]), "send": False,
                "line_items": [{"name": job["service_name"], "quantity": 1, "rate": float(amount)}],
            })["invoice"]
            return invoice["invoice_id"]
        invoice_path = "invoices/" + job["zoho_invoice_id"]
        if step == "payment":
            invoice = self.request("GET", invoice_path, token)["invoice"]
            if (
                invoice["currency_code"] != job["currency"]
                or Decimal(str(invoice["total"])) != amount
                or Decimal(str(invoice["balance"])) != amount
                or Decimal(str(invoice["tax_total"])) != 0
                or invoice["customer_id"] != job["zoho_contact_id"]
                or invoice["reference_number"] != reference
            ):
                raise ZohoReview()
            return self.request("POST", "customerpayments", token, json={
                "customer_id": job["zoho_contact_id"], "payment_mode": "others",
                "amount": float(amount), "date": str(job["paid_date"]),
                "reference_number": reference,
                "invoices": [{"invoice_id": job["zoho_invoice_id"], "amount_applied": float(amount)}],
            })["payment"]["payment_id"]
        invoice = self.request("GET", invoice_path, token)["invoice"]
        if (
            invoice.get("status") != "paid"
            or Decimal(str(invoice["balance"])) != 0
            or Decimal(str(invoice["total"])) != amount
            or invoice.get("currency_code") != job["currency"]
            or invoice.get("customer_id") != job["zoho_contact_id"]
            or invoice.get("reference_number") != reference
            or not invoice.get("invoice_number")
        ):
            raise ZohoReview()
        number = invoice["invoice_number"]
        name = escape(job["customer_name"] or "Beevolve customer")
        service = escape(job["service_name"])
        self.request("POST", invoice_path + "/email", token, params={"send_attachment": "true"}, json={
            "to_mail_ids": [self.recipient],
            "cc_mail_ids": [],
            "bcc_mail_ids": [],
            "send_from_org_email_id": True,
            "subject": f"Beevolve payment receipt | {number}",
            "body": (
                f"<p>Hello {name},</p><p>We received your payment of ₹{amount:.2f} "
                f"for {service}. Your paid invoice {escape(number)} is attached.</p>"
                "<p>No further payment is required.</p><p>Thank you,<br>Beevolve</p>"
            ),
        })
        return number
