"""Account network: health of every account, overlap/risk warnings, setup checklists, and keeping a small
pipeline of planned (ready-to-create) accounts. Account creation itself is always done by the owner."""
from __future__ import annotations

import datetime as dt
import statistics
from collections import defaultdict
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import AccountMetric, SocialAccount, Submission, now
from .notify import notify
from .ops import audit

# Setup steps the owner ticks on the "Wpisz dane" page. (key, label, platforms or None = all)
CHECKLIST: list[tuple[str, str, set[str] | None]] = [
    ("created", "Konto założone (prawdziwe dane, własny e-mail)", None),
    ("avatar", "Zdjęcie profilowe z pakietu", None),
    ("bio", "Bio z pakietu", None),
    ("twofa", "Weryfikacja dwuetapowa (2FA) włączona", None),
    ("professional", "Konto profesjonalne → Twórca", {"instagram"}),
    ("banner", "Baner kanału z pakietu", {"youtube"}),
    ("phone_verified", "Kanał zweryfikowany telefonem", {"youtube"}),
    ("linked_cr", "Podłączone w Content Rewards", None),
    ("linked_clipster", "Podłączone w Clipster", {"tiktok", "instagram", "youtube", "x"}),
]
PLANNED_PIPELINE = 3            # keep this many ready-to-create accounts prepared
MAX_ACCOUNTS_PER_PLATFORM = {"youtube": 10, "tiktok": 8, "instagram": 6, "x": 4, "facebook": 3}


def checklist_for(platform: str) -> list[tuple[str, str]]:
    return [(k, label) for k, label, plats in CHECKLIST if plats is None or platform in plats]


def checklist_progress(a: SocialAccount) -> tuple[int, int]:
    items = checklist_for(a.platform)
    done = sum(1 for k, _ in items if (a.checklist or {}).get(k))
    return done, len(items)


def account_health(s: Session) -> list[dict[str, Any]]:
    accounts = list(s.scalars(select(SocialAccount).order_by(SocialAccount.platform, SocialAccount.label)))
    combo = defaultdict(list)
    for a in accounts:
        if a.status in ("registered", "active", "planned") and a.niche:
            combo[(a.platform, a.niche.lower(), a.language)].append(a.label)
    out = []
    t = now()
    for a in accounts:
        subs = list(s.scalars(select(Submission).where(Submission.account_id == a.id)
                              .order_by(Submission.published_at)))
        published = [x for x in subs if x.published_at]
        views = [x.views for x in published if x.views is not None]
        decided = [x for x in subs if x.status in ("approved", "rejected", "earning", "pending_payout", "paid")]
        rejected = sum(1 for x in decided if x.status == "rejected")
        last = published[-1].published_at if published else None
        posts_7d = sum(1 for x in published if x.published_at >= t - dt.timedelta(days=7))
        done, total = checklist_progress(a)
        flags: list[str] = []
        score = 100
        if a.status == "planned":
            flags.append("czeka na założenie")
        else:
            if not a.username:
                flags.append("brak @nazwy"); score -= 30
            if done < total:
                flags.append(f"checklista {done}/{total}"); score -= 4 * (total - done)
            if a.status in ("registered", "active") and last and (t - last).days >= 4:
                flags.append(f"brak postów od {(t - last).days} dni"); score -= 15
            if len(decided) >= 5 and rejected / len(decided) > 0.3:
                flags.append(f"dużo odrzuceń ({rejected}/{len(decided)})"); score -= 25
            if len(views) >= 10:
                recent, before = views[-5:], views[-10:-5]
                if statistics.median(before) > 0 and statistics.median(recent) < 0.5 * statistics.median(before):
                    flags.append("spadek wyświetleń o >50%"); score -= 20
            if a.metrics_updated_at is None or (t - a.metrics_updated_at).days >= 8:
                flags.append("uzupełnij statystyki tygodnia"); score -= 5
            if not a.niche:
                flags.append("brak niszy"); score -= 10
        same = combo.get((a.platform, (a.niche or "").lower(), a.language), [])
        if len(same) > 1:
            flags.append("ta sama nisza co " + ", ".join(x for x in same if x != a.label) +
                         " — różnicuj treści"); score -= 10
        out.append({"id": a.id, "label": a.label, "platform": a.platform, "username": a.username, "niche": a.niche,
                    "language": a.language, "status": a.status, "posts_7d": posts_7d, "posts_total": len(published),
                    "median_views": statistics.median(views) if views else None, "followers": a.followers,
                    "rejected": rejected, "decided": len(decided), "checklist": f"{done}/{total}",
                    "health": max(0, score), "flags": flags})
    return out


