"""Serialize checkout decisions against paid access and pending purchases."""

from fastapi import HTTPException


def guard_checkout(conn, user_id, plan_id, *, recurring):
    with conn.cursor() as cur:
        cur.execute("SELECT product_id FROM public.mst_plan WHERE id = %s", (plan_id,))
        plan = cur.fetchone()
        if not plan:
            raise HTTPException(404, "Plan not found.")
        product = plan["product_id"]
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                    (f"recurring:{user_id}:{product}",))
        cur.execute("""
            SELECT 1 FROM public.subscriptions
            WHERE user_id = %s AND product_id = %s AND status = 'active'
              AND subscription_status = 'active'
              AND (expires_at IS NULL OR expires_at > NOW())
              AND (%s OR auto_renew OR auth_status IN ('pending','authenticated','active'))
            LIMIT 1
        """, (user_id, product, recurring))
        if cur.fetchone():
            raise HTTPException(409, "Manage your existing subscription before starting this checkout.")
        cur.execute("""
            SELECT o.provider_order_id, i.plan_id, o.amount, o.currency, o.coupon_id,
                   o.payment_mode
            FROM public.orders o JOIN public.order_items i ON i.order_id = o.id
            JOIN public.mst_plan p ON p.id = i.plan_id
            WHERE o.user_id = %s AND p.product_id = %s AND o.order_status = 'pending'
              AND o.payment_provider = 'razorpay'
              AND (%s IS FALSE OR o.payment_mode IS DISTINCT FROM 'e-mandate')
            LIMIT 1
        """, (user_id, product, recurring))
        pending = cur.fetchone()
        if pending and (recurring or pending["payment_mode"] == "e-mandate"):
            raise HTTPException(409, "A checkout is already pending for this service.")
        return pending
