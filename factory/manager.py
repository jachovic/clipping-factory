"""Central autonomous manager: DISCOVER → ANALYZE → SELECT → PRODUCE → QC → PUBLISH → SUBMIT → MONITOR → OPTIMIZE.
Runs as job handlers inside the worker; the scheduler below enqueues periodic work with time-bucketed
dedupe keys so restarts never double-run a cycle."""
from __future__ import annotations

import datetime as dt
import time
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import campaigns as camp
from . import pipeline
from .accounts import assign_accounts
from .config import settings
from .growth import growth_review
from .integrations import test_all, write_status_md
from .models import (Approval, Campaign, Clip, Job, LedgerEntry, SocialAccount, SourceAsset, Submission, now)
from .notify import notify
from .ops import audit, claim_next_job, enqueue, recover_stale_jobs, run_job, run_state, session
from .production import ingest_source

MAX_SELECTED = 4          # campaigns we actively produce for at once (scale after the first loop works)
INBOX = settings.data_dir / "inbox"
VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp"}
AUDIO_EXT = {".mp3", ".m4a", ".wav", ".aac", ".ogg"}
LOGO_NAMES = {"logo.png", "logo.webp", "logo.jpg", "logo.jpeg"}
REELS_PER_BATCH = 3


# ------------------------------------------------------------------ handlers
def h_discover(s: Session, job: Job) -> dict:
    res = camp.discover_all(s)
    h_select(s, job)
    return res


