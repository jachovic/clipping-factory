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
import re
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
        lim = self.http.get(f"{IG_API}/{ig_id}/content_publishing_limit",
                            params={"fields": "quota_usage,config", "access_token": tok})
        if lim.status_code == 200:      # Instagram: 50 API posts per account per rolling 24 h
            d = (lim.json().get("data") or [{}])[0]
            total = (d.get("config") or {}).get("quota_total")
            if total and (d.get("quota_usage") or 0) >= total:
                return PublishResult(ok=False, error=f"limit Instagram API ({total} postów/24 h na konto) wykorzystany")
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
        "client_key": secret("TIKTOK_CLIENT_KEY") or "", "scope": "user.info.basic,user.info.stats,video.publish,video.list",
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


# =================================================================== free view statistics
_YT_ID = re.compile(r"(?:shorts/|watch\?v=|youtu\.be/)([A-Za-z0-9_-]{11})")
_TT_ID = re.compile(r"/video/(\d+)")


class PlatformStats:
    """Public counters for posts on connected accounts, read through the same official APIs (no tracker credits).
    Returns the Crayo-compatible shape {view_count, like_count, comment_count, share_count, save_count} or None
    when the platform cannot answer (not connected, missing scope, post not found) — the caller then falls back."""

    def __init__(self, client: httpx.Client | None = None):
        self.http = client or httpx.Client(timeout=30)
        self._tokens: dict[int, str | None] = {}
        self._ig_index: dict[int, dict[str, str]] = {}

    def _token(self, account: SocialAccount) -> str | None:
        if account.id not in self._tokens:
            try:
                if account.platform == "instagram":
                    tok = secret(key_for("IG_TOKEN", account))
                elif account.platform == "youtube":
                    r = self.http.post(GOOGLE_TOKEN, data={
                        "grant_type": "refresh_token", "client_id": secret("GOOGLE_CLIENT_ID"),
                        "client_secret": secret("GOOGLE_CLIENT_SECRET"),
                        "refresh_token": secret(key_for("YOUTUBE_REFRESH_TOKEN", account))})
                    tok = r.json().get("access_token") if r.status_code == 200 else None
                elif account.platform == "tiktok":
                    tok = TikTokPublisher(client=self.http)._access_token(account)
                else:
                    tok = None
            except Exception:  # noqa: BLE001 - stats are best effort; the tracker fallback still exists
                tok = None
            self._tokens[account.id] = tok
        return self._tokens[account.id]

    def stats(self, account: SocialAccount, url: str, confirmation: str = "") -> dict | None:
        if account.platform not in SUPPORTED or not connected(account):
            return None
        tok = self._token(account)
        if not tok:
            return None
        try:
            return getattr(self, f"_{account.platform}")(account, tok, url, confirmation)
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            return None

    def followers(self, account: SocialAccount) -> int | None:
        """Follower / subscriber count of a connected account (None when the platform does not answer)."""
        if account.platform not in SUPPORTED or not connected(account):
            return None
        tok = self._token(account)
        if not tok:
            return None
        try:
            if account.platform == "instagram":
                r = self.http.get(f"{IG_API}/me", params={"fields": "followers_count", "access_token": tok})
                return int(r.json()["followers_count"]) if r.status_code == 200 else None
            if account.platform == "youtube":
                r = self.http.get("https://www.googleapis.com/youtube/v3/channels",
                                  params={"part": "statistics", "mine": "true"},
                                  headers={"Authorization": f"Bearer {tok}"})
                items = r.json().get("items") if r.status_code == 200 else None
                return int(items[0]["statistics"]["subscriberCount"]) if items else None
            r = self.http.get(f"{TT_API}/user/info/", params={"fields": "follower_count"},
                              headers={"Authorization": f"Bearer {tok}"})
            user = (r.json().get("data") or {}).get("user") if r.status_code == 200 else None
            return int(user["follower_count"]) if user and user.get("follower_count") is not None else None
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            return None

    def recent_posts(self, account: SocialAccount) -> list[dict]:
        """The account's latest posts [{url, caption, id}] — used to find clips the owner posted by hand, so they
        never have to paste links back. Empty when the platform does not answer."""
        if account.platform not in SUPPORTED or not connected(account):
            return []
        tok = self._token(account)
        if not tok:
            return []
        try:
            if account.platform == "instagram":
                r = self.http.get(f"{IG_API}/me/media", params={"fields": "id,permalink,caption", "limit": 25,
                                                                 "access_token": tok})
                return [{"id": m["id"], "url": m.get("permalink"), "caption": m.get("caption") or ""}
                        for m in r.json().get("data", [])] if r.status_code == 200 else []
            if account.platform == "youtube":
                h = {"Authorization": f"Bearer {tok}"}
                ch = self.http.get("https://www.googleapis.com/youtube/v3/channels",
                                   params={"part": "contentDetails", "mine": "true"}, headers=h)
                items = ch.json().get("items") if ch.status_code == 200 else None
                if not items:
                    return []
                uploads = items[0]["contentDetails"]["relatedPlaylists"]["uploads"]
                r = self.http.get("https://www.googleapis.com/youtube/v3/playlistItems", headers=h,
                                  params={"part": "snippet", "playlistId": uploads, "maxResults": 25})
                out = []
                for it in (r.json().get("items") or []) if r.status_code == 200 else []:
                    sn = it["snippet"]
                    vid = sn["resourceId"]["videoId"]
                    out.append({"id": vid, "url": f"https://www.youtube.com/shorts/{vid}",
                                "caption": f"{sn.get('title', '')}\n{sn.get('description', '')}"})
                return out
            r = self.http.post(f"{TT_API}/video/list/", params={"fields": "id,title,video_description,share_url"},
                               headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
                               json={"max_count": 20})
            vids = (r.json().get("data") or {}).get("videos") if r.status_code == 200 else None
            return [{"id": v["id"], "url": v.get("share_url") or f"https://www.tiktok.com/@{account.username}/video/{v['id']}",
                     "caption": v.get("video_description") or v.get("title") or ""} for v in vids or []]
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            return []

    def _youtube(self, account, tok, url, confirmation):
        m = _YT_ID.search(url or "")
        vid = m.group(1) if m else confirmation
        if not vid:
            return None
        r = self.http.get("https://www.googleapis.com/youtube/v3/videos", params={"part": "statistics", "id": vid},
                          headers={"Authorization": f"Bearer {tok}"})
        items = r.json().get("items") if r.status_code == 200 else None
        if not items:
            return None
        st = items[0]["statistics"]
        num = lambda k: int(st[k]) if st.get(k) is not None else None  # noqa: E731
        return {"view_count": num("viewCount"), "like_count": num("likeCount"), "comment_count": num("commentCount")}

    def _ig_media_id(self, account, tok, url, confirmation):
        if confirmation and confirmation.isdigit():
            return confirmation
        # manually posted reel on a connected account: match its permalink against the account's recent media
        if account.id not in self._ig_index:
            r = self.http.get(f"{IG_API}/me/media", params={"fields": "id,permalink", "limit": 100, "access_token": tok})
            self._ig_index[account.id] = ({_norm(m.get("permalink", "")): m["id"] for m in r.json().get("data", [])}
                                          if r.status_code == 200 else {})
        return self._ig_index[account.id].get(_norm(url))

    def _instagram(self, account, tok, url, confirmation):
        mid = self._ig_media_id(account, tok, url, confirmation)
        if not mid:
            return None
        r = self.http.get(f"{IG_API}/{mid}/insights", params={"metric": "views,likes,comments,shares,saved",
                                                               "access_token": tok})
        if r.status_code != 200:
            return None
        vals = {d["name"]: (d.get("values") or [{}])[0].get("value") for d in r.json().get("data", [])}
        return {"view_count": vals.get("views"), "like_count": vals.get("likes"), "comment_count": vals.get("comments"),
                "share_count": vals.get("shares"), "save_count": vals.get("saved")}

    def _tiktok(self, account, tok, url, confirmation):
        m = _TT_ID.search(url or "")
        if not m:
            return None
        r = self.http.post(f"{TT_API}/video/query/",
                           params={"fields": "id,view_count,like_count,comment_count,share_count"},
                           headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
                           json={"filters": {"video_ids": [m.group(1)]}})
        vids = (r.json().get("data") or {}).get("videos") if r.status_code == 200 else None
        if not vids:
            return None   # e.g. connected before the video.list scope existed: reconnect to enable
        v = vids[0]
        return {k: v.get(k) for k in ("view_count", "like_count", "comment_count", "share_count")}


def _norm(u: str) -> str:
    return (u or "").split("?")[0].rstrip("/").lower().replace("://instagram.com", "://www.instagram.com").replace(
        "/reels/", "/reel/")


def auto_capable(account: SocialAccount) -> bool:
    return account.platform in SUPPORTED and connected(account)


def oauth_state() -> str:
    return pysecrets.token_urlsafe(24)


__all__ = ["InstagramPublisher", "TikTokPublisher", "connected", "auto_capable", "save_instagram_token",
           "refresh_instagram_tokens", "google_auth_url", "google_exchange_code", "tiktok_auth_url",
           "tiktok_exchange_code", "oauth_state", "key_for", "PlatformStats"]
