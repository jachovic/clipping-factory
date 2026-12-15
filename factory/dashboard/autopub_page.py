"""'Auto-publikacja' page: connect accounts to official publishing APIs and switch automatic posting on/off.
OAuth callbacks land on this local dashboard (loopback), protected by a one-time state value."""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select

from ..config import secret_present, update_env
from ..models import SocialAccount
from ..ops import audit, get_flag, session, set_flag
from .setup_page import _auth_dep, _esc

router = APIRouter()

APP_FIELDS = [
    ("GOOGLE_CLIENT_ID", "Google OAuth Client ID (YouTube)", False),
    ("GOOGLE_CLIENT_SECRET", "Google OAuth Client secret", True),
    ("INSTAGRAM_APP_SECRET", "Instagram app secret (przedłużanie tokenów)", True),
    ("TIKTOK_CLIENT_KEY", "TikTok Client key", False),
    ("TIKTOK_CLIENT_SECRET", "TikTok Client secret", True),
]

GUIDE = {
    "instagram": """<ol>
<li>Konto Instagram musi być <b>profesjonalne (Twórca)</b> i <b>publiczne</b>.</li>
<li><a href='https://developers.facebook.com/apps' target=_blank rel=noopener>developers.facebook.com/apps</a> → <i>Create app</i>
→ przypadek użycia „Manage messaging & content on Instagram” (typ Business).</li>
<li>W aplikacji: <i>App roles → Roles → Add People → Instagram Tester</i> → wpisz nazwę konta. Na Instagramie:
<i>Ustawienia → Aplikacje i witryny → Zaproszenia testerów → Akceptuj</i>. Powtórz dla każdego konta (do 50 testerów).</li>
<li><i>Instagram → API setup with Instagram login → Generate access tokens</i> → <b>Generate token</b> przy koncie →
skopiuj i wklej poniżej przy tym koncie. Wpisz też <i>Instagram app secret</i> (ta sama strona), żeby fabryka sama
przedłużała tokeny (ważne 60 dni).</li>
<li>Aplikacja może zostać w trybie deweloperskim — publikacja działa dla kont-testerów bez przeglądu Meta.</li></ol>""",
    "youtube": """<ol>
<li><a href='https://console.cloud.google.com/' target=_blank rel=noopener>console.cloud.google.com</a> → nowy projekt →
<i>APIs &amp; Services → Library</i> → <b>YouTube Data API v3</b> → <i>Enable</i>.</li>
<li><i>OAuth consent screen</i> → External → wypełnij nazwę i e-mail → zakresy: <code>youtube.upload</code>,
<code>youtube.readonly</code>. Potem <b>Publish app → In production</b> (bez tego tokeny wygasają po 7 dniach; przy logowaniu
Google pokaże ostrzeżenie o niezweryfikowanej aplikacji — to Twoja aplikacja, kliknij <i>Zaawansowane → Przejdź</i>).</li>
<li><i>Credentials → Create credentials → OAuth client ID → <b>Desktop app</b></i> → wklej Client ID i secret poniżej.</li>
<li>Kliknij <b>Połącz</b> przy kanale i wybierz w Google właściwy kanał (konta marki są na liście).</li>
<li>Jeśli pierwszy film wyjdzie jako prywatny, Google wymaga audytu projektu:
<a href='https://support.google.com/youtube/contact/yt_api_form' target=_blank rel=noopener>formularz audytu YouTube API</a>
(darmowy). Do tego czasu YouTube zostaje ręczny.</li>
<li>Limit: domyślnie ok. <b>6 automatycznych uploadów na dobę dla wszystkich kanałów razem</b> (1600 z 10 000 jednostek
na upload). Nadmiar fabryka przysyła do ręcznej publikacji. Większy limit: wniosek o zwiększenie kwoty w tym samym
formularzu, potem ustaw <code>YOUTUBE_API_UPLOADS_PER_DAY</code>.</li></ol>""",
    "tiktok": """<ol>
<li><a href='https://developers.tiktok.com/apps' target=_blank rel=noopener>developers.tiktok.com</a> → <i>Manage apps →
Connect an app</i> → dodaj produkty <b>Login Kit</b> i <b>Content Posting API</b> (włącz <i>Direct Post</i>), zakresy
<code>video.publish</code>, <code>video.list</code>, <code>user.info.stats</code> (dwa ostatnie: darmowe statystyki). Jako Redirect URI wpisz adres z pola poniżej.</li>
<li>Wklej Client key i secret poniżej, kliknij <b>Połącz</b> przy koncie TikTok.</li>
<li><b>Ważne:</b> dopóki TikTok nie zaudytuje aplikacji, posty z API są tylko <b>prywatne</b> (wymóg TikToka). Złóż wniosek o
audyt w panelu aplikacji (<i>Content Posting API → Apply for audit</i>). Do tego czasu fabryka wykryje prywatny post i
przekaże klip do ręcznej publikacji.</li>
<li>TikTok może odrzucić adres <code>http://127.0.0.1</code> jako Redirect URI — wtedy połączenie przez API nie jest możliwe
lokalnie i TikTok zostaje ręczny.</li></ol>""",
    "x": "<p>X wymaga płatnego planu API do wrzucania wideo — konta X zostają w trybie ręcznym (klip przychodzi na telefon).</p>",
}


