"""Telegram Control Center (long polling). Only TELEGRAM_OWNER_ID can control it; every other sender is
ignored and logged. The token is read from the environment and never logged."""
from __future__ import annotations

import time
from typing import Callable

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import campaigns as camp
from . import pipeline
from .config import secret, settings
from .growth import breakdowns, recommendations
from .manager import daily_report, money, overview
from .models import (Approval, Campaign, Clip, Experiment, Integration, Job, LedgerEntry, SocialAccount,
                     Submission, now)
from .ops import audit, enqueue, set_flag, session

HELP = """Commands
/zadania — 5 najcenniejszych rzeczy do zrobienia teraz
/status /report /weekly /monthly /dailyplan /manager — state, reports & plans
/campaigns /discover /opportunities /campaign <id>
/accounts /integrations /siec /konta_nowe
/production /queue /submissions
/analytics /earnings /profit /costs /strategy /experiments
/approve <id> /reject <id> — pending approvals
/posted <submission_id> <url> — confirm a manual post
/submitted <submission_id> — confirm a manual marketplace submission
/rejected <submission_id> <category> <reason> — record a marketplace rejection
/approved <submission_id> — record marketplace approval
/paid <amount_usd> <marketplace> [note] — record money actually received
/source <campaign_id> <direct-video-url> — fetch official source material
/pause /resume /stopall"""


def _table(rows: list[str], empty: str = "(none)") -> str:
    return "\n".join(rows) if rows else empty


def c_status(s: Session, a: list[str]) -> str:
    from .scale import fleet
    f = fleet(s)
    return "\n".join([*(f"{k}: {v}" for k, v in overview(s).items()),
                      f"workers: {f['workers']} ({f['heavy']} heavy) on {f['hosts']} machine(s), "
                      f"jobs running {f['jobs_running']}, ready {f['jobs_ready']}"])


def c_campaigns(s: Session, a: list[str]) -> str:
    rows = s.scalars(select(Campaign).where(Campaign.status == "active").order_by(Campaign.score.desc()).limit(15))
    return _table([f"#{c.id} [{c.priority}] {c.score or 0:.0f} {c.name[:40]} — {camp.fmt_rate(c)} ({c.marketplace})"
                   f"{' ✅' if c.selected else ''}" for c in rows])


def c_discover(s: Session, a: list[str]) -> str:
    enqueue(s, "discover", {}, dedupe_key=f"discover:manual:{now():%Y%m%d%H%M}")
    return "Discovery queued. New HIGH-priority campaigns will be announced."


def c_opps(s: Session, a: list[str]) -> str:
    return _table([f"#{r['id']} {r['name'][:40]} [{r['marketplace']}] {r['rate']} score {r['score']:.0f} "
                   f"exp. net/h ${r['expected_net_per_hour']}" for r in camp.recommend_allocation(s, 8)])


def c_campaign(s: Session, a: list[str]) -> str:
    c = s.get(Campaign, int(a[0])) if a and a[0].isdigit() else None
    if not c:
        return "usage: /campaign <id>"
    p = c.profitability or {}
    sc = "\n".join(f"  {k}: net ${p[k]['net_usd']} (views/clip {p[k]['views_per_clip']}, p(appr) {p[k]['approval_prob']})"
                   for k in ("worst", "conservative", "expected", "high") if k in p)
    return (f"#{c.id} {c.name}\n{c.marketplace} · {c.brand} · {c.status} · {c.priority} {c.score}\n{camp.fmt_rate(c)} · "
            f"min ${c.min_payout_usd} · max/video ${c.max_payout_per_video_usd} · budget left ${c.budget_available_usd}\n"
            f"platforms {c.platforms} · lang {c.language or '?'} · application {c.requires_application}\n"
            f"score {c.score_breakdown}\nScenarios (6 clips):\n{sc}\n{c.url}\n\n{(c.description or '')[:600]}")


def c_accounts(s: Session, a: list[str]) -> str:
    return _table([f"{x.label}: @{x.username or '?'} {x.status} auth={x.auth_status} publish={x.publish_method}"
                   for x in s.scalars(select(SocialAccount).order_by(SocialAccount.platform, SocialAccount.label))])


