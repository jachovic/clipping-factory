"""Reel renderer: slides over brand assets (slow pan), karaoke text, voiceover / campaign sound, progress bar,
optional logo; plus a PNG per slide for photo-carousel posts."""
from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from ..engine.captions import ACTIVE, progress_bar_events
from ..production import FONT, _ass_time, _esc, _ff_path, probe, run
from . import voice as tts
from .script import ReelScript

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp"}
AUDIO_EXT = {".mp3", ".m4a", ".wav", ".aac", ".ogg"}
VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}
W, H, FPS = 1080, 1920, 30
OVER = 1.12                       # backgrounds are 12% larger than the frame so they can pan


def slide_seconds(text: str, kind: str) -> float:
    """Reading time without voiceover: ~3.3 words/s plus a beat, 2-4.5 s."""
    return max(1.8 if kind == "hook" else 2.2, min(4.5, 1.0 + len(text.split()) / 3.3))


def _wrap(text: str, max_line: int) -> str:
    words, lines, cur = text.split(), [], ""
    for w in words:
        if cur and len(cur) + 1 + len(w) > max_line:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    if cur:
        lines.append(cur)
    return "\\N".join(lines)


def _karaoke(text: str, dur: float, max_line: int) -> str:
    """\\kf tags: each word fills from grey to white while it is spoken (time ∝ word length)."""
    words = text.split()
    total = sum(len(w) + 1 for w in words) or 1
    cs_total = int(dur * 100 * 0.92)
    out, line = [], 0
    for w in words:
        if line and line + 1 + len(w) > max_line:
            out.append("\\N")
            line = 0
        cs = max(8, int(cs_total * (len(w) + 1) / total))
        out.append(f"{{\\kf{cs}}}{_esc(w)} ")
        line += len(w) + 1
    return "".join(out).rstrip()


def build_reel_ass(script: ReelScript, times: list[tuple[float, float]], voiced: list[float],
                   handle: str = "", static: bool = False) -> str:
    head = ("[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\nWrapStyle: 2\n\n"
            "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
            "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
            "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
            f"Style: Body,{FONT},76,&H00FFFFFF,&H00B4B4B4,&H00000000,&H78000000,1,0,0,0,100,100,0,0,3,18,0,5,90,90,0,1\n"
            f"Style: Hook,{FONT},92,&H0000E5FF,&H0000E5FF,&H00000000,&H78000000,1,0,0,0,100,100,0,0,3,20,0,5,80,80,0,1\n"
            f"Style: Cta,{FONT},80,&H00FFFFFF,&H00FFFFFF,&H00000000,&HA0000000,1,0,0,0,100,100,0,0,3,20,0,5,80,80,0,1\n"
            f"Style: Handle,{FONT},54,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,1,0,0,0,100,100,0,0,1,4,2,5,60,60,0,1\n"
            f"Style: Bar,{FONT},10,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")
    ev = []
    for i, (sl, (a, b)) in enumerate(zip(script.slides, times)):
        style = {"hook": "Hook", "cta": "Cta"}.get(sl.kind, "Body")
        max_line = 16 if style == "Hook" else 20
        pop = "" if static else "{\\fscx80\\fscy80\\t(0,120,\\fscx100\\fscy100)}"
        if static or sl.kind != "body" or not voiced[i]:
            body = _wrap(_esc(sl.text), max_line)
        else:
            body = _karaoke(sl.text, voiced[i], max_line)
        ev.append(f"Dialogue: 1,{_ass_time(a)},{_ass_time(b)},{style},,0,0,0,,{{\\pos(540,900)}}{pop}{body}")
        if sl.kind == "cta" and handle:
            ev.append(f"Dialogue: 1,{_ass_time(a)},{_ass_time(b)},Handle,,0,0,0,,{{\\pos(540,1180)\\c{ACTIVE}}}"
                      f"{_esc(handle)}")
    if not static:
        ev += progress_bar_events(times[-1][1])
    return head + "\n".join(ev) + "\n"


def _pan(i: int, d: float) -> str:
    """Slow pan direction per slide (alternating), as crop x/y expressions over t."""
    return [f"x='(iw-ow)*t/{d:.3f}':y='(ih-oh)/2'", f"x='(iw-ow)*(1-t/{d:.3f})':y='(ih-oh)/2'",
            f"x='(iw-ow)/2':y='(ih-oh)*t/{d:.3f}'", f"x='(iw-ow)/2':y='(ih-oh)*(1-t/{d:.3f})'"][i % 4]


def _bg_input(asset: str | None, d: float, offset: float = 0.0) -> list[str]:
    if asset is None:
        return ["-f", "lavfi", "-t", f"{d:.3f}", "-i", f"color=c=0x111827:s={W}x{H}:r={FPS}"]
    if Path(asset).suffix.lower() in IMAGE_EXT:
        return ["-loop", "1", "-framerate", str(FPS), "-t", f"{d:.3f}", "-i", asset]
    return ["-stream_loop", "-1", "-ss", f"{offset:.3f}", "-t", f"{d:.3f}", "-i", asset]


