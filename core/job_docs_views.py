"""Add and remove job documents (r267)."""
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.views.decorators.http import require_POST

from . import intake_carry, job_docs, photos
from .models import Job, JobFile


def _fail(msg, status=400):
    return JsonResponse({"ok": False, "error": msg}, status=status)


@require_POST
def upload(request, pk):
    job = get_object_or_404(Job, pk=pk)
    if not job_docs.can_add(request.user, job):
        return _fail("You can't add files to this job.", 403)
    f = request.FILES.get("file")
    if not f:
        return _fail("No file came through.")
    try:
        row = job_docs.save(job, request.user, f, kind=request.POST.get("kind", ""))
    except job_docs.DocError as e:
        return _fail(str(e))
    return JsonResponse({"ok": True, "id": row.pk, "name": job_docs.label(row)})


@require_POST
def request_photos(request, pk):
    """Copy the photos the customer sent with the request form onto this job."""
    job = get_object_or_404(Job, pk=pk)
    if not job_docs.can_add(request.user, job):
        raise PermissionDenied
    n = intake_carry.copy_to_job(job, request.user)
    messages.success(request, f"Added {n} photo{'s' if n != 1 else ''} from the request form." if n else "There were no request-form photos waiting.")
    return HttpResponseRedirect(reverse("job_overview", args=[job.pk]) + "#jo-files")


@require_POST
def delete(request, pk):
    f = get_object_or_404(JobFile.objects.exclude(kind__in=("photo", "video")), pk=pk)
    if not (job_docs.can_view(request.user) and photos.can_delete(request.user, f)):
        return _fail("You can't remove this file.", 403)
    photos.delete_photo(f)
    return JsonResponse({"ok": True})
