"""Campaign reels: faceless / slideshow videos for brand campaigns (content types `slideshows`, `ugc-faceless`).

Built from the campaign's own brief and brand assets only:
- script.py: brief -> slide scripts (templates, or Claude when ANTHROPIC_API_KEY is set) + honesty checks
- voice.py:  offline voiceover with Piper (CC0 voice by default)
- render.py: 1080x1920 slideshow video (Ken Burns, animated text, progress bar) + PNG carousel slides
Rules: no fake testimonials or invented personal experience, no numbers/claims that are not in the brief,
the campaign's required hashtags/disclosures go into the caption (QC enforces it)."""
REEL_TYPES = {"slideshows", "ugc-faceless"}
