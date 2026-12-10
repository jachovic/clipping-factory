"""Account Factory (legitimate): decides WHICH new accounts are worth opening, prepares everything for them,
and plugs them into the factory once the owner has created them by hand.

What it does NOT do (by design): create accounts automatically, use fake identities, buy/rent phone numbers, or
bypass verification. Platforms allow several accounts only with distinct, genuine purposes (TikTok integrity policy,
X automation rules, Instagram account switching, YouTube brand channels), and marketplaces withhold payouts from
networks of inauthentic accounts. Every planned account therefore gets its own niche and its own clips.
"""
from __future__ import annotations

import re
import textwrap
from collections import defaultdict
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .campaigns import producible
from .config import settings
from .models import Campaign, SocialAccount
from .ops import audit

# ------------------------------------------------------------------ niches
NICHES: dict[str, list[str]] = {
    "gaming": ["gta", "gaming", "game", "roblox", "fortnite", "minecraft", "call of duty", "valorant", "sega",
               "trailer", "esports", "pet simulator", "poker", "gamer"],
    "streamers": ["streamer", "twitch", "kick", "stream", "ishowspeed", "kai cenat", "sypherpk", "kreekcraft"],
    "music": ["music", "song", "album", "rap", "performance", "concert", "artist", "cma", "sound", "dj", "hardstyle"],
    "movies_tv": ["movie", "film", "tv", "series", "season", "episode", "show", "netflix", "scrubs", "trailer",
                  "documentary"],
    "sports": ["sport", "sports", "football", "soccer", "nba", "nfl", "pickleball", "ufc", "pfl", "boxing", "f1", "gym",
               "fitness", "breaks", "cards"],
    "podcasts_business": ["podcast", "podcasts", "psychology", "dating", "relationships", "interview", "personal brand", "business", "finance", "money", "entrepreneur",
                          "crypto", "memecoin", "investing", "jake paul"],
    "tech_ai": ["tech", "ai", "software", "app", "editing assistant", "saas", "technology"],
    "lifestyle": ["lifestyle", "beauty", "fashion", "food", "travel", "dentist", "health", "kitsch"],
    "entertainment": ["entertainment", "mrbeast", "viral", "comedy", "funny", "challenge", "giveaway", "toys"],
    "products_brands": ["product", "consumer brand", "apps", "app launch", "brand", "black friday", "reviews"],
}
NICHE_LABEL_PL = {"gaming": "Gaming", "streamers": "Klipy streamerów", "music": "Muzyka / występy",
                  "movies_tv": "Filmy i seriale", "sports": "Sport", "podcasts_business": "Podcasty / biznes",
                  "tech_ai": "Tech / AI", "lifestyle": "Lifestyle", "entertainment": "Rozrywka / viral",
                  "products_brands": "Produkty i marki", "other": "Inne"}

# Effort to open one more account the legitimate way, and why.
PLATFORM_FACTS: dict[str, dict[str, Any]] = {
    "youtube": {"effort": 1.0, "how": "Nowy kanał marki pod Twoim istniejącym kontem Google (YouTube → Utwórz kanał). "
                "Jedno konto Google obsługuje do 100 kanałów.", "minutes": 3},
    "tiktok": {"effort": 0.6, "how": "Nowe konto w aplikacji TikTok (Dodaj konto). Własny e-mail/telefon, prawdziwe dane, "
               "osobna nisza — TikTok pozwala na wiele kont jako osobne kanały twórcze.", "minutes": 8},
    "instagram": {"effort": 0.7, "how": "Instagram → Dodaj konto (do kilku kont przełączanych w aplikacji), potem "
                  "przełącz na konto profesjonalne → Twórca.", "minutes": 6},
    "x": {"effort": 0.5, "how": "Nowe konto X z własnym e-mailem. Treści nie mogą powielać innych Twoich kont "
          "(zasady X o wielu kontach).", "minutes": 6},
    "facebook": {"effort": 0.4, "how": "Strona na Facebooku pod Twoim profilem (Reels na stronie).", "minutes": 5},
}
POSTS_PER_DAY_NEW = 2           # warm-up pace for a new account
NEW_ACCOUNT_VIEWS = {"low": 300, "mid": 1_500, "high": 8_000}   # median views/clip in month 1 (assumption)
APPROVAL = 0.6
MAX_SHARE_OF_NICHE_BUDGET = 0.02   # one new account realistically captures at most ~2% of a niche's open budget


def niche_of(c: Campaign) -> str:
    text = f"{c.category} {c.name}".lower()
    best, hits = "other", 0
    for niche, words in NICHES.items():
        n = sum(1 for w in words if re.search(rf"\b{re.escape(w)}\b", text))
        if n > hits:
            best, hits = niche, n
    return best


