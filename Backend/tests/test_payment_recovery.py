from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException

from routes import payments


def test_recovery_only_fulfills_a_matching_capture():
    conn = MagicMock()
    cursor = conn.cursor.return_value.__enter__.return_value
    order = {"id": uuid4(), "provider_order_id": "order_example", "amount": 500,
             "currency": "INR", "provider_payment_id": None, "order_status": "pending"}
    cursor.fetchone.return_value = order
    with patch.object(payments, "client") as provider, patch.object(payments, "_fulfill_capture") as fulfill:
        provider.order.fetch.return_value = {"id": "order_example", "status": "paid",
                                             "amount": 500, "amount_paid": 500, "currency": "INR"}
        payment = {"id": "pay_example", "status": "captured", "order_id": "order_example",
                   "amount": 500, "currency": "INR"}
        provider.order.payments.return_value = {"items": [{**payment, "status": "authorized"}]}
        with pytest.raises(HTTPException, match="exactly one"):
            payments.recover_payment(uuid4(), "owner", conn)
        provider.order.payments.return_value = {"items": [{**payment, "order_id": "another"}]}
        with pytest.raises(HTTPException, match="original order"):
            payments.recover_payment(uuid4(), "owner", conn)
        fulfill.assert_not_called()
        provider.order.payments.return_value = {"items": [payment]}
        payments.recover_payment(uuid4(), "owner", conn)
        fulfill.assert_called_once_with(conn, order, payment, signature_verified=False)
        order["order_status"] = "placed"
        assert payments.recover_payment(uuid4(), "owner", conn)["success"]
        assert fulfill.call_count == 1
        cursor.fetchone.return_value = None
        with pytest.raises(HTTPException) as exc:
            payments.recover_payment(uuid4(), "other", conn)
        assert exc.value.status_code == 404

def test_autopay_recovery_does_not_fulfill_unpaid_invoice():
    from routes import subscriptions
    order_id = uuid4()
    conn = MagicMock()
    conn.cursor.return_value.__enter__.return_value.fetchall.return_value = [
        {"id": order_id, "checkout_subscription_id": "sub_example", "amount": 500, "currency": "INR"}
    ]
    with patch.object(subscriptions, "client") as provider, patch.object(subscriptions, "dispatch_event") as fulfill:
        provider.subscription.fetch.return_value = {"id": "sub_example", "notes": {"order_id": str(order_id)}}
        provider.invoice.all.return_value = {"items": [{"status": "issued", "amount_paid": 0}]}
        assert subscriptions.recover_subscription(uuid4(), "owner", conn)["pending"]
        fulfill.assert_not_called()
        provider.payment.fetch.assert_not_called()
        conn.commit.assert_not_called()
