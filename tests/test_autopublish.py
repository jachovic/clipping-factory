"""Auto-publishing through official APIs, against mock platform servers (no real accounts)."""
import json

import httpx
import pytest

from factory.integrations import seed
from factory.models import SocialAccount


def _ig_server(calls):
    def handler(req: httpx.Request) -> httpx.Response:
        calls.append((req.method, req.url.host, req.url.path))
        if req.url.path.endswith("/me"):
            return httpx.Response(200, json={"user_id": "1789", "username": "liveclips"})
        if req.url.path.endswith("/1789/media"):
            return httpx.Response(200, json={"id": "C1", "uri": "https://rupload.facebook.com/ig-api-upload/v21.0/C1"})
        if req.url.host == "rupload.facebook.com":
            assert req.headers["offset"] == "0" and int(req.headers["file_size"]) > 0
            assert req.headers["authorization"].startswith("OAuth ")
            return httpx.Response(200, json={"success": True})
        if req.url.path.endswith("/C1"):
            return httpx.Response(200, json={"status_code": "FINISHED"})
        if req.url.path.endswith("/media_publish"):
            return httpx.Response(200, json={"id": "M9"})
        if req.url.path.endswith("/M9"):
            return httpx.Response(200, json={"permalink": "https://www.instagram.com/reel/ABC/"})
        return httpx.Response(404)
    return handler


def test_instagram_reels_publish_flow(s, tmp_path, monkeypatch):
    from factory.autopublish import InstagramPublisher
    seed(s)
    a = s.query(SocialAccount).filter(SocialAccount.platform == "instagram").first()
    monkeypatch.setenv("IG_TOKEN_" + a.label.upper().replace("-", "_"), "IGtoken")
    clip = tmp_path / "c.mp4"; clip.write_bytes(b"\x00" * 1000)
    calls = []
    pub = InstagramPublisher(client=httpx.Client(transport=httpx.MockTransport(_ig_server(calls))), poll_s=0)
    res = pub.publish(clip, "Hook #ad", a)
    assert res.ok and res.url == "https://www.instagram.com/reel/ABC/" and res.confirmation == "M9"
    assert ("POST", "rupload.facebook.com", "/ig-api-upload/v21.0/C1") in calls


def test_api_failure_falls_back_to_manual(s, monkeypatch):
    from factory import publishing
    from factory.pipeline import plan_submissions, publish
    from factory.publishing import PublishResult
    from tests.test_core import _published_setup
    c, clip = _published_setup(s)
    subs = plan_submissions(s, clip)
    sub = subs[0]
    a = s.get(SocialAccount, sub.account_id)
    a.publish_method = "api"

    class Failing:
        def publish(self, *args):
            return PublishResult(ok=False, error="token rejected")
    monkeypatch.setattr(publishing, "get_publisher", lambda acc: Failing())
    import factory.pipeline as pl
    monkeypatch.setattr(pl, "get_publisher", lambda acc: Failing())
    out = publish(s, sub.id)                         # must not raise
    assert out["manual"] and out["auto_error"] == "token rejected"
    assert sub.status == "ready_to_publish" and "token rejected" in sub.last_error


