"""Production → publishing → submission → monitoring, with every state change persisted."""
from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import production, qc
from .accounts import account_has_capacity, assign_accounts, next_slot
from .campaigns import clip_gross
from .config import secret_present, settings
from .marketplaces import ADAPTERS, get_adapter
from .models import (Assignment, Campaign, Clip, ComplianceRule, MetricSnapshot, SocialAccount, SourceAsset,
                     Submission, now)
from .notify import notify, submitted_button
from .ops import (RetryLater, audit, check_spend, enqueue, get_flag, is_approved, record_cost, set_flag,
                  request_approval)
from .publishing import get_publisher

# ================================================================ production
CRAYO_SCALE_APPROVAL = "Crayo: allow production beyond the first test clips"


CRAYO_MIN_ROI = 3.0     # use paid Crayo credits only when a clip is expected to earn >= 3x its cost


def crayo_worth_it(c: Campaign, clip_length_s: int = 60) -> tuple[bool, str]:
    """Paid credits only where they pay back: expected gross per clip vs Crayo export cost (when known)."""
    from .crayo import usd_per_credit
    per_credit = usd_per_credit("export")
    if per_credit <= 0:
        return True, "credit price unknown"
    cost = clip_length_s * per_credit
    p = (c.profitability or {}).get("expected") or {}
    clips = max(1, (c.profitability or {}).get("clips", 1))
    ev = (p.get("gross_usd") or 0) / clips
    if ev < CRAYO_MIN_ROI * cost:
        return False, f"expected ${ev:.2f}/clip < {CRAYO_MIN_ROI:.0f}x Crayo cost ${cost:.2f}"
    return True, f"expected ${ev:.2f}/clip vs cost ${cost:.2f}"


def crayo_allowed(s: Session, clips_wanted: int, campaign: Campaign | None = None) -> tuple[bool, str]:
    if not secret_present("CRAYO_API_KEY"):
        return False, "no CRAYO_API_KEY"
    if campaign is not None:
        worth, why = crayo_worth_it(campaign)
        if not worth:
            return False, why
    if get_flag(s, "engine_preference", "crayo") == "local":
        return False, "operator prefers local engine"
    paused = get_flag(s, "crayo_paused_until")
    if paused and dt.datetime.fromisoformat(paused) > now():
        return False, "Crayo paused after an auth/credit error"
    made = s.scalar(select(func.count()).select_from(Clip).where(Clip.engine == "crayo")) or 0
    if made + clips_wanted > settings.crayo_test_clip_cap and not is_approved(s, "crayo_scale", CRAYO_SCALE_APPROVAL):
        if made >= settings.crayo_test_clip_cap:
            request_approval(s, "crayo_scale", CRAYO_SCALE_APPROVAL,
                             {"clips_made": made, "cap": settings.crayo_test_clip_cap})
            return False, "test cap reached; awaiting approval"
    return True, ""


def produce(s: Session, campaign_id: int, source_id: int, n: int = 2, local_only: bool = False) -> dict[str, Any]:
    c = s.get(Campaign, campaign_id)
    src = s.get(SourceAsset, source_id)
    if c.status != "active":
        return {"skipped": f"campaign {c.status}"}
    ok, why = crayo_allowed(s, n, c)
    if local_only:      # follow-up rounds must skip already-clipped moments, which only the local engine can do
        ok, why = False, "follow-up round from a used source"
    if ok:
        try:
            clips = produce_crayo(s, c, src, n=max(2, min(n, settings.crayo_test_clip_cap)))
        except Exception as e:  # noqa: BLE001 — fall back, never stall the factory
            from .crayo import CrayoError
            audit(s, "production", "crayo_failed_fallback_local", "campaign", c.id, level="warning", error=str(e)[:300])
            if isinstance(e, CrayoError) and e.status in (401, 402, 403):
                # bad key / out of credits: stop trying Crayo for 6 h (one alert) instead of failing on every source
                set_flag(s, "crayo_paused_until", (now() + dt.timedelta(hours=6)).isoformat())
                notify(s, "system_error", f"Crayo niedostępne (HTTP {e.status}: {e.code}) — sprawdź klucz/kredyty. "
                                          "Przez 6 h klipy robi silnik lokalny.")
            else:
                notify(s, "production_failed", f"Crayo failed for campaign {c.id} ({str(e)[:150]}); using local engine.")
            clips = production.produce_local(s, src, c, n=n)
    else:
        audit(s, "production", "engine_local", "campaign", c.id, reason=why)
        clips = production.produce_local(s, src, c, n=n)
    return {"clips": qc_and_plan(s, c, clips)}


