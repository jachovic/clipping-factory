"""Campaign Intelligence Engine: ingest, change detection, scoring and profitability."""
from __future__ import annotations

import datetime as dt
import math
import re
from dataclasses import asdict
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .marketplaces import ADAPTERS, CampaignData, get_adapter
from .models import Campaign, CampaignEvent, SocialAccount, Submission, now
from .notify import notify
from .ops import audit

TRACKED_FIELDS = ("cpm_usd", "cpm_max_usd", "fixed_reward_usd", "max_payout_per_video_usd", "min_payout_usd",
                  "status", "requires_application", "platforms", "budget_total_usd")

# ------------------------------------------------------------------ language
_STOP = {
    "en": {"the", "and", "you", "with", "for", "this", "must", "your", "from", "clip", "clips"},
    "fr": {"le", "la", "les", "et", "vous", "avec", "pour", "des", "une", "est", "campagne"},
    "es": {"el", "los", "las", "y", "con", "para", "una", "que", "del", "campaña"},
    "de": {"der", "die", "das", "und", "mit", "für", "nicht", "ist", "ein", "eine"},
    "pt": {"o", "os", "as", "e", "com", "para", "uma", "não", "do", "da", "campanha"},
    "pl": {"i", "w", "z", "na", "nie", "się", "jest", "dla", "oraz", "kampania"},
}


_LANG_NAMES = {"arabic": "ar", "spanish": "es", "español": "es", "french": "fr", "français": "fr", "german": "de",
               "deutsch": "de", "portuguese": "pt", "brazil": "pt", "polish": "pl", "polski": "pl", "hindi": "hi",
               "italian": "it", "turkish": "tr", "russian": "ru", "japanese": "ja", "korean": "ko"}
_SCRIPTS = [(r"[\u0600-\u06ff]", "ar"), (r"[\u0400-\u04ff]", "ru"), (r"[\u3040-\u30ff]", "ja"),
            (r"[\uac00-\ud7af]", "ko"), (r"[\u0900-\u097f]", "hi"), (r"[\u4e00-\u9fff]", "zh")]


def detect_language(name: str, description: str) -> str:
    low = name.lower()
    for word, code in _LANG_NAMES.items():
        if re.search(rf"\b{word}\b", low):
            return code
    for pat, code in _SCRIPTS:
        if len(re.findall(pat, f"{name} {description}")) >= 10:
            return code
    m = re.match(r"^\s*\[?(FR|ES|DE|PT|PL|IT|BR)\]?\s", name)
    if m:
        return {"BR": "pt"}.get(m.group(1), m.group(1).lower())
    words = re.findall(r"[a-zà-ÿąćęłńóśźż]+", f"{name} {description}".lower())
    if len(words) < 5:
        return ""
    scores = {lang: sum(w in stop for w in words) for lang, stop in _STOP.items()}
    best = max(scores, key=scores.get)
    return best if scores[best] >= 2 else ""


# ------------------------------------------------------------- brief rules
_HASHTAG = re.compile(r"(?<![\w#&/])#([A-Za-z][A-Za-z0-9_]{1,39})\b")
_MENTION = re.compile(r"(?<![\w@./])@([A-Za-z0-9_.]{2,30}[A-Za-z0-9_])")
_UNIT = r"(s|sec|secs|seconds?|sek|sekund|min|mins|minutes?)"


def _secs(n: str, unit: str) -> float:
    return float(n) * (60 if unit.lower().startswith("min") else 1)


_TS = r"(\d{1,2}:\d{2}(?::\d{2})?)"


def _ts(v: str) -> float:
    parts = [float(x) for x in v.split(":")]
    return parts[0] * 3600 + parts[1] * 60 + parts[2] if len(parts) == 3 else parts[0] * 60 + parts[1]


def extract_window(text: str) -> list[float | None] | None:
    """Allowed part of the source, e.g. 'any footage from 2:56:29 until the end', 'between 10:00 and 45:30'."""
    low = (text or "").lower()
    m = re.search(rf"(?:from|after|starting at|starts at)\s*{_TS}\s*(?:until|till|to|-|–)?\s*(?:the\s+)?(?:end|{_TS})?", low)
    if m:
        end = _ts(m.group(2)) if m.group(2) else None
        return [_ts(m.group(1)), end]
    m = re.search(rf"between\s*{_TS}\s*(?:and|-|–)\s*{_TS}", low)
    if m:
        return [_ts(m.group(1)), _ts(m.group(2))]
    return None


