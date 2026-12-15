"""Automatic publishing through official platform APIs only (no browser bots: those break platform terms and get
account networks banned).

Instagram  — Instagram API with Instagram Login: REELS container with resumable upload to rupload.facebook.com,
             then media_publish. Works in a Meta app's Development mode for accounts added as Instagram testers.
             Token per account (generated in the Meta App Dashboard), stored as IG_TOKEN_<LABEL>; long-lived tokens
             (60 days) are refreshed automatically.
YouTube    — Data API v3 videos.insert via OAuth (loopback redirect to this dashboard). Refresh token per channel:
             YOUTUBE_REFRESH_TOKEN_<LABEL>. Uploads from an unverified Google project may be forced private until the
             project passes YouTube's API audit; that is detected and reported.
TikTok     — Content Posting API, Direct Post (video.publish). Until TikTok audits the app, posts can only be
             private (SELF_ONLY) — detected and reported. Tokens: TIKTOK_REFRESH_TOKEN_<LABEL>.
X          — not automated (video upload needs a paid API plan): stays manual.

Secrets live only in .env (via config.update_env); nothing secret is logged or stored in the database.
"""
from __future__ import annotations

import base64
import hashlib
import secrets as pysecrets
import time
from pathlib import Path
from urllib.parse import urlencode

import httpx

from .config import secret, update_env
from .models import SocialAccount
from .publishing import PublishResult

IG_API = "https://graph.instagram.com/v21.0"
IG_RUPLOAD = "https://rupload.facebook.com/ig-api-upload/v21.0"
GOOGLE_AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
YT_SCOPE = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly"
TT_AUTH = "https://www.tiktok.com/v2/auth/authorize/"
TT_TOKEN = "https://open.tiktokapis.com/v2/oauth/token/"
TT_API = "https://open.tiktokapis.com/v2"

SUPPORTED = {"instagram", "youtube", "tiktok"}


def key_for(prefix: str, account: SocialAccount) -> str:
    return f"{prefix}_{account.label.upper().replace('-', '_')}"


def connected(account: SocialAccount) -> bool:
    if account.platform == "instagram":
        return bool(secret(key_for("IG_TOKEN", account)))
    if account.platform == "youtube":
        return bool(secret(key_for("YOUTUBE_REFRESH_TOKEN", account)) and secret("GOOGLE_CLIENT_ID"))
    if account.platform == "tiktok":
        return bool(secret(key_for("TIKTOK_REFRESH_TOKEN", account)) and secret("TIKTOK_CLIENT_KEY"))
    return False


# =================================================================== Instagram
class InstagramPublisher:
    def __init__(self, client: httpx.Client | None = None, poll_s: float = 5.0):
        self.http = client or httpx.Client(timeout=120)
        self.poll_s = poll_s

    def publish(self, path: Path, caption: str, account: SocialAccount) -> PublishResult:
        tok = secret(key_for("IG_TOKEN", account))
        if not tok:
            return PublishResult(ok=False, manual_task="Instagram not connected", error="no IG token")
        me = self.http.get(f"{IG_API}/me", params={"fields": "user_id,username", "access_token": tok})
        if me.status_code != 200:
            return PublishResult(ok=False, error=f"token rejected (HTTP {me.status_code}) — reconnect the account")
        ig_id = me.json().get("user_id") or me.json().get("id")
        c = self.http.post(f"{IG_API}/{ig_id}/media", data={"media_type": "REELS", "upload_type": "resumable",
                                                             "caption": caption[:2200], "access_token": tok})
        if c.status_code != 200:
            return PublishResult(ok=False, error=f"container HTTP {c.status_code}: {c.text[:200]}")
        container = c.json()["id"]
        data = path.read_bytes()
        up = self.http.post(f"{IG_RUPLOAD}/{container}", content=data,
                            headers={"Authorization": f"OAuth {tok}", "offset": "0", "file_size": str(len(data))})
        if up.status_code != 200:
            return PublishResult(ok=False, error=f"upload HTTP {up.status_code}: {up.text[:200]}")
        for _ in range(120):                       # processing usually takes < 2 min
            st = self.http.get(f"{IG_API}/{container}", params={"fields": "status_code", "access_token": tok}).json()
            code = st.get("status_code")
            if code == "FINISHED":
                break
            if code in ("ERROR", "EXPIRED"):
                return PublishResult(ok=False, error=f"Instagram processing {code}")
            time.sleep(self.poll_s)
        else:
            return PublishResult(ok=False, error="Instagram processing timed out")
        pub = self.http.post(f"{IG_API}/{ig_id}/media_publish", data={"creation_id": container, "access_token": tok})
        if pub.status_code != 200:
            return PublishResult(ok=False, error=f"publish HTTP {pub.status_code}: {pub.text[:200]}")
        media_id = pub.json()["id"]
        link = self.http.get(f"{IG_API}/{media_id}", params={"fields": "permalink", "access_token": tok}).json()
        return PublishResult(ok=True, url=link.get("permalink") or f"https://www.instagram.com/reel/{media_id}/",
                             confirmation=str(media_id))


