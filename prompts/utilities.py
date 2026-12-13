"""Shared helpers for prompt push scripts."""

import argparse
import os
import pathlib
import sys

_PROMPTS_DIR = pathlib.Path(__file__).resolve().parent
_PROMPT_TEXT_DIR = _PROMPTS_DIR / "prompt_text"
_REPO_ROOT = _PROMPTS_DIR.parent

# Reach server/chatbot_server without booting Django.
sys.path.insert(0, str(_REPO_ROOT / "server"))
from chatbot_server import model_defaults  # noqa: E402
from chatbot_server.model_profiles import DEFAULT_PROFILE, get_profile, sampling_kwargs  # noqa: E402


def read_prompt_text(name: str) -> str:
    """Return the prompt text for `name` from prompts/prompt_text/<name>.md.

    Resolves relative to this file, not the current working directory,
    so the call works regardless of where the push script is invoked from.
    """
    return (_PROMPT_TEXT_DIR / f"{name}.md").read_text()


# kind -> (profile slug field, profile file field, Braintrust name, description)
_PROFILE_PROMPTS = {
    "core": (
        "core_prompt_slug",
        "core_prompt_file",
        "Core",
        "Top-level system prompt for the Sefaria assistant",
    ),
    "response_format": (
        "response_format_prompt_slug",
        "response_format_prompt_file",
        "Response Format",
        "Formatting instructions injected into the core agent system prompt via {{response_format}}",
    ),
}


def push_profile_prompt(kind: str, argv: list[str] | None = None) -> int:
    """Publish the core or response_format prompt of a model profile to Braintrust.

    `--profile` defaults to ANSWER_MODEL_PROFILE, then to the default profile. The
    profile's prompt file goes to the profile's slug, unless PROMPT_SLUG_OVERRIDE is set.
    Safety gate: refuses unless PROMPT_SLUG_OVERRIDE (sandbox) or BRAINTRUST_PUSH_TARGET=prod
    (CI / emergency only) is set, which keeps routine prod pushes restricted to CI.
    """
    slug_field, file_field, base_name, description = _PROFILE_PROMPTS[kind]
    parser = argparse.ArgumentParser(
        description=f"Publish the {kind} prompt to Braintrust."
    )
    parser.add_argument(
        "--profile",
        default=os.environ.get("ANSWER_MODEL_PROFILE") or DEFAULT_PROFILE,
        help="model profile (default: ANSWER_MODEL_PROFILE, else %(default)s)",
    )
    profile = get_profile(parser.parse_args(argv).profile)

    profile_slug = getattr(profile, slug_field)
    slug_override = os.environ.get("PROMPT_SLUG_OVERRIDE")
    push_target = os.environ.get("BRAINTRUST_PUSH_TARGET")
    if not slug_override and push_target != "prod":
        print(
            "ERROR: local pushes must target a sandbox slug.\n"
            "\n"
            "  Set PROMPT_SLUG_OVERRIDE=<prod-slug>-<yourname>-<purpose> to test:\n"
            f"    PROMPT_SLUG_OVERRIDE={profile_slug}-yourname-test "
            f"python prompts/{kind}.py --profile {profile.name}\n"
            "\n"
            "  Prod pushes happen via the push-prompts CI workflow on merge to main.\n"
            "  If you genuinely need to push to prod from your laptop (e.g. CI is\n"
            "  down), set BRAINTRUST_PUSH_TARGET=prod — see prompts/plan.md.\n",
            file=sys.stderr,
        )
        return 2

    slug = slug_override or profile_slug
    # Prefix name so sandbox pushes are visually distinct in the Braintrust UI.
    prod_slug = getattr(get_profile(DEFAULT_PROFILE), slug_field)
    name = base_name if slug == prod_slug else f"[test] {base_name}"
    # Metadata for Braintrust: the runtime reads AGENT_MODEL from env/settings independently.
    model = os.environ.get("AGENT_MODEL") or profile.agent_model
    params = {"max_tokens": model_defaults.AGENT_MAX_TOKENS}
    if sampling_kwargs(model, model_defaults.AGENT_TEMPERATURE):
        params["temperature"] = model_defaults.AGENT_TEMPERATURE
    prompt = (_REPO_ROOT / getattr(profile, file_field)).read_text()

    import braintrust

    project = braintrust.projects.create(name="On Site Agent")
    created = project.prompts.create(
        name=name,
        slug=slug,
        description=description,
        model=model,
        prompt=prompt,
        params=params,
        if_exists="replace",
    )
    project.add_prompt(created)
    project.publish()
    print(f"Pushed: {slug}")
    return 0
