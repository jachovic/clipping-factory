"""Per-shot framing: a virtual camera operator that follows the speaker's face.

One FFmpeg pass decodes the clip window at a low frame rate (default 2 fps); faces are detected on every sample.
Each jump-cut shot gets:
- a horizontal track that pans smoothly when the speaker moves (with a dead zone, so the camera doesn't jitter);
- a vertical position that keeps the face in the upper third when punched in;
- a punch-in zoom on alternate shots.
Two similar-sized faces (a conversation) or no stable face → the safe blurred 'fit' layout instead of cropping
someone out."""
from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, field

SAMPLE_FPS = float(os.environ.get("CLIP_FACE_FPS", "2"))
DEAD_ZONE = 0.04          # fraction of frame width the face may drift before the camera follows


@dataclass
class Shot:
    start: float          # source seconds
    end: float
    cx: float | None      # median face centre 0..1, None = no single face
    zoom: float = 1.0
    cy: float = 0.4       # face centre height 0..1
    track: list[tuple[float, float]] = field(default_factory=list)   # (seconds into the shot, cx) keyframes


def sample_faces(path: str, start: float, end: float, w: int, h: int, fps: float = SAMPLE_FPS
                 ) -> list[tuple[float, list[tuple[float, float, float]]]]:
    """[(source time, [(cx, cy, area) largest first])] for frames sampled across [start, end]."""
    try:
        import cv2
        import numpy as np
    except ImportError:
        return []
    sw = 640
    sh = int(round(h * sw / w / 2) * 2)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{start:.3f}", "-to", f"{end:.3f}", "-i", path,
                          "-vf", f"fps={fps},scale={sw}:{sh},format=gray", "-f", "rawvideo", "-"],
                         capture_output=True, timeout=600).stdout
    det = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    size = sw * sh
    out = []
    for k in range(len(raw) // size):
        frame = np.frombuffer(raw[k * size:(k + 1) * size], dtype=np.uint8).reshape(sh, sw)
        faces = det.detectMultiScale(frame, scaleFactor=1.1, minNeighbors=6, minSize=(max(24, sh // 12),) * 2)
        found = sorted((((x + fw / 2) / sw, (y + fh / 2) / sh, float(fw * fh)) for x, y, fw, fh in faces),
                       key=lambda f: -f[2])
        out.append((start + (k + 0.5) / fps, found))
    return out


def _smooth_track(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Median-of-3 against detector noise, then a dead zone: the camera only moves when the face really moved."""
    if len(points) >= 3:
        xs = [p[1] for p in points]
        med = [sorted(xs[max(0, i - 1):i + 2])[len(xs[max(0, i - 1):i + 2]) // 2] for i in range(len(xs))]
        points = [(t, x) for (t, _), x in zip(points, med)]
    keys = [points[0]]
    for t, x in points[1:]:
        if abs(x - keys[-1][1]) > DEAD_ZONE:
            keys.append((t, x))
    return [(round(t, 3), round(float(x), 4)) for t, x in keys]


def _fallback(mode: str, segs: list[tuple[float, float]], punch_in: float) -> tuple[str, list[Shot]]:
    return mode, [Shot(a, b, None, punch_in if i % 2 and b - a >= 1.0 else 1.0) for i, (a, b) in enumerate(segs)]


def plan_shots(path: str, segs: list[tuple[float, float]], w: int, h: int, *, punch_in: float = 1.12,
               samples: list | None = None) -> tuple[str, list[Shot]]:
    """Returns (mode, shots). mode: 'crop' (speaker followed), 'fit' (blurred fill) or 'fill' (vertical source)."""
    if w / h <= 0.7:
        return _fallback("fill", segs, punch_in)
    if samples is None:
        samples = sample_faces(path, segs[0][0], segs[-1][1], w, h)
    in_shots = [(t, f) for t, f in samples if any(a <= t < b for a, b in segs)] or samples
    if not in_shots:
        return _fallback("fit", segs, punch_in)
    single = [(t, f[0]) for t, f in in_shots if f and not (len(f) > 1 and f[1][2] > 0.5 * f[0][2])]
    multi = sum(1 for _, f in in_shots if len(f) > 1 and f[1][2] > 0.5 * f[0][2])
    if len(single) < max(2, len(in_shots) * 0.5) or multi > len(in_shots) * 0.3:
        return _fallback("fit", segs, punch_in)
    shots: list[Shot] = []
    last_x = None
    for i, (a, b) in enumerate(segs):
        pts = [(t - a, f[0]) for t, f in single if a <= t < b]
        ys = [f[1] for t, f in single if a <= t < b]
        if not pts:     # no detection inside this short shot: take the nearest sample in time
            t_near, f_near = min(single, key=lambda p: min(abs(p[0] - a), abs(p[0] - b)))
            pts, ys = [(0.0, f_near[0])], [f_near[1]]
        if last_x is not None and abs(pts[0][1] - last_x) <= DEAD_ZONE:
            pts[0] = (pts[0][0], last_x)            # hold steady across the cut
        track = _smooth_track(pts)
        xs = sorted(x for _, x in track)
        ys.sort()
        shots.append(Shot(a, b, float(xs[len(xs) // 2]), punch_in if i % 2 and b - a >= 1.0 else 1.0,
                          cy=float(ys[len(ys) // 2]), track=track))
        last_x = track[-1][1]
    return "crop", shots


def x_expr(track: list[tuple[float, float]], fallback: float) -> str:
    """FFmpeg expression of the face centre (0..1) over shot time t: holds, then eases linearly between keyframes."""
    if len(track) <= 1:
        return f"{(track[0][1] if track else fallback):.4f}"
    # move into each new position over 0.6 s ending at its detection time (an operator reacting, not teleporting)
    expr = f"{track[-1][1]:.4f}"
    for (t0, x0), (t1, x1) in reversed(list(zip(track, track[1:]))):
        ramp_start = max(t0, t1 - 0.6)
        expr = (f"if(lt(t,{ramp_start:.3f}),{x0:.4f},if(lt(t,{t1:.3f}),"
                f"{x0:.4f}+({x1 - x0:.4f})*(t-{ramp_start:.3f})/{max(t1 - ramp_start, 0.001):.3f},{expr}))")
    return expr