def c_integrations(s: Session, a: list[str]) -> str:
    return _table([f"{i.label}: {i.status}{' — ' + i.last_error if i.last_error else ''}"
                   for i in s.scalars(select(Integration).where(Integration.kind != "social"))])


def c_production(s: Session, a: list[str]) -> str:
    rows = s.scalars(select(Clip).order_by(Clip.id.desc()).limit(10))
    return _table([f"clip {c.id} c#{c.campaign_id} {c.engine} {c.status} QC {c.qc_score}" for c in rows])


def c_queue(s: Session, a: list[str]) -> str:
    rows = s.scalars(select(Job).where(Job.status.in_(["queued", "running"])).order_by(Job.run_at).limit(15))
    return _table([f"job {j.id} {j.kind} {j.status} at {j.run_at:%m-%d %H:%M}" for j in rows])


def c_submissions(s: Session, a: list[str]) -> str:
    rows = s.scalars(select(Submission).order_by(Submission.id.desc()).limit(12))
    return _table([f"#{x.id} c#{x.campaign_id} {x.platform} {x.status} views {x.views or '-'} "
                   f"{x.published_url or ''}" for x in rows])


def c_earnings(s: Session, a: list[str]) -> str:
    m = money(s)
    return (f"ESTIMATED (not money): ${m['estimated']:.2f}\nPending: ${m['pending']:.2f}\nApproved: ${m['approved']:.2f}\n"
            f"Withdrawable: ${m['withdrawable']:.2f}\nPAID (received): ${m['paid']:.2f}")


def c_profit(s: Session, a: list[str]) -> str:
    m = money(s)
    return f"Cash basis: received ${m['paid']:.2f} − costs ${m['costs']:.2f} = ${m['net_profit_cash']:.2f}"


def c_costs(s: Session, a: list[str]) -> str:
    rows = s.execute(select(LedgerEntry.category, LedgerEntry.amount_usd).where(LedgerEntry.kind == "cost")).all()
    agg: dict[str, float] = {}
    for cat, amt in rows:
        agg[cat] = agg.get(cat, 0) + amt
    return _table([f"{k}: ${v:.2f}" for k, v in agg.items()]) + \
        f"\nLimits: ${settings.daily_spend_limit_usd}/day, ${settings.monthly_spend_limit_usd}/month"


def c_period(days: int) -> Callable[[Session, list[str]], str]:
    def f(s: Session, a: list[str]) -> str:
        from .manager import period_report
        return period_report(s, days)
    return f


def c_strategy(s: Session, a: list[str]) -> str:
    return "\n".join(recommendations(breakdowns(s)))


def c_experiments(s: Session, a: list[str]) -> str:
    return _table([f"#{e.id} [{e.status}] {e.hypothesis}\n   {e.conclusion or 'collecting data'}"
                   for e in s.scalars(select(Experiment))])


def c_dailyplan(s: Session, a: list[str]) -> str:
    sel = list(s.scalars(select(Campaign).where(Campaign.selected)))
    pend = s.scalars(select(Approval).where(Approval.status == "pending")).all()
    waiting = s.scalars(select(Submission).where(Submission.status.in_(["ready_to_publish", "awaiting_submission"]))).all()
    return "\n".join(["Today:", *(f"• produce for #{c.id} {c.name[:40]}" for c in sel),
                      f"• {len(waiting)} posts/submissions waiting", f"• {len(pend)} approvals for you"])


def c_manager(s: Session, a: list[str]) -> str:
    return daily_report(s)


def c_decide(decision: str) -> Callable[[Session, list[str]], str]:
    def f(s: Session, a: list[str]) -> str:
        ap = s.get(Approval, int(a[0])) if a and a[0].isdigit() else None
        if not ap or ap.status != "pending":
            pend = s.scalars(select(Approval).where(Approval.status == "pending")).all()
            return "Pending:\n" + _table([f"#{p.id} {p.kind}: {p.summary}" for p in pend])
        ap.status, ap.decided_at = decision, now()
        audit(s, "owner", f"approval_{decision}", "approval", ap.id, kind=ap.kind)
        return f"Approval #{ap.id} {decision}."
    return f