def parse_window(value: str) -> list[float | None] | None:
    """Owner's form input: '2:56:29-' or '10:00-45:30' or '' (whole video)."""
    v = (value or "").strip().replace(" ", "").replace("–", "-")
    if not v:
        return None
    m = re.fullmatch(rf"{_TS}-{_TS}?", v)
    if not m:
        return None
    return [_ts(m.group(1)), _ts(m.group(2)) if m.group(2) else None]


def fmt_window(w: list[float | None] | None) -> str:
    if not w:
        return ""
    f = lambda x: f"{int(x // 3600)}:{int(x % 3600 // 60):02d}:{int(x % 60):02d}"  # noqa: E731
    return f"{f(w[0])}-{f(w[1]) if w[1] is not None else ''}"


_MUST_LINE = re.compile(r"\b(always|must|required|mandatory|include|use the|add the|tag us)\b", re.I)
_OPTIONAL_LINE = re.compile(r"\b(optional|suggest\w*|ideas?|examples?|e\.g\.|template\w*|bonus|for example)\b", re.I)


def extract_rules(text: str) -> dict[str, Any]:
    """Best-effort rules from a brief's text. Only a suggestion: the owner confirms on the setup page."""
    t = text or ""
    out: dict[str, Any] = {"hashtags": [], "mentions": [], "disclosures": [], "min_s": None, "max_s": None}
    lines = t.splitlines() or [t]
    # long brand guidelines list optional hashtags and caption *examples* too: when the brief says which tags are
    # mandatory ("Always include: #X and #ad"), only those are required; optional/example lines never are
    must = [ln for ln in lines if "#" in ln and _MUST_LINE.search(ln) and not _OPTIONAL_LINE.search(ln)]
    pool, in_optional = [], False
    for ln in lines:            # lines under an "EXAMPLES" / "CAPTION TEMPLATES" / "Optional:" heading don't count
        s_ln = ln.strip()
        if s_ln and (s_ln.endswith(":") or (len(s_ln) <= 60 and s_ln.upper() == s_ln and any(ch.isalpha() for ch in s_ln))):
            in_optional = bool(_OPTIONAL_LINE.search(s_ln))
            if not in_optional and "#" in s_ln:
                pool.append(ln)
            continue
        if not in_optional and not _OPTIONAL_LINE.search(ln):
            pool.append(ln)
    pool = must or pool
    for h in _HASHTAG.findall("\n".join(pool)):
        tag = "#" + h
        if tag.lower() in ("#ad", "#sponsored", "#partner", "#paidpartnership"):
            if tag not in out["disclosures"]:
                out["disclosures"].append(tag)
        elif tag not in out["hashtags"]:
            out["hashtags"].append(tag)
    for h in _HASHTAG.findall(t):           # a disclosure anywhere in the brief is always required
        tag = "#" + h
        if tag.lower() in ("#ad", "#sponsored", "#paidpartnership") and tag not in out["disclosures"]:
            out["disclosures"].append(tag)
    out["mentions"] = list(dict.fromkeys("@" + m for m in _MENTION.findall("\n".join(pool))))[:5]
    low = t.lower()
    # video length: a range of at least 5 s ("0 to 2s HOOK" in a structure section is not the video length)
    for m in re.finditer(rf"(\d{{1,3}})\s*(?:-|–|to)\s*(\d{{1,3}})\s*{_UNIT}\b", low):
        lo_s, hi_s = _secs(m.group(1), m.group(3)), _secs(m.group(2), m.group(3))
        line = low[low.rfind("\n", 0, m.start()) + 1: low.find("\n", m.end()) if "\n" in low[m.end():] else len(low)]
        if hi_s >= 5 and lo_s < hi_s and not re.match(r"\s*\d{1,3}\s*(?:-|–|to)\s*\d", line[:12]):
            out["min_s"], out["max_s"] = lo_s, hi_s
            break
    m = re.search(rf"(?:under|less than|max(?:imum)?|no longer than|at most|up to|shorter than)\s*(\d{{1,3}})\s*{_UNIT}\b", low)
    if m and out["max_s"] is None:
        out["max_s"] = _secs(m.group(1), m.group(2))
    m = re.search(rf"(?:at least|minimum|min\.?|longer than|over)\s*(\d{{1,3}})\s*{_UNIT}\b", low)
    if m and out["min_s"] is None:
        out["min_s"] = _secs(m.group(1), m.group(2))
    out["hashtags"] = out["hashtags"][:8]
    out["window"] = extract_window(t)
    return out


