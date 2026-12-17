"""ClipForge non-speech mode: beat tracking, drop detection, bar-aligned shots and continuous-audio renders."""
import subprocess
import wave

import numpy as np
import pytest

from factory import production, qc
from factory.engine import music
from factory.engine.render import render_v2
from factory.models import Campaign

KICK_T0, PERIOD = 0.1, 0.5          # 120 BPM, first kick at 0.1 s


@pytest.fixture(scope="module")
def song(tmp_path_factory):
    """60 s synthetic track: quiet verse with kicks, a loud 'drop' (bass + hats) from 30 s to 50 s."""
    d = tmp_path_factory.mktemp("song")
    sr, dur = 22050, 60.0
    t = np.arange(int(sr * dur)) / sr
    y = 0.02 * np.sin(2 * np.pi * 220 * t)                                  # pad
    kick_len = int(0.12 * sr)
    kt = np.arange(kick_len) / sr
    kick = np.sin(2 * np.pi * (60 + 90 * np.exp(-kt * 30)) * kt) * np.exp(-kt * 25)
    rng = np.random.default_rng(1)
    hat = rng.standard_normal(int(0.03 * sr)) * np.exp(-np.arange(int(0.03 * sr)) / (0.006 * sr))
    k = KICK_T0
    while k < dur - 0.2:
        i = int(k * sr)
        drop = 30 <= k < 50
        y[i:i + kick_len] += kick * (0.9 if drop else 0.35)
        if drop:
            j = int((k + PERIOD / 2) * sr)
            y[j:j + len(hat)] += hat * 0.15
        k += PERIOD
    in_drop = (t >= 30) & (t < 50)
    y[in_drop] += 0.25 * np.sign(np.sin(2 * np.pi * 55 * t[in_drop]))     # bass
    y = np.clip(y / np.abs(y).max() * 0.9, -1, 1)
    wav = d / "song.wav"
    with wave.open(str(wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes((y * 32767).astype(np.int16).tobytes())
    out = d / "song.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=25:d={dur}",
                    "-i", str(wav), "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", str(out)],
                   check=True)
    return str(out)


def _kick_err(times):
    return max(min(abs(x - (KICK_T0 + k * PERIOD)) for k in range(130)) for x in times)


def test_beats_tempo_and_phase(song):
    an = music.analyze(song)
    bpm, grid = music.beats(an, 10, 50)
    assert 118 <= bpm <= 122
    assert len(grid) >= 70
    assert _kick_err(grid) < 0.04          # every beat lands on a kick (within ~one video frame)


def test_detect_finds_the_drop_and_snaps_to_bars(song):
    c = Campaign(marketplace="t", external_id="m", name="Artist X - New Single | Music Clipping", category="Music")
    ms = music.detect(song, c, [], "music", n=1, min_len=12, max_len=30)
    assert ms, "no moment found"
    m = ms[0]
    assert 27 <= m.start <= 32 and m.end <= 52          # the drop, starting one beat early as a pickup
    assert m.breakdown["mode"] == "music" and 118 <= m.breakdown["bpm"] <= 122
    grid = m.breakdown["beats"]
    assert abs(grid[0] - m.start) < 1e-6 and abs(grid[-1] - m.end) < 1e-6
    assert (len(grid) - 1) % 4 == 0                      # ends on a bar line
    assert m.words == [] and m.hook == "Artist X - New Single"
    shots = music.bar_shots(m)
    assert shots[0][0] == m.start and shots[-1][1] == m.end
    assert all(abs(a[1] - b[0]) < 1e-9 for a, b in zip(shots, shots[1:]))     # contiguous: nothing cut out
    assert all(3.5 <= b - a <= 4.5 for a, b in shots[:-1])                      # 2 bars at 120 BPM = 4 s


def test_source_mode():
    music_c = Campaign(marketplace="t", external_id="1", name="Drake - Song", category="Music")
    game_c = Campaign(marketplace="t", external_id="2", name="Fortnite highlights", category="Gaming")
    talk_c = Campaign(marketplace="t", external_id="3", name="Podcast clips", category="Entertainment")
    talk = [{"w": "x", "s": i * 0.4, "e": i * 0.4 + 0.3, "p": 0.9} for i in range(150)]
    assert music.source_mode(music_c, [], 60) == "music"
    assert music.source_mode(game_c, talk[:10], 60) == "action"
    assert music.source_mode(talk_c, talk, 60) == "speech"


def test_render_music_clip_keeps_audio_continuous(song, tmp_path):
    an = music.analyze(song)
    c = Campaign(marketplace="t", external_id="m2", name="Artist X - New Single", category="Music")
    m = music.detect(song, c, [], "music", n=1, min_len=12, max_len=24, analysis=an)[0]
    out = tmp_path / "music.mp4"
    edit = render_v2(song, m, out, style={"preset": "ultrafast"})
    assert edit["mode"] == "music" and edit["cut_s"] == 0 and edit["shots"] >= 3
    dur = float(production.probe(str(out))["format"]["duration"])
    assert abs(dur - (m.end - m.start)) < 0.15            # nothing removed from the song
    ass = out.with_suffix(".ass").read_text()
    assert ",Cap," not in ass.split("[Events]")[1]         # no guessed lyrics on screen


def test_produce_local_music_campaign_end_to_end(s, song):
    c = Campaign(marketplace="internal_test", external_id="mus", name="Artist X - New Single", category="Music",
                 status="active", platforms=["tiktok"], brief_complete=True, min_duration_s=10, max_duration_s=30)
    s.add(c)
    s.flush()
    src = production.ingest_source(s, song, rights="synthetic test media generated by numpy/ffmpeg", campaign_id=c.id)
    # whisper "hears" low-confidence words in music: they must not become captions
    src.transcript = {"language": "en", "words": [{"w": "uh", "s": 31.0, "e": 31.3, "p": 0.2}]}
    clip = production.produce_local(s, src, c, n=1)[0]
    assert clip.status == "rendered" and clip.engine == "clipforge"
    mb = clip.moment_breakdown
    assert mb["mode"] == "music" and mb["edit"]["mode"] == "music" and mb["edit"]["cut_s"] == 0
    rep = qc.run_qc(s, clip)
    names = {x["check"]: x for x in rep["checks"]}
    assert "captions_present" not in names and "ends_on_sentence" not in names
    assert names["cut_on_beat"]["ok"]
