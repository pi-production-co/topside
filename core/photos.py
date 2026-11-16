"""
Job photos: who may see/add/change them, and turning an uploaded picture into
a sensible size plus a thumbnail.

Photos are JobFile rows with kind="photo". Anyone with the normal job-file
permissions works with them from the admin side; a crew member (who has no
admin permissions) can see and add photos for jobs they have a visit on.

No HTML in here, so it can be unit-tested.
"""
import io
import uuid
from datetime import timedelta

from django.core.files.base import ContentFile
from django.utils import timezone

from . import myday
from .models import JobFile, ScheduleEntry

TAGS = [
    ("before", "Before"), ("after", "After"), ("damage", "Damage"), ("tearoff", "Tear-off"), ("install", "Install"),
    ("review", "For review page"), ("flashing", "Flashing"), ("leak", "Leak"), ("cleanup", "Cleanup"), ("insurance", "Insurance"),
]
TAG_KEYS = [k for k, _ in TAGS]
TAG_LABELS = dict(TAGS)

MAX_UPLOAD_BYTES = 30 * 1024 * 1024
MAX_PIXELS = 120_000_000
MAIN_EDGE = 2000
THUMB_EDGE = 480
DELETE_WINDOW = timedelta(minutes=15)
CLOCK_SKEW_PAST = timedelta(days=7)
CLOCK_SKEW_FUTURE = timedelta(minutes=10)
ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP", "MPO", "GIF"}
MAX_VIDEO_BYTES = 100 * 1024 * 1024
MAX_VIDEO_SECONDS = 60                 # the in-app recorder stops here; it records at a modest quality so a minute is about 20 MB


class PhotoError(Exception):
    pass


# ---- who may do what ------------------------------------------------------------
def tag_keys_of(photo):
    return {t.strip().lower() for t in (photo.tags or "").split(",") if t.strip()}


def works_on(user, job):
    """A crew member (or anyone linked to an employee) with a live visit on this job."""
    emp = myday.employee_for(user)
    if not emp:
        return False
    return any(myday.is_mine(emp, e) for e in ScheduleEntry.objects.filter(job=job).exclude(status="cancelled"))


def can_view(user, job):
    return user.has_perm("core.view_jobfile") or user.has_perm("core.change_jobfile") or works_on(user, job)


def can_add(user, job):
    return user.has_perm("core.add_jobfile") or works_on(user, job)


def can_edit(user, photo):
    return user.has_perm("core.change_jobfile") or (photo.uploaded_by_id is not None and photo.uploaded_by_id == user.pk)


def can_delete(user, photo, now=None):
    if user.has_perm("core.delete_jobfile"):
        return True
    now = now or timezone.now()
    return photo.uploaded_by_id is not None and photo.uploaded_by_id == user.pk and now - photo.created_at <= DELETE_WINDOW


# ---- tags -----------------------------------------------------------------------
def clean_tags(value):
    """list or 'a,b' -> 'a,b' in the standard order, unknown tags dropped."""
    items = value.split(",") if isinstance(value, str) else (value or [])
    chosen = {str(t).strip().lower() for t in items}
    return ",".join(k for k in TAG_KEYS if k in chosen)


def tag_list(photo):
    raw = [t.strip().lower() for t in (photo.tags or "").split(",")]
    return [{"key": k, "label": TAG_LABELS[k]} for k in TAG_KEYS if k in raw]


# ---- pictures -------------------------------------------------------------------
def _encode(img, edge, quality):
    from PIL import Image

    img.thumbnail((edge, edge), Image.LANCZOS)               # in place, so no second full-size copy sits in memory; the caller's picture ends up at most `edge` wide
    out = io.BytesIO()
    img.save(out, "JPEG", quality=quality, optimize=True)
    return out.getvalue(), img.size


