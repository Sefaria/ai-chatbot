"""
The quote check: a quote must appear word for word, after normalising both sides, in the text
of its passage. found() is that check. near() is for a quote that fails it only slightly: it gives
back the passage's own words to show instead, never the model's.

Adapted from runner/quotes.py in github.com/Sefaria/sefaria-pageindex (MIT, Sefaria). Here
footnotes and their markers are removed first, and inline tags join rather than split a word.
"""

import re
import unicodedata
from collections import Counter
from difflib import SequenceMatcher
from functools import lru_cache
from html.parser import HTMLParser
from typing import NamedTuple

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

# Limits of near matching. In two real runs the six near misses scored 0.971 to 0.997 (a prefix
# letter, plene spelling, an abbreviation written out, one extra word) and were 22 to 35 words
# long; a paraphrase scored 0.455 and 0.567.
MIN_NEAR_WORDS = 8  # fewer words are too easy to find something alike
MIN_SIMILARITY = 0.9  # of the letters of the quote's part and the stretch of the passage
AMBIGUITY_MARGIN = 0.02  # another place this close to the best one: no guessing
MIN_SPELLING_LETTERS = 4  # שיר and שר are two words; לעסק and לעסוק are one
MAX_ABBREVIATED_WORDS = 4  # ה"מ is הני מילי
NEGATION_LOOKBACK = 3  # words before a near stretch that may not negate it
SAME_PLACE_WORDS = 2  # starts this close are the same place in the passage
MAX_STARTS = 200  # words that fit in more places than this are no one stretch, and cost seconds

