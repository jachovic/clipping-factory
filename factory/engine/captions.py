"""Animated captions for ClipForge: word-by-word pop, emphasis colouring, hook title, progress bar (one ASS file)."""
from __future__ import annotations

import re
from typing import Any

from ..production import CURIOSITY, EMOTION, FONT, SURPRISE, VALUE, _ass_time, _esc

WHITE = "&H00FFFFFF&"
ACTIVE = "&H0000E5FF&"      # yellow (BGR) — the word being spoken
EMPHASIS = "&H0055FF55&"    # green — numbers, money and charged words stay coloured for the whole group
_EMPH_WORDS = {w for w in CURIOSITY | EMOTION | SURPRISE | VALUE if " " not in w}
_SENT_END = re.compile(r"[.!?…]$")


def is_emphasis(word: str) -> bool:
    w = re.sub(r"[^\w%$€£]", "", word.lower())
    return bool(w) and (w in _EMPH_WORDS or bool(re.search(r"\d", w)) or any(c in w for c in "%$€£"))


def group_words(words: list[dict[str, Any]], max_words: int = 3, max_chars: int = 18) -> list[list[dict[str, Any]]]:
    """Short groups that never run across a sentence end or a long pause (a cut)."""
    groups: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    for w in words:
        if cur and (w["s"] - cur[-1]["e"] > 0.6 or len(" ".join(x["w"] for x in cur + [w])) > max_chars):
            groups.append(cur)
            cur = []
        cur.append(w)
        if len(cur) >= max_words or _SENT_END.search(w["w"]) or w["w"].endswith(","):
            groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)
    return groups


def _word(x: dict[str, Any], active: bool) -> str:
    t = _esc(x["w"].upper())
    if active:
        return f"{{\\c{ACTIVE}\\fscx112\\fscy112}}{t}{{\\c{WHITE}\\fscx100\\fscy100}}"
    if is_emphasis(x["w"]):
        return f"{{\\c{EMPHASIS}}}{t}{{\\c{WHITE}}}"
    return t


def hook_lines(text: str, max_line: int = 22) -> tuple[str, int]:
    """Balanced line breaks (ASS \\N) for the title hook, plus a font size that keeps it to <= 3 lines."""
    words = _esc(text.upper()).split()
    total = len(" ".join(words))
    size, per_line = 64, max_line
    if total > 2 * max_line:                 # smaller font fits ~26 chars per line, at most 3 lines
        size, per_line = 54, int(max_line * 64 / 54)
        while len(words) > 1 and len(" ".join(words)) > 3 * per_line:
            words = words[:-1]
        if len(" ".join(words)) < total:
            words[-1] = words[-1].rstrip(",.;:") + "…"
        total = len(" ".join(words))
    n_lines = max(1, min(3, -(-total // per_line)))
    target = total / n_lines
    lines, cur = [], []
    for w in words:
        if cur and len(lines) < n_lines - 1 and len(" ".join(cur + [w])) > target + 3:
            lines.append(" ".join(cur))
            cur = []
        cur.append(w)
    lines.append(" ".join(cur))
    return "\\N".join(lines), size


def build_ass_v2(words: list[dict[str, Any]], duration: float, hook: str | None, style: dict[str, Any] | None = None
                 ) -> str:
    """`words` are already on the clip timeline (0 = first frame)."""
    style = style or {}
    fs = style.get("font_size", 80)
    margin_v = style.get("margin_v", 560)
    hook_v = style.get("hook_margin_v", 250)
    head = (f"[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\nWrapStyle: 0\n\n"
            "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
            "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
            "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
            f"Style: Cap,{FONT},{fs},&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,1,0,0,0,100,100,0,0,1,7,3,2,70,70,{margin_v},1\n"
            f"Style: Hook,{FONT},64,&H00FFFFFF,&H00FFFFFF,&H00000000,&HC8000000,1,0,0,0,100,100,0,0,3,5,0,8,70,70,{hook_v},1\n"
            f"Style: Bar,{FONT},10,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")
    lines = []
    if hook:
        hook_end = min(3.0, max(1.5, duration * 0.4))
        text, size = hook_lines(hook)
        lines.append(f"Dialogue: 3,{_ass_time(0)},{_ass_time(hook_end)},Hook,,0,0,0,,"
                     f"{{\\fs{size}\\fad(80,250)\\fscx70\\fscy70\\t(0,140,\\fscx100\\fscy100)}}{text}")
    groups = group_words(words, style.get("words_per_caption", 3))
    for gi, g in enumerate(groups):
        nxt = groups[gi + 1][0]["s"] if gi + 1 < len(groups) else None
        g_end = g[-1]["e"] if nxt is None or nxt - g[-1]["e"] > 0.35 else nxt    # no flicker across tiny gaps
        for k, w in enumerate(g):
            st = w["s"]
            en = g[k + 1]["s"] if k + 1 < len(g) else g_end
            pop = "{\\fscx78\\fscy78\\t(0,90,\\fscx100\\fscy100)}" if k == 0 else ""   # the group pops in once
            txt = " ".join(_word(x, x is w) for x in g)
            lines.append(f"Dialogue: 1,{_ass_time(st)},{_ass_time(max(en, st + 0.05))},Cap,,0,0,0,,{pop}{txt}")
    if style.get("progress_bar", True) and duration > 0:
        lines += progress_bar_events(duration)
    return head + "\n".join(lines) + "\n"


def progress_bar_events(duration: float, style_name: str = "Bar") -> list[str]:
    """Thin bar that grows left→right: an animated rectangular clip over a full-width box (needs a `Bar` style)."""
    y, hgt = 1900, 12
    box = f"{{\\p1}}m 0 0 l 1080 0 1080 {hgt} 0 {hgt}{{\\p0}}"
    ms = int(duration * 1000)
    return [f"Dialogue: 2,{_ass_time(0)},{_ass_time(duration)},{style_name},,0,0,0,,"
            f"{{\\an7\\pos(0,{y})\\1c&H000000&\\1a&H90&}}{box}",
            f"Dialogue: 2,{_ass_time(0)},{_ass_time(duration)},{style_name},,0,0,0,,"
            f"{{\\an7\\pos(0,{y})\\1c{ACTIVE}\\clip(0,0,1,1920)\\t(0,{ms},\\clip(0,0,1080,1920))}}{box}"]
