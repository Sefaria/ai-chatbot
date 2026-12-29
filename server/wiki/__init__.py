"""The MCP server's client for the Wiki for Torah (github.com/Sefaria/torah-wiki).

The wiki is Sefaria's service for study skills and the findings made with them. It holds the only
copy: nothing is stored here. ``WIKI_API_URL`` is its address; without it, no wiki tool is served
and the sign-in never asks for the ``wiki`` permission. No Django imports: the MCP process has none.
"""

from __future__ import annotations

import logging
import os
from urllib.parse import urlsplit

logger = logging.getLogger("wiki")


def api_url() -> str | None:
    """The wiki's origin, or None when it is not configured.

    Anything but a plain http(s) origin counts as not configured, so a typo turns the wiki tools
    off instead of sending people's tokens to an unintended address or breaking sign-in.
    """
    raw = os.environ.get("WIKI_API_URL", "").strip()
    if not raw:
        return None
    try:
        parts = urlsplit(raw)
        valid = (
            parts.scheme in ("http", "https")
            and parts.hostname
            and not (parts.username or parts.password or parts.query or parts.fragment)
            and parts.path in ("", "/")
        )
    except ValueError:
        valid = False
    if not valid:
        logger.error("WIKI_API_URL is not an http(s) origin; the wiki tools are off")
        return None
    return f"{parts.scheme}://{parts.netloc}"


def enabled() -> bool:
    return api_url() is not None
