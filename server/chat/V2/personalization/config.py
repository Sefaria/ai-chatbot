"""Personalization tunables. The module lives in `chatbot_server/personalization_config.py` so
`settings.py` can load it without importing the `chat` package; this re-exports it for the app code
(`from . import config`; `config.get()`)."""

from chatbot_server.personalization_config import *  # noqa: F401,F403
