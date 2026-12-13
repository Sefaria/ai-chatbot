"""Faithfulness scorer (R20s): checks each quoted or cited claim in an answer against the tool results in the trace.

NOT WIRED YET: nothing in the repo records tool results today. The producer that runs the agent (the
multi-turn harness or the trace logger) must record each tool call result in one of two shapes:
  - metadata["tool_results"] = [{"name": "get_text", "input": {"reference": "Genesis 1:1"}, "content": <result>}]
  - or trace events in metadata["trace"] = [{"type": "tool_result", "name": ..., "input": {...}, "content": <result>}]
`content` is the tool's raw result (a dict or its JSON string). The ref is read from `ref`, `tref` or
`reference` on the item, its `input`, or the payload. Until a producer writes these, the scorer returns
score None with reason "not wired: no tool results recorded in the trace".
"""

from typing import Any
from urllib.parse import unquote, urlsplit
import html
import json
import re

NAME = "Faithfulness"
SLUG = "faithfulness-r20s-3a7c"
DESCRIPTION = (
    "0 if a quoted passage is not in any tool result of the trace, a cited ref was never retrieved, "
    "or the judge finds a claim contradicted or unsupported. Null when there are no tool results or no claims."
)

MIN_QUOTE_LEN = 8
VERDICTS = ("supported", "contradicted", "unsupported")
MAX_EVIDENCE_CHARS = 2000

# One judge call per claim, run by the LLM scorer pattern later. Not run by this module.
JUDGE_PROMPT = """You check one claim from an AI assistant's answer against the source text it retrieved.

[BEGIN DATA]
[Claim]: {claim}
[Retrieved source text]: {evidence}
[END DATA]

Return ONLY one word:
supported - the source text says what the claim says
contradicted - the source text says the opposite or something incompatible
unsupported - the source text does not address the claim"""

_BLOCK_SPLIT_RE = re.compile(r"</p>|</li>|<br\s*/?>|\n\s*\n", flags=re.IGNORECASE)
_ANCHOR_RE = re.compile(r"<a\b[^>]*>", flags=re.IGNORECASE)
_CLASS_ATTR_RE = re.compile(r'(?<![\w-])class=["\']([^"\']*)["\']', flags=re.IGNORECASE)
_HREF_ATTR_RE = re.compile(r'(?<![\w-])href=["\']([^"\']+)["\']', flags=re.IGNORECASE)
_QUOTE_RE = re.compile(
    r'<span\b[^>]*?(?<![\w-])class=["\'][^"\']*\bresponse-quote\b[^"\']*["\'][^>]*>(.*?)</span>',
    flags=re.IGNORECASE | re.DOTALL,
)
_TAG_RE = re.compile(r"<[^>]+>")
_NIKUD_RE = re.compile(r"[֑-ׇ]")
_WORD_JOIN_RE = re.compile("[\u05be\u05c0]")  # maqaf and paseq separate words
_WS_RE = re.compile(r"\s+")
_ELLIPSIS_RE = re.compile(r"\.{2,}|…")
_REF_SEP_RE = re.compile(r"[._:\s]+")
_REF_RANGE_RE = re.compile(r"(?<=[0-9ab])-(?=\d)")
_REF_TOKEN_RE = re.compile(r"(\d+)(.*)")


def _normalize(s: str) -> str:
    s = _TAG_RE.sub(" ", s or "")
    s = html.unescape(s).replace("\u00a0", " ")
    s = _WORD_JOIN_RE.sub(" ", s)
    s = _NIKUD_RE.sub("", s)
    s = _WS_RE.sub(" ", s).strip()
    return s.lower()  # per character: Hebrew has no case, so a mixed he+en text folds only its English


def _norm_ref(s: str) -> str:
    s = unquote(s or "").replace("\u2013", "-").replace("\u2014", "-")
    return _REF_SEP_RE.sub(" ", s).strip().lower()


def _response_text(output: Any) -> str:
    if isinstance(output, str):
        return output
    if isinstance(output, dict):
        text = output.get("content") or output.get("response") or output.get("text")
        return text if isinstance(text, str) else ""
    return "" if output is None else str(output)


def _walk_text(v: Any, out: list[str]) -> None:
    if isinstance(v, str):
        stripped = v.strip()
        if stripped[:1] in ("{", "[") and stripped[-1:] in ("}", "]"):
            try:
                decoded = json.loads(stripped)  # decodes escaped Hebrew too
            except ValueError:
                decoded = None
            if decoded is not None:
                _walk_text(decoded, out)
                return
        out.append(v)
    elif isinstance(v, list):
        for item in v:
            _walk_text(item, out)
    elif isinstance(v, dict):
        for key, value in v.items():
            if key != "input":  # the tool call arguments are the model's own words, not a source
                _walk_text(value, out)


