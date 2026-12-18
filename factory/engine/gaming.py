"""Gaming and streamer clips: find the streamer's facecam overlay and lay the clip out the way stream clips are
watched on TikTok/Shorts — facecam on top, gameplay below.

Most "gaming" campaigns are stream campaigns (GTA VI marathons, Fortnite streams, IShowSpeed, Lacy...). Their
footage is 16:9 gameplay with a small webcam box in a corner. Cropping on the face (speech mode) loses the game;
a blurred 'fit' keeps the streamer tiny. The split layout keeps both readable.

How the facecam is found (no model downloads, OpenCV Haar + numpy):
1. sample the clip at ~1 fps (grayscale, 640 px wide) and detect faces;
2. a facecam is a SMALL face that stays in the SAME place (a full-frame face is a talking head: speech framing
   handles that);
3. the overlay's borders are edges that never move while the game behind them changes every frame, so each side
   of the box is the most persistent straight line near the face (or the frame border for a corner cam).
"""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from typing import Any

SAMPLE_FPS = 1.0
MAX_SAMPLE_S = 60.0
SW = 640                         # analysis width
EDGE_THR = 18                    # grey-level step counted as an edge
PERSIST = 0.55                   # a border line is an edge in at least this share of frames along its length
MIN_GAME_ACTIVITY = 6.0         # mean per-pixel temporal std (grey levels) outside the box
MAX_FACE_W = 0.2                 # wider faces (share of frame width) are a talking head, not a facecam
OUT_W, OUT_H = 1080, 1920

GAME_CATEGORIES = re.compile(r"\b(gaming|games?|gta|streamers?|twitch|kick|roblox|fortnite|minecraft|esports?|"
                             r"valorant|call of duty|warzone)\b", re.I)
_NOT_A_NAME = {"The", "A", "An", "Our", "Your", "This", "That", "These", "Logo", "CTA", "Link", "Hashtag", "Caption",
               "Watermark", "Subtitles", "Captions", "Credit", "Credits", "At", "One", "Only", "No", "All", "Both"}
_STREAMER_RULE = re.compile(r"(?i:\b(?:must|should|need to|needs to|has to|have to)\s+(?:clearly\s+)?"
                            r"(?:show|include|feature|have)\s+)([A-Z][\w'’]+)")
_CAM_WORDS = re.compile(r"\b(face ?cam|webcam|cam overlay|streamer'?s? (?:face|cam|reaction)|show (?:the )?streamer)\b",
                        re.I)


@dataclass
class FaceCam:
    x: float                     # box in source coordinates, 0..1
    y: float
    w: float
    h: float
    face_w: float                # median face width, share of frame width
    hits: float                  # share of sampled frames where the face was found in the box
    borders: int                 # how many sides were found as real overlay edges (0-4)

    def as_list(self) -> list[float]:
        return [round(self.x, 4), round(self.y, 4), round(self.w, 4), round(self.h, 4)]


def is_gaming(campaign: Any) -> bool:
    return bool(campaign is not None and GAME_CATEGORIES.search(getattr(campaign, "category", "") or ""))


def requires_streamer(campaign: Any) -> bool:
    """The brief asks for the streamer to be on screen ("Clips must show Dylan", "include KreekCraft's overlay",
    "facecam")."""
    if campaign is None:
        return False
    text = " ".join(str(x or "") for x in (getattr(campaign, "description", ""), getattr(campaign, "guidelines", "")))
    if _CAM_WORDS.search(text):
        return True
    return any(m.group(1).rstrip("'’s") not in _NOT_A_NAME for m in _STREAMER_RULE.finditer(text))


