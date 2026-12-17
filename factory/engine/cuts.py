"""Jump-cut planning from word timestamps: keep speech, drop dead air and filler sounds."""
from __future__ import annotations

import re
from typing import Any

FILLER_SOUNDS = {"um", "uh", "uhm", "umm", "erm", "er", "ah", "eh", "hmm", "mm", "mhm", "yyy", "eee", "eem", "yhm"}


def _norm(w: str) -> str:
    return re.sub(r"[^\w]", "", w.lower())


def plan_cuts(words: list[dict[str, Any]], start: float, end: float, *, max_gap: float = 0.35, pad: float = 0.06,
              min_seg: float = 0.25, max_segments: int = 40, min_duration: float = 0.0
              ) -> tuple[list[tuple[float, float]], list[dict[str, Any]]]:
    """Segments (absolute source seconds) to keep, and the spoken words kept (fillers removed).

    Pauses longer than `max_gap` and standalone filler sounds are cut. A few small padding frames stay around words
    so cuts don't clip syllables. If the result would be shorter than `min_duration` (campaign rule) or need too many
    segments, cutting is relaxed step by step; returns ([(start, end)], words) unchanged as a single segment when
    nothing sensible remains."""
    inside = [w for w in words if w["e"] > start and w["s"] < end]
    if not inside:
        return [(start, end)], []
    gap = max_gap
    for _ in range(8):
        kept = [w for w in inside if _norm(w["w"]) not in FILLER_SOUNDS]
        segs: list[list[float]] = []
        prev = None
        for w in kept:
            a, b = max(start, w["s"] - pad), min(end, w["e"] + pad)
            dropped_between = prev is not None and any(
                prev["e"] <= x["s"] < w["s"] and _norm(x["w"]) in FILLER_SOUNDS for x in inside)
            if segs and (w["s"] - prev["e"] <= gap) and not dropped_between:
                segs[-1][1] = max(segs[-1][1], b)
            elif segs and a <= segs[-1][1]:
                segs[-1][1] = max(segs[-1][1], b)
            else:
                segs.append([a, b])
            prev = w
        # glue tiny fragments onto their neighbour (a 0.1 s shot is a flash, not a cut)
        merged: list[list[float]] = []
        for sg in segs:
            if merged and (sg[1] - sg[0] < min_seg or merged[-1][1] - merged[-1][0] < min_seg):
                merged[-1][1] = sg[1]
            else:
                merged.append(sg)
        total = sum(b - a for a, b in merged)
        if merged and len(merged) <= max_segments and total >= min_duration:
            return [(round(a, 3), round(b, 3)) for a, b in merged], kept
        gap *= 1.6                                   # too choppy or too short: cut only longer pauses
    return [(start, end)], [w for w in inside]


def retime(words: list[dict[str, Any]], segs: list[tuple[float, float]]) -> list[dict[str, Any]]:
    """Map word times from the source timeline onto the cut clip's timeline (0 = clip start)."""
    out, offset = [], 0.0
    bounds = []
    for a, b in segs:
        bounds.append((a, b, offset))
        offset += b - a
    for w in words:    # the shot that holds most of the word (cut points may have been nudged into silence)
        best = max(bounds, key=lambda x: min(w["e"], x[1]) - max(w["s"], x[0]))
        a, b, off = best
        if min(w["e"], b) - max(w["s"], a) <= 0:
            continue
        s = off + (max(w["s"], a) - a)
        e = off + (min(w["e"], b) - a)
        out.append({**w, "s": round(s, 3), "e": round(max(e, s + 0.05), 3)})
    return out


def kept_duration(segs: list[tuple[float, float]]) -> float:
    return sum(b - a for a, b in segs)


def audio_envelope(path: str, start: float, end: float, hop: float = 0.01) -> list[float]:
    """RMS loudness per `hop` seconds of the clip window (16 kHz mono), [] if unavailable."""
    import subprocess
    try:
        import numpy as np
    except ImportError:
        return []
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{start:.3f}", "-to", f"{end:.3f}", "-i", path, "-vn",
                          "-ac", "1", "-ar", "16000", "-f", "s16le", "-"], capture_output=True, timeout=300).stdout
    if not raw:
        return []
    a = np.frombuffer(raw[: len(raw) // 2 * 2], dtype=np.int16).astype(np.float32)
    n = int(16000 * hop)
    frames = len(a) // n
    if frames == 0:
        return []
    return np.sqrt((a[: frames * n].reshape(frames, n) ** 2).mean(axis=1)).tolist()


def snap_to_quiet(segs: list[tuple[float, float]], env: list[float], origin: float, hop: float = 0.01,
                  reach: float = 0.12) -> list[tuple[float, float]]:
    """Move every cut point to the quietest 10 ms within ±`reach` s, so cuts land between syllables even when the
    transcript timestamps are off by a word fragment. Outer edges of the clip are left alone."""
    if not env or len(segs) < 2:
        return segs

    def quietest(t: float, lo: float, hi: float) -> float:
        i0, i1 = max(0, int((lo - origin) / hop)), min(len(env) - 1, int((hi - origin) / hop))
        if i1 <= i0:
            return t
        k = min(range(i0, i1 + 1), key=lambda i: (env[i], abs(origin + i * hop - t)))
        return origin + k * hop

    out = [list(s) for s in segs]
    for i in range(len(out)):
        if i > 0:              # start of a shot after a cut
            out[i][0] = quietest(out[i][0], out[i][0] - reach, min(out[i][0] + reach * 0.6, out[i][1] - 0.2))
        if i < len(out) - 1:   # end of a shot before a cut
            out[i][1] = quietest(out[i][1], max(out[i][1] - reach * 0.6, out[i][0] + 0.2), out[i][1] + reach)
    merged: list[list[float]] = []
    for a, b in out:
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return [(round(a, 3), round(b, 3)) for a, b in merged]
