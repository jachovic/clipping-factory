"""Brief -> reel scripts. Every line must be supported by the campaign brief: no invented facts or testimonials."""
from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass, field
from typing import Any

# lines of a brief that are instructions to creators, not facts about the product
_RULE_LINE = re.compile(
    r"\b(post|posts|posting|submit|submission|clip|clips|clipping|creator|creators|payout|paid|pay|cpm|budget|"
    r"views?|hashtag|tag|caption|discord|join|must|don't|do not|requirement|rules?|allowed|brief|campaign|"
    r"tiktok|instagram|youtube|shorts|reels|upload|footage|provided|assets?|materials?|google drive|dropbox)\b", re.I)
_URL = re.compile(r"https?://\S+|www\.\S+")
_HANDLE = re.compile(r"@([A-Za-z0-9_.]{2,30})")
_FIRST_PERSON_CLAIM = re.compile(
    r"\b(i|i've|i'm|i was|my|me|we|our)\b.*\b(tried|used|lost|gained|saved|made|earned|changed|results?|"
    r"experience|life|love|recommend)\b", re.I)
_HYPE = re.compile(r"\b(guarantee[ds]?|100% (?:free|safe|proven)|miracle|cure[sd]?|get rich|risk[- ]free)\b", re.I)
_NUMBER = re.compile(r"\d[\d,.]*\s*%?")


@dataclass
class Slide:
    text: str                       # on-screen text (short)
    voice: str = ""                 # spoken line (defaults to text)
    kind: str = "body"              # hook | body | cta

    def spoken(self) -> str:
        return self.voice or self.text


@dataclass
class ReelScript:
    fmt: str
    slides: list[Slide]
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def hook(self) -> str:
        return self.slides[0].text if self.slides else ""

    def full_text(self) -> str:
        return " ".join(s.spoken() for s in self.slides)


def brand_handle(text: str) -> str:
    m = _HANDLE.search(text or "")
    return "@" + m.group(1) if m else ""


def product_name(c: Any) -> str:
    if getattr(c, "brand", ""):
        return c.brand.strip()
    name = re.split(r"\s+[|x×\-–—]\s+|:\s|\s+clipping\b|\s+campaign\b|\s+ugc\b", c.name or "",
                    flags=re.I)[0].strip(" |:-")
    return name or "this app"


_INSTRUCTION_START = re.compile(
    r"^(make|show|create|cut|post|use|put|get|hook|reveal|reveals|we|new accounts|no follower|film|record|add|"
    r"include|mention|tag|avoid|keep|focus|feature|edit|promote|flood|every|all content|you|build|drive|help|"
    r"make sure|remember|try|grab|go|let|please|note)\b", re.I)


def facts_from_brief(description: str, limit: int = 8) -> list[str]:
    """Sentences that describe the product (not creator instructions), in brief order."""
    text = _URL.sub("", description or "")
    text = re.sub(r"(?<![.!?:])\n(?=[a-z(])", " ", text)       # re-join sentences broken across lines
    text = re.sub(r"\(\s*@[\w.]+\s*\)", "", text)
    parts = re.split(r"(?<=[.!?])\s+|\n+", text)
    out = []
    for p in parts:
        p = re.sub(r"\s+", " ", p).strip(" -•*\t")
        if (len(p) < 15 or len(p) > 160 or _RULE_LINE.search(p) or _INSTRUCTION_START.search(p) or "#" in p
                or "$" in p or p.endswith("…") or p.endswith("...")):
            continue
        out.append(p.rstrip(".") + ".")
        if len(out) >= limit:
            break
    return out


def cta_from_brief(description: str, product: str) -> str:
    m = re.search(r"\b(download|install|try|get|sign up for|visit|check out)\s+([A-Z][\w ]{1,30}?)\b(?=[ .,!]|$)",
                  description or "")
    verb = m.group(1).lower() if m else "try"
    return f"{verb.capitalize()} {product} — link in bio"


def _short(sentence: str, words: int = 14) -> str:
    w = sentence.split()
    return " ".join(w[:words]).rstrip(",;:") + ("…" if len(w) > words else "")


FORMATS = ("listicle", "did_you_know", "problem_solution")


_FACT_HEADING = re.compile(r"\b(app|product|about|what (?:it|is)|features?|benefits?|one line|remember|key|usp|"
                           r"why|overview|description|offer)\b", re.I)
_SKIP_HEADING = re.compile(r"\b(format|structure|film|hook|do'?s|don'?t|rules?|requirements?|payment|payout|"
                           r"submit|caption|hashtag|access|code|who we|audience|example|script)\b", re.I)
_STORE_NOISE = re.compile(r"\b(subscription|subscribe|terms|privacy|payment|charged|renew|trial|itunes|account "
                          r"settings|contact us|support@|download now|eula)\b", re.I)


