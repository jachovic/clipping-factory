"""Full campaign briefs: everything public about a campaign, turned into rules, facts and owner tasks.

Sources, all legitimate:
- the marketplace's public campaign page: short description + brand guidelines + structured requirements
  (parsed by the adapters);
- the official app-store listing the brief links to (Apple's public iTunes Lookup API; Google Play's public page
  description) — brand-authored product facts for reels;
- the part of the brief only shown to logged-in creators (reference docs, extra rules): the owner pastes it into
  the dashboard once (data/inbox/<id>/BRIEF.txt). We never log in or scrape behind a login.
"""
from __future__ import annotations

import datetime as dt
import html as htmllib
import re
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import settings
from .models import Campaign, now
from .ops import audit

BRIEF_REFRESH_DAYS = 3
BRIEFS_PER_CYCLE = 25
LOGO_EXT = (".png", ".webp", ".jpg", ".jpeg")


def inbox_dir(c: Campaign) -> Path:
    return settings.data_dir / "inbox" / str(c.id)


def owner_brief(c: Campaign) -> str:
    f = inbox_dir(c) / "BRIEF.txt"
    return f.read_text(encoding="utf-8", errors="ignore").strip() if f.exists() else ""


def full_brief(c: Campaign, limit: int = 12000) -> str:
    """Everything we know about what the brand wants, for rules extraction and AI prompts."""
    parts = [c.description or ""]
    if c.guidelines and c.guidelines.strip() not in (c.description or ""):
        parts.append("Brand guidelines:\n" + c.guidelines)
    ob = owner_brief(c)
    if ob:
        parts.append("Brief from the logged-in campaign page:\n" + ob)
    for item in (c.raw or {}).get("store_listing") or []:
        parts.append(f"Official store listing ({item.get('name', '')}):\n{item.get('description', '')[:3000]}")
    return "\n\n".join(p for p in parts if p.strip())[:limit]


def requirements(c: Campaign) -> dict[str, Any]:
    return dict((c.raw or {}).get("requirements") or {})


# ------------------------------------------------------------------ store listings
_APPLE_ID = re.compile(r"apps\.apple\.com/.*?id(\d+)")
_PLAY_ID = re.compile(r"play\.google\.com/store/apps/details\?id=([\w.]+)")


def store_listing(url: str, client: httpx.Client) -> dict[str, Any] | None:
    """Official product description for an app-store link, or None."""
    m = _APPLE_ID.search(url)
    if m:
        r = client.get("https://itunes.apple.com/lookup", params={"id": m.group(1), "country": "us"})
        r.raise_for_status()
        res = (r.json().get("results") or [None])[0]
        if not res:
            return None
        return {"store": "apple", "url": url, "name": res.get("trackName", ""), "seller": res.get("sellerName", ""),
                "genre": res.get("primaryGenreName", ""), "description": (res.get("description") or "")[:6000]}
    m = _PLAY_ID.search(url)
    if m:
        r = client.get("https://play.google.com/store/apps/details", params={"id": m.group(1), "hl": "en"})
        r.raise_for_status()
        desc = re.search(r'<meta (?:name="description"|property="og:description") content="([^"]+)"', r.text)
        title = re.search(r'<meta property="og:title" content="([^"]+)"', r.text)
        if not desc:
            return None
        return {"store": "google_play", "url": url, "name": htmllib.unescape(title.group(1)) if title else "",
                "seller": "", "genre": "", "description": htmllib.unescape(desc.group(1))[:6000]}
    return None


def refresh_store_listings(c: Campaign, client: httpx.Client) -> int:
    links = (c.raw or {}).get("product_links") or []
    got = []
    for url in links[:3]:
        try:
            item = store_listing(url, client)
        except Exception as e:  # noqa: BLE001 - optional enrichment
            audit_err = str(e)[:150]
            got.append({"url": url, "error": audit_err})
            continue
        if item:
            got.append(item)
    if got:
        c.raw = {**(c.raw or {}), "store_listing": [g for g in got if "description" in g]}
    return sum(1 for g in got if "description" in g)


# ------------------------------------------------------------------ brand logo
def campaign_logo_path(c: Campaign) -> Path | None:
    d = inbox_dir(c)
    return next((d / f"logo{e}" for e in LOGO_EXT if (d / f"logo{e}").exists()), None)