def test_google_oauth_state_and_connect(s, monkeypatch):
    from fastapi.testclient import TestClient
    from factory import autopublish
    from factory.dashboard.app import app
    seed(s)
    yt = s.query(SocialAccount).filter(SocialAccount.platform == "youtube").first()
    yt.status, yt.username = "active", "mychan"
    s.commit()
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "cid.apps.googleusercontent.com")
    client = TestClient(app)
    page = client.get("/s/autopub").text
    assert "Auto-publikacja" in page and f"/oauth/google/start/{yt.id}" in page
    r = client.get(f"/oauth/google/start/{yt.id}", follow_redirects=False)
    loc = r.headers["location"]
    assert loc.startswith("https://accounts.google.com/") and "cid.apps" in loc and "access_type=offline" in loc
    state = httpx.URL(loc).params["state"]
    bad = client.get("/oauth/google/callback?code=x&state=forged", follow_redirects=False)
    assert "zły state" in httpx.URL(bad.headers["location"]).params["msg"]
    monkeypatch.setattr(autopublish, "google_exchange_code", lambda acc, code, uri, client=None: "My Channel")
    ok = client.get(f"/oauth/google/callback?code=abc&state={state}", follow_redirects=False)
    assert "My Channel" in httpx.URL(ok.headers["location"]).params["msg"]
    s.expire_all()
    assert s.get(SocialAccount, yt.id).publish_method == "api"
    again = client.get(f"/oauth/google/callback?code=abc&state={state}", follow_redirects=False)   # one-time state
    assert "zły state" in httpx.URL(again.headers["location"]).params["msg"]


def test_tiktok_private_post_is_not_reported_as_published(s, tmp_path, monkeypatch):
    from factory.autopublish import TikTokPublisher
    seed(s)
    a = s.query(SocialAccount).filter(SocialAccount.platform == "tiktok").first()
    monkeypatch.setenv("TIKTOK_REFRESH_TOKEN_" + a.label.upper().replace("-", "_"), "rt")
    monkeypatch.setenv("TIKTOK_CLIENT_KEY", "ck"); monkeypatch.setenv("TIKTOK_CLIENT_SECRET", "cs")
    monkeypatch.setattr("factory.autopublish.update_env", lambda v: [])

    def handler(req):
        p = req.url.path
        if p.endswith("/oauth/token/"):
            return httpx.Response(200, json={"access_token": "at", "refresh_token": "rt2"})
        if p.endswith("/creator_info/query/"):
            return httpx.Response(200, json={"data": {"privacy_level_options": ["SELF_ONLY"]}})
        if p.endswith("/video/init/"):
            return httpx.Response(200, json={"data": {"publish_id": "P1", "upload_url": "https://upload.tiktok.test/x"},
                                             "error": {"code": "ok"}})
        if req.url.host == "upload.tiktok.test":
            return httpx.Response(201)
        if p.endswith("/status/fetch/"):
            return httpx.Response(200, json={"data": {"status": "PUBLISH_COMPLETE"}})
        return httpx.Response(404)
    clip = tmp_path / "t.mp4"; clip.write_bytes(b"\x00" * 500)
    res = TikTokPublisher(client=httpx.Client(transport=httpx.MockTransport(handler)), poll_s=0).publish(clip, "x", a)
    assert not res.ok and "prywatnie" in res.error


