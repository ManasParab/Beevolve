"""End-to-end verification that Test Mode eMandate records orders, subscriptions, payments, and invoice_outbox."""

from unittest.mock import MagicMock, patch
import uuid

from database import open_connection
from routes import subscriptions, webhooks


def test_emandate_test_mode_does_not_record_payment():
    from config import settings
    if "postgres:test@" in settings.database_url:
        import pytest
        pytest.skip("Requires real local PostgreSQL DATABASE_URL (skipped under mocked test_backend.py env)")
    conn = open_connection()
    user_id = str(uuid.uuid4())
    order_id = str(uuid.uuid4())
    sub_prov = "sub_test_" + order_id[:8]
    pay_prov = "pay_test_" + order_id[:8]

    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.users (id, email, full_name, email_verified, account_status, status)
                VALUES (%s, %s, 'Emandate Test', TRUE, 'active', 'active')
                """,
                (user_id, f"em_{user_id[:8]}@test.local"),
            )
            cur.execute(
                "SELECT id, amount, currency FROM public.mst_plan WHERE provider_plan_id_test IS NOT NULL LIMIT 1"
            )
            plan = cur.fetchone()
            assert plan is not None
            cur.execute(
                """
                INSERT INTO public.orders
                  (id, user_id, payment_mode, payment_provider, amount, currency,
                   checkout_subscription_id, checkout_razorpay_mode)
                VALUES (%s, %s, 'e-mandate', 'razorpay', %s, %s, %s, 'test')
                """,
                (order_id, user_id, plan["amount"], plan["currency"], sub_prov),
            )
            cur.execute(
                "INSERT INTO public.order_items (order_id, plan_id, amount) VALUES (%s, %s, %s)",
                (order_id, plan["id"], plan["amount"]),
            )
        conn.commit()

        mock_client = MagicMock()
        mock_client.subscription.fetch.return_value = {
            "id": sub_prov,
            "notes": {"order_id": order_id},
            "current_end": 1800000000,
            "charge_at": 1800000000,
        }
        mock_client.payment.fetch.return_value = {
            "id": pay_prov,
            "subscription_id": sub_prov,
            "method": "emandate",
            "amount": 0,
            "status": "authorized",
            "currency": plan["currency"],
            "created_at": 1796000000,
            "order_id": "ord_rzp_1",
        }

        with patch.object(subscriptions, "client", mock_client):
            res = subscriptions.verify_subscription(
                subscriptions.SubscriptionVerification(
                    razorpay_subscription_id=sub_prov,
                    razorpay_payment_id=pay_prov,
                    razorpay_signature="sig",
                ),
                user_id=user_id,
                conn=conn,
            )

        assert res["success"] is False and res["pending"] is True, res

        with conn.cursor() as cur:
            cur.execute("SELECT order_status, payment_status, payment_mode FROM public.orders WHERE id = %s", (order_id,))
            ord_row = cur.fetchone()
            cur.execute(
                "SELECT subscription_status, auth_status, auto_renew, payment_method FROM public.subscriptions WHERE order_id = %s",
                (order_id,),
            )
            sub_row = cur.fetchone()
            cur.execute(
                "SELECT amount, payment_status FROM public.subscription_payments WHERE provider_payment_id = %s",
                (pay_prov,),
            )
            pay_row = cur.fetchone()
            cur.execute(
                "SELECT state, amount FROM public.invoice_outbox WHERE provider_payment_id = %s",
                (pay_prov,),
            )
            inv_row = cur.fetchone()

        assert ord_row["order_status"] == "pending"
        assert sub_row is None and pay_row is None and inv_row is None
    finally:
        conn.rollback()
        with conn.cursor() as cur:
            cur.execute("DELETE FROM public.invoice_outbox WHERE order_id = %s", (order_id,))
            cur.execute("DELETE FROM public.subscription_payments WHERE provider_payment_id = %s", (pay_prov,))
            cur.execute("DELETE FROM public.subscriptions WHERE order_id = %s", (order_id,))
            cur.execute("DELETE FROM public.order_items WHERE order_id = %s", (order_id,))
            cur.execute("DELETE FROM public.orders WHERE id = %s", (order_id,))
            cur.execute("DELETE FROM public.users WHERE id = %s", (user_id,))
        conn.commit()
        conn.close()


if __name__ == "__main__":
    test_emandate_test_mode_does_not_record_payment()
    print("EMANDATE_TESTMODE_E2E_PASSED!")


def test_recurring_webhooks_end_to_end():
    """Verify signed Razorpay webhooks for subscription.charged (cycle 1 & renewal), authenticated, activated, and duplicate deduplication."""
    import hashlib
    import hmac
    import json
    from fastapi.testclient import TestClient
    from config import settings
    from main import app

    if "postgres:test@" in settings.database_url:
        import pytest
        pytest.skip("Requires real local PostgreSQL DATABASE_URL")

    conn = open_connection()
    user_id = str(uuid.uuid4())
    order_id = str(uuid.uuid4())
    sub_prov = "sub_wh_" + order_id[:8]
    pay1 = "pay_wh1_" + order_id[:8]
    pay2 = "pay_wh2_" + order_id[:8]
    evt1 = "evt_wh1_" + order_id[:8]
    evt2 = "evt_wh2_" + order_id[:8]
    evt_act = "evt_act_" + order_id[:8]

    def _send_webhook(event_id: str, payload: dict, *, provider_status="captured"):
        raw = json.dumps(payload).encode("utf-8")
        sig = hmac.new(settings.razorpay_webhook_secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
        entities = payload.get("payload", {})
        sub = entities.get("subscription", {}).get("entity", {})
        payment = entities.get("payment", {}).get("entity", {})
        with patch.object(webhooks, "_capture_client") as mock_provider, patch.dict(
            "os.environ", {"ZOHO_INVOICING_ENABLED": "true"}
        ):
            mock_provider.return_value.payment.fetch.return_value = {
                **payment, "status": provider_status, "subscription_id": sub.get("id"),
            }
            mock_provider.return_value.subscription.fetch.return_value = sub
            return TestClient(app).post(
                "/api/webhooks/razorpay",
                content=raw,
                headers={
                    "Content-Type": "application/json",
                    "X-Razorpay-Event-Id": event_id,
                    "X-Razorpay-Signature": sig,
                },
            )

    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.users (id, email, full_name, email_verified, account_status, status)
                VALUES (%s, %s, 'Webhook Test', TRUE, 'active', 'active')
                """,
                (user_id, f"wh_{user_id[:8]}@test.local"),
            )
            cur.execute(
                "SELECT id, amount, currency FROM public.mst_plan WHERE provider_plan_id_test IS NOT NULL LIMIT 1"
            )
            plan = cur.fetchone()
            cur.execute(
                """
                INSERT INTO public.orders
                  (id, user_id, payment_mode, payment_provider, amount, currency,
                   checkout_subscription_id, checkout_razorpay_mode)
                VALUES (%s, %s, 'e-mandate', 'razorpay', %s, %s, %s, 'test')
                """,
                (order_id, user_id, plan["amount"], plan["currency"], sub_prov),
            )
            cur.execute(
                "INSERT INTO public.order_items (order_id, plan_id, amount) VALUES (%s, %s, %s)",
                (order_id, plan["id"], plan["amount"]),
            )
        conn.commit()

        # 1. Cycle 1 subscription.charged webhook (with notes.order_id as Razorpay sends)
        cycle_one = {
            "event": "subscription.charged",
            "payload": {
                "subscription": {"entity": {"id": sub_prov, "notes": {"order_id": order_id}, "current_end": 1800000000, "charge_at": 1800000000}},
                "payment": {"entity": {"id": pay1, "order_id": "ord_c1", "status": "captured", "amount": plan["amount"], "currency": plan["currency"], "method": "upi", "created_at": 1796000000}},
            },
        }
        assert _send_webhook(evt1, cycle_one, provider_status="authorized").status_code == 500
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS cnt FROM public.webhook_events WHERE event_id = %s", (evt1,))
            assert cur.fetchone()["cnt"] == 0
            cur.execute("SELECT COUNT(*) AS cnt FROM public.invoice_outbox WHERE order_id = %s", (order_id,))
            assert cur.fetchone()["cnt"] == 0
            cur.execute("SELECT COUNT(*) AS cnt FROM public.subscriptions WHERE order_id = %s", (order_id,))
            assert cur.fetchone()["cnt"] == 0
        r1 = _send_webhook(evt1, cycle_one)
        assert r1.status_code == 200 and r1.json()["status"] == "processed"

        # Duplicate event_id must return duplicate
        r_dup = _send_webhook(evt1, {"event": "subscription.charged", "payload": {}})
        assert r_dup.status_code == 200 and r_dup.json()["status"] == "duplicate"

        assert _send_webhook(evt1 + "_again", cycle_one).json()["status"] == "processed"

        # 2. Cycle 2 renewal subscription.charged webhook
        r2 = _send_webhook(evt2, {
            "event": "subscription.charged",
            "payload": {
                "subscription": {"entity": {"id": sub_prov, "notes": {"order_id": order_id}, "current_end": 1802600000, "charge_at": 1802600000}},
                "payment": {"entity": {"id": pay2, "order_id": "ord_c2", "status": "captured", "amount": plan["amount"], "currency": plan["currency"], "method": "emandate", "created_at": 1798600000}},
            },
        })
        assert r2.status_code == 200 and r2.json()["status"] == "processed"

        # 3. subscription.activated webhook
        r3 = _send_webhook(evt_act, {
            "event": "subscription.activated",
            "payload": {"subscription": {"entity": {"id": sub_prov, "status": "active", "charge_at": 1802600000}}},
        })
        assert r3.status_code == 200 and r3.json()["status"] == "processed"

        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS cnt FROM public.subscription_payments WHERE provider_payment_id IN (%s, %s)", (pay1, pay2))
            assert cur.fetchone()["cnt"] == 2
            cur.execute("SELECT COUNT(*) AS cnt FROM public.invoice_outbox WHERE order_id = %s", (order_id,))
            assert cur.fetchone()["cnt"] == 2
            cur.execute("SELECT subscription_status, auto_renew FROM public.subscriptions WHERE provider_subscription_id = %s", (sub_prov,))
            sub_row = cur.fetchone()
            assert sub_row["subscription_status"] == "active" and sub_row["auto_renew"] is True
        history = subscriptions.get_purchase_history(user_id, conn)["history"]
        assert {entry["payment_id"] for entry in history} == {pay1, pay2}
        assert {entry["invoice_state"] for entry in history} == {"queued"}
        product_id = history[0]["product_id"]
        assert len(subscriptions.list_service_invoices(product_id, user_id, conn)["invoices"]) == 2
        assert subscriptions.list_service_invoices(uuid.uuid4(), user_id, conn)["invoices"] == []
        assert subscriptions.list_service_invoices(product_id, str(uuid.uuid4()), conn)["invoices"] == []
        assert subscriptions.get_purchase_history(str(uuid.uuid4()), conn)["history"] == []
    finally:
        conn.rollback()
        with conn.cursor() as cur:
            cur.execute("DELETE FROM public.webhook_events WHERE event_id IN (%s, %s, %s, %s)", (evt1, evt2, evt_act, evt1 + "_again"))
            cur.execute("DELETE FROM public.invoice_outbox WHERE order_id = %s", (order_id,))
            cur.execute("DELETE FROM public.subscription_payments WHERE provider_payment_id IN (%s, %s)", (pay1, pay2))
            cur.execute("DELETE FROM public.subscriptions WHERE order_id = %s", (order_id,))
            cur.execute("DELETE FROM public.order_items WHERE order_id = %s", (order_id,))
            cur.execute("DELETE FROM public.orders WHERE id = %s", (order_id,))
            cur.execute("DELETE FROM public.users WHERE id = %s", (user_id,))
        conn.commit()
        conn.close()
