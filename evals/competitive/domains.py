"""Deterministic source-domain classifier: every URL in an answer is bucketed by its host."""

import re
from collections import Counter
from urllib.parse import urlparse

CATEGORIES = ("sefaria", "jewish", "wikipedia", "academic", "christian", "other")

_URL_RE = re.compile(r"https?://[^\s)\]>\"'<]+")

# Suffix match on the host: "www.chabad.org" matches "chabad.org".
_HOSTS = {
    "sefaria": ("sefaria.org", "sefaria.org.il"),
    "jewish": (
        "chabad.org",
        "myjewishlearning.com",
        "aish.com",
        "hebcal.com",
        "jewishvirtuallibrary.org",
        "jewishencyclopedia.com",
        "ou.org",
        "torah.org",
        "mechon-mamre.org",
        "alhatorah.org",
        "yeshiva.co",
        "613.org.il",
        "daat.ac.il",
        "hadar.org",
        "reformjudaism.org",
        "rabbinicalassembly.org",
        "jta.org",
        "tabletmag.com",
        "thetorah.com",
    ),
    "wikipedia": ("wikipedia.org", "wikimedia.org", "wikisource.org"),
    "academic": (
        "jstor.org",
        "academia.edu",
        "britannica.com",
        "plato.stanford.edu",
        "oup.com",
        "cambridge.org",
        "brill.com",
        "doi.org",
        "arxiv.org",
        "researchgate.net",
        "sciencedirect.com",
        "springer.com",
    ),
    "christian": (
        "biblegateway.com",
        "biblehub.com",
        "bible.com",
        "gotquestions.org",
        "christianity.com",
        "blueletterbible.org",
        "catholic.com",
        "desiringgod.org",
        "biblestudytools.com",
        "openbible.info",
        "newadvent.org",
        "vatican.va",
        "gospelcoalition.org",
    ),
}


def classify_domain(url: str) -> str:
    host = (urlparse(url).hostname or "").lower().rstrip(".")
    for category, suffixes in _HOSTS.items():
        if any(host == s or host.endswith("." + s) for s in suffixes):
            return category
    return "other"


def extract_urls(text: str) -> list[str]:
    seen: list[str] = []
    for match in _URL_RE.finditer(text or ""):
        url = match.group(0).rstrip(".,;:!?")
        if url not in seen:
            seen.append(url)
    return seen


def domain_mix(text: str) -> dict[str, int]:
    """Count of distinct URLs per category, every category present (zero when absent)."""
    counts = Counter(classify_domain(u) for u in extract_urls(text))
    return {c: counts.get(c, 0) for c in CATEGORIES}
