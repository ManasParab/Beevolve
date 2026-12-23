"""Resume Architect service routes mounted inside Beevolve FastAPI, backed by PostgreSQL."""

from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import sys
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import FileResponse, JSONResponse, Response
import psycopg

from database import get_db
from pdf_generator import generate_ats_pdf_bytes
from routes.auth import require_verified_email
from routes.services import (
    require_active_service,
    user_has_active_service,
    verify_service_grant_cookie,
)

# Allow importing ai_engine.py and index.html from in-repo or sibling resume-architect module
_IN_REPO_RESUME_DIR = Path(__file__).resolve().parents[2] / "resume-architect"
_SIBLING_RESUME_DIR = Path(__file__).resolve().parents[3] / "resume-architect"
RESUME_ARCHITECT_DIR = _IN_REPO_RESUME_DIR if _IN_REPO_RESUME_DIR.exists() else _SIBLING_RESUME_DIR
if str(RESUME_ARCHITECT_DIR) not in sys.path:
    sys.path.insert(0, str(RESUME_ARCHITECT_DIR))

from ai_engine import diagnose_resume, extract_structured_resume  # noqa: E402

router = APIRouter(tags=["Resume Architect"])
logger = logging.getLogger(__name__)

require_resume_architect = require_active_service("resume-architect")


@router.get("/services/resume-architect/logo.png")
def serve_resume_architect_logo():
    """Serve Beevolve brand logo for the Resume Architect UI."""
    logo_path = RESUME_ARCHITECT_DIR / "beevolve-logo.png"
    if not logo_path.exists():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Logo not found.")
    return FileResponse(logo_path, media_type="image/png")


@router.get("/services/resume-architect")
def serve_resume_architect_page(
    request: Request,
    user: dict = Depends(require_verified_email),
    conn: psycopg.Connection = Depends(get_db),
):
    """Serve Resume Architect UI only to logged-in subscribers with a valid encrypted launch grant."""
    user_id = str(user["id"])
    if not user_has_active_service(conn, user_id, "resume-architect"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="An active Resume Architect subscription is required.",
        )
    verify_service_grant_cookie(request, user_id, "resume-architect")

    index_path = RESUME_ARCHITECT_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Service UI not found.")
    return FileResponse(index_path)


@router.get("/api/users")
def get_authenticated_resume_user(
    user: dict = Depends(require_verified_email),
    conn: psycopg.Connection = Depends(get_db),
):
    """Return ONLY the currently authenticated user (never expose other users)."""
    user_id = str(user["id"])
    if not user_has_active_service(conn, user_id, "resume-architect"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="An active Resume Architect subscription is required.",
        )
    from config import settings
    return {
        "frontend_url": settings.frontend_url.rstrip("/"),
        "users": [
            {
                "id": user_id,
                "name": user.get("full_name") or user["email"],
                "email": user["email"],
            }
        ],
    }


def _fetch_plan_and_limits(conn: psycopg.Connection, user_id: str) -> dict | None:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT pr.name AS product_name,
                   pl.plan_interval,
                   COALESCE(l.daily_download_limit, -1) AS daily_download_limit,
                   COALESCE(l.monthly_download_limit, -1) AS monthly_download_limit,
                   COALESCE(l.allowed_formats, '["pdf","docx","txt"]'::jsonb) AS allowed_formats,
                   COALESCE(l.watermark_required, FALSE) AS watermark_required,
                   COALESCE(l.ai_audit_limit, 25) AS ai_audit_limit
              FROM public.subscriptions s
              JOIN public.mst_product pr ON pr.id = s.product_id
              JOIN public.mst_plan pl ON pl.id = s.plan_id
         LEFT JOIN public.resume_feature_limits l ON l.plan_id = pl.id
             WHERE s.user_id = %s
               AND pr.slug IN ('resume-architect', 'career-toolkit', 'beevolve-premium')
               AND s.subscription_status = 'active'
               AND s.status = 'active'
               AND (s.starts_at IS NULL OR s.starts_at <= NOW())
               AND (s.expires_at IS NULL OR s.expires_at > NOW())
             ORDER BY s.created_date DESC
             LIMIT 1
            """,
            (user_id,),
        )
        return cur.fetchone()


def _fetch_usage_counts(conn: psycopg.Connection, user_id: str) -> tuple[int, int]:
    now_utc = datetime.now(timezone.utc)
    day_start = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
    month_start = day_start.replace(day=1)

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT COUNT(*) AS cnt
              FROM public.resume_downloads
             WHERE user_id = %s
               AND status = 'completed'
               AND created_date >= %s
            """,
            (user_id, day_start),
        )
        daily_usage = int(cur.fetchone()["cnt"])

        cur.execute(
            """
            SELECT COUNT(*) AS cnt
              FROM public.resume_downloads
             WHERE user_id = %s
               AND status = 'completed'
               AND created_date >= %s
            """,
            (user_id, month_start),
        )
        monthly_usage = int(cur.fetchone()["cnt"])

    return daily_usage, monthly_usage