def qc_and_plan(s: Session, c: Campaign, clips: list[Clip], ad_disclosure: bool = False) -> list[dict[str, Any]]:
    """Caption, QC and (when approved) plan submissions for freshly produced clips/reels."""
    results = []
    for clip in clips:
        if clip.status == "failed":
            results.append({"clip": clip.id, "status": "failed"})
            continue
        clip.caption = qc.build_caption(clip, c)
        if ad_disclosure and "#ad" not in clip.caption.lower().split():
            clip.caption += "\n#ad"          # brand promotion: always disclosed, even if the brief forgets to ask
        report = qc.run_qc(s, clip)
        audit(s, "qc", f"qc_{report['decision']}", "clip", clip.id, score=report["score"],
              failures=report["mandatory_failures"])
        results.append({"clip": clip.id, "qc": report["score"], "decision": report["decision"]})
        if clip.status == "qc_approved":
            plan_submissions(s, clip)
    return results


def produce_reels(s: Session, campaign_id: int, n: int = 3) -> dict[str, Any]:
    """Faceless/slideshow reels for a brand campaign from its own assets (images, b-roll, sound, logo)."""
    from .reels import render as reel_render
    from .reels.script import brand_handle, make_scripts
    c = s.get(Campaign, campaign_id)
    if c is None or c.status != "active":
        return {"skipped": f"campaign {c.status if c else 'missing'}"}
    assets = list(s.scalars(select(SourceAsset).where(SourceAsset.campaign_id == c.id,
                                                      SourceAsset.kind.in_(["image", "video"]))
                            .order_by(SourceAsset.id)))
    sounds = list(s.scalars(select(SourceAsset).where(SourceAsset.campaign_id == c.id, SourceAsset.kind == "sound")))
    if not assets:
        return {"skipped": "no brand assets in the inbox yet"}
    done = s.scalar(select(func.count()).select_from(Clip).where(Clip.campaign_id == c.id,
                                                                 Clip.engine == "reels")) or 0
    scripts = make_scripts(s, c, n, seed=done)
    if not scripts:
        notify(s, "production_failed", f"Kampania #{c.id} ({c.name[:40]}): za mało faktów o produkcie, żeby uczciwie "
                                       f"napisać rolki. Wklej fakty z briefu/pakietu marki do data/inbox/{c.id}/FAKTY.txt "
                                       "(jeden na linię) albo dodaj klucz ANTHROPIC_API_KEY.")
        return {"skipped": "not enough product facts"}
    logo = production.campaign_logo(c.id)
    handle = brand_handle(c.description or "")
    min_dur = (c.min_duration_s or 0) + 0.5 if c.min_duration_s else 8.0
    clips = []
    for k, sc in enumerate(scripts):
        rot = (done + k) % len(assets)              # each reel opens on a different asset
        files = [a.path for a in assets[rot:] + assets[:rot]]
        clip = Clip(campaign_id=c.id, source_id=assets[rot].id, engine="reels", hook=sc.hook, text=sc.full_text(),
                    variant=f"reel_{sc.fmt}"[:64], status="in_production")
        s.add(clip)
        s.commit()
        out = settings.data_dir / "clips" / f"c{c.id}" / f"reel{clip.id}.mp4"
        try:
            info = reel_render.render_reel(sc, files, out, sound=sounds[0].path if sounds else None,
                                           logo=str(logo) if logo else None, handle=handle, min_duration=min_dur)
            clip.path, clip.end_s = str(out), info["duration_s"]
            clip.content_hash = production.visual_fingerprint(out)
            clip.moment_breakdown = {"reel": info, "script": [vars(x) for x in sc.slides]}
            clip.status = "rendered"
            words = [{"w": w, "p": 1.0} for w in sc.full_text().split()]
            clip.qc_report = {"words": words}
        except Exception as e:  # noqa: BLE001
            clip.status, clip.qc_report = "failed", {"error": str(e)[:500]}
            audit(s, "reels", "render_failed", "clip", clip.id, level="warning", error=str(e)[:300])
        s.commit()
        clips.append(clip)
    return {"reels": qc_and_plan(s, c, clips, ad_disclosure=True)}


