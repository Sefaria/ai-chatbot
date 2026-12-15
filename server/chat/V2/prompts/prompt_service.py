"""
Prompt service — fetches the core system prompt from Braintrust.

The core prompt (the large system-level instruction that tells Claude how to
behave as a Sefaria learning assistant) lives in Braintrust's prompt registry,
not in this codebase. This service fetches it by slug + version, caches it
in-memory with a TTL, and returns a CorePrompt dataclass.

Flow:
    ClaudeAgentService.__init__ → get_prompt_service() → PromptService
    ClaudeAgentService._send_message_inner → prompt_service.get_core_prompt()
        → cache hit? return cached
        → cache miss? fetch from Braintrust API → cache → return
"""

import json
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Any

from django.conf import settings

from ..utils import make_singleton

logger = logging.getLogger("chat.prompts")

# Repo copy of the prompts, used when Braintrust is unreachable. In the image the
# server lives at /server and the prompt text at /prompts/prompt_text.
REPO_PROMPT_DIR = Path(__file__).resolve().parents[4] / "prompts" / "prompt_text"

# Braintrust slug -> file stem in prompts/prompt_text, read from slugs.json there (the sync
# script reads the same file). Slugs the repo has no text for are absent and keep the old
# behaviour (raise).
REPO_PROMPT_FILES: dict[str, str] = json.loads((REPO_PROMPT_DIR / "slugs.json").read_text())


# How long a Braintrust outage is remembered per prompt, so the repo text is served
# without calling Braintrust (and waiting for it to fail) again on every turn.
FALLBACK_TTL_SECONDS = 60


def resolve_core_prompt_slug(requested: str | None, staff: bool = False) -> str:
    """Return the slug a client may use: the default, or one on the allow-list.

    PROMPT_SLUG_ALLOWLIST (comma separated, in settings) adds extra slugs, e.g. for evals.
    Verified staff (the same check as Labs) may use any slug, so the staff settings panel
    keeps working. Anything else falls back to the default so a client cannot pick an
    arbitrary prompt.
    """
    default = settings.CORE_PROMPT_SLUG
    requested = (requested or "").strip()
    if not requested or requested == default:
        return default
    if staff:
        return requested
    if requested in getattr(settings, "PROMPT_SLUG_ALLOWLIST", ()):
        return requested
    logger.warning("Prompt slug %r is not on the allow-list; using %r", requested, default)
    return default


def _read_repo_prompt(prompt_id: str, build_vars: dict[str, str] | None) -> str | None:
    stem = REPO_PROMPT_FILES.get(prompt_id)
    if not stem:
        return None
    path = REPO_PROMPT_DIR / f"{stem}.md"
    if not path.is_file():
        logger.warning(
            "No repo fallback for prompt '%s': %s is missing (run prompts/sync_from_braintrust.py)",
            prompt_id,
            path,
        )
        return None
    text = path.read_text()
    if not text.strip():
        logger.warning("No repo fallback for prompt '%s': %s is empty", prompt_id, path)
        return None
    for key, value in (build_vars or {}).items():
        text = text.replace("{{" + key + "}}", value)
    return text


@dataclass
class CorePrompt:
    """Core prompt text with versioning metadata."""

    text: str
    prompt_id: str
    version: str


