"""Intake questions and photos on the public Request an estimate page (r270).

The questions come from Setup > Intake questions. Answers are copied onto the prospect (their own wording at the time), so editing or
deleting a question later never changes what someone already answered. Photos are cleaned the same way job photos are (real pictures only,
re-saved as JPEG) and kept on the prospect.
Pure data layer (no HTML); the page is core/lead_views.py.
"""
from django.core.files.base import ContentFile
from django.utils import timezone

from . import photos
from .models import IntakeAnswer, IntakeQuestion, ProspectPhoto

MAX_PHOTOS = 6
MAX_ANSWER = 1500


class IntakeError(Exception):
    pass


def questions():
    return list(IntakeQuestion.objects.filter(active=True))


def field(q):
    return f"q_{q.pk}"


def collect(post, qs=None):
    """(answers, values). answers = [(label, text)] for the ones filled in; values = {field: text} to refill the form. Raises IntakeError for a missing required one."""
    qs = qs if qs is not None else questions()
    answers, values, missing = [], {}, []
    for q in qs:
        raw = (post.get(field(q)) or "").strip()[:MAX_ANSWER]
        if q.kind == IntakeQuestion.Kind.YESNO and raw not in ("Yes", "No"):
            raw = ""
        if q.kind == IntakeQuestion.Kind.CHOICE and raw not in q.choice_list():
            raw = ""
        values[field(q)] = raw
        if raw:
            answers.append((q.label, raw))
        elif q.required:
            missing.append(q.label)
    if missing:
        raise IntakeError("Please answer: " + "; ".join(missing))
    return answers, values


def save_answers(prospect, answers, now=None):
    now = now or timezone.now()
    for i, (label, text) in enumerate(answers):
        IntakeAnswer.objects.create(prospect=prospect, label=label[:200], answer=text, sort_order=i, created_at=now)


def save_photos(prospect, files, now=None):
    """Keep up to MAX_PHOTOS usable pictures. Returns (saved, skipped)."""
    now = now or timezone.now()
    saved = skipped = 0
    for f in list(files)[:MAX_PHOTOS]:
        try:
            main, thumb = photos.process_image(f)
        except photos.PhotoError:
            skipped += 1
            continue
        import uuid
        name = uuid.uuid4().hex + ".jpg"
        p = ProspectPhoto(prospect=prospect, created_at=now)
        p.file.save(name, ContentFile(main), save=False)
        p.thumb.save(name, ContentFile(thumb), save=False)
        p.save()
        saved += 1
    skipped += max(0, len(list(files)) - MAX_PHOTOS)
    return saved, skipped


def for_prospect(prospect):
    return {"answers": list(prospect.intake_answers.all()), "photos": list(prospect.photos.all())}
