# Work report — sessions 1–4 (2026-11-20 → 2026-11-22)

## Session 7 (scaling & optimisation)
Throughput: parallel production lanes (HEAVY_WORKERS), transcript reuse, ~40% faster render, transcription limited to
the brief's allowed footage window. Portfolio: campaign capacity grows with accounts; campaigns that don't pay are
retired automatically. Learning: hierarchical, log-space forecasts from our own results; realized $/post in scoring;
accounts allocated by expected $/post; concluded experiments set production defaults. Owner time: value-sorted,
capacity-aware to-do list, production backlog gate, stale post expiry, /zadania. Cost: Crayo only where ROI >= 3x;
age-based view-tracker cadence (~5-10x fewer credits). Ops: indexes + auto-migration, maintenance/pruning, watchdog,
off-site backups, parser canaries (in-app + daily GitHub Action).
Bugs found & fixed: Content Rewards sitemap index (discovery silently found 0), Vyro layout change (0 campaigns),
campaign metadata wiped every crawl, owner rule confirmation undone every crawl, SQLite write lock held during renders,
long jobs re-run in parallel after 30 min, deadline reminder spam, daily caps exceeded by scheduling, one bad inbox file
blocking the inbox, hundreds of failing Crayo calls on a bad key. 10-day whole-operation simulation in the test suite.
76 tests.

## Session 6 (account network)
- Account Factory: market model per platform x niche x language; recommendations with conservative month-1 ranges;
  account kits (names, bio, avatar, banner, 14-day plan); 3 ready-to-create accounts kept planned automatically.
- 'Wpisz dane': single page for every manual input (new accounts + checklists, weekly stats, marketplace results,
  payouts, subscriptions); 'Sieć kont': health score and warnings; weekly review; /siec, /konta_nowe.
- Fixes: Content Rewards geo-priced campaigns; niche-aware account matching; additive DB auto-migration;
  AKTUALIZUJ.bat; task summary on Overview. 42 tests.
- Market (Dec 2026, 112 active campaigns): gaming biggest (~$160k open) but crowded; music best balance; X weakest.

## Session 5 (launch prep)
- `START_TUTAJ.md` rewritten as the full step-by-step launch guide (prep before 10:00, launch, daily routine).
- `factory doctor` + "Pełna diagnostyka" button: Python, FFmpeg/libass, DB, disk, speech model, OpenCV, internet to
  every service, keys and accounts — Polish report.
- Per-campaign rules form (hashtags, @mentions, disclosure, min/max length, "I read the rules" = publish approval);
  saving re-captions and re-QCs unpublished clips.
- Windows hardening: background runner with auto-restart, UTF-8 mode, model pre-download during install,
  safe renames, URUCHOM / ZATRZYMAJ / DIAGNOSTYKA double-click files. 34 tests.

## Session 4
- **Setup page** (⚙ Konfiguracja): paste keys → saved to `.env`, applied live, tested; Telegram ID auto-detect;
  11 accounts editable; per-campaign source upload or link.
- **To-do page** (✅ Do zrobienia): download clip, copy platform-specific caption, mark posted / submitted, approvals.
- **Clips delivered to your phone** via Telegram (the video file itself + caption).
- **Per-platform captions** (X 280 chars, YouTube `#shorts` + title) that never drop required campaign tags.
- **Optional AI moment ranking** with Claude (Anthropic key on the setup page), spend-guarded and costed.
- **Windows one-click install** (`windows\INSTALUJ.bat`), desktop shortcut, opens setup when done.
- **Full rehearsal passed**: accounts → upload → automatic clips (QC 100) → 4 publish tasks with correct captions →
  posted → 24 h deadline set → submitted. 30 automated tests.
- Still unverified: Crayo, Telegram, Anthropic live calls (need your keys); the Windows installer on real Windows.

# Sessions 1–3

## Where things stand
- Code: https://github.com/jachovic/clipping-factory (`main`). 25 automated tests, run on every push by GitHub Actions.
- **Real money earned: $0.00.** Nothing has been published or submitted yet; that needs your accounts and keys.
- Campaign intelligence is live and real: **97 campaigns tracked** (Content Rewards + Vyro), **24 HIGH-priority**,
  all of them clipping campaigns your accounts can do.

