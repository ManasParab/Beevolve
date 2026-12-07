# Beevolve + Resume Architect Integration Guide (Approach 1: Unified FastAPI)

## Overview
This document describes the end-to-end integration of the cloned **Beevolve** authentication, subscription, and Razorpay payment module (`C:\Users\manas\Desktop\Beevolve-Platform\auth-subscriptions`) with **Resume Architect** (`C:\Users\manas\Desktop\Beevolve-Platform\resume-architect`), unified on a single FastAPI application (`http://127.0.0.1:8000`) and a single local PostgreSQL 19 database (`beevolve_auth`).

---

## 1. Architecture Summary (Approach 1)

```
Browser (Frontend :5500 & Service UI :8000)
  │
  ├── 1. Login / Register / OAuth  ──► Beevolve FastAPI (:8000) ──► Sets HttpOnly JWT cookies
  │                                                                   (beevolve_access, beevolve_refresh)
  ├── 2. Purchase "Resume Architect" ► /api/payments/create-order & /verify (Razorpay)
  │                                    └─► PostgreSQL: orders, order_items, subscriptions (active)
  │
  ├── 3. Dashboard (/api/subscriptions/me)
  │      └─► Shows active "Resume Architect" card + "Launch Resume Architect ->" button
  │
  ├── 4. Encrypted Launch Flow
  │      ├─► POST /api/services/resume-architect/launch
  │      │      └─► Generates 120s-TTL, single-use JTI in service_launch_tokens
  │      │      └─► Returns Fernet-encrypted URL: /api/services/access/<opaque_token>
  │      └─► GET /api/services/access/<opaque_token>
  │             └─► Verifies HttpOnly cookie uid == token uid
  │             └─► Atomically consumes JTI (prevents link copying/replay)
  │             └─► Verifies active PostgreSQL subscription
  │             └─► Sets HttpOnly service grant cookie (beevolve_svc_grant)
  │             └─► 302 Redirect -> /services/resume-architect
  │
  └── 5. Protected Resume Architect UI & APIs (:8000)
         ├─► GET  /services/resume-architect
         ├─► GET  /api/users (returns ONLY authenticated user)
         ├─► GET  /api/user/{user_id}/limits (enforces user_id == JWT sub)
         ├─► POST /api/download/log (logs to public.resume_downloads)
         ├─► POST /api/extract-resume (uses server-side OPENROUTER_API_KEY)
         └─► POST /api/diagnose (uses server-side OPENROUTER_API_KEY)
```

---

## 2. Database Migration (SQLite Replaced by PostgreSQL `beevolve_auth`)

The legacy SQLite database (`resume_maker.db`) is no longer used by the integrated platform. All Resume Architect tables and product seeds live in PostgreSQL `beevolve_auth` via:
- `Beevolve/database/02_beevolve_postgres_standalone.sql` (14 core Beevolve tables)
- `Beevolve/database/04_resume_architect_pg.sql` (Resume Architect migration)

### Added Product, Plan & Tables in `04_resume_architect_pg.sql`
| Object | Purpose |
|---|---|
| `public.mst_product` (`slug='resume-architect'`) | Purchasable Resume Architect service |
| `public.mst_plan` (`monthly`, `30` days, `100` paise / `INR`) | Active pricing plan for Razorpay checkout |
| `public.resume_feature_limits` | Per-plan daily/monthly download limits, allowed formats (`["pdf","docx","txt"]`), watermark & AI audit limits |
| `public.resumes` | User-owned saved resume records (`user_id` FK -> `public.users`) |
| `public.resume_downloads` | Export audit log (`user_id` FK -> `public.users`, `resume_id` FK -> `public.resumes`) |
| `public.service_launch_tokens` | Single-use, short-lived `jti` registry for encrypted launch URLs |

---

## 3. Files Added & Modified

### Backend (`auth-subscriptions/Backend/`)
- **`auth-subscriptions/Backend/.env`**: Configured local PostgreSQL 19 `DATABASE_URL`, Razorpay, SMTP, Google OAuth, JWT secrets, `OPENROUTER_API_KEY`, and `SERVICE_LAUNCH_SECRET`.
- **`auth-subscriptions/Backend/security.py`**: Added `encrypt_service_launch_token()` and `decrypt_service_launch_token()` using `cryptography.fernet.Fernet`.
- **`auth-subscriptions/Backend/routes/services.py`**: Added `require_active_service`, `POST /api/services/{service_slug}/launch`, and `GET /api/services/access/{encrypted_token}`.
- **`auth-subscriptions/Backend/routes/resume_architect.py`**: Mounted `/services/resume-architect`, `/api/users`, `/api/user/{user_id}/limits`, `/api/download/log`, `/api/extract-resume`, and `/api/diagnose` directly on PostgreSQL with strict auth + subscription guards.
- **`auth-subscriptions/Backend/routes/auth.py`**: Updated `clear_session_cookies` to also clear `beevolve_svc_grant` on logout.
- **`auth-subscriptions/Backend/main.py`**: Included `services_router` and `resume_architect_router`, added `http://127.0.0.1:8000` / `http://localhost:8000` to CORS/origin allowlist, and extended `Cache-Control: no-store`.
- **`auth-subscriptions/Backend/tests/test_resume_integration.py`**: Automated end-to-end test suite verifying auth, PostgreSQL subscriptions, encrypted launch URLs, anti-replay, IDOR protection, and download logging.

### Frontend (`auth-subscriptions/Frontend/` & `resume-architect/index.html`)
- **`auth-subscriptions/Frontend/subscriptions.html`**: Added **Resume Architect** service card wired to `/api/subscriptions/plans` and Razorpay checkout.
- **`auth-subscriptions/Frontend/dashboard.html`**: Added **Launch Resume Architect ->** button for active subscribers calling `POST /api/services/resume-architect/launch`.
- **`resume-architect/index.html`**: Updated `/api/users`, `/api/user/.../limits`, and `/api/extract-resume` fetch calls to include `credentials: 'include'`, locked the user selector to the authenticated user, and removed legacy client-side API key storage.

---

## 4. Running & Verifying Locally

1. **PostgreSQL 19 Service:** Running on `localhost:5432`, database `beevolve_auth`.
2. **Backend (Unified FastAPI):**
   ```powershell
   cd "C:\Users\manas\Desktop\Beevolve-Platform\auth-subscriptions\Backend"
   .\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000
   ```
   Health check: `http://127.0.0.1:8000/api/health/db`
3. **Frontend Static Server:**
   ```powershell
   cd "C:\Users\manas\Desktop\Beevolve-Platform\auth-subscriptions"
   python -m http.server 5500 --bind 127.0.0.1
   ```
   Open: `http://127.0.0.1:5500/Frontend/index.html`
4. **Automated E2E Test:**
   ```powershell
   cd "C:\Users\manas\Desktop\Beevolve-Platform\auth-subscriptions\Backend"
   $env:PYTHONPATH="."
   .\.venv\Scripts\python.exe tests\test_resume_integration.py
   ```
