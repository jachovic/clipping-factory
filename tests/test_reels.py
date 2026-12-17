"""Brand reels: honest scripts from the brief, slideshow render, inbox routing and the full produce -> QC path."""
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from factory import campaigns as camp
from factory import pipeline, production
from factory.config import settings
from factory.models import Campaign, Clip, Job, SourceAsset
from factory.reels import script as sc
from factory.reels.render import render_reel

BRIEF = ("PlasticAi (@plasticai) is an iPhone app that shows what you could look like after a\n"
         "cosmetic procedure, before you commit. Take a selfie, pick a procedure (nose job, lip filler, jawline, "
         "chin, and more), and get your AI preview in seconds. Post on TikTok and Instagram. Must tag #ad. "
         "Paid $1.50 per 1K views.")


def _c(**kw):
    base = dict(id=0, brand="", name="PlasticAi: Show the AI glow up", description=BRIEF)
    base.update(kw)
    return SimpleNamespace(**base)


def test_facts_skip_creator_instructions():
    facts = sc.facts_from_brief(BRIEF)
    assert facts[0].startswith("PlasticAi is an iPhone app") and "cosmetic procedure" in facts[0]
    assert not any("Post on" in f or "$" in f or "#ad" in f for f in facts)
    assert sc.product_name(_c()) == "PlasticAi" and sc.brand_handle(BRIEF) == "@plasticai"


def test_honesty_rejects_fake_testimonials_and_invented_numbers():
    bad = sc.ReelScript("x", [sc.Slide("I tried PlasticAi and it changed my life"),
                              sc.Slide("Used by 2 million people"), sc.Slide("Guaranteed results")])
    issues = sc.honesty_issues(bad, BRIEF)
    assert any("first-person" in i for i in issues) and any("2" in i for i in issues)
    assert any("exaggerated" in i for i in issues)
    for seed in range(3):
        good = sc.template_script(_c(), seed=seed)
        assert good is not None and not sc.honesty_issues(good, BRIEF)
        assert good.slides[0].kind == "hook" and good.slides[-1].kind == "cta"


def test_owner_facts_file_feeds_scripts():
    thin = _c(id=777, name="Sena - The Social Layer for the Gym", description="Make videos about Sena.")
    assert sc.template_script(thin) is None                 # nothing honest to say yet
    d = settings.data_dir / "inbox" / "777"
    d.mkdir(parents=True, exist_ok=True)
    (d / "FAKTY.txt").write_text("Sena logs every set you do in the gym\nSena keeps your training streak\n"
                                 "You can share workouts with friends in Sena\n", encoding="utf-8")
    s = sc.template_script(thin, fmt="listicle")
    assert s is not None and len(s.slides) == 5 and "Sena" in s.slides[0].text


def test_reel_mode_and_producible():
    def c(types):
        return Campaign(marketplace="m", external_id="x", raw={"content_types": types})
    assert camp.reel_mode(c(["slideshows"])) == "reels" and camp.producible(c(["slideshows"]))
    assert camp.reel_mode(c(["clipping", "ugc-faceless"])) == "mixed"
    assert camp.reel_mode(c(["clipping"])) == "" and not camp.producible(c(["ugc-with-face"]))
    assert camp.producible(c(["logo"]))


@pytest.fixture
def assets(tmp_path):
    imgs = []
    for k, src in enumerate(("testsrc2=s=1200x800", "smptebars=s=900x1600")):
        p = tmp_path / f"img{k}.png"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", src, "-frames:v", "1", str(p)], check=True)
        imgs.append(p)
    snd = tmp_path / "sound.mp3"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=6", str(snd)],
                   check=True)
    logo = tmp_path / "logo.png"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=300x120", "-frames:v", "1",
                    str(logo)], check=True)
    return imgs, snd, logo


