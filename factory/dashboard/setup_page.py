"""Setup page: the only place the owner needs to touch. Keys are written to .env (never echoed back),
take effect immediately, and every connection can be tested with one click."""
from __future__ import annotations

import html
import os
from typing import Any

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select

from ..config import secret, secret_present, settings, update_env
from ..integrations import SOCIAL_PUBLISHING, test_all, write_status_md
from ..marketplaces import ADAPTERS
from ..models import Integration, SocialAccount
from ..ops import audit, session

router = APIRouter()

# key, label, help, is_secret
FIELDS: list[tuple[str, str, str, bool]] = [
    ("CRAYO_API_KEY", "Crayo API key", "Aplikacja Crayo → Developers → Create key (zaczyna się od crayo_sk_).", True),
    ("CRAYO_USD_PER_EXPORT_CREDIT", "Crayo: koszt 1 kredytu eksportu (USD)",
     "Opcjonalne — cena planu ÷ liczba kredytów eksportu. 0 = nieznany.", False),
    ("TELEGRAM_BOT_TOKEN", "Telegram bot token", "Telegram → @BotFather → /newbot → skopiuj token.", True),
    ("TELEGRAM_OWNER_ID", "Twoje Telegram ID",
     "Nie musisz go szukać: wyślij botowi kod parowania pokazany pod tabelą — ID zapisze się samo.", False),
    ("DAILY_SPEND_LIMIT_USD", "Limit wydatków dziennie (USD)", "Koszty zmienne (np. kredyty Crayo). Domyślnie 5.", False),
    ("MONTHLY_SPEND_LIMIT_USD", "Limit wydatków miesięcznie (USD)", "Domyślnie 60.", False),
    ("CRAYO_TEST_CLIP_CAP", "Limit klipów testowych Crayo",
     "Ile klipów Crayo zrobi zanim poprosi o zgodę na więcej. Domyślnie 2.", False),
    ("ANTHROPIC_API_KEY", "Anthropic API key (opcjonalnie)",
     "Włącza ocenę momentów przez AI (Claude). console.anthropic.com → API Keys. Koszt ok. $0.05–0.15 na film źródłowy, "
     "liczony w limicie wydatków.", True),
    ("OWNER_EMAIL", "Twój adres Gmail (do aliasów kont)",
     "Asystent zakładania kont tworzy z niego aliasy np. adres+tiktok3@gmail.com — maile trafiają do Ciebie.", False),
    ("POST_WINDOW", "Godziny wysyłania klipów do publikacji", "Twój czas lokalny, np. 9-23. Domyślnie 9-23.", False),
    ("OWNER_TIMEZONE", "Strefa czasowa", "Domyślnie Europe/Warsaw.", False),
    ("PUBLISH_BACKLOG_LIMIT", "Limit klipów czekających na publikację",
     "Powyżej tej liczby fabryka wstrzymuje produkcję, żeby nie robić klipów, których nie zdążysz wrzucić. Domyślnie 30.", False),
    ("BACKUP_COPY_DIR", "Folder na kopię zapasową poza komputerem (opcjonalnie)",
     "Np. folder Google Drive / OneDrive na dysku: G:\\Mój dysk\\ClippingFactory. Codzienna kopia bazy trafi też tam.", False),
    ("HEAVY_WORKERS", "Równoległe linie produkcji klipów",
     "Domyślnie dobierane do procesora (1–3). Więcej = szybciej, ale mocniej obciąża komputer. Wymaga restartu.", False),
    ("WHOP_USER_TOKEN", "Whop user token (opcjonalnie)", "Tylko dla zadań Whop bounties — można pominąć.", True),
    ("GOOGLE_CLIENT_ID", "Google OAuth client ID (opcjonalnie)", "Tylko do automatycznej publikacji na YouTube.", False),
    ("GOOGLE_CLIENT_SECRET", "Google OAuth client secret (opcjonalnie)", "", True),
]
MARKETPLACES = [m for m in ADAPTERS]


def _esc(v: Any) -> str:
    return html.escape("" if v is None else str(v), quote=True)


def missing_essentials() -> list[str]:
    out = []
    if not secret_present("CRAYO_API_KEY"):
        out.append("klucz Crayo")
    if not secret_present("TELEGRAM_BOT_TOKEN"):
        out.append("bot Telegram")
    elif not settings.telegram_owner_id:
        out.append("Twoje Telegram ID")
    with session() as s:
        if not s.scalar(select(SocialAccount).where(SocialAccount.username != "")):
            out.append("nazwy kont społecznościowych")
    return out


def _rules_row(c) -> str:
    from ..campaigns import fmt_window
    """Per-campaign form for rules that are only visible after login on the marketplace."""
    ok = "✅ zasady potwierdzone" if c.brief_complete else \
        "⚠ wstępnie wypełnione z opisu briefu — sprawdź z pełnymi zasadami po zalogowaniu i potwierdź"
    return (f"<tr><td></td><td colspan=5><form method=post action='/campaign-rules/{c.id}' "
            f"style='display:flex;flex-wrap:wrap;gap:6px;align-items:center'>"
            f"<b class=note>{ok}</b>"
            f"<input name=hashtags value='{_esc(' '.join(c.required_hashtags or []))}' placeholder='wymagane #hashtagi' size=22>"
            f"<input name=mentions value='{_esc(' '.join(c.required_tags or []))}' placeholder='wymagane @oznaczenia' size=18>"
            f"<input name=disclosure value='{_esc(' '.join(c.required_disclosures or []))}' placeholder='dopisek np. #ad' size=12>"
            f"<input name=min_s value='{_esc(c.min_duration_s or '')}' placeholder='min s' size=4>"
            f"<input name=max_s value='{_esc(c.max_duration_s or '')}' placeholder='max s' size=4>"
            f"<input name=window value='{_esc(fmt_window((c.raw or {}).get('source_window')))}' "
            f"placeholder='fragment: np. 2:56:29-' size=14 title='Dozwolony fragment materiału (od-do); puste = cały'>"
            + _mode_select(c) +
            f"<label><input type=checkbox name=rules_ok value=1 {'checked' if c.brief_complete else ''}> Przeczytałem zasady</label>"
            f"<button>Zapisz zasady</button></form>"
            + _brief_block(c) + "</td></tr>")


