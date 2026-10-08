"""URL configuration."""

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import path

from core import views

urlpatterns = [
    path("brand/favicon.svg", views.brand_favicon, name="brand_favicon"),
    # Must come before admin.site.urls, which has a catch-all.
    path("admin/schedule/", admin.site.admin_view(views.schedule_board), name="schedule_board"),
    path("admin/schedule/move/", admin.site.admin_view(views.schedule_move), name="schedule_move"),
    path("admin/schedule/undo/", admin.site.admin_view(views.schedule_undo), name="schedule_undo"),
    path("admin/schedule/status/", admin.site.admin_view(views.schedule_status), name="schedule_status"),
    path("admin/schedule/rain/", admin.site.admin_view(views.schedule_rain), name="schedule_rain"),
    path("admin/pipeline/", admin.site.admin_view(views.pipeline_board), name="pipeline_board"),
    path("admin/pipeline/job/<int:pk>/", admin.site.admin_view(views.pipeline_job_detail), name="pipeline_job_detail"),
    path("admin/pipeline/move/", admin.site.admin_view(views.pipeline_move), name="pipeline_move"),
    path("admin/pipeline/undo/", admin.site.admin_view(views.pipeline_undo), name="pipeline_undo"),
    path("admin/schedule/entry/<int:pk>/", admin.site.admin_view(views.schedule_entry_detail), name="schedule_entry_detail"),
    path("admin/log/add/", admin.site.admin_view(views.log_add), name="log_add"),
    path("admin/log/undo/", admin.site.admin_view(views.log_undo), name="log_undo"),
    path("admin/visits/", admin.site.admin_view(views.visit_list_page), name="visit_list"),
    path("admin/customers/", admin.site.admin_view(views.customer_directory), name="customer_directory"),
    path("admin/customer/<int:pk>/", admin.site.admin_view(views.customer_page), name="customer_page"),
    path("admin/myday/crew/", admin.site.admin_view(views.crew_days), name="crew_days"),
    path("admin/myday/", admin.site.admin_view(views.my_day), name="myday"),
    path("admin/myday/clock/", admin.site.admin_view(views.my_day_clock), name="myday_clock"),
    path("admin/myday/visit/", admin.site.admin_view(views.my_day_visit), name="myday_visit"),
    path("admin/backups/", admin.site.admin_view(views.backups_page), name="backups"),
    path("admin/backups/download/<str:name>/", admin.site.admin_view(views.backup_download), name="backup_download"),
    path("admin/", admin.site.admin_view(views.dashboard), name="dashboard"),
    path("admin/apps/", admin.site.admin_view(admin.site.index), name="apps_index"),
    path("admin/", admin.site.urls),
]

# Uploaded files (logos, job photos). Only served this way while developing; a real server serves /media/ itself.
urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