def save_instagram_token(account: SocialAccount, short_or_long_token: str, client: httpx.Client | None = None) -> str:
    """Store an Instagram token for the account; exchanges a short-lived token for a 60-day one when an app secret
    is configured. Returns the @username it belongs to (to confirm the right account was connected)."""
    http = client or httpx.Client(timeout=30)
    tok = short_or_long_token.strip()
    app_secret = secret("INSTAGRAM_APP_SECRET")
    if app_secret:
        r = http.get("https://graph.instagram.com/access_token",
                     params={"grant_type": "ig_exchange_token", "client_secret": app_secret, "access_token": tok})
        if r.status_code == 200 and r.json().get("access_token"):
            tok = r.json()["access_token"]
    me = http.get(f"{IG_API}/me", params={"fields": "user_id,username", "access_token": tok})
    if me.status_code != 200:
        raise ValueError(f"Instagram odrzucił token (HTTP {me.status_code})")
    update_env({key_for("IG_TOKEN", account): tok})
    return me.json().get("username", "")


def refresh_instagram_tokens(accounts: list[SocialAccount], client: httpx.Client | None = None) -> int:
    """Long-lived tokens last 60 days; refreshing extends them (run daily)."""
    http = client or httpx.Client(timeout=30)
    n = 0
    for a in accounts:
        tok = secret(key_for("IG_TOKEN", a))
        if not tok:
            continue
        r = http.get("https://graph.instagram.com/refresh_access_token",
                     params={"grant_type": "ig_refresh_token", "access_token": tok})
        if r.status_code == 200 and r.json().get("access_token"):
            update_env({key_for("IG_TOKEN", a): r.json()["access_token"]})
            n += 1
    return n


# ===================================================================== YouTube
def google_auth_url(redirect_uri: str, state: str) -> str:
    return GOOGLE_AUTH + "?" + urlencode({
        "client_id": secret("GOOGLE_CLIENT_ID") or "", "redirect_uri": redirect_uri, "response_type": "code",
        "scope": YT_SCOPE, "access_type": "offline", "prompt": "consent select_account", "state": state})


def google_exchange_code(account: SocialAccount, code: str, redirect_uri: str,
                         client: httpx.Client | None = None) -> str:
    """Exchange the OAuth code, store the refresh token, return the channel title (to confirm the channel)."""
    http = client or httpx.Client(timeout=30)
    r = http.post(GOOGLE_TOKEN, data={"code": code, "client_id": secret("GOOGLE_CLIENT_ID"),
                                      "client_secret": secret("GOOGLE_CLIENT_SECRET"), "redirect_uri": redirect_uri,
                                      "grant_type": "authorization_code"})
    if r.status_code != 200:
        raise ValueError(f"Google odrzucił kod (HTTP {r.status_code})")
    body = r.json()
    if not body.get("refresh_token"):
        raise ValueError("Google nie zwrócił refresh tokenu — usuń dostęp aplikacji w koncie Google i połącz ponownie")
    update_env({key_for("YOUTUBE_REFRESH_TOKEN", account): body["refresh_token"]})
    ch = http.get("https://www.googleapis.com/youtube/v3/channels", params={"part": "snippet", "mine": "true"},
                  headers={"Authorization": f"Bearer {body['access_token']}"})
    items = ch.json().get("items", []) if ch.status_code == 200 else []
    return items[0]["snippet"]["title"] if items else ""


# ====================================================================== TikTok
def _pkce() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(pysecrets.token_bytes(48)).decode().rstrip("=")
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def tiktok_auth_url(redirect_uri: str, state: str) -> tuple[str, str]:
    verifier, challenge = _pkce()
    url = TT_AUTH + "?" + urlencode({
        "client_key": secret("TIKTOK_CLIENT_KEY") or "", "scope": "user.info.basic,video.publish",
        "response_type": "code", "redirect_uri": redirect_uri, "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256"})
    return url, verifier