SOURCE_MODES = {"": "tryb: auto", "speech": "🗣 mowa (cięcia na zdaniach)",
                "music": "🎵 muzyka (cięcia na takcie)", "action": "🎮 akcja/gra (bez mowy)"}


def _mode_select(c) -> str:
    cur = (c.raw or {}).get("source_mode") or ""
    opts = "".join(f"<option value='{k}' {'selected' if k == cur else ''}>{v}</option>" for k, v in SOURCE_MODES.items())
    return (f"<select name=source_mode title='Jak ciąć materiał: auto wybiera po kategorii kampanii i ilości mowy'>"
            f"{opts}</select>")


REQ_LABELS = {"face_on_camera": "🙂 wymaga twarzy (pomijamy)", "logo_required": "🏷 logo marki",
              "link_in_bio": "🔗 link w bio", "draft_caption_required": "📝 marka zatwierdza opis",
              "must_use_sound": "🎵 oficjalny dźwięk (ręczna publikacja)", "oauth_required": "🔑 połącz konta z marketplace",
              "no_reposts": "♻ bez repostów", "no_explicit": "🚫 bez treści dla dorosłych",
              "keep_original_audio": "🔊 zachowaj oryginalny dźwięk"}


def _brief_block(c) -> str:
    """Requirements as badges, the public guidelines (collapsed) and a box for the logged-in part of the brief."""
    from ..briefs import owner_brief, requirements
    req = requirements(c)
    badges = " ".join(f"<span class=note style='border:1px solid var(--line,#ccc);border-radius:9px;padding:0 6px'>"
                      f"{REQ_LABELS[k]}</span>" for k in REQ_LABELS if req.get(k))
    guide = (f"<details><summary class=note>Wytyczne marki ({len(c.guidelines)} znaków)</summary>"
             f"<pre style='white-space:pre-wrap;max-height:260px;overflow:auto'>{_esc(c.guidelines)}</pre></details>"
             if c.guidelines else "")
    have = owner_brief(c)
    locked = (c.raw or {}).get("locked_references")
    hint = ("✅ brief po zalogowaniu zapisany" if have else
            f"⚠ {locked} materiał(y) widoczne tylko po zalogowaniu — wklej treść briefu tutaj" if locked else
            "opcjonalnie: wklej pełny brief z panelu marketplace")
    return (f"<div style='margin-top:6px'>{badges}</div>{guide}"
            f"<form method=post action='/brief/{c.id}' style='margin-top:4px'>"
            f"<textarea name=brief rows=2 cols=60 placeholder='Brief po zalogowaniu (zasady, materiały, fakty)'></textarea>"
            f" <button>Zapisz brief</button> <span class=note>{hint}</span></form>")


