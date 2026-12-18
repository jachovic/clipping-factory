"""Moments from sources where speech is not the point: music videos, live performances, gameplay, trailers.

- source_mode(): speech | music | action (from the campaign category/brief and how much is actually said)
- analyze(): loudness + onset strength (spectral flux) over the whole source, computed in chunks (a 2 h concert
  never needs more than a few MB)
- beats(): local tempo (autocorrelation of onset strength, 70-180 BPM) and a beat grid
- detect(): windows that hit hard in the first 2 s ("hook in 2s", "biggest move on the drop"), stay loud and busy,
  start on a beat just before the drop and end on a bar line. Nothing inside a moment is cut away: music keeps
  its rhythm; ClipForge only changes shots on bar lines.
"""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from typing import Any

SR = 11025
HOP = 256                   # ~23 ms per frame
WIN = 1024
FPS = SR / HOP
# frame times are window starts; flux peaks when a hit is ~3/4 into the Hann window, so the audible onset
# lands this much after the frame time
ONSET_LAG = 0.7 * WIN / SR
TEMPO_CENTER, TEMPO_SPREAD = 120.0, 0.6     # preferred tempo (BPM) and spread in octaves
PHASE_LOW_WEIGHT = 2.0
DP_TIGHTNESS = 100.0
MEL_BANDS, MEL_FMAX, MEL_FLOOR = 40, 5000.0, 1e-3
# strong music words only: "live", "audio" or "performance" also describe streams, podcasts and lifestyle clips
MUSIC_HINTS = re.compile(r"\b(music|song|single|album|mv|music video|concert|tour|dance|choreo|lyrics?|dj|remix|"
                         r"sound campaign|official (?:audio|sound)|festival)\b", re.I)
MUSIC_CATEGORIES = re.compile(r"\b(music|sound campaign|sounds?)\b", re.I)
ACTION_HINTS = re.compile(r"\b(gaming|gameplay|game|gta|trailer|esports|fps|match|highlights?|race|f1|sports?)\b",
                          re.I)


@dataclass
class Analysis:
    start: float            # source seconds of frame 0
    rms: Any                # numpy arrays, one value per frame
    onset: Any              # spectral flux, all frequencies (how busy)
    low: Any = None         # spectral flux below ~200 Hz (kick/bass: where the beat is felt)

    def t2i(self, t: float) -> int:
        return max(0, min(len(self.rms) - 1, int((t - self.start) * FPS)))

    def i2t(self, i: int) -> float:
        return self.start + i / FPS


def source_mode(campaign: Any, words: list[dict[str, Any]], duration: float) -> str:
    """'music' for music/performance campaigns, 'action' for gameplay/trailers with little talking, else 'speech'.
    The campaign's category decides first; description words only matter for generic categories."""
    from .gaming import GAME_CATEGORIES
    category = (getattr(campaign, "category", "") or "") if campaign else ""
    text = " ".join(str(x or "") for x in (category, getattr(campaign, "name", ""),
                                            (getattr(campaign, "description", "") or "")[:400])) if campaign else ""
    wpm = len(words) / max(duration / 60, 0.1) if duration else 0
    if MUSIC_CATEGORIES.search(category):
        return "music"
    if GAME_CATEGORIES.search(category):
        # streams and gameplay (even "add this song to GTA clips": the source itself is gameplay; the official
        # sound is added on the platform by the owner)
        return "speech" if wpm >= 40 else "action"
    if MUSIC_HINTS.search(text) and not re.search(r"\b(podcast|interview|talk|stream(er)?)\b", text, re.I):
        return "music"
    if wpm < 40 and (ACTION_HINTS.search(text) or not campaign):
        return "action"
    if wpm < 25:
        return "action"            # almost nothing said: speech moments would be meaningless
    return "speech"


def _mel_bank(n: int = 40, fmin: float = 30.0, fmax: float = 5000.0) -> tuple[Any, Any]:
    """Triangular mel filterbank (n x WIN/2+1) and band centre frequencies. Linear FFT bins are ~90% treble, so an
    onset measured on them is dominated by hi-hats and noise; mel bands weight the spectrum like hearing does."""
    import numpy as np
    mel = lambda f: 2595 * np.log10(1 + f / 700)            # noqa: E731
    imel = lambda m: 700 * (10 ** (m / 2595) - 1)           # noqa: E731
    edges = imel(np.linspace(mel(fmin), mel(fmax), n + 2))
    freqs = np.fft.rfftfreq(WIN, 1 / SR)
    bank = np.zeros((n, len(freqs)), dtype=np.float32)
    for i in range(n):
        lo, c, hi = edges[i], edges[i + 1], edges[i + 2]
        up = (freqs - lo) / max(c - lo, 1e-9)
        down = (hi - freqs) / max(hi - c, 1e-9)
        bank[i] = np.maximum(0, np.minimum(up, down))
        if not bank[i].any():                               # narrow low bands: take the nearest bin
            bank[i, int(np.argmin(np.abs(freqs - c)))] = 1.0
    return bank, edges[1:-1]


