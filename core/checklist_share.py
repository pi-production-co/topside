"""
The customer's copy of a checklist: a private link they can open on a phone, no login.

Same idea as the estimate and invoice links: a long random token in the address, so anyone with the link can
open it and nobody can guess it. No token means no link; turning the link off (or making a new one) stops the old
address working at once. The page is read-only and shows what the customer should see: each item, whether it is
done and when, and the photos. It never shows who ticked an item or the crew's notes.

Pure data layer (no HTML) so it can be unit-tested; core/checklist_share_views.py holds the views.
"""
import secrets

from django.urls import reverse

from .models import JobChecklist


def find(token):
    if not token or len(token) > 64:
        return None
    return JobChecklist.objects.select_related("job__site", "job__primary_contact").filter(share_token=token).first()


def turn_on(cl):
    """Make the link (or keep the one that is there). Returns the token."""
    if not cl.share_token:
        cl.share_token = secrets.token_urlsafe(32)
        cl.save(update_fields=["share_token", "updated_at"])
    return cl.share_token


def new_token(cl):
    """Replace the link. The old address stops working at once."""
    cl.share_token = secrets.token_urlsafe(32)
    cl.save(update_fields=["share_token", "updated_at"])
    return cl.share_token


def turn_off(cl):
    cl.share_token = None
    cl.save(update_fields=["share_token", "updated_at"])


def public_path(cl):
    return reverse("checklist_public", args=[cl.share_token]) if cl.share_token else ""


def public_url(cl, request):
    path = public_path(cl)
    return request.build_absolute_uri(path) if path else ""


def public_rows(cl, when_text):
    """What the customer sees: no staff names, no crew notes. `when_text` formats a date and time."""
    out = []
    for i in cl.items.select_related("photo"):
        has_photo = bool(i.photo_id)
        out.append({
            "id": i.pk, "text": i.text, "is_heading": i.is_heading, "done": i.done and not i.is_heading, "when": when_text(i.done_at) if i.done else "",
            "photo": reverse("checklist_public_photo", args=[cl.share_token, i.pk]) if has_photo else "",
        })
    return out


def photo_file(cl, item_id, thumb=False):
    """The picture file of one item of THIS checklist (never any other photo), or None."""
    item = cl.items.select_related("photo").filter(pk=item_id).first() if str(item_id).isdigit() else None
    if not item or not item.photo_id:
        return None
    photo = item.photo
    if thumb and photo.thumb:
        return photo.thumb
    return photo.annotated or photo.file