def render_reel(script: ReelScript, assets: list[str], out_path: Path, *, sound: str | None = None,
                logo: str | None = None, handle: str = "", min_duration: float = 0.0, use_voice: bool = True,
                carousel: bool = True, preset: str = "medium") -> dict[str, Any]:
    """Render the reel. Needs a voice (Piper) or a campaign sound so the video has real audio."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="reel-", dir=str(out_path.parent)))
    voiced: list[float] = []
    wavs: list[Path | None] = []
    can_voice = use_voice and tts.available()
    for i, sl in enumerate(script.slides):
        if can_voice:
            wav = tmp / f"s{i}.wav"
            voiced.append(tts.synthesize(sl.spoken(), wav))
            wavs.append(wav)
        else:
            voiced.append(0.0)
            wavs.append(None)
    if not can_voice and not sound:
        raise RuntimeError("reel needs a voiceover (Piper) or a campaign sound file — none available")
    durs = [max(v + 0.35, 1.6) if v else slide_seconds(sl.text, sl.kind) for v, sl in zip(voiced, script.slides)]
    short = min_duration - sum(durs)
    if short > 0:
        durs[-1] += short                       # hold the call-to-action to reach the campaign minimum
    times, t = [], 0.0
    for d in durs:
        times.append((round(t, 3), round(t + d, 3)))
        t += d
    total = t
    ass = out_path.with_suffix(".ass")
    ass.write_text(build_reel_ass(script, times, voiced, handle), encoding="utf-8")

    args: list[str] = []
    bgs = [assets[i % len(assets)] if assets else None for i in range(len(durs))]
    offsets: dict[str, float] = {}
    for bg, d in zip(bgs, durs):
        off = 0.0
        if bg and Path(bg).suffix.lower() in VIDEO_EXT:            # different part of a b-roll for every slide
            vd = float(probe(bg)["format"].get("duration", 0) or 0)
            off = offsets.get(bg, 0.0) % max(vd - d, 0.001) if vd > d else 0.0
            offsets[bg] = off + d
        args += _bg_input(bg, d, off)
    n = len(durs)
    parts = []
    ow, oh = int(W * OVER) // 2 * 2, int(H * OVER) // 2 * 2
    for i, d in enumerate(durs):
        parts.append(f"[{i}:v]scale={ow}:{oh}:force_original_aspect_ratio=increase,crop={ow}:{oh},setsar=1,"
                     f"fps={FPS},trim=duration={d:.3f},setpts=PTS-STARTPTS,crop={W}:{H}:{_pan(i, d)},"
                     f"eq=brightness=-0.05,format=yuv420p[v{i}]")
    parts.append("".join(f"[v{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0[vc]")
    k = n
    vlabel = "[vc]"
    if logo:
        args += ["-i", logo]
        parts.append(f"[{k}:v]scale=220:-1[lg];{vlabel}[lg]overlay=W-w-40:H-h-260[vl]")
        vlabel, k = "[vl]", k + 1
    parts.append(f"{vlabel}ass={_ff_path(ass)},format=yuv420p[vout]")
    # audio: voice per slide padded to the slide length, then optional campaign sound underneath
    alabels = []
    for i, (wav, d) in enumerate(zip(wavs, durs)):
        if wav is not None:
            args += ["-i", str(wav)]
            parts.append(f"[{k}:a]aresample=48000,aformat=channel_layouts=mono,apad,atrim=0:{d:.3f},"
                         f"asetpts=PTS-STARTPTS[a{i}]")
            k += 1
        else:
            parts.append(f"anullsrc=r=48000:cl=mono,atrim=0:{d:.3f}[a{i}]")
        alabels.append(f"[a{i}]")
    parts.append("".join(alabels) + f"concat=n={n}:v=0:a=1[voice]")
    if sound:
        args += ["-stream_loop", "-1", "-i", sound]
        vol = 0.16 if can_voice else 1.0
        parts.append(f"[{k}:a]aresample=48000,aformat=channel_layouts=mono,atrim=0:{total:.3f},volume={vol},"
                     f"afade=t=out:st={max(0, total - 1):.3f}:d=1[bed];[voice][bed]amix=inputs=2:duration=first:"
                     f"normalize=0[mix]")
        alabel = "[mix]"
    else:
        alabel = "[voice]"
    parts.append(f"{alabel}loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[aout]")
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args, "-filter_complex", ";".join(parts),
         "-map", "[vout]", "-map", "[aout]", "-t", f"{total:.3f}", "-c:v", "libx264", "-preset", preset,
         "-crf", "20", "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-movflags", "+faststart", str(out_path)])
    slides_png: list[str] = []
    if carousel:
        slides_png = render_carousel(script, bgs, out_path.with_suffix(""), handle, logo)
    for f in tmp.iterdir():
        f.unlink()
    tmp.rmdir()
    return {"engine": "reels", "format": script.fmt, "slides": n, "duration_s": round(total, 2),
            "voice": bool(can_voice), "sound": bool(sound), "logo": bool(logo), "carousel": slides_png,
            "script_source": script.meta.get("source", "")}


def render_carousel(script: ReelScript, bgs: list[str | None], folder: Path, handle: str = "",
                    logo: str | None = None) -> list[str]:
    """One 1080x1920 PNG per slide (text fully shown) for TikTok/Instagram photo-carousel posts."""
    folder.mkdir(parents=True, exist_ok=True)
    out = []
    for i, (sl, bg) in enumerate(zip(script.slides, bgs)):
        one = ReelScript(script.fmt, [sl])
        ass = folder / f"slide{i + 1}.ass"
        ass.write_text(build_reel_ass(one, [(0.0, 1.0)], [0.0], handle, static=True), encoding="utf-8")
        png = folder / f"slide{i + 1}.png"
        inp = _bg_input(bg, 1.0)
        chain = (f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1,"
                 f"eq=brightness=-0.05[b]")
        extra: list[str] = []
        if logo:
            extra = ["-i", logo]
            chain += f";[1:v]scale=220:-1[lg];[b][lg]overlay=W-w-40:H-h-260[b2]"
            last = "[b2]"
        else:
            last = "[b]"
        run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *inp, *extra, "-filter_complex",
             f"{chain};{last}ass={_ff_path(ass)}[o]", "-map", "[o]", "-frames:v", "1", str(png)])
        ass.unlink()
        out.append(str(png))
    return out
