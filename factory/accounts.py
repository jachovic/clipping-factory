"""Social Account Manager: account registry helpers and the campaign<->account assignment algorithm."""
from __future__ import annotations

import datetime as dt

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import Assignment, Campaign, SocialAccount, Submission, now
from .ops import audit

MAX_CAMPAIGNS_PER_ACCOUNT = 3      # keeps each account's niche coherent
MAX_ACCOUNTS_PER_CAMPAIGN = 3      # never throw every account at one campaign


def account_fit(a: SocialAccount, c: Campaign) -> tuple[float, str]:
    """0 means ineligible. Higher is better."""
    if a.platform not in (c.platforms or []):
        return 0, "platform not accepted"
    if a.status not in ("registered", "active"):
        return 0, f"account {a.status}"
    if c.language and a.language and a.language != c.language:
        return 0, f"language {a.language} != {c.language}"
    if c.marketplace in ("clipster",) and c.marketplace not in (a.marketplaces or []) and a.marketplaces:
        return 0, "not linked on marketplace"
    score = 1.0
    reasons = []
    if a.niche:
        from .account_planner import niche_of
        if a.niche.lower() == niche_of(c) or a.niche.lower() in f"{c.category} {c.name}".lower():
            score += 3
            reasons.append("niche match")
        else:
            score -= 0.5          # keep each account's feed coherent: off-niche only when nothing fits better
    if a.avg_views:
        score += min(2.0, a.avg_views / 5000)
        reasons.append(f"avg views {a.avg_views:.0f}")
    if a.health == "good":
        score += 1
    if a.auth_status == "connected":
        score += 0.5
        reasons.append("API publishing")
    return score, ", ".join(reasons) or "eligible"


def assign_accounts(s: Session, c: Campaign) -> list[Assignment]:
    existing = list(s.scalars(select(Assignment).where(Assignment.campaign_id == c.id, Assignment.active)))
    if len(existing) >= MAX_ACCOUNTS_PER_CAMPAIGN:
        return existing
    load = dict(s.execute(select(Assignment.account_id, func.count()).where(Assignment.active)
                          .group_by(Assignment.account_id)).all())
    taken = {a.account_id for a in existing}
    candidates = []
    for a in s.scalars(select(SocialAccount)):
        if a.id in taken or load.get(a.id, 0) >= MAX_CAMPAIGNS_PER_ACCOUNT:
            continue
        fit, why = account_fit(a, c)
        if fit > 0:
            candidates.append((fit - 0.3 * load.get(a.id, 0), a, why))
    candidates.sort(key=lambda t: t[0], reverse=True)
    # one account per platform first (spread), then fill
    chosen, platforms = [], set()
    for fit, a, why in candidates:
        if a.platform not in platforms:
            chosen.append((a, why)); platforms.add(a.platform)
    for fit, a, why in candidates:
        if all(a is not x for x, _ in chosen):
            chosen.append((a, why))
    out = existing[:]
    for a, why in chosen[: MAX_ACCOUNTS_PER_CAMPAIGN - len(existing)]:
        asg = Assignment(campaign_id=c.id, account_id=a.id, reason=why)
        s.add(asg)
        out.append(asg)
        audit(s, "manager", "assign_account", "campaign", c.id, account=a.label, reason=why)
    s.flush()
    return out


def posts_today(s: Session, account_id: int) -> int:
    start = now().replace(hour=0, minute=0, second=0, microsecond=0)
    return s.scalar(select(func.count()).select_from(Submission).where(
        Submission.account_id == account_id, Submission.published_at >= start)) or 0


def daily_cap(a: SocialAccount) -> int:
    """Warm-up for new accounts: 1 post/day for the first 3 days, 2/day until day 14, then the normal cap."""
    if a.created_on is not None:
        age = (now() - a.created_on).days
        if age < 3:
            return 1
        if age < 14:
            return min(2, a.daily_post_cap)
    return a.daily_post_cap


def account_has_capacity(s: Session, a: SocialAccount) -> bool:
    return posts_today(s, a.id) < daily_cap(a)


def posting_window() -> tuple[str, int, int]:
    """Owner's time zone and the local hours in which publish tasks may be sent (default Europe/Warsaw 9-23)."""
    import os
    tz = os.environ.get("OWNER_TIMEZONE", "Europe/Warsaw") or "Europe/Warsaw"
    try:
        start, end = (int(x) for x in os.environ.get("POST_WINDOW", "9-23").split("-"))
    except ValueError:
        start, end = 9, 23
    return tz, max(0, min(23, start)), max(1, min(24, end))


def into_window(t: dt.datetime) -> dt.datetime:
    """Move a naive-UTC time forward into the owner's posting window."""
    from zoneinfo import ZoneInfo
    tzname, start, end = posting_window()
    try:
        tz = ZoneInfo(tzname)
    except Exception:  # noqa: BLE001 - unknown zone / missing tzdata: don't block publishing
        return t
    local = t.replace(tzinfo=dt.timezone.utc).astimezone(tz)
    if start <= local.hour < end:
        return t
    day = local.date() if local.hour < start else local.date() + dt.timedelta(days=1)
    nxt = dt.datetime(day.year, day.month, day.day, start, 0, tzinfo=tz)
    return nxt.astimezone(dt.timezone.utc).replace(tzinfo=None)


def next_slot(s: Session, a: SocialAccount, min_gap_h: float = 3.0) -> dt.datetime:
    last = s.scalar(select(func.max(Submission.scheduled_for)).where(Submission.account_id == a.id))
    t = now()
    return into_window(max(t, last + dt.timedelta(hours=min_gap_h)) if last else t)