def produce_crayo(s: Session, c: Campaign, src: SourceAsset, n: int) -> list[Clip]:
    from .crayo import CrayoClient, estimate_autoclip, usd_per_credit
    est = estimate_autoclip(n, 60)
    check_spend(s, est["usd"], "crayo autoclip")
    cr = CrayoClient()
    before = cr.account()["credits"]
    asset = cr.upload_file(src.path)
    job = cr.autoclip(asset["id"], clip_count=n, clip_length=60, edit_level="full",
                      language=c.language or None,
                      prompt=f"Standalone moments for the '{c.name}' campaign; complete sentences; strong opening.")
    import time
    t0 = time.monotonic()
    while True:
        j = cr.autoclip_job(job["id"])
        if j["status"] in ("completed", "failed") or time.monotonic() - t0 > 3600:
            break
        time.sleep(15)
    if j["status"] != "completed":
        raise RuntimeError(f"autoclip {j['status']}")
    after = cr.account()["credits"]
    spent = {k: before[k] - after[k] for k in before if before[k] != after[k]}
    audit(s, "crayo", "autoclip_credits", "campaign", c.id, credits_delta=spent)
    s.commit()
    out = []
    for item in j["clips"][:n]:
        exp = cr.export(item["project_id"])
        res = cr.wait_export(exp["id"])
        dst = settings.data_dir / "clips" / f"c{c.id}" / f"crayo_{item['project_id']}.mp4"
        dst.parent.mkdir(parents=True, exist_ok=True)
        with httpx.stream("GET", res["asset"]["url"], timeout=600) as r:
            r.raise_for_status()
            with dst.open("wb") as fh:
                for chunk in r.iter_bytes():
                    fh.write(chunk)
        cost = exp.get("credits_charged", 0) * usd_per_credit("export")
        clip = Clip(campaign_id=c.id, source_id=src.id, engine="crayo", path=str(dst), hook=item.get("title", ""),
                    text=item.get("title", ""), status="rendered", external_ref=item["project_id"],
                    cost_usd=cost, content_hash=production.visual_fingerprint(dst), moment_score=60)
        s.add(clip)
        s.flush()
        record_cost(s, "crayo_credits", cost, f"export {exp['id']} credits={exp.get('credits_charged')}",
                    campaign_id=c.id, clip_id=clip.id)
        s.commit()          # don't hold the SQLite write lock while the next export renders
        out.append(clip)
    return out


# ================================================================ planning
def plan_submissions(s: Session, clip: Clip) -> list[Submission]:
    """Map an approved clip to assigned accounts. Duplicate protection: one clip per account per campaign,
    and never the same clip on two accounts of the same platform for the same campaign."""
    c = s.get(Campaign, clip.campaign_id)
    if c is None or c.marketplace == "internal_test":
        return []
    assign_accounts(s, c)
    created = []
    assignments = list(s.scalars(select(Assignment).where(Assignment.campaign_id == c.id, Assignment.active)))
    load = {asg.account_id: s.scalar(select(func.count()).select_from(Submission).where(
        Submission.campaign_id == c.id, Submission.account_id == asg.account_id)) or 0 for asg in assignments}
    # least-loaded account per platform first, so several accounts on one platform share the campaign's clips
    for asg in sorted(assignments, key=lambda x: (load[x.account_id], x.id)):
        a = s.get(SocialAccount, asg.account_id)
        same_platform = s.scalar(select(Submission).where(Submission.campaign_id == c.id, Submission.clip_id == clip.id,
                                                          Submission.platform == a.platform))
        if same_platform:
            continue
        exists = s.scalar(select(Submission).where(Submission.campaign_id == c.id, Submission.clip_id == clip.id,
                                                   Submission.account_id == a.id))
        if exists:
            continue
        sub = Submission(campaign_id=c.id, marketplace=c.marketplace, clip_id=clip.id, account_id=a.id,
                         platform=a.platform, status="ready_to_publish", caption=qc.platform_caption(a.platform, clip, c),
                         scheduled_for=next_slot(s, a))
        s.add(sub)
        s.flush()
        created.append(sub)
        from .publishing import ManualPublisher
        kind = "publish" if isinstance(get_publisher(a), ManualPublisher) else "publish_auto"
        enqueue(s, kind, {"submission_id": sub.id}, run_at=sub.scheduled_for, dedupe_key=f"publish:{sub.id}")
        clip.status = "ready_to_publish"
    return created