def c_posted(s: Session, a: list[str]) -> str:
    if len(a) < 2 or not a[0].isdigit() or not a[1].startswith("http"):
        return "usage: /posted <submission_id> <url>"
    sub = s.get(Submission, int(a[0]))
    if sub is None:
        return "unknown submission"
    pipeline.mark_published(s, sub, a[1], "confirmed by owner via Telegram")
    return f"#{sub.id} marked published; submission step queued."


class Reply(str):
    """Bot reply text that may carry Telegram buttons."""
    markup: dict | None = None


def _reply(text: str, markup: dict | None) -> Reply:
    r = Reply(text)
    r.markup = markup
    return r


def handle_callback(data: str, sender_id: str) -> str:
    """Button taps. Only the owner's taps count."""
    if not settings.telegram_owner_id or str(sender_id) != str(settings.telegram_owner_id):
        return "⛔"
    if data.startswith("sub:") and data[4:].isdigit():
        with session() as s:
            sub = s.get(Submission, int(data[4:]))
            if sub is None:
                return "Nie ma takiego klipu"
            if sub.status != "awaiting_submission":
                return f"#{sub.id}: już {sub.status}"
            pipeline.mark_submitted(s, sub, "confirmed by owner via Telegram button")
            return f"✅ #{sub.id} zgłoszone — fabryka śledzi wyświetlenia"
    return "?"


def c_link(s: Session, text: str) -> str:
    """The owner just pastes/shares the post link — no numbers, no commands."""
    match, cands, url = pipeline.match_posted_link(s, text)
    if url is None:
        return HELP
    if match is not None:
        try:
            pipeline.mark_published(s, match, url, "confirmed by owner via Telegram (link)")
        except ValueError:
            return "Ten link jest już zapisany ✅"
        c = s.get(Campaign, match.campaign_id)
        from .notify import submitted_button
        return _reply(f"✅ Zapisane jako #{match.id} ({c.name[:40]}).\nTeraz zgłoś link w kampanii: {c.url}\n"
                      "Potem kliknij przycisk poniżej.", submitted_button(match.id))
    if not cands:
        return "Nie mam żadnego klipu czekającego na tej platformie. Jeśli to pomyłka: /posted <nr> <link>"
    opts = "\n".join(f"/posted {x.id} {url}" for x in cands[:6])
    return "Kilka klipów pasuje — wybierz właściwy (kliknij/skopiuj):\n" + opts


def c_submitted(s: Session, a: list[str]) -> str:
    sub = s.get(Submission, int(a[0])) if a and a[0].isdigit() else None
    if not sub:
        return "usage: /submitted <submission_id>"
    pipeline.mark_submitted(s, sub, "confirmed by owner via Telegram")
    return f"#{sub.id} marked submitted."


def c_rejected(s: Session, a: list[str]) -> str:
    sub = s.get(Submission, int(a[0])) if a and a[0].isdigit() else None
    if not sub or len(a) < 3:
        return f"usage: /rejected <id> <category> <reason>; categories: {', '.join(sorted(pipeline.REJECTION_CATEGORIES))}"
    pipeline.record_rejection(s, sub, a[1], " ".join(a[2:]))
    return f"#{sub.id} rejection recorded; QC rule added."


def c_approved(s: Session, a: list[str]) -> str:
    sub = s.get(Submission, int(a[0])) if a and a[0].isdigit() else None
    if not sub:
        return "usage: /approved <submission_id>"
    sub.status = "approved"
    audit(s, "owner", "marketplace_approved", "submission", sub.id)
    return f"#{sub.id} marked approved by marketplace."


def c_paid(s: Session, a: list[str]) -> str:
    try:
        amt = float(a[0])
    except (IndexError, ValueError):
        return "usage: /paid <amount_usd> <marketplace> [note]"
    s.add(LedgerEntry(kind="revenue", category=f"payout:{a[1] if len(a) > 1 else '?'}", amount_usd=amt,
                      status="paid", note=" ".join(a[2:])))
    audit(s, "owner", "payout_recorded", amount=amt)
    return f"Recorded ${amt:.2f} received."


def c_source(s: Session, a: list[str]) -> str:
    if len(a) < 2 or not a[0].isdigit():
        return "usage: /source <campaign_id> <direct-video-url>"
    enqueue(s, "fetch_source", {"campaign_id": int(a[0]), "url": a[1]})
    return "Source download queued (only use links from the campaign brief)."