def test_render_reel_with_sound_logo_and_carousel(assets, tmp_path):
    imgs, snd, logo = assets
    script = sc.template_script(_c(), seed=1)
    info = render_reel(script, [str(x) for x in imgs], tmp_path / "r.mp4", sound=str(snd), logo=str(logo),
                       handle="@plasticai", min_duration=12, use_voice=False, preset="ultrafast")
    v, a = production.probe(tmp_path / "r.mp4")["streams"]
    assert (v["width"], v["height"]) == (1080, 1920) and a["codec_type"] == "audio"
    dur = float(production.probe(tmp_path / "r.mp4")["format"]["duration"])
    assert dur >= 12 and abs(dur - info["duration_s"]) < 0.2            # the CTA is held to the campaign minimum
    assert len(info["carousel"]) == len(script.slides) and all(Path(p).exists() for p in info["carousel"])
    from factory.qc import audio_levels, visual_defects
    assert audio_levels(str(tmp_path / "r.mp4"))[0] > -35               # the looped sound fills the whole reel
    assert visual_defects(str(tmp_path / "r.mp4"))[1] < 1.0              # slow pans: still images never "freeze"


def test_render_reel_needs_voice_or_sound(assets, tmp_path):
    with pytest.raises(RuntimeError):
        render_reel(sc.template_script(_c()), [str(assets[0][0])], tmp_path / "x.mp4", use_voice=False)


def test_voiceover_when_voice_model_present(assets, tmp_path, monkeypatch):
    model = Path(__file__).resolve().parents[1] / "data" / "models" / "piper" / "en_US-joe-medium.onnx"
    pytest.importorskip("piper")
    if not model.exists():
        pytest.skip("Piper voice not downloaded on this machine")
    monkeypatch.setenv("REELS_VOICE", "1")
    monkeypatch.setenv("PIPER_VOICE", str(model))
    info = render_reel(sc.template_script(_c()), [str(assets[0][0])], tmp_path / "v.mp4", preset="ultrafast",
                       carousel=False)
    assert info["voice"] and info["duration_s"] > 6


def _reel_campaign(s, types=("slideshows",)):
    c = Campaign(marketplace="internal_test", external_id="reel", name="PlasticAi: Show the AI glow up",
                 description=BRIEF, status="active", platforms=["tiktok"], required_hashtags=["plasticai"],
                 brief_complete=True, raw={"content_types": list(types)})
    s.add(c)
    s.flush()
    return c


def test_inbox_routes_brand_assets_to_reels(s, assets):
    from factory.manager import INBOX, h_inbox
    imgs, snd, logo = assets
    c = _reel_campaign(s)
    d = INBOX / str(c.id)
    d.mkdir(parents=True, exist_ok=True)
    for f in (*imgs, snd, logo):
        (d / f.name).write_bytes(f.read_bytes())
    h_inbox(s, Job(kind="inbox", payload={}))
    kinds = sorted(a.kind for a in s.query(SourceAsset).filter_by(campaign_id=c.id))
    assert kinds == ["image", "image", "sound"]                      # logo.png is not a source
    assert (d / "logo.png").exists()
    jobs = [j.kind for j in s.query(Job)]
    assert "produce_reel" in jobs and "produce_clip" not in jobs


def test_produce_reels_end_to_end(s, assets, monkeypatch):
    imgs, snd, logo = assets
    c = _reel_campaign(s)
    for f, kind in ((imgs[0], "image"), (imgs[1], "image"), (snd, "sound")):
        production.ingest_source(s, f, rights="Brand asset pack from the campaign brief (test)", campaign_id=c.id,
                                 kind=kind)
    s.commit()
    out = pipeline.produce_reels(s, c.id, n=2)
    reels = s.query(Clip).filter_by(campaign_id=c.id, engine="reels").all()
    assert len(reels) == 2 and all(r.status in ("qc_approved", "qc_rejected") for r in reels), out
    assert all("#ad" in r.caption and "#plasticai" in r.caption for r in reels)
    assert reels[0].variant != reels[1].variant or reels[0].source_id != reels[1].source_id   # variety
    assert all(r.status == "qc_approved" for r in reels), [[x for x in r.qc_report["checks"] if not x["ok"]]
                                                           for r in reels]
    assert reels[0].moment_breakdown["reel"]["carousel"]


