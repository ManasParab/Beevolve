from unittest import TestCase
from unittest.mock import MagicMock, patch

from fastapi import HTTPException
from routes import subscriptions


class TestCheckoutGuard(TestCase):
    def setUp(self):
        self.conn = MagicMock()
        self.cursor = self.conn.cursor.return_value.__enter__.return_value
        self.cursor.fetchall.return_value = [
            {"id": "existing-order", "subscription_id": "sub_existing"},
        ]
        self.client = MagicMock()
        self.subscription = {
            "id": "sub_existing",
            "notes": {"order_id": "existing-order"},
            "short_url": "https://rzp.io/i/test",
        }
        self.client.subscription.fetch.return_value = self.subscription
        patcher = patch.object(subscriptions, "client", self.client)
        patcher.start()
        self.addCleanup(patcher.stop)

    def guard(self):
        return subscriptions._resume_recurring_checkout(self.conn, "user", "product")

    def test_pending_checkout_is_resumed_under_product_lock(self):
        self.subscription["status"] = "created"
        self.assertEqual(self.guard()["subscription_id"], "sub_existing")
        lock, lookup = self.cursor.execute.call_args_list
        self.assertIn("pg_advisory_xact_lock", lock.args[0])
        self.assertEqual(lock.args[1], ("recurring:user:product",))
        self.assertIn("pl.product_id = %s", lookup.args[0])
        self.client.subscription.create.assert_not_called()

    def test_active_and_nonterminal_subscriptions_block_new_checkout(self):
        for state in ("active", "authenticated", "pending", "halted", "paused"):
            with self.subTest(state=state):
                self.subscription["status"] = state
                with self.assertRaises(HTTPException) as error:
                    self.guard()
                self.assertEqual(error.exception.status_code, 409)
                self.assertIn("already have a recurring subscription", error.exception.detail)

    def test_provider_confirmed_terminal_state_allows_new_checkout(self):
        for state in ("cancelled", "completed", "expired"):
            with self.subTest(state=state):
                self.subscription["status"] = state
                self.assertIsNone(self.guard())

    def test_unlinked_reservation_blocks_concurrent_retry(self):
        self.cursor.fetchall.return_value[0]["subscription_id"] = None
        with self.assertRaises(HTTPException) as error:
            self.guard()
        self.assertEqual(error.exception.status_code, 409)
        self.client.subscription.fetch.assert_not_called()
