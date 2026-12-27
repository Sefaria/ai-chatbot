"""Tolerant parsing of model output, and text cleaning for prompt blocks."""

from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter

_BRACKETS = str.maketrans({"<": "‹", ">": "›"})


def clean_text(value: str) -> str:
    """Make free text safe to place in a prompt: no control characters, no line breaks, no tags.

    Whitespace and control characters collapse to single spaces (or vanish), and angle brackets
    become single guillemets, so a value can never close a prompt block or open a tag.
    """
    chars = []
    for ch in value:
        if ch.isspace() or unicodedata.category(ch) in ("Zl", "Zp"):
            chars.append(" ")
        elif unicodedata.category(ch) != "Cc":
            chars.append(ch)
    return " ".join("".join(chars).translate(_BRACKETS).split())


def escape_block(value: str) -> str:
    """Like `clean_text` but for multi-line text (Markdown Profile, Instructions): angle brackets
    become guillemets and control characters vanish, while line breaks survive."""
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    kept = [
        ch for ch in value if ch in "\n\t" or (unicodedata.category(ch) not in ("Cc", "Zl", "Zp"))
    ]
    return "".join(kept).translate(_BRACKETS).strip()


_DECODER = json.JSONDecoder()
# A bare double quote between two Hebrew letters is a gershayim inside an acronym (רשב"ם).
_HEBREW_ACRONYM_QUOTE = re.compile(r"([֐-׿])\"(?=[֐-׿])")


def _braces(text: str) -> list[int]:
    return [i for i, ch in enumerate(text) if ch == "{"]


def _object_at(text: str, start: int) -> dict | None:
    try:
        value, _ = _DECODER.raw_decode(text, start)
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def parse_json_object(text: str, diagnostics: Counter | None = None) -> dict | None:
    """Return the first JSON object in `text`, ignoring markdown fences and surrounding prose.

    Candidates are tried outermost first (by position). For each one, a plain parse is tried, then
    one repair (escape a bare double quote inside a Hebrew acronym), counted as `reply_repaired`;
    only then does the scan move on to the next brace, so an outer envelope is not lost to a
    nested object.
    """
    if not text:
        return None
    repaired = _HEBREW_ACRONYM_QUOTE.sub(r'\1\\"', text)
    # The repair adds no braces, so the n-th brace of one text is the n-th of the other.
    for plain_at, repaired_at in zip(_braces(text), _braces(repaired), strict=True):
        if (parsed := _object_at(text, plain_at)) is not None:
            return parsed
        if repaired != text and (parsed := _object_at(repaired, repaired_at)) is not None:
            if diagnostics is not None:
                diagnostics["reply_repaired"] += 1
            return parsed
    return None
