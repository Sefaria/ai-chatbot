"""Scorers for the multi-turn Library Assistant evals.

Code checks are pure functions of (answer text, expectation) and need no network.
The LLM judge is one call per turn on claude-haiku-5-5 (not an answering model).

Expectation keys (all optional) on a turn:
  must_mention      list[str]        any-of terms (case- and niqqud-insensitive)
  must_mention_all  list[str|list]   every item must be present; a list item is any-of
  must_cite         list[str]        any-of ref prefixes, e.g. "Genesis 1" (token match)
  max_paragraphs    int              paragraphs in the answer (blank-line separated, headings excluded)
  max_words         int
  language          "he" | "en"
  must_not          list[regex]      none may match (case-insens, multiline)
  must_match        list[regex]      every one must match (case-insens, multiline)
  goal              str              plain-language expectation handed to the judge
"""

from __future__ import annotations

import json
import re
import statistics
from typing import Any

JUDGE_MODEL = "claude-haiku-5-5"
# Conservative list price per token for the judge (USD); haiku 4.5 is $1/$5 per M, padded 1.5x.
JUDGE_PRICE_IN = 1.5e-6
JUDGE_PRICE_OUT = 7.5e-6

_TAG_RE = re.compile(r"<[^>]+>")
_URL_RE = re.compile(r"https?://\S+|\]\([^)]*\)")
_NIQQUD_RE = re.compile(r"[֑-ׇ]")
_HEB_RE = re.compile(r"[א-ת]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_TOKEN_SPLIT_RE = re.compile(r"[^0-9A-Za-zא-ת]+")


def clean_text(text: str) -> str:
    """Drop HTML tags (the server wraps answers in HTML) and normalise whitespace per line."""
    return _TAG_RE.sub("", text or "").replace("\r\n", "\n")


def normalize(text: str) -> str:
    return _NIQQUD_RE.sub("", clean_text(text)).lower()


def tokens(text: str) -> list[str]:
    return [t for t in _TOKEN_SPLIT_RE.split(normalize(text)) if t]


def word_count(text: str) -> int:
    return len(re.findall(r"\S+", _URL_RE.sub(" ", clean_text(text))))


def paragraph_count(text: str) -> int:
    """Blank-line separated blocks that hold prose; headings and rules do not count."""
    # keep html block breaks as paragraph breaks before stripping tags
    spaced = re.sub(r"</(p|ul|ol|table|div)>", "\n\n", text or "", flags=re.I)
    blocks = re.split(r"\n\s*\n", clean_text(spaced))
    count = 0
    for block in blocks:
        b = block.strip()
        if not b or re.fullmatch(r"[-*_=\s]{3,}", b):
            continue
        if all(line.lstrip().startswith("#") for line in b.splitlines() if line.strip()):
            continue
        count += 1
    return count


def hebrew_fraction(text: str) -> float:
    body = _URL_RE.sub(" ", clean_text(text))
    heb = len(_HEB_RE.findall(body))
    lat = len(_LATIN_RE.findall(body))
    return heb / (heb + lat) if heb + lat else 0.0


def _contains_tokens(hay: list[str], needle: list[str]) -> bool:
    n = len(needle)
    if not n:
        return False
    return any(hay[i : i + n] == needle for i in range(len(hay) - n + 1))


def check_must_mention(answer: str, terms: list[str]) -> bool:
    low = normalize(answer)
    return any(normalize(t) in low for t in terms)


def check_must_mention_all(answer: str, items: list) -> bool:
    return all(check_must_mention(answer, [i] if isinstance(i, str) else list(i)) for i in items)


def check_must_cite(answer: str, prefixes: list[str]) -> bool:
    hay = tokens(answer)
    return any(_contains_tokens(hay, tokens(p)) for p in prefixes)


def check_max_paragraphs(answer: str, limit: int) -> bool:
    return paragraph_count(answer) <= limit


def check_max_words(answer: str, limit: int) -> bool:
    return word_count(answer) <= limit


def check_language(answer: str, lang: str) -> bool:
    frac = hebrew_fraction(answer)
    return frac >= 0.5 if lang == "he" else frac <= 0.3


def check_must_not(answer: str, patterns: list[str]) -> bool:
    text = clean_text(answer)
    return not any(re.search(p, text, re.I | re.M) for p in patterns)


def check_must_match(answer: str, patterns: list[str]) -> bool:
    text = clean_text(answer).strip()
    return all(re.search(p, text, re.I) for p in patterns)  # no re.M: `$` means the end of the answer


_CHECKS = {
    "must_mention": check_must_mention,
    "must_mention_all": check_must_mention_all,
    "must_cite": check_must_cite,
    "max_paragraphs": check_max_paragraphs,
    "max_words": check_max_words,
    "language": check_language,
    "must_not": check_must_not,
    "must_match": check_must_match,
}


def score_turn_code(answer: str, expect: dict) -> dict[str, Any]:
    """Run every check named in `expect`. Returns {"checks": {name: bool}, "score": float|None}.

    score is the fraction of passed checks, None when the turn has no code check.
    """
    checks = {name: bool(fn(answer, expect[name])) for name, fn in _CHECKS.items() if expect.get(name) not in (None, [], "")}
    score = sum(checks.values()) / len(checks) if checks else None
    return {"checks": checks, "score": score}


def turn_quality(code_score: float | None, judge_score: float | None) -> float | None:
    parts = [s for s in (code_score, judge_score) if s is not None]
    return sum(parts) / len(parts) if parts else None


def aggregate_conversation(turns: list[dict]) -> dict[str, float | None]:
    """turns: dicts with code_score, judge_score, quality (any may be None); index 0 is turn 1."""

    def mean(xs):
        xs = [x for x in xs if x is not None]
        return sum(xs) / len(xs) if xs else None

    later = turns[1:]
    return {
        "code": mean(t.get("code_score") for t in turns),
        "judge": mean(t.get("judge_score") for t in turns),
        "quality": mean(t.get("quality") for t in turns),
        "followup_quality": mean(t.get("quality") for t in later),
        "last_turn_quality": turns[-1].get("quality") if turns else None,
        "all_code_pass": float(all((t.get("code_score") in (None, 1.0)) for t in turns)),
    }


def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    k = (len(s) - 1) * pct
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def median(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


# ---------------------------------------------------------------- judge

JUDGE_SYSTEM = (
    "You grade one turn of a conversation with a Jewish-texts library assistant. "
    "You see the earlier turns, the user's latest message, the assistant's latest answer and what a good answer must do. "
    "Score 0 to 1: 1 = fully meets the expectation and uses the earlier conversation correctly; 0.5 = partly; "
    "0 = fails, e.g. asks the user to repeat something already said, says the message was cut off, ignores a standing instruction, "
    "or answers a different question. Do not reward length. Reply with JSON only: {\"score\": <0-1>, \"reason\": \"<one sentence>\"}."
)


def build_judge_prompt(prior: list[dict], user: str, answer: str, expect: dict) -> str:
    hist = "\n\n".join(
        f"[turn {i + 1}] USER: {t['user']}\n[turn {i + 1}] ASSISTANT: {clean_text(t['answer'])[:1500]}"
        for i, t in enumerate(prior)
    ) or "(none: this is the first turn)"
    goal = expect.get("goal") or "Answer the latest message helpfully and correctly, using the earlier conversation."
    return (
        f"EARLIER TURNS:\n{hist}\n\nLATEST USER MESSAGE:\n{user}\n\n"
        f"LATEST ANSWER:\n{clean_text(answer)[:4000]}\n\nWHAT A GOOD ANSWER MUST DO:\n{goal}"
    )


def parse_judge(raw: str) -> tuple[float, str]:
    m = re.search(r"\{.*\}", raw or "", re.S)
    try:
        obj = json.loads(m.group(0)) if m else {}
        return max(0.0, min(1.0, float(obj["score"]))), str(obj.get("reason", ""))
    except (ValueError, KeyError, TypeError):
        pass
    # truncated JSON: salvage the score
    sm = re.search(r'"score"\s*:\s*([0-9.]+)', raw or "")
    if sm:
        return max(0.0, min(1.0, float(sm.group(1)))), "truncated judge output"
    return 0.0, f"unparseable judge output: {(raw or '')[:80]}"


def judge_cost(input_tokens: int, output_tokens: int) -> float:
    return input_tokens * JUDGE_PRICE_IN + output_tokens * JUDGE_PRICE_OUT


def judge_turn(client, prior: list[dict], user: str, answer: str, expect: dict) -> dict[str, Any]:
    """One Haiku call. `client` is an anthropic.Anthropic. Returns score, reason, cost_usd."""
    resp = client.messages.create(
        model=JUDGE_MODEL,
        max_tokens=1000,
        system=JUDGE_SYSTEM,
        messages=[{"role": "user", "content": build_judge_prompt(prior, user, answer, expect)}],
    )
    raw = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
    score, reason = parse_judge(raw)
    return {
        "score": score,
        "reason": reason,
        "cost_usd": judge_cost(resp.usage.input_tokens, resp.usage.output_tokens),
    }