# ================================================================ publishing
HANDED_TO_OWNER = "handed_to_owner"


def owner_publishes(sub: Submission, acc: SocialAccount | None) -> bool:
    """Is this post the owner's job? Posts on accounts that auto-publish are NOT shown as owner tasks (that would
    invite a duplicate post) — unless automatic publishing failed and the clip was handed over."""
    if sub.status != "ready_to_publish":
        return False
    if sub.publish_confirmation == HANDED_TO_OWNER or acc is None:
        return True
    from sqlalchemy.orm import object_session
    sess = object_session(sub)
    c = sess.get(Campaign, sub.campaign_id) if sess is not None and sub.campaign_id else None
    if c is not None:
        from .briefs import needs_owner_publishing
        if needs_owner_publishing(c):
            return True                 # the official sound can only be added in the app
    from .autopublish import auto_capable
    return not (acc.publish_method == "api" and auto_capable(acc))


def owner_publish_queue(s: Session) -> list[Submission]:
    subs = list(s.scalars(select(Submission).where(Submission.status == "ready_to_publish")))
    accs = {a.id: a for a in s.scalars(select(SocialAccount).where(
        SocialAccount.id.in_({x.account_id for x in subs})))} if subs else {}
    return [x for x in subs if owner_publishes(x, accs.get(x.account_id))]


def youtube_daily_uploads() -> int:
    """videos.insert costs 1600 of the default 10,000 daily quota units per Google project -> 6 uploads/day across
    ALL connected channels. Raise YOUTUBE_API_UPLOADS_PER_DAY after Google grants a quota increase."""
    import os
    try:
        return max(0, int(os.environ.get("YOUTUBE_API_UPLOADS_PER_DAY", "6")))
    except ValueError:
        return 6


def youtube_quota_day_start() -> dt.datetime:
    """Google resets YouTube API quota at midnight Pacific time (09:00 in Poland): count per Pacific day, not a
    rolling 24 h window, so no slot is wasted."""
    from zoneinfo import ZoneInfo
    pt = ZoneInfo("America/Los_Angeles")
    local = now().replace(tzinfo=dt.timezone.utc).astimezone(pt)
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return start.astimezone(dt.timezone.utc).replace(tzinfo=None)


def _api_uploaded():
    return (Submission.publish_confirmation.not_in(["", HANDED_TO_OWNER]),
            Submission.publish_confirmation.not_like("confirmed by owner%"))     # = uploaded through the API


def youtube_quota_left(s: Session) -> int:
    used = s.scalar(select(func.count()).select_from(Submission).where(
        Submission.platform == "youtube", Submission.published_at >= youtube_quota_day_start(), *_api_uploaded())) or 0
    return youtube_daily_uploads() - used


def youtube_api_slot(s: Session, sub: Submission) -> bool:
    """Scarce API uploads go to the most valuable posts due today; the rest are handed to the owner right away
    (more time to post them by hand) instead of hitting the limit at the end of the day."""
    left = youtube_quota_left(s)
    if left <= 0:
        return False
    from .autopublish import auto_capable
    from .manager import publish_priority
    day_end = youtube_quota_day_start() + dt.timedelta(days=1)
    pending = [x for x in s.scalars(select(Submission).where(
        Submission.platform == "youtube", Submission.status == "ready_to_publish",
        Submission.publish_confirmation != HANDED_TO_OWNER,
        (Submission.scheduled_for.is_(None)) | (Submission.scheduled_for < day_end)))]
    accs = {a.id: a for a in s.scalars(select(SocialAccount).where(
        SocialAccount.id.in_({x.account_id for x in pending})))} if pending else {}
    pending = [x for x in pending if x.id == sub.id or (accs.get(x.account_id) is not None and
               accs[x.account_id].publish_method == "api" and auto_capable(accs[x.account_id]))]
    if len(pending) <= left:
        return True
    ranked = sorted(pending, key=lambda x: (publish_priority(s, x), -x.id), reverse=True)
    return sub in ranked[:left]


