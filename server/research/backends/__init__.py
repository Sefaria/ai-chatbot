"""Which search backend deep research uses: DEEP_RESEARCH_BACKEND. Never one in another's place."""

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

BACKENDS = ("pageindex", "sefaria")


class BackendFactory:
    """Makes a run's backend, and says whether the chosen one can be used."""

    def __init__(self, name: str):
        self.name = name

    def __call__(self, base_url: str = ""):
        # Imported here: the PageIndex backend needs the models, which this package is under.
        if self.name == "sefaria":
            from .sefaria import SefariaBackend

            return SefariaBackend(base_url)
        from .pageindex import PageIndexBackend

        return PageIndexBackend(settings.PAGEINDEX_MCP_URL, settings.PAGEINDEX_TOKEN, base_url)

    async def check(self) -> str | None:
        """None when a run can be researched, else why not, in words that are safe to log."""
        if self.name == "sefaria":
            return None
        from .pageindex import check

        return await check(settings.PAGEINDEX_MCP_URL, settings.PAGEINDEX_TOKEN)


def backend_factory() -> BackendFactory:
    name = settings.DEEP_RESEARCH_BACKEND
    if name not in BACKENDS:
        raise ImproperlyConfigured(
            f"DEEP_RESEARCH_BACKEND is {name!r}; it must be one of {', '.join(BACKENDS)}"
        )
    return BackendFactory(name)
