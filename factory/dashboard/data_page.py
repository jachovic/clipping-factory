"""'Wpisz dane' — every value the owner has to type by hand, in one place, ordered by urgency.
Never asks for passwords: only handles, links, ticks and numbers copied from apps/marketplaces."""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select

from ..config import secret_present
from ..models import Campaign, LedgerEntry, SocialAccount, Submission, now
from ..network import checklist_for, checklist_progress, record_metrics
from ..ops import audit, get_flag, set_flag, session
from .setup_page import _auth_dep, _esc, quick_buttons

router = APIRouter()
RESULT_STATUSES = ["submitted", "under_review", "approved", "rejected", "earning", "pending_payout", "paid"]
REJECT_CATS = ["duration", "content_rules", "wrong_source", "duplicate", "branding", "hashtags", "disclosure",
               "quality", "views_not_organic", "late", "other"]


def _num(v, cast=float):
    try:
        v = str(v).replace(",", ".").replace(" ", "").strip()
        return cast(float(v)) if v else None
    except ValueError:
        return None


def render_data(msg: str = "") -> str:
    from ..account_planner import NICHE_LABEL_PL
    with session() as s:
        planned = list(s.scalars(select(SocialAccount).where(SocialAccount.status == "planned")))
        live = list(s.scalars(select(SocialAccount).where(SocialAccount.status.in_(["registered", "active", "paused"]))
                              .order_by(SocialAccount.platform, SocialAccount.label)))
        subs = list(s.scalars(select(Submission).where(Submission.status.in_(RESULT_STATUSES[:-1]))
                              .order_by(Submission.submitted_at)))
        camps = {c.id: c for c in s.scalars(select(Campaign).where(Campaign.id.in_({x.campaign_id for x in subs})))}
        accs = {a.id: a for a in live}
        subs_cfg = json.loads(get_flag(s, "subscriptions", "{}") or "{}")
    todo = []
    if not secret_present("CRAYO_API_KEY") or not secret_present("TELEGRAM_BOT_TOKEN"):
        todo.append("<a href='/s/setup'>klucze w Konfiguracji</a>")
    if planned:
        todo.append(f"{len(planned)} nowe konta do założenia")
    stale = [a for a in live if a.metrics_updated_at is None or (now() - a.metrics_updated_at).days >= 7]
    if stale:
        todo.append(f"statystyki {len(stale)} kont")
    if subs:
        todo.append(f"wyniki {len(subs)} zgłoszeń")

    with session() as s:
        from ..account_planner import suggest_existing
        hints = {x["id"]: x["suggested"] for x in suggest_existing(s) if x.get("id")}

    def checks(a: SocialAccount) -> str:
        return "".join(f"<label style='display:block'><input type=checkbox name=ck_{k} value=1 "
                       f"{'checked' if (a.checklist or {}).get(k) else ''}> {_esc(label)}</label>"
                       for k, label in checklist_for(a.platform))

    planned_rows = "".join(
        f"<tr><td><b>{a.label}</b><div class=note>{_esc(NICHE_LABEL_PL.get(a.niche, a.niche))} · {a.language}</div>"
        f"<a href='/af/kit/{_esc((a.notes or '').removeprefix('kit:'))}/README.md' target=_blank>pakiet: nazwy i instrukcja</a> · "
        f"<a href='/af/kit/{_esc((a.notes or '').removeprefix('kit:'))}/avatar.png' target=_blank>avatar</a></td>"
        f"<td><form method=post action='/data/account/{a.id}'>"
        f"<input name=username placeholder='@nazwa (wymagane)' required size=18><br>"
        f"<input name=profile_url placeholder='link do profilu' size=28><br>"
        f"<input name=email_hint placeholder='który e-mail (np. konto1@...)' size=28></td>"
        f"<td>{checks(a)}</td><td><button>Zapisz — konto założone</button></form>"
        f"<div style='margin-top:6px'><a href='/af/wizard/{a.id}'><button type=button>Asystent zakładania ↗</button></a></div></td></tr>"
        for a in planned)
    live_rows = "".join(
        f"<tr><td><b>{a.label}</b> @{_esc(a.username or '?')}<div class=note>{_esc(a.niche or 'brak niszy')} · "
        f"checklista {'/'.join(map(str, checklist_progress(a)))}</div></td>"
        f"<td><form method=post action='/data/account/{a.id}'>"
        f"<input name=username value='{_esc(a.username)}' placeholder='@nazwa' size=16><br>"
        f"<input name=profile_url value='{_esc(a.profile_url)}' placeholder='link do profilu' size=26><br>"
        f"<input name=email_hint value='{_esc(a.email_hint)}' placeholder='który e-mail' size=26><br>"
        f"<input name=niche value='{_esc(a.niche or hints.get(a.id, ''))}' placeholder='nisza' size=14"
        f"{' title=' + chr(39) + 'sugestia z analizy rynku' + chr(39) if not a.niche else ''}> "
        f"<input name=language value='{_esc(a.language)}' size=3></td>"
        f"<td>{checks(a)}</td><td><button>Zapisz</button></form></td></tr>" for a in live)
    metric_rows = "".join(
        f"<tr><td>{a.label} @{_esc(a.username or '?')}</td>"
        f"<td>{a.followers if a.followers is not None else '—'}</td>"
        f"<td>{a.metrics_updated_at.strftime('%d.%m') if a.metrics_updated_at else 'nigdy'}</td>"
        f"<td><input name=f_{a.id} placeholder='obserwujący' size=10 form=metricsform></td>"
        f"<td><input name=v_{a.id} placeholder='wyświetlenia 7 dni' size=14 form=metricsform></td></tr>" for a in live)
    result_rows = "".join(
        f"<tr><td>#{x.id}<div class=note>{_esc(camps[x.campaign_id].name[:40]) if x.campaign_id in camps else ''}</div>"
        f"<a href='{_esc(x.published_url)}' target=_blank rel=noopener>post</a> · "
        f"{_esc(accs[x.account_id].label) if x.account_id in accs else ''}</td>"
        f"<td><form method=post action='/data/result/{x.id}'><select name=status>"
        + "".join(f"<option {'selected' if st == x.status else ''}>{st}</option>" for st in RESULT_STATUSES)
        + f"</select></td><td><input name=eligible_views value='{x.eligible_views or ''}' size=9 placeholder='kwalif. wyśw.'></td>"
          f"<td><input name=approved value='{x.earnings_approved_usd or ''}' size=6 placeholder='$ zatw.'></td>"
          f"<td><input name=paid value='{x.earnings_paid_usd or ''}' size=6 placeholder='$ wypł.'></td>"
          f"<td><select name=category><option value=''>— jeśli odrzucone —</option>"
        + "".join(f"<option>{c}</option>" for c in REJECT_CATS)
        + "</select><input name=reason placeholder='powód odrzucenia' size=18></td><td><button>Zapisz</button></form></td></tr>"
        for x in subs)
    subs_list = ", ".join(f"{k}: ${v}" for k, v in subs_cfg.items()) or "brak"
    return f"""
{f"<div class=html>{_esc(msg)}</div>" if msg else ""}
<div class=html><b>Do uzupełnienia teraz:</b> {', '.join(todo) if todo else 'nic — wszystko aktualne ✅'}.
Nigdy nie wpisujemy tu haseł — tylko nazwy, linki, zaznaczenia i liczby z aplikacji.</div>

{quick_buttons()}
<section><h2>1. Nowe konta do założenia ({len(planned)})</h2>
<div class=note>Fabryka sama trzyma 3 gotowe propozycje (z najbardziej opłacalnych nisz). Załóż konto według pakietu,
wpisz dane i zapisz — od tej chwili konto dostaje klipy.</div>
<table><tr><th>Konto i pakiet</th><th>Dane</th><th>Checklista</th><th></th></tr>
{planned_rows or "<tr><td colspan=4 class=note>Brak — fabryka przygotuje kolejne przy następnym cyklu.</td></tr>"}</table></section>

<section><h2>2. Twoje konta — dane i checklista ({len(live)})</h2>
<table><tr><th>Konto</th><th>Dane</th><th>Checklista</th><th></th></tr>
{live_rows or "<tr><td colspan=4 class=note>Brak kont.</td></tr>"}</table></section>

<section><h2>3. Statystyki tygodnia (raz w tygodniu, ~5 min)</h2>
<div class=note>Przepisz z aplikacji: liczbę obserwujących i wyświetlenia z ostatnich 7 dni (TikTok/IG/YT: Analityka).</div>
<form id=metricsform method=post action='/data/metrics'></form>
<table><tr><th>Konto</th><th>Obserwujący</th><th>Ostatnio</th><th>Obserwujący teraz</th><th>Wyświetlenia 7 dni</th></tr>
{metric_rows or "<tr><td colspan=5 class=note>Brak kont.</td></tr>"}</table>
<div style='padding:10px 12px'><button form=metricsform>Zapisz statystyki</button></div></section>

<section><h2>4. Wyniki z marketplace'ów ({len(subs)})</h2>
<div class=note>Przepisz z panelu Content Rewards / Clipster: status zgłoszenia, kwalifikowane wyświetlenia i kwoty.
Tylko te liczby (nie publiczne wyświetlenia) liczą się jako prawdziwe zarobki.</div>
<table><tr><th>Zgłoszenie</th><th>Status</th><th>Kwalif. wyśw.</th><th>$ zatw.</th><th>$ wypł.</th><th>Odrzucenie</th><th></th></tr>
{result_rows or "<tr><td colspan=7 class=note>Brak zgłoszeń czekających na wynik.</td></tr>"}</table></section>

<section><h2>5. Wypłaty i koszty</h2>
<form method=post action='/data/payout' style='padding:10px 12px'><b>Wypłata otrzymana:</b>
<input name=amount placeholder='kwota USD' size=8 required> <select name=marketplace>
<option>content_rewards</option><option>clipster</option><option>vyro</option><option>whop</option><option>other</option></select>
<input name=note placeholder='notatka' size=20> <button>Zapisz wypłatę</button></form>
<form method=post action='/data/subscription' style='padding:0 12px 12px'><b>Subskrypcja miesięczna:</b>
<input name=name placeholder='np. crayo' size=10 required> <input name=usd placeholder='USD/mies. (0 = usuń)' size=14 required>
<button>Zapisz</button> <span class=note>obecnie: {_esc(subs_list)}</span></form></section>
"""


