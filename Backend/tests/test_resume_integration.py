"""End-to-end verification for Beevolve + Resume Architect PostgreSQL & encrypted launch auth."""

import uuid

from fastapi.testclient import TestClient

from database import open_connection
from main import app
from security import create_access_token


def run_e2e_checks() -> None:
    client = TestClient(app)
    conn = open_connection()
    user_a = str(uuid.uuid4())
    user_b = str(uuid.uuid4())
    order_id = str(uuid.uuid4())
    sub_id = str(uuid.uuid4())

    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.users (id, email, full_name, email_verified, account_status, status)
                VALUES (%s, %s, 'Test User A', TRUE, 'active', 'active')
                """,
                (user_a, f"a_{user_a[:8]}@test.local"),
            )
            cur.execute(
                """
                INSERT INTO public.users (id, email, full_name, email_verified, account_status, status)
                VALUES (%s, %s, 'Test User B', TRUE, 'active', 'active')
                """,
                (user_b, f"b_{user_b[:8]}@test.local"),
            )
            cur.execute(
                """
                SELECT pl.id AS plan_id, pl.product_id
                  FROM public.mst_plan pl
                  JOIN public.mst_product pr ON pr.id = pl.product_id
                 WHERE pr.slug = 'resume-architect'
                 LIMIT 1
                """
            )
            plan = cur.fetchone()
        conn.commit()

        # 1. Unauthenticated access must be blocked
        assert client.get("/services/resume-architect").status_code == 401
        assert client.get("/api/users").status_code == 401
        assert client.post("/api/services/resume-architect/launch").status_code == 401

        tok_a, _ = create_access_token(user_a, f"a_{user_a[:8]}@test.local")
        tok_b, _ = create_access_token(user_b, f"b_{user_b[:8]}@test.local")

        # 2. Logged in WITHOUT subscription must be blocked
        client.cookies.set("beevolve_access", tok_a)
        assert client.post("/api/services/resume-architect/launch").status_code == 403
        assert client.get("/services/resume-architect").status_code == 403
        assert client.get(f"/api/user/{user_a}/limits").status_code == 403

        # 3. Record order + order_items and run apply_payment_success (exact Razorpay verify flow)
        provider_order_id = f"ord_{order_id[:8]}"
        provider_payment_id = f"pay_{order_id[:8]}"
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.orders
                  (id, user_id, provider_order_id, payment_provider, amount, currency)
                VALUES (%s, %s, %s, 'razorpay', 100, 'INR')
                """,
                (order_id, user_a, provider_order_id),
            )
            cur.execute(
                """
                INSERT INTO public.order_items (order_id, plan_id, amount)
                VALUES (%s, %s, 100)
                """,
                (order_id, plan["plan_id"]),
            )
            cur.execute(
                "SELECT public.apply_payment_success(%s::text, %s::text, 'upi', 100, TRUE)",
                (provider_order_id, provider_payment_id),
            )
        conn.commit()

        # A paid service remains blocked if the authenticated account is unverified.
        with conn.cursor() as cur:
            cur.execute("UPDATE public.users SET email_verified = FALSE WHERE id = %s", (user_a,))
        conn.commit()
        assert client.post("/api/services/resume-architect/launch").status_code == 403
        assert client.get("/services/resume-architect").status_code == 403
        assert client.get(f"/api/user/{user_a}/limits").status_code == 403
        assert client.get("/api/auth/profile").json()["profile"]["email_verified"] is False

        with conn.cursor() as cur:
            cur.execute("UPDATE public.users SET email_verified = TRUE WHERE id = %s", (user_a,))
        conn.commit()

        # Verify /api/subscriptions/me shows Resume Architect as active
        subs_res = client.get("/api/subscriptions/me")
        assert subs_res.status_code == 200
        subs = subs_res.json()["subscriptions"]
        assert any(
            s["mst_plan"]["mst_product"]["slug"] == "resume-architect"
            and s["subscription_status"] == "active"
            for s in subs
        )

        # Direct URL still blocked without encrypted launch token
        assert client.get("/services/resume-architect").status_code == 403

        # Launch encrypted link
        launch_res = client.post("/api/services/resume-architect/launch")
        assert launch_res.status_code == 200
        launch_url = launch_res.json()["launch_url"]
        path = "/api/services/access/" + launch_url.split("/api/services/access/")[1]
        assert user_a not in path and "resume-architect" not in path

        # User B cannot use User A's encrypted link
        client_b = TestClient(app)
        client_b.cookies.set("beevolve_access", tok_b)
        assert client_b.get(path, follow_redirects=False).status_code == 403

        # Unauthenticated visitor cannot use encrypted link
        client_anon = TestClient(app)
        assert client_anon.get(path, follow_redirects=False).status_code == 401

        # User A consumes link -> 302 + cookie -> 200 on /services/resume-architect
        acc = client.get(path, follow_redirects=False)
        assert acc.status_code == 302
        assert client.get("/services/resume-architect").status_code == 200

        # Replay of same encrypted link fails -> 403
        assert client.get(path, follow_redirects=False).status_code == 403

        # API checks
        users_res = client.get("/api/users")
        assert users_res.status_code == 200 and len(users_res.json()["users"]) == 1
        assert client.get(f"/api/user/{user_a}/limits").status_code == 200
        assert client.get(f"/api/user/{user_b}/limits").status_code == 403

        dl_res = client.post("/api/download/log", json={"export_format": "pdf", "template_name": "modern"})
        assert dl_res.status_code == 200
        limits_after = client.get(f"/api/user/{user_a}/limits").json()
        assert limits_after["usage"]["daily_downloads"] == 1

        print("ALL E2E SECURITY & DB TESTS PASSED!")
    finally:
        conn.rollback()
        with conn.cursor() as cur:
            cur.execute("DELETE FROM public.subscription_payments WHERE subscription_id IN (SELECT id FROM public.subscriptions WHERE user_id IN (%s, %s))", (user_a, user_b))
            cur.execute("DELETE FROM public.subscriptions WHERE user_id IN (%s, %s)", (user_a, user_b))
            cur.execute("DELETE FROM public.order_items WHERE order_id = %s", (order_id,))
            cur.execute("DELETE FROM public.orders WHERE user_id IN (%s, %s)", (user_a, user_b))
            cur.execute("DELETE FROM public.users WHERE id IN (%s, %s)", (user_a, user_b))
        conn.commit()
        conn.close()


if __name__ == "__main__":
    run_e2e_checks()