_URL_RE = __import__("re").compile(r"https?://\S+")
_PLATFORM_HOSTS = {"tiktok": ("tiktok.com",), "youtube": ("youtube.com", "youtu.be"), "instagram": ("instagram.com",),
                   "x": ("x.com", "twitter.com")}


def _connected(a: SocialAccount) -> bool:
    from .autopublish import connected
    return connected(a)


def platform_of_url(url: str) -> str | None:
    host = url.split("/")[2].lower() if url.count("/") >= 2 else ""
    for p, hosts in _PLATFORM_HOSTS.items():
        if any(host == h or host.endswith("." + h) for h in hosts):
            return p
    return None


def match_posted_link(s: Session, text: str) -> tuple[Submission | None, list[Submission], str | None]:
    """Owner pasted/shared a post link (share text allowed). Find the one post it belongs to. Returns
    (match, candidates, url): match only when unambiguous — a wrong match would submit a clip to the wrong campaign."""
    m = _URL_RE.search(text or "")
    if not m:
        return None, [], None
    url = m.group(0).rstrip(").,>")
    platform = platform_of_url(url)
    if not platform:
        return None, [], url
    cands = [x for x in owner_publish_queue(s) if x.platform == platform]
    handle = __import__("re").search(r"/@([A-Za-z0-9_.]+)", url)
    if handle:
        accs = {a.id: a for a in s.scalars(select(SocialAccount).where(SocialAccount.platform == platform))}
        same = [x for x in cands if (accs.get(x.account_id) and
                                     (accs[x.account_id].username or "").lstrip("@").lower() == handle.group(1).lower())]
        if same:
            cands = same
    handed = [x for x in cands if x.publish_confirmation == HANDED_TO_OWNER]
    pool = handed or cands
    return (pool[0] if len(pool) == 1 else None), cands, url


def _caption_key(text: str) -> str:
    import re
    words = re.sub(r"[#@]\w+|https?://\S+", " ", (text or "").lower())
    return " ".join(re.findall(r"\w+", words))[:80]


def detect_manual_posts(s: Session, platform_stats=None) -> list[int]:
    """Clips the owner posted by hand on API-connected accounts are found by their caption and recorded
    automatically — no link pasting. Only exact, unambiguous caption matches count."""
    from .autopublish import PlatformStats, connected
    queue = owner_publish_queue(s)
    if not queue:
        return []
    ps = platform_stats or PlatformStats()
    known = set(s.scalars(select(Submission.published_url).where(Submission.published_url.is_not(None))))
    by_acc: dict[int, list[Submission]] = {}
    for x in queue:     # only posts the owner could already have posted (saves API quota)
        if x.publish_confirmation == HANDED_TO_OWNER or (x.scheduled_for and x.scheduled_for <= now()):
            by_acc.setdefault(x.account_id, []).append(x)
    found = []
    for acc_id, subs in by_acc.items():
        acc = s.get(SocialAccount, acc_id)
        if acc is None or not connected(acc):
            continue
        posts = [p for p in ps.recent_posts(acc) if p.get("url") and p["url"] not in known]
        for sub in subs:
            key = _caption_key(sub.caption)
            if len(key) < 12:
                continue
            hits = [p for p in posts if key[:60] in _caption_key(p["caption"])]
            rivals = [x for x in subs if x.id != sub.id and _caption_key(x.caption)[:60] == key[:60]]
            if len(hits) == 1 and not rivals:
                mark_published(s, sub, hits[0]["url"], "confirmed by owner (auto-detected on account)")
                known.add(hits[0]["url"])
                posts.remove(hits[0])
                found.append(sub.id)
    if found:
        notify(s, "auto_detected", f"Znalazłem {len(found)} Twoich ręcznie wrzuconych postów — zapisane, "
                                   "nie musisz wklejać linków ✅")
    return found


