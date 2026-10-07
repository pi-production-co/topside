"""URL configuration."""

from django.contrib import admin
from django.urls import path

from core import views

urlpatterns = [
    # Must come before admin.site.urls, which has a catch-all.
    path("admin/schedule/", admin.site.admin_view(views.schedule_board), name="schedule_board"),
    path("admin/schedule/move/", admin.site.admin_view(views.schedule_move), name="schedule_move"),
    path("admin/schedule/undo/", admin.site.admin_view(views.schedule_undo), name="schedule_undo"),
    path("admin/", admin.site.urls),
]