def analyze(path: str, start: float = 0.0, end: float | None = None, chunk_s: float = 120.0) -> Analysis | None:
    import numpy as np
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{start:.3f}"] + (["-to", f"{end:.3f}"] if end else []) + \
          ["-i", path, "-vn", "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    win = np.hanning(WIN).astype(np.float32)
    rms_parts, flux_parts, low_parts = [], [], []
    mel, centers = _mel_bank(MEL_BANDS, 30.0, MEL_FMAX)
    low_bands = max(2, int((centers < 200).sum()))
    prev_spec = None
    carry = np.zeros(0, dtype=np.float32)
    step = int(chunk_s * SR) * 2
    assert proc.stdout is not None
    while True:
        buf = proc.stdout.read(step)
        if not buf:
            break
        x = np.concatenate([carry, np.frombuffer(buf[: len(buf) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768])
        n = (len(x) - WIN) // HOP + 1
        if n <= 0:
            carry = x
            continue
        idx = np.arange(WIN)[None, :] + HOP * np.arange(n)[:, None]
        frames = x[idx]
        rms_parts.append(np.sqrt((frames ** 2).mean(axis=1)))
        power = np.abs(np.fft.rfft(frames * win, axis=1)) ** 2
        spec = 10 * np.log10(power @ mel.T + MEL_FLOOR)         # dB in mel bands: what the ear hears as a hit
        first = prev_spec if prev_spec is not None else spec[:1]
        diff = np.diff(np.vstack([first, spec]), axis=0)
        pos = np.maximum(diff, 0)
        flux_parts.append(pos.mean(axis=1))
        low_parts.append(pos[:, :low_bands].mean(axis=1))
        prev_spec = spec[-1:]
        carry = x[n * HOP:]
    proc.wait()
    if not rms_parts:
        return None
    return Analysis(start, np.concatenate(rms_parts), np.concatenate(flux_parts), np.concatenate(low_parts))


def _smooth(a: Any, frames: int) -> Any:
    import numpy as np
    k = max(1, int(frames))
    return np.convolve(a, np.ones(k) / k, mode="same")


def _autocorr(o: Any) -> Any:
    import numpy as np
    n = len(o)
    f = np.fft.rfft(o, 2 * n)
    ac = np.fft.irfft(f * np.conj(f))[:n]
    return ac / ac[0] if ac[0] > 0 else ac


def _pulse(a: Any) -> Any:
    import numpy as np
    a = a.astype(np.float64)
    return np.maximum(a - _smooth(a, FPS * 1.0), 0)          # keep the pulse, drop slow loudness changes


def context_lag(an: Analysis, i0: int, i1: int) -> int:
    """Tempo around a window (±60 s): songs rarely change tempo, and a 30 s window alone is easily fooled by a
    break; a bounded context still lets a concert or stream move from song to song."""
    ctx = int(FPS * 60)
    seg = an.onset[max(0, i0 - ctx):i1 + ctx]
    return _tempo_lag(_pulse(seg))[0] if len(seg) >= FPS * 8 else 0


def _tempo_lag(o: Any, near: int = 0) -> tuple[int, float, Any]:
    """Beat period in frames from an onset envelope: autocorrelation + harmonics (a true beat also repeats at 2x,
    3x, 4x its period; a syncopated 'dotted' period does not) + a log-normal preference around 120 BPM.
    Tuned on real CC-licensed tracks (ragtime, jazz, drum & bass, pop) against librosa's tracker."""
    import numpy as np
    ac = _autocorr(o)
    if ac[0] <= 0:
        return 0, 0.0, ac
    lo, hi = int(FPS * 60 / 200), int(FPS * 60 / 60)
    if near:                                    # refine around the whole-track tempo (±6%)
        lo, hi = max(lo, int(near * 0.94)), min(hi, int(near * 1.06) + 1)
    if hi >= len(ac) or lo >= hi:
        return 0, 0.0, ac
    lags = np.arange(lo, hi)
    sc = ac[lags].copy()
    for mult in (2, 3, 4):
        idx = lags * mult
        ok = idx < len(ac)
        sc[ok] += ac[idx[ok]] / mult
    sc *= np.exp(-0.5 * (np.log2(60 * FPS / lags / TEMPO_CENTER) / TEMPO_SPREAD) ** 2)
    lag = int(lags[int(np.argmax(sc))])
    return lag, float(ac[lag]), ac


def _dp_beats(o: Any, period: float, tightness: float = DP_TIGHTNESS) -> list[int]:
    """Dynamic-programming beat tracker (Ellis 2007): beats sit on strong onsets AND keep roughly the period,
    so the grid follows a live player who drifts a little instead of sliding off the music."""
    import numpy as np
    n = len(o)
    # local score: onsets blurred by a narrow Gaussian (~period/32), so a hit one frame early or late still counts
    g = np.arange(-int(period), int(period) + 1)
    o = np.convolve(o, np.exp(-0.5 * (g * 32.0 / period) ** 2), mode="same")
    lo, hi = max(1, int(round(period / 2))), int(round(period * 2))
    offs = np.arange(lo, hi + 1)
    penalty = -tightness * np.log(offs / period) ** 2
    score = o.astype(np.float64).copy()
    back = np.full(n, -1)
    for i in range(lo, n):
        prev = i - offs
        ok = prev >= 0
        cand = score[prev[ok]] + penalty[ok]
        j = int(np.argmax(cand))
        if cand[j] > 0:
            score[i] = o[i] + cand[j]
            back[i] = prev[ok][j]
    # end on the best-scoring frame within the last period, then walk back
    tail = max(0, n - int(round(period)))
    i = tail + int(np.argmax(score[tail:]))
    out = []
    while i >= 0:
        out.append(i)
        i = int(back[i])
    return out[::-1]


def beats(an: Analysis, t0: float, t1: float) -> tuple[float, list[float]]:
    """(bpm, beat times) inside [t0, t1]; bpm 0 when there is no steady pulse."""
    import numpy as np
    i0, i1 = an.t2i(t0), an.t2i(t1)
    full = an.onset[i0:i1].astype(np.float64)
    if len(full) < FPS * 4:
        return 0.0, []
    full = _pulse(full)
    lag, strength, ac = _tempo_lag(full, near=context_lag(an, i0, i1))
    if not lag or strength < 0.12:
        return 0.0, []
    # sub-frame period: parabolic interpolation around the autocorrelation peak (23 ms frames are too coarse:
    # a 0.5-frame error drifts the grid by ~0.4 s over a 20 s clip)
    lagf = float(lag)
    if 1 <= lag < len(ac) - 1:
        a_, b_, c_ = ac[lag - 1], ac[lag], ac[lag + 1]
        den = a_ - 2 * b_ + c_
        if den < 0:
            lagf = lag + 0.5 * (a_ - c_) / den
    # phase: DP on the raw envelope (detrending + clipping helps the tempo estimate but loses the onsets' shape).
    # The felt beat sits on kick/bass, so low-frequency onsets get extra weight (a hi-hat on the off-beat must not win)
    raw = an.onset[i0:i1].astype(np.float64)
    low = an.low[i0:i1].astype(np.float64) if an.low is not None else np.zeros_like(raw)
    # ... but only when the low band really pulses at this tempo (four-on-the-floor pop/EDM). In folk/jazz the bass
    # walks or syncopates, and weighting it would pull the grid off the beat people clap to.
    low_ac = _autocorr(_pulse(low))
    pulse = float(low_ac[max(1, lag - 1):lag + 2].max()) if len(low_ac) > lag + 1 else 0.0
    w = PHASE_LOW_WEIGHT * min(1.0, max(0.0, (pulse - 0.25) / 0.25))
    o = raw / (raw.mean() or 1.0) + w * low / (low.mean() or 1.0)
    frames = _dp_beats(o / (o.std() or 1.0), lagf)
    times = [an.i2t(i0 + int(f)) + ONSET_LAG for f in frames]
    return float(round(60 * FPS / lagf, 1)), [float(round(t, 3)) for t in times if t0 <= t <= t1]


def _z(a: Any) -> Any:
    sd = float(a.std()) or 1.0
    return (a - a.mean()) / sd


def score_windows(an: Analysis, mode: str, length: float, step: float = 0.5) -> list[tuple[float, float, dict]]:
    """[(score, start, breakdown)] for every window of `length` seconds."""
    import numpy as np
    loud = _z(np.log(_smooth(an.rms, FPS * 0.5) + 1e-4))
    busy = _z(_smooth(an.onset, FPS * 1.0))
    n = len(loud)
    L, s2, s3 = int(length * FPS), int(2 * FPS), int(3 * FPS)
    cs_loud = np.concatenate([[0], np.cumsum(loud)])
    cs_busy = np.concatenate([[0], np.cumsum(busy)])

    def mean(cs: Any, a: int, b: int) -> float:
        a, b = max(0, a), min(n, b)
        return float((cs[b] - cs[a]) / (b - a)) if b > a else 0.0
    out = []
    for i in range(0, max(1, n - L), max(1, int(step * FPS))):
        body, busy_m = mean(cs_loud, i, i + L), mean(cs_busy, i, i + L)
        hook = mean(cs_loud, i, i + s2)
        drop = max(0.0, hook - mean(cs_loud, i - s3, i))
        if mode == "music":
            sc = 1.0 * body + 1.0 * hook + 1.2 * drop + 0.4 * busy_m
        else:   # action: loud AND busy (explosions, crowd, fast audio events), hook still matters
            sc = 0.8 * body + 1.0 * busy_m + 0.8 * hook + 0.6 * drop
        out.append((sc, an.i2t(i), {"body": round(body, 2), "hook": round(hook, 2), "drop": round(drop, 2),
                                    "busy": round(busy_m, 2)}))
    return out


def snap_to_beats(t0: float, t1: float, grid: list[float], min_len: float, max_len: float, lead_beats: int = 1
                  ) -> tuple[float, float]:
    """Start one beat before the first beat at/after t0 (a pickup into the drop); end on a bar line (4 beats)."""
    if len(grid) < 8:
        return t0, t1
    k = next((j for j, b in enumerate(grid) if b >= t0 - 0.05), 0)
    k = max(0, k - lead_beats)
    start = grid[k]
    best = None
    for j in range(k + 4, len(grid), 4):           # bar lines after the start
        dur = grid[j] - start
        if dur > max_len:
            break
        if dur >= min_len:
            best = grid[j]
            if dur >= (t1 - t0) - 0.5:
                break
    return start, (best if best is not None else t1)


def detect(path: str, campaign: Any, words: list[dict[str, Any]], mode: str, n: int, min_len: float, max_len: float,
           exclude: list[tuple[float, float]] | None = None, analysis: Analysis | None = None) -> list[Any]:
    """Best non-overlapping moments for music/action sources, as production.Moment objects."""
    from ..production import Moment
    an = analysis or analyze(path)
    if an is None or len(an.rms) < FPS * min_len:
        return []
    target = min(max_len, max(min_len, 20.0 if mode == "music" else 18.0), len(an.rms) / FPS - 0.25)
    cands = sorted(score_windows(an, mode, target), key=lambda x: -x[0])
    chosen: list[Any] = []
    taken = list(exclude or [])
    for sc, t0, br in cands:
        t1 = t0 + target
        if any(t0 < b and t1 > a for a, b in taken):
            continue
        bpm, grid = beats(an, max(an.start, t0 - 4), t1 + 8) if mode == "music" else (0.0, [])
        s, e = snap_to_beats(t0, t1, grid, min_len, max_len) if grid else (t0, t1)
        if any(s < b and e > a for a, b in taken):
            continue
        inside = [w for w in words if w["e"] > s and w["s"] < e]
        lyric_ok = bool(inside) and sum(w.get("p", 1) for w in inside) / len(inside) >= 0.6
        m = Moment(start=round(s, 3), end=round(e, 3), text=" ".join(w["w"] for w in inside),
                   words=inside if lyric_ok else [], score=round(min(100.0, 50 + 12 * sc), 1),
                   breakdown={"mode": mode, "bpm": bpm, "beats": [b for b in grid if s - 0.01 <= b <= e + 0.01],
                              **br})
        m.hook = clip_title(campaign)
        chosen.append(m)
        taken.append((s, e))
        if len(chosen) >= n:
            break
    return chosen


def clip_title(campaign: Any) -> str:
    """On-screen title for music/action clips: the artist/track or game as the campaign names it."""
    if campaign is None:
        return ""
    name = re.split(r"\s*[|\[(]\s*|\s+clipping\b|\s+campaign\b|\s*\$\d", campaign.name or "", flags=re.I)[0]
    name = name.strip(" -–:")
    return name if 3 <= len(name) <= 60 else ""


def bar_shots(m: Any, every_bars: int = 2, action_every_s: float = 3.0) -> list[tuple[float, float]]:
    """Contiguous shots covering the whole moment: shot changes on bar lines (music) or every few seconds (action)."""
    grid = (m.breakdown or {}).get("beats") or []
    cuts: list[float] = []
    if len(grid) >= 8:
        cuts = grid[4 * every_bars::4 * every_bars]
    else:
        t = m.start + action_every_s
        while t < m.end - 1.0:
            cuts.append(t)
            t += action_every_s
    edges = [m.start] + [c for c in cuts if m.start + 1.0 < c < m.end - 1.0] + [m.end]
    return [(round(a, 3), round(b, 3)) for a, b in zip(edges, edges[1:])]
