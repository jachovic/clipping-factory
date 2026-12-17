"""Per-shot framing: follow the speaker's face for every jump-cut segment, punch in on alternate shots."""
from __future__ import annotations

import subprocess
from dataclasses import dataclass


@dataclass
class Shot:
    start: float          # source seconds
    end: float
    cx: float | None      # face centre 0..1, None = no single face
    zoom: float = 1.0


def _faces_at(path: str, t: float, w: int, h: int, det, np) -> list[tuple[float, float]]:  # noqa: ANN001
    sw = 640
    sh = int(round(h * sw / w / 2) * 2)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.2f}", "-i", path, "-frames:v", "1",
                          "-vf", f"scale={sw}:{sh},format=gray", "-f", "rawvideo", "-"], capture_output=True).stdout
    if len(raw) != sw * sh:
        return []
    frame = np.frombuffer(raw, dtype=np.uint8).reshape(sh, sw)
    faces = det.detectMultiScale(frame, scaleFactor=1.1, minNeighbors=6, minSize=(max(24, sh // 12),) * 2)
    return sorted((((x + fw / 2) / sw, float(fw * fh)) for x, y, fw, fh in faces), key=lambda f: -f[1])


def plan_shots(path: str, segs: list[tuple[float, float]], w: int, h: int, *, max_samples: int = 24,
               punch_in: float = 1.12) -> tuple[str, list[Shot]]:
    """Returns (mode, shots). mode: 'crop' (one speaker followed per shot), 'fit' (blurred fill) or 'fill' (vertical
    source). Crop mode needs a single dominant face in most samples; shots without a face hold the previous x."""
    if w / h <= 0.7:
        return "fill", [Shot(a, b, None, punch_in if i % 2 and b - a >= 1.0 else 1.0) for i, (a, b) in enumerate(segs)]
    try:
        import cv2
        import numpy as np
    except ImportError:
        return "fit", [Shot(a, b, None, punch_in if i % 2 and b - a >= 1.0 else 1.0) for i, (a, b) in enumerate(segs)]
    det = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    per_seg = max(1, min(3, max_samples // max(1, len(segs))))
    # long clips with many segments: sample a subset of segments, the rest inherit the nearest measurement
    stride = max(1, -(-len(segs) * per_seg // max_samples))
    measured: dict[int, float] = {}
    tried = single = multi = 0
    for i in range(0, len(segs), stride):
        a, b = segs[i]
        xs = []
        for k in range(per_seg):
            tried += 1
            faces = _faces_at(path, a + (b - a) * (k + 0.5) / per_seg, w, h, det, np)
            if not faces:
                continue
            if len(faces) > 1 and faces[1][1] > 0.5 * faces[0][1]:
                multi += 1
                continue
            single += 1
            xs.append(faces[0][0])
        if xs:
            xs.sort()
            measured[i] = xs[len(xs) // 2]
    if tried == 0 or single < max(2, tried * 0.5) or multi > tried * 0.3:
        return "fit", [Shot(a, b, None, punch_in if i % 2 and b - a >= 1.0 else 1.0) for i, (a, b) in enumerate(segs)]
    shots, last = [], None
    first = measured[min(measured)]
    for i, (a, b) in enumerate(segs):
        near = min(measured, key=lambda j: abs(j - i))
        cx = measured.get(i, measured[near] if abs(near - i) <= stride else (last if last is not None else first))
        if last is not None and abs(cx - last) < 0.05:
            cx = last                                   # hold steady: no micro-jitter between shots
        last = cx
        shots.append(Shot(a, b, cx, punch_in if i % 2 and b - a >= 1.0 else 1.0))
    return "crop", shots