class PromptService:
    """
    Service for fetching and caching the core prompt from Braintrust.

    Features:
    - Braintrust prompt registry integration (required)
    - In-memory caching with TTL
    - Version tracking for reproducibility
    """

    def __init__(
        self,
        api_key: str | None = None,
        project_name: str | None = None,
        cache_ttl_seconds: int = 300,
    ):
        """
        Initialize the prompt service.

        Args:
            api_key: Braintrust API key (default: from env)
            project_name: Braintrust project name (default: from env)
            cache_ttl_seconds: How long to cache prompts
        """
        import braintrust

        self.api_key = api_key or os.environ.get("BRAINTRUST_API_KEY")
        if not self.api_key:
            raise RuntimeError("BRAINTRUST_API_KEY environment variable is required")
        self.project_name = project_name or os.environ.get("BRAINTRUST_PROJECT", "On Site Agent")
        self.cache_ttl = cache_ttl_seconds

        self._cache: dict[str, dict[str, Any]] = {}
        self._cache_lock = Lock()
        self._fallback_until: dict[str, float] = {}
        self._braintrust_client = braintrust

    def get_core_prompt(
        self,
        prompt_id: str | None = None,
        version: str = "stable",
        build_vars: dict[str, str] | None = None,
    ) -> CorePrompt:
        """
        Get the core system prompt.

        Args:
            prompt_id: Braintrust slug for core prompt (default: settings.CORE_PROMPT_SLUG)
            version: Prompt version to fetch
            build_vars: Template variables to substitute in the prompt (e.g. {"response_format": "..."})

        Returns:
            CorePrompt with text and metadata
        """
        prompt_id = prompt_id or settings.CORE_PROMPT_SLUG
        fallback_key = f"{prompt_id}:{version}"
        with self._cache_lock:
            in_outage = self._fallback_until.get(fallback_key, 0.0) > time.time()
        if in_outage:
            fallback = _read_repo_prompt(prompt_id, build_vars)
            if fallback:
                return CorePrompt(text=fallback, prompt_id=prompt_id, version="repo-fallback")
        try:
            prompt_obj, actual_version = self._get_prompt_object(prompt_id, version)
        except RuntimeError as exc:
            fallback = _read_repo_prompt(prompt_id, build_vars)
            if not fallback:
                raise
            logger.warning(
                "Braintrust unreachable for prompt '%s' (%s); serving the repo text for %ds",
                prompt_id,
                exc,
                FALLBACK_TTL_SECONDS,
            )
            with self._cache_lock:
                self._fallback_until[fallback_key] = time.time() + FALLBACK_TTL_SECONDS
            return CorePrompt(text=fallback, prompt_id=prompt_id, version="repo-fallback")
        prompt_text = self._extract_prompt_text(prompt_obj, **(build_vars or {}))
        if not prompt_text:
            raise RuntimeError(f"Prompt '{prompt_id}' returned empty from Braintrust")
        return CorePrompt(text=prompt_text, prompt_id=prompt_id, version=actual_version)

    def _get_prompt_object(self, prompt_id: str, version: str) -> tuple[Any, str]:
        """
        Get a Braintrust prompt object by ID with caching.

        Returns (prompt_object, version_used). The raw prompt object is cached
        so that callers can build it with different template variables.
        """
        cache_key = f"{prompt_id}:{version}"

        with self._cache_lock:
            cached = self._cache.get(cache_key)
            if cached and time.time() - cached["timestamp"] < self.cache_ttl:
                logger.debug("Prompt cache hit: %s (version=%s)", prompt_id, cached["version"])
                return cached["prompt_obj"], cached["version"]

        try:
            fetch_start = time.time()
            prompt_obj, actual_version = self._fetch_prompt_object(prompt_id, version)
            fetch_ms = int((time.time() - fetch_start) * 1000)
        except Exception as exc:
            raise RuntimeError(
                f"Failed to fetch prompt '{prompt_id}' from Braintrust: {exc}"
            ) from exc

        if prompt_obj is None:
            raise RuntimeError(
                f"Prompt '{prompt_id}' returned empty from Braintrust ({fetch_ms}ms)"
            )

        with self._cache_lock:
            self._cache[cache_key] = {
                "prompt_obj": prompt_obj,
                "version": actual_version,
                "timestamp": time.time(),
            }
        logger.info(
            "Prompt fetched from Braintrust: %s (version=%s, %dms)",
            prompt_id,
            actual_version,
            fetch_ms,
        )
        return prompt_obj, actual_version

    def _fetch_prompt_object(self, prompt_id: str, version: str) -> tuple[Any | None, str]:
        """
        Fetch a prompt object from Braintrust.

        Returns (prompt_object, version) or (None, "") if not found.
        Raises on network/API errors (caller handles).
        """
        prompt = self._braintrust_client.load_prompt(
            project=self.project_name,
            slug=prompt_id,
            version=version if version != "stable" else None,
        )

        if prompt is None:
            return None, ""

        actual_version = getattr(prompt, "version", version) or version
        return prompt, str(actual_version)

    def _extract_prompt_text(self, prompt, **build_vars) -> str | None:
        """Extract prompt text from a Braintrust Prompt object.

        Braintrust prompts can be structured in several ways depending on the
        SDK version and how the prompt was created in the UI:

        Path 1: prompt.build() → dict with "messages" (chat format)
            → look for role="system" message → return its content
        Path 2: prompt.build() → dict with "prompt" key (completion format)
        Path 3: prompt.prompt_data.prompt.messages (older SDK object model)
        Path 4: direct attributes (prompt.prompt, .content, .text, .system)

        We try each path in order and return the first successful extraction.
        """
        try:
            if hasattr(prompt, "build"):
                built = prompt.build(**build_vars)
                if isinstance(built, dict):
                    messages = built.get("messages", [])
                    if messages:
                        for msg in messages:
                            if isinstance(msg, dict) and msg.get("role") == "system":
                                content = msg.get("content", "")
                                if isinstance(content, str):
                                    return content
                                if isinstance(content, list):
                                    return "".join(
                                        block.get("text", "")
                                        if isinstance(block, dict)
                                        else str(block)
                                        for block in content
                                    )
                        first_msg = messages[0] if messages else None
                        if first_msg and isinstance(first_msg, dict):
                            content = first_msg.get("content", "")
                            if isinstance(content, str):
                                return content

                    if "prompt" in built:
                        return built["prompt"]

            if hasattr(prompt, "prompt_data"):
                prompt_data = prompt.prompt_data
                if hasattr(prompt_data, "prompt"):
                    block = prompt_data.prompt
                    if hasattr(block, "messages"):
                        messages = block.messages
                        if messages:
                            for msg in messages:
                                if hasattr(msg, "role") and msg.role == "system":
                                    content = getattr(msg, "content", None)
                                    if isinstance(content, str):
                                        return content
                                    if isinstance(content, list):
                                        return "".join(
                                            getattr(part, "text", str(part)) for part in content
                                        )
                            first = messages[0]
                            if hasattr(first, "content"):
                                content = first.content
                                if isinstance(content, str):
                                    return content
                    elif hasattr(block, "content"):
                        return block.content

            for attr in ["prompt", "content", "text", "system"]:
                if hasattr(prompt, attr):
                    val = getattr(prompt, attr)
                    if isinstance(val, str) and val:
                        return val

            logger.warning(f"Could not extract text from prompt object: {type(prompt)}")
            return None

        except Exception as exc:
            logger.warning(f"Error extracting prompt text: {exc}")
            return None

    def invalidate_cache(self, prompt_id: str | None = None) -> None:
        """
        Invalidate cached prompts.

        Args:
            prompt_id: Specific prompt to invalidate, or None for all
        """
        with self._cache_lock:
            if prompt_id:
                keys_to_remove = [k for k in self._cache if k.startswith(f"{prompt_id}:")]
                for key in keys_to_remove:
                    del self._cache[key]
            else:
                self._cache.clear()

        logger.info(f"Prompt cache invalidated: {prompt_id or 'all'}")


get_prompt_service, reset_prompt_service = make_singleton(PromptService)