def prefill_rules(c: Campaign) -> None:
    """Suggest rules from the brief until the owner confirms them (never overwrites confirmed rules)."""
    if c.brief_complete:
        return
    from .briefs import full_brief
    r = extract_rules(full_brief(c))
    prev = (c.raw or {}).get("auto_rules") or extract_rules(c.description)   # older installs: description-only
    # a field still holding our previous suggestion (or empty) follows the newer, fuller brief;
    # anything the owner typed in stays as it is
    fields = {"required_hashtags": "hashtags", "required_tags": "mentions", "required_disclosures": "disclosures",
              "min_duration_s": "min_s", "max_duration_s": "max_s"}
    for attr, key in fields.items():
        cur = getattr(c, attr)
        if not cur or cur == prev.get(key):
            setattr(c, attr, r[key] if r[key] not in (None, []) else cur)
    c.raw = {**(c.raw or {}), "auto_rules": {k: r[k] for k in fields.values()}}
    if r.get("window") and not (c.raw or {}).get("source_window"):
        c.raw = {**(c.raw or {}), "source_window": r["window"]}


# ------------------------------------------------------------------- budget runway
VIEW_HALF_LIFE_D = 2.5     # short-form views: ~85% arrive within ~5 days of posting


def record_budget(c: Campaign) -> None:
    """Keep a short history of the remaining budget seen on each crawl (for the burn rate)."""
    if c.budget_available_usd is None:
        return
    obs = list((c.raw or {}).get("budget_obs") or [])
    t = now()
    if obs:
        last_t = dt.datetime.fromisoformat(obs[-1][0])
        if obs[-1][1] == c.budget_available_usd and (t - last_t).total_seconds() < 6 * 3600:
            return
    obs.append([t.isoformat(timespec="minutes"), float(c.budget_available_usd)])
    c.raw = {**(c.raw or {}), "budget_obs": obs[-40:]}


def budget_runway_days(c: Campaign) -> float | None:
    """Days until the campaign's budget runs out at its recent (<= 10 days) burn rate; None = unknown/not burning."""
    obs = [(dt.datetime.fromisoformat(ts), v) for ts, v in (c.raw or {}).get("budget_obs") or []]
    obs = [o for o in obs if o[0] >= now() - dt.timedelta(days=10)]
    if len(obs) < 2:
        return None
    span_d = (obs[-1][0] - obs[0][0]).total_seconds() / 86400
    burned = obs[0][1] - obs[-1][1]
    if span_d < 0.5 or burned <= 0:
        return None
    return max(0.0, obs[-1][1]) / (burned / span_d)


def payable_share(c: Campaign) -> float:
    """Share of a new post's views that will still be paid before the budget is gone."""
    r = budget_runway_days(c)
    if r is None:
        return 1.0
    return max(0.05, min(1.0, 1 - math.exp(-r / VIEW_HALF_LIFE_D * math.log(2))))


