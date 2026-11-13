"""Environment selection checks for Razorpay configuration."""

from pathlib import Path
import sys
import unittest

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from config import load_settings  # noqa: E402


class RazorpayEnvironmentConfigTests(unittest.TestCase):
    def env(self, **overrides):
        values = {
            "DATABASE_URL": "postgresql://postgres:test@localhost:5432/beevolve_auth",
            "JWT_SECRET_KEY": "test-jwt-secret-key-at-least-32-chars-long",
            "RAZORPAY_TEST_KEY_ID": "rzp_test_dummy",
            "RAZORPAY_TEST_KEY_SECRET": "test-secret-placeholder",
            "RAZORPAY_TEST_WEBHOOK_SECRET": "test-webhook-placeholder",
            "RAZORPAY_LIVE_KEY_ID": "rzp_live_dummy",
            "RAZORPAY_LIVE_KEY_SECRET": "live-secret-placeholder",
            "RAZORPAY_LIVE_WEBHOOK_SECRET": "live-webhook-placeholder",
        }
        values.update(overrides)
        return values

    def test_defaults_to_development_test_credentials(self):
        settings = load_settings(self.env())
        self.assertEqual(settings.app_env, "development")
        self.assertEqual(settings.razorpay_mode, "test")
        self.assertEqual(settings.razorpay_key_id, "rzp_test_dummy")

    def test_production_selects_live_credentials(self):
        settings = load_settings(self.env(APP_ENV="production"))
        self.assertEqual(settings.razorpay_mode, "live")
        self.assertEqual(settings.razorpay_key_id, "rzp_live_dummy")
        self.assertEqual(settings.razorpay_webhook_secret, "live-webhook-placeholder")

    def test_invalid_app_env_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "APP_ENV"):
            load_settings(self.env(APP_ENV="staging"))

    def test_incomplete_selected_credentials_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "must be configured together"):
            load_settings(self.env(RAZORPAY_TEST_KEY_SECRET=""))

    def test_missing_live_credentials_do_not_fall_back_to_test(self):
        settings = load_settings(
            self.env(
                APP_ENV="production",
                RAZORPAY_LIVE_KEY_ID="",
                RAZORPAY_LIVE_KEY_SECRET="",
                RAZORPAY_LIVE_WEBHOOK_SECRET="",
            )
        )
        self.assertEqual(settings.razorpay_mode, "live")
        self.assertEqual(settings.razorpay_key_id, "")
        self.assertEqual(settings.razorpay_key_secret, "")
        self.assertEqual(settings.razorpay_webhook_secret, "")

    def test_key_id_for_wrong_mode_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "does not match"):
            load_settings(self.env(RAZORPAY_TEST_KEY_ID="rzp_live_dummy"))


if __name__ == "__main__":
    unittest.main()
