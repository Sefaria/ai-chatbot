"""
Django settings for chatbot_server project.
"""

import os
from pathlib import Path

from corsheaders.defaults import default_headers
from django.core.exceptions import ImproperlyConfigured

try:
    import whitenoise  # noqa: F401

    _WHITENOISE_AVAILABLE = True
except ImportError:
    _WHITENOISE_AVAILABLE = False

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent

# Load environment variables from .env file
# Loads from server/.env (same directory as manage.py)
try:
    from dotenv import load_dotenv

    # Load .env from the server directory (parent of chatbot_server)
    env_path = BASE_DIR / ".env"
    load_dotenv(dotenv_path=env_path)
except ImportError:
    pass

# Development-only fallbacks. Outside DEBUG the checks after CHATBOT_USER_TOKEN_SECRET refuse them.
_DEV_SECRET_KEY = "django-insecure-dev-key-change-in-production"
_DEV_TOKEN_SECRET = "secret"

# SECURITY WARNING: keep the secret key used in production secret!
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", _DEV_SECRET_KEY)

# SECURITY WARNING: don't run with debug turned on in production!
# Off unless DJANGO_DEBUG=true, so a deployment that omits the variable fails closed.
DEBUG = os.environ.get("DJANGO_DEBUG", "False").lower() == "true"


def _read_env_list(name: str, default: str) -> list[str]:
    """Read a comma-separated environment variable into a list of non-empty items."""
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


# Hosts this server answers for. Comma-separated; the "*" default keeps the previous any-host behavior.
ALLOWED_HOSTS = _read_env_list("DJANGO_ALLOWED_HOSTS", "*")

# Application definition
INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.staticfiles",
    "corsheaders",
    "rest_framework",
    "chat",
    "mcp_auth",
    "findings",
]

MIDDLEWARE = [
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.common.CommonMiddleware",
    # Which Sefaria this request talks to, from its Origin (chat/sefaria_base_url.py).
    "chat.sefaria_base_url.SefariaBaseUrlMiddleware",
]

if _WHITENOISE_AVAILABLE:
    MIDDLEWARE.append("whitenoise.middleware.WhiteNoiseMiddleware")

ROOT_URLCONF = "chatbot_server.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
            ],
        },
    },
]

WSGI_APPLICATION = "chatbot_server.wsgi.application"

# Database - using postgres for production
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ.get("DB_NAME"),
        "USER": os.environ.get("DB_USER"),
        "PASSWORD": os.environ.get("DB_PASSWORD"),
        "HOST": os.environ.get("DB_HOST"),
        "PORT": os.environ.get("DB_PORT"),
    }
}

# Internationalization
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

# Static files
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_URL = "/static/"

# WhiteNoise configuration for serving static files in production
if _WHITENOISE_AVAILABLE:
    STORAGES = {
        "staticfiles": {
            "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
        },
    }

# Default primary key field type
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# CORS settings. Comma-separated CHATBOT_CORS_ALLOWED_ORIGINS restricts browser access to the listed
# origins. Unset keeps the allow-all behavior for development and existing embeds.
CORS_ALLOWED_ORIGINS = _read_env_list("CHATBOT_CORS_ALLOWED_ORIGINS", "")
CORS_ALLOW_ALL_ORIGINS = not CORS_ALLOWED_ORIGINS

# Allow all methods
CORS_ALLOW_METHODS = [
    "DELETE",
    "GET",
    "OPTIONS",
    "PATCH",
    "POST",
    "PUT",
]

# CORS headers for SSE streaming
CORS_ALLOW_HEADERS = list(default_headers) + [
    "x-origin",
]


# Credentials are not sent cross-origin; requests authenticate in the request body, not with cookies.
CORS_ALLOW_CREDENTIALS = False

# Expose headers needed for SSE
CORS_EXPOSE_HEADERS = [
    "Content-Type",
    "Cache-Control",
    "X-Accel-Buffering",
]