_GERESH = "'׳’"
_ABBREVIATION_MARKS = _GERESH + '"״”'
_PREFIXES = set("ושדהכלבמ")
_NEGATIONS = frozenset(
    "לא לוא לאו לית ליכא אין אינו אינה אינם אינן אינני אינך איננו איננה אי אל בל בלי בלא לבל "
    "לבלתי מבלי not no never nor neither none nobody nothing nowhere cannot without dont doesnt "
    "didnt isnt arent wasnt werent wont cant couldnt shouldnt wouldnt mustnt hasnt havent hadnt "
    "neednt".split()
)
# Words that turn a statement around: never added, dropped or traded for another.
_FLIPPING = _NEGATIONS | frozenset(
    "אסור אסורה אסורים אסורין אסר מותר מותרת מותרים מותרין מתר חייב חייבת חייבים חייבין פטור "
    "פטורה פטורים פטורין כשר כשרה כשרים פסול פסולה פסולים טמא טמאה טהור טהורה אלא רק only "
    "except allowed permitted forbidden prohibited liable exempt".split()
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
    return _fold(plain_text(text))


def _fold(text: str) -> str:
    """normalise() for text that is already plain."""
    text = _unmarked(text)
    return " ".join("".join(c if c.isalnum() else " " for c in text).split())


def _unmarked(text: str) -> str:
    """Case folded, without vowels, cantillation and quote marks."""
    text = unicodedata.normalize("NFKD", text)
    text = unicodedata.normalize("NFKD", text.casefold())
    return "".join(
        c for c in text if unicodedata.category(c) not in ("Mn", "Cf") and c not in MARKS
    )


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


# --- Near matches ---


class _Word(NamedTuple):
    text: str  # normalised
    start: int  # where it stands in the plain text, vowels included
    end: int
    abbreviation: str  # "", "cut" (ואפי') or "initials" (ה"מ)


@lru_cache(maxsize=4096)
def _kind(char: str) -> str:
    """What normalising makes of one character: part of a word, nothing, or a break."""
    left = _unmarked(char)
    if not left:
        return "nothing"
    return "letter" if left.isalnum() else ""


def _words(plain: str) -> list[_Word]:
    """The words of a plain text as normalise() sees them, each with its place in it."""
    kinds = [_kind(char) for char in plain]
    words, at = [], 0
    while at < len(plain):
        if not kinds[at]:
            at += 1
            continue
        stop = at
        while stop < len(plain) and kinds[stop]:
            stop += 1
        letters = [i for i in range(at, stop) if kinds[i] == "letter"]
        if letters:
            first, end, abbreviation = letters[0], letters[-1] + 1, ""
            while end < stop and unicodedata.category(plain[end]) in ("Mn", "Cf"):
                end += 1
            if any(plain[i] in _ABBREVIATION_MARKS for i in range(first, letters[-1])):
                abbreviation = "initials"
            elif end < stop and plain[end] in _GERESH and first == at:
                abbreviation, end = "cut", end + 1
            words.append(_Word(_fold(plain[at:stop]), first, end, abbreviation))
        at = stop
    return words


def _among(word: str, words: frozenset) -> bool:
    """The word is one of these, with or without prefix letters."""
    return any(word[n:] in words for n in range(4) if set(word[:n]) <= _PREFIXES)


def _spelled_alike(a: str, b: str) -> bool:
    """One word in two spellings, or with "and" or "the" in front."""
    if _among(a, _FLIPPING) != _among(b, _FLIPPING) or _among(a, _NEGATIONS) != _among(
        b, _NEGATIONS
    ):
        return False
    short, long = sorted((a, b), key=len)
    if re.fullmatch("[א-ת]+", short + long):
        if len(short) >= 2 and long in (f"ו{short}", f"ה{short}"):
            return True

        def bare(word):  # without the vowel letters inside it
            return word[0] + re.sub("[וי]", "", word[1:-1]) + word[-1]

        return len(short) >= MIN_SPELLING_LETTERS and bare(a) == bare(b)
    if len(short) >= 3 and long == f"{short}s":
        return True
    # judgment and judgement, honor and honour, traveled and travelled
    return len(short) >= 5 and any(
        long[i] in "elu" and long[:i] + long[i + 1 :] == short for i in range(2, len(long) - 1)
    )


def _abbreviates(short: _Word, words: list[_Word]) -> bool:
    """`short` is an abbreviation and `words` are it written out."""
    full = [word.text for word in words]
    # What a negation hides in an abbreviation cannot be checked.
    if any(_among(word, _NEGATIONS) for word in full):
        return False
    if short.abbreviation == "cut":
        return (
            len(full) == 1
            and len(short.text) >= 2
            and full[0] != short.text
            and full[0].startswith(short.text)
        )

    def initials(letters: str, rest: list[str]) -> bool:
        if not rest:
            return not letters
        return any(
            rest[0].startswith(letters[:n]) and initials(letters[n:], rest[1:])
            for n in range(1, len(letters) + 1)
        )

    return short.abbreviation == "initials" and len(full) >= 2 and initials(short.text, full)


def _ends(quote: list[_Word], words: list[_Word], start: int) -> dict[int, int]:
    """Where the quote's words can end when read from `start`, with the fewest differences.

    Each word is the same, spelled alike, or an abbreviation; one word may be added or dropped.
    """

    def spare(word):
        return not word.abbreviation and not _among(word.text, _FLIPPING)

    size = len(quote)
    # layers[a]: (place in the passage, a word was added or dropped) -> differences
    layers = [{} for _ in range(size + 1)]
    layers[0][start, False] = 0

    def reach(a, b, gap, cost):
        if cost < layers[a].get((b, gap), cost + 1):
            layers[a][b, gap] = cost

    for a in range(size):
        if a:  # a word of the passage that the quote skipped
            for (b, gap), cost in list(layers[a].items()):
                if not gap and b < len(words) and spare(words[b]):
                    reach(a, b + 1, True, cost + 1)
        for (b, gap), cost in layers[a].items():
            # A word of the quote that the passage lacks. Never the last one, which would cut
            # off what the quote ends on.
            if not gap and a < size - 1 and spare(quote[a]):
                reach(a + 1, b, True, cost + 1)
            if b >= len(words):
                continue
            if quote[a].text == words[b].text:
                reach(a + 1, b + 1, gap, cost)
                continue
            if _spelled_alike(quote[a].text, words[b].text):
                reach(a + 1, b + 1, gap, cost + 1)
            for n in range(1, MAX_ABBREVIATED_WORDS + 1):
                if _abbreviates(quote[a], words[b : b + n]):
                    reach(a + 1, b + n, gap, cost + 1)
                if a + n <= size and _abbreviates(words[b], quote[a : a + n]):
                    reach(a + n, b + 1, gap, cost + 1)
    ends = {}
    for (b, _), cost in layers[size].items():
        ends[b] = min(cost, ends.get(b, cost))
    return ends


def _near_part(quote: list[_Word], words: list[_Word], offset: int) -> tuple | None:
    """(similarity, start, end) of the one stretch after `offset` that is almost the quote."""
    places: dict[str, list[int]] = {}
    for at, word in enumerate(words):
        places.setdefault(word.text, []).append(at)
    # A start is worth reading only if half the quote's words are about where they should be.
    votes = Counter(at - a for a, word in enumerate(quote) for at in places.get(word.text, ()))
    starts = [
        start
        for start in range(offset, len(words))
        if sum(votes[start + d] for d in range(-3, 4)) >= len(quote) // 2
    ]
    if len(starts) > MAX_STARTS:
        return None
    said = " ".join(word.text for word in quote)
    found_at = []  # (similarity, -differences, -length, -start, start, end)
    for start in starts:
        for end, cost in _ends(quote, words, start).items():
            stretch = " ".join(word.text for word in words[start:end])
            match = SequenceMatcher(None, said, stretch, autojunk=False)
            if match.real_quick_ratio() < MIN_SIMILARITY - AMBIGUITY_MARGIN:
                continue
            found_at.append((match.ratio(), -cost, start - end, -start, start, end))
    if not found_at:
        return None
    score, *_, start, end = max(found_at)
    if score < MIN_SIMILARITY:
        return None
    if any(
        other[0] >= score - AMBIGUITY_MARGIN and abs(other[4] - start) > SAME_PLACE_WORDS
        for other in found_at
    ):
        return None
    before = words[max(0, start - NEGATION_LOOKBACK) : start]
    if any(_among(word.text, _NEGATIONS) for word in before):
        return None
    return score, start, end


def _cut(plain: str, first: _Word, last: _Word) -> str:
    """The passage from one word to another as it is written, brackets closed."""
    start, end = first.start, last.end
    for opening, closing in ("()", "[]"):
        while plain[start:end].count(opening) > plain[start:end].count(closing):
            if plain[end : end + 1] != closing:
                break
            end += 1
        while plain[start:end].count(closing) > plain[start:end].count(opening):
            if not start or plain[start - 1] != opening:
                break
            start -= 1
    return plain[start:end]


def _stretches(parts: list[list[_Word]], passage: str) -> tuple | None:
    """The passage's own text for each part of a quote, in order: (lowest similarity, the words
    matched, the texts)."""
    plain = plain_text(passage)
    words = _words(plain)
    offset, lowest, matched, texts = 0, 1.0, [], []
    for part in parts:
        if not part:
            texts.append("")
            continue
        said, size = [word.text for word in part], len(part)
        start = next(
            (
                i
                for i in range(offset, len(words) - size + 1)
                if words[i].text == said[0] and [w.text for w in words[i : i + size]] == said
            ),
            None,
        )
        if start is not None:
            end = start + size
        elif size >= MIN_NEAR_WORDS and (close := _near_part(part, words, offset)):
            score, start, end = close
            lowest = min(lowest, score)
        else:
            return None
        matched.append(tuple(word.text for word in words[start:end]))
        texts.append(_cut(plain, words[start], words[end - 1]))
        offset = end
    return (lowest, tuple(matched), texts) if matched else None


def near(quote: str, passages: list[str]) -> tuple[str, int] | None:
    """For a quote that is almost word for word in one of these passages (the versions of one
    ref): the passage's own words, and which passage they are from. None when nothing is close
    enough, or when two different stretches are about equally close."""
    said = plain_text(quote)
    parts = [_words(part) for part in CUT.split(said)]
    matches = [
        (*match, i) for i, passage in enumerate(passages) if (match := _stretches(parts, passage))
    ]
    if not matches:
        return None
    score, matched, texts, version = max(matches, key=lambda m: (m[0], -m[3]))
    if any(m[0] >= score - AMBIGUITY_MARGIN and m[1] != matched for m in matches):
        return None
    marks = [*CUT.findall(said), ""]
    text = " ".join(piece for pair in zip(texts, marks, strict=True) for piece in pair if piece)
    # What is shown must itself pass the exact check.
    if plain_text(text) != text or not found(text, passages[version]):
        return None
    return text, version
