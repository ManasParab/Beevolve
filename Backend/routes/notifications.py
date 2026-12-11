"""Authenticated dashboard notifications."""
from uuid import UUID

from fastapi import APIRouter, Depends

from config import settings
from database import get_db
from routes.auth import get_current_user_id

router = APIRouter(prefix="/api/notifications", tags=["Notifications"])


@router.get("")
def list_notifications(user_id=Depends(get_current_user_id), conn=Depends(get_db)):
    with conn.cursor() as cur:
        cur.execute("""SELECT id, message, product_id, read_at, created_date, simulated
                         FROM public.notifications WHERE user_id=%s AND channel='in_app'
                         AND status='active' AND (NOT simulated OR %s) ORDER BY created_date DESC LIMIT 30""", (user_id, settings.app_env == 'development' and settings.razorpay_mode == 'test'))
        items = cur.fetchall()
        cur.execute("""SELECT count(*) AS unread FROM public.notifications WHERE user_id=%s
                         AND channel='in_app' AND status='active' AND read_at IS NULL AND (NOT simulated OR %s)""", (user_id, settings.app_env == 'development' and settings.razorpay_mode == 'test'))
        return {"items": items, "unread": cur.fetchone()["unread"]}


@router.post("/read")
def mark_read(notification_id: UUID | None = None, user_id=Depends(get_current_user_id), conn=Depends(get_db)):
    with conn.cursor() as cur:
        cur.execute("""UPDATE public.notifications SET read_at=NOW() WHERE user_id=%s
                        AND channel='in_app' AND read_at IS NULL AND (%s::uuid IS NULL OR id=%s)""",
                    (user_id, notification_id, notification_id))
    conn.commit()
    return {"ok": True}