# ------------------------------------------------------------------- ingest
def upsert_campaign(s: Session, d: CampaignData) -> tuple[Campaign, list[str]]:
    c = s.scalar(select(Campaign).where(Campaign.marketplace == d.marketplace,
                                        Campaign.external_id == d.external_id))
    data = asdict(d)
    data["language"] = data.get("language") or detect_language(d.name, d.description)
    events: list[str] = []
    if c is None:
        c = Campaign(**data)
        s.add(c)
        s.flush()
        record_budget(c)
        s.add(CampaignEvent(campaign_id=c.id, kind="new", detail={"name": d.name}))
        events.append("new")
    else:
        changes = {}
        for f in TRACKED_FIELDS:
            old, new = getattr(c, f), data[f]
            if new is not None and old != new:
                changes[f] = {"old": old, "new": new}
        for k, v in data.items():
            if k == "raw":
                c.raw = {**(c.raw or {}), **(v or {})}    # merge: keep our own keys (selected_at, retired_at, ...)
            elif k == "brief_complete" and c.brief_complete:
                continue                                  # the owner's "I read the rules" is never undone by a crawl
            elif v is not None and v != "" and v != []:
                setattr(c, k, v)
        c.last_seen_at = now()
        record_budget(c)
        if changes:
            kind = "closed" if changes.get("status", {}).get("new") in ("closed", "locked") else "changed"
            s.add(CampaignEvent(campaign_id=c.id, kind=kind, detail=changes))
            events.append(kind)
        if c.budget_total_usd and c.budget_available_usd is not None and \
                c.budget_available_usd < 0.1 * c.budget_total_usd and c.status == "active":
            prev = s.scalar(select(CampaignEvent).where(CampaignEvent.campaign_id == c.id,
                                                        CampaignEvent.kind == "low_budget"))
            if prev is None:
                s.add(CampaignEvent(campaign_id=c.id, kind="low_budget",
                                    detail={"available": c.budget_available_usd}))
                events.append("low_budget")
    prefill_rules(c)
    return c, events


def discover_all(s: Session, marketplaces: list[str] | None = None, enrich_top: int = 15) -> dict[str, Any]:
    """Run discovery on every auto-capable adapter, enrich the most promising briefs, rescore."""
    summary: dict[str, Any] = {}
    for name, cls in ADAPTERS.items():
        if marketplaces and name not in marketplaces:
            continue
        if cls.capabilities.get("discover") not in ("auto", "auto_untested"):
            summary[name] = "manual"
            continue
        adapter = get_adapter(name)
        try:
            found = adapter.discover()
        except Exception as e:  # noqa: BLE001
            summary[name] = f"error: {type(e).__name__}: {str(e)[:120]}"
            audit(s, "discovery", "discover_failed", "marketplace", name, level="warning", error=str(e)[:300])
            continue
        if not found and cls.capabilities.get("discover") == "auto":
            notify(s, "discovery_broken", f"{cls.display_name}: lista kampanii jest pusta — strona mogła się zmienić.")
            audit(s, "discovery", "discover_empty", "marketplace", name, level="warning")
        # enrich the best-looking active ones first (cheap pre-sort on headline rate & budget)
        found.sort(key=lambda d: (d.status == "active", (d.cpm_usd or 0) * math.log10((d.budget_available_usd or 10) + 10)),
                   reverse=True)
        n_new = n_changed = 0
        seen_ids = set()
        enrich_tried = enrich_failed = 0
        for i, d in enumerate(found):
            if i < enrich_top and d.status == "active":
                enrich_tried += 1
                try:
                    d = adapter.enrich(d)
                except Exception as e:  # noqa: BLE001
                    enrich_failed += 1
                    audit(s, "discovery", "enrich_failed", "campaign", d.external_id, level="warning", error=str(e)[:200])
            c, ev = upsert_campaign(s, d)
            seen_ids.add(c.id)
            n_new += "new" in ev
            n_changed += bool(set(ev) - {"new"})
        if enrich_tried >= 4 and enrich_failed / enrich_tried > 0.5:
            notify(s, "discovery_broken", f"{cls.display_name}: {enrich_failed}/{enrich_tried} stron kampanii nie da się "
                                          "odczytać — strona mogła się zmienić.")
        if hasattr(adapter, "sitemap"):
            extra = crawl_sitemap(s, adapter, seen_external={d.external_id for d in found})
            n_new += extra["new"]
            n_changed += extra["changed"]
        # campaigns that vanished from an exhaustive listing are treated as closed
        for c in s.scalars(select(Campaign).where(Campaign.marketplace == name, Campaign.status == "active")):
            if adapter.listing_exhaustive and c.id not in seen_ids and found:
                c.status = "closed"
                s.add(CampaignEvent(campaign_id=c.id, kind="closed", detail={"reason": "no longer listed"}))
        summary[name] = {"found": len(found), "new": n_new, "changed": n_changed}
        audit(s, "discovery", "discover_ok", "marketplace", name, **summary[name])
    s.flush()
    rescore_all(s)
    notify_events(s)
    return summary


SITEMAP_FETCH_PER_CYCLE = 100
SITEMAP_MAX_AGE_DAYS = 45        # unknown pages untouched this long are almost always finished campaigns


