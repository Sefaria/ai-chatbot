"""Personalization prompt chapters for the Sefaria assistant.

Run directly to push the personalization chapters to Braintrust, the same
way prompts/core.py pushes the main prompt. With no env vars set the push is
blocked by a safety gate. Set PROMPT_SLUG_OVERRIDE=<suffix> to push sandbox
copies instead: each live slug becomes `<live slug>-<suffix>` and the name gets
a "[test] " prefix. (This differs from core.py, where the override is the whole
slug, because this one script pushes several prompts.)

The chapter text is read straight from the bundled .md files the server ships
(server/chat/V2/prompts/chapters/), so this script needs only `braintrust`
installed and imports nothing from Django or the chat package.
"""

import argparse
import difflib
import os
import pathlib
import subprocess
import sys

import braintrust

# Reach server/chatbot_server/model_defaults.py without booting Django.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "server"))
from chatbot_server.model_defaults import (
    AGENT_MAX_TOKENS,
    AGENT_TEMPERATURE,
)
from chatbot_server.model_defaults import AGENT_MODEL as AGENT_MODEL_DEFAULT

CHAPTERS_DIR = (
    pathlib.Path(__file__).resolve().parent.parent
    / "server"
    / "chat"
    / "V2"
    / "prompts"
    / "chapters"
)

# (chapter file stem, live slug, display name, description)
PROMPTS = [
    (
        "personalization_answer",
        "la-p13n-personalization-answer",
        "LA Personalization Answer",
        "Answering-time personalization guidance",
    ),
    (
        "personalization_profile_used",
        "la-p13n-personalization-profile-used",
        "LA Personalization Profile Used",
        "Profile-used notice guidance for personalized answers",
    ),
    (
        "profile_update",
        "la-p13n-profile-update",
        "LA Profile Update",
        "Nightly build of the user profile from recent prompts",
    ),
    (
        "profile_alter",
        "la-p13n-profile-alter",
        "LA Profile Alter",
        "Applies a user's alter request to their profile",
    ),
]

# Metadata for Braintrust only: the runtime picks its own models and params per call.
MODEL = os.environ.get("AGENT_MODEL", AGENT_MODEL_DEFAULT)
PARAMS = {"temperature": AGENT_TEMPERATURE, "max_tokens": AGENT_MAX_TOKENS}
# The profile calls run at temperature 0 in code (server/chat/V2/personalization/llm.py); show that here.
PROFILE_PARAMS = {**PARAMS, "temperature": 0}
PROFILE_SLUGS = {"la-p13n-profile-update", "la-p13n-profile-alter"}
PROJECT = "On Site Agent"


def build_prompts(env=None, only=None):
    """The list of (slug, name, description, text) to push for the given environment.

    `only` restricts the push to those live slugs (the unsuffixed ones in PROMPTS).
    """
    env = os.environ if env is None else env
    suffix = env.get("PROMPT_SLUG_OVERRIDE")
    out = []
    for stem, slug, name, description in PROMPTS:
        if only is not None and slug not in only:
            continue
        if suffix:
            slug = f"{slug}-{suffix}"
            name = f"[test] {name}"
        text = (CHAPTERS_DIR / f"{stem}.md").read_text(encoding="utf-8")
        out.append((slug, name, description, text))
    return out


def check_gate(env=None):
    """Exit 2 unless PROMPT_SLUG_OVERRIDE (sandbox) or BRAINTRUST_PUSH_TARGET=prod is set.

    Same gate as prompts/core.py: keeps routine prod pushes restricted to the CI workflow.
    """
    env = os.environ if env is None else env
    if (
        not env.get("PROMPT_SLUG_OVERRIDE")
        and env.get("BRAINTRUST_PUSH_TARGET") != "prod"
    ):
        print(
            "ERROR: local pushes must target a sandbox slug.\n"
            "\n"
            "  Set PROMPT_SLUG_OVERRIDE=<yourname>-<purpose> to test; each live slug\n"
            "  gets that suffix appended:\n"
            "    PROMPT_SLUG_OVERRIDE=yourname-test python prompts/personalization.py\n"
            "\n"
            "  Prod pushes happen via the push-prompts CI workflow on merge to main.\n"
            "  If you genuinely need to push to prod from your laptop (e.g. CI is\n"
            "  down), set BRAINTRUST_PUSH_TARGET=prod — see prompts/plan.md.\n",
            file=sys.stderr,
        )
        sys.exit(2)


class GuardError(Exception):
    """The live text of a slug could not be read, or the git history needed to judge it is missing."""


def normalize(text):
    """Text with trailing whitespace dropped from every line and from the end."""
    return "\n".join(line.rstrip() for line in text.splitlines()).rstrip()


def is_not_found(err):
    """True when Braintrust says the slug does not exist (not when the read failed)."""
    if (
        isinstance(err, ValueError)
        and "not found in project" in str(err)
        and err.__cause__ is None
    ):
        return True
    cause = err
    while cause is not None:
        if getattr(getattr(cause, "response", None), "status_code", None) == 404:
            return True
        cause = cause.__cause__
    return False


def load_live(bt, slug):
    """(prompt, text) for the live slug; (None, None) if it does not exist yet. Other errors propagate."""
    try:
        prompt = bt.load_prompt(project=PROJECT, slug=slug)
    except Exception as err:
        if is_not_found(err):
            return None, None
        raise
    built = prompt.build()
    text = built.get("prompt") if isinstance(built, dict) else None
    if not isinstance(text, str):
        raise GuardError(f"{slug}: the live prompt has no completion text")
    return prompt, text