def render(msg: str = "") -> str:
    import os
    rows = []
    for key, label, help_, is_secret in FIELDS:
        cur = os.environ.get(key, "")
        if is_secret:
            state = "<b style='color:var(--good)'>ustawione ✓</b>" if cur else "<span style='color:var(--warn)'>brak</span>"
            inp = f"<input type=password name='{key}' autocomplete=off placeholder='{'zostaw puste = bez zmian' if cur else 'wklej tutaj'}'>"
        else:
            state = ""
            inp = f"<input name='{key}' value='{_esc(cur)}' autocomplete=off placeholder='{_esc(help_.split("Domyślnie")[-1].strip(" .") if "Domyślnie" in help_ else "")}'>"
        rows.append(f"<tr><td><b>{label}</b><div class=note>{_esc(help_)}</div></td><td>{inp}</td><td>{state}</td></tr>")
    with session() as s:
        accs = list(s.scalars(select(SocialAccount).order_by(SocialAccount.platform, SocialAccount.label)))
        integ = list(s.scalars(select(Integration).where(Integration.kind != "social").order_by(Integration.kind)))
    acc_rows = []
    for a in accs:
        pub = SOCIAL_PUBLISHING.get(a.platform, {}).get("notes", "")
        acc_rows.append(
            f"<tr><td>{a.label}</td>"
            f"<td><input name='u_{a.id}' value='{_esc(a.username)}' placeholder='@nazwa'></td>"
            f"<td><input name='n_{a.id}' value='{_esc(a.niche)}' placeholder='np. gaming'></td>"
            f"<td><input name='l_{a.id}' value='{_esc(a.language)}' size=3></td>"
            f"<td><input name='m_{a.id}' value='{_esc(','.join(a.marketplaces or []))}' placeholder='content_rewards,clipster'></td>"
            f"<td><select name='s_{a.id}'>" + "".join(
                f"<option {'selected' if a.status == st else ''}>{st}</option>" for st in ("registered", "active", "paused"))
            + f"</select></td><td class=note>{_esc(pub)}</td></tr>")
    with session() as s:
        from ..campaigns import fmt_rate
        from ..models import Campaign
        sel = list(s.scalars(select(Campaign).where(Campaign.selected, Campaign.status == "active")))
        selected_rows = "".join(
            f"<tr><td>{c.id}</td><td><a href='{_esc(c.url)}' target=_blank rel=noopener>{_esc(c.name)}</a>"
            f"<div class=note>{_esc(c.marketplace)}</div></td><td>{_esc(fmt_rate(c))}</td>"
            f"<td class=note>{'<br>'.join(f'<a href={chr(39)}{_esc(u)}{chr(39)} target=_blank rel=noopener>{_esc(u[:60])}</a>' for u in (c.source_links or [])[:4]) or 'zobacz brief'}</td>"
            f"<td><form method=post action='/upload/{c.id}' enctype='multipart/form-data'>"
            f"<input type=file name=file accept='video/*,image/*,audio/*' required> <button>Wgraj</button>"
            f"<div class=note>wideo, zdjęcia/b-roll marki, dźwięk; plik „logo.png” = logo na klipach</div></form>"
            + (f"<form method=post action='/facts/{c.id}'><textarea name=facts rows=2 cols=28 "
               f"placeholder='Fakty o produkcie z pakietu marki (1 na linię) — do rolek'></textarea>"
               f" <button>Zapisz fakty</button></form>" if c.raw and set(c.raw.get('content_types') or [])
               & {'slideshows', 'ugc-faceless'} else "")
            + "</td>"
            f"<td><form method=post action='/source/{c.id}'><input name=url placeholder='https://drive.google.com/...' size=24>"
            f" <button>Pobierz</button></form></td></tr>"
            + _rules_row(c) for c in sel) or \
            "<tr><td colspan=6 class=note>Jeszcze nic nie wybrano — pierwszy cykl wyszukiwania trwa kilka minut.</td></tr>"
    int_rows = "".join(f"<tr><td>{i.label}</td><td><b>{i.status}</b></td><td class=note>{_esc(i.account_identifier)}</td>"
                       f"<td class=note>{_esc(i.last_error)}</td></tr>" for i in integ)
    doctor_file = settings.data_dir / "diagnostyka.txt"
    doctor_block = (f"<pre style='padding:0 12px 12px;white-space:pre-wrap'>{_esc(doctor_file.read_text(encoding='utf-8'))}</pre>"
                    if doctor_file.exists() else "")
    steps = missing_essentials()
    banner = ("<div class=html style='border-color:var(--good)'>✅ Wszystko najważniejsze jest skonfigurowane. "
              "Fabryka działa sama — sprawdzaj Telegram.</div>") if not steps else \
        f"<div class=html style='border-color:var(--warn)'>Do zrobienia: <b>{', '.join(steps)}</b>.</div>"
    if not secret("TELEGRAM_BOT_TOKEN"):
        tg_pair = "<div class=note style='padding:0 12px 12px'>Telegram: najpierw wklej token bota (od @BotFather) i zapisz.</div>"
    elif not os.environ.get("TELEGRAM_OWNER_ID"):
        from ..telegram_bot import pairing_code
        with session() as s:
            code = pairing_code(s)
        tg_pair = (f"<div class=html style='margin:0 12px 12px'><b>Połącz Telegram:</b> otwórz swojego bota w Telegramie i "
                   f"wyślij mu ten kod: <code style='font-size:1.4em'>{code}</code> — fabryka zapisze Twoje ID sama "
                   f"(odśwież stronę po chwili).</div>")
    else:
        tg_pair = "<div class=note style='padding:0 12px 12px'>Telegram połączony ✅</div>"
    return f"""
{f"<div class=html>{_esc(msg)}</div>" if msg else ""}
{banner}
<section><h2>1. Klucze i limity</h2><form method=post action='/setup/save'>
<table>{''.join(rows)}</table>
<div style='padding:10px 12px'><button>Zapisz i przetestuj</button></div></form>
{tg_pair}</section>

<section><h2>2. Konta społecznościowe (11)</h2>
<div class=note>Wpisz nazwy kont. Marketplaces = gdzie konto jest podpięte (np. content_rewards,clipster,vyro).
Konta bez nazwy liczą się jako „połowicznie dostępne” przy wyborze kampanii.</div>
<form method=post action='/setup/accounts'><table>
<tr><th>Konto</th><th>Nazwa</th><th>Nisza</th><th>Język</th><th>Marketplaces</th><th>Status</th><th>Publikacja przez API</th></tr>
{''.join(acc_rows)}</table><div style='padding:10px 12px'><button>Zapisz konta</button></div></form></section>

<section><h2>3. Wybrane kampanie — dołącz i wgraj materiał źródłowy</h2>
<div class=note>Fabryka sama wybiera najlepsze kampanie. Dla każdej: (1) dołącz w marketplace, (2) przeczytaj pełne zasady,
(3) wgraj oficjalny materiał z briefu (plik albo bezpośredni link). Resztę — klipy, QC, plan publikacji — zrobi sama.</div>
<table><tr><th>#</th><th>Kampania</th><th>Stawka</th><th>Materiał wskazany w briefie</th><th>Wgraj plik</th><th>…albo link</th></tr>
{selected_rows}</table></section>

<section><h2>4. Status połączeń</h2><table>
<tr><th>Usługa</th><th>Status</th><th>Info</th><th>Błąd</th></tr>{int_rows}</table>
<div style='padding:10px 12px'><form method=post action='/setup/test' style='display:inline'><button>Testuj połączenia</button></form>
<form method=post action='/setup/doctor' style='display:inline'><button>Pełna diagnostyka</button></form></div>
{doctor_block}
</section>
<div class=note>Klucze są zapisywane w pliku <code>.env</code> na tym komputerze i nigdy nie są tu wyświetlane.</div>
"""


def _auth_dep():
    from .app import auth
    return auth


@router.post("/setup/save")
async def save(request: Request, _: None = Depends(_auth_dep())):
    form = await request.form()
    changed = update_env({k: str(form.get(k, "")) for k, *_ in FIELDS})
    with session() as s:
        audit(s, "owner", "setup_saved", keys=changed)   # key NAMES only, never values
        results = test_all(s)
        write_status_md(s)
    summary = ", ".join(f"{k}: {v}" for k, v in results.items() if k in ("Crayo", "Telegram bot"))
    return RedirectResponse(f"/s/setup?msg=Zapisano: {', '.join(changed) or 'bez zmian'}. {summary}", status_code=303)


@router.post("/setup/accounts")
async def accounts(request: Request, _: None = Depends(_auth_dep())):
    form = await request.form()
    with session() as s:
        for a in s.scalars(select(SocialAccount)):
            a.username = str(form.get(f"u_{a.id}", a.username)).strip().lstrip("@")
            a.niche = str(form.get(f"n_{a.id}", a.niche)).strip()
            a.language = (str(form.get(f"l_{a.id}", a.language)).strip() or "en").lower()[:8]
            a.marketplaces = [m.strip() for m in str(form.get(f"m_{a.id}", "")).split(",") if m.strip() in MARKETPLACES]
            st = str(form.get(f"s_{a.id}", a.status))
            a.status = st if st in ("registered", "active", "paused") else a.status
        audit(s, "owner", "accounts_updated")
        from ..campaigns import rescore_all
        rescore_all(s)
    return RedirectResponse("/s/setup?msg=Konta zapisane, kampanie przeliczone.", status_code=303)


