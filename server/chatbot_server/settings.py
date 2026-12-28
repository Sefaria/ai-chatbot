"""
Django settings for chatbot_server project.
"""

import os
from decimal import Decimal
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
    "research",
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
from . import personalization_config as _personalization_config
from .model_defaults import AGENT_MODEL as _AGENT_MODEL_DEFAULT
from .model_defaults import APPETIZER_MODEL as _APPETIZER_MODEL_DEFAULT
from .model_defaults import GUARDRAIL_MODEL as _GUARDRAIL_MODEL_DEFAULT
from .model_defaults import RESEARCH_EFFORT, RESEARCH_MODEL, RESEARCH_MODEL_CHOICES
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

# ============================================================================
# Deep research (research/)
# ============================================================================
# off | staff | all (signed-in users). Staff are the Sefaria user ids listed here.
DEEP_RESEARCH_MODE = os.environ.get("DEEP_RESEARCH_MODE", "off").strip().lower()
DEEP_RESEARCH_STAFF_USER_IDS = _read_env_list("DEEP_RESEARCH_STAFF_USER_IDS", "")
# Show the worker's check of search by meaning to everyone who may research, not to staff only:
# for previews, whose secrets cannot be seen from outside
DEEP_RESEARCH_SHOW_CHECKS = os.environ.get("DEEP_RESEARCH_SHOW_CHECKS", "").lower() == "true"
# The Braintrust project that gets one trace of each research run, with what was asked and
# answered (research/record.py). Empty, the default, sends nothing. A privacy decision is
# needed before it is named in production. Needs BRAINTRUST_API_KEY.
DEEP_RESEARCH_BRAINTRUST_PROJECT = os.environ.get("DEEP_RESEARCH_BRAINTRUST_PROJECT", "").strip()
# The server's commit, kept with each run; Coolify gives SOURCE_COMMIT
APP_COMMIT = os.environ.get("SOURCE_COMMIT") or os.environ.get("APP_VERSION", "")
# Where research reads the library: "pageindex" (the sefaria-pageindex service, an MCP server at
# PAGEINDEX_MCP_URL that takes PAGEINDEX_TOKEN) or "sefaria" (the Sefaria API). The worker
# refuses any other value, and never uses one in the other's place.
DEEP_RESEARCH_BACKEND = os.environ.get("DEEP_RESEARCH_BACKEND", "").strip().lower() or "pageindex"
PAGEINDEX_MCP_URL = os.environ.get("PAGEINDEX_MCP_URL", "").strip()
PAGEINDEX_TOKEN = os.environ.get("PAGEINDEX_TOKEN", "").strip()
# Limits for one run: a backstop, well above what a survey needs. A run ends when its plan is
# covered; one real run used 38 calls, 6 minutes and $0.92.
DEEP_RESEARCH_MAX_SECONDS = int(os.environ.get("DEEP_RESEARCH_MAX_SECONDS", "5400"))
DEEP_RESEARCH_MAX_TOOL_CALLS = int(os.environ.get("DEEP_RESEARCH_MAX_TOOL_CALLS", "600"))
DEEP_RESEARCH_MAX_COST_USD = Decimal(os.environ.get("DEEP_RESEARCH_MAX_COST_USD", "12"))
# Limits across runs; a day is a UTC day
DEEP_RESEARCH_RUNS_PER_USER_PER_DAY = int(
    os.environ.get("DEEP_RESEARCH_RUNS_PER_USER_PER_DAY", "10")
)
DEEP_RESEARCH_SITE_COST_PER_DAY_USD = Decimal(
    os.environ.get("DEEP_RESEARCH_SITE_COST_PER_DAY_USD", "90")
)
DEEP_RESEARCH_MAX_ACTIVE_RUNS = int(os.environ.get("DEEP_RESEARCH_MAX_ACTIVE_RUNS", "2"))
# A research on the person's own AI account, through the wallet in their browser: off | staff.
# Staff only, also when DEEP_RESEARCH_MODE is all. There is no "all".
DEEP_RESEARCH_WALLET = os.environ.get("DEEP_RESEARCH_WALLET", "off").strip().lower()
# The run ends with a partial report when the person's page was not heard from for this long
DEEP_RESEARCH_WALLET_PAGE_WAIT_SECONDS = int(
    os.environ.get("DEEP_RESEARCH_WALLET_PAGE_WAIT_SECONDS", "300")
)
# Another browser tab may take over a run's turns when the one that had them was quiet this long
DEEP_RESEARCH_WALLET_QUIET_SECONDS = int(os.environ.get("DEEP_RESEARCH_WALLET_QUIET_SECONDS", "90"))
# Tokens of one run, input (cached included) and output, and of one answer
DEEP_RESEARCH_WALLET_MAX_TOKENS = int(os.environ.get("DEEP_RESEARCH_WALLET_MAX_TOKENS", "10000000"))
DEEP_RESEARCH_WALLET_MAX_OUTPUT_TOKENS = int(
    os.environ.get("DEEP_RESEARCH_WALLET_MAX_OUTPUT_TOKENS", "64000")
)
# Past this size of the conversation the report is asked for; the wallet takes 8M characters
DEEP_RESEARCH_WALLET_MAX_CONVERSATION_CHARS = int(
    os.environ.get("DEEP_RESEARCH_WALLET_MAX_CONVERSATION_CHARS", "2000000")
)
# Wallet runs at once; they count in no other limit of runs at once or of dollars
DEEP_RESEARCH_WALLET_MAX_ACTIVE_RUNS = int(
    os.environ.get("DEEP_RESEARCH_WALLET_MAX_ACTIVE_RUNS", "1")
)
# The usual shortest and longest time of a research, in minutes: shown with a plan and while it
# runs, never as more than the limit above
DEEP_RESEARCH_USUAL_MINUTES = tuple(
    int(n) for n in _read_env_list("DEEP_RESEARCH_USUAL_MINUTES", "10,40")
)
# purge_research deletes runs older than this; their reports stay in chat history
RESEARCH_RETENTION_DAYS = int(os.environ.get("RESEARCH_RETENTION_DAYS", "90"))
# Research is shown as unavailable when no worker was seen for this long
DEEP_RESEARCH_WORKER_STALE_SECONDS = int(os.environ.get("DEEP_RESEARCH_WORKER_STALE_SECONDS", "60"))
# The research worker (manage.py run_research_worker)
# The model that leads, and the models a person may choose instead, with it among them. Each needs
# a price in chat/V2/model_pricing.json. Either may be set alone: a list without the default model
# is led by its first; another model without a list, or a list set to nothing, gives no choice.
DEEP_RESEARCH_MODEL = os.environ.get("DEEP_RESEARCH_MODEL", "").strip()
DEEP_RESEARCH_MODEL_CHOICES = _read_env_list(
    "DEEP_RESEARCH_MODEL_CHOICES",
    ",".join(RESEARCH_MODEL_CHOICES)
    if (DEEP_RESEARCH_MODEL or RESEARCH_MODEL) in RESEARCH_MODEL_CHOICES
    else "",
)
DEEP_RESEARCH_MODEL = DEEP_RESEARCH_MODEL or (
    DEEP_RESEARCH_MODEL_CHOICES[0]
    if DEEP_RESEARCH_MODEL_CHOICES and RESEARCH_MODEL not in DEEP_RESEARCH_MODEL_CHOICES
    else RESEARCH_MODEL
)
# How much the model thinks: low, medium, high, xhigh or max. Its thinking cannot be turned off.
DEEP_RESEARCH_EFFORT = os.environ.get("DEEP_RESEARCH_EFFORT", RESEARCH_EFFORT).strip().lower()
# claude, or scripted (plays RESEARCH_SCRIPT instead of calling a model; debug only)
RESEARCH_LOOP = os.environ.get("RESEARCH_LOOP", "claude").strip().lower()
RESEARCH_SCRIPT = os.environ.get("RESEARCH_SCRIPT", "")
# Kept back from a run's limits for writing the report and correcting it. A real run took 93
# seconds to write its report. The money is the least kept: a long research keeps more, for its
# conversation at the cache-write price (research/budget.py).
DEEP_RESEARCH_REPORT_RESERVE_SECONDS = int(
    os.environ.get("DEEP_RESEARCH_REPORT_RESERVE_SECONDS", "900")
)
DEEP_RESEARCH_REPORT_RESERVE_USD = Decimal(os.environ.get("DEEP_RESEARCH_REPORT_RESERVE_USD", "3"))
DEEP_RESEARCH_PLAN_SECONDS = int(os.environ.get("DEEP_RESEARCH_PLAN_SECONDS", "150"))
# A question not answered or a plan not started expires after this long
DEEP_RESEARCH_PLAN_TTL_HOURS = int(os.environ.get("DEEP_RESEARCH_PLAN_TTL_HOURS", "24"))
# A claimed run is another worker's to take after this long without a heartbeat
DEEP_RESEARCH_LEASE_SECONDS = int(os.environ.get("DEEP_RESEARCH_LEASE_SECONDS", "30"))
# How often the worker looks for work and for a stop
DEEP_RESEARCH_POLL_SECONDS = float(os.environ.get("DEEP_RESEARCH_POLL_SECONDS", "0.5"))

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