def test_free_platform_stats_replace_paid_tracker(s, monkeypatch):
    """Connected accounts: views come from the platform API (no tracker credit); others still use Crayo."""
    from factory import crayo, pipeline
    from factory.autopublish import PlatformStats, key_for
    from factory.models import MetricSnapshot
    from factory.pipeline import mark_published, plan_submissions
    from tests.test_core import _published_setup
    monkeypatch.setenv("CRAYO_API_KEY", "crayo_sk_x")
    tracker = []

    class FakeCrayo:
        def post_stats(self, platform, url):
            tracker.append(url)
            return {"view_count": 7}
    monkeypatch.setattr(crayo, "CrayoClient", FakeCrayo)
    c, clip = _published_setup(s)
    c.platforms = ["tiktok", "youtube", "instagram"]
    subs = {x.platform: x for x in plan_submissions(s, clip)}
    assert {"youtube", "instagram"} <= set(subs)
    yt, ig = s.get(SocialAccount, subs["youtube"].account_id), s.get(SocialAccount, subs["instagram"].account_id)
    monkeypatch.setenv(key_for("YOUTUBE_REFRESH_TOKEN", yt), "rt")
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "cid"); monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "cs")
    monkeypatch.setenv(key_for("IG_TOKEN", ig), "igt")
    for p, x in subs.items():
        url = {"youtube": "https://www.youtube.com/shorts/AbCdEfGhIjK",
               "instagram": "https://instagram.com/reels/XYZ/?igsh=1"}.get(p, f"https://www.tiktok.com/@a/video/{len(p)}1")
        mark_published(s, x, url)     # instagram posted by hand: no media id, matched by permalink
    s.flush()

    def handler(req):
        if req.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "at"})
        if req.url.path == "/youtube/v3/videos":
            assert req.url.params["id"] == "AbCdEfGhIjK"
            return httpx.Response(200, json={"items": [{"statistics": {"viewCount": "12345", "likeCount": "300"}}]})
        if req.url.path.endswith("/me/media"):
            return httpx.Response(200, json={"data": [{"id": "555", "permalink": "https://www.instagram.com/reel/XYZ/"}]})
        if req.url.path.endswith("/555/insights"):
            return httpx.Response(200, json={"data": [{"name": "views", "values": [{"value": 4321}]},
                                                      {"name": "likes", "values": [{"value": 99}]}]})
        return httpx.Response(404)
    ps = PlatformStats(client=httpx.Client(transport=httpx.MockTransport(handler)))
    n = pipeline.refresh_metrics(s, platform_stats=ps)
    assert subs["youtube"].views == 12345 and subs["instagram"].views == 4321
    assert not any("youtube" in u or "instagram" in u for u in tracker)      # no paid lookups for connected accounts
    assert n == len(subs) and len(tracker) == len(subs) - 2
    srcs = {m.source for m in s.query(MetricSnapshot).all()}
    assert srcs == {"platform_api", "crayo_tracker"}


def test_platform_stats_without_crayo_key(s, monkeypatch):
    """Even with no Crayo key, connected accounts still get view counts."""
    from factory import pipeline
    from factory.autopublish import PlatformStats, key_for
    from factory.pipeline import mark_published, plan_submissions
    from tests.test_core import _published_setup
    monkeypatch.delenv("CRAYO_API_KEY", raising=False)
    c, clip = _published_setup(s)
    c.platforms = ["instagram"]
    sub = next(x for x in plan_submissions(s, clip) if x.platform == "instagram")
    ig = s.get(SocialAccount, sub.account_id)
    monkeypatch.setenv(key_for("IG_TOKEN", ig), "igt")
    mark_published(s, sub, "https://www.instagram.com/reel/Q1/", "777")
    s.flush()
    ps = PlatformStats(client=httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"data": [{"name": "views", "values": [{"value": 50}]}]}))))
    assert pipeline.refresh_metrics(s, platform_stats=ps) == 1 and sub.views == 50


def test_connected_accounts_sync_weekly_numbers(s, monkeypatch):
    from factory.autopublish import PlatformStats, key_for
    from factory.network import sync_connected_accounts
    from factory.models import AccountMetric
    seed(s)
    ig = s.query(SocialAccount).filter(SocialAccount.platform == "instagram").first()
    ig.status = "active"
    monkeypatch.setenv(key_for("IG_TOKEN", ig), "igt")
    ps = PlatformStats(client=httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"followers_count": 1234}))))
    assert sync_connected_accounts(s, platform_stats=ps) == [ig.label]
    m = s.query(AccountMetric).filter_by(account_id=ig.id).one()
    assert m.followers == 1234 and m.source == "platform_api" and ig.followers == 1234
    assert ig.metrics_updated_at is not None          # drops out of the owner's weekly copy list