def _payload_ref(content: Any) -> str:
    """The top-level ref of a get_text style payload (a dict or a JSON string), or ''."""
    if isinstance(content, str):
        try:
            content = json.loads(content)
        except ValueError:
            return ""
    if isinstance(content, dict):
        ref = content.get("ref") or content.get("tref") or content.get("reference")
        return ref if isinstance(ref, str) else ""
    return ""


def _collect_tool_results(metadata: dict[str, Any]) -> list[dict[str, Any]]:
    """Tool results as {"text", "ref"} from metadata tool_results or from trace events."""
    raw = list(metadata.get("tool_results") or [])
    for ev in metadata.get("trace") or []:
        if isinstance(ev, dict) and ev.get("type") == "tool_result":
            raw.append(ev)
    results = []
    for item in raw:
        chunks: list[str] = []
        _walk_text(item, chunks)
        ref = ""
        if isinstance(item, dict):
            ref = item.get("ref") or item.get("tref") or item.get("reference") or ""
            if not ref and isinstance(item.get("input"), dict):
                inp = item["input"]
                ref = inp.get("ref") or inp.get("tref") or inp.get("reference") or ""
            if not ref:
                ref = _payload_ref(item.get("content"))
        text = " ".join(chunks)
        if text.strip() or ref:
            results.append({"text": text, "ref": ref})
    return results


def _response_link_hrefs(block: str) -> list[str]:
    """hrefs of the response-link anchors, whatever the attribute order."""
    hrefs = []
    for tag in _ANCHOR_RE.findall(block):
        cls = _CLASS_ATTR_RE.search(tag)
        href = _HREF_ATTR_RE.search(tag)
        if cls and href and "response-link" in cls.group(1).split():
            hrefs.append(href.group(1))
    return hrefs


def _extract_claims(text: str) -> list[dict[str, Any]]:
    """One claim per block of the answer that carries a quote or a cited ref."""
    claims = []
    for block in _BLOCK_SPLIT_RE.split(text):
        refs = []
        for href in _response_link_hrefs(block):
            if "sefaria.org" not in href.lower():
                continue
            tref = unquote(urlsplit(href.strip()).path).strip("/")
            if tref and tref not in refs:
                refs.append(tref)
        quotes = [
            n
            for n in (_normalize(q) for q in _QUOTE_RE.findall(block))
            if len(n) >= MIN_QUOTE_LEN
        ]
        if refs or quotes:
            claims.append(
                {
                    "id": len(claims),
                    "claim": _WS_RE.sub(" ", _TAG_RE.sub(" ", block)).strip(),
                    "refs": refs,
                    "quotes": quotes,
                }
            )
    return claims


def _quote_in_corpus(q: str, corpus: str) -> bool:
    """Split on ellipses; each fragment must appear in the corpus."""
    fragments = [f.strip(" .,;:!?\"'") for f in _ELLIPSIS_RE.split(q)]
    fragments = [f for f in fragments if len(f) >= 4]
    if not fragments:
        return q in corpus
    return all(f in corpus for f in fragments)


def _ref_key(token: str) -> tuple[int, str]:
    m = _REF_TOKEN_RE.fullmatch(token)
    return (int(m.group(1)), m.group(2)) if m else (-1, token)


def _ref_span(norm: str) -> tuple[tuple, tuple]:
    """(start, end) of a normalized ref as comparable token tuples; 'genesis 1 1-3' spans 1:1 to 1:3."""
    parts = _REF_RANGE_RE.split(norm, maxsplit=1)
    start = parts[0].split()
    end = parts[1].split() if len(parts) > 1 else start
    if len(end) < len(start):
        end = start[: len(start) - len(end)] + end
    return tuple(_ref_key(t) for t in start), tuple(_ref_key(t) for t in end)


def _ref_matches(a: str, b: str) -> bool:
    """True when two normalized refs are the same place, one contains the other (a chapter holds its
    verses) or their ranges overlap. Compared token by token: 'genesis 1 1' does not match 'genesis 1 10'."""
    if not a or not b:
        return False
    a_start, a_end = _ref_span(a)
    b_start, b_end = _ref_span(b)

    def le(x: tuple, y: tuple) -> bool:
        k = min(len(x), len(y))
        return x[:k] <= y[:k]

    return le(a_start, b_end) and le(b_start, a_end)


def _ref_retrieved(cited: str, results: list[dict[str, Any]]) -> bool:
    """A ref counts as retrieved only when a tool result carries it as its own ref, not when its text
    merely names it (a search or links listing)."""
    c = _norm_ref(cited)
    return any(_ref_matches(c, _norm_ref(r["ref"])) for r in results)