def ensure_planned_pipeline(s: Session, target: int = PLANNED_PIPELINE) -> list[str]:
    """Keep `target` ready-to-create accounts prepared from the current recommendations."""
    from .account_planner import plan_account, recommend
    planned = list(s.scalars(select(SocialAccount).where(SocialAccount.status == "planned")))
    if len(planned) >= target:
        return []
    per_platform = defaultdict(int)
    for a in s.scalars(select(SocialAccount).where(SocialAccount.status != "banned")):
        per_platform[a.platform] += 1
    taken = {(a.platform, a.niche, a.language) for a in planned}
    created = []
    for r in recommend(s, top=12):
        if len(planned) + len(created) >= target:
            break
        key = (r["platform"], r["niche"], r["language"])
        if key in taken or r["accounts_you_have"] > 0 or r["risk"]:
            continue
        if per_platform[r["platform"]] >= MAX_ACCOUNTS_PER_PLATFORM.get(r["platform"], 3):
            continue
        acc = plan_account(s, *key)
        taken.add(key)
        per_platform[r["platform"]] += 1
        created.append(acc.label)
    if created:
        notify(s, "account_plan", f"Nowe konta gotowe do założenia: {', '.join(created)}. "
                                  "Panel → 📝 Wpisz dane → Nowe konta.")
    return created


def record_metrics(s: Session, a: SocialAccount, followers: int | None, views_7d: int | None,
                   source: str = "manual") -> None:
    s.add(AccountMetric(account_id=a.id, followers=followers, views_7d=views_7d, source=source))
    if followers is not None:
        a.followers = followers
    if views_7d is not None:
        posts = max(1, sum(1 for x in s.scalars(select(Submission).where(
            Submission.account_id == a.id, Submission.published_at >= now() - dt.timedelta(days=7)))))
        a.avg_views = views_7d / posts
    a.metrics_updated_at = now()
    a.health = "good" if (a.avg_views or 0) >= 1000 else "ok" if (a.avg_views or 0) >= 200 else "weak"


def weekly_network_review(s: Session) -> dict[str, Any]:
    rows = account_health(s)
    weak = [r for r in rows if r["status"] != "planned" and r["health"] < 60]
    if weak:
        notify(s, "account_review", "Konta wymagające uwagi: " +
               "; ".join(f"{r['label']}: {', '.join(r['flags'][:2])}" for r in weak[:6]))
    audit(s, "network", "weekly_review", weak=len(weak), total=len(rows))
    return {"weak": [r["label"] for r in weak]}


def sync_connected_accounts(s: Session, platform_stats=None) -> list[str]:
    """Weekly account numbers for accounts connected through official APIs, so the owner only copies numbers by
    hand for the rest. views_7d = current public views of the posts published in the last 7 days (as last read)."""
    from .autopublish import PlatformStats, connected
    ps = platform_stats or PlatformStats()
    done = []
    for a in s.scalars(select(SocialAccount).where(SocialAccount.status.notin_(["planned", "banned"]))):
        if not connected(a):
            continue
        followers = ps.followers(a)
        recent = list(s.scalars(select(Submission).where(Submission.account_id == a.id,
                                                         Submission.published_at >= now() - dt.timedelta(days=7))))
        views = [x.views for x in recent if x.views is not None]
        views_7d = sum(views) if views else (0 if not recent else None)
        if followers is None and views_7d is None:
            continue
        record_metrics(s, a, followers, views_7d, source="platform_api")
        done.append(a.label)
    return done