def _redirect(request: Request, platform: str) -> str:
    base = str(request.base_url).rstrip("/")
    return f"{base}/oauth/{platform}/callback"


def quota_status(s) -> dict:
    """Today's API publishing capacity vs. what the factory wants to post — shows when a quota increase pays off."""
    import datetime as dt
    from sqlalchemy import func
    from ..autopublish import auto_capable
    from ..models import Submission
    from ..pipeline import youtube_daily_uploads, youtube_quota_day_start, youtube_quota_left
    from ..ops import now
    yt = [a for a in s.scalars(select(SocialAccount).where(SocialAccount.platform == "youtube",
                                                           SocialAccount.status.notin_(["planned", "banned"])))]
    planned_14d = s.scalar(select(func.count()).select_from(Submission).where(
        Submission.platform == "youtube", Submission.created_at >= now() - dt.timedelta(days=14))) or 0
    reset_pl = (youtube_quota_day_start() + dt.timedelta(days=1)).replace(tzinfo=dt.timezone.utc)
    from zoneinfo import ZoneInfo
    return {"cap": youtube_daily_uploads(), "left": max(0, youtube_quota_left(s)),
            "connected": sum(1 for a in yt if auto_capable(a)), "channels": len(yt),
            "demand_per_day": round(planned_14d / 14, 1),
            "reset": reset_pl.astimezone(ZoneInfo("Europe/Warsaw")).strftime("%d.%m %H:%M")}


def quota_request_text(q: dict) -> str:
    """Draft for Google's YouTube API quota/audit form (in English, as the form requires). Facts only — the owner
    reviews and corrects it before sending."""
    want = max(10, int(q["demand_per_day"] * 1.5 + 0.999))
    return (
        "Use case: a single creator/operator publishes short-form clips (YouTube Shorts) to channels they own and "
        f"manage ({q['channels']} channel(s), all authorized by the owner via OAuth). Videos are edited from footage "
        "that campaign rights-holders explicitly provide for clipping. No content is uploaded on behalf of third-party users.\n"
        "API usage: videos.insert (one upload per Short), videos.list/channels.list (statistics of our own videos), "
        "no scraping, no automated engagement, no mass messaging. Uploads respect a per-channel daily cap and are "
        "spread over the day.\n"
        f"Current need: about {q['demand_per_day']} uploads per day; the default quota allows ~{q['cap']} "
        f"(1,600 units per videos.insert). Requested: {want * 1600 + 2000:,} units/day "
        f"(~{want} uploads plus statistics calls).\n"
        "Data handling: OAuth tokens are stored locally on the operator's machine only; no YouTube data is shared or sold.")


