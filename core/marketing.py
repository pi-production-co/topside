"""Marketing posts built from a job's photos (Phase 1): pick pictures, make one image, write captions, get it approved, copy or download.

Rules that never bend:
- Nothing is built for a job unless the homeowner's OK is recorded on it (Job.photos_ok). The check runs again when the image is made,
  so un-ticking the OK stops a post even after it was approved.
- Only the city is ever put in a caption, never the street address or the customer's name.
- Nothing is posted from here. A person copies or downloads the approved result. (Posting straight to Facebook is Phase 2.)
No HTML in here, so it can be unit-tested.
"""
import io
import json

from django.utils import timezone
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from . import ai_assist, branding, voice
from .models import JobFile, MarketingPost, MarketingSettings

SIZES = {"square": (1080, 1080), "portrait": (1080, 1350), "wide": (1200, 628)}
MAX_PHOTOS = 4
NETWORKS = (("facebook", "Facebook"), ("instagram", "Instagram"), ("google", "Google Business"))
CAPTION_LIMITS = {"facebook": 1500, "instagram": 2000, "google": 1000}


class MarketingError(Exception):
    """Something staff can read. The message is shown as-is."""


# ---- who may do what ------------------------------------------------------------
def can_build(user):
    return user.has_perm("core.add_marketingpost") or user.has_perm("core.change_marketingpost")


def can_view(user):
    return can_build(user) or user.has_perm("core.view_marketingpost")


def can_approve(user):
    return user.has_perm("core.approve_marketingpost")


def can_mark_ok(user):
    return can_approve(user) or user.has_perm("core.change_job")


# ---- the homeowner's OK ----------------------------------------------------------
def set_ok(job, on, user=None):
    job.photos_ok = bool(on)
    job.photos_ok_on = timezone.localdate() if on else None
    job.photos_ok_by = (getattr(user, "get_full_name", lambda: "")() or getattr(user, "username", ""))[:150] if on else ""
    job.save(update_fields=["photos_ok", "photos_ok_on", "photos_ok_by"])


def require_ok(job):
    if not job.photos_ok:
        raise MarketingError("The homeowner has not said we may show photos of their home. Record their OK on this job first.")


# ---- the job's pictures -----------------------------------------------------------
def photos_of(job):
    return list(JobFile.objects.filter(job=job, kind=JobFile.Kind.PHOTO).exclude(file="").order_by("taken_at", "created_at", "pk"))


def ids_of(post):
    out = []
    for part in (post.photo_ids or "").split(","):
        if part.strip().isdigit() and int(part) not in out:
            out.append(int(part))
    return out[:MAX_PHOTOS]


def blurs_of(post):
    try:
        data = json.loads(post.blurs or "{}")
    except ValueError:
        return {}
    out = {}
    for k, v in (data.items() if isinstance(data, dict) else []):
        try:
            x, y, w, h = [max(0.0, min(100.0, float(n))) for n in v]
        except (TypeError, ValueError):
            continue
        if w > 0 and h > 0:
            out[str(k)] = [x, y, min(w, 100 - x), min(h, 100 - y)]
    return out


def tag_set(photo):
    return {t.strip().lower() for t in (photo.tags or "").split(",") if t.strip()}


def suggest_pair(job):
    """(before id, after id) from the photo tags, or (None, None)."""
    before = after = None
    for p in photos_of(job):
        t = tag_set(p)
        if "before" in t:
            before = before or p.pk
        if "after" in t:
            after = p.pk
    return before, after


# ---- the image --------------------------------------------------------------------
def _open(photo):
    with photo.file.open("rb") as fh:
        img = Image.open(io.BytesIO(fh.read()))
        img.load()
    img = ImageOps.exif_transpose(img)
    return img.convert("RGB")


