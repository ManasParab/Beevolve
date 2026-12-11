"""End-to-end tests for Beevolve logo endpoint, 25 AI credits rewiring, chronological sorting, and abstract sections."""

import sys
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
RESUME_DIR = BACKEND_DIR.parent / "resume-architect"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if str(RESUME_DIR) not in sys.path:
    sys.path.append(str(RESUME_DIR))

from ai_engine import (  # noqa: E402
    deterministic_extract_structured_resume,
    sanitize_extracted_resume,
    structured_to_plain_text,
)
from config import settings  # noqa: E402
from database import open_connection  # noqa: E402
from main import app  # noqa: E402
from pdf_generator import generate_ats_pdf_bytes  # noqa: E402
from routes import resume_architect as ra_routes  # noqa: E402
from security import create_access_token  # noqa: E402


def test_chronological_sorting_and_abstract_sections():
    """Verify reverse-chronological sorting, QoL bullet normalization, abstract sections, and PDF generation."""
    jumbled = {
        "personalInfo": {"fullName": "Test Candidate", "email": "test@example.com"},
        "workExperience": [
            {"company": "Old Co", "role": "Junior", "dates": "Aug 2021 - May 2022", "bullets": ["• built reports"]},
            {"company": "Current Co", "role": "Senior", "dates": "Jul 2025 - present", "bullets": ["- led team"]},
            {"company": "Mid Co", "role": "Engineer", "dates": "Jun 2023 - Dec 2024", "bullets": ["automated ETL"]},
        ],
        "education": [
            {"institution": "Old Polytechnic", "degree": "Diploma", "dates": "2018 - 2021"},
            {"institution": "State University", "degree": "B.E.", "dates": "2022 - 2026 (Pursuing)"},
        ],
        "customSections": [
            {
                "title": "Appreciation",
                "entries": [{"title": "VP Engineering Commendation", "subtitle": "Beevolve", "dates": "2025", "bullets": ["Recognized for 99.9% uptime."]}],
            },
            {
                "title": "Endorsements",
                "entries": [{"title": "Tech Lead Endorsement", "subtitle": "John Doe", "bullets": ["Strong backend architecture skills."]}],
            },
        ],
    }
    cleaned = sanitize_extracted_resume(jumbled)
    assert [w["company"] for w in cleaned["workExperience"]] == ["Current Co", "Mid Co", "Old Co"]
    assert cleaned["workExperience"][0]["bullets"] == ["Led team"]
    assert cleaned["workExperience"][0]["dates"] == "Jul 2025 – Present"
    assert [e["institution"] for e in cleaned["education"]] == ["State University", "Old Polytechnic"]

    raw_text = """
Test Candidate
test@example.com

EXPERIENCE
Old Co | Intern | Jan 2022 - Dec 2022
- Built scripts
Current Co | Engineer | Feb 2025 - Present
- Designed APIs

AWARDS & HONORS
- Best Innovator Award 2025

APPRECIATION
- Client Excellence Letter - Q4 2024

ENDORSEMENTS
- Recommended by Principal Architect for distributed systems
"""
    det = deterministic_extract_structured_resume(raw_text)
    assert [w["company"] for w in det["workExperience"]] == ["Current Co", "Old Co"]
    titles = [s["title"] for s in det["customSections"]]
    assert "Awards & Honors" in titles
    assert "Appreciation" in titles
    assert "Endorsements" in titles

    plain = structured_to_plain_text(det)
    assert "AWARDS & HONORS" in plain and "APPRECIATION" in plain and "ENDORSEMENTS" in plain

    pdf_bytes = generate_ats_pdf_bytes(structured_resume=cleaned, plain_text=plain)
    assert pdf_bytes.startswith(b"%PDF-")