@router.post("/data/account/{account_id}")
async def data_account(account_id: int, request: Request, _: None = Depends(_auth_dep())):
    form = await request.form()
    with session() as s:
        a = s.get(SocialAccount, account_id)
        if a is None:
            return RedirectResponse("/s/data?msg=Nie ma takiego konta.", status_code=303)
        name = str(form.get("username", "")).strip().lstrip("@")
        if name:
            a.username = name[:128]
        url = str(form.get("profile_url", "")).strip()
        a.profile_url = url if url.startswith("https://") or not url else a.profile_url
        a.email_hint = str(form.get("email_hint", "")).strip()[:128]
        niche = str(form.get("niche", "")).strip().lower()
        if niche:
            a.niche = niche[:64]
        lang = str(form.get("language", "")).strip().lower()
        if lang.isalpha() and len(lang) <= 3:
            a.language = lang
        a.checklist = {k: bool(form.get(f"ck_{k}")) for k, _ in checklist_for(a.platform)}
        linked = set(a.marketplaces or [])
        for key, mkt in (("linked_cr", "content_rewards"), ("linked_clipster", "clipster")):
            if key in a.checklist:
                (linked.add if a.checklist[key] else linked.discard)(mkt)
        a.marketplaces = sorted(linked)
        if a.status == "planned" and a.username:
            a.status = "registered"
            a.created_on = now()
            a.checklist["created"] = True
            from ..campaigns import rescore_all
            rescore_all(s)
        audit(s, "owner", "account_data_saved", "social_account", a.id)
        label = a.label
    return RedirectResponse(f"/s/data?msg=Zapisano {label}.", status_code=303)