@router.post("/setup/test")
def test(_: None = Depends(_auth_dep())):
    with session() as s:
        results = test_all(s)
        write_status_md(s)
    return RedirectResponse("/s/setup?msg=" + "; ".join(f"{k}: {v}" for k, v in results.items()), status_code=303)


@router.post("/setup/telegram-detect")
def telegram_detect(_: None = Depends(_auth_dep())):
    tok = secret("TELEGRAM_BOT_TOKEN")
    if not tok:
        return RedirectResponse("/s/setup?msg=Najpierw zapisz token bota.", status_code=303)
    try:
        r = httpx.get(f"https://api.telegram.org/bot{tok}/getUpdates", params={"timeout": 0}, timeout=20)
        msgs = [u.get("message") for u in r.json().get("result", []) if u.get("message")]
    except (httpx.HTTPError, ValueError):
        return RedirectResponse("/s/setup?msg=Nie udało się połączyć z Telegramem — sprawdź token.", status_code=303)
    private = [m for m in msgs if (m.get("chat") or {}).get("type") == "private"]
    if not private:
        return RedirectResponse("/s/setup?msg=Nie widzę wiadomości. Wyślij /start do bota i kliknij ponownie.",
                                status_code=303)
    who = private[-1]["from"]
    update_env({"TELEGRAM_OWNER_ID": str(who["id"])})
    from ..notify import telegram_send
    telegram_send("✅ Połączono z Clipping Factory. Od teraz tylko Ty możesz sterować botem. Wpisz /help.")
    with session() as s:
        audit(s, "owner", "telegram_owner_detected")
    name = who.get("username") or who.get("first_name", "")
    return RedirectResponse(f"/s/setup?msg=Zapisano Telegram ID dla {name}. Sprawdź wiadomość od bota.", status_code=303)


VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp"}
AUDIO_EXT = {".mp3", ".m4a", ".wav", ".aac", ".ogg"}


@router.post("/brief/{campaign_id}")
async def brief(campaign_id: int, request: Request, _: None = Depends(_auth_dep())):
    """The part of the brief only visible after login, pasted by the owner: rules + facts are re-read from it."""
    from ..campaigns import prefill_rules, reel_mode
    from ..models import Campaign
    from ..ops import enqueue
    text = str((await request.form()).get("brief", "")).strip()
    if len(text) < 20:
        return RedirectResponse("/s/setup?msg=Wklej treść briefu (co najmniej jedno zdanie).", status_code=303)
    d = settings.data_dir / "inbox" / str(campaign_id)
    d.mkdir(parents=True, exist_ok=True)
    with (d / "BRIEF.txt").open("a", encoding="utf-8") as out:
        out.write(text[:30000] + "\n\n")
    with session() as s:
        c = s.get(Campaign, campaign_id)
        if c is None:
            return RedirectResponse("/s/setup?msg=Nie ma takiej kampanii.", status_code=303)
        prefill_rules(c)
        audit(s, "owner", "brief_pasted", "campaign", campaign_id, chars=len(text))
        if reel_mode(c):
            enqueue(s, "produce_reel", {"campaign_id": campaign_id, "n": 3},
                    dedupe_key=f"reel:brief:{campaign_id}:{len(text)}")
    return RedirectResponse("/s/setup?msg=Zapisano brief — zasady i fakty zaktualizowane.", status_code=303)


@router.post("/facts/{campaign_id}")
async def facts(campaign_id: int, request: Request, _: None = Depends(_auth_dep())):
    """Product facts for brand reels (only these and the brief may appear in a reel)."""
    from ..ops import enqueue
    text = str((await request.form()).get("facts", "")).strip()
    if len(text) < 10:
        return RedirectResponse("/s/setup?msg=Wpisz przynajmniej jeden fakt o produkcie.", status_code=303)
    d = settings.data_dir / "inbox" / str(campaign_id)
    d.mkdir(parents=True, exist_ok=True)
    f = d / "FAKTY.txt"
    with f.open("a", encoding="utf-8") as out:
        out.write(text[:5000] + "\n")
    with session() as s:
        audit(s, "owner", "reel_facts_added", "campaign", campaign_id, chars=len(text))
        enqueue(s, "produce_reel", {"campaign_id": campaign_id, "n": 3}, dedupe_key=f"reel:facts:{campaign_id}:{len(text)}")
    return RedirectResponse("/s/setup?msg=Zapisano fakty — rolki powstaną automatycznie.", status_code=303)


@router.post("/upload/{campaign_id}")
async def upload(campaign_id: int, request: Request, _: None = Depends(_auth_dep())):
    from pathlib import Path

    from ..models import Campaign
    from ..ops import enqueue
    form = await request.form()
    f = form.get("file")
    with session() as s:
        c = s.get(Campaign, campaign_id)
        if c is None or f is None or not getattr(f, "filename", ""):
            return RedirectResponse("/s/setup?msg=Brak pliku albo kampanii.", status_code=303)
        ext = Path(f.filename).suffix.lower()
        if ext not in VIDEO_EXT | IMAGE_EXT | AUDIO_EXT:
            return RedirectResponse("/s/setup?msg=Obsługiwane: wideo (mp4/mov/mkv/webm), zdjęcia (jpg/png/webp), "
                                    "dźwięk (mp3/m4a/wav).", status_code=303)
        d = settings.data_dir / "inbox" / str(campaign_id)
        d.mkdir(parents=True, exist_ok=True)
        safe = "".join(ch for ch in Path(f.filename).stem if ch.isalnum() or ch in "-_")[:60] or "source"
        if safe.lower() == "logo" and ext in IMAGE_EXT:
            for old_logo in d.glob("logo.*"):
                old_logo.unlink()
        dst = d / f"{safe}{ext}"
        with dst.open("wb") as out:
            while chunk := await f.read(1 << 20):
                out.write(chunk)
        audit(s, "owner", "source_uploaded", "campaign", campaign_id, file=dst.name)
        enqueue(s, "inbox", {}, dedupe_key=f"inbox:upload:{campaign_id}:{dst.name}")
    return RedirectResponse(f"/s/setup?msg=Wgrano {dst.name} — produkcja klipów rusza automatycznie.", status_code=303)