def c_state(state: str) -> Callable[[Session, list[str]], str]:
    def f(s: Session, a: list[str]) -> str:
        set_flag(s, "run_state", state)
        audit(s, "owner", f"run_state:{state}", level="warning")
        if state == "stopped":
            for j in s.scalars(select(Job).where(Job.status == "queued")):
                j.status = "cancelled"
        return {"paused": "Paused: no new production/publishing/submission. Monitoring continues.",
                "running": "Resumed.", "stopped": "EMERGENCY STOP: all queued jobs cancelled, worker idle. /resume to restart."}[state]
    return f


def c_tasks(s: Session, a: list[str]) -> str:
    """The 5 most valuable things to do right now (owner time is the bottleneck)."""
    from .manager import publish_priority
    from .pipeline import owner_publish_queue
    pub = owner_publish_queue(s)
    from .accounts import split_by_capacity
    ranked = split_by_capacity(s, sorted(pub, key=lambda x: publish_priority(s, x), reverse=True))[0][:5]
    due = s.scalars(select(Submission).where(Submission.status == "awaiting_submission")
                    .order_by(Submission.submission_deadline_at)).all()[:5]
    lines = []
    for x in due:
        dl = f"{x.submission_deadline_at:%d.%m %H:%M} UTC" if x.submission_deadline_at else "wg briefu"
        lines.append(f"ZGŁOŚ #{x.id} do {dl}: {x.published_url} → /submitted {x.id}")
    for x in ranked:
        acc = s.get(SocialAccount, x.account_id)
        lines.append(f"PUBLIKUJ #{x.id} ~${publish_priority(s, x):.2f} na {x.platform} @{acc.username or acc.label}"
                     f" → po wrzuceniu /posted {x.id} <link>")
    return "\n".join(lines) if lines else "Nic pilnego ✅"


def c_network(s: Session, a: list[str]) -> str:
    from .network import account_health
    rows = [r for r in account_health(s) if r["status"] != "planned"]
    weak = sorted((r for r in rows if r["health"] < 80), key=lambda r: r["health"])
    head = f"Sieć: {len(rows)} kont, {sum(r['posts_7d'] for r in rows)} postów w 7 dni."
    return head + ("\n" + "\n".join(f"{r['label']} ({r['health']}): {'; '.join(r['flags'][:3])}" for r in weak[:10])
                   if weak else "\nWszystkie konta w dobrej formie.")


def c_new_accounts(s: Session, a: list[str]) -> str:
    from .account_planner import NICHE_LABEL_PL
    planned = s.scalars(select(SocialAccount).where(SocialAccount.status == "planned")).all()
    if not planned:
        return "Brak kont do założenia. Fabryka przygotuje kolejne przy następnym cyklu."
    return "Do założenia (panel → 📝 Wpisz dane):\n" + "\n".join(
        f"• {x.label}: {NICHE_LABEL_PL.get(x.niche, x.niche)} ({x.language})" for x in planned)


COMMANDS: dict[str, Callable[[Session, list[str]], str]] = {
    "status": c_status, "report": c_manager, "campaigns": c_campaigns, "discover": c_discover,
    "opportunities": c_opps, "campaign": c_campaign, "accounts": c_accounts, "integrations": c_integrations,
    "production": c_production, "queue": c_queue, "submissions": c_submissions, "analytics": c_strategy,
    "earnings": c_earnings, "profit": c_profit, "costs": c_costs, "strategy": c_strategy,
    "experiments": c_experiments, "dailyplan": c_dailyplan, "manager": c_manager,
    "pause": c_state("paused"), "resume": c_state("running"), "stopall": c_state("stopped"),
    "approve": c_decide("approved"), "reject": c_decide("rejected"), "help": lambda s, a: HELP,
    "start": lambda s, a: HELP, "posted": c_posted, "submitted": c_submitted, "rejected": c_rejected,
    "approved": c_approved, "paid": c_paid, "source": c_source, "weekly": c_period(7), "monthly": c_period(30),
    "zadania": c_tasks, "tasks": c_tasks, "siec": c_network, "network": c_network, "konta_nowe": c_new_accounts, "newaccounts": c_new_accounts,
}


