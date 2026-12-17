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


NEW_ACCOUNT_VIEWS = 1_500      # prior: median views of a post on an account we know nothing about


def platform_cpm(c: Campaign, platform: str) -> float:
    """The campaign's rate on this specific platform (Content Rewards pays per platform), else its headline CPM."""
    for m in ((c.raw or {}).get("detail") or {}).get("payoutModel") or []:
        if m.get("platform") == platform and m.get("rate"):
            return m["rate"] / 100
    if c.payment_model == "fixed":
        return (c.fixed_reward_usd or 0) * 1000 / max(1, NEW_ACCOUNT_VIEWS)   # comparable $ per 1k views
    return c.cpm_usd or 0.0


def account_expected_views(s: Session, a: SocialAccount) -> float:
    """Typical views per post for this account: its own results shrunk toward the platform's (log scale)."""
    import math
    import statistics

    def med(where) -> tuple[float, int]:
        vals = [float(e if e is not None else v) for v, e in s.execute(
            select(Submission.views, Submission.eligible_views).where(Submission.published_at.is_not(None), where)).all()
            if (e if e is not None else v) is not None]
        return (statistics.median(vals), len(vals)) if vals else (0.0, 0)

    def blend(own: float, n: int, prior: float, k: int = 8) -> float:
        return math.exp((n * math.log1p(own) + k * math.log1p(prior)) / (n + k)) - 1

    plat, n_plat = med(Submission.platform == a.platform)
    prior = blend(plat, n_plat, NEW_ACCOUNT_VIEWS) if n_plat else NEW_ACCOUNT_VIEWS
    own, n_own = med(Submission.account_id == a.id)
    if not n_own and a.avg_views:          # weekly stats typed in by the owner
        own, n_own = a.avg_views, 3
    return blend(own, n_own, prior) if n_own else prior


def expected_value_per_post(s: Session, a: SocialAccount, c: Campaign) -> float:
    from .campaigns import payable_share
    return _ev_raw(s, a, c) * payable_share(c)


def _ev_raw(s: Session, a: SocialAccount, c: Campaign) -> float:
    from .campaigns import clip_gross
    views = account_expected_views(s, a)
    rate = platform_cpm(c, a.platform)
    if c.payment_model == "cpm" and rate:
        gross = views * rate / 1000
        if c.min_payout_usd and gross < c.min_payout_usd:
            gross *= 0.3          # often below the payout threshold -> only the better posts earn
        if c.max_payout_per_video_usd:
            gross = min(gross, c.max_payout_per_video_usd)
        return gross
    return clip_gross(c, int(views))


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
            ev = expected_value_per_post(s, a, c)
            # expected $ per post drives the choice; niche fit and current load adjust it
            key = (0.2 + ev) * (1 + 0.15 * fit) / (1 + 0.3 * load.get(a.id, 0))
            candidates.append((key, a, f"{why}; ~${ev:.2f}/post"))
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


COUNTRY_TZ = {"US": "America/New_York", "CA": "America/Toronto", "GB": "Europe/London", "UK": "Europe/London",
              "AU": "Australia/Sydney", "PL": "Europe/Warsaw", "DE": "Europe/Berlin", "FR": "Europe/Paris",
              "ES": "Europe/Madrid", "MX": "America/Mexico_City", "BR": "America/Sao_Paulo", "IN": "Asia/Kolkata",
              "PH": "Asia/Manila"}
LANGUAGE_TZ = {"en": "America/New_York", "pl": "Europe/Warsaw", "de": "Europe/Berlin", "fr": "Europe/Paris",
               "es": "America/Mexico_City", "pt": "America/Sao_Paulo", "it": "Europe/Rome", "hi": "Asia/Kolkata"}


def auto_posts(a: SocialAccount | None) -> bool:
    """Posts on this account are uploaded by the factory itself (so they can go out at night)."""
    if a is None or a.publish_method != "api":
        return False
    from .autopublish import auto_capable
    return auto_capable(a)


def audience_tz(a: SocialAccount) -> str:
    """Where this account's viewers live: explicit account geography, else its language's main market."""
    geo = (a.geography or "").strip().upper()
    if geo in COUNTRY_TZ:
        return COUNTRY_TZ[geo]
    if "/" in geo:                       # an IANA zone typed directly
        return a.geography.strip()
    return LANGUAGE_TZ.get((a.language or "en").lower(), posting_window()[0])


def window_for(a: SocialAccount | None) -> tuple[str, int, int]:
    """Manual accounts: the owner's waking window. Auto-publishing accounts: the audience's prime time
    (AUDIENCE_POST_WINDOW, audience-local, default 11-23), whatever the hour is in Poland."""
    if not auto_posts(a):
        return posting_window()
    import os
    try:
        start, end = (int(x) for x in os.environ.get("AUDIENCE_POST_WINDOW", "11-23").split("-"))
    except ValueError:
        start, end = 11, 23
    return audience_tz(a), max(0, min(23, start)), max(1, min(24, end))


def into_window(t: dt.datetime, a: SocialAccount | None = None, hours: set[int] | None = None) -> dt.datetime:
    """Move a naive-UTC time forward into the account's posting window (and, when given, into the learned best
    hours inside it)."""
    from zoneinfo import ZoneInfo
    tzname, start, end = window_for(a)
    try:
        tz = ZoneInfo(tzname)
    except Exception:  # noqa: BLE001 - unknown zone / missing tzdata: don't block publishing
        return t
    allowed = set(range(start, end))
    if hours and allowed & hours:
        allowed &= hours
    local = t.replace(tzinfo=dt.timezone.utc).astimezone(tz)
    if local.hour in allowed:
        return t
    probe = local.replace(minute=0, second=0, microsecond=0)
    for _ in range(72):
        probe = (probe + dt.timedelta(hours=1)).astimezone(tz)
        if probe.hour in allowed:
            return probe.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return t