@router.post("/source/{campaign_id}")
async def source_link(campaign_id: int, request: Request, _: None = Depends(_auth_dep())):
    from ..ops import enqueue
    url = str((await request.form()).get("url", "")).strip()
    if not url.startswith("https://"):
        return RedirectResponse("/s/setup?msg=Podaj link zaczynający się od https://", status_code=303)
    with session() as s:
        enqueue(s, "fetch_source", {"campaign_id": campaign_id, "url": url})
    return RedirectResponse("/s/setup?msg=Pobieranie dodane do kolejki.", status_code=303)


# ------------------------------------------------------------------ to-do page
def render_todo(msg: str = "") -> str:
    from ..models import Approval, Campaign, Clip, Submission
    from ..qc import youtube_title
    with session() as s:
        accs = {a.id: a for a in s.scalars(select(SocialAccount))}
        camps = {c.id: c for c in s.scalars(select(Campaign))}
        from ..manager import publish_priority
        from ..pipeline import owner_publish_queue
        pub = owner_publish_queue(s)
        prio = {x.id: publish_priority(s, x) for x in pub}
        pub.sort(key=lambda x: prio[x.id], reverse=True)          # most valuable first
        from ..accounts import split_by_capacity
        pub, later = split_by_capacity(s, pub)                     # never more than an account's daily cap
        sub = list(s.scalars(select(Submission).where(Submission.status == "awaiting_submission")
                             .order_by(Submission.submission_deadline_at)))
        appr = list(s.scalars(select(Approval).where(Approval.status == "pending")))
        clips = {c.id: c for c in s.scalars(select(Clip).where(Clip.id.in_([x.clip_id for x in pub])))}
    pub_rows = []
    for x in pub:
        a, c, cl = accs[x.account_id], camps[x.campaign_id], clips.get(x.clip_id)
        title = f"<div class=note>Tytuł YT: {_esc(youtube_title(cl))}</div>" if cl and x.platform == "youtube" else ""
        pub_rows.append(
            f"<tr><td>#{x.id}<div class=note>~${prio[x.id]:.2f}</div></td><td>{_esc(x.platform)}<div class=note>@{_esc(a.username or a.label)}</div></td>"
            f"<td>{_esc(c.name[:50])}</td><td><a href='/clip/{x.clip_id}.mp4' download>⬇ pobierz</a></td>"
            f"<td><textarea rows=3 cols=34 readonly onclick='this.select()'>{_esc(x.caption)}</textarea>{title}</td>"
            f"<td><form method=post action='/todo/posted/{x.id}'><input name=url placeholder='link do posta' size=22 required>"
            f" <button>Opublikowane</button></form></td></tr>")
    sub_rows = []
    for x in sub:
        c = camps[x.campaign_id]
        dl = f"{x.submission_deadline_at:%d.%m %H:%M} UTC" if x.submission_deadline_at else "wg briefu"
        sub_rows.append(
            f"<tr><td>#{x.id}</td><td><a href='{_esc(x.published_url)}' target=_blank rel=noopener>post</a></td>"
            f"<td><a href='{_esc(c.url)}' target=_blank rel=noopener>{_esc(c.name[:50])}</a><div class=note>{_esc(c.marketplace)}</div></td>"
            f"<td><b>{dl}</b></td><td><form method=post action='/todo/submitted/{x.id}'><button>Zgłoszone</button></form></td></tr>")
    appr_rows = [f"<tr><td>#{p.id}</td><td>{_esc(p.kind)}</td><td>{_esc(p.summary)}</td>"
                 f"<td><form method=post action='/action/approval/{p.id}' style='display:inline'>"
                 f"<button name=decision value=approved>Zgoda</button> <button class=bad name=decision value=rejected>Odrzuć</button>"
                 f"</form></td></tr>" for p in appr]
    empty = lambda n: f"<tr><td colspan={n} class=note>Nic do zrobienia.</td></tr>"  # noqa: E731
    return f"""
{f"<div class=html>{_esc(msg)}</div>" if msg else ""}
<section><h2>1. Do opublikowania ({len(pub)})</h2><div class=note>Posortowane od najcenniejszych (szacowany $ za post).
Masz mało czasu? Zrób kilka pierwszych. Pobierz klip, wrzuć na wskazane konto z tym opisem, wklej link do posta.</div>
<table><tr><th>#</th><th>Konto</th><th>Kampania</th><th>Plik</th><th>Opis (kliknij = zaznacz)</th><th>Link</th></tr>
{''.join(pub_rows) or empty(6)}</table></section>
{"<div class=note style='padding:0 12px 12px'>Później (dzienny limit konta osiągnięty): " + str(len(later)) + " klipów — pojawią się tu jutro.</div>" if later else ""}
<section><h2>2. Do zgłoszenia w marketplace ({len(sub)})</h2><div class=note>Wklej link posta w kampanii przed terminem.</div>
<table><tr><th>#</th><th>Post</th><th>Kampania</th><th>Termin</th><th></th></tr>{''.join(sub_rows) or empty(5)}</table></section>
<section><h2>3. Zgody ({len(appr)})</h2><table>{''.join(appr_rows) or empty(4)}</table></section>
"""


@router.post("/todo/posted/{sid}")
async def todo_posted(sid: int, request: Request, _: None = Depends(_auth_dep())):
    from ..models import Submission
    from ..pipeline import mark_published
    url = str((await request.form()).get("url", "")).strip()
    if not url.startswith("https://"):
        return RedirectResponse("/s/todo?msg=Link musi zaczynać się od https://", status_code=303)
    with session() as s:
        x = s.get(Submission, sid)
        try:
            mark_published(s, x, url, "confirmed by owner via dashboard")
        except ValueError as e:
            return RedirectResponse(f"/s/todo?msg={_esc(str(e))}", status_code=303)
    return RedirectResponse(f"/s/todo?msg=#{sid} opublikowane — teraz zgłoś go w kampanii.", status_code=303)