@router.post("/data/metrics")
async def data_metrics(request: Request, _: None = Depends(_auth_dep())):
    form = await request.form()
    n = 0
    with session() as s:
        for a in s.scalars(select(SocialAccount).where(SocialAccount.status.in_(["registered", "active", "paused"]))):
            f, v = _num(form.get(f"f_{a.id}"), int), _num(form.get(f"v_{a.id}"), int)
            if f is not None or v is not None:
                record_metrics(s, a, f, v)
                n += 1
        audit(s, "owner", "metrics_saved", count=n)
    return RedirectResponse(f"/s/data?msg=Zapisano statystyki {n} kont.", status_code=303)


@router.post("/data/result/{sid}")
async def data_result(sid: int, request: Request, _: None = Depends(_auth_dep())):
    from ..pipeline import record_rejection
    form = await request.form()
    with session() as s:
        x = s.get(Submission, sid)
        if x is None:
            return RedirectResponse("/s/data?msg=Nie ma takiego zgłoszenia.", status_code=303)
        st = str(form.get("status", x.status))
        ev, ap, pd = _num(form.get("eligible_views"), int), _num(form.get("approved")), _num(form.get("paid"))
        if ev is not None:
            x.eligible_views = ev
        if ap is not None:
            x.earnings_approved_usd = ap
        if pd is not None and pd > (x.earnings_paid_usd or 0):
            s.add(LedgerEntry(kind="revenue", category=f"payout:{x.marketplace}", amount_usd=pd - (x.earnings_paid_usd or 0),
                              status="paid", campaign_id=x.campaign_id, submission_id=x.id, note="from results form"))
            x.earnings_paid_usd = pd
        if st == "rejected" and x.status != "rejected":
            record_rejection(s, x, str(form.get("category") or "other"), str(form.get("reason") or "no reason given"))
        elif st in RESULT_STATUSES:
            x.status = st
        audit(s, "owner", "result_saved", "submission", sid, status=x.status)
    return RedirectResponse(f"/s/data?msg=Zapisano wynik #{sid}.", status_code=303)


