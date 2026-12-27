"""
Chat API URL configuration.
"""

from django.urls import path

from . import views
from .V2 import views as v2_views
from .V2.anthropic_views import chat_anthropic_v2
from .V2.personalization import settings_api as personalization_settings_api

urlpatterns = [
    # Versioned chat endpoints
    path("v2/chat/stream", v2_views.chat_stream_v2, name="chat_stream_v2"),
    path("chat/stream", v2_views.chat_stream_v2, name="chat_stream_v2"),
    path("v2/chat/recover", v2_views.chat_recover_v2, name="chat_recover_v2"),
    path("v2/chat/cancel", v2_views.chat_cancel_v2, name="chat_cancel_v2"),
    path("v2/chat/client-event", v2_views.chat_client_event_v2, name="chat_client_event_v2"),
    path("v2/chat/anthropic", chat_anthropic_v2, name="chat_anthropic_v2"),
    path("v2/chat/feedback", v2_views.chat_feedback_v2, name="chat_feedback_v2"),
    path("v2/prompts/defaults", v2_views.prompt_defaults, name="prompt_defaults_v2"),
    path("v2/anon/claim", v2_views.anon_claim_v2, name="anon_claim_v2"),
    path(
        "v2/personalization/settings",
        personalization_settings_api.personalization_settings,
        name="personalization_settings",
    ),
    path(
        "v2/personalization/delete",
        personalization_settings_api.personalization_delete,
        name="personalization_delete",
    ),
    # Shared endpoints
    path("history/conversations", views.conversation_list, name="conversation_list"),
    path(
        "history/conversations/<str:session_id>",
        views.conversation_detail,
        name="conversation_detail",
    ),
    path("history", views.history, name="history"),
    # Admin/management endpoints
    path("admin/reload-prompts", views.reload_prompts, name="reload_prompts"),
    path("health", views.health, name="health"),
]