@router.post("/todo/submitted/{sid}")
def todo_submitted(sid: int, _: None = Depends(_auth_dep())):
    from ..models import Submission
    from ..pipeline import mark_submitted
    with session() as s:
        mark_submitted(s, s.get(Submission, sid), "confirmed by owner via dashboard")
    return RedirectResponse(f"/s/todo?msg=#{sid} zgłoszone. Fabryka śledzi wyświetlenia.", status_code=303)


def todo_count() -> int:
    from ..models import Approval, Submission
    from sqlalchemy import func
    from ..pipeline import owner_publish_queue
    with session() as s:
        return len(owner_publish_queue(s)) + (s.scalar(select(func.count()).select_from(Submission).where(
            Submission.status == "awaiting_submission")) or 0) + \
            (s.scalar(select(func.count()).select_from(Approval).where(Approval.status == "pending")) or 0)


@router.post("/setup/doctor")
def doctor(_: None = Depends(_auth_dep())):
    from ..doctor import render_text, run_checks
    text = render_text(run_checks(download_model=False, network=True))
    (settings.data_dir / "diagnostyka.txt").write_text(text, encoding="utf-8")
    first = "Wszystko gotowe do startu." if "WSZYSTKO GOTOWE" in text else "Są rzeczy do naprawy — zobacz diagnostykę w sekcji 4."
    return RedirectResponse(f"/s/setup?msg={first}", status_code=303)


@router.post("/campaign-rules/{campaign_id}")
async def campaign_rules(campaign_id: int, request: Request, _: None = Depends(_auth_dep())):
    from ..models import Approval, Campaign, Clip, Submission, now
    from ..qc import build_caption, platform_caption, run_qc
    form = await request.form()

    def tags(field: str, prefix: str) -> list[str]:
        return [t if t.startswith(prefix) else prefix + t
                for t in str(form.get(field, "")).replace(",", " ").split() if t.strip(prefix)]

    def num(field: str) -> float | None:
        try:
            v = float(str(form.get(field, "")).replace(",", "."))
            return v if v > 0 else None
        except ValueError:
            return None
    with session() as s:
        c = s.get(Campaign, campaign_id)
        if c is None:
            return RedirectResponse("/s/setup?msg=Nie ma takiej kampanii.", status_code=303)
        c.required_hashtags = tags("hashtags", "#")
        c.required_tags = tags("mentions", "@")
        d = str(form.get("disclosure", "")).strip()
        c.required_disclosures = [d] if d else []
        c.min_duration_s, c.max_duration_s = num("min_s"), num("max_s")
        from ..campaigns import parse_window
        win = parse_window(str(form.get("window", "")))
        mode = str(form.get("source_mode", ""))
        c.raw = {**(c.raw or {}), "source_window": win, "source_mode": mode if mode in SOURCE_MODES else ""}
        fetched = 0
        if form.get("rules_ok"):
            if not c.brief_complete:   # first confirmation: fetch direct-download footage linked in the brief
                from ..ops import enqueue
                for url in c.source_links or []:
                    if any(h in url for h in ("drive.google.com", "dropbox.com")):
                        if enqueue(s, "fetch_source", {"campaign_id": c.id, "url": url},
                                   dedupe_key=f"fetch:{c.id}:{url}"):
                            fetched += 1
            c.brief_complete = True
            key = f"campaign {c.id} rules"
            ap = s.scalar(select(Approval).where(Approval.kind == "publish_unclear_rules", Approval.summary == key))
            if ap is None:
                s.add(Approval(kind="publish_unclear_rules", summary=key, status="approved", decided_at=now()))
            else:
                ap.status, ap.decided_at = "approved", now()
        # re-apply the rules to clips that are not published yet
        fixed = blocked = 0
        for sub in s.scalars(select(Submission).where(Submission.campaign_id == c.id,
                                                      Submission.status == "ready_to_publish")):
            clip = s.get(Clip, sub.clip_id)
            clip.caption = build_caption(clip, c)
            report = run_qc(s, clip)
            if report["decision"] in ("ready", "acceptable"):
                clip.status = "ready_to_publish"
                sub.caption = platform_caption(sub.platform, clip, c)
                fixed += 1
            else:
                sub.status, sub.last_error = "planned", "QC after rule update: " + ", ".join(report["mandatory_failures"])
                blocked += 1
        audit(s, "owner", "campaign_rules_saved", "campaign", c.id, confirmed=bool(form.get("rules_ok")))
    extra = f" Zaktualizowano {fixed} klipów" + (f", {blocked} odrzucone przez nowe zasady." if blocked else ".")
    if fetched:
        extra += f" Pobieram {fetched} plik(i) źródłowe z linków w briefie."
        fixed = fixed or 1
    return RedirectResponse(f"/s/setup?msg=Zasady kampanii {campaign_id} zapisane.{extra if fixed or blocked else ''}",
                            status_code=303)


