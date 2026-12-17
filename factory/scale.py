"""Mass-scale operations: deployment self-test and fleet status for many worker processes/machines."""
from __future__ import annotations

import time
from typing import Any

from sqlalchemy import func, select

from .models import AuditLog, Job, now
from .ops import audit, enqueue, live_workers, session


def h_selftest(s, job) -> dict:
    """Trivial job used to measure queue throughput and prove each job runs exactly once."""
    audit(s, "selftest", "selftest_ran", "job", job.id, run=job.payload.get("run"), worker=job.locked_by)
    return {"worker": job.locked_by}


def selftest(n: int = 300, timeout_s: int = 300) -> dict[str, Any]:
    run = f"st{int(time.time())}"
    with session() as s:
        workers = len(live_workers(s))
        for i in range(n):
            enqueue(s, "selftest", {"run": run, "i": i}, dedupe_key=f"selftest:{run}:{i}", max_attempts=1)
    t0 = time.monotonic()
    done = 0
    while time.monotonic() - t0 < timeout_s:
        with session() as s:
            done = s.scalar(select(func.count()).select_from(Job).where(
                Job.kind == "selftest", Job.status.in_(["done", "failed"]),
                Job.dedupe_key.like(f"selftest:{run}:%"))) or 0
        if done >= n:
            break
        time.sleep(0.5)
    elapsed = time.monotonic() - t0
    with session() as s:
        rows = [(r.entity_id, r.detail.get("worker") or "?")
                for r in s.scalars(select(AuditLog).where(AuditLog.action == "selftest_ran")) if r.detail.get("run") == run]
    ids = [i for i, _ in rows]
    used = {w for _, w in rows}
    return {"jobs": n, "completed": done, "executions": len(rows),
            "exactly_once": len(ids) == len(set(ids)) == done == n,
            "seconds": round(elapsed, 1), "jobs_per_second": round(done / elapsed, 1) if elapsed else None,
            "live_workers": workers, "workers_used": len(used)}


def fleet(s) -> dict[str, Any]:
    ws = live_workers(s)
    running = s.scalar(select(func.count()).select_from(Job).where(Job.status == "running")) or 0
    queued = s.scalar(select(func.count()).select_from(Job).where(Job.status == "queued", Job.run_at <= now())) or 0
    return {"workers": len(ws), "hosts": len({w.host for w in ws}),
            "heavy": sum(1 for w in ws if w.lane == "heavy"), "light": sum(1 for w in ws if w.lane != "heavy"),
            "busy": sum(1 for w in ws if w.current_job_id), "jobs_running": running, "jobs_ready": queued}