def git(*args):
    return subprocess.run(
        ["git", "-c", "core.quotePath=false", *args],
        cwd=CHAPTERS_DIR,
        capture_output=True,
        encoding="utf-8",
        check=True,
    ).stdout


def require_full_history():
    """Fail closed unless git has the full history the guard reads."""
    try:
        if git("rev-parse", "--is-shallow-repository").strip() != "false":
            raise GuardError(
                "git history is shallow; the guard needs full history (fetch-depth: 0)"
            )
    except subprocess.CalledProcessError as err:
        raise GuardError(f"git failed: {err.stderr.strip()}")


def committed_versions(stem):
    """Every committed text of the chapter file, from git history, under each name it had."""
    try:
        log = git(
            "log",
            "--follow",
            "--diff-filter=d",
            "--name-only",
            "--format=%x00%H",
            "--",
            f"{stem}.md",
        )
        versions = []
        for entry in log.split("\0")[1:]:
            sha, path = [line for line in entry.splitlines() if line]
            versions.append(git("show", f"{sha}:{path}"))
        return versions
    except (subprocess.CalledProcessError, ValueError) as err:
        detail = getattr(err, "stderr", None) or str(err)
        raise GuardError(f"git failed reading history of {stem}.md: {detail.strip()}")


def guard_problems(bt, only=None):
    """One message per live slug whose Braintrust text the repo never had. Raises GuardError on read errors.

    Only for prod (unsuffixed) slugs: the sandbox suffix skips the guard.
    """
    require_full_history()
    problems = []
    for stem, slug, _name, _description in PROMPTS:
        if only is not None and slug not in only:
            continue
        text = (CHAPTERS_DIR / f"{stem}.md").read_text(encoding="utf-8")
        prompt, live = load_live(bt, slug)
        if prompt is None:
            continue
        new = normalize(text)
        if normalize(live) == new:
            continue
        if any(normalize(old) == normalize(live) for old in committed_versions(stem)):
            continue
        version = f"id {getattr(prompt, 'id', '?')}, version {getattr(prompt, 'version', '?')}"
        diff = "\n".join(
            difflib.unified_diff(
                live.splitlines(),
                text.splitlines(),
                fromfile=f"braintrust:{slug} ({version})",
                tofile=f"repo:server/chat/V2/prompts/chapters/{stem}.md",
                lineterm="",
            )
        )
        problems.append(
            f"REFUSED {slug}: live version {version} was edited in Braintrust and the repo never had that text.\n"
            f"{diff}\n"
            f"Fix: copy the Braintrust text into server/chat/V2/prompts/chapters/{stem}.md in a PR, "
            f"or rerun with --force-overwrite."
        )
    return problems


def guard_applies(env):
    """The guard covers prod pushes: no sandbox suffix."""
    return not env.get("PROMPT_SLUG_OVERRIDE")


def parse_only(value):
    """The live slugs named by a comma-separated --only value; exit 2 on an unknown slug."""
    only = [s.strip() for s in value.split(",") if s.strip()]
    known = {slug for _, slug, _, _ in PROMPTS}
    unknown = [s for s in only if s not in known]
    if unknown:
        print(
            f"ERROR: unknown slug(s): {', '.join(unknown)}. Known: {', '.join(sorted(known))}",
            file=sys.stderr,
        )
        sys.exit(2)
    return only


def run_guard(env=None, only=None, bt=None):
    """Refuse (exit 1) when a prod slug holds Braintrust text the repo never had. Creates nothing."""
    bt = braintrust if bt is None else bt
    try:
        problems = guard_problems(bt, only)
    except GuardError as err:
        print(
            f"REFUSED: could not verify the live prompts ({err}). Nothing was pushed.",
            file=sys.stderr,
        )
        sys.exit(1)
    except Exception as err:  # noqa: BLE001 - any read failure fails closed
        print(
            f"REFUSED: could not read the live prompts from Braintrust ({err}). Nothing was pushed.",
            file=sys.stderr,
        )
        sys.exit(1)
    if problems:
        print("\n\n".join(problems), file=sys.stderr)
        print("\nNothing was pushed.", file=sys.stderr)
        sys.exit(1)


def push(env=None, only=None, force_overwrite=False):
    check_gate(env)
    if guard_applies(os.environ if env is None else env) and not force_overwrite:
        run_guard(env, only)
    project = braintrust.projects.create(name=PROJECT)
    pushed = []
    for slug, name, description, text in build_prompts(env, only):
        prompt = project.prompts.create(
            name=name,
            slug=slug,
            description=description,
            model=MODEL,
            prompt=text,
            params=PROFILE_PARAMS
            if any(slug.startswith(s) for s in PROFILE_SLUGS)
            else PARAMS,
            if_exists="replace",
        )
        project.add_prompt(prompt)
        pushed.append(slug)
    project.publish()
    for slug in pushed:
        print(f"Pushed: {slug}")
    return pushed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--only", help="comma-separated live slugs to push; default is all"
    )
    parser.add_argument(
        "--force-overwrite",
        action="store_true",
        help="push even when a live Braintrust edit is not in the repo (replaces it)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="run only the overwrite guard against the live slugs; push nothing",
    )
    args = parser.parse_args()
    only = parse_only(args.only) if args.only else None
    if args.check:
        if not guard_applies(os.environ):
            print("Sandbox suffix set: the overwrite guard does not apply.")
            sys.exit(0)
        run_guard(only=only)
        print("OK: no live prompt holds text the repo never had.")
        sys.exit(0)
    push(only=only, force_overwrite=args.force_overwrite)
