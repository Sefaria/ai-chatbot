"""
The quote check: a quote must appear word for word, after normalising both sides, in the text
of its passage.

Adapted from runner/quotes.py in github.com/Sefaria/sefaria-pageindex (MIT, Sefaria). Here
footnotes and their markers are removed first, and inline tags join rather than split a word.
"""

import re
import unicodedata
from html.parser import HTMLParser

MARKS = "\"'`׳״‘’‚‛“”„‟«»"
MIN_INLINE_WORDS = 4
CUT = re.compile(r"\[\s*(?:\.\.\.|…)\s*\]|\.\.\.|…")
INLINE = (
    re.compile(r"“([^“”]+)”"),
    re.compile(r"«([^«»]+)»"),
    re.compile(r"„([^„“]+)“"),
    # Straight quotes, where a " inside a word is gershayim.
    re.compile(r'(?<![^\s(\[\-—:])"(?=\S)([^"\n]*?(?:(?<=\w)"(?=\w)[^"\n]*?)*)(?<=\S)"(?![\w])'),
)

# A footnote marker without a class, recognised by the footnote that follows it.
_BARE_MARKER = re.compile(
    r"<sup[^>]*>(?:(?!</?sup).)*</sup>(?=\s*<i[^>]*class=[\"']footnote)", re.S
)
# Footnotes, their markers, and the Torah's {פ} / {ס} layout marks: not part of the text.
_SKIPPED_CLASSES = {"footnote", "footnote-marker", "mam-spi-pe", "mam-spi-samekh"}
_BLOCK_TAGS = {"br", "p", "div", "li", "ul", "ol", "tr", "td", "table", "blockquote"}


class _PlainText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skipped_tag = None
        self._depth = 0

    def handle_starttag(self, tag, attrs):
        if self._skipped_tag:
            self._depth += tag == self._skipped_tag
        elif _SKIPPED_CLASSES & set((dict(attrs).get("class") or "").split()):
            self._skipped_tag, self._depth = tag, 1
        elif tag in _BLOCK_TAGS:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if self._skipped_tag:
            self._depth -= tag == self._skipped_tag
            if not self._depth:
                self._skipped_tag = None
        elif tag in _BLOCK_TAGS:
            self.parts.append(" ")

    def handle_data(self, data):
        if not self._skipped_tag:
            self.parts.append(data)


def plain_text(text: str) -> str:
    """The readable words of a Sefaria text: no HTML, no footnotes, single spaces."""
    parser = _PlainText()
    parser.feed(_BARE_MARKER.sub("", text or ""))
    parser.close()
    return " ".join("".join(parser.parts).split())


def normalise(text: str) -> str:
    """Both sides of the check go through this: no HTML, footnotes, vowels, cantillation,
    quote marks or punctuation."""
    text = unicodedata.normalize("NFKD", plain_text(text))
    text = unicodedata.normalize("NFKD", text.casefold())
    text = "".join(
        c for c in text if unicodedata.category(c) not in ("Mn", "Cf") and c not in MARKS
    )
    return " ".join("".join(c if c.isalnum() else " " for c in text).split())


def found(quote: str, passage: str) -> bool:
    """Every part of the quote (parts are separated by ...) is in the passage, in order, on
    word boundaries."""
    parts = [p for p in (normalise(part) for part in CUT.split(quote or "")) if p]
    if not parts or not passage:
        return False
    hay, at = f" {normalise(passage)} ", 0
    for part in parts:
        at = hay.find(f" {part} ", at)
        if at < 0:
            return False
        at += len(part) + 1
    return True


def inline_quotes(prose: str) -> list[str]:
    """Quoted spans of the prose long enough to be quotations rather than a term."""
    spans = [
        match.group(1)
        for pattern in INLINE
        for match in pattern.finditer(prose or "")
        if len(normalise(match.group(1)).split()) >= MIN_INLINE_WORDS
    ]
    return list(dict.fromkeys(spans))