# ------------------------------------------------------------- market data
def market(s: Session) -> list[dict[str, Any]]:
    """Open money per (platform, niche, language) across active, producible, paid-per-view campaigns."""
    cells: dict[tuple[str, str, str], dict[str, Any]] = defaultdict(
        lambda: {"campaigns": 0, "budget": 0.0, "rate_x_budget": 0.0, "creators": 0, "names": [], "max_one": 0.0})
    for c in s.scalars(select(Campaign).where(Campaign.status == "active", Campaign.payment_model == "cpm")):
        if not producible(c) or not c.cpm_usd or not c.platforms:
            continue
        budget = c.budget_available_usd if c.budget_available_usd is not None else 1000.0
        niche, lang = niche_of(c), (c.language or "en")
        for p in c.platforms:
            cell = cells[(p, niche, lang)]
            share = budget / len(c.platforms)         # budget is shared by all accepted platforms
            cell["campaigns"] += 1
            cell["budget"] += share
            cell["rate_x_budget"] += c.cpm_usd * share
            cell["creators"] += (c.creator_count or 0)
            cell["max_one"] = max(cell["max_one"], share)
            if len(cell["names"]) < 4:
                cell["names"].append(c.name[:40])
    out = []
    for (p, niche, lang), v in cells.items():
        avg_cpm = v["rate_x_budget"] / v["budget"] if v["budget"] else 0
        out.append({"platform": p, "niche": niche, "language": lang, "campaigns": v["campaigns"],
                    "open_budget_usd": round(v["budget"], 0), "avg_cpm_usd": round(avg_cpm, 2),
                    "budget_per_creator": round(v["budget"] / max(1, v["creators"]), 0), "examples": v["names"],
                    "top_campaign_share": round(v["max_one"] / v["budget"], 2) if v["budget"] else 1.0})
    return out


def monthly_estimate(cell: dict[str, Any]) -> dict[str, float]:
    posts = POSTS_PER_DAY_NEW * 30
    cap = cell["open_budget_usd"] * MAX_SHARE_OF_NICHE_BUDGET
    est = {}
    for k, views in NEW_ACCOUNT_VIEWS.items():
        gross = posts * views * cell["avg_cpm_usd"] / 1000 * APPROVAL
        est[k] = round(min(gross, cap), 0)
    return est


# ----------------------------------------------------------- recommendations
def recommend(s: Session, top: int = 10) -> list[dict[str, Any]]:
    accounts = list(s.scalars(select(SocialAccount)))
    covered = defaultdict(int)
    for a in accounts:
        if a.status in ("planned", "registered", "active"):
            covered[(a.platform, (a.niche or "").lower(), a.language or "en")] += 1
    recs = []
    for cell in market(s):
        if cell["niche"] == "other" or cell["campaigns"] < 3:
            continue                       # an account needs a steady supply of campaigns, not one or two
        est = monthly_estimate(cell)
        facts = PLATFORM_FACTS.get(cell["platform"], {"effort": 0.5, "how": "", "minutes": 10})
        have = covered[(cell["platform"], cell["niche"], cell["language"])]
        competition = min(1.0, cell["budget_per_creator"] / 300) if cell["budget_per_creator"] else 0.5
        concentration = 0.6 if cell["top_campaign_share"] > 0.6 else 1.0   # niche hangs on one campaign
        value = est["mid"] * facts["effort"] * (0.5 + 0.5 * competition) * concentration / (1 + have)
        recs.append({**cell, "estimate_month_usd": est, "accounts_you_have": have, "how": facts["how"],
                     "risk": "zależna od jednej dużej kampanii" if concentration < 1 else "",
                     "minutes_to_create": facts["minutes"], "priority": round(value, 1),
                     "label": f"{cell['platform']} · {NICHE_LABEL_PL.get(cell['niche'], cell['niche'])} · {cell['language']}"})
    recs.sort(key=lambda r: r["priority"], reverse=True)
    # at most 2 recommendations per platform so the plan stays diversified
    out, per_platform = [], defaultdict(int)
    for r in recs:
        if per_platform[r["platform"]] >= 2:
            continue
        per_platform[r["platform"]] += 1
        out.append(r)
        if len(out) >= top:
            break
    return out


# ------------------------------------------------------------------ kits
NAME_PATTERNS = ["{n}clips", "{n}.cuts", "daily{n}", "{n}moments", "{n}highlights", "the{n}vault", "{n}zone"]
NICHE_WORD = {"gaming": "gaming", "streamers": "streamer", "music": "live", "movies_tv": "scene", "sports": "sport",
              "podcasts_business": "pod", "tech_ai": "tech", "lifestyle": "life", "entertainment": "viral",
              "products_brands": "finds"}