def _blur(img, box):
    x, y, w, h = box
    W, H = img.size
    l, t, r, b = int(W * x / 100), int(H * y / 100), int(W * (x + w) / 100), int(H * (y + h) / 100)
    if r - l < 2 or b - t < 2:
        return img
    region = img.crop((l, t, r, b)).filter(ImageFilter.GaussianBlur(max(14, (r - l) // 6)))
    img.paste(region, (l, t))
    return img


def _cover(img, size):
    return ImageOps.fit(img, size, method=Image.LANCZOS, centering=(0.5, 0.5))


def _label(canvas, text, xy):
    d = ImageDraw.Draw(canvas)
    try:
        font = ImageFont.load_default(size=max(18, canvas.size[0] // 40))
    except TypeError:
        font = ImageFont.load_default()
    l, t, r, b = d.textbbox((0, 0), text, font=font)
    pad = 10
    x, y = xy
    d.rectangle((x, y, x + (r - l) + 2 * pad, y + (b - t) + 2 * pad), fill=(0, 0, 0))
    d.text((x + pad - l, y + pad - t), text, fill=(255, 255, 255), font=font)


def _logo(canvas):
    brand = branding.current()
    for field in ("logo", "icon"):
        f = getattr(brand, field, None)
        if not f:
            continue
        try:
            with f.open("rb") as fh:
                mark = Image.open(io.BytesIO(fh.read()))
                mark.load()
        except Exception:
            continue
        mark = mark.convert("RGBA")
        W, H = canvas.size
        w = int(W * 0.2)
        mark = mark.resize((w, max(1, int(mark.size[1] * w / mark.size[0]))), Image.LANCZOS)
        pad = 12
        back = Image.new("RGBA", (mark.size[0] + 2 * pad, mark.size[1] + 2 * pad), (255, 255, 255, 215))
        back.alpha_composite(mark, (pad, pad))
        canvas.paste(back, (W - back.size[0] - 20, H - back.size[1] - 20), back)
        return


def render(post):
    """The post's picture as JPEG bytes. Raises MarketingError."""
    require_ok(post.job)
    ids = ids_of(post)
    by_id = {p.pk: p for p in photos_of(post.job)}
    photos = [by_id[i] for i in ids if i in by_id]
    if not photos:
        raise MarketingError("Pick at least one picture.")
    blurs = blurs_of(post)
    imgs = []
    for p in photos:
        try:
            img = _open(p)
        except Exception as exc:
            raise MarketingError("One of the pictures could not be read.") from exc
        if str(p.pk) in blurs:
            img = _blur(img, blurs[str(p.pk)])
        imgs.append(img)
    W, H = SIZES.get(post.shape, SIZES["square"])
    canvas = Image.new("RGB", (W, H), (255, 255, 255))
    gap = 6
    if post.layout == "single" or len(imgs) == 1:
        canvas.paste(_cover(imgs[0], (W, H)), (0, 0))
    elif post.layout == "before_after" or len(imgs) == 2:
        pair = imgs[:2]
        if post.shape == "portrait":
            h = (H - gap) // 2
            canvas.paste(_cover(pair[0], (W, h)), (0, 0))
            canvas.paste(_cover(pair[1], (W, h)), (0, h + gap))
            spots = [(20, 20), (20, h + gap + 20)]
        else:
            w = (W - gap) // 2
            canvas.paste(_cover(pair[0], (w, H)), (0, 0))
            canvas.paste(_cover(pair[1], (w, H)), (w + gap, 0))
            spots = [(20, 20), (w + gap + 20, 20)]
        if post.layout == "before_after":
            _label(canvas, "BEFORE", spots[0])
            _label(canvas, "AFTER", spots[1])
    else:
        w, h = (W - gap) // 2, (H - gap) // 2
        for i, img in enumerate(imgs[:4]):
            canvas.paste(_cover(img, (w, h)), ((i % 2) * (w + gap), (i // 2) * (h + gap)))
    if post.logo and MarketingSettings.current().logo_on:
        _logo(canvas)
    out = io.BytesIO()
    canvas.save(out, "JPEG", quality=88, optimize=True)
    return out.getvalue()


# ---- captions ---------------------------------------------------------------------
def _facts(post):
    job = post.job
    city = (getattr(job.site, "city", "") or "").strip()
    work = {"reroof": "roof replacement", "repair": "roof repair", "construction": "construction project", "pmp": "roof maintenance", "emergency": "emergency roof repair"}.get(job.work_type, "roofing project")
    return {"city": city, "work": work}


def _tags(ms):
    return (ms.hashtags or "").strip()


def template_captions(post):
    """Plain captions with no AI: always available."""
    ms = MarketingSettings.current()
    f = _facts(post)
    brand = branding.current()
    company = brand.company_name if not branding.is_stock_name(brand.company_name) else "our crew"
    where = f" in {f['city']}" if f["city"] else ""
    head = f"Another {f['work']} finished{where}."
    if post.layout == "before_after":
        head += " Swipe to see the before and after."
    body = f"{company.capitalize() if company == 'our crew' else company} takes pride in leaving every roof better than we found it."
    close = (ms.call_to_action or "").strip()
    tags = _tags(ms)
    area = f"Serving {ms.area}." if ms.area else ""
    fb = "\n\n".join(x for x in (head, body, " ".join(x for x in (area, close) if x), tags) if x)
    ig = "\n\n".join(x for x in (head, body, tags) if x)
    gg = "\n\n".join(x for x in (head, " ".join(x for x in (area, close) if x)) if x)
    return {"facebook": fb, "instagram": ig, "google": gg}


PROMPT = ("You write social media posts for a roofing company, in its own voice. Write three versions of one post about a finished job: "
          "Facebook (warm, 2 to 4 short paragraphs), Instagram (shorter, may end with hashtags) and Google Business (under 120 words, plain, no hashtags). "
          "Use only the facts given. Never invent prices, dates, materials, warranties or customer names, and never mention a street address. "
          "No emojis. Reply as three blocks that start with the lines FACEBOOK:, INSTAGRAM: and GOOGLE: and nothing else.")


def _parse_blocks(text):
    out, key = {}, None
    for line in text.splitlines():
        head = line.strip().rstrip(":").lower()
        if line.strip().upper() in ("FACEBOOK:", "INSTAGRAM:", "GOOGLE:") or head in ("facebook", "instagram", "google"):
            key = head
            out[key] = []
        elif key:
            out[key].append(line)
    return {k: "\n".join(v).strip() for k, v in out.items() if "\n".join(v).strip()}


def suggest_captions(post):
    """{'facebook','instagram','google'} captions. Uses the writing helper when an owner turned it on, else plain templates."""
    require_ok(post.job)
    base = template_captions(post)
    if not ai_assist.enabled():
        return base, False
    ms = MarketingSettings.current()
    f = _facts(post)
    user = (f"Company: {branding.current().company_name or 'the company'}.\nWork: {f['work']}.\nCity: {f['city'] or 'not given'}.\n"
            f"Pictures: {'before and after' if post.layout == 'before_after' else 'finished work'}.\n"
            f"Our voice: {ms.voice or 'friendly, plain, proud of the crew, never pushy'}.\nArea we serve: {ms.area or 'not given'}.\n"
            f"Closing line to end with: {ms.call_to_action or 'none'}.\nHashtags to use on Instagram: {ms.hashtags or 'none'}.")
    try:
        got = _parse_blocks(voice.chat(PROMPT, user, limit=2500))
    except voice.VoiceError:
        return base, False
    if not got:
        return base, False
    return {k: got.get(k) or base[k] for k in base}, True


# ---- approval ---------------------------------------------------------------------
def save_choices(post, *, photo_ids, layout, shape, logo, blurs, title="", captions=None):
    valid = {p.pk for p in photos_of(post.job)}
    ids = [i for i in photo_ids if i in valid][:MAX_PHOTOS]
    post.photo_ids = ",".join(str(i) for i in ids)
    post.layout = layout if layout in dict(MarketingPost.Layout.choices) else post.layout
    post.shape = shape if shape in dict(MarketingPost.Shape.choices) else post.shape
    post.logo = bool(logo)
    post.blurs = json.dumps({str(k): v for k, v in blurs.items() if k in ids})
    post.title = (title or "")[:120]
    for net, _ in NETWORKS:
        if captions and net in captions:
            setattr(post, f"caption_{net}", captions[net][:CAPTION_LIMITS[net]])
    if post.status in (MarketingPost.Status.APPROVED, MarketingPost.Status.WAITING, MarketingPost.Status.CHANGES):
        post.status = MarketingPost.Status.DRAFT          # any change starts the approval over
        post.reviewed_by = post.reviewed_at = None
        post.scheduled_for = post.scheduled_by = None
    post.save()


def submit(post, user):
    require_ok(post.job)
    if not ids_of(post):
        raise MarketingError("Pick at least one picture first.")
    if not any(getattr(post, f"caption_{n}").strip() for n, _ in NETWORKS):
        raise MarketingError("Write at least one caption first.")
    post.status = MarketingPost.Status.WAITING
    post.submitted_at = timezone.now()
    post.review_note = ""
    post.save(update_fields=["status", "submitted_at", "review_note", "updated_at"])


def review(post, user, approve, note=""):
    if not can_approve(user):
        raise MarketingError("Only the marketing director can approve posts.")
    if post.status != MarketingPost.Status.WAITING:
        raise MarketingError("This post is not waiting for approval.")
    if approve:
        require_ok(post.job)
    post.status = MarketingPost.Status.APPROVED if approve else MarketingPost.Status.CHANGES
    post.reviewed_by, post.reviewed_at, post.review_note = user, timezone.now(), (note or "")[:300]
    post.save(update_fields=["status", "reviewed_by", "reviewed_at", "review_note", "updated_at"])


# ---- ready to showcase ------------------------------------------------------------
DONE_WORDS = ("complete", "invoiced", "paid")


def ready_jobs(limit=20):
    """Finished jobs with the homeowner's OK and photos but no post yet, newest photos first."""
    from django.db.models import Count, Max, Q
    from .models import Job
    q = Q()
    for w in DONE_WORDS:
        q |= Q(stage__key__icontains=w) | Q(stage__label__icontains=w)
    jobs = (Job.objects.filter(q, photos_ok=True, marketing_posts__isnull=True, files__kind="photo").select_related("site", "primary_contact", "stage")
            .annotate(n_photos=Count("files", filter=Q(files__kind="photo"), distinct=True), last=Max("files__created_at")).order_by("-last"))
    return list(jobs[:limit])


# ---- the website portfolio (public) -----------------------------------------------
def publish_web(post, title="", text=""):
    import secrets
    if post.status != MarketingPost.Status.APPROVED:
        raise MarketingError("Only an approved post can go on the website.")
    require_ok(post.job)
    f = _facts(post)
    post.on_website = True
    post.web_title = (title or post.web_title or f"{f['work'].capitalize()}" + (f" in {f['city']}" if f["city"] else ""))[:120]
    post.web_text = (text or post.web_text or post.caption_google or post.caption_facebook or "")[:1500]
    if not post.web_token:
        post.web_token = secrets.token_urlsafe(12)
    post.save(update_fields=["on_website", "web_title", "web_text", "web_token", "updated_at"])


def unpublish_web(post):
    post.on_website = False
    post.save(update_fields=["on_website", "updated_at"])


def portfolio(limit=60):
    """Posts that are approved, switched on for the website, and still have the homeowner's OK."""
    return list(MarketingPost.objects.filter(on_website=True, status=MarketingPost.Status.APPROVED, job__photos_ok=True).exclude(web_token=None)
                .select_related("job", "job__site").order_by("-reviewed_at")[:limit])


def embed_code(url):
    return ('<iframe id="topside-portfolio" src="%s" style="width:100%%;border:0;min-height:600px" loading="lazy" title="Our recent work"></iframe>\n'
            '<script>addEventListener("message",function(e){if(e.data&&e.data.topsidePortfolioHeight){document.getElementById("topside-portfolio").style.height=e.data.topsidePortfolioHeight+"px"}})</script>') % url