def crawl_sitemap(s: Session, adapter, seen_external: set[str]) -> dict[str, int]:
    """Fetch public detail pages for campaigns that are new or changed since our last read (sitemap lastmod)."""
    out = {"new": 0, "changed": 0, "fetched": 0}
    try:
        entries = adapter.sitemap()
    except Exception as e:  # noqa: BLE001
        audit(s, "discovery", "sitemap_failed", "marketplace", adapter.name, level="warning", error=str(e)[:200])
        return out
    if not entries:
        notify(s, "discovery_broken", f"{adapter.display_name}: sitemap nie zwrócił żadnych kampanii — "
                                      "prawdopodobnie zmieniła się strona. Wyszukiwanie działa tylko na stronie głównej.")
        audit(s, "discovery", "sitemap_empty", "marketplace", adapter.name, level="warning")
        return out
    known = {c.external_id: c for c in s.scalars(select(Campaign).where(Campaign.marketplace == adapter.name))}
    todo = []
    for ext_id, lastmod in sorted(entries, key=lambda e: e[1], reverse=True):   # newest first
        if ext_id in seen_external:
            continue
        c = known.get(ext_id)
        if c is None:
            try:
                age = (now() - dt.datetime.fromisoformat(lastmod.replace("Z", "+00:00")).replace(tzinfo=None)).days
            except ValueError:
                age = 0
            if age > SITEMAP_MAX_AGE_DAYS:
                out["skipped_old"] = out.get("skipped_old", 0) + 1
                continue
            todo.append((ext_id, lastmod))
        elif (c.raw or {}).get("sitemap_lastmod") != lastmod:
            todo.append((ext_id, lastmod))
    for ext_id, lastmod in todo[:SITEMAP_FETCH_PER_CYCLE]:
        try:
            d = adapter.fetch_campaign(ext_id)
        except Exception as e:  # noqa: BLE001
            audit(s, "discovery", "detail_failed", "campaign", ext_id, level="warning", error=str(e)[:200])
            continue
        out["fetched"] += 1
        if d is None:
            continue
        d.raw["sitemap_lastmod"] = lastmod
        _, ev = upsert_campaign(s, d)
        out["new"] += "new" in ev
        out["changed"] += bool(set(ev) - {"new"})
    out["backlog"] = max(0, len(todo) - SITEMAP_FETCH_PER_CYCLE)
    audit(s, "discovery", "sitemap_crawl", "marketplace", adapter.name, **out)
    return out


def notify_events(s: Session) -> None:
    for ev in s.scalars(select(CampaignEvent).where(CampaignEvent.notified.is_(False))):
        c = s.get(Campaign, ev.campaign_id)
        ev.notified = True
        if ev.kind == "new" and c.priority == "HIGH":
            notify(s, "new_campaign", f"HIGH priority campaign {c.id} (score {c.score:.0f}): {c.name} "
                                      f"[{c.marketplace}] {fmt_rate(c)} — {c.url}")
        elif ev.kind in ("changed", "closed", "low_budget") and (c.selected or c.joined):
            notify(s, "campaign_change", f"Campaign {c.id} {ev.kind}: {c.name} {ev.detail}")


def fmt_rate(c: Campaign) -> str:
    if c.payment_model == "cpm" and c.cpm_usd is not None:
        r = f"${c.cpm_usd:.2f}" + (f"–${c.cpm_max_usd:.2f}" if c.cpm_max_usd and c.cpm_max_usd != c.cpm_usd else "")
        return r + " CPM"
    if c.payment_model == "fixed" and c.fixed_reward_usd:
        return f"${c.fixed_reward_usd:.2f}/accepted"
    return c.payment_model


# ------------------------------------------------------------ profitability
# Prior assumptions until we have our own history. Every number is labelled as an assumption.
SCENARIOS = {
    #              views/clip  approval prob
    "worst":        (0, 0.0),
    "conservative": (800, 0.5),
    "expected":     (4_000, 0.7),
    "high":         (40_000, 0.85),
}
DEFAULT_PRODUCTION_MIN_PER_CLIP = 12   # operator/agent minutes incl. QC and posting
DEFAULT_VARIABLE_COST_PER_CLIP = 0.05  # local engine: compute/storage; Crayo cost added when used