def process_image(upload):
    """Uploaded file -> (main jpeg bytes, thumbnail jpeg bytes). Raises PhotoError for anything that is not a usable picture."""
    from PIL import Image, ImageOps, UnidentifiedImageError

    size = getattr(upload, "size", None)
    if size is not None and size > MAX_UPLOAD_BYTES:
        raise PhotoError("That picture is too large (over 30 MB).")
    try:
        img = Image.open(upload)
        if img.format not in ALLOWED_FORMATS:
            raise PhotoError("That file is not a photo this system can use (use JPEG, PNG or WEBP).")
        if img.width * img.height > MAX_PIXELS:
            raise PhotoError("That picture has too many pixels.")
        if img.format in ("JPEG", "MPO") and max(img.size) > MAIN_EDGE * 2:
            scale = MAIN_EDGE / max(img.size)                  # let the JPEG decoder skip detail we would throw away: a 48 MP photo no longer takes 150 MB to open
            img.draft("RGB", (max(1, round(img.width * scale)), max(1, round(img.height * scale))))
        img.load()
    except PhotoError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise PhotoError("That file is not a readable picture.")
    img = ImageOps.exif_transpose(img)
    if img.mode not in ("RGB",):
        bg = Image.new("RGB", img.size, (255, 255, 255))
        rgba = img.convert("RGBA")
        bg.paste(rgba, mask=rgba.split()[-1])
        img = bg
    main, _ = _encode(img, MAIN_EDGE, 82)
    thumb, _ = _encode(img, THUMB_EDGE, 75)                    # made from the already-shrunk picture, not the original
    img.close()
    return main, thumb


def _clean_time(value, now):
    """A phone's capture time is used only if it is believable; otherwise the server's clock."""
    if not value:
        return now
    from django.utils.dateparse import parse_datetime

    dt = parse_datetime(str(value)) if not hasattr(value, "tzinfo") else value
    if not dt:
        return now
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt)
    if dt > now + CLOCK_SKEW_FUTURE or dt < now - CLOCK_SKEW_PAST:
        return now
    return dt


def _clean_coord(value, limit):
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if -limit <= f <= limit and f == f else None


def save_photo(job, user, upload, tags="", caption="", taken_at=None, lat=None, lng=None, visit_id=None, now=None):
    now = now or timezone.now()
    main, thumb = process_image(upload)
    visit = None
    if visit_id:
        visit = ScheduleEntry.objects.filter(pk=visit_id, job=job).first()     # a visit from another job is ignored
    name = uuid.uuid4().hex + ".jpg"
    photo = JobFile(
        job=job, uploaded_by=user if getattr(user, "pk", None) else None, kind=JobFile.Kind.PHOTO,
        caption=(caption or "").strip()[:300], tags=clean_tags(tags), taken_at=_clean_time(taken_at, now),
        latitude=_clean_coord(lat, 90), longitude=_clean_coord(lng, 180), visit=visit,
    )
    photo.longitude = photo.longitude if photo.latitude is not None else None
    photo.latitude = photo.latitude if photo.longitude is not None else None
    photo.file.save(name, ContentFile(main), save=False)
    photo.thumb.save(name, ContentFile(thumb), save=False)
    photo.save()
    return photo


def save_annotation(photo, upload):
    """Keep the original; store the marked-up picture beside it and use it for the thumbnail."""
    main, thumb = process_image(upload)
    name = uuid.uuid4().hex + ".jpg"
    old = [photo.annotated.name, photo.thumb.name]
    photo.annotated.save(name, ContentFile(main), save=False)
    photo.thumb.save(name, ContentFile(thumb), save=False)
    photo.save()
    for n in old:
        if n:
            photo.thumb.storage.delete(n)
    return photo


def clear_annotation(photo):
    """Back to the original picture (the thumbnail is rebuilt from it)."""
    if not photo.annotated:
        return photo
    with photo.file.open("rb") as f:
        _, thumb = process_image(f)
    old = [photo.annotated.name, photo.thumb.name]
    photo.annotated = ""
    photo.thumb.save(uuid.uuid4().hex + ".jpg", ContentFile(thumb), save=False)
    photo.save()
    for n in old:
        if n:
            photo.thumb.storage.delete(n)
    return photo