# ------------------------------------------------------------ account factory
def render_account_factory(msg: str = "") -> str:
    from ..account_planner import NICHE_LABEL_PL, estimate_total, recommend, suggest_existing
    with session() as s:
        recs = recommend(s, 8)
        planned = list(s.scalars(select(SocialAccount).where(SocialAccount.status == "planned")))
        sugg = suggest_existing(s)
    tot = estimate_total(recs)
    rec_rows = "".join(
        f"<tr><td><b>{_esc(r['label'])}</b><div class=note>{_esc(', '.join(r['examples'][:3]))}</div></td>"
        f"<td>{r['campaigns']}</td><td>${r['open_budget_usd']:,.0f}</td><td>${r['avg_cpm_usd']:.2f}</td>"
        f"<td>${r['budget_per_creator']:,.0f}</td>"
        f"<td>${r['estimate_month_usd']['low']:.0f} / <b>${r['estimate_month_usd']['mid']:.0f}</b> / ${r['estimate_month_usd']['high']:.0f}"
        f"{'<div class=note>⚠ ' + _esc(r['risk']) + '</div>' if r['risk'] else ''}</td>"
        f"<td>{r['minutes_to_create']} min</td>"
        f"<td><form method=post action='/af/plan'><input type=hidden name=platform value='{_esc(r['platform'])}'>"
        f"<input type=hidden name=niche value='{_esc(r['niche'])}'><input type=hidden name=language value='{_esc(r['language'])}'>"
        f"<button>Zaplanuj konto</button></form></td></tr>" for r in recs) or \
        "<tr><td colspan=8 class=note>Za mało danych o kampaniach — poczekaj na kilka cykli wyszukiwania.</td></tr>"
    plan_rows = []
    for a in planned:
        slug = (a.notes or "").removeprefix("kit:")
        kit = settings.data_dir / "account_kits" / slug
        readme = (kit / "README.md").read_text(encoding="utf-8") if (kit / "README.md").exists() else ""
        files = " · ".join(f"<a href='/af/kit/{_esc(slug)}/{f}' target=_blank>{f}</a>"
                           for f in ("avatar.png", "banner.png", "README.md") if (kit / f).exists())
        plan_rows.append(
            f"<tr><td>{a.label}<div class=note>{_esc(NICHE_LABEL_PL.get(a.niche, a.niche))} · {a.language}</div></td>"
            f"<td><details><summary>instrukcja i nazwy</summary><pre style='white-space:pre-wrap'>{_esc(readme)}</pre></details>{files}</td>"
            f"<td><form method=post action='/af/created/{a.id}'><input name=username placeholder='@nazwa' required size=16>"
            f" <button>Założyłem</button></form></td></tr>")
    sugg_rows = "".join(f"<tr><td>{_esc(x['account'])}</td><td>{_esc(x['current'])}</td>"
                        f"<td><b>{_esc(NICHE_LABEL_PL.get(x['suggested'], x['suggested']))}</b></td>"
                        f"<td class=note>{_esc(x['why'])}</td></tr>" for x in sugg)
    return f"""
{f"<div class=html>{_esc(msg)}</div>" if msg else ""}
{quick_buttons()}
<div class=html><b>Jak to działa:</b> fabryka liczy, gdzie w kampaniach jest najwięcej pieniędzy przy najmniejszej
konkurencji, i proponuje nowe konta. Konto zakładasz <b>ręcznie</b> (2–8 min, prawdziwe dane — platformy pozwalają na
wiele kont tylko jako osobne, autentyczne kanały). Każde konto dostaje własną niszę i <b>własne</b> klipy.
Szacunek dla 8 poniższych kont (1. miesiąc, nowe konto, ostrożne założenia): <b>${tot['low']:.0f} / ${tot['mid']:.0f} /
${tot['high']:.0f}</b> miesięcznie (słabo / typowo / dobrze) — to <b>prognoza</b>, nie pieniądze.</div>

<section><h2>1. Najbardziej opłacalne nowe konta</h2><table>
<tr><th>Platforma · nisza · język</th><th>Kampanie</th><th>Otwarty budżet</th><th>Śr. CPM</th><th>$ na twórcę</th>
<th>Szac./mies. (słabo/typowo/dobrze)</th><th>Założenie</th><th></th></tr>{rec_rows}</table></section>

<section><h2>2. Zaplanowane — załóż i wpisz nazwę ({len(planned)})</h2><table>
<tr><th>Konto</th><th>Pakiet</th><th>Po założeniu</th></tr>{''.join(plan_rows) or "<tr><td colspan=3 class=note>Kliknij „Zaplanuj konto” powyżej.</td></tr>"}</table></section>

<section><h2>3. Sugerowane nisze dla Twoich obecnych kont</h2>
<div class=note>Wpisz niszę w Konfiguracja → Konta (nazwa niszy po angielsku: gaming, music, entertainment…).</div>
<table><tr><th>Konto</th><th>Teraz</th><th>Sugestia</th><th>Dlaczego</th></tr>{sugg_rows}</table></section>
"""


@router.post("/af/plan")
async def af_plan(request: Request, _: None = Depends(_auth_dep())):
    from ..account_planner import PLATFORM_FACTS, plan_account
    form = await request.form()
    platform, niche, lang = (str(form.get(k, "")) for k in ("platform", "niche", "language"))
    if platform not in PLATFORM_FACTS or not niche.replace("_", "").isalnum() or not lang.isalpha():
        return RedirectResponse("/s/account_factory?msg=Nieprawidłowe dane.", status_code=303)
    with session() as s:
        acc = plan_account(s, platform, niche, lang)
    return RedirectResponse(f"/s/account_factory?msg=Zaplanowano {acc.label} — pakiet gotowy w sekcji 2.", status_code=303)


@router.post("/af/created/{account_id}")
async def af_created(account_id: int, request: Request, _: None = Depends(_auth_dep())):
    from ..account_planner import activate_account
    name = str((await request.form()).get("username", "")).strip()
    if not name:
        return RedirectResponse("/s/account_factory?msg=Podaj nazwę konta.", status_code=303)
    with session() as s:
        acc = activate_account(s, account_id, name)
        from ..campaigns import rescore_all
        rescore_all(s)
    return RedirectResponse(f"/s/account_factory?msg=@{acc.username} dodane — fabryka zacznie przydzielać mu klipy.",
                            status_code=303)


@router.get("/af/kit/{slug}/{fname}")
def af_kit_file(slug: str, fname: str, _: None = Depends(_auth_dep())):
    from fastapi import HTTPException
    from fastapi.responses import FileResponse
    if fname not in ("avatar.png", "banner.png", "README.md") or not all(ch.isalnum() or ch in "-_" for ch in slug):
        raise HTTPException(404)
    p = settings.data_dir / "account_kits" / slug / fname
    if not p.exists():
        raise HTTPException(404)
    return FileResponse(p)


# ------------------------------------------------------- one-click account wizard
SIGNUP_URLS = {
    "tiktok": "https://www.tiktok.com/signup",
    "instagram": "https://www.instagram.com/accounts/emailsignup/",
    "youtube": "https://www.youtube.com/create_channel",
    "x": "https://x.com/i/flow/signup",
    "facebook": "https://www.facebook.com/pages/create",
}
PLATFORM_NAMES = {"tiktok": "TikTok", "instagram": "Instagram", "youtube": "YouTube", "x": "X", "facebook": "Facebook"}


