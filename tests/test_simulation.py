"""Multi-day simulation of the whole operation with a fake clock and a simulated owner.
No network: discovery/integrations are stubbed; media is one small real clip reused with distinct fingerprints."""
import datetime as dt
import subprocess
import sys

import pytest

from factory import campaigns as camp
from factory.integrations import seed
from factory.marketplaces.base import CampaignData
from factory.models import Campaign, Clip, Job, SocialAccount, SourceAsset, Submission


class Clock:
    def __init__(self, start: dt.datetime):
        self.t = start

    def __call__(self) -> dt.datetime:
        return self.t


@pytest.fixture
def clock(monkeypatch):
    import factory.models as models
    c = Clock(dt.datetime(2026, 12, 14, 8, 0))   # Monday 09:00 Warsaw
    original = models.now
    for name, mod in list(sys.modules.items()):
        if name.startswith("factory") and getattr(mod, "now", None) is original:
            monkeypatch.setattr(mod, "now", c)
    # column defaults captured the original function object: route them through the clock as well
    from sqlalchemy import DateTime
    for table in models.Base.metadata.tables.values():
        for col in table.columns:
            if not isinstance(col.type, DateTime):
                continue
            for attr in ("default", "onupdate"):
                d = getattr(col, attr)
                if d is not None and getattr(d, "arg", None) is not None and callable(d.arg):
                    monkeypatch.setattr(d, "arg", lambda ctx=None: c())
    return c


@pytest.fixture
def sample_clip(tmp_path_factory):
    p = tmp_path_factory.mktemp("media") / "sample.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=1080x1920:d=20:r=30",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=20", "-af", "volume=0.3",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(p)],
                   check=True)
    p.with_suffix(".ass").write_text("[V4+ Styles]\nStyle: Cap,DejaVu Sans,74,&H00FFFFFF,&H00FFFFFF,&H00000000,"
                                     "&H64000000,1,0,0,0,100,100,0,0,1,6,2,2,80,80,560,1\n[Events]\n"
                                     "Dialogue: 0,0:00:00.50,0:00:01.00,Cap,,0,0,0,,HELLO\n")
    return p