BIO = {
    "en": "Best {label} moments, clipped daily ✂️ Fan clips — not affiliated unless stated.",
    "es": "Los mejores momentos de {label}, cada día ✂️ Clips de fans.",
    "fr": "Les meilleurs moments {label}, chaque jour ✂️ Clips de fans.",
    "pl": "Najlepsze momenty: {label}, codziennie ✂️ Klipy fanowskie.",
}
COLORS = {"gaming": ("#6d28d9", "#22d3ee"), "streamers": ("#9333ea", "#f472b6"), "music": ("#be123c", "#fbbf24"),
          "movies_tv": ("#111827", "#f59e0b"), "sports": ("#065f46", "#a3e635"),
          "podcasts_business": ("#1e3a8a", "#e5e7eb"), "tech_ai": ("#0f172a", "#38bdf8"),
          "lifestyle": ("#9d174d", "#fde68a"), "entertainment": ("#b91c1c", "#fef08a"),
          "products_brands": ("#0e7490", "#ecfeff")}


def _font(size: int):
    from PIL import ImageFont
    for name in ("DejaVuSans-Bold.ttf", "arialbd.ttf", "Arial Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _image(path: Path, size: tuple[int, int], text: str, niche: str, sub: str = "") -> None:
    from PIL import Image, ImageDraw
    bg, fg = COLORS.get(niche, ("#111827", "#f9fafb"))
    img = Image.new("RGB", size, bg)
    d = ImageDraw.Draw(img)
    w, h = size
    d.ellipse([w * 0.08, h * 0.08, w * 0.92, h * 0.92] if w == h else [w * 0.02, -h, w * 0.98, h * 2],
              outline=fg, width=max(4, w // 60))
    lines = textwrap.wrap(text.upper(), width=10 if w == h else 24)[:3]
    fs = int((h if w == h else h * 0.6) / (len(lines) + 2.2))
    font = _font(fs)
    max_w = w * (0.62 if w == h else 0.7)          # stay inside the circle / the banner's safe area
    while fs > 12 and max(d.textlength(ln, font=font) for ln in lines) > max_w:
        fs = int(fs * 0.9)
        font = _font(fs)
    total = len(lines) * fs * 1.15
    y = (h - total) / 2 - (fs * 0.4 if sub else 0)
    for ln in lines:
        tw = d.textlength(ln, font=font)
        d.text(((w - tw) / 2, y), ln, font=font, fill=fg)
        y += fs * 1.15
    if sub:
        sf = _font(max(14, fs // 3))
        tw = d.textlength(sub, font=sf)
        d.text(((w - tw) / 2, y + fs * 0.2), sub, font=sf, fill=fg)
    img.save(path)


def build_kit(platform: str, niche: str, language: str) -> dict[str, Any]:
    word = NICHE_WORD.get(niche, niche)
    names = [p.format(n=word) for p in NAME_PATTERNS]
    label = NICHE_LABEL_PL.get(niche, niche) if language == "pl" else niche.replace("_", " & ").replace("tv", "TV")
    bio = BIO.get(language, BIO["en"]).format(label=label)
    slug = f"{platform}-{niche}-{language}"
    folder = settings.data_dir / "account_kits" / slug
    folder.mkdir(parents=True, exist_ok=True)
    _image(folder / "avatar.png", (800, 800), names[0], niche)
    if platform == "youtube":
        _image(folder / "banner.png", (2560, 1440), names[0], niche, sub=bio.split("✂")[0].strip())
    plan = [
        "Dzień 0: załóż konto ręcznie (patrz instrukcja), uzupełnij avatar, bio i nazwę. Bez linków w bio.",
        "Dni 1–3: 15 min dziennie oglądaj i komentuj treści z niszy (naturalnie, bez botów); 1 klip dziennie.",
        f"Dni 4–14: {POSTS_PER_DAY_NEW} klipy dziennie z kampanii tej niszy (fabryka przydzieli je automatycznie), "
        "w odstępie min. 3 h.",
        "Od dnia 7: zgłaszaj posty do kampanii, gdy zaczną zbierać wyświetlenia (Clipster: zgłoś w 24 h).",
        "Zawsze: tylko materiał z briefów, wymagane hashtagi i #ad, nigdy te same klipy co na innym Twoim koncie.",
        "Po 14 dniach: fabryka porówna wyniki (mediana wyświetleń) i zarekomenduje: rozwijać / zmienić niszę / odpuścić.",
    ]
    readme = "\n".join([
        f"# Pakiet konta: {platform} · {NICHE_LABEL_PL.get(niche, niche)} · {language}", "",
        "## Jak założyć (ręcznie)", PLATFORM_FACTS.get(platform, {}).get("how", ""), "",
        "## Propozycje nazw (sprawdź dostępność; nie podszywaj się pod twórców ani marki)",
        *[f"- @{n}" for n in names], "", "## Bio", bio, "",
        "## Grafiki", "- avatar.png" + ("\n- banner.png (YouTube)" if platform == "youtube" else ""), "",
        "## Plan pierwszych 14 dni", *[f"- {p}" for p in plan], "",
        "## Po założeniu", "Wpisz @nazwę w Konfiguracja → Fabryka kont → „Założyłem”. Od tej chwili fabryka "
        "przydziela temu kontu klipy z kampanii w tej niszy.",
    ])
    (folder / "README.md").write_text(readme, encoding="utf-8")
    return {"names": names, "bio": bio, "plan": plan, "folder": str(folder), "slug": slug}


def plan_account(s: Session, platform: str, niche: str, language: str) -> SocialAccount:
    """Register a planned account (not used for campaigns until the owner creates it and enters the handle)."""
    n = 1 + sum(1 for a in s.scalars(select(SocialAccount).where(SocialAccount.platform == platform)))
    kit = build_kit(platform, niche, language)
    acc = SocialAccount(platform=platform, label=f"{platform}-{n}", status="planned", niche=niche,
                        language=language, notes=f"kit:{kit['slug']}")
    s.add(acc)
    s.flush()
    audit(s, "account_factory", "account_planned", "social_account", acc.id, platform=platform, niche=niche,
          language=language)
    return acc


def activate_account(s: Session, account_id: int, username: str) -> SocialAccount:
    acc = s.get(SocialAccount, account_id)
    acc.username = username.strip().lstrip("@")
    acc.status = "registered"
    audit(s, "account_factory", "account_created_by_owner", "social_account", acc.id, platform=acc.platform)
    return acc


def review_accounts(s: Session) -> list[dict[str, Any]]:
    """After 14+ days: keep / change niche / drop, based on median views (needs >= 8 posts)."""
    from statistics import median

    from .models import Submission
    out = []
    for a in s.scalars(select(SocialAccount).where(SocialAccount.status.in_(["registered", "active"]))):
        views = [x.views for x in s.scalars(select(Submission).where(Submission.account_id == a.id,
                                                                      Submission.views.is_not(None)))]
        if len(views) < 8:
            out.append({"account": a.label, "verdict": "za mało danych", "posts": len(views)})
            continue
        med = median(views)
        verdict = "rozwijaj" if med >= 2_000 else "zmień niszę" if med >= 300 else "odpuść / przerwa"
        out.append({"account": a.label, "verdict": verdict, "posts": len(views), "median_views": med})
    return out


def estimate_total(recs: list[dict[str, Any]]) -> dict[str, float]:
    return {k: round(sum(r["estimate_month_usd"][k] for r in recs), 0) for k in ("low", "mid", "high")}


__all__ = ["market", "recommend", "build_kit", "plan_account", "activate_account", "review_accounts",
           "estimate_total", "niche_of"]


def suggest_existing(s: Session) -> list[dict[str, Any]]:
    """Niche suggestion for current accounts without one: spread each platform's accounts over its richest niches."""
    by_platform: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for cell in market(s):
        if cell["niche"] != "other" and cell["language"] == "en" and cell["campaigns"] >= 3 \
                and cell["top_campaign_share"] <= 0.6:
            by_platform[cell["platform"]].append(cell)
    for cells in by_platform.values():
        cells.sort(key=lambda c: c["open_budget_usd"] * c["avg_cpm_usd"], reverse=True)
    out, idx = [], defaultdict(int)
    for a in s.scalars(select(SocialAccount).where(SocialAccount.status.in_(["registered", "active"]))
                       .order_by(SocialAccount.platform, SocialAccount.label)):
        cells = by_platform.get(a.platform, [])[:3]
        if a.niche or not cells:
            out.append({"account": a.label, "current": a.niche or "—", "suggested": a.niche or "—", "why": ""})
            continue
        cell = cells[idx[a.platform] % len(cells)]
        idx[a.platform] += 1
        out.append({"account": a.label, "id": a.id, "current": "—", "suggested": cell["niche"],
                    "why": f"{cell['campaigns']} kampanii, ${cell['open_budget_usd']:,.0f} otwartego budżetu"})
    return out