@router.post("/data/payout")
async def data_payout(request: Request, _: None = Depends(_auth_dep())):
    form = await request.form()
    amt = _num(form.get("amount"))
    if not amt or amt <= 0:
        return RedirectResponse("/s/data?msg=Podaj kwotę.", status_code=303)
    with session() as s:
        s.add(LedgerEntry(kind="revenue", category=f"payout:{form.get('marketplace', 'other')}", amount_usd=amt,
                          status="paid", note=str(form.get("note", ""))[:200]))
        audit(s, "owner", "payout_recorded", amount=amt)
    return RedirectResponse(f"/s/data?msg=Zapisano wypłatę ${amt:.2f}.", status_code=303)


@router.post("/data/subscription")
async def data_subscription(request: Request, _: None = Depends(_auth_dep())):
    form = await request.form()
    name = "".join(ch for ch in str(form.get("name", "")).lower() if ch.isalnum() or ch in "-_")[:32]
    usd = _num(form.get("usd"))
    if not name or usd is None:
        return RedirectResponse("/s/data?msg=Podaj nazwę i kwotę.", status_code=303)
    with session() as s:
        subs = json.loads(get_flag(s, "subscriptions", "{}") or "{}")
        if usd > 0:
            subs[name] = usd
        else:
            subs.pop(name, None)
        set_flag(s, "subscriptions", json.dumps(subs))
    return RedirectResponse("/s/data?msg=Subskrypcje zapisane.", status_code=303)