def tiktok_exchange_code(account: SocialAccount, code: str, redirect_uri: str, verifier: str,
                         client: httpx.Client | None = None) -> None:
    http = client or httpx.Client(timeout=30)
    r = http.post(TT_TOKEN, data={"client_key": secret("TIKTOK_CLIENT_KEY"), "client_secret": secret("TIKTOK_CLIENT_SECRET"),
                                  "code": code, "grant_type": "authorization_code", "redirect_uri": redirect_uri,
                                  "code_verifier": verifier})
    if r.status_code != 200 or not r.json().get("refresh_token"):
        raise ValueError(f"TikTok odrzucił kod (HTTP {r.status_code})")
    update_env({key_for("TIKTOK_REFRESH_TOKEN", account): r.json()["refresh_token"]})


class TikTokPublisher:
    def __init__(self, client: httpx.Client | None = None, poll_s: float = 5.0):
        self.http = client or httpx.Client(timeout=120)
        self.poll_s = poll_s

    def _access_token(self, account: SocialAccount) -> str:
        r = self.http.post(TT_TOKEN, data={"client_key": secret("TIKTOK_CLIENT_KEY"),
                                           "client_secret": secret("TIKTOK_CLIENT_SECRET"),
                                           "grant_type": "refresh_token",
                                           "refresh_token": secret(key_for("TIKTOK_REFRESH_TOKEN", account))})
        r.raise_for_status()
        body = r.json()
        if body.get("refresh_token"):
            update_env({key_for("TIKTOK_REFRESH_TOKEN", account): body["refresh_token"]})
        return body["access_token"]

    def publish(self, path: Path, caption: str, account: SocialAccount) -> PublishResult:
        try:
            tok = self._access_token(account)
        except Exception as e:  # noqa: BLE001
            return PublishResult(ok=False, error=f"TikTok token refresh failed: {type(e).__name__}")
        h = {"Authorization": f"Bearer {tok}", "Content-Type": "application/json; charset=UTF-8"}
        info = self.http.post(f"{TT_API}/post/publish/creator_info/query/", headers=h).json().get("data", {})
        options = info.get("privacy_level_options") or []
        privacy = "PUBLIC_TO_EVERYONE" if "PUBLIC_TO_EVERYONE" in options else (options[0] if options else "SELF_ONLY")
        size = path.stat().st_size
        init = self.http.post(f"{TT_API}/post/publish/video/init/", headers=h, json={
            "post_info": {"title": caption[:2200], "privacy_level": privacy, "disable_comment": False},
            "source_info": {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": size, "total_chunk_count": 1}})
        body = init.json()
        if init.status_code != 200 or body.get("error", {}).get("code") not in (None, "ok"):
            err = body.get("error", {})
            hint = " (aplikacja TikTok przed audytem: tylko konta prywatne)" if "unaudited" in str(err).lower() else ""
            return PublishResult(ok=False, error=f"TikTok init: {err.get('code')} {err.get('message', '')[:120]}{hint}")
        data = body["data"]
        up = self.http.put(data["upload_url"], content=path.read_bytes(),
                           headers={"Content-Type": "video/mp4", "Content-Range": f"bytes 0-{size - 1}/{size}"})
        if up.status_code not in (200, 201):
            return PublishResult(ok=False, error=f"TikTok upload HTTP {up.status_code}")
        for _ in range(120):
            st = self.http.post(f"{TT_API}/post/publish/status/fetch/", headers=h,
                                json={"publish_id": data["publish_id"]}).json().get("data", {})
            if st.get("status") == "PUBLISH_COMPLETE":
                post_ids = st.get("publicaly_available_post_id") or st.get("publicly_available_post_id") or []
                if privacy != "PUBLIC_TO_EVERYONE" or not post_ids:
                    return PublishResult(ok=False, error="TikTok opublikował prywatnie (aplikacja przed audytem TikToka) — "
                                                         "ustaw post jako publiczny w aplikacji i wklej link ręcznie")
                handle = account.username or ""
                return PublishResult(ok=True, url=f"https://www.tiktok.com/@{handle}/video/{post_ids[0]}",
                                     confirmation=data["publish_id"])
            if st.get("status") == "FAILED":
                return PublishResult(ok=False, error=f"TikTok publish failed: {st.get('fail_reason', '')}")
            time.sleep(self.poll_s)
        return PublishResult(ok=False, error="TikTok publish timed out")


def auto_capable(account: SocialAccount) -> bool:
    return account.platform in SUPPORTED and connected(account)


def oauth_state() -> str:
    return pysecrets.token_urlsafe(24)


__all__ = ["InstagramPublisher", "TikTokPublisher", "connected", "auto_capable", "save_instagram_token",
           "refresh_instagram_tokens", "google_auth_url", "google_exchange_code", "tiktok_auth_url",
           "tiktok_exchange_code", "oauth_state", "key_for"]
