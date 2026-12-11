from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

from fastapi import HTTPException
from routes import subscriptions, webhooks


class TestSubscriptionLinkage(TestCase):
    def test_capture_event_rejects_unpaid_payment_before_database_changes(self):
        for status, amount in (("authorized", 100), ("captured", 0)):
            with self.subTest(status=status, amount=amount):
                conn = MagicMock()
                with self.assertRaisesRegex(RuntimeError, "captured payment"):
                    webhooks.dispatch_event(conn, "payment.captured", {
                        "payload": {"payment": {"entity": {
                            "id": "pay_test", "order_id": "order_test",
                            "status": status, "amount": amount,
                        }}},
                    })
                self.assertEqual(conn.mock_calls, [])

    @patch.object(webhooks, "_capture_client")
    def test_capture_rejects_provider_status_amount_currency_and_order_mismatches(self, provider):
        event = {"id": "pay_example", "order_id": "order_example", "status": "captured",
                 "amount": 100, "currency": "INR"}
        for field, value in (("status", "authorized"), ("amount", 101),
                             ("currency", "USD"), ("order_id", "order_other")):
            with self.subTest(field=field):
                provider.return_value.payment.fetch.return_value = {**event, field: value}
                conn = MagicMock()
                with self.assertRaisesRegex(RuntimeError, "did not match"):
                    webhooks.dispatch_event(conn, "payment.captured", {
                        "payload": {"payment": {"entity": event}},
                    })
                conn.cursor.assert_not_called()

    def test_recurring_capture_rejects_invoice_for_another_payment(self):
        client = MagicMock()
        client.subscription.fetch.return_value = {"id": "sub_example", "notes": {"order_id": "local"}}
        client.invoice.fetch.return_value = {
            "id": "inv_example", "subscription_id": "sub_example", "payment_id": "pay_other",
        }
        with self.assertRaisesRegex(RuntimeError, "invoice does not match"):
            webhooks._verify_recurring_capture(client, {
                "id": "pay_example", "invoice_id": "inv_example",
            }, "sub_example", "local")

    @patch.object(subscriptions, "client")
    def test_zero_emandate_is_pending_without_writing_access(self, client):
        order_id = str(uuid4())
        conn = MagicMock()
        cursor = conn.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = {"amount": 1000, "currency": "INR"}
        client.subscription.fetch.return_value = {
            "id": "sub_test", "notes": {"order_id": order_id},
        }
        client.payment.fetch.return_value = {
            "id": "pay_test", "method": "emandate", "amount": 0,
            "status": "authorized", "currency": "INR", "invoice_id": None,
            "order_id": "order_mandate",
        }
        client.invoice.all.return_value = {"items": [
            {"subscription_id": "sub_test", "order_id": "order_charge", "payment_id": None}
        ]}
        data = subscriptions.SubscriptionVerification(
            razorpay_subscription_id="sub_test", razorpay_payment_id="pay_test",
            razorpay_signature="signature",
        )
        with patch.object(subscriptions, "settings") as mock_settings:
            mock_settings.razorpay_mode = "live"
            result = subscriptions.verify_subscription(data, user_id="owner", conn=conn)
        self.assertTrue(result["pending"])
        self.assertFalse(result["success"])
        self.assertEqual(result["message"], "Mandate authorized. Your first \u20b910 payment is not confirmed yet.")
        client.utility.verify_subscription_payment_signature.assert_called_once_with(data.model_dump())
        self.assertEqual(cursor.execute.call_args.args[1], (order_id, "owner"))
        self.assertEqual(cursor.execute.call_count, 1)
        conn.commit.assert_not_called()
        cursor.fetchone.return_value = None
        with self.assertRaises(HTTPException) as error:
            subscriptions.verify_subscription(data, user_id="other", conn=conn)
        self.assertEqual(error.exception.status_code, 404)

    def test_zero_authorization_cannot_activate_through_charged_webhook(self):
        conn = MagicMock()
        with self.assertRaisesRegex(RuntimeError, "captured payment"):
            webhooks.dispatch_event(conn, "subscription.charged", {
                "payload": {"payment": {"entity": {"status": "authorized", "amount": 0}}}
            })
        conn.cursor.assert_not_called()

    @patch.object(subscriptions, "client")
    def test_missing_invoice_link_stays_unverified_until_confirmed(self, client):
        payment = {"id": "pay_test", "invoice_id": None, "order_id": None}
        client.invoice.all.return_value = {"items": []}
        verify = subscriptions._verify_payment_belongs_to_subscription
        self.assertFalse(verify(payment, "sub_test", "pay_test"))
        client.invoice.all.return_value["items"] = [
            {"subscription_id": "sub_test", "payment_id": "pay_test"}
        ]
        self.assertTrue(verify(payment, "sub_test", "pay_test"))

    @patch.object(subscriptions, "client")
    def test_matching_order_cannot_override_conflicting_invoice_payment(self, client):
        client.invoice.all.return_value = {"items": [
            {"subscription_id": "sub_test", "order_id": "order_test", "payment_id": "pay_other"}
        ]}
        with self.assertRaises(HTTPException):
            subscriptions._verify_payment_belongs_to_subscription(
                {"id": "pay_test", "order_id": "order_test"}, "sub_test", "pay_test"
            )

    @patch.object(subscriptions, "client")
    def test_direct_invoice_for_another_subscription_is_rejected(self, client):
        client.invoice.fetch.return_value = {"id": "inv_test", "subscription_id": "sub_other"}
        with self.assertRaises(HTTPException):
            subscriptions._verify_payment_belongs_to_subscription(
                {"id": "pay_test", "invoice_id": "inv_test"}, "sub_test", "pay_test"
            )