def _local_date(t: dt.datetime, a: SocialAccount | None = None):
    from zoneinfo import ZoneInfo
    tzname = window_for(a)[0]
    try:
        return t.replace(tzinfo=dt.timezone.utc).astimezone(ZoneInfo(tzname)).date()
    except Exception:  # noqa: BLE001
        return t.date()


_BEST_CACHE: dict[tuple, tuple[float, set[int] | None]] = {}
BUCKET_H = 3


def best_hours(s: Session, a: SocialAccount, min_posts: int = 40, min_bucket: int = 6) -> set[int] | None:
    """Learn when this platform's posts (on auto accounts, in the same audience time zone) get the most views.
    Views are compared to each account's own median, so big accounts don't dominate. Returns the audience-local
    hours of the better half of 3-hour buckets, or None while there is too little data (then: whole window)."""
    import math
    import time
    from statistics import median
    from zoneinfo import ZoneInfo
    tzname = audience_tz(a)
    key = (a.platform, tzname)
    hit = _BEST_CACHE.get(key)
    if hit and time.monotonic() - hit[0] < 600:
        return hit[1]
    cutoff_old, cutoff_new = now() - dt.timedelta(days=60), now() - dt.timedelta(hours=48)
    rows = s.execute(select(Submission.account_id, Submission.published_at, Submission.views).where(
        Submission.platform == a.platform, Submission.views.is_not(None),
        Submission.published_at >= cutoff_old, Submission.published_at <= cutoff_new)).all()
    accs = {x.id: x for x in s.scalars(select(SocialAccount).where(
        SocialAccount.id.in_({r[0] for r in rows})))} if rows else {}
    rows = [r for r in rows if accs.get(r[0]) is not None and auto_posts(accs[r[0]])
            and audience_tz(accs[r[0]]) == tzname]
    result = None
    if len(rows) >= min_posts:
        by_acc: dict[int, list[float]] = {}
        for acc_id, _, v in rows:
            by_acc.setdefault(acc_id, []).append(math.log1p(v))
        base = {k: median(v) for k, v in by_acc.items()}
        tz = ZoneInfo(tzname)
        buckets: dict[int, list[float]] = {}
        for acc_id, at, v in rows:
            h = at.replace(tzinfo=dt.timezone.utc).astimezone(tz).hour
            buckets.setdefault(h // BUCKET_H, []).append(math.log1p(v) - base[acc_id])
        scored = sorted(((sum(v) / len(v), b) for b, v in buckets.items() if len(v) >= min_bucket), reverse=True)
        if len(scored) >= 2:
            keep = scored[:max(1, len(scored) // 2)]
            result = {b * BUCKET_H + i for _, b in keep for i in range(BUCKET_H)}
    _BEST_CACHE[key] = (time.monotonic(), result)
    return result


def next_slot(s: Session, a: SocialAccount, min_gap_h: float = 3.0, explore: float = 0.2) -> dt.datetime:
    """Next publish time for an account: inside its window (owner's for manual accounts, audience prime time for
    auto-publishing ones, narrowed to learned best hours except for an `explore` share of posts that keeps testing
    other hours), >= min_gap_h after the previous post, and never more posts on one local day than the cap."""
    import random
    hours = None
    if auto_posts(a) and random.random() >= explore:
        hours = best_hours(s, a)
    last = s.scalar(select(func.max(Submission.scheduled_for)).where(Submission.account_id == a.id))
    t = now()
    cand = into_window(max(t, last + dt.timedelta(hours=min_gap_h)) if last else t, a, hours)
    planned = [x for (x,) in s.execute(select(Submission.scheduled_for).where(
        Submission.account_id == a.id, Submission.scheduled_for >= t - dt.timedelta(days=1),
        Submission.status.not_in(["planned"])))]
    per_day: dict = {}
    for x in planned:
        if x is not None:
            d = _local_date(x, a)
            per_day[d] = per_day.get(d, 0) + 1
    cap = daily_cap(a)
    for _ in range(60):                      # look ahead up to 60 days
        if per_day.get(_local_date(cand, a), 0) < cap:
            return cand
        # roll to the next local day's window
        from zoneinfo import ZoneInfo
        try:
            tz = ZoneInfo(window_for(a)[0])
            loc = cand.replace(tzinfo=dt.timezone.utc).astimezone(tz)
            nxt = (loc.replace(hour=0, minute=0, second=0, microsecond=0) + dt.timedelta(days=1)).replace(tzinfo=None)
            cand = into_window(nxt.replace(tzinfo=tz).astimezone(dt.timezone.utc).replace(tzinfo=None), a, hours)
        except Exception:  # noqa: BLE001
            cand = into_window(cand + dt.timedelta(days=1), a, hours)
    return cand


def split_by_capacity(s: Session, subs: list[Submission]) -> tuple[list[Submission], list[Submission]]:
    """Given publish tasks in priority order: which can be posted today without exceeding any account's daily
    cap (incl. what was already posted today), and which should wait (e.g. a missed day's backlog)."""
    used: dict[int, int] = {}
    now_list, later = [], []
    for x in subs:
        a = s.get(SocialAccount, x.account_id)
        if a is None:
            continue
        if x.account_id not in used:
            used[x.account_id] = posts_today(s, a.id)
        if used[x.account_id] < daily_cap(a):
            used[x.account_id] += 1
            now_list.append(x)
        else:
            later.append(x)
    return now_list, later