PRIOR_WEIGHT = 10        # pseudo-observations given to the level above (shrinkage strength)
DECIDED = ("approved", "rejected", "earning", "pending_payout", "paid")


def _quantile(xs: list[float], p: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(p * len(xs)))] if xs else 0.0


def _evidence(s: Session, *where: Any) -> dict[str, Any]:
    """Our own outcomes: earning views per post (marketplace-confirmed eligible views when known, else public
    views) and the approval rate."""
    rows = s.execute(select(Submission.views, Submission.eligible_views, Submission.status).where(
        Submission.published_at.is_not(None), *where)).all()
    views = [float(e if e is not None else v) for v, e, _ in rows if (e if e is not None else v) is not None]
    decided = [st for *_, st in rows if st in DECIDED]
    return {"views": views, "n_views": len(views), "n_decided": len(decided),
            "approval": (sum(st != "rejected" for st in decided) / len(decided)) if decided else None}


def _blend(own: float, n: int, prior: float, k: int = PRIOR_WEIGHT) -> float:
    return (n * own + k * prior) / (n + k)


def _blend_log(own: float, n: int, prior: float, k: int = PRIOR_WEIGHT) -> float:
    """Views are roughly log-normal: blend in log space so a single viral post can't dominate."""
    return math.exp(_blend(math.log1p(max(own, 0)), n, math.log1p(max(prior, 0)), k)) - 1


_EVIDENCE_CACHE: dict[str, dict[str, Any]] | None = None   # marketplace evidence, filled once per rescore_all


def views_prior(s: Session, c: Campaign) -> dict[str, tuple[int, float]]:
    """Scenario assumptions learned hierarchically: this campaign -> this marketplace -> global priors.
    Each level is shrunk toward the one above, so one viral post can't swing the forecast."""
    if _EVIDENCE_CACHE is not None:
        if c.marketplace not in _EVIDENCE_CACHE:
            _EVIDENCE_CACHE[c.marketplace] = _evidence(s, Submission.marketplace == c.marketplace)
        market_ev = _EVIDENCE_CACHE[c.marketplace]
    else:
        market_ev = _evidence(s, Submission.marketplace == c.marketplace)
    levels = [market_ev,
              _evidence(s, Submission.campaign_id == c.id) if c.id else {"n_views": 0, "n_decided": 0}]
    out = {}
    for name, (views, appr) in SCENARIOS.items():
        if name == "worst":
            out[name] = (0, 0.0)
            continue
        p = {"conservative": 0.25, "expected": 0.5, "high": 0.9}[name]
        v, a = float(views), float(appr)
        for ev in levels:                       # marketplace first, then campaign on top
            if ev.get("n_views"):
                v = _blend_log(_quantile(ev["views"], p), ev["n_views"], v)
            if ev.get("n_decided") and ev.get("approval") is not None:
                scale = {"conservative": 0.8, "expected": 1.0, "high": 1.1}[name]
                a = _blend(min(1.0, ev["approval"] * scale), ev["n_decided"], a)
        out[name] = (int(round(v)), round(min(1.0, a), 3))
    return out


def realized_per_post(s: Session, c: Campaign) -> tuple[float, int]:
    """Money actually approved or paid per published post on this campaign (and the number of posts)."""
    rows = s.execute(select(Submission.earnings_approved_usd, Submission.earnings_paid_usd).where(
        Submission.campaign_id == c.id, Submission.published_at.is_not(None))).all()
    if not rows:
        return 0.0, 0
    return sum(max(a or 0, p or 0) for a, p in rows) / len(rows), len(rows)


def clip_gross(c: Campaign, views: int) -> float:
    if c.payment_model == "fixed":
        return c.fixed_reward_usd or 0.0
    if c.payment_model != "cpm" or not c.cpm_usd:
        return 0.0
    g = views * c.cpm_usd / 1000
    if c.min_payout_usd and g < c.min_payout_usd:
        return 0.0                      # below the review threshold -> earns nothing
    if c.max_payout_per_video_usd:
        g = min(g, c.max_payout_per_video_usd)
    return g


