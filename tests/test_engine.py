"""ClipForge v2: jump-cut planning, caption retiming/animation, per-shot framing, full render and A/B routing."""
import subprocess

import pytest

from factory import production
from factory.engine import captions, cuts, framing
from factory.engine.render import render_v2
from factory.models import Campaign, Experiment


def _w(word, s, e):
    return {"w": word, "s": s, "e": e, "p": 0.9}


def test_plan_cuts_removes_pauses_and_fillers():
    words = [_w("Here", 0.0, 0.3), _w("is", 0.35, 0.6), _w("um", 1.5, 1.8), _w("the", 3.0, 3.2),
             _w("secret", 3.25, 3.7)]
    segs, kept = cuts.plan_cuts(words, 0.0, 4.0, pad=0.05, min_seg=0.1)
    assert [w["w"] for w in kept] == ["Here", "is", "the", "secret"]
    assert len(segs) == 2
    assert segs[0][1] < 1.0 and segs[1][0] > 2.5          # the 2.4 s pause with the filler is gone
    assert cuts.kept_duration(segs) < 1.6


def test_plan_cuts_respects_min_duration():
    words = [_w(f"w{i}", i * 2.0, i * 2.0 + 0.3) for i in range(10)]       # 0.3 s of speech every 2 s
    segs, _ = cuts.plan_cuts(words, 0.0, 20.0, min_duration=15.0)
    assert cuts.kept_duration(segs) >= 15.0


def test_retime_maps_to_cut_timeline():
    words = [_w("a", 0.0, 0.3), _w("b", 5.0, 5.3)]
    segs = [(0.0, 0.4), (4.9, 5.4)]
    rt = cuts.retime(words, segs)
    assert rt[0]["s"] == 0.0 and abs(rt[1]["s"] - 0.5) < 1e-6         # 0.4 kept + 0.1 into the 2nd shot
    # a word whose start was nudged out of the shot by cut snapping still gets its caption
    rt = cuts.retime([_w("late", 4.85, 5.2)], segs)
    assert len(rt) == 1 and abs(rt[0]["s"] - 0.4) < 1e-6


def test_snap_to_quiet_moves_cuts_into_silence():
    env = [1.0] * 300                       # 3 s at 10 ms, loud everywhere ...
    for i in range(108, 112):
        env[i] = 0.0                        # ... except a gap at 1.08-1.12 s
    segs = cuts.snap_to_quiet([(0.0, 1.0), (1.5, 3.0)], env, origin=0.0)
    assert abs(segs[0][1] - 1.08) < 0.011    # the first shot now ends in the silence, not mid-syllable
    assert segs[0][0] == 0.0 and segs[1][1] == 3.0   # clip edges untouched


def test_hook_lines_balanced_and_bounded():
    text, size = captions.hook_lines("Nobody talks about this")
    assert text.count("\\N") == 1 and size == 64
    long = "word " * 40
    text, size = captions.hook_lines(long)
    assert size == 54 and text.count("\\N") <= 2 and text.endswith("…")


def test_caption_groups_and_emphasis():
    words = [_w("Make", 0, .2), _w("$500", .25, .5), _w("fast.", .55, .8), _w("Then", .9, 1.0)]
    g = captions.group_words(words)
    assert [len(x) for x in g] == [3, 1]                  # sentence end closes the group
    assert captions.is_emphasis("$500") and captions.is_emphasis("secret") and not captions.is_emphasis("the")
    ass = captions.build_ass_v2(words, 1.2, "hook", {})
    assert "\\t(0,90" in ass and captions.EMPHASIS in ass and "\\clip(0,0,1080,1920)" in ass and "HOOK" in ass


def _samples(xs, step=0.5, t0=0.25, second=None):
    out = []
    for i, x in enumerate(xs):
        faces = [(x, 0.4, 1000.0)] + ([(second, 0.4, 900.0)] if second is not None else [])
        out.append((t0 + i * step, faces))
    return out


def test_plan_shots_follows_face_and_punches_in():
    samples = _samples([0.3, 0.3, 0.32, 0.3, 0.7, 0.71, 0.7, 0.7])
    mode, shots = framing.plan_shots("x.mp4", [(0, 2), (2, 4)], 1920, 1080, samples=samples)
    assert mode == "crop"
    assert abs(shots[0].cx - 0.3) < 0.03 and abs(shots[1].cx - 0.7) < 0.03
    assert shots[0].zoom == 1.0 and shots[1].zoom > 1.0
    assert len(shots[0].track) == 1                      # 0.30 -> 0.32 is inside the dead zone: no camera move


