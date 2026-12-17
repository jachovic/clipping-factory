"""Outbound notifications (Telegram). Messages go ONLY to the configured owner chat.
If Telegram is not configured, notifications are kept in the audit log so nothing is lost."""
from __future__ import annotations

import datetime as dt
import logging

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import secret, settings
from .models import AuditLog, now

log = logging.getLogger("factory.notify")

# Kinds that are always sent. Others are throttled to avoid noise.
URGENT = {"submission_deadline", "system_error", "approval_needed", "publish_failed", "emergency"}
THROTTLE_MIN = {"discovery_broken": 720, "new_campaign": 30, "campaign_change": 60, "production_failed": 360, "viral_clip": 60,
                "earnings": 60, "payout": 0, "rejected_clip": 0, "low_budget": 180}


def owner_sleeping() -> bool:
    """Outside the owner's window (night): deliver silently — auto-publishing runs at US prime time."""
    from .accounts import into_window
    from .models import now
    t = now()
    return into_window(t) != t


def submitted_button(submission_id: int) -> dict:
    """One-tap '✅ Zgłoszone' under a message — no typing /submitted <nr>."""
    return {"inline_keyboard": [[{"text": "✅ Zgłoszone w kampanii", "callback_data": f"sub:{submission_id}"}]]}


def telegram_send(text: str, chat_id: str | None = None, markup: dict | None = None) -> bool:
    token = secret("TELEGRAM_BOT_TOKEN")
    chat = chat_id or settings.telegram_owner_id
    if not token or not chat:
        return False
    try:
        r = httpx.post(f"https://api.telegram.org/bot{token}/sendMessage",
                       json={"chat_id": chat, "text": text[:4000], "disable_web_page_preview": True,
                             "disable_notification": owner_sleeping(),
                             **({"reply_markup": markup} if markup else {})},
                       timeout=15)
        return r.status_code == 200
    except httpx.HTTPError as e:
        log.warning("telegram send failed: %s", type(e).__name__)
        return False


def telegram_send_video(path, caption: str) -> bool:
    """Send the clip itself to the owner (Bot API upload limit 50 MB). Caption >1024 chars goes as a follow-up."""
    from pathlib import Path as _P
    token, chat = secret("TELEGRAM_BOT_TOKEN"), settings.telegram_owner_id
    p = _P(path)
    if not token or not chat or not p.exists() or p.stat().st_size > 49 * 1024 * 1024:
        return False
    short = caption if len(caption) <= 1000 else caption[:990] + "…"
    try:
        with p.open("rb") as fh:
            r = httpx.post(f"https://api.telegram.org/bot{token}/sendVideo", timeout=300,
                           data={"chat_id": chat, "caption": short, "supports_streaming": "true",
                                 "disable_notification": str(owner_sleeping()).lower()},
                           files={"video": (p.name, fh, "video/mp4")})
        if r.status_code != 200:
            return False
        if len(caption) > 1000:
            telegram_send(caption)
        return True
    except httpx.HTTPError:
        return False


def notify(s: Session, kind: str, text: str, markup: dict | None = None) -> bool:
    window = 0 if kind in URGENT else THROTTLE_MIN.get(kind, 30)
    if window:
        # suppress an identical message of the same kind sent within the window
        recent = s.scalars(select(AuditLog).where(
            AuditLog.action == f"notify:{kind}",
            AuditLog.at >= now() - dt.timedelta(minutes=window))).all()
        if any(r.detail.get("text") == text[:2000] for r in recent):
            return False
    sent = telegram_send(f"[{kind}] {text}", markup=markup)
    s.add(AuditLog(actor="notify", action=f"notify:{kind}", detail={"text": text[:2000], "sent": sent}))
    return sent
