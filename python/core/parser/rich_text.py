"""Narrative markup helpers.

The Godot client renders a small whitelisted BBCode subset in the Player View
([b], [i], [u], [color=...]). The engine never decides what to highlight; it
only keeps that markup out of fields that must stay plain text, such as object
state, sprite descriptions (image prompts and the sprite cache key) and the
MessageToNewLevel handoff.
"""

import re

_MARKUP_RE = re.compile(r"\[(?:/?[biu]|color=[^\[\]]{1,24}|/color)\]", re.IGNORECASE)


def strip_markup(text):
    """Remove whitelisted narrative tags; non-strings are returned unchanged."""
    if not isinstance(text, str) or "[" not in text:
        return text
    return _MARKUP_RE.sub("", text)
