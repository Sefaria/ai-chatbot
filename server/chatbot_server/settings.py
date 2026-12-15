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
# CORE_PROMPT_SLUG and RESPONSE_FORMAT_PROMPT_SLUG come from the active model profile (below).
GUARDRAIL_PROMPT_SLUG = os.environ.get("GUARDRAIL_PROMPT_SLUG", "guardrail-checker")
ROUTER_PROMPT_SLUG = os.environ.get("ROUTER_PROMPT_SLUG", "router-classifier")
REWRITER_PROMPT_SLUG = os.environ.get("REWRITER_PROMPT_SLUG", "question-rewriter")
TRANSLATION_PROMPT_SLUG = os.environ.get("TRANSLATION_PROMPT_SLUG", "Translation")
# Core prompt slugs a client may pick, besides CORE_PROMPT_SLUG. "core-v2" is the live v2
# core prompt that existing clients and evals select; PROMPT_SLUG_ALLOWLIST (comma
# separated) adds more.
PROMPT_SLUG_ALLOWLIST = ("core-v2",) + tuple(
    s.strip() for s in os.environ.get("PROMPT_SLUG_ALLOWLIST", "").split(",") if s.strip()
)

# Sefaria user ids (comma separated) that may use Lab features and the sheet tools. The server
# decides this from the verified token identity; the request's own `labs` field is never trusted.
# is_staff in Braintrust traces and the topics_eligible flag follow this list too: is_staff means
# "on LABS_STAFF_USER_IDS", so a deployment that leaves it empty logs real staff as non-staff,
# and the X-Is-Staff header and isStaff field are ignored. Set it in every deployment.
LABS_STAFF_USER_IDS = tuple(
    s.strip() for s in os.environ.get("LABS_STAFF_USER_IDS", "").split(",") if s.strip()
)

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
MCP_OAUTH_ISSUER = os.environ.get("MCP_OAUTH_ISSUER", "https://chat.sefaria.org")
MCP_USER_RESOURCE_URL = os.environ.get("MCP_USER_RESOURCE_URL", f"{MCP_OAUTH_ISSUER}/mcp/user")
# Beside /mcp/user by default: the MCP process may be on another host than the issuer.
MCP_ADMIN_RESOURCE_URL = os.environ.get(
    "MCP_ADMIN_RESOURCE_URL", f"{MCP_USER_RESOURCE_URL.rstrip('/').rsplit('/', 1)[0]}/admin"
)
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
from .model_profiles import get_profile, resolve_settings

# ANSWER_MODEL_PROFILE picks the model ids, prompt slugs and API flags (model_profiles.py).
# The per-setting env vars below still win over the profile when set.
ANSWER_MODEL_PROFILE = os.environ.get("ANSWER_MODEL_PROFILE", "sonnet-4-6")
ACTIVE_MODEL_PROFILE = get_profile(ANSWER_MODEL_PROFILE)
_PROFILE_SETTINGS = resolve_settings(ANSWER_MODEL_PROFILE, os.environ)

AGENT_MODEL = _PROFILE_SETTINGS["AGENT_MODEL"]
APPETIZER_MODEL = _PROFILE_SETTINGS["APPETIZER_MODEL"]
GUARDRAIL_MODEL = _PROFILE_SETTINGS["GUARDRAIL_MODEL"]
CORE_PROMPT_SLUG = _PROFILE_SETTINGS["CORE_PROMPT_SLUG"]
RESPONSE_FORMAT_PROMPT_SLUG = _PROFILE_SETTINGS["RESPONSE_FORMAT_PROMPT_SLUG"]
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
ROUTER_MODEL = _PROFILE_SETTINGS["ROUTER_MODEL"]
SUMMARY_MODEL = _PROFILE_SETTINGS["SUMMARY_MODEL"]
LOAD_TEST_MODEL = os.environ.get("LOAD_TEST_MODEL", "claude-haiku-4-5-20251001")

# ============================================================================
# Agent turn and spend caps
# ============================================================================
# - AGENT_MAX_TURNS: model calls the agent loop may take (default 25; tune from the measured
#   distribution). The repair pass is held to AGENT_REPAIR_MAX_TURNS.
# - AGENT_MAX_BUDGET_USD: spend cap per turn; the link-repair rerun draws on what is left of it.
# - AGENT_TURN_TIMEOUT_S: wall-clock limit per agent run.
# - AGENT_DUPLICATE_TOOL_CALL_LIMIT: identical tool calls (same tool, same input) allowed in one run.
AGENT_MAX_OUTPUT_TOKENS = int(os.environ.get("AGENT_MAX_OUTPUT_TOKENS", "8000"))
AGENT_MAX_TURNS = int(os.environ.get("AGENT_MAX_TURNS", "25"))
AGENT_REPAIR_MAX_TURNS = int(os.environ.get("AGENT_REPAIR_MAX_TURNS", "3"))
AGENT_MAX_BUDGET_USD = float(os.environ.get("AGENT_MAX_BUDGET_USD", "1.0"))
AGENT_TURN_TIMEOUT_S = float(os.environ.get("AGENT_TURN_TIMEOUT_S", "180"))
# SEMANTIC_SEARCH_TIMEOUT_S: knn-search request timeout; a timeout or 504 goes straight to the keyword fallback.
SEMANTIC_SEARCH_TIMEOUT_S = float(os.environ.get("SEMANTIC_SEARCH_TIMEOUT_S", "8"))
AGENT_DUPLICATE_TOOL_CALL_LIMIT = int(os.environ.get("AGENT_DUPLICATE_TOOL_CALL_LIMIT", "3"))

# ============================================================================
# Agent tool surface
# ============================================================================
# - AGENT_TOOL_SURFACE_ENFORCE: when true, a non-Sefaria tool in the CLI's init message aborts the turn;
#   by default (false) it is only logged and flagged on the trace (tool_surface_ok=false).
AGENT_TOOL_SURFACE_ENFORCE = os.environ.get("AGENT_TOOL_SURFACE_ENFORCE", "false").lower() == "true"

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