def profitability(s: Session, c: Campaign, clips: int = 6, cost_per_clip: float | None = None,
                  minutes_per_clip: float = DEFAULT_PRODUCTION_MIN_PER_CLIP) -> dict[str, Any]:
    cost_per_clip = DEFAULT_VARIABLE_COST_PER_CLIP if cost_per_clip is None else cost_per_clip
    out: dict[str, Any] = {"clips": clips, "cost_per_clip_usd": cost_per_clip, "minutes_per_clip": minutes_per_clip,
                           "assumptions": "views/approval are priors until >=10 own data points"}
    hours = clips * minutes_per_clip / 60
    for name, (views, p_appr) in views_prior(s, c).items():
        gross = clip_gross(c, views) * p_appr * clips
        if c.budget_available_usd is not None:
            gross = min(gross, max(0.0, c.budget_available_usd))
        if c.max_payout_per_account_usd:
            gross = min(gross, c.max_payout_per_account_usd)
        net = gross - cost_per_clip * clips
        out[name] = {"views_per_clip": views, "approval_prob": round(p_appr, 2), "gross_usd": round(gross, 2),
                     "net_usd": round(net, 2), "net_per_hour_usd": round(net / hours, 2) if hours else 0.0}
    if c.payment_model == "cpm" and c.cpm_usd and c.min_payout_usd:
        out["min_views_to_earn"] = int(math.ceil(c.min_payout_usd * 1000 / c.cpm_usd))
    if c.payment_model == "cpm" and c.cpm_usd and c.max_payout_per_video_usd:
        out["views_at_cap"] = int(c.max_payout_per_video_usd * 1000 / c.cpm_usd)
    out["payout_wait_days"] = {"content_rewards": 10, "clipster": "~7 after campaign end"}.get(c.marketplace, "unknown")
    return out


# ------------------------------------------------------------------ scoring
# Content types this factory can produce: clipping (ClipForge), brand reels (slideshows / faceless, reels module)
# and logo campaigns (ClipForge overlays the logo). UGC that needs a real person on camera is out of scope.
REEL_TYPES = {"slideshows", "ugc-faceless"}
PRODUCIBLE_TYPES = {"clipping", "logo"} | REEL_TYPES


def producible(c: Campaign) -> bool:
    if ((c.raw or {}).get("requirements") or {}).get("face_on_camera"):
        return False                       # the brand wants a real person on camera
    types = (c.raw or {}).get("content_types")
    return True if not types else bool(PRODUCIBLE_TYPES & set(types))


def reel_mode(c: Campaign) -> str:
    """'reels' = brand-reel campaign (no clipping), 'mixed' = clipping + reels accepted, '' = clipping only."""
    types = set((c.raw or {}).get("content_types") or [])
    if not types & REEL_TYPES:
        return ""
    return "mixed" if types & {"clipping", "logo"} else "reels"