def test_plan_shots_pans_with_moving_speaker():
    samples = _samples([0.2, 0.3, 0.4, 0.5, 0.6, 0.7])
    _, shots = framing.plan_shots("x.mp4", [(0, 3)], 1920, 1080, samples=samples)
    track = shots[0].track
    assert len(track) >= 4 and track[0][1] < 0.35 and track[-1][1] > 0.6
    expr = framing.x_expr(track, 0.5)
    from math import isclose
    # evaluate the FFmpeg expression with Python to check the camera path (if/lt -> conditional)
    def ev(tt):
        e = expr.replace("if(", "_if(").replace("lt(", "_lt(")
        return eval(e, {"_if": lambda c, a, b: a if c else b, "_lt": lambda a, b: a < b, "t": tt})
    assert isclose(ev(0.0), track[0][1]) and isclose(ev(10.0), track[-1][1])
    assert track[0][1] <= ev(1.0) <= track[-1][1]


def test_plan_shots_two_people_falls_back_to_fit():
    mode, _ = framing.plan_shots("x.mp4", [(0, 2), (2, 4)], 1920, 1080,
                                 samples=_samples([0.3] * 8, second=0.7))
    assert mode == "fit"


def test_plan_shots_no_faces_and_vertical():
    assert framing.plan_shots("x.mp4", [(0, 2)], 1920, 1080, samples=[(0.25, []), (0.75, [])])[0] == "fit"
    assert framing.plan_shots("x.mp4", [(0, 2)], 1080, 1920, samples=[])[0] == "fill"


@pytest.fixture
def source(tmp_path):
    p = tmp_path / "src.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=1280x720:d=30", "-f", "lavfi",
                    "-i", "sine=frequency=300:duration=30", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
                    "-shortest", str(p)], check=True)
    return p


def _paused_words(n=30, t0=2.0):
    text = "Why does nobody talk about this? um Here is the secret strategy that works.".split()
    out, t = [], t0
    for i in range(n):
        out.append(_w(text[i % len(text)], round(t, 2), round(t + 0.3, 2)))
        t += 0.4 if i % 5 else 1.5
    return out, t


def test_render_v2_cuts_and_outputs_vertical(source, tmp_path):
    words, end = _paused_words()
    m = production.Moment(start=2.0, end=end, text="", words=words, hook="Nobody talks about this")
    info = render_v2(str(source), m, tmp_path / "o.mp4", style={"preset": "ultrafast"})
    v, a = [x for x in production.probe(tmp_path / "o.mp4")["streams"]]
    assert (v["width"], v["height"]) == (1080, 1920) and a["codec_type"] == "audio"
    dur = float(production.probe(tmp_path / "o.mp4")["format"]["duration"])
    assert info["cut_s"] > 3 and abs(dur - info["kept_s"]) < 0.3 and info["shots"] > 1


def test_engine_routing(s, monkeypatch):
    monkeypatch.delenv("CLIP_ENGINE", raising=False)
    assert production.choose_engine(s, 1) == "clipforge"                     # default: new engine
    from factory.growth import ENGINE_EXPERIMENT
    s.add(Experiment(**ENGINE_EXPERIMENT))
    s.flush()
    assert {production.choose_engine(s, i) for i in (1, 2)} == {"clipforge", "local"}   # 50/50 while testing
    from factory.ops import set_flag
    set_flag(s, "pref_engine", "local")
    assert production.choose_engine(s, 2) == "local"                         # concluded test wins
    monkeypatch.setenv("CLIP_ENGINE", "v2")
    assert production.choose_engine(s, 3) == "clipforge"                     # explicit override


def test_produce_local_uses_clipforge_and_falls_back(s, source, monkeypatch):
    monkeypatch.setenv("CLIP_ENGINE", "v2")
    c = Campaign(marketplace="internal_test", external_id="cf", name="CF", status="active", platforms=["tiktok"],
                 brief_complete=True)
    s.add(c)
    s.flush()
    src = production.ingest_source(s, source, rights="synthetic test media generated by ffmpeg", campaign_id=c.id)
    words, _ = _paused_words(40)
    src.transcript = {"language": "en", "words": words}
    clip = production.produce_local(s, src, c, n=1)[0]
    assert clip.status == "rendered" and clip.engine == "clipforge" and "edit" in clip.moment_breakdown
    import factory.engine as eng

    def boom(*a, **k):
        raise RuntimeError("filter graph exploded")
    monkeypatch.setattr(eng, "render_v2", boom)
    clip2 = production.produce_local(s, src, c, n=1, skip_used=False)[0]
    assert clip2.status == "rendered" and clip2.engine == "local"           # v1 fallback, never a lost clip
