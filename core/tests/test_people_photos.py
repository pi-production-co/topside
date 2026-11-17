"""Tests: employee pictures (r334): cut to a small square, shown in the top corner and the list, and never break a page."""
# ruff: noqa
import io
import shutil
import tempfile

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from .. import people_photos
from ..models import Employee

MEDIA = tempfile.mkdtemp()


def picture(w=600, h=300, fmt="PNG", name="me.png", color=(200, 40, 40)):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, fmt)
    return SimpleUploadedFile(name, buf.getvalue(), content_type="image/png")


@override_settings(MEDIA_ROOT=MEDIA)
class PeoplePhotos(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        self.boss = get_user_model().objects.create_superuser("boss", "b@x.test", "pw")
        self.client.force_login(self.boss)

    def test_a_wide_picture_becomes_a_small_square(self):
        out = people_photos.square(picture(1200, 400))
        img = Image.open(io.BytesIO(out.read()))
        self.assertEqual(img.size, (people_photos.EDGE, people_photos.EDGE))
        self.assertEqual(img.format, "JPEG")

    def test_not_a_picture_is_refused(self):
        with self.assertRaises(ValidationError):
            people_photos.square(SimpleUploadedFile("x.png", b"not a picture"))
        with self.assertRaises(ValidationError):
            people_photos.validate_photo(SimpleUploadedFile("x.pdf", b"%PDF"))

    def test_saving_an_employee_with_a_picture_stores_the_small_square(self):
        emp = Employee.objects.create(name="Pat Roofer", role="laborer")
        data = {"name": "Pat Roofer", "role": "laborer", "active": "on", "photo": picture(900, 900), "task_email": "on", "create_login": ""}
        r = self.client.post(reverse("admin:core_employee_change", args=[emp.pk]), data)
        self.assertEqual(r.status_code, 302, getattr(r, "context_data", None) and r.context_data["adminform"].form.errors)
        emp.refresh_from_db()
        self.assertTrue(emp.photo)
        with emp.photo.open("rb") as fh:
            self.assertEqual(Image.open(fh).size, (people_photos.EDGE, people_photos.EDGE))

    def test_the_login_of_an_employee_with_a_picture_has_an_avatar_address(self):
        u = get_user_model().objects.create_user("pat", password="pw", is_staff=True)
        emp = Employee.objects.create(name="Pat Roofer", role="laborer", user=u)
        self.assertEqual(get_user_model().objects.get(pk=u.pk).avatar_url, "")
        emp.photo.save("p.jpg", people_photos.square(picture()), save=True)
        url = get_user_model().objects.get(pk=u.pk).avatar_url
        self.assertTrue(url.startswith("/media/people/"), url)

    def test_a_login_with_no_employee_still_works(self):
        self.assertEqual(self.boss.avatar_url, "")

    def test_the_employee_list_opens_with_and_without_pictures(self):
        a = Employee.objects.create(name="Ann Office", role="office")
        b = Employee.objects.create(name="Bo Laborer", role="laborer")
        b.photo.save("b.jpg", people_photos.square(picture()), save=True)
        r = self.client.get(reverse("admin:core_employee_changelist"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "/media/people/")
        self.assertContains(r, ">A<")

    def test_a_signed_in_person_can_open_the_picture_but_not_a_stranger(self):
        emp = Employee.objects.create(name="Cy", role="laborer")
        emp.photo.save("c.jpg", people_photos.square(picture()), save=True)
        self.assertEqual(self.client.get(emp.photo.url).status_code, 200)
        self.client.logout()
        self.assertNotEqual(self.client.get(emp.photo.url).status_code, 200)