def _is_heading(line: str) -> bool:
    letters = [ch for ch in line if ch.isalpha()]
    return 3 <= len(line) <= 60 and bool(letters) and (
        sum(ch.isupper() for ch in letters) / len(letters) > 0.8 or line.endswith(":"))


def facts_from_guidelines(text: str, limit: int = 8) -> list[str]:
    """Product sentences from the brand guidelines: only sections whose heading is about the product
    (e.g. THE APP IN ONE LINE, KEY FEATURES), never the formats/hooks/rules sections."""
    if not text:
        return []
    sections: list[tuple[str, list[str]]] = [("", [])]
    for line in text.splitlines():
        ln = line.strip()
        if _is_heading(ln):
            sections.append((ln, []))
        elif ln:
            sections[-1][1].append(ln)
    out: list[str] = []
    for head, lines in sections:
        if not head or _SKIP_HEADING.search(head) or not _FACT_HEADING.search(head):
            continue
        out += facts_from_brief("\n".join(lines), limit=limit)
    return out[:limit]


def _store_clean(text: str) -> str:
    return "\n".join(ln for ln in (text or "").splitlines() if not _STORE_NOISE.search(ln))


def campaign_facts(c: Any) -> list[str]:
    """Facts the owner pasted from the brand's asset pack (data/inbox/<id>/FAKTY.txt, one per line) come first,
    then product sentences from the brief."""
    from ..config import settings
    owner: list[str] = []
    for name in ("FAKTY.txt", "FACTS.txt"):
        f = settings.data_dir / "inbox" / str(getattr(c, "id", "")) / name
        if f.exists():
            owner += [ln.strip(" -•*\t") for ln in f.read_text(encoding="utf-8", errors="ignore").splitlines()
                      if len(ln.strip()) >= 8 and not ln.strip().startswith("#")]
    sources = facts_from_brief(c.description or "")
    sources += facts_from_guidelines(getattr(c, "guidelines", "") or "")
    raw = getattr(c, "raw", None) or {}
    for item in raw.get("store_listing") or []:          # the brand's own store description
        sources += facts_from_brief(_store_clean(item.get("description", "")), limit=6)
    try:
        from ..briefs import owner_brief
        sources += facts_from_guidelines(owner_brief(c)) if hasattr(c, "marketplace") else []
    except Exception:  # noqa: BLE001
        pass
    seen, out = set(), []
    for x in owner + sources:
        if _FIRST_PERSON_CLAIM.search(x) or _HYPE.search(x) or x.startswith(('"', "“")):
            continue                     # quotes and testimonials are not product facts
        x = x if x.endswith((".", "!", "?")) else x + "."
        if x.lower() not in seen:
            seen.add(x.lower())
            out.append(x)
    return out


def template_script(c: Any, fmt: str | None = None, seed: int = 0) -> ReelScript | None:
    """A faithful script from campaign facts alone. None if there is too little product information."""
    facts = campaign_facts(c)
    if len(facts) < 2:
        return None
    rnd = random.Random(seed)
    fmt = fmt or FORMATS[seed % len(FORMATS)]
    if fmt == "listicle" and len(facts) < 3:
        fmt = "did_you_know"                    # "2 things to know" is a weak hook
    prod = product_name(c)
    picked = facts[:]
    rnd.shuffle(picked)
    picked = picked[:4]
    cta = Slide(cta_from_brief(c.description or "", prod), kind="cta")
    if fmt == "listicle":
        n = len(picked)
        hook = Slide(f"{n} things to know about {prod}", kind="hook")
        body = [Slide(f"{i}. {_short(f)}", voice=f) for i, f in enumerate(picked, 1)]
    elif fmt == "did_you_know":
        hook = Slide(f"Did you know about {prod}?", kind="hook")
        body = [Slide(_short(f), voice=f) for f in picked[:3]]
    else:  # problem_solution: the first fact is the "what it is", the rest are details
        hook = Slide(f"This is what {prod} does", kind="hook")
        body = [Slide(_short(f), voice=f) for f in picked[:3]]
    return ReelScript(fmt, [hook, *body, cta], {"source": "template", "seed": seed})


def honesty_issues(script: ReelScript, brief: str) -> list[str]:
    """Reasons a script would mislead viewers. Empty list = OK to render."""
    issues = []
    brief_numbers = {n.strip().rstrip(".,") for n in _NUMBER.findall(brief or "")}
    for sl in script.slides:
        for t in (sl.text, sl.voice):
            if not t:
                continue
            t = re.sub(r"^\d+\.\s|^\d+ things to know\b", "", t)       # our own list numbering is not a claim
            if _FIRST_PERSON_CLAIM.search(t):
                issues.append(f"first-person experience claim: '{t[:60]}'")
            if _HYPE.search(t):
                issues.append(f"exaggerated claim: '{t[:60]}'")
            for n in _NUMBER.findall(t):
                n = n.strip().rstrip(".,")
                if n and n not in brief_numbers:
                    issues.append(f"number not in brief: {n}")
    return sorted(set(issues))