def publish(s: Session, submission_id: int) -> dict[str, Any]:
    sub = s.get(Submission, submission_id)
    if sub.status not in ("ready_to_publish",):
        return {"skipped": sub.status}
    c, clip, a = s.get(Campaign, sub.campaign_id), s.get(Clip, sub.clip_id), s.get(SocialAccount, sub.account_id)
    if c.status != "active":
        sub.status, sub.last_error = "planned", f"campaign {c.status}; not published"
        return {"skipped": "campaign inactive"}
    if c.budget_available_usd is not None and c.budget_available_usd < 20:
        sub.status, sub.last_error = "planned", f"campaign budget almost spent (${c.budget_available_usd:.0f} left)"
        return {"skipped": "budget exhausted"}
    if not account_has_capacity(s, a):
        raise RetryLater("account daily cap reached", dt.timedelta(hours=6))
    if clip.qc_report.get("decision") not in ("ready", "acceptable"):
        return {"skipped": "clip not QC-approved"}
    if not c.brief_complete and not is_approved(s, "publish_unclear_rules", f"campaign {c.id} rules"):
        request_approval(s, "publish_unclear_rules", f"campaign {c.id} rules",
                         {"campaign": c.name, "url": c.url,
                          "why": "Some campaign rules are only visible after login. Read them, then approve."})
        raise RetryLater("awaiting approval: campaign rules not fully visible", dt.timedelta(hours=1))
    from .briefs import needs_owner_publishing
    from .publishing import ManualPublisher, PublishResult
    pub = ManualPublisher() if needs_owner_publishing(c) else get_publisher(a)   # official sound: in-app only
    if a.platform == "youtube" and not isinstance(pub, ManualPublisher) and not youtube_api_slot(s, sub):
        res = PublishResult(ok=False, error=f"dzienny limit YouTube API ({youtube_daily_uploads()} uploadów/dobę "
                                            "na projekt Google) zarezerwowany dla cenniejszych klipów — wniosek o "
                                            "zwiększenie limitu: panel Auto-publikacja")
    else:
        res = pub.publish(Path(clip.path), sub.caption, a)
    if res.ok and res.url:
        mark_published(s, sub, res.url, res.confirmation)
        return {"published": res.url}
    if not res.manual_task and res.error:
        # automatic publishing failed: tell the owner why once, and hand the clip over manually so nothing is lost
        sub.last_error = res.error[:500]
        audit(s, "publisher", "auto_publish_failed", "submission", sub.id, level="warning", error=res.error[:300])
        notify(s, "publish_failed", f"Auto-publikacja na {a.platform}/@{a.username or a.label} nie wyszła: "
                                    f"{res.error[:200]} — klip przychodzi do ręcznej publikacji.")
        res.manual_task = "fallback to manual"
    if res.manual_task:
        sub.publish_confirmation = HANDED_TO_OWNER
        text = (f"PUBLISH #{sub.id} on {a.platform}/@{a.username or a.label} — '{c.name}'\n"
                + (f"Title: {qc.youtube_title(clip)}\n" if a.platform == "youtube" else "")
                + f"Caption (copy):\n{sub.caption}\n\nPo wrzuceniu wklej tu po prostu link do posta"
                + (" (albo nic — konto jest podłączone, fabryka sama znajdzie post)" if _connected(a) else "")
                + f".\n(ręcznie: /posted {sub.id} <link>)")
        carousel = ((clip.moment_breakdown or {}).get("reel") or {}).get("carousel") or []
        if carousel:
            text += (f"\nRolka marki: możesz też wrzucić ją jako karuzelę zdjęć ({len(carousel)} slajdów PNG): "
                     f"{Path(carousel[0]).parent}")
        from .notify import telegram_send_video
        if not telegram_send_video(Path(clip.path), text):
            notify(s, "publish_task", text + f"\nFile: {clip.path}")
        else:
            audit(s, "notify", "notify:publish_task", "submission", sub.id, sent_video=True)
        return {"manual": True, "auto_error": res.error or None}
    return {"manual": True}


def mark_published(s: Session, sub: Submission, url: str, confirmation: str = "") -> None:
    dup = s.scalar(select(Submission).where(Submission.published_url == url, Submission.id != sub.id))
    if dup:
        raise ValueError(f"URL already recorded on submission {dup.id}")
    c = s.get(Campaign, sub.campaign_id)
    sub.published_url, sub.published_at, sub.publish_confirmation = url, now(), confirmation
    window = c.submission_window_hours or ADAPTERS[c.marketplace].known_rules.get("submission_window_hours")
    sub.submission_deadline_at = now() + dt.timedelta(hours=window) if window else None
    sub.status = "awaiting_submission"
    clip = s.get(Clip, sub.clip_id)
    clip.status = "published"
    audit(s, "publisher", "published", "submission", sub.id, url=url)
    enqueue(s, "submit", {"submission_id": sub.id}, dedupe_key=f"submit:{sub.id}")


