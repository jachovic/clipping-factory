"""Audience-aware publishing windows and learned best hours."""
import datetime as dt
import random
from unittest import mock

from factory import accounts
from factory.autopublish import key_for
from factory.integrations import seed
from factory.models import SocialAccount, Submission


def _auto(s, monkeypatch, platform="instagram", language="en"):
    seed(s)
    a = s.query(SocialAccount).filter(SocialAccount.platform == platform).first()
    a.publish_method, a.language, a.status = "api", language, "active"
    monkeypatch.setenv(key_for("IG_TOKEN", a), "t")
    s.flush()
    return a


def test_auto_accounts_post_at_audience_prime_time(s, monkeypatch):
    a = _auto(s, monkeypatch)
    # 03:00 UTC = 22:00 New York (inside 11-23) but 04:00 in Warsaw (outside the owner's 9-23)
    t = dt.datetime(2026, 7, 1, 2, 0)
    assert accounts.into_window(t, a) == t
    assert accounts.into_window(t) != t                          # manual account would wait for the morning
    # 05:00 UTC = 01:00 New York -> next 11:00 New York = 15:00 UTC
    assert accounts.into_window(dt.datetime(2026, 7, 1, 5, 0), a) == dt.datetime(2026, 7, 1, 15, 0)


def test_geography_overrides_language(s, monkeypatch):
    a = _auto(s, monkeypatch)
    a.geography = "GB"
    assert accounts.audience_tz(a) == "Europe/London"
    a.geography, a.language = "", "pl"
    assert accounts.audience_tz(a) == "Europe/Warsaw"