def test_ten_day_operation(s, clock, sample_clip, monkeypatch, tmp_path):
    from factory import manager, pipeline, production
    from factory.accounts import daily_cap, posting_window
    from factory.pipeline import mark_published, mark_submitted
    monkeypatch.setenv("POST_WINDOW", "9-23")
    monkeypatch.setenv("FACTORY_DATA_DIR", str(tmp_path / "data"))      # isolated inbox/clips/backups
    for key in ("CRAYO_API_KEY", "ANTHROPIC_API_KEY", "TELEGRAM_BOT_TOKEN"):
        monkeypatch.delenv(key, raising=False)                          # the simulation never touches the network
    seed(s)
    for i, a in enumerate(s.query(SocialAccount).all()):
        a.username, a.status, a.niche = f"acc{i}", "active", "gaming"
    for i in range(8):
        camp.upsert_campaign(s, CampaignData(
            marketplace="content_rewards", external_id=f"sim{i}", name=f"Gaming clip campaign {i}", url=f"u{i}",
            category="Gaming", payment_model="cpm", cpm_usd=2.0, budget_total_usd=20000, budget_available_usd=15000,
            platforms=["tiktok", "instagram", "youtube"], max_payout_per_video_usd=500, brief_complete=True))
    camp.rescore_all(s)
    s.commit()

    counter = {"n": 0}

    def fake_produce_local(sess, src, campaign, n=2, variant="v1", style=None):
        clips = []
        for _ in range(n):
            counter["n"] += 1
            k = counter["n"]
            clip = Clip(campaign_id=campaign.id, source_id=src.id, engine="local", start_s=k * 30.0, end_s=k * 30.0 + 20,
                        moment_score=60, hook=f"Moment {k}.", text=f"Moment {k}.", status="rendered", path=str(sample_clip),
                        content_hash=format(k * 7919, "x") * 8,
                        qc_report={"words": [{"w": "Moment", "s": 0, "e": 0.5, "p": 0.9},
                                             {"w": f"{k}.", "s": 0.5, "e": 1.0, "p": 0.9}]})
            sess.add(clip)
            sess.flush()
            clips.append(clip)
        return clips

    monkeypatch.setattr(production, "produce_local", fake_produce_local)
    monkeypatch.setattr(pipeline.production, "produce_local", fake_produce_local)
    monkeypatch.setitem(manager.HANDLERS, "discover", lambda sess, job: manager.h_select(sess, job))
    monkeypatch.setitem(manager.HANDLERS, "integrations", lambda sess, job: {})
    monkeypatch.setitem(manager.HANDLERS, "fetch_source", lambda sess, job: {})

    def owner_day(day: int) -> None:
        """The simulated owner: joins selected campaigns and drops footage, publishes, submits, enters results."""
        from factory.ops import session
        with session() as sess:
            for c in sess.query(Campaign).filter(Campaign.selected).all():
                if not sess.query(SourceAsset).filter(SourceAsset.campaign_id == c.id).count() and c.id % 4 != 0:
                    src = SourceAsset(campaign_id=c.id, path=str(sample_clip), rights="official brief footage",
                                      sha256=f"sha{c.id}", duration_s=1800)
                    sess.add(src)
                    sess.flush()
                    manager.enqueue(sess, "produce_clip", {"campaign_id": c.id, "source_id": src.id, "n": 3},
                                    dedupe_key=f"produce:{c.id}:{src.id}")
            from factory.accounts import split_by_capacity
            ready = [x for x in sess.query(Submission).filter(Submission.status == "ready_to_publish").all()
                     if x.scheduled_for and x.scheduled_for <= clock.t]
            for x in split_by_capacity(sess, ready)[0][:12]:       # the owner follows the to-do list
                mark_published(sess, x, f"https://www.tiktok.com/@sim/video/{x.id}")
            for x in sess.query(Submission).filter(Submission.status == "awaiting_submission").all():
                mark_submitted(sess, x, "sim")
            for x in sess.query(Submission).filter(Submission.status == "submitted").all():
                if x.published_at and (clock.t - x.published_at).days >= 2:
                    bad = x.campaign_id % 4 == 1         # one campaign family keeps getting rejected
                    x.status = "rejected" if bad else "approved"
                    x.eligible_views = 0 if bad else 3000
                    x.views = 3000

    for day in range(10):
        for hour in range(0, 24, 2):
            clock.t = dt.datetime(2026, 12, 14, 0, 0) + dt.timedelta(days=day, hours=hour)
            for _ in range(8):
                manager.worker_loop(once=True)
            if hour == 12:
                owner_day(day)

    s.expire_all()
    failed = s.query(Job).filter(Job.status == "failed").all()
    assert not failed, [(j.kind, j.last_error[:200]) for j in failed]
    subs = s.query(Submission).all()
    assert len(subs) > 20, "the loop should have produced and planned real work"
    urls = [x.published_url for x in subs if x.published_url]
    assert len(urls) == len(set(urls)), "a URL was recorded twice"
    seen = set()
    for x in subs:                                       # one clip per platform per campaign
        key = (x.campaign_id, x.clip_id, x.platform)
        assert key not in seen
        seen.add(key)
    per_day = {}
    for x in subs:
        if x.published_at:
            k = (x.account_id, x.published_at.date())
            per_day[k] = per_day.get(k, 0) + 1
    caps = {a.id: daily_cap(a) for a in s.query(SocialAccount).all()}
    over = {k: n for k, n in per_day.items() if n > max(caps[k[0]], 3)}
    sched = {}
    for x in subs:
        if x.scheduled_for:
            kk = (x.account_id, x.scheduled_for.date())
            sched[kk] = sched.get(kk, 0) + 1
    assert not over, (over, {k: v for k, v in sched.items() if k[0] in {a for a, _ in over}})
    from zoneinfo import ZoneInfo
    tz, start, end = posting_window()
    for x in subs:
        if x.scheduled_for:
            local = x.scheduled_for.replace(tzinfo=dt.timezone.utc).astimezone(ZoneInfo(tz))
            assert start <= local.hour < end, f"publish task scheduled at {local}"
    retired = [c for c in s.query(Campaign).all() if (c.raw or {}).get("retired_reason")]
    assert retired, "campaigns without footage or with mass rejections should have been retired"
    assert any("materiału" in c.raw["retired_reason"] or "odrzuconych" in c.raw["retired_reason"] for c in retired)
