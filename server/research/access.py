"""Who may use deep research. Decided on the server, from the verified token only."""

from django.conf import settings

from chat.auth import Actor


def research_allowed(actor: Actor) -> bool:
    if actor.is_anonymous:
        return False
    if settings.DEEP_RESEARCH_MODE == "all":
        return True
    if settings.DEEP_RESEARCH_MODE == "staff":
        return actor.sefaria_user_id in settings.DEEP_RESEARCH_STAFF_USER_IDS
    return False


def wallet_allowed(actor: Actor) -> bool:
    """A research on the person's own AI account: staff only, whoever else may research."""
    return (
        settings.DEEP_RESEARCH_WALLET == "staff"
        and research_allowed(actor)
        and actor.sefaria_user_id in settings.DEEP_RESEARCH_STAFF_USER_IDS
    )