def _fetch_ai_credit_usage(conn: psycopg.Connection, user_id: str) -> int:
    """Count AI credits consumed by user_id today (UTC)."""
    day_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT COALESCE(SUM(credits_used), 0) AS used
              FROM public.resume_ai_usage
             WHERE user_id = %s
               AND status = 'completed'
               AND created_date >= %s
            """,
            (user_id, day_start),
        )
        row = cur.fetchone()
    return int(row["used"] or 0) if row else 0


def _ensure_ai_credits_available(conn: psycopg.Connection, user_id: str, credits: int = 1) -> tuple[int, int]:
    """Verify the user has enough AI credits before calling the LLM."""
    plan_info = _fetch_plan_and_limits(conn, user_id)
    if not plan_info:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No active subscription.")
    ai_limit = int(plan_info.get("ai_audit_limit") or 25)
    ai_used = _fetch_ai_credit_usage(conn, user_id)
    if ai_limit != -1 and ai_used + credits > ai_limit:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Daily AI credit limit ({ai_limit}) reached. Exports remain unlimited.",
        )
    return ai_used, ai_limit


def _consume_ai_credit(
    conn: psycopg.Connection,
    user_id: str,
    action_type: str,
    model: str | None = None,
    credits: int = 1,
) -> dict:
    """Enforce the user's AI credit quota and deduct 1 credit for an AI operation."""
    ai_used, ai_limit = _ensure_ai_credits_available(conn, user_id, credits)

    usage_id = str(uuid.uuid4())
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO public.resume_ai_usage
              (id, user_id, action_type, credits_used, model, status)
            VALUES (%s, %s, %s, %s, %s, 'completed')
            """,
            (usage_id, user_id, action_type, credits, model),
        )
    conn.commit()
    new_used = ai_used + credits
    return {
        "used": new_used,
        "limit": ai_limit,
        "remaining": -1 if ai_limit == -1 else max(0, ai_limit - new_used),
    }


@router.get("/api/user/{requested_user_id}/limits")
def get_user_limits(
    requested_user_id: str,
    user_id: str = Depends(require_resume_architect),
    conn: psycopg.Connection = Depends(get_db),
):
    """Return PostgreSQL plan limits and usage strictly for the authenticated user."""
    if requested_user_id != user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot access another user's subscription limits.",
        )

    plan_info = _fetch_plan_and_limits(conn, user_id)
    if not plan_info:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No active subscription.")

    daily_usage, monthly_usage = _fetch_usage_counts(conn, user_id)
    ai_used = _fetch_ai_credit_usage(conn, user_id)
    ai_limit = int(plan_info["ai_audit_limit"])
    allowed_formats = plan_info["allowed_formats"]
    if isinstance(allowed_formats, str):
        import json
        allowed_formats = json.loads(allowed_formats)

    return {
        "plan_name": f"{plan_info['product_name']} ({plan_info['plan_interval']})",
        "limits": {
            "daily_download_limit": -1,
            "monthly_download_limit": -1,
            "allowed_formats": allowed_formats,
            "watermark_required": bool(plan_info["watermark_required"]),
            "ai_audit_limit": ai_limit,
            "daily_ai_credit_limit": ai_limit,
        },
        "usage": {
            "daily_downloads": daily_usage,
            "monthly_downloads": monthly_usage,
            "daily_ai_credits_used": ai_used,
            "daily_ai_credits_remaining": -1 if ai_limit == -1 else max(0, ai_limit - ai_used),
        },
    }


@router.post("/api/download/log")
async def log_download(
    request: Request,
    user_id: str = Depends(require_resume_architect),
    conn: psycopg.Connection = Depends(get_db),
):
    """Log a resume export in PostgreSQL after checking the authenticated user's plan limits."""
    payload = await request.json()
    export_format = str(payload.get("export_format") or "").strip().lower()
    template_name = payload.get("template_name")

    plan_info = _fetch_plan_and_limits(conn, user_id)
    if not plan_info:
        return JSONResponse(status_code=403, content={"error": "No active subscription"})

    allowed_formats = plan_info["allowed_formats"]
    if isinstance(allowed_formats, str):
        import json
        allowed_formats = json.loads(allowed_formats)

    if export_format not in allowed_formats:
        return JSONResponse(
            status_code=403,
            content={"error": f"Format {export_format.upper()} not allowed on your plan."},
        )

    dl_id = str(uuid.uuid4())
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO public.resume_downloads
              (id, user_id, resume_id, export_format, template_name, status)
            VALUES (%s, %s, NULL, %s, %s, 'completed')
            """,
            (dl_id, user_id, export_format, template_name),
        )
    conn.commit()
    return {"status": "success", "download_id": dl_id}


@router.post("/api/export/pdf")
async def export_ats_pdf(
    request: Request,
    user_id: str = Depends(require_resume_architect),
    conn: psycopg.Connection = Depends(get_db),
):
    """Generate and stream a true selectable-text, ATS-parseable vector PDF."""
    payload = await request.json()
    template_name = str(payload.get("template_name") or "classic_harvard").strip()

    plan_info = _fetch_plan_and_limits(conn, user_id)
    if not plan_info:
        return JSONResponse(status_code=403, content={"error": "No active subscription"})

    allowed_formats = plan_info["allowed_formats"]
    if isinstance(allowed_formats, str):
        import json
        allowed_formats = json.loads(allowed_formats)
    if "pdf" not in allowed_formats:
        return JSONResponse(status_code=403, content={"error": "Format PDF not allowed on your plan."})

    pdf_bytes = generate_ats_pdf_bytes(
        structured_resume=payload.get("structured_resume"),
        plain_text=str(payload.get("plain_text") or ""),
        template_name=template_name,
        font_family=str(payload.get("font_family") or "Inter, sans-serif"),
        font_size=str(payload.get("font_size") or "standard"),
        margin_density=str(payload.get("margin_density") or "standard"),
        page_fit_mode=str(payload.get("page_fit_mode") or "auto"),
        photo_data_uri=payload.get("photo_data_uri"),
    )

    dl_id = str(uuid.uuid4())
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO public.resume_downloads
              (id, user_id, resume_id, export_format, template_name, status)
            VALUES (%s, %s, NULL, 'pdf', %s, 'completed')
            """,
            (dl_id, user_id, template_name),
        )
    conn.commit()

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": 'attachment; filename="Resume_ATS.pdf"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/api/extract-resume")
async def extract_resume_endpoint(
    request: Request,
    user_id: str = Depends(require_resume_architect),
    conn: psycopg.Connection = Depends(get_db),
):
    """Extract structured resume data (protected by active subscription; consumes 1 AI credit)."""
    body = await request.body()
    if len(body) > 25 * 1024 * 1024:
        return JSONResponse(status_code=413, content={"status": "error", "raw": "Request entity too large."})
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"status": "error", "raw": "Invalid JSON body."})

    raw_text = str(payload.get("rawText", "")).strip()
    if not raw_text:
        return JSONResponse(status_code=400, content={"status": "error", "raw": "No resume text provided."})

    server_key = os.environ.get("GEMINI_API_KEY")
    file_name = payload.get("fileName", "")
    model = payload.get("model") or os.environ.get("GEMINI_MODEL") or "gemini-3.5-flash-lite"

    try:
        _ensure_ai_credits_available(conn, user_id)
        try:
            ext_res = await extract_structured_resume(raw_text, file_name, server_key, model, return_meta=True)
        except TypeError:
            ext_res = await extract_structured_resume(raw_text, file_name, server_key, model)
        if isinstance(ext_res, tuple):
            structured_data, ai_succeeded = ext_res
        else:
            structured_data, ai_succeeded = ext_res, bool(ext_res)

        resp_body = {"status": "success", "data": structured_data}
        if ai_succeeded and isinstance(structured_data, dict) and structured_data:
            resp_body["ai_credits"] = _consume_ai_credit(conn, user_id, "extract_resume", model=model)
        return JSONResponse(content=resp_body)
    except HTTPException:
        raise
    except Exception:
        logger.exception("Resume extraction failed")
        return JSONResponse(
            status_code=500,
            content={"status": "error", "raw": "An internal error occurred while extracting your resume."},
        )