def _detect_faces(frame: Any) -> list[tuple[int, int, int, int]]:
    """(x, y, w, h) faces in a grayscale frame. Module-level so tests can swap the detector."""
    import cv2
    det = _detect_faces.__dict__.setdefault(
        "det", cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml"))
    h = frame.shape[0]
    return [tuple(int(v) for v in f) for f in
            det.detectMultiScale(frame, scaleFactor=1.1, minNeighbors=5, minSize=(max(16, h // 30),) * 2)]


def _frames(path: str, start: float, end: float, w: int, h: int) -> tuple[Any, int, int]:
    import numpy as np
    dur = max(0.5, min(end, start + MAX_SAMPLE_S) - start)
    fps = max(SAMPLE_FPS, 8.0 / dur)                 # short clips: still at least ~8 samples
    sh = int(round(h * SW / w / 2) * 2)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", path,
                          "-vf", f"fps={fps:.3f},scale={SW}:{sh},format=gray", "-f", "rawvideo", "-"],
                         capture_output=True, timeout=600).stdout
    n = len(raw) // (SW * sh)
    return np.frombuffer(raw[: n * SW * sh], dtype=np.uint8).reshape(n, sh, SW), SW, sh


def _best_line(persist: Any, candidates: range, span: tuple[int, int], axis: int, outer_first: bool
               ) -> tuple[int | None, float]:
    """The overlay border among `candidates` (columns if axis=1, rows if axis=0), measured along `span`.
    A webcam's own background (a wall, a shelf) is static too, so several lines can be equally persistent: the
    border is the OUTERMOST of the near-best ones (`outer_first`: candidates run from the outside in)."""
    a, b = span
    limit = persist.shape[1] if axis == 1 else persist.shape[0]
    if b - a < 4:
        return None, 0.0
    scored = []
    for c in candidates:
        if 0 <= c < limit:
            seg = persist[a:b, c] if axis == 1 else persist[c, a:b]
            scored.append((c, float(seg.mean())))
    if not scored:
        return None, 0.0
    top = max(s for _, s in scored)
    near = [(c, s) for c, s in scored if s >= max(PERSIST, top - 0.08)]
    if not near:
        return None, top
    best = (min if outer_first else max)(near, key=lambda x: x[0])
    return best[0], best[1]


def find_facecam(path: str, start: float, end: float, w: int, h: int) -> FaceCam | None:
    """The streamer's webcam box in a 16:9-ish stream, or None (no face, a moving face, or a full-frame face)."""
    try:
        import numpy as np
    except ImportError:
        return None
    if h <= 0 or w / h < 1.2:
        return None
    try:
        frames, fw_px, fh_px = _frames(path, start, end, w, h)
    except (subprocess.SubprocessError, OSError):
        return None
    if len(frames) < 3:
        return None
    faces = []
    for k, fr in enumerate(frames):
        found = sorted(_detect_faces(fr), key=lambda f: -f[2] * f[3])
        if found:
            faces.append((k, found[0]))
    if len(faces) < max(3, 0.4 * len(frames)):
        return None
    cx = np.array([x + fw / 2 for _, (x, y, fw, fh) in faces], dtype=float)
    cy = np.array([y + fh / 2 for _, (x, y, fw, fh) in faces], dtype=float)
    mx, my = float(np.median(cx)), float(np.median(cy))
    inl = np.hypot(cx - mx, cy - my) < 0.06 * fw_px
    if inl.sum() < max(3, 0.4 * len(frames)):
        return None                                  # the face wanders: not a fixed webcam overlay
    fws = np.array([f[2] for _, f in faces], dtype=float)[inl]
    fhs = np.array([f[3] for _, f in faces], dtype=float)[inl]
    face_w, face_h = float(np.median(fws)), float(np.median(fhs))
    if face_w / fw_px > MAX_FACE_W:
        return None                                  # talking head / just chatting: speech framing handles it
    mx, my = float(np.median(cx[inl])), float(np.median(cy[inl]))

    # persistence of vertical (column) and horizontal (row) edges across all samples
    f16 = frames.astype(np.int16)
    pv = (np.abs(np.diff(f16, axis=2)) > EDGE_THR).mean(axis=0)     # (sh, sw-1): edge between column c and c+1
    ph = (np.abs(np.diff(f16, axis=1)) > EDGE_THR).mean(axis=0)     # (sh-1, sw)
    reach_x, reach_y = int(4.5 * face_w), int(3.2 * face_h)
    rows = (max(0, int(my - 1.1 * face_h)), min(fh_px - 1, int(my + 1.1 * face_h)))
    cols = (max(0, int(mx - 1.1 * face_w)), min(fw_px - 1, int(mx + 1.1 * face_w)))
    left_face, right_face = int(mx - 0.75 * face_w), int(mx + 0.75 * face_w)
    top_face, bot_face = int(my - 0.9 * face_h), int(my + 1.0 * face_h)
    sides = {
        "l": _best_line(pv, range(max(1, left_face - reach_x), left_face), rows, 1, True),
        "r": _best_line(pv, range(right_face, min(fw_px - 2, right_face + reach_x)), rows, 1, False),
        "t": _best_line(ph, range(max(1, top_face - reach_y), top_face), cols, 0, True),
        "b": _best_line(ph, range(bot_face, min(fh_px - 2, bot_face + reach_y)), cols, 0, False),
    }
    found = {k: v[0] for k, v in sides.items() if v[0] is not None and v[1] >= PERSIST}
    # a side with no overlay edge: the frame border when it is within reach (corner cam), else a default margin
    left = found.get("l", 0 if left_face - reach_x <= 0 else int(mx - 1.9 * face_w))
    right = found.get("r", fw_px if right_face + reach_x >= fw_px - 1 else int(mx + 1.9 * face_w))
    top = found.get("t", 0 if top_face - reach_y <= 0 else int(my - 1.5 * face_h))
    bottom = found.get("b", fh_px if bot_face + reach_y >= fh_px - 1 else int(my + 1.6 * face_h))
    # edges are measured between pixels: the box starts one pixel after a left/top line
    left = left + 1 if "l" in found else left
    top = top + 1 if "t" in found else top
    bw, bh = right - left, bottom - top
    # the world around a webcam overlay is a game that keeps changing; a podcast wide shot or a vlog's static
    # background around a seated person is not (that is a single camera, not a facecam over gameplay)
    outside = np.ones((fh_px, fw_px), dtype=bool)
    outside[max(0, top):bottom, max(0, left):right] = False
    activity = float(frames.std(axis=0)[outside].mean()) if outside.any() else 0.0
    if activity < MIN_GAME_ACTIVITY:
        return None
    if bw <= face_w * 1.2 or bh <= face_h * 1.2 or not 0.5 <= bw / bh <= 2.6 or bw * bh > 0.33 * fw_px * fh_px:
        return None
    return FaceCam(left / fw_px, top / fh_px, bw / fw_px, bh / fh_px, face_w / fw_px,
                   float(inl.sum()) / len(frames), len(found))


def _even(x: float) -> int:
    return max(2, int(round(x / 2)) * 2)


def split_geometry(cam: FaceCam, w: int, h: int) -> dict[str, Any]:
    """Crop rectangles (source pixels) and panel heights for the facecam-top / gameplay-bottom layout."""
    # 3% inset: drop the overlay's frame line and any game pixels the box edge may include
    cw, ch = cam.w * w * 0.94, cam.h * h * 0.94
    top_h = _even(min(860, max(520, OUT_W * ch / cw)))           # keep the cam's own aspect when it fits
    target = OUT_W / top_h                                         # aspect of the top panel
    cx, cy = (cam.x + cam.w / 2) * w, (cam.y + cam.h / 2) * h
    if cw / ch > target:                                           # cam wider than the panel: trim the sides
        cw = ch * target
    else:                                                          # taller: trim top/bottom (keep the face: bias up)
        ch = cw / target
    cam_crop = (_even(cw), _even(ch), int(min(max(cx - cw / 2, 0), w - cw)), int(min(max(cy - ch / 2, 0), h - ch)))
    bot_h = OUT_H - top_h
    gw = min(w, h * OUT_W / bot_h)
    # gameplay crop: centred, moved off the cam when it would show the cam twice (and the move keeps it central)
    gx = (w - gw) / 2
    cam_l, cam_r = cam.x * w, (cam.x + cam.w) * w
    overlap = max(0.0, min(gx + gw, cam_r) - max(gx, cam_l))
    if overlap > 0.3 * cam.w * w:
        gx = cam_r if cam_l + cam.w * w / 2 < w / 2 else cam_l - gw
        gx = min(max(gx, 0.2 * w - gw / 2), 0.8 * w - gw / 2)
    game_crop = (_even(gw), _even(h), int(min(max(gx, 0), w - gw)), 0)
    return {"top_h": top_h, "bottom_h": bot_h, "cam_crop": cam_crop, "game_crop": game_crop}


def split_filter(label_in: str, label_out: str, geo: dict[str, Any], zoom: float = 1.0) -> str:
    """FFmpeg filter chain: one input → facecam panel stacked over the gameplay panel (punch-in on the game)."""
    cw, ch, cx, cy = geo["cam_crop"]
    gw, gh, gx, gy = geo["game_crop"]
    if zoom > 1:
        nw, nh = _even(gw / zoom), _even(gh / zoom)
        gx, gy, gw, gh = gx + (gw - nw) // 2, gy + (gh - nh) // 2, nw, nh
    u = label_out.strip("[]")
    return (f"{label_in}split=2[{u}c][{u}g];"
            f"[{u}c]crop={cw}:{ch}:{cx}:{cy},scale={OUT_W}:{geo['top_h']}[{u}ct];"
            f"[{u}g]crop={gw}:{gh}:{gx}:{gy},scale={OUT_W}:{geo['bottom_h']}[{u}gt];"
            f"[{u}ct][{u}gt]vstack=inputs=2{label_out}")