# Allow preflight requests to be cached
CORS_PREFLIGHT_MAX_AGE = 86400

# REST Framework settings
REST_FRAMEWORK = {
    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
    ],
    "DEFAULT_PARSER_CLASSES": [
        "rest_framework.parsers.JSONParser",
    ],
    "UNAUTHENTICATED_USER": None,
}

# ============================================================================
# LangSmith Tracing Configuration
# ============================================================================
# Set these environment variables to enable LangSmith tracing:
# - LANGSMITH_API_KEY=<your-api-key>
# - LANGSMITH_PROJECT=sefaria-chatbot (optional, defaults to this)
# - LANGSMITH_ENDPOINT=https://api.smith.langchain.com (optional)

# ============================================================================
# Braintrust Configuration (Prompts + Evals)
# ============================================================================
# Set these environment variables to enable Braintrust:
# - BRAINTRUST_API_KEY=<your-api-key>
# - BRAINTRUST_PROJECT=On Site Agent (optional, defaults to this)

# Environment tag for logging
ENVIRONMENT = os.environ.get("ENVIRONMENT", "dev")

# Braintrust logging toggle — set to "false" to disable all tracing
BRAINTRUST_LOGGING_ENABLED = os.environ.get("BRAINTRUST_LOGGING_ENABLED", "true").lower() == "true"


# Prompt slug defaults (Braintrust)
# These slugs identify which Braintrust prompt to fetch for each service.
CORE_PROMPT_SLUG = os.environ.get("CORE_PROMPT_SLUG", "core-8fbc")
GUARDRAIL_PROMPT_SLUG = os.environ.get("GUARDRAIL_PROMPT_SLUG", "guardrail-checker")
ROUTER_PROMPT_SLUG = os.environ.get("ROUTER_PROMPT_SLUG", "router-classifier")
REWRITER_PROMPT_SLUG = os.environ.get("REWRITER_PROMPT_SLUG", "question-rewriter")
TRANSLATION_PROMPT_SLUG = os.environ.get("TRANSLATION_PROMPT_SLUG", "Translation")

# Personalization prompt chapters: read from Braintrust by these live slugs by default, like the core
# prompt (pushed by prompts/personalization.py). An environment can override a slug; an empty value
# selects the bundled .md file, and Braintrust failures fall back to it as well.
PERSONALIZATION_PROMPT_SLUG_ANSWER = os.environ.get(
    "PERSONALIZATION_PROMPT_SLUG_ANSWER", "la-p13n-personalization-answer"
)
PERSONALIZATION_PROMPT_SLUG_PROFILE_UPDATE = os.environ.get(
    "PERSONALIZATION_PROMPT_SLUG_PROFILE_UPDATE", "la-p13n-profile-update"
)
PERSONALIZATION_PROMPT_SLUG_PROFILE_ALTER = os.environ.get(
    "PERSONALIZATION_PROMPT_SLUG_PROFILE_ALTER", "la-p13n-profile-alter"
)
RESPONSE_FORMAT_PROMPT_SLUG = os.environ.get("RESPONSE_FORMAT_PROMPT_SLUG", "response-format")

# ============================================================================
# Chat User Token Configuration
# ============================================================================
# Token secret used to decrypt incoming userId values for chat requests.
CHATBOT_USER_TOKEN_SECRET = os.environ.get("CHATBOT_USER_TOKEN_SECRET", _DEV_TOKEN_SECRET)

# Refuse to start with missing or placeholder secrets outside DEBUG. An empty token secret would
# otherwise silently skip decryption, so it is rejected too. Values wrapped in <...> are the
# template text from .env.example.
if not DEBUG:
    if not SECRET_KEY or SECRET_KEY == _DEV_SECRET_KEY:
        raise ImproperlyConfigured(
            "DJANGO_SECRET_KEY must be set to a real secret when DJANGO_DEBUG is off."
        )
    if (
        not CHATBOT_USER_TOKEN_SECRET
        or CHATBOT_USER_TOKEN_SECRET == _DEV_TOKEN_SECRET
        or CHATBOT_USER_TOKEN_SECRET.startswith("<")
    ):
        raise ImproperlyConfigured(
            "CHATBOT_USER_TOKEN_SECRET must be set to a real secret when DJANGO_DEBUG is off."
        )