@router.post("/api/diagnose")
async def diagnose_endpoint(
    request: Request,
    user_id: str = Depends(require_resume_architect),
    conn: psycopg.Connection = Depends(get_db),
):
    """Run AI resume diagnosis (protected by active subscription; consumes 1 AI credit)."""
    body = await request.body()
    if len(body) > 25 * 1024 * 1024:
        return JSONResponse(status_code=413, content={"status": "error", "raw": "Request entity too large."})
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"status": "error", "raw": "Invalid JSON body."})

    server_key = os.environ.get("GEMINI_API_KEY")
    model = payload.get("model") or os.environ.get("GEMINI_MODEL") or "gemini-3.5-flash-lite"

    try:
        _ensure_ai_credits_available(conn, user_id)
        result = await diagnose_resume(payload, server_key)
        ai_produced_output = (
            isinstance(result, dict)
            and result.get("status") == "success"
            and not result.get("parseWarning")
        )
        if ai_produced_output:
            result["ai_credits"] = _consume_ai_credit(conn, user_id, "diagnose", model=model)
        return JSONResponse(content=result)
    except HTTPException:
        raise
    except Exception:
        logger.exception("Resume diagnosis failed")
        return JSONResponse(
            status_code=500,
            content={"status": "error", "raw": "An internal error occurred while diagnosing your resume."},
        )
