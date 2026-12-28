"""Which model loop this server runs."""

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from .base import ModelLoop


def make_loop() -> ModelLoop:
    if settings.RESEARCH_LOOP == "claude":
        from .claude_sdk import ClaudeSDKLoop

        return ClaudeSDKLoop(settings.DEEP_RESEARCH_MODEL)
    if settings.RESEARCH_LOOP == "scripted":
        if not settings.DEBUG:
            raise ImproperlyConfigured("RESEARCH_LOOP=scripted is for DJANGO_DEBUG=True only")
        from .scripted import ScriptedLoop

        return ScriptedLoop.from_file(settings.RESEARCH_SCRIPT, settings.DEEP_RESEARCH_MODEL)
    raise ImproperlyConfigured("RESEARCH_LOOP must be claude or scripted")