def quick_buttons() -> str:
    return "<div class=html><b>Załóż konto jednym kliknięciem:</b> " + " ".join(
        f"<form method=post action='/af/quick/{p}' style='display:inline'><button>{n}</button></form>"
        for p, n in PLATFORM_NAMES.items() if p != "facebook") + \
        " <span class=note>— fabryka wybierze najlepszą niszę, przygotuje pakiet i poprowadzi Cię przez rejestrację.</span></div>"


@router.post("/af/quick/{platform}")
def af_quick(platform: str, _: None = Depends(_auth_dep())):
    from ..account_planner import plan_account, recommend
    if platform not in SIGNUP_URLS:
        return RedirectResponse("/s/account_factory?msg=Nieznana platforma.", status_code=303)
    with session() as s:
        existing = s.scalar(select(SocialAccount).where(SocialAccount.platform == platform,
                                                        SocialAccount.status == "planned"))
        if existing is None:
            best = next((r for r in recommend(s, top=40) if r["platform"] == platform and not r["risk"]), None) or \
                next((r for r in recommend(s, top=40) if r["platform"] == platform), None)
            niche, lang = (best["niche"], best["language"]) if best else ("entertainment", "en")
            existing = plan_account(s, platform, niche, lang)
        aid = existing.id
    return RedirectResponse(f"/af/wizard/{aid}", status_code=303)


@router.get("/af/wizard/{account_id}")
def af_wizard(account_id: int, request: Request, _: None = Depends(_auth_dep())):
    from ..account_planner import NICHE_LABEL_PL, build_kit
    from .app import SECTIONS, overview, templates
    with session() as s:
        a = s.get(SocialAccount, account_id)
        if a is None or a.status != "planned":
            return RedirectResponse("/s/data?msg=To konto jest już założone albo nie istnieje.", status_code=303)
        n_same = s.query(SocialAccount).filter(SocialAccount.platform == a.platform).count()
        o = overview(s)
        platform, niche, lang, label = a.platform, a.niche, a.language, a.label
    kit = build_kit(platform, niche, lang)
    slug = kit["slug"]
    pname = PLATFORM_NAMES.get(platform, platform)

    def copy(value: str, size: int = 32) -> str:
        v = _esc(value)
        return (f"<input value='{v}' readonly size={size} onclick='this.select()'> "
                f"<button type=button onclick=\"navigator.clipboard.writeText(this.previousElementSibling.value);"
                f"this.textContent='Skopiowano ✓'\">Kopiuj</button>")

    names = "".join(f"<div style='margin:3px 0'>{copy(n, 22)}</div>" for n in kit["names"][:4])
    import os
    owner = os.environ.get("OWNER_EMAIL", "").strip()
    if "@" in owner:
        local, domain = owner.split("@", 1)
        alias = f"{local.split('+')[0]}+{platform}{n_same}@{domain}"
    else:
        alias = f"twojmail+{platform}{n_same}@gmail.com"
    extra = {
        "youtube": "Kanał zakładasz pod swoim kontem Google: „Utwórz kanał” → wpisz nazwę → gotowe (bez nowego e-maila).",
        "instagram": "Po założeniu: Ustawienia → Typ konta → przełącz na konto profesjonalne → Twórca.",
        "tiktok": "Wybierz rejestrację e-mailem. TikTok poprosi o datę urodzenia i kod z e-maila.",
        "x": "X poprosi o kod z e-maila i może poprosić o rozwiązanie zagadki (CAPTCHA) — to normalne.",
    }.get(platform, "")
    html = f"""
<div class=html><b>Nowe konto {pname}</b> · nisza: {_esc(NICHE_LABEL_PL.get(niche, niche))} · język: {lang} · ({label})<br>
<span class=note>Fabryka przygotowała wszystko. Weryfikację (kod e-mail/SMS, CAPTCHA) platforma wymaga od człowieka —
to jedyne, co robisz sam.</span></div>
<section><h2>1. Otwórz rejestrację</h2><div style='padding:10px 12px'>
<a href='{SIGNUP_URLS[platform]}' target=_blank rel=noopener><button type=button>Otwórz rejestrację {pname} ↗</button></a>
<div class=note style='margin-top:6px'>{_esc(extra)}</div></div></section>
<section><h2>2. Wklejaj gotowe dane</h2><table>
<tr><td><b>E-mail</b><div class=note>alias (+…) trafia do Twojej skrzynki — {"gotowy do wklejenia" if "@" in owner else "zamień „twojmail” na swój adres albo wpisz go raz w Konfiguracji"}</div></td><td>{copy(alias, 30)}</td></tr>
<tr><td><b>Nazwa użytkownika</b><div class=note>pierwsza wolna z listy</div></td><td>{names}</td></tr>
<tr><td><b>Bio</b></td><td>{copy(kit['bio'], 60)}</td></tr>
<tr><td><b>Grafiki</b></td><td><a href='/af/kit/{_esc(slug)}/avatar.png' download><button type=button>Pobierz avatar</button></a>
{"<a href='/af/kit/" + _esc(slug) + "/banner.png' download><button type=button>Pobierz baner</button></a>" if platform == "youtube" else ""}</td></tr>
</table><div class=note style='padding:6px 12px'>Hasło ustaw własne i zapisz w menedżerze haseł — fabryka nigdy go nie przechowuje.
Włącz weryfikację dwuetapową (2FA).</div></section>
<section><h2>3. Gotowe — wpisz nazwę</h2><form method=post action='/data/account/{account_id}' style='padding:10px 12px'>
<input name=username placeholder='@nazwa, którą wybrałeś' required size=24>
<input name=profile_url placeholder='link do profilu (opcjonalnie)' size=30>
<input type=hidden name=ck_created value=1><input type=hidden name=ck_avatar value=1><input type=hidden name=ck_bio value=1>
<button>Gotowe — konto założone</button></form>
<div class=note style='padding:0 12px 10px'>Od tej chwili konto dostaje klipy ze swojej niszy (rozgrzewka: 1 post/dzień przez 3 dni).</div></section>
"""
    return templates.TemplateResponse(request, "page.html", {
        "sections": SECTIONS, "section": "account_factory", "title": f"Załóż konto {pname}", "kpis": [], "tables": [],
        "html": html, "run_state": o["run_state"], "pending_approvals": o["pending_approvals"]})