# ================================================================ submission
def submit(s: Session, submission_id: int) -> dict[str, Any]:
    sub = s.get(Submission, submission_id)
    if sub.status != "awaiting_submission":
        return {"skipped": sub.status}
    prior = s.scalar(select(Submission).where(Submission.campaign_id == sub.campaign_id,
                                              Submission.published_url == sub.published_url,
                                              Submission.submitted_at.is_not(None), Submission.id != sub.id))
    if prior:
        sub.status, sub.last_error = "rejected", f"duplicate of submission {prior.id}; not resubmitted"
        return {"skipped": "duplicate"}
    c, a = s.get(Campaign, sub.campaign_id), s.get(SocialAccount, sub.account_id)
    res = get_adapter(c.marketplace).submit(c.external_id, sub.published_url, a.username or a.label)
    if res.ok:
        mark_submitted(s, sub, res.confirmation)
        return {"submitted": res.confirmation}
    deadline = f"{sub.submission_deadline_at:%Y-%m-%d %H:%M} UTC" if sub.submission_deadline_at else "see campaign"
    notify(s, "submission_deadline", f"SUBMIT #{sub.id} — campaign '{c.name}' ({c.marketplace})\n"
                                     f"Account: {a.platform}/{a.username or a.label}\nVideo: {sub.published_url}\n"
                                     f"Submit at: {c.url}\nDeadline: {deadline}\n"
                                     f"{res.error and 'Auto-submit error: ' + res.error[:150]}\n"
                                     f"Po zgłoszeniu kliknij przycisk poniżej (albo /submitted {sub.id})",
           markup=submitted_button(sub.id))
    return {"manual": True, "error": res.error}


def mark_submitted(s: Session, sub: Submission, confirmation: str = "") -> None:
    sub.status, sub.submitted_at, sub.submission_confirmation = "submitted", now(), confirmation
    audit(s, "submissions", "submitted", "submission", sub.id, confirmation=confirmation)


def check_deadlines(s: Session) -> int:
    """Escalate submissions whose deadline is close; never let one expire silently."""
    n = 0
    for sub in s.scalars(select(Submission).where(Submission.status == "awaiting_submission",
                                                  Submission.submission_deadline_at.is_not(None))):
        left = (sub.submission_deadline_at - now()).total_seconds() / 3600
        if left < 0:
            sub.status, sub.last_error = "rejected", "submission deadline expired"
            notify(s, "submission_deadline", f"DEADLINE MISSED for submission #{sub.id} ({sub.published_url}).")
        elif left < 6:
            stage = "1h" if left < 1 else "6h"            # remind twice, not every 15 minutes
            key = f"deadline_warn:{sub.id}"
            if get_flag(s, key) != stage:
                set_flag(s, key, stage)
                notify(s, "submission_deadline", f"{'⚠️ ' if stage == '1h' else ''}{left:.1f} h do terminu zgłoszenia "
                                                 f"#{sub.id}: {sub.published_url} — po zgłoszeniu kliknij przycisk",
                       markup=submitted_button(sub.id))
                n += 1
    return n


# ================================================================ outcomes
REJECTION_CATEGORIES = {"duration", "content_rules", "wrong_source", "duplicate", "branding", "hashtags",
                        "disclosure", "quality", "views_not_organic", "late", "other"}


def record_rejection(s: Session, sub: Submission, category: str, reason: str) -> None:
    category = category if category in REJECTION_CATEGORIES else "other"
    sub.status, sub.rejection_category, sub.rejection_reason = "rejected", category, reason
    rule = ComplianceRule(marketplace=sub.marketplace, campaign_id=sub.campaign_id, category=category,
                          rule=f"Rejected #{sub.id}: {reason}", source_submission_id=sub.id)
    import re as _re
    m = _re.search(r"(?:max|under|shorter than|less than)\s*(\d+)\s*s", reason, _re.I)
    if category == "duration" and m:
        rule.check = {"type": "max_duration", "value": float(m.group(1))}
    s.add(rule)
    audit(s, "submissions", "rejected", "submission", sub.id, category=category, reason=reason)
    notify(s, "rejected_clip", f"Submission #{sub.id} rejected ({category}): {reason}. Rule recorded for future QC.")