AI_SYSTEM = (
    "You write short faceless slideshow scripts (TikTok/Reels/Shorts) for a brand's paid creator campaign. "
    "Use ONLY facts stated in the brief. Never write testimonials, first-person experiences or results "
    "('I tried', 'I saved'), never invent numbers, prices, statistics or features, never promise outcomes. "
    "Native, curious tone - not an ad voice. Slide 1 is a scroll-stopping hook (max 8 words), then 3-5 slides "
    "with one idea each (on-screen text max 12 words; the spoken line may be one sentence), last slide a "
    "call to action that the brief asks for.")
AI_SCHEMA = {
    "type": "object",
    "properties": {"scripts": {"type": "array", "items": {
        "type": "object",
        "properties": {"format": {"type": "string"},
                       "slides": {"type": "array", "items": {
                           "type": "object",
                           "properties": {"text": {"type": "string"}, "voice": {"type": "string"},
                                          "kind": {"type": "string", "enum": ["hook", "body", "cta"]}},
                           "required": ["text", "voice", "kind"], "additionalProperties": False}}},
        "required": ["format", "slides"], "additionalProperties": False}}},
    "required": ["scripts"], "additionalProperties": False}


def ai_scripts(s: Any, c: Any, n: int, client: Any = None) -> list[ReelScript]:
    """Claude-written scripts (optional). Same spend guard and ledger booking as AI moment ranking."""
    from .. import ai_rank
    from ..ops import SpendLimitExceeded, audit, check_spend, record_cost
    if not (ai_rank.enabled() or client is not None):
        return []
    try:
        check_spend(s, ai_rank.EST_CALL_USD, "AI reel scripts")
    except SpendLimitExceeded as e:
        audit(s, "reels", "ai_skipped_spend_limit", level="warning", reason=str(e))
        return []
    facts = "\n".join(f"- {f}" for f in campaign_facts(c)[:30])
    from ..briefs import full_brief
    prompt = (f"Brand/product: {product_name(c)}\nCampaign: {c.name}\nBrief:\n{full_brief(c, 8000)}\n\n"
              f"Verified product facts:\n{facts or '(none beyond the brief)'}\n\n"
              f"Write {n} different scripts, each in a different format (e.g. listicle, did-you-know, "
              f"problem-solution, myth-vs-fact).")
    try:
        if client is None:
            import anthropic
            client = anthropic.Anthropic()
        r = client.beta.messages.create(
            model=ai_rank.MODEL, max_tokens=16000, betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": AI_SCHEMA}},
            system=AI_SYSTEM, messages=[{"role": "user", "content": prompt}])
        usage = getattr(r, "usage", None)
        if usage is not None:
            record_cost(s, "ai_api", round((usage.input_tokens or 0) * ai_rank.USD_PER_INPUT_TOKEN
                                           + (usage.output_tokens or 0) * ai_rank.USD_PER_OUTPUT_TOKEN, 5),
                        "reel scripts", campaign_id=c.id)
        data = json.loads(next(b.text for b in r.content if b.type == "text"))
    except Exception as e:  # noqa: BLE001 - optional: templates take over
        audit(s, "reels", "ai_failed", level="warning", error=f"{type(e).__name__}: {str(e)[:200]}")
        return []
    out = []
    for sc in data.get("scripts", [])[:n]:
        slides = [Slide(x["text"].strip(), x.get("voice", "").strip(), x.get("kind", "body"))
                  for x in sc.get("slides", []) if x.get("text", "").strip()]
        if 3 <= len(slides) <= 8:
            out.append(ReelScript(re.sub(r"\W+", "_", sc.get("format", "ai").lower())[:24] or "ai", slides,
                                  {"source": "ai"}))
    return out


def make_scripts(s: Any, c: Any, n: int, seed: int = 0) -> list[ReelScript]:
    """n honest scripts: AI first when available, templates to fill up; dishonest ones are dropped."""
    cands = ai_scripts(s, c, n) if s is not None else []
    k = 0
    while len(cands) < n * 2 and k < n * 3:
        t = template_script(c, seed=seed + k)
        if t is None:
            break
        cands.append(t)
        k += 1
    known = (c.description or "") + " " + " ".join(campaign_facts(c))
    good = [x for x in cands if not honesty_issues(x, known)]
    return good[:n]
