from unittest import TestCase
from unittest.mock import MagicMock

from fastapi import HTTPException
from fastapi.testclient import TestClient

from main import app
from routes.auth import get_current_user, require_verified_email
from routes.services import require_active_service


class EmailVerificationAccessTests(TestCase):
    def test_unverified_user_is_rejected_by_service_dependency(self):
        user = {"id": "user-id", "email_verified": False}
        conn = MagicMock()

        with self.assertRaises(HTTPException) as error:
            require_active_service("resume-architect")(user=user, conn=conn)

        self.assertEqual(error.exception.status_code, 403)
        self.assertEqual(
            error.exception.detail,
            "Email verification is required to access services.",
        )
        conn.cursor.assert_not_called()

    def test_verified_user_passes_email_gate(self):
        user = {"id": "user-id", "email_verified": True}

        self.assertIs(require_verified_email(user=user), user)

    def test_unverified_user_cannot_start_one_time_or_recurring_purchase(self):
        app.dependency_overrides[get_current_user] = lambda: {
            "id": "unverified-user",
            "email_verified": False,
        }
        self.addCleanup(app.dependency_overrides.pop, get_current_user, None)

        client = TestClient(app)
        requests = (
            (
                "/api/payments/create-order",
                {"service": "Career Toolkit", "plan_id": "61af1c9e-ba0f-4a83-ac8d-e95773a13b04"},
            ),
            (
                "/api/subscriptions/create",
                {"service": "Career Toolkit", "plan_id": "61af1c9e-ba0f-4a83-ac8d-e95773a13b04"},
            ),
        )
        for path, body in requests:
            with self.subTest(path=path):
                response = client.post(path, json=body)
                self.assertEqual(response.status_code, 403)
                self.assertEqual(
                    response.json()["detail"],
                    "Email verification is required to access services.",
                )