def selection_capacity(s: Session) -> int:
    """How many campaigns to work at once: grows with the number of usable accounts (MAX_SELECTED overrides)."""
    import os
    from .models import SocialAccount
    try:
        forced = int(os.environ.get("MAX_SELECTED", "0"))
    except ValueError:
        forced = 0
    if forced > 0:
        return forced
    n = s.scalar(select(func.count()).select_from(SocialAccount).where(
        SocialAccount.status.in_(["registered", "active"]), SocialAccount.username != "")) or 0
    return max(2, min(15, 2 + n // 3))


def _deselect(s: Session, c: Campaign, reason: str) -> None:
    from .models import Assignment
    c.selected = False
    c.raw = {**(c.raw or {}), "retired_reason": reason, "retired_at": now().isoformat()}
    for a in s.scalars(select(Assignment).where(Assignment.campaign_id == c.id, Assignment.active)):
        a.active = False
    audit(s, "manager", "campaign_retired", "campaign", c.id, reason=reason)
    notify(s, "campaign_change", f"Kampania #{c.id} „{c.name[:50]}” odłożona: {reason}. Konta przechodzą do lepszych kampanii.")


def retire_campaigns(s: Session) -> list[int]:
    """Free capacity from campaigns that are not working for us."""
    out = []
    for c in s.scalars(select(Campaign).where(Campaign.selected)):
        if c.status != "active":
            c.selected = False
            out.append(c.id)
            continue
        subs = list(s.scalars(select(Submission).where(Submission.campaign_id == c.id)))
        decided = [x for x in subs if x.status in ("approved", "rejected", "earning", "pending_payout", "paid")]
        rejected = sum(1 for x in decided if x.status == "rejected")
        old_posts = [x for x in subs if x.published_at and x.published_at < now() - dt.timedelta(days=7)]
        reason = ""
        if len(decided) >= 5 and rejected / len(decided) > 0.5:
            reason = f"{rejected}/{len(decided)} klipów odrzuconych"
        elif len(old_posts) >= 8 and not any((x.eligible_views or 0) > 0 or x.status in ("approved", "earning", "paid")
                                             for x in subs):
            reason = f"{len(old_posts)} postów po tygodniu bez kwalifikowanych wyświetleń"
        elif c.budget_total_usd and c.budget_available_usd is not None and c.budget_available_usd < 0.05 * c.budget_total_usd:
            reason = f"budżet prawie wyczerpany (${c.budget_available_usd:.0f})"
        else:
            sel_at = (c.raw or {}).get("selected_at")
            has_source = s.scalar(select(func.count()).select_from(SourceAsset).where(SourceAsset.campaign_id == c.id))
            if sel_at and not has_source and dt.datetime.fromisoformat(sel_at) < now() - dt.timedelta(days=3):
                reason = "3 dni bez materiału źródłowego"
        if reason:
            _deselect(s, c, reason)
            out.append(c.id)
    return out


def h_select(s: Session, job: Job) -> dict:
    """Pick the best HIGH-priority campaigns we are eligible for; ask for source material."""
    retired = retire_campaigns(s)
    selected = list(s.scalars(select(Campaign).where(Campaign.selected, Campaign.status == "active")))
    capacity = selection_capacity(s)
    picked = []
    for c in camp.recommend_allocation(s, top=40):
        if len(selected) + len(picked) >= capacity:
            break
        row = s.get(Campaign, c["id"])
        retired_at = (row.raw or {}).get("retired_at")
        if row.selected or row.priority != "HIGH" or (
                retired_at and dt.datetime.fromisoformat(retired_at) > now() - dt.timedelta(days=14)):
            continue
        if not assign_accounts(s, row):
            continue
        row.selected = True
        row.raw = {**(row.raw or {}), "selected_at": now().isoformat()}
        picked.append(row)
        (INBOX / str(row.id)).mkdir(parents=True, exist_ok=True)
        audit(s, "manager", "campaign_selected", "campaign", row.id, score=row.score)
        from .briefs import requirement_tasks
        row.raw = {**(row.raw or {}), "brief_fetched_at": None}        # read its full brief right away
        enqueue(s, "briefs", {}, dedupe_key=f"briefs:selected:{row.id}")
        tasks = requirement_tasks(row)
        notify(s, "new_campaign", f"Selected campaign {row.id}: {row.name} ({row.marketplace}, {camp.fmt_rate(row)}).\n"
                                  f"1) Join it: {row.url}\n"
                                  + (f"Footage named in the brief: {', '.join(row.source_links[:5])}\n" if row.source_links else "")
                                  + (f"2) Rolki marki: wrzuć do data/inbox/{row.id}/ zdjęcia/b-roll z pakietu marki "
                                     "(opcjonalnie logo.png, dźwięk kampanii .mp3 i FAKTY.txt z faktami o produkcie)."
                                     if camp.reel_mode(row) == "reels" else
                                     f"2) Put the official source video(s) from its brief into "
                                     f"data/inbox/{row.id}/ (or /source {row.id} <direct-url>).")
                                  + ("".join(f"\n{k}) {x}" for k, x in enumerate(tasks, 3)) if tasks else ""))
    return {"selected": [c.id for c in picked], "retired": retired, "capacity": capacity}


def h_inbox(s: Session, job: Job) -> dict:
    """Ingest operator-supplied source files. Placing a file in a campaign's inbox folder is the operator's
    statement that it is the campaign-provided material."""
    n = 0
    if not INBOX.exists():
        return {"ingested": 0}
    for d in INBOX.iterdir():
        if not d.is_dir() or not d.name.isdigit():
            continue
        c = s.get(Campaign, int(d.name))
        if c is None:
            continue
        reels = camp.reel_mode(c)
        for f in sorted(d.iterdir()):
            ext = f.suffix.lower()
            if f.name.startswith(".") or f.name.lower() in LOGO_NAMES or not f.is_file():
                continue                        # logo.png stays in place: it is an overlay, not a source
            kind = "video" if ext in VIDEO_EXT else "image" if ext in IMAGE_EXT else "sound" if ext in AUDIO_EXT \
                else None
            if kind is None:
                continue
            rights = (d / "RIGHTS.txt").read_text().strip() if (d / "RIGHTS.txt").exists() else \
                f"Official source material from campaign brief {c.url}, supplied by operator for this campaign."
            try:
                src = ingest_source(s, f, rights=rights, campaign_id=c.id, kind=kind)
            except Exception as e:  # noqa: BLE001 - one bad file must not block the rest of the inbox
                bad = d / "odrzucone"
                bad.mkdir(exist_ok=True)
                dest = bad / f.name
                if dest.exists():
                    dest = bad / f"{f.stem}-{int(now().timestamp())}{f.suffix}"
                f.rename(dest)
                audit(s, "inbox", "file_rejected", "campaign", c.id, level="warning", file=f.name, error=str(e)[:200])
                notify(s, "production_failed", f"Plik {f.name} dla kampanii #{c.id} jest uszkodzony albo to nie wideo "
                                               f"(przeniesiony do inbox/{c.id}/odrzucone). Wgraj go ponownie.")
                continue
            done = d / "ingested"
            done.mkdir(exist_ok=True)
            target = done / f.name
            k = 1
            while target.exists():          # Windows cannot rename onto an existing file
                target = done / f"{f.stem}-{k}{f.suffix}"
                k += 1
            f.rename(target)
            src.path = str(target)
            if kind == "video" and reels != "reels":
                enqueue(s, "produce_clip", {"campaign_id": c.id, "source_id": src.id,
                                            "n": clips_for_source(s, c, src)}, dedupe_key=f"produce:{c.id}:{src.id}")
            elif kind in ("image", "video") and reels:
                # one batch of reels per drop of brand assets (several files dropped together -> one job)
                enqueue(s, "produce_reel", {"campaign_id": c.id, "n": REELS_PER_BATCH},
                        dedupe_key=f"reel:{c.id}:{now():%Y%m%d%H}")
            n += 1
    return {"ingested": n}


def direct_download_url(url: str) -> str:
    import re
    m = re.search(r"drive\.google\.com/(?:file/d/|open\?id=|uc\?id=)([\w-]+)", url)
    if m:
        return f"https://drive.google.com/uc?export=download&id={m.group(1)}&confirm=t"
    if "dropbox.com" in url:
        return re.sub(r"([?&])dl=0", r"\1dl=1", url) if "dl=0" in url else url + ("&" if "?" in url else "?") + "dl=1"
    return url


def h_fetch_source(s: Session, job: Job) -> dict:
    """Download official campaign material into the campaign inbox (then h_inbox ingests it)."""
    import httpx
    c = s.get(Campaign, job.payload["campaign_id"])
    url = job.payload["url"]
    dest_dir = INBOX / str(c.id)
    dest_dir.mkdir(parents=True, exist_ok=True)
    (dest_dir / "RIGHTS.txt").write_text(f"Official source material for campaign '{c.name}' ({c.url}); "
                                         f"link supplied by operator from the campaign brief: {url}")
    tmp = dest_dir / f".download-{job.id}.part"
    with httpx.stream("GET", direct_download_url(url), follow_redirects=True, timeout=1800) as r:
        r.raise_for_status()
        ctype = r.headers.get("content-type", "")
        if "text/html" in ctype:
            raise RuntimeError("link returned a web page, not a video file — use a direct/shared file link")
        size = 0
        with tmp.open("wb") as fh:
            for chunk in r.iter_bytes(1 << 20):
                size += len(chunk)
                if size > 4 * 1024 ** 3:
                    raise RuntimeError("file larger than 4 GB")
                fh.write(chunk)
    final = dest_dir / f"source-{job.id}.mp4"
    tmp.rename(final)
    enqueue(s, "inbox", {}, dedupe_key=f"inbox:after-fetch:{job.id}")
    return {"file": str(final), "bytes": size}


def clips_for_source(s: Session, c: Campaign, src: SourceAsset) -> int:
    """~1 clip per 8 minutes of source (2..6), but no more than the assigned accounts can post (2 each)."""
    from .models import Assignment
    by_length = max(2, min(6, round((src.duration_s or 0) / 480)))
    accounts = s.scalar(select(func.count()).select_from(Assignment).where(
        Assignment.campaign_id == c.id, Assignment.active)) or 1
    return max(2, min(by_length, accounts * 2))


def publish_backlog_limit(s: Session | None = None) -> int:
    """Unpublished clips allowed before production pauses: PUBLISH_BACKLOG_LIMIT (default 30), or two days of the
    whole network's posting capacity if that is larger — so a big auto-publishing network is never starved."""
    import os
    try:
        base = max(5, int(os.environ.get("PUBLISH_BACKLOG_LIMIT", "30")))
    except ValueError:
        base = 30
    if s is None:
        return base
    from .accounts import daily_cap
    cap = sum(daily_cap(a) for a in s.scalars(select(SocialAccount).where(
        SocialAccount.status.in_(["registered", "active"]))))
    return max(base, 2 * cap)


def h_produce(s: Session, job: Job) -> dict:
    """Produce only what the owner can actually publish: pause when the unpublished backlog is full."""
    from .ops import RetryLater
    backlog = s.scalar(select(func.count()).select_from(Submission).where(Submission.status == "ready_to_publish")) or 0
    if backlog >= publish_backlog_limit(s):
        notify(s, "production_failed", "Produkcja wstrzymana: za dużo klipów czeka na publikację. "
                                       "Opublikuj najcenniejsze (Do zrobienia) — produkcja ruszy sama.")
        raise RetryLater("publish backlog full", dt.timedelta(hours=2))
    p = job.payload
    return pipeline.produce(s, p["campaign_id"], p["source_id"], p.get("n", 2), local_only=p.get("local", False))


def h_produce_reel(s: Session, job: Job) -> dict:
    """Brand reels (slideshow/faceless) — same publish-backlog guard as clips."""
    from .ops import RetryLater
    backlog = s.scalar(select(func.count()).select_from(Submission).where(Submission.status == "ready_to_publish")) or 0
    if backlog >= publish_backlog_limit(s):
        raise RetryLater("publish backlog full", dt.timedelta(hours=2))
    return pipeline.produce_reels(s, job.payload["campaign_id"], job.payload.get("n", REELS_PER_BATCH))


def expire_stale_posts(s: Session, days: int = 5) -> int:
    n = 0
    for sub in s.scalars(select(Submission).where(Submission.status == "ready_to_publish",
                                                  Submission.created_at < now() - dt.timedelta(days=days))):
        sub.status, sub.last_error = "planned", f"expired: not published within {days} days"
        n += 1
    return n


def publish_priority(s: Session, sub: Submission) -> float:
    """Owner time is the bottleneck: expected $ for this post, boosted when a deadline or slot is near."""
    from .accounts import expected_value_per_post
    a, c = s.get(SocialAccount, sub.account_id), s.get(Campaign, sub.campaign_id)
    ev = expected_value_per_post(s, a, c) if a and c else 0.0
    age_h = (now() - sub.created_at).total_seconds() / 3600 if sub.created_at else 0
    return round(ev * (1 + min(age_h, 72) / 72), 3)


def h_publish(s: Session, job: Job) -> dict:
    return pipeline.publish(s, job.payload["submission_id"])


def h_submit(s: Session, job: Job) -> dict:
    return pipeline.submit(s, job.payload["submission_id"])


def h_deadlines(s: Session, job: Job) -> dict:
    return {"warned": pipeline.check_deadlines(s), "expired": expire_stale_posts(s)}


def h_metrics(s: Session, job: Job) -> dict:
    return {"refreshed": pipeline.refresh_metrics(s)}


def h_report(s: Session, job: Job) -> dict:
    text = daily_report(s)
    notify(s, "daily_report", text)
    return {"chars": len(text)}


def h_integrations(s: Session, job: Job) -> dict:
    res = test_all(s)
    write_status_md(s)
    return res


def h_growth(s: Session, job: Job) -> dict:
    return growth_review(s)


def h_backup(s: Session, job: Job) -> dict:
    from .backup import backup_db
    from .maintenance import copy_backup_offsite
    path = backup_db()
    copy = copy_backup_offsite(path)
    return {"file": str(path), "offsite": str(copy) if copy else None}


HANDLERS = {"discover": h_discover, "select": h_select, "inbox": h_inbox, "produce_clip": h_produce,
            "produce_reel": h_produce_reel,
            "publish": h_publish, "submit": h_submit, "deadlines": h_deadlines, "metrics": h_metrics,
            "daily_report": h_report, "integrations": h_integrations, "growth": h_growth, "backup": h_backup,
            "fetch_source": h_fetch_source}

# kind -> period in minutes
SCHEDULE = {"discover": 120, "inbox": 5, "deadlines": 15, "metrics": 360, "integrations": 720,
            "growth": 1440, "backup": 1440, "subscriptions": 720}
DAILY_REPORT_HOUR_UTC = 7


def schedule_periodic(s: Session) -> None:
    t = now()
    for kind, period in SCHEDULE.items():
        bucket = int(t.timestamp() // (period * 60))
        enqueue(s, kind, {}, dedupe_key=f"{kind}:{bucket}", max_attempts=2)
    if t.hour == DAILY_REPORT_HOUR_UTC:
        enqueue(s, "daily_report", {}, dedupe_key=f"daily_report:{t:%Y-%m-%d}")
        if t.weekday() == 0:
            enqueue(s, "period_report", {"days": 7}, dedupe_key=f"weekly_report:{t:%Y-%m-%d}")
        if t.day == 1:
            enqueue(s, "period_report", {"days": 30}, dedupe_key=f"monthly_report:{t:%Y-%m}")


def worker_loop(once: bool = False, idle_sleep: float = 5.0, lane: str = "all", max_jobs: int | None = None) -> None:
    """lane: 'all' (single worker), 'light' (scheduling + quick jobs) or 'heavy' (production/downloads).
    Any number of these can run, on any number of machines sharing the database: each registers a heartbeat,
    jobs are claimed without collisions, one elected worker runs the scheduler, and jobs held by a worker that
    died are requeued within minutes."""
    import threading
    from .ops import heartbeat, is_scheduler_leader, worker_id
    import os
    wid = worker_id(lane)
    scheduler_on = os.environ.get("FACTORY_SCHEDULER", "1") != "0"   # 0: pure job runner (extra scale-out workers)
    state = {"job": None, "done": 0, "failed": 0, "sent_done": 0, "sent_failed": 0, "stop": False}
    lock = threading.Lock()

    def beat() -> None:
        with lock:
            d, f = state["done"] - state["sent_done"], state["failed"] - state["sent_failed"]
            with session() as s:
                heartbeat(s, wid, lane, state["job"], d, f)
            state["sent_done"] += d
            state["sent_failed"] += f

    def beat_forever():
        while not state["stop"]:
            try:
                beat()
            except Exception:  # noqa: BLE001 - DB hiccup: try again next beat
                pass
            time.sleep(30)

    with session() as s:
        heartbeat(s, wid, lane)
    if not once:
        threading.Thread(target=beat_forever, name=f"heartbeat-{wid}", daemon=True).start()
    last_sched, ran = 0.0, 0
    try:
        while True:
            if lane != "heavy" and scheduler_on and time.monotonic() - last_sched > 60:
                with session() as s:
                    if is_scheduler_leader(s, wid):
                        if run_state(s) != "stopped":
                            schedule_periodic(s)
                        n = recover_stale_jobs(s)
                        if n:
                            audit(s, "worker", "recovered_stale_jobs", count=n)
                last_sched = time.monotonic()
            with session() as s:
                job = claim_next_job(s, lane, wid)
                job_id, kind = (job.id, job.kind) if job else (None, "")
            if job_id:
                state["job"] = type("J", (), {"id": job_id, "kind": kind})()
                run_job(job_id, HANDLERS)
                with session() as s:
                    st = s.get(Job, job_id).status
                state["job"] = None
                state["failed" if st == "failed" else "done"] += 1
                ran += 1
                if max_jobs and ran >= max_jobs:
                    return
                continue
            if once:
                return
            time.sleep(idle_sleep)
    finally:
        state["stop"] = True
        try:
            beat()
        except Exception:  # noqa: BLE001
            pass


# ------------------------------------------------------------------- reports
def money(s: Session) -> dict[str, float]:
    q = lambda col: float(s.scalar(select(func.coalesce(func.sum(col), 0.0))) or 0)  # noqa: E731
    costs = float(s.scalar(select(func.coalesce(func.sum(LedgerEntry.amount_usd), 0.0))
                           .where(LedgerEntry.kind == "cost")) or 0)
    paid_ledger = float(s.scalar(select(func.coalesce(func.sum(LedgerEntry.amount_usd), 0.0))
                                 .where(LedgerEntry.kind == "revenue", LedgerEntry.status == "paid")) or 0)
    withdrawable = float(s.scalar(select(func.coalesce(func.sum(LedgerEntry.amount_usd), 0.0))
                                  .where(LedgerEntry.kind == "revenue", LedgerEntry.status == "withdrawable")) or 0)
    return {"estimated": q(Submission.earnings_estimated_usd), "pending": q(Submission.earnings_pending_usd),
            "approved": q(Submission.earnings_approved_usd), "withdrawable": withdrawable,
            "paid": paid_ledger, "costs": costs, "net_profit_cash": paid_ledger - costs}


def overview(s: Session) -> dict[str, Any]:
    cnt = lambda *w: s.scalar(select(func.count()).select_from(w[0]).where(*w[1:])) or 0  # noqa: E731
    day_ago = now() - dt.timedelta(days=1)
    m = money(s)
    return {
        "run_state": run_state(s),
        "campaigns_active": cnt(Campaign, Campaign.status == "active"),
        "campaigns_new_24h": cnt(Campaign, Campaign.first_seen_at >= day_ago),
        "campaigns_high": cnt(Campaign, Campaign.status == "active", Campaign.priority == "HIGH"),
        "campaigns_selected": cnt(Campaign, Campaign.selected),
        "clips_produced": cnt(Clip, Clip.status != "failed"),
        "clips_qc_approved": cnt(Clip, Clip.status.in_(["qc_approved", "ready_to_publish", "published"])),
        "published": cnt(Submission, Submission.published_url.is_not(None)),
        "submitted": cnt(Submission, Submission.submitted_at.is_not(None)),
        "approved": cnt(Submission, Submission.status.in_(["approved", "earning", "pending_payout", "paid"])),
        "rejected": cnt(Submission, Submission.status == "rejected"),
        "views_public": int(s.scalar(select(func.coalesce(func.sum(Submission.views), 0))) or 0),
        "views_eligible": int(s.scalar(select(func.coalesce(func.sum(Submission.eligible_views), 0))) or 0),
        "pending_approvals": cnt(Approval, Approval.status == "pending"),
        "jobs_failed_24h": cnt(Job, Job.status == "failed", Job.finished_at >= day_ago),
        "jobs_queued": cnt(Job, Job.status == "queued"),
        **{f"usd_{k}": round(v, 2) for k, v in m.items()},
    }


def cost_metrics(s: Session, since: dt.datetime | None = None) -> dict[str, Any]:
    """Unit economics. Revenue uses ONLY money received (ledger 'paid')."""
    def total(kind: str, status: str | None = None, campaign_id: int | None = None) -> float:
        q = select(func.coalesce(func.sum(LedgerEntry.amount_usd), 0.0)).where(LedgerEntry.kind == kind)
        if status:
            q = q.where(LedgerEntry.status == status)
        if since:
            q = q.where(LedgerEntry.at >= since)
        if campaign_id is not None:
            q = q.where(LedgerEntry.campaign_id == campaign_id)
        return float(s.scalar(q) or 0)
    clip_q = select(func.count()).select_from(Clip).where(Clip.status != "failed")
    appr_q = select(func.count()).select_from(Submission).where(
        Submission.status.in_(["approved", "earning", "pending_payout", "paid"]))
    elig_q = select(func.coalesce(func.sum(Submission.eligible_views), 0))
    if since:
        clip_q = clip_q.where(Clip.created_at >= since)
        appr_q = appr_q.where(Submission.created_at >= since)
        elig_q = elig_q.where(Submission.created_at >= since)
    clips, approved, eligible = s.scalar(clip_q) or 0, s.scalar(appr_q) or 0, int(s.scalar(elig_q) or 0)
    costs, received = total("cost"), total("revenue", "paid")
    per_campaign = []
    for c in s.scalars(select(Campaign).where(Campaign.id.in_(select(LedgerEntry.campaign_id).distinct()))):
        cc, rc = total("cost", campaign_id=c.id), total("revenue", "paid", campaign_id=c.id)
        per_campaign.append({"id": c.id, "name": c.name[:40], "costs": round(cc, 2), "received": round(rc, 2),
                             "net": round(rc - cc, 2)})
    div = lambda a, b: round(a / b, 4) if b else None  # noqa: E731
    return {"costs": round(costs, 2), "received": round(received, 2), "net": round(received - costs, 2),
            "clips": clips, "approved_clips": approved, "eligible_views": eligible,
            "cost_per_clip": div(costs, clips), "cost_per_approved_clip": div(costs, approved),
            "cost_per_1k_eligible_views": div(costs * 1000, eligible), "per_campaign": per_campaign}


def period_report(s: Session, days: int) -> str:
    since = now() - dt.timedelta(days=days)
    m = cost_metrics(s, since)
    cnt = lambda *w: s.scalar(select(func.count()).select_from(w[0]).where(*w[1:])) or 0  # noqa: E731
    label = {7: "Weekly", 30: "Monthly"}.get(days, f"{days}-day")
    lines = [f"{label} report — last {days} days",
             f"New campaigns: {cnt(Campaign, Campaign.first_seen_at >= since)} · clips: {m['clips']} · "
             f"published: {cnt(Submission, Submission.published_at >= since)} · approved: {m['approved_clips']} · "
             f"rejected: {cnt(Submission, Submission.status == 'rejected', Submission.updated_at >= since)}",
             f"Eligible views: {m['eligible_views']:,}",
             f"Cash: received ${m['received']:.2f} − costs ${m['costs']:.2f} = net ${m['net']:.2f}",
             f"Cost/clip {m['cost_per_clip']} · cost/approved clip {m['cost_per_approved_clip']} · "
             f"cost per 1k eligible views {m['cost_per_1k_eligible_views']}"]
    lines += [f" • #{p['id']} {p['name']}: net ${p['net']}" for p in m["per_campaign"][:10]]
    from .growth import breakdowns, recommendations
    lines += ["Growth:"] + [f" • {r}" for r in recommendations(breakdowns(s))]
    return "\n".join(lines)


def h_period_report(s: Session, job: Job) -> dict:
    days = int(job.payload.get("days", 7))
    notify(s, "daily_report", period_report(s, days))
    return {"days": days}


def h_subscriptions(s: Session, job: Job) -> dict:
    """Book each configured monthly subscription once per month (setting 'subscriptions' = JSON {name: usd})."""
    import json as _json
    from .ops import get_flag
    subs = _json.loads(get_flag(s, "subscriptions", "{}") or "{}")
    month = now().strftime("%Y-%m")
    booked = []
    for name, usd in subs.items():
        note = f"{name} {month}"
        exists = s.scalar(select(LedgerEntry).where(LedgerEntry.category == "subscription", LedgerEntry.note == note))
        if not exists:
            s.add(LedgerEntry(kind="cost", category="subscription", amount_usd=float(usd), status="paid", note=note))
            booked.append(name)
    return {"booked": booked}


def daily_report(s: Session) -> str:
    o = overview(s)
    top = camp.recommend_allocation(s, top=3)
    lines = [f"Daily report {now():%Y-%m-%d} — state: {o['run_state']}",
             f"Campaigns: {o['campaigns_active']} active ({o['campaigns_new_24h']} new/24h, {o['campaigns_high']} HIGH, "
             f"{o['campaigns_selected']} selected)",
             f"Clips: {o['clips_produced']} produced, {o['clips_qc_approved']} QC-approved",
             f"Posts: {o['published']} published, {o['submitted']} submitted, {o['approved']} approved, {o['rejected']} rejected",
             f"Views: {o['views_public']:,} public / {o['views_eligible']:,} eligible (marketplace-confirmed)",
             f"Money (USD): ESTIMATED {o['usd_estimated']:.2f} | pending {o['usd_pending']:.2f} | approved "
             f"{o['usd_approved']:.2f} | withdrawable {o['usd_withdrawable']:.2f} | PAID {o['usd_paid']:.2f} | "
             f"costs {o['usd_costs']:.2f} | cash net {o['usd_net_profit_cash']:.2f}",
             f"Approvals waiting: {o['pending_approvals']} · failed jobs 24h: {o['jobs_failed_24h']}",
             "Twoje zadania dziś: " + ", ".join(
                 f"{n} {t}" for n, t in (
                     (s.scalar(select(func.count()).select_from(Submission).where(Submission.status == "ready_to_publish")) or 0,
                      "klipów do publikacji"),
                     (s.scalar(select(func.count()).select_from(Submission).where(Submission.status == "awaiting_submission")) or 0,
                      "linków do zgłoszenia"),
                     (s.scalar(select(func.count()).select_from(SocialAccount).where(SocialAccount.status == "planned")) or 0,
                      "kont do założenia"),
                     (o["pending_approvals"], "zgód")) if n) + " (panel → Do zrobienia / Wpisz dane)",
             "Top opportunities:"]
    lines += [f" • #{t['id']} {t['name'][:50]} [{t['marketplace']}] {t['rate']} score {t['score']:.0f}" for t in top]
    return "\n".join(lines)


HANDLERS.update({"period_report": h_period_report, "subscriptions": h_subscriptions})


def h_account_autoplan(s: Session, job: Job) -> dict:
    from .network import ensure_planned_pipeline
    return {"planned": ensure_planned_pipeline(s)}


def h_network_review(s: Session, job: Job) -> dict:
    from .network import weekly_network_review
    return weekly_network_review(s)


HANDLERS.update({"account_autoplan": h_account_autoplan, "network_review": h_network_review})
SCHEDULE.update({"account_autoplan": 1440, "network_review": 10080})


def h_maintenance(s: Session, job: Job) -> dict:
    from .maintenance import prune, vacuum_if_due
    out = prune(s)
    out["vacuum"] = vacuum_if_due(s)
    return out


def h_watchdog(s: Session, job: Job) -> dict:
    from .maintenance import watchdog
    return {"problems": watchdog(s)}


HANDLERS.update({"maintenance": h_maintenance, "watchdog": h_watchdog})
SCHEDULE.update({"maintenance": 1440, "watchdog": 60})

HANDLERS["publish_auto"] = h_publish        # same handler; runs in the heavy lane (uploads, processing waits)


def h_token_refresh(s: Session, job: Job) -> dict:
    """Instagram long-lived tokens expire after 60 days; refreshing daily keeps auto-publishing alive."""
    from .autopublish import refresh_instagram_tokens
    accs = list(s.scalars(select(SocialAccount).where(SocialAccount.platform == "instagram")))
    return {"refreshed": refresh_instagram_tokens(accs)}


HANDLERS["token_refresh"] = h_token_refresh


def h_account_sync(s: Session, job: Job) -> dict:
    """Followers and 7-day views for API-connected accounts (replaces the weekly hand copy for those)."""
    from .network import sync_connected_accounts
    return {"synced": sync_connected_accounts(s)}


HANDLERS["account_sync"] = h_account_sync


def h_detect_posts(s: Session, job: Job) -> dict:
    return {"detected": pipeline.detect_manual_posts(s)}


HANDLERS["detect_posts"] = h_detect_posts

DOUBLE_DOWN_RATIO = 2.0     # source's posts beat their accounts' usual views by 2x
DOUBLE_DOWN_MAX_ROUNDS = 3


def winning_sources(s: Session, min_posts: int = 2) -> list[tuple[SourceAsset, float]]:
    """Sources whose clips clearly outperform: median of (log views - the account's own median log views) over
    posts at least 48 h old. Relative to each account, so a big account alone does not make a source 'win'."""
    import math
    from statistics import median
    rows = s.execute(select(Submission.account_id, Submission.views, Clip.source_id).join(
        Clip, Clip.id == Submission.clip_id).where(
        Submission.views.is_not(None), Submission.published_at <= now() - dt.timedelta(hours=48),
        Submission.published_at >= now() - dt.timedelta(days=45))).all()
    by_acc: dict[int, list[float]] = {}
    for acc, v, _ in rows:
        by_acc.setdefault(acc, []).append(math.log1p(v))
    base = {k: median(v) for k, v in by_acc.items() if len(v) >= 3}
    by_src: dict[int, list[float]] = {}
    for acc, v, src in rows:
        if acc in base and src is not None:
            by_src.setdefault(src, []).append(math.log1p(v) - base[acc])
    out = []
    for src_id, diffs in by_src.items():
        if len(diffs) >= min_posts:
            lift = math.exp(median(diffs))
            if lift >= DOUBLE_DOWN_RATIO:
                src = s.get(SourceAsset, src_id)
                if src is not None:
                    out.append((src, lift))
    return sorted(out, key=lambda x: x[1], reverse=True)


def h_double_down(s: Session, job: Job) -> dict:
    """More clips from sources that are proven winners, while their campaign still pays."""
    from .campaigns import payable_share
    from .ops import get_flag, set_flag
    queued = []
    for src, lift in winning_sources(s):
        c = s.get(Campaign, src.campaign_id) if src.campaign_id else None
        if c is None or c.status != "active" or not c.selected or payable_share(c) < 0.5:
            continue
        rounds = int(get_flag(s, f"dd_rounds:{src.id}", "0") or 0)
        if rounds >= DOUBLE_DOWN_MAX_ROUNDS:
            continue
        if enqueue(s, "produce_clip", {"campaign_id": c.id, "source_id": src.id, "n": 2, "local": True},
                   dedupe_key=f"produce:{c.id}:{src.id}:dd{rounds + 1}"):
            set_flag(s, f"dd_rounds:{src.id}", str(rounds + 1))
            queued.append(src.id)
            audit(s, "manager", "double_down", "source", src.id, lift=round(lift, 2), round=rounds + 1)
    if queued:
        notify(s, "double_down", f"Zwycięskie materiały ({len(queued)}): ich klipy mają ≥{DOUBLE_DOWN_RATIO:.0f}× "
                                 "więcej wyświetleń niż zwykle — robię z nich kolejne klipy.")
    return {"queued": queued}


HANDLERS["double_down"] = h_double_down


def h_briefs(s: Session, job: Job) -> dict:
    """Full public briefs, store listings and brand logos for the campaigns that matter."""
    from .briefs import refresh_briefs
    return refresh_briefs(s)


HANDLERS["briefs"] = h_briefs
SCHEDULE["briefs"] = 360

from .scale import h_selftest  # noqa: E402

HANDLERS["selftest"] = h_selftest
SCHEDULE["double_down"] = 720
SCHEDULE["detect_posts"] = 30
SCHEDULE["account_sync"] = 1440
SCHEDULE["token_refresh"] = 1440