def test_auto_posts_are_not_owner_tasks_until_handed_over(s, monkeypatch):
    """No duplicate posts: while an account auto-publishes, its posts are hidden from the owner's to-do and
    /zadania; once the API fails and the clip is handed over, it shows up."""
    from factory import pipeline
    from factory.autopublish import key_for
    from factory.pipeline import owner_publish_queue, plan_submissions, publish
    from factory.publishing import PublishResult
    from factory.telegram_bot import c_tasks
    from tests.test_core import _published_setup
    c, clip = _published_setup(s)
    c.platforms, c.status = ["instagram"], "active"
    sub = plan_submissions(s, clip)[0]
    a = s.get(SocialAccount, sub.account_id)
    a.publish_method = "api"
    monkeypatch.setenv(key_for("IG_TOKEN", a), "igt")
    s.flush()
    assert sub not in owner_publish_queue(s) and f"PUBLIKUJ #{sub.id}" not in c_tasks(s, [])

    class Failing:
        def publish(self, *args):
            return PublishResult(ok=False, error="rate limited")
    monkeypatch.setattr(pipeline, "get_publisher", lambda acc: Failing())
    monkeypatch.setattr("factory.notify.telegram_send_video", lambda *a, **k: False)
    publish(s, sub.id)
    assert sub in owner_publish_queue(s) and f"PUBLIKUJ #{sub.id}" in c_tasks(s, [])


def test_youtube_api_quota_hands_over_instead_of_failing(s, monkeypatch):
    from factory import pipeline
    from factory.autopublish import key_for
    from factory.pipeline import mark_published, owner_publish_queue, plan_submissions, publish, youtube_quota_left
    from tests.test_core import _published_setup
    monkeypatch.setenv("YOUTUBE_API_UPLOADS_PER_DAY", "1")
    c, clip = _published_setup(s)
    c.platforms, c.status = ["youtube"], "active"
    sub = plan_submissions(s, clip)[0]
    a = s.get(SocialAccount, sub.account_id)
    a.publish_method = "api"
    monkeypatch.setenv(key_for("YOUTUBE_REFRESH_TOKEN", a), "rt")
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "cid")
    s.flush()
    assert youtube_quota_left(s) == 1
    # another channel already used today's API upload; owner-confirmed manual posts do not count
    from factory.models import Submission
    a2 = s.query(SocialAccount).filter(SocialAccount.platform == "youtube", SocialAccount.id != a.id).first()
    other = Submission(campaign_id=c.id, marketplace=c.marketplace, clip_id=clip.id, account_id=a2.id,
                       platform="youtube", status="ready_to_publish")
    s.add(other); s.flush()
    mark_published(s, other, "https://www.youtube.com/shorts/aaaaaaaaaaa", "aaaaaaaaaaa")
    assert youtube_quota_left(s) == 0
    called = []
    monkeypatch.setattr(pipeline, "get_publisher", lambda acc: type("P", (), {"publish": lambda *x: called.append(1)})())
    monkeypatch.setattr("factory.notify.telegram_send_video", lambda *a, **k: False)
    out = publish(s, sub.id)
    assert not called and out["manual"] and "limit YouTube" in out["auto_error"]
    assert sub in owner_publish_queue(s)


def test_youtube_slots_go_to_most_valuable_posts(s, monkeypatch):
    from factory import manager
    from factory.autopublish import key_for
    from factory.models import Submission
    from factory.pipeline import youtube_api_slot
    from tests.test_core import _published_setup
    monkeypatch.setenv("YOUTUBE_API_UPLOADS_PER_DAY", "1")
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "cid")
    c, clip = _published_setup(s)
    chans = s.query(SocialAccount).filter(SocialAccount.platform == "youtube").limit(2).all()
    subs = []
    for i, a in enumerate(chans):
        a.publish_method, a.status = "api", "active"
        monkeypatch.setenv(key_for("YOUTUBE_REFRESH_TOKEN", a), "rt")
        x = Submission(campaign_id=c.id, marketplace=c.marketplace, clip_id=clip.id, account_id=a.id,
                       platform="youtube", status="ready_to_publish")
        s.add(x); subs.append(x)
    s.flush()
    value = {subs[0].id: 1.0, subs[1].id: 5.0}
    monkeypatch.setattr(manager, "publish_priority", lambda _s, x: value[x.id])
    assert youtube_api_slot(s, subs[1]) and not youtube_api_slot(s, subs[0])