def _window(text: str, words: set[str], limit: int) -> str:
    """At most `limit` chars of `text`, starting just before the first claim word it contains."""
    if len(text) <= limit:
        return text
    low = text.lower()
    hits = [i for i in (low.find(w) for w in words) if i >= 0]
    start = max(0, min(hits) - limit // 4) if hits else 0
    return text[start : start + limit]


def _evidence_for(claim: dict[str, Any], results: list[dict[str, Any]]) -> str:
    cited = [_norm_ref(r) for r in claim["refs"]]
    words = {w for w in _normalize(claim["claim"]).split() if len(w) >= 4}

    def overlap(r: dict[str, Any]) -> int:
        low = _normalize(r["text"])
        return sum(1 for w in words if w in low)

    by_ref = [
        r for r in results if any(_ref_matches(c, _norm_ref(r["ref"])) for c in cited)
    ]
    # No ref match: take the results that mention the claim's words first, not the first results.
    picked = sorted(by_ref or results, key=overlap, reverse=True)
    text = " ".join(
        _window(_WS_RE.sub(" ", r["text"]).strip(), words, MAX_EVIDENCE_CHARS)
        for r in picked
    )
    return text[:MAX_EVIDENCE_CHARS]


def handler(input: Any, output: Any, expected: Any, metadata: dict[str, Any]):
    metadata = metadata or {}
    text = _response_text(output)
    results = _collect_tool_results(metadata)
    if not results:
        return {
            "score": None,
            "name": NAME,
            "metadata": {
                "reason": "not wired: no tool results recorded in the trace",
                "wired": False,
            },
        }
    claims = _extract_claims(text)
    if not claims:
        return {
            "score": None,
            "name": NAME,
            "metadata": {"reason": "No quoted or cited claims in the answer"},
        }

    corpus = _normalize(" ".join(r["text"] for r in results))

    unmatched_quotes: list[str] = []
    unretrieved_refs: list[str] = []
    for claim in claims:
        for q in claim["quotes"]:
            if not _quote_in_corpus(q, corpus):
                unmatched_quotes.append(q)
        for tref in claim["refs"]:
            if tref not in unretrieved_refs and not _ref_retrieved(tref, results):
                unretrieved_refs.append(tref)

    judge_items = [
        {
            "id": c["id"],
            "claim": c["claim"],
            "evidence": _evidence_for(c, results),
        }
        for c in claims
    ]
    expected_ids = {c["id"] for c in claims}
    verdicts: dict[Any, Any] = {}
    malformed = 0
    for v in metadata.get("judge_verdicts") or []:
        if not (
            isinstance(v, dict)
            and type(v.get("id")) is int  # not a bool: True == 1
            and v["id"] in expected_ids
            and v.get("verdict") in VERDICTS
        ):
            malformed += 1
        elif v["id"] in verdicts:
            # A second verdict for one claim is malformed; keep the worse one so a contradiction is not lost.
            malformed += 1
            if VERDICTS.index(v["verdict"]) > VERDICTS.index(verdicts[v["id"]]):
                verdicts[v["id"]] = v["verdict"]
        else:
            verdicts[v["id"]] = v["verdict"]
    missing_ids = sorted(expected_ids - set(verdicts))
    judged_bad = [
        {"id": i, "verdict": v}
        for i, v in verdicts.items()
        if v in ("contradicted", "unsupported")
    ]
    if not metadata.get("judge_verdicts"):
        judge_state = "pending"
    elif missing_ids or malformed:
        judge_state = "incomplete"
    else:
        judge_state = "done"

    failures = []
    if unmatched_quotes:
        failures.append(f"{len(unmatched_quotes)} quote(s) not in any tool result")
    if unretrieved_refs:
        failures.append(f"{len(unretrieved_refs)} cited ref(s) never retrieved")
    if judged_bad:
        failures.append(f"{len(judged_bad)} claim(s) judged not supported")

    # A failed check is a real 0. A pass counts as 1.0 only when every claim was judged;
    # otherwise the score is None so 1.0 never means "nothing judged".
    if failures:
        score = 0.0
    elif judge_state == "done":
        score = 1.0
    else:
        score = None
    reason = "; ".join(failures)
    if not failures:
        reason = (
            f"{len(claims)} claim(s) checked"
            if judge_state == "done"
            else f"deterministic checks passed; judge {judge_state}, not scored"
        )

    return {
        "score": score,
        "name": NAME,
        "metadata": {
            "reason": reason,
            "unmatched_quotes": unmatched_quotes,
            "unretrieved_refs": unretrieved_refs,
            "judged_bad": judged_bad,
            "deterministic_passed": not (unmatched_quotes or unretrieved_refs),
            "judge": judge_state,
            "judge_missing_ids": missing_ids if judge_state != "pending" else [],
            "judge_malformed": malformed,
            "judge_items": judge_items,
        },
    }