def delete_photo(photo):
    names = [photo.file.name, photo.thumb.name, photo.annotated.name]
    storage = photo.file.storage
    photo.delete()
    for n in names:
        if n:
            try:
                storage.delete(n)
            except OSError:
                pass


# ---- what the page needs --------------------------------------------------------
def uploader_name(photo):
    u = photo.uploaded_by
    if not u:
        return ""
    emp = getattr(u, "employee", None)
    return emp.name if emp else (u.get_full_name() or u.get_username())


def photo_dict(photo, user, now=None):
    when = timezone.localtime(photo.taken_at or photo.created_at)
    hour = when.hour % 12 or 12
    return {
        "id": photo.pk,
        "thumb": photo.thumb.url if photo.thumb else photo.file.url,
        "url": (photo.annotated or photo.file).url,
        "original": photo.file.url,
        "marked": bool(photo.annotated),
        "tags": [t["key"] for t in tag_list(photo)],
        "caption": photo.caption,
        "who": uploader_name(photo),
        "when": f"{when:%b} {when.day}, {when.year} {hour}:{when:%M} {'AM' if when.hour < 12 else 'PM'}",
        "sort": when.isoformat(),
        "lat": photo.latitude, "lng": photo.longitude,
        "can_edit": can_edit(user, photo), "can_delete": can_delete(user, photo, now),
    }


def job_photos(job):
    return JobFile.objects.filter(job=job, kind=JobFile.Kind.PHOTO).select_related("uploaded_by").order_by("-taken_at", "-pk")


# ---- video clips ----------------------------------------------------------------
def video_kind(head):
    """The file extension for a recognisable video container (judged from the first bytes, not the name), else ''."""
    if len(head) >= 12 and head[4:8] == b"ftyp":
        brand = head[8:12]
        return ".mov" if brand == b"qt  " else ".mp4"
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return ".webm"
    return ""


def save_video(job, user, upload, poster=None, caption="", taken_at=None, lat=None, lng=None, visit_id=None, now=None):
    now = now or timezone.now()
    size = getattr(upload, "size", None)
    if size is not None and size > MAX_VIDEO_BYTES:
        raise PhotoError(f"That video is too large (over {MAX_VIDEO_BYTES // (1024 * 1024)} MB). Record a shorter clip.")
    if not size:
        raise PhotoError("That video came through empty.")
    head = upload.read(16)
    upload.seek(0)
    ext = video_kind(head)
    if not ext:
        raise PhotoError("That file is not a video this system can use (use MP4, MOV or WEBM).")
    thumb = None
    if poster is not None:
        try:
            _, thumb = process_image(poster)
        except PhotoError:
            thumb = None                              # a bad poster never blocks the video
    visit = ScheduleEntry.objects.filter(pk=visit_id, job=job).first() if visit_id else None
    name = uuid.uuid4().hex
    video = JobFile(
        job=job, uploaded_by=user if getattr(user, "pk", None) else None, kind=JobFile.Kind.VIDEO,
        caption=(caption or "").strip()[:300], taken_at=_clean_time(taken_at, now),
        latitude=_clean_coord(lat, 90), longitude=_clean_coord(lng, 180), visit=visit,
    )
    video.longitude = video.longitude if video.latitude is not None else None
    video.latitude = video.latitude if video.longitude is not None else None
    video.file.save(name + ext, upload, save=False)
    if thumb:
        video.thumb.save(name + ".jpg", ContentFile(thumb), save=False)
    video.save()
    return video


def job_videos(job):
    return JobFile.objects.filter(job=job, kind=JobFile.Kind.VIDEO).select_related("uploaded_by").order_by("-taken_at", "-pk")


def video_dict(video, user, now=None):
    when = timezone.localtime(video.taken_at or video.created_at)
    hour = when.hour % 12 or 12
    return {
        "id": video.pk, "url": video.file.url, "poster": video.thumb.url if video.thumb else "",
        "caption": video.caption, "who": uploader_name(video),
        "when": f"{when:%b} {when.day}, {when.year} {hour}:{when:%M} {'AM' if when.hour < 12 else 'PM'}",
        "can_delete": can_delete(user, video, now),
    }