def render_autopub(msg: str = "", request: Request | None = None) -> str:
    from ..autopublish import connected
    with session() as s:
        accs = list(s.scalars(select(SocialAccount).where(SocialAccount.status.in_(["registered", "active"]))
                              .order_by(SocialAccount.platform, SocialAccount.label)))
        q = quota_status(s)
    rows = []
    for a in accs:
        con = connected(a)
        state = "✅ połączone" if con else "—"
        auto = a.publish_method == "api" and con
        if a.platform == "youtube":
            action = (f"<a href='/oauth/google/start/{a.id}'><button type=button>{'Połącz ponownie' if con else 'Połącz'}</button></a>"
                      if secret_present("GOOGLE_CLIENT_ID") else "<span class=note>najpierw Client ID poniżej</span>")
        elif a.platform == "instagram":
            action = (f"<form method=post action='/ap/instagram/{a.id}' style='display:inline'>"
                      f"<input type=password name=token placeholder='token z panelu Meta' size=22 autocomplete=off required> "
                      f"<button>Zapisz token</button></form>")
        elif a.platform == "tiktok":
            action = (f"<a href='/oauth/tiktok/start/{a.id}'><button type=button>{'Połącz ponownie' if con else 'Połącz'}</button></a>"
                      if secret_present("TIKTOK_CLIENT_KEY") else "<span class=note>najpierw Client key poniżej</span>")
        else:
            action = "<span class=note>ręcznie (brak darmowego API)</span>"
        toggle = (f"<form method=post action='/ap/toggle/{a.id}' style='display:inline'><button>"
                  f"{'Wyłącz auto' if auto else 'Włącz auto'}</button></form>") if con else ""
        rows.append(f"<tr><td><b>{_esc(a.label)}</b> @{_esc(a.username or '?')}</td><td>{_esc(a.platform)}</td>"
                    f"<td>{state}</td><td><b>{'AUTO' if auto else 'ręcznie'}</b></td><td>{action} {toggle}</td></tr>")
    import os
    fields = "".join(
        f"<tr><td>{label}</td><td>" + (
            f"<input type=password name={k} placeholder='{'ustawione ✓ (puste = bez zmian)' if os.environ.get(k) else 'wklej'}' size=40 autocomplete=off>"
            if is_secret else f"<input name={k} value='{_esc(os.environ.get(k, ''))}' size=40>") + "</td></tr>"
        for k, label, is_secret in APP_FIELDS)
    tt_redirect = _redirect(request, "tiktok") if request else "http://127.0.0.1:8080/oauth/tiktok/callback"
    g_redirect = _redirect(request, "google") if request else "http://127.0.0.1:8080/oauth/google/callback"
    guides = "".join(f"<details><summary><b>{p.capitalize()}</b> — jak podłączyć</summary>{g}</details>"
                     for p, g in GUIDE.items())
    return f"""
{f"<div class=html>{_esc(msg)}</div>" if msg else ""}
<div class=html><b>Auto-publikacja</b> — po podłączeniu konta fabryka sama wrzuca klip o zaplanowanej godzinie (z gotowym
opisem) i zapisuje link do posta — Ty tylko wklejasz ten link w kampanii. Dla podłączonych kont wyświetlenia
i obserwujący są też odczytywane za darmo z API (bez kredytów Crayo i bez cotygodniowego przepisywania). Tylko oficjalne API (boty w przeglądarce łamią regulaminy i kończą się banem
sieci kont). Gdy publikacja przez API się nie uda, klip przychodzi do Ciebie jak dotąd — nic nie przepada.</div>
<section><h2>1. Twoje konta</h2><table>
<tr><th>Konto</th><th>Platforma</th><th>API</th><th>Tryb</th><th>Akcje</th></tr>{''.join(rows) or "<tr><td colspan=5 class=note>Najpierw wpisz konta (Wpisz dane).</td></tr>"}</table></section>
<section><h2>2. Dane Twoich aplikacji deweloperskich</h2>
<form method=post action='/ap/settings'><table>{fields}
<tr><td>Redirect URI do wpisania w Google</td><td><code>{_esc(g_redirect)}</code> <span class=note>(dla typu Desktop app nie trzeba go wpisywać)</span></td></tr>
<tr><td>Redirect URI do wpisania w TikTok</td><td><code>{_esc(tt_redirect)}</code></td></tr></table>
<div style='padding:10px 12px'><button>Zapisz</button></div></form></section>
<section><h2>3. Limity automatycznej publikacji</h2><div style='padding:6px 12px'>
<p><b>YouTube:</b> dziś zostało <b>{q['left']} z {q['cap']}</b> uploadów przez API (reset {q['reset']} czasu polskiego,
wspólne dla wszystkich kanałów). Fabryka planuje średnio <b>{q['demand_per_day']}</b> klipów YouTube dziennie.
Sloty API dostają najcenniejsze klipy. Pozostałe przychodzą do Ciebie od razu, żebyś miał czas je wrzucić.</p>
<p><b>Instagram:</b> 50 postów przez API na konto na dobę (sprawdzane przed każdym postem). <b>TikTok:</b> limit dzienny
na twórcę ustala TikTok; przy przekroczeniu klip przychodzi do Ciebie.</p>
<p><b>Jak legalnie dostać więcej:</b> wyślij do Google wniosek o zwiększenie limitu (darmowy, zwykle kilka tygodni):
<a href='https://support.google.com/youtube/contact/yt_api_form' target=_blank rel=noopener>formularz YouTube API</a>.
Poniżej masz gotowy opis do wklejenia. Sprawdź go i popraw, jeśli coś się nie zgadza. Po zgodzie Google wpisz nowy limit w
<code>YOUTUBE_API_UPLOADS_PER_DAY</code>.
<b>Nie twórz kilku projektów Google, żeby obejść limit</b>: zasady YouTube API tego zabraniają, a grozi to odcięciem API i
ostrzeżeniami dla kanałów.</p>
<textarea rows=9 style='width:100%' readonly>{_esc(quota_request_text(q))}</textarea></div></section>
<section><h2>4. Instrukcje</h2><div style='padding:6px 12px'>{guides}</div></section>
"""


