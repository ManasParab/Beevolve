import sqlite3
import uuid
import json
from datetime import datetime

DB_FILE = "resume_maker.db"

def get_db():
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn

def drop_all(cursor):
    cursor.execute("DROP TABLE IF EXISTS resume_downloads")
    cursor.execute("DROP TABLE IF EXISTS resumes")
    cursor.execute("DROP TABLE IF EXISTS resume_feature_limits")
    cursor.execute("DROP TABLE IF EXISTS subscriptions")
    cursor.execute("DROP TABLE IF EXISTS mst_plan")
    cursor.execute("DROP TABLE IF EXISTS users")

def init_db():
    conn = get_db()
    cursor = conn.cursor()

    # We will reset to ensure exact schema
    drop_all(cursor)

    # 1. users
    cursor.execute("""
    CREATE TABLE users (
        id TEXT PRIMARY KEY,
        name TEXT,
        email TEXT UNIQUE,
        password_hash TEXT,
        user_role TEXT,
        account_status TEXT,
        email_verified BOOLEAN,
        mfa_enabled BOOLEAN,
        deleted_at TIMESTAMP,
        created_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        created_by TEXT,
        updated_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_by TEXT,
        status TEXT
    )
    """)

    # 2. mst_plan
    cursor.execute("""
    CREATE TABLE mst_plan (
        id TEXT PRIMARY KEY,
        product_id TEXT,
        plan_name TEXT,
        plan_interval TEXT,
        duration_days INTEGER,
        amount INTEGER,
        currency TEXT,
        usage_limit INTEGER,
        start_date DATE,
        end_date DATE,
        expiry_date DATE,
        created_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        created_by TEXT,
        updated_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_by TEXT,
        status TEXT
    )
    """)

    # 3. subscriptions
    cursor.execute("""
    CREATE TABLE subscriptions (
        id TEXT PRIMARY KEY,
        user_id TEXT,
        product_id TEXT,
        plan_id TEXT,
        was_solution_id TEXT,
        subscription_status TEXT,
        starts_at TIMESTAMP,
        expires_at TIMESTAMP,
        auto_renew BOOLEAN,
        created_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        created_by TEXT,
        updated_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_by TEXT,
        status TEXT,
        FOREIGN KEY(user_id) REFERENCES users(id),
        FOREIGN KEY(plan_id) REFERENCES mst_plan(id)
    )
    """)

    # 4. resume_feature_limits
    cursor.execute("""
    CREATE TABLE resume_feature_limits (
        id TEXT PRIMARY KEY,
        plan_id TEXT UNIQUE,
        daily_download_limit INTEGER,
        monthly_download_limit INTEGER,
        allowed_formats TEXT,
        watermark_required BOOLEAN,
        ai_audit_limit INTEGER,
        created_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        status TEXT,
        FOREIGN KEY(plan_id) REFERENCES mst_plan(id)
    )
    """)

    # 5. resumes
    cursor.execute("""
    CREATE TABLE resumes (
        id TEXT PRIMARY KEY,
        user_id TEXT,
        title TEXT,
        detected_domain TEXT,
        target_job_description TEXT,
        resume_recipe TEXT,
        created_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        status TEXT,
        FOREIGN KEY(user_id) REFERENCES users(id)
    )
    """)

    # 6. resume_downloads
    cursor.execute("""
    CREATE TABLE resume_downloads (
        id TEXT PRIMARY KEY,
        user_id TEXT,
        resume_id TEXT,
        export_format TEXT,
        template_name TEXT,
        created_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        status TEXT,
        FOREIGN KEY(user_id) REFERENCES users(id),
        FOREIGN KEY(resume_id) REFERENCES resumes(id)
    )
    """)

    # Insert Plans
    plan_free_id = str(uuid.uuid4())
    cursor.execute('''INSERT INTO mst_plan (id, plan_name, plan_interval, duration_days, amount, currency, status) 
                      VALUES (?, ?, ?, ?, ?, ?, ?)''', 
                      (plan_free_id, "Free Tier", "monthly", 30, 0, "USD", "active"))
    cursor.execute('''INSERT INTO resume_feature_limits (id, plan_id, daily_download_limit, monthly_download_limit, allowed_formats, watermark_required, ai_audit_limit, status) 
                      VALUES (?, ?, ?, ?, ?, ?, ?, ?)''', 
                      (str(uuid.uuid4()), plan_free_id, 1, 5, '["txt", "pdf"]', True, 5, 'active'))

    plan_pro_id = str(uuid.uuid4())
    cursor.execute('''INSERT INTO mst_plan (id, plan_name, plan_interval, duration_days, amount, currency, status) 
                      VALUES (?, ?, ?, ?, ?, ?, ?)''', 
                      (plan_pro_id, "Pro Monthly", "monthly", 30, 1500, "USD", "active"))
    cursor.execute('''INSERT INTO resume_feature_limits (id, plan_id, daily_download_limit, monthly_download_limit, allowed_formats, watermark_required, ai_audit_limit, status) 
                      VALUES (?, ?, ?, ?, ?, ?, ?, ?)''', 
                      (str(uuid.uuid4()), plan_pro_id, 5, 50, '["pdf", "docx", "txt", "md"]', False, 30, 'active'))

    plan_ent_id = str(uuid.uuid4())
    cursor.execute('''INSERT INTO mst_plan (id, plan_name, plan_interval, duration_days, amount, currency, status) 
                      VALUES (?, ?, ?, ?, ?, ?, ?)''', 
                      (plan_ent_id, "Enterprise", "annual", 365, 9900, "USD", "active"))
    cursor.execute('''INSERT INTO resume_feature_limits (id, plan_id, daily_download_limit, monthly_download_limit, allowed_formats, watermark_required, ai_audit_limit, status) 
                      VALUES (?, ?, ?, ?, ?, ?, ?, ?)''', 
                      (str(uuid.uuid4()), plan_ent_id, -1, -1, '["pdf", "docx", "txt", "md"]', False, -1, 'active'))

    # Insert 5 Dummy Users
    dummy_users = [
        {"name": "Sophia Martinez", "email": "sophia.m@example.com", "plan": plan_pro_id},
        {"name": "David Chen", "email": "david.chen.dev@example.com", "plan": plan_free_id},
        {"name": "Marcus Johnson", "email": "mjohnson88@example.com", "plan": plan_free_id},
        {"name": "Elena Rodriguez", "email": "elena.rodriguez.hr@example.com", "plan": plan_ent_id},
        {"name": "Aisha Patel", "email": "apatel.design@example.com", "plan": plan_pro_id}
    ]

    for u in dummy_users:
        u_id = str(uuid.uuid4())
        cursor.execute('''INSERT INTO users (id, name, email, password_hash, user_role, account_status, email_verified, status)
                          VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
                          (u_id, u["name"], u["email"], "dummyhash123", "default_user", "active", True, "active"))
        
        cursor.execute('''INSERT INTO subscriptions (id, user_id, plan_id, subscription_status, auto_renew, status)
                          VALUES (?, ?, ?, ?, ?, ?)''',
                          (str(uuid.uuid4()), u_id, u["plan"], "active", True, "active"))

    conn.commit()
    conn.close()

if __name__ == "__main__":
    init_db()