def test_best_hours_learned_from_views(s, monkeypatch):
    from tests.test_core import _published_setup
    a = _auto(s, monkeypatch)
    c, clip = _published_setup(s)
    accounts._BEST_CACHE.clear()
    base = accounts.now() - dt.timedelta(days=10)
    rnd = random.Random(1)
    from zoneinfo import ZoneInfo
    from factory.models import Clip
    ny = ZoneInfo("America/New_York")
    for i in range(60):
        local_h = [9, 12, 15, 18, 21][i % 5]                    # New York local hour
        day = (base - dt.timedelta(days=i // 5)).date()
        at = dt.datetime(day.year, day.month, day.day, local_h, tzinfo=ny).astimezone(dt.timezone.utc).replace(tzinfo=None)
        views = (20000 if local_h in (18, 21) else 2000) + rnd.randint(0, 500)
        k = Clip(campaign_id=c.id, source_id=clip.source_id, status="published", path=f"/tmp/{i}.mp4")
        s.add(k); s.flush()
        s.add(Submission(campaign_id=c.id, marketplace=c.marketplace, clip_id=k.id, account_id=a.id,
                         platform=a.platform, status="published", published_at=at, views=views,
                         published_url=f"https://www.instagram.com/reel/t{i}/"))
    s.flush()
    hours = accounts.best_hours(s, a)
    assert hours is not None and {18, 21} & hours and not ({9, 10, 11} & hours)


def test_best_hours_needs_enough_data(s, monkeypatch):
    a = _auto(s, monkeypatch)
    accounts._BEST_CACHE.clear()
    assert accounts.best_hours(s, a) is None


def test_silent_notifications_at_night(monkeypatch):
    from factory import notify
    monkeypatch.setenv("OWNER_TIMEZONE", "Europe/Warsaw")
    with mock.patch.object(accounts, "now", lambda: dt.datetime(2026, 7, 1, 1, 0)), \
            mock.patch("factory.models.now", lambda: dt.datetime(2026, 7, 1, 1, 0)):
        assert notify.owner_sleeping()                           # 03:00 in Warsaw
    with mock.patch("factory.models.now", lambda: dt.datetime(2026, 7, 1, 12, 0)):
        assert not notify.owner_sleeping()


def test_budget_runway_discounts_campaigns_about_to_run_out(s):
    from factory import campaigns as camp
    from factory.models import Campaign
    c = Campaign(marketplace="content_rewards", external_id="b1", name="x", url="u", budget_available_usd=10000)
    t0 = accounts.now() - dt.timedelta(days=2)
    c.raw = {"budget_obs": [[t0.isoformat(timespec="minutes"), 10000.0],
                            [accounts.now().isoformat(timespec="minutes"), 2000.0]]}
    c.budget_available_usd = 2000
    # burning $4000/day with $2000 left -> half a day of runway: most views of a new post won't be paid
    assert abs(camp.budget_runway_days(c) - 0.5) < 0.05
    assert camp.payable_share(c) < 0.2
    c.raw = {"budget_obs": [[t0.isoformat(timespec="minutes"), 10000.0],
                            [accounts.now().isoformat(timespec="minutes"), 9900.0]]}
    c.budget_available_usd = 9900
    assert camp.payable_share(c) > 0.99                      # ~200 days of runway
    c.raw = {}
    assert camp.payable_share(c) == 1.0                       # unknown: no discount


def test_budget_observations_recorded_on_crawl(s):
    from factory import campaigns as camp
    from tests.test_core import _cd
    seed(s)
    c, _ = camp.upsert_campaign(s, _cd(external_id="rb", budget_available_usd=9000))
    c, _ = camp.upsert_campaign(s, _cd(external_id="rb", budget_available_usd=8000))
    assert [v for _, v in c.raw["budget_obs"]] == [9000.0, 8000.0]
    c, _ = camp.upsert_campaign(s, _cd(external_id="rb", budget_available_usd=8000))
    assert len(c.raw["budget_obs"]) == 2                     # unchanged within 6 h: not repeated


def test_double_down_on_winning_sources(s, monkeypatch):
    from factory import manager
    from factory.models import Clip, Job, SourceAsset
    from tests.test_core import _published_setup
    c, clip = _published_setup(s)
    c.status, c.selected = "active", True
    win = s.get(SourceAsset, clip.source_id)
    other = SourceAsset(campaign_id=c.id, path="/tmp/o.mp4", rights="brief")
    s.add(other); s.flush()
    accs = s.query(SocialAccount).filter(SocialAccount.platform == "tiktok").limit(2).all()
    old = accounts.now() - dt.timedelta(days=4)
    i = 0
    for a in accs:
        for src, views in [(other, 1000), (other, 1200), (other, 900), (win, 9000)]:
            k = Clip(campaign_id=c.id, source_id=src.id, status="published", path=f"/tmp/k{i}.mp4")
            s.add(k); s.flush()
            s.add(Submission(campaign_id=c.id, marketplace=c.marketplace, clip_id=k.id, account_id=a.id,
                             platform=a.platform, status="published", published_at=old, views=views,
                             published_url=f"https://www.tiktok.com/@a/video/{i}"))
            i += 1
    s.flush()
    winners = manager.winning_sources(s)
    assert [w.id for w, _ in winners] == [win.id]
    out = manager.h_double_down(s, None)
    assert out["queued"] == [win.id]
    job = s.query(Job).filter(Job.kind == "produce_clip").one()
    assert job.payload["source_id"] == win.id
    for _ in range(5):
        manager.h_double_down(s, None)
    assert s.query(Job).filter(Job.kind == "produce_clip").count() == manager.DOUBLE_DOWN_MAX_ROUNDS


def test_next_round_skips_already_clipped_moments():
    from factory.production import detect_moments
    from factory.models import SourceAsset
    words = []
    t = 0.0
    for sent in range(40):
        for w in ["this", "is", "an", "amazing", "moment", "you", "will", "not", "believe."]:
            words.append({"w": w, "s": t, "e": t + 0.4, "p": 0.9})
            t += 0.5
    src = SourceAsset(path="/x", rights="r", duration_s=t, transcript={"words": words, "language": "en"})
    first = detect_moments(src, None, n=2)
    assert first
    used = [(m.start, m.end) for m in first]
    second = detect_moments(src, None, n=2, exclude=used)
    assert second and all(m.end <= a or m.start >= b for m in second for a, b in used)
