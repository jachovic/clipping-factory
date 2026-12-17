"""Many workers sharing one database: heartbeats, leader election, dead-worker recovery, exactly-once."""
import datetime as dt

from factory import manager
from factory.models import Job, WorkerBeat
from factory.ops import (enqueue, heartbeat, is_scheduler_leader, live_workers, recover_stale_jobs, worker_id)


def test_worker_ids_unique_within_a_process():
    assert worker_id("heavy") != worker_id("heavy")


def test_one_scheduler_leader(s):
    heartbeat(s, "hostA:1:light:1", "light")
    heartbeat(s, "hostB:9:light:1", "light")
    heartbeat(s, "hostA:2:heavy:1", "heavy")
    s.flush()
    leaders = [w.id for w in live_workers(s) if is_scheduler_leader(s, w.id)]
    assert leaders == ["hostA:1:light:1"]


def test_dead_workers_jobs_are_requeued_quickly(s):
    old = manager.now() - dt.timedelta(minutes=10)
    s.add(WorkerBeat(id="gone:1:heavy:1", host="gone", lane="heavy", seen_at=old, jobs_done=0, jobs_failed=0))
    heartbeat(s, "alive:1:heavy:1", "heavy")
    enqueue(s, "produce_clip", {"x": 1}, dedupe_key="a")
    enqueue(s, "produce_clip", {"x": 2}, dedupe_key="b")
    s.flush()
    j1, j2 = s.query(Job).order_by(Job.id).all()
    j1.status, j1.locked_by, j1.locked_at = "running", "gone:1:heavy:1", old
    j2.status, j2.locked_by, j2.locked_at = "running", "alive:1:heavy:1", old
    s.flush()
    assert recover_stale_jobs(s) == 1          # 10 min, far below the 6 h fallback for heavy jobs
    s.expire_all()
    assert s.get(Job, j1.id).status == "queued" and s.get(Job, j2.id).status == "running"


def test_selftest_runs_exactly_once_and_counts(s, monkeypatch):
    from factory.scale import fleet
    monkeypatch.setenv("FACTORY_SCHEDULER", "0")          # pure job runner: no periodic jobs (no network)
    for i in range(20):
        enqueue(s, "selftest", {"run": "t", "i": i}, dedupe_key=f"selftest:t:{i}")
    s.commit()
    manager.worker_loop(once=True, lane="light")
    s.expire_all()
    assert s.query(Job).filter(Job.kind == "selftest", Job.status == "done").count() == 20
    w = s.query(WorkerBeat).one()
    assert w.jobs_done == 20 and w.current_job_id is None
    assert fleet(s)["workers"] == 1


def test_backlog_limit_grows_with_network(s):
    from factory.integrations import seed
    from factory.models import SocialAccount
    seed(s)
    small = manager.publish_backlog_limit(s)
    assert small >= 30
    for i in range(40):
        s.add(SocialAccount(platform="tiktok", label=f"tt-x{i}", status="active", daily_post_cap=3))
    s.flush()
    assert manager.publish_backlog_limit(s) >= small + 2 * 40 * 3


def test_migration_widens_short_varchar_on_postgres():
    """Old Postgres databases had clips.content_hash VARCHAR(64); fingerprints are longer."""
    from sqlalchemy import inspect, text
    from factory.models import engine, migrate
    if engine.dialect.name != "postgresql":
        return
    with engine.begin() as c:
        c.execute(text("ALTER TABLE clips ALTER COLUMN content_hash TYPE VARCHAR(64)"))
    assert any("content_hash widened" in x for x in migrate())
    col = next(c for c in inspect(engine).get_columns("clips") if c["name"] == "content_hash")
    assert col["type"].length == 512
