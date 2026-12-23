"""Encrypted one-time service launch URLs and strict subscription access guards."""

from datetime import datetime, timedelta, timezone
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse
import psycopg

from config import settings
from database import get_db
from routes.auth import get_current_user, require_verified_email
from security import (
    TokenError,
    _decode_jwt,
    _encode_jwt,
    decrypt_service_launch_token,
    encrypt_service_launch_token,
)

router = APIRouter(prefix="/api/services", tags=["Services"])

SERVICE_ENTITLEMENTS: dict[str, tuple[str, ...]] = {
    "resume-architect": ("resume-architect", "career-toolkit", "beevolve-premium"),
}

SERVICE_GRANT_COOKIE = "beevolve_svc_grant"


def user_has_active_service(
    conn: psycopg.Connection,
    user_id: str,
    service_slug: str,
) -> dict | None:
    """Return active subscription + plan row if user has an active entitlement for service_slug."""
    allowed_slugs = SERVICE_ENTITLEMENTS.get(service_slug, (service_slug,))
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT s.id AS subscription_id,
                   s.plan_id,
                   s.product_id,
                   s.starts_at,
                   s.expires_at,
                   pr.slug AS product_slug,
                   pr.name AS product_name,
                   pl.plan_interval,
                   pl.duration_days
              FROM public.subscriptions s
              JOIN public.mst_product pr ON pr.id = s.product_id
              JOIN public.mst_plan pl ON pl.id = s.plan_id
             WHERE s.user_id = %s
               AND pr.slug = ANY(%s)
               AND s.subscription_status = 'active'
               AND s.status = 'active'
               AND (s.starts_at IS NULL OR s.starts_at <= NOW())
               AND (s.expires_at IS NULL OR s.expires_at > NOW())
             ORDER BY s.created_date DESC
             LIMIT 1
            """,
            (user_id, list(allowed_slugs)),
        )
        return cur.fetchone()


def require_active_service(service_slug: str):
    """FastAPI dependency enforcing authenticated user + active PostgreSQL subscription."""

    def _dependency(
        user: dict = Depends(get_current_user),
        conn: psycopg.Connection = Depends(get_db),
    ) -> str:
        user = require_verified_email(user)
        user_id = str(user["id"])
        sub = user_has_active_service(conn, user_id, service_slug)
        if not sub:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="An active paid subscription is required to access this service.",
            )
        return user_id

    return _dependency


def verify_service_grant_cookie(request: Request, user_id: str, service_slug: str) -> None:
    """Verify the HttpOnly service-grant cookie issued by /api/services/access/{token}."""
    raw_cookie = request.cookies.get(SERVICE_GRANT_COOKIE)
    if not raw_cookie:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Direct URL access is blocked. Launch this service from your Beevolve dashboard.",
        )
    try:
        payload = _decode_jwt(raw_cookie, settings.jwt_secret_key, "service_grant")
    except TokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Service session expired. Please launch again from your Beevolve dashboard.",
        ) from exc

    if payload.get("sub") != user_id or payload.get("svc") != service_slug:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Service session does not match the logged-in user.",
        )


@router.post("/{service_slug}/launch")
def create_service_launch_link(
    service_slug: str,
    user: dict = Depends(require_verified_email),
    conn: psycopg.Connection = Depends(get_db),
):
    """Issue a short-lived, single-use, user-bound encrypted launch URL for an entitled user."""
    user_id = str(user["id"])
    if service_slug not in SERVICE_ENTITLEMENTS:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unknown service.")

    sub = user_has_active_service(conn, user_id, service_slug)
    if not sub:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Please purchase this service before launching it.",
        )

    jti = str(uuid.uuid4())
    expires_at = datetime.now(timezone.utc) + timedelta(seconds=120)

    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO public.service_launch_tokens (jti, user_id, service_slug, expires_at)
            VALUES (%s, %s, %s, %s)
            """,
            (jti, user_id, service_slug, expires_at),
        )
    conn.commit()

    encrypted_token = encrypt_service_launch_token(
        {
            "jti": jti,
            "uid": user_id,
            "svc": service_slug,
        }
    )

    return {
        "launch_url": f"{settings.backend_url}/api/services/access/{encrypted_token}",
        "expires_in_seconds": 120,
    }


@router.get("/access/{encrypted_token}")
def consume_service_launch_link(
    encrypted_token: str,
    user: dict = Depends(require_verified_email),
    conn: psycopg.Connection = Depends(get_db),
):
    """Decrypt, verify user binding, consume one-time JTI, set HttpOnly service grant, and redirect."""
    user_id = str(user["id"])
    try:
        payload = decrypt_service_launch_token(encrypted_token, ttl_seconds=120)
    except TokenError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc

    service_slug = str(payload["svc"])
    if payload.get("uid") != user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This encrypted link belongs to a different account.",
        )

    if service_slug not in SERVICE_ENTITLEMENTS:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unknown service.")

    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE public.service_launch_tokens
               SET used_at = NOW()
             WHERE jti = %s
               AND user_id = %s
               AND service_slug = %s
               AND used_at IS NULL
               AND expires_at > NOW()
         RETURNING jti
            """,
            (payload["jti"], user_id, service_slug),
        )
        consumed = cur.fetchone()
    conn.commit()

    if not consumed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This encrypted service link has already been used or has expired.",
        )

    sub = user_has_active_service(conn, user_id, service_slug)
    if not sub:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Your subscription is no longer active.",
        )

    grant_token, max_age = _encode_jwt(
        {"sub": user_id, "svc": service_slug, "type": "service_grant"},
        settings.jwt_secret_key,
        timedelta(minutes=30),
    )

    response = RedirectResponse(url=f"/services/{service_slug}", status_code=status.HTTP_302_FOUND)
    response.set_cookie(
        SERVICE_GRANT_COOKIE,
        grant_token,
        max_age=max_age,
        httponly=True,
        secure=settings.cookie_secure,
        samesite=settings.cookie_samesite,
        path="/",
    )
    return response