@router.post("/ap/settings")
async def ap_settings(request: Request, _: None = Depends(_auth_dep())):
    form = await request.form()
    changed = update_env({k: str(form.get(k, "")) for k, *_ in APP_FIELDS})
    with session() as s:
        audit(s, "owner", "autopub_settings_saved", keys=changed)
    return RedirectResponse(f"/s/autopub?msg=Zapisano: {', '.join(changed) or 'bez zmian'}", status_code=303)


@router.post("/ap/toggle/{account_id}")
def ap_toggle(account_id: int, _: None = Depends(_auth_dep())):
    with session() as s:
        a = s.get(SocialAccount, account_id)
        a.publish_method = "manual" if a.publish_method == "api" else "api"
        audit(s, "owner", "autopub_toggle", "social_account", a.id, mode=a.publish_method)
        mode = a.publish_method
    return RedirectResponse(f"/s/autopub?msg=Tryb publikacji: {'AUTO' if mode == 'api' else 'ręcznie'}", status_code=303)


@router.post("/ap/instagram/{account_id}")
async def ap_instagram(account_id: int, request: Request, _: None = Depends(_auth_dep())):
    from ..autopublish import save_instagram_token
    token = str((await request.form()).get("token", "")).strip()
    with session() as s:
        a = s.get(SocialAccount, account_id)
        try:
            username = save_instagram_token(a, token)
        except Exception as e:  # noqa: BLE001
            return RedirectResponse(f"/s/autopub?msg=Nie udało się: {_esc(str(e)[:150])}", status_code=303)
        a.publish_method, a.auth_status = "api", "connected"
        warn = f" UWAGA: token należy do @{username}, a konto ma nazwę @{a.username}." \
            if username and a.username and username.lower() != a.username.lower() else ""
        audit(s, "owner", "instagram_connected", "social_account", a.id)
    return RedirectResponse(f"/s/autopub?msg=Instagram @{username} połączony — auto-publikacja włączona.{warn}",
                            status_code=303)


