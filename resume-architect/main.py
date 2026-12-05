import os
import sys

from dotenv import load_dotenv
load_dotenv()

import psutil
import time
from fastapi import FastAPI, Request, Response, HTTPException, APIRouter
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
import httpx
from ai_engine import diagnose_resume, extract_structured_resume
from starlette.middleware.base import BaseHTTPMiddleware

import sqlite3
import json
import uuid
from datetime import datetime, timedelta
from database import get_db, init_db

# Initialize DB on startup
init_db()

app = FastAPI()

class CustomCORSMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if request.method == "OPTIONS":
            response = Response(status_code=204)
        else:
            response = await call_next(request)
            
        response.headers["Access-Control-Allow-Origin"] = "*"
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS, PUT, DELETE"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization, X-Requested-With, x-target-webhook, x-openrouter-key"
        response.headers["Access-Control-Allow-Private-Network"] = "true"
        return response

app.add_middleware(CustomCORSMiddleware)

api_router = APIRouter()

start_time = time.time()

@api_router.get("/health")
async def health_check():
    process = psutil.Process(os.getpid())
    memory_info = process.memory_info()
    return JSONResponse(content={
        "status": "healthy",
        "engine": "Beevolve Direct Server Architecture",
        "pythonVersion": sys.version,
        "uptimeSeconds": int(time.time() - start_time),
        "memoryRssMb": int(memory_info.rss / (1024 * 1024)),
        "hasServerApiKey": bool(os.environ.get("OPENROUTER_API_KEY"))
    })

@api_router.post("/extract-resume")
async def extract_resume_endpoint(request: Request):
    body = await request.body()
    if len(body) > 25 * 1024 * 1024:
        return JSONResponse(status_code=413, content={"status": "error", "raw": "Request entity too large."})
        
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"status": "error", "raw": "Invalid JSON body."})
        
    raw_text = payload.get("rawText", "").strip()
    if not raw_text:
        return JSONResponse(status_code=400, content={"status": "error", "raw": "No resume text provided."})
        
    header_key = request.headers.get("x-openrouter-key")
    if not header_key and request.headers.get("authorization"):
        auth_header = request.headers.get("authorization")
        if auth_header.lower().startswith("bearer "):
            header_key = auth_header[7:]
            
    server_key = payload.get("apiKey", "").strip() or header_key or os.environ.get("OPENROUTER_API_KEY")
    file_name = payload.get("fileName", "")
    model = payload.get("model") or os.environ.get("OPENROUTER_MODEL") or "google/gemini-2.5-flash"
    
    try:
        structured_data = await extract_structured_resume(raw_text, file_name, server_key, model)
        return JSONResponse(content={"status": "success", "data": structured_data})
    except Exception as e:
        print(f"Direct Server /api/extract-resume Error: {str(e)}")
        return JSONResponse(status_code=500, content={"status": "error", "raw": str(e)})

@api_router.post("/diagnose")
async def diagnose(request: Request):
    body = await request.body()
    if len(body) > 25 * 1024 * 1024:
        return JSONResponse(status_code=413, content={"status": "error", "raw": "Request entity too large."})
        
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"status": "error", "raw": "Invalid JSON body."})
        
    header_key = request.headers.get("x-openrouter-key")
    if not header_key and request.headers.get("authorization"):
        auth_header = request.headers.get("authorization")
        if auth_header.lower().startswith("bearer "):
            header_key = auth_header[7:]
            
    server_key = header_key or os.environ.get("OPENROUTER_API_KEY")
    
    try:
        result = await diagnose_resume(payload, server_key)
        return JSONResponse(content=result)
    except Exception as e:
        print(f"Direct Server /api/diagnose Error: {str(e)}")
        return JSONResponse(status_code=500, content={"status": "error", "raw": str(e)})

@api_router.get("/users")
async def get_users():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT id, name, email FROM users")
    users = [dict(row) for row in cursor.fetchall()]
    conn.close()
    return JSONResponse(content={"users": users})