# ------------------------------------------------------------------ start page
def start_steps() -> list[dict]:
    """The owner's launch checklist, ticked automatically from the database and settings."""
    import os

    from sqlalchemy import func

    from ..config import settings as st
    from ..models import Clip, SourceAsset
    with session() as s:
        cnt = lambda m, *w: s.scalar(select(func.count()).select_from(m).where(*w)) or 0  # noqa: E731
        named = cnt(SocialAccount, SocialAccount.username != "", SocialAccount.status.in_(["registered", "active"]))
        with_niche = cnt(SocialAccount, SocialAccount.niche != "", SocialAccount.status.in_(["registered", "active"]))
        rules_ok = cnt(Campaign, Campaign.selected, Campaign.brief_complete)
        sources = cnt(SourceAsset)
        clips = cnt(Clip, Clip.status != "failed")
        published = cnt(Submission, Submission.published_url.is_not(None))
        submitted = cnt(Submission, Submission.submitted_at.is_not(None))
        paid = cnt(LedgerEntry, LedgerEntry.kind == "revenue", LedgerEntry.status == "paid")
        new_accounts = cnt(SocialAccount, SocialAccount.created_on.is_not(None))
    doctor = (st.data_dir / "diagnostyka.txt")
    doctor_ok = doctor.exists() and "WSZYSTKO GOTOWE" in doctor.read_text(encoding="utf-8")
    return [
        {"done": doctor_ok, "title": "Instalacja i diagnostyka", "link": "/s/setup",
         "how": "Konfiguracja → „Pełna diagnostyka” ma pokazać WSZYSTKO GOTOWE."},
        {"done": secret_present("CRAYO_API_KEY"), "title": "Klucz Crayo", "link": "/s/setup",
         "how": "Crayo → Developers → Create key → wklej w Konfiguracji."},
        {"done": secret_present("TELEGRAM_BOT_TOKEN") and bool(st.telegram_owner_id), "title": "Bot Telegram",
         "link": "/s/setup", "how": "@BotFather → /newbot → token do Konfiguracji → wyślij botowi kod parowania pokazany w Konfiguracji."},
        {"done": "@" in os.environ.get("OWNER_EMAIL", ""), "title": "Twój Gmail (aliasy kont)", "link": "/s/setup",
         "how": "Wpisz raz w Konfiguracji — asystent kont poda gotowe adresy."},
        {"done": named >= 11, "title": f"Nazwy Twoich kont ({named}/11)", "link": "/s/data",
         "how": "Wpisz dane → sekcja 2: @nazwa, checklista, nisza (podpowiedziana)."},
        {"done": with_niche >= max(1, named), "title": "Nisze kont", "link": "/s/data",
         "how": "Zostaw sugerowaną niszę albo wpisz własną i zapisz."},
        {"done": rules_ok > 0, "title": "Dołącz do pierwszej kampanii i potwierdź zasady", "link": "/s/setup",
         "how": "Konfiguracja → sekcja 3: dołącz w marketplace, sprawdź zasady, „Przeczytałem zasady”."},
        {"done": sources > 0, "title": "Wgraj materiał źródłowy", "link": "/s/setup",
         "how": "Konfiguracja → sekcja 3: „Wgraj” albo link (Drive/Dropbox pobierze się sam)."},
        {"done": clips > 0, "title": "Pierwsze klipy gotowe", "link": "/s/factory",
         "how": "Robią się same 10–20 min po wgraniu materiału."},
        {"done": published > 0, "title": "Pierwszy post opublikowany", "link": "/s/todo",
         "how": "Do zrobienia → pobierz klip, wrzuć z gotowym opisem, wklej link → „Opublikowane”."},
        {"done": submitted > 0, "title": "Pierwsze zgłoszenie w kampanii", "link": "/s/todo",
         "how": "Zgłoś link w marketplace od razu po publikacji → „Zgłoszone”."},
        {"done": new_accounts > 0, "title": "Pierwsze nowe konto z fabryki kont", "link": "/s/account_factory",
         "how": "Fabryka kont → „Załóż konto” → asystent (YouTube: 3 min)."},
        {"done": paid > 0, "title": "Pierwsza wypłata", "link": "/s/data",
         "how": "Gdy marketplace wypłaci: Wpisz dane → Wypłaty. Zwykle 1–2 tygodnie po zgłoszeniach."},
    ]


def _go(link: str) -> str:
    return f"<a href='{_esc(link)}'><button>Przejdź</button></a>"


def render_start(msg: str = "") -> str:
    steps = start_steps()
    done = sum(1 for x in steps if x["done"])
    nxt = next((x for x in steps if not x["done"]), None)
    rows = "".join(
        f"<tr><td style='font-size:18px'>{'✅' if x['done'] else ('👉' if x is nxt else '⬜')}</td>"
        f"<td><b>{_esc(x['title'])}</b><div class=note>{_esc(x['how'])}</div></td>"
        f"<td>{'' if x['done'] else _go(x['link'])}</td></tr>"
        for x in steps)
    head = (f"<b>Następny krok:</b> {_esc(nxt['title'])} — {_esc(nxt['how'])} "
            f"{_go(nxt['link'])}") if nxt else \
        "<b>Start zakończony ✅</b> Dalej: codziennie „Do zrobienia”, raz w tygodniu „Wpisz dane → Statystyki”."
    return f"""
{f"<div class=html>{_esc(msg)}</div>" if msg else ""}
<div class=html>{head}</div>
<section><h2>Start fabryki — {done}/{len(steps)} kroków</h2><table>{rows}</table></section>
<div class=note>Kroki odhaczają się same na podstawie tego, co fabryka widzi w bazie i ustawieniach. Poradnik: START_TUTAJ.md.</div>
"""
