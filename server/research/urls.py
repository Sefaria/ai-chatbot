from django.urls import path

from . import views

urlpatterns = [
    path("capability", views.capability, name="research_capability"),
    path("preferences", views.preferences, name="research_preferences"),
    path("runs", views.create_run, name="research_create_run"),
    path("runs/<str:run_id>", views.run_status, name="research_run_status"),
    path("runs/<str:run_id>/answer", views.answer, name="research_answer"),
    path("runs/<str:run_id>/start", views.start, name="research_start"),
    path("runs/<str:run_id>/sheet", views.source_sheet, name="research_source_sheet"),
    path("runs/<str:run_id>/stop", views.stop, name="research_stop"),
    path("runs/<str:run_id>/turn", views.take_turn, name="research_take_turn"),
    path("runs/<str:run_id>/turn/alive", views.page_alive, name="research_page_alive"),
    path("runs/<str:run_id>/turn/answer", views.answer_turn, name="research_answer_turn"),
    path("active", views.active, name="research_active"),
]