def metrics_due(s: Session, sub: Submission) -> bool:
    """Refresh cadence by post age (each lookup costs a tracker credit): <3 d every 6 h, <14 d daily,
    <30 d every 3 days, then never (campaign earning windows are ~30 days)."""
    if not sub.published_at:
        return False
    age_d = (now() - sub.published_at).total_seconds() / 86400
    if age_d > 30:
        return False
    every_h = 6 if age_d < 3 else 24 if age_d < 14 else 72
    last = s.scalar(select(func.max(MetricSnapshot.observed_at)).where(MetricSnapshot.submission_id == sub.id))
    return last is None or (now() - last).total_seconds() / 3600 >= every_h - 0.5


def refresh_metrics(s: Session, platform_stats=None) -> int:
    """Public view counts. Posts on accounts connected for auto-publishing are read for free through the platform's
    own API; the rest through Crayo View Tracker (1 tracker credit per lookup). Public views are NOT eligible views;
    only marketplace-reported figures go into eligible_views/approved earnings."""
    from .autopublish import PlatformStats, connected
    has_crayo = secret_present("CRAYO_API_KEY")
    ps = platform_stats or PlatformStats()
    cr = crayo_ok = None
    n = 0
    platform_map = {"x": "twitter"}
    from .crayo import usd_per_credit
    accounts: dict[int, SocialAccount | None] = {}
    for sub in s.scalars(select(Submission).where(Submission.published_url.is_not(None),
                                                  Submission.status.in_(["published", "awaiting_submission", "submitted",
                                                                         "under_review", "approved", "earning"]))):
        if not metrics_due(s, sub):
            continue
        if sub.account_id not in accounts:
            accounts[sub.account_id] = s.get(SocialAccount, sub.account_id)
        acc = accounts[sub.account_id]
        post, source = None, "platform_api"
        if acc is not None and connected(acc):
            post = ps.stats(acc, sub.published_url, sub.publish_confirmation or "")
        if post is None:
            if not has_crayo or crayo_ok is False:
                continue
            if cr is None:
                from .crayo import CrayoClient
                cr = CrayoClient()
            source = "crayo_tracker"
            try:
                check_spend(s, usd_per_credit("tracker"), "view tracker lookup")
            except Exception:  # noqa: BLE001 - spend limit reached: no more paid lookups today
                crayo_ok = False
                continue
            try:
                post = cr.post_stats(platform_map.get(sub.platform, sub.platform), sub.published_url)
            except Exception as e:  # noqa: BLE001
                from .crayo import CrayoError
                if isinstance(e, CrayoError) and e.status in (401, 402, 403):
                    # bad key / no credits: one alert and stop paid lookups, instead of hundreds of failures
                    notify(s, "system_error", f"Crayo odrzuca zapytania (HTTP {e.status}: {e.code}) — sprawdź klucz "
                                              "i kredyty w Konfiguracji. Odświeżanie wyświetleń wstrzymane do następnego cyklu.")
                    audit(s, "analytics", "metrics_auth_failed", level="warning", status=e.status)
                    crayo_ok = False
                    continue
                audit(s, "analytics", "metrics_failed", "submission", sub.id, level="warning", error=str(e)[:200])
                continue
        views = post.get("view_count") or post.get("play_count")
        s.add(MetricSnapshot(submission_id=sub.id, source=source, views=views,
                             likes=post.get("like_count"), comments=post.get("comment_count"),
                             shares=post.get("share_count"), saves=post.get("save_count")))
        if views is not None:
            prev = sub.views or 0
            sub.views = views
            c = s.get(Campaign, sub.campaign_id)
            sub.earnings_estimated_usd = round(clip_gross(c, views), 2)   # ESTIMATE ONLY
            if views >= 100_000 and prev < 100_000:
                notify(s, "viral_clip", f"Submission #{sub.id} passed 100k public views: {sub.published_url}")
        n += 1
    return n
