"""Default model identifiers and sampling params shared by settings.py, the
runtime callsites, and prompts/*.py.

The ids come from the default profile in model_profiles.py (the one place to
change a model, see docs/MODEL_UPGRADE.md). Pure Python, so prompt push scripts
can import this without booting Django.
"""

try:
    from .model_profiles import get_profile
except (
    ImportError
):  # run as a script (push-prompts.yml: python server/chatbot_server/model_defaults.py)
    from model_profiles import get_profile

_DEFAULT = get_profile()

AGENT_MODEL = _DEFAULT.agent_model
AGENT_MAX_TOKENS = 8000
AGENT_TEMPERATURE = 0.7

# The topic appetizer uses the same model as the main agent by default.
APPETIZER_MODEL = _DEFAULT.appetizer_model

GUARDRAIL_MODEL = _DEFAULT.guardrail_model
GUARDRAIL_MAX_TOKENS = _DEFAULT.guardrail_max_tokens
GUARDRAIL_TEMPERATURE = 0.0

ROUTER_MODEL = _DEFAULT.router_model
ROUTER_MAX_TOKENS = _DEFAULT.router_max_tokens
ROUTER_TEMPERATURE = 0.0
