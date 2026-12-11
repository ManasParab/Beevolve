from unittest import TestCase
from unittest.mock import MagicMock, patch

from fastapi import HTTPException
from routes import subscriptions


class TestCheckoutGuard(TestCase):
    def setUp(self):
        self.conn = MagicMock()
        self.cursor = self.conn.cursor.return_value.__enter__.return_value
        self.cursor.fetchall.return_value = [
            {"id": "existing-order", "subscription_id": "sub_existing", "plan_id": "local", "amount": 100, "currency": "INR"},
        ]
        self.client = MagicMock()
        self.subscription = {
            "id": "sub_existing",
            "notes": {"order_id": "existing-order"},
            "short_url": "https://rzp.io/i/test",
            "plan_id": "plan_pending", "total_count": 12,
        }
        self.client.subscription.fetch.return_value = self.subscription
        self.client.plan.fetch.return_value = {"id": "plan_pending", "period": "monthly", "interval": 1, "item": {"amount": 100, "currency": "INR"}}
        patcher = patch.object(subscriptions, "client", self.client)
        patcher.start()
        self.addCleanup(patcher.stop)

    def guard(self):
        return subscriptions._resume_recurring_checkout(self.conn, "user", "product", {"id": "local", "amount": 100, "currency": "INR", "selected_provider_plan_id": "plan_pending"})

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

    def test_old_price_is_not_resumed(self):
        self.subscription["status"] = "created"
        self.cursor.fetchall.return_value[0]["amount"] = 1000
        with self.assertRaises(HTTPException) as error:
            self.guard()
        self.assertEqual(error.exception.status_code, 409)
        self.assertIn("conflicts", error.exception.detail)
        self.client.subscription.create.assert_not_called()


    def test_invoice_download_requires_owned_row_before_contacting_zoho(self):
        self.cursor.fetchone.return_value = None
        with patch.object(subscriptions, "ZohoInvoice") as zoho:
            with self.assertRaises(HTTPException) as error:
                subscriptions.download_invoice(42, "other-user", self.conn)
        self.assertEqual(error.exception.status_code, 404)
        self.assertEqual(self.cursor.execute.call_args.args[1],
                         (42, "other-user", subscriptions.settings.razorpay_mode))
        zoho.assert_not_called()

    def test_history_filters_by_authenticated_user_and_environment(self):
        self.cursor.fetchall.return_value = [{"order_id": "owned-order"}]
        result = subscriptions.get_purchase_history("owner", self.conn)
        self.assertEqual(result, {"history": [{"order_id": "owned-order"}]})
        self.assertEqual(self.cursor.execute.call_args.args[1],
                         ("owner", subscriptions.settings.razorpay_mode))

    def test_discard_refuses_existing_authorization(self):
        from uuid import uuid4
        order = uuid4()
        self.cursor.fetchone.return_value = {
            "checkout_subscription_id": "sub_existing", "order_status": "pending", "provider_payment_id": None,
        }
        self.subscription.update(status="created", notes={"order_id": str(order)}, paid_count=0, auth_attempts=1)
        with self.assertRaises(HTTPException) as error:
            subscriptions.discard_recurring_checkout(order, "owner", self.conn)
        self.assertEqual(error.exception.status_code, 409)
        self.client.subscription.cancel.assert_not_called()

    def test_discard_requires_provider_confirmed_closure(self):
        from uuid import uuid4
        order = uuid4()
        self.cursor.fetchone.return_value = {
            "checkout_subscription_id": "sub_existing", "order_status": "pending", "provider_payment_id": None,
        }
        self.subscription.update(status="created", notes={"order_id": str(order)}, paid_count=0, auth_attempts=0)
        self.client.invoice.all.return_value = {"items": [{"subscription_id": "sub_existing",
            "status": "issued", "amount_paid": 0, "payment_id": None}]}
        with self.assertRaises(HTTPException) as error:
            subscriptions.discard_recurring_checkout(order, "owner", self.conn)
        self.assertEqual(error.exception.status_code, 503)
        self.assertEqual(self.cursor.execute.call_count, 1)
        self.client.subscription.fetch.side_effect = [self.subscription, {**self.subscription, "status":"cancelled"}]
        self.assertEqual(subscriptions.discard_recurring_checkout(order, "owner", self.conn), {"discarded":True})
        self.assertIn("UPDATE public.orders", self.cursor.execute.call_args.args[0])


    def test_discard_rejects_issued_invoice_with_payment(self):
        from uuid import uuid4
        order = uuid4()
        self.cursor.fetchone.return_value = {
            "checkout_subscription_id": "sub_existing", "order_status": "pending", "provider_payment_id": None,
        }
        self.subscription.update(status="created", notes={"order_id": str(order)}, paid_count=0, auth_attempts=0)
        self.client.invoice.all.return_value = {"items": [{"subscription_id": "sub_existing",
            "status": "issued", "amount_paid": 100, "payment_id": "pay_existing"}]}
        with self.assertRaises(HTTPException) as error:
            subscriptions.discard_recurring_checkout(order, "owner", self.conn)
        self.assertEqual(error.exception.status_code, 409)
        self.client.subscription.cancel.assert_not_called()
