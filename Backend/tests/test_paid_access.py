from unittest import TestCase
from unittest.mock import MagicMock

from fastapi import HTTPException
from paid_access import guard_checkout


class PaidAccessTests(TestCase):
    def test_remaining_paid_access_blocks_auto_renewal(self):
        conn = MagicMock()
        cur = conn.cursor.return_value.__enter__.return_value
        cur.fetchone.side_effect = [{"product_id": "product"}, {"exists": True}]
        with self.assertRaises(HTTPException) as error:
            guard_checkout(conn, "user", "plan", recurring=True)
        self.assertEqual(error.exception.status_code, 409)
        self.assertEqual(cur.execute.call_args_list[1].args[1], ("recurring:user:product",))

    def test_matching_pending_manual_checkout_can_be_reused(self):
        conn = MagicMock()
        cur = conn.cursor.return_value.__enter__.return_value
        pending = {"payment_mode": None, "provider_order_id": "order_test"}
        cur.fetchone.side_effect = [{"product_id": "product"}, None, pending]
        self.assertEqual(guard_checkout(conn, "user", "plan", recurring=False), pending)
