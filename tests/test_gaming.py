"""Gaming/streamer clips: facecam detection, split layout (cam top, gameplay bottom), source modes and QC."""
import subprocess
from pathlib import Path

import pytest

from factory import production, qc
from factory.engine import gaming, music
from factory.engine.render import render_v2
from factory.models import Campaign, Clip

W, H = 1280, 720
CAM = (24, 504, 256, 192)          # overlay box incl. its 4 px frame, source pixels (bottom-left corner)


@pytest.fixture(scope="module")
def stream(tmp_path_factory):
    """12 s 'stream': chaotic moving gameplay + a static webcam box with a frame in the bottom-left corner."""
    out = tmp_path_factory.mktemp("stream") / "stream.mp4"
    x, y, cw, ch = CAM
    subprocess.run(["ffmpeg", "-y", "-v", "error",
                    "-f", "lavfi", "-i", "life=s=640x360:mold=10:r=25:ratio=0.12:death_color=#203050:"
                                         "life_color=#e0c040,scale=1280:720:flags=neighbor",
                    "-f", "lavfi", "-i", f"testsrc=s={cw - 8}x{ch - 8}:r=25",
                    "-f", "lavfi", "-i", "sine=f=220:d=12",
                    "-filter_complex", f"[1:v]pad={cw}:{ch}:4:4:color=#9040ff[cam];[0:v][cam]overlay={x}:{y},"
                                       "format=yuv420p[v]",
                    "-map", "[v]", "-map", "2:a", "-t", "12", "-c:v", "libx264", "-preset", "ultrafast",
                    "-c:a", "aac", str(out)], check=True)
    return str(out)


def _fake_face(monkeypatch, box=None, jitter=0, size=30):
    """Pretend the Haar detector sees a face in the middle of the webcam box (analysis frames are 640 px wide)."""
    x, y, cw, ch = box or CAM
    s = 640 / W
    cx, cy = (x + cw / 2) * s, (y + ch / 2.2) * s
    calls = {"n": 0}

    def detect(frame):
        calls["n"] += 1
        dx = (calls["n"] % 5) * jitter
        return [(int(cx - size / 2 + dx), int(cy - size / 2), size, size)]
    monkeypatch.setattr(gaming, "_detect_faces", detect)


def test_find_facecam_box_matches_overlay(stream, monkeypatch):
    _fake_face(monkeypatch)
    cam = gaming.find_facecam(stream, 1, 11, W, H)
    assert cam is not None and cam.borders >= 3
    x, y, cw, ch = CAM
    assert abs(cam.x - x / W) < 0.01 and abs(cam.y - y / H) < 0.015
    assert abs(cam.w - cw / W) < 0.015 and abs(cam.h - ch / H) < 0.02


def test_no_facecam_when_face_missing_wandering_or_full_frame(stream, monkeypatch):
    monkeypatch.setattr(gaming, "_detect_faces", lambda frame: [])
    assert gaming.find_facecam(stream, 1, 11, W, H) is None
    _fake_face(monkeypatch, jitter=40)                     # a face moving around: a vlog, not a webcam overlay
    assert gaming.find_facecam(stream, 1, 11, W, H) is None
    _fake_face(monkeypatch, size=200)                      # a big face: talking head, speech framing handles it
    assert gaming.find_facecam(stream, 1, 11, W, H) is None


def test_split_geometry_keeps_cam_aspect_and_avoids_showing_it_twice():
    cam = gaming.FaceCam(0.02, 0.70, 0.20, 0.267, 0.05, 1.0, 4)
    geo = gaming.split_geometry(cam, 1920, 1080)
    assert geo["top_h"] + geo["bottom_h"] == 1920 and 520 <= geo["top_h"] <= 860
    cw, ch, cx, cy = geo["cam_crop"]
    assert abs(cw / ch - 1080 / geo["top_h"]) < 0.02                 # no stretching
    assert cx >= 0.02 * 1920 and cx + cw <= 0.22 * 1920 + 1           # inside the cam box
    gw, gh, gx, _ = geo["game_crop"]
    assert abs(gw / gh - 1080 / geo["bottom_h"]) < 0.02
    assert gx >= 0.22 * 1920 - 0.3 * 0.2 * 1920                       # the game crop doesn't repeat the cam
    # a centred cam that cannot be avoided: the crop stays central rather than flying to a side
    mid = gaming.split_geometry(gaming.FaceCam(0.42, 0.05, 0.16, 0.2, 0.04, 1.0, 4), 1920, 1080)
    gx2 = mid["game_crop"][2]
    assert 0.2 * 1920 - mid["game_crop"][0] / 2 <= gx2 + 1