def _new_state(account_id: int, extra: dict | None = None) -> str:
    from ..autopublish import oauth_state
    st = oauth_state()
    with session() as s:
        set_flag(s, f"oauth_state:{st}", json.dumps({"account": account_id, **(extra or {})}))
    return st


def _take_state(state: str) -> dict | None:
    with session() as s:
        raw = get_flag(s, f"oauth_state:{state}")
        if not raw:
            return None
        from ..models import Setting
        row = s.get(Setting, f"oauth_state:{state}")
        if row:
            s.delete(row)                       # one-time use
        return json.loads(raw)


@router.get("/oauth/google/start/{account_id}")
def google_start(account_id: int, request: Request, _: None = Depends(_auth_dep())):
    from ..autopublish import google_auth_url
    return RedirectResponse(google_auth_url(_redirect(request, "google"), _new_state(account_id)), status_code=303)


@router.get("/oauth/google/callback")
def google_callback(request: Request, code: str = "", state: str = "", error: str = "", _: None = Depends(_auth_dep())):
    from ..autopublish import google_exchange_code
    st = _take_state(state)
    if error or not code or st is None:
        return RedirectResponse(f"/s/autopub?msg=Połączenie z Google przerwane ({_esc(error or 'zły state')}).", status_code=303)
    with session() as s:
        a = s.get(SocialAccount, st["account"])
        try:
            title = google_exchange_code(a, code, _redirect(request, "google"))
        except Exception as e:  # noqa: BLE001
            return RedirectResponse(f"/s/autopub?msg=Błąd Google: {_esc(str(e)[:150])}", status_code=303)
        a.publish_method, a.auth_status = "api", "connected"
        audit(s, "owner", "youtube_connected", "social_account", a.id)
    return RedirectResponse(f"/s/autopub?msg=YouTube „{_esc(title)}” połączony — auto-publikacja włączona.", status_code=303)


@router.get("/oauth/tiktok/start/{account_id}")
def tiktok_start(account_id: int, request: Request, _: None = Depends(_auth_dep())):
    from ..autopublish import tiktok_auth_url
    url, verifier = tiktok_auth_url(_redirect(request, "tiktok"), state := _new_state(account_id))
    with session() as s:      # keep the PKCE verifier with the state
        set_flag(s, f"oauth_state:{state}", json.dumps({"account": account_id, "verifier": verifier}))
    return RedirectResponse(url, status_code=303)


@router.get("/oauth/tiktok/callback")
def tiktok_callback(request: Request, code: str = "", state: str = "", error: str = "", _: None = Depends(_auth_dep())):
    from ..autopublish import tiktok_exchange_code
    st = _take_state(state)
    if error or not code or st is None:
        return RedirectResponse(f"/s/autopub?msg=Połączenie z TikTok przerwane ({_esc(error or 'zły state')}).", status_code=303)
    with session() as s:
        a = s.get(SocialAccount, st["account"])
        try:
            tiktok_exchange_code(a, code, _redirect(request, "tiktok"), st.get("verifier", ""))
        except Exception as e:  # noqa: BLE001
            return RedirectResponse(f"/s/autopub?msg=Błąd TikTok: {_esc(str(e)[:150])}", status_code=303)
        a.publish_method, a.auth_status = "api", "connected"
        audit(s, "owner", "tiktok_connected", "social_account", a.id)
    return RedirectResponse("/s/autopub?msg=TikTok połączony — auto-publikacja włączona (do audytu TikToka posty "
                            "będą prywatne i przyjdą do ręcznej publikacji).", status_code=303)


__all__ = ["router", "render_autopub"]
