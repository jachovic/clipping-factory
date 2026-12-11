"""Long-run maintenance: disk and database hygiene, off-machine backup copies, and a watchdog that alerts
the owner when the factory silently stops doing its job."""
from __future__ import annotations

import datetime as dt
import os
import shutil
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from .config import settings
from .models import AuditLog, Campaign, Clip, Job, MetricSnapshot, SourceAsset, engine, now
from .notify import notify
from .ops import audit, get_flag, set_flag

SOURCE_KEEP_DAYS = 30          # source footage of campaigns that are no longer active
REJECTED_CLIP_KEEP_DAYS = 14
PUBLISHED_CLIP_KEEP_DAYS = 60
AUDIT_KEEP_DAYS = 90
JOB_KEEP_DAYS = 30
METRIC_KEEP_DAYS = 365


def _remove(path: str | None) -> int:
    if not path:
        return 0
    p = Path(path)
    try:
        if p.exists() and settings.data_dir.resolve() in p.resolve().parents:   # never touch files outside data/
            size = p.stat().st_size
            p.unlink()
            for side in (p.with_suffix(".ass"),):
                if side.exists():
                    side.unlink()
            return size
    except OSError:
        pass
    return 0


def prune(s: Session) -> dict[str, Any]:
    t = now()
    freed = 0
    n_src = n_clip = 0
    # source footage of inactive campaigns
    for src in s.scalars(select(SourceAsset).where(SourceAsset.created_at < t - dt.timedelta(days=SOURCE_KEEP_DAYS))):
        c = s.get(Campaign, src.campaign_id) if src.campaign_id else None
        if (c is None or c.status != "active" or not c.selected) and src.path and Path(src.path).exists():
            freed += _remove(src.path)
            n_src += 1
    # rendered clip files
    for clip in s.scalars(select(Clip).where(Clip.path != "")):
        keep = REJECTED_CLIP_KEEP_DAYS if clip.status in ("qc_rejected", "failed") else \
            PUBLISHED_CLIP_KEEP_DAYS if clip.status == "published" else None
        if keep and clip.created_at < t - dt.timedelta(days=keep) and Path(clip.path).exists():
            freed += _remove(clip.path)
            n_clip += 1
    # database rows
    a = s.execute(delete(AuditLog).where(AuditLog.at < t - dt.timedelta(days=AUDIT_KEEP_DAYS),
                                         AuditLog.level == "info")).rowcount or 0
    j = s.execute(delete(Job).where(Job.status.in_(["done", "cancelled"]),
                                    Job.finished_at < t - dt.timedelta(days=JOB_KEEP_DAYS))).rowcount or 0
    m = s.execute(delete(MetricSnapshot).where(MetricSnapshot.observed_at < t - dt.timedelta(days=METRIC_KEEP_DAYS))
                  ).rowcount or 0
    from .models import Setting, Submission
    open_ids = {str(i) for (i,) in s.execute(select(Submission.id).where(Submission.status == "awaiting_submission"))}
    flags = 0
    for row in s.scalars(select(Setting).where(Setting.key.like("deadline_warn:%"))):
        if row.key.split(":", 1)[1] not in open_ids:
            s.delete(row)
            flags += 1
    out = {"freed_mb": round(freed / 1024 ** 2, 1), "flag_rows": flags, "sources_removed": n_src, "clip_files_removed": n_clip,
           "audit_rows": a, "job_rows": j, "metric_rows": m}
    audit(s, "maintenance", "prune", **out)
    return out


def vacuum_if_due(s: Session) -> bool:
    """SQLite only, once a month: compact the database file after pruning."""
    if not settings.db_url.startswith("sqlite"):
        return False
    month = now().strftime("%Y-%m")
    if get_flag(s, "last_vacuum") == month:
        return False
    s.commit()
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(text("VACUUM"))
    set_flag(s, "last_vacuum", month)
    return True


def copy_backup_offsite(path: Path) -> Path | None:
    """Copy a backup into BACKUP_COPY_DIR (e.g. a Google Drive / OneDrive synced folder); keep the newest 7."""
    target = os.environ.get("BACKUP_COPY_DIR", "").strip()
    if not target:
        return None
    d = Path(target).expanduser()
    d.mkdir(parents=True, exist_ok=True)
    dst = d / path.name
    shutil.copy2(path, dst)
    for old in sorted(d.glob("factory-*"))[:-7]:
        old.unlink()
    return dst


def watchdog(s: Session) -> list[str]:
    """Alert when the factory is quietly not working. Each problem is reported at most every 6 hours."""
    t = now()
    problems = []
    last_discover = s.scalar(select(func.max(Job.finished_at)).where(Job.kind == "discover", Job.status == "done"))
    started = s.scalar(select(func.min(Job.created_at)))
    if started and started < t - dt.timedelta(hours=6) and (last_discover is None or last_discover < t - dt.timedelta(hours=6)):
        problems.append("wyszukiwanie kampanii nie działa od ponad 6 godzin (internet? strona marketplace zmieniona?)")
    failed = s.scalar(select(func.count()).select_from(Job).where(
        Job.status == "failed", Job.finished_at >= t - dt.timedelta(hours=24))) or 0
    if failed >= 5:
        problems.append(f"{failed} nieudanych zadań w 24 h — zobacz panel → Logs / Automation")
    backlog = s.scalar(select(func.count()).select_from(Job).where(
        Job.status == "queued", Job.run_at < t - dt.timedelta(hours=2))) or 0
    if backlog >= 50:
        problems.append(f"{backlog} zadań czeka ponad 2 h — fabryka nie nadąża (zwiększ HEAVY_WORKERS?)")
    try:
        free_gb = shutil.disk_usage(settings.data_dir).free / 1024 ** 3
        if free_gb < 5:
            problems.append(f"mało miejsca na dysku: {free_gb:.1f} GB")
    except OSError:
        pass
    last_alert = get_flag(s, "watchdog_last_alert")
    if problems and (not last_alert or dt.datetime.fromisoformat(last_alert) < t - dt.timedelta(hours=6)):
        notify(s, "system_error", "Strażnik fabryki: " + "; ".join(problems))
        set_flag(s, "watchdog_last_alert", t.isoformat())
    if problems:
        audit(s, "watchdog", "problems", level="warning", problems=problems)
    return problems
