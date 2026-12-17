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
    for w in words:
        for a, b, off in bounds:
            if a - 1e-6 <= w["s"] < b:
                s = off + (w["s"] - a)
                e = off + (min(w["e"], b) - a)
                out.append({**w, "s": round(s, 3), "e": round(max(e, s + 0.05), 3)})
                break
    return out


def kept_duration(segs: list[tuple[float, float]]) -> float:
    return sum(b - a for a, b in segs)
