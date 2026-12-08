"""Regression coverage for atomic webhook processing and retry."""

import asyncio
import hashlib
import hmac
import json
from unittest import TestCase
from unittest.mock import MagicMock, patch

from fastapi import HTTPException
from routes import webhooks


class TestWebhookTransaction(TestCase):
    def test_failed_processing_rolls_back_registration_and_payment_before_retry(self):
        committed = set()
        payments = []
        connections = []
        body = json.dumps({"event": "subscription.charged"}).encode()
        signature = hmac.new(webhooks.settings.razorpay_webhook_secret.encode(), body, hashlib.sha256).hexdigest()

        def connect():
            conn = MagicMock()
            conn.pending_events = set()
            conn.pending_payments = []
            cursor = conn.cursor.return_value.__enter__.return_value

            def execute(sql, args):
                if "register_webhook_event" in sql:
                    fresh = args[0] not in committed
                    cursor.fetchone.return_value = {"registered": fresh}
                    if fresh:
                        conn.pending_events.add(args[0])

            def commit():
                committed.update(conn.pending_events)
                payments.extend(conn.pending_payments)
                rollback()

            def rollback():
                conn.pending_events.clear()
                conn.pending_payments.clear()

            conn.closed = False
            cursor.execute.side_effect = execute
            conn.commit.side_effect = commit
            conn.rollback.side_effect = rollback
            connections.append(conn)
            return conn

        def dispatch(conn, event, payload):
            conn.pending_payments.append("pay_retry")
            if len(connections) == 1:
                raise RuntimeError("failure after staging payment")

        def deliver():
            request = MagicMock()
            async def read_body():
                return body
            request.body = read_body
            request.headers = {"X-Razorpay-Signature": signature, "X-Razorpay-Event-Id": "evt_retry"}
            return asyncio.run(webhooks.razorpay_webhook(request))

        with patch.object(webhooks, "open_connection", side_effect=connect), patch.object(
            webhooks, "dispatch_event", side_effect=dispatch
        ) as handler:
            with self.assertRaises(HTTPException) as failed:
                deliver()
            self.assertEqual(failed.exception.status_code, 500)
            connections[0].rollback.assert_called_once()
            self.assertEqual(committed, set())
            self.assertEqual(payments, [])
            self.assertEqual(deliver(), {"status": "processed"})
            self.assertEqual(deliver(), {"status": "duplicate"})
            self.assertEqual(payments, ["pay_retry"])
            self.assertEqual(handler.call_count, 2)
