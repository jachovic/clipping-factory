"""Offline voiceover with Piper TTS. Default voice: en_US 'joe' (CC0 dataset - free for commercial use).

Many Piper voices are trained on NON-commercial datasets (lessac, ryan, hfc_*, alan...). Only voices whose dataset
licence allows commercial use are listed in SAFE_VOICES; set PIPER_VOICE to another path at your own discretion."""
from __future__ import annotations

import logging
import os
import threading
import wave
from pathlib import Path

from ..config import settings

log = logging.getLogger("factory.reels.voice")

HF_BASE = "https://huggingface.co/rhasspy/piper-voices/resolve/main"
SAFE_VOICES = {   # name -> (path in the HF repo, dataset licence)
    "en_US-joe-medium": ("en/en_US/joe/medium", "CC0"),
    "en_US-libritts_r-medium": ("en/en_US/libritts_r/medium", "CC BY 4.0"),
}
DEFAULT_VOICE = "en_US-joe-medium"
_voices: dict[str, object] = {}
_lock = threading.Lock()


def voice_path(name: str | None = None) -> Path:
    env = os.environ.get("PIPER_VOICE", "")
    if env and Path(env).suffix == ".onnx":
        return Path(env)
    name = name or env or DEFAULT_VOICE
    return settings.data_dir / "models" / "piper" / f"{name}.onnx"


def ensure_voice(name: str | None = None) -> Path | None:
    """Download a licence-safe voice on first use (~60 MB). None when unavailable (offline, unknown voice)."""
    p = voice_path(name)
    if p.exists() and p.with_suffix(".onnx.json").exists():
        return p
    key = p.stem
    if key not in SAFE_VOICES:
        return None
    import httpx
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        for suffix in (".onnx", ".onnx.json"):
            dst = p.parent / f"{key}{suffix}"
            tmp = dst.with_name(dst.name + ".part")
            with httpx.stream("GET", f"{HF_BASE}/{SAFE_VOICES[key][0]}/{key}{suffix}", follow_redirects=True,
                              timeout=600) as r:
                r.raise_for_status()
                with tmp.open("wb") as fh:
                    for chunk in r.iter_bytes(1 << 20):
                        fh.write(chunk)
            tmp.replace(dst)
    except Exception as e:  # noqa: BLE001
        log.warning("voice download failed: %s", e)
        return None
    return p


def available() -> bool:
    if os.environ.get("REELS_VOICE", "1") == "0":          # voiceover switched off (reels then need a sound)
        return False
    try:
        import piper  # noqa: F401
    except ImportError:
        return False
    return ensure_voice() is not None


def synthesize(text: str, out_wav: Path, name: str | None = None, speed: float = 1.08) -> float:
    """Write a mono WAV of `text`; returns its duration in seconds. Raises if TTS is unavailable."""
    from piper import PiperVoice
    from piper.config import SynthesisConfig
    p = ensure_voice(name)
    if p is None:
        raise RuntimeError("no Piper voice available")
    with _lock:
        v = _voices.get(str(p))
        if v is None:
            v = _voices[str(p)] = PiperVoice.load(str(p))
    cfg = SynthesisConfig(length_scale=1 / speed)
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    frames = 0
    with wave.open(str(out_wav), "wb") as w:
        first = True
        for chunk in v.synthesize(text, syn_config=cfg):
            if first:
                w.setnchannels(chunk.sample_channels)
                w.setsampwidth(chunk.sample_width)
                w.setframerate(chunk.sample_rate)
                first = False
            w.writeframes(chunk.audio_int16_bytes)
            frames += len(chunk.audio_int16_bytes) // chunk.sample_width
            rate = chunk.sample_rate
    if first:
        raise RuntimeError("TTS produced no audio")
    return frames / rate