def test_youtube_quota_resets_at_pacific_midnight():
    import datetime as dt
    from unittest import mock
    from factory import pipeline
    # 2026-07-01 06:30 UTC = 23:30 PDT on 30 June -> quota day started 30 June 07:00 UTC
    with mock.patch.object(pipeline, "now", lambda: dt.datetime(2026, 7, 1, 6, 30)):
        assert pipeline.youtube_quota_day_start() == dt.datetime(2026, 6, 30, 7, 0)
    with mock.patch.object(pipeline, "now", lambda: dt.datetime(2026, 7, 1, 7, 30)):
        assert pipeline.youtube_quota_day_start() == dt.datetime(2026, 7, 1, 7, 0)


def test_instagram_limit_checked_before_upload(s, tmp_path, monkeypatch):
    from factory.autopublish import InstagramPublisher
    seed(s)
    a = s.query(SocialAccount).filter(SocialAccount.platform == "instagram").first()
    monkeypatch.setenv("IG_TOKEN_" + a.label.upper().replace("-", "_"), "IGtoken")
    calls = []

    def handler(req):
        calls.append(req.url.path)
        if req.url.path.endswith("/me"):
            return httpx.Response(200, json={"user_id": "1"})
        if req.url.path.endswith("/content_publishing_limit"):
            return httpx.Response(200, json={"data": [{"quota_usage": 50, "config": {"quota_total": 50}}]})
        return httpx.Response(500)
    clip = tmp_path / "c.mp4"; clip.write_bytes(b"0")
    res = InstagramPublisher(client=httpx.Client(transport=httpx.MockTransport(handler)), poll_s=0).publish(clip, "x", a)
    assert not res.ok and "limit Instagram" in res.error and not any(p.endswith("/media") for p in calls)


def test_quota_request_draft_on_page(s):
    from fastapi.testclient import TestClient
    from factory.dashboard.app import app
    seed(s); s.commit()
    page = TestClient(app).get("/s/autopub").text
    assert "Limity automatycznej publikacji" in page and "units/day" in page and "Nie twórz kilku projektów" in page


def test_bare_link_in_telegram_is_matched(s, monkeypatch):
    from factory.pipeline import plan_submissions
    from factory.telegram_bot import c_link
    from tests.test_core import _published_setup
    c, clip = _published_setup(s)
    c.platforms = ["tiktok", "youtube"]
    subs = {x.platform: x for x in plan_submissions(s, clip)}
    s.flush()
    out = c_link(s, "Zobacz mój film! https://www.tiktok.com/@kto/video/7312345678 #fyp")
    assert "Zapisane jako #%d" % subs["tiktok"].id in out
    assert subs["tiktok"].published_url == "https://www.tiktok.com/@kto/video/7312345678"
    assert subs["youtube"].status == "ready_to_publish"
    assert "już zapisany" in c_link(s, "https://www.tiktok.com/@kto/video/7312345678") or "Nie mam" in \
        c_link(s, "https://www.tiktok.com/@kto/video/7312345678")
    assert "Nie mam" in c_link(s, "https://www.instagram.com/reel/abc/")


def test_ambiguous_link_asks_instead_of_guessing(s):
    from factory.models import Submission
    from factory.pipeline import plan_submissions
    from factory.telegram_bot import c_link
    from tests.test_core import _published_setup
    c, clip = _published_setup(s)
    c.platforms = ["tiktok"]
    first = plan_submissions(s, clip)[0]
    other_acc = s.query(SocialAccount).filter(SocialAccount.platform == "tiktok",
                                              SocialAccount.id != first.account_id).first()
    s.add(Submission(campaign_id=c.id, marketplace=c.marketplace, clip_id=clip.id, account_id=other_acc.id,
                     platform="tiktok", status="ready_to_publish"))
    s.flush()
    out = c_link(s, "https://vm.tiktok.com/ZMabc/")
    assert "Kilka klipów pasuje" in out and first.status == "ready_to_publish"