## What was built
| Area | Status |
|---|---|
| Campaign discovery | **Live.** Content Rewards via public pages + its **sitemap (766 campaign pages, refetched only when changed)**; Vyro public board + platforms |
| Scoring 0–100 + profitability (4 scenarios) | **Live.** Accounts for min-payout thresholds, per-video caps, budget left, language, platforms, competition. **UGC/slideshow campaigns excluded** (we can't film them) |
| Campaign alerts | new / closed / rate changes / low budget |
| Clip production | Local engine **tested**: Whisper transcription → best-moment detection → 1080×1920 with hook + word-highlighted captions. Crayo AutoClip client ready (needs key; 2-clip test cap) |
| Quality control | **tested**: format, audio, caption sync, rights, required hashtags/disclosures, duplicates, rules learned from rejections |
| Accounts, publishing, submissions | built: assignment algorithm, posting caps, duplicate protection, submission deadlines (Clipster 24 h), Telegram confirmations |
| Money tracking | estimated / pending / approved / withdrawable / **paid** kept separate; cost per clip, per approved clip, per 1k eligible views; monthly subscriptions |
| Reports | daily, weekly (Mondays), monthly (1st) |
| Telegram control center | built, owner-only; needs your bot token |
| Dashboard | 21 sections, http://127.0.0.1:8080 |
| Running it | `factory run` (one process, any PC), **Windows installer with autostart**, docker-compose for a server |

## Bugs found and fixed this session
- The discover page shows only a sample of campaigns: coverage went from 34 to 97 via the sitemap, with more each cycle.
- Campaigns not on the sample page would have been wrongly marked "closed". Fixed.
- UGC campaigns ("film yourself") were ranked HIGH. They're now excluded.
- Vyro campaigns couldn't reach HIGH (no platform data). Platforms are now parsed.
- "Arabic Campaign"-style language markers were missed. Now detected.

## Not verified yet (needs your credentials)
Crayo API calls · Telegram live messages · Whop bounties · YouTube upload · the Windows installer (no Windows machine here).

## Current top opportunities (live data, 2026-11-21)
1. Mumford & Sons / Chris Stapleton Live Performance — $2.00 CPM, $12k budget left
2. SEGA – Stranger Than Heaven Act 2 Trailer — $2.00 CPM, $16k left
3. Zach Top at the 60th CMA Awards — $2.00 CPM, $1.5k left
4. Backyard Breaks — $2.00 CPM, $10.6k left
5. Kitsch x Nic Vans — $1.50 CPM, $39.7k left

## Session 8 — automatic publishing (official APIs)
- New panel **🤖 Auto-publikacja** with per-account connect buttons:
  - Google OAuth for YouTube; TikTok OAuth with PKCE; an Instagram token field.
  - OAuth state is one-time, and tokens are saved only to `.env`.
- Instagram Reels: container → resumable upload → status poll → publish → permalink. Long-lived tokens are refreshed daily (`token_refresh` job).
- TikTok Direct Post. Private-only results (pre-audit) are not counted as published.
- Accounts with `publish_method=api` get `publish_auto` jobs (heavy lane). Any API failure falls back to the manual Telegram flow, so no clip is lost.
- Tests: mocked Instagram and TikTok flows, OAuth state rejection and reuse, fallback to manual. 84 passed, 2 skipped.
- Not verified live: needs your Meta, Google and TikTok developer apps.
- Free statistics: posts on connected accounts are read from the platform APIs instead of paid Crayo tracker lookups:
  - YouTube videos.list; Instagram media insights, with hand-posted reels matched by permalink; TikTok video.query.
  - This also works with no Crayo key.
- Daily `account_sync` job: followers and 7-day views for connected accounts, so those accounts drop off the weekly hand-copy list.
- TikTok OAuth scopes extended (user.info.stats, video.list). Accounts connected earlier must reconnect to get TikTok stats.
- Duplicate-post guard: posts on auto-publishing accounts are hidden from the owner's to-do and /zadania until the API fails and the clip is handed over.
- YouTube quota guard: by default ~6 API uploads/day for all channels together (`YOUTUBE_API_UPLOADS_PER_DAY`). Uploads over the limit go to the owner instead of failing.
- Quota system (legitimate only):
  - YouTube quota counted per Pacific day, which is how Google resets it.
  - Scarce API slots go to the highest-value posts; the rest are handed over early.
  - The Instagram `content_publishing_limit` is checked before each upload.
  - Dashboard limit status plus a pre-filled Google quota-increase request.
  - Multi-project quota evasion was deliberately not built: it is against YouTube API policies.
- Less owner work:
  - Pasting a bare post link (or share text) to the Telegram bot records it. It is matched by platform and @handle; when several clips fit, the bot asks instead of guessing.
  - The `detect_posts` job (every 30 min) finds hand-posted clips on API-connected accounts by caption and records them. Nothing needs pasting.
- Telegram pairing: send the 6-digit code from the dashboard to the bot to become its owner. No ID lookup needed; the code rotates after 10 wrong guesses.
- One-tap **✅ Zgłoszone** Telegram button on link confirmations, submission tasks and deadline reminders. Only the owner's taps count.

## Session 9 — revenue optimisation
- Audience-time publishing:
  - Auto-publishing accounts post in their audience's local prime time (`AUDIENCE_POST_WINDOW`, default 11–23; en → New York, account geography overrides).
  - Manual accounts keep the owner's 9–23 window.
- Learned best hours: per platform and audience time zone, views relative to each account's own median, in 3-hour buckets.
  - The better half of the buckets is preferred once there are 40+ posts. 20% of slots keep exploring other hours.
- Night-time Telegram messages are delivered silently.
- Budget runway: remaining budget is recorded on every crawl, and the burn rate gives days until the budget runs out.
  - Expected value per post and campaign scores are multiplied by the share of a new post's views that will still be paid (view half-life 2.5 days).
  - Campaigns about to run dry stop attracting production.
- Double down on winners: sources whose clips get >= 2x their accounts' usual views (median, posts >= 48 h old) get up to 3 more 2-clip rounds while the campaign still pays.
  - Rounds run on the local engine. Moments already clipped from a source are excluded, so follow-up rounds never duplicate.
- Mass scale (multi-worker / multi-machine on PostgreSQL):
  - Jobs are claimed with `FOR UPDATE SKIP LOCKED`.
  - Workers are registered with a 30 s heartbeat (`worker_beats`); jobs of dead workers are requeued in about 3 min.
  - One elected scheduler leader; `factory worker --procs N` process pool; `FACTORY_SCHEDULER=0` for pure job runners.
  - Small per-process DB pools; compose sets `max_connections=500` and `HEAVY_PROCS`.
  - Fleet view in the dashboard (Automation) and `/status`; `factory selftest` deployment check.
  - The backlog limit scales with network capacity.
  - Measured: 100 worker processes, 3000 jobs in 8.6 s (~350 jobs/s), each exactly once, all 100 workers used.
- Real Postgres bug fixed: `clips.content_hash` was VARCHAR(64) but fingerprints are 128+ chars, so the first render on a Postgres server would have failed. The column is widened, with an automatic migration for existing databases.
- The full suite passes on PostgreSQL (115 passed), and CI now runs it on Postgres too. See SKALOWANIE.md.

## Session 10 — own clip engine (ClipForge v2)
Research (BADANIE_RYNKU.md) settled the question: paid clipping campaigns (CPM ~$1–1.5, about $7.90 per approved
clip) pay 10–30× more per view than our own Shorts/TikTok farm (RPM $0.03–0.10). YouTube also demonetises
mass-produced AI content. So the investment goes into clip quality (retention → views → campaign payouts).
A "campaign reels" (slideshow/UGC) module comes next.

New package `factory/engine/`:
- `cuts.py`: jump-cut planner from Whisper word timestamps (pauses > 0.35 s and filler sounds removed; relaxes
  itself to respect the campaign minimum duration; at most 40 shots).
- `framing.py`: per-shot face tracking (Haar), hold-steady smoothing, punch-in 1.12× on alternate shots. Two
  speakers or no face → safe blurred fit.
- `captions.py`: animated 1–3 word groups (pop-in), active word highlight + scale, emphasis colour for
  numbers/money/charged words, hook title with fade, ASS progress bar (animated `\clip`).
- `render.py`: single FFmpeg filter_complex pass (split/trim/atrim/concat + framing + blur fit + ASS + loudnorm).
  Returns edit facts stored in `clip.moment_breakdown["edit"]`.

Integration:
- `production.choose_engine()`:
  - `CLIP_ENGINE` override first;
  - then the concluded test (`pref_engine`);
  - then a 50/50 split while the "engine" experiment runs;
  - otherwise ClipForge.
- Any ClipForge exception falls back to the v1 render, and an audit entry is written.
- `growth.ENGINE_EXPERIMENT` is seeded on new installs and by the next growth review on existing ones.

Tests: `tests/test_engine.py` (9 tests: cuts, min duration, retiming, captions, framing incl. 2-person fallback,
full render, routing, produce + fallback).

### Session 10b — ClipForge refinements
- **Virtual camera operator** (`framing.py` rewritten):
  - one FFmpeg pass samples the window at 2 fps (`CLIP_FACE_FPS`);
  - per-shot face tracks are median-filtered and use a 4% dead zone;
  - the crop pans smoothly within a shot via a piecewise-linear `crop x` expression (`x_expr`);
  - vertical placement keeps the face ~38% from the top on punch-ins.
  - Verified on a real face photo moving across a 1080p frame: the crop stays centred while the face pans.
- **Cuts land in silence:** `snap_to_quiet` moves every cut to the quietest 10 ms within ±0.12 s, using a 16 kHz
  RMS envelope, so imprecise Whisper timestamps don't clip syllables. Caption retiming now assigns words by
  overlap, so a nudged cut never drops a caption.
- **Hook title:** balanced 1–3 lines, with smaller font and an ellipsis for very long hooks (never wider than the
  screen).
- **Growth analysis:**
  - edit facts now include `words_per_s` and `pans`;
  - new dimensions `pace` and `cut_share`;
  - the duration dimension uses the real edited length.
  - The dashboard clip table has an "Edit" column (shots, seconds cut, framing).
- **Speed:** the same 24 s face clip renders in 7.9–8.7 s with ClipForge vs 10.6 s with v1 (CPU, preset medium).
- 13 engine tests; full suite 128 passed.

## Session 11 — brand reels module (`factory/reels/`)
Opens the campaign types the factory previously skipped:
- `slideshows` and `ugc-faceless` → reels module;
- `logo` → ClipForge logo overlay.

In the live DB that is 4 slideshow, 11 faceless and 2 logo campaigns. Faceless/slideshow pays about the same
CPM as clipping (BADANIE_RYNKU.md).

### Script (`script.py`)
- `facts_from_brief` keeps product sentences and drops creator instructions (post/tag/pay/"Make…"/"Show…").
- Owner facts come from `data/inbox/<id>/FAKTY.txt` and come first.
- `template_script` has three formats: listicle, did_you_know, problem_solution.
- `ai_scripts` uses Claude (optional, same spend guard as AI ranking). It may only use brief + facts.
- `honesty_issues` blocks:
  - first-person experience claims (fake testimonials);
  - hype or guarantees;
  - any number not present in the brief or facts.

### Voice (`voice.py`)
- Piper TTS, offline. The default voice is `en_US-joe-medium` (CC0 dataset), auto-downloaded once.
- `SAFE_VOICES` lists only commercially usable voices. Many popular Piper voices are NC-licensed.
- `REELS_VOICE=0` disables the voice, and `PIPER_VOICE` overrides it.
- Note: the piper-tts package is GPL-3.0. That is fine for private use; distributing the factory would trigger GPL
  terms.

### Render (`render.py`)
- One FFmpeg pass per reel:
  - per-slide backgrounds from brand images or b-roll, with alternating slow pans (no zoompan jitter; still images
    never trip the freeze check);
  - slide durations follow the voice (or reading time);
  - the CTA is held to reach the campaign minimum duration;
  - karaoke text (`\kf`) and the brand handle on the CTA;
  - progress bar and logo;
  - the campaign sound is mixed under the voice.
- Also writes one PNG per slide for photo-carousel posts.

### Integration
- `SourceAsset.kind` (video/image/sound; additive migration).
- `h_inbox`:
  - routes images and b-roll of reel campaigns to the `produce_reel` job (heavy lane), one batch per drop;
  - `logo.*` stays in place as an overlay;
  - mixed campaigns still clip their videos.
- `pipeline.produce_reels` → shared `qc_and_plan` (also used by clip production). `#ad` is always appended to
  brand reels.
- QC is reel-aware:
  - per-slide text events;
  - 3–9 slides;
  - **mandatory `reel_honest_script`** (re-checks the rendered script);
  - clip-only checks (moment score, sentence ends) are skipped.
- `campaigns.reel_mode` (reels/mixed/'').
- `PRODUCIBLE_TYPES` now includes `slideshows`, `ugc-faceless` and `logo`. Reel campaigns get difficulty 7.
- ClipForge `style["logo"]`: logo campaigns always render with ClipForge.
- Dashboard:
  - uploads accept images, audio and logo;
  - a "Fakty o produkcie" form writes FAKTY.txt and queues reels.
- The Telegram publish task links the PNG carousel.

### Tests
`tests/test_reels.py` has 11 tests:
- fact extraction and honesty;
- owner facts;
- reel mode;
- render with sound/logo/carousel, audio level and no-freeze;
- voice (local, when the model is present);
- inbox routing;
- end-to-end produce→QC approved with `#ad`;
- QC rejection of a dishonest script;
- ClipForge logo.

Full suite: 139 passed (SQLite); reels/engine/scale also pass on PostgreSQL.

## Session 12 — full campaign briefs (`factory/briefs.py`)
### What we found
- Content Rewards' public description really is ~290 characters.
- The brand guidelines live in a separate flight-data text row (`"guidelines": "$a9"` → row `a9:T<hex bytes>,…`).
  They are public, up to several KB, for example the PlasticAi brief at 3.8k characters.
- The structured requirement and rule flags were never parsed.
- Reference docs and some rules are shown only to logged-in creators (`lockedReferences`). We do not log in.

### Parser (content_rewards)
- `resolve_text`: UTF-8 byte-exact text-row resolution.
- `Campaign.guidelines` is a new column with an additive migration.
- `normalize_requirements` covers:
  - face_on_camera, logo_required, link_in_bio(+url), draft_caption_required;
  - must_use_sound, keep_original_audio, no_reposts, oauth_required(+platforms), no_explicit, clear_speech.
- `product_links` finds App Store / Google Play links.
- Also parsed: `org_logo` (skips `$undefined`) and `locked_references`.

### briefs.py
- `full_brief`: description + guidelines + the owner-pasted `BRIEF.txt` + official store listings.
- `store_listing`: Apple's public iTunes Lookup API, or the Google Play page meta description.
- `ensure_logo`: when a logo is required, uses the brand's marketplace logo unless the owner uploaded `logo.png`.
- `requirement_tasks`: Polish owner tasks, sent with the selection notification.
- `needs_owner_publishing`: when the official sound is mandatory, publishing is manual because the sound can only be
  added in the app.
- `refresh_briefs`: new `briefs` job every 6 h, plus right after a campaign is selected; 25 per cycle; 3-day
  freshness.

### Effects elsewhere
- `extract_rules` is section-aware:
  - "Always include/must/required" lines win;
  - optional, example and caption-template sections are ignored;
  - the video length needs a range of at least 5 s, so "0 to 2s HOOK" is skipped.
- `prefill_rules` follows the fuller brief while a field still holds our previous suggestion, and never overwrites
  owner edits.
- `producible` is False for face-on-camera campaigns.
- QC adds a mandatory `brand_logo` check when a logo is required.
- Reel facts come from guideline sections about the product (headings like THE APP IN ONE LINE / FEATURES), the
  store description (subscription legalese removed) and the owner brief. Quotes and testimonials are never facts.
- AI ranking and AI reel prompts use the full brief.
- Dashboard:
  - requirement badges;
  - collapsible guidelines;
  - a "Brief po zalogowaniu" box (`/brief/{id}`) that re-runs rules and queues reels.

### Live check (12 real campaigns)
Read in 8 s with 0 failures:
- guidelines up to 2.8k characters;
- requirements such as SEGA's logo, DreamyShorts' link in bio, and OAuth;
- the owner task lists.

Store listings and brand-logo downloads could not be checked from this cloud container (hosts not allowlisted).
They are covered by mocked tests and work on the owner's PC.

### Tests
- `tests/test_briefs.py`: 8 tests.
- QC logo test in `tests/test_reels.py`.
- conftest now clears the inbox between tests.
- Full suite: 148 passed.

## Session 13: ClipForge for sources without speech (music, performances, gameplay)

### Why
The active base has 21 Music, 9 Gaming and 2 Sound campaigns. Sentence-based moment detection fails on them:
whisper hallucinates lyrics, and jump cuts chop the song.

### `factory/engine/music.py`
- `analyze`: one streamed ffmpeg pass at 11 kHz. Produces RMS, full-band spectral flux and low-band (<200 Hz)
  flux. A 60 s track takes ~0.5 s.
- `beats` (reworked in 13b after testing on real songs, see below):
  - onset envelope = spectral flux in 40 mel bands (dB), like hearing; linear FFT bins are ~90% treble;
  - tempo: autocorrelation + harmonics (2x/3x/4x period) × a log-normal preference around 120 BPM (0.6 octave),
    estimated from ±60 s of context (a concert or stream can change songs) and refined ±6% per window;
  - phase: dynamic-programming tracker (Ellis 2007, tightness 100) on the raw envelope; the bass band gets extra
    weight only when it pulses at the tempo (four-on-the-floor), not when it walks or syncopates;
  - onset-lag correction (flux peaks ~0.7 window before the audible hit).
- `score_windows`: music = body + hook + 1.2·drop + 0.4·busy; action weights busy and loud.
- `snap_to_beats`: starts one beat before the drop (pickup), ends on a bar line.
- `detect`: builds Moments with mode, bpm and beats. Lyrics are kept only when mean word confidence is ≥ 0.6.
  The title comes from the campaign name.
- `source_mode`: music/action/speech from the campaign category or name and words per minute.
  - Override per campaign with `raw.source_mode` (dashboard select next to the rules form).
  - Global override with `CLIP_SOURCE_MODE`.
- `bar_shots`: contiguous shots every 2 bars, or every 3 s for action.

### Integration
- `produce_local` routes music and action sources to `music.detect`:
  - length is 10–45 s within the campaign limits;
  - clips are always rendered by ClipForge and stay out of the engine A/B test.
- `render_v2` in music/action mode:
  - bar shots are video-only concat;
  - audio is one continuous take with a 0.4 s fade-out;
  - no jump cuts;
  - edit facts include mode and bpm.
- QC:
  - `captions_present`, `starts_clean` and `ends_on_sentence` are skipped for non-speech clips;
  - new `cut_on_beat` check (music).

### Tests
- `tests/test_music.py`: 5 tests on a synthetic 60 s track with a drop at 30–50 s:
  - tempo and phase;
  - drop found and snapped to bars;
  - source mode;
  - continuous-audio render;
  - end-to-end produce plus QC.
- Dashboard test covers the source-mode select.
- Full suite: 153 passed.

## Session 13b: test on real songs

Four Creative Commons tracks from librosa's example data (fetched from raw.githubusercontent.com):
- Lena Orsa, Pistachio Ice Cream Ragtime (CC BY-NC);
- Karissa Hobbs, Let's Go Fishin' (CC BY);
- Kevin MacLeod, Vibe Ace (CC BY);
- Admiral Bob, Choice, drum+bass stems (CC BY-NC).

Reference: librosa 0.11 `beat_track`. Metric: F-measure (±70 ms) per 30 s window (stride 10 s), like production.

| Track | librosa BPM | v1 (13) | 13b BPM | 13b F mean / min |
|---|---|---|---|---|
| Ragtime | 143.6 | 144.1, F 0.88 | 144.9 | 1.00 / 1.00 |
| Folk (Karissa) | 117.5 | 88.7, F 0.26 | 117.7 | 0.61 / 0.33 |
| Jazz (Vibe Ace) | 129.2 | 86.6, F 0.34 | 131.4 | 1.00 / 1.00 |
| Drum & bass (Choice) | 136.0 | 90.5, F 0.36 | 135.6 | 0.98 / 0.98 |

Findings:
- v1 picked the dotted 2/3 period on 3 of 4 real tracks. The harmonic sum + tempo prior fixed it: 100% of windows
  are within 4% of librosa's tempo.
- A fixed beat grid drifted off live playing. The DP tracker follows it.
- Our DP on librosa's envelope matches librosa at 96% on the folk track, so the remaining folk gap is the onset
  envelope (strummed guitar, no drum), not the tracker. Our beats there sit on strong onsets of our own envelope,
  so it is a quarter-beat disagreement, not noise.
- There is a constant −28 ms offset against librosa (time convention: librosa centres frames). On the synthetic
  track with known kick times the error is ≤ 18 ms.
- Full path on the four songs:
  - detection takes 0.1–0.5 s per song;
  - clips are 20–21 s, on bar lines, with nothing cut from the audio;
  - render takes 8–15 s.

New regression tests:
- a synthetic tresillo kick (3+3+2) with backbeat at 128 BPM: the old tracker said 85.6 BPM, the new one says 128.5;
- a long set with a 100 BPM song followed by a 140 BPM song: each window gets its own song's tempo.

## Session 14: ClipForge for streams and gameplay

### Why
About 30 active campaigns are gaming or streamer campaigns, and nearly all of them are streams with a webcam
overlay. Examples: Dylan Page's GTA VI marathon, Lacy/Clix GTA, the CORE Fortnite streams, IShowSpeed, KreekCraft,
Emiru. Speech framing crops onto the face and loses the game. Blurred fit keeps the streamer tiny. The format that
performs on TikTok/Shorts is facecam on top, gameplay below.

### `factory/engine/gaming.py`
- `find_facecam`:
  - samples ~1 fps (≤ 60 s) at 640 px and runs OpenCV Haar faces;
  - a facecam is a small face (< 20% of frame width) that stays put (≥ 40% of samples within 6% of the median);
  - box sides are the most persistent straight edges near the face. Of the near-best lines the outermost wins,
    because a webcam's static background has edges too. A corner cam uses the frame border, and otherwise a
    default margin applies;
  - guard: the area outside the box must keep changing (mean per-pixel temporal std ≥ 6 grey levels). A podcast
    wide shot or a static room scored 0.7, the synthetic stream 19.6.
- `split_geometry`:
  - the top panel keeps the cam's aspect (520–860 px high) with a 3% inset that drops the overlay frame;
  - the gameplay crop fills the rest and moves off the cam when it would show it twice.
- `split_filter`: the FFmpeg chain (split → crop+scale ×2 → vstack). Punch-ins apply to the gameplay panel.
- `requires_streamer`: briefs like "Clips must show Dylan", "include KreekCraft's overlay" or "facecam". Matches
  2 live campaigns and no false hits on CTA/logo/hashtag rules.

### Integration
- `render_v2`:
  - with `layout` not off and a 16:9 source, it looks for a facecam and uses mode `split`;
  - the hook moves to the seam (`hook_margin_v`);
  - edit facts gain `layout` and `facecam`.
- `produce_local`:
  - layout is `auto` only for gaming/streamer categories or briefs that require the streamer
    (`CLIP_LAYOUT=always|off`);
  - those clips always go through ClipForge.
- `source_mode`: the campaign category decides first.
  - Gaming/streamer categories → speech, or action if wpm < 40.
  - The music hints lost "live", "audio" and "performance". They had sent the Dylan Page GTA marathon, Gattouz GTA,
    CoinPoker and a lifestyle campaign to music mode.
- QC: `streamer_visible` (penalty 15, advisory) when the brief requires the streamer and the clip only shows them
  small.
- Action-mode moments are clamped to the source length (short sources).
- Dashboard "Edit" column shows `facecam+gra` and the music/action mode with BPM.

### Verification
- Synthetic stream: Game-of-Life gameplay 1920×1080 with a real face photo in a framed bottom-left box. Found all
  4 borders. Box (0.0203, 0.6944, 0.2, 0.2667) vs truth (0.0208, 0.6963, 0.2, 0.2667). Detection takes ~2.6 s.
- Rendered frames checked: clean cam panel, hook on the seam, captions over the gameplay.
- Not tested on a real Twitch/YouTube VOD: those hosts are not reachable from this container.

### Tests
- `tests/test_gaming.py`: 8 tests. The Haar detector is monkeypatched so no face image is stored in the repo.
  They cover:
  - box accuracy;
  - rejects for no, wandering and big faces;
  - geometry;
  - the split render and layout off;
  - category-first source mode;
  - requires_streamer;
  - QC;
  - end-to-end produce for GTA vs podcast.
- Full suite: 163 passed.