def test_logo_and_ai_credits_rewire_real_pg():
    """Verify logo endpoint, 25 AI credits deduction, 429 on exhaustion, and unlimited exports against real PG."""
    if "postgres:test@" in settings.database_url:
        import pytest
        pytest.skip("Requires real local PostgreSQL DATABASE_URL")

    client = TestClient(app)
    logo_res = client.get("/services/resume-architect/logo.png")
    assert logo_res.status_code == 200 and logo_res.headers.get("content-type", "").startswith("image/png")

    conn = open_connection()
    user_id = str(uuid.uuid4())
    order_id = str(uuid.uuid4())
    sub_id = str(uuid.uuid4())

    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.users (id, email, full_name, email_verified, account_status, status)
                VALUES (%s, %s, 'AI Credit Tester', TRUE, 'active', 'active')
                """,
                (user_id, f"aicred_{user_id[:8]}@test.local"),
            )
            cur.execute(
                """
                SELECT pl.id AS plan_id, pr.id AS product_id, pl.amount, pl.currency
                  FROM public.mst_plan pl
                  JOIN public.mst_product pr ON pr.id = pl.product_id
                 WHERE pr.slug = 'resume-architect'
                 LIMIT 1
                """
            )
            plan = cur.fetchone()
            cur.execute(
                """
                INSERT INTO public.orders (id, user_id, payment_mode, payment_provider, amount, currency, order_status, payment_status)
                VALUES (%s, %s, 'e-mandate', 'razorpay', %s, %s, 'placed', 'credited')
                """,
                (order_id, user_id, plan["amount"], plan["currency"]),
            )
            cur.execute(
                """
                INSERT INTO public.subscriptions
                  (id, user_id, product_id, plan_id, order_id, subscription_status, starts_at, expires_at, auto_renew, status)
                VALUES (%s, %s, %s, %s, %s, 'active', NOW() - INTERVAL '1 hour', NOW() + INTERVAL '30 days', FALSE, 'active')
                """,
                (sub_id, user_id, plan["product_id"], plan["plan_id"], order_id),
            )
        conn.commit()

        jwt_token, _ = create_access_token(user_id, f"aicred_{user_id[:8]}@test.local")
        client.cookies.set("beevolve_access", jwt_token)

        lim0 = client.get(f"/api/user/{user_id}/limits")
        assert lim0.status_code == 200
        j0 = lim0.json()
        assert j0["limits"]["daily_ai_credit_limit"] == 25
        assert j0["limits"]["daily_download_limit"] == -1
        assert j0["usage"]["daily_ai_credits_remaining"] == 25

        with patch.object(ra_routes, "extract_structured_resume", new=AsyncMock(return_value={"personalInfo": {"fullName": "A"}})):
            r_ext = client.post("/api/extract-resume", json={"rawText": "Valid resume text with more than 40 characters for extraction."})
            assert r_ext.status_code == 200
            assert r_ext.json()["ai_credits"] == {"used": 1, "limit": 25, "remaining": 24}

        with patch.object(ra_routes, "diagnose_resume", new=AsyncMock(return_value={"status": "success", "score": 90})):
            r_diag = client.post("/api/diagnose", json={"resumeText": "Sample resume", "model": "gemini-3.5-flash-lite"})
            assert r_diag.status_code == 200
            assert r_diag.json()["ai_credits"] == {"used": 2, "limit": 25, "remaining": 23}

        # Error or fallback MUST NOT consume any AI credits
        with patch.object(ra_routes, "diagnose_resume", new=AsyncMock(side_effect=ValueError("Gemini unavailable"))):
            r_err = client.post("/api/diagnose", json={"resumeText": "Sample resume", "model": "gemini-3.5-flash-lite"})
            assert r_err.status_code == 500

        with patch.object(ra_routes, "diagnose_resume", new=AsyncMock(return_value={"status": "success", "parseWarning": True})):
            r_pw = client.post("/api/diagnose", json={"resumeText": "Sample resume", "model": "gemini-3.5-flash-lite"})
            assert r_pw.status_code == 200 and "ai_credits" not in r_pw.json()

        with patch.object(ra_routes, "extract_structured_resume", new=AsyncMock(return_value=({"personalInfo": {"fullName": "Det"}}, False))):
            r_det = client.post("/api/extract-resume", json={"rawText": "Valid resume text with more than 40 characters for deterministic fallback."})
            assert r_det.status_code == 200 and "ai_credits" not in r_det.json()

        lim_after_errors = client.get(f"/api/user/{user_id}/limits").json()
        assert lim_after_errors["usage"]["daily_ai_credits_used"] == 2
        assert lim_after_errors["usage"]["daily_ai_credits_remaining"] == 23

        # Exports must remain unlimited even past 25 downloads and must not consume AI credits
        for _ in range(26):
            dl = client.post("/api/download/log", json={"export_format": "pdf", "template_name": "classic_harvard"})
            assert dl.status_code == 200

        lim_after_dl = client.get(f"/api/user/{user_id}/limits").json()
        assert lim_after_dl["usage"]["daily_ai_credits_used"] == 2
        assert lim_after_dl["usage"]["daily_ai_credits_remaining"] == 23

        # Exhaust remaining 23 AI credits and confirm 26th AI call returns 429
        with conn.cursor() as cur:
            for _ in range(23):
                cur.execute(
                    "INSERT INTO public.resume_ai_usage (id, user_id, action_type, credits_used, status) VALUES (%s, %s, 'diagnose', 1, 'completed')",
                    (str(uuid.uuid4()), user_id),
                )
        conn.commit()

        with patch.object(ra_routes, "diagnose_resume", new=AsyncMock(return_value={"status": "success"})):
            r_blocked = client.post("/api/diagnose", json={"resumeText": "Sample resume"})
            assert r_blocked.status_code == 429
    finally:
        conn.rollback()
        with conn.cursor() as cur:
            cur.execute("DELETE FROM public.resume_ai_usage WHERE user_id = %s", (user_id,))
            cur.execute("DELETE FROM public.resume_downloads WHERE user_id = %s", (user_id,))
            cur.execute("DELETE FROM public.subscriptions WHERE user_id = %s", (user_id,))
            cur.execute("DELETE FROM public.orders WHERE user_id = %s", (user_id,))
            cur.execute("DELETE FROM public.users WHERE id = %s", (user_id,))
        conn.commit()
        conn.close()