def score_campaign(s: Session, c: Campaign, accounts: list[SocialAccount]) -> tuple[float, dict[str, float]]:
    if c.status != "active":
        return 0.0, {"inactive": 0.0}
    if not producible(c):
        return 0.0, {"not_producible": 0.0}
    b: dict[str, float] = {}
    # 1. headline rate (15)
    if c.payment_model == "cpm":
        b["rate"] = 15 * min(1.0, (c.cpm_usd or 0) / 2.0)
    elif c.payment_model == "fixed":
        b["rate"] = 15 * min(1.0, (c.fixed_reward_usd or 0) / 50)
    else:  # pool / unknown: payout depends on rank, hard to forecast
        b["rate"] = 5.0
    # 2. expected value per clip from the profitability model (20): $5+/clip expected net = full
    prof = c.profitability or {}
    exp_net = (prof.get("expected") or {}).get("net_usd", 0) / max(1, prof.get("clips", 1))
    realized, n_posts = realized_per_post(s, c)
    if n_posts >= 5:   # proven on our own accounts: blend realized money per post into the value signal
        exp_net = _blend(realized, n_posts, exp_net, k=5)
    share = payable_share(c)          # budget about to run out -> later views won't be paid
    b["expected_value"] = 20 * min(1.0, max(0.0, exp_net * share) / 5)
    # 3. remaining budget (10), log scale; $10k+ = full
    avail = c.budget_available_usd
    b["budget"] = 10 * min(1.0, math.log10(max(avail, 1)) / 4) if avail is not None else 3.0
    # 4. account/platform/language compatibility (15); accounts without a registered username count half
    plats = set(c.platforms or [])
    eligible = sum(1.0 if a.username else 0.5 for a in accounts
                   if a.platform in plats and a.status in ("registered", "active")
                   and (not c.language or a.language == c.language))
    b["compatibility"] = 15 * min(1.0, eligible / 4) if plats else 4.0
    # 5. minimum-view threshold (10): views needed before a clip earns anything
    if c.payment_model == "cpm" and c.cpm_usd:
        need = (c.min_payout_usd or 0) * 1000 / c.cpm_usd
        b["threshold"] = 10 * (1 - min(1.0, need / 10_000))
    else:
        b["threshold"] = 4.0
    # 5. per-video cap headroom (5)
    if c.payment_model == "cpm" and c.cpm_usd and c.max_payout_per_video_usd:
        b["cap"] = 5 * min(1.0, (c.max_payout_per_video_usd * 1000 / c.cpm_usd) / 200_000)
    else:
        b["cap"] = 3.0
    # 6. production difficulty (10): plain clipping is easiest for us
    text = f"{c.name} {c.description} {c.category}".lower()
    if reel_mode(c) == "reels":
        b["difficulty"] = 7.0          # reels module: needs brand assets + product facts, no source footage
    elif "ugc" in text or "testimonial" in text:
        b["difficulty"] = 2.0
    elif "logo" in text or "edit" in text:
        b["difficulty"] = 6.0
    else:
        b["difficulty"] = 10.0
    # 7. approval probability (10)
    appr = 10.0
    if c.requires_application:
        appr -= 4
    if not c.brief_complete:
        appr -= 2  # some rules only visible after login
    hist = s.execute(select(Submission.status, func.count()).where(Submission.campaign_id == c.id)
                     .group_by(Submission.status)).all()
    rej = sum(n for st, n in hist if st == "rejected")
    tot = sum(n for st, n in hist if st in ("approved", "rejected", "earning", "pending_payout", "paid"))
    if tot >= 3:
        appr = 10 * (1 - rej / tot)
    b["approval"] = max(0.0, appr)
    # 8. competition (5): budget per active creator
    if c.creator_count and avail:
        b["competition"] = 5 * min(1.0, (avail / max(c.creator_count, 1)) / 500)
    else:
        b["competition"] = 3.0
    total = round(sum(b.values()), 1)
    return total, {k: round(v, 1) for k, v in b.items()}


def priority_for(score: float) -> str:
    return "HIGH" if score >= 75 else "MEDIUM" if score >= 55 else "LOW"


def rescore_all(s: Session) -> None:
    global _EVIDENCE_CACHE
    _EVIDENCE_CACHE = {}
    try:
        _rescore_all(s)
    finally:
        _EVIDENCE_CACHE = None


def _rescore_all(s: Session) -> None:
    accounts = list(s.scalars(select(SocialAccount)))
    for c in s.scalars(select(Campaign)):
        c.profitability = profitability(s, c)      # first: the score uses it
        c.score, c.score_breakdown = score_campaign(s, c, accounts)
        c.priority = priority_for(c.score) if c.status == "active" and producible(c) else "LOW"
        budget_known = c.budget_available_usd is not None or \
            ADAPTERS.get(c.marketplace, None) is not None and ADAPTERS[c.marketplace].known_rules.get("active_implies_budget")
        if c.priority == "HIGH" and (not c.platforms or not budget_known):
            c.priority = "MEDIUM"   # not enough verified information to commit production


def recommend_allocation(s: Session, top: int = 5) -> list[dict[str, Any]]:
    """Where to spend production capacity: rank by expected net per production hour, then score."""
    rows = []
    for c in s.scalars(select(Campaign).where(Campaign.status == "active")):
        p = c.profitability or {}
        rows.append({"id": c.id, "name": c.name, "marketplace": c.marketplace, "score": c.score,
                     "priority": c.priority, "rate": fmt_rate(c),
                     "expected_net_per_hour": (p.get("expected") or {}).get("net_per_hour_usd", 0),
                     "conservative_net": (p.get("conservative") or {}).get("net_usd", 0)})
    rows.sort(key=lambda r: (r["priority"] == "HIGH", r["expected_net_per_hour"], r["score"] or 0), reverse=True)
    return rows[:top]
