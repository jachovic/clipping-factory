"""ClipForge v2 renderer: jump cuts + per-shot framing + animated captions in one FFmpeg pass."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from ..production import Moment, _ff_path, probe, run
from .captions import build_ass_v2
from .cuts import audio_envelope, kept_duration, plan_cuts, retime, snap_to_quiet
from .framing import Shot, plan_shots, x_expr

FPS = 30


def _even(x: float) -> int:
    return max(2, int(x) // 2 * 2)


def _shot_video(i: int, sh: Shot, rel_a: float, rel_b: float, mode: str, w: int, h: int, fit_w: int, fit_h: int,
                split: dict[str, Any] | None = None) -> str:
    head = f"[v{i}in]trim=start={rel_a:.3f}:end={rel_b:.3f},setpts=PTS-STARTPTS,"
    z = sh.zoom
    if mode == "split" and split:           # streamer facecam on top, gameplay below (punch-ins on the game)
        from .gaming import split_filter
        return (head.rstrip(",") + f"[v{i}t];" + split_filter(f"[v{i}t]", f"[v{i}s]", split, z) +
                f";[v{i}s]setsar=1,fps={FPS},format=yuv420p[v{i}]")
    if mode == "crop":
        cw, ch = _even(h * 9 / 16 / z), _even(h / z)
        cw = min(cw, _even(w))
        # face kept ~38% from the top of the frame on punch-ins (headroom like a camera operator would leave)
        y = int(min(max(sh.cy * h - ch * 0.38, 0), h - ch))
        if len(sh.track) > 1:               # speaker moves during the shot: the crop pans with them
            x = f"'clip(({x_expr(sh.track, sh.cx or 0.5)})*iw-ow/2,0,iw-ow)'"
        else:
            x = str(int(min(max((sh.cx or 0.5) * w - cw / 2, 0), w - cw)))
        body = f"crop={cw}:{ch}:{x}:{y},scale=1080:1920"
    elif mode == "fill":
        body = (f"scale={_even(1080 * z)}:{_even(1920 * z)}:force_original_aspect_ratio=increase,"
                f"crop=1080:1920")
    else:  # fit: zoom inside the source frame, the blurred-fill composite happens after concat
        body = f"crop={_even(w / z)}:{_even(h / z)},scale={fit_w}:{fit_h}"
    return head + body + f",setsar=1,fps={FPS},format=yuv420p[v{i}]"


def render_v2(src_path: str, m: Moment, out_path: Path, *, hook: bool = True,
              style: dict[str, Any] | None = None) -> dict[str, Any]:
    """Render a 1080x1920 clip of moment `m`. Returns facts about the edit (kept seconds, shots, framing mode)."""
    style = style or {}
    out_path.parent.mkdir(parents=True, exist_ok=True)
    v = next((st for st in probe(src_path)["streams"] if st["codec_type"] == "video"), None)
    if v is None:
        raise RuntimeError("source has no video stream")
    w, h = int(v["width"]), int(v["height"])
    src_mode = (m.breakdown or {}).get("mode", "speech")
    if src_mode in ("music", "action"):
        # one continuous take of the audio; the picture changes on bar lines (music) or every few seconds (action)
        from .music import bar_shots
        segs = bar_shots(m)
        spoken = [x for x in m.words if x["e"] > m.start and x["s"] < m.end]
    elif style.get("jump_cuts", os.environ.get("CLIP_JUMP_CUTS", "1") != "0"):
        segs, spoken = plan_cuts(m.words, m.start, m.end, max_gap=float(style.get("max_gap", 0.35)),
                                 min_duration=float(style.get("min_duration", 0)))
        if len(segs) > 1 and style.get("snap_cuts", True):
            segs = snap_to_quiet(segs, audio_envelope(src_path, m.start, m.end), m.start)
    else:
        segs, spoken = [(m.start, m.end)], [x for x in m.words if x["e"] > m.start and x["s"] < m.end]
    framing = style.get("framing", os.environ.get("CLIP_FRAMING", "auto"))
    cam, split = None, None
    if style.get("layout", os.environ.get("CLIP_LAYOUT", "auto")) != "off" and w / h >= 1.2:
        from .gaming import find_facecam, split_geometry
        cam = find_facecam(src_path, m.start, m.end, w, h)     # a streamer's webcam box over gameplay
        if cam is not None:
            split = split_geometry(cam, w, h)
    if split:
        punch = float(style.get("punch_in", 1.12))
        mode, shots = "split", [Shot(a, b, None, punch if i % 2 and b - a >= 1.0 else 1.0)
                                for i, (a, b) in enumerate(segs)]
        # the hook sits on the seam between the two panels, captions stay over the gameplay
        style = {**style, "hook_margin_v": max(60, split["top_h"] - 90)}
    else:
        mode, shots = plan_shots(src_path, segs, w, h, punch_in=float(style.get("punch_in", 1.12)))
    if framing == "fit" and mode == "crop":
        mode = "fit"
    dur = kept_duration(segs)
    words = retime(spoken, segs)
    ass = out_path.with_suffix(".ass")
    ass.write_text(build_ass_v2(words, dur, m.hook if hook else None, style), encoding="utf-8")

    n = len(shots)
    fit_w = 1080
    fit_h = _even(1080 * h / w)
    continuous = src_mode in ("music", "action")
    parts = [f"[0:v]split={n}" + "".join(f"[v{i}in]" for i in range(n)) if n > 1 else "[0:v]null[v0in]"]
    if not continuous:
        parts.append(f"[0:a]asplit={n}" + "".join(f"[a{i}in]" for i in range(n)) if n > 1 else "[0:a]anull[a0in]")
    for i, sh in enumerate(shots):
        ra, rb = sh.start - m.start, sh.end - m.start
        parts.append(_shot_video(i, sh, ra, rb, mode, w, h, fit_w, fit_h, split))
        if continuous:
            continue
        fade = min(0.02, (rb - ra) / 4)
        parts.append(f"[a{i}in]atrim=start={ra:.3f}:end={rb:.3f},asetpts=PTS-STARTPTS,"
                     f"afade=t=in:d={fade:.3f},afade=t=out:st={max(0, rb - ra - fade):.3f}:d={fade:.3f}[a{i}]")
    if continuous:      # the song never skips: video shots are concatenated, the audio is the untouched take
        parts.append("".join(f"[v{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0[vc]")
        parts.append(f"[0:a]atrim=end={dur:.3f},asetpts=PTS-STARTPTS,afade=t=out:st={max(0, dur - 0.4):.3f}:d=0.4[ac]")
    else:
        parts.append("".join(f"[v{i}][a{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=1[vc][ac]")
    if mode == "fit":
        parts.append("[vc]split=2[bg][fg];[bg]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,"
                     "boxblur=6:2,eq=brightness=-0.08,scale=1080:1920:flags=bilinear[bgb];"
                     "[bgb][fg]overlay=(W-w)/2:(H-h)/2-120[vf]")
        vlabel = "[vf]"
    else:
        vlabel = "[vc]"
    extra_inputs: list[str] = []
    if style.get("logo"):            # campaign logo, bottom-right above the platform UI
        extra_inputs = ["-i", str(style["logo"])]
        parts.append(f"[1:v]scale=220:-1[lg];{vlabel}[lg]overlay=W-w-40:H-h-260[vlg]")
        vlabel = "[vlg]"
    parts.append(f"{vlabel}ass={_ff_path(ass)},format=yuv420p[vout]")
    parts.append("[ac]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[aout]")
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{m.start:.3f}", "-to", f"{m.end:.3f}",
         "-i", src_path, *extra_inputs, "-filter_complex", ";".join(parts), "-map", "[vout]", "-map", "[aout]",
         "-c:v", "libx264", "-preset", style.get("preset", "medium"), "-crf", "20", "-c:a", "aac", "-b:a", "160k",
         "-ar", "48000", "-movflags", "+faststart", str(out_path)])
    return {"engine": "clipforge", "framing": mode, "shots": n, "kept_s": round(dur, 2),
            "cut_s": round((m.end - m.start) - dur, 2),
            "punch_ins": sum(1 for x in shots if x.zoom > 1),
            "words_per_s": round(len(words) / dur, 2) if dur else 0.0,
            "pans": sum(1 for x in shots if len(x.track) > 1), "logo": bool(style.get("logo")),
            "mode": src_mode, "bpm": (m.breakdown or {}).get("bpm", 0),
            "layout": "split" if split else mode, "facecam": cam.as_list() if cam else None}
