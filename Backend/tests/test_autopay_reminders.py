from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import subscription_reminders as reminders


def test_scan_queues_both_channels_at_one_day():
    now = datetime(2027, 1, 1, tzinfo=timezone.utc)
    charge = now + timedelta(days=1)
    order, agreement, customer, product = (uuid4() for _ in range(4))
    conn, provider = MagicMock(), MagicMock()
    cursor = conn.cursor.return_value.__enter__.return_value
    cursor.fetchall.return_value = [{
        "expires_at": charge, "provider_subscription_id": "sub_fixture",
        "next_charge_at": charge, "order_id": order, "agreement_id": agreement,
        "name": "Career Roadmap", "amount": 500, "currency": "INR",
        "user_id": customer, "product_id": product,
    }]
    provider.subscription.fetch.return_value = {
        "id": "sub_fixture", "status": "active", "charge_at": int(charge.timestamp()),
        "notes": {"order_id": str(order)},
    }
    reminders.scan(conn, now, provider, now=now)
    writes = cursor.execute.call_args_list[1:]
    assert [call.args[1][4] for call in writes] == ["in_app", "email"]
    assert all("ON CONFLICT" in call.args[0] for call in writes)
    message = writes[0].args[1][3]
    assert all(text in message for text in ("Career Roadmap", "INR 5.00", "02 Jan 2027", "Turn Off Auto-Renewal"))


def test_controlled_registered_recipient_and_duplicate_claim():
    now = datetime(2027, 1, 1, tzinfo=timezone.utc)
    stamp = int((now + timedelta(days=1)).timestamp())
    owner, order, agreement = (uuid4() for _ in range(3))
    conn, provider = MagicMock(), MagicMock()
    cursor = conn.cursor.return_value.__enter__.return_value
    row = {"id": uuid4(), "email": "qa@example.com", "message": "Reminder",
           "full_name": "<QA>", "service_name": "Career Roadmap", "amount": 500,
           "currency": "INR", "payment_method": "upi", "event_key": f"auto:{agreement}:{stamp}:1", "agreement_id": agreement,
           "provider_subscription_id": "sub_fixture", "order_id": order}
    cursor.fetchone.side_effect = [row, None, row]
    provider.subscription.fetch.return_value = {
        "id": "sub_fixture", "status": "active", "charge_at": stamp,
        "notes": {"order_id": str(order)},
    }
    with patch.object(reminders, "settings", SimpleNamespace(razorpay_mode="test", frontend_url="https://example.com/Frontend")), patch.dict(
        "os.environ", {"BEEVOLVE_REMINDER_EMAIL_USER_ID": str(owner),
                       "ZOHO_TEST_EMAIL_RECIPIENT": row["email"]}
    ), patch.object(reminders, "_send_smtp_email") as smtp:
        assert reminders.send_autopay_email(conn, provider, now=now)
        assert not reminders.send_autopay_email(conn, provider, now=now)
        provider.subscription.fetch.return_value["status"] = "cancelled"
        assert reminders.send_autopay_email(conn, provider, now=now)
        smtp.assert_called_once()
        recipient, subject, plain = smtp.call_args.args
        assert recipient == row["email"]
        assert subject == "Upcoming Beevolve AutoPay payment"
        assert "Hi <QA>" in plain and "UPI AutoPay" in plain
        assert "&lt;QA&gt;" in smtp.call_args.kwargs["body_html"]
        assert "QA simulation" not in plain
        assert "https://example.com/Frontend/dashboard.html" in plain
        assert 'href="https://example.com/Frontend/dashboard.html"' in smtp.call_args.kwargs["body_html"]
        assert smtp.call_args.kwargs["inline_logo"].startswith(b"\x89PNG")
    calls = cursor.execute.call_args_list
    assert "FOR UPDATE OF n SKIP LOCKED" in calls[0].args[0]
    assert "lower(u.email)=lower(%s)" in calls[0].args[0]
    assert calls[1].args[1] == ("uncertain", row["id"])
    assert calls[-1].args[1] == ("skipped", row["id"])
