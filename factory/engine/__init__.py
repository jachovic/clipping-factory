"""ClipForge — the factory's own clip engine (v2).

Built for retention, i.e. views, on paid clipping campaigns (see BADANIE_RYNKU.md):
- jump cuts: dead air and filler sounds removed using the word timestamps (cuts.py)
- framing that follows the speaker per shot, with alternating punch-in zoom (framing.py)
- animated word-by-word captions with emphasis colouring, hook title, progress bar (captions.py)
- one FFmpeg pass per clip (render.py)

The original renderer (production.render_clip) stays as fallback and as the A/B control group.
"""
from .render import render_v2

__all__ = ["render_v2"]