def pairing_code(s: Session) -> str:
    """One-time code shown in the dashboard. Whoever sends it to the bot (while no owner is set) becomes the owner —
    nobody has to look up a numeric Telegram ID, and a stranger who finds the bot cannot take it over."""
    import secrets as pysecrets
    from .ops import get_flag, set_flag
    code = get_flag(s, "tg_pair_code")
    if not code:
        code = f"{pysecrets.randbelow(900000) + 100000}"
        set_flag(s, "tg_pair_code", code)
        set_flag(s, "tg_pair_fails", "0")
    return code


def _try_pair(text: str, sender_id: str) -> str:
    from .config import update_env
    from .ops import get_flag, set_flag
    with session() as s:
        code = pairing_code(s)
        sent = text.replace("/start", "").strip()
        if sent == code and sender_id:
            update_env({"TELEGRAM_OWNER_ID": str(sender_id)})
            set_flag(s, "tg_pair_code", "")
            audit(s, "owner", "telegram_owner_paired")
            return "✅ Połączono z Clipping Factory. Od teraz tylko Ty sterujesz botem i tu będą przychodzić klipy. /help"
        if sent:
            fails = int(get_flag(s, "tg_pair_fails", "0") or 0) + 1
            set_flag(s, "tg_pair_fails", str(fails))
            if fails >= 10:                         # brute-force guard: new code, shown only in the dashboard
                set_flag(s, "tg_pair_code", "")
                audit(s, "telegram", "pairing_code_rotated", level="warning")
        return "Wyślij kod parowania z panelu fabryki (Konfiguracja → Telegram)."


def handle_text(text: str, sender_id: str) -> str | None:
    if not settings.telegram_owner_id:
        return _try_pair(text or "", str(sender_id or ""))
    if str(sender_id) != str(settings.telegram_owner_id):
        with session() as s:
            audit(s, "telegram", "unauthorized_sender", level="warning", sender=str(sender_id))
        return None
    parts = text.strip().split()
    if parts and not parts[0].startswith("/") and "http" in text:
        with session() as s:
            return c_link(s, text)
    if not parts or not parts[0].startswith("/"):
        return HELP
    cmd = parts[0][1:].split("@")[0].lower()
    fn = COMMANDS.get(cmd)
    if fn is None:
        return "Unknown command.\n" + HELP
    with session() as s:
        try:
            return fn(s, parts[1:])
        except Exception as e:  # noqa: BLE001
            return f"Error: {str(e)[:300]}"


def run_bot() -> None:
    token = secret("TELEGRAM_BOT_TOKEN")
    if not token:
        raise SystemExit("TELEGRAM_BOT_TOKEN not set")
    base = f"https://api.telegram.org/bot{token}"
    offset = 0
    with httpx.Client(timeout=70) as cl:
        while True:
            try:
                r = cl.get(f"{base}/getUpdates", params={"timeout": 60, "offset": offset})
                for upd in r.json().get("result", []):
                    offset = upd["update_id"] + 1
                    cb = upd.get("callback_query")
                    if cb:
                        answer = handle_callback(cb.get("data", ""), str((cb.get("from") or {}).get("id", "")))
                        cl.post(f"{base}/answerCallbackQuery", json={"callback_query_id": cb["id"], "text": answer[:190]})
                        if (cb.get("message") or {}).get("chat") and answer.startswith("✅"):
                            cl.post(f"{base}/sendMessage", json={"chat_id": cb["message"]["chat"]["id"], "text": answer})
                        continue
                    msg = upd.get("message") or {}
                    reply = handle_text(msg.get("text", ""), str((msg.get("from") or {}).get("id", "")))
                    if reply:
                        markup = getattr(reply, "markup", None)
                        chunks = [reply[i:i + 3900] for i in range(0, len(reply), 3900)]
                        for n, chunk in enumerate(chunks):
                            body = {"chat_id": msg["chat"]["id"], "text": chunk, "disable_web_page_preview": True}
                            if markup and n == len(chunks) - 1:
                                body["reply_markup"] = markup
                            cl.post(f"{base}/sendMessage", json=body)
            except httpx.HTTPError:
                time.sleep(5)
