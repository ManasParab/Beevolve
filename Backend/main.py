"""Beevolve FastAPI entry point backed directly by PostgreSQL and HttpOnly cookies."""

import os
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
import _pg_bootstrap  # noqa: F401
import psycopg

from config import settings
from database import get_db
from routes.auth import router as auth_router
from routes.notifications import router as notifications_router
from routes.payments import router as payments_router
from routes.resume_architect import router as resume_architect_router
from routes.services import router as services_router
from routes.subscriptions import router as subscriptions_router
from routes.webhooks import router as webhooks_router

REQUIRED_TABLES = (
    "users",
    "mst_coupon",
    "mst_product",
    "mst_plan",
    "orders",
    "order_items",
    "subscriptions",
    "subscription_payments",
    "notifications",
    "otp_verifications",
    "refresh_tokens",
    "user_activity_log",
    "oauth_accounts",
    "webhook_events",
)

app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    docs_url="/docs" if settings.enable_api_docs else None,
    redoc_url="/redoc" if settings.enable_api_docs else None,
    openapi_url="/openapi.json" if settings.enable_api_docs else None,
)

origins = [
    "http://127.0.0.1:5500",
    "http://localhost:5500",
    "http://127.0.0.1:8000",
    "http://localhost:8000",
]
for configured_url in (settings.frontend_url, settings.backend_url):
    parsed_url = urlparse(configured_url)
    if parsed_url.scheme and parsed_url.netloc:
        configured_origin = f"{parsed_url.scheme}://{parsed_url.netloc}"
        if configured_origin not in origins:
            origins.append(configured_origin)
for extra_origin in os.getenv("CORS_ORIGINS", "").split(","):
    cleaned_origin = extra_origin.strip().rstrip("/")
    if cleaned_origin and cleaned_origin not in origins:
        origins.append(cleaned_origin)

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization"],
)


@app.middleware("http")
async def security_and_origin_guard(request: Request, call_next):
    """Enforce origin checks on cookie mutations and attach security headers."""
    if (
        request.method in {"POST", "PUT", "PATCH", "DELETE"}
        and not request.url.path.startswith("/api/webhooks")
    ):
        origin = request.headers.get("origin")
        if origin and origin.rstrip("/") not in origins:
            return JSONResponse(status_code=403, content={"detail": "Forbidden origin."})
        if not origin:
            referer = request.headers.get("referer")
            if referer:
                parsed_ref = urlparse(referer)
                ref_origin = f"{parsed_ref.scheme}://{parsed_ref.netloc}"
                if ref_origin not in origins:
                    return JSONResponse(status_code=403, content={"detail": "Forbidden referer."})

    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault("X-Permitted-Cross-Domain-Policies", "none")
    if request.url.path.startswith(
        ("/api/auth", "/api/payments", "/api/subscriptions/me", "/api/services", "/api/user", "/services/")
    ):
        response.headers.setdefault("Cache-Control", "no-store")
    return response

app.include_router(auth_router)
app.include_router(payments_router)
app.include_router(notifications_router)
app.include_router(webhooks_router)
app.include_router(subscriptions_router)
app.include_router(services_router)
app.include_router(resume_architect_router)


@app.get("/")
def root():
    return {"message": "Beevolve API is running"}


@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.get("/api/health/db")
def health_db(conn: psycopg.Connection = Depends(get_db)):
    """Verify PostgreSQL connectivity and presence of required schema tables."""
    with conn.cursor() as cur:
        cur.execute("SELECT current_database() AS db_name")
        db_row = cur.fetchone()
        cur.execute(
            """
            SELECT tablename AS table_name
              FROM pg_catalog.pg_tables
             WHERE schemaname = 'public'
             ORDER BY tablename
            """
        )
        found = {
            row["table_name"]
            for row in cur.fetchall()
            if row["table_name"] in REQUIRED_TABLES
        }

    missing = [name for name in REQUIRED_TABLES if name not in found]
    return {
        "status": "ok" if not missing else "degraded",
        "database": "connected" if db_row else None,
        "tables_expected": len(REQUIRED_TABLES),
        "tables_found": len(found),
    }