def ensure_logo(c: Campaign, client: httpx.Client) -> Path | None:
    """Campaigns that require the brand logo: use the owner's logo.png, else the brand's own logo from its
    marketplace profile (the owner can replace it any time by uploading logo.png)."""
    have = campaign_logo_path(c)
    if have or not requirements(c).get("logo_required"):
        return have
    url = (c.raw or {}).get("org_logo")
    if not url:
        return None
    ext = Path(url.split("?")[0]).suffix.lower()
    ext = ext if ext in LOGO_EXT else ".png"
    r = client.get(url)
    r.raise_for_status()
    d = inbox_dir(c)
    d.mkdir(parents=True, exist_ok=True)
    dst = d / f"logo{ext}"
    dst.write_bytes(r.content)
    return dst


# ------------------------------------------------------------------ owner tasks from requirements
def requirement_tasks(c: Campaign) -> list[str]:
    """Things only the owner can do for this campaign, in Polish (sent once when the campaign is selected)."""
    r = requirements(c)
    out = []
    if r.get("link_in_bio"):
        out.append(f"Ustaw link w bio na kontach tej kampanii: {r.get('link_in_bio_url') or 'link z briefu'}")
    if r.get("draft_caption_required"):
        out.append("Marka zatwierdza opis przed publikacją: wyślij szkic opisu w panelu kampanii i poczekaj na OK")
    if r.get("must_use_sound"):
        out.append("Wymagany oficjalny dźwięk kampanii: dodajesz go w aplikacji przy publikacji "
                   "(fabryka przekaże Ci te posty do ręcznej publikacji)")
    if r.get("oauth_required"):
        plats = ", ".join(r.get("oauth_platforms") or []) or "TikTok/Instagram"
        out.append(f"Połącz konta ({plats}) z marketplace w jego panelu (logowanie przez platformę, jednorazowo)")
    if r.get("logo_required"):
        out.append("Wymagane logo marki: fabryka wzięła logo z profilu marki — jeśli brief podaje inne, wgraj logo.png")
    if (c.raw or {}).get("locked_references") and not owner_brief(c):
        out.append("Część briefu (materiały/zasady) widać tylko po zalogowaniu: skopiuj ją do pola "
                   "„Brief po zalogowaniu” w panelu — fabryka sama wyciągnie z niej zasady i fakty")
    return out


def needs_owner_publishing(c: Campaign) -> bool:
    """Posts that need something only the app can add (the campaign's official sound) can't be API-uploaded."""
    return bool(requirements(c).get("must_use_sound"))


# ------------------------------------------------------------------ periodic refresh
def due_for_refresh(c: Campaign) -> bool:
    ts = (c.raw or {}).get("brief_fetched_at")
    return not ts or dt.datetime.fromisoformat(ts) < now() - dt.timedelta(days=BRIEF_REFRESH_DAYS)


def refresh_briefs(s: Session, limit: int = BRIEFS_PER_CYCLE, client: httpx.Client | None = None) -> dict[str, int]:
    """Re-read the full public brief of the campaigns that matter (selected first, then the best scored)."""
    from .campaigns import prefill_rules, upsert_campaign
    from .marketplaces import get_adapter
    rows = list(s.scalars(select(Campaign).where(Campaign.status == "active")
                          .order_by(Campaign.selected.desc(), Campaign.score.desc().nulls_last())))
    rows = [c for c in rows if due_for_refresh(c)][:limit]
    out = {"refreshed": 0, "store_listings": 0, "logos": 0, "failed": 0}
    own = client is None
    client = client or httpx.Client(timeout=30, follow_redirects=True, headers={"User-Agent": settings.user_agent})
    try:
        for c in rows:
            adapter = get_adapter(c.marketplace)
            try:
                if hasattr(adapter, "fetch_campaign") and c.marketplace == "content_rewards":
                    d = adapter.fetch_campaign(c.external_id)
                    if d is not None:
                        upsert_campaign(s, d)
                out["store_listings"] += refresh_store_listings(c, client)
                try:
                    if ensure_logo(c, client) is not None and requirements(c).get("logo_required"):
                        out["logos"] += 1
                except Exception as e:  # noqa: BLE001 - the owner can upload logo.png instead
                    audit(s, "briefs", "logo_download_failed", "campaign", c.id, level="warning", error=str(e)[:150])
                c.raw = {**(c.raw or {}), "brief_fetched_at": now().isoformat(timespec="minutes")}
                prefill_rules(c)
                out["refreshed"] += 1
            except Exception as e:  # noqa: BLE001 - one bad page must not stop the rest
                out["failed"] += 1
                audit(s, "briefs", "refresh_failed", "campaign", c.id, level="warning", error=str(e)[:200])
                c.raw = {**(c.raw or {}), "brief_fetched_at": now().isoformat(timespec="minutes")}
    finally:
        if own:
            client.close()
    return out