# MCP sign-in (mcp_auth, mcp_server /mcp/user and /mcp/admin). See
# docs/plans/2026-10-18-mcp-consolidation.md.
# MCP_TOKEN_SECRET is shared with Sefaria-Project (mcp-login and mcp tokens);
# MCP_OAUTH_SIGNING_KEY is shared with the MCP process (access-token JWTs). Either unset
# disables sign-in.
MCP_TOKEN_SECRET = os.environ.get("MCP_TOKEN_SECRET") or None
MCP_OAUTH_SIGNING_KEY = os.environ.get("MCP_OAUTH_SIGNING_KEY") or None
MCP_OAUTH_ISSUER = os.environ.get("MCP_OAUTH_ISSUER", "https://chat.sefaria.org").rstrip("/")
MCP_USER_RESOURCE_URL = os.environ.get("MCP_USER_RESOURCE_URL", f"{MCP_OAUTH_ISSUER}/mcp/user")
# Beside /mcp/user by default: the MCP process may be on another host than the issuer.
MCP_ADMIN_RESOURCE_URL = os.environ.get(
    "MCP_ADMIN_RESOURCE_URL", f"{MCP_USER_RESOURCE_URL.rstrip('/').rsplit('/', 1)[0]}/admin"
)
# Findings (findings app): public links point at these hosts.
CHAT_PUBLIC_URL = os.environ.get("CHAT_PUBLIC_URL", MCP_OAUTH_ISSUER).rstrip("/")
SEFARIA_WEB_URL = os.environ.get("SEFARIA_WEB_URL", "https://www.sefaria.org").rstrip("/")
# New findings one user may save in 24 hours; they are public at once.
FINDINGS_DAILY_LIMIT = int(os.environ.get("FINDINGS_DAILY_LIMIT", "20"))
SEFARIA_MCP_AUTHORIZE_URL = os.environ.get(
    "SEFARIA_MCP_AUTHORIZE_URL", "https://www.sefaria.org/api/mcp/authorize"
)

# ============================================================================
# Anthropic API Configuration
# ============================================================================
# Set ANTHROPIC_API_KEY environment variable.
#
# Model defaults: Sonnet for the main agent, Haiku for lightweight tasks
# (guardrail classification, summarization). Override via env vars.
from . import personalization_config as _personalization_config
from .model_defaults import AGENT_MODEL as _AGENT_MODEL_DEFAULT
from .model_defaults import APPETIZER_MODEL as _APPETIZER_MODEL_DEFAULT
from .model_defaults import GUARDRAIL_MODEL as _GUARDRAIL_MODEL_DEFAULT
from .model_defaults import ROUTER_MODEL as _ROUTER_MODEL_DEFAULT

# Profile and Instructions personalization (see chat/V2/personalization/README.md and gate.py).
# Tunables (model, timeouts, sizes, cost limits): read once here from PERSONALIZATION_* variables,
# validated, and read by the code through personalization.config.get(). A bad value stops startup.
PERSONALIZATION = _personalization_config.load()
# The production switch: on, every signed-in user gets Profile and Instructions in any environment,
# production included. Off (default), the lab path below is the only way in. Also the kill switch.
PERSONALIZATION_ENABLED = os.environ.get("PERSONALIZATION_ENABLED") == "true"
# A request-level override works only on a non-production ENVIRONMENT (the lab path).
PERSONALIZATION_OVERRIDE_ENABLED = os.environ.get("PERSONALIZATION_OVERRIDE_ENABLED") == "true"
# Queue the Profile job after every successful personalized-eligible reply, for every signed-in
# user, in any environment. Independent of the lab switch. Off: the Profile is built only by the
# nightly `personalization_dream` and Run Now.
PERSONALIZATION_EVERY_MESSAGE = os.environ.get("PERSONALIZATION_EVERY_MESSAGE") == "true"
# Record the Profile and Instructions text a turn injected in its trace metadata
# (`profile_injected`, `instructions_injected`), in any environment. Off (default): only the lab
# path records it, and production traces carry codes and numbers only.
PERSONALIZATION_TRACE_INJECTED = os.environ.get("PERSONALIZATION_TRACE_INJECTED") == "true"

