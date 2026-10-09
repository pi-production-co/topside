"""URL configuration."""

from django.contrib import admin
from django.urls import path, re_path

from core import claim_views, estimate_views, photo_views, review_views, views

urlpatterns = [
    path("e/<str:token>/", estimate_views.estimate_public, name="estimate_public"),
    path("r/<str:token>/", review_views.review_public, name="review_public"),
    path("r/<str:token>/go/", review_views.review_go, name="review_go"),
    path("manifest.webmanifest", views.app_manifest, name="app_manifest"),
    path("brand/app-icon-<int:size>.png", views.app_icon_png, name="app_icon"),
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
    path("admin/myday/correction/", admin.site.admin_view(views.my_day_correction), name="myday_correction"),
    path("admin/time-corrections/", admin.site.admin_view(views.time_corrections_page), name="time_corrections"),
    path("admin/saved-filters/", admin.site.admin_view(views.saved_filters_api), name="saved_filters"),
    path("admin/profit/", admin.site.admin_view(views.profit_report), name="profit_report"),
    path("admin/unpaid/", admin.site.admin_view(views.unpaid_invoices), name="unpaid_invoices"),
    path("admin/invoice/<int:pk>/print/", admin.site.admin_view(views.invoice_print), name="invoice_print"),
    path("admin/day-sheet/", admin.site.admin_view(views.day_sheet), name="day_sheet"),
    path("admin/claims/", admin.site.admin_view(claim_views.claims_tracker), name="claims_tracker"),
    path("admin/claims/act/", admin.site.admin_view(claim_views.claims_act), name="claims_act"),
    path("admin/reviews/", admin.site.admin_view(review_views.review_requests), name="review_requests"),
    path("admin/reviews/act/", admin.site.admin_view(review_views.review_act), name="review_act"),
    path("admin/reminders/", admin.site.admin_view(views.reminders_page), name="reminders"),
    path("admin/reminders/send/", admin.site.admin_view(views.reminder_send), name="reminder_send"),
    path("admin/time-corrections/decide/", admin.site.admin_view(views.time_correction_decide), name="time_correction_decide"),
    path("admin/myday/visit/", admin.site.admin_view(views.my_day_visit), name="myday_visit"),
    path("admin/job/<int:pk>/photos/", admin.site.admin_view(photo_views.gallery), name="job_photos"),
    path("admin/job/<int:pk>/photos/report/", admin.site.admin_view(photo_views.report), name="photo_report"),
    path("admin/photos/upload/", admin.site.admin_view(photo_views.upload), name="photo_upload"),
    path("admin/photos/<int:pk>/update/", admin.site.admin_view(photo_views.update), name="photo_update"),
    path("admin/photos/<int:pk>/annotate/", admin.site.admin_view(photo_views.annotate), name="photo_annotate"),
    path("admin/photos/<int:pk>/delete/", admin.site.admin_view(photo_views.delete), name="photo_delete"),
    path("admin/estimate/<int:pk>/print/", admin.site.admin_view(estimate_views.estimate_print), name="estimate_print"),
    path("admin/estimate/<int:pk>/share/", admin.site.admin_view(estimate_views.estimate_share), name="estimate_share"),
    path("admin/estimate/<int:pk>/email/", admin.site.admin_view(estimate_views.estimate_email), name="estimate_email"),
    path("admin/backups/", admin.site.admin_view(views.backups_page), name="backups"),
    path("admin/backups/download/<str:name>/", admin.site.admin_view(views.backup_download), name="backup_download"),
    path("admin/backups/cloud/<str:action>/", admin.site.admin_view(views.cloud_action), name="cloud_action"),
    path("admin/", admin.site.admin_view(views.dashboard), name="dashboard"),
    path("admin/apps/", admin.site.admin_view(admin.site.index), name="apps_index"),
    path("admin/", admin.site.urls),
]

# Uploaded files (logos, job photos): served by the app itself so private files need a login.
urlpatterns += [re_path(r"^media/(?P<path>.+)$", views.media_file, name="media_file")]