def test_qc_rejects_reel_with_dishonest_script(s, assets):
    from factory import qc
    imgs, snd, _ = assets
    c = _reel_campaign(s)
    for f, kind in ((imgs[0], "image"), (snd, "sound")):
        production.ingest_source(s, f, rights="Brand asset pack from the campaign brief (test)", campaign_id=c.id,
                                 kind=kind)
    s.commit()
    pipeline.produce_reels(s, c.id, n=1)
    reel = s.query(Clip).filter_by(campaign_id=c.id, engine="reels").one()
    reel.moment_breakdown = {**reel.moment_breakdown,
                             "script": reel.moment_breakdown["script"] + [{"text": "I tried it and lost 10 kg",
                                                                           "voice": "", "kind": "body"}]}
    report = qc.run_qc(s, reel)
    assert report["decision"] == "reject" and "reel_honest_script" in report["mandatory_failures"]


def test_clipforge_overlays_campaign_logo(s, assets, tmp_path, monkeypatch):
    imgs, _, logo = assets
    src_mp4 = tmp_path / "src.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=1280x720:d=20", "-f", "lavfi",
                    "-i", "sine=frequency=300:duration=20", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
                    "-shortest", str(src_mp4)], check=True)
    c = Campaign(marketplace="internal_test", external_id="logo", name="Logo", status="active", platforms=["tiktok"],
                 brief_complete=True, raw={"content_types": ["logo"]})
    s.add(c)
    s.flush()
    d = settings.data_dir / "inbox" / str(c.id)
    d.mkdir(parents=True, exist_ok=True)
    (d / "logo.png").write_bytes(logo.read_bytes())
    monkeypatch.setenv("CLIP_ENGINE", "v1")                 # even when v1 is forced, a logo campaign needs ClipForge
    src = production.ingest_source(s, src_mp4, rights="synthetic test media generated by ffmpeg", campaign_id=c.id)
    text = "Why does nobody talk about this? Here is the secret strategy. It is actually simple.".split()
    src.transcript = {"language": "en", "words": [{"w": text[i % len(text)], "s": 1 + i * 0.4, "e": 1.3 + i * 0.4,
                                                    "p": 0.9} for i in range(40)]}
    clip = production.produce_local(s, src, c, n=1)[0]
    assert clip.status == "rendered" and clip.engine == "clipforge" and clip.moment_breakdown["edit"]["logo"]


def test_logo_required_is_enforced_by_qc(s, assets):
    imgs, snd, logo = assets
    c = _reel_campaign(s)
    c.raw = {**c.raw, "requirements": {"logo_required": True}}
    for f, kind in ((imgs[0], "image"), (snd, "sound")):
        production.ingest_source(s, f, rights="Brand asset pack from the campaign brief (test)", campaign_id=c.id,
                                 kind=kind)
    s.commit()
    pipeline.produce_reels(s, c.id, n=1)
    no_logo = s.query(Clip).filter_by(campaign_id=c.id, engine="reels").one()
    assert no_logo.status == "qc_rejected" and "brand_logo" in no_logo.qc_report["mandatory_failures"]
    d = settings.data_dir / "inbox" / str(c.id)
    d.mkdir(parents=True, exist_ok=True)
    (d / "logo.png").write_bytes(logo.read_bytes())
    pipeline.produce_reels(s, c.id, n=1)
    with_logo = s.query(Clip).filter(Clip.campaign_id == c.id, Clip.id != no_logo.id).one()
    assert with_logo.status == "qc_approved", with_logo.qc_report["mandatory_failures"]