AGENT_MODEL = os.environ.get("AGENT_MODEL", _AGENT_MODEL_DEFAULT)
APPETIZER_MODEL = os.environ.get("APPETIZER_MODEL", _APPETIZER_MODEL_DEFAULT)
GUARDRAIL_MODEL = os.environ.get("GUARDRAIL_MODEL", _GUARDRAIL_MODEL_DEFAULT)
GUARDRAIL_OUTPUT_CONFIG = {
    "format": {
        "type": "json_schema",
        "schema": {
            "type": "object",
            "properties": {
                "decision": {
                    "type": "string",
                    "enum": ["ALLOW", "BLOCK"],
                },
                "reason": {
                    "type": "string",
                    "description": "Brief note for ALLOW, or a complete user-facing message for BLOCK",
                },
            },
            "required": ["decision", "reason"],
            "additionalProperties": False,
        },
    }
}
ROUTER_MODEL = os.environ.get("ROUTER_MODEL", _ROUTER_MODEL_DEFAULT)
SUMMARY_MODEL = os.environ.get("SUMMARY_MODEL", "claude-haiku-4-5-20251001")
LOAD_TEST_MODEL = os.environ.get("LOAD_TEST_MODEL", "claude-haiku-4-5-20251001")

# ============================================================================
# Sefaria API Configuration (optional)
# ============================================================================
# - SEFARIA_API_BASE_URL (default: https://www.sefaria.org)
# - CHATBOT_ALLOWED_SEFARIA_HOSTS (default: none): the Sefaria pages this deployment
#   serves, matched against a request's Origin: such a request uses that Sefaria, and
#   only such requests may come from logged-out visitors (anonId). Production needs
#   "www.sefaria.org,www.sefaria.org.il"; a dev deployment can add
#   "*.cauldron.sefaria.org". Unset means no logged-out visitors at all
#   (see chat/sefaria_base_url.py)
# - SEFARIA_AI_TOKEN (for authenticated semantic search requests)

# Logging configuration
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "{levelname} {asctime} {module} {message}",
            "style": "{",
        },
        "chat": {
            "format": "{asctime} | {message}",
            "style": "{",
            "datefmt": "%H:%M:%S",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "verbose",
        },
        "chat_console": {
            "class": "logging.StreamHandler",
            "formatter": "chat",
        },
    },
    "loggers": {
        "chat": {
            "handlers": ["chat_console"],
            "level": "INFO",
            "propagate": False,
        },
        "chat.agent": {
            "handlers": ["chat_console"],
            "level": "INFO",
            "propagate": False,
        },
        "chat.prompts": {
            "handlers": ["chat_console"],
            "level": "INFO",
            "propagate": False,
        },
        "chat.tracing": {
            "handlers": ["chat_console"],
            "level": "INFO",
            "propagate": False,
        },
        "chat.logging": {
            "handlers": ["chat_console"],
            "level": "INFO",
            "propagate": False,
        },
        "chat.summarization": {
            "handlers": ["chat_console"],
            "level": "INFO",
            "propagate": False,
        },
        "chat.appetizer": {
            "handlers": ["chat_console"],
            "level": "INFO",
            "propagate": False,
        },
        "django": {
            "handlers": ["console"],
            "level": "INFO",
        },
    },
}

# The widget bundle is a .cjs file that the lab page loads with a script tag.
WHITENOISE_MIMETYPES = {".cjs": "application/javascript"}