@api_router.get("/user/{user_id}/limits")
async def get_user_limits(user_id: str):
    conn = get_db()
    cursor = conn.cursor()
    
    # Get user plan limits
    cursor.execute('''
        SELECT p.plan_name, l.daily_download_limit, l.monthly_download_limit, 
               l.allowed_formats, l.watermark_required, l.ai_audit_limit
        FROM subscriptions s
        JOIN mst_plan p ON s.plan_id = p.id
        JOIN resume_feature_limits l ON p.id = l.plan_id
        WHERE s.user_id = ? AND s.status = 'active'
    ''', (user_id,))
    
    plan_info = cursor.fetchone()
    if not plan_info:
        conn.close()
        return JSONResponse(status_code=404, content={"error": "Plan not found"})

    # Get usage for today
    today = datetime.utcnow().strftime('%Y-%m-%d')
    cursor.execute('''
        SELECT COUNT(*) FROM resume_downloads 
        WHERE user_id = ? AND status = 'completed' AND date(created_date) = ?
    ''', (user_id, today))
    daily_usage = cursor.fetchone()[0]

    # Get usage for month
    month = datetime.utcnow().strftime('%Y-%m')
    cursor.execute('''
        SELECT COUNT(*) FROM resume_downloads 
        WHERE user_id = ? AND status = 'completed' AND strftime('%Y-%m', created_date) = ?
    ''', (user_id, month))
    monthly_usage = cursor.fetchone()[0]

    conn.close()

    return JSONResponse(content={
        "plan_name": plan_info["plan_name"],
        "limits": {
            "daily_download_limit": plan_info["daily_download_limit"],
            "monthly_download_limit": plan_info["monthly_download_limit"],
            "allowed_formats": json.loads(plan_info["allowed_formats"]),
            "watermark_required": bool(plan_info["watermark_required"]),
            "ai_audit_limit": plan_info["ai_audit_limit"]
        },
        "usage": {
            "daily_downloads": daily_usage,
            "monthly_downloads": monthly_usage
        }
    })

@api_router.post("/download/log")
async def log_download(request: Request):
    payload = await request.json()
    user_id = payload.get("user_id")
    export_format = payload.get("export_format")
    template_name = payload.get("template_name")

    conn = get_db()
    cursor = conn.cursor()

    # Check limits
    cursor.execute('''
        SELECT l.daily_download_limit, l.monthly_download_limit, l.allowed_formats
        FROM subscriptions s
        JOIN mst_plan p ON s.plan_id = p.id
        JOIN resume_feature_limits l ON p.id = l.plan_id
        WHERE s.user_id = ? AND s.status = 'active'
    ''', (user_id,))
    plan_info = cursor.fetchone()
    
    if not plan_info:
        conn.close()
        return JSONResponse(status_code=403, content={"error": "No active subscription"})

    allowed_formats = json.loads(plan_info["allowed_formats"])
    if export_format not in allowed_formats:
        conn.close()
        return JSONResponse(status_code=403, content={"error": f"Format {export_format.upper()} not allowed on your plan."})

    today = datetime.utcnow().strftime('%Y-%m-%d')
    cursor.execute("SELECT COUNT(*) FROM resume_downloads WHERE user_id = ? AND status = 'completed' AND date(created_date) = ?", (user_id, today))
    daily_usage = cursor.fetchone()[0]

    month = datetime.utcnow().strftime('%Y-%m')
    cursor.execute("SELECT COUNT(*) FROM resume_downloads WHERE user_id = ? AND status = 'completed' AND strftime('%Y-%m', created_date) = ?", (user_id, month))
    monthly_usage = cursor.fetchone()[0]

    if plan_info["daily_download_limit"] != -1 and daily_usage >= plan_info["daily_download_limit"]:
        conn.close()
        return JSONResponse(status_code=429, content={"error": "Daily download limit reached"})
    
    if plan_info["monthly_download_limit"] != -1 and monthly_usage >= plan_info["monthly_download_limit"]:
        conn.close()
        return JSONResponse(status_code=429, content={"error": "Monthly download limit reached"})

    # Log successful download
    dl_id = str(uuid.uuid4())
    cursor.execute('''
        INSERT INTO resume_downloads (id, user_id, resume_id, export_format, template_name, status)
        VALUES (?, ?, ?, ?, ?, 'completed')
    ''', (dl_id, user_id, None, export_format, template_name))
    
    conn.commit()
    conn.close()

    return JSONResponse(content={"status": "success", "download_id": dl_id})

app.include_router(api_router, prefix="/api")

from fastapi.responses import FileResponse

@app.get("/")
async def serve_index():
    return FileResponse("index.html")
