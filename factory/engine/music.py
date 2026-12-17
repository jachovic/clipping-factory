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
MUSIC_HINTS = re.compile(r"\b(music|song|track|single|album|mv|music video|performance|live|tour|concert|dance|"
                         r"choreo|lyrics?|dj|remix|sound campaign|audio|festival)\b", re.I)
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
    """'music' for music/performance campaigns, 'action' for gameplay/trailers with little talking, else 'speech'."""
    text = " ".join(str(x or "") for x in (getattr(campaign, "category", ""), getattr(campaign, "name", ""),
                                            (getattr(campaign, "description", "") or "")[:400])) if campaign else ""
    wpm = len(words) / max(duration / 60, 0.1) if duration else 0
    if MUSIC_HINTS.search(text) and not re.search(r"\b(podcast|interview|talk|stream(er)?)\b", text, re.I):
        return "music"
    if wpm < 40 and (ACTION_HINTS.search(text) or not campaign):
        return "action"
    if wpm < 25:
        return "action"            # almost nothing said: speech moments would be meaningless
    return "speech"


def analyze(path: str, start: float = 0.0, end: float | None = None, chunk_s: float = 120.0) -> Analysis | None:
    import numpy as np
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{start:.3f}"] + (["-to", f"{end:.3f}"] if end else []) + \
          ["-i", path, "-vn", "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    win = np.hanning(WIN).astype(np.float32)
    rms_parts, flux_parts, low_parts = [], [], []
    low_bins = max(2, int(200 / (SR / WIN)))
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
        spec = np.log1p(10 * np.abs(np.fft.rfft(frames * win, axis=1)))
        first = prev_spec if prev_spec is not None else spec[:1]
        diff = np.diff(np.vstack([first, spec]), axis=0)
        pos = np.maximum(diff, 0)
        flux_parts.append(pos.sum(axis=1))
        low_parts.append(pos[:, 1:low_bins + 1].sum(axis=1))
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


def beats(an: Analysis, t0: float, t1: float) -> tuple[float, list[float]]:
    """(bpm, beat times) inside [t0, t1]; bpm 0 when there is no steady pulse."""
    import numpy as np
    i0, i1 = an.t2i(t0), an.t2i(t1)
    full = an.onset[i0:i1].astype(np.float64)
    if len(full) < FPS * 4:
        return 0.0, []
    low = an.low[i0:i1].astype(np.float64) if an.low is not None else np.zeros_like(full)
    # the felt beat sits on kick/bass: weight low-frequency onsets (a snare or hi-hat must not win the phase)
    o = low / (low.mean() or 1.0) * 2.0 + full / (full.mean() or 1.0)
    o = o - _smooth(o, FPS * 1.0)          # keep the pulse, drop slow loudness changes
    o = np.maximum(o, 0)
    ac = np.correlate(o, o, mode="full")[len(o) - 1:]
    lo, hi = int(FPS * 60 / 180), int(FPS * 60 / 70)
    if hi >= len(ac) or ac[0] <= 0:
        return 0.0, []
    lag = lo + int(np.argmax(ac[lo:hi]))
    strength = ac[lag] / ac[0]
    if strength < 0.12:
        return 0.0, []
    # prefer 90-160 BPM when a half/double tempo is nearly as strong (human-felt beat)
    for alt in (lag * 2, lag // 2):
        if lo <= alt < hi and ac[alt] > 0.85 * ac[lag] and 90 <= 60 * FPS / alt <= 160:
            lag = alt
    # sub-frame period: parabolic interpolation around the autocorrelation peak (23 ms frames are too coarse:
    # a 0.5-frame error drifts the grid by ~0.4 s over a 20 s clip)
    lagf = float(lag)
    if 1 <= lag < len(ac) - 1:
        a_, b_, c_ = ac[lag - 1], ac[lag], ac[lag + 1]
        den = a_ - 2 * b_ + c_
        if den < 0:
            lagf = lag + 0.5 * (a_ - c_) / den
    count = int((len(o) - 1) / lagf)
    ks = np.arange(count + 1)
    phases = [o[np.minimum(len(o) - 1, np.round(p + ks * lagf).astype(int))].sum() for p in range(lag)]
    phase = int(np.argmax(phases))
    times = []
    for k in ks:                                  # snap every beat to the strongest onset within ±2 frames
        c = int(round(phase + k * lagf))
        if c >= len(o):
            break
        lo_i, hi_i = max(0, c - 2), min(len(o), c + 3)
        times.append(an.i2t(i0 + lo_i + int(np.argmax(o[lo_i:hi_i]))) + ONSET_LAG)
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
    target = min(max_len, max(min_len, 20.0 if mode == "music" else 18.0))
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
