"""
File storage for uploads (photos, job files, branding).

By default files live in a folder on the computer or server (MEDIA_ROOT). When the four R2_* settings are
present (see config/settings.py) they live in a private Cloudflare R2 bucket instead. The bucket is never
public: people always open files through the CRM (/media/...), which checks the login first and then hands
the browser a short-lived link.
"""
from urllib.parse import quote

from django.conf import settings

try:                                    # django-storages is only needed when R2 is switched on
    from storages.backends.s3 import S3Storage
except ImportError:                     # pragma: no cover
    S3Storage = object


class R2Storage(S3Storage):
    """An S3-compatible bucket (Cloudflare R2) whose file addresses point back at the CRM."""

    def url(self, name, parameters=None, expire=None, http_method=None):
        # What templates and pages see: /media/<name>. The login check lives in views.media_file.
        return settings.MEDIA_URL + quote(str(name).replace("\\", "/"))

    def signed_url(self, name, expire=900, filename=None, content_type=None, attachment=False):
        """A direct link to the file that stops working after `expire` seconds."""
        params = {}
        if content_type:
            params["ResponseContentType"] = content_type
        if attachment or filename:
            leaf = (filename or str(name).rsplit("/", 1)[-1]).replace('"', "")
            params["ResponseContentDisposition"] = f'{"attachment" if attachment else "inline"}; filename="{leaf}"'
        return super().url(name, parameters=params or None, expire=expire)