def test_render_split_layout(stream, monkeypatch, tmp_path):
    _fake_face(monkeypatch)
    words = [{"w": w, "s": 2 + i * 0.4, "e": 2.3 + i * 0.4, "p": 0.95}
             for i, w in enumerate("no way he jumped the whole bridge chat".split())]
    m = production.Moment(start=1.5, end=6.0, text="", words=words, score=80, breakdown={"mode": "speech"},
                          hook="He jumped the whole bridge")
    out = tmp_path / "split.mp4"
    edit = render_v2(stream, m, out, style={"preset": "ultrafast"})
    assert edit["layout"] == "split" and edit["facecam"] is not None
    v = next(s for s in production.probe(str(out))["streams"] if s["codec_type"] == "video")
    assert (int(v["width"]), int(v["height"])) == (1080, 1920)
    ass = out.with_suffix(".ass").read_text()
    hook_margin = int(ass.split("Style: Hook,")[1].split("\n")[0].split(",")[-2])
    assert 300 < hook_margin < 860                                     # hook on the seam, not over the face
    # layout can be switched off
    edit2 = render_v2(stream, m, tmp_path / "off.mp4", style={"preset": "ultrafast", "layout": "off"})
    assert edit2["layout"] != "split" and edit2["facecam"] is None


def test_source_mode_uses_category_first():
    dylan = Campaign(marketplace="t", external_id="d", name="$5,000 Dylan Page GTA VI Marathon Campaign", category="GTA",
                     description="Clip Dylan Page's 120-hour GTA 6 marathon, live on YouTube!")
    poker = Campaign(marketplace="t", external_id="p", name="CoinPoker | Poker Highlights Only", category="Poker",
                     description="Clip the best hands from our live poker streams")
    life = Campaign(marketplace="t", external_id="l", name="Jake's clips", category="Lifestyle",
                    description="Clip his best performance moments")
    sound = Campaign(marketplace="t", external_id="s", name='GTA VI "Things" Music Campaign', category="Gaming",
                     description="Add this song to GTA content, official audio from 2:34")
    talk = [{}] * 200
    assert music.source_mode(dylan, talk, 60) == "speech" and music.source_mode(dylan, [], 60) == "action"
    assert music.source_mode(poker, talk, 60) == "speech"
    assert music.source_mode(life, talk, 60) == "speech"
    assert music.source_mode(sound, [], 60) == "action"      # the source is gameplay; the sound is added on-platform
    assert music.source_mode(Campaign(marketplace="t", external_id="m", name="X", category="Music"), talk, 60) == "music"


def test_requires_streamer():
    yes = ["Clips must show Dylan and include #DylanPage in the caption.",
           "Every clip must include KreekCraft's overlay and drive viewers back to his livestream!",
           "Keep the facecam visible."]
    no = ["Clips must include the Lucky Latvian CTA.", "Videos must include #ad", "Must have our logo bottom-right.",
          "Clip any streamer posting for GTA VI and add our logo on it!"]
    for d in yes:
        assert gaming.requires_streamer(Campaign(marketplace="t", external_id="y", name="n", description=d)), d
    for d in no:
        assert not gaming.requires_streamer(Campaign(marketplace="t", external_id="n", name="n", description=d)), d


def test_qc_streamer_visible(s, stream):
    c = Campaign(marketplace="internal_test", external_id="dyl", name="Dylan GTA", category="GTA", status="active",
                 platforms=["tiktok"], brief_complete=True, description="Clips must show Dylan.")
    s.add(c)
    s.flush()
    src = production.ingest_source(s, stream, rights="synthetic test media generated by ffmpeg", campaign_id=c.id)
    clip = Clip(campaign_id=c.id, source_id=src.id, engine="clipforge", start_s=1, end_s=9, path=stream,
                status="rendered", moment_breakdown={"mode": "speech", "edit": {"layout": "fit", "framing": "fit"}})
    s.add(clip)
    s.flush()
    checks = {x["check"]: x for x in qc.run_qc(s, clip)["checks"]}
    assert checks["streamer_visible"]["ok"] is False and not checks["streamer_visible"]["mandatory"]
    clip.moment_breakdown = {"mode": "speech", "edit": {"layout": "split", "framing": "split"}}
    checks = {x["check"]: x for x in qc.run_qc(s, clip)["checks"]}
    assert checks["streamer_visible"]["ok"] is True
    assert Path(stream).exists()


def test_produce_local_gaming_campaign_uses_split_layout(s, stream, monkeypatch):
    _fake_face(monkeypatch)
    c = Campaign(marketplace="internal_test", external_id="gta", name="Streamer GTA VI marathon", category="GTA",
                 status="active", platforms=["tiktok"], brief_complete=True, min_duration_s=8, max_duration_s=30)
    s.add(c)
    s.flush()
    src = production.ingest_source(s, stream, rights="synthetic test media generated by ffmpeg", campaign_id=c.id)
    src.transcript = {"language": "en", "words": []}           # gameplay with no talking -> action mode
    clip = production.produce_local(s, src, c, n=1)[0]
    assert clip.status == "rendered" and clip.engine == "clipforge"
    edit = clip.moment_breakdown["edit"]
    assert edit["layout"] == "split" and edit["mode"] == "action" and clip.end_s <= 12.0
    # a podcast campaign never gets split, even with a 'facecam' found
    pod = Campaign(marketplace="internal_test", external_id="pod", name="Podcast", category="Podcasts",
                   status="active", platforms=["tiktok"], brief_complete=True)
    s.add(pod)
    s.flush()
    src2 = production.ingest_source(s, stream, rights="synthetic test media generated by ffmpeg", campaign_id=pod.id)
    src2.transcript = {"language": "en", "words": []}
    clip2 = production.produce_local(s, src2, pod, n=1)[0]
    assert (clip2.moment_breakdown.get("edit") or {}).get("layout") != "split"
