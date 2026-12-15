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