def test_hand_posted_clip_detected_by_caption(s, monkeypatch):
    import datetime as dt
    from factory.autopublish import key_for
    from factory.pipeline import detect_manual_posts, plan_submissions
    from tests.test_core import _published_setup
    c, clip = _published_setup(s)
    c.platforms = ["instagram"]
    sub = plan_submissions(s, clip)[0]
    sub.caption = "This comeback was insane 🔥 wait for the end #ad #clipping"
    from factory.models import now
    sub.scheduled_for = now() - dt.timedelta(minutes=5)
    a = s.get(SocialAccount, sub.account_id)       # connected, but the owner posts by hand
    monkeypatch.setenv(key_for("IG_TOKEN", a), "igt")
    s.flush()

    class FakeStats:
        def recent_posts(self, acc):
            return [{"id": "1", "url": "https://www.instagram.com/reel/OLD/", "caption": "something else entirely"},
                    {"id": "2", "url": "https://www.instagram.com/reel/NEW/",
                     "caption": "This comeback was INSANE 🔥 wait for the end #ad #clipping"}]
    assert detect_manual_posts(s, platform_stats=FakeStats()) == [sub.id]
    assert sub.published_url == "https://www.instagram.com/reel/NEW/" and sub.status == "awaiting_submission"


def test_telegram_pairing_code(s, monkeypatch):
    from factory import telegram_bot
    from factory.telegram_bot import handle_text, pairing_code
    monkeypatch.delenv("TELEGRAM_OWNER_ID", raising=False)
    monkeypatch.setattr("factory.config.update_env", lambda v: __import__("os").environ.update(v))
    code = pairing_code(s); s.commit()
    assert "kod parowania" in handle_text("/start", "111")
    assert "kod parowania" in handle_text("000000", "222")       # stranger guessing: no takeover
    assert "Połączono" in handle_text(f"/start {code}", "333")
    assert __import__("os").environ["TELEGRAM_OWNER_ID"] == "333"
    assert handle_text(code, "222") is None                        # owner set: strangers ignored


def test_pairing_code_rotates_after_many_wrong_guesses(s, monkeypatch):
    from factory.telegram_bot import handle_text, pairing_code
    monkeypatch.delenv("TELEGRAM_OWNER_ID", raising=False)
    code = pairing_code(s); s.commit()
    for i in range(10):
        handle_text(f"{100000 + i}" if f"{100000 + i}" != code else "1", "9")
    s.expire_all()
    assert pairing_code(s) != code


def test_setup_page_shows_pairing_code(s, monkeypatch):
    from fastapi.testclient import TestClient
    from factory.dashboard.app import app
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.delenv("TELEGRAM_OWNER_ID", raising=False)
    assert "wyślij mu ten kod" in TestClient(app).get("/s/setup").text


def test_submitted_button(s, monkeypatch):
    from factory.pipeline import mark_published, plan_submissions
    from factory.telegram_bot import c_link, handle_callback
    from tests.test_core import _published_setup
    monkeypatch.setenv("TELEGRAM_OWNER_ID", "42")
    c, clip = _published_setup(s)
    c.platforms = ["tiktok"]
    sub = plan_submissions(s, clip)[0]
    s.flush()
    r = c_link(s, "https://www.tiktok.com/@x/video/123")
    assert r.markup["inline_keyboard"][0][0]["callback_data"] == f"sub:{sub.id}"
    s.commit()
    assert handle_callback(f"sub:{sub.id}", "7") == "⛔"               # strangers cannot press it
    assert handle_callback(f"sub:{sub.id}", "42").startswith("✅")
    s.expire_all()
    assert s.get(type(sub), sub.id).status == "submitted"
    assert "już" in handle_callback(f"sub:{sub.id}", "42")
