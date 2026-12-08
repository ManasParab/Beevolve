from unittest import TestCase
from unittest.mock import MagicMock

from provision_razorpay_plan import link_test_plan


class TestPlanProvisioning(TestCase):
    def setUp(self):
        self.conn = MagicMock()
        self.client = MagicMock()
        self.cursor = self.conn.cursor.return_value.__enter__.return_value
        self.row = {"amount": 5500, "currency": "INR", "provider_plan_id_test": None}
        self.cursor.fetchone.return_value = self.row
        self.client.plan.fetch.return_value = {
            "id": "plan_new_service", "period": "monthly", "interval": 1,
            "item": {"amount": 5500, "currency": "INR"},
        }

    def test_links_new_service_and_reuses_link(self):
        link_test_plan(self.conn, self.client, "new-local-plan", "plan_new_service")
        self.assertEqual(self.cursor.execute.call_count, 2)
        self.row["provider_plan_id_test"] = "plan_new_service"
        self.cursor.reset_mock()
        link_test_plan(self.conn, self.client, "new-local-plan", None)
        self.assertEqual(self.cursor.execute.call_count, 1)
        self.client.plan.create.assert_not_called()

    def test_rejects_missing_id_and_wrong_billing_frequency(self):
        with self.assertRaises(ValueError):
            link_test_plan(self.conn, self.client, "new-local-plan", None)
        self.client.plan.fetch.assert_not_called()
        self.cursor.reset_mock()
        self.client.plan.fetch.return_value["interval"] = 2
        with self.assertRaises(ValueError):
            link_test_plan(self.conn, self.client, "new-local-plan", "plan_new_service")
        self.assertEqual(self.cursor.execute.call_count, 1)
